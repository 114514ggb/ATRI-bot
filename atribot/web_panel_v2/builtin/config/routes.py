"""M7.6a 主配置管理 HTTP 路由"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter
from pydantic import BaseModel

from atribot.web_panel_v2.core.response import ok

from . import service

router = APIRouter()


class MainConfigSaveBody(BaseModel):
    data: Optional[Dict[str, Any]] = None
    content: Optional[str] = None


@router.get("/")
async def get_config() -> dict:
    return ok(service.get_main_config())


@router.get("/schema")
async def get_config_schema() -> dict:
    return ok(service.build_config_schema_bundle())


@router.put("/")
async def save_config(body: MainConfigSaveBody) -> dict:
    return ok(service.save_main_config(data=body.data, content=body.content))


@router.post("/rollback")
async def rollback_config() -> dict:
    return ok(service.rollback_main_config())
