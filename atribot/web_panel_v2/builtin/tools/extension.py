"""M7.9 LLM 工具清单、在线测试与预设编辑内置扩展"""

from __future__ import annotations

from pathlib import Path

from atribot.web_panel_v2.extensions import NavItem, PanelExtension

from .routes import router

extension = PanelExtension(
    id="tools",
    version="1.0.0",
    title="函数工具",
    description="浏览本地与 MCP 工具清单，基于参数 Schema 自动生成表单在线测试调用，并可视化编辑各场景工具预设（default / deferred）",
    author="ATRI",
    nav=[NavItem(view="tools", title="函数工具", group="工具与环境", order=300)],
    router=router,
    static_dir=Path(__file__).resolve().parent / "static",
    entry="index.js",
)
