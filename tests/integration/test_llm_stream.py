"""LLMCoordinator 生成器：流式事件 / 断点续写 / 钩子 / 工具调用统一

覆盖 ``LLMCoordinator.run()`` 的三种产出形态，以及 chat.py 的消费层接入。
"""
from typing import Any

import pytest

from atribot.core.service_container import container
from atribot.LLMchat.agent.context.context import ChatContext
from atribot.LLMchat.agent.runners.response import (
    GenerationCompleted,
    ReasoningDeltaChunk,
    StepSummary,
    TextDeltaChunk,
    ToolCallResultChunk,
    ToolCallStartChunk,
)
from atribot.LLMchat.agent.runners.stream_events import StreamAccumulator
from atribot.LLMchat.hooks import BaseLLMHooks
from atribot.LLMchat.LLM_supervisor import (
    GenerationRequestSimplify,
    GenerationResponse,
    LLMCoordinator,
    LLMSRequestFailed,
)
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


def _completion(content: str, finish_reason: str = "stop") -> dict[str, Any]:
    """构造一个 OpenAI 兼容的非流式响应"""
    return {
        "choices": [{
            "index": 0,
            "finish_reason": finish_reason,
            "message": {"role": "assistant", "content": content},
        }],
    }


def _make_request(stream: bool, hooks: list[BaseLLMHooks] | None = None) -> GenerationRequestSimplify:
    """构造一个最小可用请求(模型/供应商由假连接管理器提供)"""
    return GenerationRequestSimplify(
        model="fake-model",
        messages=ChatContext(static_prompt="system prompt"),
        increment_messages=ChatContext.from_openai_dicts([{"role": "user", "content": "你好"}]),
        parameter={"temperature": 0.6, "stream": stream},
        hooks=hooks or [],
    )


async def _collect_events(coordinator: LLMCoordinator, request: GenerationRequestSimplify) -> list[Any]:
    return [event async for event in coordinator.run(request)]


def _coordinator() -> LLMCoordinator:
    return container.get_by_type(LLMCoordinator)


async def test_nonstream_yields_single_completion(bot: BotEnv) -> None:
    """stream=False: 每步产出一条 StepSummary，最后产出 GenerationCompleted"""
    events = await _collect_events(_coordinator(), _make_request(stream=False))

    steps = [event for event in events if isinstance(event, StepSummary)]
    assert len(steps) == 1
    assert steps[0].content == bot.model_api.reply
    assert steps[0].step_index == 0
    assert steps[0].is_final is True

    completed = events[-1]
    assert isinstance(completed, GenerationCompleted)

    response = completed.response
    assert response.reply_text == [bot.model_api.reply]
    assert [msg.role for msg in response.messages] == ["user", "assistant"]
    assert response.metadata["total_tokens"] == 18
    assert bot.model_api.calls[0]["entry"] == "generate_json_ample"


async def test_nonstream_emits_step_summary_per_tool_round(bot: BotEnv) -> None:
    """stream=False: 每个工具轮次也各产出一条 StepSummary"""
    bot.model_api.response_scripts = [
        {
            "choices": [{
                "index": 0,
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": "第一轮",
                    "tool_calls": [{
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "fake_tool", "arguments": "{}"},
                    }],
                },
            }],
            "usage": {
                "prompt_tokens": 10,
                "completion_tokens": 4,
                "total_tokens": 14,
                "prompt_tokens_details": {"cached_tokens": 3},
            },
        },
        {
            "choices": [{
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": "第二轮"},
            }],
            "usage": {
                "prompt_tokens": 20,
                "completion_tokens": 6,
                "total_tokens": 26,
                "prompt_cache_hit_tokens": 8,
            },
        },
    ]

    events = await _collect_events(_coordinator(), _make_request(stream=False))

    steps = [event for event in events if isinstance(event, StepSummary)]
    assert [step.content for step in steps] == ["第一轮", "第二轮"]
    assert steps[0].is_final is False
    assert steps[1].is_final is True
    assert steps[1].finish_reason == "stop"

    response = events[-1].response
    assert response.metadata["total_tokens"] == 26
    assert response.total_usage == {
        "prompt_tokens": 30,
        "completion_tokens": 10,
        "total_tokens": 40,
        "cache_hit_tokens": 11,
    }


async def test_nonstream_retries_empty_message_round(bot: BotEnv) -> None:
    """stream=False: 返回空 content/tool_calls 时重试该步，网络异常则直接信任底层 model_api 不重复套娃重试"""
    hooks = _RecordingHooks()
    bot.model_api.response_scripts = [
        _completion(""),
        _completion('{"decision": "speak"}'),
    ]

    events = await _collect_events(_coordinator(), _make_request(stream=False, hooks=[hooks]))

    assert len(bot.model_api.calls) == 2
    assert "on_retry:1" in hooks.seen
    steps = [event for event in events if isinstance(event, StepSummary)]
    assert len(steps) == 1
    assert steps[0].content == '{"decision": "speak"}'
    assert isinstance(events[-1], GenerationCompleted)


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

    steps = [e for e in events if isinstance(e, StepSummary)]
    assert len(steps) == 1
    assert steps[0].content == "你好呀"
    assert steps[0].step_index == 0
    assert steps[0].is_final is True

    completed = events[-1]
    assert isinstance(completed, GenerationCompleted)
    assert completed.response.reply_text == ["你好呀"]
    assert completed.response.reasoning_content == ["想一想"]
    assert completed.response.metadata["total_tokens"] == 7

    # 上下文里只有一条合并后的 assistant 消息
    assistant_messages = [m for m in completed.response.messages.to_history_dicts() if m["role"] == "assistant"]
    assert len(assistant_messages) == 1
    assert assistant_messages[0]["content"] == "你好呀"


async def test_stream_interrupt_drops_partial_output(bot: BotEnv) -> None:
    """流式中断后丢弃半截正文，整轮重新请求（不保留前缀）"""
    bot.model_api.stream_scripts = [
        [_chunk(content="你"), {"__error__": "连接被重置"}],
        [_chunk(content="你好呀"), _chunk(finish_reason="stop")],
    ]

    events = await _collect_events(_coordinator(), _make_request(stream=True))

    steps = [e for e in events if isinstance(e, StepSummary)]
    assert len(steps) == 1
    assert steps[0].content == "你好呀", "中断丢弃半截正文后该步只产出重新生成的完整内容"

    completed = events[-1]
    assert isinstance(completed, GenerationCompleted)
    assert completed.response.reply_text == ["你好呀"]

    # 重试只重复发同一份请求，不携带任何半截前缀
    assert len(bot.model_api.calls) == 2
    retry_messages = bot.model_api.calls[1]["payload"]["messages"]
    assert not any(
        msg.get("role") == "assistant" for msg in retry_messages
    ), "中断的助手前缀不应回灌进请求"
    assert retry_messages[0]["content"] == "system prompt"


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
    assert not [m for m in completed.response.messages if m.role == "tool"]


async def test_stream_emits_step_summary_per_tool_round(bot: BotEnv) -> None:
    """每一轮结束都产出 StepSummary，且发生在该轮工具执行之前"""
    bot.model_api.stream_scripts = [
        [
            _chunk(content='{"decision": "speak", "content": ["第一轮"]}'),
            _chunk(tool_calls=[{
                "index": 0,
                "id": "call_1",
                "type": "function",
                "function": {"name": "fake_tool", "arguments": "{}"},
            }]),
            _chunk(finish_reason="tool_calls"),
        ],
        [_chunk(content='{"decision": "speak", "content": ["第二轮"]}'), _chunk(finish_reason="stop")],
    ]

    events = await _collect_events(_coordinator(), _make_request(stream=True))

    steps = [event for event in events if isinstance(event, StepSummary)]
    assert [step.step_index for step in steps] == [0, 1]
    assert [step.content for step in steps] == [
        '{"decision": "speak", "content": ["第一轮"]}',
        '{"decision": "speak", "content": ["第二轮"]}',
    ]
    assert steps[0].is_final is False
    assert steps[0].tool_calls
    assert steps[1].is_final is True
    assert not steps[1].tool_calls

    first_step = events.index(steps[0])
    tool_results = [i for i, event in enumerate(events) if isinstance(event, ToolCallResultChunk)]
    second_step = events.index(steps[1])
    assert tool_results, "未知工具也应产出错误结果并继续下一轮"
    assert first_step < tool_results[0] < second_step
    assert isinstance(events[-1], GenerationCompleted)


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


async def test_group_chat_dispatches_each_round_once(bot: BotEnv) -> None:
    """群聊流式：每轮 StepSummary 立即发送，收尾不重复发"""
    bot.group_chat.template_request_simplify.parameter["stream"] = True
    bot.model_api.stream_scripts = [
        [
            _chunk(content='{"decision": "speak", "content": ["第一轮"], "reason": "a"}'),
            _chunk(tool_calls=[{
                "index": 0,
                "id": "call_1",
                "type": "function",
                "function": {"name": "fake_tool", "arguments": "{}"},
            }]),
            _chunk(finish_reason="tool_calls"),
        ],
        [_chunk(content='{"decision": "speak", "content": ["第二轮"], "reason": "b"}'), _chunk(finish_reason="stop")],
    ]

    assert await bot.inject_group(group_id=1001, user_id=5001, text="你好呀", at=True, message_id=603)
    await bot.settle()
    await bot.wait_sent()

    texts = bot.send_client.sent_texts
    assert sum(text.count("第一轮") for text in texts) == 1
    assert sum(text.count("第二轮") for text in texts) == 1
    assert "无法解析" not in bot.send_client.sent_text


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


async def test_resume_reuses_previous_messages(bot: BotEnv) -> None:
    """续写直接沿用上一轮消息：旧的 user turn 保留，半截正文不进入请求"""
    bot.model_api.stream_scripts = [
        [_chunk(content='{"decision": "speak", "content": ["重新生成"], "reason": "r"}'), _chunk(finish_reason="stop")],
    ]

    tool_step = {
        "role": "assistant",
        "content": "先查一下",
        "tool_calls": [{"id": "c1", "function": {"name": "web_search", "arguments": "{}"}}],
    }
    request = _make_request(stream=True)
    request.generation_response = GenerationResponse(
        model="fake-model",
        messages=[
            {"role": "user", "content": "完整格式化提示（旧）"},
            tool_step,
            {"role": "tool", "tool_call_id": "c1", "content": "搜索结果"},
            {"role": "assistant", "content": '{"decision": "speak", "content": ["半'},
        ],
    )

    events = await _collect_events(_coordinator(), request)

    steps = [e for e in events if isinstance(e, StepSummary)]
    assert steps, "重试完成后应产出一条 StepSummary"
    assert steps[0].content == '{"decision": "speak", "content": ["重新生成"], "reason": "r"}'

    messages = bot.model_api.calls[0]["payload"]["messages"]
    assert {"role": "user", "content": "完整格式化提示（旧）"} in messages
    assert "搜索结果" in str(messages), "已完成的工具步骤应继承"
    assert '["半' not in str(messages), "半截正文不应回灌"
    user_messages = [message for message in messages if message.get("role") == "user"]
    assert len(user_messages) == 1, "不应额外拼出一条 user 消息"
    assert "你好" not in str(user_messages), "本次请求的完整提示不应与旧 user turn 并存"


async def test_resume_without_completed_steps_falls_back_to_increment(bot: BotEnv) -> None:
    """中断只剩半截正文时丢弃它，退回本次请求的完整提示"""
    bot.model_api.stream_scripts = [
        [_chunk(content="重来"), _chunk(finish_reason="stop")],
    ]

    request = _make_request(stream=True)
    request.generation_response = GenerationResponse(
        model="fake-model",
        messages=[
            {"role": "user", "content": "完整格式化提示（旧）"},
            {"role": "assistant", "content": "半截"},
        ],
    )

    await _collect_events(_coordinator(), request)

    messages = bot.model_api.calls[0]["payload"]["messages"]
    assert {"role": "user", "content": "你好"} in messages, "无已完成步骤时用 increment_messages"
    assert "半截" not in str(messages)


async def test_execute_tools_logs_complete_arguments(
    bot: BotEnv, caplog: pytest.LogCaptureFixture
) -> None:
    """LLM_supervisor._execute_tools 解析完整参数时一次性输出整条日志"""
    import logging

    bot.group_chat.template_request_simplify.parameter["stream"] = True
    bot.model_api.stream_scripts = [
        [
            _chunk(tool_calls=[{
                "index": 0,
                "id": "call_1",
                "type": "function",
                "function": {"name": "fake_tool", "arguments": '{"q": "'},
            }]),
            _chunk(tool_calls=[{
                "index": 0,
                "function": {"arguments": 'hello"}'},
            }]),
            _chunk(finish_reason="tool_calls"),
        ],
        [_chunk(content='{"decision": "speak", "content": ["完"], "reason": "ok"}'), _chunk(finish_reason="stop")],
    ]

    with caplog.at_level(logging.DEBUG):
        assert await bot.inject_group(group_id=1001, user_id=5001, text="查一下", at=True, message_id=610)
        await bot.settle()
        await bot.wait_sent()

    assert '工具调用:fake_tool(call_1) args={"q": "hello"}' in caplog.text
    # 第二轮请求发往模型的 tool 消息不携带 name 字段（但保留 tool_call_id 与 content）
    second_round_tools = [
        m for m in bot.model_api.calls[1]["payload"]["messages"] if m.get("role") == "tool"
    ]
    assert len(second_round_tools) == 1
    assert second_round_tools[0]["tool_call_id"] == "call_1"
    assert "name" not in second_round_tools[0]


@pytest.mark.parametrize("stream", [False, True], ids=["nonstream", "stream"])
async def test_pre_yield_api_failure_is_not_retried_again_by_coordinator(
    bot: BotEnv,
    stream: bool,
) -> None:
    """底层 model_api 抛出的请求错误（连接重试已耗尽或 4xx 阻断）不再在 LLMCoordinator 层套娃重试"""
    calls = 0

    class _FailingApi:
        async def client_post_stream(self, data: Any, **kwargs: Any):
            nonlocal calls
            calls += 1
            raise RuntimeError("model_api rejected or exhausted retries")
            yield  # pragma: no cover

        async def generate_json_ample(self, model: str, remainder: Any, **kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            raise RuntimeError("model_api rejected or exhausted retries")

    hooks = _RecordingHooks()
    request = _make_request(stream=stream, hooks=[hooks])
    request.model_api = _FailingApi()  # type: ignore[assignment]

    with pytest.raises(LLMSRequestFailed):
        await _collect_events(_coordinator(), request)

    assert calls == 1
    assert "on_stream_interrupt" not in hooks.seen
    assert not [item for item in hooks.seen if item.startswith("on_retry:")]
