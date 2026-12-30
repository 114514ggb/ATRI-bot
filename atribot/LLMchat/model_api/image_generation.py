"""OpenAI 兼容底层图像生成请求构造与响应解析模块。

支持三种 OpenAI 兼容协议风格：
1. ``openai_generations`` — OpenAI ``/v1/images/generations`` JSON 文生图接口
2. ``openai_edits``       — OpenAI ``/v1/images/edits`` ``multipart/form-data`` 多参考图编辑接口
3. ``openai_chat``        — OpenAI ``/v1/chat/completions`` 上下文 + 多模态参考图对话生图接口
"""

import asyncio
import base64
import os
import re
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import aiohttp

from atribot.common_utils.net_utils import create_session, resolve_proxy
from atribot.core.type.llm_message_types import ChatMessages
from atribot.LLMchat.model_api.llm_types import (
    GeneratedImageItem,
    ImageApiStyle,
    ImageGenerationResult,
)

ExcludeAutoStyle = Literal[
    "openai_generations",
    "openai_edits",
    "openai_chat",
]

_IMAGE_MAGIC: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"BM", "image/bmp"),
)

_MIME_TO_EXT: dict[str, str] = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/webp": "webp",
    "image/gif": "gif",
    "image/bmp": "bmp",
    "image/svg+xml": "svg",
}

_DATA_URI_RE = re.compile(
    r"data:(?P<mime>image/[a-zA-Z0-9.+-]+);base64,(?P<data>[A-Za-z0-9+/=\s]+)",
    re.IGNORECASE,
)

_MARKDOWN_IMAGE_RE = re.compile(
    r"!\[[^\]]*\]\(\s*(?P<url>[^)\s]+)\s*\)",
    re.IGNORECASE,
)

_HTML_IMAGE_RE = re.compile(
    r"""<img\b[^>]*?\bsrc\s*=\s*["'](?P<url>[^"']+)["']""",
    re.IGNORECASE,
)

_IMAGE_URL_RE = re.compile(
    r"https?://[^\s\"'<>()\[\]]+?\.(?:png|jpe?g|webp|gif|bmp|avif|svg)"
    r"(?:\?[^\s\"'<>()\[\]]*)?",
    re.IGNORECASE,
)


@dataclass(slots=True)
class NormalizedImageInput:
    """归一化后的参考图数据容器。

    Attributes:
        data: 图片原始二进制字节（``openai_chat`` 下远程 URL 未下载时可为 None）。
        mime_type: 图片 MIME 类型。
        filename: 用于表单上传的文件名。
        remote_url: 原始远程图片 URL（仅 URL 输入时存在）。
    """

    data: bytes | None = None
    mime_type: str = "image/png"
    filename: str = "image.png"
    remote_url: str | None = None

    @property
    def b64_data(self) -> str:
        """返回图片二进制数据的 Base64 编码字符串。

        Returns:
            str: ASCII Base64 字符串。

        Raises:
            ValueError: 当 ``data`` 为空时抛出。
        """
        if self.data is None:
            raise ValueError("参考图缺少二进制数据")
        return base64.b64encode(self.data).decode("ascii")

    @property
    def data_uri(self) -> str:
        """返回 ``data:<mime>;base64,<b64>`` 格式字符串。"""
        return f"data:{self.mime_type};base64,{self.b64_data}"

    def as_chat_image_url(self) -> str:
        """转换为 OpenAI Chat Completions ``image_url.url`` 可接受的字符串。

        Returns:
            str: 本地图片返回 data URI，远程图片优先透传原始 HTTP(S) URL。

        Raises:
            ValueError: 当二进制与远程 URL 均不存在时抛出。
        """
        if self.remote_url and self.data is None:
            return self.remote_url
        if self.data is not None:
            return self.data_uri
        raise ValueError("无效的参考图输入")


def sniff_image_mime(data: bytes, fallback: str = "image/png") -> str:
    """根据文件头魔数识别图片 MIME 类型。

    Args:
        data: 图片头部或完整字节序列。
        fallback: 无法匹配已知魔数时的回退 MIME 类型。

    Returns:
        str: 识别出的图片 MIME 类型。
    """
    if not data:
        return fallback
    for magic, mime in _IMAGE_MAGIC:
        if data.startswith(magic):
            return mime
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return fallback


def _filename_for_mime(mime_type: str, index: int = 0) -> str:
    ext = _MIME_TO_EXT.get(mime_type.lower(), "png")
    return f"image_{index}.{ext}"


def _strip_file_uri(raw_path: str) -> str:
    """将 ``file://`` URI 还原为本地文件系统路径（兼容 ``file:///D:/a.png``、``file://D:/a.png`` 与 POSIX ``file:///tmp/a.png``）。"""
    rest = urllib.parse.unquote(raw_path[len("file://") :])
    # file:///D:/a.png -> /D:/a.png，剥去前导斜杠还原 Windows 盘符路径
    if len(rest) >= 3 and rest[0] == "/" and rest[2] == ":" and rest[1].isalpha():
        return rest[1:]
    return rest


def load_local_image_file(
    file_path: str | Path,
    *,
    index: int = 0,
    max_bytes: int = 30 * 1024 * 1024,
) -> NormalizedImageInput:
    """读取本地图片文件并封装为 ``NormalizedImageInput``。

    Args:
        file_path: 本地图片文件路径（支持 ``Path``、普通路径字符串或 ``file://`` 前缀）。
        index: 参考图序号，用于兜底生成文件名。
        max_bytes: 允许读取的最大文件字节数，默认 30MB。

    Returns:
        NormalizedImageInput: 包含文件字节、MIME 与文件名的对象。

    Raises:
        FileNotFoundError: 本地文件不存在时抛出。
        ValueError: 路径为空、不是本地路径或文件大小超限时抛出。
    """
    raw_path = str(file_path).strip()
    if not raw_path:
        raise ValueError("本地图片文件路径不能为空")
    if raw_path.lower().startswith(("http://", "https://")):
        raise ValueError(f"image_paths 仅接受本地文件路径，收到 URL: {raw_path}")
    if raw_path.lower().startswith("file://"):
        raw_path = _strip_file_uri(raw_path)

    path_obj = Path(raw_path)
    if not path_obj.is_file():
        raise FileNotFoundError(f"本地参考图文件不存在: {raw_path}")

    size = path_obj.stat().st_size
    if size > max_bytes:
        raise ValueError(f"本地参考图超过大小限制 ({max_bytes} bytes): {raw_path}")

    data = path_obj.read_bytes()
    mime = sniff_image_mime(data)
    return NormalizedImageInput(
        data=data,
        mime_type=mime,
        filename=path_obj.name or _filename_for_mime(mime, index),
    )


async def _download_remote_image_bytes(
    url: str,
    *,
    max_bytes: int = 30 * 1024 * 1024,
    session: aiohttp.ClientSession | None = None,
) -> bytes:
    """下载远程图片二进制数据（容器已初始化时优先复用 ``HTTPClient``，单脚本独立运行时自动回退临时会话）。

    Args:
        url: 远程图片 ``http(s)://`` 地址。
        max_bytes: 允许下载的最大字节数，默认 30MB。
        session: 可选的外部 ``aiohttp.ClientSession``。

    Returns:
        bytes: 下载得到的图片原始二进制字节。

    Raises:
        ValueError: HTTP 状态码异常、下载失败或体积超过 ``max_bytes`` 时抛出。
    """
    http_client: Any = None
    try:
        from atribot.common_utils.http_client import HTTPClient
        from atribot.core.service_container import container

        if container.exists("HTTPClient"):
            http_client = container.get_by_type(HTTPClient)
    except Exception:
        http_client = None

    if http_client is not None:
        return await http_client.get_bytes(url, max_bytes)

    async def _read_from(client: aiohttp.ClientSession) -> bytes:
        async with client.get(url, proxy=resolve_proxy(url)) as resp:
            resp.raise_for_status()
            chunks: list[bytes] = []
            total = 0
            async for chunk in resp.content.iter_chunked(64 * 1024):
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError(f"远程参考图超过大小限制 ({max_bytes} bytes): {url}")
                chunks.append(chunk)
            return b"".join(chunks)

    try:
        if isinstance(session, aiohttp.ClientSession):
            return await _read_from(session)
        async with create_session() as temp_session:
            return await _read_from(temp_session)
    except Exception as exc:
        raise ValueError(f"下载远程参考图失败 ({url}): {exc}") from exc


async def load_remote_image_url(
    image_url: str,
    *,
    index: int = 0,
    require_bytes: bool = True,
    max_bytes: int = 30 * 1024 * 1024,
    session: aiohttp.ClientSession | None = None,
) -> NormalizedImageInput:
    """解析或下载远程图片 URL 并封装为 ``NormalizedImageInput``。

    Args:
        image_url: ``http://`` 或 ``https://`` 开头的远程图片地址（也兼容 ``data:image/...;base64,...``）。
        index: 参考图序号，用于兜底生成文件名。
        require_bytes: 为 True 时（如 ``openai_edits``）下载二进制字节；
            为 False 时（如 ``openai_chat``）直接保留 URL 不做中转下载。
        max_bytes: 下载图片的最大允许字节数，默认 30MB。
        session: 可选的外部 ``aiohttp.ClientSession``（无 DI 容器独立脚本运行时复用）。

    Returns:
        NormalizedImageInput: 归一化后的远程参考图对象。

    Raises:
        ValueError: URL 为空或协议不合法时抛出。
    """
    clean_url = (image_url or "").strip()
    if not clean_url:
        raise ValueError("图片 URL 不能为空")

    data_match = _DATA_URI_RE.fullmatch(clean_url)
    if data_match:
        compact = re.sub(r"\s+", "", data_match.group("data"))
        mime_hint = data_match.group("mime").lower()
        if not require_bytes:
            return NormalizedImageInput(
                mime_type=mime_hint,
                filename=_filename_for_mime(mime_hint, index),
                remote_url=f"data:{mime_hint};base64,{compact}",
            )
        padding = "=" * (-len(compact) % 4)
        raw = base64.b64decode(compact + padding)
        mime = sniff_image_mime(raw, mime_hint)
        return NormalizedImageInput(
            data=raw,
            mime_type=mime,
            filename=_filename_for_mime(mime, index),
        )

    if not clean_url.lower().startswith(("http://", "https://")):
        raise ValueError(
            f"image_urls 仅接受 http(s):// URL（本地文件请通过 image_paths 传入）: {clean_url}"
        )

    if not require_bytes:
        return NormalizedImageInput(remote_url=clean_url)

    raw = await _download_remote_image_bytes(
        clean_url, max_bytes=max_bytes, session=session
    )
    mime = sniff_image_mime(raw)
    name = os.path.basename(urllib.parse.urlsplit(clean_url).path) or _filename_for_mime(
        mime, index
    )
    return NormalizedImageInput(
        data=raw,
        mime_type=mime,
        filename=name,
        remote_url=clean_url,
    )


async def resolve_reference_images(
    *,
    image_paths: Sequence[str | Path] | None = None,
    image_urls: Sequence[str] | None = None,
    require_bytes: bool = True,
) -> list[NormalizedImageInput]:
    """将本地路径列表与远程 URL 列表分别解析并合并为参考图列表。

    Args:
        image_paths: 本地参考图文件路径列表。
        image_urls: 远程参考图 HTTP(S) URL 列表。
        require_bytes: 是否需要将远程 URL 下载为二进制字节。

    Returns:
        list[NormalizedImageInput]: 先按 ``image_paths`` 顺序、再按 ``image_urls`` 顺序排列的参考图列表。
    """
    resolved: list[NormalizedImageInput] = []
    if image_paths:
        local_items = await asyncio.gather(
            *(
                asyncio.to_thread(load_local_image_file, p, index=i)
                for i, p in enumerate(image_paths)
            )
        )
        resolved.extend(local_items)

    offset = len(resolved)
    if image_urls:
        remote_items = await asyncio.gather(
            *(
                load_remote_image_url(
                    u, index=offset + i, require_bytes=require_bytes
                )
                for i, u in enumerate(image_urls)
            )
        )
        resolved.extend(remote_items)

    return resolved


def resolve_target_url(target_url: str) -> str:
    """校验并返回本次生图请求的目标 URL（原样保留，不做隐式路径推导）。

    Args:
        target_url: 调用传入的 ``url`` 或实例的 ``base_url``。

    Returns:
        str: 去除首尾空白后的目标 URL。

    Raises:
        ValueError: URL 为空时抛出。
    """
    raw = (target_url or "").strip()
    if not raw:
        raise ValueError("生图请求 URL 为空，请配置 base_url 或传入 url 参数")
    return raw


def detect_image_api_style(
    api_style: ImageApiStyle,
    *,
    target_url: str,
    has_images: bool,
    has_mask: bool,
    has_messages: bool,
) -> ExcludeAutoStyle:
    """确定本次请求采用的 OpenAI 兼容生图协议风格（不修改目标 URL）。

    Args:
        api_style: 调用方指定的协议风格（可为 ``"auto"``）。
        target_url: 本次请求目标 URL。
        has_images: 是否传入了参考图（``image_paths`` 或 ``image_urls``）。
        has_mask: 是否传入了蒙版图。
        has_messages: 是否传入了对话上下文 ``messages``。

    Returns:
        ExcludeAutoStyle: 解析后的具体协议风格。
    """
    if api_style != "auto":
        return api_style

    url_path = urllib.parse.urlsplit(target_url).path.lower()
    if url_path.endswith("/images/edits"):
        return "openai_edits"
    if url_path.endswith("/images/generations"):
        return "openai_generations"
    if url_path.endswith("/chat/completions"):
        return "openai_chat"

    if has_messages:
        return "openai_chat"
    if has_images or has_mask:
        return "openai_edits"
    return "openai_generations"


def build_openai_generations_payload(
    *,
    model: str,
    prompt: str,
    n: int | None = 1,
    size: str | None = None,
    quality: str | None = None,
    style: str | None = None,
    background: str | None = None,
    output_format: str | None = None,
    output_compression: int | None = None,
    moderation: str | None = None,
    response_format: str | None = None,
    extra_body: Mapping[str, Any] | None = None,
    extra_kwargs: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """构造 OpenAI ``/v1/images/generations`` JSON 请求体。

    Args:
        model: 模型名称。
        prompt: 必填生图提示文本。
        n: 生成图片张数。
        size: 图像尺寸（如 ``"1024x1024"``）。
        quality: 图像质量。
        style: 图像风格。
        background: 背景透明度选项。
        output_format: 输出图片格式（``"png"`` / ``"jpeg"`` / ``"webp"``）。
        output_compression: 输出压缩率 0-100。
        moderation: 内容审核等级。
        response_format: 返回形式（``"b64_json"`` / ``"url"``；``None`` 时省略以兼容 ``gpt-image-1``）。
        extra_body: 额外合并到 JSON 顶层的字典。
        extra_kwargs: 额外关键字参数。

    Returns:
        dict[str, Any]: 序列化前的 JSON 请求体字典。

    Raises:
        ValueError: 当 ``prompt`` 为空时抛出。
    """
    final_prompt = (prompt or "").strip()
    if not final_prompt:
        raise ValueError("generate_image 的 prompt 提示文本不能为空")

    payload: dict[str, Any] = {
        "model": model,
        "prompt": final_prompt,
    }
    if n is not None:
        payload["n"] = n
    if size is not None:
        payload["size"] = size
    if quality is not None:
        payload["quality"] = quality
    if style is not None:
        payload["style"] = style
    if background is not None:
        payload["background"] = background
    if output_format is not None:
        payload["output_format"] = output_format
    if output_compression is not None:
        payload["output_compression"] = output_compression
    if moderation is not None:
        payload["moderation"] = moderation
    if response_format is not None:
        payload["response_format"] = response_format
    if extra_body:
        payload.update(extra_body)
    if extra_kwargs:
        payload.update(extra_kwargs)
    return payload


def build_openai_edits_form_factory(
    *,
    model: str,
    prompt: str,
    resolved_images: Sequence[NormalizedImageInput],
    resolved_mask: NormalizedImageInput | None = None,
    n: int | None = 1,
    size: str | None = None,
    quality: str | None = None,
    background: str | None = None,
    output_format: str | None = None,
    output_compression: int | None = None,
    input_fidelity: str | None = None,
    response_format: str | None = None,
    multipart_image_field: Literal["image", "image[]"] = "image",
    extra_body: Mapping[str, Any] | None = None,
    extra_kwargs: Mapping[str, Any] | None = None,
) -> Callable[[], aiohttp.FormData]:
    """构造 OpenAI ``/v1/images/edits`` 的 ``aiohttp.FormData`` 工厂函数。

    由于 ``aiohttp.FormData`` 发送一次后即被消费，返回无参工厂供重试时每次重建表单。

    Args:
        model: 模型名称。
        prompt: 必填图像编辑/合成提示文本。
        resolved_images: 已加载二进制字节的参考图序列（支持多图）。
        resolved_mask: 可选的局部重绘蒙版图。
        n: 生成图片张数。
        size: 输出尺寸。
        quality: 输出画质。
        background: 背景透明度设置。
        output_format: 输出图片编码格式。
        output_compression: 输出图片压缩率。
        input_fidelity: 输入参考图保真度（``"high"`` / ``"low"``）。
        response_format: 返回形式（``"b64_json"`` / ``"url"``）。
        multipart_image_field: 多图上传表单字段名（默认 ``"image"``，也可设为 ``"image[]"``）。
        extra_body: 额外附加表单字段。
        extra_kwargs: 额外关键字参数。

    Returns:
        Callable[[], aiohttp.FormData]: 每次调用返回全新 ``FormData`` 实例的工厂。

    Raises:
        ValueError: ``prompt`` 为空或未提供任何参考图时抛出。
    """
    final_prompt = (prompt or "").strip()
    if not final_prompt:
        raise ValueError("generate_image 的 prompt 提示文本不能为空")
    if not resolved_images:
        raise ValueError(
            "openai_edits 图生图至少需要通过 image_paths 或 image_urls 提供一张参考图"
        )

    scalar_fields: dict[str, str] = {
        "model": model,
        "prompt": final_prompt,
    }
    optional_values: dict[str, Any] = {
        "n": n,
        "size": size,
        "quality": quality,
        "background": background,
        "output_format": output_format,
        "output_compression": output_compression,
        "input_fidelity": input_fidelity,
        "response_format": response_format,
    }
    if extra_body:
        optional_values.update(extra_body)
    if extra_kwargs:
        optional_values.update(extra_kwargs)

    for key, val in optional_values.items():
        if val is None:
            continue
        if isinstance(val, bool):
            scalar_fields[key] = "true" if val else "false"
        else:
            scalar_fields[key] = str(val)

    def _factory() -> aiohttp.FormData:
        form = aiohttp.FormData(quote_fields=False)
        for key, value in scalar_fields.items():
            form.add_field(key, value)
        for idx, img in enumerate(resolved_images):
            if img.data is None:
                raise ValueError(f"第 {idx + 1} 张参考图缺少二进制内容")
            form.add_field(
                multipart_image_field,
                img.data,
                filename=img.filename or _filename_for_mime(img.mime_type, idx),
                content_type=img.mime_type,
            )
        if resolved_mask is not None:
            if resolved_mask.data is None:
                raise ValueError("mask 图片缺少二进制内容")
            form.add_field(
                "mask",
                resolved_mask.data,
                filename=resolved_mask.filename or "mask.png",
                content_type=resolved_mask.mime_type,
            )
        return form

    return _factory


def build_openai_chat_payload(
    *,
    model: str,
    prompt: str,
    messages: ChatMessages | None,
    resolved_images: Sequence[NormalizedImageInput],
    extra_body: Mapping[str, Any] | None = None,
    extra_kwargs: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """构造 OpenAI ``/v1/chat/completions`` 上下文 + 多参考图生图 JSON 请求体。

    Args:
        model: 模型名称。
        prompt: 必填本轮生图提示文本。
        messages: 可选的前置对话上下文列表（不从中隐式抠取参考图）。
        resolved_images: 本轮显式传入的参考图列表（来自 ``image_paths`` 与 ``image_urls``）。
        extra_body: 额外合并到请求体顶层的字典。
        extra_kwargs: 额外关键字参数。

    Returns:
        dict[str, Any]: ``/v1/chat/completions`` 非流式 JSON 请求体。

    Raises:
        ValueError: ``prompt`` 为空时抛出。
    """
    clean_prompt = (prompt or "").strip()
    if not clean_prompt:
        raise ValueError("generate_image 的 prompt 提示文本不能为空")

    chat_messages: list[dict[str, Any]] = [dict(m) for m in (messages or [])]
    if resolved_images:
        parts: list[dict[str, Any]] = [{"type": "text", "text": clean_prompt}]
        for img in resolved_images:
            parts.append(
                {
                    "type": "image_url",
                    "image_url": {"url": img.as_chat_image_url()},
                }
            )
        chat_messages.append({"role": "user", "content": parts})
    else:
        chat_messages.append({"role": "user", "content": clean_prompt})

    payload: dict[str, Any] = {
        "model": model,
        "messages": chat_messages,
        "stream": False,
    }
    if extra_body:
        payload.update(extra_body)
    if extra_kwargs:
        payload.update(extra_kwargs)
    return payload


def _item_from_b64(
    raw_b64: str,
    *,
    mime_hint: str | None = None,
    revised_prompt: str | None = None,
) -> GeneratedImageItem:
    text = raw_b64.strip()
    match = _DATA_URI_RE.fullmatch(text)
    if match:
        mime_hint = match.group("mime").lower()
        text = match.group("data")
    compact = re.sub(r"\s+", "", text)
    head_chunk = compact[:64]
    padding = "=" * (-len(head_chunk) % 4)
    detected_mime = mime_hint or "image/png"
    try:
        head_bytes = base64.b64decode(head_chunk + padding, validate=False)
        detected_mime = sniff_image_mime(head_bytes, fallback=detected_mime)
    except Exception:
        pass
    return GeneratedImageItem(
        b64_json=compact,
        mime_type=detected_mime,
        revised_prompt=revised_prompt,
    )


def _item_from_url_or_data_uri(
    url_or_uri: str,
    *,
    revised_prompt: str | None = None,
) -> GeneratedImageItem | None:
    value = url_or_uri.strip()
    if not value:
        return None
    if value.lower().startswith("data:image/"):
        return _item_from_b64(value, revised_prompt=revised_prompt)
    return GeneratedImageItem(
        url=value,
        mime_type=_guess_mime_from_url(value),
        revised_prompt=revised_prompt,
    )


def _guess_mime_from_url(url: str) -> str:
    path = urllib.parse.urlsplit(url).path.lower()
    for ext, mime in (
        (".png", "image/png"),
        (".jpg", "image/jpeg"),
        (".jpeg", "image/jpeg"),
        (".webp", "image/webp"),
        (".gif", "image/gif"),
        (".bmp", "image/bmp"),
        (".svg", "image/svg+xml"),
    ):
        if path.endswith(ext):
            return mime
    return "image/png"


def _extract_from_chat_text(text: str) -> list[GeneratedImageItem]:
    items: list[GeneratedImageItem] = []
    seen: set[str] = set()

    def _push(candidate: GeneratedImageItem | None) -> None:
        if candidate is None:
            return
        key = candidate.url or (candidate.b64_json or "")[:128]
        if key and key not in seen:
            seen.add(key)
            items.append(candidate)

    for m in _DATA_URI_RE.finditer(text):
        _push(_item_from_b64(m.group(0)))
    for m in _MARKDOWN_IMAGE_RE.finditer(text):
        _push(_item_from_url_or_data_uri(m.group("url")))
    for m in _HTML_IMAGE_RE.finditer(text):
        _push(_item_from_url_or_data_uri(m.group("url")))
    for m in _IMAGE_URL_RE.finditer(text):
        _push(_item_from_url_or_data_uri(m.group(0)))
    return items


def _describe_failure_reason(ret: Mapping[str, Any]) -> str:
    reasons: list[str] = []

    err = ret.get("error")
    if isinstance(err, Mapping):
        msg = err.get("message") or err.get("code")
        if msg:
            reasons.append(str(msg))
    elif isinstance(err, str) and err.strip():
        reasons.append(err.strip())

    data_list = ret.get("data")
    if isinstance(data_list, list):
        for item in data_list:
            if isinstance(item, Mapping) and item.get("error"):
                reasons.append(str(item["error"]))

    choices = ret.get("choices")
    if isinstance(choices, list):
        for choice in choices:
            if not isinstance(choice, Mapping):
                continue
            finish = choice.get("finish_reason")
            if finish and finish != "stop":
                reasons.append(f"finish_reason={finish}")

    if reasons:
        return "；".join(reasons)
    return f"未找到图片字段，原始键: {list(ret.keys())}"


def parse_image_generation_response(
    ret: Mapping[str, Any],
    *,
    requested_model: str = "",
) -> ImageGenerationResult:
    """解析 OpenAI Images（``data[]``）或 OpenAI Chat（``choices[]``）生图响应。

    Args:
        ret: 上游接口返回的原始 JSON 字典。
        requested_model: 请求时指定的模型名（响应未携带 ``model`` 字段时回退使用）。

    Returns:
        ImageGenerationResult: 提取出的结构化生图结果。

    Raises:
        ValueError: 响应不是 JSON 对象或未提取到任何有效图片时抛出。
    """
    if not isinstance(ret, Mapping):
        raise ValueError(f"生图响应格式非法（非 JSON 对象）: {type(ret)!r}")

    images: list[GeneratedImageItem] = []
    texts: list[str] = []
    raw_dict = dict(ret)
    model_name = str(ret.get("model") or requested_model or "")
    usage_raw = ret.get("usage")
    usage = dict(usage_raw) if isinstance(usage_raw, Mapping) else None

    output_fmt = str(ret.get("output_format") or "").strip().lower()
    default_openai_mime = (
        f"image/{'jpeg' if output_fmt == 'jpg' else output_fmt}"
        if output_fmt in ("png", "jpeg", "jpg", "webp", "gif", "svg")
        else None
    )
    if default_openai_mime == "image/svg":
        default_openai_mime = "image/svg+xml"

    # 1. OpenAI Images 标准结构: {"data": [{"b64_json": ..., "url": ..., "revised_prompt": ...}]}
    data_items = ret.get("data")
    if isinstance(data_items, list):
        for entry in data_items:
            if not isinstance(entry, Mapping):
                continue
            revised = (
                str(entry["revised_prompt"])
                if isinstance(entry.get("revised_prompt"), str)
                else None
            )
            b64_val = entry.get("b64_json") or entry.get("base64")
            url_val = entry.get("url")
            if isinstance(b64_val, str) and b64_val.strip():
                item = _item_from_b64(
                    b64_val,
                    mime_hint=default_openai_mime,
                    revised_prompt=revised,
                )
                if isinstance(url_val, str) and url_val.strip():
                    item.url = url_val.strip()
                images.append(item)
            elif isinstance(url_val, str) and url_val.strip():
                parsed_item = _item_from_url_or_data_uri(url_val, revised_prompt=revised)
                if parsed_item is not None:
                    images.append(parsed_item)

    # 2. OpenAI Chat Completions 结构: {"choices": [{"message": {...}}]}
    choices = ret.get("choices")
    if isinstance(choices, list):
        for choice in choices:
            if not isinstance(choice, Mapping):
                continue
            message = choice.get("message")
            if not isinstance(message, Mapping):
                continue

            msg_images = message.get("images")
            if isinstance(msg_images, list):
                for img_entry in msg_images:
                    if isinstance(img_entry, str):
                        parsed = _item_from_url_or_data_uri(img_entry)
                        if parsed is not None:
                            images.append(parsed)
                    elif isinstance(img_entry, Mapping):
                        img_url_obj = img_entry.get("image_url")
                        u = (
                            img_url_obj.get("url")
                            if isinstance(img_url_obj, Mapping)
                            else img_entry.get("url")
                        )
                        b64 = img_entry.get("b64_json") or img_entry.get("data")
                        if isinstance(u, str) and u.strip():
                            parsed = _item_from_url_or_data_uri(u)
                            if parsed is not None:
                                images.append(parsed)
                        elif isinstance(b64, str) and b64.strip():
                            images.append(_item_from_b64(b64))

            msg_content = message.get("content")
            if isinstance(msg_content, list):
                for part in msg_content:
                    if not isinstance(part, Mapping):
                        continue
                    ptype = part.get("type")
                    if ptype == "image_url":
                        img_url_obj = part.get("image_url")
                        u = (
                            img_url_obj.get("url")
                            if isinstance(img_url_obj, Mapping)
                            else None
                        )
                        if isinstance(u, str) and u.strip():
                            parsed = _item_from_url_or_data_uri(u)
                            if parsed is not None:
                                images.append(parsed)
                    elif ptype in ("image", "output_image"):
                        b64 = (
                            part.get("b64_json")
                            or part.get("data")
                            or part.get("image_base64")
                        )
                        u = part.get("url")
                        if isinstance(b64, str) and b64.strip():
                            images.append(
                                _item_from_b64(
                                    b64,
                                    mime_hint=str(part["mime_type"])
                                    if part.get("mime_type")
                                    else None,
                                )
                            )
                        elif isinstance(u, str) and u.strip():
                            parsed = _item_from_url_or_data_uri(u)
                            if parsed is not None:
                                images.append(parsed)
                    elif ptype == "text" and isinstance(part.get("text"), str):
                        t = part["text"].strip()
                        if t:
                            texts.append(t)
                            images.extend(_extract_from_chat_text(t))
            elif isinstance(msg_content, str) and msg_content.strip():
                t = msg_content.strip()
                texts.append(t)
                images.extend(_extract_from_chat_text(t))

    if not images:
        raise ValueError(f"生图 API 未返回有效图片: {_describe_failure_reason(ret)}")

    return ImageGenerationResult(
        images=images,
        text="\n".join(texts),
        model=model_name,
        usage=usage,
        raw_response=raw_dict,
    )
