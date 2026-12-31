"""web_panel_v2 第一批：响应格式、错误体系、会话、登录锁定、默认鉴权"""

from __future__ import annotations

import logging

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient
from pydantic import BaseModel

from atribot.web_panel_v2.app import create_app
from atribot.web_panel_v2.core.deps import PanelState
from atribot.web_panel_v2.core.response import Page, ok
from atribot.web_panel_v2.core.security.login_guard import LoginGuard
from atribot.web_panel_v2.core.security.sessions import SessionStore

TOKEN = "correct-horse-battery-staple"


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def state(clock: FakeClock) -> PanelState:
    return PanelState(
        sessions=SessionStore(clock=clock),
        guard=LoginGuard(clock=clock),
        token_provider=lambda: TOKEN,
        ttl_hours_provider=lambda: 4,
        fail_delay=0,
    )


class Item(BaseModel):
    n: int


@pytest.fixture
def client(state: PanelState) -> TestClient:
    app = create_app(state)
    extra = APIRouter(prefix="/api/v1/test")

    @extra.get("/secret")
    async def secret() -> dict:
        return ok({"secret": 1})

    @extra.post("/items")
    async def items(item: Item) -> dict:
        return ok(item.n)

    @extra.get("/boom")
    async def boom() -> dict:
        raise RuntimeError("boom")

    app.include_router(extra)
    return TestClient(app, raise_server_exceptions=False)


def login(client: TestClient, token: str = TOKEN):
    return client.post("/api/v1/auth/login", json={"token": token})


def auth_header(client: TestClient) -> dict:
    return {"Authorization": f"Bearer {login(client).json()['data']['token']}"}


# --- 响应与错误 ---------------------------------------------------------


def test_ping_success_format(client: TestClient) -> None:
    resp = client.get("/api/v1/ping")
    assert resp.status_code == 200
    body = resp.json()
    assert body["data"] == "pong"
    assert body["meta"]["request_id"] == resp.headers["X-Request-ID"]


def test_page_goes_to_meta() -> None:
    body = ok(Page(items=[1, 2], next_cursor="c2", limit=2))
    assert body["data"] == [1, 2]
    assert body["meta"]["page"] == {"next_cursor": "c2", "limit": 2}


def test_validation_error_format(client: TestClient) -> None:
    resp = client.post("/api/v1/test/items", json={"n": "x"}, headers=auth_header(client))
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "request.invalid"
    assert resp.json()["error"]["details"]


def test_unhandled_error_is_500(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.ERROR):
        resp = client.get("/api/v1/test/boom", headers=auth_header(client))
    assert resp.status_code == 500
    assert resp.json()["error"] == {"code": "internal", "message": "服务器内部错误"}
    assert resp.headers["X-Request-ID"]


def test_unknown_route_is_404(client: TestClient) -> None:
    resp = client.get("/api/v1/nope", headers=auth_header(client))
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "not_found"


def test_request_id_passthrough_and_security_headers(client: TestClient) -> None:
    resp = client.get("/api/v1/ping", headers={"X-Request-ID": "abc-123"})
    assert resp.headers["X-Request-ID"] == "abc-123"
    for name in ("Content-Security-Policy", "X-Content-Type-Options", "X-Frame-Options", "Referrer-Policy"):
        assert name in resp.headers
    assert resp.headers["Cache-Control"] == "no-store"


def test_unsafe_request_id_replaced(client: TestClient) -> None:
    resp = client.get("/api/v1/ping", headers={"X-Request-ID": "bad id;<x>"})
    assert resp.headers["X-Request-ID"] != "bad id;<x>"


# --- 会话存储 -----------------------------------------------------------


def test_session_expiry(clock: FakeClock) -> None:
    store = SessionStore(clock=clock)
    token = store.create(60)
    assert store.validate(token)
    clock.now += 61
    assert not store.validate(token)


def test_session_capacity_evicts_oldest(clock: FakeClock) -> None:
    store = SessionStore(max_sessions=2, clock=clock)
    first = store.create(100)
    second = store.create(200)
    third = store.create(300)
    assert not store.validate(first)
    assert store.validate(second) and store.validate(third)


def test_session_clear(clock: FakeClock) -> None:
    store = SessionStore(clock=clock)
    tokens = [store.create(60) for _ in range(3)]
    assert store.clear() == 3
    assert not any(store.validate(t) for t in tokens)


# --- 登录锁定 -----------------------------------------------------------


def test_guard_lock_duration_doubles_and_caps() -> None:
    guard = LoginGuard()
    assert guard.lock_duration(2) == 0
    assert guard.lock_duration(3) == 600
    assert guard.lock_duration(4) == 1200
    assert guard.lock_duration(30) == 86400


def test_guard_per_ip_and_global(clock: FakeClock) -> None:
    guard = LoginGuard(clock=clock)
    guard.register_failure("1.1.1.1")
    guard.register_failure("2.2.2.2")
    # 第 3 次失败：全局计数达到阈值，所有来源都被锁
    assert guard.register_failure("3.3.3.3") == 600
    assert guard.lock_remaining("9.9.9.9") == 600
    clock.now += 601
    assert guard.lock_remaining("9.9.9.9") is None
    guard.reset("3.3.3.3")
    assert guard.failures_left("1.1.1.1") == 2


# --- 登录接口 -----------------------------------------------------------


def test_login_success_and_me(client: TestClient) -> None:
    resp = login(client)
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["expires_in"] == 4 * 3600
    me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {data['token']}"})
    assert me.status_code == 200
    assert 0 < me.json()["data"]["expires_in"] <= 4 * 3600


def test_login_wrong_token_401(client: TestClient) -> None:
    resp = login(client, "wrong")
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "auth.invalid"
    assert resp.json()["error"]["details"]["attempts_left"] == 2


def test_login_lockout_rejects_correct_token(client: TestClient) -> None:
    login(client, "w1")
    login(client, "w2")
    third = login(client, "w3")
    assert third.status_code == 429
    assert third.headers["Retry-After"]
    resp = login(client)
    assert resp.status_code == 429
    assert resp.json()["error"]["details"]["retry_after"] > 0


def test_login_not_configured_503(state: PanelState) -> None:
    state.token_provider = lambda: None
    client = TestClient(create_app(state))
    assert login(client).status_code == 503
    assert client.get("/api/v1/auth/me").status_code == 503


def test_logout_revokes(client: TestClient) -> None:
    headers = auth_header(client)
    assert client.post("/api/v1/auth/logout", headers=headers).status_code == 200
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 401


def test_ttl_clamped(state: PanelState) -> None:
    state.ttl_hours_provider = lambda: 100
    assert state.ttl_seconds() == 24 * 3600
    state.ttl_hours_provider = lambda: 0
    assert state.ttl_seconds() == 3600


def test_master_token_rotation_clears_sessions(client: TestClient, state: PanelState) -> None:
    headers = auth_header(client)
    state.token_provider = lambda: "new-token"
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 401


# --- 默认鉴权 -----------------------------------------------------------


def test_routes_protected_by_default(client: TestClient) -> None:
    resp = client.get("/api/v1/test/secret")
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "auth.required"
    assert client.get("/api/v1/test/secret", headers=auth_header(client)).status_code == 200


def test_expired_session_401(client: TestClient, clock: FakeClock) -> None:
    headers = auth_header(client)
    clock.now += 4 * 3600 + 1
    assert client.get("/api/v1/test/secret", headers=headers).status_code == 401


def test_public_shell_assets(client: TestClient) -> None:
    assert client.get("/").status_code == 200
    assert client.get("/static/shell/main.js").status_code == 200
    assert client.get("/static/sdk/api.js").status_code == 200


# --- M2.6 日志脱敏 / M2.7 外网告警 ---

from atribot.web_panel_v2.core.security.redact import RedactFilter, redact  # noqa: E402
from atribot.web_panel_v2.server import warn_if_exposed  # noqa: E402


@pytest.mark.parametrize(
    "raw, secret",
    [
        ("Authorization: Bearer abcDEF123.xyz", "abcDEF123.xyz"),
        ("GET /api/v1/stream?token=s3cr3t&x=1", "s3cr3t"),
        ('{"token": "tok-value", "a": 1}', "tok-value"),
        ("{'password': 'p@ss word'}", "p@ss word"),
        ("access_token=zzz", "zzz"),
    ],
)
def test_redact_masks_secrets(raw: str, secret: str) -> None:
    assert secret not in redact(raw)


def test_redact_filter_on_logger(caplog: pytest.LogCaptureFixture) -> None:
    logger = logging.getLogger("atri-bot.WebPanel.redact-test")
    logger.addFilter(RedactFilter())
    with caplog.at_level(logging.INFO, logger=logger.name):
        logger.info("login body %s", {"token": "very-secret"})
        try:
            raise ValueError("password=hunter2")
        except ValueError:
            logger.exception("boom")
    text = caplog.text
    assert "very-secret" not in text and "hunter2" not in text


def test_login_logs_have_no_token(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG):
        key = login(client).json()["data"]["token"]
        client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {key}"})
    assert TOKEN not in caplog.text and key not in caplog.text


@pytest.mark.parametrize("host, warned", [("127.0.0.1", False), ("localhost", False), ("::1", False), ("0.0.0.0", True), ("192.168.1.2", True)])
def test_warn_if_exposed(host: str, warned: bool, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="atri-bot.WebPanel"):
        assert warn_if_exposed(host) is warned
    assert ("HTTPS" in caplog.text) is warned
