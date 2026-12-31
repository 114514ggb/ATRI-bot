"""M7.9a LLM 工具管理 HTTP 路由"""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter
from pydantic import BaseModel, Field

from atribot.web_panel_v2.core.response import ok

from . import service

router = APIRouter()


class ToolTestBody(BaseModel):
    name: str = Field(..., min_length=1)
    arguments: Dict[str, Any] = Field(default_factory=dict)


class ToolPresetsSaveBody(BaseModel):
    presets: Dict[str, Any]


@router.get("/")
async def get_tools() -> dict:
    return ok(service.list_tools())


@router.post("/refresh")
async def refresh_tools() -> dict:
    return ok(service.refresh_local_tools())


@router.post("/test")
async def test_tool(body: ToolTestBody) -> dict:
    return ok(await service.test_invoke_tool(body.name, body.arguments))


@router.get("/presets")
async def get_presets() -> dict:
    return ok(service.get_tool_presets())


@router.put("/presets")
async def save_presets(body: ToolPresetsSaveBody) -> dict:
    return ok(service.save_tool_presets(body.presets))
