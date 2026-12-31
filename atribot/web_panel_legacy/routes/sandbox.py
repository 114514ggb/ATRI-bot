"""容器与多环境管理：命名环境池状态展示 / 全局激活环境切换 / 独立启停控制 / 按环境交互终端

全面由 SandboxManager 与 ExecutionEnvironment.panel_* 协议驱动，
同时 100% 保留旧单环境 `/api/sandbox/status|start|stop|restart|refresh-tools` 路由兼容。
"""

import asyncio
import time
from typing import Any, Callable, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, WebSocket
from pydantic import BaseModel, Field

from atribot.core.service_container import container
from atribot.LLMchat.sandbox.manager import SandboxManager
from atribot.LLMchat.sandbox.sandbox_base import SandBoxBase

from ..deps import _auth, _cfg, _ensure_ws_session, _ws_auth

router = APIRouter()


class SwitchTypeBody(BaseModel):
    type: Optional[str] = None
    env_id: Optional[str] = None


class UpdateBackendBody(BaseModel):
    config: Dict[str, Any] = Field(default_factory=dict)


def _mgr() -> SandboxManager:
    return container.get_by_type(SandboxManager)


def _mask_env_snapshot(env_item: dict) -> dict:
    cfg_block = env_item.get("config")
    if isinstance(cfg_block, dict) and cfg_block.get("api_key"):
        cfg_block["api_key"] = "__KEEP__"
    return env_item


def _reload_sandbox_tools() -> Optional[list]:
    """触发本地与沙盒工具缓存同步（失败不影响沙盒管理接口返回）。"""
    try:
        from atribot.LLMchat.MCP.tool_calls import ToolCalls

        return container.get_by_type(ToolCalls).reload_local_tools()
    except Exception:
        return None


async def _send(websocket: WebSocket, payload: dict) -> None:
    try:
        await websocket.send_json(payload)
    except Exception:
        pass


@router.get("/api/sandbox/envs")
async def api_sandbox_envs(_: None = Depends(_auth)) -> dict:
    """列出全部可用沙盒后端（``local`` / ``docker`` / ``e2b``）、运行状态及各自脱敏后的配置。"""
    snap = await _mgr().all_status_snapshot()
    for env_item in snap["environments"]:
        _mask_env_snapshot(env_item)
    return snap


@router.get("/api/sandbox/envs/{env_id}")
async def api_sandbox_env_detail(env_id: str, _: None = Depends(_auth)) -> dict:
    """查询指定沙盒后端的详细运行快照与配置子块。"""
    try:
        return _mask_env_snapshot(await _mgr().env_status_snapshot(env_id))
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/api/sandbox/envs/{env_id}/start")
async def api_sandbox_env_start(env_id: str, _: None = Depends(_auth)) -> dict:
    """显式启动指定沙盒后端。"""
    mgr = _mgr()
    slot = mgr.get_slot(env_id)
    if slot is None:
        raise HTTPException(status_code=404, detail=f"环境 '{env_id}' 不存在")
    if slot.instance is not None and slot.instance.is_running:
        return {"status": "already_running", "env_id": env_id}
    try:
        inst = await mgr.start_env(env_id)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"环境 '{env_id}' 启动失败：{e}")
    return {"status": "started", "env_id": env_id, "backend": inst.backend}


@router.post("/api/sandbox/envs/{env_id}/stop")
async def api_sandbox_env_stop(env_id: str, _: None = Depends(_auth)) -> dict:
    """停止指定沙盒后端并终止归属于该环境的运行中后台命令。"""
    mgr = _mgr()
    if not mgr.has_env(env_id):
        raise HTTPException(status_code=404, detail=f"环境 '{env_id}' 不存在")
    try:
        stopped = await mgr.stop_env(env_id)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"环境 '{env_id}' 停止失败：{e}")
    return {"status": "stopped" if stopped else "already_stopped", "env_id": env_id}


@router.post("/api/sandbox/envs/{env_id}/restart")
async def api_sandbox_env_restart(env_id: str, _: None = Depends(_auth)) -> dict:
    """重启指定沙盒后端。"""
    mgr = _mgr()
    if not mgr.has_env(env_id):
        raise HTTPException(status_code=404, detail=f"环境 '{env_id}' 不存在")
    try:
        inst = await mgr.restart_env(env_id)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"环境 '{env_id}' 重启失败：{e}")
    return {"status": "restarted", "env_id": env_id, "backend": inst.backend}


@router.post("/api/sandbox/active")
async def api_sandbox_switch_active(body: SwitchTypeBody, _: None = Depends(_auth)) -> dict:
    """切换全局激活的沙盒后端类型并写回 ``config.json``。"""
    mgr = _mgr()
    target = (body.type or body.env_id or "").strip()
    if not target:
        raise HTTPException(status_code=400, detail="请提供要切换的后端类型 type")
    try:
        await mgr.switch_type(target, persist=True)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"status": "ok", "type": mgr.active_type, "active": mgr.active_type}


@router.put("/api/sandbox/backends/{backend_type}")
async def api_sandbox_update_backend(
    backend_type: str,
    body: UpdateBackendBody,
    _: None = Depends(_auth),
) -> dict:
    """在线更新并持久化指定沙盒后端的配置子块（自动还原 ``__KEEP__`` 密钥占位符）。"""
    mgr = _mgr()
    cfg_data = dict(body.config)
    if cfg_data.get("api_key") == "__KEEP__":
        old_slot = mgr.get_slot(backend_type)
        cfg_data["api_key"] = old_slot.profile.api_key if old_slot else ""
    try:
        desc = await mgr.update_backend_config(backend_type, cfg_data, persist=True)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"status": "ok", "type": desc.backend, "descriptor": desc.to_facts_dict()}


# ---------- 旧版单环境路由（自动代理到当前全局 active 环境，保障向下兼容） ----------

@router.get("/api/sandbox/status")
async def api_sandbox_status(_: None = Depends(_auth)) -> dict:
    mgr = _mgr()
    st = await mgr.env_status_snapshot(mgr.active_env_id)
    return {
        "configured": st["enabled"],
        "env_id": st["env_id"],
        "type": st["backend"],
        "backend": st["backend"],
        "display": st["display"],
        "running": st["running"],
        "capabilities": st["capabilities"],
        "rows": st["rows"],
    }


@router.post("/api/sandbox/start")
async def api_sandbox_start(_: None = Depends(_auth)) -> dict:
    return await api_sandbox_env_start(_mgr().active_env_id, None)


@router.post("/api/sandbox/stop")
async def api_sandbox_stop(_: None = Depends(_auth)) -> dict:
    return await api_sandbox_env_stop(_mgr().active_env_id, None)


@router.post("/api/sandbox/restart")
async def api_sandbox_restart(_: None = Depends(_auth)) -> dict:
    return await api_sandbox_env_restart(_mgr().active_env_id, None)


@router.post("/api/sandbox/refresh-tools")
async def api_sandbox_refresh_tools(_: None = Depends(_auth)) -> dict:
    """重读 sand_box 配置并刷新多环境槽位与工具缓存（无需重启进程）"""
    mgr = _mgr()
    try:
        changed_envs = await mgr.reload_from_dict(_cfg().sand_box)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"多环境配置刷新失败：{e}")
    changed_tools = _reload_sandbox_tools()
    active_st = await mgr.env_status_snapshot(mgr.active_env_id)
    return {
        "status": "refreshed",
        "active": mgr.active_env_id,
        "backend": active_st["backend"],
        "running": active_st["running"],
        "changed_envs": changed_envs,
        "changed_tools": changed_tools or [],
    }


class _TerminalSession:
    """单个 WebSocket 连接的沙盒终端会话"""

    def __init__(self, sandbox: SandBoxBase, unpin: Optional[Callable[[], None]] = None):
        self.sandbox = sandbox
        self.cwd = sandbox.panel_terminal_info().get("cwd", "/")
        self.busy = False
        self.handle = None
        self.unpin = unpin


@router.websocket("/api/ws/sandbox-terminal")
async def ws_sandbox_terminal(
    websocket: WebSocket,
    token: str = "",
    ticket: str = "",
    env_id: str = "",
) -> None:
    """提供按 ``env_id`` 选择后端的交互式沙盒终端 WebSocket 端点。

    连接存续期间通过 ``mgr.pin_env`` 锁定目标环境，防止空闲 TTL 巡检将其自动休眠。
    """
    session_ref = await _ws_auth(websocket, token, ticket)
    if session_ref is None:
        return

    from atribot.LLMchat.tools.sandbox_tools.runtime import get_sandbox

    mgr = _mgr()
    target_env = env_id.strip() or mgr.active_env_id
    sb = get_sandbox(target_env)
    if sb is None:
        await websocket.close(code=4450)
        return
    if not sb.panel_capabilities().get("terminal"):
        await websocket.close(code=4451)
        return

    unpin = mgr.pin_env(target_env)
    session = _TerminalSession(sb, unpin=unpin)
    hello = {"type": "hello", "commands": [], **sb.panel_terminal_info()}
    await _send(websocket, hello)

    try:
        while True:
            msg = await websocket.receive_json()
            mtype = msg.get("type")
            if mtype == "exec":
                cmd = str(msg.get("cmd") or "").strip()
                if not cmd or len(cmd) > 8192:
                    continue
                if not await _ensure_ws_session(websocket, session_ref):
                    return
                if session.busy:
                    await _send(websocket, {"type": "output", "data": "[atri] 已有命令在执行，请等待完成或先终止\n"})
                    continue
                if not sb.is_running:
                    await _send(websocket, {"type": "output", "data": f"[atri] 环境 '{target_env}' 未运行，请先启动\n"})
                    continue
                asyncio.create_task(_run_exec(websocket, session, cmd))
            elif mtype == "kill":
                if session.handle is not None:
                    session.handle.kill()
            elif mtype == "ping":
                await _send(websocket, {"type": "pong"})
            elif mtype == "complete":
                await _send(websocket, {"type": "complete", "id": msg.get("id"), "items": []})
    except Exception:
        pass
    finally:
        if session.handle is not None:
            session.handle.kill()
        if session.unpin is not None:
            session.unpin()


async def _run_exec(websocket: WebSocket, session: _TerminalSession, cmd: str) -> None:
    session.busy = True
    started = time.monotonic()
    code = -1
    try:
        async def send(text: str) -> None:
            await _send(websocket, {"type": "output", "data": text})

        try:
            handle = await session.sandbox.panel_exec_stream(cmd, send, cwd=session.cwd)
        except NotImplementedError:
            await send("[atri] 当前后端不支持终端执行\n")
            return
        except RuntimeError as e:
            await send(f"[atri] 沙盒不可用：{e}\n")
            return

        session.handle = handle
        code = await handle.wait()
        if handle.new_cwd:
            session.cwd = handle.new_cwd
    except Exception as e:
        await _send(websocket, {"type": "output", "data": f"\n[atri] 执行出错：{e}\n"})
        code = -1
    finally:
        session.handle = None
        session.busy = False
        await _send(
            websocket,
            {
                "type": "exit",
                "code": code,
                "ms": round((time.monotonic() - started) * 1000),
                "cwd": session.cwd,
            },
        )


@router.get("/api/sandbox/jobs")
async def api_sandbox_jobs(
    include_finished: bool = True,
    env_id: Optional[str] = None,
    _: None = Depends(_auth),
) -> dict:
    """列出当前及近期通过通用终端底座运行的后台命令任务（可按 env_id 过滤）"""
    from atribot.LLMchat.tools.sandbox_tools.shell_jobs import get_shell_job_manager

    mgr = get_shell_job_manager()
    clean_env = env_id.strip() if (env_id and env_id.strip()) else None
    jobs = mgr.list_jobs(include_finished=include_finished, env_id=clean_env)
    return {
        "running": mgr.running_count(env_id=clean_env),
        "total": len(jobs),
        "jobs": [j.to_summary_dict(tail_chars=600) for j in jobs],
    }


@router.get("/api/sandbox/jobs/{shell_id}")
async def api_sandbox_job_detail(
    shell_id: str,
    tail_chars: int = 4000,
    _: None = Depends(_auth),
) -> dict:
    from atribot.LLMchat.tools.sandbox_tools.shell_jobs import get_shell_job_manager

    job = get_shell_job_manager().get_job(shell_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"未找到后台任务：{shell_id}")
    limit = max(200, min(int(tail_chars), 20000))
    return job.to_summary_dict(tail_chars=limit)


@router.post("/api/sandbox/jobs/{shell_id}/kill")
async def api_sandbox_job_kill(
    shell_id: str,
    _: None = Depends(_auth),
) -> dict:
    from atribot.LLMchat.tools.sandbox_tools.shell_jobs import get_shell_job_manager

    mgr = get_shell_job_manager()
    job = mgr.get_job(shell_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"未找到后台任务：{shell_id}")
    mgr.kill_job(shell_id)
    return {"status": "killed", "shell_id": shell_id, "env_id": job.env_id}
