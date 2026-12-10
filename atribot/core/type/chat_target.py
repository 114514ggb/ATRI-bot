"""聊天会话目标

通知类入口只需要知道「发到哪个会话」，不需要完整的平台事件信封：

- 群通知：``group_id``（可再带 ``user_id`` 落到该用户的增量上下文）
- 私聊通知：``user_id``
- ``source``：平台来源标识（``config.platforms.<name>.source_name``），
  为空时由 :meth:`PlatformManager.resolve_send_client` 兜底选择适配器

本模块刻意不依赖 ``chat.py`` / 平台适配器，避免通知链上的导入风险。
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from atribot.core.type.bot_types import ChatScope


@dataclass(frozen=True, slots=True)
class ChatTarget:
    """一次通知/对话的目标会话

    Attributes:
        group_id: 群号；``None`` 表示私聊
        user_id: 用户 QQ；群通知可省略（走群级上下文）
        source: 平台来源标识，空字符串表示未指定

    Raises:
        ValueError: 两个 id 都为空
    """

    group_id: int | None = None
    """群号；``None`` 表示私聊"""
    user_id: int | None = None
    """用户 QQ；群通知可省略"""
    source: str = ""
    """平台来源标识（如 'napcat'），空表示未指定"""

    def __post_init__(self) -> None:
        if self.group_id is None and self.user_id is None:
            raise ValueError("ChatTarget 至少需要 group_id 或 user_id 之一")

    @property
    def scope(self) -> "ChatScope":
        """会话类型：有群号即群聊，否则私聊"""
        return "group" if self.group_id is not None else "private"

    @classmethod
    def from_event(cls, event: Any) -> "ChatTarget":
        """从已有的消息信封推导目标（``group_id`` / ``user_id`` / ``source``）

        仅在已经持有信封的场景使用；新代码应直接构造 :class:`ChatTarget`。

        Args:
            event: 任意具备 ``group_id`` / ``user_id`` / ``source`` 属性的信封

        Returns:
            ChatTarget: 推导出的目标
        """
        return cls(
            group_id=getattr(event, "group_id", None),
            user_id=getattr(event, "user_id", None),
            source=getattr(event, "source", "") or "",
        )

    def __str__(self) -> str:
        where = f"群 {self.group_id}" if self.group_id is not None else f"私聊 {self.user_id}"
        return f"{where}（{self.source or '未指定平台'}）" if self.source else where


__all__ = ["ChatTarget"]
