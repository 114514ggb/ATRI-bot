"""M7.14 系统控制 HTTP 路由"""

from __future__ import annotations

from fastapi import APIRouter

from atribot.web_panel_v2.core.response import ok

from . import service

router = APIRouter()


@router.get("/info")
async def system_info() -> dict:
    return ok(service.get_system_info())


@router.post("/stop")
async def system_stop() -> dict:
    return ok(service.schedule_graceful_stop())
