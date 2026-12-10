"""模型多模态输入能力描述与按能力裁剪消息

从 ``chat.py`` 抽出，供 ``increment_context`` / 通知渲染等不依赖聊天服务
的模块复用；``chat.py`` 仍保留同名导入，外部调用点不变。
"""

from dataclasses import dataclass
from typing import Any, Dict

from atribot.core.type.llm_message_types import ChatContentPart, ChatMessages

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
    def from_model_info(cls, model_info: Dict[str, Any] | None) -> "MediaCapability":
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


__all__ = [
    "MediaCapability",
    "has_media_parts",
    "strip_unsupported_media",
]
