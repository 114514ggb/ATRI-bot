"""M7.12 PostgreSQL 数据库控制台业务层：连接池状态、public 表结构/索引/约束浏览、带超时与只读保护的 SQL 执行与审计日志"""

from __future__ import annotations

import asyncio
from datetime import date, datetime
from datetime import time as dt_time
from decimal import Decimal
import logging
import re
import time
from typing import Any, Dict, List, Optional

from atribot.core.service_container import container
from atribot.web_panel.core import config_io
from atribot.web_panel.core.errors import ApiError

log = logging.getLogger("atri-bot.WebPanelDB")

_DB_TABLE_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
DB_QUERY_MAX_ROWS = 500
DB_QUERY_TIMEOUT = 30
_DB_READ_VERBS = {"select", "show", "explain", "values", "table", "with"}
_DB_WRITE_HINTS = re.compile(
    r"\b(insert|update|delete|drop|alter|truncate|create|grant|revoke|comment|copy|vacuum|reindex|refresh|call|do|merge|lock)\b",
    re.IGNORECASE,
)


def _get_db() -> Any:
    from atribot.core.db.async_postgresql import AsyncPostgreSQL

    try:
        return container.get_by_type(AsyncPostgreSQL)
    except Exception:
        if container.exists("database"):
            return container.get("database")
        raise ApiError("database.unavailable", "数据库服务未注册（独立开发模式或未启动）", 503)


def is_readonly_mode(ext_readonly: bool = False) -> bool:
    if ext_readonly:
        return True
    try:
        raw = getattr(config_io.get_config(), "_raw_config", None) or {}
        return bool((raw.get("web_panel") or {}).get("db_console_readonly"))
    except Exception:
        return False


def _audit(client_ip: str, sql: str, result: str, duration_ms: int) -> None:
    one_line = " ".join(sql.split())
    snippet = one_line if len(one_line) <= 300 else one_line[:300] + "…"
    log.info("面板执行 SQL（%s，%dms，%s）：%s", client_ip, duration_ms, result, snippet)


def _db_json_safe(v: Any) -> Any:
    if isinstance(v, (datetime, date, dt_time)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        return f"<二进制 {len(bytes(v))} 字节>"
    if isinstance(v, str) and len(v) > 600:
        return v[:600] + f"…[已截断，共 {len(v)} 字符]"
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    return str(v)


def _conn_info() -> Dict[str, Any]:
    try:
        raw = (getattr(config_io.get_config(), "_raw_config", None) or {}).get("database") or {}
        return {
            "host": raw.get("host"),
            "port": raw.get("port"),
            "user": raw.get("user"),
            "database": raw.get("database"),
        }
    except Exception:
        return {}


async def get_status(*, ext_readonly: bool = False) -> Dict[str, Any]:
    readonly = is_readonly_mode(ext_readonly)
    try:
        db = _get_db()
    except ApiError as exc:
        return {"available": False, "readonly": readonly, "reason": exc.message, **_conn_info()}

    pool = getattr(db, "_pool", None)
    pool_info = None
    if pool is not None:
        try:
            size = pool.get_size()
            idle = pool.get_idle_size()
            pool_info = {
                "size": size,
                "idle": idle,
                "in_use": max(0, size - idle),
                "min": pool.get_min_size(),
                "max": pool.get_max_size(),
            }
        except Exception:
            pool_info = None

    try:
        rows = await db.execute_SQL(
            """
            SELECT version() AS version,
                   current_database() AS db_name,
                   pg_size_pretty(pg_database_size(current_database())) AS db_size,
                   now() - pg_postmaster_start_time() AS uptime,
                   (SELECT COUNT(*) FROM pg_stat_activity WHERE datname = current_database()) AS connections
            """
        )
        r = dict(rows[0]) if rows else {}
    except Exception as exc:
        return {"available": False, "readonly": readonly, "reason": str(exc), **_conn_info()}

    return {
        "available": True,
        "readonly": readonly,
        "version": r.get("version"),
        "db_name": r.get("db_name"),
        "db_size": str(r.get("db_size") or ""),
        "uptime": str(r.get("uptime") or ""),
        "connections": r.get("connections"),
        "pool": pool_info,
        **_conn_info(),
    }


async def list_tables() -> Dict[str, Any]:
    db = _get_db()
    try:
        rows = await db.execute_SQL(
            """
            SELECT tbl.table_name,
                   tbl.row_estimate,
                   tbl.size_bytes,
                   pg_size_pretty(tbl.size_bytes) AS size_pretty,
                   tbl.column_count,
                   tbl.comment
            FROM (
                SELECT c.relname AS table_name,
                       c.reltuples::bigint AS row_estimate,
                       pg_total_relation_size(c.oid) AS size_bytes,
                       (SELECT COUNT(*) FROM pg_attribute a
                        WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped) AS column_count,
                       obj_description(c.oid, 'pg_class') AS comment
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relkind = 'r'
            ) tbl
            ORDER BY tbl.size_bytes DESC
            """
        )
    except Exception as exc:
        raise ApiError("database.query_failed", f"读取数据表列表失败：{exc}", 503) from exc
    return {"tables": [dict(r) for r in rows or []]}


async def get_table_detail(name: str) -> Dict[str, Any]:
    if not _DB_TABLE_NAME_RE.match(name or ""):
        raise ApiError("database.invalid_table", "非法表名", 400)
    db = _get_db()
    try:
        # 并发查询 pg_catalog（避开缓慢的 information_schema.columns 视图）
        columns, indexes, constraints, meta_rows = await asyncio.gather(
            db.execute_SQL(
                """
                SELECT a.attname AS column_name,
                       t.typname AS udt_name,
                       CASE WHEN a.attnotnull THEN 'NO' ELSE 'YES' END AS is_nullable,
                       pg_get_expr(ad.adbin, ad.adrelid) AS column_default,
                       CASE WHEN a.atttypmod > 0 AND t.typname IN ('varchar', 'bpchar')
                            THEN a.atttypmod - 4 ELSE NULL END AS character_maximum_length
                FROM pg_attribute a
                JOIN pg_class c ON c.oid = a.attrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                JOIN pg_type t ON t.oid = a.atttypid
                LEFT JOIN pg_attrdef ad ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum
                WHERE n.nspname = 'public' AND c.relname = $1
                  AND a.attnum > 0 AND NOT a.attisdropped
                ORDER BY a.attnum
                """,
                (name,),
            ),
            db.execute_SQL(
                """
                SELECT indexname, indexdef FROM pg_indexes
                WHERE schemaname = 'public' AND tablename = $1
                ORDER BY indexname
                """,
                (name,),
            ),
            db.execute_SQL(
                """
                SELECT con.conname AS name, con.contype AS type, pg_get_constraintdef(con.oid) AS def
                FROM pg_constraint con
                JOIN pg_class c ON c.oid = con.conrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relname = $1
                ORDER BY con.contype, con.conname
                """,
                (name,),
            ),
            db.execute_SQL(
                """
                SELECT GREATEST(c.reltuples::bigint, 0) AS row_estimate
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relname = $1
                """,
                (name,),
            ),
        )
        estimate = int(meta_rows[0]["row_estimate"]) if meta_rows else 0
        # 仅小表做精确 COUNT(*)，大表直接返回统计估算值避免全表扫描卡顿
        if estimate <= 5000:
            count_rows = await db.execute_SQL(f'SELECT COUNT(*) AS c FROM "{name}"')
            row_count = int(count_rows[0]["c"]) if count_rows else estimate
            row_count_exact = True
        else:
            row_count = estimate
            row_count_exact = False
    except Exception as exc:
        raise ApiError("database.query_failed", f"读取表结构失败：{exc}", 503) from exc
    return {
        "name": name,
        "row_count": row_count,
        "row_count_exact": row_count_exact,
        "columns": [dict(r) for r in columns or []],
        "indexes": [dict(r) for r in indexes or []],
        "constraints": [dict(r) for r in constraints or []],
    }


async def execute_query(
    sql: str,
    *,
    client_ip: str = "?",
    ext_readonly: bool = False,
    timeout_seconds: float = DB_QUERY_TIMEOUT,
) -> Dict[str, Any]:
    raw_sql = (sql or "").strip()
    if not raw_sql:
        raise ApiError("database.empty_sql", "SQL 语句不能为空", 400)
    if len(raw_sql) > 100_000:
        raise ApiError("database.sql_too_long", "SQL 语句过长（上限 100000 字符）", 400)

    cleaned = re.sub(r"--[^\n]*", " ", raw_sql).strip()
    while cleaned.endswith(";"):
        cleaned = cleaned[:-1].rstrip()
    first_word = (cleaned.split(None, 1) or [""])[0].lower()
    fetchable = first_word in _DB_READ_VERBS or "returning" in cleaned.lower()

    if fetchable and ";" in cleaned:
        raise ApiError("database.multi_statement", "返回结果集的查询一次只能执行一条语句，多条请分开运行", 400)

    if is_readonly_mode(ext_readonly) and (first_word not in _DB_READ_VERBS or _DB_WRITE_HINTS.search(cleaned)):
        raise ApiError(
            "database.readonly",
            "数据库控制台当前处于只读模式，仅允许执行 SELECT / SHOW / EXPLAIN 等查询语句",
            403,
        )

    db = _get_db()
    started = time.monotonic()
    status: Optional[str] = None
    records: Optional[List[Any]] = None
    effective_timeout = max(1.0, min(float(timeout_seconds), 120.0))

    try:
        pool = getattr(db, "_pool", None)
        if pool is not None:
            async with pool.acquire() as conn:
                if fetchable:
                    records = await conn.fetch(raw_sql, timeout=effective_timeout)
                else:
                    status = await conn.execute(raw_sql, timeout=effective_timeout)
        elif fetchable:
            records = await asyncio.wait_for(db.execute_SQL(raw_sql), timeout=effective_timeout)
        else:
            await asyncio.wait_for(db.execute_SQL(raw_sql), timeout=effective_timeout)
            status = "OK"
    except asyncio.TimeoutError:
        ms = round((time.monotonic() - started) * 1000)
        _audit(client_ip, raw_sql, "超时", ms)
        return {"ok": False, "error": f"执行超时（上限 {int(effective_timeout)} 秒）", "duration_ms": ms}
    except Exception as exc:
        ms = round((time.monotonic() - started) * 1000)
        _audit(client_ip, raw_sql, "失败", ms)
        return {"ok": False, "error": str(exc).strip() or type(exc).__name__, "duration_ms": ms}

    duration_ms = round((time.monotonic() - started) * 1000)
    _audit(client_ip, raw_sql, "成功", duration_ms)

    if not fetchable:
        return {"ok": True, "kind": "status", "status": status, "duration_ms": duration_ms}

    recs = list(records or [])
    columns = list(recs[0].keys()) if recs else []
    truncated = len(recs) > DB_QUERY_MAX_ROWS
    rows = [{k: _db_json_safe(rec[k]) for k in columns} for rec in recs[:DB_QUERY_MAX_ROWS]]
    return {
        "ok": True,
        "kind": "rows",
        "columns": columns,
        "rows": rows,
        "row_count": len(recs),
        "truncated": truncated,
        "duration_ms": duration_ms,
    }
