"""M6.15 面板扩展标准模板

复制本目录并改名为你的扩展 ID（仅小写字母/数字/下划线/连字符，且不以 ``_`` 开头），
再将下方 ``EXT_ID`` 改为相同的目录名即可被加载器自动识别（也可放在 ``config.file_path.plugins`` 下，
或在管理页点击「启用」后加载）。
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from atribot.web_panel_v2.core.response import ok
from atribot.web_panel_v2.extensions import (
    ExtensionContext,
    NavItem,
    PanelExtension,
    get_ext_context,
)

# 复制目录后改成与目录名一致的扩展 ID
EXT_ID = Path(__file__).resolve().parent.name.lstrip("_") or "hello_ext"


class TemplateSettings(BaseModel):
    greeting: str = Field(default="你好，ATRI！", min_length=1, max_length=80, title="问候语")
    refresh_seconds: int = Field(default=30, ge=5, le=600, title="刷新间隔（秒）")
    verbose: bool = Field(default=False, title="显示调试信息")


router = APIRouter()


@router.get("/hello")
async def get_hello(ctx: ExtensionContext = Depends(get_ext_context)) -> dict:
    calls = int(ctx.data.get("calls", 0)) + 1
    ctx.data["calls"] = calls
    return ok(
        {
            "ext_id": ctx.ext_id,
            "greeting": ctx.settings.get("greeting", "你好，ATRI！"),
            "refresh_seconds": ctx.settings.get("refresh_seconds", 30),
            "verbose": bool(ctx.settings.get("verbose", False)),
            "calls": calls,
        }
    )


def create_extension(ext_id: str = EXT_ID) -> PanelExtension:
    return PanelExtension(
        id=ext_id,
        version="1.0.0",
        title="示例扩展",
        description="最小面板扩展模板：包含后端接口、前端视图与 JSON Schema 设置表单",
        author="ATRI",
        nav=[NavItem(view=ext_id, title="示例扩展", group="扩展", order=200)],
        router=router,
        static_dir=Path(__file__).resolve().parent / "static",
        entry="index.js",
        settings_schema=TemplateSettings,
    )


extension = create_extension()
