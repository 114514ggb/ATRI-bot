from __future__ import annotations

import asyncio
import time
from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar, Deque, Dict, Iterable, List, Optional, Union

from atribot.common_utils.message_utils import (
    count_estimate_tokens,
    estimate_message_tokens,
)
from atribot.core.service_container import container
from atribot.LLMchat.agent.context.compression import (
    BaseCompressionStrategy,
    DefaultCompressionStrategy,
)
from atribot.LLMchat.agent.context.summarize_compression import (
    SummaryCompressionStrategy,
)
from atribot.LLMchat.agent.context.tool_truncate_compression import (
    ToolTruncateCompressionStrategy,
)
from atribot.LLMchat.agent.message import (
    AssistantMessage,
    BaseMessage,
    MessageSegment,
    SystemMessage,
    ToolMessage,
    UserMessage,
    _normalize_tool_calls,
    content_from_openai,
    message_from_openai_dict,
)

DEFAULT_MAX_CONTEXT_TOKENS = 262144
"""默认总上下文保守预算上限 256 * 1024"""

DEFAULT_MAX_OUTPUT_TOKENS = 32768
"""默认单次输出预留的最大 Token 长度 32 * 1024"""


def _default_agent_compression_strategies() -> List[BaseCompressionStrategy]:
    return [
        ToolTruncateCompressionStrategy(),
        DefaultCompressionStrategy(),
    ]


def _default_chat_compression_strategies() -> List[BaseCompressionStrategy]:
    return [
        ToolTruncateCompressionStrategy(),
        SummaryCompressionStrategy(),
    ]


@dataclass(slots=True)
class BaseContext(ABC):
    """对话上下文抽象基类"""

    count_limit_by_user_turns: ClassVar[bool] = False
    """``user_max_record`` 是否仅按 ``UserMessage`` 轮数统计（False 时按总消息条数统计）"""

    _messages: Deque[BaseMessage] = field(default_factory=deque)
    """内部的上下文消息集合"""

    user_max_record: int = -1
    """消息数量或用户轮数上限（-1 表示不限制）"""

    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS
    """模型单次输出预留的最大 Token 长度（默认 32k）"""

    max_context_tokens: int = DEFAULT_MAX_CONTEXT_TOKENS
    """最大允许的总上下文 Token 长度（默认 256k）"""

    total_tokens: int = 0
    """当前评估或策略压缩判定的上下文 Token 数"""

    async_lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False)
    """异步并发保护锁"""

    compression_strategies: List[BaseCompressionStrategy] = field(
        default_factory=_default_agent_compression_strategies
    )
    """压缩策略链（责任链模式），按顺序遍历"""

    def __post_init__(self) -> None:
        if self._messages is None:
            self._messages = deque()
        else:
            self._messages = deque(
                message_from_openai_dict(item) for item in self._messages
            )

        if self.compression_strategies is None:
            self.compression_strategies = self._default_strategies()

    @classmethod
    def _default_strategies(cls) -> List[BaseCompressionStrategy]:
        return _default_agent_compression_strategies()

    @property
    def messages(self) -> Deque[BaseMessage]:
        """上下文消息集合"""
        return self._messages

    def __getitem__(self, index: int) -> BaseMessage:
        return self._messages[index]

    def __len__(self) -> int:
        return len(self._messages)

    def __iter__(self):
        return iter(self._messages)

    def __contains__(self, item: object) -> bool:
        return item in self._messages

    def __reversed__(self):
        return reversed(self._messages)

    def append(self, message: BaseMessage) -> None:
        """追加一条实例化的消息"""
        self._messages.append(message)

    def extend(self, messages: Iterable[BaseMessage]) -> None:
        """扩展多条实例化的消息"""
        self._messages.extend(messages)

    def append_openai_dict(self, item: BaseMessage | Mapping[str, Any]) -> None:
        """从 OpenAI 消息字典转换并追加一条消息

        Args:
            item: 已实例化的 ``BaseMessage`` 或 OpenAI 消息字典
        """
        self._messages.append(message_from_openai_dict(item))

    def extend_openai_dicts(self, items: Iterable[BaseMessage | Mapping[str, Any]]) -> None:
        """从 OpenAI 消息字典序列转换并批量追加

        Args:
            items: ``BaseMessage`` 或 OpenAI 消息字典的可迭代序列
        """
        for item in items:
            self._messages.append(message_from_openai_dict(item))

    def clear(self) -> None:
        """清空历史消息与 Token 记录"""
        self._messages.clear()
        self.total_tokens = 0

    @abstractmethod
    def copy(self) -> BaseContext:
        """创建当前上下文的副本"""
        ...

    def get_system_prompt(self, inject_text: str = "") -> str:
        """获取完整的 system 提示文本（人设 + 注入内容）

        Args:
            inject_text: 追加在末尾的动态注入文本

        Returns:
            str: 合并后的 system 提示文本
        """
        return inject_text

    def extend_from_context(self, other: BaseContext) -> BaseContext:
        """将另一个上下文的消息合并到当前上下文的副本中，返回新的上下文

        Args:
            other: 另一个上下文对象

        Returns:
            BaseContext: 合并后的新上下文副本
        """
        new_context = self.copy()
        new_context.extend(other.messages)
        return new_context

    def to_history_dicts(self) -> List[Dict[str, Any]]:
        """仅将历史消息队列转换为 OpenAI 字典列表（不含 system 头）

        Returns:
            List[Dict[str, Any]]: 历史消息的 OpenAI 字典列表
        """
        return [msg.to_openai_dict() for msg in self._messages]

    def to_openai_list(self, inject_text: str = "") -> List[Dict[str, Any]]:
        """转换为带完整 system 头的 OpenAI 兼容消息列表

        Args:
            inject_text: 追加在 system 提示末尾的注入文本

        Returns:
            List[Dict[str, Any]]: OpenAI 兼容的完整消息列表
        """
        res: List[Dict[str, Any]] = []
        if system_content := self.get_system_prompt(inject_text=inject_text):
            res.append({"role": "system", "content": system_content})
        for msg in self._messages:
            res.append(msg.to_openai_dict())
        return res

    def add_user_message(
        self,
        content: Union[str, Sequence[MessageSegment | Mapping[str, Any]]],
    ) -> None:
        """添加用户消息"""
        self._messages.append(UserMessage(content=content_from_openai(content)))

    def add_assistant_message(
        self,
        content: Optional[str] = None,
        reasoning_content: Optional[str] = None,
        extra_content: Optional[Dict[str, Any]] = None,
        tool_calls: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        """添加助手消息（支持正文、思考内容与工具调用）"""
        self._messages.append(
            AssistantMessage(
                content=content,
                reasoning_content=reasoning_content,
                extra_content=extra_content,
                tool_calls=_normalize_tool_calls(tool_calls),
            )
        )

    def add_system_message(self, content: str) -> None:
        """添加系统消息"""
        self._messages.append(SystemMessage(content=content))

    def add_tool_message(
        self,
        name: str,
        tool_call_id: str,
        content: Union[str, Sequence[MessageSegment | Mapping[str, Any]]],
    ) -> None:
        """添加工具响应消息"""
        self._messages.append(
            ToolMessage(
                name=name,
                tool_call_id=tool_call_id,
                content=content_from_openai(content),
            )
        )

    def count_estimate_tokens(self) -> int:
        """直接按当前完整上下文（人设 system + 全部消息）估算 Token 数

        历史消息直接复用各 ``BaseMessage.estimate_tokens()`` 内部缓存，避免重复正则扫描。
        """
        total = 0
        if system_content := self.get_system_prompt():
            total += estimate_message_tokens({"role": "system", "content": system_content})
        for msg in self._messages:
            total += msg.estimate_tokens()
        return total

    def get_reference_tokens(self, extra_tokens: int = 0) -> int:
        """获取参考 Token 数：完整估算值 + 外部修正量

        Args:
            extra_tokens: 本次请求额外叠加的 Token 估算值

        Returns:
            int: 参考 Token 总数
        """
        return self.count_estimate_tokens() + extra_tokens

    def is_dangerous(self, extra_tokens: int = 0) -> bool:
        """检查「当前参考 Token + 输出预留」是否超过最大上下文长度

        Args:
            extra_tokens: 本次请求额外叠加的 Token 估算值

        Returns:
            bool: 超过安全预算返回 True，否则返回 False
        """
        return (
            self.get_reference_tokens(extra_tokens=extra_tokens) + self.max_output_tokens
        ) > self.max_context_tokens

    async def compress_if_needed(
        self,
        *,
        current_tokens: Optional[int] = None,
        extra_tokens: int = 0,
        strategies: Optional[List[BaseCompressionStrategy]] = None,
    ) -> Optional[List[BaseMessage]]:
        """按参考 Token 与外部修正量遍历压缩策略链

        Args:
            current_tokens: 显式指定当前基础 Token 数，缺省时使用 ``get_reference_tokens()``
            extra_tokens: 外部附加上下文（如增量消息、工具 Schema）的 Token 估算值
            strategies: 可选的临时压缩策略链，缺省时使用 ``self.compression_strategies``

        Returns:
            Optional[List[BaseMessage]]: 被移除的消息列表，未移除消息时返回 ``None``
        """
        active_strategies = (
            strategies if strategies is not None else self.compression_strategies
        )
        if not active_strategies:
            return None

        base_tokens = (
            current_tokens
            if current_tokens is not None
            else self.get_reference_tokens()
        )
        self.total_tokens = base_tokens + extra_tokens

        removed: Optional[List[BaseMessage]] = None
        compressed = False
        sys_text = self.get_system_prompt()
        sys_tokens = (
            count_estimate_tokens([{"role": "system", "content": sys_text}])
            if sys_text
            else 0
        )

        for strategy in active_strategies:
            if not strategy.should_compress(self):
                continue

            if (
                isinstance(strategy, SummaryCompressionStrategy)
                and (sys_tokens + extra_tokens + self.max_output_tokens)
                > self.max_context_tokens
            ):
                removed = await strategy.compress_all(self)
                compressed = True
                break

            step_removed = await strategy.compress(self)
            compressed = True
            self.total_tokens = self.count_estimate_tokens() + extra_tokens
            if strategy.continues_chain:
                continue

            removed = step_removed
            if (
                isinstance(strategy, SummaryCompressionStrategy)
                and (self.total_tokens + self.max_output_tokens) > self.max_context_tokens
                and self._messages
            ):
                more_removed = await strategy.compress_all(self)
                if more_removed:
                    removed = [*(removed or []), *more_removed]
            break

        self.total_tokens = self.count_estimate_tokens() if compressed else base_tokens
        return removed


@dataclass(slots=True)
class AgentContext(BaseContext):
    """Agent 专用对话上下文（``play_role`` 直接存储固定 system 提示文本）"""

    count_limit_by_user_turns: ClassVar[bool] = False

    play_role: str = ""
    """对话开头固定不变的系统提示词文本"""

    def get_system_prompt(self, inject_text: str = "") -> str:
        return "\n\n".join(p for p in (self.play_role, inject_text) if p)

    def copy(self) -> AgentContext:
        """创建当前上下文的副本"""
        return AgentContext(
            _messages=deque(self._messages),
            user_max_record=self.user_max_record,
            max_output_tokens=self.max_output_tokens,
            max_context_tokens=self.max_context_tokens,
            play_role=self.play_role,
            total_tokens=self.total_tokens,
            compression_strategies=list(self.compression_strategies),
        )


@dataclass(slots=True)
class ChatContext(BaseContext):
    """主聊天专用对话上下文

    - ``play_role`` 仅存储角色设定名称，动态从 ``ChatManager.play_role_list`` 取人设文本；
    - ``api_total_tokens`` 记录上次 API 更新的总 Token（输入 + 输出），有值时直接信任；
    - ``api_total_tokens`` 为 ``None``（未获取）时，才使用 ``count_estimate_tokens()`` 加上修正值
      （工具定义等上下文之外开销 ``token_offset`` / ``extra_tokens``）作为参考。
    """

    count_limit_by_user_turns: ClassVar[bool] = True

    user_max_record: int = 20
    """user 最多消息轮数限制（-1 表示不限制）"""

    play_role: str = "none"
    """角色设定名称"""

    static_prompt: str = ""
    """追加在人设后的静态规则提示词"""

    api_total_tokens: Optional[int] = None
    """上次 API 更新的总 Token 数（输入 + 输出），未获取时为 None"""

    token_offset: int = 0
    """未获取 API Token 时，叠加在 count_estimate_tokens() 上的修正值（如工具 schema 等上下文外开销）"""

    compression_strategies: List[BaseCompressionStrategy] = field(
        default_factory=_default_chat_compression_strategies
    )
    """默认压缩策略链：工具结果截断 + 摘要总结"""

    persisted_in_db: bool = False
    """数据库中是否已存在该上下文的持久化记录"""

    last_modified_at: float = 0.0
    """上下文消息或人设角色最后一次实质修改的时间戳(time.time)"""

    last_persisted_at: float = 0.0
    """最后一次成功落库（或从数据库初始加载）时的时间戳"""

    @classmethod
    def _default_strategies(cls) -> List[BaseCompressionStrategy]:
        return _default_chat_compression_strategies()

    def mark_modified(self) -> float:
        """标记上下文发生实质修改，推进严格递增的修改时间戳"""
        now = time.time()
        self.last_modified_at = (
            now if now > self.last_modified_at else self.last_modified_at + 1e-6
        )
        return self.last_modified_at

    def mark_persisted(self, snapshot_ts: Optional[float] = None) -> None:
        """标记指定快照时间点及之前的修改已成功持久化到数据库

        若写库期间并发产生了更新的 ``last_modified_at``，则保留较新的修改状态不覆盖。
        """
        target = self.last_modified_at if snapshot_ts is None else snapshot_ts
        if target > self.last_persisted_at:
            self.last_persisted_at = target
        self.persisted_in_db = True

    def needs_persistence(self, default_play_role: str = "none") -> bool:
        """根据修改时间戳与空上下文策略判断是否需要写入数据库

        1. ``last_modified_at <= last_persisted_at``：自上次加载或保存以来无实质变更，无需写库；
        2. 从未落库（``not persisted_in_db``）、当前无历史消息且未设置自定义角色：
           属于仅因普通消息流过被加载的空上下文，跳过写库；
        3. 其余情况（新增对话、已落库记录被清空重置、切换自定义角色等）均需写库。
        """
        if self.last_modified_at <= self.last_persisted_at:
            return False
        if (
            not self.persisted_in_db
            and len(self._messages) == 0
            and self.play_role in ("", "none", default_play_role)
        ):
            return False
        return True

    @classmethod
    def from_openai_dicts(
        cls,
        messages: Iterable[BaseMessage | Mapping[str, Any]] = (),
        *,
        user_max_record: int = 20,
        max_context_tokens: int = DEFAULT_MAX_CONTEXT_TOKENS,
        max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
        play_role: str = "none",
        static_prompt: str = "",
        api_total_tokens: Optional[int] = None,
        token_offset: int = 0,
        compression_strategies: Optional[List[BaseCompressionStrategy]] = None,
        persisted_in_db: bool = False,
    ) -> ChatContext:
        """从持久化或请求中的 OpenAI 消息字典序列构建 ChatContext

        Args:
            messages: 历史消息序列（``BaseMessage`` 或 OpenAI 字典）
            user_max_record: user 消息轮数上限（-1 表示不限制）
            max_context_tokens: 总上下文 Token 预算上限
            max_output_tokens: 单次输出预留 Token 数
            play_role: 角色设定名称
            static_prompt: 追加在人设后的静态规则提示词
            api_total_tokens: 上次 API 返回的总 Token 数
            token_offset: 未获取 API Token 时叠加的估算修正值
            compression_strategies: 自定义压缩策略链，缺省使用聊天默认策略链
            persisted_in_db: 是否来源于数据库已有记录（为真时初始视为已同步干净状态）

        Returns:
            ChatContext: 构建完成的聊天上下文实例
        """
        return cls(
            _messages=deque(message_from_openai_dict(m) for m in messages),
            user_max_record=user_max_record,
            max_context_tokens=max_context_tokens,
            max_output_tokens=max_output_tokens,
            play_role=play_role,
            static_prompt=static_prompt,
            api_total_tokens=(
                int(api_total_tokens)
                if (api_total_tokens is not None and int(api_total_tokens) > 0)
                else None
            ),
            token_offset=token_offset,
            compression_strategies=(
                compression_strategies
                if compression_strategies is not None
                else _default_chat_compression_strategies()
            ),
            persisted_in_db=persisted_in_db,
        )

    def append(self, message: BaseMessage) -> None:
        super().append(message)
        self.mark_modified()

    def extend(self, messages: Iterable[BaseMessage]) -> None:
        items = list(messages)
        if items:
            super().extend(items)
            self.mark_modified()

    def append_openai_dict(self, item: BaseMessage | Mapping[str, Any]) -> None:
        super().append_openai_dict(item)
        self.mark_modified()

    def extend_openai_dicts(self, items: Iterable[BaseMessage | Mapping[str, Any]]) -> None:
        seq = list(items)
        if seq:
            super().extend_openai_dicts(seq)
            self.mark_modified()

    def add_user_message(
        self,
        content: Union[str, Sequence[MessageSegment | Mapping[str, Any]]],
    ) -> None:
        super().add_user_message(content)
        self.mark_modified()

    def add_assistant_message(
        self,
        content: Optional[str] = None,
        reasoning_content: Optional[str] = None,
        extra_content: Optional[Dict[str, Any]] = None,
        tool_calls: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        super().add_assistant_message(
            content=content,
            reasoning_content=reasoning_content,
            extra_content=extra_content,
            tool_calls=tool_calls,
        )
        self.mark_modified()

    def add_system_message(self, content: str) -> None:
        super().add_system_message(content)
        self.mark_modified()

    def add_tool_message(
        self,
        name: str,
        tool_call_id: str,
        content: Union[str, Sequence[MessageSegment | Mapping[str, Any]]],
    ) -> None:
        super().add_tool_message(name=name, tool_call_id=tool_call_id, content=content)
        self.mark_modified()

    def clear(self) -> None:
        """清空上下文并重置 API Token 与修正量"""
        had_messages = bool(self._messages)
        super().clear()
        self.api_total_tokens = None
        self.token_offset = 0
        if had_messages or self.persisted_in_db:
            self.mark_modified()

    def resolve_play_role_text(self) -> str:
        """按 ``self.play_role`` 角色名从 ``ChatManager.play_role_list`` 动态获取人设提示词"""
        if not self.play_role or self.play_role == "none":
            return ""
        if container.exists("ChatManager"):
            chat_manager = container.get("ChatManager")
            return chat_manager.play_role_list.get(self.play_role, "")
        return ""

    def get_system_prompt(self, inject_text: str = "") -> str:
        parts = (self.resolve_play_role_text(), self.static_prompt, inject_text)
        return "\n\n".join(p for p in parts if p)

    def update_api_tokens(self, usage: Mapping[str, Any] | None) -> None:
        """按上次 API 返回的 usage（输入 + 输出）更新总 Token；有值直接信任，未获取则置为 None

        Args:
            usage: API 返回的 usage 字典，缺失或无效时将 ``api_total_tokens`` 置为 ``None``
        """
        if not usage:
            self.api_total_tokens = None
            return
        total = int(usage.get("total_tokens") or 0)
        if total <= 0:
            prompt_t = int(usage.get("prompt_tokens") or 0)
            completion_t = int(usage.get("completion_tokens") or 0)
            total = prompt_t + completion_t
        self.api_total_tokens = total if total > 0 else None

    def get_reference_tokens(self, extra_tokens: int = 0) -> int:
        """获取压缩或展示用的参考 Token

        - 上次 API 有提供值（``api_total_tokens is not None``）：直接信任 ``api_total_tokens``（仅叠加本次新请求附加的 ``extra_tokens``）；
        - 上次 API 未提供值（``api_total_tokens is None``）：用 ``count_estimate_tokens()`` 加上修正值 ``token_offset`` 与 ``extra_tokens``。

        Args:
            extra_tokens: 本次请求额外叠加的 Token 估算值

        Returns:
            int: 非负的参考 Token 总数
        """
        if self.api_total_tokens is not None:
            return max(0, self.api_total_tokens + extra_tokens)
        return max(0, self.count_estimate_tokens() + self.token_offset + extra_tokens)

    async def compress_if_needed(
        self,
        *,
        current_tokens: Optional[int] = None,
        extra_tokens: int = 0,
        strategies: Optional[List[BaseCompressionStrategy]] = None,
    ) -> Optional[List[BaseMessage]]:
        """执行压缩；若发生工具结果截断或消息总结删除，旧 API Token 失效置空，回退估算+修正值

        Args:
            current_tokens: 显式指定当前基础 Token 数
            extra_tokens: 外部附加上下文的 Token 估算值
            strategies: 可选的临时压缩策略链

        Returns:
            Optional[List[BaseMessage]]: 被移除的消息列表，未移除消息时返回 ``None``
        """
        before_tokens = self.count_estimate_tokens()
        before_len = len(self._messages)
        removed = await super().compress_if_needed(
            current_tokens=current_tokens,
            extra_tokens=extra_tokens,
            strategies=strategies,
        )
        if (
            removed is not None
            or len(self._messages) != before_len
            or self.count_estimate_tokens() != before_tokens
        ):
            self.api_total_tokens = None
            self.mark_modified()
        self.total_tokens = self.get_reference_tokens()
        return removed

    def copy(self) -> ChatContext:
        """创建当前上下文的副本"""
        return ChatContext(
            _messages=deque(self._messages),
            user_max_record=self.user_max_record,
            max_output_tokens=self.max_output_tokens,
            max_context_tokens=self.max_context_tokens,
            play_role=self.play_role,
            static_prompt=self.static_prompt,
            api_total_tokens=self.api_total_tokens,
            token_offset=self.token_offset,
            compression_strategies=list(self.compression_strategies),
        )