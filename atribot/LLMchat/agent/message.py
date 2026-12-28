from __future__ import annotations

from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Deque, Dict, List, Literal, Optional

from atribot.common_utils.message_utils import estimate_message_tokens

if TYPE_CHECKING:
    from atribot.LLMchat.agent.context.context import BaseContext


class MessageSegment(ABC):
    """消息段基类"""
    @abstractmethod
    def to_dict(self) -> Dict[str, Any]:
        """将消息段转换为 OpenAI 等兼容平台的字典格式

        Returns:
            Dict[str, Any]: 消息段字典格式
        """
        pass


@dataclass(slots=True)
class TextSegment(MessageSegment):
    """纯文本消息段"""
    text: str
    _cached_dict: Dict[str, Any] = field(init=False)

    def __post_init__(self):
        self._cached_dict = {"type": "text", "text": self.text}

    def to_dict(self) -> Dict[str, Any]:
        return self._cached_dict


@dataclass(slots=True)
class ImageURLSegment(MessageSegment):
    """图片 URL 消息段"""
    url: str
    detail: str = "auto"
    _cached_dict: Dict[str, Any] = field(init=False)

    def __post_init__(self):
        self._cached_dict = {
            "type": "image_url",
            "image_url": {"url": self.url, "detail": self.detail}
        }

    def to_dict(self) -> Dict[str, Any]:
        return self._cached_dict


@dataclass(slots=True)
class ImageBase64Segment(MessageSegment):
    """图片 Base64 消息段"""
    data: str
    mime: str = "image/png"
    detail: str = "auto"
    _cached_dict: Dict[str, Any] = field(init=False)

    def __post_init__(self):
        self._cached_dict = {
            "type": "image_url",
            "image_url": {
                "url": f"data:{self.mime};base64,{self.data}",
                "detail": self.detail
            }
        }

    def to_dict(self) -> Dict[str, Any]:
        return self._cached_dict


@dataclass(slots=True)
class AudioSegment(MessageSegment):
    """音频输入消息段"""
    data: str
    fmt: str = "wav"
    _cached_dict: Dict[str, Any] = field(init=False)

    def __post_init__(self):
        self._cached_dict = {
            "type": "input_audio",
            "input_audio": {"data": self.data, "format": self.fmt}
        }

    def to_dict(self) -> Dict[str, Any]:
        return self._cached_dict


@dataclass(slots=True)
class VideoURLSegment(MessageSegment):
    """视频 URL 消息段"""
    url: str
    _cached_dict: Dict[str, Any] = field(init=False)

    def __post_init__(self):
        self._cached_dict = {"type": "video_url", "video_url": {"url": self.url}}

    def to_dict(self) -> Dict[str, Any]:
        return self._cached_dict


@dataclass(slots=True)
class VideoBase64Segment(MessageSegment):
    """视频 Base64 消息段"""
    data: str
    mime: str = "video/mp4"
    _cached_dict: Dict[str, Any] = field(init=False)

    def __post_init__(self):
        self._cached_dict = {
            "type": "video_url",
            "video_url": {"url": f"data:{self.mime};base64,{self.data}"}
        }

    def to_dict(self) -> Dict[str, Any]:
        return self._cached_dict


@dataclass(slots=True)
class FileSegment(MessageSegment):
    """文件消息段"""
    url: str
    mime: str = ""
    _cached_dict: Dict[str, Any] = field(init=False)

    def __post_init__(self):
        res: Dict[str, Any] = {"type": "file", "file": {"url": self.url}}
        if self.mime:
            res["file"]["mime_type"] = self.mime
        self._cached_dict = res

    def to_dict(self) -> Dict[str, Any]:
        return self._cached_dict


@dataclass(slots=True)
class BaseMessage(ABC):
    """消息实体基类"""
    role: Literal["system", "user", "assistant", "tool"]
    content: str | List[MessageSegment]
    
    @abstractmethod
    def to_openai_dict(self) -> Dict[str, Any]:
        """将消息转换为 OpenAI 等兼容平台的字典格式

        Returns:
            Dict[str, Any]: 消息字典格式
        """
        pass

    def estimate_tokens(self) -> int:
        """获取当前消息的估算 Token 数（带内部缓存）

        Returns:
            int: 单条消息估算 Token 数
        """
        if self._cached_tokens is None:
            self._cached_tokens = estimate_message_tokens(self.to_openai_dict())
        return self._cached_tokens


@dataclass(slots=True)
class SystemMessage(BaseMessage):
    """系统消息实体"""
    role: Literal["system"] = "system"
    content: str = ""
    _cached_openai_dict: Dict[str, Any] = field(init=False)
    _cached_tokens: Optional[int] = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self):
        self._cached_openai_dict = {"role": self.role, "content": self.content}

    def to_openai_dict(self) -> Dict[str, Any]:
        return self._cached_openai_dict


@dataclass(slots=True)
class UserMessage(BaseMessage):
    """用户消息实体,初始化了str就不要链式调用了,复杂格式添加后记得调用refresh_cache"""
    role: Literal["user"] = "user"
    content: str | List[MessageSegment] = field(default_factory=list)
    _cached_openai_dict: Dict[str, Any] = field(init=False)
    _cached_tokens: Optional[int] = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self):
        self.refresh_cache()

    def refresh_cache(self) -> UserMessage:
        """刷新内部缓存的 OpenAI 格式字典与 Token 估算缓存"""
        if isinstance(self.content, str):
            self._cached_openai_dict = {"role": self.role, "content": self.content}
        else:
            self._cached_openai_dict = {
                "role": self.role,
                "content": [seg.to_dict() for seg in self.content]
            }
        self._cached_tokens = None
        return self

    def to_openai_dict(self) -> Dict[str, Any]:
        return self._cached_openai_dict

    def add_text(self, text: str) -> UserMessage:
        """添加纯文本消息段

        Args:
            text: 文本内容

        Returns:
            Self,用于链式调用
        """
        self.content.append(TextSegment(text))
        self._cached_tokens = None
        return self

    def add_image_url(self, url: str, detail: str = "auto") -> UserMessage:
        """添加图片 URL 消息段

        Args:
            url: 图片 URL 地址
            detail: 图片细节级别(auto / low / high)

        Returns:
            Self,用于链式调用
        """
        self.content.append(ImageURLSegment(url=url, detail=detail))
        self._cached_tokens = None
        return self

    def add_image_base64(
        self, data: str, mime: str = "image/png", detail: str = "auto"
    ) -> UserMessage:
        """添加图片 Base64 消息段

        Args:
            data: Base64 编码的图片数据(不含前缀)
            mime: MIME 类型
            detail: 图片细节级别(auto / low / high)

        Returns:
            Self,用于链式调用
        """
        self.content.append(ImageBase64Segment(data=data, mime=mime, detail=detail))
        self._cached_tokens = None
        return self

    def add_audio(self, data: str, fmt: str = "wav") -> UserMessage:
        """添加音频输入消息段

        Args:
            data: Base64 编码的音频数据(不含前缀)
            fmt: 音频格式(wav / mp3 等)

        Returns:
            Self,用于链式调用
        """
        self.content.append(AudioSegment(data=data, fmt=fmt))
        self._cached_tokens = None
        return self

    def add_video_url(self, url: str) -> UserMessage:
        """添加视频 URL 消息段

        Args:
            url: 视频 URL 地址

        Returns:
            Self,用于链式调用
        """
        self.content.append(VideoURLSegment(url=url))
        self._cached_tokens = None
        return self

    def add_video_base64(self, data: str, mime: str = "video/mp4") -> UserMessage:
        """添加视频 Base64 消息段

        Args:
            data: Base64 编码的视频数据(不含前缀)
            mime: MIME 类型

        Returns:
            Self,用于链式调用
        """
        self.content.append(VideoBase64Segment(data=data, mime=mime))
        self._cached_tokens = None
        return self

    def add_file(self, url: str, mime: str = "") -> UserMessage:
        """添加文件消息段

        Args:
            url: 文件 URL 地址
            mime: MIME 类型(可选)

        Returns:
            Self,用于链式调用
        """
        self.content.append(FileSegment(url=url, mime=mime))
        self._cached_tokens = None
        return self

    def add_segment(self, segment: MessageSegment) -> UserMessage:
        """添加自定义消息段

        Args:
            segment: 任意 MessageSegment 子类实例

        Returns:
            Self,用于链式调用
        """
        self.content.append(segment)
        self._cached_tokens = None
        return self

    def clear(self) -> UserMessage:
        """清空所有消息段

        Returns:
            Self,用于链式调用
        """
        self.content = []
        self._cached_tokens = None
        return self


@dataclass(slots=True)
class AssistantMessage(BaseMessage):
    """助手消息实体,支持思考内容及工具调用"""
    role: Literal["assistant"] = "assistant"
    content: Optional[str] = None
    reasoning_content: Optional[str] = None
    extra_content: Optional[Dict[str, Any]] = None
    tool_calls: Optional[List[Dict[str, Any]]] = None
    _cached_openai_dict: Dict[str, Any] = field(init=False)
    _cached_tokens: Optional[int] = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self):
        res: Dict[str, Any] = {"role": self.role}
        if self.content is not None:
            res["content"] = self.content
        if self.reasoning_content is not None:
            res["reasoning_content"] = self.reasoning_content
        if self.extra_content is not None:
            res["extra_content"] = self.extra_content
        if self.tool_calls is not None:
            res["tool_calls"] = self.tool_calls
        self._cached_openai_dict = res

    def to_openai_dict(self) -> Dict[str, Any]:
        return self._cached_openai_dict


@dataclass(slots=True)
class ToolMessage(BaseMessage):
    """工具消息实体,支持链式添加消息段
    初始化了str就不要链式调用了
    
    """
    tool_call_id: str = field(kw_only=True) 
    name: str = ""
    role: Literal["tool"] = "tool"
    content: str | List[MessageSegment] = field(default_factory=list)
    _cached_openai_dict: Dict[str, Any] = field(init=False)
    _cached_tokens: Optional[int] = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self):
        self.refresh_cache()

    def refresh_cache(self) -> None:
        """刷新内部缓存的 OpenAI 格式字典与 Token 估算缓存"""
        res: Dict[str, Any] = {
            "role": self.role,
            "tool_call_id": self.tool_call_id,
        }
        # if self.name:
        #     res["name"] = self.name
        #Google不支持这个注释了
        if isinstance(self.content, str):
            res["content"] = self.content
        else:
            res["content"] = [seg.to_dict() for seg in self.content]
        self._cached_openai_dict = res
        self._cached_tokens = None

    def to_openai_dict(self) -> Dict[str, Any]:
        return self._cached_openai_dict

    def add_text(self, text: str) -> ToolMessage:
        """添加纯文本消息段

        Args:
            text: 文本内容

        Returns:
            Self,用于链式调用
        """
        self.content.append(TextSegment(text))
        self._cached_tokens = None
        return self

    def add_image_url(self, url: str, detail: str = "auto") -> ToolMessage:
        """添加图片 URL 消息段

        Args:
            url: 图片 URL 地址
            detail: 图片细节级别(auto / low / high)

        Returns:
            Self,用于链式调用
        """
        self.content.append(ImageURLSegment(url=url, detail=detail))
        self._cached_tokens = None
        return self

    def add_image_base64(
        self, data: str, mime: str = "image/png", detail: str = "auto"
    ) -> ToolMessage:
        """添加图片 Base64 消息段

        Args:
            data: Base64 编码的图片数据(不含前缀)
            mime: MIME 类型
            detail: 图片细节级别(auto / low / high)

        Returns:
            Self,用于链式调用
        """
        self.content.append(ImageBase64Segment(data=data, mime=mime, detail=detail))
        self._cached_tokens = None
        return self

    def add_audio(self, data: str, fmt: str = "wav") -> ToolMessage:
        """添加音频输入消息段

        Args:
            data: Base64 编码的音频数据(不含前缀)
            fmt: 音频格式(wav / mp3 等)

        Returns:
            Self,用于链式调用
        """
        self.content.append(AudioSegment(data=data, fmt=fmt))
        self._cached_tokens = None
        return self

    def add_video_url(self, url: str) -> ToolMessage:
        """添加视频 URL 消息段

        Args:
            url: 视频 URL 地址

        Returns:
            Self,用于链式调用
        """
        self.content.append(VideoURLSegment(url=url))
        self._cached_tokens = None
        return self

    def add_video_base64(self, data: str, mime: str = "video/mp4") -> ToolMessage:
        """添加视频 Base64 消息段

        Args:
            data: Base64 编码的视频数据(不含前缀)
            mime: MIME 类型

        Returns:
            Self,用于链式调用
        """
        self.content.append(VideoBase64Segment(data=data, mime=mime))
        self._cached_tokens = None
        return self

    def add_file(self, url: str, mime: str = "") -> ToolMessage:
        """添加文件消息段

        Args:
            url: 文件 URL 地址
            mime: MIME 类型(可选)

        Returns:
            Self,用于链式调用
        """
        self.content.append(FileSegment(url=url, mime=mime))
        self._cached_tokens = None
        return self

    def add_segment(self, segment: MessageSegment) -> ToolMessage:
        """添加自定义消息段

        Args:
            segment: 任意 MessageSegment 子类实例

        Returns:
            Self,用于链式调用
        """
        self.content.append(segment)
        self._cached_tokens = None
        return self

    def clear(self) -> ToolMessage:
        """清空所有消息段

        Returns:
            Self,用于链式调用
        """
        self.content = []
        self._cached_tokens = None
        return self


def segment_from_openai_dict(part: MessageSegment | Mapping[str, Any]) -> MessageSegment:
    """从 OpenAI content 片段字典还原 MessageSegment 实例

    Args:
        part: 已实例化的 ``MessageSegment`` 或 OpenAI content 片段字典

    Returns:
        MessageSegment: 对应的强类型消息段实例
    """
    if isinstance(part, MessageSegment):
        return part
    if not isinstance(part, Mapping):
        return TextSegment(str(part))

    part_type = part.get("type")
    if part_type == "text":
        return TextSegment(str(part.get("text") or ""))
    if part_type == "image_url":
        image_info = part.get("image_url") or {}
        url = str(image_info.get("url") or "")
        detail = str(image_info.get("detail") or "auto")
        return ImageURLSegment(url=url, detail=detail)
    if part_type == "input_audio":
        audio_info = part.get("input_audio") or {}
        return AudioSegment(
            data=str(audio_info.get("data") or ""),
            fmt=str(audio_info.get("format") or "wav"),
        )
    if part_type == "video_url":
        video_info = part.get("video_url") or {}
        return VideoURLSegment(url=str(video_info.get("url") or ""))
    if part_type == "file":
        file_info = part.get("file") or {}
        return FileSegment(
            url=str(file_info.get("url") or ""),
            mime=str(file_info.get("mime_type") or ""),
        )
    return TextSegment(str(part))


def content_from_openai(
    content: str | Sequence[MessageSegment | Mapping[str, Any]] | None,
) -> str | List[MessageSegment]:
    """将 OpenAI 消息 content（str 或片段序列）归一化为 BaseMessage 支持的 content

    Args:
        content: 原始字符串、消息段序列或 ``None``

    Returns:
        str | List[MessageSegment]: 归一化后的纯文本或 ``MessageSegment`` 列表
    """
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    return [segment_from_openai_dict(part) for part in content]


def _normalize_tool_calls(
    tool_calls_raw: Optional[Sequence[Mapping[str, Any]]],
) -> Optional[List[Dict[str, Any]]]:
    """规范化工具调用字典列表，补全缺失的 ``type="function"`` 字段

    Args:
        tool_calls_raw: 原始工具调用序列

    Returns:
        Optional[List[Dict[str, Any]]]: 归一化后的工具调用列表，无内容时返回 ``None``
    """
    if not tool_calls_raw:
        return None
    return [
        {**call, "type": call.get("type") or "function"}
        for call in tool_calls_raw
    ]


def message_from_openai_dict(item: BaseMessage | Mapping[str, Any]) -> BaseMessage:
    """从 OpenAI 消息字典构造对应的 BaseMessage 实体

    Args:
        item: 已实例化的 ``BaseMessage`` 或 OpenAI 消息字典

    Returns:
        BaseMessage: 对应角色的强类型消息实体
    """
    if isinstance(item, BaseMessage):
        return item

    role = item.get("role")
    raw_content = item.get("content")

    if role == "system":
        if isinstance(raw_content, str):
            text = raw_content
        elif isinstance(raw_content, Sequence):
            text = "".join(
                str(p.get("text") or "") if isinstance(p, Mapping) else str(p)
                for p in raw_content
            )
        else:
            text = str(raw_content or "")
        return SystemMessage(content=text)

    if role == "assistant":
        content_str = (
            None
            if raw_content is None
            else raw_content if isinstance(raw_content, str) else str(raw_content)
        )
        return AssistantMessage(
            content=content_str,
            reasoning_content=item.get("reasoning_content"),
            extra_content=item.get("extra_content"),
            tool_calls=_normalize_tool_calls(item.get("tool_calls")),
        )

    if role == "tool":
        return ToolMessage(
            tool_call_id=str(item.get("tool_call_id") or ""),
            name=str(item.get("name") or ""),
            content=content_from_openai(raw_content),
        )

    return UserMessage(content=content_from_openai(raw_content))


class MessageBuilder:
    """链式双端消息构建器

    基于 ``deque[MessageSegment]`` 支持左右双端追加多模态内容，
    自动合并相邻 ``TextSegment``，最终可直接产出 ``BaseMessage`` 实体或 OpenAI 兼容字典。
    """

    __slots__ = ("_role", "_parts")

    def __init__(self, role: Literal["system", "user", "assistant", "tool"] = "user") -> None:
        """初始化消息构建器

        Args:
            role: 消息角色(user / assistant / system / tool)
        """
        self._role: Literal["system", "user", "assistant", "tool"] = role
        self._parts: Deque[MessageSegment] = deque()

    def _last_is_text(self) -> bool:
        return bool(self._parts) and isinstance(self._parts[-1], TextSegment)

    def _first_is_text(self) -> bool:
        return bool(self._parts) and isinstance(self._parts[0], TextSegment)

    def add_text(self, text: str) -> MessageBuilder:
        """添加文本到右侧（相邻文本段自动合并）"""
        if self._last_is_text():
            prev = self._parts[-1]
            assert isinstance(prev, TextSegment)
            self._parts[-1] = TextSegment(prev.text + text)
        else:
            self._parts.append(TextSegment(text))
        return self

    def add_text_left(self, text: str) -> MessageBuilder:
        """添加文本到左侧（相邻文本段自动合并）"""
        if self._first_is_text():
            first = self._parts[0]
            assert isinstance(first, TextSegment)
            self._parts[0] = TextSegment(text + first.text)
        else:
            self._parts.appendleft(TextSegment(text))
        return self

    def add_image(self, url: str, detail: str = "auto") -> MessageBuilder:
        """添加图片 URL 到右侧"""
        self._parts.append(ImageURLSegment(url=url, detail=detail))
        return self

    def add_image_left(self, url: str, detail: str = "auto") -> MessageBuilder:
        """添加图片 URL 到左侧"""
        self._parts.appendleft(ImageURLSegment(url=url, detail=detail))
        return self

    def add_image_base64(
        self,
        data: str,
        mime: str = "image/png",
        detail: str = "auto",
    ) -> MessageBuilder:
        """添加 base64 图片到右侧"""
        self._parts.append(ImageBase64Segment(data=data, mime=mime, detail=detail))
        return self

    def add_image_base64_left(
        self,
        data: str,
        mime: str = "image/png",
        detail: str = "auto",
    ) -> MessageBuilder:
        """添加 base64 图片到左侧"""
        self._parts.appendleft(ImageBase64Segment(data=data, mime=mime, detail=detail))
        return self

    def add_audio(self, data: str, fmt: str = "wav") -> MessageBuilder:
        """添加 base64 音频到右侧"""
        self._parts.append(AudioSegment(data=data, fmt=fmt))
        return self

    def add_audio_left(self, data: str, fmt: str = "wav") -> MessageBuilder:
        """添加 base64 音频到左侧"""
        self._parts.appendleft(AudioSegment(data=data, fmt=fmt))
        return self

    def add_video(self, url: str) -> MessageBuilder:
        """添加视频 URL 到右侧"""
        self._parts.append(VideoURLSegment(url=url))
        return self

    def add_video_left(self, url: str) -> MessageBuilder:
        """添加视频 URL 到左侧"""
        self._parts.appendleft(VideoURLSegment(url=url))
        return self

    def add_video_base64(self, data: str, mime: str = "video/mp4") -> MessageBuilder:
        """添加 base64 视频到右侧"""
        self._parts.append(VideoBase64Segment(data=data, mime=mime))
        return self

    def add_video_base64_left(self, data: str, mime: str = "video/mp4") -> MessageBuilder:
        """添加 base64 视频到左侧"""
        self._parts.appendleft(VideoBase64Segment(data=data, mime=mime))
        return self

    def add_file(self, url: str, mime: str = "") -> MessageBuilder:
        """添加文件到右侧"""
        self._parts.append(FileSegment(url=url, mime=mime))
        return self

    def add_file_left(self, url: str, mime: str = "") -> MessageBuilder:
        """添加文件到左侧"""
        self._parts.appendleft(FileSegment(url=url, mime=mime))
        return self

    def add_segment(self, segment: MessageSegment) -> MessageBuilder:
        """添加任意消息段到右侧（文本段自动合并）"""
        if isinstance(segment, TextSegment):
            return self.add_text(segment.text)
        self._parts.append(segment)
        return self

    def add_segment_left(self, segment: MessageSegment) -> MessageBuilder:
        """添加任意消息段到左侧（文本段自动合并）"""
        if isinstance(segment, TextSegment):
            return self.add_text_left(segment.text)
        self._parts.appendleft(segment)
        return self

    def merge(self, other: MessageBuilder) -> MessageBuilder:
        """将另一个构建器的内容合并到右侧"""
        for seg in other._parts:
            self.add_segment(seg)
        return self

    def merge_left(self, other: MessageBuilder) -> MessageBuilder:
        """将另一个构建器的内容合并到左侧"""
        for seg in reversed(other._parts):
            self.add_segment_left(seg)
        return self

    def build_content(self) -> str | List[MessageSegment]:
        """构建 ``BaseMessage`` 使用的内容载体（单段纯文本返回 ``str``，多模态返回 ``list[MessageSegment]``）"""
        if len(self._parts) == 1 and isinstance(self._parts[0], TextSegment):
            return self._parts[0].text
        return list(self._parts)

    def build_openai_content(self) -> str | List[Dict[str, Any]]:
        """构建 OpenAI 兼容的 ``content`` 字段"""
        content = self.build_content()
        if isinstance(content, str):
            return content
        return [seg.to_dict() for seg in content]

    def build_message(
        self,
        *,
        tool_call_id: str = "",
        name: str = "",
    ) -> BaseMessage:
        """构建强类型 ``BaseMessage`` 实体

        Args:
            tool_call_id: 工具调用 ID（仅 ``role == "tool"`` 时使用）
            name: 工具名称（仅 ``role == "tool"`` 时使用）

        Returns:
            BaseMessage: 对应角色的消息实体
        """
        content = self.build_content()
        if self._role in ("system", "assistant"):
            text = (
                content
                if isinstance(content, str)
                else "".join(
                    seg.text if isinstance(seg, TextSegment) else str(seg.to_dict())
                    for seg in content
                )
            )
            return (
                SystemMessage(content=text)
                if self._role == "system"
                else AssistantMessage(content=text)
            )
        if self._role == "tool":
            return ToolMessage(tool_call_id=tool_call_id, name=name, content=content)
        return UserMessage(content=content)

    def build(
        self,
        *,
        tool_call_id: str = "",
        name: str = "",
    ) -> Dict[str, Any]:
        """构建 OpenAI 兼容的消息字典

        Args:
            tool_call_id: 工具调用 ID（仅 ``role == "tool"`` 时使用）
            name: 工具名称（仅 ``role == "tool"`` 时使用）

        Returns:
            Dict[str, Any]: OpenAI 兼容的消息字典
        """
        return self.build_message(tool_call_id=tool_call_id, name=name).to_openai_dict()

    def build_and_add(
        self,
        ctx: BaseContext,
        *,
        tool_call_id: str = "",
        name: str = "",
    ) -> None:
        """构建 ``BaseMessage`` 并直接追加到 ``BaseContext``

        Args:
            ctx: 目标上下文对象
            tool_call_id: 工具调用 ID（仅 ``role == "tool"`` 时使用）
            name: 工具名称（仅 ``role == "tool"`` 时使用）
        """
        ctx.append(self.build_message(tool_call_id=tool_call_id, name=name))

    @classmethod
    def user(cls) -> MessageBuilder:
        """创建 user 消息构建器"""
        return cls("user")

    @classmethod
    def assistant(cls) -> MessageBuilder:
        """创建 assistant 消息构建器"""
        return cls("assistant")

    @classmethod
    def system(cls) -> MessageBuilder:
        """创建 system 消息构建器"""
        return cls("system")

    @classmethod
    def tool(cls) -> MessageBuilder:
        """创建 tool 消息构建器"""
        return cls("tool")
