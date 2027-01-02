"""M6.9 面板扩展启用状态与设置持久化

规则：
- ``builtin`` 扩展默认启用（``enabled = True``）；
- 第三方扩展（``plugin`` / ``manual``）未显式配置时**默认禁用**（``enabled = False``），
  需在管理页或配置 ``web_panel.extensions.<id>.enabled = true`` 显式开启后才加载；
- 若全局容器已注册 ``atriConfig`` 且存在可写配置文件，则将 ``enabled`` 与 ``settings``
  写回 ``config.json`` 的 ``web_panel.extensions.<id>`` 并同步内存态；
  独立测试/无容器环境下自动使用内存态存储。
"""

from __future__ import annotations

from copy import deepcopy
import json
import logging
from pathlib import Path
import threading
from typing import Any, Dict, Optional, Protocol

from .registry import ExtensionOrigin

log = logging.getLogger("atri-bot.WebPanel.ExtState")
_FILE_MUTATE_LOCK = threading.Lock()


class ExtensionStateBackend(Protocol):
    """扩展启用状态与设置的持久化后端协议"""

    def get_entry(self, ext_id: str) -> Optional[Dict[str, Any]]: ...

    def set_enabled(self, ext_id: str, enabled: bool) -> None: ...

    def get_settings(self, ext_id: str) -> Optional[Dict[str, Any]]: ...

    def set_settings(self, ext_id: str, settings: Dict[str, Any]) -> None: ...


class MemoryExtensionStateBackend:
    """纯内存扩展状态存储（用于单测或独立 dev 模式）"""

    def __init__(self, initial: Optional[Dict[str, Dict[str, Any]]] = None) -> None:
        self._data: Dict[str, Dict[str, Any]] = deepcopy(initial) if initial else {}

    def snapshot(self) -> Dict[str, Dict[str, Any]]:
        return deepcopy(self._data)

    def get_entry(self, ext_id: str) -> Optional[Dict[str, Any]]:
        entry = self._data.get(ext_id)
        return deepcopy(entry) if isinstance(entry, dict) else None

    def set_enabled(self, ext_id: str, enabled: bool) -> None:
        entry = self._data.setdefault(ext_id, {})
        entry["enabled"] = bool(enabled)

    def get_settings(self, ext_id: str) -> Optional[Dict[str, Any]]:
        entry = self._data.get(ext_id)
        if not isinstance(entry, dict):
            return None
        raw = entry.get("settings")
        return deepcopy(raw) if isinstance(raw, dict) else None

    def set_settings(self, ext_id: str, settings: Dict[str, Any]) -> None:
        entry = self._data.setdefault(ext_id, {})
        entry["settings"] = deepcopy(settings)


class ConfigExtensionStateBackend:
    """基于 ``atriConfig``（``web_panel.extensions``）的持久化存储

    当全局容器未注册 ``atriConfig`` 时自动回退到内部内存字典；
    当 ``persist_to_disk=True`` 时同步原子更新 ``config.config_file_path`` 中的 ``web_panel.extensions``。
    """

    def __init__(self, *, persist_to_disk: bool = True, config_file: Optional[Path] = None) -> None:
        self._persist_to_disk = persist_to_disk
        self._override_file = Path(config_file) if config_file is not None else None
        self._fallback = MemoryExtensionStateBackend()

    @staticmethod
    def _resolve_config() -> Any:
        from atribot.core.atri_config import atriConfig
        from atribot.core.service_container import container

        try:
            return container.get_by_type(atriConfig)
        except Exception:
            return None

    def _read_map(self) -> Optional[Dict[str, Any]]:
        if self._override_file is not None:
            if not self._override_file.is_file():
                return {}
            try:
                raw = json.loads(self._override_file.read_text(encoding="utf-8"))
                wp = raw.get("web_panel") if isinstance(raw, dict) else None
                exts = wp.get("extensions") if isinstance(wp, dict) else None
                return dict(exts) if isinstance(exts, dict) else {}
            except Exception as exc:
                log.warning("读取扩展状态文件失败 %s: %s", self._override_file, exc)
                return {}

        cfg = self._resolve_config()
        if cfg is None:
            return None
        exts = cfg.web_panel.extensions
        return dict(exts) if isinstance(exts, dict) else {}

    def _mutate(self, ext_id: str, mutator) -> None:
        if self._override_file is not None:
            self._mutate_file(self._override_file, ext_id, mutator)
            return

        cfg = self._resolve_config()
        if cfg is None:
            entry = self._fallback.get_entry(ext_id) or {}
            mutator(entry)
            if "enabled" in entry:
                self._fallback.set_enabled(ext_id, bool(entry["enabled"]))
            if isinstance(entry.get("settings"), dict):
                self._fallback.set_settings(ext_id, entry["settings"])
            return

        # 1. 更新内存中的 atriConfig
        from atribot.core.atri_config import ConfigObject

        wp_raw = cfg._raw_config.setdefault("web_panel", {})
        exts_raw = wp_raw.setdefault("extensions", {})
        if not isinstance(exts_raw, dict):
            exts_raw = {}
            wp_raw["extensions"] = exts_raw
        target = dict(exts_raw.get(ext_id)) if isinstance(exts_raw.get(ext_id), dict) else {}
        mutator(target)
        exts_raw[ext_id] = deepcopy(target)
        cfg.web_panel.extensions[ext_id] = ConfigObject(deepcopy(target))

        # 2. 落盘到 config.json（仅改 web_panel.extensions.<ext_id>，不动其他字段）
        if self._persist_to_disk:
            self._mutate_file(cfg.config_file_path, ext_id, mutator)

    @staticmethod
    def _mutate_file(path: Path, ext_id: str, mutator) -> None:
        with _FILE_MUTATE_LOCK:
            try:
                if path.is_file():
                    doc = json.loads(path.read_text(encoding="utf-8"))
                    if not isinstance(doc, dict):
                        doc = {}
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    doc = {}
                wp = doc.get("web_panel")
                if not isinstance(wp, dict):
                    wp = {}
                    doc["web_panel"] = wp
                exts = wp.get("extensions")
                if not isinstance(exts, dict):
                    exts = {}
                    wp["extensions"] = exts
                entry = dict(exts.get(ext_id)) if isinstance(exts.get(ext_id), dict) else {}
                mutator(entry)
                exts[ext_id] = entry

                tmp_path = path.with_suffix(f"{path.suffix}.tmp")
                tmp_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                tmp_path.replace(path)
            except Exception as exc:
                log.warning("写回扩展持久化状态失败 (%s): %s", path, exc)

    def get_entry(self, ext_id: str) -> Optional[Dict[str, Any]]:
        mapping = self._read_map()
        if mapping is None:
            return self._fallback.get_entry(ext_id)
        entry = mapping.get(ext_id)
        return deepcopy(entry) if isinstance(entry, dict) else None

    def set_enabled(self, ext_id: str, enabled: bool) -> None:
        def _apply(entry: Dict[str, Any]) -> None:
            entry["enabled"] = bool(enabled)

        self._mutate(ext_id, _apply)

    def get_settings(self, ext_id: str) -> Optional[Dict[str, Any]]:
        entry = self.get_entry(ext_id)
        if not isinstance(entry, dict):
            return None
        raw = entry.get("settings")
        return deepcopy(raw) if isinstance(raw, dict) else None

    def set_settings(self, ext_id: str, settings: Dict[str, Any]) -> None:
        clean = deepcopy(settings)

        def _apply(entry: Dict[str, Any]) -> None:
            entry["settings"] = clean

        self._mutate(ext_id, _apply)


def default_enabled_for_origin(origin: ExtensionOrigin) -> bool:
    """未配置时的默认启用策略：builtin 默认启用，第三方（plugin / manual）默认禁用"""
    return origin == ExtensionOrigin.BUILTIN


def resolve_extension_enabled(
    backend: ExtensionStateBackend,
    ext_id: str,
    origin: ExtensionOrigin,
) -> bool:
    """结合持久化配置与来源默认策略判定扩展是否启用"""
    entry = backend.get_entry(ext_id)
    if isinstance(entry, dict) and isinstance(entry.get("enabled"), bool):
        return entry["enabled"]
    return default_enabled_for_origin(origin)
