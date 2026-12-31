"""M7.13a–c WebUI 在线聊天 HTTP 路由（会话 CRUD、消息发送/中断/回退重发、附件上传与下载、工具预设）"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from atribot.web_panel_v2.core.errors import ApiError
from atribot.web_panel_v2.core.response import ok
from atribot.web_panel_v2.services import chat_service as service

router = APIRouter()


class ChatCreateSessionBody(BaseModel):
    persona_key: Optional[str] = None
    custom_persona: str = ""


class ChatTurnSettingsBody(BaseModel):
    supplier: str = ""
    model: str = ""
    persona_key: Optional[str] = None
    custom_persona: str = ""
    params: Optional[Dict[str, Any]] = None
    extra_params: Optional[Dict[str, Any]] = None


class ChatSendBody(BaseModel):
    text: str = ""
    files: List[str] = Field(default_factory=list)
    settings: ChatTurnSettingsBody = Field(default_factory=ChatTurnSettingsBody)
    nonce: str = ""


class ChatEditBody(BaseModel):
    um_index: int = Field(..., ge=0)
    text: str = ""
    resend: bool = False
    settings: ChatTurnSettingsBody = Field(default_factory=ChatTurnSettingsBody)


class ChatToolsPresetBody(BaseModel):
    tools: List[str] = Field(default_factory=list)
    deferred: Optional[List[str]] = None


# --- 启动信息与预设 -----------------------------------------------------


@router.get("/info")
async def get_info() -> dict:
    return ok(service.get_chat_info())


@router.put("/tools")
async def put_webui_tools(body: ChatToolsPresetBody) -> dict:
    return ok(await service.save_webui_tools_preset(body.tools, body.deferred))


# --- M7.13a 会话 CRUD ---------------------------------------------------


@router.get("/sessions")
async def list_sessions() -> dict:
    return ok({"items": await service.registry.list_overview()})


@router.post("/sessions")
async def create_session(body: Optional[ChatCreateSessionBody] = None) -> dict:
    payload = body or ChatCreateSessionBody()
    persona_key = payload.persona_key
    if persona_key == service.PERSONA_CUSTOM:
        persona_key = None
    session = await service.registry.create(
        persona_key=persona_key,
        custom_persona=payload.custom_persona,
    )
    return ok(session.to_detail())


@router.get("/sessions/{session_id}")
async def get_session(session_id: int) -> dict:
    session = await service.registry.get_or_load(session_id)
    return ok(session.to_detail())


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: int) -> dict:
    existed = await service.registry.delete(session_id)
    return ok({"deleted": session_id, "existed": existed})


# --- M7.13b 消息发送、停止、编辑回退（事件流推到 ``chat.<id>`` 主题） ------


@router.post("/sessions/{session_id}/messages")
async def send_message(session_id: int, body: ChatSendBody) -> dict:
    if not body.text.strip() and not body.files:
        raise ApiError("chat.empty_message", "消息内容与附件不能同时为空", 400)

    session = await service.registry.get_or_load(session_id)
    started = await service.start_turn(
        session=session,
        text=body.text,
        file_ids=body.files,
        settings=body.settings.model_dump(exclude_none=True),
        nonce=body.nonce,
    )
    if not started:
        raise ApiError("chat.session_busy", "当前会话正在生成中，请先停止或等待完成", 409)
    return ok(
        {
            "accepted": True,
            "session": session.id,
            "topic": service.chat_topic(session.id),
            "nonce": body.nonce,
        }
    )


@router.post("/sessions/{session_id}/stop")
async def stop_generation(session_id: int) -> dict:
    session = await service.registry.get_or_load(session_id)
    stopped = service.stop_turn(session)
    return ok({"stopping": stopped, "session": session.id})


@router.post("/sessions/{session_id}/edit")
async def edit_message(session_id: int, body: ChatEditBody) -> dict:
    session = await service.registry.get_or_load(session_id)
    if session.running:
        raise ApiError("chat.session_busy", "当前会话正在生成中，请等待完成或停止后再编辑", 409)
    if not service.edit_user_message(session, body.um_index, body.text):
        raise ApiError("chat.invalid_message_index", f"用户消息序号无效: {body.um_index}", 400)

    await service.db_save(session)
    session.broadcast(service.history_payload(session))

    regenerating = False
    if body.resend:
        regenerating = await service.start_regenerate(
            session,
            body.settings.model_dump(exclude_none=True),
        )
    return ok(
        {
            "session": session.id,
            "regenerating": regenerating,
            "detail": session.to_detail(),
        }
    )


# --- M7.13c 附件上传（大小/类型限制、随机文件名）与受鉴权下载 ------------


@router.post("/attachments")
async def upload_attachment(file: UploadFile) -> dict:
    name = file.filename or "file"
    content_type = file.content_type or ""
    kind = service.classify_file(name, content_type)
    limit = service.size_limit_for(kind)

    chunks: List[bytes] = []
    size = 0
    while True:
        chunk = await file.read(1 << 20)
        if not chunk:
            break
        size += len(chunk)
        if size > limit:
            raise ApiError(
                "chat.attachment_too_large",
                f"{kind} 大小超过限制 {limit // (1024 * 1024)}MB: {name}",
                413,
                details={"kind": kind, "limit": limit},
            )
        chunks.append(chunk)

    info = service.save_attachment(name, content_type, b"".join(chunks))
    service.purge_old_uploads()
    return ok({"file": service.attachment_brief(info)})


@router.get("/files/{file_id}")
async def download_attachment(file_id: str, request: Request) -> FileResponse:
    """下载/读取单个聊天附件（必须走 ``Authorization: Bearer`` 鉴权，由子应用全局依赖保护）"""
    info = service.get_attachment(file_id)
    if info is None:
        raise ApiError("chat.attachment_not_found", "附件不存在或已过期", 404)
    return FileResponse(
        info["path"],
        media_type=info["mime"],
        filename=info["name"],
        headers={
            "Content-Security-Policy": "default-src 'none'",
            "X-Content-Type-Options": "nosniff",
        },
    )
