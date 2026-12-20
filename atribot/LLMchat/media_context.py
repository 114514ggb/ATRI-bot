"""工具消息多模态内容的上下文折叠。

工具结果中的图片/音频/视频只在当前生成轮次有效；写回长期上下文时替换为
文字占位符，避免 base64 膨胀数据库并被后续轮次反复发送。
"""
from dataclasses import dataclass
from typing import Any, Dict, Iterable

from atribot.LLMchat.agent.context.context import BaseContext, ChatContext
from atribot.LLMchat.agent.message import (
    BaseMessage,
    TextSegment,
    ToolMessage,
    UserMessage,
    message_from_openai_dict,
)

MEDIA_PART_PLACEHOLDERS: dict[str, str] = {
    "image_url": "[图片内容已折叠]",
    "input_audio": "[音频内容已折叠]",
    "video_url": "[视频内容已折叠]",
    "file": "[文件内容已折叠]",
}


_MEDIA_PARTS = {
    "image_url": ("visual_sense", "[图片已省略:未识别成功]"),
    "input_audio": ("audio_sense", "[音频已省略:未识别成功]"),
    "video_url": ("video_sense", "[视频已省略:未识别成功]"),
}
"""多模态片段的类型标识、对应能力字段与占位文本"""


@dataclass(frozen=True, slots=True)
class MediaCapability:
    """模型的多模态输入能力（字段与供应商配置一致）"""

    visual_sense: bool = False
    audio_sense: bool = False
    video_sense: bool = False

    @classmethod
    def from_model_info(cls, model_info: Dict[str, Any] | None) -> MediaCapability:
        """从供应商模型配置中读取能力标记"""
        info = model_info or {}
        return cls(**{
            field: bool(info.get(field, False))
            for field, _ in _MEDIA_PARTS.values()
        })


def strip_unsupported_media_in_dicts(
    messages: list[dict[str, Any]],
    capability: MediaCapability,
) -> list[dict[str, Any]]:
    """剔除 OpenAI 请求消息列表中目标模型不支持的多模态片段

    Args:
        messages: OpenAI 兼容的消息字典列表
        capability: 目标模型的多模态能力描述

    Returns:
        list[dict[str, Any]]: 替换不支持片段后的消息列表；若无变化则原样返回输入列表
    """
    stripped: list[dict[str, Any]] = []
    changed = False

    for message in messages:
        content = message.get("content")
        if not isinstance(content, list):
            stripped.append(message)
            continue

        message_changed = False
        new_content: list[dict[str, Any]] = []
        for part in content:
            part_type = part.get("type") if isinstance(part, dict) else None
            media = _MEDIA_PARTS.get(part_type)  # type: ignore[arg-type]
            if media is not None and not getattr(capability, media[0]):
                new_content.append({"type": "text", "text": media[1]})
                message_changed = True
            else:
                new_content.append(part)

        if message_changed:
            stripped.append({**message, "content": new_content})
            changed = True
        else:
            stripped.append(message)

    return stripped if changed else messages


def strip_unsupported_media(
    context: ChatContext,
    capability: MediaCapability,
) -> ChatContext:
    """剔除 ``ChatContext`` 中目标模型不支持的多模态段，返回新 ``ChatContext``

    Args:
        context: 源聊天上下文
        capability: 目标模型的多模态能力描述

    Returns:
        ChatContext: 替换不支持多模态段后的新上下文副本
    """
    out = context.copy()
    new_messages: list[BaseMessage] = []

    for msg in out.messages:
        if isinstance(msg, (UserMessage, ToolMessage)) and isinstance(msg.content, list):
            new_segs = []
            changed = False
            for seg in msg.content:
                part_type = seg.to_dict().get("type")
                media = _MEDIA_PARTS.get(part_type)  # type: ignore[arg-type]
                if media is not None and not getattr(capability, media[0]):
                    new_segs.append(TextSegment(media[1]))
                    changed = True
                else:
                    new_segs.append(seg)
            if changed:
                if isinstance(msg, UserMessage):
                    new_messages.append(UserMessage(content=new_segs))
                else:
                    new_messages.append(
                        ToolMessage(
                            name=msg.name,
                            tool_call_id=msg.tool_call_id,
                            content=new_segs,
                        )
                    )
                continue
        new_messages.append(msg)

    out.messages.clear()
    out.messages.extend(new_messages)
    return out


def has_media_parts(context: BaseContext | Iterable[BaseMessage | dict[str, Any]] | None) -> bool:
    """判断上下文消息里是否含有受模型能力控制的多模态片段

    Args:
        context: 上下文对象或消息序列

    Returns:
        bool: 包含图片/音频/视频片段时返回 True
    """
    if context is None:
        return False
    items = context.messages if isinstance(context, BaseContext) else context
    for item in items:
        msg = message_from_openai_dict(item) if isinstance(item, dict) else item
        content = getattr(msg, "content", None)
        if not isinstance(content, list):
            continue
        for seg in content:
            part_type = seg.to_dict().get("type") if hasattr(seg, "to_dict") else None
            if part_type in _MEDIA_PARTS:
                return True
    return False


def collapse_tool_media(
    messages: BaseContext | Iterable[BaseMessage | dict[str, Any]],
) -> list[BaseMessage]:
    """折叠 ``ToolMessage`` 中的媒体片段为纯文本，返回新的 ``BaseMessage`` 列表且不修改原对象

    Args:
        messages: 上下文对象或消息序列

    Returns:
        list[BaseMessage]: 折叠媒体段后的新消息列表
    """
    source = messages.messages if isinstance(messages, BaseContext) else messages
    collapsed: list[BaseMessage] = []

    for raw in source:
        msg = message_from_openai_dict(raw) if isinstance(raw, dict) else raw
        if not isinstance(msg, ToolMessage) or not isinstance(msg.content, list):
            collapsed.append(msg)
            continue

        text_parts: list[str] = []
        changed = False
        for seg in msg.content:
            seg_dict = seg.to_dict()
            part_type = seg_dict.get("type")
            if part_type in MEDIA_PART_PLACEHOLDERS:
                text_parts.append(MEDIA_PART_PLACEHOLDERS[part_type])
                changed = True
            elif isinstance(seg, TextSegment):
                text_parts.append(seg.text)
            else:
                changed = True

        if not changed:
            collapsed.append(msg)
        else:
            collapsed.append(
                ToolMessage(
                    name=msg.name,
                    tool_call_id=msg.tool_call_id,
                    content="".join(text_parts),
                )
            )

    return collapsed


def collapse_agent_context_media(messages: Iterable[BaseMessage]) -> int:
    """折叠 Agent ``ToolMessage`` 中的媒体段，原地更新并刷新请求缓存。

    Returns:
        被折叠的媒体段数量。
    """
    count = 0
    for message in messages:
        if not isinstance(message, ToolMessage) or not isinstance(message.content, list):
            continue
        new_segments = [
            TextSegment(MEDIA_PART_PLACEHOLDERS[segment.to_dict()["type"]])
            if segment.to_dict().get("type") in MEDIA_PART_PLACEHOLDERS
            else segment
            for segment in message.content
        ]
        replaced = sum(new is not old for new, old in zip(new_segments, message.content, strict=True))
        if not replaced:
            continue
        message.content = new_segments
        message.refresh_cache()
        count += replaced
    return count


def summarize_tool_result(result: Any, limit: int = 2000) -> str:
    """将工具结果转为适合事件/日志展示的短文本，不展开媒体 base64。"""
    if not isinstance(result, list):
        return str(result)[:limit]

    parts: list[str] = []
    for part in result:
        if hasattr(part, "to_dict"):
            part = part.to_dict()
        if not isinstance(part, dict):
            parts.append(str(part))
            continue
        part_type = part.get("type")
        if part_type == "text":
            parts.append(str(part.get("text", "")))
            continue
        parts.append(MEDIA_PART_PLACEHOLDERS.get(part_type, f"[{part_type or 'unknown'}]"))
    return "".join(parts)[:limit]
