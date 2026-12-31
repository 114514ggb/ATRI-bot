"""M7.12 数据库控制台内置扩展（支持配置与扩展级双重只读保护及查询超时控制；高危扩展可按需禁用）"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field

from atribot.web_panel_v2.extensions import NavItem, PanelExtension

from .routes import router


class DatabaseConsoleSettings(BaseModel):
    force_readonly: bool = Field(
        default=False,
        title="强制只读查询模式（叠加 web_panel.db_console_readonly）",
    )
    query_timeout_seconds: int = Field(
        default=30,
        ge=1,
        le=120,
        title="单条 SQL 超时上限（秒）",
    )


extension = PanelExtension(
    id="database",
    version="1.0.0",
    title="数据库控制台",
    description="查看 PostgreSQL 连接池状态、浏览 public 表结构/索引/约束，并使用带超时与只读保护的 SQL 控制台执行查询",
    author="ATRI",
    nav=[NavItem(view="database", title="数据库控制台", group="数据", order=160)],
    router=router,
    static_dir=Path(__file__).resolve().parent / "static",
    entry="index.js",
    settings_schema=DatabaseConsoleSettings,
)
