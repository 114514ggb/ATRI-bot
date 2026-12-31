"""M7.4 数据浏览内置扩展（群聊 / 用户 / 消息记录 / 指令列表四个页面）"""

from __future__ import annotations

from pathlib import Path

from atribot.web_panel_v2.extensions import NavItem, PanelExtension

from .routes import router

extension = PanelExtension(
    id="data",
    version="1.0.0",
    title="数据浏览",
    description="游标分页浏览群列表、用户列表与权限、历史消息记录及已注册的指令清单",
    author="ATRI",
    nav=[
        NavItem(view="data-groups", title="群聊列表", group="数据", order=120),
        NavItem(view="data-users", title="用户与权限", group="数据", order=130),
        NavItem(view="data-messages", title="消息记录", group="数据", order=140),
        NavItem(view="data-commands", title="指令列表", group="数据", order=150),
    ],
    router=router,
    static_dir=Path(__file__).resolve().parent / "static",
    entry="index.js",
)
