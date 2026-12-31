"""M6.16 内置扩展管理页（builtin ``extensions``）

通过同一套 ``ExtensionLoader`` 加载上线，在左侧导航「系统 -> 扩展管理」提供：
- 已发现的全部内置与第三方扩展列表、来源、协议版本与运行状态
- 启用 / 禁用 / 热重载操作
- 带 ``settings_schema`` 的扩展在线设置抽屉（``atri-form`` 自动渲染）
"""

from __future__ import annotations

from pathlib import Path

from atribot.web_panel_v2.extensions import NavItem, PanelExtension

extension = PanelExtension(
    id="extensions",
    version="1.0.0",
    title="扩展管理",
    description="查看面板扩展运行状态，启用、禁用、热重载或配置扩展参数",
    author="ATRI",
    nav=[NavItem(view="extensions", title="扩展管理", group="系统", order=850)],
    static_dir=Path(__file__).resolve().parent / "static",
    entry="index.js",
)
