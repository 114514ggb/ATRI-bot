"""入站事件泵

    reader 协程 ──submit()──> [队列] ──> worker 协程 ──await──> sink()

三条不变式：

1. **reader 只投递**：读取循环解析完帧后必须同步 ``submit()``，绝不 ``await`` 业务；
2. **submit 永不阻塞**：内部只用 ``put_nowait``，队列满时丢弃并计数；
3. **单 worker 保序**：同一连接内事件按投递顺序处理，避免消息乱序。
"""
import asyncio
import logging
from collections.abc import Awaitable, Callable
from logging import Logger
from typing import Any

HIGH_WATERMARK = 500
"""队列深度达到该值时打一次告警，用于发现消费侧被拖慢"""


class InboundPump:
    """单读者、单 worker 的入站事件泵

    Args:
        sink: 事件处理回调（通常是「反序列化 + 推入 MessageQueue」)可为 None
            可在运行期用 :meth:`set_sink` 替换。
        name: 任务名与日志标识。
        maxsize: 队列容量 0 表示无界。
        log: 日志器，缺省时使用 ``logging.getLogger(name)``
    """

    def __init__(
        self,
        sink: Callable[[Any], Awaitable[None]] | None = None,
        *,
        name: str = "InboundPump",
        maxsize: int = 0,
        log: Logger | None = None,
    ) -> None:
        self._sink = sink
        self._name = name
        self._log = log or logging.getLogger(name)
        self._queue: asyncio.Queue[Any] = asyncio.Queue(maxsize)
        self._task: asyncio.Task[None] | None = None
        self._stopped = False
        self._high_water_warned = False

        self.received = 0
        """累计投递数量"""
        self.processed = 0
        """累计成功处理数量"""
        self.errors = 0
        """sink 抛出异常的累计次数"""
        self.dropped_full = 0
        """队列满导致的丢弃数量"""
        self.dropped_no_sink = 0
        """未注册 sink 导致的丢弃数量"""
        self.dropped_stopped = 0
        """泵已停止后仍被投递（或被停止时仍在队列中）的数量"""

    def set_sink(self, sink: Callable[[Any], Awaitable[None]]) -> None:
        """注册/替换事件处理回调"""
        self._sink = sink

    def clear_sink(self) -> None:
        """移除事件处理回调"""
        self._sink = None

    def start(self) -> None:
        """启动 worker"""
        if self._task is not None and not self._task.done():
            return
        self._stopped = False
        self._high_water_warned = False
        self._task = asyncio.create_task(self._worker(), name=f"{self._name}.pump")

    async def stop(self) -> None:
        """取消 worker 并清空队列"""
        self._stopped = True
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                self._log.debug("停止入站泵时出现异常", exc_info=True)

        while not self._queue.empty():
            self._queue.get_nowait()
            self.dropped_stopped += 1

    def submit(self, item: Any) -> bool:
        """投递一条原始事件

        Returns:
            True 表示已入队 False 表示被丢弃
        """
        self.received += 1

        if self._stopped:
            self.dropped_stopped += 1
            return False

        if self._task is None or self._task.done():
            self.start()

        try:
            self._queue.put_nowait(item)
        except asyncio.QueueFull:
            self.dropped_full += 1
            self._log.warning(
                "入站队列已满(%d)，丢弃事件 (pump=%s, dropped=%d)",
                self._queue.maxsize,
                self._name,
                self.dropped_full,
            )
            return False

        depth = self._queue.qsize()
        if depth >= HIGH_WATERMARK and not self._high_water_warned:
            self._high_water_warned = True
            self._log.warning(
                "入站队列积压 %d 条(pump=%s)消费侧可能被拖慢",
                depth,
                self._name,
            )
        return True

    def stats(self) -> dict[str, Any]:
        return {
            "pump": self._name,
            "depth": self._queue.qsize(),
            "maxsize": self._queue.maxsize,
            "received": self.received,
            "processed": self.processed,
            "errors": self.errors,
            "dropped_full": self.dropped_full,
            "dropped_no_sink": self.dropped_no_sink,
            "dropped_stopped": self.dropped_stopped,
        }

    async def _worker(self) -> None:
        """串行消费队列，逐条隔离异常"""
        while True:
            item = await self._queue.get()
            sink = self._sink
            if sink is None:
                self.dropped_no_sink += 1
                continue
            try:
                await sink(item)
            except asyncio.CancelledError:
                raise
            except Exception:
                self.errors += 1
                self._log.exception("入站事件处理失败 (pump=%s)", self._name)
            else:
                self.processed += 1
