"""测试通用辅助函数（非夹具）"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

_CONTEXT_LOGGER = logging.getLogger("atri-bot.TestContext")
"""测试上下文日志器（独占名称，便于在日志中搜索 ``TestContext``）"""

_ROLE_LABELS = {
    "system": "系统 system",
    "user": "用户 user",
    "assistant": "助手 assistant",
    "tool": "工具 tool",
}


def _format_text(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return f"{text[:max_chars]}\n...（已截断，共 {len(text)} 字符，仅显示前 {max_chars} 字符）"


def _format_content(content: Any, max_chars: int) -> list[str]:
    """把消息 content 转成适合日志阅读的若干行（多模态内容按片段展示）"""
    if content is None:
        return ["<空>"]
    if isinstance(content, str):
        return [_format_text(content, max_chars)]
    if isinstance(content, list):
        lines: list[str] = []
        for index, part in enumerate(content):
            if not isinstance(part, dict):
                lines.append(f"[{index}] {part!r}")
                continue
            part_type = part.get("type")
            if part_type == "text":
                lines.append(f"[{index}] text: {_format_text(str(part.get('text', '')), max_chars)}")
            elif part_type == "image_url":
                url = str((part.get("image_url") or {}).get("url", ""))
                lines.append(f"[{index}] image_url: {url[:120]}{'...' if len(url) > 120 else ''}")
            elif part_type == "input_audio":
                lines.append(f"[{index}] input_audio: {str(part)[:200]}")
            elif part_type == "video_url":
                lines.append(f"[{index}] video_url: {str(part)[:200]}")
            else:
                lines.append(f"[{index}] {part_type}: {str(part)[:200]}")
        return lines or ["<空列表>"]
    return [str(content)]


def _format_tool_arguments(arguments: Any) -> str:
    if not isinstance(arguments, str):
        return json.dumps(arguments, ensure_ascii=False)
    try:
        return json.dumps(json.loads(arguments), ensure_ascii=False)
    except (TypeError, json.JSONDecodeError):
        return arguments


def format_messages_for_log(messages: Any, *, max_chars: int = 4000) -> str:
    """把一组 LLM 消息格式化为人类可读的多行文本"""
    message_list = list(messages or [])
    lines = [f"共 {len(message_list)} 条消息"]
    for index, message in enumerate(message_list):
        if not isinstance(message, dict):
            lines.append(f"[{index}] {message!r}")
            continue
        role = str(message.get("role", ""))
        role_label = _ROLE_LABELS.get(role, role or "未知角色")
        meta: list[str] = []
        if name := message.get("name"):
            meta.append(f"name={name}")
        if tool_call_id := message.get("tool_call_id"):
            meta.append(f"tool_call_id={tool_call_id}")
        suffix = f" ({', '.join(meta)})" if meta else ""
        lines.append(f"[{index}] {role_label}{suffix}")

        if "content" in message and message.get("content") is not None:
            lines.append("    content:")
            lines.extend(f"      {line}" for line in _format_content(message.get("content"), max_chars))

        if reasoning := message.get("reasoning_content"):
            lines.append("    reasoning_content:")
            lines.extend(f"      {line}" for line in _format_content(reasoning, max_chars))

        if tool_calls := message.get("tool_calls"):
            lines.append("    tool_calls:")
            for call in tool_calls:
                if not isinstance(call, dict):
                    lines.append(f"      - {call!r}")
                    continue
                function = call.get("function") or {}
                name = function.get("name", "")
                arguments = _format_tool_arguments(function.get("arguments", "{}"))
                lines.append(f"      - id={call.get('id')} name={name} arguments={arguments}")
    return "\n".join(lines)


def log_context(title: str, messages: Any, *, max_chars: int = 4000) -> None:
    """以 INFO 级别打印人类可读的上下文（测试用，检索关键字 ``TestContext``）"""
    _CONTEXT_LOGGER.info(
        "\n==================== %s ====================\n%s\n==================== %s 结束 ====================",
        title,
        format_messages_for_log(messages, max_chars=max_chars),
        title,
    )


def trace_chat_contexts(bot: Any, monkeypatch: Any) -> None:
    """在测试里给 GroupChat/PrivateChat 与轮次抢占加日志，打印临时上下文"""
    for chat_name, chat in (("GroupChat", getattr(bot, "group_chat", None)), ("PrivateChat", getattr(bot, "private_chat", None))):
        if chat is None:
            continue
        original_build = chat._build_increment_messages
        original_request = chat._request_model_with_fallback_

        def _build(inherited: Any, prompt: Any, uid: str, _original: Any = original_build, _name: str = chat_name) -> Any:
            merged = _original(inherited, prompt, uid)
            log_context(
                f"{_name} 本轮临时上下文 increment_messages（uid={uid[:8]}，继承 {len(inherited or [])} 条）",
                merged.to_openai_list(),
            )
            return merged

        async def _request(*args: Any, _original: Any = original_request, _name: str = chat_name, **kwargs: Any) -> Any:
            request = kwargs.get("request")
            if request is None:
                for value in args:
                    if hasattr(value, "increment_messages"):
                        request = value
                        break
            if request is not None:
                uid = kwargs.get("uid") or (args[2] if len(args) > 2 else "")
                inc = getattr(request, "increment_messages", None)
                log_context(
                    f"{_name} 本轮实际请求的增量上下文（uid={str(uid)[:8]}，model={getattr(request, 'model', '?')}）",
                    inc.to_openai_list() if hasattr(inc, "to_openai_list") else (inc or []),
                )
            return await _original(*args, **kwargs)

        monkeypatch.setattr(chat, "_build_increment_messages", _build)
        monkeypatch.setattr(chat, "_request_model_with_fallback_", _request)

    turns = getattr(getattr(bot, "chat_manager", None), "turns", None)
    if turns is not None:
        original_preempt = turns._preempt

        async def _preempt(handle: Any, _original: Any = original_preempt) -> Any:
            inherited, user_message = await _original(handle)
            log_context(
                f"被抢占轮次交给下一轮的临时上下文（key={handle.key}，epoch={handle.epoch}）",
                inherited,
            )
            if user_message:
                _CONTEXT_LOGGER.info("被抢占轮次累积的写回 user_message:\n    %s", user_message)
            return inherited, user_message

        monkeypatch.setattr(turns, "_preempt", _preempt)


def log_shared_contexts(bot: Any) -> None:
    """打印测试结束时聊天器里共享上下文的状态"""
    chat_manager = getattr(bot, "chat_manager", None)
    if chat_manager is None:
        return
    for group_id, context in getattr(chat_manager, "group_dict", {}).items():
        chat_context = getattr(context, "chat_context", None)
        log_context(
            f"最终共享上下文 group:{group_id}",
            chat_context.to_history_dicts() if chat_context is not None else [],
        )
    for user_id, context in getattr(chat_manager, "private_dict", {}).items():
        chat_context = getattr(context, "chat_context", None)
        log_context(
            f"最终共享上下文 private:{user_id}",
            chat_context.to_history_dicts() if chat_context is not None else [],
        )


async def wait_until(
    predicate: Callable[[], Any],
    *,
    timeout: float = 5.0,
    interval: float = 0.02,
    message: str = "",
) -> None:
    """轮询等待 ``predicate()`` 返回真值

    用于等待异步链路（队列消费、DB 写入）跑完，避免用例里写死 ``sleep``。

    Args:
        predicate: 同步判定函数
        timeout: 超时秒数
        interval: 轮询间隔秒数
        message: 超时时的断言信息

    Raises:
        AssertionError: 超时仍未满足
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return
        await asyncio.sleep(interval)
    if not predicate():
        raise AssertionError(message or f"等待超时({timeout}s)")


async def wait_for_coro(
    factory: Callable[[], Awaitable[bool]],
    *,
    timeout: float = 5.0,
    interval: float = 0.02,
    message: str = "",
) -> None:
    """轮询等待异步判定函数返回真值

    Args:
        factory: 返回 awaitable[bool] 的函数
        timeout: 超时秒数
        interval: 轮询间隔秒数
        message: 超时时的断言信息

    Raises:
        AssertionError: 超时仍未满足
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if await factory():
            return
        await asyncio.sleep(interval)
    if not await factory():
        raise AssertionError(message or f"等待超时({timeout}s)")
