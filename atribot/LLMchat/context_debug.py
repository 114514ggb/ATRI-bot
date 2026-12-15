"""调试用上下文日志格式化

仅用于排查上下文问题：把 LLM 消息列表格式化为人类可读的多行文本，
并对图片 / 音频 / 视频等 base64 内容只打印摘要，避免日志被二进制刷爆。

上传 / 发布前可以直接注释掉调用点，或把 ``CONTEXT_DEBUG_ENABLED`` 改为 ``False``。
"""

from __future__ import annotations

import json
import re
from logging import Logger
from typing import Any

CONTEXT_DEBUG_ENABLED = True
"""调试上下文日志总开关：上传前改为 False 即可整体关闭"""

_ROLE_LABELS = {
    "system": "系统 system",
    "user": "用户 user",
    "assistant": "助手 assistant",
    "tool": "工具 tool",
}


_DATA_URI_BASE64 = re.compile(
    r"(data:[\w.+-]+/[\w.+-]+;base64,)([A-Za-z0-9+/=]{64,})"
)


def _sanitize_base64_text(text: str) -> str:
    """把字符串里的 data URI base64 载荷替换成长度摘要"""
    if "base64," not in text:
        return text
    return _DATA_URI_BASE64.sub(
        lambda match: f"{match.group(1)}<base64 {len(match.group(2))} 字符>",
        text,
    )


def _truncate(text: str, max_chars: int) -> str:
    text = _sanitize_base64_text(text)
    if len(text) <= max_chars:
        return text
    return f"{text[:max_chars]}\n...（已截断，共 {len(text)} 字符，仅显示前 {max_chars} 字符）"


def _format_url(url: str, max_chars: int = 200) -> str:
    """压缩 data: URI 里的大段 base64，只保留 MIME 与数据长度"""
    if url.startswith("data:") and "," in url:
        header, payload = url.split(",", 1)
        return f"{header},<数据 {len(payload)} 字符>"
    if len(url) > max_chars:
        return f"{url[:max_chars]}...（共 {len(url)} 字符）"
    return url


def _format_part(part: Any, index: int, max_chars: int) -> str:
    if not isinstance(part, dict):
        return f"[{index}] {part!r}"

    part_type = part.get("type")
    if part_type == "text":
        return f"[{index}] text: {_truncate(str(part.get('text', '')), max_chars)}"
    if part_type == "image_url":
        image = part.get("image_url") or {}
        url = _format_url(str(image.get("url", "")))
        detail = image.get("detail")
        detail_text = f" detail={detail}" if detail else ""
        return f"[{index}] image_url: {url}{detail_text}"
    if part_type == "input_audio":
        audio = part.get("input_audio") or {}
        data = str(audio.get("data", ""))
        fmt = audio.get("format", "")
        if data.startswith("data:") or data.startswith("http"):
            data_text = _format_url(data)
        else:
            data_text = f"<base64 {len(data)} 字符>"
        return f"[{index}] input_audio: format={fmt} data={data_text}"
    if part_type == "video_url":
        video = part.get("video_url") or {}
        return f"[{index}] video_url: {_format_url(str(video.get('url', '')))}"
    if part_type == "file":
        file_info = part.get("file") or {}
        return (
            f"[{index}] file: url={_format_url(str(file_info.get('url', '')))}"
            f" mime_type={file_info.get('mime_type', '')}"
        )
    return f"[{index}] {part_type}: {str(part)[:max_chars]}"


def _format_content(content: Any, max_chars: int) -> list[str]:
    if content is None:
        return ["<空>"]
    if isinstance(content, str):
        return [_truncate(content, max_chars)]
    if isinstance(content, list):
        lines = [
            _format_part(part, index, max_chars)
            for index, part in enumerate(content)
        ]
        return lines or ["<空列表>"]
    return [str(content)]


def _format_tool_arguments(arguments: Any, max_chars: int = 2000) -> str:
    if not isinstance(arguments, str):
        formatted = json.dumps(arguments, ensure_ascii=False)
    else:
        try:
            formatted = json.dumps(json.loads(arguments), ensure_ascii=False)
        except (TypeError, json.JSONDecodeError):
            formatted = arguments
    return _truncate(formatted, max_chars)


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
            lines.extend(
                f"      {line}"
                for line in _format_content(message.get("content"), max_chars)
            )

        if reasoning := message.get("reasoning_content"):
            lines.append("    reasoning_content:")
            lines.extend(
                f"      {line}"
                for line in _format_content(reasoning, max_chars)
            )

        if tool_calls := message.get("tool_calls"):
            lines.append("    tool_calls:")
            for call in tool_calls:
                if not isinstance(call, dict):
                    lines.append(f"      - {call!r}")
                    continue
                function = call.get("function") or {}
                name = function.get("name", "")
                arguments = _format_tool_arguments(function.get("arguments", "{}"), max_chars)
                lines.append(
                    f"      - id={call.get('id')} name={name} arguments={arguments}"
                )
    return "\n".join(lines)


def log_context_messages(
    logger: Logger,
    title: str,
    messages: Any,
    *,
    max_chars: int = 4000,
) -> None:
    """以 INFO 级别打印带分隔线的人类可读上下文

    调试用：上传前可注释掉调用点，或关闭 ``CONTEXT_DEBUG_ENABLED``。
    """
    if not CONTEXT_DEBUG_ENABLED:
        return
    logger.info(
        "\n==================== %s ====================\n%s\n"
        "==================== %s 结束 ====================",
        title,
        format_messages_for_log(messages, max_chars=max_chars),
        title,
    )
