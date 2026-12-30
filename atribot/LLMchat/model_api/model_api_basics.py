from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from logging import Logger
from pathlib import Path
from typing import Any, AsyncGenerator, Literal

from atribot.core.service_container import container
from atribot.core.type.llm_message_types import ChatMessages
from atribot.LLMchat.model_api.llm_types import (
    ChatCompletion,
    ChatCompletionChunk,
    ChatCompletionMessage,
    ImageApiStyle,
    ImageGenerationResult,
)


class model_api_basics(ABC):
    """LLM api 基类"""
    
    model_parameters = {
        'stream': False,#是否流式输出如果设置为 True,将会以 SSE(server-sent events)的形式以流式发送消息增量消息流以 data: [DONE] 结尾

        # 'frequency_penalty': 1.5,#介于 -2.0 和 2.0 之间的数字如果该值为正,那么新 token 会根据其在已有文本中的出现频率受到相应的惩罚,降低模型重复相同内容的可能性

        # 'presence_penalty':0.5, #介于 -2.0 和 2.0 之间的数字如果该值为正,那么新 token 会根据其是否已在已有文本中出现受到相应的惩罚,从而增加模型谈论新主题的可能性

        #'top_p':0.4,#作为调节采样温度的替代方案,模型会考虑前 top_p 概率的 token 的结果所以 0.1 就意味着只有包括在最高 10% 概率中的 token 会被考虑
        
        'temperature': 0.5,#采样温度,介于 0 和 2 之间更高的值,如 0.8,会使输出更随机,而更低的值,如 0.2,会使其更加集中和确定
        # #不建议同时对'top_p','temperature'进行修改 

        'max_tokens': 8192,#介于 1 到 8192 间的整数,限制一次请求中模型生成 completion 的最大 token 数输入 token 和输出 token 的总长度受模型的上下文长度的限制

        'reasoning_effort':'high',
        #推理努力程度,值可以是 "low", "medium", "high", "extreme"
        #停用思考功能,可以将 reasoning_effort 设置为 "none"
        #默认值为 "medium"更高的推理努力程度通常会导致更准确和详细的回答,但也可能需要更多的计算资源和时间
        # "extra_body": {
        #     "google": {
        #         "thinking_config": {
        #             "thinking_budget": 800,
        #             "include_thoughts": True
        #         }
        #     }
        # }
        #谷歌模型的openai兼容.思考总结是模型原始思考的合成版本,可帮助您深入了解模型的内部推理过程
        #请注意,思考预算适用于模型的原始想法,而不适用于想法摘要
        
        'tool_choice': "auto",#控制模型调用 tool 的行为
        # # none 意味着模型不会调用任何 tool,而是生成一条消息
        # # auto 意味着模型可以选择生成一条消息或调用一个或多个 tool
        # # required 意味着模型必须调用一个或多个 tool
        # # 好像只有DS有
        # # 通过 {"type": "function", "function": {"name": "my_function"}} 指定特定 tool,会强制模型调用该 tool
        
        # 'stop': None
        #一个 string 或最多包含 16 个 string 的 list,在遇到这些词时,API 将停止生成更多的 token

        # 'response_format': { 
        #     "type": "text"
        # },
        #响应格式
        #设置为 { "type": "json_object" } 以启用 JSON 模式
        # 注意: 使用 JSON 模式时,你还必须通过系统或用户消息指示模型生成 JSON
        # 否则,模型可能会生成不断的空白字符,直到生成达到令牌限制,从而导致请求长时间运行并显得“卡住”
    }
    """模型参数"""
    
    def __init__(self, 
            api_key = "", 
            base_url = "",
            extra_headers: Mapping[str, Any] | None = None,
            extra_body: Mapping[str, Any] | None = None,
            **kwargs
        ):
        super().__init__(**kwargs)
        try:
            self.log: Logger = container.get_by_type(Logger).getChild("ModelAPI")
        except Exception:
            import logging
            logging.basicConfig(level=logging.INFO)
            self.log = logging.getLogger("atri-bot.ModelAPI")
        
        self.base_url = base_url
        self.api_key = api_key
        self.extra_headers: dict[str, Any] = dict(extra_headers or {})
        """配置的自定义请求头"""
        self.extra_body: dict[str, Any] = dict(extra_body or {})
        """配置的自定义聊天请求体字段"""
    
    @abstractmethod
    async def close(self) -> None:
        """异步关闭客户端"""
        ...

    @abstractmethod
    async def client_post_stream(
        self,
        data: dict,
        headers: Mapping[str, Any] | None = None,
        user_id: str | int | None = None,
    ) -> AsyncGenerator[ChatCompletionChunk]:
        """
        底层流式请求方法,返回支持的Server-Sent Events (SSE) 协议包裹的 JSON 数据
        
        Args:
            data (Dict): 请求体参数
            headers: 覆盖的自定义请求头（同名覆盖配置值，None 移除）
            user_id: 请求侧 user_id，用于解析自定义头里的占位符
            
        Yields:
            Dict: 原始的 chunk json 数据
        """
        ...

    @abstractmethod
    async def generate_text_tools(
        self,
        model: str,
        messages: ChatMessages,
        tools: list[dict[str, Any]],
        user_id: str | None = None,
        headers: Mapping[str, Any] | None = None,
    ) -> ChatCompletion:
        """请求生成文本,全量默认参数

        Args:
            model (str): 模型
            messages (ChatMessages): 上下文
            tools (list[dict[str, Any]]): 可使用工具
            user_id (str | None): 请求体的 user_id,供应商侧隔离用
            headers (Mapping[str, Any] | None): 覆盖的自定义请求头

        Returns:
            ChatCompletion: 原消息json
        """
        ...
    
    @abstractmethod
    async def generate_json_ample(
        self,
        model: str,
        remainder: dict[str, Any],
        headers: Mapping[str, Any] | None = None,
        user_id: str | None = None,
    ) -> ChatCompletion:
        """向发起请求,获取json,参数自定

        Args:
            model (str): 模型名称
            remainder (dict[str, Any]): 其他参数
            headers (Mapping[str, Any] | None): 覆盖的自定义请求头
            user_id (str | None): 请求侧 user_id,用于解析自定义头占位符

        Returns:
            ChatCompletion: 原消息json
        """
        ...
    
    @abstractmethod
    async def generate_json_ample_stream(
        self,
        model: str,
        remainder: dict[str, Any],
        headers: Mapping[str, Any] | None = None,
        user_id: str | None = None,
    ) -> ChatCompletion:
        """向发起请求,获取json,参数自定,但是是以流式的方法处理数据,流式接受完成后返回总数据

        Args:
            model (str): 模型名称
            remainder (dict): 其他参数
            headers (Mapping[str, Any] | None): 覆盖的自定义请求头

        Returns:
            dict: 处理后兼容非流式的json数据
        """
        ...
    
    def alter_parameters(self, parameters: str, value: float | bool | dict[str, Any]) -> None:
        """修改模型单个默认参数"""
        self.model_parameters[parameters] = value
        
    def update_parameters(self, new_parameters: dict[str, Any]) -> None:
        """用新字典更新久参数字典"""
        self.model_parameters |= new_parameters
    
    async def request_fetch_primary(
        self,
        model: str,
        messages: ChatMessages,
        tools: list[dict[str, Any]],
        temperature: int = 0.3,
    ) -> ChatCompletionMessage:
        """向发起请求,返回主要内容

        Args:
            model (str): 模型
            messages (ChatMessages): 上下文
            tools (list[dict[str, Any]]): 可使用工具
            temperature (int, optional): 模型温度. Defaults to 0.3.

        Returns:
            ChatCompletionMessage: 处理过的字典
        """
        data = await self.generate_json_ample(
            model, 
            remainder = {
                'messages': messages,
                'tools': tools,
                'temperature' : temperature,
                'tool_choice': "auto", #有的模型要开启这个才能调用工具
                'stream': False
                # "reasoning_effort": "high",
                # "extra_body": {
                #     "google": {
                #         "thinking_config": {
                #             "include_thoughts": True
                #         }
                #     }
                # }
            }
        )
        try:
            return data['choices'][0]['message']
        except EOFError:
            raise ValueError(data)

    @abstractmethod
    async def generate_image(
        self,
        model: str,
        prompt: str,
        *,
        image_paths: Sequence[str | Path] | None = None,
        image_urls: Sequence[str] | None = None,
        mask_path: str | Path | None = None,
        mask_url: str | None = None,
        messages: ChatMessages | None = None,
        api_style: ImageApiStyle = "auto",
        url: str | None = None,
        n: int | None = 1,
        size: str | None = None,
        quality: str | None = None,
        style: str | None = None,
        background: str | None = None,
        output_format: str | None = None,
        output_compression: int | None = None,
        input_fidelity: str | None = None,
        moderation: str | None = None,
        response_format: str | None = None,
        multipart_image_field: Literal["image", "image[]"] = "image",
        extra_body: Mapping[str, Any] | None = None,
        headers: Mapping[str, Any] | None = None,
        user_id: str | int | None = None,
        max_attempts: int = 3,
        **kwargs: Any,
    ) -> ImageGenerationResult:
        """调用 OpenAI 兼容图像生成/编辑接口，返回结构化结果

        Args:
            model: 图像生成模型名称（如 ``"gpt-image-1"``、``"dall-e-3"``）
            prompt: 必填的生图或编辑提示文本（为空时抛出 ``ValueError``）
            image_paths: 本地参考图文件路径列表（每个元素为本地路径或 ``file://`` 路径）
            image_urls: 远程参考图 HTTP(S) URL 列表（每个元素为 ``http(s)://`` URL）
            mask_path: 本地局部重绘蒙版文件路径（用于 ``openai_edits``，与 ``mask_url`` 二选一）
            mask_url: 远程局部重绘蒙版 HTTP(S) URL（用于 ``openai_edits``，与 ``mask_path`` 二选一）
            messages: 可选的前置对话上下文列表（用于 ``openai_chat`` 对话式生图）
            api_style: OpenAI 协议风格，支持 ``"auto"``、``"openai_generations"``、
                ``"openai_edits"``、``"openai_chat"``
            url: 显式覆盖本次请求的完整接口地址；缺省使用实例 ``self.base_url``
            n: 生成图片张数，默认 1
            size: 图像尺寸（如 ``"1024x1024"``、``"1536x1024"``、``"auto"``）
            quality: 图像质量（如 ``"low"``、``"medium"``、``"high"``、``"hd"``、``"standard"``）
            style: 图像风格（``"vivid"`` / ``"natural"``）
            background: 背景透明度（``"transparent"`` / ``"opaque"`` / ``"auto"``）
            output_format: 输出图片格式（``"png"`` / ``"jpeg"`` / ``"webp"``）
            output_compression: 输出压缩率 0-100
            input_fidelity: OpenAI Edits 参考图保真度（``"high"`` / ``"low"``）
            moderation: OpenAI 内容审核级别（``"auto"`` / ``"low"``）
            response_format: 返回格式（``"b64_json"`` / ``"url"``；``None`` 时不发送以兼容 ``gpt-image-1``）
            multipart_image_field: ``openai_edits`` 多图上传时的表单字段名，默认 ``"image"``，部分网关需要 ``"image[]"``
            extra_body: 合并到请求体或表单中的额外参数字典
            headers: 本次请求覆盖的自定义请求头
            user_id: 请求侧用户标识（用于解析自定义请求头中的 ``{{user_id}}`` / ``{{session_uuid}}`` 占位符）
            max_attempts: 最大尝试次数，默认 3
            **kwargs: 其他透传到顶层请求体或表单的额外关键字参数

        Returns:
            ImageGenerationResult: 包含生成图片列表（``images``）、伴随文本（``text``）、``usage`` 与 ``raw_response``
        """
        ...

    def __str__(self) -> str:
        return f"<model_api,url:{self.base_url}>"