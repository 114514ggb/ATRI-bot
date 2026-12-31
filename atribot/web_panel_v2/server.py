"""面板 v2 的 uvicorn 启停（由 BotFramework 调用）"""

from __future__ import annotations

import contextlib
import logging
import socket
from typing import Optional

import uvicorn

from .app import create_app

log = logging.getLogger("atri-bot.WebPanel")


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
