"""M7.4 数据浏览业务层（群列表 / 用户列表与权限调整 / 消息记录 / 已注册命令，统一游标分页）"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from atribot.core.service_container import container
from atribot.web_panel.core.errors import ApiError
from atribot.web_panel.core.response import Page, clamp_limit
from atribot.web_panel.services.chat_service import WEBUI_ID_MAX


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


def _extract_total(raw_rows: List[Any], cursor_present: bool) -> Optional[int]:
    """从查询行的 ``__total`` 列提取过滤后的总条数；无数据且为首页时总数为 0。"""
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
    filter_conds: List[str] = []
    vals: List[Any] = []
    if cursor_id is not None:
        vals.append(cursor_id)
        conds.append(f"group_id > ${len(vals)}")
    if search and search.strip():
        vals.append(f"%{search.strip()}%")
        filter_conds.append(f"(CAST(group_id AS TEXT) ILIKE ${len(vals)} OR group_name ILIKE ${len(vals)})")

    conds.extend(filter_conds)
    filter_where = f"WHERE {' AND '.join(filter_conds)}" if filter_conds else ""
    where_sql = f"WHERE {' AND '.join(conds)}" if conds else ""
    vals.append(page_limit + 1)

    rows = await db.execute_SQL(
        f"""
        SELECT group_id, group_name,
               (SELECT COUNT(*) FROM user_group {filter_where}) AS __total
        FROM user_group
        {where_sql}
        ORDER BY group_id ASC
        LIMIT ${len(vals)}
        """,
        tuple(vals),
    )

    raw_rows = list(rows or [])
    has_more = len(raw_rows) > page_limit
    total = _extract_total(raw_rows, cursor_id is not None)
    items: List[Dict[str, Any]] = []
    for r in raw_rows[:page_limit]:
        d = dict(r)
        d.pop("__total", None)
        items.append(d)
    next_cursor = str(items[-1]["group_id"]) if has_more and items else None
    return Page(items=items, next_cursor=next_cursor, limit=page_limit, total=total)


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
    # WebUI 在线聊天会话复用 1..WEBUI_ID_MAX 作为虚拟私聊用户 id，不属于真实 QQ 用户，列表需屏蔽
    filter_conds: List[str] = [f"u.user_id > {int(WEBUI_ID_MAX)}"]
    vals: List[Any] = []
    if cursor_id is not None:
        vals.append(cursor_id)
        conds.append(f"u.user_id > ${len(vals)}")
    if search and search.strip():
        vals.append(f"%{search.strip()}%")
        filter_conds.append(f"(CAST(u.user_id AS TEXT) ILIKE ${len(vals)} OR u.nickname ILIKE ${len(vals)})")

    conds.extend(filter_conds)
    filter_where = f"WHERE {' AND '.join(filter_conds)}" if filter_conds else ""
    where_sql = f"WHERE {' AND '.join(conds)}" if conds else ""
    vals.append(page_limit + 1)

    rows = await db.execute_SQL(
        f"""
        SELECT u.user_id, u.nickname,
               to_char(u.last_updated, 'YYYY-MM-DD HH24:MI:SS') AS last_updated,
               p.permission_type,
               (SELECT COUNT(*) FROM users u {filter_where}) AS __total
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
    total = _extract_total(raw_rows, cursor_id is not None)
    items: List[Dict[str, Any]] = []
    for r in raw_rows[:page_limit]:
        d = dict(r)
        d.pop("__total", None)
        d["permission_type"] = str(d["permission_type"]) if d.get("permission_type") else "member"
        d["is_root"] = bool(root_id is not None and d.get("user_id") == root_id)
        items.append(d)

    next_cursor = str(items[-1]["user_id"]) if has_more and items else None
    return Page(items=items, next_cursor=next_cursor, limit=page_limit, total=total)


async def update_user_permission(user_id: int, action: str) -> Dict[str, Any]:
    """提升/撤销管理员或加入/移出黑名单（仅允许在 PermissionsManagement 就绪时操作）"""
    if user_id <= WEBUI_ID_MAX:
        raise ApiError("data.reserved_user", "WebUI 在线聊天会话使用虚拟用户 ID，不属于真实 QQ 用户", 400)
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
    filter_conds: List[str] = []
    vals: List[Any] = []
    if cursor_id is not None:
        vals.append(cursor_id)
        conds.append(f"m.sole_id < ${len(vals)}")
    if group_id is not None:
        vals.append(int(group_id))
        filter_conds.append(f"m.group_id = ${len(vals)}")
    if user_id is not None:
        vals.append(int(user_id))
        filter_conds.append(f"m.user_id = ${len(vals)}")
    if search and search.strip():
        vals.append(f"%{search.strip()}%")
        filter_conds.append(f"m.message_content ILIKE ${len(vals)}")

    conds.extend(filter_conds)
    filter_where = f"WHERE {' AND '.join(filter_conds)}" if filter_conds else ""
    where_sql = f"WHERE {' AND '.join(conds)}" if conds else ""
    vals.append(page_limit + 1)

    rows = await db.execute_SQL(
        f"""
        SELECT m.sole_id, m.message_id, m.user_id, m.group_id,
               m.time, m.message_content, u.nickname,
               (SELECT COUNT(*) FROM message m {filter_where}) AS __total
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
    total = _extract_total(raw_rows, cursor_id is not None)
    items: List[Dict[str, Any]] = []
    for r in raw_rows[:page_limit]:
        d = dict(r)
        d.pop("__total", None)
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
    return Page(items=items, next_cursor=next_cursor, limit=page_limit, total=total)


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

        params_list: List[Dict[str, Any]] = []
        for p in (getattr(cmd, "params", {}) or {}).values():
            param_type = getattr(p, "type", str)
            params_list.append(
                {
                    "name": p.name,
                    "kind": p.param_type.value if hasattr(p.param_type, "value") else str(p.param_type),
                    "data_type": getattr(param_type, "__name__", str(param_type)),
                    "required": bool(p.required),
                    "description": str(p.description or ""),
                    "long_option": p.long_option,
                    "short_option": p.short_option,
                    "default": str(p.default) if getattr(p, "default", None) is not None else None,
                    "choices": list(getattr(p, "choices", None) or []),
                    "metavar": getattr(p, "metavar", None),
                    "multiple": bool(getattr(p, "multiple", False)),
                }
            )

        if kw:
            param_hay = " ".join(
                " ".join(
                    [
                        str(p.get("name") or ""),
                        str(p.get("description") or ""),
                        *[str(c) for c in (p.get("choices") or [])],
                    ]
                )
                for p in params_list
            )
            hay = " ".join([name, desc, usage, *aliases, param_hay]).casefold()
            if kw not in hay:
                continue

        all_items.append(
            {
                "name": name,
                "aliases": aliases,
                "description": desc,
                "authority_level": level,
                "cooldown": int(getattr(cmd, "cooldown", 0) or 0),
                "usage": usage,
                "examples": [str(ex) for ex in (getattr(cmd, "examples", []) or [])],
                "params": params_list,
            }
        )

    total = len(all_items)
    has_more = total > page_limit
    sliced = all_items[:page_limit]
    next_cursor = sliced[-1]["name"] if has_more and sliced else None
    return Page(items=sliced, next_cursor=next_cursor, limit=page_limit, total=total)
