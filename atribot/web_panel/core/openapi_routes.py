"""M8.2 受鉴权的动态 OpenAPI Schema 与纯同源接口文档查看器

设计要点：
- ``GET /api/v1/openapi.json``：**默认受 ``require_session`` 保护**（携带 ``Authorization: Bearer <token>`` 才可拉取），
  实时合并主应用路由与所有处于 ``LOADED`` 状态的面板扩展子应用（``/api/v1/ext/<ext_id>/...``），热插拔后自动反映最新路由。
- ``GET /api/v1/docs``：提供纯同源、完全符合严格 CSP（``script-src 'self'``，无内联脚本、无外链 CDN）的交互式 API 文档页面；
  已登录面板时直接复用 ``sessionStorage`` 中的会话密钥，外部访问时支持粘贴密钥查看与一键调试请求。
"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, List

from fastapi import APIRouter, FastAPI, Request
from fastapi.openapi.utils import get_openapi
from fastapi.responses import FileResponse

from .deps import PanelState, get_state, public

router = APIRouter()

DOCS_HTML = Path(__file__).resolve().parent.parent / "templates" / "docs.html"


def _rewrite_component_refs(obj: Any, schema_prefix: str) -> Any:
    """将子应用 schema 中的 ``#/components/schemas/Foo`` 重写为带扩展前缀的唯一名称，防止多扩展同名 Model 冲突"""
    if isinstance(obj, dict):
        out: Dict[str, Any] = {}
        for k, v in obj.items():
            if k == "$ref" and isinstance(v, str) and v.startswith("#/components/schemas/"):
                model_name = v.split("/")[-1]
                out[k] = f"#/components/schemas/{schema_prefix}__{model_name}"
            else:
                out[k] = _rewrite_component_refs(v, schema_prefix)
        return out
    if isinstance(obj, list):
        return [_rewrite_component_refs(item, schema_prefix) for item in obj]
    return obj


def build_combined_openapi(app: FastAPI, state: PanelState) -> Dict[str, Any]:
    """实时生成合并了主应用与全部已加载扩展子应用的 OpenAPI 3.1 规范字典"""
    base_schema = deepcopy(
        get_openapi(
            title="ATRI Admin Panel API",
            version="1.0.0",
            description=(
                "ATRI Web 管理面板开放 HTTP API（v1）。除 `/api/v1/auth/login` 与 `/api/v1/ping` 外，"
                "所有接口均需通过 `POST /api/v1/auth/login` 换取短期会话密钥，并在请求头携带 "
                "`Authorization: Bearer <token>`。实时事件流统一通过 WebSocket `/api/v1/stream`（子协议 `atri.v1` + `bearer.<token>`）订阅。"
            ),
            routes=app.routes,
        )
    )

    components = base_schema.setdefault("components", {})
    schemas = components.setdefault("schemas", {})
    security_schemes = components.setdefault("securitySchemes", {})
    security_schemes["BearerAuth"] = {
        "type": "http",
        "scheme": "bearer",
        "description": "由 POST /api/v1/auth/login 签发的短期内存会话密钥",
    }
    base_schema["security"] = [{"BearerAuth": []}]

    paths: Dict[str, Any] = base_schema.setdefault("paths", {})
    tags: List[Dict[str, Any]] = base_schema.setdefault("tags", [])
    seen_tags = {t.get("name") for t in tags if isinstance(t, dict)}

    from ..extensions.registry import ExtensionStatus

    for rec in sorted(state.extensions.list_all(), key=lambda r: r.ext_id):
        if rec.status != ExtensionStatus.LOADED or rec.sub_app is None or rec.spec is None:
            continue
        ext_id = rec.ext_id
        tag_name = f"ext:{ext_id}"
        if tag_name not in seen_tags:
            tags.append(
                {
                    "name": tag_name,
                    "description": f"{rec.spec.title}（v{rec.spec.version}）— {rec.spec.description}".strip(" —"),
                }
            )
            seen_tags.add(tag_name)

        sub_schema = get_openapi(
            title=rec.spec.title,
            version=rec.spec.version,
            routes=rec.sub_app.routes,
        )
        prefix_key = ext_id.replace("-", "_")
        sub_schemas = (sub_schema.get("components") or {}).get("schemas") or {}
        for s_name, s_def in sub_schemas.items():
            schemas[f"{prefix_key}__{s_name}"] = _rewrite_component_refs(s_def, prefix_key)

        for sub_path, path_item in (sub_schema.get("paths") or {}).items():
            clean_sub = "/" if sub_path in ("", "/") else f"/{sub_path.lstrip('/')}"
            full_path = f"/api/v1/ext/{ext_id}" if clean_sub == "/" else f"/api/v1/ext/{ext_id}{clean_sub}"
            rewritten_item = _rewrite_component_refs(path_item, prefix_key)
            for method_key, op in list(rewritten_item.items()):
                if isinstance(op, dict) and method_key.lower() in {
                    "get",
                    "post",
                    "put",
                    "patch",
                    "delete",
                    "options",
                    "head",
                }:
                    op["tags"] = [tag_name]
                    op["operationId"] = f"ext_{prefix_key}_{op.get('operationId', method_key)}"
            paths[full_path] = rewritten_item

    return base_schema


@router.get("/openapi.json", include_in_schema=False)
async def openapi_json(request: Request) -> Dict[str, Any]:
    """返回完整 OpenAPI 3.1 JSON（需有效 Bearer 会话密钥）"""
    return build_combined_openapi(request.app, get_state(request))


@router.get("/docs", include_in_schema=False)
@public
async def openapi_docs_page(request: Request) -> FileResponse:
    """同源 API 文档交互页：页面外壳允许浏览器直接打开，实际 schema 数据由前端携带 Bearer 拉取 ``/api/v1/openapi.json``

    若调用方在请求头带了 ``Accept: application/json`` 或未通过浏览器会话登录，页面内的 JS 会要求先输入/登录获取会话密钥；
    schema 本身始终严格受 ``/api/v1/openapi.json`` 的 ``require_session`` 鉴权保护。
    """
    return FileResponse(DOCS_HTML, headers={"Cache-Control": "no-store"})
