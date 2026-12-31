"""M6.4 扩展静态资源服务：``/static/ext/{ext_id}/{version}/{path:path}``

要点：
- 严格 ``resolve()`` 路径越界防护（任何 ``..``、反斜杠绕过或符号链接越界一律拒绝）。
- URL 中的 ``{version}`` 带文件指纹（``1.0.0+<hash8>``），匹配当前 ``asset_version`` 时可设长效缓存，
  热重载后版本号变化即可绕过浏览器 ES module 缓存。
- 鉴权：
  - 外壳通过动态 ``import()`` 加载的 ``.js`` / ``.mjs`` / ``.css``（浏览器模块加载无法附带 ``Authorization`` 头）
    以及扩展显式声明在 ``public_dirs`` 下的公开资源允许免 Bearer 访问；
  - 其他静态数据文件（如 ``.json``、模板、配置快照等）默认要求有效 ``Authorization: Bearer <会话密钥>``。
"""

from __future__ import annotations

import mimetypes
from pathlib import Path
from typing import Iterable, Optional
from urllib.parse import unquote

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse

from ..core.deps import bearer_token, get_state, public
from ..core.errors import ApiError
from .registry import ExtensionRecord, ExtensionStatus

router = APIRouter()

_BROWSER_MODULE_SUFFIXES = {".js", ".mjs", ".css", ".map"}


def resolve_safe_asset(base_dir: Path, rel_path: str) -> Path:
    """将 ``rel_path`` 解析到 ``base_dir`` 内；若出现越界、非法段或非普通文件则抛 ``ApiError``"""
    decoded = unquote(rel_path or "").replace("\\", "/")
    stripped = decoded.lstrip("/")
    if not stripped or "\x00" in stripped:
        raise ApiError("ext.asset_invalid_path", "非法的静态资源路径", 400)

    parts = [p for p in stripped.split("/") if p]
    if any(p in (".", "..") for p in parts):
        raise ApiError("ext.asset_path_traversal", "禁止跨目录访问静态资源", 400)

    try:
        resolved_base = base_dir.resolve(strict=True)
    except OSError:
        raise ApiError("ext.asset_not_found", "静态资源目录不存在", 404)

    candidate = (resolved_base / Path(*parts)).resolve()
    try:
        candidate.relative_to(resolved_base)
    except ValueError:
        raise ApiError("ext.asset_path_traversal", "禁止跨目录访问静态资源", 400)

    if not candidate.is_file():
        raise ApiError("ext.asset_not_found", "静态资源不存在", 404)
    return candidate


def _is_under_public_dirs(rel_posix: str, public_dirs: Iterable[str]) -> bool:
    clean = rel_posix.strip("/")
    for prefix in public_dirs:
        p = prefix.strip("/")
        if not p:
            continue
        if clean == p or clean.startswith(f"{p}/"):
            return True
    return False


def _media_type_for(path: Path) -> Optional[str]:
    if path.suffix in (".js", ".mjs"):
        return "text/javascript; charset=utf-8"
    if path.suffix == ".css":
        return "text/css; charset=utf-8"
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed


class ExtensionAssetsMiddleware:
    """拦截 ``/static/ext/...`` 的原始未归一化路径，防止 ASGI 服务器在路由前折叠 ``../``"""

    _PREFIX = "/static/ext/"

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "http":
            raw_bytes: bytes = scope.get("raw_path") or b""
            raw_str = unquote(raw_bytes.decode("latin-1", errors="ignore")) if raw_bytes else scope.get("path", "")
            check_target = raw_str.replace("\\", "/")
            if check_target.startswith(self._PREFIX):
                segments = check_target[len(self._PREFIX) :].split("/")
                if any(seg == ".." for seg in segments):
                    from ..core.errors import error_response

                    resp = error_response(400, "ext.asset_path_traversal", "禁止跨目录访问静态资源")
                    await resp(scope, receive, send)
                    return
        await self.app(scope, receive, send)


@router.get("/static/ext/{ext_id}/{version}/{asset_path:path}", include_in_schema=False)
@public
async def serve_extension_asset(
    ext_id: str,
    version: str,
    asset_path: str,
    request: Request,
) -> FileResponse:
    state = get_state(request)
    record: Optional[ExtensionRecord] = state.extensions.get(ext_id)
    if record is None or record.status != ExtensionStatus.LOADED or record.spec is None:
        raise ApiError("ext.not_found", f"扩展 '{ext_id}' 未加载或不存在", 404)

    static_dir = record.spec.static_dir
    if static_dir is None:
        raise ApiError("ext.asset_not_found", f"扩展 '{ext_id}' 未提供静态资源", 404)

    target = resolve_safe_asset(static_dir, asset_path)
    rel_posix = target.relative_to(static_dir.resolve()).as_posix()

    is_public = _is_under_public_dirs(rel_posix, record.spec.public_dirs) or (
        target.suffix.lower() in _BROWSER_MODULE_SUFFIXES
    )
    if not is_public:
        if not state.master_token():
            raise ApiError(
                "auth.not_configured",
                "面板未配置访问口令（web_panel.access_token 或 ATRI_PANEL_TOKEN）",
                503,
            )
        if not state.sessions.validate(bearer_token(request)):
            raise ApiError("auth.required", "未登录或会话已过期", 401)

    cache_control = (
        "public, max-age=31536000, immutable"
        if record.asset_version and version == record.asset_version
        else "no-cache"
    )
    return FileResponse(
        target,
        media_type=_media_type_for(target),
        headers={"Cache-Control": cache_control},
    )
