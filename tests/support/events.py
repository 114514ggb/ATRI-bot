"""OneBot v11 原始事件字典构造器

只负责拼「平台侧」的 dict，后续的解析、信封构造、入队全部走生产代码。
"""

from __future__ import annotations

import time
from typing import Any

from tests.support.fakes import FAKE_BOT_ID

DEFAULT_NICKNAME = "测试用户"


def _sender(user_id: int, nickname: str = DEFAULT_NICKNAME) -> dict[str, Any]:
    return {
        "user_id": user_id,
        "nickname": nickname,
        "card": nickname,
        "role": "member",
    }


def group_message(
    *,
    group_id: int,
    user_id: int,
    text: str = "你好",
    message_id: int = 1,
    at: bool = False,
    self_id: int = FAKE_BOT_ID,
    timestamp: int | None = None,
    nickname: str = DEFAULT_NICKNAME,
) -> dict[str, Any]:
    """构造群聊消息事件（``at=True`` 时在被 @ 的位置插入 at 段）"""
    segments: list[dict[str, Any]] = []
    if at:
        segments.append({"type": "at", "data": {"qq": str(self_id)}})
    if text:
        segments.append({"type": "text", "data": {"text": text}})

    return {
        "post_type": "message",
        "message_type": "group",
        "sub_type": "normal",
        "self_id": self_id,
        "group_id": group_id,
        "user_id": user_id,
        "message_id": message_id,
        "time": int(time.time()) if timestamp is None else timestamp,
        "message": segments,
        "raw_message": text,
        "sender": _sender(user_id, nickname),
    }


def private_message(
    *,
    user_id: int,
    text: str = "你好",
    message_id: int = 1,
    self_id: int = FAKE_BOT_ID,
    timestamp: int | None = None,
    nickname: str = DEFAULT_NICKNAME,
) -> dict[str, Any]:
    """构造私聊消息事件"""
    return {
        "post_type": "message",
        "message_type": "private",
        "sub_type": "friend",
        "self_id": self_id,
        "user_id": user_id,
        "message_id": message_id,
        "time": int(time.time()) if timestamp is None else timestamp,
        "message": [{"type": "text", "data": {"text": text}}],
        "raw_message": text,
        "sender": _sender(user_id, nickname),
    }


def group_command(
    *,
    group_id: int,
    user_id: int,
    text: str = "/ping",
    message_id: int = 1,
    self_id: int = FAKE_BOT_ID,
    timestamp: int | None = None,
    nickname: str = DEFAULT_NICKNAME,
) -> dict[str, Any]:
    """构造 ``@bot /command`` 事件（命令路由的入口形态）"""
    return group_message(
        group_id=group_id,
        user_id=user_id,
        text=text,
        message_id=message_id,
        at=True,
        self_id=self_id,
        timestamp=timestamp,
        nickname=nickname,
    )
