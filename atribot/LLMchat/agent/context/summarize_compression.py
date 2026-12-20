from __future__ import annotations

from logging import Logger
from typing import TYPE_CHECKING, Deque, List, Optional

from atribot.core.service_container import container
from atribot.LLMchat.agent.context.compression import (
    BaseCompressionStrategy,
    is_context_over_budget,
)
from atribot.LLMchat.agent.message import AssistantMessage, BaseMessage, UserMessage

if TYPE_CHECKING:
    from atribot.LLMchat.agent.context.context import BaseContext
    from atribot.LLMchat.memory.memory_system import MemorySystem


class SummaryCompressionStrategy(BaseCompressionStrategy):
    """总结式上下文压缩策略

    基于消息数量和 Token 安全预算的双重阈值判断：
    - 消息数量 / user 轮数超过 user_max_record 时触发（-1 表示不限制）
    - ``total_tokens + max_output_tokens > max_context_tokens`` 时触发

    压缩方式：丢弃前半部分消息，确保剩余部分首条为 user 消息，
    并对被移除的消息调用 ``MemorySystem.summarize_context()`` 生成摘要，
    以 assistant 消息插入上下文开头
    """

    def __init__(
        self,
        memory_system: Optional[MemorySystem] = None,
        log: Optional[Logger] = None,
    ) -> None:
        super().__init__()
        self._memory_system = memory_system
        self._log = log

    @property
    def log(self) -> Logger:
        if self._log is None:
            self._log = container.get_by_type(Logger).getChild("AgentCtx")
        return self._log

    @property
    def memory_system(self) -> MemorySystem:
        if self._memory_system is None:
            from atribot.LLMchat.memory.memory_system import MemorySystem

            self._memory_system = container.get_by_type(MemorySystem)
        return self._memory_system

    @property
    def name(self) -> str:
        return "summary"

    def should_compress(self, context: BaseContext) -> bool:
        """双重条件判断：消息数超限 或 Token 数超过安全预算"""
        return is_context_over_budget(context)

    async def compress_all(self, context: BaseContext) -> Optional[List[BaseMessage]]:
        """极端情况：将上下文内全部历史消息清空并浓缩为单条摘要消息插入开头

        Args:
            context: 待压缩的对话上下文

        Returns:
            Optional[List[BaseMessage]]: 被移除的历史消息列表，无法再压缩时返回 ``None``
        """
        messages = context.messages
        if not messages:
            return None

        # 若只剩 1 条 assistant 摘要消息，已无可再压缩的空间
        if len(messages) == 1 and not isinstance(messages[0], UserMessage):
            return None

        removed_messages: List[BaseMessage] = []
        while messages:
            removed_messages.append(messages.popleft())

        await self._summarize_and_prepend(messages, removed_messages)
        context.total_tokens = context.count_estimate_tokens()
        return removed_messages or None

    async def _summarize_and_prepend(
        self,
        messages: Deque[BaseMessage],
        removed_messages: List[BaseMessage],
    ) -> None:
        if not removed_messages:
            return
        try:
            removed_text = "\n".join(
                str(msg.to_openai_dict()) for msg in removed_messages
            )
            if summarize_text := await self.memory_system.summarize_context(removed_text):
                messages.appendleft(AssistantMessage(content=summarize_text[:3000]))
                self.log.info(
                    f"上下文总结完成, 压缩 {len(removed_messages)} 条消息"
                    f" 为 {len(summarize_text)} 字符的摘要"
                )
            else:
                self.log.info("上下文总结返回为空, 跳过摘要插入")
        except Exception as e:
            self.log.exception(f"上下文总结出现错误: {e}")

    async def compress(self, context: BaseContext) -> Optional[List[BaseMessage]]:
        """丢弃前半部分消息，确保首条为 user 消息，并对被移除的消息进行总结后插入上下文开头"""
        messages: Deque[BaseMessage] = context.messages
        if not messages:
            return None

        removed_messages: List[BaseMessage] = []
        discard_count = max(1, len(messages) // 2)

        for _ in range(discard_count):
            if messages:
                removed_messages.append(messages.popleft())

        # 确保截断后的首条消息为 user 消息，不满足则继续向后弹出（避免孤儿 tool 或无提问 assistant）
        while messages and not isinstance(messages[0], UserMessage):
            removed_messages.append(messages.popleft())

        await self._summarize_and_prepend(messages, removed_messages)

        context.total_tokens = context.count_estimate_tokens()

        return removed_messages or None
