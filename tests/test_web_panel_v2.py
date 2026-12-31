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


# --- M3 WebSocket 通道 ----------------------------------------------------

import asyncio  # noqa: E402

from starlette.websockets import WebSocketDisconnect  # noqa: E402

from atribot.web_panel_v2.core.jobs import JobManager  # noqa: E402
from atribot.web_panel_v2.core.logs import StreamLogHandler  # noqa: E402
from atribot.web_panel_v2.core.stream import StreamHub  # noqa: E402


def ws_protocols(client: TestClient) -> list:
    return ["atri.v1", "bearer." + login(client).json()["data"]["token"]]


def test_ws_rejects_without_token(client: TestClient) -> None:
    with client.websocket_connect("/api/v1/stream", subprotocols=["atri.v1"]) as ws:
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
    assert exc.value.code == 4401


def test_ws_rejects_bad_token(client: TestClient) -> None:
    with client.websocket_connect("/api/v1/stream", subprotocols=["atri.v1", "bearer.nope"]) as ws:
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
    assert exc.value.code == 4401


def test_ws_connects_with_session(client: TestClient) -> None:
    with client.websocket_connect("/api/v1/stream", subprotocols=ws_protocols(client)) as ws:
        assert ws.accepted_subprotocol == "atri.v1"
        assert ws.receive_json()["type"] == "ready"


def test_ws_expired_session_closed_4401(client: TestClient, state: PanelState, clock: FakeClock) -> None:
    state.ws_revalidate_interval = 0.05
    with client.websocket_connect("/api/v1/stream", subprotocols=ws_protocols(client)) as ws:
        assert ws.receive_json()["type"] == "ready"
        clock.now += 5 * 3600
        with pytest.raises(WebSocketDisconnect) as exc:
            while True:
                ws.receive_json()
    assert exc.value.code == 4401


def test_ws_heartbeat_ping(client: TestClient, state: PanelState) -> None:
    state.ws_revalidate_interval = 0.05
    with client.websocket_connect("/api/v1/stream", subprotocols=ws_protocols(client)) as ws:
        ws.receive_json()
        assert ws.receive_json()["type"] == "ping"


def test_ws_subscribe_receives_only_subscribed(client: TestClient, state: PanelState) -> None:
    with client.websocket_connect("/api/v1/stream", subprotocols=ws_protocols(client)) as ws:
        ws.receive_json()
        ws.send_json({"op": "subscribe", "topic": "chat.s1"})
        assert ws.receive_json() == {"type": "subscribed", "topic": "chat.s1"}
        ws.portal.call(state.hub.publish, "chat.s2", {"n": 0})
        ws.portal.call(state.hub.publish, "chat.s1", {"n": 1})
        assert ws.receive_json() == {"type": "event", "topic": "chat.s1", "data": {"n": 1}}
        ws.send_json({"op": "unsubscribe", "topic": "chat.s1"})
        assert ws.receive_json()["type"] == "unsubscribed"


def test_ws_bad_messages(client: TestClient) -> None:
    with client.websocket_connect("/api/v1/stream", subprotocols=ws_protocols(client)) as ws:
        ws.receive_json()
        ws.send_text("not json")
        assert ws.receive_json()["code"] == "stream.bad_json"
        ws.send_json({"op": "subscribe", "topic": "../x"})
        assert ws.receive_json()["code"] == "stream.bad_topic"
        ws.send_json({"op": "dance"})
        assert ws.receive_json()["code"] == "stream.unknown_op"


def test_log_handler_snapshot_and_publish(caplog: pytest.LogCaptureFixture) -> None:
    hub = StreamHub()
    handler = StreamLogHandler(hub, history_size=2)
    logger = logging.getLogger("atri-bot.TestStream")
    logger.addHandler(handler)
    try:
        for i in range(3):
            logger.warning("line %d token=%s", i, "s3cr3t")
    finally:
        logger.removeHandler(handler)
    history = hub.snapshot("logs")
    assert [item["message"] for item in history] == ["line 1 token=***", "line 2 token=***"]
    assert history[-1]["seq"] == 3


def test_ws_logs_topic_snapshot(client: TestClient, state: PanelState) -> None:
    handler = StreamLogHandler(state.hub)
    logger = logging.getLogger("atri-bot.TestStream")
    logger.addHandler(handler)
    try:
        logger.warning("hello panel")
        with client.websocket_connect("/api/v1/stream", subprotocols=ws_protocols(client)) as ws:
            ws.receive_json()
            ws.send_json({"op": "subscribe", "topic": "logs"})
            ws.receive_json()
            snap = ws.receive_json()
            assert snap["type"] == "snapshot"
            assert snap["data"][-1]["message"] == "hello panel"
    finally:
        logger.removeHandler(handler)


# --- M3.5 后台任务 --------------------------------------------------------


def test_job_manager_lifecycle() -> None:
    async def run() -> None:
        manager = JobManager(StreamHub())

        async def work(ctx) -> int:
            ctx.progress(0.5, "half")
            return 42

        async def bad(ctx) -> None:
            raise ValueError("bad input")

        good = manager.submit("demo", work)
        failed = manager.submit("demo", bad)
        await asyncio.sleep(0.01)
        assert good.status == "succeeded" and good.result == 42 and good.progress == 1.0
        assert failed.status == "failed" and failed.error == "bad input"

        async def slow(ctx) -> None:
            await asyncio.sleep(10)

        pending = manager.submit("slow", slow)
        await asyncio.sleep(0)
        assert manager.cancel(pending.id)
        await asyncio.sleep(0.01)
        assert pending.status == "cancelled"

    asyncio.run(run())


def test_jobs_api(client: TestClient, state: PanelState) -> None:
    headers = auth_header(client)

    async def work(ctx) -> str:
        return "done"

    with client:  # 进入后 client.portal 可用，lifespan 也会执行
        job = client.portal.call(state.jobs.submit, "demo", work)
        client.portal.call(asyncio.sleep, 0.01)
        resp = client.get(f"/api/v1/jobs/{job.id}", headers=headers)
        assert resp.status_code == 200
    assert resp.json()["data"]["status"] == "succeeded"
    assert resp.json()["data"]["result"] == "done"
    assert client.get("/api/v1/jobs/missing", headers=headers).json()["error"]["code"] == "jobs.not_found"
    assert client.get(f"/api/v1/jobs/{job.id}").status_code == 401


def test_shell_assets_public(client: TestClient) -> None:
    html = client.get("/").text
    for path in ("/static/sdk/theme-init.js", "/static/sdk/styles/tokens.css", "/static/shell/main.js"):
        assert path in html or path == "/static/shell/main.js"
        assert client.get(path).status_code == 200
    for path in ("/static/sdk/router.js", "/static/sdk/stream.js", "/static/sdk/theme.js"):
        assert client.get(path).status_code == 200
    assert "/static/sdk/styles/components.css" in html
    for path in (
        "/static/sdk/ui/index.js",
        "/static/sdk/ui/base.js",
        "/static/sdk/ui/inputs.js",
        "/static/sdk/ui/table.js",
        "/static/sdk/ui/editors.js",
        "/static/sdk/ui/log-view.js",
        "/static/sdk/ui/safe-html.js",
        "/static/sdk/ui/form.js",
        "/static/sdk/styles/components.css",
        "/static/shell/gallery.js",
    ):
        assert client.get(path).status_code == 200


# --- M1.7 独立开发服务器 ---------------------------------------------------


def test_dev_server_app_works_standalone() -> None:
    from atribot.web_panel_v2.dev import DEV_TOKEN, create_dev_app

    app = create_dev_app(fake_logs=False)
    with TestClient(app) as dev_client:
        assert dev_client.get("/api/v1/ping").json()["data"] == "pong"
        login_res = dev_client.post("/api/v1/auth/login", json={"token": DEV_TOKEN})
        assert login_res.status_code == 200
        session_token = login_res.json()["data"]["token"]
        me_res = dev_client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {session_token}"},
        )
        assert me_res.status_code == 200
        assert me_res.json()["data"]["expires_in"] > 3600


# --- M6.1–M6.8 扩展系统（Manifest、注册表、分发、静态资源、生命周期、热重载） ---


def test_m6_1_manifest_spec_validation(tmp_path) -> None:
    from atribot.web_panel_v2.extensions import ExtensionSpecError, NavItem, PanelExtension

    with pytest.raises(ExtensionSpecError):
        PanelExtension(id="Bad-Upper", version="1.0.0", title="坏ID")

    with pytest.raises(ExtensionSpecError):
        PanelExtension(id="good_id", version="", title="缺版本号")

    with pytest.raises(ExtensionSpecError):
        PanelExtension(id="good_id", version="1.0.0", title="   ")

    with pytest.raises(ExtensionSpecError):
        NavItem(view="../bad", title="越界视图")

    with pytest.raises(ExtensionSpecError):
        PanelExtension(id="good_id", version="1.0.0", title="有entry无目录", entry="index.js")

    class DemoSettings(BaseModel):
        limit: int = 20

    ext = PanelExtension(
        id="memory",
        version="1.2.0",
        title="记忆",
        nav=[NavItem(view="memory", title="记忆管理", group="数据", order=40)],
        static_dir=tmp_path,
        entry="index.js",
        settings_schema=DemoSettings,
    )
    ext.check_api_version()
    schema = ext.settings_json_schema()
    assert schema is not None and "limit" in schema["properties"]

    bad_ver = PanelExtension(id="old_ext", version="1.0.0", api_version="99", title="旧协议")
    with pytest.raises(ExtensionSpecError):
        bad_ver.check_api_version()


def test_m6_2_registry_crud_and_inflight_draining() -> None:
    import asyncio
    from atribot.web_panel_v2.extensions import (
        ExtensionOrigin,
        ExtensionRecord,
        ExtensionRegistry,
        ExtensionStatus,
        NavItem,
        PanelExtension,
    )

    reg = ExtensionRegistry()
    spec_a = PanelExtension(
        id="alpha",
        version="1.0.0",
        title="Alpha",
        nav=[NavItem(view="alpha", title="Alpha页", order=20)],
    )
    spec_b = PanelExtension(
        id="beta",
        version="1.0.0",
        title="Beta",
        nav=[NavItem(view="beta", title="Beta页", order=10)],
    )
    rec_a = ExtensionRecord(ext_id="alpha", origin=ExtensionOrigin.BUILTIN, status=ExtensionStatus.LOADED, spec=spec_a)
    rec_b = ExtensionRecord(ext_id="beta", origin=ExtensionOrigin.PLUGIN, status=ExtensionStatus.LOADED, spec=spec_b)
    rec_err = ExtensionRecord(ext_id="gamma", status=ExtensionStatus.FAILED, error="boom")

    reg.put(rec_a)
    reg.put(rec_b)
    reg.put(rec_err)

    assert len(reg) == 3
    assert "alpha" in reg
    assert [r.ext_id for r in reg.list_by_status(ExtensionStatus.LOADED)] == ["alpha", "beta"]
    assert [n["view"] for n in reg.collect_nav()] == ["beta", "alpha"]

    assert rec_a.acquire_request() is True
    assert rec_a.inflight == 1
    reg.mark_draining("alpha")
    assert rec_a.status == ExtensionStatus.DRAINING
    assert rec_a.acquire_request() is False

    async def drain_flow() -> bool:
        async def release_soon() -> None:
            await asyncio.sleep(0.02)
            rec_a.release_request()

        asyncio.create_task(release_soon())
        return await rec_a.wait_drained(timeout=0.5)

    assert asyncio.run(drain_flow()) is True
    assert rec_a.inflight == 0
    assert reg.remove("gamma") is rec_err
    assert "gamma" not in reg


def test_m6_3_dispatcher_routes_auth_swap_and_draining(state: PanelState) -> None:
    from fastapi import Depends
    from atribot.web_panel_v2.core.deps import public
    from atribot.web_panel_v2.extensions import (
        ExtensionContext,
        PanelExtension,
        get_ext_context,
    )

    state.auto_load_builtin = False
    app = create_app(state)
    client = TestClient(app, raise_server_exceptions=False)
    headers = auth_header(client)

    # 未加载时访问返回 404
    missing = client.get("/api/v1/ext/demo/hello", headers=headers)
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "ext.not_found"

    r1 = APIRouter()

    @r1.get("/hello")
    async def hello_v1(ctx: ExtensionContext = Depends(get_ext_context)) -> dict:
        return ok({"ver": 1, "ext": ctx.ext_id})

    @r1.get("/open")
    @public
    async def open_v1() -> dict:
        return ok("public-ok")

    with client:
        client.portal.call(
            state.loader.load_spec,
            PanelExtension(id="demo", version="1.0.0", title="Demo", router=r1),
        )

        # 默认需鉴权，@public 免鉴权
        assert client.get("/api/v1/ext/demo/hello").status_code == 401
        assert client.get("/api/v1/ext/demo/open").json()["data"] == "public-ok"
        res1 = client.get("/api/v1/ext/demo/hello", headers=headers)
        assert res1.status_code == 200
        assert res1.json()["data"] == {"ver": 1, "ext": "demo"}

        # draining 状态拒绝新请求并返回 503
        state.extensions.mark_draining("demo")
        draining_res = client.get("/api/v1/ext/demo/hello", headers=headers)
        assert draining_res.status_code == 503
        assert draining_res.json()["error"]["code"] == "ext.draining"

        # 替换注册表为 v2 路由后立即打到新版本
        r2 = APIRouter()

        @r2.get("/hello")
        async def hello_v2() -> dict:
            return ok({"ver": 2})

        from functools import partial

        client.portal.call(
            partial(
                state.loader.reload,
                "demo",
                new_spec=PanelExtension(id="demo", version="2.0.0", title="Demo2", router=r2),
            )
        )
        res2 = client.get("/api/v1/ext/demo/hello", headers=headers)
        assert res2.status_code == 200
        assert res2.json()["data"] == {"ver": 2}


def test_m6_4_extension_static_assets_and_traversal_guard(tmp_path, state: PanelState) -> None:
    from atribot.web_panel_v2.extensions import PanelExtension

    secret_outside = tmp_path / "outside.txt"
    secret_outside.write_text("TOP_SECRET", encoding="utf-8")

    static_dir = tmp_path / "ext_static"
    (static_dir / "public").mkdir(parents=True)
    (static_dir / "private").mkdir(parents=True)
    (static_dir / "index.js").write_text("export default { v: 1 };", encoding="utf-8")
    (static_dir / "public" / "logo.svg").write_text("<svg/>", encoding="utf-8")
    (static_dir / "private" / "data.json").write_text('{"k":1}', encoding="utf-8")

    state.auto_load_builtin = False
    app = create_app(state)
    client = TestClient(app, raise_server_exceptions=False)
    headers = auth_header(client)

    spec = PanelExtension(
        id="media",
        version="1.0.0",
        title="Media",
        static_dir=static_dir,
        entry="index.js",
        public_dirs=["public"],
    )

    with client:
        rec = client.portal.call(state.loader.load_spec, spec)
        tag = rec.asset_version
        assert tag.startswith("1.0.0+")

        # 入口 JS 与公开图片免登录可取，且匹配 asset_version 时带 immutable 缓存头
        js_res = client.get(f"/static/ext/media/{tag}/index.js")
        assert js_res.status_code == 200
        assert "immutable" in js_res.headers["Cache-Control"]
        assert "export default" in js_res.text

        pub_res = client.get(f"/static/ext/media/{tag}/public/logo.svg")
        assert pub_res.status_code == 200

        # 非公开目录数据文件未登录 401，带 Bearer 200
        assert client.get(f"/static/ext/media/{tag}/private/data.json").status_code == 401
        assert client.get(f"/static/ext/media/{tag}/private/data.json", headers=headers).status_code == 200

        # 各种路径穿越形式均被拒绝，不泄露外部文件
        for attack in (
            f"/static/ext/media/{tag}/../outside.txt",
            f"/static/ext/media/{tag}/public/../../outside.txt",
            f"/static/ext/media/{tag}/%2e%2e/outside.txt",
            f"/static/ext/media/{tag}/..%5coutside.txt",
        ):
            bad_res = client.get(attack, headers=headers)
            assert bad_res.status_code == 400
            assert "TOP_SECRET" not in bad_res.text


def test_m6_5_6_7_8_loader_isolation_ctx_tasks_and_hot_reload(tmp_path, state: PanelState) -> None:
    import asyncio
    import sys
    from atribot.web_panel_v2.extensions import ExtensionLoader, ExtensionStatus

    builtin_dir = tmp_path / "builtin"
    plugin_dir = tmp_path / "plugins"
    builtin_dir.mkdir()
    plugin_dir.mkdir()

    # 1. 坏扩展（语法/运行期异常）不应拖垮好扩展；_template 应被跳过
    (builtin_dir / "_template").mkdir()
    (builtin_dir / "_template" / "extension.py").write_text("raise RuntimeError('should skip')", encoding="utf-8")

    broken_dir = builtin_dir / "broken_ext"
    broken_dir.mkdir()
    (broken_dir / "extension.py").write_text("raise RuntimeError('boom on import')\n", encoding="utf-8")

    # 2. 缺少容器服务的扩展标记为 unavailable
    need_svc_dir = builtin_dir / "need_db"
    need_svc_dir.mkdir()
    (need_svc_dir / "extension.py").write_text(
        "from atribot.web_panel_v2.extensions import PanelExtension\n"
        "extension = PanelExtension(id='need_db', version='1.0.0', title='NeedDB', requires_services=['MissingSvc'])\n",
        encoding="utf-8",
    )

    # 3. 完整好扩展：多模块相对导入 + ctx.create_task + ctx.settings + ctx.publish + 静态文件
    good_dir = plugin_dir / "counter"
    (good_dir / "static").mkdir(parents=True)
    (good_dir / "static" / "index.js").write_text("export const V = 1;\n", encoding="utf-8")
    (good_dir / "helper.py").write_text("VALUE = 'v1'\n", encoding="utf-8")
    (good_dir / "extension.py").write_text(
        "import asyncio\n"
        "from fastapi import APIRouter, Depends\n"
        "from pydantic import BaseModel\n"
        "from atribot.web_panel_v2.core.response import ok\n"
        "from atribot.web_panel_v2.extensions import ExtensionContext, PanelExtension, get_ext_context\n"
        "from .helper import VALUE\n"
        "\n"
        "class Settings(BaseModel):\n"
        "    prefix: str = 'hi'\n"
        "\n"
        "router = APIRouter()\n"
        "\n"
        "@router.get('/val')\n"
        "async def get_val(ctx: ExtensionContext = Depends(get_ext_context)):\n"
        "    return ok({'value': VALUE, 'prefix': ctx.settings.get('prefix'), 'unloaded': ctx.data.get('unloaded', False)})\n"
        "\n"
        "async def _bg_worker(ctx: ExtensionContext):\n"
        "    while True:\n"
        "        ctx.publish('beat', {'v': VALUE})\n"
        "        await asyncio.sleep(0.02)\n"
        "\n"
        "async def on_load(ctx: ExtensionContext):\n"
        "    ctx.create_task(_bg_worker(ctx), name='counter_beat')\n"
        "\n"
        "async def on_unload(ctx: ExtensionContext):\n"
        "    ctx.data['unloaded'] = True\n"
        "\n"
        "extension = PanelExtension(\n"
        "    id='counter',\n"
        "    version='1.0.0',\n"
        "    title='Counter',\n"
        "    router=router,\n"
        "    static_dir=__import__('pathlib').Path(__file__).parent / 'static',\n"
        "    entry='index.js',\n"
        "    settings_schema=Settings,\n"
        "    on_load=on_load,\n"
        "    on_unload=on_unload,\n"
        ")\n",
        encoding="utf-8",
    )

    state.auto_load_builtin = False
    state.loader = ExtensionLoader(
        state,
        builtin_dir=builtin_dir,
        plugin_dirs=[plugin_dir],
        service_checker=lambda s: s != "MissingSvc",
    )
    app = create_app(state)
    client = TestClient(app, raise_server_exceptions=False)
    headers = auth_header(client)

    with client:
        records = client.portal.call(state.loader.load_all)
        by_id = {r.ext_id: r for r in records}
        assert "_template" not in by_id
        assert by_id["broken_ext"].status == ExtensionStatus.FAILED
        assert by_id["need_db"].status == ExtensionStatus.UNAVAILABLE
        assert by_id["need_db"].missing_services == ["MissingSvc"]
        assert by_id["counter"].status == ExtensionStatus.LOADED

        old_ctx = by_id["counter"].context
        old_tag = by_id["counter"].asset_version
        assert old_ctx is not None and old_ctx.active_task_count == 1

        # 接口返回 v1
        r_v1 = client.get("/api/v1/ext/counter/val", headers=headers)
        assert r_v1.status_code == 200
        assert r_v1.json()["data"]["value"] == "v1"
        assert r_v1.json()["data"]["prefix"] == "hi"

        # 修改设置后在热重载中保留，同时改磁盘代码与静态资源验证热重载生效与指纹更新
        old_ctx.settings.update({"prefix": "custom"})
        (good_dir / "helper.py").write_text("VALUE = 'v2-reloaded'\n", encoding="utf-8")
        (good_dir / "static" / "index.js").write_text("export const V = 2;\n", encoding="utf-8")

        reloaded = client.portal.call(state.loader.reload, "counter")
        assert reloaded.status == ExtensionStatus.LOADED
        assert old_ctx.active_task_count == 0
        assert old_ctx.data.get("unloaded") is True
        assert reloaded.asset_version != old_tag

        r_v2 = client.get("/api/v1/ext/counter/val", headers=headers)
        assert r_v2.status_code == 200
        assert r_v2.json()["data"]["value"] == "v2-reloaded"
        assert r_v2.json()["data"]["prefix"] == "custom"

        # 卸载后接口返回 404，后台任务归零，动态子模块已从 sys.modules 清除
        new_ctx = reloaded.context
        mod_prefix = "_atri_panel_ext.plugin_counter"
        assert any(k.startswith(mod_prefix) for k in sys.modules)
        assert client.portal.call(state.loader.unload, "counter") is True
        assert new_ctx is not None and new_ctx.active_task_count == 0
        assert not any(k.startswith(mod_prefix) for k in sys.modules)
        assert client.get("/api/v1/ext/counter/val", headers=headers).status_code == 404

