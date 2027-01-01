"""ATRI Web 管理面板应用工厂"""

from __future__ import annotations

from contextlib import asynccontextmanager
import os
from pathlib import Path
from typing import AsyncIterator, List, Optional

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.responses import Response

from atribot.core.service_container import container

from .core import auth_routes, jobs, openapi_routes, ws
from .core.deps import PanelState, public, require_session
from .core.errors import install_error_handlers
from .core.logs import install_log_stream, uninstall_log_stream
from .core.middleware import PanelHttpMiddleware
from .core.response import ok
from .extensions import assets as ext_assets
from .extensions import routes as ext_routes
from .extensions.dispatcher import ExtensionDispatcherApp
from .extensions.plugin_bridge import attach_panel_state, detach_panel_state

PACKAGE_DIR = Path(__file__).resolve().parent
STATIC_DIR = PACKAGE_DIR / "static"
INDEX_HTML = PACKAGE_DIR / "templates" / "index.html"

API_PREFIX = "/api/v1"

class _RevalidatingStaticFiles(StaticFiles):
    """静态资源要求浏览器每次校验（ETag/Last-Modified），避免更新后仍用旧缓存。"""

    async def get_response(self, path: str, scope) -> Response:
        response = await super().get_response(path, scope)
        response.headers.setdefault("Cache-Control", "no-cache")
        return response


_LOGO_CANDIDATES = ("ATRI-bot.png", "ATRI-bot.jpg", "ATRI-bot.jpeg", "ATRI-bot.webp", "ATRI-bot.gif")
_LOGO_MEDIA = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


def _find_panel_logo() -> Optional[Path]:
    """查找品牌图（ATRI-bot.*），固定候选文件名，无路径穿越风险。"""
    dirs: List[Path] = []

    def _add(p: Optional[Path]) -> None:
        if p is None:
            return
        try:
            resolved = p.resolve()
        except OSError:
            return
        if resolved not in dirs:
            dirs.append(resolved)

    try:
        cfg = container.get("config") if container.exists("config") else None
    except Exception:
        cfg = None

    if cfg is not None:
        try:
            _add(Path(cfg.config_file_path).parent)
        except Exception:
            pass
        try:
            project_root = Path(cfg.file_path.project_root)
            _add(project_root / "assets")
            _add(project_root)
        except Exception:
            pass

    source = os.environ.get("ATRI_SOURCE_CONFIG_PATH")
    if source:
        try:
            _add(Path(source).parent)
        except (TypeError, ValueError):
            pass

    # 独立开发模式或未注册 config 时回退到仓库根目录
    repo_root = PACKAGE_DIR.parent.parent
    _add(repo_root / "assets")
    _add(repo_root)

    for directory in dirs:
        for name in _LOGO_CANDIDATES:
            candidate = directory / name
            if candidate.is_file():
                return candidate
    return None


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    state: PanelState = app.state.panel
    attach_panel_state(state)
    handler = install_log_stream(state.hub)
    if state.auto_load_builtin:
        await state.loader.load_all()
    try:
        yield
    finally:
        detach_panel_state(state)
        await state.loader.unload_all()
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
    app.add_middleware(ext_assets.ExtensionAssetsMiddleware)
    app.add_middleware(PanelHttpMiddleware)

    app.include_router(auth_routes.router, prefix=API_PREFIX)
    app.include_router(jobs.router, prefix=API_PREFIX)
    app.include_router(ws.router, prefix=API_PREFIX)
    app.include_router(ext_routes.router, prefix=API_PREFIX)
    app.include_router(openapi_routes.router, prefix=API_PREFIX)
    app.include_router(ext_assets.router)
    app.mount(f"{API_PREFIX}/ext", ExtensionDispatcherApp(app.state.panel, f"{API_PREFIX}/ext"), name="ext_dispatcher")

    @app.get(f"{API_PREFIX}/ping")
    @public
    async def ping() -> dict:
        return ok("pong")

    @app.get(f"{API_PREFIX}/panel/logo", include_in_schema=False)
    @public
    async def panel_logo() -> FileResponse:
        path = _find_panel_logo()
        if path is None:
            raise HTTPException(status_code=404, detail="未找到品牌图片（在配置目录或 assets 下放置 ATRI-bot.png）")
        return FileResponse(path, media_type=_LOGO_MEDIA[path.suffix.lower()])

    # 登录前就要用到的外壳与 SDK，属于公开资源
    for name in ("shell", "sdk"):
        app.mount(
            f"/static/{name}",
            _RevalidatingStaticFiles(directory=STATIC_DIR / name),
            name=f"static_{name}",
        )

    @app.get("/", include_in_schema=False)
    @public
    async def index() -> FileResponse:
        return FileResponse(INDEX_HTML, headers={"Cache-Control": "no-store"})

    @app.get("/admin", include_in_schema=False)
    @app.get("/admin/", include_in_schema=False)
    @public
    async def legacy_admin_redirect():
        from fastapi.responses import RedirectResponse

        return RedirectResponse(url="/", status_code=302)

    return app
