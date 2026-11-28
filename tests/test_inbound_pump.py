"""InboundPump 单元测试：保序、异常隔离、不阻塞投递、丢弃计数"""

import asyncio

from atribot.core.platform.inbound import InboundPump


async def _wait_until(predicate, timeout: float = 2.0) -> None:  # type: ignore[no-untyped-def]
    """轮询等待条件成立（避免固定 sleep 造成不稳定）"""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("等待条件超时")
        await asyncio.sleep(0.01)


async def test_submit_preserves_order() -> None:
    seen: list[int] = []
    gate = asyncio.Event()

    async def sink(item: int) -> None:
        await gate.wait()
        seen.append(item)

    pump = InboundPump(sink=sink, name="test.order")
    pump.start()
    try:
        for i in range(5):
            assert pump.submit(i) is True
        gate.set()
        await _wait_until(lambda: len(seen) == 5)
        assert seen == [0, 1, 2, 3, 4]
        assert pump.stats()["processed"] == 5
    finally:
        await pump.stop()


async def test_sink_exception_is_isolated() -> None:
    seen: list[int] = []

    async def sink(item: int) -> None:
        if item == 1:
            raise RuntimeError("boom")
        seen.append(item)

    pump = InboundPump(sink=sink, name="test.errors")
    pump.start()
    try:
        for i in range(3):
            pump.submit(i)
        await _wait_until(lambda: len(seen) == 2)
        assert seen == [0, 2]
        assert pump.stats()["errors"] == 1
    finally:
        await pump.stop()


async def test_submit_never_blocks_on_slow_sink() -> None:
    gate = asyncio.Event()

    async def sink(item: int) -> None:
        await gate.wait()

    pump = InboundPump(sink=sink, name="test.nonblocking")
    pump.start()
    try:
        pump.submit(0)
        await asyncio.sleep(0)  # 让 worker 取走第一项并卡在 sink 里
        loop = asyncio.get_running_loop()
        begin = loop.time()
        for i in range(100):
            pump.submit(i)
        elapsed = loop.time() - begin
        assert elapsed < 0.2
    finally:
        gate.set()
        await pump.stop()


async def test_bounded_queue_drops_when_full() -> None:
    gate = asyncio.Event()
    seen: list[int] = []

    async def sink(item: int) -> None:
        await gate.wait()
        seen.append(item)

    pump = InboundPump(sink=sink, name="test.bounded", maxsize=1)
    pump.start()
    try:
        assert pump.submit(0) is True
        await asyncio.sleep(0)  # worker 取走 0，队列空出
        assert pump.submit(1) is True  # 占满队列
        assert pump.submit(2) is False  # 队满被丢弃
        gate.set()
        await _wait_until(lambda: len(seen) == 2)
        assert seen == [0, 1]
        assert pump.stats()["dropped_full"] == 1
    finally:
        gate.set()
        await pump.stop()


async def test_events_without_sink_are_counted() -> None:
    pump = InboundPump(name="test.nosink")
    pump.start()
    try:
        pump.submit({"post_type": "message"})
        await _wait_until(lambda: pump.stats()["dropped_no_sink"] == 1)
    finally:
        await pump.stop()


async def test_stop_rejects_later_submits() -> None:
    async def sink(item: int) -> None:
        pass

    pump = InboundPump(sink=sink, name="test.stopped")
    pump.start()
    await pump.stop()

    assert pump.submit(1) is False
    assert pump.stats()["dropped_stopped"] >= 1
