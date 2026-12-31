"""M7.8 MCP 服务配置与启停管理内置扩展"""

from __future__ import annotations

from pathlib import Path

from atribot.web_panel_v2.extensions import NavItem, PanelExtension

from .routes import router

extension = PanelExtension(
    id="mcp",
    version="1.0.0",
    title="MCP 服务",
    description="管理 mcp_server.json（stdio 本地进程与 SSE/Streamable HTTP 远程服务），查看连接状态与工具数量，支持在线热启停",
    author="ATRI",
    nav=[NavItem(view="mcp", title="MCP 服务", group="工具与环境", order=310)],
    router=router,
    static_dir=Path(__file__).resolve().parent / "static",
    entry="index.js",
)
