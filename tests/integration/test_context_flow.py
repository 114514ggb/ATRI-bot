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

    assert restored.chat_context.messages == stored_messages
    assert restored.play_roles == "none"


async def test_missing_context_starts_empty(bot: BotEnv) -> None:
    """库里没有上下文时，冷启动应得到空上下文而不是异常"""
    bot.chat_manager.group_dict.clear()
    context = await bot.chat_manager.get_group_context(1001)

    assert context.chat_context.messages == []
