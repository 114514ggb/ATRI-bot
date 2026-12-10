"""工具/后台任务的通知投递入口

工具层（沙盒、Shell 等）不能直接把通知塞进增量上下文——它们需要「哪个聊天
服务负责这个会话」以及一个可用的发送客户端。这里提供唯一的惰性入口：

- 顶层不 import ``atribot.LLMchat.chat``，避免工具模块因导入链失败整体消失
  （工具经 ``exec_module`` 执行且异常会被静默吞掉）；
- ``container`` 也在函数体内访问，遵循沙盒工具「顶层禁止取容器服务」的约束。

公开 API 只收「会话目标」，不再需要伪造平台事件：群用 ``group_id``（可再带
``user_id`` 落到该用户的增量上下文），私聊只给 ``user_id``。

用法::

    from atribot.LLMchat.notify import notify_chat

    # 群通知（群级增量上下文）
    await notify_chat("后台命令已完成：exit_code=0", group_id=123456, kind="shell")

    # 群里的某个用户（用户级增量上下文）
    await notify_chat("你的任务完成了", group_id=123456, user_id=789)

    # 私聊通知
    await notify_chat("任务完成", user_id=789, commit_text="后台任务 echo hi 已完成")

``send_client`` 不传时按 ``source`` 从 :class:`PlatformManager` 解析（来源不可用
则回退到任一可用适配器）；WebUI / 测试等场景可显式传入。
"""

from logging import Logger
from typing import Any, Sequence

from atribot.core.platform.manager import PlatformManager
from atribot.core.platform.send_client import SendClientBase
from atribot.core.service_container import container
from atribot.core.type.chat_message_types import MessageSegment
from atribot.core.type.chat_target import ChatTarget

log = container.get_by_type(Logger).getChild("Notify")


def _resolve_send_client(source: str) -> Any | None:
    """按来源平台解析发送客户端；无法解析时记录日志并返回 None"""

    try:
        client = container.get_by_type(PlatformManager).resolve_send_client(source)
    except Exception as e:
        log.warning(f"解析发送客户端失败，通知被丢弃: {e}")
        return None

    if not isinstance(client, SendClientBase):
        log.warning("解析出的发送客户端类型不正确，通知被丢弃")
        return None
    return client


async def notify_chat(
    payload: str | Sequence[MessageSegment],
    *,
    group_id: int | None = None,
    user_id: int | None = None,
    source: str = "",
    target: ChatTarget | None = None,
    send_client: Any | None = None,
    kind: str = "tool",
    interrupt: bool = False,
    commit_text: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> bool:
    """把一条通知投递到目标会话所属的增量上下文

    Args:
        payload: 通知负载（纯文本或 MessageSegment 序列）
        group_id: 群号；``None`` 表示私聊
        user_id: 用户 QQ；群通知可省略（走群级上下文）
        source: 平台来源标识（``config.platforms.<name>.source_name``）
        target: 直接给定 :class:`ChatTarget`（与 ``group_id``/``user_id`` 二选一）
        send_client: 发送客户端；不传时按 ``source`` 解析
        kind: 来源类型（tool / shell / internal / user）
        interrupt: True 表示取消当前 run 并继承已有增量重跑
        commit_text: 写回长期上下文的文本；None 时按 payload 自动生成
        metadata: 附加信息（shell_id / record_id 等）

    Returns:
        bool: 是否成功投递

    Raises:
        ValueError: 既没有 ``target`` 也没有 ``group_id``/``user_id``，
            或两者同时给定
    """
    if target is not None:
        if group_id is not None or user_id is not None:
            raise ValueError("notify_chat: target 与 group_id/user_id 只能二选一")
    else:
        target = ChatTarget(group_id=group_id, user_id=user_id, source=source)

    if not container.exists("GroupChat") or not container.exists("PrivateChat"):
        log.warning("聊天服务尚未解析，通知被丢弃")
        return False

    if send_client is None:
        send_client = _resolve_send_client(target.source)
        if send_client is None:
            return False

    if target.group_id is not None:
        from atribot.LLMchat.chat import GroupChat

        chat = container.get_by_type(GroupChat)
    else:
        from atribot.LLMchat.chat import PrivateChat

        chat = container.get_by_type(PrivateChat)

    return await chat.notify(
        target,
        payload,
        send_client=send_client,
        kind=kind,
        interrupt=interrupt,
        commit_text=commit_text,
        metadata=metadata,
    )


__all__ = ["notify_chat"]
