"""M7.4 数据浏览业务层（群列表 / 用户列表与权限调整 / 消息记录 / 已注册命令，统一游标分页）"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from atribot.core.service_container import container
from atribot.web_panel_v2.core.errors import ApiError
from atribot.web_panel_v2.core.response import Page, clamp_limit


def _require_db() -> Any:
    from atribot.core.db.async_postgresql import AsyncPostgreSQL

    try:
        return container.get_by_type(AsyncPostgreSQL)
    except Exception:
        try:
            return container.get("database")
        except Exception as exc:
            raise ApiError("data.db_unavailable", "数据库服务未初始化，暂无法查询数据", 503) from exc


def _get_config() -> Optional[Any]:
    from atribot.core.atri_config import atriConfig

    try:
        return container.get_by_type(atriConfig)
    except Exception:
        return None


def _parse_int_cursor(cursor: Optional[str]) -> Optional[int]:
    if not cursor:
        return None
    try:
        return int(cursor)
    except (TypeError, ValueError) as exc:
        raise ApiError("data.invalid_cursor", f"非法游标: {cursor!r}", 400) from exc


async def list_groups_page(
    *,
    cursor: Optional[str] = None,
    limit: int = 30,
    search: Optional[str] = None,
) -> Page[Dict[str, Any]]:
    """按 ``group_id ASC`` 游标分页查询群列表"""
    db = _require_db()
    page_limit = clamp_limit(limit, default=30)
    cursor_id = _parse_int_cursor(cursor)

    conds: List[str] = []
    vals: List[Any] = []
    if cursor_id is not None:
        vals.append(cursor_id)
        conds.append(f"group_id > ${len(vals)}")
    if search and search.strip():
        vals.append(f"%{search.strip()}%")
        conds.append(f"(CAST(group_id AS TEXT) ILIKE ${len(vals)} OR group_name ILIKE ${len(vals)})")

    where_sql = f"WHERE {' AND '.join(conds)}" if conds else ""
    vals.append(page_limit + 1)

    rows = await db.execute_SQL(
        f"""
        SELECT group_id, group_name
        FROM user_group
        {where_sql}
        ORDER BY group_id ASC
        LIMIT ${len(vals)}
        """,
        tuple(vals),
    )

    raw_rows = list(rows or [])
    has_more = len(raw_rows) > page_limit
    items = [dict(r) for r in raw_rows[:page_limit]]
    next_cursor = str(items[-1]["group_id"]) if has_more and items else None
    return Page(items=items, next_cursor=next_cursor, limit=page_limit)


async def list_users_page(
    *,
    cursor: Optional[str] = None,
    limit: int = 30,
    search: Optional[str] = None,
) -> Page[Dict[str, Any]]:
    """按 ``user_id ASC`` 游标分页查询用户列表与权限标记"""
    db = _require_db()
    page_limit = clamp_limit(limit, default=30)
    cursor_id = _parse_int_cursor(cursor)

    conds: List[str] = []
    vals: List[Any] = []
    if cursor_id is not None:
        vals.append(cursor_id)
        conds.append(f"u.user_id > ${len(vals)}")
    if search and search.strip():
        vals.append(f"%{search.strip()}%")
        conds.append(f"(CAST(u.user_id AS TEXT) ILIKE ${len(vals)} OR u.nickname ILIKE ${len(vals)})")

    where_sql = f"WHERE {' AND '.join(conds)}" if conds else ""
    vals.append(page_limit + 1)

    rows = await db.execute_SQL(
        f"""
        SELECT u.user_id, u.nickname,
               to_char(u.last_updated, 'YYYY-MM-DD HH24:MI:SS') AS last_updated,
               p.permission_type
        FROM users u
        LEFT JOIN permissions p ON u.user_id = p.user_id
        {where_sql}
        ORDER BY u.user_id ASC
        LIMIT ${len(vals)}
        """,
        tuple(vals),
    )

    cfg = _get_config()
    root_id: Optional[int] = None
    try:
        raw_root = (getattr(cfg, "_raw_config", None) or {}).get("root_user_id")
        if raw_root is not None:
            root_id = int(raw_root)
    except Exception:
        root_id = None

    raw_rows = list(rows or [])
    has_more = len(raw_rows) > page_limit
    items: List[Dict[str, Any]] = []
    for r in raw_rows[:page_limit]:
        d = dict(r)
        d["permission_type"] = str(d["permission_type"]) if d.get("permission_type") else "member"
        d["is_root"] = bool(root_id is not None and d.get("user_id") == root_id)
        items.append(d)

    next_cursor = str(items[-1]["user_id"]) if has_more and items else None
    return Page(items=items, next_cursor=next_cursor, limit=page_limit)


async def update_user_permission(user_id: int, action: str) -> Dict[str, Any]:
    """提升/撤销管理员或加入/移出黑名单（仅允许在 PermissionsManagement 就绪时操作）"""
    from atribot.core.command.async_permissions_management import PermissionsManagement

    try:
        pm = container.get_by_type(PermissionsManagement)
    except Exception as exc:
        raise ApiError("data.perm_unavailable", "权限管理服务未初始化", 503) from exc

    cfg = _get_config()
    operator = (getattr(cfg, "_raw_config", None) or {}).get("root_user_id")

    try:
        if action == "promote":
            await pm.add_administrator(user_id, operator)
        elif action == "demote":
            await pm.delete_administrator(user_id, operator)
        elif action == "blacklist":
            await pm.add_to_blacklist(user_id, operator)
        elif action == "unblacklist":
            await pm.remove_from_blacklist(user_id, operator)
        else:
            raise ApiError("data.invalid_action", f"未知权限操作: {action!r}", 400)
    except ApiError:
        raise
    except (ValueError, PermissionError) as exc:
        raise ApiError("data.perm_rejected", str(exc), 400) from exc

    return {"user_id": user_id, "role": pm.get_my_permission(user_id)}


async def list_messages_page(
    *,
    cursor: Optional[str] = None,
    limit: int = 50,
    group_id: Optional[int] = None,
    user_id: Optional[int] = None,
    search: Optional[str] = None,
) -> Page[Dict[str, Any]]:
    """按 ``sole_id DESC`` 游标分页查询历史聊天消息"""
    db = _require_db()
    page_limit = clamp_limit(limit, default=50)
    cursor_id = _parse_int_cursor(cursor)

    conds: List[str] = []
    vals: List[Any] = []
    if cursor_id is not None:
        vals.append(cursor_id)
        conds.append(f"m.sole_id < ${len(vals)}")
    if group_id is not None:
        vals.append(int(group_id))
        conds.append(f"m.group_id = ${len(vals)}")
    if user_id is not None:
        vals.append(int(user_id))
        conds.append(f"m.user_id = ${len(vals)}")
    if search and search.strip():
        vals.append(f"%{search.strip()}%")
        conds.append(f"m.message_content ILIKE ${len(vals)}")

    where_sql = f"WHERE {' AND '.join(conds)}" if conds else ""
    vals.append(page_limit + 1)

    rows = await db.execute_SQL(
        f"""
        SELECT m.sole_id, m.message_id, m.user_id, m.group_id,
               m.time, m.message_content, u.nickname
        FROM message m
        LEFT JOIN users u ON m.user_id = u.user_id
        {where_sql}
        ORDER BY m.sole_id DESC
        LIMIT ${len(vals)}
        """,
        tuple(vals),
    )

    raw_rows = list(rows or [])
    has_more = len(raw_rows) > page_limit
    items: List[Dict[str, Any]] = []
    for r in raw_rows[:page_limit]:
        d = dict(r)
        ts = d.get("time")
        if isinstance(ts, (int, float)) and ts > 0:
            try:
                d["time_str"] = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
            except (OSError, ValueError):
                d["time_str"] = ""
        else:
            d["time_str"] = ""
        items.append(d)

    next_cursor = str(items[-1]["sole_id"]) if has_more and items else None
    return Page(items=items, next_cursor=next_cursor, limit=page_limit)


def list_commands_page(
    *,
    cursor: Optional[str] = None,
    limit: int = 50,
    authority_level: Optional[int] = None,
    search: Optional[str] = None,
) -> Page[Dict[str, Any]]:
    """按命令名称字典序对内存已注册命令做游标分页查询（CommandSystem 未启动时返回空页）"""
    from atribot.core.command.command_parsing import CommandSystem

    page_limit = clamp_limit(limit, default=50)
    try:
        cmd_sys = container.get_by_type(CommandSystem)
        registry = dict(cmd_sys.command_registry)
    except Exception:
        return Page(items=[], next_cursor=None, limit=page_limit)

    kw = (search or "").strip().casefold()
    cur = (cursor or "").strip()

    all_items: List[Dict[str, Any]] = []
    for name in sorted(registry.keys(), key=lambda s: s.casefold()):
        if cur and name.casefold() <= cur.casefold():
            continue
        cmd = registry[name]
        level = int(getattr(cmd, "authority_level", 1))
        if authority_level is not None and level != int(authority_level):
            continue
        aliases = list(getattr(cmd, "aliases", []) or [])
        desc = str(getattr(cmd, "description", "") or "")
        usage = cmd.get_usage_string() if hasattr(cmd, "get_usage_string") else f"/{name}"
        if kw:
            hay = " ".join([name, desc, usage, *aliases]).casefold()
            if kw not in hay:
                continue

        params_list: List[Dict[str, Any]] = []
        for p in (getattr(cmd, "params", {}) or {}).values():
            params_list.append(
                {
                    "name": p.name,
                    "kind": p.param_type.value if hasattr(p.param_type, "value") else str(p.param_type),
                    "required": bool(p.required),
                    "description": str(p.description or ""),
                    "long_option": p.long_option,
                    "short_option": p.short_option,
                }
            )

        all_items.append(
            {
                "name": name,
                "aliases": aliases,
                "description": desc,
                "authority_level": level,
                "usage": usage,
                "examples": list(getattr(cmd, "examples", []) or []),
                "params": params_list,
            }
        )

    has_more = len(all_items) > page_limit
    sliced = all_items[:page_limit]
    next_cursor = sliced[-1]["name"] if has_more and sliced else None
    return Page(items=sliced, next_cursor=next_cursor, limit=page_limit)
