"""M7.10 代码沙盒管理内置扩展"""

from __future__ import annotations

from pathlib import Path

from atribot.web_panel_v2.extensions import NavItem, PanelExtension

from .routes import router

extension = PanelExtension(
    id="sandbox",
    version="1.0.0",
    title="沙盒环境",
    description="管理代码执行沙盒多后端（Docker / Local / E2B）：状态监控、独立启停与重启、全局激活环境切换、工具同步及后台 Shell 任务管理",
    author="ATRI",
    nav=[NavItem(view="sandbox", title="沙盒环境", group="工具与环境", order=320)],
    router=router,
    static_dir=Path(__file__).resolve().parent / "static",
    entry="index.js",
)
