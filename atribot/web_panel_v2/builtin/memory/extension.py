"""M7.3 长期记忆管理内置扩展"""

from __future__ import annotations

from pathlib import Path

from atribot.web_panel_v2.extensions import NavItem, PanelExtension

from .routes import router

extension = PanelExtension(
    id="memory",
    version="1.0.0",
    title="长期记忆",
    description="游标分页浏览、搜索、编辑、批量删除向量记忆，并支持提交后台记忆聚类整理任务",
    author="ATRI",
    nav=[NavItem(view="memory", title="长期记忆", group="数据", order=110)],
    router=router,
    static_dir=Path(__file__).resolve().parent / "static",
    entry="index.js",
)
