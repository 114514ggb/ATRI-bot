"""OneBot WS 连接的收发解耦回归测试

核心用例：sink 内部等待 echo 回包时必须能拿到回包（不能与读取循环互相等待）。
"""

import asyncio
import json
import logging
from collections.abc import Callable

import pytest

from atribot.core.platform.onebot.connection import OneBotWSClient

LOG = logging.getLogger("tests.onebot_connection")


async def _wait_until(predicate: Callable[[], bool], timeout: float = 2.0) -> None:
    """轮询等待条件成立（避免固定 sleep 造成不稳定）"""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("等待条件超时")
        await asyncio.sleep(0.01)


class FakeWebSocket:
    """最小双工假 socket：send 时自动回一条 echo 响应"""

    def __init__(self) -> None:
        self.incoming: asyncio.Queue[str] = asyncio.Queue()
        self.sent: list[dict] = []
        self.open = True
        self.closed = False

    async def recv(self) -> str:
        return await self.incoming.get()

    async def send(self, payload: str) -> None:
        data = json.loads(payload)
        self.sent.append(data)
        echo = data.get("echo")
        if echo:
            self.incoming.put_nowait(
                json.dumps({"status": "ok", "retcode": 0, "data": {"id": "fwd"}, "echo": echo})
            )

    async def close(self) -> None:
        self.open = False
        self.closed = True


def _make_client() -> OneBotWSClient:
    return OneBotWSClient(url="127.0.0.1:1", log=LOG)


async def test_sink_can_await_echo_without_deadlock() -> None:
    """sink 里调用 API 等待 echo，不应与读取循环死锁"""
    client = _make_client()
    ws = FakeWebSocket()
    client.websocket = ws
    client._running = True

    handled: list[tuple[dict, dict | None]] = []
    done = asyncio.Event()

    async def sink(data: dict) -> None:
        resp = await client.send({"action": "get_forward_msg", "params": {}}, with_echo=True)
        handled.append((data, resp))
        done.set()

    client.set_event_sink(sink)
    client._pump.start()
    receive_task = asyncio.create_task(client._receive_messages())
    client._tasks = [receive_task]

    try:
        ws.incoming.put_nowait(json.dumps({"post_type": "message", "message_id": 1}))
        await asyncio.wait_for(done.wait(), timeout=3.0)

        assert handled[0][0]["message_id"] == 1
        assert handled[0][1] is not None
        assert handled[0][1]["status"] == "ok"
    finally:
        await client.close()


async def test_echo_frame_is_not_delivered_to_sink() -> None:
    client = _make_client()
    received: list[dict] = []

    async def sink(data: dict) -> None:
        received.append(data)

    client.set_event_sink(sink)
    client._pump.start()
    try:
        client._handle_frame(json.dumps({"echo": "unknown", "status": "ok"}))
        client._handle_frame(json.dumps({"post_type": "message", "message_id": 7}))
        await _wait_until(lambda: bool(received))
        assert received == [{"post_type": "message", "message_id": 7}]
    finally:
        await client._pump.stop()


async def test_events_preserve_submit_order() -> None:
    client = _make_client()
    received: list[int] = []

    async def sink(data: dict) -> None:
        await asyncio.sleep(0)
        received.append(data["message_id"])

    client.set_event_sink(sink)
    client._pump.start()
    try:
        for i in range(5):
            client._handle_frame(json.dumps({"post_type": "message", "message_id": i}))

        await _wait_until(lambda: len(received) == 5)
        assert received == [0, 1, 2, 3, 4]
    finally:
        await client._pump.stop()


async def test_send_without_connection_raises_immediately() -> None:
    client = _make_client()
    with pytest.raises(ConnectionError):
        await client.send({"action": "get_status"}, with_echo=True)
