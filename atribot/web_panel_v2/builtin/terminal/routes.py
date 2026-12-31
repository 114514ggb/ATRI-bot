"""M7.11 终端 HTTP 与 WebSocket 路由（复用 core/ws.py 子协议鉴权 + 审计日志）"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any, Dict, Optional

from fastapi import APIRouter, WebSocket

from atribot.core.service_container import container
from atribot.web_panel_v2.core.deps import PanelState, public
from atribot.web_panel_v2.core.response import ok
from atribot.web_panel_v2.core.ws import CLOSE_UNAUTHORIZED, authenticate, session_alive

from . import service

router = APIRouter()


async def _safe_send(websocket: WebSocket, payload: Dict[str, Any]) -> None:
    with contextlib.suppress(Exception):
        await websocket.send_json(payload)


@router.get("/targets")
async def get_targets() -> dict:
    return ok(service.list_terminal_targets())


@router.websocket("/ws")
@public
async def ws_host_terminal(websocket: WebSocket) -> None:
    state: PanelState = websocket.app.state.panel
    token = await authenticate(websocket, state)
    if token is None:
        return

    session = service.HostTerminalSession()
    await _safe_send(websocket, await service.build_host_hello(session.cwd))
    run_task: Optional[asyncio.Task[Any]] = None

    try:
        while True:
            msg = await websocket.receive_json()
            if not isinstance(msg, dict):
                continue
            mtype = msg.get("type")
            if mtype == "exec":
                cmd = str(msg.get("cmd") or "").strip()
                if not cmd or len(cmd) > 8192:
                    continue
                if not session_alive(state, token):
                    await websocket.close(code=CLOSE_UNAUTHORIZED, reason="session expired")
                    return
                client_ip = websocket.client.host if websocket.client else "?"
                service.log.info(
                    "终端执行命令（host, %s）：%s",
                    client_ip,
                    cmd if len(cmd) <= 500 else cmd[:500] + "…",
                )
                if session.busy:
                    await _safe_send(websocket, {"type": "output", "data": "[atri] 已有命令在执行，请等待完成或先终止\n"})
                    continue
                run_task = asyncio.create_task(session.run(lambda p: _safe_send(websocket, p), cmd))
            elif mtype == "kill":
                session.kill()
            elif mtype == "ping":
                if not session_alive(state, token):
                    await websocket.close(code=CLOSE_UNAUTHORIZED, reason="session expired")
                    return
                await _safe_send(websocket, {"type": "pong"})
            elif mtype == "complete":
                if not session.busy:
                    items = service.complete_host_path(msg, session.cwd)
                    await _safe_send(websocket, {"type": "complete", "id": msg.get("id"), "items": items})
    except Exception:
        pass
    finally:
        session.kill()
        if run_task is not None and not run_task.done():
            run_task.cancel()


@router.websocket("/ws/sandbox")
@public
async def ws_sandbox_terminal(websocket: WebSocket, env_id: str = "") -> None:
    state: PanelState = websocket.app.state.panel
    token = await authenticate(websocket, state)
    if token is None:
        return

    try:
        from atribot.LLMchat.sandbox.manager import SandboxManager
        from atribot.LLMchat.tools.sandbox_tools.runtime import get_sandbox

        mgr = container.get_by_type(SandboxManager)
    except Exception:
        await websocket.close(code=4450, reason="sandbox_unavailable")
        return

    target_env = env_id.strip() or mgr.active_env_id
    sb = get_sandbox(target_env)
    if sb is None:
        await websocket.close(code=4450, reason="sandbox_not_found")
        return
    if not sb.panel_capabilities().get("terminal"):
        await websocket.close(code=4451, reason="terminal_unsupported")
        return

    unpin = mgr.pin_env(target_env)
    session = service.SandboxTerminalSession(sb, target_env, unpin=unpin)
    await _safe_send(websocket, session.hello_payload())
    run_task: Optional[asyncio.Task[Any]] = None

    try:
        while True:
            msg = await websocket.receive_json()
            if not isinstance(msg, dict):
                continue
            mtype = msg.get("type")
            if mtype == "exec":
                cmd = str(msg.get("cmd") or "").strip()
                if not cmd or len(cmd) > 8192:
                    continue
                if not session_alive(state, token):
                    await websocket.close(code=CLOSE_UNAUTHORIZED, reason="session expired")
                    return
                client_ip = websocket.client.host if websocket.client else "?"
                service.log.info(
                    "终端执行命令（sandbox:%s, %s）：%s",
                    target_env,
                    client_ip,
                    cmd if len(cmd) <= 500 else cmd[:500] + "…",
                )
                if session.busy:
                    await _safe_send(websocket, {"type": "output", "data": "[atri] 已有命令在执行，请等待完成或先终止\n"})
                    continue
                if not sb.is_running:
                    await _safe_send(
                        websocket,
                        {"type": "output", "data": f"[atri] 沙盒环境 '{target_env}' 未运行，请先前往「沙盒环境」页启动\n"},
                    )
                    continue
                run_task = asyncio.create_task(session.run(lambda p: _safe_send(websocket, p), cmd))
            elif mtype == "kill":
                session.kill()
            elif mtype == "ping":
                if not session_alive(state, token):
                    await websocket.close(code=CLOSE_UNAUTHORIZED, reason="session expired")
                    return
                await _safe_send(websocket, {"type": "pong"})
            elif mtype == "complete":
                await _safe_send(websocket, {"type": "complete", "id": msg.get("id"), "items": []})
    except Exception:
        pass
    finally:
        session.close()
        if run_task is not None and not run_task.done():
            run_task.cancel()
