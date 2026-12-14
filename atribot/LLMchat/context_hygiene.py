"""上下文清洗：保证复用上一轮消息时结构合法。

LLM 的 tool call 消息有严格配对要求：一条 ``assistant(tool_calls)`` 后面必须紧跟
与之一一对应的 ``tool`` 消息。中断 / 抢占 / 部分执行都会留下"半个 step"，
直接回灌给模型会得到非法 payload。

本模块只负责把这类残缺结构裁掉，不改动正常消息；user turn 原样保留，
调用方无需另外拼一条 user 消息（否则会与继承来的 user turn 重复）。
"""

from logging import Logger
from typing import Any

from atribot.core.type.llm_message_types import ChatMessages


def _call_ids(message: dict) -> list[str]:
    """取出一条 assistant 消息里 tool_call 的 ID 列表（缺失时用工具名兜底）"""
    ids: list[str] = []
    for tool_call in message.get("tool_calls") or []:
        if not isinstance(tool_call, dict):
            continue
        function = tool_call.get("function") or {}
        ids.append(str(tool_call.get("id") or function.get("name") or ""))
    return ids


def has_completed_steps(messages: ChatMessages) -> bool:
    """清洗后的消息里是否存在已完成的 assistant 步骤

    只有 ``user`` turn 说明上一轮什么都没产出（或步骤全被裁掉），
    此时继承它只会把一条旧的、没有被回答的提问塞进新轮上下文。

    Args:
        messages: 已经过清洗的消息列表

    Returns:
        bool: 是否存在至少一条 assistant 消息
    """
    return any(message.get("role") == "assistant" for message in messages)


def merge_user_content(base: Any, extra: Any) -> Any:
    """把 ``extra`` 的内容片段追加到 ``base`` 后面（纯文本用空行连接）

    多模态片段原样保留，只在原有片段之后追加，不做替换或降级。
    """
    if isinstance(base, str) and isinstance(extra, str):
        return f"{base}\n\n{extra}" if base else extra
    base_parts = base if isinstance(base, list) else [{"type": "text", "text": str(base or "")}]
    extra_parts = extra if isinstance(extra, list) else [{"type": "text", "text": str(extra or "")}]
    return [*base_parts, *extra_parts]


def merge_boundary_user_turns(base: ChatMessages, extra: ChatMessages) -> ChatMessages:
    """只合并 ``base`` 末尾与 ``extra`` 开头相接的两条 ``user`` 消息

    拼接继承的增量上下文与本轮提示时，被抢占轮次留下的 ``user`` turn 会紧挨着
    本轮 ``user`` 提示，这里把它们合成一条（内容前后相接），其它位置保持原样。

    Args:
        base: 前段消息（继承的增量上下文）
        extra: 后段消息（本轮提示）

    Returns:
        ChatMessages: 拼接后的列表
    """
    if not base or not extra:
        return [*base, *extra]
    if base[-1].get("role") != "user" or extra[0].get("role") != "user":
        return [*base, *extra]
    merged = {
        **base[-1],
        "content": merge_user_content(base[-1].get("content"), extra[0].get("content")),
    }
    return [*base[:-1], merged, *extra[1:]]


def sanitize_tool_messages(
    messages: ChatMessages,
    log: Logger | None = None,
    *,
    drop_partial_tail: bool = False,
) -> ChatMessages:
    """裁掉残缺 / 孤立的工具调用消息，返回新列表（无变化时返回原对象）

    规则（以完整 step 为单位保留）：

    - ``assistant(tool_calls)`` 缺少任一配对 ``tool`` 结果 → 整步丢弃
      （包括已经拿到的部分结果），避免模型看到"调了工具却没有回执"
    - 没有配对 ``assistant(tool_calls)`` 的 ``tool`` 消息 → 丢弃
    - ``drop_partial_tail`` 为真时，末尾未完成的纯文本 ``assistant``
      （中断 / 抢占点留下的半截正文）整条丢弃
    - 其余消息（含 ``user`` turn）原样保留

    Args:
        messages: 待清洗的上下文
        log: 可选日志器，用于记录裁剪情况
        drop_partial_tail: 是否丢弃末尾半截正文

    Returns:
        ChatMessages: 清洗后的消息列表；无需裁剪时返回入参本身
    """
    if not messages:
        return messages

    cleaned: ChatMessages = []
    changed = False
    index = 0
    total = len(messages)

    while index < total:
        message = messages[index]
        role = message.get("role")

        if role == "tool":
            #走到这里说明前面没有打开中的 tool_calls：孤儿 tool 消息
            changed = True
            index += 1
            continue

        tool_call_ids = _call_ids(message) if role == "assistant" else []
        if not tool_call_ids:
            cleaned.append(message)
            index += 1
            continue

        #收集紧随其后的 tool 结果
        results: dict[str, dict] = {}
        cursor = index + 1
        while cursor < total and messages[cursor].get("role") == "tool":
            tool_call_id = str(messages[cursor].get("tool_call_id") or "")
            if tool_call_id in tool_call_ids and tool_call_id not in results:
                results[tool_call_id] = messages[cursor]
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
        cleaned.extend(results[cid] for cid in tool_call_ids)
        index = cursor

    if drop_partial_tail and cleaned:
        #中断 / 抢占点留下的半截正文：没有 tool_calls 的末尾 assistant 整条丢弃
        last = cleaned[-1]
        if last.get("role") == "assistant" and not last.get("tool_calls"):
            cleaned.pop()
            changed = True
            if log is not None:
                log.debug("丢弃末尾未完成的 assistant 正文")

    if not changed:
        return messages

    if log is not None:
        log.info("上下文清洗：%d 条 → %d 条", total, len(cleaned))
    return cleaned
