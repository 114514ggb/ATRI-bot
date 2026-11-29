"""消息链路冒烟：落库 / 白名单 / 队列溢出 / @ 命令路由"""

from __future__ import annotations

import pytest

from atribot.core.platform.message_queue import MessageQueue
from tests.support.bot_env import BotEnv

pytestmark = pytest.mark.integration


async def test_group_message_persisted(bot: BotEnv) -> None:
    """白名单群消息：users / user_group / message 三张表都要落库"""
    assert await bot.inject_group(group_id=1001, user_id=5001, text="早上好", message_id=101)
    await bot.settle()

    message_params = bot.db.params_of("INSERT INTO message")
    assert message_params, "群消息未写入 message 表"
    message_id, user_id, group_id, _timestamp, content = message_params[0]
    assert message_id == 101
    assert user_id == 5001
    assert group_id == 1001
    assert "早上好" in str(content)

    assert bot.db.params_of("INSERT INTO users"), "发送者未写入 users 表"
    assert bot.db.params_of("INSERT INTO user_group"), "群未写入 user_group 表"


async def test_non_whitelisted_group_stored_but_not_chatted(bot: BotEnv) -> None:
    """白名单外的群：消息先落库，但不进 EventBus 后续处理（不记入上下文、不触发 LLM）"""
    assert await bot.inject_group(group_id=9999, user_id=5002, text="悄悄话", message_id=102)
    await bot.settle()

    assert bot.db.params_of("INSERT INTO message"), "白名单外的消息也应先落库"
    assert bot.model_api.calls == [], "白名单外的群不应触发 LLM"
    loaded = bot.chat_manager.group_dict.get(9999)
    assert not loaded or not loaded.messages, "白名单外的群不应记录聊天上下文"


async def test_queue_overflow_falls_back_to_storage(bot: BotEnv) -> None:
    """队列满时 message 类事件走溢出处理器落库，并累计计数"""
    # message_store 在导入时即绑定数据库实例，必须等 bot 启动（FakeDB 已注册）后再导入
    from atribot.core.cache.message_store import store_message_to_db

    queue = MessageQueue(maxsize=2)
    queue.set_overflow_handler(store_message_to_db)

    envelopes = [
        await bot.build_group_envelope(group_id=1002, user_id=5003, text=f"溢出{i}", message_id=200 + i)
        for i in range(3)
    ]

    bot.db.clear()
    results = [await queue.push(envelope) for envelope in envelopes]

    assert results == [True, True, False], "前两条入队、第三条应因队满失败"
    assert queue.overflow_count == 1
    assert queue.dropped_count == 0
    assert bot.db.params_of("INSERT INTO message"), "溢出消息应被落库"
    assert bot.db.params_of("INSERT INTO message")[0][0] == 202


async def test_at_command_routed_before_chat(bot: BotEnv) -> None:
    """@bot /cmd 由命令路由处理并中断传播，不会进入 LLM 聊天"""
    received: list[tuple[str, int]] = []

    @bot.command_system.register_command(
        name="ping",
        description="集成测试命令",
        authority_level=1,
    )
    async def _ping(message_data: object) -> None:
        received.append((message_data.event.pure_text, message_data.user_id))
        await message_data.send_client.send_group_msg(message_data.group_id, "pong")

    assert await bot.inject_command(group_id=1001, user_id=5004, text="/ping", message_id=301)
    await bot.settle()

    assert received == [("/ping", 5004)], "命令处理器未被调用"
    assert "pong" in bot.send_client.sent_text, "命令回复未发出"
    assert bot.model_api.calls == [], "命令消息不应进入聊天链路"
