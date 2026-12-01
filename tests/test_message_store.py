"""MessageStore 批量落库缓冲区单元测试

覆盖：满批触发 / 定时触发 / 队列满丢弃计数 / 父行去重 / cleanup 冲尾 / 批量失败降级
"""

from __future__ import annotations

from typing import Any

from atribot.core.cache.message_store import MessageStore
from atribot.core.type.bot_types import MessageEventEnvelope
from atribot.core.type.onebot_event_types import OneBotEvent
from tests.support import events as ev_builder
from tests.support.fakes import FakeDB
from tests.support.helpers import wait_until


def _envelope(group_id: int, user_id: int, message_id: int, text: str = "你好") -> MessageEventEnvelope:
    """构造一条群消息信封（走真实事件解析）"""
    primeval = ev_builder.group_message(
        group_id=group_id, user_id=user_id, message_id=message_id, text=text
    )
    return MessageEventEnvelope(
        event=OneBotEvent.from_dict(primeval),
        send_client=None,  # type: ignore[arg-type]
        source="test",
    )


def _message_rows(db: FakeDB) -> list[tuple[Any, ...]]:
    """摊平 INSERT INTO message 的参数（兼容批量与逐条两种写法）"""
    rows: list[tuple[Any, ...]] = []
    for _sql, payload in db.sql_calls("INSERT INTO message"):
        if payload and isinstance(payload[0], (tuple, list)):
            rows.extend(tuple(row) for row in payload)
        elif payload:
            rows.append(tuple(payload))
    return rows


async def test_batch_flush_when_batch_full() -> None:
    """攒够 batch_size 条立即一次 executemany 写出"""
    db = FakeDB()
    store = MessageStore(db, batch_size=2, flush_interval=60.0)  # type: ignore[arg-type]
    await store.initialize()
    try:
        await store.store(_envelope(1001, 5001, 1))
        await store.store(_envelope(1001, 5001, 2))

        await wait_until(lambda: store.written == 2, timeout=2.0, message="满批未触发写入")
        assert store.flushes == 1, "两条消息应合并成一次批量写入"
        assert [row[0] for row in _message_rows(db)] == [1, 2]
    finally:
        await store.cleanup()


async def test_flush_on_interval() -> None:
    """没攒够一批时，到 flush_interval 也要写一次"""
    db = FakeDB()
    store = MessageStore(db, batch_size=1000, flush_interval=0.05)  # type: ignore[arg-type]
    await store.initialize()
    try:
        await store.store(_envelope(1002, 5002, 10))
        await wait_until(lambda: store.written == 1, timeout=2.0, message="定时冲刷未生效")
        assert store.stats()["pending"] == 0
    finally:
        await store.cleanup()


async def test_queue_full_drops_and_counts() -> None:
    """缓冲区有上限：满了直接丢弃并计数，绝不无限膨胀"""
    db = FakeDB()
    store = MessageStore(
        db,  # type: ignore[arg-type]
        batch_size=1000,
        flush_interval=60.0,
        max_pending=2,
    )
    await store.initialize()
    try:
        for message_id in range(1, 4):
            await store.store(_envelope(1003, 5003, message_id))

        assert store.dropped_full == 1, "超出上限的消息应被丢弃"
        assert store.stats()["pending"] == 2
        assert store.stats()["max_pending"] == 2
    finally:
        await store.cleanup()

    # cleanup 会把剩下的两条冲出去
    assert store.written == 2
    assert [row[0] for row in _message_rows(db)] == [1, 2]


async def test_parent_rows_written_once() -> None:
    """users / user_group 走「首次见到立即写 + LRU 去重」，不会每条消息都 upsert"""
    db = FakeDB()
    store = MessageStore(db, batch_size=10, flush_interval=60.0)  # type: ignore[arg-type]
    await store.initialize()
    try:
        await store.store(_envelope(1004, 5004, 1))
        await store.store(_envelope(1004, 5004, 2))

        assert len(db.params_of("INSERT INTO user_group")) == 1, "同一个群只应写一次"
        assert len(db.params_of("INSERT INTO users")) == 1, "同一个用户只应写一次"
    finally:
        await store.cleanup()


async def test_cleanup_flushes_remaining() -> None:
    """关机时队列里剩下的消息必须写完"""
    db = FakeDB()
    store = MessageStore(db, batch_size=1000, flush_interval=60.0)  # type: ignore[arg-type]
    await store.initialize()

    await store.store(_envelope(1005, 5005, 7))
    assert store.stats()["pending"] == 1

    await store.cleanup()

    assert store.stats()["pending"] == 0
    assert [row[0] for row in _message_rows(db)] == [7]


class _FailingBatchDB(FakeDB):
    """批量写入必然失败的假库，用于验证降级逐条写"""

    async def executemany_with_pool(self, query: str, args_list: Any) -> None:
        raise RuntimeError("batch failed")


async def test_batch_failure_degrades_to_single_rows() -> None:
    """整批失败时降级逐条写，单条失败不影响其它"""
    db = _FailingBatchDB()
    store = MessageStore(db, batch_size=2, flush_interval=60.0)  # type: ignore[arg-type]
    await store.initialize()
    try:
        await store.store(_envelope(1006, 5006, 11))
        await store.store(_envelope(1006, 5006, 12))

        await wait_until(lambda: store.written == 2, timeout=2.0, message="降级逐条写未生效")
        assert store.failed == 0
        assert store.flushes == 0, "批量路径失败时不应计成功批次"
        assert [row[0] for row in _message_rows(db)] == [11, 12]
    finally:
        await store.cleanup()
