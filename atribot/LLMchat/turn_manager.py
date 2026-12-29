"""聊天轮次调度：同一上下文的新消息抢占旧轮次"""

import asyncio
from contextlib import suppress
from dataclasses import dataclass, field
from enum import Enum
from logging import Logger
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from atribot.LLMchat.agent.context.context import ChatContext
from atribot.LLMchat.context_hygiene import sanitize_tool_messages

if TYPE_CHECKING:
    from atribot.LLMchat.LLM_supervisor import GenerationResponse

PREEMPT_GRACE_SECONDS = 8.0
"""软抢占等待旧轮次在边界退出的上限（秒），超时后强制取消"""

MAX_PREEMPT_COUNT = 5
"""单次回答周期内允许连续抢占的最大次数；达到上限且当前轮次仍在运行时直接忽略新聊天触发"""


class TurnPhase(str, Enum):
    """轮次执行阶段：只有请求迭代阶段才允许把临时上下文交给下一轮"""

    BUILDING = "building"
    """构建请求前（尚未向模型迭代请求）"""
    REQUESTING = "requesting"
    """请求迭代中（模型请求 / 工具调用循环）"""
    FINISHING = "finishing"
    """收尾存储（发送、写回共享上下文、记账）"""


class TurnPreempted(Exception):
    """当前轮次被同一上下文的新轮次抢占

    不是错误：携带已产出的响应，上层直接放弃提交即可，不应触发备用模型。
    """

    def __init__(self, response: GenerationResponse | None = None) -> None:
        self.response = response
        super().__init__("聊天轮次被同一上下文的新消息抢占")


@dataclass(slots=True)
class TurnHandle:
    """单个聊天轮次的句柄"""

    key: str
    """上下文 key(``user:<uid>`` / ``group:<gid>``)"""
    epoch: int
    """提交序号，用于发送门校验"""
    preempt: asyncio.Event = field(default_factory=asyncio.Event)
    """抢占标志：置位后旧轮次在下一个轮次边界退出"""
    user_message: str = ""
    """本轮用于写回的纯文本 user 消息"""
    stored_items: list[dict[str, Any]] = field(default_factory=list)
    """结构化写回条目（群聊消息聚合用），跨轮继承后统一渲染"""
    incremental_messages: ChatContext = field(default_factory=ChatContext)
    """增量上下文"""
    preempt_count: int = 0
    """当前连续抢占接管次数"""
    phase: TurnPhase = TurnPhase.BUILDING
    """当前执行阶段；只有 REQUESTING 阶段被抢占才继承增量上下文"""
    task: asyncio.Task[None] | None = None
    """承载本轮次的 asyncio 任务"""
    done: asyncio.Future[None] | None = None
    """本轮次结束信号"""

    @property
    def preempted(self) -> bool:
        """是否已被抢占"""
        return self.preempt.is_set()

    def add_user_message(self, text: str) -> None:
        """把本轮的精简 user 文本累积到写回文本上"""
        text = str(text or "").strip()
        if not text:
            return
        self.user_message = f"{self.user_message}\n\n{text}" if self.user_message else text
        self.stored_items.append({"type": "text", "content": text})

    def add_group_message(self, item: dict[str, Any]) -> None:
        """累积一条群聊消息写回条目（同 prompt 的条目在写回时聚合）"""
        self.stored_items.append({"type": "group_message", **item})


class ChatTurnManager:
    """按上下文 key 串行化聊天轮次"""

    def __init__(
        self,
        log: Logger,
        grace_seconds: float = PREEMPT_GRACE_SECONDS,
        max_preempt_count: int = MAX_PREEMPT_COUNT,
    ) -> None:
        self.log: Logger = log.getChild("ChatTurn")
        self.grace_seconds = grace_seconds
        """软抢占等待旧轮次退出的上限（秒），超时后强制取消"""
        self.max_preempt_count = max_preempt_count
        """连续抢占次数上限，达到后对运行中轮次不再抢占并直接忽略新聊天触发"""
        self._epochs: dict[str, int] = {}
        self._handles: dict[str, TurnHandle] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def is_busy(self, key: str) -> bool:
        """指定上下文是否有正在执行的轮次"""
        handle = self._handles.get(key)
        return handle is not None and handle.task is not None and not handle.task.done()

    def get_phase(self, key: str) -> TurnPhase | None:
        """返回指定上下文当前进行中轮次的阶段；空闲时返回 None"""
        return self._handles[key].phase if self.is_busy(key) else None

    def can_preempt(self, key: str) -> bool:
        """指定上下文当前是否允许继续触发受限抢占"""
        if not self.is_busy(key):
            return True
        handle = self._handles[key]
        if handle.phase is TurnPhase.FINISHING:
            return True
        return handle.preempt_count < self.max_preempt_count

    def is_current(self, handle: TurnHandle | None) -> bool:
        """句柄是否仍是该上下文当前有效的轮次（发送门）"""
        if handle is None:
            return True
        return self._epochs.get(handle.key) == handle.epoch and not handle.preempted

    async def submit(
        self,
        key: str,
        runner: Callable[[TurnHandle], Awaitable[None]],
        *,
        enforce_preempt_limit: bool = False,
    ) -> TurnHandle | None:
        """提交一个轮次：抢占该上下文上的旧轮次，然后启动本轮

        当 ``enforce_preempt_limit=True``（如群聊用户新消息触发）且同一上下文连续抢占已达到
        ``max_preempt_count``、当前轮次仍在运行（非收尾阶段）时，不再触发抢占，
        直接返回 ``None`` 忽略本次新消息；其他来源（私聊、后台完成通知、定时自触发等）不受此限制。

        Args:
            key: 上下文 key
            runner: 轮次执行体，接收本轮句柄
            enforce_preempt_limit: 是否启用连续抢占上限拦截（默认 False）

        Returns:
            TurnHandle | None: 本轮句柄（其 ``task`` 已启动）；启用上限且被拦截时返回 ``None``
        """
        async with self._locks.setdefault(key, asyncio.Lock()):

            previous = self._handles.get(key)
            inherited = ChatContext()
            user_message = ""
            stored_items: list[dict[str, Any]] = []
            next_preempt_count = 0
            if self.is_busy(key):
                assert previous is not None
                phase = previous.phase
                if enforce_preempt_limit and not self.can_preempt(key):
                    self.log.warning(
                        "上下文 %s 连续抢占已达上限(%d/%d)，忽略本次群聊用户消息触发以等待当前轮次(epoch=%d)完成",
                        key,
                        previous.preempt_count,
                        self.max_preempt_count,
                        previous.epoch,
                    )
                    return None
                inherited, user_message = await self._preempt(previous)
                if phase is not TurnPhase.FINISHING:
                    next_preempt_count = previous.preempt_count + 1 if enforce_preempt_limit else previous.preempt_count
                if phase is TurnPhase.REQUESTING:
                    stored_items = list(previous.stored_items)

            epoch = self._epochs.get(key, 0) + 1
            self._epochs[key] = epoch

            handle = TurnHandle(
                key=key,
                epoch=epoch,
                incremental_messages=inherited,
                preempt_count=next_preempt_count,
                user_message=user_message,
                stored_items=stored_items,
            )
            handle.done = asyncio.get_running_loop().create_future()
            handle.task = asyncio.create_task(
                self._run(handle, runner), name=f"ChatTurn.{key}.{epoch}"
            )
            #即便任务在执行体启动前就被取消（不会走 finally），也要放行等待方
            handle.task.add_done_callback(
                lambda _task, h=handle: self._release_waiter(h)
            )
            self._handles[key] = handle
            return handle

    def _release_waiter(self, handle: TurnHandle) -> None:
        """确保 done 信号只被设置一次"""
        done = handle.done
        if done is not None and not done.done():
            done.set_result(None)

    async def _preempt(self, handle: TurnHandle) -> tuple[ChatContext, str]:
        """请求旧轮次在下一个边界退出，并等待其结束

        只有旧轮次正处于「请求迭代」阶段时，才把它的临时上下文交给下一轮；
        构建前 / 收尾存储阶段被抢占时只等它结束（收尾阶段会正常写回共享上下文），
        下一轮随后新建自己的临时上下文。

        Returns:
            tuple: 旧轮次累积的增量上下文、已累积的写回 user 文本
        """
        phase = handle.phase
        if phase is TurnPhase.FINISHING:
            self.log.info(
                "上下文 %s 的轮次处于收尾阶段(epoch=%d)，等待其完成后再开始新轮次",
                handle.key,
                handle.epoch,
            )
            task = handle.task
            if task is not None:
                with suppress(asyncio.CancelledError, Exception):
                    await asyncio.shield(task)
            return ChatContext(), ""

        self.log.info("抢占上下文 %s 的进行中轮次(epoch=%d)", handle.key, handle.epoch)
        handle.preempt.set()
        task = handle.task
        if task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=self.grace_seconds)
            except asyncio.TimeoutError:
                self.log.warning(
                    "上下文 %s 的旧轮次在 %.1fs 内未退出，强制取消",
                    handle.key,
                    self.grace_seconds,
                )
                task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await task
            except Exception:
                #旧轮次自身失败与本轮次无关
                self.log.warning("上下文 %s 的旧轮次异常退出", handle.key, exc_info=True)

        if phase is not TurnPhase.REQUESTING:
            #只有请求迭代阶段被抢占才继承临时上下文
            return ChatContext(), ""

        # log_context_messages(
        #     self.log,
        #     f"被抢占轮次交给下一轮的增量上下文（key={handle.key}，epoch={handle.epoch}）",
        #     handle.incremental_messages,
        # )

        return handle.incremental_messages, handle.user_message

    async def _run(
        self,
        handle: TurnHandle,
        runner: Callable[[TurnHandle], Awaitable[None]],
    ) -> None:
        """承载轮次执行体，并把抢占异常收敛为正常结束"""
        try:
            await runner(handle)
        except TurnPreempted as e:
            handle.incremental_messages = sanitize_tool_messages(
                e.response.messages if e.response else None, drop_partial_tail=True
            )
            self.log.info(
                "上下文 %s 的轮次被抢占，%d 条增量消息交给下一轮",
                handle.key,
                len(handle.incremental_messages),
            )

            # log_context_messages(
            #     self.log,
            #     f"轮次被抢占后保留的增量上下文（key={handle.key}，epoch={handle.epoch}）",
            #     handle.incremental_messages,
            # )

        except asyncio.CancelledError:
            #强制取消拿不到 response：保住已累积的增量上下文，避免进度全丢
            self.log.info("上下文 %s 的轮次被强制取消", handle.key)
            raise
        except Exception:
            self.log.exception("上下文 %s 的轮次执行失败", handle.key)

    async def wait_idle(self, handle: TurnHandle, timeout: float | None = None) -> None:
        """等待轮次结束，即便该轮次被强制取消也不会抛 CancelledError"""
        if handle.done is None:
            return
        try:
            await asyncio.wait_for(asyncio.shield(handle.done), timeout)
        except asyncio.TimeoutError:
            self.log.warning("等待上下文 %s 的轮次结束超时", handle.key)
        except Exception:
            self.log.warning("等待上下文 %s 的轮次结束时异常", handle.key, exc_info=True)

    async def shutdown(self) -> None:
        """退出时取消所有仍在执行的轮次"""
        handles = list(self._handles.values())
        for handle in handles:
            task = handle.task
            if task is not None and not task.done():
                task.cancel()
        tasks = [handle.task for handle in handles if handle.task is not None]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._handles.clear()
        self._epochs.clear()
        self._locks.clear()
