import base64
from dataclasses import dataclass, field
from typing import Any, Literal, NotRequired, TypedDict, Union

from atribot.core.type.llm_message_types import ExtraContent, GoogleThought, ToolCallDict

__all__ = [
    "ChatCompletion",
    "ChatCompletionChunk",
    "ChatCompletionMessage",
    "Choice",
    "CompletionChoice",
    "ContentFilterResult",
    "ContentFilterResults",
    "Delta",
    "ExtraContent",
    "GeneratedImageItem",
    "GoogleThought",
    "ImageApiStyle",
    "ImageGenerationResult",
    "PromptTokensDetails",
    "ToolCall",
    "ToolCallDict",
    "ToolCallFunction",
    "Usage",
    "choices",
]

ImageApiStyle = Literal[
    "auto",
    "openai_generations",
    "openai_edits",
    "openai_chat",
]
"""OpenAI 兼容图像生成请求协议风格"""


@dataclass(slots=True)
class GeneratedImageItem:
    """单张生成图片结果。

    Attributes:
        b64_json: 纯 Base64 编码的图片字符串（不含 ``data:`` 前缀）。
        url: 图片直链 URL。
        mime_type: 图片 MIME 类型，默认 ``"image/png"``。
        revised_prompt: 上游模型返回的修订后提示词。
    """

    b64_json: str | None = None
    url: str | None = None
    mime_type: str = "image/png"
    revised_prompt: str | None = None

    @property
    def data_uri(self) -> str | None:
        """返回 ``data:<mime>;base64,<b64>`` URI；仅有 URL 时返回 None。"""
        if self.b64_json:
            return f"data:{self.mime_type};base64,{self.b64_json}"
        return None

    @property
    def base64_uri(self) -> str | None:
        """返回 OneBot 兼容的 ``base64://<b64>`` URI；仅有 URL 时返回 None。"""
        if self.b64_json:
            return f"base64://{self.b64_json}"
        return None

    def to_bytes(self) -> bytes | None:
        """将 ``b64_json`` 解码为原始图片字节；仅有 URL 时返回 None。

        Returns:
            bytes | None: 解码后的二进制图片数据，无 ``b64_json`` 时返回 None。
        """
        if not self.b64_json:
            return None
        padding = "=" * (-len(self.b64_json) % 4)
        return base64.b64decode(self.b64_json + padding)

    def as_source(self) -> str:
        """返回可直接用于后续传参或发送的图片源字符串（优先 data URI，其次 URL）。

        Returns:
            str: data URI 或图片直链 URL，均为空时返回空字符串。
        """
        return self.data_uri or self.url or ""


@dataclass(slots=True)
class ImageGenerationResult:
    """统一的 OpenAI 兼容图像生成响应结果。

    Attributes:
        images: 生成的图片条目列表。
        text: 模型伴随输出的文本说明（如 ``openai_chat`` 模式下的正文）。
        model: 实际使用的模型名称。
        usage: Token 用量统计字典。
        raw_response: 上游返回的原始 JSON 字典。
    """

    images: list[GeneratedImageItem] = field(default_factory=list)
    text: str = ""
    model: str = ""
    usage: dict[str, Any] | None = None
    raw_response: dict[str, Any] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.images)

    @property
    def first(self) -> GeneratedImageItem | None:
        """返回第一张生成图片，无结果时为 None。"""
        return self.images[0] if self.images else None

    @property
    def b64_list(self) -> list[str]:
        """提取所有非空的纯 Base64 字符串列表。"""
        return [item.b64_json for item in self.images if item.b64_json]

    @property
    def url_list(self) -> list[str]:
        """提取所有非空的图片 URL 列表。"""
        return [item.url for item in self.images if item.url]

    @property
    def data_uri_list(self) -> list[str]:
        """提取所有非空的 data URI 列表。"""
        return [uri for item in self.images if (uri := item.data_uri)]


class ToolCallFunction(TypedDict):
    """工具调用的函数定义(流式传输中增量返回)

    Attributes:
        name: 函数名，仅在首个工具调用 chunk 出现
        arguments: JSON 格式的函数参数，流式传输中逐片段拼接
    """
    name: NotRequired[str]
    arguments: str


class ToolCall(TypedDict):
    """流式返回的工具调用片段

    Attributes:
        index: 工具调用的索引
        id: 工具调用的唯一标识，仅在首个工具调用 chunk 中出现
        type: 调用类型，固定为 "function"
        function: 函数名和参数信息
        extra_content: Google 模型的额外元数据(如思考签名)，仅 Gemini 模型可能携带
    """
    index: NotRequired[int]             # DeepSeek 有，Gemini 无
    id: NotRequired[str]                # 只有第一个工具调用 chunk 带 id
    type: NotRequired[Literal["function"]]
    function: ToolCallFunction
    extra_content: NotRequired[ExtraContent]   # Gemini 可能包含 thought_signature


class Delta(TypedDict, total=False):
    """一次流式响应中携带的增量内容(所有字段均可选)

    Attributes:
        role: 角色，通常为 "assistant"，一般在首个 chunk 中
        content: 模型输出的纯文本增量
        reasoning_content : 思维链
        tool_calls: 工具调用的增量信息列表
        extra_content: Google 模型的额外元数据(如思考签名)
    """
    role: str | Literal["assistant"]
    content: str
    reasoning_content: str
    tool_calls: list[ToolCall]
    extra_content: ExtraContent          # Gemini 文本流最后一个 chunk 可能包含


class ContentFilterResult(TypedDict):
    """内容过滤结果

    Attributes:
        filtered: 是否被过滤
        severity: 严重程度
    """
    filtered: bool
    severity: str


class ContentFilterResults(TypedDict):
    """内容过滤结果集合

    Attributes:
        hate: 仇恨言论过滤
        sexual: 色情内容过滤
        violence: 暴力内容过滤
        self_harm: 自残内容过滤
    """
    hate: NotRequired[ContentFilterResult]
    sexual: NotRequired[ContentFilterResult]
    violence: NotRequired[ContentFilterResult]
    self_harm: NotRequired[ContentFilterResult]


class Choice(TypedDict):
    """模型返回的一个候选结果

    Attributes:
        index: 候选结果的索引
        delta: 本次增量内容
        logprobs: 日志概率
        finish_reason: 终止原因，例如 "stop"、"tool_calls"、"length"、"content_filter" 或 None，可能在最后一个 chunk 出现
        content_filter_results: 内容过滤结果（Azure OpenAI 等提供）
    """
    index: int
    delta: Delta
    logprobs: NotRequired[None]                # DeepSeek 有，Gemini 无
    finish_reason: NotRequired[Union[str, None]]
    content_filter_results: NotRequired[ContentFilterResults]


class PromptTokensDetails(TypedDict):
    """提示词 token 的细节信息

    Attributes:
        cached_tokens: 命中缓存的 token 数量
    """
    cached_tokens: int


class Usage(TypedDict):
    """token 用量信息，通常只在最后一个 chunk 中出现

    Attributes:
        prompt_tokens: 提示词消耗的 token 数
        completion_tokens: 生成内容消耗的 token 数
        total_tokens: 总计 token 数
        prompt_tokens_details: 提示词 token 的细分信息
        prompt_cache_hit_tokens: 命中缓存的 token 数
        prompt_cache_miss_tokens: 未命中缓存的 token 数
    """
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    prompt_tokens_details: PromptTokensDetails
    prompt_cache_hit_tokens: int
    prompt_cache_miss_tokens: int


class ChatCompletionChunk(TypedDict):
    """一次流式对话补全的响应块

    Attributes:
        id: 本次请求的唯一标识
        object: 对象类型，固定为 "chat.completion.chunk"
        created: 创建时间戳(Unix 秒)
        model: 使用的模型名
        system_fingerprint: 系统指纹(DeepSeek 有)
        nonce: 随机数,Gemini 模型流式响应中携带
        choices: 模型返回的候选增量列表
        usage: token 用量信息，仅 DeepSeek 最后一个 chunk 携带
    """
    id: str
    object: Literal["chat.completion.chunk"]
    created: int
    model: str
    system_fingerprint: NotRequired[str]   # DeepSeek 有
    nonce: NotRequired[str]                # Gemini 有
    choices: list[Choice]
    usage: NotRequired[Usage]              # DeepSeek 最后一个 chunk 才有

class ChatCompletionMessage(TypedDict):
    """非流式返回的模型具体消息

    Attributes:
        role: 角色，通常为 "assistant"
        content: 模型输出的纯文本内容
        reasoning_content: 思维链
        tool_calls: 工具调用列表(完整调用，非流式增量片段)
        refusal: 拒绝生成内容时的原因（OpenAI 等提供）
        extra_content: Google 模型的额外元数据(如思考签名)
    """
    role: Literal["assistant"]
    content: NotRequired[str | None]
    reasoning_content: NotRequired[str]
    tool_calls: NotRequired[list[ToolCallDict]]
    refusal: NotRequired[str | None]
    extra_content: NotRequired[ExtraContent]

class CompletionChoice(TypedDict):
    """非流式响应中的候选结果

    Attributes:
        index: 候选结果的索引
        message: 模型返回的完整消息内容
        finish_reason: 终止原因，例如 "stop"、"tool_calls"、"length" 或 "content_filter"
        content_filter_results: 内容过滤结果
    """

    index: int
    message: ChatCompletionMessage
    finish_reason: str
    content_filter_results: NotRequired[ContentFilterResults]


choices = CompletionChoice
"""兼容旧命名"""


class ChatCompletion(TypedDict):
    """一次性对话补全的完整响应

    Attributes:
        id: 请求唯一标识
        object: 对象类型，固定为 "chat.completion"
        created: 创建时间戳(Unix 秒)
        model: 模型名称
        choices: 候选回复列表
        usage: token 用量统计
        system_fingerprint: 系统指纹
        nonce: 随机数标识(Gemini 流式中常见，非流式偶尔携带)
    """
    id: str
    object: Literal["chat.completion"]
    created: int
    model: str
    choices: list[CompletionChoice]
    usage: Usage
    system_fingerprint: NotRequired[str]  # DeepSeek 提供
    nonce: NotRequired[str]               # Gemini 偶尔携带