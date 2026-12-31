"""M7.8 MCP 服务管理 HTTP 路由"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter
from pydantic import BaseModel

from atribot.web_panel_v2.core.response import ok

from . import service

router = APIRouter()


class McpSaveBody(BaseModel):
    data: Optional[Dict[str, Any]] = None
    content: Optional[str] = None


@router.get("/")
async def get_mcp() -> dict:
    return ok(service.get_mcp_config())


@router.get("/runtime")
async def get_mcp_runtime() -> dict:
    return ok(service.get_runtime_snapshot())


@router.put("/")
async def save_mcp(body: McpSaveBody) -> dict:
    return ok(service.save_mcp_config(data=body.data, content=body.content))


@router.post("/rollback")
async def rollback_mcp() -> dict:
    return ok(service.rollback_mcp_config())


@router.post("/servers/{name}/{action}")
async def control_server(name: str, action: str) -> dict:
    return ok(service.control_mcp_server(name, action))
