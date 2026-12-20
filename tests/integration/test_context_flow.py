"""上下文链路冒烟：中间件注入 / chat_context 存取往返"""

from __future__ import annotations

import json

import pytest

from tests.support.bot_env import BotEnv

pytestmark = pytest.mark.integration


async def test_context_loader_injects_group_context(bot: BotEnv) -> None:
    """白名单群消息经中间件后加载上下文，并把原始消息记进 GroupContext"""
    assert await bot.inject_group(group_id=1001, user_id=5001, text="群里随便聊聊", message_id=701)
    await bot.settle()

    assert 1001 in bot.chat_manager.group_dict, "ChatManager 未加载群上下文"
    group_context = bot.chat_manager.group_dict[1001]
    assert len(group_context.messages) == 1, "消息未被记录进 GroupContext"

    stored_event = next(iter(group_context.messages))
    assert stored_event.message_id == 701
    assert stored_event.pure_text == "群里随便聊聊"


async def test_group_context_save_and_reload(bot: BotEnv) -> None:
    """写入 chat_context 后，能从库里恢复出同样的消息与人设"""
    lifecycle = bot.chat_manager.lifecycle_manager
    stored_messages = [
        {"role": "user", "content": "恢复的消息"},
        {"role": "assistant", "content": "恢复的回复"},
    ]

    saved = await lifecycle.save_group_context(
        group_id=1001,
        context_data=stored_messages,
        total_tokens=42,
        play_role="none",
    )
    assert saved is True

    upserts = bot.db.params_of("INSERT INTO chat_context")
    assert upserts, "chat_context 未写入"
    _group_id, raw_context, total_tokens, play_role = upserts[0]
    assert json.loads(raw_context) == stored_messages
    assert total_tokens == 42
    assert play_role == "none"

    # 让查询返回刚写入的上下文，模拟进程重启后的冷启动加载
    bot.db.scripted["SELECT context_data, play_role"] = (json.dumps(stored_messages), "none")
    bot.chat_manager.group_dict.clear()

    restored = await bot.chat_manager.get_group_context(1001)

    assert restored.chat_context.to_history_dicts() == stored_messages
    assert restored.chat_context.play_role == "none"


async def test_missing_context_starts_empty(bot: BotEnv) -> None:
    """库里没有上下文时，冷启动应得到空上下文而不是异常"""
    bot.chat_manager.group_dict.clear()
    context = await bot.chat_manager.get_group_context(1001)

    assert context.chat_context.to_history_dicts() == []


async def test_group_chat_restores_db_tokens_compresses_pre_request_and_calibrates(
    bot: BotEnv,
) -> None:
    """完整群聊链路：冷启动从数据库恢复 total_tokens，请求前超限自动总结，轮次结束后校准 total_tokens"""
    stored_messages = [
        {"role": "user", "content": "历史提问1"},
        {"role": "assistant", "content": "历史回答1"},
        {"role": "user", "content": "历史提问2"},
        {"role": "assistant", "content": "历史回答2"},
    ]
    bot.db.scripted["SELECT context_data, play_role, total_tokens"] = (
        json.dumps(stored_messages, ensure_ascii=False),
        "none",
        240_000,  # 超过 256k - 32k = 224k 安全水位，下一轮请求前应直接触发压缩
    )
    bot.chat_manager.group_dict.clear()
    bot.chat_manager.private_dict.clear()

    target_shared = await bot.group_chat.get_chat_context(group_id=1001, user_id=5001)
    assert target_shared.api_total_tokens == 240_000
    assert target_shared.get_reference_tokens() == 240_000
    assert target_shared.max_context_tokens == 262144
    assert target_shared.max_output_tokens == 32768

    summaries: list[str] = []

    async def fake_summarize(text: str) -> str:
        summaries.append(text)
        return "冷启动超预算自动总结"

    bot.group_chat.memory_system.summarize_context = fake_summarize  # type: ignore[attr-defined]

    event = await bot.build_group_envelope(
        group_id=1001, user_id=5001, text="触发本轮对话", at=True, message_id=950
    )
    await bot.group_chat.step(event=event, prompt="被@了请回复", group_id=1001)
    await bot.wait_sent()

    assert len(summaries) == 1
    sent_messages = bot.model_api.calls[-1]["payload"]["messages"]
    assert any(
        m.get("role") == "assistant" and m.get("content") == "冷启动超预算自动总结"
        for m in sent_messages
    )
    assert 0 < target_shared.get_reference_tokens() < 5000


async def test_chat_context_resolves_play_role_dynamically_from_play_role_list(
    bot: BotEnv,
) -> None:
    """ChatContext.play_role 仅存角色名，system 提示词按需从 ChatManager.play_role_list 动态获取"""
    bot.chat_manager.play_role_list["custom_test"] = "你是高性能测试机器人亚托莉v1"
    group_ctx = await bot.chat_manager.get_group_context(1001)
    await bot.chat_manager.set_group_role(1001, "custom_test")

    assert group_ctx.chat_context.play_role == "custom_test"
    openai_msgs = group_ctx.chat_context.to_openai_list()
    assert openai_msgs[0] == {"role": "system", "content": "你是高性能测试机器人亚托莉v1"}

    # 热更新 play_role_list 后，无需重建 ChatContext 即可拿到最新人设文本
    bot.chat_manager.play_role_list["custom_test"] = "你是高性能测试机器人亚托莉v2"
    assert group_ctx.chat_context.to_openai_list()[0] == {
        "role": "system",
        "content": "你是高性能测试机器人亚托莉v2",
    }
