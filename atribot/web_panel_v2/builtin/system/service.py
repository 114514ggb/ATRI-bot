"""M7.14 系统控制业务层：运行环境信息快照与优雅关闭进程（Ctrl+C / SIGINT 语义，不提供无保护的硬重启）"""

from __future__ import annotations

import asyncio
import logging
import os
import platform
import signal
import sys
import time
from typing import Any, Dict

from atribot.core.service_container import container
from atribot.web_panel_v2.core import config_io

log = logging.getLogger("atri-bot.System")

_BOOT_MONO = time.monotonic()
STOP_TRIGGER_DELAY = 0.3


def get_system_info() -> Dict[str, Any]:
    uptime_sec = max(0, int(time.monotonic() - _BOOT_MONO))
    registered_services: list[str] = []
    try:
        svc_map = getattr(container, "_services", None)
        if isinstance(svc_map, dict):
            registered_services = sorted(svc_map.keys())
    except Exception:
        pass

    account = None
    try:
        acc = config_io.get_config().account
        if acc is not None:
            account = {"id": getattr(acc, "id", None), "name": getattr(acc, "name", None)}
    except Exception:
        pass

    return {
        "pid": os.getpid(),
        "python_version": sys.version.split()[0],
        "platform": platform.platform(),
        "system": sys.platform,
        "cwd": os.getcwd(),
        "panel_uptime_seconds": uptime_sec,
        "account": account,
        "service_count": len(registered_services),
        "services": registered_services,
    }


def _trigger_graceful_stop() -> None:
    log.info("收到管理面板 v2 的停止请求，以 Ctrl+C (SIGINT) 语义触发优雅关闭")
    signal.raise_signal(signal.SIGINT)


def schedule_graceful_stop(delay: float = STOP_TRIGGER_DELAY) -> Dict[str, Any]:
    loop = asyncio.get_running_loop()
    loop.call_later(max(0.05, float(delay)), _trigger_graceful_stop)
    return {"status": "stopping", "delay_seconds": delay}
