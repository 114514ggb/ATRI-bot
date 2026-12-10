"""合成消息信封

通知类入口（后台任务、沙盒 shell、子代理收尾）只有「会话目标」，没有真实
平台事件。而 :class:`~atribot.LLMchat.chat.ChatIncrementRunner` 仍需要一个信封：

- ``GenerationRequestSimplify.message_data`` → 本地工具的 ``message_data`` 注入
  与 ``chat_scope`` 工具筛选；
- ``reply_conduct`` / ``deliver_*`` / 兜底发送 → 出站目标；
- ``set_input_status`` 复位。

这里用目标 + 发送客户端现场合成一个最小但**合法**的信封：``primeval`` 是
可被 ``OneBotEvent.from_dict`` 解析的最小字典（缺 ``message_id`` / ``user_id``
时会退回 0，不会像 ``None`` 那样让格式化路径抛错），因此会持久化
``message_data.primeval`` 的工具（如 ``schedule_self_trigger``）不会拿到空壳。

与真实信封的唯一差别是它不承载具体某条消息（消息段为空），因此
``reply_text()`` 不会引用真实消息。通知链上的回复目标来自模型响应里的
``reply_message_id``，与此处无关。
"""

import time
from typing import Any

from atribot.core.platform.onebot.message_event import OneBotMessageEvent
from atribot.core.platform.send_client import SendClientBase
from atribot.core.type.onebot_event_types import OneBotEvent


def build_primeval(
    *,
    group_id: int | None,
    user_id: int | None,
    self_id: int | None = None,
) -> dict[str, Any]:
    """构造最小可解析的 OneBot 原始事件字典

    Args:
        group_id: 群号；``None`` 表示私聊
        user_id: 用户 QQ，可为 ``None``
        self_id: bot 自身 QQ 号（``config.account.id``），未知时用 0

    Returns:
        可直接传给 ``OneBotEvent.from_dict`` 的字典
    """
    primeval: dict[str, Any] = {
        "time": int(time.time()),
        "self_id": int(self_id or 0),
        "post_type": "message",
        "message_type": "group" if group_id is not None else "private",
        "message": [],
        "raw_message": "",
        "sender": {},
    }
    if group_id is not None:
        primeval["group_id"] = group_id
    if user_id is not None:
        primeval["user_id"] = user_id
    return primeval


def build_synthetic_event(
    *,
    group_id: int | None,
    user_id: int | None,
    send_client: SendClientBase,
    source: str = "",
    self_id: int | None = None,
) -> OneBotMessageEvent:
    """合成一条不带具体消息的信封

    Args:
        group_id: 群号；``None`` 表示私聊
        user_id: 用户 QQ，可为 ``None``（群级通知）
        send_client: 发送客户端，决定消息从哪个平台发出
        source: 平台来源标识
        self_id: bot 自身 QQ 号，未知时用 0

    Returns:
        OneBotMessageEvent: 具备目标信息、可安全用于工具注入的信封
    """
    primeval = build_primeval(group_id=group_id, user_id=user_id, self_id=self_id)
    return OneBotMessageEvent(
        event=OneBotEvent.from_dict(primeval),
        send_client=send_client,
        source=source,
    )


__all__ = ["build_primeval", "build_synthetic_event"]
