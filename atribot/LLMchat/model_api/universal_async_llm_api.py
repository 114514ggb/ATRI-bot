import asyncio
import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, List, Literal, overload

import aiohttp

from atribot.common_utils.llm_request_headers import (
    resolve_request_body,
    resolve_request_headers,
)
from atribot.common_utils.net_utils import (
    create_session,
    create_tcp_connector,
    resolve_proxy,
)
from atribot.core.type.llm_message_types import ChatMessages
from atribot.LLMchat.model_api.image_generation import (
    build_openai_chat_payload,
    build_openai_edits_form_factory,
    build_openai_generations_payload,
    detect_image_api_style,
    load_local_image_file,
    load_remote_image_url,
    parse_image_generation_response,
    resolve_reference_images,
    resolve_target_url,
)
from atribot.LLMchat.model_api.llm_types import (
    ChatCompletion,
    ChatCompletionChunk,
    ImageApiStyle,
    ImageGenerationResult,
)
from atribot.LLMchat.model_api.model_api_basics import model_api_basics
from atribot.LLMchat.model_api.stream_processor import StreamProcessor


class universal_ai_api(model_api_basics, StreamProcessor):
    """通用异步 OpenAI 兼容 AI API 客户端"""

    def __init__(
        self,
        api_key: str = "",
        base_url: str = "https://api.deepseek.com/chat/completions",
        tools: list | None = None,
        extra_headers: Mapping[str, Any] | None = None,
        extra_body: Mapping[str, Any] | None = None,
    ):
        """初始化通用异步 AI API 实例（需配合 ``initialize()`` 或 ``create()`` 创建会话）

        Args:
            api_key (str): API 鉴权密钥
            base_url (str): OpenAI 兼容接口地址
            tools (list | None): 默认绑定的工具定义列表（最多支持 128 个 function)
            extra_headers (Mapping[str, Any] | None): 供应商级自定义请求头模板
            extra_body (Mapping[str, Any] | None): 供应商级自定义聊天请求体字段模板
        """
        super().__init__(
            api_key=api_key,
            base_url=base_url,
            extra_headers=extra_headers,
            extra_body=extra_body,
        )
        self.headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "ATRI-bot/1.0 (+https://github.com/114514ggb/ATRI)",
        }
        """默认基础请求头"""
        self.tools = tools or []
        """模型可能会调用的 tool 的列表最多支持 128 个 function"""
        self.client: aiohttp.ClientSession | None = None
        """底层 aiohttp 客户端会话"""

    @classmethod
    async def create(
        cls,
        api_key: str,
        base_url: str,
        tools: list | None = None,
        extra_headers: Mapping[str, Any] | None = None,
        extra_body: Mapping[str, Any] | None = None,
    ) -> universal_ai_api:
        """异步工厂方法：创建并初始化 ``universal_ai_api`` 实例

        Args:
            api_key (str): API 鉴权密钥
            base_url (str): OpenAI 兼容接口地址
            tools (list | None): 默认绑定的工具定义列表
            extra_headers (Mapping[str, Any] | None): 供应商级自定义请求头模板
            extra_body (Mapping[str, Any] | None): 供应商级自定义聊天请求体字段模板

        Returns:
            universal_ai_api: 已完成 HTTP 连接池初始化的实例
        """
        instance = cls(
            api_key=api_key,
            base_url=base_url,
            tools=tools,
            extra_headers=extra_headers,
            extra_body=extra_body,
        )
        await instance.initialize()
        return instance

    async def initialize(self) -> None:
        """异步初始化底层 ``aiohttp.ClientSession`` 连接池"""
        if self.client is None:
            self.client = create_session(
                connector=create_tcp_connector(
                    limit=100,                  # 最大连接数
                    limit_per_host=5,           # 单主机保持连接数
                    force_close=False,          # 允许keepalive
                    enable_cleanup_closed=True, # 自动清理关闭连接
                    keepalive_timeout=20,       # keepalive超时
                ),
                timeout=aiohttp.ClientTimeout(total=180, connect=20),  # 总超时设置
                headers=self.headers,
            )

    async def close(self) -> None:
        """异步关闭底层 HTTP 客户端会话并释放连接池"""
        await self.client.close()

    def _is_non_retryable_status(self, status: int) -> bool:
        """判断 HTTP 状态码是否属于不可重试的客户端错误（4xx 且非 408/429）"""
        return 400 <= status < 500 and status not in (408, 429)

    def build_request_headers(
        self,
        user_id: str | int | None = None,
        headers: Mapping[str, Any] | None = None,
    ) -> Dict[str, str]:
        """生成本次请求的额外请求头

        Args:
            user_id: 请求侧 user_id，用于解析自定义头里的 ``{{session_uuid}}`` 与 ``{{user_id}}`` 占位符
            headers: 调用方本次传入的覆盖值；同名覆盖配置值，``None``/空串表示移除

        Returns:
            Dict[str, str]: 解析后的额外请求头；无自定义头时为空字典
        """
        return resolve_request_headers(
            self.extra_headers,
            user_id=user_id,
            overrides=headers,
        )

    def build_request_body(
        self,
        payload: Mapping[str, Any],
        user_id: str | int | None = None,
    ) -> Dict[str, Any]:
        """生成本次聊天补全请求的完整请求体

        按供应商 ``extra_body`` 配置解析占位符后合并进请求体；调用方显式构造的
        ``payload`` 字段优先级更高，防止覆盖 ``model`` / ``messages`` 等核心字段

        Args:
            payload (Mapping[str, Any]): 调用方构造的请求体
            user_id (str | int | None): 请求侧 user_id,用于解析 ``{{session_uuid}}`` 与 ``{{user_id}}`` 占位符

        Returns:
            Dict[str, Any]: 合并后的新请求体字典
        """
        resolved_extra = resolve_request_body(self.extra_body, user_id=user_id)
        return {**resolved_extra, **payload} if resolved_extra else payload

    async def _post_json_with_retry(
        self,
        *,
        target_url: str,
        max_attempts: int,
        headers: Mapping[str, Any] | None,
        user_id: str | int | None,
        request_kwargs_factory: Callable[[], dict[str, Any]],
        caller_label: str,
        error_label: str,
    ) -> Dict:
        """发送非流式 POST 请求并解析 JSON 响应（统一封装重试、代理、请求头轮换与 2xx 校验）"""
        attempts = max(1, max_attempts)
        retry_delay = 0.5
        proxy = resolve_proxy(target_url)
        for attempt in range(attempts):
            request_headers = self.build_request_headers(user_id, headers) or None
            try:
                async with self.client.post(
                    target_url,
                    headers=request_headers,
                    proxy=proxy,
                    **request_kwargs_factory(),
                ) as response:
                    try:
                        response_json: Dict = await response.json()
                    except aiohttp.ContentTypeError:
                        response_json = json.loads(await response.text())

                    if not (200 <= response.status < 300):
                        self.log.warning(
                            f"{error_label} {response.status}: {response_json}"
                        )
                        response.raise_for_status()

                    return response_json

            except aiohttp.ClientResponseError as e:
                if self._is_non_retryable_status(e.status):
                    self.log.warning(f"{caller_label}请求被拒绝(不重试): {e}")
                    raise
                self.log.warning(
                    f"{caller_label}内部请求(第 {attempt + 1} 次尝试失败): {e}"
                )
                if attempt == attempts - 1:
                    raise
                await asyncio.sleep(retry_delay * attempt)
            except Exception as e:
                self.log.warning(
                    f"{caller_label}内部请求(第 {attempt + 1} 次尝试失败): {e}"
                )
                if attempt == attempts - 1:
                    raise
                await asyncio.sleep(retry_delay * attempt)

    async def _client_post(
        self,
        data: Dict,
        max_attempts: int = 3,
        headers: Mapping[str, Any] | None = None,
        user_id: str | int | None = None,
        *,
        url: str | None = None,
    ) -> Dict:
        """发送底层非流式 HTTP POST JSON 请求

        Args:
            data: 序列化为 JSON 的请求体字典
            max_attempts: 最大尝试次数（含首次请求），默认 3
            headers: 调用方覆盖的自定义请求头
            user_id: 请求侧 user_id，用于解析请求头占位符
            url: 覆盖请求目标 URL，缺省使用 ``self.base_url``

        Returns:
            Dict: 解析后的响应 JSON 字典

        Raises:
            aiohttp.ClientResponseError: 不可重试的 HTTP 4xx 直接抛出，或重试耗尽后抛出
            Exception: 网络或解析等异常在重试耗尽后抛出
        """
        return await self._post_json_with_retry(
            target_url=url or self.base_url,
            max_attempts=max_attempts,
            headers=headers,
            user_id=user_id,
            request_kwargs_factory=lambda: {"json": data},
            caller_label="client_post",
            error_label="API Error",
        )

    async def _client_post_form(
        self,
        form_factory: Callable[[], aiohttp.FormData],
        max_attempts: int = 3,
        headers: Mapping[str, Any] | None = None,
        user_id: str | int | None = None,
        *,
        url: str | None = None,
    ) -> Dict:
        """发送 ``multipart/form-data`` HTTP POST 请求（每次重试重建 ``FormData``）

        Args:
            form_factory: 无参工厂函数，每次调用返回一个全新的 ``aiohttp.FormData``
            max_attempts: 最大尝试次数（含首次请求），默认 3
            headers: 调用方覆盖的自定义请求头
            user_id: 请求侧 user_id，用于解析请求头占位符
            url: 覆盖请求目标 URL，缺省使用 ``self.base_url``

        Returns:
            Dict: 解析后的响应 JSON 字典

        Raises:
            aiohttp.ClientResponseError: 不可重试的 HTTP 4xx 直接抛出，或重试耗尽后抛出
            Exception: 网络或解析等异常在重试耗尽后抛出
        """
        return await self._post_json_with_retry(
            target_url=url or self.base_url,
            max_attempts=max_attempts,
            headers=headers,
            user_id=user_id,
            request_kwargs_factory=lambda: {"data": form_factory()},
            caller_label="client_post_form",
            error_label="Form API Error",
        )

    async def client_post_stream(
        self,
        data: Dict,
        headers: Mapping[str, Any] | None = None,
        user_id: str | int | None = None,
    ) -> AsyncGenerator[ChatCompletionChunk]:
        """底层流式请求方法，返回 Server-Sent Events (SSE) 协议包裹的 JSON 数据块

        Args:
            data (Dict): 请求体参数（自动合并供应商配置的 ``extra_body``）
            headers (Mapping[str, Any] | None): 覆盖的自定义请求头（同名覆盖配置值，``None`` 移除）
            user_id (str | int | None): 请求侧 user_id,用于解析自定义头与 ``extra_body`` 里的占位符

        Yields:
            ChatCompletionChunk: 原始的 chunk JSON 数据

        Raises:
            aiohttp.ClientError: 不可重试的 HTTP 4xx 直接拒绝、传输中途断流或重试耗尽后抛出
            asyncio.TimeoutError: 请求超时且重试耗尽（或已产出部分数据）后抛出
        """
        max_retries = 3
        retry_delay = 0.5
        request_body = self.build_request_body(data, user_id)
        proxy = resolve_proxy(self.base_url)

        for attempt in range(max_retries):
            has_yielded = False
            request_headers = self.build_request_headers(user_id, headers) or None

            try:
                async with self.client.post(
                    self.base_url,
                    headers=request_headers,
                    json=request_body,
                    proxy=proxy,
                ) as response:
                    if not (200 <= response.status < 300):
                        error_text = await response.text()
                        self.log.warning(
                            f"Stream API Error (第 {attempt + 1} 次重试): {response.status} - {error_text}"
                        )
                        response.raise_for_status()

                    async for raw_line in response.content:
                        line = raw_line.decode("utf-8").strip()
                        if not line or not line.startswith("data: "):
                            continue

                        json_str = line[6:]
                        if json_str == "[DONE]":
                            break

                        try:
                            yield json.loads(json_str)
                            has_yielded = True
                        except json.JSONDecodeError:
                            self.log.warning(f"JSON解析失败: {json_str}")
                    return

            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                if isinstance(
                    e, aiohttp.ClientResponseError
                ) and self._is_non_retryable_status(e.status):
                    self.log.warning(f"流式请求被拒绝(不重试): {e}")
                    raise

                if has_yielded:
                    self.log.exception(f"流式请求在传输中途中断: {e}由于已传输部分数据，停止重试以防数据重复")
                    raise

                self.log.warning(f"流式请求连接错误 (第 {attempt + 1}/{max_retries} 次): {e}")
                if attempt == max_retries - 1:
                    raise

                await asyncio.sleep(retry_delay * (attempt + 1))
            except Exception as e:
                self.log.exception(f"流式请求发生未知错误: {e}")
                raise

    async def _post_chat_with_empty_retry(
        self,
        payload: Dict[str, Any],
        *,
        headers: Mapping[str, Any] | None = None,
        user_id: str | int | None = None,
    ) -> ChatCompletion:
        """发送非流式聊天请求，遇到 ``choices`` 为空的伪成功响应时指数退避重试

        Args:
            payload (Dict[str, Any]): 原始聊天请求体（内部会合并 ``extra_body``）
            headers (Mapping[str, Any] | None): 覆盖的自定义请求头
            user_id (str | int | None): 请求侧 user_id,用于解析请求头与请求体占位符

        Returns:
            ChatCompletion: 包含非空 ``choices`` 的完整响应字典

        Raises:
            ValueError: 连续重试耗尽后响应中仍无有效 ``choices`` 时抛出
        """
        max_retries = 3
        base_delay = 0.5

        for attempt in range(max_retries + 1):
            ret = await self._client_post(
                self.build_request_body(
                    payload, 
                    user_id
                ), 
                headers=headers, 
                user_id=user_id
            )
            if ret.get("choices"):
                return ret
            if attempt < max_retries:
                await asyncio.sleep(base_delay * (2 ** attempt))

        raise ValueError(f"LLM API请求为空,已重试 {max_retries} 次")

    async def generate_text_tools(
        self,
        model: str,
        messages: ChatMessages,
        tools: list[dict[str, Any]],
        user_id: str | None = None,
        headers: Mapping[str, Any] | None = None,
    ) -> ChatCompletion:
        """发起带工具定义与全量默认模型参数的非流式聊天补全请求

        Args:
            model (str): 模型名称
            messages (ChatMessages): 对话上下文消息列表
            tools (list[dict[str, Any]]): OpenAI function calling 格式的可用工具列表
            user_id (str | None): 请求侧 user_id,用于解析请求头与 ``extra_body`` 占位符
            headers (Mapping[str, Any] | None): 覆盖的自定义请求头

        Returns:
            ChatCompletion: 完整的聊天补全响应 JSON
        """
        return await self._post_chat_with_empty_retry(
            {
                "model": model,
                "messages": messages,
                "tools": tools,
                **self.model_parameters,
            },
            headers=headers,
            user_id=user_id,
        )

    async def generate_text_lightweight(
        self,
        model: str,
        messages: ChatMessages,
        max_attempts: int = 3,
        headers: Mapping[str, Any] | None = None,
        user_id: str | int | None = None,
    ) -> ChatCompletion:
        """请求生成文本（轻量参数，无工具调用，返回全部内容）

        Args:
            model (str): 模型名称
            messages (ChatMessages): 消息列表
            max_attempts (int): 最大尝试次数（含首次请求），识别类辅助调用可传 1 关闭重试
            headers (Mapping[str, Any] | None): 覆盖的自定义请求头（同名覆盖配置值，``None`` 移除）
            user_id (str | int | None): 请求侧 user_id，用于解析自定义头与 ``extra_body`` 里的占位符

        Returns:
            ChatCompletion: 完整的聊天补全响应 JSON
        """
        payload = self.build_request_body(
            {"model": model, "messages": messages},
            user_id,
        )
        return await self._client_post(
            payload, max_attempts=max_attempts, headers=headers, user_id=user_id
        )

    async def generate_json_ample(
        self,
        model: str,
        remainder: dict[str, Any],
        headers: Mapping[str, Any] | None = None,
        user_id: str | int | None = None,
    ) -> ChatCompletion:
        """使用调用方自定义参数发起非流式聊天补全请求（含空 ``choices`` 重试）

        Args:
            model (str): 模型名称
            remainder (dict[str, Any]): 除 ``model`` 外的请求体参数（如 ``messages``、``temperature`` 等）
            headers (Mapping[str, Any] | None): 覆盖的自定义请求头
            user_id (str | int | None): 请求侧 user_id,用于解析自定义头与 ``extra_body`` 里的占位符

        Returns:
            ChatCompletion: 完整的聊天补全响应 JSON
        """
        return await self._post_chat_with_empty_retry(
            {"model": model, **remainder},
            headers=headers,
            user_id=user_id,
        )
        
    
    @overload
    async def generate_embedding_vector(
        self,
        model: str,
        input: str,
        dimensions: int = 1024,
        encoding: str = "float",
        headers: Mapping[str, Any] | None = None,
        user_id: str | int | None = None,
    ) -> List[float]: ...

    @overload
    async def generate_embedding_vector(
        self,
        model: str,
        input: list[str],
        dimensions: int = 1024,
        encoding: str = "float",
        headers: Mapping[str, Any] | None = None,
        user_id: str | int | None = None,
    ) -> List[List[float]]: ...

    async def generate_embedding_vector(
        self,
        model: str,
        input: list[str] | str,
        dimensions: int = 1024,
        encoding: str = "float",
        headers: Mapping[str, Any] | None = None,
        user_id: str | int | None = None,
    ) -> List[List[float]] | List[float]:
        """异步调用指定的嵌入模型，将输入的文本转换为向量表示

        Args:
            model (str): 要使用的嵌入模型的编码
            input (str | list[str]): 需要进行向量化的文本内容可以是单个字符串，或一个字符串列表
            dimensions (int): 输出向量的维度默认为 1024
            encoding (str): 向量的编码格式默认为 "float"
            headers: 覆盖的自定义请求头（同名覆盖配置值，None 移除）
            user_id: 请求侧 user_id，用于解析自定义头里的占位符

        Returns:
            单条 str 输入 -> List[float]（单个向量）
            多条 list[str] 输入 -> List[List[float]]（每个字符串对应一个向量）
        """
        payload = {
            "model": model,
            "input": input,
            "dimensions": dimensions,
            "encoding_format": encoding,
        }

        ret = await self._client_post(payload, headers=headers, user_id=user_id)

        try:
            vectors = self._parse_embedding_response(ret)
        except Exception as e:
            self.log.exception(f"不兼容的嵌入返回值错误:{e},原始data:{ret}")
            raise

        if isinstance(input, str):
            return vectors[0]
        return vectors

    def _parse_embedding_response(self, ret: Dict) -> List[List[float]]:
        """从不同供应商的返回格式中统一提取向量列表

        支持的格式:
        - OpenAI 标准:     {"data": [{"embedding": [...]}]}
        - DashScope 原生:  {"output": {"embeddings": [{"embedding": [...], "text_index": 0}]}}
        - Gemini 批量:     {"embeddings": [{"values": [...]}]}
        - Cohere:          {"embeddings": [[...], [...]]}
        - Gemini 单条:     {"embedding": {"values": [...]}}
        - 直接单向量:       {"embedding": [...]}

        Args:
            ret (Dict): 嵌入接口返回的原始 JSON 字典

        Returns:
            List[List[float]]: 提取出的二维浮点数向量列表

        Raises:
            ValueError: 响应字典无法匹配任何已知嵌入返回格式时抛出
        """

        if "embedding" in ret:
            embedding = ret["embedding"]
            if isinstance(embedding, dict) and "values" in embedding:
                return [embedding["values"]]
            return [embedding]

        if ret.get("data"):
            first = ret["data"][0]
            if isinstance(first, dict) and "embedding" in first:
                return [item["embedding"] for item in ret["data"]]

        output = ret.get("output")
        if isinstance(output, dict) and output.get("embeddings"):
            embeddings = output["embeddings"]
            if isinstance(embeddings[0], dict) and "embedding" in embeddings[0]:
                return [item["embedding"] for item in embeddings]

        if "embeddings" in ret:
            embeddings = ret["embeddings"]
            if embeddings and isinstance(embeddings[0], dict) and "values" in embeddings[0]:
                return [item["values"] for item in embeddings]
            return embeddings

        raise ValueError("无法识别的嵌入返回格式")

    async def generate_json_ample_stream(
        self,
        model: str,
        remainder: dict[str, Any],
        headers: Mapping[str, Any] | None = None,
        user_id: str | int | None = None,
    ) -> ChatCompletion:
        """以流式 SSE 方式发起请求并在接收完毕后聚合为兼容非流式结构的 JSON 返回

        Args:
            model (str): 模型名称
            remainder (dict[str, Any]): 除 ``model`` 外的请求体参数
            headers (Mapping[str, Any] | None): 覆盖的自定义请求头
            user_id (str | int | None): 请求侧 user_id，用于解析自定义头与 ``extra_body`` 里的占位符

        Returns:
            ChatCompletion: 流式接收完成后聚合得到的完整响应字典
        """
        payload = {"model": model, **remainder}
        return await self.process_stream_simple(
            self.client_post_stream(payload, headers=headers, user_id=user_id)
        )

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
        """调用 OpenAI 兼容图像生成/编辑接口，支持前置上下文与多张参考图（本地路径列表 + URL 列表）

        URL 规则：严格使用 ``url`` 参数（缺省为 ``self.base_url``），不做隐式路径推导或改写

        支持三种 OpenAI 协议风格（``api_style``）：
        - ``"openai_generations"``: OpenAI ``/v1/images/generations`` JSON 文生图请求
        - ``"openai_edits"``: OpenAI ``/v1/images/edits`` ``multipart/form-data`` 多参考图请求
        - ``"openai_chat"``: OpenAI ``/v1/chat/completions`` 上下文 + ``image_url`` 多参考图对话生图
        - ``"auto"``: 根据目标 URL 末尾路径或是否传入 ``messages`` / 参考图自动选择上述三种之一

        Args:
            model: 图像生成模型名称
            prompt: 必填的生图或编辑提示文本（为空或空白字符串时抛出 ``ValueError``）
            image_paths: 本地参考图文件路径列表（支持 ``str`` / ``Path`` / ``file://``）
            image_urls: 远程参考图 HTTP(S) URL 列表（支持 ``http://`` / ``https://``）
            mask_path: 本地局部重绘蒙版文件路径（用于 ``openai_edits``，不能与 ``mask_url`` 同时指定）
            mask_url: 远程局部重绘蒙版 HTTP(S) URL（用于 ``openai_edits``，不能与 ``mask_path`` 同时指定）
            messages: 可选的前置对话上下文列表（用于 ``openai_chat`` 对话式生图）
            api_style: 协议风格，可选 ``"auto"`` / ``"openai_generations"`` / ``"openai_edits"`` / ``"openai_chat"``
            url: 显式覆盖本次请求的完整接口 URL，缺省使用 ``self.base_url``
            n: 生成图片张数，默认 1
            size: 图像尺寸（如 ``"1024x1024"``、``"1536x1024"``、``"auto"``）
            quality: 图像质量（如 ``"low"``、``"medium"``、``"high"``、``"hd"``、``"standard"``）
            style: 图像风格（``"vivid"`` / ``"natural"``）
            background: 背景透明度（``"transparent"`` / ``"opaque"`` / ``"auto"``）
            output_format: 输出图片格式（``"png"`` / ``"jpeg"`` / ``"webp"``）
            output_compression: 输出压缩率 0-100
            input_fidelity: OpenAI Edits 参考图保真度（``"high"`` / ``"low"``）
            moderation: OpenAI 内容审核级别（``"auto"`` / ``"low"``）
            response_format: 返回形式（``"b64_json"`` / ``"url"``；``None`` 时不发送以兼容 ``gpt-image-1``）
            multipart_image_field: ``openai_edits`` 上传多图时的表单字段名，默认 ``"image"``，也可设为 ``"image[]"``
            extra_body: 合并到请求体或表单中的额外参数字典
            headers: 本次请求覆盖的自定义请求头
            user_id: 请求侧 user_id，用于解析自定义请求头中的 ``{{user_id}}`` 与 ``{{session_uuid}}`` 占位符
            max_attempts: 请求失败时的最大尝试次数，默认 3
            **kwargs: 其他透传到顶层请求体或表单的关键字参数

        Returns:
            ImageGenerationResult: 包含生成图片列表（``images``）、伴随文本（``text``）、``usage`` 与 ``raw_response``

        Raises:
            ValueError: ``prompt`` 为空、``mask_path`` 与 ``mask_url`` 同时传入、或上游未返回任何有效图片时抛出
            FileNotFoundError: ``image_paths`` 或 ``mask_path`` 中的本地文件不存在时抛出
            aiohttp.ClientError: HTTP 请求错误或重试耗尽时抛出
        """
        clean_prompt = (prompt or "").strip()
        if not clean_prompt:
            raise ValueError("generate_image 的 prompt 提示文本不能为空")
        if mask_path is not None and mask_url is not None:
            raise ValueError("mask_path 与 mask_url 不能同时传入")

        target_url = resolve_target_url(url if url is not None else self.base_url)
        has_images = bool(image_paths) or bool(image_urls)
        has_mask = mask_path is not None or mask_url is not None

        resolved_style = detect_image_api_style(
            api_style,
            target_url=target_url,
            has_images=has_images,
            has_mask=has_mask,
            has_messages=bool(messages),
        )

        require_bytes = resolved_style != "openai_chat"
        resolved_images = await resolve_reference_images(
            image_paths=image_paths,
            image_urls=image_urls,
            require_bytes=require_bytes,
        )

        resolved_mask = None
        if mask_path is not None:
            resolved_mask = await asyncio.to_thread(
                load_local_image_file, mask_path, index=0
            )
        elif mask_url is not None:
            resolved_mask = await load_remote_image_url(
                mask_url, index=0, require_bytes=True
            )

        if resolved_style == "openai_edits":
            form_factory = build_openai_edits_form_factory(
                model=model,
                prompt=clean_prompt,
                resolved_images=resolved_images,
                resolved_mask=resolved_mask,
                n=n,
                size=size,
                quality=quality,
                background=background,
                output_format=output_format,
                output_compression=output_compression,
                input_fidelity=input_fidelity,
                response_format=response_format,
                multipart_image_field=multipart_image_field,
                extra_body=extra_body,
                extra_kwargs=kwargs,
            )
            ret = await self._client_post_form(
                form_factory,
                max_attempts=max_attempts,
                headers=headers,
                user_id=user_id,
                url=target_url,
            )
            return parse_image_generation_response(ret, requested_model=model)

        if resolved_style == "openai_generations":
            payload = build_openai_generations_payload(
                model=model,
                prompt=clean_prompt,
                n=n,
                size=size,
                quality=quality,
                style=style,
                background=background,
                output_format=output_format,
                output_compression=output_compression,
                moderation=moderation,
                response_format=response_format,
                extra_body=extra_body,
                extra_kwargs=kwargs,
            )
        elif resolved_style == "openai_chat":
            payload = build_openai_chat_payload(
                model=model,
                prompt=clean_prompt,
                messages=messages,
                resolved_images=resolved_images,
                extra_body=extra_body,
                extra_kwargs=kwargs,
            )
        else:
            raise ValueError(f"不支持的生图协议风格: {resolved_style}")

        ret = await self._client_post(
            payload,
            max_attempts=max_attempts,
            headers=headers,
            user_id=user_id,
            url=target_url,
        )
        return parse_image_generation_response(ret, requested_model=model)

