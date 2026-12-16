"""工作区媒体读取：把沙盒文件转换成 MCP 多模态工具结果。

本模块只负责读取与格式归一，不判断当前聊天模型的多模态能力；模型不支持
时由 ``LLMCoordinator`` / ``SubAgentRunner`` 的工具结果格式化层调用
``MediaProcessor`` 自动降级为文本。
"""

import base64
import posixpath
from typing import Literal

from mcp.types import (
    AudioContent,
    BlobResourceContents,
    CallToolResult,
    EmbeddedResource,
    ImageContent,
    TextContent,
)

from atribot.common_utils.file.image_utils import IMAGE_MAX_BYTES, url_to_image_jpeg
from atribot.common_utils.file.media_utils import (
    AUDIO_MAX_BYTES,
    VIDEO_MAX_BYTES,
    url_to_audio_mp3,
    url_to_video_mp4,
)
from atribot.LLMchat.tools.sandbox_tools.execution import read_sandbox_bytes
from atribot.LLMchat.tools.sandbox_tools.runtime import require_sandbox
from atribot.LLMchat.tools.sandbox_tools.workspace import session_workspace

MediaKind = Literal["image", "audio", "video"]

_IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp", "bmp", "tif", "tiff"}
_AUDIO_EXTENSIONS = {
    "mp3", "wav", "ogg", "m4a", "flac", "aac", "amr", "opus", "silk",
}
_VIDEO_EXTENSIONS = {"mp4", "webm", "mov", "mkv", "avi", "flv", "m4v", "mpeg", "mpg"}

_MEDIA_LIMITS: dict[MediaKind, int] = {
    "image": IMAGE_MAX_BYTES,
    "audio": AUDIO_MAX_BYTES,
    "video": VIDEO_MAX_BYTES,
}
_MEDIA_NAMES: dict[MediaKind, str] = {
    "image": "图片",
    "audio": "音频",
    "video": "视频",
}


def resolve_workspace_path(path: str, group_id: int | None, user_id: int | None) -> str:
    """将工具路径归一为沙盒内绝对路径。

    相对路径基于当前会话工作区；绝对路径保持允许，与 ``run_command`` /
    ``send_file`` 的权限语义一致。兼容模型传入 ``file://`` 前缀。
    """
    normalized = path.strip().replace("\\", "/")
    if normalized.startswith("file://"):
        normalized = normalized[len("file://"):]
    if not normalized:
        raise ValueError("文件路径不能为空")
    # Windows 本机后端可能传入 C:/...；统一成正斜杠后按绝对路径处理。
    is_windows_absolute = len(normalized) >= 3 and normalized[1] == ":" and normalized[2] == "/"
    if not posixpath.isabs(normalized) and not is_windows_absolute:
        normalized = f"{session_workspace(group_id, user_id)}/{normalized}"
    return posixpath.normpath(normalized)


def detect_media_kind(filename: str) -> MediaKind | None:
    """按扩展名判断媒体类型；文本、代码和其他二进制文件返回 ``None``。"""
    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if extension in _IMAGE_EXTENSIONS:
        return "image"
    if extension in _AUDIO_EXTENSIONS:
        return "audio"
    if extension in _VIDEO_EXTENSIONS:
        return "video"
    return None


def _error(message: str) -> CallToolResult:
    """构造工具错误结果，由格式化层转为 ``[ERROR]`` tool 消息。"""
    return CallToolResult(content=[TextContent(type="text", text=message)], is_error=True)


async def read_workspace_media(
    path: str,
    *,
    group_id: int | None,
    user_id: int | None,
) -> CallToolResult:
    """读取会话工作区媒体并返回 MCP 内容块；失败统一返回错误文本结果。"""
    try:
        resolved_path = resolve_workspace_path(path, group_id, user_id)
    except ValueError as error:
        return _error(str(error))

    filename = posixpath.basename(resolved_path)
    kind = detect_media_kind(filename)
    if kind is None:
        return _error(
            f"不支持的文件类型: {filename}。read_multimodal_content 仅支持图片、音频和视频；"
            "文本/代码请使用 run_command 或 run_python_code 读取，其他文件请使用 send_file 发送。"
        )

    try:
        sandbox = require_sandbox()
        if not sandbox.is_running:
            return _error("沙盒未运行，无法读取工作区文件")
        read_result = await read_sandbox_bytes(resolved_path, _MEDIA_LIMITS[kind])
        if read_result is None:
            return _error(f"文件不存在: {resolved_path}")

        content, actual_name = read_result
        source = f"base64://{base64.b64encode(content).decode('ascii')}"
        if kind == "image":
            converted = await url_to_image_jpeg(source, file_name=actual_name)
            media_block: ImageContent | AudioContent | EmbeddedResource = ImageContent(
                type="image", data=converted.data, mimeType=converted.mime,
            )
        elif kind == "audio":
            converted = await url_to_audio_mp3(source, file_name=actual_name)
            media_block = AudioContent(
                type="audio", data=converted.data, mimeType=converted.mime,
            )
        else:
            converted = await url_to_video_mp4(source, file_name=actual_name)
            media_block = EmbeddedResource(
                type="resource",
                resource=BlobResourceContents(
                    uri=f"file:///{resolved_path.lstrip('/')}",
                    mimeType=converted.mime,
                    blob=converted.data,
                ),
            )
    except FileNotFoundError:
        return _error(f"文件不存在: {resolved_path}")
    except Exception as error:
        return _error(f"读取{_MEDIA_NAMES[kind]}失败: {error}")

    header = (
        f"已读取{_MEDIA_NAMES[kind]}: {resolved_path}\n"
        f"类型: {converted.mime}，发送大小: {len(converted.data) * 3 // 4} 字节"
    )
    return CallToolResult(
        content=[TextContent(type="text", text=header), media_block],
        is_error=False,
    )
