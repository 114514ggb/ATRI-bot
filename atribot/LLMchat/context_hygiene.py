"""上下文清洗：保证复用上一轮消息时结构合法。

LLM 的 tool call 消息有严格配对要求：一条 ``AssistantMessage(tool_calls)`` 后面必须紧跟
与之一一对应的 ``ToolMessage``。中断 / 抢占 / 部分执行都会留下"半个 step"，
直接回灌给模型会得到非法 payload。

本模块直接面向 ``ChatContext`` / ``BaseMessage`` 清洗残缺结构，不改动正常消息；
``UserMessage`` 原样保留，调用方无需另外拼一条 user 消息。
"""
from collections.abc import Iterable
from logging import Logger
from typing import Any

from atribot.LLMchat.agent.context.context import ChatContext
from atribot.LLMchat.agent.message import (
    AssistantMessage,
    BaseMessage,
    TextSegment,
    ToolMessage,
    UserMessage,
    message_from_openai_dict,
)
from atribot.LLMchat.MCP.tool_repeat_guard import strip_hint_from_tool_message


def _as_base_messages(
    messages: ChatContext | Iterable[BaseMessage | dict[str, Any]] | None,
) -> list[BaseMessage]:
    if messages is None:
        return []
    if isinstance(messages, ChatContext):
        return list(messages.messages)
    return [message_from_openai_dict(m) for m in messages]


def _call_ids(message: AssistantMessage) -> list[str]:
    """取出一条 AssistantMessage 里 tool_call 的 ID 列表（缺失时用工具名兜底）"""
    ids: list[str] = []
    for tool_call in message.tool_calls or []:
        if not isinstance(tool_call, dict):
            continue
        function = tool_call.get("function") or {}
        ids.append(str(tool_call.get("id") or function.get("name") or ""))
    return ids


def has_completed_steps(
    messages: ChatContext | Iterable[BaseMessage | dict[str, Any]] | None,
) -> bool:
    """判断清洗后的上下文里是否存在已完成的 assistant 步骤

    Args:
        messages: 上下文对象或消息序列

    Returns:
        bool: 包含至少一条 ``AssistantMessage`` 时返回 True
    """
    return any(isinstance(msg, AssistantMessage) for msg in _as_base_messages(messages))


def merge_boundary_user_turns(
    base: ChatContext | Iterable[BaseMessage | dict[str, Any]],
    extra: ChatContext | Iterable[BaseMessage | dict[str, Any]],
) -> ChatContext:
    """合并 ``base`` 末尾与 ``extra`` 开头相接的两条 ``UserMessage``，返回新 ``ChatContext``

    Args:
        base: 前置上下文或消息序列
        extra: 待追加的上下文或消息序列

    Returns:
        ChatContext: 合并边界 ``UserMessage`` 后的新上下文
    """
    base_list = _as_base_messages(base)
    extra_list = _as_base_messages(extra)

    ctx = ChatContext()
    if (
        not base_list
        or not extra_list
        or not isinstance(base_list[-1], UserMessage)
        or not isinstance(extra_list[0], UserMessage)
    ):
        ctx.extend(base_list)
        ctx.extend(extra_list)
        return ctx

    head_msg = base_list[-1]
    tail_msg = extra_list[0]
    head = head_msg.content
    tail = tail_msg.content

    if isinstance(head, str) and isinstance(tail, str):
        merged_user = UserMessage(content=f"{head}\n\n{tail}" if head else tail)
    else:
        head_parts = list(head) if isinstance(head, list) else ([TextSegment(head)] if head else [])
        tail_parts = list(tail) if isinstance(tail, list) else ([TextSegment(tail)] if tail else [])
        merged_user = UserMessage(content=[*head_parts, *tail_parts])

    ctx.extend(base_list[:-1])
    ctx.append(merged_user)
    ctx.extend(extra_list[1:])
    return ctx


def sanitize_tool_messages(
    messages: ChatContext | Iterable[BaseMessage | dict[str, Any]] | None,
    log: Logger | None = None,
    *,
    drop_partial_tail: bool = False,
) -> ChatContext:
    """裁掉残缺 / 孤立的工具调用消息，返回新 ``ChatContext``

    规则（以完整 step 为单位保留）：
    - ``AssistantMessage(tool_calls)`` 缺少任一配对 ``ToolMessage`` 结果 → 整步丢弃
    - 没有配对 ``AssistantMessage(tool_calls)`` 的 ``ToolMessage`` → 丢弃
    - ``drop_partial_tail`` 为真时，末尾未完成的纯文本 ``AssistantMessage`` 整条丢弃
    - 其余消息（含 ``UserMessage``）原样保留

    Args:
        messages: 待清洗的上下文或消息序列
        log: 可选日志器，用于记录清洗详情
        drop_partial_tail: 是否丢弃末尾无工具调用的半截 ``AssistantMessage``

    Returns:
        ChatContext: 结构合法的新上下文对象
    """
    source = _as_base_messages(messages)
    if not source:
        return ChatContext()

    cleaned: list[BaseMessage] = []
    changed = False
    index = 0
    total = len(source)

    while index < total:
        message = source[index]

        if isinstance(message, ToolMessage):
            changed = True
            index += 1
            continue

        tool_call_ids = _call_ids(message) if isinstance(message, AssistantMessage) else []
        if not tool_call_ids:
            cleaned.append(message)
            index += 1
            continue

        results: dict[str, ToolMessage] = {}
        cursor = index + 1
        while cursor < total and isinstance(source[cursor], ToolMessage):
            tool_msg = source[cursor]
            assert isinstance(tool_msg, ToolMessage)
            tool_call_id = str(tool_msg.tool_call_id or "")
            if tool_call_id in tool_call_ids and tool_call_id not in results:
                results[tool_call_id] = tool_msg
            else:
                changed = True
            cursor += 1

        missing = [cid for cid in tool_call_ids if cid not in results]
        if missing:
            changed = True
            if log is not None:
                log.warning(
                    "丢弃不完整的工具调用步骤: 缺失结果 %s (已拿到 %d/%d)",
                    missing,
                    len(results),
                    len(tool_call_ids),
                )
            index = cursor
            continue

        cleaned.append(message)
        for cid in tool_call_ids:
            t_msg = results[cid]
            cleaned_msg = strip_hint_from_tool_message(t_msg)
            if cleaned_msg is not t_msg:
                changed = True
            cleaned.append(cleaned_msg)
        index = cursor

    if drop_partial_tail and cleaned:
        last = cleaned[-1]
        if isinstance(last, AssistantMessage) and not last.tool_calls:
            cleaned.pop()
            changed = True
            if log is not None:
                log.debug("丢弃末尾未完成的 assistant 正文")

    if changed and log is not None:
        log.info("上下文清洗：%d 条 → %d 条", total, len(cleaned))

    out = ChatContext()
    out.extend(cleaned)
    return out
