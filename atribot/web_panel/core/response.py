"""统一响应格式：成功 ``{"data", "meta"}``，失败见 errors.py"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any, Generic, List, Optional, TypeVar

from pydantic import BaseModel

request_id_var: ContextVar[str] = ContextVar("panel_request_id", default="")
"""当前请求的 request_id，由 RequestIdMiddleware 写入"""

T = TypeVar("T")

MAX_PAGE_LIMIT = 200


class Page(BaseModel, Generic[T]):
    """游标分页结果：``next_cursor`` 为 None 表示没有下一页，``total`` 为满足条件的总条数（未知时为 None）"""

    items: List[T]
    next_cursor: Optional[str] = None
    limit: int
    total: Optional[int] = None


def clamp_limit(limit: int, default: int = 50) -> int:
    if limit <= 0:
        return default
    return min(limit, MAX_PAGE_LIMIT)


def extract_query_total(raw_rows: List[Any], cursor_present: bool) -> Optional[int]:
    """从游标分页查询结果的 ``__total`` 列提取过滤后的总条数；首页无数据时返回 0。"""
    for row in raw_rows:
        try:
            value = row.get("__total")
        except AttributeError:
            value = None
        if value is not None:
            return int(value)
    if cursor_present:
        return None
    return 0 if not raw_rows else None


def build_meta(extra: Optional[dict] = None) -> dict:
    meta = {"request_id": request_id_var.get()}
    if extra:
        meta.update(extra)
    return meta


def ok(data: Any = None, meta: Optional[dict] = None) -> dict:
    """成功响应体；传入 Page 时自动把分页信息放进 ``meta.page``"""
    if isinstance(data, Page):
        page_meta = {"next_cursor": data.next_cursor, "limit": data.limit}
        if data.total is not None:
            page_meta["total"] = data.total
        return {"data": data.items, "meta": build_meta({**(meta or {}), "page": page_meta})}
    return {"data": data, "meta": build_meta(meta)}
