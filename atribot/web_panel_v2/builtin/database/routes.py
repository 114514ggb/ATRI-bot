"""M7.12 数据库控制台 HTTP 路由"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from atribot.web_panel_v2.core.response import ok
from atribot.web_panel_v2.extensions import ExtensionContext, get_ext_context

from . import service

router = APIRouter()


class DbQueryBody(BaseModel):
    sql: str = Field(..., min_length=1)


@router.get("/status")
async def db_status(ctx: ExtensionContext = Depends(get_ext_context)) -> dict:
    ext_ro = bool(ctx.settings.get("force_readonly", False))
    return ok(await service.get_status(ext_readonly=ext_ro))


@router.get("/tables")
async def db_tables() -> dict:
    return ok(await service.list_tables())


@router.get("/tables/{name}")
async def db_table_detail(name: str) -> dict:
    return ok(await service.get_table_detail(name))


@router.post("/query")
async def db_query(
    body: DbQueryBody,
    request: Request,
    ctx: ExtensionContext = Depends(get_ext_context),
) -> dict:
    client_ip = request.client.host if request.client else "?"
    ext_ro = bool(ctx.settings.get("force_readonly", False))
    timeout = float(ctx.settings.get("query_timeout_seconds", service.DB_QUERY_TIMEOUT))
    return ok(
        await service.execute_query(
            body.sql,
            client_ip=client_ip,
            ext_readonly=ext_ro,
            timeout_seconds=timeout,
        )
    )
