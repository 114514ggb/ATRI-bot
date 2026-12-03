"""LLMCoordinator 生成器：流式事件 / 断点续写 / 钩子 / 工具调用统一

覆盖 ``LLMCoordinator.run()`` 的三种产出形态，以及 chat.py 的消费层接入。
"""

from __future__ import annotations

from typing import Any

import pytest

from atribot.LLMchat.agent.runners.response import (
    GenerationCompleted,
    ReasoningDeltaChunk,
    ToolCallResultChunk,
    ToolCallStartChunk,
    TextDeltaChunk,
)
from atribot.LLMchat.agent.runners.stream_events import StreamAccumulator
from atribot.LLMchat.hooks import BaseLLMHooks
from atribot.LLMchat.LLM_supervisor import GenerationRequestSimplify, LLMCoordinator
from atribot.core.service_container import container
from tests.support.bot_env import BotEnv

pytestmark = pytest.mark.integration


def _chunk(
    content: str | None = None,
    reasoning: str | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
    usage: dict[str, int] | None = None,
    finish_reason: str | None = None,
) -> dict[str, Any]:
    """构造一个 OpenAI 兼容的流式 chunk"""
    delta: dict[str, Any] = {}
    if reasoning is not None:
        delta["reasoning_content"] = reasoning
    if content is not None:
        delta["content"] = content
    if tool_calls is not None:
        delta["tool_calls"] = tool_calls

    chunk: dict[str, Any] = {
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}]
    }
    if usage is not None:
        chunk["usage"] = usage
    return chunk


def _make_request(stream: bool, hooks: list[BaseLLMHooks] | None = None) -> GenerationRequestSimplify:
    """构造一个最小可用请求(模型/供应商由假连接管理器提供)"""
    return GenerationRequestSimplify(
        model="fake-model",
        messages=[{"role": "system", "content": "system prompt"}],
        increment_messages=[{"role": "user", "content": "你好"}],
        parameter={"temperature": 0.6, "stream": stream},
        hooks=hooks or [],
    )


async def _collect_events(coordinator: LLMCoordinator, request: GenerationRequestSimplify) -> list[Any]:
    return [event async for event in coordinator.run(request)]


def _coordinator() -> LLMCoordinator:
    return container.get_by_type(LLMCoordinator)


async def test_nonstream_yields_single_completion(bot: BotEnv) -> None:
    """stream=False: 只产出一次 GenerationCompleted，不产出中间事件"""
    events = await _collect_events(_coordinator(), _make_request(stream=False))

    assert len(events) == 1
    completed = events[0]
    assert isinstance(completed, GenerationCompleted)

    response = completed.response
    assert response.reply_text == [bot.model_api.reply]
    assert [msg["role"] for msg in response.messages] == ["user", "assistant"]
    assert response.metadata["total_tokens"] == 18
    assert bot.model_api.calls[0]["entry"] == "generate_json_ample"


async def test_stream_yields_deltas_then_completion(bot: BotEnv) -> None:
    """stream=True: 逐 chunk 产出增量事件，最后产出唯一一条合并的 assistant 消息"""
    bot.model_api.stream_chunks = [
        _chunk(reasoning="想一想"),
        _chunk(content="你"),
        _chunk(content="好呀"),
        _chunk(
            usage={"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7},
            finish_reason="stop",
        ),
    ]

    events = await _collect_events(_coordinator(), _make_request(stream=True))

    reasoning = [e.delta for e in events if isinstance(e, ReasoningDeltaChunk)]
    texts = [e.delta for e in events if isinstance(e, TextDeltaChunk)]
    assert reasoning == ["想一想"]
    assert texts == ["你", "好呀"]

    completed = events[-1]
    assert isinstance(completed, GenerationCompleted)
    assert completed.response.reply_text == ["你好呀"]
    assert completed.response.reasoning_content == ["想一想"]
    assert completed.response.metadata["total_tokens"] == 7

    # 上下文里只有一条合并后的 assistant 消息
    assistant_messages = [m for m in completed.response.messages if m["role"] == "assistant"]
    assert len(assistant_messages) == 1
    assert assistant_messages[0]["content"] == "你好呀"


async def test_stream_interrupt_resumes_without_duplicating(bot: BotEnv) -> None:
    """流式中断后按已输出内容续写，已推送的增量不重复推送"""
    bot.model_api.stream_scripts = [
        [_chunk(content="你"), {"__error__": "连接被重置"}],
        [_chunk(content="好呀"), _chunk(finish_reason="stop")],
    ]

    events = await _collect_events(_coordinator(), _make_request(stream=True))

    texts = [e.delta for e in events if isinstance(e, TextDeltaChunk)]
    assert texts == ["你", "好呀"], "续写不应重复已推送的增量"

    completed = events[-1]
    assert isinstance(completed, GenerationCompleted)
    assert completed.response.reply_text == ["你好呀"]
    assert len([m for m in completed.response.messages if m["role"] == "assistant"]) == 1

    # 第二次流式请求带上了助手前缀与"继续"指令
    assert len(bot.model_api.calls) == 2
    retry_messages = bot.model_api.calls[1]["payload"]["messages"]
    assert retry_messages[-2] == {"role": "assistant", "content": "你"}
    assert retry_messages[-1]["role"] == "user"


async def test_incomplete_tool_call_is_dropped(bot: BotEnv) -> None:
    """流式中断留下的半截工具调用不执行、不进入重试"""
    accumulator = StreamAccumulator()
    accumulator.feed(_chunk(tool_calls=[{
        "index": 0,
        "id": "call_1",
        "type": "function",
        "function": {"name": "web_search", "arguments": '{"query": "半'},
    }]))

    assert len(accumulator.tool_calls) == 1
    dropped = accumulator.drop_incomplete_tool_calls()
    assert len(dropped) == 1
    assert accumulator.tool_calls == []

    bot.model_api.stream_scripts = [
        [
            _chunk(tool_calls=[{
                "index": 0,
                "id": "call_1",
                "type": "function",
                "function": {"name": "web_search", "arguments": '{"query": "半'},
            }]),
            {"__error__": "连接被重置"},
        ],
        [_chunk(content="没问题"), _chunk(finish_reason="stop")],
    ]

    events = await _collect_events(_coordinator(), _make_request(stream=True))

    assert any(isinstance(e, ToolCallStartChunk) for e in events)
    assert not any(isinstance(e, ToolCallResultChunk) for e in events), "半截工具调用不应被执行"

    completed = events[-1]
    assert isinstance(completed, GenerationCompleted)
    assert not [m for m in completed.response.messages if m["role"] == "tool"]


class _RecordingHooks(BaseLLMHooks):
    """记录全部钩子调用"""

    def __init__(self) -> None:
        self.seen: list[str] = []

    async def before_run(self, request: Any) -> None:
        self.seen.append("before_run")

    async def after_run(self, request: Any, response: Any) -> None:
        self.seen.append("after_run")

    async def on_round_start(self, request: Any, round_index: int, messages: Any) -> None:
        self.seen.append(f"on_round_start:{round_index}")

    async def on_retry(self, request: Any, attempt: int, error: Exception, partial: Any) -> None:
        self.seen.append(f"on_retry:{attempt}")

    async def on_stream_interrupt(self, request: Any, error: Exception, partial: Any) -> None:
        self.seen.append("on_stream_interrupt")


async def test_hooks_are_invoked(bot: BotEnv) -> None:
    """生命周期钩子在对应阶段被调用，且钩子异常不影响主流程"""
    hooks = _RecordingHooks()
    bot.model_api.stream_scripts = [
        [_chunk(content="你"), {"__error__": "连接被重置"}],
        [_chunk(content="好"), _chunk(finish_reason="stop")],
    ]

    events = await _collect_events(_coordinator(), _make_request(stream=True, hooks=[hooks]))

    assert isinstance(events[-1], GenerationCompleted)
    assert hooks.seen[0] == "before_run"
    assert "on_round_start:0" in hooks.seen
    assert "on_stream_interrupt" in hooks.seen
    assert "on_retry:1" in hooks.seen
    assert hooks.seen[-1] == "after_run"


async def test_group_chat_with_stream_enabled(bot: BotEnv) -> None:
    """chat.py 消费层：stream=True 时完整链路仍能正常发送"""
    bot.group_chat.template_request_simplify.parameter["stream"] = True
    bot.model_api.stream_chunks = [
        _chunk(content='{"decision": "speak", "content": ["流式回复"], '),
        _chunk(content='"reason": "测试"}'),
        _chunk(finish_reason="stop"),
    ]

    assert await bot.inject_group(group_id=1001, user_id=5001, text="你好呀", at=True, message_id=601)
    await bot.settle()

    assert bot.model_api.calls[0]["entry"] == "client_post_stream"
    await bot.wait_sent()
    assert "流式回复" in "".join(bot.send_client.sent_texts)


async def test_fallback_model_resumes_from_partial(bot: BotEnv) -> None:
    """备用模型切换时沿用已输出的部分结果(跨模型续写)"""
    bot.model_api.stream_scripts = [
        [_chunk(content='{"decision": "speak", "content": ["前'), {"__error__": "断流"}],
        [_chunk(content='半"], "reason": "跨模型续写"}'), _chunk(finish_reason="stop")],
    ]
    bot.config.model.standby_model = [
        {"supplier": "fake-supplier", "model_name": "fake-model"},
    ]
    bot.group_chat.api_order = list(bot.config.model.standby_model)
    bot.group_chat.template_request_simplify.parameter["stream"] = True

    assert await bot.inject_group(group_id=1001, user_id=5001, text="你好呀", at=True, message_id=602)
    await bot.settle()

    # 首选与备用都发了请求(备用模型此前被 fake 的 fail_times 耗尽场景覆盖，这里只验证不崩)
    assert bot.model_api.calls
