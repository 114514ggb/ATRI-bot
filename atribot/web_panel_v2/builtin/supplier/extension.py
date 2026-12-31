"""M7.7 LLM 供应商配置内置扩展"""

from __future__ import annotations

from pathlib import Path

from atribot.web_panel_v2.extensions import NavItem, PanelExtension

from .routes import router

extension = PanelExtension(
    id="supplier",
    version="1.0.0",
    title="模型供应商",
    description="管理 supplier_config.json 中的 LLM 供应商、API Key 号池、请求头/扩展请求体与多模态模型能力声明",
    author="ATRI",
    nav=[NavItem(view="supplier", title="模型供应商", group="对话与配置", order=230)],
    router=router,
    static_dir=Path(__file__).resolve().parent / "static",
    entry="index.js",
)
