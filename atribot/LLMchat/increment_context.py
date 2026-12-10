"""用户级唯一增量上下文

把原先「每次 ``run()`` 临时创建、用完即丢」的增量上下文提升为挂在
:class:`~atribot.core.type.chat_types.PrivateContext` 上的长生命周期对象：

- 同一用户最多一个 :class:`IncrementContext`；
- 新用户消息到来时追加到同一个上下文，并取消正在运行的旧 run；
- 后台通知在运行中排队，等模型轮次之间 drain，不额外起内部思考；
- 只有最新 generation 的 run 才能提交长期上下文，避免重复。

本模块只负责上下文状态机，不依赖 ``chat.py``；具体的请求构建 / 提交 / 收尾
逻辑由 :class:`IncrementRunner` 提供。
"""
import asyncio
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Literal, Protocol

from atribot.core.type.llm_message_types import ChatMessageDict, ChatMessages
from atribot.LLMchat.media_capability import MediaCapability

if TYPE_CHECKING:
    from atribot.LLMchat.LLM_supervisor import (
        GenerationRequestSimplify,
        GenerationResponse,
    )

IncrementState = Literal["idle", "running", "interrupting", "closing", "closed"]
"""增量上下文状态"""

NotificationKind = Literal["user", "shell", "internal", "tool"]
"""通知来源类型"""

MessageRenderer = Callable[[MediaCapability], Awaitable[ChatMessageDict]]
"""按目标模型能力把原始内容渲染成一条消息（用于备用模型降级重渲染）"""


@dataclass(slots=True)
class Notification:
    """一条进入增量上下文的输入"""

    model_message: ChatMessageDict
    """真正发给模型的增量消息（按当前主模型能力渲染好的版本）"""

    commit_message: ChatMessageDict | None = None
    """完成后写回长期上下文的消息:None 表示不写入长期上下文"""

    kind: NotificationKind = "user"
    """来源类型"""

    notification_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    """通知唯一 id,用于 drain 去重"""

    created_at: float = field(default_factory=time.time)
    """创建时间(Unix 时间戳）"""

    priority: int = 0
    """优先级:0=普通；用户消息优先级更高"""

    interrupt: bool = False
    """是否允许中断当前 run。用户消息 True:shell/internal 默认 False"""

    metadata: dict[str, Any] = field(default_factory=dict)
    """附加数据(shell_id / record_id 等）"""

    build: MessageRenderer | None = field(default=None, repr=False)
    """按模型能力重渲染的工厂；None 时沿用 ``model_message``"""


class IncrementRunner(Protocol):
    """``IncrementContext`` 与具体聊天场景之间的适配器"""

    async def build_request(self, context: IncrementContext) -> GenerationRequestSimplify:
        """基于 ``context.model_messages`` 构建一次生成请求"""

    async def execute(self, request: GenerationRequestSimplify) -> GenerationResponse:
        """调用模型（含备用模型降级），返回最终响应"""

    async def commit(self, context: IncrementContext) -> None:
        """把 ``context.build_commit_messages()`` 写回长期上下文"""

    async def finalize(self, context: IncrementContext, response: GenerationResponse) -> None:
        """token 统计 / 上下文裁剪 / 输入状态复位等收尾"""

    async def on_error(self, context: IncrementContext, error: BaseException) -> None:
        """错误处理 / 用户提示"""


@dataclass(slots=True)
class IncrementContext:
    """用户级唯一增量上下文（进程内，不持久化）

    状态机::

        submit(user) -> running
        submit(user) while running -> interrupting -> cancel 旧 task -> running
        notify(shell/internal) while running -> pending（等 drain）
        notify(shell/internal) while idle -> 防抖后 running
    """

    model_messages: ChatMessages = field(default_factory=list)
    """真正发给模型的增量消息（完整提示词 / 多模态）"""

    commit_messages: ChatMessages = field(default_factory=list)
    """用户输入对应的精简消息（写回长期上下文）"""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    """保护 model_messages / commit_messages / task / generation / pending"""

    _submit_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    """串行化 submit:保证「取消旧 run -> 旧 run 退出 -> 追加新消息」顺序"""

    task: asyncio.Task[Any] | None = None
    """当前唯一的 run task"""

    generation: int = 0
    """代际计数；每次新输入 +1,旧 run 不能提交"""

    state: IncrementState = "idle"
    """当前状态"""

    pending: deque[Notification] = field(default_factory=deque)
    """运行中收到的异步通知，等待 drain"""

    last_input_at: float = 0.0
    """最后一次输入时间，用于防抖 / 归档"""

    created_at: float = field(default_factory=time.time)
    """创建时间"""

    notification_task: asyncio.Task[Any] | None = None
    """空闲态防抖通知 run 的 task"""

    stats: dict[str, int] = field(default_factory=dict)
    """调试统计:run 次数、取消次数、通知次数等"""

    notify_debounce_seconds: float = 0.5
    """空闲态通知防抖时间（秒）"""

    _commit_slots: list[tuple[ChatMessageDict, ChatMessageDict]] = field(
        default_factory=list, repr=False
    )
    """(model_message, commit_message) 配对，按 model_messages 原顺序重建提交列表"""

    _render_slots: list[tuple[ChatMessageDict, MessageRenderer]] = field(
        default_factory=list, repr=False
    )
    """(model_message, build) 配对，用于备用模型降级时重渲染"""

    _seen_notification_ids: set[str] = field(default_factory=set, repr=False)
    """已进入上下文的通知 id，避免重复 drain"""

    _last_runner: IncrementRunner | None = field(default=None, repr=False)
    """最近一次 run 的 runner，用于 pending 通知的续跑"""

    def __post_init__(self) -> None:
        if not self.last_input_at:
            self.last_input_at = self.created_at

    @property
    def is_idle(self) -> bool:
        """当前是否完全空闲（无 task / notification_task / pending）"""
        return (
            self.state == "idle"
            and self.task is None
            and self.notification_task is None
            and not self.pending
        )

    @property
    def is_closed(self) -> bool:
        return self.state in ("closing", "closed")

    def _bump(self, key: str, delta: int = 1) -> None:
        self.stats[key] = self.stats.get(key, 0) + delta

    async def submit(self, notification: Notification, runner: IncrementRunner) -> None:
        """提交一条会中断当前 run 的输入（用户消息）

        新消息会追加到同一个增量上下文；如果已有 run 在跑，取消它，
        等旧 task 退出后用同一份 ``model_messages`` 重新跑。
        """
        await self._feed(notification, runner, interrupt=True)

    async def notify(self, notification: Notification, runner: IncrementRunner) -> None:
        """提交一条不打断当前 run 的异步通知（Shell / 内部触发）

        - running / interrupting: 进入 pending，等模型轮次之间 drain；
        - idle: 防抖后启动一次通知 run。
        """
        await self._feed(notification, runner, interrupt=False)

    async def _feed(
        self,
        notification: Notification,
        runner: IncrementRunner,
        *,
        interrupt: bool,
    ) -> None:
        if self.is_closed:
            return

        if not interrupt:
            async with self.lock:
                if self.is_closed:
                    return
                if not self._accept_notification_locked(notification):
                    return
                self._last_runner = runner
                self._bump("notifies")
                if self.state in ("running", "interrupting"):
                    return
                self._schedule_notification_locked(runner)
            return

        # submit 串行化：保证旧 run 先退出（并保留其已完成消息），
        # 再把新用户消息追加到 model_messages 末尾，避免消息顺序错乱。
        async with self._submit_lock:
            generation = 0
            wait_task: asyncio.Task[Any] | None = None

            async with self.lock:
                if self.is_closed:
                    return
                if not self._claim_interrupt_locked(notification):
                    return
                self._last_runner = runner
                self.generation += 1
                generation = self.generation
                self._bump("submits")

                old_task = self.task
                if old_task is not None and not old_task.done():
                    self.state = "interrupting"
                    self._bump("cancels")
                    old_task.cancel()
                    wait_task = old_task
                # 用户消息优先于尚未触发的通知防抖任务
                if self.notification_task is not None and not self.notification_task.done():
                    self.notification_task.cancel()
                    self.notification_task = None

                if wait_task is None:
                    self._append_interrupt_locked(notification)
                    self.state = "running"
                    self.task = asyncio.get_running_loop().create_task(
                        self._run(runner, generation),
                        name=f"increment-run:{generation}",
                    )
                    return

            await self._await_task(wait_task)

            async with self.lock:
                if self.is_closed:
                    return
                self._append_interrupt_locked(notification)
                self.state = "running"
                self.task = asyncio.get_running_loop().create_task(
                    self._run(runner, generation),
                    name=f"increment-run:{generation}",
                )

    def _claim_interrupt_locked(self, notification: Notification) -> bool:
        """登记 interrupt 通知 id（实际追加延后到旧 run 退出之后）"""
        if notification.notification_id in self._seen_notification_ids:
            return False
        self._seen_notification_ids.add(notification.notification_id)
        # 避免长期运行后集合无限增长
        if len(self._seen_notification_ids) > 4096:
            self._seen_notification_ids.clear()
            self._seen_notification_ids.add(notification.notification_id)
        return True

    def _append_interrupt_locked(self, notification: Notification) -> None:
        """把用户消息追加到增量上下文，并登记对应的精简提交消息"""
        self.model_messages.append(notification.model_message)
        if notification.commit_message is not None:
            self.commit_messages.append(notification.commit_message)
            self._commit_slots.append(
                (notification.model_message, notification.commit_message)
            )
        if notification.build is not None:
            self._render_slots.append((notification.model_message, notification.build))
        self.last_input_at = time.time()

    def _accept_notification_locked(self, notification: Notification) -> bool:
        """登记非中断通知；重复通知返回 False"""
        if notification.notification_id in self._seen_notification_ids or any(
            queued.notification_id == notification.notification_id
            for queued in self.pending
        ):
            return False
        # 非中断通知先排队，由 drain 在模型轮次之间统一注入
        self.pending.append(notification)
        self.last_input_at = time.time()
        return True

    @staticmethod
    async def _await_task(task: asyncio.Task[Any]) -> None:
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:
            # 旧 run 的错误由它自己的 runner.on_error 处理
            pass

    async def drain_notifications(self) -> bool:
        """取出全部待注入通知，直接追回到模型历史

        返回 True 表示本轮模型请求前需要再跑一轮（有新通知被注入）。
        历史列表与 :class:`~atribot.LLMchat.LLM_supervisor._RunState` 共享同一个
        ``model_messages`` 对象，因此调用方不需要再手动 extend。
        """
        async with self.lock:
            return self._drain_pending_locked()

    def _drain_pending_locked(self) -> bool:
        if not self.pending:
            return False

        injected = False
        while self.pending:
            notification = self.pending.popleft()
            if notification.notification_id in self._seen_notification_ids:
                # submit 分支已写入 model_messages，这里不再重复
                continue
            self._seen_notification_ids.add(notification.notification_id)
            self.model_messages.append(notification.model_message)
            if notification.commit_message is not None:
                self.commit_messages.append(notification.commit_message)
                self._commit_slots.append(
                    (notification.model_message, notification.commit_message)
                )
            if notification.build is not None:
                self._render_slots.append(
                    (notification.model_message, notification.build)
                )
            injected = True
        return injected

    def _schedule_notification_locked(self, runner: IncrementRunner) -> None:
        if self.notification_task is not None and not self.notification_task.done():
            self.notification_task.cancel()
        self.notification_task = asyncio.get_running_loop().create_task(
            self._notification_runner(runner),
            name="increment-notify",
        )

    async def _notification_runner(self, runner: IncrementRunner) -> None:
        current = asyncio.current_task()
        try:
            await asyncio.sleep(self.notify_debounce_seconds)
            async with self.lock:
                if self.state != "idle" or self.is_closed:
                    return
                if not self._drain_pending_locked():
                    return
                self.generation += 1
                generation = self.generation
                self._bump("notification_runs")
                self.state = "running"
                self.task = asyncio.get_running_loop().create_task(
                    self._run(runner, generation),
                    name=f"increment-run:{generation}",
                )
        except asyncio.CancelledError:
            raise
        finally:
            async with self.lock:
                if self.notification_task is current:
                    self.notification_task = None

    async def _run(self, runner: IncrementRunner, generation: int) -> None:
        current = asyncio.current_task()
        try:
            request = await runner.build_request(self)
            request.increment_context = self

            response = await runner.execute(request)

            if self.generation != generation or self.is_closed:
                self._bump("stale_runs")
                return

            # 提交与清空放在同一把锁里，避免新 submit 在提交过程中追加消息
            async with self.lock:
                if self.generation != generation or self.is_closed:
                    self._bump("stale_runs")
                    return
                commit_ok = False
                try:
                    await runner.commit(self)
                    commit_ok = True
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self._bump("commit_errors")
                    await runner.on_error(self, exc)
                if commit_ok and self.generation == generation:
                    self.model_messages.clear()
                    self.commit_messages.clear()
                    self._commit_slots.clear()
                    self._render_slots.clear()
                    self._bump("commits")

            if commit_ok and self.generation == generation:
                await runner.finalize(self, response)

        except asyncio.CancelledError:
            self._bump("cancelled")
            raise
        except Exception as exc:
            self._bump("errors")
            try:
                await runner.on_error(self, exc)
            except Exception:
                pass
        finally:
            rerun_runner: IncrementRunner | None = None
            async with self.lock:
                if self.task is current:
                    self.task = None
                    if not self.is_closed:
                        self.state = "idle"
                if self.pending and self.state == "idle" and not self.is_closed:
                    rerun_runner = runner
            if rerun_runner is not None:
                async with self.lock:
                    if (
                        self.pending
                        and self.state == "idle"
                        and not self.is_closed
                        and self.notification_task is None
                    ):
                        self._schedule_notification_locked(rerun_runner)

    def build_commit_messages(self) -> ChatMessages:
        """按 ``model_messages`` 原顺序生成提交列表

        用户输入使用对应的精简 ``commit_message``；assistant/tool 消息原样保留，
        由 runner 在真正写回时折叠媒体。
        """
        pending = list(self._commit_slots)
        cursor = 0
        ordered: ChatMessages = []
        for message in self.model_messages:
            if message.get("role") in ("assistant", "tool"):
                ordered.append(message)
                continue
            if cursor < len(pending) and pending[cursor][0] is message:
                ordered.append(pending[cursor][1])
                cursor += 1
        # 防御性兜底：某些输入只登记了 commit 而模型消息被外部清理过
        ordered.extend(commit for _, commit in pending[cursor:])
        return ordered

    async def rerender(self, capability: MediaCapability) -> bool:
        """按目标模型能力重渲染增量里的用户消息（备用模型降级时调用）

        只处理带 ``build`` 工厂的通知；与历史列表共享同一批字典对象，
        因此原位改写 ``content`` 对下一次 payload 立即生效。

        Returns:
            bool: 是否至少重渲染了一条消息
        """
        async with self.lock:
            rendered = False
            for message, renderer in list(self._render_slots):
                try:
                    fresh = await renderer(capability)
                except Exception:
                    self._bump("rerender_errors")
                    continue
                if fresh is message:
                    continue
                message["content"] = fresh.get("content", "")
                rendered = True
            if rendered:
                self._bump("rerenders")
            return rendered

    async def cancel(self) -> None:
        """取消当前 run 与通知任务，但不进入 closed（可继续接收新输入）"""
        tasks: list[asyncio.Task[Any]] = []
        async with self.lock:
            for task in (self.task, self.notification_task):
                if task is not None and not task.done():
                    task.cancel()
                    tasks.append(task)
            self.task = None
            self.notification_task = None
            if not self.is_closed:
                self.state = "idle"
        for task in tasks:
            await self._await_task(task)

    async def shutdown(self) -> None:
        """Bot 退出时取消全部任务并标记关闭"""
        async with self.lock:
            self.state = "closing"
            tasks = [task for task in (self.task, self.notification_task) if task is not None]
            self.task = None
            self.notification_task = None
        for task in tasks:
            if not task.done():
                task.cancel()
        for task in tasks:
            await self._await_task(task)
        async with self.lock:
            self.state = "closed"
            self.pending.clear()


__all__ = [
    "IncrementContext",
    "IncrementRunner",
    "IncrementState",
    "Notification",
    "NotificationKind",
]
