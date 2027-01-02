"""M7.13a–c WebUI 聊天会话服务层（不依赖 FastAPI）

功能职责：
- 会话模型：每个会话是一个虚拟私聊用户，``user_id`` 在 ``1..WEBUI_ID_MAX`` 最小空闲分配；
  历史写入 ``chat_context`` 表（先在 ``users`` 落昵称行满足外键），数据库不可用时自动退化为内存会话。
- 流式广播：向 ``StreamHub`` 的 ``chat.<session_id>`` 主题发布事件（以及兼容本地队列监听器），
  核心生成循环复用 ``SubAgentRunner.run(max_turns=MAX_TURNS)``（``stream=True``）。
- 附件仓库：流式大小校验（图片 30MB / 音频 50MB / 文件 100MB / 视频 200MB）、随机文件名落盘、
  服务端 MIME 白名单推导、魔数嗅探与 24 小时过期自动清理。
- 后台任务衔接：模块级 ``registry``、``ChatSession``、``start_turn``、``start_background_notification_turn``
  与 ``BackgroundTaskCoordinator`` 保持完整接口兼容。
"""

from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime
import json
import logging
import mimetypes
from pathlib import Path
import re
import secrets
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Set, Union

from atribot.common_utils.file.file_utils import resolve_file_to_bytes
from atribot.common_utils.file.image_utils import url_to_image_jpeg
from atribot.common_utils.file.media_utils import url_to_audio_mp3, url_to_video_mp4
from atribot.core.platform.send_client import SendClientBase
from atribot.core.service_container import container
from atribot.core.type.bot_types import atriMessageEvent
from atribot.core.type.chat_message_types import FileSegment as PlatformFileSegment
from atribot.core.type.context_types import RunFinishReason
from atribot.LLMchat.agent.context.context import AgentContext
from atribot.LLMchat.agent.message import (
    AssistantMessage,
    AudioSegment,
    FileSegment,
    ImageBase64Segment,
    TextSegment,
    ToolMessage,
    UserMessage,
    VideoBase64Segment,
)
from atribot.LLMchat.media_context import collapse_agent_context_media
from atribot.web_panel.core import config_io
from atribot.web_panel.core.errors import ApiError

if TYPE_CHECKING:
    from atribot.web_panel.core.stream import StreamHub

WEBUI_ID_MAX = 9999
"""WebUI 会话 user_id 保留区间上限（真实 QQ 号从 1 万起步，不会冲突）"""

MAX_TURNS = 20
"""单轮对话内 Agent 最大步数（与 sub_agent 工具一致）"""

WEBUI_PRESET = "webui"
"""聊天页固定使用的工具预设名（config.json tool_presets；缺失时保存会自动补齐）"""

PERSONA_CUSTOM = "custom"
"""play_role 列中标记自定义人设的值（自定义人设全文只保存在浏览器本地）"""

BG_NOTICE_PREFIX = "[系统后台通知]\n"
"""后台任务完成通知写入上下文时的系统前缀标记（用于与真实用户消息区分，不计入编辑序号 um_index）"""

FILE_URL_PREFIX = "/api/v1/ext/chat/files"

IMAGE_LIMIT = 30 * 1024 * 1024
AUDIO_LIMIT = 50 * 1024 * 1024
VIDEO_LIMIT = 200 * 1024 * 1024
FILE_LIMIT = 100 * 1024 * 1024

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".avif"}
_AUDIO_EXTS = {".mp3", ".wav", ".ogg", ".flac", ".aac", ".m4a", ".opus", ".silk", ".amr"}
_VIDEO_EXTS = {".mp4", ".webm", ".mov", ".avi", ".mkv", ".flv", ".m4v"}

_EXT_MIME = {
    # 服务端 MIME 白名单：只映射媒体与常见文档，绝不把客户端 content_type 原样回吐，
    # 也不映射 .html/.svg/.js/.xml 之类可同源执行/渲染的类型
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".avif": "image/avif",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
    ".aac": "audio/aac",
    ".m4a": "audio/mp4",
    ".opus": "audio/opus",
    ".silk": "audio/silk",
    ".amr": "audio/amr",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".avi": "video/x-msvideo",
    ".mkv": "video/x-matroska",
    ".flv": "video/x-flv",
    ".m4v": "video/x-m4v",
    ".pdf": "application/pdf",
    ".txt": "text/plain; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".json": "application/json",
    ".zip": "application/zip",
}

_MAGIC_EXT_SNIPPETS: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", ".png"),
    (b"\xff\xd8\xff", ".jpg"),
    (b"GIF87a", ".gif"),
    (b"GIF89a", ".gif"),
    (b"fLaC", ".flac"),
    (b"OggS", ".ogg"),
    (b"ID3", ".mp3"),
)

log = logging.getLogger("atri-bot.WebPanel.ext.chat")

# 当前活跃面板的 StreamHub 集合（支持多实例测试与热重载装卸）
_active_hubs: Set["StreamHub"] = set()
_active_task_spawners: List[Callable[..., asyncio.Task[Any]]] = []


def bind_hub(hub: "StreamHub", task_spawner: Optional[Callable[..., asyncio.Task[Any]]] = None) -> None:
    """将面板 ``StreamHub`` 绑定到聊天事件广播总线"""
    _active_hubs.add(hub)
    if task_spawner is not None and task_spawner not in _active_task_spawners:
        _active_task_spawners.append(task_spawner)


def unbind_hub(hub: "StreamHub", task_spawner: Optional[Callable[..., asyncio.Task[Any]]] = None) -> None:
    """解绑面板 ``StreamHub``"""
    _active_hubs.discard(hub)
    if task_spawner is not None:
        try:
            _active_task_spawners.remove(task_spawner)
        except ValueError:
            pass


def has_active_hub() -> bool:
    """返回当前是否有活跃的 v2 面板实例在监听聊天事件"""
    return bool(_active_hubs)


def _spawn_task(coro: Any, *, name: Optional[str] = None) -> asyncio.Task[Any]:
    if _active_task_spawners:
        try:
            return _active_task_spawners[-1](coro, name=name)
        except RuntimeError:
            pass
    return asyncio.create_task(coro, name=name)


def chat_topic(session_id: int) -> str:
    return f"chat.{int(session_id)}"


def publish_chat_event(session_id: int, payload: Dict[str, Any]) -> None:
    topic = chat_topic(session_id)
    for hub in list(_active_hubs):
        try:
            hub.publish(topic, payload)
        except Exception:
            log.debug("向 StreamHub 发布 %s 事件失败", topic, exc_info=True)


def is_background_notice_text(content: Any) -> bool:
    """判断消息文本是否为系统后台通知"""
    return isinstance(content, str) and content.startswith(BG_NOTICE_PREFIX)


def strip_background_notice_prefix(content: str) -> str:
    """剥离系统后台通知前缀以供前端折叠块展示"""
    return content[len(BG_NOTICE_PREFIX) :] if content.startswith(BG_NOTICE_PREFIX) else content


# ---------- 附件仓库 (M7.13c) ----------

_attachments: Dict[str, Dict[str, Any]] = {}
"""附件 id -> {id, path, name, mime, kind, size}（进程内注册表，文件落盘在临时目录）"""
_upload_dir_override: Optional[Path] = None


def set_upload_dir_override(directory: Optional[Path]) -> None:
    """仅用于单元测试覆盖附件落盘目录"""
    global _upload_dir_override
    _upload_dir_override = Path(directory) if directory is not None else None


def upload_dir() -> Path:
    if _upload_dir_override is not None:
        _upload_dir_override.mkdir(parents=True, exist_ok=True)
        return _upload_dir_override
    try:
        root = Path(container.get("config").file_path.project_root)
    except Exception:
        root = Path.cwd()
    directory = root / "document" / "temp" / "webui_chat"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def classify_file(name: str, mime: str = "") -> str:
    """按扩展名/MIME 判定附件类别（image/audio/video/file）"""
    ext = Path(name).suffix.lower()
    if ext in _IMAGE_EXTS:
        return "image"
    if ext in _AUDIO_EXTS:
        return "audio"
    if ext in _VIDEO_EXTS:
        return "video"
    if mime.startswith("image/"):
        return "image"
    if mime.startswith("audio/"):
        return "audio"
    if mime.startswith("video/"):
        return "video"
    return "file"


def size_limit_for(kind: str) -> int:
    return {
        "image": IMAGE_LIMIT,
        "audio": AUDIO_LIMIT,
        "video": VIDEO_LIMIT,
        "file": FILE_LIMIT,
    }.get(kind, FILE_LIMIT)


def _sniff_ext(data: bytes) -> str:
    """按文件头魔数猜测扩展名（WebP/WAV/MP3 帧头需按偏移判断）"""
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return ".wav"
    if len(data) >= 2 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0:
        return ".mp3"
    for magic, ext in _MAGIC_EXT_SNIPPETS:
        if data.startswith(magic):
            return ext
    return ".bin"


def save_attachment(name: str, mime: str, data: bytes) -> Dict[str, Any]:
    """落盘一个附件并登记注册表，返回描述信息

    文件名与 MIME 一律在服务端推导：
    - ``name`` 只保留 basename，落盘文件名由 128-bit 随机 hex ID + 净化字母数字扩展名组成；
    - MIME 仅查服务端白名单，绝不使用客户端 ``content_type``（防止 HTML/SVG 伪装为同源页面渲染）；
    - ``mime`` 参数仅用于 ``classify_file`` 的类别兜底判定。
    """
    safe_name = Path(name or "").name.replace("\\", "/").split("/")[-1].strip() or "file"
    kind = classify_file(safe_name, mime)
    limit = size_limit_for(kind)
    if len(data) > limit:
        raise ApiError(
            "chat.attachment_too_large",
            f"{kind} 大小超过限制 {limit // (1024 * 1024)}MB: {safe_name}",
            413,
            details={"kind": kind, "limit": limit, "size": len(data)},
        )

    att_id = secrets.token_hex(16)
    cleaned = re.sub(r"[^a-z0-9]", "", Path(safe_name).suffix.lower().lstrip("."))[:10]
    ext = f".{cleaned}" if cleaned else _sniff_ext(data)
    path = upload_dir() / f"{att_id}{ext}"
    path.write_bytes(data)
    info = {
        "id": att_id,
        "path": str(path),
        "name": safe_name,
        "mime": _EXT_MIME.get(ext, "application/octet-stream"),
        "kind": kind,
        "size": len(data),
    }
    _attachments[att_id] = info
    return info


def get_attachment(att_id: str) -> Optional[Dict[str, Any]]:
    if not isinstance(att_id, str) or not re.fullmatch(r"[0-9a-f]{16,64}", att_id):
        return None
    info = _attachments.get(att_id)
    if info is not None:
        if Path(info["path"]).is_file():
            return info
        _attachments.pop(att_id, None)

    # 进程重启后内存注册表为空：按随机 id 前缀回查落盘文件，保证历史消息里的附件仍可展示
    try:
        matches = [p for p in upload_dir().glob(f"{att_id}.*") if p.is_file()]
    except OSError:
        matches = []
    if not matches:
        return None
    path = matches[0]
    ext = path.suffix.lower()
    mime = _EXT_MIME.get(ext, "") or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    try:
        size = path.stat().st_size
    except OSError:
        return None
    info = {
        "id": att_id,
        "path": str(path),
        "name": f"{att_id}{ext}",
        "mime": mime,
        "kind": classify_file(path.name, mime),
        "size": size,
    }
    _attachments[att_id] = info
    return info


def purge_old_uploads(max_age_hours: float = 24.0) -> None:
    """清理超期的上传文件与注册表项（进程重启后注册表为空，靠 mtime 兜底删盘上残留）"""
    deadline = time.time() - max_age_hours * 3600
    for att_id, info in list(_attachments.items()):
        try:
            if Path(info["path"]).stat().st_mtime < deadline:
                Path(info["path"]).unlink(missing_ok=True)
                _attachments.pop(att_id, None)
        except OSError:
            continue
    try:
        for file in upload_dir().iterdir():
            try:
                if file.is_file() and file.stat().st_mtime < deadline:
                    file.unlink(missing_ok=True)
            except OSError:
                continue
    except OSError:
        pass


def attachment_brief(info: Dict[str, Any]) -> Dict[str, Any]:
    """附件的面向前端摘要（预览/下载统一走 ``/api/v1/ext/chat/files/{id}``）"""
    return {
        "id": info["id"],
        "name": info["name"],
        "kind": info["kind"],
        "mime": info["mime"],
        "size": info["size"],
        "url": f"{FILE_URL_PREFIX}/{info['id']}",
    }


# ---------- 合成消息事件与发送客户端 ----------


class WebuiSendClient(SendClientBase):
    """WebUI 会话的发送客户端：出站媒体落盘为会话附件并推到 ``chat.<id>`` 主题"""

    def __init__(self, session_id: int) -> None:
        self.session_id = session_id

    def _session(self) -> "ChatSession":
        session = registry.get(self.session_id)
        if session is None:
            raise RuntimeError(f"WebUI 会话 #{self.session_id} 已不存在")
        return session

    async def send(self, message: Any) -> Optional[dict]:
        raise RuntimeError("WebUI 会话不支持 SendMessage 直发，请使用 deliver_* 系列")

    async def async_send(self, action: str, params: dict) -> Optional[dict]:
        raise RuntimeError(f"WebUI 会话不支持平台 API 调用: {action}")

    async def send_group_msg(self, group_id: int, message: str | list) -> Optional[dict]:
        raise RuntimeError("WebUI 会话不存在群聊目标")

    async def send_private_msg(
        self,
        user_id: int,
        message: str | list,
        auto_escape: bool = False,
    ) -> Optional[dict]:
        session = self._session()
        session.broadcast({"type": "assistant_note", "text": str(message)})
        return None

    async def close(self) -> None:
        return None

    async def _deliver_attachment(
        self,
        url: str,
        name: Optional[str],
        fallback_stem: str,
    ) -> Optional[dict]:
        """解析载荷（base64/本地路径/URL）→ 落盘附件 → 广播卡片，返回投递摘要"""
        session = self._session()
        try:
            resolved_name, data = await resolve_file_to_bytes(
                url, name or fallback_stem, max_bytes=FILE_LIMIT
            )
        except Exception as exc:
            raise RuntimeError(f"文件载荷解析失败: {exc}") from exc
        if not Path(resolved_name).suffix:
            resolved_name += _sniff_ext(data)

        kind = classify_file(resolved_name)
        limit = size_limit_for(kind)
        if len(data) > limit:
            raise RuntimeError(
                f"文件超过 WebUI {kind} 附件限额 {limit // (1024 * 1024)}MB: {resolved_name}"
            )

        mime = mimetypes.guess_type(resolved_name)[0] or ""
        info = save_attachment(resolved_name, mime, data)
        brief = attachment_brief(info)
        session.pending_files.append(brief)
        session.broadcast({"type": "attachment", "file": brief})
        return {"file_id": info["id"], "name": resolved_name}

    async def send_personal_pictures(
        self,
        qq_id: int,
        url_img: str = "",
        default: bool = False,
        local_Path_type: bool = False,
    ) -> Optional[dict]:
        return await self._deliver_attachment(url_img, None, "image.png")

    async def send_personal_audio(
        self,
        qq_id: int,
        url_audio: str = "",
        default: bool = False,
        local_Path_type: bool = False,
    ) -> Optional[dict]:
        return await self._deliver_attachment(url_audio, None, "audio.mp3")

    async def send_personal_file(
        self,
        qq_id: int,
        url_file: str = "",
        name: str | None = None,
        default: bool = False,
        local_Path_type: bool = True,
    ) -> Optional[dict]:
        return await self._deliver_attachment(url_file, name, "file.bin")

    async def send_private_merge_text(
        self,
        qq_id: int,
        message: str,
        source: str = "ATRI",
        preview: str = "ATRI:点击查看消息",
        user_id: int = 3889393615,
        nickname: str = "ATRI-亚托莉",
    ) -> Optional[dict]:
        session = self._session()
        session.broadcast({"type": "merge_text", "source": source, "message": message})
        return None

    async def send_personal_music(
        self,
        qq_id: int,
        type: str,
        id: str | None = None,
        url: str | None = None,
        image: str | None = None,
        singer: str | None = None,
        title: str | None = None,
        content: str | None = None,
    ) -> Optional[dict]:
        session = self._session()
        parts = [f"分享音乐[{type}]", title or id or url or ""]
        if singer:
            parts.append(f"歌手: {singer}")
        if url:
            parts.append(url)
        session.broadcast({"type": "assistant_note", "text": " · ".join(p for p in parts if p)})
        return None


def _attachment_file_resolver() -> Callable[[List[str]], List[PlatformFileSegment]]:
    """构造按文件名检索 WebUI 附件注册表的查找器（供 ``add_file`` / ``run_python_code`` 消费）"""

    def resolve(names: List[str]) -> List[PlatformFileSegment]:
        remaining = set(names or [])
        found: List[PlatformFileSegment] = []
        for info in _attachments.values():
            if info["name"] in remaining:
                remaining.discard(info["name"])
                found.append(
                    PlatformFileSegment.from_local_path(
                        info["path"],
                        file_name=info["name"],
                        url=info["path"],
                        file_size=info["size"],
                    )
                )
        return found

    return resolve


class WebuiMessageEvent(atriMessageEvent):
    """WebUI 会话的合成私聊消息信封：``user_id=会话id``、``chat_scope=private``、``source=webui``"""

    def __init__(self, user_id: int) -> None:
        stub = SimpleNamespace(
            time=int(time.time()),
            user_id=user_id,
            group_id=None,
            is_at=False,
            message_id=None,
        )
        super().__init__(stub, send_client=WebuiSendClient(user_id), source="webui")
        self.set_extra("file_resolver", _attachment_file_resolver())
        live = registry.get(user_id)
        if live is not None:
            self.set_extra("webui_generation_id", live.generation_id)


# ---------- 服务解析（惰性获取，允许独立开发模式无容器时安全运行） ----------


def get_supplier_manager() -> Any:
    from atribot.LLMchat.model_api.ai_connection_manager import LLMConnectionManager

    return container.get_by_type(LLMConnectionManager)


def model_capabilities(supplier: str, model: str) -> Dict[str, bool]:
    """读取模型多模态能力标记；供应商/模型未知时全 False"""
    caps = {"visual_sense": False, "audio_sense": False, "video_sense": False}
    try:
        manager = get_supplier_manager()
        conn = manager.connections.get(supplier)
        info = (conn.model_dict.get(model) or {}) if conn is not None else {}
    except Exception:
        info = {}
    for key in caps:
        caps[key] = bool(info.get(key))
    return caps


def _get_media_processor() -> Any:
    from atribot.LLMchat.media_processor import MediaProcessor

    return container.get_by_type(MediaProcessor)


def _tool_calls_service() -> Optional[Any]:
    if not container.exists("ToolCalls"):
        return None
    try:
        return container.get("ToolCalls")
    except Exception:
        return None


def _try_get_config() -> Optional[Any]:
    try:
        from atribot.core.atri_config import atriConfig

        return container.get_by_type(atriConfig)
    except Exception:
        try:
            if container.exists("config"):
                return container.get("config")
        except Exception:
            pass
    return None


# ---------- 用户消息构建（附件 → 消息段，与 QQ 管线同构） ----------


async def build_user_content(
    text: str,
    file_infos: List[Dict[str, Any]],
    caps: Dict[str, bool],
) -> Union[str, List[Any]]:
    """把文本与附件构建为 ``UserMessage.content``"""
    if not file_infos:
        return text

    media_processor = None
    try:
        media_processor = _get_media_processor()
    except Exception:
        pass

    segments: List[Any] = [TextSegment(text)] if text else []

    for info in file_infos:
        path = info["path"]
        name = info["name"]
        kind = info["kind"]
        try:
            if kind == "image":
                result = await url_to_image_jpeg(path, file_name=name)
                if caps["visual_sense"]:
                    segments.append(ImageBase64Segment(result.data, result.mime))
                else:
                    desc = (
                        await media_processor.image_to_text(result.data_uri, name)
                        if media_processor
                        else "图片（未配置识别模型）"
                    )
                    segments.append(TextSegment(f"[图片 {name} 描述: {desc}]"))
            elif kind == "audio":
                result = await url_to_audio_mp3(path, file_name=name)
                if caps["audio_sense"]:
                    segments.append(AudioSegment(result.data, result.fmt))
                else:
                    desc = (
                        await media_processor.audio_to_text(result.data_uri)
                        if media_processor
                        else "音频（未配置识别模型）"
                    )
                    segments.append(TextSegment(f"[音频 {name} 转文字: {desc}]"))
            elif kind == "video":
                result = await url_to_video_mp4(path, file_name=name)
                if caps["video_sense"]:
                    segments.append(VideoBase64Segment(result.data, result.mime))
                else:
                    desc = (
                        await media_processor.video_to_text(result.data_uri)
                        if media_processor
                        else "视频（未配置识别模型）"
                    )
                    segments.append(TextSegment(f"[视频 {name} 内容: {desc}]"))
            else:
                segments.append(TextSegment(f"[文件 {name}]"))
                segments.append(FileSegment(url=path, mime=info["mime"]))
        except Exception as exc:
            log.warning("附件 %s (%s) 处理失败: %s", name, kind, exc)
            segments.append(TextSegment(f"[附件 {name} 处理失败: {exc}]"))

    return segments


# ---------- 上下文序列化（媒体不落库，防 JSONB 膨胀） ----------


def _stringify_segments(content: Any) -> str:
    parts: List[str] = []
    for seg in content:
        seg_dict = seg.to_dict()
        if seg_dict.get("type") == "text":
            parts.append(seg_dict["text"])
        else:
            parts.append(f"[{seg_dict.get('type', 'media')} 已省略]")
    return "".join(parts)


def serialize_context(ctx: AgentContext) -> List[Dict[str, Any]]:
    """``AgentContext`` -> ``chat_context.context_data`` 的 JSON 结构"""
    items: List[Dict[str, Any]] = []
    for msg in ctx.messages:
        if isinstance(msg, UserMessage):
            content = msg.content if isinstance(msg.content, str) else _stringify_segments(msg.content)
            items.append({"role": "user", "content": content})
        elif isinstance(msg, AssistantMessage):
            entry: Dict[str, Any] = {"role": "assistant", "content": msg.content or ""}
            if msg.tool_calls:
                entry["tool_calls"] = msg.tool_calls
            items.append(entry)
        elif isinstance(msg, ToolMessage):
            content = msg.content if isinstance(msg.content, str) else _stringify_segments(msg.content)
            items.append(
                {
                    "role": "tool",
                    "tool_call_id": msg.tool_call_id,
                    "name": msg.name,
                    "content": content,
                }
            )
    return items


def new_agent_context() -> AgentContext:
    """新建带“工具结果截断 + 总结式”压缩策略的 AgentContext"""
    from atribot.LLMchat.agent.context.summarize_compression import SummaryCompressionStrategy
    from atribot.LLMchat.agent.context.tool_truncate_compression import ToolTruncateCompressionStrategy

    return AgentContext(
        compression_strategies=[
            ToolTruncateCompressionStrategy(),
            SummaryCompressionStrategy(),
        ]
    )


def deserialize_context(items: List[Dict[str, Any]]) -> AgentContext:
    """``chat_context.context_data`` -> ``AgentContext``"""
    ctx = new_agent_context()
    for item in items or []:
        role = item.get("role")
        if role == "user":
            ctx.append(UserMessage(content=item.get("content", "")))
        elif role == "assistant":
            ctx.append(
                AssistantMessage(
                    content=item.get("content") or "",
                    tool_calls=item.get("tool_calls"),
                )
            )
        elif role == "tool":
            ctx.append(
                ToolMessage(
                    name=item.get("name", ""),
                    tool_call_id=item.get("tool_call_id", ""),
                    content=item.get("content", ""),
                )
            )
    return ctx


# ---------- 数据库持久化（直连 database 服务，避开 ChatManager 热缓存） ----------


def _db() -> Any:
    return container.get("database")


async def db_list_ids() -> List[int]:
    rows = await _db().execute_SQL(
        "SELECT user_id FROM chat_context WHERE user_id < $1",
        (WEBUI_ID_MAX,),
    )
    return sorted(int(r["user_id"]) for r in rows or [])


async def db_load(session_id: int) -> Optional[Dict[str, Any]]:
    try:
        db = _db()
    except Exception:
        return None
    rows = await db.execute_SQL(
        "SELECT context_data, play_role, total_tokens, last_updated "
        "FROM chat_context WHERE user_id = $1",
        (session_id,),
    )
    if not rows:
        return None
    row = rows[0]
    context_data = row.get("context_data")
    if isinstance(context_data, str):
        context_data = json.loads(context_data)
    return {
        "context_data": context_data or [],
        "play_role": row.get("play_role"),
        "total_tokens": row.get("total_tokens") or 0,
        "last_updated": str(row.get("last_updated") or ""),
    }


async def db_save(session: "ChatSession") -> None:
    """``users`` 落昵称行（满足外键）+ upsert ``chat_context``；无 DB 时仅告警退化为内存会话"""
    items = serialize_context(session.context)
    total_tokens = session.context.count_estimate_tokens()
    play_role = session.persona_key or PERSONA_CUSTOM
    try:
        db = _db()
        await db.execute_SQL(
            "INSERT INTO users (user_id, nickname) VALUES ($1, $2) "
            "ON CONFLICT (user_id) DO UPDATE SET nickname = EXCLUDED.nickname",
            (session.id, f"聊天{session.id}"),
        )
        await db.execute_SQL(
            "INSERT INTO chat_context (user_id, group_id, context_data, total_tokens, play_role, last_updated) "
            "VALUES ($1, NULL, $2, $3, $4, CURRENT_TIMESTAMP) "
            "ON CONFLICT (user_id) DO UPDATE SET "
            "context_data = EXCLUDED.context_data, "
            "total_tokens = EXCLUDED.total_tokens, "
            "play_role = EXCLUDED.play_role, "
            "last_updated = CURRENT_TIMESTAMP",
            (session.id, json.dumps(items, ensure_ascii=False), total_tokens, play_role),
        )
    except Exception as exc:
        log.debug("会话 %s 历史保存跳过（内存模式运行）: %s", session.id, exc)


async def db_delete(session_id: int) -> None:
    try:
        db = _db()
        await db.execute_SQL("DELETE FROM chat_context WHERE user_id = $1", (session_id,))
        await db.execute_SQL("DELETE FROM users WHERE user_id = $1", (session_id,))
    except Exception as exc:
        log.debug("会话 %s 数据库记录删除跳过: %s", session_id, exc)


# ---------- 会话与注册表 (M7.13a) ----------


class ChatSession:
    """一个 WebUI 聊天会话：独立 ``AgentContext`` + ``StreamHub`` 推流 + 展示用时间线"""

    def __init__(self, session_id: int) -> None:
        self.id: int = session_id
        self.generation_id: str = secrets.token_hex(8)
        """当前会话实例唯一代际标识（防止删除后复用最小空闲 session_id 导致旧后台任务串台）"""
        self.context: AgentContext = new_agent_context()
        self.persona_key: Optional[str] = None
        self.custom_persona: str = ""
        self.last_settings: Dict[str, Any] = {}
        self.timeline: List[Dict[str, Any]] = []
        self.task: Optional[asyncio.Task[Any]] = None
        self.listeners: Set[asyncio.Queue[Dict[str, Any]]] = set()
        self.pending_files: List[Dict[str, Any]] = []
        self.updated_at: float = time.time()

    def subscribe(self) -> asyncio.Queue[Dict[str, Any]]:
        queue: asyncio.Queue[Dict[str, Any]] = asyncio.Queue()
        self.listeners.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[Dict[str, Any]]) -> None:
        self.listeners.discard(queue)

    def broadcast(self, message: Dict[str, Any]) -> None:
        self.updated_at = time.time()
        payload = dict(message)
        payload.setdefault("session", self.id)
        for queue in list(self.listeners):
            queue.put_nowait(payload)
        publish_chat_event(self.id, payload)

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    def touch(self) -> None:
        self.updated_at = time.time()

    def append_user_timeline(self, text: str, files: List[Dict[str, Any]], nonce: str = "") -> float:
        ts = time.time()
        self.timeline.append({"type": "user", "text": text, "files": files, "nonce": nonce, "ts": ts})
        return ts

    def append_system_notice_timeline(self, text: str, source: str = "后台任务完成通知") -> float:
        ts = time.time()
        self.timeline.append({"type": "system_notice", "source": source, "text": text, "ts": ts})
        return ts

    def append_assistant_timeline(self, summary: Dict[str, Any]) -> None:
        self.timeline.append({"type": "assistant", **summary})

    def to_detail(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "generation_id": self.generation_id,
            "running": self.running,
            "persona": self.persona_key or PERSONA_CUSTOM,
            "total_tokens": self.context.count_estimate_tokens(),
            "updated": datetime.fromtimestamp(self.updated_at).strftime("%Y-%m-%d %H:%M:%S"),
            "title": _timeline_title(self.timeline),
            "items": deepcopy(self.timeline),
        }


def history_payload(session: ChatSession) -> Dict[str, Any]:
    return {
        "type": "history",
        "session": session.id,
        "items": deepcopy(session.timeline),
        "running": session.running,
        "persona": session.persona_key or PERSONA_CUSTOM,
    }


def _context_title(context_data: Optional[List[Dict[str, Any]]]) -> str:
    for item in context_data or []:
        if item.get("role") == "user" and not is_background_notice_text(item.get("content")):
            text = str(item.get("content") or "").strip().replace("\n", " ")
            if text:
                return text[:20]
    return ""


def _timeline_title(timeline: List[Dict[str, Any]]) -> str:
    for item in timeline:
        if item.get("type") == "user":
            text = str(item.get("text") or "").strip().replace("\n", " ")
            if text:
                return text[:20]
    return ""


def _timeline_from_row(context_data: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    timeline: List[Dict[str, Any]] = []
    pending_tools: List[Dict[str, Any]] = []

    def flush_tools() -> None:
        nonlocal pending_tools
        if pending_tools:
            timeline.append({"type": "assistant", "text": "", "tools": pending_tools, "usage": None})
            pending_tools = []

    for item in context_data or []:
        role = item.get("role")
        if role == "user":
            flush_tools()
            raw_content = item.get("content", "")
            if is_background_notice_text(raw_content):
                timeline.append(
                    {
                        "type": "system_notice",
                        "source": "后台任务完成通知",
                        "text": strip_background_notice_prefix(raw_content),
                    }
                )
            else:
                timeline.append({"type": "user", "text": raw_content, "files": [], "nonce": ""})
        elif role == "assistant":
            text = item.get("content") or ""
            if text:
                timeline.append({"type": "assistant", "text": text, "tools": pending_tools, "usage": None})
                pending_tools = []
        elif role == "tool":
            pending_tools.append(
                {
                    "name": item.get("name", ""),
                    "arguments": "",
                    "result": item.get("content", ""),
                    "is_error": False,
                }
            )
    flush_tools()
    return timeline


class SessionRegistry:
    """会话注册表：id 分配（最小空闲，含数据库占用）、创建/加载/删除"""

    def __init__(self) -> None:
        self.sessions: Dict[int, ChatSession] = {}

    async def allocate_id(self) -> int:
        used = set(self.sessions.keys())
        try:
            used.update(await db_list_ids())
        except Exception:
            pass
        candidate = 1
        while candidate in used:
            candidate += 1
        if candidate > WEBUI_ID_MAX:
            raise ApiError("chat.session_limit", f"WebUI 会话数量已达上限 {WEBUI_ID_MAX}", 409)
        return candidate

    async def create(self, persona_key: Optional[str] = None, custom_persona: str = "") -> ChatSession:
        session_id = await self.allocate_id()
        session = ChatSession(session_id)
        session.persona_key = persona_key
        session.custom_persona = custom_persona
        self.sessions[session_id] = session
        log.info("创建 WebUI 会话 #%s", session_id)
        return session

    def get(self, session_id: int) -> Optional[ChatSession]:
        return self.sessions.get(session_id)

    async def get_or_load(self, session_id: int) -> ChatSession:
        if not isinstance(session_id, int) or isinstance(session_id, bool) or not (1 <= session_id <= WEBUI_ID_MAX):
            raise ApiError("chat.invalid_session", f"非法会话 id: {session_id}", 400)
        live = self.sessions.get(session_id)
        if live is not None:
            return live
        row = await db_load(session_id)
        if row is None:
            raise ApiError("chat.session_not_found", f"会话 #{session_id} 不存在", 404)
        session = ChatSession(session_id)
        session.context = deserialize_context(row["context_data"])
        marker = row.get("play_role") or ""
        if marker and marker != PERSONA_CUSTOM:
            session.persona_key = marker
        session.timeline = _timeline_from_row(row["context_data"])
        self.sessions[session_id] = session
        return session

    async def delete(self, session_id: int) -> bool:
        if not isinstance(session_id, int) or isinstance(session_id, bool) or session_id < 1:
            raise ApiError("chat.invalid_session", f"非法会话 id: {session_id}", 400)
        if session_id > WEBUI_ID_MAX and session_id not in self.sessions:
            raise ApiError("chat.invalid_session", f"非法会话 id: {session_id}", 400)

        existed = session_id in self.sessions
        if not existed:
            try:
                existed = (await db_load(session_id)) is not None
            except Exception:
                existed = False

        session = self.sessions.get(session_id)
        if session is not None:
            if session.running and session.task is not None:
                session.task.cancel()
            session.broadcast({"type": "deleted", "session": session_id})
            for queue in list(session.listeners):
                session.unsubscribe(queue)
            self.sessions.pop(session_id, None)
        else:
            publish_chat_event(session_id, {"type": "deleted", "session": session_id})

        # 联动取消该 WebUI 会话名下所有在途后台任务与待发通知泵，防止 id 复用后跨会话串台
        try:
            from atribot.LLMchat.MCP.background_tool import get_background_coordinator

            if container.exists("BackgroundTaskCoordinator"):
                get_background_coordinator().cancel_session_jobs(
                    f"webui:{session_id}",
                    webui_session_id=session_id,
                )
        except Exception:
            pass
        try:
            from atribot.LLMchat.tools.sandbox_tools.shell_jobs import get_shell_job_manager

            if container.exists("ShellJobManager"):
                get_shell_job_manager().kill_jobs_by_session(f"webui:{session_id}")
        except Exception:
            pass

        await db_delete(session_id)
        log.info("删除 WebUI 会话 #%s（id 已释放可复用）", session_id)
        return existed

    async def cancel_all_running(self) -> None:
        """卸载或关闭面板时取消所有仍在运行的生成任务"""
        tasks: List[asyncio.Task[Any]] = []
        for session in list(self.sessions.values()):
            if session.running and session.task is not None:
                session.task.cancel()
                tasks.append(session.task)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def list_overview(self) -> List[Dict[str, Any]]:
        items: Dict[int, Dict[str, Any]] = {}
        try:
            rows = await _db().execute_SQL(
                "SELECT user_id, play_role, total_tokens, last_updated, context_data "
                "FROM chat_context WHERE user_id < $1 ORDER BY user_id",
                (WEBUI_ID_MAX,),
            )
            for row in rows or []:
                sid = int(row["user_id"])
                context_data = row.get("context_data")
                if isinstance(context_data, str):
                    try:
                        context_data = json.loads(context_data)
                    except (ValueError, TypeError):
                        context_data = []
                items[sid] = {
                    "id": sid,
                    "live": False,
                    "running": False,
                    "persona": row.get("play_role") or "",
                    "total_tokens": row.get("total_tokens") or 0,
                    "updated": str(row.get("last_updated") or ""),
                    "title": _context_title(context_data),
                }
        except Exception:
            pass
        for sid, session in self.sessions.items():
            entry = items.get(sid, {"id": sid, "persona": "", "total_tokens": 0, "updated": ""})
            entry.update(
                {
                    "live": True,
                    "running": session.running,
                    "persona": session.persona_key or PERSONA_CUSTOM,
                    "total_tokens": session.context.count_estimate_tokens(),
                    "updated": datetime.fromtimestamp(session.updated_at).strftime("%Y-%m-%d %H:%M:%S"),
                    "title": _timeline_title(session.timeline),
                }
            )
            items[sid] = entry
        return [items[k] for k in sorted(items)]


registry = SessionRegistry()


# ---------- 人设、提示词与启动元信息 ----------


def resolve_persona_text(persona_key: Optional[str], custom_persona: str) -> str:
    if not persona_key or persona_key == "none":
        return ""
    if persona_key == PERSONA_CUSTOM:
        return (custom_persona or "").strip()
    cfg = _try_get_config()
    if cfg is not None:
        try:
            folder = Path(cfg.file_path.chat_manager)
            path = (folder / f"{persona_key}.txt").resolve()
            path.relative_to(folder.resolve())
            if path.is_file():
                return path.read_text(encoding="utf-8")
        except Exception:
            pass
    raise ValueError(f"人设 '{persona_key}' 不存在")


def _skills_prompt() -> str:
    try:
        from atribot.LLMchat.skills.skills_manager import SkillsManager

        return container.get_by_type(SkillsManager).prompt or ""
    except Exception:
        return ""


def build_system_prompt(session: ChatSession) -> str:
    """人设 + WebUI 环境说明 + 可用技能 + 待发现工具提示"""
    persona = resolve_persona_text(session.persona_key, session.custom_persona)
    environment = (
        f"现在的时间是:{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"对话以一对一私聊形式进行，会话用户user_id为{session.id}。"
        "当前为WebUI网页聊天环境:你通过工具发给用户的文件/图片会以可下载的附件卡片呈现,"
        "用户上传过的文件可通过add_file或run_python_code的files参数按文件名引用。"
    )
    prompt = f"{persona}\n\n{environment}".strip() if persona else environment
    skills_prompt = _skills_prompt()
    if skills_prompt:
        prompt += f"\n\n{skills_prompt}"
    tc = _tool_calls_service()
    if tc is not None:
        try:
            deferred_prompt = tc.get_deferred_tools_prompt(WEBUI_PRESET, chat_type="private")
            if deferred_prompt:
                prompt += f"\n{deferred_prompt}"
        except Exception:
            pass
    return prompt


def _list_suppliers_brief() -> List[Dict[str, Any]]:
    """读取可用供应商与模型多模态能力（优先内存连接池，无连接池时回退读 supplier_config.json）"""
    try:
        mgr = get_supplier_manager()
        items: List[Dict[str, Any]] = []
        for name, conn in (mgr.connections or {}).items():
            models = {}
            for m_name, m_info in (conn.model_dict or {}).items():
                info = m_info if isinstance(m_info, dict) else {}
                models[m_name] = {
                    "visual_sense": bool(info.get("visual_sense")),
                    "audio_sense": bool(info.get("audio_sense")),
                    "video_sense": bool(info.get("video_sense")),
                }
            items.append({"name": name, "models": models})
        if items:
            return items
    except Exception:
        pass

    cfg = _try_get_config()
    if cfg is not None:
        try:
            sup_path = Path(cfg.file_path.supplier_config_path)
            _, parsed, valid = config_io.read_json_file(sup_path)
            if valid and isinstance(parsed.get("api"), list):
                items = []
                for entry in parsed["api"]:
                    if not isinstance(entry, dict) or not entry.get("name"):
                        continue
                    raw_models = entry.get("models") if isinstance(entry.get("models"), dict) else {}
                    models = {
                        k: {
                            "visual_sense": bool((v or {}).get("visual_sense")),
                            "audio_sense": bool((v or {}).get("audio_sense")),
                            "video_sense": bool((v or {}).get("video_sense")),
                        }
                        for k, v in raw_models.items()
                        if isinstance(k, str)
                    }
                    items.append({"name": str(entry["name"]), "models": models})
                return items
        except Exception:
            pass
    return []


def _list_personas_brief(default_persona: str) -> List[Dict[str, Any]]:
    cfg = _try_get_config()
    if cfg is None:
        return []
    try:
        folder = Path(cfg.file_path.chat_manager)
        if not folder.is_dir():
            return []
        out: List[Dict[str, Any]] = []
        for p in sorted(folder.glob("*.txt"), key=lambda x: x.stem):
            key = p.stem
            out.append({"key": key, "is_default": key == default_persona})
        return out
    except Exception:
        return []


def get_chat_info() -> Dict[str, Any]:
    """聊天页启动引导信息：默认供应商/模型/人设、可用供应商与人设列表、webui 工具预设、上传限额"""
    cfg = _try_get_config()
    raw = (getattr(cfg, "_raw_config", None) or {}) if cfg is not None else {}
    connect = (raw.get("model") or {}).get("connect") or {}
    chat_parameter = (raw.get("model") or {}).get("chat_parameter") or {}
    default_persona = (raw.get("ai_chat") or {}).get("playRole") or "none"

    tool_presets = raw.get("tool_presets") if isinstance(raw.get("tool_presets"), dict) else {}
    preset_exists = WEBUI_PRESET in tool_presets
    preset_default: List[str] = []
    preset_deferred: List[str] = []

    tc = _tool_calls_service()
    preset_names = list(tc.presets) if tc is not None else list(tool_presets.keys())
    if tc is not None:
        try:
            toolset = tc.presets.get(WEBUI_PRESET)
            if toolset is not None:
                preset_default = list(toolset.names())
                preset_exists = True
            preset_deferred = tc.get_preset_deferred_names(WEBUI_PRESET)
        except Exception:
            pass
    elif preset_exists:
        raw_preset = tool_presets.get(WEBUI_PRESET)
        if isinstance(raw_preset, list):
            preset_default = [x for x in raw_preset if isinstance(x, str)]
        elif isinstance(raw_preset, dict):
            preset_default = [x for x in (raw_preset.get("default") or []) if isinstance(x, str)]
            preset_deferred = [x for x in (raw_preset.get("deferred") or []) if isinstance(x, str)]

    return {
        "defaults": {
            "supplier": connect.get("supplier", ""),
            "model": connect.get("model_name", ""),
            "persona": default_persona,
            "chat_parameter": chat_parameter,
        },
        "suppliers": _list_suppliers_brief(),
        "personas": _list_personas_brief(default_persona),
        "webui_preset": {
            "name": WEBUI_PRESET,
            "exists": preset_exists,
            "default": preset_default,
            "deferred": preset_deferred,
            "preset_names": preset_names,
        },
        "limits": {
            "image": IMAGE_LIMIT,
            "audio": AUDIO_LIMIT,
            "video": VIDEO_LIMIT,
            "file": FILE_LIMIT,
        },
        "max_turns": MAX_TURNS,
        "id_range": [1, WEBUI_ID_MAX],
    }


async def save_webui_tools_preset(
    tools: List[str],
    deferred: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """将 ``webui`` 工具预设的默认组与待发现组持久化到 ``config.json`` 并热重载"""
    target_tools = sorted({t.strip() for t in (tools or []) if isinstance(t, str) and t.strip()})
    target_deferred = (
        sorted({t.strip() for t in deferred if isinstance(t, str) and t.strip()})
        if deferred is not None
        else None
    )

    check_deferred = target_deferred if target_deferred is not None else []
    pair_errors = config_io.validate_tool_presets_dict(
        {"tool_presets": {WEBUI_PRESET: {"default": target_tools, "deferred": check_deferred}}}
    )
    if pair_errors:
        raise ApiError("chat.invalid_tool_preset", pair_errors[0], 400, details={"errors": pair_errors})

    cfg = config_io.get_config()
    path = Path(cfg.config_file_path)
    disk = config_io.current_disk_json(path)
    if not disk and isinstance(getattr(cfg, "_raw_config", None), dict):
        disk = deepcopy(cfg._raw_config)

    presets = disk.setdefault("tool_presets", {})
    existing = presets.get(WEBUI_PRESET)
    created = WEBUI_PRESET not in presets

    if target_deferred is None:
        if isinstance(existing, dict) and isinstance(existing.get("deferred"), list):
            final_deferred = [x for x in existing["deferred"] if isinstance(x, str) and x not in target_tools]
        else:
            final_deferred = []
    else:
        final_deferred = [x for x in target_deferred if x not in target_tools]

    recheck = config_io.validate_tool_presets_dict(
        {"tool_presets": {WEBUI_PRESET: {"default": target_tools, "deferred": final_deferred}}}
    )
    if recheck:
        raise ApiError("chat.invalid_tool_preset", recheck[0], 400, details={"errors": recheck})

    presets[WEBUI_PRESET] = (
        {"default": target_tools, "deferred": final_deferred}
        if final_deferred
        else target_tools
    )
    backup = config_io.backup_file(path)
    config_io.write_json_file(path, disk)

    reloaded = False
    if container.exists("ToolCalls"):
        try:
            cfg.reload_section("tool_presets")
            reloaded = True
        except Exception as exc:
            log.warning("webui 工具预设热重载失败: %s", exc)
    else:
        try:
            cfg._raw_config["tool_presets"] = deepcopy(presets)
        except Exception:
            pass

    return {
        "created": created,
        "tools": target_tools,
        "deferred": final_deferred,
        "backup": str(backup),
        "hot_reloaded": reloaded,
    }


# ---------- 单轮生成执行 (M7.13b) ----------


def _validate_param(key: str, value: Any) -> Optional[Any]:
    try:
        if key == "temperature":
            v = float(value)
            return v if 0 <= v <= 2 else None
        if key == "top_p":
            v = float(value)
            return v if 0 <= v <= 1 else None
        if key == "max_tokens":
            v = int(value)
            return v if 1 <= v <= 200000 else None
        if key == "tool_choice":
            return value if value in ("auto", "none", "required") else None
    except (TypeError, ValueError):
        return None
    return None


_EXTRA_PARAM_BLOCKED = frozenset({"model", "messages", "stream", "tools"})
_EXTRA_PARAM_MAX_BYTES = 16 * 1024


def _sanitize_extra_params(extra: Any) -> Dict[str, Any]:
    if not isinstance(extra, dict) or not extra:
        return {}
    try:
        if len(json.dumps(extra, ensure_ascii=False)) > _EXTRA_PARAM_MAX_BYTES:
            return {}
    except (TypeError, ValueError):
        return {}
    return {k: v for k, v in extra.items() if isinstance(k, str) and k not in _EXTRA_PARAM_BLOCKED}


def _chat_parameter_kwargs(
    params: Optional[Dict[str, Any]] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    cfg = _try_get_config()
    try:
        raw = cfg.model.chat_parameter if cfg is not None else {}
        kwargs = dict(raw) if isinstance(raw, dict) else {}
    except Exception:
        kwargs = {}
    kwargs.setdefault("temperature", 0.6)
    kwargs.setdefault("top_p", 0.9)
    kwargs.setdefault("max_tokens", 65536)
    kwargs.setdefault("tool_choice", "auto")
    for key, value in (params or {}).items():
        parsed = _validate_param(key, value)
        if parsed is not None:
            kwargs[key] = parsed
    kwargs = {**_sanitize_extra_params(extra), **kwargs}
    kwargs["stream"] = True
    return kwargs


def _error_event(message: str, exception_type: str = "") -> Dict[str, Any]:
    return {
        "event_type": "ERROR",
        "error_message": message,
        "exception_type": exception_type,
        "step_index": -1,
    }


def _broadcast_error(session: ChatSession, message: str, exception_type: str = "") -> None:
    session.broadcast({"type": "event", "event": _error_event(message, exception_type)})


def _apply_persona_settings(session: ChatSession, settings: Dict[str, Any]) -> None:
    persona_key = settings.get("persona_key") or None
    if persona_key == PERSONA_CUSTOM:
        session.persona_key = None
        session.custom_persona = settings.get("custom_persona") or ""
    else:
        session.persona_key = persona_key
        session.custom_persona = ""


def _validate_model(supplier: str, model: str) -> None:
    manager = get_supplier_manager()
    conn = manager.connections.get(supplier)
    if conn is None:
        raise KeyError(f"供应商 '{supplier}' 不存在")
    if model not in (conn.model_dict or {}):
        raise KeyError(f"模型 '{model}' 不在供应商 '{supplier}' 的模型列表中")


def edit_user_message(session: ChatSession, um_index: int, text: str) -> bool:
    """编辑回退：截断到第 ``um_index`` 条真实用户消息（排除后台通知）并替换其文本"""
    user_positions = [
        i
        for i, m in enumerate(session.context.messages)
        if isinstance(m, UserMessage) and not is_background_notice_text(m.content)
    ]
    if not isinstance(um_index, int) or isinstance(um_index, bool) or not (0 <= um_index < len(user_positions)):
        return False

    keep_upto = user_positions[um_index]
    target = session.context.messages[keep_upto]
    if isinstance(target.content, str):
        target.content = text
    else:
        media = [seg for seg in target.content if not isinstance(seg, TextSegment)]
        target.content = ([TextSegment(text)] if text else []) + media
    target.refresh_cache()

    new_messages = list(session.context.messages)[: keep_upto + 1]
    session.context._messages.clear()
    session.context._messages.extend(new_messages)

    new_timeline: List[Dict[str, Any]] = []
    seen = 0
    for item in session.timeline:
        if item.get("type") == "user":
            if seen == um_index:
                new_timeline.append({**item, "text": text})
                break
            seen += 1
        new_timeline.append(item)
    session.timeline = new_timeline
    return True


async def start_turn(
    session: ChatSession,
    text: str,
    file_ids: List[str],
    settings: Dict[str, Any],
    nonce: str = "",
) -> bool:
    """启动一轮对话；该会话已有任务在跑时返回 ``False``"""
    if session.running:
        return False
    session.task = _spawn_task(
        _run_turn(session, text, file_ids, settings, nonce),
        name=f"panel.chat.turn.{session.id}",
    )
    return True


async def start_background_notification_turn(
    session: ChatSession,
    text: str,
    settings: Dict[str, Any],
    source: str = "后台任务完成通知",
) -> bool:
    """以系统后台通知方式启动新一轮回复（不伪造用户气泡，不破坏编辑序号 ``um_index``）"""
    if session.running:
        return False
    session.task = _spawn_task(
        _run_background_notification_turn(session, text, settings, source),
        name=f"panel.chat.bg_notice.{session.id}",
    )
    return True


async def start_regenerate(session: ChatSession, settings: Dict[str, Any]) -> bool:
    """编辑回退后的重发：上下文末尾已为用户消息，直接跑一轮 Agent"""
    if session.running:
        return False
    session.task = _spawn_task(
        _run_agent_turn(session, settings),
        name=f"panel.chat.regen.{session.id}",
    )
    return True


def stop_turn(session: ChatSession) -> bool:
    """请求停止当前正在运行的生成回合"""
    if not session.running or session.task is None:
        return False
    session.task.cancel()
    session.broadcast({"type": "stopping", "session": session.id})
    return True


async def _run_turn(
    session: ChatSession,
    text: str,
    file_ids: List[str],
    settings: Dict[str, Any],
    nonce: str,
) -> None:
    session.touch()

    supplier = settings.get("supplier") or ""
    model = settings.get("model") or ""
    _apply_persona_settings(session, settings)
    try:
        _validate_model(supplier, model)
        resolve_persona_text(session.persona_key, session.custom_persona)
    except Exception as exc:
        _broadcast_error(session, f"配置无效: {exc}", type(exc).__name__)
        await _finish(session, RunFinishReason.ERROR)
        return

    file_infos = [info for fid in file_ids if (info := get_attachment(fid)) is not None]
    file_briefs = [attachment_brief(i) for i in file_infos]

    content = await build_user_content(text, file_infos, model_capabilities(supplier, model))
    session.context.add_user_message(content)
    user_ts = session.append_user_timeline(text, file_briefs, nonce)
    session.broadcast(
        {
            "type": "user_message",
            "nonce": nonce,
            "text": text,
            "files": file_briefs,
            "ts": user_ts,
        }
    )

    try:
        await _run_agent(session, settings)
    finally:
        session.task = None


async def _run_background_notification_turn(
    session: ChatSession,
    text: str,
    settings: Dict[str, Any],
    source: str,
) -> None:
    session.touch()

    supplier = settings.get("supplier") or ""
    model = settings.get("model") or ""
    _apply_persona_settings(session, settings)
    try:
        _validate_model(supplier, model)
        resolve_persona_text(session.persona_key, session.custom_persona)
    except Exception as exc:
        _broadcast_error(session, f"后台通知回合配置无效: {exc}", type(exc).__name__)
        await _finish(session, RunFinishReason.ERROR)
        return

    clean_text = strip_background_notice_prefix(text)
    session.context.add_user_message(f"{BG_NOTICE_PREFIX}{clean_text}")
    notice_ts = session.append_system_notice_timeline(clean_text, source=source)
    session.broadcast(
        {
            "type": "system_notice",
            "source": source,
            "text": clean_text,
            "ts": notice_ts,
        }
    )

    try:
        await _run_agent(session, settings)
    finally:
        session.task = None


async def _run_agent_turn(session: ChatSession, settings: Dict[str, Any]) -> None:
    try:
        await _run_agent(session, settings)
    finally:
        session.task = None


def _create_sub_agent_runner(session: ChatSession, supplier: str, model: str, kwargs: Dict[str, Any]) -> Any:
    """构建 ``SubAgentRunner``（拆为独立函数以便测试桩注入）"""
    from atribot.common_utils import private_api_user_id
    from atribot.LLMchat.agent.agent_data import AgentData
    from atribot.LLMchat.agent.runners.subagent.sub_agent_runner import SubAgentRunner

    agent_data = AgentData(
        context=session.context,
        model_name=model,
        supplier=supplier,
        tools=[],
        tool_preset=WEBUI_PRESET,
        kwargs=kwargs,
        user_id=private_api_user_id(session.id),
    )
    return SubAgentRunner(
        agent_data=agent_data,
        message_data=WebuiMessageEvent(session.id),
    )


async def _run_agent(session: ChatSession, settings: Dict[str, Any]) -> None:
    session.touch()
    session.last_settings = settings
    _apply_persona_settings(session, settings)
    turn_started = time.monotonic()

    supplier = settings.get("supplier") or ""
    model = settings.get("model") or ""

    try:
        try:
            _validate_model(supplier, model)
        except Exception as exc:
            _broadcast_error(session, f"模型配置无效: {exc}", type(exc).__name__)
            await _finish(session, RunFinishReason.ERROR)
            return

        try:
            session.context.play_role = build_system_prompt(session)
        except ValueError as exc:
            _broadcast_error(session, str(exc), "ValueError")
            await _finish(session, RunFinishReason.ERROR)
            return

        kwargs = _chat_parameter_kwargs(settings.get("params"), settings.get("extra_params"))
        try:
            runner = _create_sub_agent_runner(session, supplier, model, kwargs)
        except Exception as exc:
            _broadcast_error(session, f"Agent 初始化失败: {exc}", type(exc).__name__)
            await _finish(session, RunFinishReason.ERROR)
            return

        finish_reason: RunFinishReason | str = RunFinishReason.COMPLETED
        tools_summary: List[Dict[str, Any]] = []
        total_text = ""
        total_usage: Optional[Dict[str, Any]] = None
        reasoning_by_step: Dict[int, str] = {}

        def joined_reasoning() -> str:
            return "\n\n".join(t for _, t in sorted(reasoning_by_step.items()) if t)

        try:
            async for event in runner.run(max_turns=MAX_TURNS):
                payload = event.to_dict()
                session.broadcast({"type": "event", "event": payload})
                name = payload.get("event_type")
                if name == "REASONING_DELTA":
                    step_idx = int(payload.get("step_index") or 0)
                    reasoning_by_step[step_idx] = reasoning_by_step.get(step_idx, "") + (payload.get("delta") or "")
                elif name == "RUN_SUMMARY":
                    finish_reason = payload.get("finish_reason", finish_reason)
                    total_usage = payload.get("total_usage")
                    if payload.get("total_content"):
                        total_text = payload["total_content"]
                elif name == "STEP_SUMMARY":
                    if payload.get("content"):
                        total_text += payload["content"]
                    for tc_info in payload.get("tool_calls") or []:
                        tools_summary.append(
                            {
                                "name": tc_info.get("name", ""),
                                "arguments": tc_info.get("arguments", ""),
                                "result": tc_info.get("result", ""),
                                "is_error": bool(tc_info.get("is_error")),
                            }
                        )
                elif name == "ERROR":
                    finish_reason = RunFinishReason.ERROR
        except asyncio.CancelledError:
            _broadcast_error(session, "已手动停止生成", "CancelledError")
            session.append_assistant_timeline(
                {
                    "text": total_text,
                    "reasoning": joined_reasoning(),
                    "tools": tools_summary,
                    "files": list(session.pending_files),
                    "usage": None,
                    "duration": round(time.monotonic() - turn_started, 1),
                    "finish_reason": RunFinishReason.STOPPED.value,
                    "ts": time.time(),
                }
            )
            session.pending_files.clear()
            collapse_agent_context_media(session.context.messages)
            try:
                await _finish(session, RunFinishReason.STOPPED, round(time.monotonic() - turn_started, 1))
            except asyncio.CancelledError:
                pass
            raise
        except Exception as exc:
            log.exception("WebUI 会话 #%s 运行异常", session.id)
            finish_reason = RunFinishReason.ERROR
            _broadcast_error(session, str(exc), type(exc).__name__)

        duration = round(time.monotonic() - turn_started, 1)
        reason_val = finish_reason.value if isinstance(finish_reason, RunFinishReason) else str(finish_reason)
        session.append_assistant_timeline(
            {
                "text": total_text,
                "reasoning": joined_reasoning(),
                "tools": tools_summary,
                "files": list(session.pending_files),
                "usage": total_usage,
                "duration": duration,
                "finish_reason": reason_val,
                "ts": time.time(),
            }
        )
        session.pending_files.clear()
        collapse_agent_context_media(session.context.messages)
        await _finish(session, reason_val, duration)
    except Exception as exc:
        log.exception("WebUI 会话 #%s Agent 执行异常", session.id)
        _broadcast_error(session, str(exc), type(exc).__name__)
        await _finish(session, RunFinishReason.ERROR)


async def _finish(
    session: ChatSession,
    finish_reason: RunFinishReason | str,
    duration: Optional[float] = None,
) -> None:
    reason_val = finish_reason.value if isinstance(finish_reason, RunFinishReason) else str(finish_reason)
    try:
        await db_save(session)
    finally:
        session.broadcast(
            {
                "type": "done",
                "finish_reason": reason_val,
                "duration": duration,
                "ts": time.time(),
            }
        )
