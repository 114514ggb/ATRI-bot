"""M7.2 人设管理业务层（列表、读取、保存并备份 .bak、新建、删除、切换默认并热刷新 ChatManager）"""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import re
import shutil
from typing import Any, Dict, List, Optional

from atribot.core.service_container import container
from atribot.web_panel_v2.core.errors import ApiError

_PERSONA_KEY_RE = re.compile(r"^[\w\u4e00-\u9fff\-. ]+$")


def _get_config() -> Any:
    from atribot.core.atri_config import atriConfig

    try:
        return container.get_by_type(atriConfig)
    except Exception as exc:
        raise ApiError("personas.unavailable", "配置服务未初始化，暂无法访问人设目录", 503) from exc


def _get_chat_manager() -> Optional[Any]:
    from atribot.core.cache.management_chat_example import ChatManager

    try:
        return container.get_by_type(ChatManager)
    except Exception:
        return None


def _backup_file(path: Path) -> Path:
    backup = path.with_suffix(path.suffix + ".bak")
    if path.exists():
        shutil.copy2(path, backup)
    return backup


def persona_folder() -> Path:
    cfg = _get_config()
    return Path(cfg.file_path.chat_manager).resolve()


def resolve_persona_path(key: str) -> Path:
    clean = (key or "").strip()
    if not clean or clean != key or not _PERSONA_KEY_RE.match(clean) or clean.startswith("."):
        raise ApiError(
            "personas.invalid_key",
            "人设名称不合法（仅允许中文、字母、数字、-_. 和中间空格，且不能以 . 开头）",
            400,
        )
    folder = persona_folder()
    target = (folder / f"{clean}.txt").resolve()
    try:
        target.relative_to(folder)
    except ValueError as exc:
        raise ApiError("personas.invalid_key", "非法的人设路径", 400) from exc
    if target.parent != folder:
        raise ApiError("personas.invalid_key", "非法的人设名称", 400)
    return target


def default_persona_key() -> str:
    cfg = _get_config()
    raw = getattr(cfg, "_raw_config", None) or {}
    return str(((raw.get("ai_chat") or {}).get("playRole")) or "none")


def _refresh_chat_manager() -> Optional[Any]:
    manager = _get_chat_manager()
    if manager is not None and hasattr(manager, "anew_character_settings"):
        manager.anew_character_settings()
    return manager


def list_personas() -> Dict[str, Any]:
    folder = persona_folder()
    default_role = default_persona_key()
    items: List[Dict[str, Any]] = []
    if folder.is_dir():
        for file in sorted(folder.glob("*.txt"), key=lambda p: p.name.casefold()):
            key = file.stem
            try:
                st = file.stat()
                size = int(st.st_size)
                mtime = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")
            except OSError:
                size = 0
                mtime = ""
            items.append(
                {
                    "key": key,
                    "size": size,
                    "mtime": mtime,
                    "is_default": key == default_role,
                }
            )
    return {"items": items, "default": default_role}


def get_persona(key: str) -> Dict[str, Any]:
    path = resolve_persona_path(key)
    if not path.is_file():
        raise ApiError("personas.not_found", f"人设 '{key}' 不存在", 404)
    return {
        "key": key,
        "content": path.read_text(encoding="utf-8"),
        "is_default": key == default_persona_key(),
    }


def create_persona(key: str, content: str = "") -> Dict[str, Any]:
    path = resolve_persona_path(key)
    if path.exists():
        raise ApiError("personas.conflict", f"人设 '{key}' 已存在", 409)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    _refresh_chat_manager()
    return {"key": key, "created": True}


def save_persona(key: str, content: str) -> Dict[str, Any]:
    path = resolve_persona_path(key)
    if not path.is_file():
        raise ApiError("personas.not_found", f"人设 '{key}' 不存在", 404)
    _backup_file(path)
    path.write_text(content, encoding="utf-8")
    manager = _refresh_chat_manager()
    play_roles = getattr(manager, "play_role_list", None)
    refreshed = bool(manager is not None and isinstance(play_roles, dict) and key in play_roles)
    return {"key": key, "refreshed": refreshed}


def delete_persona(key: str) -> Dict[str, Any]:
    path = resolve_persona_path(key)
    if key == default_persona_key():
        raise ApiError(
            "personas.is_default",
            f"'{key}' 是当前默认人设，请先切换默认人设后再删除",
            409,
        )
    if not path.is_file():
        raise ApiError("personas.not_found", f"人设 '{key}' 不存在", 404)
    _backup_file(path)
    path.unlink()
    _refresh_chat_manager()
    return {"key": key, "deleted": True}


def set_default_persona(key: str) -> Dict[str, Any]:
    path = resolve_persona_path(key)
    if not path.is_file():
        raise ApiError("personas.not_found", f"人设 '{key}' 不存在", 404)

    cfg = _get_config()
    raw = cfg._raw_config
    raw.setdefault("ai_chat", {})["playRole"] = key

    config_path = getattr(cfg, "config_file_path", None)
    if config_path:
        cfg_file = Path(config_path)
        if cfg_file.parent.exists():
            _backup_file(cfg_file)
            cfg_file.write_text(json.dumps(raw, ensure_ascii=False, indent=4), encoding="utf-8")

    if hasattr(cfg, "ai_chat"):
        try:
            cfg.ai_chat.playRole = key
        except Exception:
            pass

    manager = _get_chat_manager()
    if manager is not None:
        manager.default_play_role = key
        lifecycle = getattr(manager, "lifecycle_manager", None)
        if lifecycle is not None:
            lifecycle.default_play_role = key

    return {"default": key}
