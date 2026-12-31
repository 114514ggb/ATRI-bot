"""面板 v2 应用工厂"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .core import auth_routes
from .core.deps import PanelState, public, require_session
from .core.errors import install_error_handlers
from .core.middleware import PanelHttpMiddleware
from .core.response import ok

PACKAGE_DIR = Path(__file__).resolve().parent
STATIC_DIR = PACKAGE_DIR / "static"
INDEX_HTML = PACKAGE_DIR / "templates" / "index.html"

API_PREFIX = "/api/v1"


def create_app(state: Optional[PanelState] = None) -> FastAPI:
    app = FastAPI(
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
