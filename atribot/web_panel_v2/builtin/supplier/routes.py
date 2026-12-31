"""M7.7 LLM 供应商管理 HTTP 路由"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter
from pydantic import BaseModel

from atribot.web_panel_v2.core.response import ok

from . import service

router = APIRouter()


class SupplierSaveBody(BaseModel):
    data: Optional[Dict[str, Any]] = None
    content: Optional[str] = None


@router.get("/")
async def get_supplier() -> dict:
    return ok(service.get_supplier_config())


@router.put("/")
async def save_supplier(body: SupplierSaveBody) -> dict:
    return ok(service.save_supplier_config(data=body.data, content=body.content))


@router.post("/rollback")
async def rollback_supplier() -> dict:
    return ok(service.rollback_supplier_config())
