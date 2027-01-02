"""M7.6 主配置（config.json）管理内置扩展"""

from __future__ import annotations

from pathlib import Path

from atribot.web_panel.extensions import NavItem, PanelExtension

from .routes import router

extension = PanelExtension(
    id="config",
    version="1.0.0",
    title="系统配置",
    description="基于 ConfigSchema 生成结构化表单，平台连接、模型端点、默认人设与情感配置提供可视化编辑器，支持密钥自动打码还原、备份回滚与配置段热重载",
    author="ATRI",
    nav=[NavItem(view="config", title="系统配置", group="对话与配置", order=220)],
    router=router,
    static_dir=Path(__file__).resolve().parent / "static",
    entry="index.js",
)
