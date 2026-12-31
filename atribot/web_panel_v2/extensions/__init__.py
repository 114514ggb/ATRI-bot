"""面板扩展热插拔系统（Manifest、注册表、上下文、加载器、API 分发与静态资源）"""

from .assets import ExtensionAssetsMiddleware, resolve_safe_asset
from .context import ExtensionContext, ExtensionSettings
from .dispatcher import ExtensionDispatcherApp, build_extension_sub_app, get_ext_context
from .loader import DiscoveredExtension, ExtensionLoader
from .registry import (
    ExtensionOrigin,
    ExtensionRecord,
    ExtensionRegistry,
    ExtensionStatus,
    compute_asset_tag,
)
from .spec import PANEL_API_VERSION, ExtensionSpecError, NavItem, PanelExtension
from .state_store import (
    ConfigExtensionStateBackend,
    ExtensionStateBackend,
    MemoryExtensionStateBackend,
    default_enabled_for_origin,
    resolve_extension_enabled,
)

__all__ = [
    "PANEL_API_VERSION",
    "ConfigExtensionStateBackend",
    "DiscoveredExtension",
    "ExtensionAssetsMiddleware",
    "ExtensionContext",
    "ExtensionDispatcherApp",
    "ExtensionLoader",
    "ExtensionOrigin",
    "ExtensionRecord",
    "ExtensionRegistry",
    "ExtensionSettings",
    "ExtensionSpecError",
    "ExtensionStateBackend",
    "ExtensionStatus",
    "MemoryExtensionStateBackend",
    "NavItem",
    "PanelExtension",
    "build_extension_sub_app",
    "compute_asset_tag",
    "default_enabled_for_origin",
    "get_ext_context",
    "resolve_extension_enabled",
    "resolve_safe_asset",
]
