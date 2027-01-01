"""面板 HTTP 中间件：request_id 与安全头（纯 ASGI 实现，流式响应也适用）"""

from __future__ import annotations

import re
import uuid

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .response import request_id_var

REQUEST_ID_HEADER = "X-Request-ID"
_VALID_REQUEST_ID = re.compile(r"^[A-Za-z0-9._\-]{1,128}$")

# KaTeX 从 jsDelivr CDN 按需加载；版本需与 chat/static/index.js 中的 KATEX_VERSION 保持一致。
_KATEX_CDN = "https://cdn.jsdelivr.net/npm/katex@0.19.8/dist"

CSP = (
    "default-src 'none'; "
    f"script-src 'self' {_KATEX_CDN}/katex.min.mjs; "
    f"style-src 'self' 'unsafe-inline' {_KATEX_CDN}/katex.min.css; "
    "img-src 'self' data: blob: https://q1.qlogo.cn; "
    "media-src 'self' blob:; "
    "connect-src 'self'; "
    f"font-src 'self' {_KATEX_CDN}/fonts/; "
    "frame-ancestors 'none'; "
    "base-uri 'none'; "
    "form-action 'none'; "
    "object-src 'none'"
)

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": CSP,
}


def _incoming_request_id(scope: Scope) -> str:
    for name, value in scope.get("headers", []):
        if name == b"x-request-id":
            candidate = value.decode("latin-1")
            # 只接受安全字符，防止日志注入
            if _VALID_REQUEST_ID.match(candidate):
                return candidate
            break
    return uuid.uuid4().hex


class PanelHttpMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        request_id = _incoming_request_id(scope)
        request_id_var.set(request_id)
        if scope["type"] == "websocket":
            await self.app(scope, receive, send)
            return

        is_api = scope.get("path", "").startswith("/api/")

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers[REQUEST_ID_HEADER] = request_id
                for name, value in SECURITY_HEADERS.items():
                    headers.setdefault(name, value)
                if is_api:
                    headers.setdefault("Cache-Control", "no-store")
            await send(message)

        await self.app(scope, receive, send_wrapper)
