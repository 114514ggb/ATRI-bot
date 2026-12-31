"""面板 v2 最小独立开发服务器（不依赖完整 Bot）

用法:
    uv run python -m atribot.web_panel_v2.dev
    # 打开 http://127.0.0.1:5125/ ，访问口令: dev-token（可用 ATRI_PANEL_TOKEN 覆盖）
"""

from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager
import logging
import os
from typing import AsyncIterator, Optional

from fastapi import FastAPI
import uvicorn

from .app import create_app
from .core.deps import PanelState
from .core.security.redact import install_redaction
from .server import warn_if_exposed

DEV_TOKEN = "dev-token"
log = logging.getLogger("atri-bot.WebPanel.Dev")


async def _fake_log_loop(interval: float = 4.0) -> None:
    """周期产出模拟日志，便于独立调试实时日志与组件"""
    samples = [
        (logging.INFO, "atri-bot.Dev", "心跳正常，模拟消息吞吐 12 msg/s"),
        (logging.INFO, "atri-bot.LLM", "模拟流式补全完成 tokens=184 latency=420ms"),
        (logging.WARNING, "atri-bot.Platform", "适配器重连延迟偏高 rtt=380ms"),
        (logging.ERROR, "atri-bot.ToolCalls", "模拟工具超时 tool=web_search timeout=5.0s"),
    ]
    idx = 0
    while True:
        level, name, msg = samples[idx % len(samples)]
        logging.getLogger(name).log(level, "%s (#%d)", msg, idx + 1)
        idx += 1
        await asyncio.sleep(interval)


def create_dev_app(
    token: Optional[str] = None,
    *,
    fake_logs: bool = True,
    delay_ms: int = 0,
) -> FastAPI:
    """创建独立开发模式下的 FastAPI 应用（可供测试直接调用）"""
    resolved_token = token or os.environ.get("ATRI_PANEL_TOKEN") or DEV_TOKEN
    state = PanelState(
        token_provider=lambda: resolved_token,
        ttl_hours_provider=lambda: 12.0,
        fail_delay=0.2,
    )
    app = create_app(state)

    if delay_ms > 0:
        @app.middleware("http")
        async def _dev_delay(request, call_next):
            if request.url.path.startswith("/api/"):
                await asyncio.sleep(delay_ms / 1000.0)
            return await call_next(request)

    base_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def _dev_lifespan(a: FastAPI) -> AsyncIterator[None]:
        async with base_lifespan(a):
            log.info("开发模式已启动（口令可在控制台查看）")
            task = asyncio.create_task(_fake_log_loop()) if fake_logs else None
            try:
                yield
            finally:
                if task is not None:
                    task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass

    app.router.lifespan_context = _dev_lifespan
    return app


def main(argv: Optional[list[str]] = None) -> None:
    os.environ.setdefault("ATRI_FILE_LOG", "0")

    parser = argparse.ArgumentParser(description="ATRI Web Panel v2 独立开发服务器")
    parser.add_argument("--host", default=os.environ.get("ATRI_WEB_PANEL_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("ATRI_WEB_PANEL_PORT", "5125")))
    parser.add_argument("--token", default=os.environ.get("ATRI_PANEL_TOKEN", DEV_TOKEN))
    parser.add_argument("--delay-ms", type=int, default=int(os.environ.get("ATRI_DEV_DELAY_MS", "0")))
    parser.add_argument("--no-fake-logs", action="store_true", help="关闭周期模拟日志")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s | %(message)s",
    )
    install_redaction()
    warn_if_exposed(args.host)

    app = create_dev_app(
        token=args.token,
        fake_logs=not args.no_fake_logs,
        delay_ms=args.delay_ms,
    )
    print(f"[web_panel_v2.dev] 地址: http://{args.host}:{args.port}/  访问口令: {args.token}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
