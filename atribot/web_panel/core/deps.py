"""面板运行状态与鉴权依赖

所有路由默认需要会话密钥；只有用 :func:`public` 标记的端点放行。
鉴权做成应用级全局依赖，新加的路由不会因为忘记加依赖而裸奔。
"""

from __future__ import annotations

import hashlib
import hmac
import os
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Optional, TypeVar

from fastapi import Request
from starlette.requests import HTTPConnection

from .errors import ApiError
from .security.login_guard import LoginGuard
from .security.sessions import SessionStore
from .stream import StreamHub

if TYPE_CHECKING:
    from ..extensions.loader import ExtensionLoader
    from ..extensions.registry import ExtensionRegistry
    from ..extensions.state_store import ExtensionStateBackend
    from .jobs import JobManager

F = TypeVar("F", bound=Callable[..., Any])

MIN_TTL_HOURS = 1
MAX_TTL_HOURS = 24
DEFAULT_TTL_HOURS = 4


def _config_token() -> Optional[str]:
    from atribot.core.atri_config import atriConfig
    from atribot.core.service_container import container

    try:
        token = container.get_by_type(atriConfig).web_panel.access_token
    except Exception:
        token = ""
    return token or os.environ.get("ATRI_PANEL_TOKEN") or None


def _config_ttl_hours() -> float:
    from atribot.core.atri_config import atriConfig
    from atribot.core.service_container import container

    try:
        return float(container.get_by_type(atriConfig).web_panel.session_ttl_hours)
    except Exception:
        return DEFAULT_TTL_HOURS


@dataclass
class PanelState:
    """挂在 ``app.state.panel`` 上；测试可替换 token/ttl 来源与失败延迟"""

    sessions: SessionStore = field(default_factory=SessionStore)
    guard: LoginGuard = field(default_factory=LoginGuard)
    token_provider: Callable[[], Optional[str]] = _config_token
    ttl_hours_provider: Callable[[], float] = _config_ttl_hours
    fail_delay: float = 1.0
    """登录失败后的固定延迟（秒），拖慢逐个尝试"""
    hub: StreamHub = field(default_factory=StreamHub)
    ws_revalidate_interval: float = 30.0
    """WS 会话复验与心跳间隔（秒）"""
    jobs: "JobManager" = field(init=False)
    extensions: "ExtensionRegistry" = field(init=False)
    ext_state: Optional["ExtensionStateBackend"] = None
    """扩展启用状态与设置持久化后端（缺省使用 ConfigExtensionStateBackend，单测可传内存后端）"""
    loader: "ExtensionLoader" = field(init=False)
    auto_load_builtin: bool = True
    """应用启动时是否自动扫描并加载 builtin/ 下的扩展"""
    _master_digest: Optional[str] = field(default=None, repr=False)

    def __post_init__(self) -> None:
        from ..extensions.loader import ExtensionLoader
        from ..extensions.registry import ExtensionRegistry
        from ..extensions.state_store import ConfigExtensionStateBackend
        from .jobs import JobManager

        self.jobs = JobManager(self.hub)
        self.extensions = ExtensionRegistry()
        if self.ext_state is None:
            self.ext_state = ConfigExtensionStateBackend()
        self.loader = ExtensionLoader(self, state_backend=self.ext_state)

    def master_token(self) -> Optional[str]:
        token = self.token_provider() or None
        # 主口令轮换：旧会话一律作废
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest() if token else None
        if digest != self._master_digest:
            if self._master_digest is not None:
                self.sessions.clear()
            self._master_digest = digest
        return token

    def verify_master(self, candidate: str) -> bool:
        master = self.master_token()
        if not master or not candidate:
            return False
        return hmac.compare_digest(candidate.encode("utf-8"), master.encode("utf-8"))

    def ttl_seconds(self) -> int:
        try:
            hours = float(self.ttl_hours_provider())
        except (TypeError, ValueError):
            hours = DEFAULT_TTL_HOURS
        return int(max(MIN_TTL_HOURS, min(MAX_TTL_HOURS, hours)) * 3600)


def public(func: F) -> F:
    """标记端点免鉴权"""
    func.__panel_public__ = True  # type: ignore[attr-defined]
    return func


def get_state(request: Request) -> PanelState:
    return request.app.state.panel


def bearer_token(request: Request) -> str:
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    return value.strip() if scheme.lower() == "bearer" else ""


def verify_http_session(request: HTTPConnection) -> None:
    """校验 HTTP 请求携带有效会话密钥，失败时抛出 503/401 ApiError"""
    state = get_state(request)
    if not state.master_token():
        raise ApiError("auth.not_configured", "面板未配置访问口令（web_panel.access_token 或 ATRI_PANEL_TOKEN）", 503)
    if not state.sessions.validate(bearer_token(request)):
        raise ApiError("auth.required", "未登录或会话已过期", 401)


async def require_session(request: HTTPConnection) -> None:
    """全局依赖：未标记 public 的端点必须带有效会话密钥"""
    # WebSocket 在握手后自行鉴权（见 ws.py），这里只管 HTTP
    if request.scope["type"] != "http":
        return
    endpoint = request.scope.get("endpoint")
    if getattr(endpoint, "__panel_public__", False):
        return
    verify_http_session(request)
