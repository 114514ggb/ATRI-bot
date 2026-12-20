"""轮次抢占链路：被抢占轮次不发送任何内容（含无法解析兜底）、不写回上下文"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from atribot.LLMchat.MCP.tool_model import LocalTool, ToolSet
from tests.support.bot_env import BotEnv
from tests.support.fakes import FakeToolCalls

pytestmark = pytest.mark.integration


class _BlockingToolCalls(FakeToolCalls):
    """只暴露一个测试用工具，便于验证工具步骤的继承与去重"""

    def __init__(self, handler: Any) -> None:
        super().__init__()
        self._tool = LocalTool(
            name="run_python_code",
            description="测试用代码执行工具",
            parameters={
                "type": "object",
                "properties": {"code": {"type": "string"}},
            },
            handler=handler,
            concurrent=True,
        )

    def get_func(self, name: str) -> Any:
        return self._tool if name == "run_python_code" else None

    def resolve_toolset(self, preset: str | None = None, chat_type: str | None = None) -> ToolSet:
        self.calls.append(f"resolve_toolset:{preset}")
        return ToolSet(name=preset or "test", tools=[self._tool])

    def get_openai(self, toolset: Any = None) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": "run_python_code",
                    "description": "测试用代码执行工具",
                    "parameters": self._tool.parameters,
                },
            }
        ]


def _install_tools(bot: BotEnv, handler: Any) -> _BlockingToolCalls:
    tools = _BlockingToolCalls(handler)
    bot.group_chat.tool_calls = tools
    bot.private_chat.tool_calls = tools
    bot.group_chat.model_api_supervisor.tool_management = tools
    bot.private_chat.model_api_supervisor.tool_management = tools
    return tools


def _tool_call_completion() -> dict[str, Any]:
    return {
        "id": "preemption-tool",
        "object": "chat.completion",
        "created": 0,
        "model": "fake-model",
        "choices": [
            {
                "index": 0,
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {
                                "name": "run_python_code",
                                "arguments": json.dumps({"code": "print(42)"}),
                            },
                        }
                    ],
                },
            }
        ],
        "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
    }


def _completion(content: str) -> dict[str, Any]:
    return {
        "id": "preemption-flow",
        "object": "chat.completion",
        "created": 0,
        "model": "fake-model",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": content},
            }
        ],
        "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
    }


async def test_preempted_turn_does_not_send_unparseable_fallback(
    bot: BotEnv,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """旧轮次返回无法解析的格式时，若已被抢占则不能发兜底合并转发"""
    started = asyncio.Event()
    release = asyncio.Event()
    calls = {"n": 0}

    async def scripted(model: str, remainder: dict, *args: Any, **kwargs: Any) -> dict:
        calls["n"] += 1
        if calls["n"] == 1:
            started.set()
            await release.wait()
            return _completion("这不是 JSON，无法解析")
        return _completion(
            '{"decision": "speak", "content": ["第二次回复"], "reason": "r"}'
        )

    monkeypatch.setattr(bot.model_api, "generate_json_ample", scripted)

    first_event = await bot.build_group_envelope(
        group_id=1001, user_id=5001, text="第一条", at=True, message_id=901
    )
    second_event = await bot.build_group_envelope(
        group_id=1001, user_id=5001, text="第二条", at=True, message_id=902
    )
    prompt = "你现在被群里的人@到了，最好回复一下别人"

    first_task = asyncio.create_task(
        bot.group_chat.step(event=first_event, prompt=prompt, group_id=1001)
    )
    await asyncio.wait_for(started.wait(), timeout=2)

    second_task = asyncio.create_task(
        bot.group_chat.step(event=second_event, prompt=prompt, group_id=1001)
    )
    # 给第二条消息走到 turns.submit 并置位抢占标志
    await asyncio.sleep(0.05)
    release.set()

    await asyncio.gather(first_task, second_task)
    await bot.wait_sent()

    texts = "".join(bot.send_client.sent_texts)
    assert "第二次回复" in texts
    assert "无法解析" not in texts
    assert not bot.send_client.calls_named("send_group_merge_text")

    # 被抢占轮次的回复不应写进共享上下文
    group_context = bot.chat_manager.group_dict[1001]
    stored = str(group_context.chat_context.to_history_dicts())
    assert "这不是 JSON" not in stored


async def test_finishing_turn_preempted_during_usage_does_not_duplicate_user_message(
    bot: BotEnv,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """收尾阶段被抢占：旧轮次先完成发送与写回，下一条消息新建临时上下文且不重复旧 user 消息"""
    bot.model_api.response_scripts = [
        _completion(
            '{"decision": "speak", "content": ["第一次回复"], "reason": "r"}'
        ),
        _completion(
            '{"decision": "speak", "content": ["第二次回复"], "reason": "r"}'
        ),
    ]

    finishing = asyncio.Event()
    release = asyncio.Event()
    original_record = bot.group_chat.token_manager.record_token_usage
    calls = {"n": 0}

    async def blocking_record(*args: Any, **kwargs: Any) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            finishing.set()
            await release.wait()
        await original_record(*args, **kwargs)

    monkeypatch.setattr(
        bot.group_chat.token_manager, "record_token_usage", blocking_record
    )

    first_event = await bot.build_group_envelope(
        group_id=1001, user_id=5001, text="第一条", at=True, message_id=901
    )
    second_event = await bot.build_group_envelope(
        group_id=1001, user_id=5001, text="第二条", at=True, message_id=902
    )
    prompt = "你现在被群里的人@到了，最好回复一下别人"

    first_task = asyncio.create_task(
        bot.group_chat.step(event=first_event, prompt=prompt, group_id=1001)
    )
    await asyncio.wait_for(finishing.wait(), timeout=2)

    # 第一轮已进入收尾阶段后被第二条消息抢占：应等收尾完成再启动新轮次
    second_task = asyncio.create_task(
        bot.group_chat.step(event=second_event, prompt=prompt, group_id=1001)
    )
    await asyncio.sleep(0.05)
    assert len(bot.model_api.calls) == 1
    release.set()
    await asyncio.gather(first_task, second_task)
    await bot.wait_sent(2)

    # 第二轮请求不应继承第一轮的临时上下文
    second_payload_calls = [
        call for call in bot.model_api.calls if call["entry"] != "client_post_stream"
    ]
    assert len(second_payload_calls) == 2

    group_context = bot.chat_manager.group_dict[1001]
    user_messages = [
        message
        for message in group_context.chat_context.to_history_dicts()
        if message.get("role") == "user"
    ]
    assert len(user_messages) == 2
    first_text = str(user_messages[0].get("content"))
    assert 'message_id="901"' in first_text
    assert 'message_id="902"' not in first_text
    second_text = str(user_messages[1].get("content"))
    assert 'message_id="902"' in second_text
    assert 'message_id="901"' not in second_text


def _tool_step_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """取出请求消息中的工具调用步骤与工具结果"""
    return [
        message
        for message in messages
        if message.get("role") in ("assistant", "tool") and (
            message.get("tool_calls") or message.get("role") == "tool"
        )
    ]


async def test_preempted_turn_inherits_completed_tool_step_without_reexecuting(
    bot: BotEnv,
) -> None:
    """工具执行期间被抢占：工具只执行一次，完整步骤交给下一轮"""
    tool_started = asyncio.Event()
    release_tool = asyncio.Event()
    tool_calls: list[str] = []

    async def blocking_tool(code: str) -> str:
        tool_calls.append(code)
        tool_started.set()
        await release_tool.wait()
        return "42"

    _install_tools(bot, blocking_tool)
    bot.model_api.response_scripts = [
        _tool_call_completion(),
        _completion('{"decision": "speak", "content": ["第二次回复"], "reason": "r"}'),
    ]

    first_event = await bot.build_group_envelope(
        group_id=1001, user_id=5001, text="第一条", at=True, message_id=911
    )
    second_event = await bot.build_group_envelope(
        group_id=1001, user_id=5001, text="第二条", at=True, message_id=912
    )
    prompt = "你现在被群里的人@到了，最好回复一下别人"

    first_task = asyncio.create_task(
        bot.group_chat.step(event=first_event, prompt=prompt, group_id=1001)
    )
    await asyncio.wait_for(tool_started.wait(), timeout=2)

    second_task = asyncio.create_task(
        bot.group_chat.step(event=second_event, prompt=prompt, group_id=1001)
    )
    await asyncio.sleep(0.05)
    release_tool.set()

    await asyncio.gather(first_task, second_task)
    await bot.wait_sent()

    assert tool_calls == ["print(42)"], "被抢占轮次的工具结果应交给下一轮而不是重新执行"
    assert len(bot.model_api.calls) == 2

    second_payload_messages = bot.model_api.calls[1]["payload"]["messages"]
    tool_steps = _tool_step_messages(second_payload_messages)
    assert len(tool_steps) == 2
    assert tool_steps[0]["role"] == "assistant"
    assert tool_steps[0]["tool_calls"][0]["id"] == "call_1"
    assert tool_steps[1]["role"] == "tool"
    assert tool_steps[1]["tool_call_id"] == "call_1"
    assert tool_steps[1]["content"] == "42"

    texts = "".join(bot.send_client.sent_texts)
    assert "第二次回复" in texts

    group_context = bot.chat_manager.group_dict[1001]
    stored_roles = [message.get("role") for message in group_context.chat_context.to_history_dicts()]
    assert stored_roles == ["user", "assistant", "tool", "assistant"]


async def test_preempted_turn_after_tools_complete_inherits_tool_result(
    bot: BotEnv,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """工具结果产出后、下一轮模型请求前被抢占：下一轮继承完整工具步骤"""
    tool_calls: list[str] = []

    async def fast_tool(code: str) -> str:
        tool_calls.append(code)
        return "42"

    _install_tools(bot, fast_tool)
    bot.model_api.response_scripts = [
        _tool_call_completion(),
        _completion('{"decision": "speak", "content": ["第二次回复"], "reason": "r"}'),
    ]

    tools_finished = asyncio.Event()
    release_after_tools = asyncio.Event()
    original_execute_batch = bot.group_chat.model_api_supervisor.tool_management.executor.execute_batch

    async def blocking_execute_batch(*args: Any, **kwargs: Any) -> Any:
        results = await original_execute_batch(*args, **kwargs)
        tools_finished.set()
        await release_after_tools.wait()
        return results

    monkeypatch.setattr(
        bot.group_chat.model_api_supervisor.tool_management.executor,
        "execute_batch",
        blocking_execute_batch,
    )

    first_event = await bot.build_group_envelope(
        group_id=1001, user_id=5001, text="第一条", at=True, message_id=913
    )
    second_event = await bot.build_group_envelope(
        group_id=1001, user_id=5001, text="第二条", at=True, message_id=914
    )
    prompt = "你现在被群里的人@到了，最好回复一下别人"

    first_task = asyncio.create_task(
        bot.group_chat.step(event=first_event, prompt=prompt, group_id=1001)
    )
    await asyncio.wait_for(tools_finished.wait(), timeout=2)

    second_task = asyncio.create_task(
        bot.group_chat.step(event=second_event, prompt=prompt, group_id=1001)
    )
    await asyncio.sleep(0.05)
    release_after_tools.set()

    await asyncio.gather(first_task, second_task)
    await bot.wait_sent()

    assert tool_calls == ["print(42)"]
    assert len(bot.model_api.calls) == 2

    second_payload_messages = bot.model_api.calls[1]["payload"]["messages"]
    tool_steps = _tool_step_messages(second_payload_messages)
    assert len(tool_steps) == 2
    assert tool_steps[0]["role"] == "assistant"
    assert tool_steps[0]["tool_calls"][0]["id"] == "call_1"
    assert tool_steps[1]["role"] == "tool"
    assert tool_steps[1]["tool_call_id"] == "call_1"
    assert tool_steps[1]["content"] == "42"

    assert "第二次回复" in "".join(bot.send_client.sent_texts)
