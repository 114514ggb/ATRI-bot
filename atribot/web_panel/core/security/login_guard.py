"""登录失败锁定：全局 + 按 IP 两层计数

连续失败达到阈值后锁定 ``base × 2^(n-threshold)`` 秒（封顶 ``max_lock``）；
锁定期内一律拒绝（正确口令也不例外）且不计数；登录成功两层都清零。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, Optional

GLOBAL_KEY = "*"


@dataclass
class _Counter:
    failures: int = 0
    locked_until: float = 0.0


class LoginGuard:
    def __init__(
        self,
        threshold: int = 3,
        base_lock_seconds: float = 600.0,
        max_lock_seconds: float = 86400.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.threshold = threshold
        self.base_lock_seconds = base_lock_seconds
        self.max_lock_seconds = max_lock_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._counters: Dict[str, _Counter] = {}

    def lock_duration(self, failures: int) -> float:
        if failures < self.threshold:
            return 0.0
        return min(self.base_lock_seconds * (2 ** (failures - self.threshold)), self.max_lock_seconds)

    def lock_remaining(self, ip: str) -> Optional[float]:
        """全局或该 IP 仍在锁定中时返回剩余秒数（取较大者），否则 None"""
        now = self._clock()
        with self._lock:
            remaining = [
                c.locked_until - now
                for key in (GLOBAL_KEY, ip)
                if (c := self._counters.get(key)) is not None and c.locked_until > now
            ]
        return max(remaining) if remaining else None

    def register_failure(self, ip: str) -> Optional[float]:
        """记录一次失败；若因此触发锁定返回锁定秒数"""
        now = self._clock()
        triggered = 0.0
        with self._lock:
            for key in (GLOBAL_KEY, ip):
                counter = self._counters.setdefault(key, _Counter())
                counter.failures += 1
                duration = self.lock_duration(counter.failures)
                if duration:
                    counter.locked_until = now + duration
                    triggered = max(triggered, duration)
        return triggered or None

    def failures_left(self, ip: str) -> int:
        with self._lock:
            counts = [c.failures for k in (GLOBAL_KEY, ip) if (c := self._counters.get(k))]
        return max(0, self.threshold - max(counts, default=0))

    def reset(self, ip: str) -> None:
        with self._lock:
            self._counters.pop(GLOBAL_KEY, None)
            self._counters.pop(ip, None)
