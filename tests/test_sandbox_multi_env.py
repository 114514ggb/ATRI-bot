"""按后端 type 直接切换 + 各后端独立固定配置子块、EnvDescriptor 缓存与 Capability 功能包综合测试。

覆盖核心契约：
1. 新版分块配置（sand_box.type + sand_box.local/docker/e2b）与旧版扁平字段无缝解析；
2. 全局统一 type 切换（各后端配置互不覆盖）、按需懒启动（lazy）冷态产出确定性 EnvDescriptor，
   以及 Idle TTL 空闲自动休眠与活跃任务/pin 保护；
3. EnvDescriptor 驱动的 EnvToolCache L1 缓存 O(1) 命中与 on_env_changed 回调精准失效（不误伤其他后端缓存）；
4. Capability + SandboxFeature 标准化扩展：自定义 Feature 仅在拥有对应能力标签的后端下激活；
5. NoSandbox 标准文件系统与 Python 执行原语（零 isinstance 补丁路径）。
"""
import time
from pathlib import Path
from typing import Any

import pytest

from atribot.core.service_container import container
from atribot.LLMchat.sandbox.factory import register_backend
from atribot.LLMchat.sandbox.manager import SandboxManager
from atribot.LLMchat.sandbox.sandbox_base import ExecutionEnvironment, ExecutionResult
from atribot.LLMchat.sandbox.spec import (
    EnvDescriptor,
    normalize_sandbox_config,
)
from atribot.LLMchat.tools.sandbox_tools.execution import run_python_code_with_segments
from atribot.LLMchat.tools.sandbox_tools.feature_base import (
    EnvToolSpec,
    SandboxFeature,
    env_tool_cache,
    feature_registry,
    register_sandbox_feature,
)
from atribot.LLMchat.tools.sandbox_tools.shell_jobs import ShellJobManager


class _FakeContainerEnv(ExecutionEnvironment):
    """用于测试多环境生命周期、Idle TTL 休眠与并发路由的内存假容器后端。"""

    backend = "fake_container"
    backend_display = "测试假容器"

    def __init__(self, config: dict | None = None) -> None:
        super().__init__(config)
        self.work_dir = str(self.config.get("work_dir") or f"/fake/{self.env_id}")
        self.start_calls = 0
        self.stop_calls = 0
        self._files: dict[str, bytes] = {}

    async def start(self) -> None:
        self.start_calls += 1
        self.is_running = True
        self.touch()

    async def stop(self) -> None:
        self.stop_calls += 1
        self.is_running = False

    async def run_command(self, command: str, timeout: int = 30) -> ExecutionResult:
        self.touch()
        out = f"[{self.env_id}] ran: {command}"
        return ExecutionResult(stdout=out, stderr="", exit_code=0, text=out)

    async def start_command_stream(self, command: str, **kwargs: Any):
        raise NotImplementedError

    async def upload_file(self, local_path: str, remote_path: str) -> None:
        self._files[remote_path] = Path(local_path).read_bytes()

    async def download_file(self, remote_path: str, local_path: str) -> None:
        Path(local_path).write_bytes(self._files[remote_path])

    async def read_file(self, remote_path: str) -> str:
        return self._files[remote_path].decode("utf-8")

    async def file_exists(self, remote_path: str) -> bool:
        return remote_path in self._files

    async def write_bytes(self, remote_path: str, content: bytes) -> None:
        self.touch()
        self._files[remote_path] = content

    async def read_bytes(self, remote_path: str, max_bytes: int | None = None) -> tuple[bytes, str] | None:
        self.touch()
        data = self._files.get(remote_path)
        if data is None:
            return None
        if max_bytes is not None and len(data) > max_bytes:
            raise ValueError("too large")
        return data, remote_path.rsplit("/", 1)[-1]


register_backend("fake_container", lambda cfg: _FakeContainerEnv(cfg))
register_backend("fake_browser", lambda cfg: _FakeContainerEnv(cfg))


class _DummyMsgEvent:
    def __init__(self, group_id: int | None = None, user_id: int | None = 10001) -> None:
        self.group_id = group_id
        self.user_id = user_id
        self.chat_scope = "group" if group_id is not None else "private"
        self._extra: dict[str, Any] = {}
        self.sent_files: list[str] = []
        self.merged_texts: list[str] = []

    def set_extra(self, key: str, val: Any) -> None:
        self._extra[key] = val

    def get_extra(self, key: str, default: Any = None) -> Any:
        return self._extra.get(key, default)

    async def deliver_merge_text(self, message: str, source: str = "ATRI") -> None:
        self.merged_texts.append(message)

    async def deliver_file(self, url_file: str, name: str = "", **kwargs: Any) -> None:
        self.sent_files.append(name)

    async def deliver_image(self, url_img: str, **kwargs: Any) -> None:
        self.sent_files.append("image")


def test_type_block_and_legacy_flat_config_parsing() -> None:
    # 1. 旧版扁平配置无缝吸收到各自后端块中，"none" 自动归一为 "local"
    legacy_raw = {
        "type": "none",
        "image": "atri-sandbox:custom",
        "tools": {"send_file": False},
        "tool_prompts": {"run_command": "附加安全警告"},
    }
    norm_legacy = normalize_sandbox_config(legacy_raw)
    assert norm_legacy.active_type == "local"
    assert norm_legacy.backends["local"].backend == "local"
    assert norm_legacy.backends["docker"].image == "atri-sandbox:custom"

    desc = norm_legacy.backends["local"].build_static_descriptor(
        global_tools=norm_legacy.global_tools,
        global_tool_prompts=norm_legacy.global_tool_prompts,
    )
    assert desc.available is True
    assert not desc.is_tool_enabled("send_file")
    assert desc.is_tool_enabled("run_command")
    assert desc.get_prompt_override("run_command") == (None, "附加安全警告")

    # 2. 方案 A 标准按后端分块配置，各后端独立 work_dir 互不冲突
    block_raw = {
        "type": "docker",
        "idle_ttl_seconds": 900,
        "local": {"work_dir": "D:/my_local_work", "shell": "bash"},
        "docker": {"image": "atri-sandbox:v2", "work_dir": "/workspace_v2"},
        "e2b": {"template": "custom-tpl"},
    }
    norm_block = normalize_sandbox_config(block_raw)
    assert norm_block.active_type == "docker"
    assert norm_block.backends["docker"].image == "atri-sandbox:v2"
    assert norm_block.backends["docker"].work_dir == "/workspace_v2"
    assert norm_block.backends["docker"].idle_ttl_seconds == 900
    assert norm_block.backends["local"].shell == "bash"
    assert norm_block.backends["local"].idle_ttl_seconds == 0
    assert norm_block.backends["e2b"].template == "custom-tpl"


@pytest.mark.asyncio
async def test_global_type_switch_lazy_startup_and_idle_ttl(tmp_path: Path) -> None:
    raw = {
        "type": "fake_container",
        "idle_ttl_seconds": 10,
        "backends": {
            "fake_container": {
                "display": "环境A",
                "auto_start": "lazy",
            },
            "fake_browser": {
                "display": "环境B",
                "auto_start": "lazy",
            },
        },
    }
    mgr = SandboxManager(raw_sandbox_config=raw, document_root=tmp_path)
    try:
        # 1. Lazy 模式初始化时不提前拉起任何容器，但静态 EnvDescriptor 已经就绪可用
        assert mgr.get_instance_if_created("fake_container") is None
        desc_before = mgr.get_descriptor()
        assert desc_before.backend == "fake_container"
        assert desc_before.available is True
        assert desc_before.display_name == "环境A"

        # 2. 全局统一 type 解析与切换（支持 'none' 自动归一为 'local'）
        assert mgr.resolve_env_id() == "fake_container"
        await mgr.switch_type("none", persist=False)
        assert mgr.active_type == "local"
        await mgr.switch_type("fake_browser", persist=False)
        assert mgr.resolve_env_id() == "fake_browser"
        assert mgr.get_descriptor().backend == "fake_browser"
        await mgr.switch_type("fake_container", persist=False)
        assert mgr.resolve_env_id() == "fake_container"

        # 3. 首次 acquire 按需启动 fake_container，且启动后 EnvDescriptor 保持恒等（不打碎缓存）
        inst_a = await mgr.acquire()
        assert isinstance(inst_a, _FakeContainerEnv)
        assert inst_a.is_running is True
        assert inst_a.start_calls == 1
        inst_b = mgr.get_instance_if_created("fake_browser")
        assert inst_b is None or (inst_b.is_running is False and inst_b.start_calls == 0)
        assert mgr.get_descriptor("fake_container") == desc_before

        # 4. pin_env 引用保护期间不会被 Idle TTL 休眠
        inst_a.last_active_at = time.monotonic() - 100.0
        unpin = mgr.pin_env("fake_container")
        hibernated = await mgr.sweep_idle_environments()
        assert hibernated == []
        assert inst_a.is_running is True

        # 释放 pin 后再次模拟超时 -> 自动休眠，且休眠后 EnvDescriptor 依然 available=True
        unpin()
        inst_a.last_active_at = time.monotonic() - 100.0
        hibernated = await mgr.sweep_idle_environments()
        assert hibernated == ["fake_container"]
        assert inst_a.is_running is False
        assert mgr.get_descriptor("fake_container") == desc_before

        # 下次 acquire 透明唤醒
        await mgr.acquire()
        assert inst_a.is_running is True
        assert inst_a.start_calls == 2
    finally:
        await mgr.cleanup()


@pytest.mark.asyncio
async def test_env_descriptor_cache_hits_invalidation_and_custom_capability_feature(tmp_path: Path) -> None:
    """验证按 EnvDescriptor 缓存提示词/Schema、按 Capability 动态显隐自定义功能包，以及回调精准失效。"""

    class _BrowserDemoFeature(SandboxFeature):
        feature_id = "test_browser_pack"
        required_capabilities = frozenset({"browser"})

        def build_tools(self, descriptor: EnvDescriptor) -> list[EnvToolSpec]:
            async def _snap(url: str, env: ExecutionEnvironment) -> str:
                res = await env.run_command(f"browse {url}")
                return f"env={env.env_id}|work={env.work_dir}|{res.stdout}"

            return [
                EnvToolSpec(
                    name="browser_snap_test",
                    description=f"在 {descriptor.display_name}({descriptor.work_dir}) 中截图网页",
                    properties={"url": {"type": "string"}},
                    required=["url"],
                    handler=_snap,
                )
            ]

    raw = {
        "type": "fake_container",
        "backends": {
            "fake_container": {
                "display": "基础Python环境",
                "work_dir": "/ws_plain",
                "capabilities": ["filesystem", "shell", "python"],
            },
            "fake_browser": {
                "display": "浏览器环境A",
                "work_dir": "/ws_browser_a",
                "capabilities": ["filesystem", "shell", "browser"],
            },
        },
    }

    mgr = SandboxManager(raw_sandbox_config=raw, document_root=tmp_path)
    prev_mgr = container._services.get("SandboxManager")
    container.register("SandboxManager", mgr)
    container._type_map[SandboxManager] = "SandboxManager"
    mgr.on_env_changed(lambda eid: env_tool_cache.clear(eid))

    register_sandbox_feature(_BrowserDemoFeature())
    try:
        env_tool_cache.clear()
        env_tool_cache.hits = 0
        env_tool_cache.misses = 0

        desc_plain = mgr.get_descriptor("fake_container")
        desc_ba = mgr.get_descriptor("fake_browser")

        # 1. Capability 门控：fake_container 无 browser 能力 -> browser_snap_test 为 active=False，但有 run_python_code
        bundle_plain = env_tool_cache.get_bundle(desc_plain)
        assert bundle_plain.tools["run_python_code"].active is True
        assert bundle_plain.tools["browser_snap_test"].active is False
        assert "browser_snap_test" not in bundle_plain.openai_full

        # fake_browser 拥有 browser 能力但无 python 能力 -> browser_snap_test 激活，run_python_code 自动隐藏！
        bundle_ba = env_tool_cache.get_bundle(desc_ba)
        assert bundle_ba.tools["browser_snap_test"].active is True
        assert bundle_ba.tools["run_python_code"].active is False
        assert "/ws_browser_a" in bundle_ba.openai_full["browser_snap_test"]["function"]["description"]

        # 2. 再次请求同一 EnvDescriptor -> 100% 命中缓存（对象引用完全一致，misses 不增加）
        misses_before = env_tool_cache.misses
        bundle_ba_again = env_tool_cache.get_bundle(desc_ba)
        assert bundle_ba_again is bundle_ba
        assert env_tool_cache.misses == misses_before
        assert env_tool_cache.hits >= 1

        # 3. 执行对应后端绑定的 BoundEnvTool
        evt_1 = _DummyMsgEvent(group_id=101)
        out_a = await bundle_ba.tools["browser_snap_test"].execute(evt_1, url="https://a.example")
        assert "env=fake_browser|work=/ws_browser_a|[fake_browser] ran: browse https://a.example" == out_a

        # 4. 在线修改 fake_browser 的配置 -> on_env_changed 回调精准失效 fake_browser，不误伤 fake_container 缓存
        new_desc_ba = await mgr.update_backend_config(
            "fake_browser",
            {
                "display": "浏览器环境A-升级版",
                "work_dir": "/ws_browser_a_v2",
                "capabilities": ["filesystem", "shell", "browser"],
            },
            persist=False,
        )
        hits_before = env_tool_cache.hits
        assert env_tool_cache.get_bundle(desc_plain) is bundle_plain
        assert env_tool_cache.hits == hits_before + 1

        bundle_ba_v2 = env_tool_cache.get_bundle(new_desc_ba)
        assert "浏览器环境A-升级版(/ws_browser_a_v2)" in bundle_ba_v2.tools["browser_snap_test"].description
    finally:
        feature_registry.unregister("test_browser_pack")
        env_tool_cache.clear()
        await mgr.cleanup()
        if prev_mgr is not None:
            container.register("SandboxManager", prev_mgr)
        elif container.exists("SandboxManager"):
            container.unregister("SandboxManager")


@pytest.mark.asyncio
async def test_local_backend_python_primitives_and_job_isolation(tmp_path: Path) -> None:
    """验证真实 LocalBackend(NoSandbox) 在无 isinstance 补丁下的代码执行、产物收集与后台任务管理。"""
    raw = {
        "type": "local",
        "local": {"work_dir": str(tmp_path / "local_ws")},
    }
    mgr = SandboxManager(raw_sandbox_config=raw, document_root=tmp_path)
    job_mgr = ShellJobManager(log_dir=tmp_path / "job_logs")
    try:
        env1 = await mgr.acquire("local")

        code = (
            "import os, pathlib\n"
            "ws = os.environ['SESSION_WORKSPACE']\n"
            "eid = os.environ['SANDBOX_ENV_ID']\n"
            "print(f'OK:{eid}:{ws}')\n"
            "pathlib.Path('hello.txt').write_text('artifact_from_' + eid, encoding='utf-8')\n"
        )
        res = await run_python_code_with_segments(code, group_id=555, user_id=666, env=env1)
        assert res.exit_code == 0
        assert "OK:local:" in res.stdout
        assert len(res.files) == 1
        assert res.files[0].path == "hello.txt"
        assert res.files[0].content == b"artifact_from_local"

        import sys

        sleep_cmd = f'"{sys.executable}" -c "import time; time.sleep(20)"'
        j1 = await job_mgr.start_job(env1, sleep_cmd, env_id="local")
        assert job_mgr.running_count(env_id="local") == 1

        killed = job_mgr.kill_jobs_by_env("local")
        assert killed == [j1.shell_id]
        assert j1.status == "killed"
    finally:
        await job_mgr.cleanup()
        await mgr.cleanup()


def _docker_daemon_available() -> bool:
    client = None
    try:
        import docker

        client = docker.from_env()
        client.ping()
        return (client.info().get("OSType") or "").lower() == "linux"
    except Exception:
        return False
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass


@pytest.mark.asyncio
@pytest.mark.skipif(not _docker_daemon_available(), reason="Linux Docker daemon 不可用")
async def test_real_docker_sandbox_primitives_stream_kill_and_panel_cwd() -> None:
    """真实 Docker 容器实测：tar 流读写、产物收集、流式进程组强杀（无 procps 的 slim 镜像）与面板 cwd 追踪。"""
    import asyncio

    from atribot.LLMchat.sandbox.docker_sandbox import DockerSandbox

    sb = DockerSandbox({
        "env_id": "pytest_docker_live",
        "image": "python:3.12-slim",
        "mem_limit": "256m",
        "cleanup_stale_on_start": True,
    })
    await sb.start()
    try:
        # 1. 内存 tar 流直写/直读（含中文路径与大小上限校验）
        target = "/workspace/中文目录/hello.txt"
        payload = "Docker 原语实测 🚀".encode("utf-8")
        await sb.write_bytes(target, payload)
        assert await sb.file_exists(target) is True
        rb = await sb.read_bytes(target)
        assert rb == (payload, "hello.txt")
        with pytest.raises(ValueError):
            await sb.read_bytes(target, max_bytes=4)

        # 2. 流式命令强杀：python:3.12-slim 无外部 /bin/kill 且 exec_inspect.Pid 为宿主机 PID，
        # 必须依靠容器内记录的 $$ 与 sh 内建 kill 在短时间内干净终止进程树且无残留 sleep
        handle = await sb.start_command_stream("sh -c 'sleep 30 & wait'", workdir="/workspace")
        await asyncio.sleep(0.4)
        handle.kill()
        res = await asyncio.wait_for(handle.wait(), timeout=5.0)
        assert res.exit_code != 0

        # 3. 面板终端哨兵：追踪 cd 目录切换与真实退出码，且剥离标记
        chunks: list[str] = []

        async def _send(chunk: str) -> None:
            chunks.append(chunk)

        ph = await sb.panel_exec_stream(
            "mkdir -p /workspace/panel_sub && cd /workspace/panel_sub && echo ok_panel",
            _send,
            cwd="/workspace",
        )
        ec = await ph.wait()
        out = "".join(chunks)
        assert ec == 0 and "ok_panel" in out and "__ATRI_" not in out
        assert ph.new_cwd == "/workspace/panel_sub"
    finally:
        await sb.stop()
