"""日志脱敏：屏蔽口令、会话密钥与 Authorization 头"""

from __future__ import annotations

import logging
import re

MASK = "***"

_KEYS = r"(?:access_token|token|password|passwd|secret|api_key|authorization|sec-websocket-protocol)"

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Authorization: Bearer xxx / Basic xxx
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=\-]+"), rf"\1 {MASK}"),
    # "token": "xxx" / 'password': 'xxx'
    (re.compile(rf"(?i)([\"']{_KEYS}[\"']\s*:\s*)([\"'])(?:\\.|(?!\2).)*\2"), rf"\1\2{MASK}\2"),
    # token=xxx / password: xxx / Authorization: xxx（查询串、头、键值）
    (re.compile(rf"(?i)\b({_KEYS})(\s*[=:]\s*)(?![\"'])[^\s&,;\"']+"), rf"\1\2{MASK}"),
)


def redact(text: str) -> str:
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text


class RedactFilter(logging.Filter):
    """把格式化后的消息脱敏后写回记录，异常堆栈同样处理"""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        cleaned = redact(message)
        if cleaned != message:
            record.msg = cleaned
            record.args = None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        return True


PANEL_LOGGERS = ("atri-bot.WebPanel", "uvicorn", "uvicorn.error", "uvicorn.access")


def install_redaction(names: tuple[str, ...] = PANEL_LOGGERS) -> None:
    """给面板相关日志器挂上脱敏过滤器（幂等）"""
    for name in names:
        logger = logging.getLogger(name)
        if not any(isinstance(f, RedactFilter) for f in logger.filters):
            logger.addFilter(RedactFilter())
