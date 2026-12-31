"""面板 v2 应用工厂"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, Optional

from fastapi import Depends, FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .core import auth_routes, jobs, ws
from .core.deps import PanelState, public, require_session
from .core.errors import install_error_handlers
from .core.logs import install_log_stream, uninstall_log_stream
from .core.middleware import PanelHttpMiddleware
from .core.response import ok

PACKAGE_DIR = Path(__file__).resolve().parent
STATIC_DIR = PACKAGE_DIR / "static"
INDEX_HTML = PACKAGE_DIR / "templates" / "index.html"

API_PREFIX = "/api/v1"


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    state: PanelState = app.state.panel
    handler = install_log_stream(state.hub)
    try:
        yield
    finally:
        uninstall_log_stream(handler)
        await state.jobs.shutdown()


def create_app(state: Optional[PanelState] = None) -> FastAPI:
    app = FastAPI(
        lifespan=_lifespan,
        title="ATRI Admin Panel",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        dependencies=[Depends(require_session)],
    )
    app.state.panel = state or PanelState()

    install_error_handlers(app)
    app.add_middleware(PanelHttpMiddleware)

    app.include_router(auth_routes.router, prefix=API_PREFIX)
    app.include_router(jobs.router, prefix=API_PREFIX)
    app.include_router(ws.router, prefix=API_PREFIX)

    @app.get(f"{API_PREFIX}/ping")
    @public
    async def ping() -> dict:
        return ok("pong")

    # 登录前就要用到的外壳与 SDK，属于公开资源
    for name in ("shell", "sdk"):
        app.mount(f"/static/{name}", StaticFiles(directory=STATIC_DIR / name), name=f"static_{name}")

    @app.get("/", include_in_schema=False)
    @public
    async def index() -> FileResponse:
        return FileResponse(INDEX_HTML, headers={"Cache-Control": "no-store"})

    return app
