"""M7.11 WebSocket 交互终端内置扩展（宿主机 Shell 与多沙盒环境终端合一；高危扩展可在扩展管理页一键禁用）"""

from __future__ import annotations

from pathlib import Path

from atribot.web_panel_v2.extensions import NavItem, PanelExtension

from .routes import router

extension = PanelExtension(
    id="terminal",
    version="1.0.0",
    title="命令终端",
    description="基于 WebSocket 子协议鉴权的交互终端，支持在宿主机或指定沙盒环境中流式执行命令、工作目录持久追踪、Tab 路径/命令补全与安全审计日志",
    author="ATRI",
    nav=[NavItem(view="terminal", title="命令终端", group="工具与环境", order=330)],
    router=router,
    static_dir=Path(__file__).resolve().parent / "static",
    entry="index.js",
)
