"""主题订阅中心：所有 WebSocket 连接共用，服务端用 ``publish(topic, data)`` 推送"""

from __future__ import annotations

import asyncio
import re
from typing import Any, Callable, Dict, List, Optional, Set

TOPIC_PATTERN = re.compile(r"^[a-z][a-z0-9_\-]{0,31}(\.[A-Za-z0-9_\-]{1,64}){0,3}$")
"""``logs``、``jobs``、``chat.<session>`` 这类主题名"""

MAX_SUBSCRIPTIONS = 32
QUEUE_SIZE = 256

SnapshotProvider = Callable[[], List[Any]]


def valid_topic(topic: Any) -> bool:
    return isinstance(topic, str) and bool(TOPIC_PATTERN.match(topic))


class Subscriber:
    """一条连接的订阅与待发队列；队列满时丢弃最旧的消息，慢客户端不拖住发布方"""

    def __init__(self) -> None:
        self.topics: Set[str] = set()
        self.queue: asyncio.Queue[dict] = asyncio.Queue(QUEUE_SIZE)
        self.dropped = 0

    def offer(self, message: dict) -> None:
        if self.queue.full():
            self.queue.get_nowait()
            self.dropped += 1
        self.queue.put_nowait(message)


class StreamHub:
    def __init__(self) -> None:
        self._subscribers: Set[Subscriber] = set()
        self._snapshots: Dict[str, SnapshotProvider] = {}
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def attach(self, subscriber: Subscriber) -> None:
        self._loop = asyncio.get_running_loop()
        self._subscribers.add(subscriber)

    def detach(self, subscriber: Subscriber) -> None:
        self._subscribers.discard(subscriber)

    @property
    def connection_count(self) -> int:
        return len(self._subscribers)

    def set_snapshot(self, topic: str, provider: SnapshotProvider) -> None:
        """订阅该主题时先推一次 ``snapshot``（如最近日志）"""
        self._snapshots[topic] = provider

    def snapshot(self, topic: str) -> Optional[List[Any]]:
        provider = self._snapshots.get(topic)
        return provider() if provider else None

    def publish(self, topic: str, data: Any) -> None:
        """可从任意线程调用；无人订阅时直接丢弃"""
        loop = self._loop
        if loop is None or loop.is_closed() or not self._subscribers:
            return
        message = {"type": "event", "topic": topic, "data": data}
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._deliver(topic, message)
        else:
            loop.call_soon_threadsafe(self._deliver, topic, message)

    def _deliver(self, topic: str, message: dict) -> None:
        for sub in list(self._subscribers):
            if topic in sub.topics:
                sub.offer(message)
