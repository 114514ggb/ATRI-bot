"""M7.2 人设管理 HTTP 路由"""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel, Field

from atribot.web_panel_v2.core.response import ok

from . import service

router = APIRouter()


class PersonaCreateBody(BaseModel):
    key: str = Field(..., min_length=1, max_length=80)
    content: str = Field(default="")


class PersonaContentBody(BaseModel):
    content: str


class PersonaDefaultBody(BaseModel):
    key: str = Field(..., min_length=1, max_length=80)


@router.get("/")
async def list_personas() -> dict:
    return ok(service.list_personas())


@router.post("/")
async def create_persona(body: PersonaCreateBody) -> dict:
    return ok(service.create_persona(body.key, body.content))


@router.post("/default")
async def set_default(body: PersonaDefaultBody) -> dict:
    return ok(service.set_default_persona(body.key))


@router.get("/{key}")
async def get_persona(key: str) -> dict:
    return ok(service.get_persona(key))


@router.put("/{key}")
async def save_persona(key: str, body: PersonaContentBody) -> dict:
    return ok(service.save_persona(key, body.content))


@router.delete("/{key}")
async def delete_persona(key: str) -> dict:
    return ok(service.delete_persona(key))
