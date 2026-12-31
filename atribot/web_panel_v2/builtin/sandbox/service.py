"""M7.10 多环境沙盒管理业务层：状态快照、启停控制、激活后端切换、后端配置保存与后台 shell 任务查询"""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Dict, List, Optional

from atribot.core.service_container import container
from atribot.web_panel_v2.core import config_io
from atribot.web_panel_v2.core.errors import ApiError


def _mgr() -> Any:
    from atribot.LLMchat.sandbox.manager import SandboxManager

    try:
        return container.get_by_type(SandboxManager)
    except Exception as exc:
        raise ApiError("sandbox.unavailable", "沙盒管理器未注册（独立开发模式或未启动）", 503) from exc


def _mask_env_snapshot(env_item: Dict[str, Any]) -> Dict[str, Any]:
    out = deepcopy(env_item)
    cfg_block = out.get("config")
    if isinstance(cfg_block, dict) and cfg_block.get("api_key"):
        cfg_block["api_key"] = config_io.KEEP_SENTINEL
    return out


def _reload_sandbox_tools() -> List[str]:
    try:
        from atribot.LLMchat.MCP.tool_calls import ToolCalls

        return container.get_by_type(ToolCalls).reload_local_tools() or []
    except Exception:
        return []


async def list_envs() -> Dict[str, Any]:
    try:
        mgr = _mgr()
    except ApiError:
        return {"available": False, "active": "", "environments": []}
    snap = await mgr.all_status_snapshot()
    envs = [_mask_env_snapshot(item) for item in snap.get("environments", [])]
    return {
        "available": True,
        "active": snap.get("active", mgr.active_env_id),
        "environments": envs,
    }


async def get_env_detail(env_id: str) -> Dict[str, Any]:
    mgr = _mgr()
    try:
        snap = await mgr.env_status_snapshot(env_id)
    except KeyError as exc:
        raise ApiError("sandbox.not_found", f"沙盒环境 '{env_id}' 不存在", 404) from exc
    return _mask_env_snapshot(snap)


async def start_env(env_id: str) -> Dict[str, Any]:
    mgr = _mgr()
    slot = mgr.get_slot(env_id)
    if slot is None:
        raise ApiError("sandbox.not_found", f"沙盒环境 '{env_id}' 不存在", 404)
    if slot.instance is not None and slot.instance.is_running:
        return {"status": "already_running", "env_id": env_id}
    try:
        inst = await mgr.start_env(env_id)
    except Exception as exc:
        raise ApiError("sandbox.start_failed", f"环境 '{env_id}' 启动失败：{exc}", 500) from exc
    changed = _reload_sandbox_tools()
    return {"status": "started", "env_id": env_id, "backend": inst.backend, "changed_tools": changed}


async def stop_env(env_id: str) -> Dict[str, Any]:
    mgr = _mgr()
    if not mgr.has_env(env_id):
        raise ApiError("sandbox.not_found", f"沙盒环境 '{env_id}' 不存在", 404)
    try:
        stopped = await mgr.stop_env(env_id)
    except Exception as exc:
        raise ApiError("sandbox.stop_failed", f"环境 '{env_id}' 停止失败：{exc}", 500) from exc
    changed = _reload_sandbox_tools()
    return {"status": "stopped" if stopped else "already_stopped", "env_id": env_id, "changed_tools": changed}


async def restart_env(env_id: str) -> Dict[str, Any]:
    mgr = _mgr()
    if not mgr.has_env(env_id):
        raise ApiError("sandbox.not_found", f"沙盒环境 '{env_id}' 不存在", 404)
    try:
        inst = await mgr.restart_env(env_id)
    except Exception as exc:
        raise ApiError("sandbox.restart_failed", f"环境 '{env_id}' 重启失败：{exc}", 500) from exc
    changed = _reload_sandbox_tools()
    return {"status": "restarted", "env_id": env_id, "backend": inst.backend, "changed_tools": changed}


async def switch_active_env(target: str) -> Dict[str, Any]:
    clean = (target or "").strip()
    if not clean:
        raise ApiError("sandbox.bad_type", "请提供要切换的沙盒环境标识", 400)
    mgr = _mgr()
    try:
        await mgr.switch_type(clean, persist=True)
    except KeyError as exc:
        raise ApiError("sandbox.not_found", str(exc), 404) from exc
    except ValueError as exc:
        raise ApiError("sandbox.bad_type", str(exc), 400) from exc
    changed = _reload_sandbox_tools()
    return {"status": "ok", "active": mgr.active_type, "changed_tools": changed}


async def update_backend_config(backend_type: str, config_patch: Dict[str, Any]) -> Dict[str, Any]:
    mgr = _mgr()
    cfg_data = dict(config_patch or {})
    if cfg_data.get("api_key") == config_io.KEEP_SENTINEL:
        old_slot = mgr.get_slot(backend_type)
        cfg_data["api_key"] = old_slot.profile.api_key if old_slot else ""
    try:
        desc = await mgr.update_backend_config(backend_type, cfg_data, persist=True)
    except ValueError as exc:
        raise ApiError("sandbox.bad_config", str(exc), 400) from exc
    changed = _reload_sandbox_tools()
    return {
        "status": "ok",
        "type": desc.backend,
        "descriptor": desc.to_facts_dict(),
        "changed_tools": changed,
    }


async def refresh_sandbox_and_tools() -> Dict[str, Any]:
    mgr = _mgr()
    cfg = config_io.get_config()
    try:
        changed_envs = await mgr.reload_from_dict(cfg.sand_box)
    except Exception as exc:
        raise ApiError("sandbox.refresh_failed", f"多环境配置刷新失败：{exc}", 500) from exc
    changed_tools = _reload_sandbox_tools()
    active_st = await mgr.env_status_snapshot(mgr.active_env_id)
    return {
        "status": "refreshed",
        "active": mgr.active_env_id,
        "backend": active_st["backend"],
        "running": active_st["running"],
        "changed_envs": changed_envs,
        "changed_tools": changed_tools,
    }


def list_shell_jobs(*, include_finished: bool = True, env_id: Optional[str] = None) -> Dict[str, Any]:
    try:
        from atribot.LLMchat.tools.sandbox_tools.shell_jobs import get_shell_job_manager

        jm = get_shell_job_manager()
    except Exception:
        return {"running": 0, "total": 0, "jobs": []}
    clean_env = env_id.strip() if (env_id and env_id.strip()) else None
    jobs = jm.list_jobs(include_finished=include_finished, env_id=clean_env)
    return {
        "running": jm.running_count(env_id=clean_env),
        "total": len(jobs),
        "jobs": [j.to_summary_dict(tail_chars=800) for j in jobs],
    }


def kill_shell_job(shell_id: str) -> Dict[str, Any]:
    from atribot.LLMchat.tools.sandbox_tools.shell_jobs import get_shell_job_manager

    jm = get_shell_job_manager()
    job = jm.get_job(shell_id)
    if job is None:
        raise ApiError("sandbox.job_not_found", f"未找到后台命令任务：{shell_id}", 404)
    jm.kill_job(shell_id)
    return {"status": "killed", "shell_id": shell_id, "env_id": job.env_id}
