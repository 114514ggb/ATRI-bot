"""M6.3 动态扩展 API 分发器：``/api/v1/ext/{ext_id}/{path:path}``

FastAPI 本身不支持安全移除已注册路由，因此主应用只暴露一条 ASGI 级分发入口，
将请求按 ``ext_id`` 转发给注册表中的独立子应用。
注册表替换引用即可完成热重载，卸载排空期（``draining``）自动返回 503。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional

from fastapi import APIRouter, Depends, FastAPI, Request
from starlette.types import Receive, Scope, Send

from ..core.deps import PanelState, require_session
from ..core.errors import error_response, install_error_handlers
from .context import ExtensionContext
from .registry import ExtensionRecord, ExtensionStatus

if TYPE_CHECKING:
    pass


def get_ext_context(request: Request) -> ExtensionContext:
    """供扩展路由 ``Depends(get_ext_context)`` 获取当前扩展的 ``ExtensionContext``"""
    ctx: Optional[ExtensionContext] = getattr(request.app.state, "ext_context", None)
    if ctx is None:
        raise RuntimeError("当前请求不在面板扩展子应用内")
    return ctx


def build_extension_sub_app(
    router: APIRouter,
    *,
    panel_state: PanelState,
    ext_context: ExtensionContext,
    ext_id: str,
) -> FastAPI:
    """为单个扩展构建隔离的 FastAPI 子应用，继承统一的鉴权与异常响应格式"""
    sub = FastAPI(
        title=f"ATRI Panel Extension ({ext_id})",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        dependencies=[Depends(require_session)],
    )
    sub.state.panel = panel_state
    sub.state.ext_context = ext_context
    install_error_handlers(sub)
    sub.include_router(router)
    return sub


class ExtensionDispatcherApp:
    """挂载在 ``/api/v1/ext`` 下的纯 ASGI 动态分发应用（同时支持 HTTP 与扩展自定义 WS）"""

    def __init__(self, state: PanelState, mount_prefix: str = "/api/v1/ext") -> None:
        self._state = state
        self._prefix = mount_prefix.rstrip("/")

    def _split_target(self, scope: Scope) -> tuple[str, str]:
        raw_path: str = scope.get("path", "")
        rel = raw_path[len(self._prefix) :] if raw_path.startswith(self._prefix) else raw_path
        rel = rel.lstrip("/")
        if not rel:
            return "", "/"
        ext_id, sep, rest = rel.partition("/")
        sub_path = f"/{rest}" if sep else "/"
        return ext_id, sub_path

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        scope_type = scope["type"]
        if scope_type not in ("http", "websocket"):
            return

        ext_id, sub_path = self._split_target(scope)
        record: Optional[ExtensionRecord] = self._state.extensions.get(ext_id) if ext_id else None

        if record is None or record.status in (
            ExtensionStatus.DISABLED,
            ExtensionStatus.FAILED,
            ExtensionStatus.UNAVAILABLE,
        ):
            await self._reject(
                scope,
                receive,
                send,
                status=404,
                code="ext.not_found",
                message=f"扩展 '{ext_id}' 未加载或不存在" if ext_id else "未指定扩展 ID",
                ws_code=4404,
            )
            return

        if record.status == ExtensionStatus.DRAINING or not record.acquire_request():
            await self._reject(
                scope,
                receive,
                send,
                status=503,
                code="ext.draining",
                message=f"扩展 '{ext_id}' 正在重载或卸载，请稍后重试",
                headers={"Retry-After": "1"},
                ws_code=4503,
            )
            return

        try:
            if record.sub_app is None:
                await self._reject(
                    scope,
                    receive,
                    send,
                    status=404,
                    code="ext.no_routes",
                    message=f"扩展 '{ext_id}' 未提供接口路由",
                    ws_code=4404,
                )
                return

            child_scope = dict(scope)
            child_scope["root_path"] = f"{scope.get('root_path', '')}{self._prefix}/{ext_id}"
            child_scope["path"] = sub_path
            if "raw_path" in child_scope:
                child_scope["raw_path"] = sub_path.encode("utf-8")
            await record.sub_app(child_scope, receive, send)
        finally:
            record.release_request()

    async def _reject(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        *,
        status: int,
        code: str,
        message: str,
        headers: Optional[dict[str, str]] = None,
        ws_code: int = 4404,
    ) -> None:
        if scope["type"] == "http":
            resp = error_response(status, code, message, headers=headers)
            await resp(scope, receive, send)
            return
        # WebSocket：先 accept 再以自定义错误码关闭
        msg = await receive()
        if msg.get("type") == "websocket.connect":
            await send({"type": "websocket.accept"})
            await send({"type": "websocket.close", "code": ws_code, "reason": code})
