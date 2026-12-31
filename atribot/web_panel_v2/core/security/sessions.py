"""会话密钥存储（内存态）：表内只存 SHA-256 摘要，重启即全部失效"""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from typing import Callable, Dict, Optional

DEFAULT_MAX_SESSIONS = 100


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class SessionStore:
    def __init__(
        self,
        max_sessions: int = DEFAULT_MAX_SESSIONS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_sessions = max_sessions
        self._clock = clock
        self._lock = threading.Lock()
        self._sessions: Dict[str, float] = {}
        """摘要 → 到期时间（clock 秒）"""

    def _purge_locked(self, now: float) -> None:
        for digest in [d for d, exp in self._sessions.items() if exp <= now]:
            del self._sessions[digest]

    def create(self, ttl_seconds: float) -> str:
        """签发会话密钥；满额时淘汰最早到期的会话"""
        token = secrets.token_urlsafe(32)
        now = self._clock()
        with self._lock:
            self._purge_locked(now)
            while len(self._sessions) >= self.max_sessions:
                oldest = min(self._sessions, key=self._sessions.__getitem__)
                del self._sessions[oldest]
            self._sessions[token_digest(token)] = now + max(1.0, float(ttl_seconds))
        return token

    def remaining(self, token: str) -> Optional[float]:
        """剩余有效秒数；无效或过期返回 None"""
        if not token:
            return None
        digest = token_digest(token)
        now = self._clock()
        with self._lock:
            expires = self._sessions.get(digest)
            if expires is None:
                return None
            if expires <= now:
                del self._sessions[digest]
                return None
            return expires - now

    def validate(self, token: str) -> bool:
        return self.remaining(token) is not None

    def revoke(self, token: str) -> bool:
        if not token:
            return False
        with self._lock:
            return self._sessions.pop(token_digest(token), None) is not None

    def clear(self) -> int:
        with self._lock:
            count = len(self._sessions)
            self._sessions.clear()
            return count

    def count(self) -> int:
        with self._lock:
            self._purge_locked(self._clock())
            return len(self._sessions)
