"""面板 v2 的 uvicorn 启停（由 BotFramework 调用）"""

from __future__ import annotations

import contextlib
import ipaddress
import logging
import socket
from typing import Optional

import uvicorn

from .app import create_app
from .core.security.redact import install_redaction

log = logging.getLogger("atri-bot.WebPanel")


def is_loopback(host: str) -> bool:
    if host.strip().lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def warn_if_exposed(host: str) -> bool:
    """监听非本机地址时告警（面板本身只提供 HTTP），返回是否告警"""
    if is_loopback(host):
        return False
    log.warning(
        "管理面板监听在 %s，且未启用 HTTPS，口令与会话密钥会以明文传输；"
        "请放在 HTTPS 反向代理之后，或改为仅监听 127.0.0.1",
        host,
    )
    return True


class PanelServer:
    def __init__(self, host: str, port: int) -> None:
        self.host = host
        self.port = port
        self._server: Optional[uvicorn.Server] = None

    async def start(self, sock: socket.socket) -> None:
        """在预绑定的 socket 上运行，直到 stop() 被调用"""
        cfg = uvicorn.Config(
            create_app(),
            host=self.host,
            port=self.port,
            log_level="warning",
            timeout_graceful_shutdown=3,
        )
        install_redaction()
        warn_if_exposed(self.host)
        server = uvicorn.Server(cfg)
        server.capture_signals = lambda: contextlib.nullcontext()
        self._server = server
        log.info("管理面板 v2 已就绪: http://%s:%d/", self.host, self.port)
        await server.serve(sockets=[sock])

    @property
    def running(self) -> bool:
        return self._server is not None and not self._server.should_exit

    def stop(self, force: bool = False) -> None:
        if self._server is None:
            return
        self._server.should_exit = True
        if force:
            self._server.force_exit = True
