"""M7.4 数据浏览 HTTP 路由（群、用户、消息、命令）"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from atribot.web_panel_v2.core.response import ok

from . import service

router = APIRouter()


class PermissionActionBody(BaseModel):
    action: str = Field(..., pattern=r"^(promote|demote|blacklist|unblacklist)$")


@router.get("/groups")
async def get_groups(
    cursor: Optional[str] = None,
    limit: int = Query(default=30, ge=1, le=200),
    search: Optional[str] = None,
) -> dict:
    return ok(await service.list_groups_page(cursor=cursor, limit=limit, search=search))


@router.get("/users")
async def get_users(
    cursor: Optional[str] = None,
    limit: int = Query(default=30, ge=1, le=200),
    search: Optional[str] = None,
) -> dict:
    return ok(await service.list_users_page(cursor=cursor, limit=limit, search=search))


@router.put("/users/{user_id}/permission")
async def put_user_permission(user_id: int, body: PermissionActionBody) -> dict:
    return ok(await service.update_user_permission(user_id, body.action))


@router.get("/messages")
async def get_messages(
    cursor: Optional[str] = None,
    limit: int = Query(default=50, ge=1, le=200),
    group_id: Optional[int] = None,
    user_id: Optional[int] = None,
    search: Optional[str] = None,
) -> dict:
    return ok(
        await service.list_messages_page(
            cursor=cursor,
            limit=limit,
            group_id=group_id,
            user_id=user_id,
            search=search,
        )
    )


@router.get("/commands")
async def get_commands(
    cursor: Optional[str] = None,
    limit: int = Query(default=50, ge=1, le=200),
    authority_level: Optional[int] = Query(default=None, ge=0, le=3),
    search: Optional[str] = None,
) -> dict:
    return ok(
        service.list_commands_page(
            cursor=cursor,
            limit=limit,
            authority_level=authority_level,
            search=search,
        )
    )
