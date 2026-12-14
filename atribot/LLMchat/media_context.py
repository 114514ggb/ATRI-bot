"""工具消息多模态内容的上下文折叠。

工具结果中的图片/音频/视频只在当前生成轮次有效；写回长期上下文时替换为
文字占位符，避免 base64 膨胀数据库并被后续轮次反复发送。
"""

from dataclasses import dataclass
from typing import Any, Dict, Iterable

from atribot.core.type.llm_message_types import ChatContentPart, ChatMessages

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


def strip_unsupported_media(
    messages: ChatMessages,
    capability: MediaCapability,
) -> ChatMessages:
    """剔除目标模型不支持的多模态片段

    Args:
        messages: 消息列表
        capability: 目标模型的多模态能力

    Returns:
        ChatMessages: 处理后的消息列表；无需剔除时返回原列表
    """
    stripped: ChatMessages = []
    changed = False

    for message in messages:
        content = message.get("content")
        if not isinstance(content, list):
            stripped.append(message)
            continue

        message_changed = False
        new_content: list[ChatContentPart] = []
        for part in content:
            part_type = part.get("type") if isinstance(part, dict) else None
            media = _MEDIA_PARTS.get(part_type)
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


def has_media_parts(messages: ChatMessages | None) -> bool:
    """消息里是否含有受模型能力控制的多模态片段"""
    for message in messages or []:
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if isinstance(part, dict) and part.get("type") in _MEDIA_PARTS:
                return True
    return False


def collapse_tool_media(messages: ChatMessages) -> ChatMessages:
    """折叠 tool 消息中的媒体片段，返回新列表且不修改输入对象。

    仅处理 ``role == "tool"`` 的 content 列表；user 消息与纯文本 tool 消息
    原样保留。没有媒体时返回原列表，避免无意义拷贝。
    """
    collapsed: ChatMessages = []
    changed = False

    for message in messages:
        content = message.get("content")
        if message.get("role") != "tool" or not isinstance(content, list):
            collapsed.append(message)
            continue

        new_content: str = ""
        message_changed = False
        for part in content:
            if not isinstance(part, dict) or not isinstance(part.get("type"), str):
                message_changed = True
                continue
            part_type = part["type"]
            if part_type in MEDIA_PART_PLACEHOLDERS:
                new_content += MEDIA_PART_PLACEHOLDERS[part_type]
                message_changed = True
            elif part_type == "text" and isinstance(part.get("text"), str):
                new_content += part["text"]
            else:
                message_changed = True
        if not message_changed:
            collapsed.append(message)
            continue
        collapsed.append({**message, "content": new_content})
        changed = True

    return collapsed if changed else messages


def collapse_agent_context_media(messages: Iterable[Any]) -> int:
    """折叠 Agent ``ToolMessage`` 中的媒体段，原地更新并刷新请求缓存。

    WebUI 的 ``AgentContext`` 在内存中跨轮复用，仅落库时折叠仍会把 base64
    带入下一轮请求，因此需要在每轮结束时直接折叠内存中的工具消息。

    Returns:
        被折叠的媒体段数量。
    """
    from atribot.LLMchat.agent.message import TextSegment, ToolMessage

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
