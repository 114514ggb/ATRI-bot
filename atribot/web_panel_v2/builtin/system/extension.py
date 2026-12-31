"""M7.14 系统控制内置扩展（运行进程信息与优雅关闭 Bot 进程）"""

from __future__ import annotations

from pathlib import Path

from atribot.web_panel_v2.extensions import NavItem, PanelExtension

from .routes import router

extension = PanelExtension(
    id="system",
    version="1.0.0",
    title="系统控制",
    description="查看当前 Python 进程、已注册容器服务与运行环境信息，并提供 Ctrl+C 语义的优雅关闭入口",
    author="ATRI",
    nav=[NavItem(view="system", title="系统控制", group="系统", order=860)],
    router=router,
    static_dir=Path(__file__).resolve().parent / "static",
    entry="index.js",
)
