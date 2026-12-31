"""M7.1 仪表盘内置扩展（接管首页 ``/`` 概览视图）"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field

from atribot.web_panel_v2.extensions import NavItem, PanelExtension

from .routes import router


class DashboardSettings(BaseModel):
    auto_refresh_seconds: int = Field(
        default=15,
        ge=0,
        le=300,
        title="自动刷新间隔（秒，0 为关闭）",
    )
    default_token_days: int = Field(
        default=7,
        ge=1,
        le=30,
        title="Token 趋势默认统计天数",
    )


extension = PanelExtension(
    id="dashboard",
    version="1.0.0",
    title="运行概览",
    description="展示机器人账号、适配器连接、核心模块状态、数据库统计与近期 Token 消耗趋势",
    author="ATRI",
    nav=[NavItem(view="home", title="概览", group="", order=0)],
    router=router,
    static_dir=Path(__file__).resolve().parent / "static",
    entry="index.js",
    settings_schema=DashboardSettings,
)
