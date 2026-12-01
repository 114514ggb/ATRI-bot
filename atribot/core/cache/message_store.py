"""消息落库：父行即时写 + 消息正文批量缓冲写

写入被拆成两条路径：

1. **urgent（立即写）**：``users`` / ``user_group`` 这类「后面马上要用」的行。
   ``message`` 表对它们有外键，``get_user_info`` 等工具也会直接查询，所以第一次
   见到就 ``await`` 写库；再用 ``_seen_*`` 做进程内去重，避免同一个人/群反复 upsert。
2. **deferred（批量写）**：``message`` 正文。进有界队列，由单 worker 攒批后一次
   ``executemany`` 写入。队列满时**直接丢弃并计数**，绝不无限膨胀。

生命周期：``initialize()`` 启动 worker；``BotFramework.shutdown()`` 先停适配器与 EventBus，
再由容器逆序调用 ``cleanup()``（此时已无新消息进来），把队列残余全部冲掉才轮到
数据库关池。worker 不能挂在
``BotFramework.create_background_task`` 上——那批任务会先于 ``container.shutdown()``
被取消，尾部数据会直接丢失。
"""
import asyncio
import time
from collections import OrderedDict
from dataclasses import dataclass
from logging import Logger
from typing import Sequence

from atribot.core.db.async_postgresql import AsyncPostgreSQL
from atribot.core.service_container import ServiceBase, container
from atribot.core.type.bot_types import atriMessageEvent
from atribot.core.type.onebot_event_types import MessageEvent, PostType

BATCH_SIZE = 50
"""攒够多少条消息就立刻写库"""

FLUSH_INTERVAL = 2.0
"""没攒够一批时，最长等待多少秒也要写一次"""

MAX_PENDING = 2000
"""待写入队列上限，超出直接丢弃（防止内存无限膨胀）"""

MAX_SEEN = 100
"""``_seen_groups`` / ``_seen_users`` 去重表上限"""

CLOSE_TIMEOUT = 10.0
"""关闭时等待 worker 冲完队列的上限"""

DROP_WARN_INTERVAL = 60.0
"""队列满丢弃的告警间隔，避免刷屏"""

_INSERT_MESSAGE = """
INSERT INTO message (message_id, user_id, group_id, time, message_content)
VALUES ($1, $2, $3, $4, $5)
"""


@dataclass(slots=True)
class _Record:
    """一条待写入的 message 行"""

    message_id: int
    user_id: int | None
    group_id: int | None
    time: int
    content: str


class MessageStore(ServiceBase):
    """消息落库缓冲器（容器服务名 ``MessageStore``）

    单一入口 ``store``，三个调用点共用同一份缓冲区：
    - EventBus 监听器（priority=101，先于聊天路由）
    - ``MessageQueue`` 满时的溢出处理器
    - 白名单中间件里「不在白名单也要存」的直调入口
    """

    @classmethod
    def factory(cls, database: AsyncPostgreSQL) -> MessageStore:
        """容器注入入口：只解析数据库依赖，其余参数保留默认值"""
        return cls(database)

    def __init__(
        self,
        database: AsyncPostgreSQL,
        *,
        batch_size: int = BATCH_SIZE,
        flush_interval: float = FLUSH_INTERVAL,
        max_pending: int = MAX_PENDING,
        max_seen: int = MAX_SEEN,
    ) -> None:
        self._db = database
        self._batch_size = max(1, batch_size)
        self._flush_interval = max(0.1, flush_interval)
        self._max_pending = max(1, max_pending)
        self._max_seen = max(1, max_seen)

        self._queue: asyncio.Queue[_Record] = asyncio.Queue(self._max_pending)
        self._wake = asyncio.Event()
        """提醒 worker 立刻冲刷"""
        self._flush_lock = asyncio.Lock()
        """保证同一时刻只有一处从队列取数据,flush_now 才能「返回即写完」"""
        self._task: asyncio.Task[None] | None = None
        self._closing = False
        self._last_drop_warn = 0.0

        self._seen_groups: OrderedDict[int, None] = OrderedDict()
        """已确认存在的群"""
        self._seen_users: OrderedDict[int, None] = OrderedDict()
        """已确认存在的用户"""

        self._log: Logger = container.get_by_type(Logger).getChild("MessageStore")

        self.written = 0
        """成功写入的消息条数"""
        self.failed = 0
        """写入失败（逐条降级后仍失败）的条数"""
        self.dropped_full = 0
        """因缓冲区满被丢弃的条数"""
        self.dropped_no_parent = 0
        """因 users / user_group 写失败被跳过的条数"""
        self.dropped_closing = 0
        """关机已开始后不再接收的条数"""
        self.parent_failures = 0
        """父行写入失败次数"""
        self.flushes = 0
        """成功批量写入的批次数"""

    async def initialize(self) -> None:
        self._task = asyncio.create_task(self._worker(), name="MessageStore.worker")

    async def cleanup(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._wake.set()

        task, self._task = self._task, None
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=CLOSE_TIMEOUT)
            except (TimeoutError, asyncio.CancelledError):
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        await self._flush_pending()
        self._log.debug("消息落库缓冲已关闭: %s", self.stats())

    async def store(self, msg: atriMessageEvent) -> None:
        """存储一条消息

        父行（``users`` / ``user_group``）立即写；``message`` 正文进批量队列。
        """
        if self._closing:
            self.dropped_closing += 1
            return

        ev: MessageEvent = msg.event
        is_message = ev.post_type in (PostType.MESSAGE, PostType.MESSAGE_SENT)

        ok = await self._ensure_parents(
            group_id=msg.group_id,
            user_id=msg.user_id if is_message else None,
            ev=ev,
        )
        if not ok:
            self.dropped_no_parent += 1
            return
        if not is_message:
            return

        self._enqueue(
            _Record(
                message_id=ev.message_id,
                user_id=msg.user_id,
                group_id=msg.group_id,
                time=ev.time,
                content=ev.cq_code,
            )
        )

    async def flush_now(self) -> None:
        """立即把缓冲区写完"""
        await self._flush_pending()

    async def _ensure_parents(
        self,
        *,
        group_id: int | None,
        user_id: int | None,
        ev: MessageEvent,
    ) -> bool:
        """确保 ``user_group`` / ``users`` 中已有对应行

        Returns:
            True 表示父行已就绪（或无需写入），False 表示写入失败
        """
        need_group = bool(group_id) and not self._seen(self._seen_groups, group_id)
        need_user = bool(user_id) and not self._seen(self._seen_users, user_id)
        if not need_group and not need_user:
            return True

        group_name = (ev.primeval.get("group_name") or "[unknown]") if need_group else ""
        nickname = (ev.sender or {}).get("nickname", "") if need_user else ""

        try:
            async with self._db as db:
                if need_group and group_id:
                    await db.add_group(group_id=group_id, group_name=group_name)
                    self._remember(self._seen_groups, group_id)
                    
                if need_user and user_id:
                    await db.add_user(user_id=user_id, nickname=nickname)
                    self._remember(self._seen_users, user_id)
                    
        except Exception as e:
            self.parent_failures += 1
            self._log.warning(
                "父行写入失败(group=%s, user=%s)，本条消息跳过: %s", group_id, user_id, e
            )
            return False

        return True

    @staticmethod
    def _seen(table: OrderedDict[int, None], key: int) -> bool:
        """查表命中则刷新 LRU 位置"""
        if key in table:
            table.move_to_end(key)
            return True
        return False

    def _remember(self, table: OrderedDict[int, None], key: int) -> None:
        """登记并维持 LRU 上限"""
        table[key] = None
        table.move_to_end(key)
        while len(table) > self._max_seen:
            table.popitem(last=False)

    def _enqueue(self, record: _Record) -> bool:
        """非阻塞入队；满则丢弃并计数"""
        try:
            self._queue.put_nowait(record)
        except asyncio.QueueFull:
            self.dropped_full += 1
            self._warn_drop()
            return False

        if self._queue.qsize() >= self._batch_size:
            self._wake.set()
        return True

    def _warn_drop(self) -> None:
        now = time.monotonic()
        if now - self._last_drop_warn < DROP_WARN_INTERVAL:
            return
        self._last_drop_warn = now
        self._log.warning(
            "消息落库队列已满（上限 %d),累计丢弃 %d 条",
            self._max_pending,
            self.dropped_full,
        )

    async def _worker(self) -> None:
        while True:
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self._flush_interval)
            except TimeoutError:
                pass
            self._wake.clear()

            try:
                await self._flush_pending()
            except Exception:  # 兜底：worker 不能因写库异常退出
                self._log.exception("消息落库 worker 异常（已忽略，继续运行）")

            if self._closing and self._queue.empty():
                return

    async def _flush_pending(self) -> None:
        """把队列里现存的消息全部写完（按 batch_size 分批）"""
        async with self._flush_lock:
            while not self._queue.empty():
                batch: list[_Record] = []
                while len(batch) < self._batch_size:
                    try:
                        batch.append(self._queue.get_nowait())
                    except asyncio.QueueEmpty:
                        break
                await self._write(batch)

    async def _write(self, batch: Sequence[_Record]) -> None:
        if not batch:
            return
        rows = [(r.message_id, r.user_id, r.group_id, r.time, r.content) for r in batch]
        try:
            async with self._db as db:  # executemany 依赖 ContextVar 里的连接
                await db.executemany_with_pool(_INSERT_MESSAGE, rows)
        except Exception as e:
            self._log.warning("批量写入 %d 条消息失败，降级逐条写入: %s", len(rows), e)
            await self._write_each(batch)
            return
        self.written += len(rows)
        self.flushes += 1

    async def _write_each(self, batch: Sequence[_Record]) -> None:
        """整批失败后的兜底：逐条写，单条失败不影响其它"""
        for record in batch:
            try:
                async with self._db as db:
                    await db.add_message(
                        message_id=record.message_id,
                        user_id=record.user_id,
                        group_id=record.group_id,
                        timestamp=record.time,
                        content=record.content,
                    )
                self.written += 1
            except Exception as e:
                self.failed += 1
                self._log.warning("消息落库失败(message_id=%s): %s", record.message_id, e)

    def stats(self) -> dict[str, int]:
        """缓冲区运行指标快照"""
        return {
            "pending": self._queue.qsize(),
            "max_pending": self._max_pending,
            "written": self.written,
            "failed": self.failed,
            "dropped_full": self.dropped_full,
            "dropped_no_parent": self.dropped_no_parent,
            "dropped_closing": self.dropped_closing,
            "parent_failures": self.parent_failures,
            "flushes": self.flushes,
            "seen_groups": len(self._seen_groups),
            "seen_users": len(self._seen_users),
        }
