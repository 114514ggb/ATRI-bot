"""M6.2 面板扩展注册表：保存扩展状态、子应用引用与在途请求计数"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from enum import Enum
import hashlib
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from fastapi import FastAPI

from .spec import NavItem, PanelExtension

if TYPE_CHECKING:
    from .context import ExtensionContext


class ExtensionStatus(str, Enum):
    LOADED = "loaded"
    FAILED = "failed"
    DISABLED = "disabled"
    DRAINING = "draining"
    UNAVAILABLE = "unavailable"


class ExtensionOrigin(str, Enum):
    BUILTIN = "builtin"
    PLUGIN = "plugin"
    MANUAL = "manual"


def compute_asset_tag(version: str, *roots: Optional[Path]) -> str:
    """结合扩展版本号与静态/源码文件指纹生成防缓存标识 ``<version>+<hash8>``"""
    digest = hashlib.sha256(version.encode("utf-8"))
    files_hashed = 0
    for root in roots:
        if root is None or not root.exists():
            continue
        candidates = [root] if root.is_file() else sorted(p for p in root.rglob("*") if p.is_file())
        for file_path in candidates:
            if "__pycache__" in file_path.parts:
                continue
            try:
                rel = file_path.relative_to(root).as_posix() if root.is_dir() else file_path.name
                digest.update(rel.encode("utf-8"))
                digest.update(b"\0")
                digest.update(file_path.read_bytes())
                digest.update(b"\0")
                files_hashed += 1
            except OSError:
                continue
    if files_hashed == 0:
        return version
    return f"{version}+{digest.hexdigest()[:8]}"


@dataclass
class ExtensionRecord:
    """注册表中的单条扩展记录"""

    ext_id: str
    origin: ExtensionOrigin = ExtensionOrigin.MANUAL
    status: ExtensionStatus = ExtensionStatus.DISABLED
    spec: Optional[PanelExtension] = None
    sub_app: Optional[FastAPI] = None
    context: Optional["ExtensionContext"] = None
    module_name: str = ""
    source_dir: Optional[Path] = None
    asset_version: str = ""
    error: str = ""
    missing_services: List[str] = field(default_factory=list)
    _inflight: int = field(default=0, init=False, repr=False)
    _idle_event: Optional[asyncio.Event] = field(default=None, init=False, repr=False)

    @property
    def inflight(self) -> int:
        return self._inflight

    def acquire_request(self) -> bool:
        """进入在途请求：仅当状态为 ``LOADED`` 时允许通过"""
        if self.status != ExtensionStatus.LOADED:
            return False
        self._inflight += 1
        if self._idle_event is not None:
            self._idle_event.clear()
        return True

    def release_request(self) -> None:
        """结束在途请求；归零时唤醒等待排空的卸载协程"""
        if self._inflight > 0:
            self._inflight -= 1
        if self._inflight == 0 and self._idle_event is not None:
            self._idle_event.set()

    async def wait_drained(self, timeout: float = 5.0) -> bool:
        """等待在途请求全部结束；超时返回 ``False``"""
        if self._inflight <= 0:
            return True
        if self._idle_event is None:
            self._idle_event = asyncio.Event()
        if self._inflight <= 0:
            self._idle_event.set()
            return True
        self._idle_event.clear()
        try:
            await asyncio.wait_for(self._idle_event.wait(), timeout=max(0.0, timeout))
            return True
        except asyncio.TimeoutError:
            return self._inflight <= 0

    @property
    def entry_url(self) -> Optional[str]:
        if (
            self.status != ExtensionStatus.LOADED
            or self.spec is None
            or not self.spec.entry
            or self.spec.static_dir is None
        ):
            return None
        tag = self.asset_version or self.spec.version
        return f"/static/ext/{self.ext_id}/{tag}/{self.spec.entry}"

    def to_summary(self, *, enabled: Optional[bool] = None) -> Dict[str, Any]:
        """序列化为前端清单或管理页展示结构"""
        spec = self.spec
        nav_items: List[Dict[str, Any]] = []
        if spec is not None and self.status == ExtensionStatus.LOADED:
            nav_items = [
                {
                    "view": n.view,
                    "title": n.title,
                    "group": n.group,
                    "order": n.order,
                    "icon": n.icon or spec.icon,
                }
                for n in spec.nav
            ]
        effective_enabled = (
            self.status != ExtensionStatus.DISABLED if enabled is None else bool(enabled)
        )
        return {
            "id": self.ext_id,
            "title": spec.title if spec else self.ext_id,
            "version": spec.version if spec else "",
            "asset_version": self.asset_version,
            "origin": self.origin.value,
            "status": self.status.value,
            "enabled": effective_enabled,
            "description": spec.description if spec else "",
            "author": spec.author if spec else "",
            "icon": spec.icon if spec else "",
            "entry": self.entry_url,
            "nav": nav_items,
            "has_settings": bool(spec and spec.settings_schema is not None),
            "error": self.error,
            "missing_services": list(self.missing_services),
        }


class ExtensionRegistry:
    """扩展注册表：支持按 ID 增删查、原子替换与按状态筛选"""

    def __init__(self) -> None:
        self._records: Dict[str, ExtensionRecord] = {}

    def put(self, record: ExtensionRecord) -> ExtensionRecord:
        self._records[record.ext_id] = record
        return record

    def get(self, ext_id: str) -> Optional[ExtensionRecord]:
        return self._records.get(ext_id)

    def remove(self, ext_id: str) -> Optional[ExtensionRecord]:
        return self._records.pop(ext_id, None)

    def clear(self) -> None:
        self._records.clear()

    def __contains__(self, ext_id: str) -> bool:
        return ext_id in self._records

    def __len__(self) -> int:
        return len(self._records)

    def list_all(self) -> List[ExtensionRecord]:
        return [self._records[k] for k in sorted(self._records)]

    def list_by_status(self, status: ExtensionStatus) -> List[ExtensionRecord]:
        return [rec for rec in self.list_all() if rec.status == status]

    def mark_draining(self, ext_id: str) -> Optional[ExtensionRecord]:
        rec = self._records.get(ext_id)
        if rec is not None and rec.status == ExtensionStatus.LOADED:
            rec.status = ExtensionStatus.DRAINING
        return rec

    def collect_nav(self) -> List[Dict[str, Any]]:
        """汇总所有已加载扩展的导航项，按 ``(order, title)`` 排序"""
        items: List[tuple[NavItem, str, str]] = []
        for rec in self._records.values():
            if rec.status != ExtensionStatus.LOADED or rec.spec is None:
                continue
            for nav in rec.spec.nav:
                items.append((nav, rec.ext_id, rec.spec.icon))
        items.sort(key=lambda t: (t[0].order, t[0].title))
        return [
            {
                "ext_id": ext_id,
                "view": nav.view,
                "title": nav.title,
                "group": nav.group,
                "order": nav.order,
                "icon": nav.icon or fallback_icon,
            }
            for nav, ext_id, fallback_icon in items
        ]
