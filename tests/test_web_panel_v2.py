"""ATRI Web 管理面板端到端测试（核心协议、鉴权、WS 流、热插拔扩展、内置扩展与 OpenAPI）"""

from __future__ import annotations

import logging

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient
from pydantic import BaseModel

from atribot.web_panel.app import create_app
from atribot.web_panel.core.deps import PanelState
from atribot.web_panel.core.response import Page, ok
from atribot.web_panel.core.security.login_guard import LoginGuard
from atribot.web_panel.core.security.sessions import SessionStore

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


def test_panel_logo_is_public(client: TestClient) -> None:
    """品牌图端点免鉴权，存在资产时返回图片，不存在时 404（绝不 401）。"""
    resp = client.get("/api/v1/panel/logo")
    assert resp.status_code in (200, 404)
    if resp.status_code == 200:
        assert resp.headers["content-type"].startswith("image/")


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

from atribot.web_panel.core.security.redact import RedactFilter, redact  # noqa: E402
from atribot.web_panel.server import warn_if_exposed  # noqa: E402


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

from atribot.web_panel.core.jobs import JobManager  # noqa: E402
from atribot.web_panel.core.logs import StreamLogHandler  # noqa: E402
from atribot.web_panel.core.stream import StreamHub  # noqa: E402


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
    from atribot.web_panel.dev import DEV_TOKEN, create_dev_app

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
    from atribot.web_panel.extensions import ExtensionSpecError, NavItem, PanelExtension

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
    from atribot.web_panel.extensions import (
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
    from atribot.web_panel.core.deps import public
    from atribot.web_panel.extensions import (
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
    from atribot.web_panel.extensions import PanelExtension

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
    from atribot.web_panel.extensions import ExtensionLoader, ExtensionStatus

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
        "from atribot.web_panel.extensions import PanelExtension\n"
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
        "from atribot.web_panel.core.response import ok\n"
        "from atribot.web_panel.extensions import ExtensionContext, PanelExtension, get_ext_context\n"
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
        records = client.portal.call(
            lambda: state.loader.load_all(enabled_predicate=lambda _d: True)
        )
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


def test_m6_9_enabled_persistence_and_third_party_default_disabled(tmp_path) -> None:
    import json
    from atribot.web_panel.extensions import (
        ConfigExtensionStateBackend,
        ExtensionLoader,
        ExtensionStatus,
    )

    builtin_dir = tmp_path / "builtin"
    plugin_dir = tmp_path / "plugins"
    config_file = tmp_path / "config.json"
    builtin_dir.mkdir()
    plugin_dir.mkdir()
    config_file.write_text('{"web_panel": {"enable": true}}\n', encoding="utf-8")

    (builtin_dir / "core_ext").mkdir()
    (builtin_dir / "core_ext" / "extension.py").write_text(
        "from atribot.web_panel.extensions import PanelExtension\n"
        "extension = PanelExtension(id='core_ext', version='1.0.0', title='CoreExt')\n",
        encoding="utf-8",
    )

    (plugin_dir / "third_ext").mkdir()
    (plugin_dir / "third_ext" / "extension.py").write_text(
        "from pydantic import BaseModel\n"
        "from atribot.web_panel.extensions import PanelExtension\n"
        "class Cfg(BaseModel):\n"
        "    limit: int = 10\n"
        "extension = PanelExtension(id='third_ext', version='1.0.0', title='ThirdExt', settings_schema=Cfg)\n",
        encoding="utf-8",
    )

    backend1 = ConfigExtensionStateBackend(config_file=config_file)
    state1 = PanelState(
        token_provider=lambda: TOKEN,
        fail_delay=0,
        auto_load_builtin=False,
        ext_state=backend1,
    )
    state1.loader = ExtensionLoader(
        state1,
        builtin_dir=builtin_dir,
        plugin_dirs=[plugin_dir],
        state_backend=backend1,
    )
    client1 = TestClient(create_app(state1), raise_server_exceptions=False)

    with client1:
        recs = client1.portal.call(state1.loader.load_all)
        by_id = {r.ext_id: r for r in recs}
        # builtin 默认启用；第三方默认禁用且不执行导入
        assert by_id["core_ext"].status == ExtensionStatus.LOADED
        assert by_id["third_ext"].status == ExtensionStatus.DISABLED
        assert by_id["third_ext"].spec is None

        # 显式启用第三方扩展并更新设置 -> 落盘到 config.json
        enabled_rec = client1.portal.call(state1.loader.enable, "third_ext")
        assert enabled_rec.status == ExtensionStatus.LOADED
        state1.loader.update_settings("third_ext", {"limit": 42})
        client1.portal.call(state1.loader.disable, "core_ext")

    persisted = json.loads(config_file.read_text(encoding="utf-8"))
    ext_cfg = persisted["web_panel"]["extensions"]
    assert ext_cfg["third_ext"]["enabled"] is True
    assert ext_cfg["third_ext"]["settings"] == {"limit": 42}
    assert ext_cfg["core_ext"]["enabled"] is False

    # 重建全新 PanelState 读取同一份 config.json，验证跨重启持久化恢复
    backend2 = ConfigExtensionStateBackend(config_file=config_file)
    state2 = PanelState(
        token_provider=lambda: TOKEN,
        fail_delay=0,
        auto_load_builtin=False,
        ext_state=backend2,
    )
    state2.loader = ExtensionLoader(
        state2,
        builtin_dir=builtin_dir,
        plugin_dirs=[plugin_dir],
        state_backend=backend2,
    )
    client2 = TestClient(create_app(state2), raise_server_exceptions=False)

    with client2:
        recs2 = client2.portal.call(state2.loader.load_all)
        by_id2 = {r.ext_id: r for r in recs2}
        assert by_id2["core_ext"].status == ExtensionStatus.DISABLED
        assert by_id2["third_ext"].status == ExtensionStatus.LOADED
        assert by_id2["third_ext"].context is not None
        assert by_id2["third_ext"].context.settings.get("limit") == 42


def test_m6_10_11_extensions_manifest_and_admin_endpoints_and_ws_events(tmp_path) -> None:
    from atribot.web_panel.extensions import (
        ExtensionLoader,
        MemoryExtensionStateBackend,
    )

    builtin_dir = tmp_path / "builtin"
    plugin_dir = tmp_path / "plugins"
    builtin_dir.mkdir()
    plugin_dir.mkdir()

    # 核心 extensions 自身保护不可禁用
    (builtin_dir / "extensions").mkdir()
    (builtin_dir / "extensions" / "extension.py").write_text(
        "from atribot.web_panel.extensions import NavItem, PanelExtension\n"
        "extension = PanelExtension(id='extensions', version='1.0.0', title='扩展管理', nav=[NavItem(view='extensions', title='扩展管理', group='系统', order=850)])\n",
        encoding="utf-8",
    )

    ext_dir = plugin_dir / "greeter"
    (ext_dir / "static").mkdir(parents=True)
    (ext_dir / "static" / "index.js").write_text("export default { mount() {} };\n", encoding="utf-8")
    (ext_dir / "extension.py").write_text(
        "from pathlib import Path\n"
        "from fastapi import APIRouter, Depends\n"
        "from pydantic import BaseModel, Field\n"
        "from atribot.web_panel.core.response import ok\n"
        "from atribot.web_panel.extensions import ExtensionContext, NavItem, PanelExtension, get_ext_context\n"
        "MSG = 'hello-v1'\n"
        "class Settings(BaseModel):\n"
        "    count: int = Field(default=3, ge=1, le=20)\n"
        "router = APIRouter()\n"
        "@router.get('/say')\n"
        "async def say(ctx: ExtensionContext = Depends(get_ext_context)):\n"
        "    return ok({'msg': MSG, 'count': ctx.settings.get('count')})\n"
        "extension = PanelExtension(\n"
        "    id='greeter', version='1.0.0', title='Greeter',\n"
        "    nav=[NavItem(view='greeter', title='问候', group='工具', order=10)],\n"
        "    router=router, static_dir=Path(__file__).parent / 'static', entry='index.js',\n"
        "    settings_schema=Settings,\n"
        ")\n",
        encoding="utf-8",
    )

    mem_store = MemoryExtensionStateBackend()
    state = PanelState(
        token_provider=lambda: TOKEN,
        fail_delay=0,
        auto_load_builtin=True,
        ext_state=mem_store,
    )
    state.loader = ExtensionLoader(
        state,
        builtin_dir=builtin_dir,
        plugin_dirs=[plugin_dir],
        state_backend=mem_store,
    )
    app = create_app(state)
    client = TestClient(app, raise_server_exceptions=False)
    headers = auth_header(client)
    token = headers["Authorization"].split(" ", 1)[1]

    # 未登录访问清单返回 401
    assert client.get("/api/v1/extensions").status_code == 401

    with client:
        # 初始清单：extensions 已加载，greeter（第三方）默认 disabled
        listing = client.get("/api/v1/extensions", headers=headers)
        assert listing.status_code == 200
        payload = listing.json()["data"]
        assert payload["api_version"] == "1"
        by_id = {item["id"]: item for item in payload["extensions"]}
        assert by_id["extensions"]["status"] == "loaded"
        assert by_id["greeter"]["status"] == "disabled"
        assert by_id["greeter"]["enabled"] is False
        assert [n["view"] for n in payload["nav"]] == ["extensions"]

        # 禁用状态的扩展直接 reload 返回 409
        assert client.post("/api/v1/extensions/greeter/reload", headers=headers).status_code == 409
        # 核心管理扩展禁止被禁用
        assert client.post("/api/v1/extensions/extensions/disable", headers=headers).status_code == 400

        # 打开 WS 订阅 ext.changed，验证启用/设置/重载/禁用全流程推送
        with client.websocket_connect(
            "/api/v1/stream",
            subprotocols=["atri.v1", f"bearer.{token}"],
        ) as ws:
            assert ws.receive_json()["type"] == "ready"
            ws.send_json({"op": "subscribe", "topic": "ext.changed"})
            assert ws.receive_json()["type"] == "subscribed"

            # 1) 启用 greeter
            en = client.post("/api/v1/extensions/greeter/enable", headers=headers)
            assert en.status_code == 200
            assert en.json()["data"]["status"] == "loaded"
            assert en.json()["data"]["entry"].startswith("/static/ext/greeter/1.0.0+")
            ev1 = ws.receive_json()
            assert ev1["type"] == "event" and ev1["topic"] == "ext.changed"
            assert ev1["data"]["ext_id"] == "greeter" and ev1["data"]["action"] == "loaded"

            # 路由已生效
            say1 = client.get("/api/v1/ext/greeter/say", headers=headers)
            assert say1.status_code == 200 and say1.json()["data"] == {"msg": "hello-v1", "count": 3}

            # 2) 读取与修改设置（含 422 校验拦截）
            s_get = client.get("/api/v1/extensions/greeter/settings", headers=headers)
            assert s_get.status_code == 200
            assert s_get.json()["data"]["has_settings"] is True
            assert "count" in s_get.json()["data"]["schema"]["properties"]

            s_bad = client.put(
                "/api/v1/extensions/greeter/settings",
                headers=headers,
                json={"values": {"count": 999}},
            )
            assert s_bad.status_code == 422

            s_ok = client.put(
                "/api/v1/extensions/greeter/settings",
                headers=headers,
                json={"values": {"count": 9}},
            )
            assert s_ok.status_code == 200 and s_ok.json()["data"]["values"]["count"] == 9
            ev_set = ws.receive_json()
            assert ev_set["data"]["action"] == "settings_updated"

            # 3) 修改代码并调用 reload 管理接口
            old_entry = en.json()["data"]["entry"]
            text = (ext_dir / "extension.py").read_text(encoding="utf-8").replace("hello-v1", "hello-v2")
            (ext_dir / "extension.py").write_text(text, encoding="utf-8")
            (ext_dir / "static" / "index.js").write_text("export default { mount() { return 2; } };\n", encoding="utf-8")

            rel = client.post("/api/v1/extensions/greeter/reload", headers=headers)
            assert rel.status_code == 200
            assert rel.json()["data"]["entry"] != old_entry
            say2 = client.get("/api/v1/ext/greeter/say", headers=headers)
            assert say2.status_code == 200 and say2.json()["data"] == {"msg": "hello-v2", "count": 9}

            # 4) 禁用 greeter 后接口变 404，导航移除
            dis = client.post("/api/v1/extensions/greeter/disable", headers=headers)
            assert dis.status_code == 200 and dis.json()["data"]["status"] == "disabled"
            assert client.get("/api/v1/ext/greeter/say", headers=headers).status_code == 404


def test_m6_14_plugin_manager_panel_bridge(tmp_path) -> None:
    import logging
    from atribot.core.event_bus.bus import EventBus
    from atribot.core.pipeline.pipeline import Pipeline
    from atribot.core.platform.message_queue import MessageQueue
    from atribot.core.service_container import container
    from atribot.plugins.loader import PluginLoader
    from atribot.plugins.registry import unregister
    from atribot.web_panel.extensions import (
        ExtensionLoader,
        MemoryExtensionStateBackend,
    )

    if not container.exists("log"):
        container.register("log", logging.getLogger("atri-bot"))

    # 构造一个带 panel = PanelExtension(...) 的外部插件包
    plugins_root = tmp_path / "bot_plugins"
    pkg_dir = plugins_root / "bridge_demo"
    pkg_dir.mkdir(parents=True)
    (pkg_dir / "__init__.py").write_text(
        "from fastapi import APIRouter\n"
        "from atribot.plugins.plugin import Plugin\n"
        "from atribot.web_panel.core.response import ok\n"
        "from atribot.web_panel.extensions import PanelExtension\n"
        "\n"
        "VAL = 'p-v1'\n"
        "router = APIRouter()\n"
        "@router.get('/ping')\n"
        "async def ping():\n"
        "    return ok(VAL)\n"
        "\n"
        "class BridgeDemoPlugin(Plugin):\n"
        "    plugin_name = 'bridge_demo'\n"
        "    plugin_version = '1.0.0'\n"
        "    panel = PanelExtension(id='bridge_demo_panel', version='1.0.0', title='BridgeDemo', router=router)\n",
        encoding="utf-8",
    )

    import sys
    sys.path.insert(0, str(tmp_path))
    mod_path = "bot_plugins.bridge_demo"
    try:
        mem_store = MemoryExtensionStateBackend()
        state = PanelState(
            token_provider=lambda: TOKEN,
            fail_delay=0,
            auto_load_builtin=False,
            ext_state=mem_store,
        )
        state.loader = ExtensionLoader(
            state,
            builtin_dir=tmp_path / "empty_builtin",
            plugin_dirs=[],
            state_backend=mem_store,
        )
        app = create_app(state)
        client = TestClient(app, raise_server_exceptions=False)
        headers = auth_header(client)

        pipe = Pipeline()
        bus = EventBus(MessageQueue(), pipe)
        p_loader = PluginLoader(plugins_dir=plugins_root, event_bus=bus, pipeline=pipe)

        import importlib
        importlib.import_module(mod_path)

        with client:
            # 1) 插件加载时自动在活跃面板中登记（第三方默认 disabled）
            client.portal.call(p_loader.load_plugin, mod_path)
            rec = state.extensions.get("bridge_demo_panel")
            assert rec is not None and rec.status.value == "disabled"
            assert client.get("/api/v1/ext/bridge_demo_panel/ping", headers=headers).status_code == 404

            # 2) 在面板管理接口启用该插件面板 -> 路由立即通畅
            en = client.post("/api/v1/extensions/bridge_demo_panel/enable", headers=headers)
            assert en.status_code == 200 and en.json()["data"]["status"] == "loaded"
            r1 = client.get("/api/v1/ext/bridge_demo_panel/ping", headers=headers)
            assert r1.status_code == 200 and r1.json()["data"] == "p-v1"

            # 3) 插件热重载 -> 面板扩展自动随之热更新为新路由
            src = (pkg_dir / "__init__.py").read_text(encoding="utf-8").replace("p-v1", "p-v2")
            (pkg_dir / "__init__.py").write_text(src, encoding="utf-8")
            client.portal.call(p_loader.reload_plugin, mod_path)
            r2 = client.get("/api/v1/ext/bridge_demo_panel/ping", headers=headers)
            assert r2.status_code == 200 and r2.json()["data"] == "p-v2"

            # 4) 插件卸载 -> 面板扩展一并卸载
            client.portal.call(p_loader.unload_plugin, mod_path)
            assert state.extensions.get("bridge_demo_panel") is None
            assert client.get("/api/v1/ext/bridge_demo_panel/ping", headers=headers).status_code == 404
    finally:
        unregister(mod_path)
        for k in [k for k in list(sys.modules) if k == "bot_plugins" or k.startswith("bot_plugins.")]:
            sys.modules.pop(k, None)
        if str(tmp_path) in sys.path:
            sys.path.remove(str(tmp_path))


def test_m6_15_16_template_copy_and_builtin_extensions_page(tmp_path) -> None:
    import shutil
    from pathlib import Path
    from atribot.web_panel.app import PACKAGE_DIR
    from atribot.web_panel.extensions import (
        ExtensionLoader,
        MemoryExtensionStateBackend,
    )

    # 1. 验证真实 builtin/extensions 默认随应用启动加载，且静态入口可读
    real_state = PanelState(
        token_provider=lambda: TOKEN,
        fail_delay=0,
        ext_state=MemoryExtensionStateBackend(),
    )
    real_client = TestClient(create_app(real_state), raise_server_exceptions=False)
    real_headers = auth_header(real_client)
    with real_client:
        res = real_client.get("/api/v1/extensions", headers=real_headers)
        assert res.status_code == 200
        exts = {e["id"]: e for e in res.json()["data"]["extensions"]}
        assert "extensions" in exts
        assert exts["extensions"]["status"] == "loaded"
        entry_url = exts["extensions"]["entry"]
        assert entry_url
        js_resp = real_client.get(entry_url)
        assert js_resp.status_code == 200 and "atri-table" in js_resp.text

    # 2. 验证 M6.15 模板：复制 builtin/_template 并改名为 my_sample 即可零代码修改直接加载
    sandbox_builtin = tmp_path / "builtin"
    sandbox_builtin.mkdir()
    shutil.copytree(PACKAGE_DIR / "builtin" / "_template", sandbox_builtin / "my_sample")

    tpl_store = MemoryExtensionStateBackend()
    tpl_state = PanelState(
        token_provider=lambda: TOKEN,
        fail_delay=0,
        auto_load_builtin=True,
        ext_state=tpl_store,
    )
    tpl_state.loader = ExtensionLoader(
        tpl_state,
        builtin_dir=sandbox_builtin,
        plugin_dirs=[],
        state_backend=tpl_store,
    )
    tpl_client = TestClient(create_app(tpl_state), raise_server_exceptions=False)
    tpl_headers = auth_header(tpl_client)
    with tpl_client:
        hello = tpl_client.get("/api/v1/ext/my_sample/hello", headers=tpl_headers)
        assert hello.status_code == 200
        assert hello.json()["data"]["ext_id"] == "my_sample"
        assert hello.json()["data"]["calls"] == 1

        # 更新模板设置后再次调用接口，返回新问候语
        put_res = tpl_client.put(
            "/api/v1/extensions/my_sample/settings",
            headers=tpl_headers,
            json={"values": {"greeting": "来自测试的问候", "refresh_seconds": 15, "verbose": True}},
        )
        assert put_res.status_code == 200
        hello2 = tpl_client.get("/api/v1/ext/my_sample/hello", headers=tpl_headers)
        assert hello2.json()["data"]["greeting"] == "来自测试的问候"
        assert hello2.json()["data"]["calls"] == 2


# --- M7.1–M7.5 内置扩展迁移测试 -------------------------------------------


def _make_builtin_panel() -> tuple[PanelState, TestClient, dict]:
    from atribot.web_panel.extensions import MemoryExtensionStateBackend

    st = PanelState(
        token_provider=lambda: TOKEN,
        fail_delay=0,
        ext_state=MemoryExtensionStateBackend(),
    )
    cli = TestClient(create_app(st), raise_server_exceptions=False)
    headers = auth_header(cli)
    return st, cli, headers


def test_m7_builtin_manifest_and_dashboard(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace
    from atribot.web_panel.builtin.dashboard import service as dash_svc

    class FakeDB:
        async def execute_SQL(self, sql: str, args=None):
            if "token_statistics" in sql and "GROUP BY" in sql:
                return [
                    {
                        "date": "12-30",
                        "prompt_tokens": 120,
                        "completion_tokens": 80,
                        "cache_hit_tokens": 40,
                        "total_tokens": 200,
                    },
                    {
                        "date": "12-31",
                        "prompt_tokens": 300,
                        "completion_tokens": 150,
                        "cache_hit_tokens": 100,
                        "total_tokens": 450,
                    },
                ]
            if "token_statistics" in sql:
                return [{"prompt_tokens": 300, "completion_tokens": 150, "cache_hit_tokens": 100}]
            if "FROM user_group" in sql:
                return [{"c": 12}]
            if "FROM users" in sql:
                return [{"c": 58}]
            if "FROM atri_memory" in sql:
                return [{"c": 240}]
            if "FROM chat_context" in sql:
                return [{"c": 6}]
            if "CURRENT_DATE" in sql:
                return [{"c": 35}]
            return [{"c": 1024}]

    fake_cfg = SimpleNamespace(
        account=SimpleNamespace(id=10001, name="ATRI"),
        _raw_config={
            "model": {"connect": {"supplier": "openai", "model_name": "gpt-4o"}, "RAG": {"enable": True}},
            "platforms": {"napcat": {"connection_type": "WebSocket_client"}},
        },
    )
    monkeypatch.setattr(dash_svc, "_get_config", lambda: fake_cfg)
    monkeypatch.setattr(dash_svc, "_get_db", lambda: FakeDB())
    monkeypatch.setattr(
        dash_svc,
        "get_adapter_status",
        lambda: {"napcat": {"type": "napcat", "is_started": True, "is_connected": True}},
    )

    _, cli, headers = _make_builtin_panel()
    with cli:
        manifest = cli.get("/api/v1/extensions", headers=headers).json()["data"]
        loaded_ids = {e["id"] for e in manifest["extensions"] if e["status"] == "loaded"}
        assert {"dashboard", "personas", "memory", "data", "logs", "extensions"}.issubset(loaded_ids)

        st_res = cli.get("/api/v1/ext/dashboard/status", headers=headers)
        assert st_res.status_code == 200
        st_data = st_res.json()["data"]
        assert st_data["account_id"] == 10001
        assert st_data["model"] == "gpt-4o"
        assert st_data["platforms"]["napcat"]["is_connected"] is True

        stats_res = cli.get("/api/v1/ext/dashboard/stats", headers=headers)
        assert stats_res.status_code == 200
        stats = stats_res.json()["data"]
        assert stats["groups"] == 12
        assert stats["users"] == 58
        assert stats["today_tokens"] == 450

        tok_res = cli.get("/api/v1/ext/dashboard/stats/tokens?days=7", headers=headers)
        assert tok_res.status_code == 200
        assert len(tok_res.json()["data"]["items"]) == 2

        plat_res = cli.get("/api/v1/ext/dashboard/platforms", headers=headers)
        assert plat_res.status_code == 200
        assert plat_res.json()["data"]["items"][0]["name"] == "napcat"


def test_m7_2_personas_crud_and_path_safety(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    import json
    from types import SimpleNamespace
    from atribot.web_panel.builtin.personas import service as persona_svc

    persona_dir = tmp_path / "personas"
    persona_dir.mkdir()
    (persona_dir / "ATRI.txt").write_text("我是高性能的 ATRI", encoding="utf-8")

    cfg_file = tmp_path / "config.json"
    raw_cfg = {"ai_chat": {"playRole": "ATRI"}}
    cfg_file.write_text(json.dumps(raw_cfg), encoding="utf-8")

    fake_cfg = SimpleNamespace(
        file_path=SimpleNamespace(chat_manager=persona_dir),
        _raw_config=raw_cfg,
        config_file_path=cfg_file,
        ai_chat=SimpleNamespace(playRole="ATRI"),
    )
    fake_mgr = SimpleNamespace(
        play_role_list={"ATRI": "我是高性能的 ATRI"},
        default_play_role="ATRI",
        lifecycle_manager=SimpleNamespace(default_play_role="ATRI"),
    )
    fake_mgr.anew_character_settings = lambda: fake_mgr.play_role_list.update(
        {p.stem: p.read_text(encoding="utf-8") for p in persona_dir.glob("*.txt")}
    )

    monkeypatch.setattr(persona_svc, "_get_config", lambda: fake_cfg)
    monkeypatch.setattr(persona_svc, "_get_chat_manager", lambda: fake_mgr)

    _, cli, headers = _make_builtin_panel()
    with cli:
        # 1. 列表与读取
        ls = cli.get("/api/v1/ext/personas", headers=headers)
        assert ls.status_code == 200
        assert ls.json()["data"]["default"] == "ATRI"
        assert ls.json()["data"]["items"][0]["is_default"] is True

        detail = cli.get("/api/v1/ext/personas/ATRI", headers=headers)
        assert detail.status_code == 200
        assert detail.json()["data"]["content"] == "我是高性能的 ATRI"

        # 2. 新建、保存（带 .bak 备份）与重复创建拦截
        cr = cli.post("/api/v1/ext/personas", headers=headers, json={"key": "Neuro", "content": "v1"})
        assert cr.status_code == 200
        cr_dup = cli.post("/api/v1/ext/personas", headers=headers, json={"key": "Neuro", "content": "v2"})
        assert cr_dup.status_code == 409

        sv = cli.put("/api/v1/ext/personas/Neuro", headers=headers, json={"content": "v2-updated"})
        assert sv.status_code == 200 and sv.json()["data"]["refreshed"] is True
        assert (persona_dir / "Neuro.txt.bak").read_text(encoding="utf-8") == "v1"

        # 3. 默认人设禁止直接删除；切换默认后可删除旧人设
        del_def = cli.delete("/api/v1/ext/personas/ATRI", headers=headers)
        assert del_def.status_code == 409

        sw = cli.post("/api/v1/ext/personas/default", headers=headers, json={"key": "Neuro"})
        assert sw.status_code == 200
        assert fake_mgr.default_play_role == "Neuro"

        del_old = cli.delete("/api/v1/ext/personas/ATRI", headers=headers)
        assert del_old.status_code == 200
        assert not (persona_dir / "ATRI.txt").exists()
        assert (persona_dir / "ATRI.txt.bak").exists()

        # 4. 非法名称 / 越界拦截
        bad = cli.post("/api/v1/ext/personas", headers=headers, json={"key": "../evil", "content": "x"})
        assert bad.status_code == 400


def test_m7_3_memory_cursor_crud_and_consolidate_job(monkeypatch: pytest.MonkeyPatch) -> None:
    import time
    from atribot.web_panel.builtin.memory import service as mem_svc

    rows_store = [
        {
            "memory_id": i,
            "user_id": 1001,
            "group_id": 2001,
            "event_time": 1700000000 + i,
            "event": f"记忆条目 #{i}",
            "category": "fact" if i % 2 == 0 else "preference",
            "importance": 6,
            "credibility": 7,
            "access_count": i,
        }
        for i in range(1, 6)
    ]

    class FakeDB:
        async def execute_SQL(self, sql: str, args=()):
            # 模拟按 memory_id DESC 游标查询
            limit = int(args[-1])
            items = sorted(rows_store, key=lambda r: r["memory_id"], reverse=True)
            idx = 0
            if "memory_id <" in sql:
                cur_val = int(args[idx])
                idx += 1
                items = [r for r in items if r["memory_id"] < cur_val]
            if "::memory_category" in sql:
                cat = args[idx]
                idx += 1
                items = [r for r in items if r["category"] == cat]
            return items[:limit]

    class FakeVectorStore:
        async def batch_delete_memories(self, ids):
            before = len(rows_store)
            rows_store[:] = [r for r in rows_store if r["memory_id"] not in set(ids)]
            return before - len(rows_store)

    consolidated_calls = []

    class FakeMemorySystem:
        vector_store = FakeVectorStore()

        async def update_memory(self, memory_id: int, **kwargs) -> bool:
            for r in rows_store:
                if r["memory_id"] == memory_id:
                    for k, v in kwargs.items():
                        if v is not None:
                            r[k] = v
                    return True
            return False

        async def delete_memory(self, memory_id: int) -> bool:
            for idx, r in enumerate(rows_store):
                if r["memory_id"] == memory_id:
                    rows_store.pop(idx)
                    return True
            return False

        async def cleanup_expired_memories(self) -> None:
            consolidated_calls.append("cleanup")

        async def consolidate_memories(self, **kwargs) -> None:
            consolidated_calls.append(("consolidate", kwargs))

    monkeypatch.setattr(mem_svc, "_require_db", lambda: FakeDB())
    monkeypatch.setattr(mem_svc, "_get_memory_system", lambda: FakeMemorySystem())

    _, cli, headers = _make_builtin_panel()
    with cli:
        # 1. 游标分页：5 条记录，limit=2 -> 第一页 [5,4], next_cursor="4"；第二页 [3,2], next_cursor="2"
        p1 = cli.get("/api/v1/ext/memory?limit=2", headers=headers)
        assert p1.status_code == 200
        b1 = p1.json()
        assert [x["memory_id"] for x in b1["data"]] == [5, 4]
        assert b1["meta"]["page"]["next_cursor"] == "4"

        p2 = cli.get("/api/v1/ext/memory?limit=2&cursor=4", headers=headers)
        b2 = p2.json()
        assert [x["memory_id"] for x in b2["data"]] == [3, 2]
        assert b2["meta"]["page"]["next_cursor"] == "2"

        p3 = cli.get("/api/v1/ext/memory?limit=2&cursor=2", headers=headers)
        b3 = p3.json()
        assert [x["memory_id"] for x in b3["data"]] == [1]
        assert b3["meta"]["page"]["next_cursor"] is None

        # 2. 更新、单删、批删
        up = cli.put(
            "/api/v1/ext/memory/5",
            headers=headers,
            json={"event": "已修改记忆", "category": "knowledge", "importance": 9},
        )
        assert up.status_code == 200
        assert next(r for r in rows_store if r["memory_id"] == 5)["event"] == "已修改记忆"

        bad_cat = cli.put("/api/v1/ext/memory/5", headers=headers, json={"category": "invalid_cat"})
        assert bad_cat.status_code == 400

        d1 = cli.delete("/api/v1/ext/memory/1", headers=headers)
        assert d1.status_code == 200
        assert cli.delete("/api/v1/ext/memory/999", headers=headers).status_code == 404

        bd = cli.post("/api/v1/ext/memory/batch-delete", headers=headers, json={"ids": [2, 3]})
        assert bd.status_code == 200 and bd.json()["data"]["deleted"] == 2

        # 3. 记忆整理后台 Job：202 + GET /api/v1/jobs/{id} 可查到 succeeded
        job_res = cli.post(
            "/api/v1/ext/memory/consolidate",
            headers=headers,
            json={"cleanup_expired": True, "recent_days": 14, "threshold": 0.2},
        )
        assert job_res.status_code == 202
        job_id = job_res.json()["data"]["id"]

        for _ in range(30):
            jr = cli.get(f"/api/v1/jobs/{job_id}", headers=headers).json()["data"]
            if jr["status"] in ("succeeded", "failed"):
                break
            time.sleep(0.02)
        assert jr["status"] == "succeeded"
        assert consolidated_calls[0] == "cleanup"
        assert consolidated_calls[1][0] == "consolidate"
        assert consolidated_calls[1][1]["recent_days"] == 14


def test_m7_4_data_cursor_pages_and_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace
    from atribot.core.command.command_parsing import Command
    from atribot.web_panel.builtin.data import service as data_svc

    groups = [{"group_id": 100 + i, "group_name": f"测试群{i}"} for i in range(1, 5)]
    users = [
        {"user_id": 10001, "nickname": "RootUser", "last_updated": "2026-12-31 12:00:00", "permission_type": "administrator"},
        {"user_id": 10002, "nickname": "Alice", "last_updated": "2026-12-31 11:00:00", "permission_type": None},
        {"user_id": 10003, "nickname": "Bob", "last_updated": "2026-12-31 10:00:00", "permission_type": "blacklist"},
    ]
    messages = [
        {
            "sole_id": i,
            "message_id": 900 + i,
            "user_id": 10002,
            "group_id": 101,
            "time": 1700000000 + i,
            "message_content": f"hello {i}",
            "nickname": "Alice",
        }
        for i in range(1, 5)
    ]

    class FakeDB:
        async def execute_SQL(self, sql: str, args=()):
            limit = int(args[-1])
            if "FROM user_group" in sql:
                data = list(groups)
                if "group_id >" in sql:
                    data = [g for g in data if g["group_id"] > int(args[0])]
                return data[:limit]
            if "FROM users u" in sql:
                data = list(users)
                if "u.user_id >" in sql:
                    data = [u for u in data if u["user_id"] > int(args[0])]
                return data[:limit]
            if "FROM message m" in sql:
                data = sorted(messages, key=lambda m: m["sole_id"], reverse=True)
                if "m.sole_id <" in sql:
                    data = [m for m in data if m["sole_id"] < int(args[0])]
                return data[:limit]
            return []

    monkeypatch.setattr(data_svc, "_require_db", lambda: FakeDB())
    monkeypatch.setattr(data_svc, "_get_config", lambda: SimpleNamespace(_raw_config={"root_user_id": 10001}))

    async def _dummy_handler(message_data, arg1: str = "x") -> None:
        return None

    fake_cmd_sys = SimpleNamespace(
        command_registry={
            "help": Command(name="help", handler=_dummy_handler, description="查看帮助", aliases=["h"], authority_level=1),
            "reload": Command(name="reload", handler=_dummy_handler, description="热重载命令", authority_level=3),
            "ban": Command(name="ban", handler=_dummy_handler, description="群禁言", authority_level=2),
        }
    )
    from atribot.core.command.command_parsing import CommandSystem
    from atribot.core.service_container import container

    orig_get_by_type = container.get_by_type

    def _patched_get_by_type(cls):
        if cls is CommandSystem:
            return fake_cmd_sys
        return orig_get_by_type(cls)

    monkeypatch.setattr(container, "get_by_type", _patched_get_by_type)

    _, cli, headers = _make_builtin_panel()
    with cli:
        g1 = cli.get("/api/v1/ext/data/groups?limit=2", headers=headers).json()
        assert [x["group_id"] for x in g1["data"]] == [101, 102]
        assert g1["meta"]["page"]["next_cursor"] == "102"
        g2 = cli.get("/api/v1/ext/data/groups?limit=2&cursor=102", headers=headers).json()
        assert [x["group_id"] for x in g2["data"]] == [103, 104]
        assert g2["meta"]["page"]["next_cursor"] is None

        u1 = cli.get("/api/v1/ext/data/users?limit=2", headers=headers).json()
        assert u1["data"][0]["is_root"] is True
        assert u1["data"][1]["is_root"] is False
        assert u1["meta"]["page"]["next_cursor"] == "10002"

        m1 = cli.get("/api/v1/ext/data/messages?limit=2", headers=headers).json()
        assert [x["sole_id"] for x in m1["data"]] == [4, 3]
        assert m1["meta"]["page"]["next_cursor"] == "3"

        c1 = cli.get("/api/v1/ext/data/commands?limit=2", headers=headers).json()
        assert [x["name"] for x in c1["data"]] == ["ban", "help"]
        assert c1["meta"]["page"]["next_cursor"] == "help"
        c2 = cli.get("/api/v1/ext/data/commands?limit=2&cursor=help", headers=headers).json()
        assert [x["name"] for x in c2["data"]] == ["reload"]
        assert c2["meta"]["page"]["next_cursor"] is None


def test_m7_5_logs_files_history_and_redaction(tmp_path) -> None:
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    sample = "\n".join(
        [
            "12-31 10:00:01 [INFO] atri-bot.Core | 系统启动正常",
            "12-31 10:00:02 [WARNING] atri-bot.HTTP | Authorization: Bearer super-secret-token-value",
            "12-31 10:00:03 [ERROR] atri-bot.DB | 查询异常",
            "Traceback (most recent call last):",
            "  ValueError: bad query",
            "12-31 10:00:04 [INFO] atri-bot.Chat | 收到群聊消息",
        ]
    )
    (log_dir / "atri_log_").write_text(sample, encoding="utf-8")

    st, cli, headers = _make_builtin_panel()
    with cli:
        rec = st.extensions.get("logs")
        assert rec is not None and rec.context is not None
        rec.context.data["log_dir"] = log_dir

        files_res = cli.get("/api/v1/ext/logs/files", headers=headers)
        assert files_res.status_code == 200
        files = files_res.json()["data"]["items"]
        assert len(files) == 1 and files[0]["name"] == "atri_log_" and files[0]["is_current"] is True

        # 分页读取最近 2 条 -> 应拿到 seq 3 (ERROR 含合并堆栈) 和 seq 4 (INFO)，且 next_cursor="3"
        h1 = cli.get("/api/v1/ext/logs/history?file=atri_log_&limit=2", headers=headers)
        assert h1.status_code == 200
        b1 = h1.json()
        assert len(b1["data"]) == 2
        assert b1["data"][0]["level"] == "ERROR"
        assert "ValueError: bad query" in b1["data"][0]["message"]
        assert b1["meta"]["page"]["next_cursor"] == "3"

        # 向前翻页 cursor=3 -> 拿到 seq 1 与 seq 2，且 Bearer 令牌已被脱敏
        h2 = cli.get("/api/v1/ext/logs/history?file=atri_log_&limit=2&cursor=3", headers=headers)
        b2 = h2.json()
        assert len(b2["data"]) == 2
        assert "super-secret-token-value" not in b2["data"][1]["message"]
        assert b2["meta"]["page"]["next_cursor"] is None

        # 级别过滤与路径穿越拦截
        err_only = cli.get("/api/v1/ext/logs/history?file=atri_log_&level=ERROR", headers=headers).json()
        assert len(err_only["data"]) == 1 and err_only["data"][0]["level"] == "ERROR"

        bad = cli.get("/api/v1/ext/logs/history?file=../pyproject.toml", headers=headers)
        assert bad.status_code == 400


# --- M7.6–M7.14（除 chat）新增内置扩展测试 & v2 默认开启校验 ---------------


def test_all_builtin_extensions_loaded_and_admin_redirect() -> None:
    from atribot.core.atri_config import CONFIG_DEFAULTS

    assert "v2" not in CONFIG_DEFAULTS["web_panel"]

    _, cli, headers = _make_builtin_panel()
    with cli:
        manifest = cli.get("/api/v1/extensions", headers=headers).json()["data"]
        loaded_ids = {e["id"] for e in manifest["extensions"] if e["status"] == "loaded"}
        expected = {
            "dashboard",
            "personas",
            "memory",
            "data",
            "logs",
            "extensions",
            "config",
            "supplier",
            "mcp",
            "tools",
            "sandbox",
            "terminal",
            "database",
            "chat",
            "system",
        }
        assert expected.issubset(loaded_ids)

        # 旧版 /admin/ 兼容跳转根路径
        redir = cli.get("/admin/", follow_redirects=False)
        assert redir.status_code == 302
        assert redir.headers["location"] == "/"


def test_m7_6_7_8_config_supplier_mcp_crud_mask_and_rollback(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json
    from types import SimpleNamespace
    from atribot.web_panel.core import config_io

    cfg_path = tmp_path / "config.json"
    supplier_path = tmp_path / "supplier_config.json"
    mcp_path = tmp_path / "mcp_server.json"

    initial_main = {
        "platforms": {
            "napcat": {
                "adapter": "onebot",
                "connection_type": "WebSocket_client",
                "access_token": "secret-napcat-token",
                "url": "127.0.0.1:8888",
                "enabled": True,
            }
        },
        "root_user_id": 10001,
        "database": {
            "host": "127.0.0.1",
            "port": 5432,
            "user": "postgres",
            "password": "db-real-password",
            "database": "atri",
        },
        "web_panel": {
            "enable": True,
            "host": "127.0.0.1",
            "port": 5308,
            "access_token": "panel-real-secret",
            "mask_secrets": True,
        },
        "tool_presets": {
            "group_chat": {"default": ["web_search", "tool_search"], "deferred": ["web_extract"]}
        },
    }
    cfg_path.write_text(json.dumps(initial_main), encoding="utf-8")

    initial_supplier = {
        "api": [
            {
                "name": "deepseek",
                "base_url": "https://api.deepseek.com/v1",
                "api_key": "sk-real-deepseek-key",
                "models": {"deepseek-chat": {"visual_sense": False}},
            }
        ]
    }
    supplier_path.write_text(json.dumps(initial_supplier), encoding="utf-8")

    initial_mcp = {
        "mcpServers": {
            "fetch-srv": {
                "active": True,
                "command": "uvx",
                "args": ["mcp-server-fetch"],
                "env": {"API_SECRET": "mcp-real-secret"},
            }
        }
    }
    mcp_path.write_text(json.dumps(initial_mcp), encoding="utf-8")

    reloaded_sections: list[str] = []

    class FakeAtriConfig:
        config_file_path = cfg_path
        file_path = SimpleNamespace(
            supplier_config_path=supplier_path,
            mcp_config=mcp_path,
        )
        _raw_config = dict(initial_main)

        def reload_section(self, key: str) -> None:
            disk = json.loads(cfg_path.read_text(encoding="utf-8"))
            self._raw_config[key] = disk.get(key)
            reloaded_sections.append(key)

    fake_cfg = FakeAtriConfig()
    monkeypatch.setattr(config_io, "get_config", lambda: fake_cfg)

    _, cli, headers = _make_builtin_panel()
    with cli:
        # 1) M7.6 ConfigSchema -> JSON Schema + 读取自动打码 + 保存还原密钥 + 热重载 + 回滚
        schema_res = cli.get("/api/v1/ext/config/schema", headers=headers)
        assert schema_res.status_code == 200
        sec_ids = [s["id"] for s in schema_res.json()["data"]["sections"]]
        assert {"basic", "platforms", "model", "ai_chat", "sand_box", "database", "web_panel"}.issubset(sec_ids)

        c_get = cli.get("/api/v1/ext/config", headers=headers).json()["data"]
        assert c_get["masked"] is True
        assert c_get["data"]["database"]["password"] == "__KEEP__"
        assert c_get["data"]["platforms"]["napcat"]["access_token"] == "__KEEP__"

        edited = dict(c_get["data"])
        edited["root_user_id"] = 20002
        c_put = cli.put("/api/v1/ext/config", headers=headers, json={"data": edited})
        assert c_put.status_code == 200
        assert "root_user_id" in c_put.json()["data"]["hot_reloaded"]

        on_disk = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert on_disk["root_user_id"] == 20002
        assert on_disk["database"]["password"] == "db-real-password"
        assert on_disk["platforms"]["napcat"]["access_token"] == "secret-napcat-token"

        rb = cli.post("/api/v1/ext/config/rollback", headers=headers)
        assert rb.status_code == 200
        assert json.loads(cfg_path.read_text(encoding="utf-8"))["root_user_id"] == 10001

        # 2) M7.7 Supplier 读取打码、修改保存还原密钥、校验拦截
        s_get = cli.get("/api/v1/ext/supplier", headers=headers).json()["data"]
        assert s_get["data"]["api"][0]["api_key"] == "__KEEP__"

        s_data = s_get["data"]
        s_data["api"][0]["models"]["deepseek-reasoner"] = {"visual_sense": False}
        s_put = cli.put("/api/v1/ext/supplier", headers=headers, json={"data": s_data})
        assert s_put.status_code == 200
        s_disk = json.loads(supplier_path.read_text(encoding="utf-8"))
        assert s_disk["api"][0]["api_key"] == "sk-real-deepseek-key"
        assert "deepseek-reasoner" in s_disk["api"][0]["models"]

        bad_sup = cli.put("/api/v1/ext/supplier", headers=headers, json={"data": {"api": []}})
        assert bad_sup.status_code == 400

        # 3) M7.8 MCP 读取打码、重命名保留 env 旧密钥、回滚
        m_get = cli.get("/api/v1/ext/mcp", headers=headers).json()["data"]
        assert m_get["data"]["mcpServers"]["fetch-srv"]["env"]["API_SECRET"] == "__KEEP__"

        srv = dict(m_get["data"]["mcpServers"]["fetch-srv"])
        srv["__prev_name__"] = "fetch-srv"
        m_put = cli.put("/api/v1/ext/mcp", headers=headers, json={"data": {"mcpServers": {"fetch-v2": srv}}})
        assert m_put.status_code == 200
        m_disk = json.loads(mcp_path.read_text(encoding="utf-8"))
        assert m_disk["mcpServers"]["fetch-v2"]["env"]["API_SECRET"] == "mcp-real-secret"


def test_m7_9_10_11_12_14_tools_database_terminal_system(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json
    from types import SimpleNamespace
    from atribot.LLMchat.MCP.tool_model import LocalTool
    from atribot.web_panel.builtin.database import service as db_svc
    from atribot.web_panel.builtin.system import service as sys_svc
    from atribot.web_panel.builtin.tools import service as tools_svc
    from atribot.web_panel.core import config_io

    cfg_path = tmp_path / "config.json"
    raw_cfg = {
        "tool_presets": {"webui": {"default": ["echo_tool"], "deferred": []}},
        "web_panel": {"db_console_readonly": True},
        "database": {"host": "127.0.0.1", "port": 5432, "user": "postgres", "database": "atri"},
    }
    cfg_path.write_text(json.dumps(raw_cfg), encoding="utf-8")
    fake_cfg = SimpleNamespace(
        config_file_path=cfg_path,
        file_path=SimpleNamespace(mcp_config=tmp_path / "mcp.json"),
        _raw_config=raw_cfg,
        account=SimpleNamespace(id=12345, name="ATRI"),
        reload_section=lambda k: None,
    )
    monkeypatch.setattr(config_io, "get_config", lambda: fake_cfg)

    # M7.9 Tools mock
    async def _echo_handler(word: str = "hi") -> dict:
        return {"echo": word}

    echo_tool = LocalTool(
        name="echo_tool",
        description="回显测试工具",
        parameters={"type": "object", "properties": {"word": {"type": "string"}}},
        handler=_echo_handler,
    )

    class FakeToolCalls:
        _registry = SimpleNamespace(
            func_list=[echo_tool],
            get_func=lambda n: echo_tool if n == "echo_tool" else None,
        )
        _preset_manager = SimpleNamespace(presets={}, deferred={})

        def reload_local_tools(self):
            return ["echo_tool"]

        async def calls(self, name: str, args_json: str, msg_data=None):
            return await _echo_handler(**json.loads(args_json))

    monkeypatch.setattr(tools_svc, "_tool_calls_service", lambda: FakeToolCalls())

    # M7.12 Database mock
    class FakeDB:
        async def execute_SQL(self, sql: str, args=()):
            if "pg_database_size" in sql:
                return [{"version": "PostgreSQL 16", "db_name": "atri", "db_size": "12 MB", "uptime": "1d", "connections": 3}]
            if "FROM pg_class" in sql:
                return [{"table_name": "users", "row_estimate": 10, "size_bytes": 8192, "size_pretty": "8192 bytes", "column_count": 2, "comment": None}]
            return [{"id": 1, "name": "ATRI"}]

    monkeypatch.setattr(db_svc, "_get_db", lambda: FakeDB())

    # M7.14 System stop mock（拦截真实 SIGINT）
    stopped_called: list[bool] = []
    monkeypatch.setattr(sys_svc, "schedule_graceful_stop", lambda delay=0.3: (stopped_called.append(True) or {"status": "stopping"}))

    _, cli, headers = _make_builtin_panel()
    token = headers["Authorization"].split(" ", 1)[1]

    with cli:
        # 1) Tools 列表、测试调用、预设保存校验
        t_list = cli.get("/api/v1/ext/tools", headers=headers).json()["data"]
        assert t_list["available"] is True and t_list["tools"][0]["name"] == "echo_tool"

        t_inv = cli.post("/api/v1/ext/tools/test", headers=headers, json={"name": "echo_tool", "arguments": {"word": "atri"}})
        assert t_inv.status_code == 200 and t_inv.json()["data"]["result"] == {"echo": "atri"}

        # deferred 非空但缺少 tool_search 时应被 400 拒绝
        bad_preset = cli.put(
            "/api/v1/ext/tools/presets",
            headers=headers,
            json={"presets": {"webui": {"default": ["echo_tool"], "deferred": ["web_extract"]}}},
        )
        assert bad_preset.status_code == 400

        ok_preset = cli.put(
            "/api/v1/ext/tools/presets",
            headers=headers,
            json={"presets": {"webui": {"default": ["echo_tool", "tool_search"], "deferred": ["web_extract"]}}},
        )
        assert ok_preset.status_code == 200

        # 2) Database 状态、只读拦截写语句与允许 SELECT
        db_st = cli.get("/api/v1/ext/database/status", headers=headers).json()["data"]
        assert db_st["available"] is True and db_st["readonly"] is True

        db_write = cli.post("/api/v1/ext/database/query", headers=headers, json={"sql": "DELETE FROM users"})
        assert db_write.status_code == 403

        db_sel = cli.post("/api/v1/ext/database/query", headers=headers, json={"sql": "SELECT id, name FROM users"})
        assert db_sel.status_code == 200
        assert db_sel.json()["data"]["ok"] is True and db_sel.json()["data"]["row_count"] == 1

        # 3) Terminal 目标列表 + WebSocket 鉴权握手与命令执行
        targets = cli.get("/api/v1/ext/terminal/targets", headers=headers).json()["data"]
        assert targets["targets"][0]["id"] == "host"

        with cli.websocket_connect(
            "/api/v1/ext/terminal/ws",
            subprotocols=["atri.v1", f"bearer.{token}"],
        ) as ws:
            hello = ws.receive_json()
            assert hello["type"] == "hello" and hello["target"] == "host"
            ws.send_json({"type": "ping"})
            assert ws.receive_json()["type"] == "pong"

        # 4) System 信息与优雅关闭
        sys_info = cli.get("/api/v1/ext/system/info", headers=headers).json()["data"]
        assert sys_info["account"]["name"] == "ATRI"
        sys_stop = cli.post("/api/v1/ext/system/stop", headers=headers)
        assert sys_stop.status_code == 200 and stopped_called == [True]


# --- M7.13a–f 内置 AI 聊天扩展（会话 CRUD、chat.<id> 流推送、附件安全上传与后台通知回流） ---


def test_m7_13a_chat_sessions_crud_and_static_entry(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json
    from types import SimpleNamespace
    from atribot.web_panel.core import config_io
    from atribot.web_panel.services import chat_service

    # 隔离会话表与配置
    monkeypatch.setattr(chat_service.registry, "sessions", {})
    db_rows: dict[int, dict] = {}

    class FakeChatDB:
        async def execute_SQL(self, sql: str, args=()):
            if "SELECT user_id FROM chat_context" in sql:
                return [{"user_id": k} for k in sorted(db_rows)]
            if "SELECT user_id, play_role" in sql:
                return [
                    {
                        "user_id": k,
                        "play_role": v["play_role"],
                        "total_tokens": v["total_tokens"],
                        "last_updated": "2027-01-01 00:00:00",
                        "context_data": v["context_data"],
                    }
                    for k, v in sorted(db_rows.items())
                ]
            if "SELECT context_data, play_role" in sql:
                sid = int(args[0])
                return [db_rows[sid]] if sid in db_rows else []
            if "INSERT INTO chat_context" in sql:
                sid = int(args[0])
                db_rows[sid] = {
                    "context_data": json.loads(args[1]),
                    "total_tokens": int(args[2]),
                    "play_role": args[3],
                    "last_updated": "2027-01-01 00:00:00",
                }
                return []
            if "DELETE FROM chat_context" in sql:
                db_rows.pop(int(args[0]), None)
                return []
            return []

    monkeypatch.setattr(chat_service, "_db", lambda: FakeChatDB())

    personas_dir = tmp_path / "personas"
    personas_dir.mkdir()
    (personas_dir / "atri.txt").write_text("我是高性能的亚托莉", encoding="utf-8")

    cfg_path = tmp_path / "config.json"
    raw_cfg = {
        "model": {"connect": {"supplier": "mock_sup", "model_name": "mock-gpt"}, "chat_parameter": {"temperature": 0.5}},
        "ai_chat": {"playRole": "atri"},
        "tool_presets": {"webui": ["web_search"]},
    }
    cfg_path.write_text(json.dumps(raw_cfg), encoding="utf-8")
    fake_cfg = SimpleNamespace(
        config_file_path=cfg_path,
        file_path=SimpleNamespace(
            project_root=tmp_path,
            chat_manager=personas_dir,
            supplier_config_path=tmp_path / "supplier.json",
        ),
        model=SimpleNamespace(chat_parameter={"temperature": 0.5}),
        _raw_config=raw_cfg,
        reload_section=lambda k: None,
    )
    monkeypatch.setattr(chat_service, "_try_get_config", lambda: fake_cfg)
    monkeypatch.setattr(config_io, "get_config", lambda: fake_cfg)

    st, cli, headers = _make_builtin_panel()
    with cli:
        # 1) 前端静态入口与 CSS 可正常加载
        rec = st.extensions.get("chat")
        assert rec is not None and rec.asset_version
        js_res = cli.get(f"/static/ext/chat/{rec.asset_version}/index.js")
        css_res = cli.get(f"/static/ext/chat/{rec.asset_version}/style.css")
        assert js_res.status_code == 200 and "setSafeHtml" in js_res.text
        assert css_res.status_code == 200 and ".atri-chat-root" in css_res.text

        # 2) 启动信息与 webui 工具预设更新
        info = cli.get("/api/v1/ext/chat/info", headers=headers).json()["data"]
        assert info["defaults"]["supplier"] == "mock_sup"
        assert info["defaults"]["persona"] == "atri"
        assert any(p["key"] == "atri" and p["is_default"] for p in info["personas"])

        bad_tools = cli.put(
            "/api/v1/ext/chat/tools",
            headers=headers,
            json={"tools": ["web_search"], "deferred": ["run_command"]},
        )
        assert bad_tools.status_code == 400

        ok_tools = cli.put(
            "/api/v1/ext/chat/tools",
            headers=headers,
            json={"tools": ["web_search", "tool_search"], "deferred": ["run_command"]},
        )
        assert ok_tools.status_code == 200
        assert ok_tools.json()["data"]["deferred"] == ["run_command"]

        # 3) 会话创建（最小空闲 ID 分配）、读取、列表、删除与 ID 复用
        s1 = cli.post("/api/v1/ext/chat/sessions", headers=headers, json={"persona_key": "atri"}).json()["data"]
        s2 = cli.post("/api/v1/ext/chat/sessions", headers=headers, json={"persona_key": "none"}).json()["data"]
        assert s1["id"] == 1 and s2["id"] == 2

        ov = cli.get("/api/v1/ext/chat/sessions", headers=headers).json()["data"]["items"]
        assert [x["id"] for x in ov] == [1, 2]

        del_res = cli.delete("/api/v1/ext/chat/sessions/1", headers=headers)
        assert del_res.status_code == 200 and del_res.json()["data"]["deleted"] == 1
        assert cli.get("/api/v1/ext/chat/sessions/1", headers=headers).status_code == 404

        # 再次新建应复用刚释放的最小空闲 ID = 1
        s3 = cli.post("/api/v1/ext/chat/sessions", headers=headers).json()["data"]
        assert s3["id"] == 1

        # 模拟仅落库未在内存的会话自动恢复
        db_rows[5] = {
            "context_data": [
                {"role": "user", "content": "你好亚托莉"},
                {"role": "assistant", "content": "你好呀主人！"},
            ],
            "total_tokens": 42,
            "play_role": "atri",
            "last_updated": "2027-01-01 00:00:00",
        }
        restored = cli.get("/api/v1/ext/chat/sessions/5", headers=headers).json()["data"]
        assert restored["id"] == 5 and restored["title"] == "你好亚托莉"
        assert len(restored["items"]) == 2


def test_m7_13b_chat_stream_topic_edit_and_stop(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    from types import SimpleNamespace
    from atribot.web_panel.services import chat_service

    monkeypatch.setattr(chat_service.registry, "sessions", {})
    monkeypatch.setattr(
        chat_service,
        "get_supplier_manager",
        lambda: SimpleNamespace(connections={"mock": SimpleNamespace(model_dict={"m1": {}})}),
    )

    class _FakeEvent:
        def __init__(self, d: dict) -> None:
            self._d = d

        def to_dict(self) -> dict:
            return dict(self._d)

    slow_mode = {"enabled": False}

    class _FakeRunner:
        def __init__(self, session) -> None:
            self.session = session

        async def run(self, max_turns: int = 20):
            if slow_mode["enabled"]:
                yield _FakeEvent({"event_type": "TEXT_DELTA", "step_index": 0, "delta": "正在长考"})
                await asyncio.sleep(5.0)
                return
            last_user = self.session.context.messages[-1].content
            yield _FakeEvent({"event_type": "REASONING_DELTA", "step_index": 0, "delta": "先想一下"})
            yield _FakeEvent({"event_type": "TEXT_DELTA", "step_index": 0, "delta": f"回复:{last_user}"})
            yield _FakeEvent(
                {
                    "event_type": "STEP_SUMMARY",
                    "step_index": 0,
                    "content": f"回复:{last_user}",
                    "tool_calls": [],
                    "usage": {"total_tokens": 18},
                }
            )
            yield _FakeEvent(
                {
                    "event_type": "RUN_SUMMARY",
                    "finish_reason": "completed",
                    "total_content": f"回复:{last_user}",
                    "total_usage": {"total_tokens": 18},
                }
            )

    monkeypatch.setattr(
        chat_service,
        "_create_sub_agent_runner",
        lambda session, supplier, model, kwargs: _FakeRunner(session),
    )

    _, cli, headers = _make_builtin_panel()
    token = headers["Authorization"].split(" ", 1)[1]

    with cli:
        sess = cli.post("/api/v1/ext/chat/sessions", headers=headers).json()["data"]
        sid = sess["id"]

        with cli.websocket_connect(
            "/api/v1/stream",
            subprotocols=["atri.v1", f"bearer.{token}"],
        ) as ws:
            assert ws.receive_json()["type"] == "ready"
            ws.send_json({"op": "subscribe", "topic": f"chat.{sid}"})
            assert ws.receive_json()["type"] == "subscribed"

            # 空消息校验
            empty_resp = cli.post(
                f"/api/v1/ext/chat/sessions/{sid}/messages",
                headers=headers,
                json={"text": "   ", "files": []},
            )
            assert empty_resp.status_code == 400

            # 发送首轮消息并从 chat.<sid> 主题接收完整流式事件
            send_resp = cli.post(
                f"/api/v1/ext/chat/sessions/{sid}/messages",
                headers=headers,
                json={
                    "text": "第一问",
                    "nonce": "n1",
                    "settings": {"supplier": "mock", "model": "m1", "persona_key": "none"},
                },
            )
            assert send_resp.status_code == 200

            received: list[dict] = []
            for _ in range(12):
                msg = ws.receive_json()
                if msg.get("type") == "event" and msg.get("topic") == f"chat.{sid}":
                    received.append(msg["data"])
                    if msg["data"].get("type") == "done":
                        break

            types = [x["type"] for x in received]
            assert "user_message" in types
            assert "event" in types
            assert types[-1] == "done"
            text_deltas = [
                x["event"]["delta"]
                for x in received
                if x["type"] == "event" and x["event"].get("event_type") == "TEXT_DELTA"
            ]
            assert "".join(text_deltas) == "回复:第一问"

            # 编辑回退并重发 (resend=True)
            edit_resp = cli.post(
                f"/api/v1/ext/chat/sessions/{sid}/edit",
                headers=headers,
                json={
                    "um_index": 0,
                    "text": "改后第一问",
                    "resend": True,
                    "settings": {"supplier": "mock", "model": "m1", "persona_key": "none"},
                },
            )
            assert edit_resp.status_code == 200 and edit_resp.json()["data"]["regenerating"] is True

            regen_events: list[dict] = []
            for _ in range(15):
                msg = ws.receive_json()
                if msg.get("type") == "event" and msg.get("topic") == f"chat.{sid}":
                    regen_events.append(msg["data"])
                    if msg["data"].get("type") == "done":
                        break
            assert any(x.get("type") == "history" for x in regen_events)
            detail = cli.get(f"/api/v1/ext/chat/sessions/{sid}", headers=headers).json()["data"]
            assert detail["items"][0]["text"] == "改后第一问"
            assert detail["items"][1]["text"] == "回复:改后第一问"

            # 慢生成期间并发发送应返 409，调用 /stop 应优雅中断并以 stopped 收尾
            slow_mode["enabled"] = True
            s_slow = cli.post(
                f"/api/v1/ext/chat/sessions/{sid}/messages",
                headers=headers,
                json={
                    "text": "慢请求",
                    "settings": {"supplier": "mock", "model": "m1", "persona_key": "none"},
                },
            )
            assert s_slow.status_code == 200

            # 等收到第一帧输出确保任务已在跑
            for _ in range(10):
                msg = ws.receive_json()
                if (
                    msg.get("type") == "event"
                    and msg["data"].get("type") == "event"
                    and msg["data"]["event"].get("event_type") == "TEXT_DELTA"
                ):
                    break

            busy_resp = cli.post(
                f"/api/v1/ext/chat/sessions/{sid}/messages",
                headers=headers,
                json={"text": "抢发", "settings": {"supplier": "mock", "model": "m1"}},
            )
            assert busy_resp.status_code == 409

            stop_resp = cli.post(f"/api/v1/ext/chat/sessions/{sid}/stop", headers=headers)
            assert stop_resp.status_code == 200 and stop_resp.json()["data"]["stopping"] is True

            stop_done = None
            for _ in range(12):
                msg = ws.receive_json()
                if msg.get("type") == "event" and msg["data"].get("type") == "done":
                    stop_done = msg["data"]
                    break
            assert stop_done is not None and stop_done["finish_reason"] == "stopped"


def test_m7_13c_chat_attachments_upload_limits_and_sanitization(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from atribot.web_panel.services import chat_service

    upload_folder = tmp_path / "uploads"
    chat_service.set_upload_dir_override(upload_folder)
    monkeypatch.setattr(chat_service, "_attachments", {})

    try:
        _, cli, headers = _make_builtin_panel()
        with cli:
            # 1) 正常上传 PNG，校验随机文件名落盘、路径穿越净化与受鉴权下载
            png_bytes = b"\x89PNG\r\n\x1a\n" + b"0" * 64
            up = cli.post(
                "/api/v1/ext/chat/attachments",
                headers=headers,
                files={"file": ("../../evil_name.png", png_bytes, "image/png")},
            )
            assert up.status_code == 200
            f_brief = up.json()["data"]["file"]
            assert f_brief["name"] == "evil_name.png"
            assert f_brief["kind"] == "image"
            assert f_brief["mime"] == "image/png"

            saved_files = list(upload_folder.iterdir())
            assert len(saved_files) == 1
            assert saved_files[0].name == f"{f_brief['id']}.png"
            assert "evil_name" not in saved_files[0].name

            # 未带 Bearer 访问附件应被 401 拒绝
            unauth_dl = cli.get(f_brief["url"])
            assert unauth_dl.status_code == 401

            dl = cli.get(f_brief["url"], headers=headers)
            assert dl.status_code == 200
            assert dl.content == png_bytes
            assert dl.headers["Content-Security-Policy"] == "default-src 'none'"

            # 2) HTML/SVG 伪装成 image/png 上传时，服务端绝不信任客户端 content_type，一律降级为 octet-stream
            xss_up = cli.post(
                "/api/v1/ext/chat/attachments",
                headers=headers,
                files={"file": ("payload.html", b"<script>alert(1)</script>", "image/png")},
            )
            assert xss_up.status_code == 200
            assert xss_up.json()["data"]["file"]["mime"] == "application/octet-stream"

            # 3) 超出类别大小上限返回 413
            monkeypatch.setattr(chat_service, "IMAGE_LIMIT", 32)
            too_big = cli.post(
                "/api/v1/ext/chat/attachments",
                headers=headers,
                files={"file": ("huge.png", png_bytes, "image/png")},
            )
            assert too_big.status_code == 413
            assert too_big.json()["error"]["code"] == "chat.attachment_too_large"
    finally:
        chat_service.set_upload_dir_override(None)


@pytest.mark.asyncio
async def test_m7_13_background_tool_routes_to_v2_chat_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from atribot.LLMchat.MCP.background_tool import BackgroundOrigin, BackgroundTaskCoordinator
    from atribot.web_panel.services import chat_service

    monkeypatch.setattr(chat_service.registry, "sessions", {})
    session = chat_service.ChatSession(777)
    session.last_settings = {"supplier": "mock", "model": "m1"}
    chat_service.registry.sessions[777] = session

    captured: list[tuple[int, str]] = []

    async def _fake_bg_turn(session, text: str, settings: dict, source: str = "后台任务完成通知") -> bool:
        captured.append((session.id, text))
        return True

    monkeypatch.setattr(chat_service, "start_background_notification_turn", _fake_bg_turn)

    ev = chat_service.WebuiMessageEvent(777)
    origin = BackgroundOrigin.from_message_data(ev)
    assert origin.session_key == "webui:777"
    assert origin.webui_generation_id == session.generation_id

    coord = BackgroundTaskCoordinator()
    try:
        await coord._deliver_webui_notification(777, "子代理任务已完成", generation_id=session.generation_id)
        pump = coord._webui_pumps.get(777)
        if pump is not None:
            await pump
        assert captured == [(777, "子代理任务已完成")]
    finally:
        await coord.cleanup()
        chat_service.registry.sessions.pop(777, None)


# --- M8.2 受鉴权动态 OpenAPI 与同源文档页 ---


def test_m8_2_openapi_json_requires_auth_and_aggregates_extensions() -> None:
    _, cli, headers = _make_builtin_panel()
    with cli:
        # 1) 未鉴权访问 openapi.json 一律 401
        unauth = cli.get("/api/v1/openapi.json")
        assert unauth.status_code == 401

        # 2) 登录后返回完整规范：包含主应用路径、安全方案与已加载扩展路由
        resp = cli.get("/api/v1/openapi.json", headers=headers)
        assert resp.status_code == 200
        spec = resp.json()
        assert spec["openapi"].startswith("3.")
        assert "BearerAuth" in spec["components"]["securitySchemes"]
        paths = spec["paths"]

        # 核心路径
        assert "/api/v1/auth/login" in paths
        assert "/api/v1/extensions" in paths

        # 内置扩展子应用路由被合并并带上 /api/v1/ext/<id> 前缀
        assert "/api/v1/ext/chat/info" in paths
        assert "/api/v1/ext/chat/sessions" in paths
        assert "/api/v1/ext/dashboard/status" in paths

        # 带 schema 引用的扩展模型被重写为唯一前缀名，避免跨扩展重名冲突
        schemas = spec["components"]["schemas"]
        assert any(k.startswith("chat__") for k in schemas)
        assert any(k.startswith("dashboard__") for k in schemas)
        for path_item in paths.values():
            for op in path_item.values():
                if isinstance(op, dict):
                    assert "operationId" in op or "summary" in op or "responses" in op

        # 3) 同源文档页外壳可访问（公开端点），内嵌脚本无内联代码
        docs = cli.get("/api/v1/docs")
        assert docs.status_code == 200
        assert "/static/shell/docs.js" in docs.text
        assert "/static/shell/docs.css" in docs.text

        # 4) docs.js / docs.css 静态资源可正常获取
        js = cli.get("/static/shell/docs.js")
        css = cli.get("/static/shell/docs.css")
        assert js.status_code == 200 and "openapi.json" in js.text
        assert css.status_code == 200 and ".docs-op" in css.text



