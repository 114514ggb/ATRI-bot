"""M7.5 日志内置扩展 HTTP 路由"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, Query, Request

from atribot.web_panel_v2.core.response import ok
from atribot.web_panel_v2.extensions import ExtensionContext, get_ext_context

from . import service

router = APIRouter()


def _resolve_custom_dir(ctx: ExtensionContext) -> Optional[Path]:
    custom = ctx.data.get("log_dir")
    return Path(custom) if custom is not None else None


@router.get("/files")
async def get_files(ctx: ExtensionContext = Depends(get_ext_context)) -> dict:
    return ok({"items": service.list_log_files(log_dir=_resolve_custom_dir(ctx))})


@router.get("/history")
async def get_history(
    request: Request,
    file: Optional[str] = None,
    level: Optional[str] = None,
    search: Optional[str] = None,
    cursor: Optional[str] = None,
    limit: int = Query(default=300, ge=1, le=service.MAX_HISTORY_LIMIT),
    ctx: ExtensionContext = Depends(get_ext_context),
) -> dict:
    hub = request.app.state.panel.hub
    page, source = service.query_history_logs(
        file_name=file,
        level=level,
        search=search,
        cursor=cursor,
        limit=limit,
        hub=hub,
        log_dir=_resolve_custom_dir(ctx),
    )
    return ok(page, meta={"source": source})
