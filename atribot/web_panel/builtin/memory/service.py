"""M7.3 长期记忆业务层（游标分页查询、单条更新、单条与批量删除、后台整理与过期清理 Job）"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from atribot.core.service_container import container
from atribot.web_panel.core.errors import ApiError
from atribot.web_panel.core.response import Page, clamp_limit

if TYPE_CHECKING:
    from atribot.web_panel.core.jobs import JobContext

MEMORY_CATEGORIES: tuple[str, ...] = (
    "preference",
    "fact",
    "experience",
    "emotion",
    "group_topic",
    "knowledge",
    "domain",
    "guideline",
)


def _require_db() -> Any:
    from atribot.core.db.async_postgresql import AsyncPostgreSQL

    try:
        return container.get_by_type(AsyncPostgreSQL)
    except Exception:
        try:
            return container.get("database")
        except Exception as exc:
            raise ApiError("memory.db_unavailable", "数据库服务未初始化，暂无法访问记忆库", 503) from exc


def _get_memory_system() -> Optional[Any]:
    from atribot.LLMchat.memory.memory_system import MemorySystem

    try:
        return container.get_by_type(MemorySystem)
    except Exception:
        return None


def _parse_cursor(cursor: Optional[str]) -> Optional[int]:
    if not cursor:
        return None
    try:
        val = int(cursor)
    except (TypeError, ValueError) as exc:
        raise ApiError("memory.invalid_cursor", f"非法游标: {cursor!r}", 400) from exc
    if val <= 0:
        raise ApiError("memory.invalid_cursor", f"非法游标: {cursor!r}", 400)
    return val


async def query_memories_page(
    *,
    cursor: Optional[str] = None,
    limit: int = 30,
    category: Optional[str] = None,
    user_id: Optional[int] = None,
    group_id: Optional[int] = None,
    search: Optional[str] = None,
) -> Page[Dict[str, Any]]:
    """按 ``memory_id DESC`` 游标分页查询记忆列表（每次多取 1 条判定是否有下一页）"""
    db = _require_db()
    page_limit = clamp_limit(limit, default=30)
    cursor_id = _parse_cursor(cursor)

    if category and category not in MEMORY_CATEGORIES:
        raise ApiError(
            "memory.invalid_category",
            f"未知记忆分类 '{category}'，可选值: {', '.join(MEMORY_CATEGORIES)}",
            400,
        )

    conds: List[str] = []
    filter_conds: List[str] = []
    vals: List[Any] = []

    if cursor_id is not None:
        vals.append(cursor_id)
        conds.append(f"memory_id < ${len(vals)}")
    if category:
        vals.append(category)
        filter_conds.append(f"category = ${len(vals)}::memory_category")
    if user_id is not None:
        vals.append(int(user_id))
        filter_conds.append(f"user_id = ${len(vals)}")
    if group_id is not None:
        vals.append(int(group_id))
        filter_conds.append(f"group_id = ${len(vals)}")
    if search and search.strip():
        vals.append(f"%{search.strip()}%")
        filter_conds.append(f"event ILIKE ${len(vals)}")

    conds.extend(filter_conds)
    filter_where = f"WHERE {' AND '.join(filter_conds)}" if filter_conds else ""
    where_sql = f"WHERE {' AND '.join(conds)}" if conds else ""
    fetch_count = page_limit + 1
    vals.append(fetch_count)

    rows = await db.execute_SQL(
        f"""
        SELECT memory_id, user_id, group_id, event_time, event,
               category, importance, credibility, access_count,
               (SELECT COUNT(*) FROM atri_memory {filter_where}) AS __total
        FROM atri_memory
        {where_sql}
        ORDER BY memory_id DESC
        LIMIT ${len(vals)}
        """,
        tuple(vals),
    )

    raw_rows = list(rows or [])
    has_more = len(raw_rows) > page_limit
    sliced = raw_rows[:page_limit]
    total: Optional[int] = None
    for r in raw_rows:
        try:
            raw_total = r.get("__total")
        except AttributeError:
            raw_total = None
        if raw_total is not None:
            total = int(raw_total)
            break
    if total is None and cursor_id is None and not raw_rows:
        total = 0

    items: List[Dict[str, Any]] = []
    for r in sliced:
        d = dict(r)
        d.pop("__total", None)
        ts = d.get("event_time")
        if isinstance(ts, (int, float)) and ts > 0:
            try:
                d["event_time_str"] = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
            except (OSError, ValueError):
                d["event_time_str"] = ""
        else:
            d["event_time_str"] = ""
        d["category"] = str(d["category"]) if d.get("category") else "fact"
        items.append(d)

    next_cursor = str(items[-1]["memory_id"]) if has_more and items else None
    return Page(items=items, next_cursor=next_cursor, limit=page_limit, total=total)


async def update_memory_item(
    memory_id: int,
    *,
    event: Optional[str] = None,
    category: Optional[str] = None,
    importance: Optional[int] = None,
    credibility: Optional[int] = None,
) -> Dict[str, Any]:
    if category is not None and category not in MEMORY_CATEGORIES:
        raise ApiError(
            "memory.invalid_category",
            f"未知记忆分类 '{category}'，可选值: {', '.join(MEMORY_CATEGORIES)}",
            400,
        )

    mem_sys = _get_memory_system()
    try:
        if mem_sys is not None:
            updated = await mem_sys.update_memory(
                memory_id,
                event=event,
                category=category,  # type: ignore[arg-type]
                importance=importance,
                credibility=credibility,
            )
        else:
            _require_db()
            from atribot.LLMchat.RAG.vector_store import MemoryVectorStore

            updated = await MemoryVectorStore().update_memory(
                memory_id,
                event=event,
                category=category,  # type: ignore[arg-type]
                importance=importance,
                credibility=credibility,
            )
    except ApiError:
        raise
    except Exception as exc:
        raise ApiError("memory.unavailable", f"更新记忆失败: {exc}", 503) from exc

    if not updated:
        raise ApiError("memory.not_found", f"记忆 {memory_id} 不存在", 404)
    return {"memory_id": memory_id, "updated": True}


async def delete_memory_item(memory_id: int) -> Dict[str, Any]:
    mem_sys = _get_memory_system()
    try:
        if mem_sys is not None:
            deleted = await mem_sys.delete_memory(memory_id)
        else:
            _require_db()
            from atribot.LLMchat.RAG.vector_store import MemoryVectorStore

            deleted = await MemoryVectorStore().delete_memory(memory_id)
    except ApiError:
        raise
    except Exception as exc:
        raise ApiError("memory.unavailable", f"删除记忆失败: {exc}", 503) from exc

    if not deleted:
        raise ApiError("memory.not_found", f"记忆 {memory_id} 不存在", 404)
    return {"memory_id": memory_id, "deleted": True}


async def batch_delete_items(ids: List[int]) -> Dict[str, Any]:
    clean_ids = [int(i) for i in ids if int(i) > 0]
    if not clean_ids:
        return {"deleted": 0}
    _require_db()
    try:
        mem_sys = _get_memory_system()
        store = mem_sys.vector_store if mem_sys is not None else None
        if store is None:
            from atribot.LLMchat.RAG.vector_store import MemoryVectorStore

            store = MemoryVectorStore()
        count = await store.batch_delete_memories(clean_ids)
    except Exception as exc:
        raise ApiError("memory.unavailable", f"批量删除记忆失败: {exc}", 503) from exc
    return {"deleted": int(count)}


def require_memory_system_for_job() -> Any:
    mem_sys = _get_memory_system()
    if mem_sys is None:
        raise ApiError("memory.unavailable", "记忆系统（MemorySystem）未初始化，无法提交整理任务", 503)
    return mem_sys


async def run_consolidate_job(
    job_ctx: "JobContext",
    *,
    cleanup_expired: bool = True,
    threshold: float = 0.15,
    recent_days: int = 7,
    use_llm_merge: bool = False,
    min_cluster_size: int = 2,
) -> Dict[str, Any]:
    """后台任务执行体：可选先清理过期记忆，再执行相似记忆聚类合并"""
    mem_sys = require_memory_system_for_job()
    if cleanup_expired:
        job_ctx.progress(0.15, "正在清理过期与低价值记忆…")
        await mem_sys.cleanup_expired_memories()

    job_ctx.progress(0.45, "正在按语义向量聚类合并近期记忆…")
    await mem_sys.consolidate_memories(
        threshold=threshold,
        recent_days=recent_days,
        use_llm_merge=use_llm_merge,
        min_cluster_size=min_cluster_size,
    )
    job_ctx.progress(1.0, "记忆整理完成")
    return {
        "cleanup_expired": cleanup_expired,
        "threshold": threshold,
        "recent_days": recent_days,
        "use_llm_merge": use_llm_merge,
        "min_cluster_size": min_cluster_size,
    }
