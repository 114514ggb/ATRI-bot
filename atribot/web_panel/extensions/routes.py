"""M6.10–M6.11 面板扩展清单与管理接口

路由（挂载在 ``/api/v1`` 下，继承全局会话鉴权）：
- ``GET  /extensions``                  — 列出全部扩展（含未启用/失败）、汇总导航、协议版本
- ``GET  /extensions/{ext_id}``         — 获取单个扩展详情
- ``POST /extensions/{ext_id}/enable``  — 启用并加载扩展（持久化 ``enabled = true``）
- ``POST /extensions/{ext_id}/disable`` — 排空卸载并禁用扩展（持久化 ``enabled = false``）
- ``POST /extensions/{ext_id}/reload``  — 热重载已启用扩展
- ``GET  /extensions/{ext_id}/settings``— 获取扩展设置 JSON Schema 与当前值
- ``PUT  /extensions/{ext_id}/settings``— 校验、应用并持久化扩展设置
"""

from __future__ import annotations

from typing import Any, Dict, List

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, ValidationError

from ..core.deps import PanelState, get_state
from ..core.errors import ApiError
from ..core.response import ok
from .registry import ExtensionRecord, ExtensionStatus
from .spec import PANEL_API_VERSION

router = APIRouter(prefix="/extensions", tags=["extensions"])

# 扩展管理页自身禁止被一键禁用导致无法在网页上恢复（仍允许 reload）
_PROTECTED_DISABLE_IDS = frozenset({"extensions"})


class SettingsUpdateBody(BaseModel):
    values: Dict[str, Any] = Field(default_factory=dict)


def _sync_unregistered_sources(state: PanelState) -> None:
    """将新放入磁盘但尚未进入注册表的扩展同步为 ``DISABLED`` 条目，便于管理页无需重启即可看见"""
    for disc in state.loader.discover():
        if disc.ext_id in state.extensions:
            continue
        rec = ExtensionRecord(
            ext_id=disc.ext_id,
            origin=disc.origin,
            status=ExtensionStatus.DISABLED,
            module_name=disc.module_name,
            source_dir=disc.source_dir,
        )
        state.extensions.put(rec)


@router.get("")
async def list_extensions(request: Request) -> dict:
    state = get_state(request)
    _sync_unregistered_sources(state)
    items: List[Dict[str, Any]] = [
        state.loader.summarize(rec) for rec in state.extensions.list_all()
    ]
    return ok(
        {
            "api_version": PANEL_API_VERSION,
            "extensions": items,
            "nav": state.extensions.collect_nav(),
        }
    )


@router.get("/{ext_id}")
async def get_extension(ext_id: str, request: Request) -> dict:
    state = get_state(request)
    _sync_unregistered_sources(state)
    rec = state.extensions.get(ext_id)
    if rec is None:
        raise ApiError("ext.not_found", f"扩展 '{ext_id}' 不存在", 404)
    return ok(state.loader.summarize(rec))


@router.post("/{ext_id}/enable")
async def enable_extension(ext_id: str, request: Request) -> dict:
    state = get_state(request)
    _sync_unregistered_sources(state)
    try:
        rec = await state.loader.enable(ext_id)
    except KeyError:
        raise ApiError("ext.not_found", f"扩展 '{ext_id}' 不存在", 404)
    return ok(state.loader.summarize(rec))


@router.post("/{ext_id}/disable")
async def disable_extension(ext_id: str, request: Request) -> dict:
    if ext_id in _PROTECTED_DISABLE_IDS:
        raise ApiError("ext.protected", f"核心管理扩展 '{ext_id}' 不允许禁用", 400)
    state = get_state(request)
    _sync_unregistered_sources(state)
    try:
        rec = await state.loader.disable(ext_id)
    except KeyError:
        raise ApiError("ext.not_found", f"扩展 '{ext_id}' 不存在", 404)
    return ok(state.loader.summarize(rec))


@router.post("/{ext_id}/reload")
async def reload_extension(ext_id: str, request: Request) -> dict:
    state = get_state(request)
    _sync_unregistered_sources(state)
    existing = state.extensions.get(ext_id)
    if existing is not None and not state.loader.is_enabled(ext_id, existing.origin):
        raise ApiError("ext.disabled", f"扩展 '{ext_id}' 当前已禁用，请先启用后再重载", 409)
    try:
        rec = await state.loader.reload(ext_id)
    except KeyError:
        raise ApiError("ext.not_found", f"扩展 '{ext_id}' 不存在或未找到源码目录", 404)
    return ok(state.loader.summarize(rec))


@router.get("/{ext_id}/settings")
async def get_extension_settings(ext_id: str, request: Request) -> dict:
    state = get_state(request)
    _sync_unregistered_sources(state)
    try:
        payload = state.loader.get_settings_payload(ext_id)
    except KeyError:
        raise ApiError("ext.not_found", f"扩展 '{ext_id}' 不存在", 404)
    return ok(payload)


@router.put("/{ext_id}/settings")
async def update_extension_settings(
    ext_id: str,
    body: SettingsUpdateBody,
    request: Request,
) -> dict:
    state = get_state(request)
    _sync_unregistered_sources(state)
    try:
        updated = state.loader.update_settings(ext_id, body.values)
    except KeyError:
        raise ApiError("ext.not_found", f"扩展 '{ext_id}' 不存在", 404)
    except ValidationError as exc:
        raise ApiError("ext.invalid_settings", "扩展设置校验未通过", 422, details=exc.errors())
    except ValueError as exc:
        raise ApiError("ext.invalid_settings", str(exc), 422)
    return ok({"id": ext_id, "values": updated})
