"""M7.1 仪表盘业务层（不依赖 FastAPI，支持容器服务未启动时安全降级）"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from atribot.core.service_container import container

_START_TIME = time.time()


def _get_config() -> Optional[Any]:
    from atribot.core.atri_config import atriConfig

    try:
        return container.get_by_type(atriConfig)
    except Exception:
        return None


def _get_db() -> Optional[Any]:
    from atribot.core.db.async_postgresql import AsyncPostgreSQL

    try:
        return container.get_by_type(AsyncPostgreSQL)
    except Exception:
        try:
            return container.get("database")
        except Exception:
            return None


async def _safe_count(db: Optional[Any], sql: str, args: tuple = ()) -> int:
    if db is None:
        return 0
    try:
        rows = await db.execute_SQL(sql, args or None)
        return int(rows[0]["c"] or 0) if rows else 0
    except Exception:
        return 0


def get_adapter_status() -> Optional[Dict[str, Dict[str, Any]]]:
    """读取 PlatformManager 实时适配器状态；未注册时返回 None"""
    from atribot.core.platform.manager import PlatformManager

    try:
        pm = container.get_by_type(PlatformManager)
    except Exception:
        return None

    status: Dict[str, Dict[str, Any]] = {}
    for name, adapter in pm.adapters.items():
        connected = bool(getattr(adapter, "is_connected", False))
        if not connected:
            connection = getattr(adapter, "_connection", None)
            connected = bool(getattr(connection, "is_connected", False)) if connection else False
        status[name] = {
            "type": str(getattr(adapter, "source_name", name)),
            "is_started": bool(getattr(adapter, "is_started", False)),
            "is_connected": connected,
        }
    return status


def get_runtime_status(start_time: Optional[float] = None) -> Dict[str, Any]:
    """聚合 Bot 运行状态、模型配置、沙盒与适配器信息"""
    cfg = _get_config()
    raw: Dict[str, Any] = getattr(cfg, "_raw_config", None) or {}

    live_platforms = get_adapter_status()
    platforms: Dict[str, Dict[str, Any]] = {}
    conn_types: set[str] = set()

    if live_platforms is not None:
        platforms = live_platforms
    else:
        for name, item in (raw.get("platforms") or {}).items():
            if isinstance(item, dict):
                platforms[str(name)] = {
                    "type": str(item.get("connection_type", "?")),
                    "is_started": False,
                    "is_connected": False,
                }

    for item in (raw.get("platforms") or {}).values():
        if isinstance(item, dict) and item.get("connection_type"):
            conn_types.add(str(item["connection_type"]))

    account = getattr(cfg, "account", None) if cfg is not None else None
    connect = (raw.get("model") or {}).get("connect") or {}

    base_start = _START_TIME if start_time is None else start_time
    uptime_seconds = max(0, int(time.time() - base_start))
    h, rem = divmod(uptime_seconds, 3600)
    m, s = divmod(rem, 60)

    sandbox_enabled = False
    sandbox_active: Optional[str] = None
    try:
        from atribot.LLMchat.sandbox.manager import SandboxManager

        sb_mgr = container.get_by_type(SandboxManager)
        sandbox_enabled = bool(sb_mgr.env_ids(only_enabled=True))
        sandbox_active = sb_mgr.active_env_id
    except Exception:
        sandbox_enabled = container.exists("SandBox")

    return {
        "account_id": account.id if account else None,
        "account_name": account.name if account else None,
        "model": connect.get("model_name") or None,
        "supplier": connect.get("supplier") or None,
        "connection_type": sorted(conn_types),
        "uptime": f"{h:02d}:{m:02d}:{s:02d}",
        "uptime_seconds": uptime_seconds,
        "platforms": platforms,
        "sandbox": sandbox_enabled,
        "sandbox_active": sandbox_active,
        "mcp": container.exists("MCP"),
        "rag": bool(((raw.get("model") or {}).get("RAG") or {}).get("enable")),
        "database": _get_db() is not None,
    }


async def get_overview_stats() -> Dict[str, Any]:
    """查询数据库核心计数与今日 Token 统计（数据库未就绪时全部安全回退 0）"""
    db = _get_db()
    groups = await _safe_count(db, "SELECT COUNT(*) AS c FROM user_group")
    users = await _safe_count(db, "SELECT COUNT(*) AS c FROM users")
    messages = await _safe_count(db, "SELECT COUNT(*) AS c FROM message")
    memories = await _safe_count(db, "SELECT COUNT(*) AS c FROM atri_memory")
    today_messages = await _safe_count(
        db,
        "SELECT COUNT(*) AS c FROM message WHERE time >= EXTRACT(EPOCH FROM CURRENT_DATE)",
    )
    active_contexts = await _safe_count(
        db,
        "SELECT COUNT(*) AS c FROM chat_context WHERE last_updated >= NOW() - interval '24 hours'",
    )

    today_prompt_tokens = 0
    today_completion_tokens = 0
    today_cache_hit_tokens = 0
    if db is not None:
        try:
            token_rows = await db.execute_SQL(
                """
                SELECT
                    COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                    COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                    COALESCE(SUM(cache_hit_tokens), 0) AS cache_hit_tokens
                FROM token_statistics
                WHERE created_at >= CURRENT_DATE
                """
            )
            if token_rows:
                row = token_rows[0]
                today_prompt_tokens = int(row["prompt_tokens"] or 0)
                today_completion_tokens = int(row["completion_tokens"] or 0)
                today_cache_hit_tokens = int(row["cache_hit_tokens"] or 0)
        except Exception:
            pass

    return {
        "groups": groups,
        "users": users,
        "messages": messages,
        "memories": memories,
        "today_messages": today_messages,
        "today_tokens": today_prompt_tokens + today_completion_tokens,
        "today_prompt_tokens": today_prompt_tokens,
        "today_completion_tokens": today_completion_tokens,
        "today_cache_hit_tokens": today_cache_hit_tokens,
        "active_contexts": active_contexts,
    }


async def get_token_series(days: int = 7) -> List[Dict[str, Any]]:
    """查询最近 N 天（1–30）的每日 Token 用量趋势"""
    clamped = max(1, min(int(days), 30))
    db = _get_db()
    if db is None:
        return []
    try:
        rows = await db.execute_SQL(
            """
            SELECT to_char(DATE(created_at), 'MM-DD') AS date,
                   COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                   COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                   COALESCE(SUM(cache_hit_tokens), 0) AS cache_hit_tokens,
                   COALESCE(SUM(prompt_tokens), 0) + COALESCE(SUM(completion_tokens), 0) AS total_tokens
            FROM token_statistics
            WHERE created_at >= CURRENT_DATE - $1 * interval '1 day'
            GROUP BY DATE(created_at)
            ORDER BY DATE(created_at)
            """,
            (clamped,),
        )
        return [
            {
                "date": str(r["date"]),
                "prompt_tokens": int(r["prompt_tokens"] or 0),
                "completion_tokens": int(r["completion_tokens"] or 0),
                "cache_hit_tokens": int(r["cache_hit_tokens"] or 0),
                "total_tokens": int(r["total_tokens"] or 0),
            }
            for r in (rows or [])
        ]
    except Exception:
        return []


def list_platforms() -> List[Dict[str, Any]]:
    """获取各平台适配器列表；当 PlatformManager 未启动时回退读取配置表"""
    status = get_adapter_status()
    if status is None:
        cfg = _get_config()
        raw = getattr(cfg, "_raw_config", None) or {}
        items: List[Dict[str, Any]] = []
        for name, item in (raw.get("platforms") or {}).items():
            if isinstance(item, dict):
                items.append(
                    {
                        "name": str(name),
                        "type": str(item.get("connection_type", "?")),
                        "is_started": False,
                        "is_connected": False,
                    }
                )
        return items
    return [{"name": name, **info} for name, info in status.items()]
