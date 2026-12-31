"""M7.13 在线多会话流式聊天内置扩展声明"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field

from atribot.web_panel_v2.extensions import ExtensionContext, NavItem, PanelExtension
from atribot.web_panel_v2.services import chat_service

from .routes import router


class ChatExtensionSettings(BaseModel):
    auto_collapse_reasoning: bool = Field(
        default=True,
        title="正文或工具输出开始后自动折叠思考过程",
    )
    render_latex_formulas: bool = Field(
        default=True,
        title="启用 LaTeX 数学公式渲染（codecogs 图片）",
    )


async def _on_load(ctx: ExtensionContext) -> None:
    chat_service.bind_hub(ctx._hub, task_spawner=ctx.create_task)
    ctx.data["hub_bound"] = True


async def _on_unload(ctx: ExtensionContext) -> None:
    if ctx.data.get("hub_bound"):
        chat_service.unbind_hub(ctx._hub, task_spawner=ctx.create_task)
        ctx.data["hub_bound"] = False
    await chat_service.registry.cancel_all_running()


extension = PanelExtension(
    id="chat",
    version="1.0.0",
    title="AI 聊天",
    description="SubAgentRunner 驱动的多会话流式对话，支持思考链与工具调用可视化、编辑回退重发、多模态附件上传与预览",
    author="ATRI",
    nav=[NavItem(view="chat", title="AI 聊天", group="对话与配置", order=200)],
    router=router,
    static_dir=Path(__file__).resolve().parent / "static",
    entry="index.js",
    settings_schema=ChatExtensionSettings,
    on_load=_on_load,
    on_unload=_on_unload,
)
