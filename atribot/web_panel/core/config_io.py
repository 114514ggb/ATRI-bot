"""共享配置文件读写、密钥打码与还原（供 config / supplier / mcp / tools 等内置扩展共用）"""

from __future__ import annotations

from copy import deepcopy
import json
import logging
from pathlib import Path
import shutil
from typing import Any, Dict, List, Tuple

from atribot.core.service_container import container
from atribot.web_panel.core.errors import ApiError

log = logging.getLogger("atri-bot.WebPanel.Config")

KEEP_SENTINEL = "__KEEP__"
"""密钥打码哨兵：GET 用哨兵替换真实密钥，PUT/POST 保存时自动还原为磁盘旧值"""

PLATFORM_SECRET_KEYS = ("access_token", "app_secret")
TOOL_SEARCH_NAME = "tool_search"


def get_config() -> Any:
    from atribot.core.atri_config import atriConfig

    try:
        return container.get_by_type(atriConfig)
    except Exception as exc:
        raise ApiError("config.unavailable", "配置服务未初始化，暂无法访问配置文件", 503) from exc


def get_optional_config() -> Any:
    from atribot.core.atri_config import atriConfig

    try:
        return container.get_by_type(atriConfig)
    except Exception:
        return None


def get_optional_db() -> Any:
    from atribot.core.db.async_postgresql import AsyncPostgreSQL

    try:
        return container.get_by_type(AsyncPostgreSQL)
    except Exception:
        try:
            return container.get("database")
        except Exception:
            return None


def require_db(code: str = "database.unavailable", message: str = "数据库服务未初始化") -> Any:
    db = get_optional_db()
    if db is None:
        raise ApiError(code, message, 503)
    return db


def mask_secrets_enabled() -> bool:
    try:
        raw = getattr(get_config(), "_raw_config", None) or {}
        return (raw.get("web_panel") or {}).get("mask_secrets", True) is not False
    except Exception:
        return True


def read_json_file(path: Path) -> Tuple[str, Dict[str, Any], bool]:
    """读取 JSON 配置文件，返回 ``(raw_text, parsed_dict, valid)``"""
    if not path.is_file():
        return "{}", {}, False
    text = path.read_text(encoding="utf-8")
    try:
        parsed = json.loads(text)
    except Exception:
        return text, {}, False
    if not isinstance(parsed, dict):
        return text, {}, False
    return text, parsed, True


def current_disk_json(path: Path) -> Dict[str, Any]:
    _, parsed, valid = read_json_file(path)
    return parsed if valid else {}


def backup_file(path: Path) -> Path:
    backup = path.with_suffix(path.suffix + ".bak")
    if path.is_file():
        shutil.copy2(path, backup)
    return backup


def write_json_file(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=4) + "\n", encoding="utf-8")


def rollback_backup(path: Path) -> Path:
    """将 ``<path>.bak`` 与当前文件互换（支持再次回滚撤销），返回备份路径"""
    backup = path.with_suffix(path.suffix + ".bak")
    if not backup.is_file():
        raise ApiError("config.no_backup", f"备份文件不存在：{backup.name}", 404)
    previous = path.read_text(encoding="utf-8") if path.is_file() else None
    shutil.copy2(backup, path)
    if previous is not None:
        backup.write_text(previous, encoding="utf-8")
    return backup


def mask_secrets(kind: str, data: Dict[str, Any]) -> Dict[str, Any]:
    """按配置种类（main / supplier / mcp）对敏感字段返回打码后的深拷贝"""
    out = deepcopy(data)
    if kind == "main":
        wp = out.get("web_panel")
        if isinstance(wp, dict) and wp.get("access_token"):
            wp["access_token"] = KEEP_SENTINEL
        db = out.get("database")
        if isinstance(db, dict) and db.get("password"):
            db["password"] = KEEP_SENTINEL
        model = out.get("model")
        if isinstance(model, dict) and model.get("tavily_search_API_key"):
            model["tavily_search_API_key"] = KEEP_SENTINEL
        for platform in (out.get("platforms") or {}).values():
            if not isinstance(platform, dict):
                continue
            for secret_key in PLATFORM_SECRET_KEYS:
                if platform.get(secret_key):
                    platform[secret_key] = KEEP_SENTINEL
        sb = out.get("sand_box")
        if isinstance(sb, dict):
            if sb.get("api_key"):
                sb["api_key"] = KEEP_SENTINEL
            e2b = sb.get("e2b")
            if isinstance(e2b, dict) and e2b.get("api_key"):
                e2b["api_key"] = KEEP_SENTINEL
            for bconf in (sb.get("backends") or {}).values():
                if isinstance(bconf, dict) and bconf.get("api_key"):
                    bconf["api_key"] = KEEP_SENTINEL
    elif kind == "supplier":
        for item in out.get("api") or []:
            if isinstance(item, dict) and item.get("api_key"):
                item["api_key"] = [KEEP_SENTINEL] if isinstance(item["api_key"], list) else KEEP_SENTINEL
    elif kind == "mcp":
        for server in (out.get("mcpServers") or {}).values():
            if not isinstance(server, dict):
                continue
            for secret_map_key in ("env", "headers"):
                secret_map = server.get(secret_map_key)
                if isinstance(secret_map, dict):
                    for map_key, value in list(secret_map.items()):
                        if value:
                            secret_map[map_key] = KEEP_SENTINEL
    return out


def _restore_secret_field(
    target: Any,
    key: str,
    path_label: str,
    *fallback_sources: Any,
) -> None:
    if not isinstance(target, dict) or target.get(key) != KEEP_SENTINEL:
        return
    for src in fallback_sources:
        if isinstance(src, dict) and src.get(key):
            target[key] = src[key]
            return
    raise ApiError("config.missing_secret", f"{path_label} 是占位符但没有可还原的旧值，请填写真实密钥", 400)


def restore_secrets(kind: str, new: Dict[str, Any], old: Dict[str, Any]) -> None:
    """保存前就地将 ``__KEEP__`` 还原为磁盘旧值；无旧值可还原时抛 400"""
    if kind == "main":
        _restore_secret_field(new.get("web_panel"), "access_token", "web_panel.access_token", old.get("web_panel"))
        _restore_secret_field(new.get("database"), "password", "database.password", old.get("database"))
        _restore_secret_field(
            new.get("model"),
            "tavily_search_API_key",
            "model.tavily_search_API_key",
            old.get("model"),
        )
        platforms_old = old.get("platforms") or {}
        for name, platform in (new.get("platforms") or {}).items():
            if not isinstance(platform, dict):
                continue
            old_platform = platforms_old.get(name)
            for secret_key in PLATFORM_SECRET_KEYS:
                _restore_secret_field(platform, secret_key, f"platforms.{name}.{secret_key}", old_platform)
        sb_new, sb_old = new.get("sand_box"), old.get("sand_box")
        if isinstance(sb_new, dict):
            _restore_secret_field(sb_new, "api_key", "sand_box.api_key", sb_old)
            e2b_old = sb_old.get("e2b") if isinstance(sb_old, dict) else None
            _restore_secret_field(sb_new.get("e2b"), "api_key", "sand_box.e2b.api_key", e2b_old, sb_old)
            bks_old = (sb_old.get("backends") or {}) if isinstance(sb_old, dict) else {}
            for bname, bconf in (sb_new.get("backends") or {}).items():
                _restore_secret_field(bconf, "api_key", f"sand_box.backends.{bname}.api_key", bks_old.get(bname))
    elif kind == "supplier":
        old_keys = {
            item.get("name"): item.get("api_key")
            for item in old.get("api") or []
            if isinstance(item, dict) and item.get("name")
        }
        for item in new.get("api") or []:
            if not isinstance(item, dict):
                continue
            key = item.get("api_key")
            masked = key == KEEP_SENTINEL or (
                isinstance(key, list) and bool(key) and all(k == KEEP_SENTINEL for k in key)
            )
            if not masked:
                continue
            lookup_name = item.pop("__prev_name__", None) or item.get("name")
            previous = old_keys.get(item.get("name")) or old_keys.get(lookup_name)
            if not previous:
                raise ApiError(
                    "supplier.missing_secret",
                    f"供应商 {item.get('name')} 的 api_key 是占位符但没有可还原的旧值，请填写真实密钥",
                    400,
                )
            item["api_key"] = deepcopy(previous)
    elif kind == "mcp":
        old_servers = old.get("mcpServers") or {}
        for name, server in (new.get("mcpServers") or {}).items():
            if not isinstance(server, dict):
                continue
            lookup_name = server.pop("__prev_name__", None)
            old_server = old_servers.get(name)
            if not isinstance(old_server, dict) and isinstance(lookup_name, str) and lookup_name in old_servers:
                old_server = old_servers.get(lookup_name)
            for secret_map_key in ("env", "headers"):
                secret_map = server.get(secret_map_key)
                if not isinstance(secret_map, dict):
                    continue
                old_map = (
                    old_server.get(secret_map_key)
                    if isinstance(old_server, dict) and isinstance(old_server.get(secret_map_key), dict)
                    else {}
                )
                for map_key, value in list(secret_map.items()):
                    if value != KEEP_SENTINEL:
                        continue
                    if not old_map.get(map_key):
                        raise ApiError(
                            "mcp.missing_secret",
                            f"mcpServers.{name}.{secret_map_key}.{map_key} 是占位符但没有可还原的旧值，请填写真实值",
                            400,
                        )
                    secret_map[map_key] = old_map[map_key]


def _name_list(key: str, group: str, raw: Any, errors: List[str]) -> Tuple[List[str], bool]:
    if raw is None:
        return [], False
    if not isinstance(raw, list):
        errors.append(f"tool_presets.{key}.{group} 必须是列表")
        return [], False

    names: List[str] = []
    has_content = False
    for item in raw:
        if isinstance(item, str):
            names.append(item)
            has_content = True
        elif (
            isinstance(item, dict)
            and set(item.keys()) == {"mcp"}
            and isinstance(item["mcp"], list)
            and all(isinstance(s, str) for s in item["mcp"])
        ):
            if any(s.strip() for s in item["mcp"]):
                has_content = True
        else:
            errors.append(
                f'tool_presets.{key}.{group} 的元素必须是工具名字符串或 {{"mcp": ["服务名", ...]}}'
            )
            return [], False
    return names, has_content


def validate_tool_presets_dict(data: Dict[str, Any]) -> List[str]:
    """校验 ``data["tool_presets"]`` 结构（default 与 deferred 中的 tool_search 配对检查）"""
    presets = data.get("tool_presets")
    if presets is None:
        return []
    if not isinstance(presets, dict):
        return ["tool_presets 必须是对象"]

    errors: List[str] = []
    for key, value in presets.items():
        if value is None:
            continue
        if isinstance(value, list):
            value = {"default": value}
        elif not isinstance(value, dict):
            errors.append(f"tool_presets.{key} 必须是 null、列表或 {{default, deferred}} 对象")
            continue

        unknown = [group for group in value if group not in ("default", "deferred")]
        if unknown:
            errors.append(f"tool_presets.{key} 含未知分组: {', '.join(sorted(unknown))}")
        default_names, _ = _name_list(key, "default", value.get("default"), errors)
        _, has_deferred = _name_list(key, "deferred", value.get("deferred"), errors)
        if TOOL_SEARCH_NAME in default_names and not has_deferred:
            errors.append(f"tool_presets.{key}：default 含 tool_search 但 deferred 为空，没有可发现的内容")
        elif TOOL_SEARCH_NAME not in default_names and has_deferred:
            errors.append(f"tool_presets.{key}：配置了 deferred 但 default 缺少 tool_search，这些工具无法被模型发现")
    return errors
