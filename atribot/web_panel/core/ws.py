"""WebSocket 通道：单一入口 ``/api/v1/stream``

鉴权：浏览器 WS 不能设请求头，客户端以子协议 ``["atri.v1", "bearer.<会话密钥>"]`` 发起连接，
服务端回应 ``atri.v1``；密钥不出现在 URL 里，不会进访问日志。
鉴权失败、会话到期或被吊销都以 4401 关闭。

客户端 → 服务端：``{"op": "subscribe" | "unsubscribe", "topic": "..."}``、``{"op": "pong"}``
服务端 → 客户端：``ready`` / ``subscribed`` / ``unsubscribed`` / ``snapshot`` / ``event`` / ``ping`` / ``error``
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from typing import Awaitable, Optional

import anyio
from fastapi import APIRouter, WebSocket
from starlette.websockets import WebSocketDisconnect, WebSocketState

from .deps import PanelState, public
from .stream import MAX_SUBSCRIPTIONS, Subscriber, valid_topic

log = logging.getLogger("atri-bot.WebPanel")

SUBPROTOCOL = "atri.v1"
TOKEN_PREFIX = "bearer."
CLOSE_UNAUTHORIZED = 4401
MAX_MESSAGE_BYTES = 4096

router = APIRouter()


def offered_protocols(websocket: WebSocket) -> list[str]:
    header = websocket.headers.get("sec-websocket-protocol", "")
    return [p.strip() for p in header.split(",") if p.strip()]


def session_token(protocols: list[str]) -> str:
    for proto in protocols:
        if proto.startswith(TOKEN_PREFIX):
            return proto[len(TOKEN_PREFIX):]
    return ""


def session_alive(state: PanelState, token: str) -> bool:
    # master_token() 会在主口令轮换时清空会话
    return bool(state.master_token()) and state.sessions.validate(token)


async def authenticate(websocket: WebSocket, state: PanelState) -> Optional[str]:
    """校验通过返回会话密钥；失败时已以 4401 关闭

    先 accept 再关闭：拒绝握手时浏览器只能拿到 1006，看不到 4401。
    """
    protocols = offered_protocols(websocket)
    subprotocol = SUBPROTOCOL if SUBPROTOCOL in protocols else None
    await websocket.accept(subprotocol=subprotocol)
    token = session_token(protocols)
    if subprotocol is None or not session_alive(state, token):
        await websocket.close(code=CLOSE_UNAUTHORIZED, reason="unauthorized")
        return None
    return token


async def _send(websocket: WebSocket, message: dict) -> None:
    await websocket.send_text(json.dumps(message, ensure_ascii=False, default=str))


async def _send_error(websocket: WebSocket, code: str, message: str) -> None:
    await _send(websocket, {"type": "error", "code": code, "message": message})


async def _handle(websocket: WebSocket, state: PanelState, sub: Subscriber, raw: str) -> None:
    if len(raw.encode("utf-8")) > MAX_MESSAGE_BYTES:
        await _send_error(websocket, "stream.too_large", "消息过大")
        return
    try:
        msg = json.loads(raw)
    except ValueError:
        await _send_error(websocket, "stream.bad_json", "消息不是合法 JSON")
        return
    if not isinstance(msg, dict):
        await _send_error(websocket, "stream.bad_message", "消息必须是对象")
        return

    op = msg.get("op")
    if op == "pong":
        return
    if op not in ("subscribe", "unsubscribe"):
        await _send_error(websocket, "stream.unknown_op", f"未知操作：{op}")
        return

    topic = msg.get("topic")
    if not valid_topic(topic):
        await _send_error(websocket, "stream.bad_topic", "主题名不合法")
        return

    if op == "unsubscribe":
        sub.topics.discard(topic)
        await _send(websocket, {"type": "unsubscribed", "topic": topic})
        return

    if topic not in sub.topics and len(sub.topics) >= MAX_SUBSCRIPTIONS:
        await _send_error(websocket, "stream.too_many", f"订阅数超过上限 {MAX_SUBSCRIPTIONS}")
        return
    sub.topics.add(topic)
    await _send(websocket, {"type": "subscribed", "topic": topic})
    snapshot = state.hub.snapshot(topic)
    if snapshot is not None:
        await _send(websocket, {"type": "snapshot", "topic": topic, "data": snapshot})


async def _reader(websocket: WebSocket, state: PanelState, sub: Subscriber) -> None:
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            return
        raw = message.get("text")
        if raw is None:
            await _send_error(websocket, "stream.binary", "只接受文本消息")
            continue
        await _handle(websocket, state, sub, raw)


async def _writer(websocket: WebSocket, sub: Subscriber) -> None:
    while True:
        await _send(websocket, await sub.queue.get())


async def _watchdog(websocket: WebSocket, state: PanelState, token: str) -> None:
    """定时复验会话并发心跳；会话失效时以 4401 断开"""
    while True:
        await asyncio.sleep(state.ws_revalidate_interval)
        if not session_alive(state, token):
            await websocket.close(code=CLOSE_UNAUTHORIZED, reason="session expired")
            return
        await _send(websocket, {"type": "ping"})


@router.websocket("/stream")
@public
async def stream(websocket: WebSocket) -> None:
    state: PanelState = websocket.app.state.panel
    token = await authenticate(websocket, state)
    if token is None:
        return

    sub = Subscriber()
    state.hub.attach(sub)
    try:
        await _send(websocket, {"type": "ready", "expires_in": int(state.sessions.remaining(token) or 0)})
        async with anyio.create_task_group() as tg:

            async def run(coro: Awaitable[None]) -> None:
                # 任一子任务结束（断开、会话过期、发送失败）都结束整条连接
                try:
                    await coro
                except (WebSocketDisconnect, RuntimeError):
                    pass
                finally:
                    tg.cancel_scope.cancel()

            tg.start_soon(run, _reader(websocket, state, sub))
            tg.start_soon(run, _writer(websocket, sub))
            tg.start_soon(run, _watchdog(websocket, state, token))
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        state.hub.detach(sub)
        if websocket.application_state != WebSocketState.DISCONNECTED and websocket.client_state != WebSocketState.DISCONNECTED:
            with contextlib.suppress(Exception):
                await websocket.close()
