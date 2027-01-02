"""日志主题：把根日志器的记录推到 ``logs`` 主题，订阅时先给最近的历史"""

from __future__ import annotations

import logging
import threading
from collections import deque
from datetime import datetime
from typing import Deque, List

from .security.redact import redact
from .stream import StreamHub

LOGS_TOPIC = "logs"
HISTORY_SIZE = 500

# 第三方库的 DEBUG/INFO（websockets 帧、心跳等）太吵，只收 WARNING 及以上
NOISY_LOGGERS = ("websockets.", "asyncio", "httpx", "httpcore", "urllib3", "aiohttp.", "uvicorn.access")


class StreamLogHandler(logging.Handler):
    def __init__(self, hub: StreamHub, history_size: int = HISTORY_SIZE) -> None:
        super().__init__(level=logging.DEBUG)
        self.hub = hub
        self._history: Deque[dict] = deque(maxlen=history_size)
        self._seq = 0
        self._seq_lock = threading.Lock()
        hub.set_snapshot(LOGS_TOPIC, self.history)

    def history(self) -> List[dict]:
        return list(self._history)

    def emit(self, record: logging.LogRecord) -> None:
        if record.levelno < logging.WARNING and record.name.startswith(NOISY_LOGGERS):
            return
        try:
            message = redact(record.getMessage())
            if record.exc_info:
                message += "\n" + redact(logging.Formatter().formatException(record.exc_info))
            now = datetime.fromtimestamp(record.created)
            with self._seq_lock:
                self._seq += 1
                item = {
                    "seq": self._seq,
                    "time": now.strftime("%H:%M:%S.") + f"{now.microsecond // 1000:03d}",
                    "level": record.levelname,
                    "name": record.name,
                    "message": message,
                }
                self._history.append(item)
            self.hub.publish(LOGS_TOPIC, item)
        except Exception:
            self.handleError(record)


def install_log_stream(hub: StreamHub) -> StreamLogHandler:
    """挂到根日志器（幂等，同一 hub 只挂一次）"""
    root = logging.getLogger()
    for handler in root.handlers:
        if isinstance(handler, StreamLogHandler) and handler.hub is hub:
            return handler
    handler = StreamLogHandler(hub)
    root.addHandler(handler)
    return handler


def uninstall_log_stream(handler: StreamLogHandler) -> None:
    logging.getLogger().removeHandler(handler)
