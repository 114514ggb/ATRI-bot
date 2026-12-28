"""使用真实聊天请求快照重放 LLM 请求与函数调用循环。"""

from __future__ import annotations

import copy
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from atribot.core.service_container import container
from atribot.LLMchat.agent.runners.response import (
    GenerationCompleted,
    StepSummary,
    ToolCallResultChunk,
    ToolCallStartChunk,
)
from atribot.LLMchat.LLM_supervisor import LLMCoordinator
from tests.support.bot_env import BotEnv, boot_bot
from tests.support.request_json import (
    REQUEST_JSON_PATH,
    RequestJsonToolCalls,
    RequestSnapshot,
    completion_from_message,
    install_tool_round_script,
    stream_chunks_from_message,
)

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def snapshot() -> RequestSnapshot:
    return RequestSnapshot.load()


@pytest.fixture
async def bot(tmp_path: Path) -> AsyncIterator[BotEnv]:
    env = await boot_bot(tmp_path)
    try:
        yield env
    finally:
        await env.shutdown()


def _coordinator() -> LLMCoordinator:
    return container.get_by_type(LLMCoordinator)


def _install_tools(bot: BotEnv, snapshot: RequestSnapshot) -> RequestJsonToolCalls:
    tools = RequestJsonToolCalls(snapshot)
    container.register("ToolCalls", tools)
    bot.group_chat.tool_calls = tools
    bot.private_chat.tool_calls = tools
    _coordinator().tool_management = tools
    return tools


def _expected_wire_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """将快照中的消息归一为实际发往 API 的字典（role='tool' 剥离 name 字段以兼容严格网关）"""
    return [
        {k: v for k, v in m.items() if not (m.get("role") == "tool" and k == "name")}
        for m in messages
    ]


def _assert_first_payload(
    call: dict[str, Any],
    snapshot: RequestSnapshot,
    *,
    stream: bool,
    messages: list[dict[str, Any]] | None = None,
) -> None:
    payload = call["payload"]
    assert call["entry"] == ("client_post_stream" if stream else "generate_json_ample")
    assert call["model"] == snapshot.model
    expected = _expected_wire_messages(snapshot.messages if messages is None else messages)
    assert payload["messages"] == expected
    assert payload["tools"] == snapshot.tools
    for key, value in snapshot.parameters.items():
        if key == "stream" and not stream:
            assert payload[key] is False
        else:
            assert payload[key] == value
    assert "user_id" not in payload
    assert call["user_id"] == snapshot.user_id


def test_request_snapshot_is_complete(snapshot: RequestSnapshot) -> None:
    """真实快照包含预期的消息、工具、参数和函数调用配对。"""
    assert snapshot.source_path == REQUEST_JSON_PATH
    assert snapshot.model == "deepseek/deepseek-flash"
    assert len(snapshot.messages) == 20
    assert len(snapshot.tools) == 6
    assert snapshot.parameters == {
        "temperature": 0.5,
        "top_p": 0.9,
        "max_tokens": 65536,
        "stream": True,
        "tool_choice": "auto",
    }
    assert snapshot.user_id == "u_3491540"
    assert snapshot.group_id == 1038698883
    assert snapshot.bot_id == 168238719

    calls = snapshot.tool_call_message["tool_calls"]
    assert [call["function"]["name"] for call in calls] == ["mock_web_search", "mock_web_search"]
    assert {message["tool_call_id"] for message in snapshot.tool_messages} == {
        call["id"] for call in calls
    }
    assert [message["name"] for message in snapshot.tool_messages] == [
        "mock_web_search",
        "mock_web_search",
    ]
    assert snapshot.final_action_message["role"] == "assistant"
    assert '"actions"' in snapshot.final_action_message["content"]

    last_content = snapshot.messages[-1]["content"]
    assert isinstance(last_content, list)
    assert [part["type"] for part in last_content] == [
        "text",
        "image_url",
        "text",
        "image_url",
        "text",
    ]
    assert "我是澳大利亚citizen，家就在墨尔本" in last_content[-1]["text"]


def test_group_event_can_be_reconstructed(snapshot: RequestSnapshot) -> None:
    """快照中的第一条群消息可还原为 OneBot 事件。"""
    event = snapshot.group_event
    assert event["post_type"] == "message"
    assert event["message_type"] == "group"
    assert event["self_id"] == snapshot.bot_id
    assert event["group_id"] == snapshot.group_id
    assert event["user_id"] == 3491540
    assert event["message_id"] == 1703421275
    assert event["sender"]["nickname"] == "Lacrimosa"
    assert event["message"][0] == {"type": "at", "data": {"qq": str(snapshot.bot_id)}}
    assert "为什么雪莉出了这么多手办" in event["raw_message"]


@pytest.mark.parametrize("stream", [False, True], ids=["nonstream", "stream"])
async def test_full_snapshot_is_sent_verbatim(
    bot: BotEnv,
    snapshot: RequestSnapshot,
    stream: bool,
) -> None:
    """完整 20 条消息与 6 个工具原样进入模型请求，历史工具不会重复执行。"""
    tools = _install_tools(bot, snapshot)
    request = snapshot.build_generation_request(model_api=bot.model_api, stream=stream)
    if stream:
        bot.model_api.stream_chunks = stream_chunks_from_message(snapshot.final_action_message, snapshot.model)
    else:
        bot.model_api.response_scripts = [
            completion_from_message(snapshot.final_action_message, snapshot.model)
        ]

    events = [event async for event in _coordinator().run(request)]

    assert len(bot.model_api.calls) == 1
    _assert_first_payload(bot.model_api.calls[0], snapshot, stream=stream)
    assert tools.search_calls == [], "历史 tool 消息只作为上下文，不应自动执行"
    assert isinstance(events[-1], GenerationCompleted)
    assert events[-1].response.reply_text == [snapshot.final_action_message["content"]]


@pytest.mark.parametrize("stream", [False, True], ids=["nonstream", "stream"])
async def test_two_mock_web_search_calls_are_executed_and_fed_back(
    bot: BotEnv,
    snapshot: RequestSnapshot,
    stream: bool,
) -> None:
    """重放两次真实搜索调用，验证参数解析、执行引擎和 tool 消息回填。"""
    tools = _install_tools(bot, snapshot)
    install_tool_round_script(bot.model_api, snapshot, stream=stream)
    request = snapshot.build_generation_request(
        messages=copy.deepcopy(snapshot.messages[:3]),
        model_api=bot.model_api,
        stream=stream,
    )

    events = [event async for event in _coordinator().run(request)]

    assert len(bot.model_api.calls) == 2
    _assert_first_payload(
        bot.model_api.calls[0],
        snapshot,
        stream=stream,
        messages=snapshot.messages[:3],
    )
    assert len(tools.search_calls) == 2
    expected_arguments = [
        json.loads(call["function"]["arguments"])
        for call in snapshot.tool_call_message["tool_calls"]
    ]
    assert [
        {"query": call["query"], "max_results": call["max_results"]}
        for call in tools.search_calls
    ] == expected_arguments

    second_payload = bot.model_api.calls[1]["payload"]
    assert second_payload["messages"][:3] == snapshot.messages[:3]
    assistant_call = second_payload["messages"][3]
    assert assistant_call["role"] == "assistant"
    assert assistant_call["tool_calls"] == snapshot.tool_call_message["tool_calls"]
    tool_messages = second_payload["messages"][4:6]
    assert [message["role"] for message in tool_messages] == ["tool", "tool"]
    assert [message["tool_call_id"] for message in tool_messages] == [
        call["id"] for call in snapshot.tool_call_message["tool_calls"]
    ]
    assert [message["content"] for message in tool_messages] == [
        message["content"] for message in snapshot.tool_messages
    ]

    steps = [event for event in events if isinstance(event, StepSummary)]
    assert [step.step_index for step in steps] == [0, 1]
    assert steps[0].is_final is False
    assert steps[0].tool_calls == snapshot.tool_call_message["tool_calls"]
    assert steps[1].is_final is True
    assert steps[1].content == snapshot.final_action_message["content"]

    results = [event for event in events if isinstance(event, ToolCallResultChunk)]
    assert [result.tool_call_id for result in results] == [
        call["id"] for call in snapshot.tool_call_message["tool_calls"]
    ]
    assert all(not result.is_error for result in results)
    assert events.index(steps[0]) < events.index(results[0]) < events.index(steps[1])

    if stream:
        starts = [event for event in events if isinstance(event, ToolCallStartChunk)]
        assert [event.tool_name for event in starts] == ["mock_web_search", "mock_web_search"]
    else:
        assert not any(isinstance(event, ToolCallStartChunk) for event in events)

    completed = events[-1]
    assert isinstance(completed, GenerationCompleted)
    assert completed.response.reply_text == [snapshot.final_action_message["content"]]
    assert [message["role"] for message in completed.response.messages.to_history_dicts()] == [
        "assistant",
        "tool",
        "tool",
        "assistant",
    ]
