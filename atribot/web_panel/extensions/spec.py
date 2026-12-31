"""M6.1 面板扩展 Manifest 定义（PanelExtension / NavItem / api_version）"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Dict, List, Optional, Type, Union

from fastapi import APIRouter
from pydantic import BaseModel

if TYPE_CHECKING:
    from .context import ExtensionContext

PANEL_API_VERSION = "1"
"""当前宿主支持的扩展协议版本"""

_EXT_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_\-]{0,63}$")
_VIEW_ID_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_\-/]{0,63}$")
_VERSION_PATTERN = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._+\-]{0,63}$")

LifecycleHook = Callable[["ExtensionContext"], Union[None, Awaitable[None]]]
SettingsSchemaType = Union[Type[BaseModel], Dict[str, Any]]


class ExtensionSpecError(ValueError):
    """扩展 Manifest 声明不合法或协议版本不兼容"""


@dataclass(slots=True)
class NavItem:
    """扩展在左侧导航栏注册的一个入口"""

    view: str
    """前端路由视图标识（例如 ``memory`` 对应 ``#/memory``）"""
    title: str
    """导航显示标题"""
    group: str = ""
    """所属分组标题（留空归入默认组）"""
    order: int = 100
    """组内排序权重，越小越靠前"""
    icon: str = ""
    """图标标识（可选）"""

    def __post_init__(self) -> None:
        if not isinstance(self.view, str) or not _VIEW_ID_PATTERN.match(self.view.strip("/")):
            raise ExtensionSpecError(f"NavItem.view 非法: {self.view!r}")
        self.view = self.view.strip("/")
        if not isinstance(self.title, str) or not self.title.strip():
            raise ExtensionSpecError("NavItem.title 不能为空")
        self.title = self.title.strip()


@dataclass(slots=True)
class PanelExtension:
    """面板扩展声明（builtin 与第三方插件共用同一结构）"""

    id: str
    """全局唯一扩展 ID（小写字母开头，仅含小写字母/数字/下划线/连字符）"""
    version: str
    """扩展版本号（例如 ``1.0.0``）"""
    title: str
    """扩展名称"""
    api_version: str = PANEL_API_VERSION
    """目标面板协议版本，与 PANEL_API_VERSION 不一致时拒绝加载"""
    description: str = ""
    author: str = ""
    icon: str = ""
    nav: List[NavItem] = field(default_factory=list)
    router: Optional[APIRouter] = None
    """挂载到 ``/api/v1/ext/{id}`` 的路由"""
    static_dir: Optional[Path] = None
    """前端静态资源根目录"""
    entry: str = ""
    """前端 ES module 入口相对路径（相对于 ``static_dir``，如 ``index.js``）"""
    public_dirs: List[str] = field(default_factory=list)
    """``static_dir`` 下免登录公开访问的子目录名或相对前缀（如 ``["public", "images"]``）"""
    requires_services: List[Union[str, type]] = field(default_factory=list)
    """依赖的容器服务名或类型；缺失时标记为 ``unavailable``"""
    settings_schema: Optional[SettingsSchemaType] = None
    """扩展设置模型（Pydantic BaseModel 子类或 JSON Schema 字典）"""
    on_load: Optional[LifecycleHook] = None
    on_unload: Optional[LifecycleHook] = None

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not _EXT_ID_PATTERN.match(self.id):
            raise ExtensionSpecError(
                f"扩展 id 非法: {self.id!r}（须以小写字母开头，仅含 a-z / 0-9 / _ / -）"
            )
        if not isinstance(self.version, str) or not _VERSION_PATTERN.match(self.version):
            raise ExtensionSpecError(f"扩展 '{self.id}' 的 version 非法: {self.version!r}")
        if not isinstance(self.title, str) or not self.title.strip():
            raise ExtensionSpecError(f"扩展 '{self.id}' 的 title 不能为空")
        self.title = self.title.strip()
        if not isinstance(self.api_version, str) or not self.api_version.strip():
            raise ExtensionSpecError(f"扩展 '{self.id}' 的 api_version 不能为空")

        if self.router is not None and not isinstance(self.router, APIRouter):
            raise ExtensionSpecError(f"扩展 '{self.id}' 的 router 必须是 FastAPI APIRouter")

        if self.static_dir is not None:
            self.static_dir = Path(self.static_dir)

        if self.entry:
            clean_entry = self.entry.lstrip("/\\").replace("\\", "/")
            parts = Path(clean_entry).parts
            if not clean_entry or ".." in parts:
                raise ExtensionSpecError(f"扩展 '{self.id}' 的 entry 路径非法: {self.entry!r}")
            if self.static_dir is None:
                raise ExtensionSpecError(f"扩展 '{self.id}' 声明了 entry 但未提供 static_dir")
            self.entry = clean_entry

        normalized_public: List[str] = []
        for item in self.public_dirs:
            rel = str(item).strip().strip("/\\").replace("\\", "/")
            if not rel or ".." in Path(rel).parts:
                raise ExtensionSpecError(f"扩展 '{self.id}' 的 public_dirs 项非法: {item!r}")
            normalized_public.append(rel)
        self.public_dirs = normalized_public

        for item in self.nav:
            if not isinstance(item, NavItem):
                raise ExtensionSpecError(f"扩展 '{self.id}' 的 nav 元素必须是 NavItem")

        if self.settings_schema is not None:
            is_model = isinstance(self.settings_schema, type) and issubclass(
                self.settings_schema, BaseModel
            )
            if not is_model and not isinstance(self.settings_schema, dict):
                raise ExtensionSpecError(
                    f"扩展 '{self.id}' 的 settings_schema 必须是 Pydantic BaseModel 子类或 dict"
                )

    def check_api_version(self, supported: str = PANEL_API_VERSION) -> None:
        """检查扩展 api_version 是否与宿主兼容"""
        if self.api_version != supported:
            raise ExtensionSpecError(
                f"扩展 '{self.id}' 的 api_version={self.api_version!r} 与当前面板版本 {supported!r} 不匹配"
            )

    def settings_json_schema(self) -> Optional[Dict[str, Any]]:
        """导出供前端 ``atri-form`` 使用的 JSON Schema"""
        if self.settings_schema is None:
            return None
        if isinstance(self.settings_schema, dict):
            return dict(self.settings_schema)
        return self.settings_schema.model_json_schema()
