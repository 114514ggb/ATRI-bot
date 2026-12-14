"""聊天轮次调度：同一上下文的新消息抢占旧轮次"""

import asyncio
from contextlib import suppress
from dataclasses import dataclass, field
from logging import Logger
from typing import TYPE_CHECKING, Awaitable, Callable

from atribot.core.type.llm_message_types import ChatMessages
from atribot.LLMchat.context_hygiene import sanitize_tool_messages

if TYPE_CHECKING:
    from atribot.LLMchat.LLM_supervisor import GenerationResponse

PREEMPT_GRACE_SECONDS = 8.0
"""软抢占等待旧轮次在边界退出的上限（秒），超时后强制取消"""


class TurnPreempted(Exception):
    """当前轮次被同一上下文的新轮次抢占

    不是错误：携带已产出的响应，上层直接放弃提交即可，不应触发备用模型。
    """

    def __init__(self, response: GenerationResponse | None = None) -> None:
        self.response = response
        super().__init__("聊天轮次被同一上下文的新消息抢占")


def extract_inherited_messages(messages: ChatMessages) -> ChatMessages:
    """取出被抢占轮次的增量上下文，交给抢占它的下一轮

    被抢占轮次的 ``GenerationResponse.messages`` 就是本次请求的
    ``increment_messages``（累积的增量上下文 + 本轮提示）加上已完成的
    ``assistant``/``tool`` 步骤，因此**整段原样复用**即可，多模态内容不做任何
    改写；只做一次结构清洗 ``sanitize_tool_messages(drop_partial_tail=True)``：
    残缺的 ``assistant(tool_calls)`` 步骤（缺 ``tool`` 回执）与末尾半截正文丢弃。

    末尾的 ``user`` 提示保留：下一轮把它和自己的提示合并（新内容接在后面），
    这样在还没产出任何 LLM 消息就被抢占时，新的多模态消息会接在原有 user
    多模态内容之后，而不是另起一条。

    Args:
        messages: 被抢占轮次的 ``GenerationResponse.messages``

    Returns:
        ChatMessages: 可直接作为下一轮 ``increment_messages`` 前缀的消息列表
    """
    return sanitize_tool_messages(messages or [], drop_partial_tail=True)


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
    incremental_messages: ChatMessages = field(default_factory=list)
    """增量上下文"""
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


class ChatTurnManager:
    """按上下文 key 串行化聊天轮次"""

    def __init__(self, log: Logger, grace_seconds: float = PREEMPT_GRACE_SECONDS) -> None:
        self.log: Logger = log.getChild("ChatTurn")
        self.grace_seconds = grace_seconds
        """软抢占等待旧轮次退出的上限（秒），超时后强制取消"""
        self._epochs: dict[str, int] = {}
        self._handles: dict[str, TurnHandle] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def is_busy(self, key: str) -> bool:
        """指定上下文是否有正在执行的轮次"""
        handle = self._handles.get(key)
        return handle is not None and handle.task is not None and not handle.task.done()

    def is_current(self, handle: TurnHandle | None) -> bool:
        """句柄是否仍是该上下文当前有效的轮次（发送门）"""
        if handle is None:
            return True
        return self._epochs.get(handle.key) == handle.epoch and not handle.preempted

    def current_handle(self, key: str) -> TurnHandle | None:
        """取出指定上下文当前的活动句柄"""
        return self._handles.get(key)

    async def submit(
        self,
        key: str,
        runner: Callable[[TurnHandle], Awaitable[None]],
    ) -> TurnHandle:
        """提交一个轮次：抢占该上下文上的旧轮次，然后启动本轮

        Args:
            key: 上下文 key
            runner: 轮次执行体，接收本轮句柄

        Returns:
            TurnHandle: 本轮句柄（其 ``task`` 已启动）
        """
        async with self._locks.setdefault(key, asyncio.Lock()):

            previous = self._handles.get(key)
            inherited: ChatMessages = []
            user_message = ""
            if previous is not None and self.is_busy(key):
                inherited, user_message = await self._preempt(previous)

            epoch = self._epochs.get(key, 0) + 1
            self._epochs[key] = epoch

            handle = TurnHandle(
                key=key,
                epoch=epoch,
                incremental_messages=inherited,
                user_message=user_message,
            )
            handle.done = asyncio.get_running_loop().create_future()
            handle.task = asyncio.create_task(
                self._run(handle, runner), name=f"ChatTurn.{key}.{epoch}"
            )
            #即便任务在执行体启动前就被取消（finally 不会跑），也要放行等待方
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

    async def _preempt(self, handle: TurnHandle) -> tuple[ChatMessages, str]:
        """请求旧轮次在下一个边界退出，并等待其结束

        Returns:
            tuple: 旧轮次累积的增量上下文、已累积的写回 user 文本
        """
        self.log.info("抢占上下文 %s 的进行中轮次(epoch=%d)", handle.key, handle.epoch)
        handle.preempt.set()
        task = handle.task
        if task is None:
            return handle.incremental_messages, handle.user_message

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
        except asyncio.CancelledError:
            raise
        except Exception:
            #旧轮次自身失败与本轮次无关
            self.log.warning("上下文 %s 的旧轮次异常退出", handle.key, exc_info=True)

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
            handle.incremental_messages = sanitize_tool_messages(e.response.messages, drop_partial_tail=True)
            self.log.info(
                "上下文 %s 的轮次被抢占，%d 条增量消息交给下一轮",
                handle.key,
                len(handle.incremental_messages),
            )
        except asyncio.CancelledError:
            #强制取消拿不到 response：保住已累积的增量上下文，避免进度全丢
            self.log.info("上下文 %s 的轮次被强制取消", handle.key)
            raise
        except Exception:
            self.log.exception("上下文 %s 的轮次执行失败", handle.key)
        finally:
            self._release_waiter(handle)

    async def wait_idle(
        self,
        handle: TurnHandle,
        timeout: float | None = None,
        uid: str | None = None,
    ) -> None:
        """等待轮次结束，即便该轮次被强制取消也不会抛 CancelledError"""
        if handle.done is None:
            return
        label = f"[{uid}]" if uid else ""
        try:
            await asyncio.wait_for(asyncio.shield(handle.done), timeout)
        except asyncio.TimeoutError:
            self.log.warning("%s等待上下文 %s 的轮次结束超时", label, handle.key)
        except asyncio.CancelledError:
            raise
        except Exception:
            self.log.warning(
                "%s等待上下文 %s 的轮次结束时异常", label, handle.key, exc_info=True
            )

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
