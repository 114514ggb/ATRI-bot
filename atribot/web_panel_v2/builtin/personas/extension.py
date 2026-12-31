"""M7.2 人设管理内置扩展"""

from __future__ import annotations

from pathlib import Path

from atribot.web_panel_v2.extensions import NavItem, PanelExtension

from .routes import router

extension = PanelExtension(
    id="personas",
    version="1.0.0",
    title="人设管理",
    description="查看、在线编辑、新建、删除角色设定文件，并一键切换默认对话人设",
    author="ATRI",
    nav=[NavItem(view="personas", title="人设管理", group="对话与配置", order=210)],
    router=router,
    static_dir=Path(__file__).resolve().parent / "static",
    entry="index.js",
)
