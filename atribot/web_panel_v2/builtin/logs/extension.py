"""M7.5 日志内置扩展（接管 ``/logs`` 路由：实时流 + 历史日志文件检索）"""

from __future__ import annotations

from pathlib import Path

from atribot.web_panel_v2.extensions import NavItem, PanelExtension

from .routes import router

extension = PanelExtension(
    id="logs",
    version="1.0.0",
    title="系统日志",
    description="实时订阅系统运行日志流，并支持按级别与关键字检索历史轮转日志文件",
    author="ATRI",
    nav=[NavItem(view="logs", title="日志", group="", order=50)],
    router=router,
    static_dir=Path(__file__).resolve().parent / "static",
    entry="index.js",
)
