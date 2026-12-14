import asyncio
import copy
from collections import deque
from dataclasses import dataclass, field
from typing import Deque, Iterable

from atribot.common_utils.message_utils import count_estimate_tokens
from atribot.core.type.llm_message_types import (
    AssistantMessage,
    ChatContent,
    ChatContentPart,
    ChatMessageDict,
    ChatMessages,
    ChatRole,
    ExtraContent,
    ToolCallDict,
)


class ToolCallsStopIteration(Exception):
    """结束工具调用异常"""
    def __init__(self, message: str = ""):
        if message:
            super().__init__(f"'tool_calls_end': {message}")
        else:
            super().__init__("end tool call")


class ToolSearchRequested(Exception):
    """tool_search 工具抛出的约定错误：请求发现并启用待发现工具

    Attributes:
        query: 搜索关键词
        limit: 最多启用工具数量
    """

    def __init__(self, query: str, limit: int = 5) -> None:
        self.query = query
        self.limit = limit
        super().__init__(f"tool_search 请求发现工具: query={query}, limit={limit}")


class MessageBuilder:
    """LLM 使用的链式消息构建器

    基于 deque 支持双端添加多模态内容
    支持自动合并连续文本块，最终生成 OpenAI 风格 message
    """

    __slots__ = ["_role", "_parts"]

    def __init__(self, role: ChatRole = "user"):
        """初始化消息构建器

        Args:
            role: 消息角色，例如 user、assistant、system
        """
        self._role: ChatRole = role
        self._parts: Deque[ChatContentPart] = deque()

    def _last_is_text(self) -> bool:
        """判断最后一个内容是否为文本"""
        return bool(self._parts) and self._parts[-1]["type"] == "text"

    def _first_is_text(self) -> bool:
        """判断第一个内容是否为文本"""
        return bool(self._parts) and self._parts[0]["type"] == "text"

    def add_text(self, text: str) -> MessageBuilder:
        """添加文本到右侧

        如果最后一个内容也是文本，则自动合并
        """
        if self._last_is_text():
            self._parts[-1]["text"] += text
        else:
            self._parts.append({"type": "text", "text": text})

        return self

    def add_text_left(self, text: str) -> MessageBuilder:
        """添加文本到左侧

        如果第一个内容也是文本，则自动合并
        """
        if self._first_is_text():
            self._parts[0]["text"] = text + self._parts[0]["text"]
        else:
            self._parts.appendleft({"type": "text", "text": text})

        return self
    
    def add_image(
        self,
        url: str,
        detail: str = "auto",
    ) -> MessageBuilder:
        """添加图片到右侧"""
        self._parts.append({
            "type": "image_url",
            "image_url": {"url": url, "detail": detail},
        })

        return self

    def add_image_left(
        self,
        url: str,
        detail: str = "auto",
    ) -> MessageBuilder:
        """添加图片到左侧"""
        self._parts.appendleft({
            "type": "image_url",
            "image_url": {"url": url, "detail": detail},
        })

        return self

    def add_image_base64(
        self,
        data: str,
        mime: str = "image/png",
    ) -> MessageBuilder:
        """添加 base64 图片到右侧"""
        return self.add_image(
            f"data:{mime};base64,{data}"
        )

    def add_image_base64_left(
        self,
        data: str,
        mime: str = "image/png",
    ) -> MessageBuilder:
        """添加 base64 图片到左侧"""
        return self.add_image_left(
            f"data:{mime};base64,{data}"
        )

    def add_audio(
        self,
        data: str,
        fmt: str = "wav",
    ) -> MessageBuilder:
        """添加 base64 音频到右侧"""
        self._parts.append({
            "type": "input_audio",
            "input_audio": {"data": data, "format": fmt},
        })

        return self

    def add_audio_left(
        self,
        data: str,
        fmt: str = "wav",
    ) -> MessageBuilder:
        """添加 base64 音频到左侧"""
        self._parts.appendleft({
            "type": "input_audio",
            "input_audio": {"data": data, "format": fmt},
        })

        return self
    
    def add_video(
        self,
        url: str,
    ) -> MessageBuilder:
        """添加视频到右侧"""
        self._parts.append({"type": "video_url", "video_url": {"url": url}})

        return self

    def add_video_left(
        self,
        url: str,
    ) -> MessageBuilder:
        """添加视频到左侧"""
        self._parts.appendleft({"type": "video_url", "video_url": {"url": url}})

        return self

    def add_video_base64(
        self,
        data: str,
        mime: str = "video/mp4",
    ) -> MessageBuilder:
        """添加 base64 视频到右侧"""
        return self.add_video(
            f"data:{mime};base64,{data}"
        )

    def add_video_base64_left(
        self,
        data: str,
        mime: str = "video/mp4",
    ) -> MessageBuilder:
        """添加 base64 视频到左侧"""
        return self.add_video_left(
            f"data:{mime};base64,{data}"
        )

    def add_file(
        self,
        url: str,
        mime: str = "",
    ) -> MessageBuilder:
        """添加文件到右侧"""
        file_data = {
            "url": url,
        }

        if mime:
            file_data["mime_type"] = mime

        self._parts.append({"type": "file", "file": file_data})

        return self

    def add_file_left(
        self,
        url: str,
        mime: str = "",
    ) -> MessageBuilder:
        """添加文件到左侧"""
        file_data = {
            "url": url,
        }

        if mime:
            file_data["mime_type"] = mime

        self._parts.appendleft({"type": "file", "file": file_data})

        return self

    def merge(
        self,
        other: MessageBuilder,
    ) -> MessageBuilder:
        """将另一个构建器内容合并到右侧

        Args:
            other: 需要合并的消息构建器

        Returns:
            当前构建器
        """
        for item in other._parts:
            item = item.copy()

            if (
                item["type"] == "text"
                and self._last_is_text()
            ):
                self._parts[-1]["text"] += item["text"]
            else:
                self._parts.append(item)

        return self

    def merge_left(
        self,
        other: MessageBuilder,
    ) -> MessageBuilder:
        """将另一个构建器内容合并到左侧

        Args:
            other: 需要合并的消息构建器

        Returns:
            当前构建器
        """
        for item in reversed(other._parts):
            item = item.copy()

            if (
                item["type"] == "text"
                and self._first_is_text()
            ):
                self._parts[0]["text"] = (
                    item["text"] + self._parts[0]["text"]
                )
            else:
                self._parts.appendleft(item)

        return self

    def build_content(self) -> ChatContent:
        """构建消息 content

        Returns:
            纯文本时返回字符串
            多模态内容返回列表
        """
        if (
            len(self._parts) == 1
            and self._parts[0]["type"] == "text"
        ):
            return self._parts[0]["text"]

        return list(self._parts)

    def build(self) -> ChatMessageDict:
        """构建完整消息

        Returns:
            包含 role 和 content 的消息对象
        """
        return {
            "role": self._role,
            "content": self.build_content(),
        }

    def build_and_add(self, ctx: ChatMessages) -> None:
        """构建消息并追加到上下文

        Args:
            ctx: 消息上下文列表
        """
        ctx.append(self.build())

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
    
    
@dataclass(slots=True)
class Context():
    """对话上下文"""
    messages: ChatMessages = field(default_factory=list)
    """原始的上下文"""
    user_max_record: int = 20
    """user最多消息条数限制"""
    user_max_token: int = 50000 #一般模型的上下文是128K的token
    """user消息token限制"""
    play_role:str = ""
    """模型人物提示词"""
    static_prompt:str = ""
    """追加在人设后的静态提示词"""
    total_tokens:int = 0
    """上一轮api响应中给出的上下文token"""
    async_lock:asyncio.Lock = field(default_factory=asyncio.Lock, init=False)
    """异步锁"""

    def __getitem__(self, index):
        return self.get_messages()[index]

    def __len__(self):
        return len(self.get_messages())

    def __iter__(self):
        return iter(self.get_messages())

    def __contains__(self, item):
        return item in self.get_messages()

    def __reversed__(self):
        return reversed(self.get_messages())

    def __str__(self):
        return str(self.get_messages())

    def __repr__(self):
        return repr(self.get_messages())

    def append(self, message: ChatMessageDict) -> None:
        """添加内容"""
        self.messages.append(message)

    def extend(self, messages: Iterable[ChatMessageDict]) -> None:
        """用可迭代对象来扩展列表"""
        self.messages.extend(messages)

    def get_messages(self, inject_text: str = "") -> ChatMessages:
        """获取当前的上下文List

        Args:
            inject_text (str): 要注入到人设后面的提示词.如果没有Play_role会在开头新建一个system

        Returns:
            List[Dict[str, Any]]: 上下文list
        """
        if parts := [p for p in (self.play_role, self.static_prompt, inject_text) if p]:
            return [{"role": "system", "content": "\n\n".join(parts)}, *self.messages]

        return self.messages

    def add_message(self, role: ChatRole, content: ChatContent, tool_call_id: str | None = None) -> None:
        """添加消息

        Args:
            role (ChatRole): 消息枚举值"user", "assistant", "system", "tool"
            content (ChatContent): 纯文本或多模态内容列表
            tool_call_id (str | None): 工具id,当类型为tool时可能需要
        """
        if tool_call_id:
            self.messages.append({
                "role": role,
                "content": content,
                "tool_call_id": tool_call_id
            })
            return

        self.messages.append({"role": role, "content": content})

    def add_img_message(self, role: ChatRole, text: str, image_urls: list[str]) -> None:
        """添加带图片消息

        Args:
            role (ChatRole): 消息枚举值"user", "assistant", "system", "tool"
            text (str): 文本内容
            image_urls (list[str]): 图片的 URL 列表，每个 URL 都会被作为独立的图片项添加到 content
        """
        self.messages.append({
            "role": role,
            "content": [{"type": "image_url", "image_url": {"url": url}} for url in image_urls] + [{"type": "text", "text": text}]
        })

    def add_user_message(self, content: str) -> None:
        """添加用户消息"""
        self.messages.append({"role": "user", "content": content})

    def add_assistant_message(
        self, 
        content: str | None, 
        reasoning_content: str | None = None,
        extra_content: ExtraContent | None = None #对谷歌的兼容字段
    ) -> None:
        """添加助手消息"""
        assistant_message: AssistantMessage = {
            "role": "assistant",
            "content": content
        }

        if reasoning_content:
            assistant_message["reasoning_content"] = reasoning_content

        if extra_content:
            assistant_message["extra_content"] = extra_content

        self.messages.append(assistant_message)

    def add_assistant_message_flexible(self, assistant_message: AssistantMessage) -> None:
        """灵活的添加user消息

        Args:
            assistant_message (AssistantMessage): 模型返回原始消息字段
        """
        self.messages.append(assistant_message)

    def add_assistant_tool_message(self, content: str | None, tool_calls: list[ToolCallDict], reasoning_content: str | None = None) -> None:
        """添加助手调用工具消息"""
        for tool_call in tool_calls:
            tool_call["type"] = tool_call.get("type") or "function"

        tool_message: AssistantMessage = {
            "role": "assistant",
            "tool_calls": tool_calls
        }

        if content:
            tool_message["content"] = content
        if reasoning_content:
            tool_message["reasoning_content"] = reasoning_content

        self.messages.append(tool_message)

    def add_system_message(self, content: str) -> None:
        """添加系统消息"""
        self.messages.append({"role": "system", "content": content})

    def add_tool_message(self, name: str, tool_call_id: str, content: ChatContent) -> None:
        """添加工具消息"""
        self.messages.append({
            "role": "tool",
            # "name": name, #暂时不需要这个参数了,有一家的模型不要这个参数
            "tool_call_id": tool_call_id,
            "content": content#纯文本(str)或多模态内容列表(list)
        })

    def clear(self) -> None:
        """清除上下文"""
        self.messages.clear()

    def record_validity_check(self) -> ChatMessages | None:
        """
        针对消息条数的验证，需要显式调用
        如果 user 消息数超过限制，会截取到总长度为 user_max_record
        并确保最后一条消息是 user 消息（向下取整）
        如果token到达一定值也会触发

        Returns:
            list: 被截取掉的消息列表,如果有的话
        """

        if sum(1 for msg in self.messages if msg["role"] == "user") > self.user_max_record \
        or self.total_tokens > self.user_max_token:
            # 先截取到总长度为 user_max_record
            kept_messages = self.messages[-self.user_max_record:]

            # 从后往前找到最后一个 user 消息的位置
            last_user_index = -1
            for i in range(0, len(kept_messages)):
                if kept_messages[i]["role"] == "user":
                    last_user_index = i
                    break

            # 截取到最近条 user 消息
            if last_user_index != -1:
                kept_messages = kept_messages[last_user_index:]
            else:
                removed_messages = copy.copy(self.messages)
                self.messages.clear()
                return removed_messages

            # 计算被删除的消息
            removed_messages = self.messages[:len(self.messages) - len(kept_messages)]
            self.messages = kept_messages
            return removed_messages

        return None

    def count_estimate_tokens(self) -> int:
        """
        获取上下文 Token 估算值 (保守估计，区分中英文)
        """
        return count_estimate_tokens(self.get_messages())

    def snapshot(self) -> Context:
        """返回一个用于单轮请求的工作副本"""
        return Context(
            messages=list(self.messages),
            user_max_record=self.user_max_record,
            user_max_token=self.user_max_token,
            play_role=self.play_role,
            static_prompt=self.static_prompt,
            total_tokens=self.total_tokens,
        )


@dataclass(slots=True)
class ContextDeque:
    """对话上下文 (优化版),不是很确定实战效果使用了双端队列来实现"""

    messages: Deque[ChatMessageDict] = field(default_factory=deque)
    """原始的上下文"""

    user_max_record: int = 20
    """user最多消息条数限制"""

    play_role: str = ""
    """模型人物提示词"""

    async_lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False)
    """异步锁"""

    def __post_init__(self):
        if self.messages is None:
            self.messages = deque()
        elif isinstance(self.messages, list):
            self.messages = deque(self.messages)

    def __getitem__(self, index):
        return self.messages[index]

    def __len__(self):
        return len(self.messages)

    def __iter__(self):
        return iter(self.messages)

    def __contains__(self, item):
        return item in self.messages

    def __reversed__(self):
        return reversed(self.messages)

    def __str__(self):
        return str(list(self.messages))

    def __repr__(self):
        return repr(list(self.messages))

    def append(self, message: ChatMessageDict) -> None:
        """添加内容"""
        self.messages.append(message)

    def extend(self, messages: Iterable[ChatMessageDict]) -> None:
        """扩展列表"""
        self.messages.extend(messages)

    def get_messages(self, inject_text: str = "") -> ChatMessages:
        """获取当前的上下文 List"""
        system_content = "\n\n".join(filter(None, [self.play_role, inject_text]))
        system_msg: ChatMessages = [{"role": "system", "content": system_content}] if system_content else []

        return system_msg + list(self.messages)

    def clear(self) -> None:
        """清除上下文"""
        self.messages.clear()

    def record_validity_check(self) -> ChatMessages | None:
        """
        针对消息条数的验证
        优化后：使用 popleft() 移除头部元素，避免了列表切片的内存拷贝和移动
        """
        removed_messages: ChatMessages = []

        user_count = sum(1 for msg in self.messages if msg["role"] == "user")

        if user_count <= self.user_max_record:
            return None

        while user_count > self.user_max_record and self.messages:
            msg = self.messages.popleft()
            removed_messages.append(msg)
            if msg["role"] == "user":
                user_count -= 1

        while self.messages and self.messages[0]["role"] != "user":
            msg = self.messages.popleft()
            removed_messages.append(msg)

        return removed_messages

    def add_message(self, role: ChatRole, content: ChatContent, tool_call_id: str | None = None) -> None:
        if tool_call_id:
            self.messages.append({
                "role": role,
                "content": content,
                "tool_call_id": tool_call_id
            })
            return
        self.messages.append({"role": role, "content": content})

    def add_img_message(self, role: ChatRole, text: str, image_urls: list[str]) -> None:
        self.messages.append({
            "role": role,
            "content": [{"type": "image_url", "image_url": {"url": url}} for url in image_urls] + [{"type": "text", "text": text}]
        })

    def add_user_message(self, content: str) -> None:
        self.messages.append({"role": "user", "content": content})

    def add_assistant_message(self, content: str | None) -> None:
        self.messages.append({"role": "assistant", "content": content})

    def add_assistant_message_flexible(self, assistant_message: AssistantMessage) -> None:
        self.messages.append(assistant_message)

    def add_assistant_tool_message(self, content: str | None, tool_calls: list[ToolCallDict] | None = None) -> None:
        msg: ChatMessageDict = {"role": "assistant"}
        if tool_calls is not None:
            msg["tool_calls"] = tool_calls
        if content:
            msg["content"] = content
        self.messages.append(msg)

    def add_system_message(self, content: str) -> None:
        self.messages.append({"role": "system", "content": content})

    def add_tool_message(self, name: str, tool_call_id: str, content: ChatContent) -> None:
        self.messages.append({
            "role": "tool",
            "name": name,
            "tool_call_id": tool_call_id,
            "content": content
        })

    def count_estimate_tokens(self) -> int:
        return count_estimate_tokens(list(self.messages))
