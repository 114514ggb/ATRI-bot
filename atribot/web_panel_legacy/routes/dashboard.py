"""仪表盘：运行状态 / 统计概览 / token 图表 / 平台适配器状态"""

import time
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException

from atribot.core.service_container import container

from ..deps import _auth, _cfg, _db, _safe_count

router = APIRouter()

_start_time = time.time()


def _adapter_status() -> Dict[str, Any]:
    """从 PlatformManager 读取各适配器的实时状态（独立调试等场景下不可用则抛异常）"""
    from atribot.core.platform.manager import PlatformManager

    pm = container.get_by_type(PlatformManager)
    status = {}
    for name, adapter in pm.adapters.items():
        # 优先使用适配器自身的 is_connected（不同适配器底层连接对象不同）
        connected = bool(getattr(adapter, "is_connected", False))
        if not connected:
            connection = getattr(adapter, "_connection", None)
            connected = bool(getattr(connection, "is_connected", False)) if connection else False
        status[name] = {
            "type": getattr(adapter, "source_name", name),
            "is_started": bool(getattr(adapter, "is_started", False)),
            "is_connected": connected,
        }
    return status


@router.get("/api/status")
async def api_status(_: None = Depends(_auth)) -> Dict[str, Any]:
    raw = _cfg()._raw_config
    platforms: Dict[str, Any] = {}
    conn_types = set()
    try:
        platforms = _adapter_status()
    except Exception:
        for name, platform in (raw.get("platforms") or {}).items():
            if isinstance(platform, dict):
                platforms[name] = {"type": platform.get("connection_type", "?"), "is_started": False, "is_connected": False}

    for platform in (raw.get("platforms") or {}).values():
        if isinstance(platform, dict) and platform.get("connection_type"):
            conn_types.add(platform["connection_type"])

    account = _cfg().account
    connect = (raw.get("model") or {}).get("connect") or {}
    uptime = int(time.time() - _start_time)
    h, r = divmod(uptime, 3600)
    m, s = divmod(r, 60)
    from atribot.LLMchat.sandbox.manager import SandboxManager

    sb_mgr = container.get_by_type(SandboxManager)
    return {
        "account_id": account.id if account else None,
        "account_name": account.name if account else None,
        "model": connect.get("model_name"),
        "supplier": connect.get("supplier"),
        "connection_type": sorted(conn_types),
        "uptime": f"{h:02d}:{m:02d}:{s:02d}",
        "platforms": platforms,
        "sandbox": bool(sb_mgr.env_ids(only_enabled=True)),
        "sandbox_active": sb_mgr.active_env_id,
        "mcp": container.exists("MCP"),
        "rag": bool(((raw.get("model") or {}).get("RAG") or {}).get("enable")),
    }


@router.get("/api/stats")
async def api_stats(_: None = Depends(_auth)) -> Dict[str, Any]:
    groups = await _safe_count("SELECT COUNT(*) AS c FROM user_group")
    users = await _safe_count("SELECT COUNT(*) AS c FROM users")
    messages = await _safe_count("SELECT COUNT(*) AS c FROM message")
    memories = await _safe_count("SELECT COUNT(*) AS c FROM atri_memory")
    today_messages = await _safe_count(
        "SELECT COUNT(*) AS c FROM message WHERE time >= EXTRACT(EPOCH FROM CURRENT_DATE)"
    )
    active_contexts = await _safe_count(
        "SELECT COUNT(*) AS c FROM chat_context WHERE last_updated >= NOW() - interval '24 hours'"
    )
    today_prompt_tokens = 0
    today_completion_tokens = 0
    today_cache_hit_tokens = 0
    try:
        token_rows = await _db().execute_SQL(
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
            token_row = token_rows[0]
            today_prompt_tokens = int(token_row["prompt_tokens"] or 0)
            today_completion_tokens = int(token_row["completion_tokens"] or 0)
            today_cache_hit_tokens = int(token_row["cache_hit_tokens"] or 0)
    except Exception:
        pass
    today_tokens = today_prompt_tokens + today_completion_tokens
    return {
        "groups": groups,
        "users": users,
        "messages": messages,
        "memories": memories,
        "today_messages": today_messages,
        "today_tokens": today_tokens,
        "today_prompt_tokens": today_prompt_tokens,
        "today_completion_tokens": today_completion_tokens,
        "today_cache_hit_tokens": today_cache_hit_tokens,
        "active_contexts": active_contexts,
    }


@router.get("/api/stats/tokens")
async def api_stats_tokens(days: int = 7, _: None = Depends(_auth)) -> Dict[str, Any]:
    days = max(1, min(days, 30))
    try:
        rows = await _db().execute_SQL(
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
            (days,),
        )
        items = [
            {
                "date": r["date"],
                "prompt_tokens": int(r["prompt_tokens"] or 0),
                "completion_tokens": int(r["completion_tokens"] or 0),
                "cache_hit_tokens": int(r["cache_hit_tokens"] or 0),
                "total_tokens": int(r["total_tokens"] or 0),
                "total": int(r["total_tokens"] or 0),
            }
            for r in rows
        ]
    except Exception:
        items = []
    return {"items": items}


@router.get("/api/platforms")
async def api_platforms(_: None = Depends(_auth)) -> Dict[str, Any]:
    try:
        status = _adapter_status()
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"平台管理器不可用: {e}")
    return {"items": [{"name": name, **info} for name, info in status.items()]}
