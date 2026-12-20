from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, List, Optional

from atribot.LLMchat.agent.message import BaseMessage, ToolMessage, UserMessage

if TYPE_CHECKING:
    from atribot.LLMchat.agent.context.context import BaseContext


def count_user_turns(messages: Optional[object]) -> int:
    """统计消息序列中的 UserMessage 轮数

    Args:
        messages: 消息序列或 ``None``

    Returns:
        int: ``UserMessage`` 的条数
    """
    if not messages:
        return 0
    return sum(1 for msg in messages if isinstance(msg, UserMessage))


def is_context_over_budget(context: BaseContext) -> bool:
    """统一压缩触发条件

    1. 消息数量/轮数限制：``user_max_record != -1`` 时，按上下文声明的
       ``count_limit_by_user_turns`` 统计 ``UserMessage`` 轮数或总消息条数。
    2. Token 危险水位：``(total_tokens + max_output_tokens) > max_context_tokens``。

    Args:
        context: 待检查的对话上下文

    Returns:
        bool: 超过条数或 Token 预算时返回 True，否则返回 False
    """
    messages = context.messages
    if context.user_max_record != -1:
        if context.count_limit_by_user_turns:
            trigger_by_count = count_user_turns(messages) > context.user_max_record
        else:
            trigger_by_count = len(messages) > context.user_max_record
    else:
        trigger_by_count = False

    trigger_by_tokens = (context.total_tokens + context.max_output_tokens) > context.max_context_tokens
    return trigger_by_count or trigger_by_tokens


class BaseCompressionStrategy(ABC):
    """上下文压缩策略抽象基类"""

    continues_chain: bool = False
    """命中后是否继续遍历后续策略

    仅对「只改写、不删除消息」的预处理策略置为 True（如工具结果截断），
    使后续的总结/丢弃策略仍能基于压缩后的 Token 数继续判断。
    """

    @property
    @abstractmethod
    def name(self) -> str:
        """策略名称，用于日志追踪和调试"""
        ...

    @abstractmethod
    def should_compress(self, context: BaseContext) -> bool:
        """判断是否需要对该上下文执行压缩

        Args:
            context: 待检查的对话上下文

        Returns:
            True 表示需要压缩,False 表示跳过
        """
        ...

    @abstractmethod
    async def compress(self, context: BaseContext) -> Optional[List[BaseMessage]]:
        """对上下文执行压缩操作

        该方法会直接修改传入的 context。
        子类可自行决定被移除消息的处置方式（直接丢弃、或总结后插回上下文开头等）。

        Args:
            context: 待压缩的对话上下文

        Returns:
            可选的被移除的消息列表；若无消息被移除则返回 None
        """
        ...


class DefaultCompressionStrategy(BaseCompressionStrategy):
    """默认上下文压缩策略：纯截断，不依赖任何外部服务

    基于消息数量和 Token 数量的双重阈值判断：
    - 消息数量超过 user_max_record 时触发（-1 表示不限制）
    - ``total_tokens + max_output_tokens > max_context_tokens`` 时触发

    压缩方式：丢弃前半部分消息，并确保剩余部分的首条消息不是 ToolMessage
    （孤立的工具响应会让后续请求非法）。被丢弃的消息不保留总结。
    """

    @property
    def name(self) -> str:
        return "default"

    def should_compress(self, context: BaseContext) -> bool:
        """双重条件判断：消息数超限 或 Token 数超过安全预算"""
        return is_context_over_budget(context)

    async def compress(self, context: BaseContext) -> Optional[List[BaseMessage]]:
        """丢弃前半部分消息，并保证截断后的首条消息不是 ToolMessage"""
        messages = context.messages
        removed_messages: List[BaseMessage] = []

        discard_count = max(1, len(messages) // 2) if messages else 0

        for _ in range(discard_count):
            if messages:
                removed_messages.append(messages.popleft())

        # 截断后首条若是工具响应，说明其对应的调用已被丢弃，需继续向后弹出
        while messages and isinstance(messages[0], ToolMessage):
            removed_messages.append(messages.popleft())

        context.total_tokens = context.count_estimate_tokens()

        return removed_messages or None
