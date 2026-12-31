"""M7.10 沙盒环境管理 HTTP 路由"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field

from atribot.web_panel_v2.core.response import ok

from . import service

router = APIRouter()


class SwitchActiveBody(BaseModel):
    type: Optional[str] = None
    env_id: Optional[str] = None


class UpdateBackendBody(BaseModel):
    config: Dict[str, Any] = Field(default_factory=dict)


@router.get("/envs")
async def get_envs() -> dict:
    return ok(await service.list_envs())


@router.get("/envs/{env_id}")
async def get_env_detail(env_id: str) -> dict:
    return ok(await service.get_env_detail(env_id))


@router.post("/envs/{env_id}/start")
async def start_env(env_id: str) -> dict:
    return ok(await service.start_env(env_id))


@router.post("/envs/{env_id}/stop")
async def stop_env(env_id: str) -> dict:
    return ok(await service.stop_env(env_id))


@router.post("/envs/{env_id}/restart")
async def restart_env(env_id: str) -> dict:
    return ok(await service.restart_env(env_id))


@router.post("/active")
async def switch_active(body: SwitchActiveBody) -> dict:
    return ok(await service.switch_active_env(body.type or body.env_id or ""))


@router.put("/backends/{backend_type}")
async def update_backend(backend_type: str, body: UpdateBackendBody) -> dict:
    return ok(await service.update_backend_config(backend_type, body.config))


@router.post("/refresh-tools")
async def refresh_tools() -> dict:
    return ok(await service.refresh_sandbox_and_tools())


@router.get("/jobs")
async def get_jobs(include_finished: bool = True, env_id: Optional[str] = None) -> dict:
    return ok(service.list_shell_jobs(include_finished=include_finished, env_id=env_id))


@router.post("/jobs/{shell_id}/kill")
async def kill_job(shell_id: str) -> dict:
    return ok(service.kill_shell_job(shell_id))
