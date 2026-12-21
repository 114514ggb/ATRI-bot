"""真实请求快照驱动的完整群聊链路测试。"""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from atribot.core.service_container import container
from atribot.LLMchat import chat as chat_module
from tests.support.bot_env import BotEnv, boot_bot
from tests.support.helpers import log_shared_contexts, trace_chat_contexts
from tests.support.request_json import (
    RequestJsonToolCalls,
    RequestSnapshot,
    install_tool_round_script,
)

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def snapshot() -> RequestSnapshot:
    return RequestSnapshot.load()


def _install_tools(bot: BotEnv, snapshot: RequestSnapshot) -> RequestJsonToolCalls:
    tools = RequestJsonToolCalls(snapshot)
    container.register("ToolCalls", tools)
    bot.group_chat.tool_calls = tools
    bot.private_chat.tool_calls = tools
    bot.group_chat.model_api_supervisor.tool_management = tools
    bot.private_chat.model_api_supervisor.tool_management = tools
    return tools


def _expected_speak_texts(snapshot: RequestSnapshot) -> list[str]:
    content = snapshot.final_action_message["content"]
    payload = json.loads(content.removeprefix("```json").removesuffix("```").strip())
    return payload["actions"][0]["content"]


@pytest.mark.parametrize("stream", [False, True], ids=["nonstream", "stream"])
async def test_request_json_runs_full_group_chat_flow(
    tmp_path: Any,
    snapshot: RequestSnapshot,
    monkeypatch: pytest.MonkeyPatch,
    stream: bool,
) -> None:
    """真实群消息 -> GroupChat -> 两次搜索 -> 最终 speak 各发送一次。"""
    parameters = copy.deepcopy(snapshot.parameters)
    parameters["stream"] = stream
    bot = await boot_bot(
        tmp_path,
        group_white_list=(snapshot.group_id,),
        root_user_id=3491540,
        model=snapshot.model,
        user_global_context=True,
        bot_id=snapshot.bot_id,
        bot_nickname="ATRI-bot",
        chat_parameter=parameters,
    )
    try:
        trace_chat_contexts(bot, monkeypatch)
        tools = _install_tools(bot, snapshot)
        install_tool_round_script(bot.model_api, snapshot, stream=stream)
        monkeypatch.setattr(chat_module, "MESSAGE_DELAY", 0)

        group_context = await bot.chat_manager.get_group_context(snapshot.group_id)
        private_context = await bot.chat_manager.get_private_context(3491540)
        private_context.chat_context.append_openai_dict(copy.deepcopy(snapshot.messages[1]))
        group_context.LLM_chat_decision_parameters.last_msg_at -= 60

        assert await bot.adapter.inject(snapshot.group_event)
        await bot.settle()

        assert len(bot.model_api.calls) == 2
        first_payload = bot.model_api.calls[0]["payload"]
        assert bot.model_api.calls[0]["model"] == snapshot.model
        assert first_payload["tools"] == snapshot.tools
        assert "user_id" not in first_payload
        assert bot.model_api.calls[0]["user_id"] == snapshot.user_id
        assert first_payload["messages"][0]["role"] == "system"
        assert first_payload["messages"][1] == snapshot.messages[1]
        assert first_payload["messages"][-1]["role"] == "user"
        assert "为什么雪莉出了这么多手办" in str(first_payload["messages"][-1]["content"])
        assert "1038698883" in str(first_payload["messages"][-1]["content"])

        assert len(tools.search_calls) == 2
        assert all(call["message_data"] is not None for call in tools.search_calls)
        assert all(call["message_data"].group_id == snapshot.group_id for call in tools.search_calls)

        second_payload = bot.model_api.calls[1]["payload"]
        assert second_payload["messages"][-3]["role"] == "assistant"
        assert second_payload["messages"][-3]["tool_calls"] == snapshot.tool_call_message["tool_calls"]
        assert [message["role"] for message in second_payload["messages"][-2:]] == ["tool", "tool"]
        assert [message["tool_call_id"] for message in second_payload["messages"][-2:]] == [
            call["id"] for call in snapshot.tool_call_message["tool_calls"]
        ]

        expected_texts = _expected_speak_texts(snapshot)
        sent = bot.send_client.calls_named("send_group_msg")
        assert len(sent) == len(expected_texts)
        assert all(call["group_id"] == snapshot.group_id for call in sent)
        for expected, call in zip(expected_texts, sent, strict=True):
            assert expected in call["message"]
        assert "模型返回无法解析的格式" not in bot.send_client.sent_text
        assert not bot.send_client.calls_named("send_group_merge_text")

        stored_context = private_context.chat_context.to_history_dicts()
        assert stored_context[-1]["role"] == "assistant"
        assert stored_context[-1]["content"] == snapshot.final_action_message["content"]
        assert [message["role"] for message in stored_context[-5:-1]] == [
            "user",
            "assistant",
            "tool",
            "tool",
        ]
        assert bot.db.params_of("INSERT INTO token_statistics")
        token_params = bot.db.params_of("INSERT INTO token_statistics")
        assert token_params, "token 用量未落库"
        _user, _group, _model, prompt_tokens, completion_tokens, cache_hit_tokens = token_params[0]
        assert (prompt_tokens, completion_tokens, cache_hit_tokens) == (22, 14, 0)
    finally:
        log_shared_contexts(bot)
        await bot.shutdown()
