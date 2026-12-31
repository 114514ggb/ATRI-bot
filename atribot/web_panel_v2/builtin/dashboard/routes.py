"""M7.1 仪表盘 HTTP 路由"""

from __future__ import annotations

from fastapi import APIRouter, Query

from atribot.web_panel_v2.core.response import ok

from . import service

router = APIRouter()


@router.get("/status")
async def get_status() -> dict:
    return ok(service.get_runtime_status())


@router.get("/stats")
async def get_stats() -> dict:
    return ok(await service.get_overview_stats())


@router.get("/stats/tokens")
async def get_token_stats(days: int = Query(default=7, ge=1, le=30)) -> dict:
    items = await service.get_token_series(days=days)
    return ok({"days": days, "items": items})


@router.get("/platforms")
async def get_platforms() -> dict:
    return ok({"items": service.list_platforms()})
