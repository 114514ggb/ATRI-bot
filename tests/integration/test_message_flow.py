"""消息链路冒烟：落库 / 白名单 / 队列溢出 / @ 命令路由"""

from __future__ import annotations

import pytest

from atribot.core.platform.message_queue import MessageQueue
from tests.support.bot_env import BotEnv
from tests.support.fakes import FakeDB

pytestmark = pytest.mark.integration


def _message_rows(db: FakeDB) -> list[tuple[object, ...]]:
    """摊平 INSERT INTO message 的参数（兼容批量 executemany 与逐条降级两种写法）"""
    rows: list[tuple[object, ...]] = []
    for _sql, payload in db.sql_calls("INSERT INTO message"):
        if payload and isinstance(payload[0], (tuple, list)):
            rows.extend(tuple(row) for row in payload)
        elif payload:
            rows.append(tuple(payload))
    return rows


async def test_group_message_persisted(bot: BotEnv) -> None:
    """白名单群消息：users / user_group / message 三张表都要落库"""
    assert await bot.inject_group(group_id=1001, user_id=5001, text="早上好", message_id=101)
    await bot.settle()

    rows = _message_rows(bot.db)
    assert rows, "群消息未写入 message 表"
    message_id, user_id, group_id, _timestamp, content = rows[0]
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

    assert _message_rows(bot.db), "白名单外的消息也应先落库"
    assert bot.model_api.calls == [], "白名单外的群不应触发 LLM"
    loaded = bot.chat_manager.group_dict.get(9999)
    assert not loaded or not loaded.messages, "白名单外的群不应记录聊天上下文"


async def test_queue_overflow_falls_back_to_storage(bot: BotEnv) -> None:
    """队列满时 message 类事件走溢出处理器落库，并累计计数"""
    from atribot.core.cache.message_store import MessageStore
    from atribot.core.service_container import container

    store = container.get_by_type(MessageStore)
    queue = MessageQueue(maxsize=2)
    queue.set_overflow_handler(store.store)

    envelopes = [
        await bot.build_group_envelope(group_id=1002, user_id=5003, text=f"溢出{i}", message_id=200 + i)
        for i in range(3)
    ]

    bot.db.clear()
    results = [await queue.push(envelope) for envelope in envelopes]
    await store.flush_now()

    assert results == [True, True, False], "前两条入队、第三条应因队满失败"
    assert queue.overflow_count == 1
    assert queue.dropped_count == 0

    rows = _message_rows(bot.db)
    assert rows, "溢出消息应被落库"
    assert rows[0][0] == 202


async def test_shutdown_stops_platform_before_flushing_store(
    bot: BotEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """关机顺序：先停适配器/EventBus，再让 MessageStore 把缓冲冲掉"""
    from atribot.core.cache.message_store import MessageStore
    from atribot.core.service_container import container

    store = container.get_by_type(MessageStore)
    calls: list[str] = []

    original_stop_all = bot.platform_manager.stop_all

    async def spy_stop_all() -> None:
        calls.append("stop_all")
        await original_stop_all()

    async def fake_container_shutdown() -> None:
        calls.append("container")
        # 模拟容器逆序清理：MessageStore 先于数据库关池
        await store.cleanup()

    monkeypatch.setattr(bot.platform_manager, "stop_all", spy_stop_all)
    monkeypatch.setattr(container, "shutdown", fake_container_shutdown)

    bot.db.clear()
    await store.store(await bot.build_group_envelope(group_id=1007, user_id=5007, message_id=401))
    assert store.stats()["pending"] >= 1, "消息应先留在缓冲区里"

    await bot.framework.shutdown()

    assert calls == ["stop_all", "container"], "必须先停适配器再冲尾"
    assert store.stats()["pending"] == 0
    assert [row[0] for row in _message_rows(bot.db)] == [401]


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
