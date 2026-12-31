"""Agent Skills 多环境路径解析、沙盒启动自动 Tar 同步与全场景接入测试。"""

from __future__ import annotations

import io
import posixpath
import tarfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from atribot.core.service_container import container
from atribot.LLMchat.sandbox.factory import register_backend
from atribot.LLMchat.sandbox.manager import SandboxManager
from atribot.LLMchat.sandbox.sandbox_base import ExecutionEnvironment, ExecutionResult
from atribot.LLMchat.sandbox.spec import (
    DEFAULT_BACKEND_CAPABILITIES,
    UNAVAILABLE_ENV_DESCRIPTOR,
    EnvDescriptor,
)
from atribot.LLMchat.skills.skills_manager import SkillsManager
from atribot.LLMchat.tools.load_skill_prompt import main as load_skill_prompt_main


class _ArchiveInspectSandbox(ExecutionEnvironment):
    """在内存中模拟 tar 归档解包与文件修改的假隔离沙盒后端。"""

    backend = "fake_skill_box"
    backend_display = "技能测试隔离沙盒"

    def __init__(self, config: dict | None = None) -> None:
        super().__init__(config)
        self.work_dir = str(self.config.get("work_dir") or "/workspace")
        self.files: dict[str, bytes] = {}
        self.modes: dict[str, int] = {}
        self.commands: list[str] = []

    async def start(self) -> None:
        self.is_running = True
        self.touch()

    async def stop(self) -> None:
        self.is_running = False

    async def run_command(self, command: str, timeout: int = 30) -> ExecutionResult:
        return await self.exec_command(command, cwd=self.work_dir, timeout=timeout)

    async def exec_command(
        self,
        command: str,
        *,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout: int = 30,
    ) -> ExecutionResult:
        self.touch()
        self.commands.append(command)
        if command.startswith("tar "):
            # 模拟基类默认 sync_tar_archive 的 tar 解包行为
            parts = command.split()
            flags = parts[1]
            archive_arg = parts[2].strip("'\"")
            dest_arg = parts[4].strip("'\"")
            raw = self.files[archive_arg]
            mode = "r:gz" if "z" in flags else "r"
            with tarfile.open(fileobj=io.BytesIO(raw), mode=mode) as tar:
                for member in tar.getmembers():
                    if not member.isfile():
                        continue
                    extracted = tar.extractfile(member)
                    assert extracted is not None
                    full_path = posixpath.normpath(f"{dest_arg}/{member.name}")
                    self.files[full_path] = extracted.read()
                    self.modes[full_path] = member.mode
        elif command.startswith("rm -f "):
            target = command[len("rm -f ") :].strip("'\"")
            self.files.pop(target, None)
        return ExecutionResult(stdout="", stderr="", exit_code=0, text="")

    async def start_command_stream(self, command: str, **kwargs: Any):
        raise NotImplementedError

    async def upload_file(self, local_path: str, remote_path: str) -> None:
        self.files[remote_path] = Path(local_path).read_bytes()

    async def download_file(self, remote_path: str, local_path: str) -> None:
        Path(local_path).write_bytes(self.files[remote_path])

    async def read_file(self, remote_path: str) -> str:
        return self.files[remote_path].decode("utf-8")

    async def file_exists(self, remote_path: str) -> bool:
        return remote_path in self.files

    async def write_bytes(self, remote_path: str, content: bytes) -> None:
        self.touch()
        self.files[remote_path] = content
        self.modes.setdefault(remote_path, 0o644)


register_backend("fake_skill_box", lambda cfg: _ArchiveInspectSandbox(cfg))


def _make_sample_skills_dir(root: Path) -> Path:
    skills_dir = root / "agent_skills"
    demo = skills_dir / "data-helper"
    (demo / "scripts").mkdir(parents=True)
    (demo / "references").mkdir(parents=True)
    (demo / "__pycache__").mkdir(parents=True)

    (demo / "SKILL.md").write_text(
        "---\n"
        "name: data-helper\n"
        "description: 处理 CSV 数据并运行清洗脚本\n"
        "---\n\n"
        "# 数据清洗指南\n\n"
        "请运行 `scripts/clean.py` 并参考 `references/spec.md`。\n",
        encoding="utf-8",
    )
    (demo / "scripts" / "clean.py").write_text("print('cleaned')\n", encoding="utf-8")
    (demo / "references" / "spec.md").write_text("## 字段规范\ncol_a, col_b\n", encoding="utf-8")
    (demo / "__pycache__" / "clean.cpython-313.pyc").write_bytes(b"\x00\x01")
    return skills_dir


def _restore_service(name: str, cls: type, prev_obj: Any, had_prev: bool) -> None:
    if had_prev:
        container.register(name, prev_obj)
        container._type_map[cls] = name
    elif container.exists(name):
        container.unregister(name)


def test_skills_manager_env_path_resolution_and_rendering(tmp_path: Path) -> None:
    skills_dir = _make_sample_skills_dir(tmp_path)
    mgr = SkillsManager(skill_dir=skills_dir)

    # 1. System Prompt <available_skills> 仅含 name 与 description，不含易变路径
    prompt = mgr.get_prompt()
    assert "<name>\ndata-helper\n</name>" in prompt
    assert "<location>" not in prompt

    # 2. 附属文件列表过滤 SKILL.md 与 __pycache__/*.pyc
    files, total = mgr.list_skill_supporting_files("data-helper")
    assert total == 2
    assert files == ["references/spec.md", "scripts/clean.py"]

    # 3. Local POSIX / Git Bash 描述符 -> 返回本机目录正斜杠路径
    local_posix = EnvDescriptor(
        env_id="local",
        backend="local",
        display_name="本机直执行",
        os_family="posix",
        shell_kind="bash",
        work_dir=(tmp_path / "work").as_posix(),
        python_bin="python3",
        capabilities=DEFAULT_BACKEND_CAPABILITIES["local"],
    )
    expected_host_posix = (skills_dir / "data-helper").resolve().as_posix()
    assert mgr.resolve_skill_env_dir("data-helper", local_posix) == expected_host_posix

    # 4. Docker 与 E2B 描述符 -> 返回各自 {work_dir}/skills/<name>
    docker_desc = EnvDescriptor(
        env_id="docker",
        backend="docker",
        display_name="Docker 容器",
        os_family="posix",
        shell_kind="sh",
        work_dir="/workspace",
        python_bin="python3",
        capabilities=DEFAULT_BACKEND_CAPABILITIES["docker"],
    )
    e2b_desc = EnvDescriptor(
        env_id="e2b",
        backend="e2b",
        display_name="E2B 云端沙盒",
        os_family="posix",
        shell_kind="sh",
        work_dir="/home/user",
        python_bin="python3",
        capabilities=DEFAULT_BACKEND_CAPABILITIES["e2b"],
    )
    assert mgr.resolve_skill_env_dir("data-helper", docker_desc) == "/workspace/skills/data-helper"
    assert mgr.resolve_skill_env_dir("data-helper", e2b_desc) == "/home/user/skills/data-helper"
    assert mgr.resolve_skill_env_dir("data-helper", UNAVAILABLE_ENV_DESCRIPTOR) is None
    assert (
        mgr.resolve_skill_env_file_path("data-helper", "./scripts/clean.py", docker_desc)
        == "/workspace/skills/data-helper/scripts/clean.py"
    )
    with pytest.raises(ValueError, match="相对路径非法"):
        mgr.resolve_skill_env_file_path("data-helper", "../../etc/passwd", docker_desc)
    with pytest.raises(ValueError, match="相对路径非法"):
        mgr.resolve_skill_env_file_path("data-helper", "scripts/../../etc/passwd", docker_desc)

    # 5. render_activated_skill 输出包含正文、环境路径、可修改提示与文件树
    rendered_docker = mgr.render_activated_skill("data-helper", docker_desc)
    assert '<skill_content name="data-helper">' in rendered_docker
    assert "# 数据清洗指南" in rendered_docker
    assert "name: data-helper" not in rendered_docker  # frontmatter 已剥离
    assert "/workspace/skills/data-helper" in rendered_docker
    assert "读写修改" in rendered_docker
    assert "- references/spec.md" in rendered_docker
    assert "- scripts/clean.py" in rendered_docker


@pytest.mark.asyncio
async def test_sandbox_startup_syncs_writable_skills_and_tool_activation(tmp_path: Path) -> None:
    skills_dir = _make_sample_skills_dir(tmp_path)
    skills_mgr = SkillsManager(skill_dir=skills_dir)

    raw_sb = {
        "type": "fake_skill_box",
        "backends": {
            "fake_skill_box": {
                "work_dir": "/workspace",
                "auto_start": "lazy",
            },
        },
    }
    sb_mgr = SandboxManager(raw_sandbox_config=raw_sb, document_root=tmp_path)

    had_skills = container.exists("SkillsManager")
    prev_skills = container.get("SkillsManager") if had_skills else None
    had_sb = container.exists("SandboxManager")
    prev_sb = container.get("SandboxManager") if had_sb else None

    container.register("SkillsManager", skills_mgr)
    container.register("SandboxManager", sb_mgr)

    try:
        # 1. load_skill_prompt 激活时无需提前唤醒 lazy 沙盒即可直接拿到环境路径与文件树
        assert sb_mgr.get_instance_if_created("fake_skill_box") is None
        activated_text = await load_skill_prompt_main("data-helper")
        assert "已激活技能 `data-helper`" in activated_text
        assert "/workspace/skills/data-helper" in activated_text
        assert "scripts/clean.py" in activated_text
        assert sb_mgr.get_instance_if_created("fake_skill_box") is None

        # 2. load_skill_prompt 传 relative_path 可直读附属文本并附带环境内完整路径 + 路径穿越拦截
        ref_text = await load_skill_prompt_main("data-helper", relative_path="references/spec.md")
        assert "字段规范" in ref_text
        assert "/workspace/skills/data-helper/references/spec.md" in ref_text

        blocked_text = await load_skill_prompt_main("data-helper", relative_path="../../etc/passwd")
        assert "加载技能内容失败" in blocked_text

        # 3. 首次启动沙盒时自动把全部 skills 通过 tar 流同步进 {work_dir}/skills/<name>
        inst = await sb_mgr.acquire("fake_skill_box")
        assert isinstance(inst, _ArchiveInspectSandbox)
        assert await inst.file_exists("/workspace/skills/data-helper/SKILL.md")
        assert await inst.file_exists("/workspace/skills/data-helper/scripts/clean.py")
        assert await inst.file_exists("/workspace/skills/data-helper/references/spec.md")
        assert not await inst.file_exists(
            "/workspace/skills/data-helper/__pycache__/clean.cpython-313.pyc"
        )
        assert await inst.read_file("/workspace/skills/data-helper/scripts/clean.py") == "print('cleaned')\n"

        # 4. 权限为可读写可修改（写权限位 0o200 开启，且沙盒内可直接覆写修改）
        script_mode = inst.modes["/workspace/skills/data-helper/scripts/clean.py"]
        doc_mode = inst.modes["/workspace/skills/data-helper/references/spec.md"]
        assert script_mode & 0o200
        assert script_mode & 0o100
        assert doc_mode & 0o200
        await inst.write_bytes(
            "/workspace/skills/data-helper/scripts/clean.py",
            b"print('modified in sandbox')\n",
        )
        assert "modified in sandbox" in await inst.read_file(
            "/workspace/skills/data-helper/scripts/clean.py"
        )
    finally:
        await sb_mgr.cleanup()
        _restore_service("SkillsManager", SkillsManager, prev_skills, had_skills)
        _restore_service("SandboxManager", SandboxManager, prev_sb, had_sb)


@pytest.mark.asyncio
async def test_eager_sandbox_compensated_when_skills_manager_initializes_later(tmp_path: Path) -> None:
    """模拟 BotFramework 启动顺序：SandboxManager(eager) 先启动，SkillsManager 后 initialize() 补偿同步。"""
    skills_dir = _make_sample_skills_dir(tmp_path)

    had_skills = container.exists("SkillsManager")
    prev_skills = container.get("SkillsManager") if had_skills else None
    had_sb = container.exists("SandboxManager")
    prev_sb = container.get("SandboxManager") if had_sb else None

    if container.exists("SkillsManager"):
        container.unregister("SkillsManager")

    raw_sb = {
        "type": "fake_skill_box",
        "backends": {
            "fake_skill_box": {
                "work_dir": "/workspace",
                "auto_start": "eager",
            },
        },
    }
    sb_mgr = SandboxManager(raw_sandbox_config=raw_sb, document_root=tmp_path)
    container.register("SandboxManager", sb_mgr)

    try:
        await sb_mgr.initialize()
        inst = sb_mgr.get_instance_if_created("fake_skill_box")
        assert isinstance(inst, _ArchiveInspectSandbox)
        assert inst.is_running is True
        # SkillsManager 尚未注册，此时沙盒内还没有 skills
        assert not await inst.file_exists("/workspace/skills/data-helper/SKILL.md")

        # 随后 SkillsManager 解析并执行 initialize() -> 自动补偿同步到已运行的沙盒
        skills_mgr = SkillsManager(skill_dir=skills_dir)
        container.register("SkillsManager", skills_mgr)
        await skills_mgr.initialize()

        assert await inst.file_exists("/workspace/skills/data-helper/SKILL.md")
        assert await inst.file_exists("/workspace/skills/data-helper/scripts/clean.py")
    finally:
        await sb_mgr.cleanup()
        _restore_service("SkillsManager", SkillsManager, prev_skills, had_skills)
        _restore_service("SandboxManager", SandboxManager, prev_sb, had_sb)


@pytest.mark.asyncio
async def test_webui_and_subagent_inject_available_skills_prompt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """WebUI 聊天与 sub_agent 子代理都会注入 SkillsManager.prompt。"""
    import logging

    from atribot.LLMchat.MCP.tool_calls import ToolCalls
    from atribot.LLMchat.tools import sub_agent as sub_agent_mod
    from atribot.web_panel.services import chat_service as chat_engine
    from tests.support.fakes import FakeToolCalls

    skills_dir = _make_sample_skills_dir(tmp_path)
    skills_mgr = SkillsManager(skill_dir=skills_dir)

    had_skills = container.exists("SkillsManager")
    prev_skills = container.get("SkillsManager") if had_skills else None
    had_cfg = container.exists("config")
    prev_cfg = container.get("config") if had_cfg else None
    had_tc = container.exists("ToolCalls")
    prev_tc = container.get("ToolCalls") if had_tc else None
    had_log = container.exists("log")
    prev_log = container.get("log") if had_log else None

    fake_cfg = SimpleNamespace(
        model=SimpleNamespace(
            agency_Agent=SimpleNamespace(model_name="fake-sub-model", supplier="fake-sup"),
            memory=SimpleNamespace(summarize_model=SimpleNamespace(model_name="", supplier="")),
            connect=SimpleNamespace(user_global_context=True),
        ),
        tool_presets={"agency_Agent": ["load_skill_prompt"]},
    )
    fake_tc = FakeToolCalls()
    logger = logging.getLogger("atri-bot.TestSubAgent")

    container.register("SkillsManager", skills_mgr)
    container.register("config", fake_cfg)
    container.register("ToolCalls", fake_tc)
    container._type_map[ToolCalls] = "ToolCalls"
    container.register("log", logger)

    captured_play_role: list[str] = []

    class _DummyRunner:
        def __init__(self, agent_data: Any, message_data: Any) -> None:
            captured_play_role.append(agent_data.context.play_role)

        async def run(self, max_turns: int = 20):
            yield SimpleNamespace(
                event_type=SimpleNamespace(name="RUN_SUMMARY"),
                total_content="ok",
                finish_reason="stop",
            )

    monkeypatch.setattr(sub_agent_mod, "SubAgentRunner", _DummyRunner)

    def _noop_merge_text(*args: Any, **kwargs: Any) -> None:
        return None

    dummy_msg = SimpleNamespace(
        group_id=123456,
        user_id=10001,
        chat_scope="group",
        deliver_merge_text=_noop_merge_text,
    )

    try:
        session = chat_engine.ChatSession(1)
        session.persona_key = "none"
        webui_prompt = chat_engine.build_system_prompt(session)
        assert "<available_skills>" in webui_prompt
        assert "data-helper" in webui_prompt

        res = await sub_agent_mod.sub_agent_tool.execute(
            message_data=dummy_msg,  # type: ignore[arg-type]
            tasks=["检查数据"],
            background=False,
        )
        assert res == "ok"
        assert len(captured_play_role) == 1
        assert "<available_skills>" in captured_play_role[0]
        assert "data-helper" in captured_play_role[0]
    finally:
        _restore_service("SkillsManager", SkillsManager, prev_skills, had_skills)
        if had_cfg:
            container.register("config", prev_cfg)
        elif container.exists("config"):
            container.unregister("config")
        _restore_service("ToolCalls", ToolCalls, prev_tc, had_tc)
        _restore_service("log", logging.Logger, prev_log, had_log)


@pytest.mark.asyncio
async def test_docker_sandbox_sync_tar_archive_handles_gzipped_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DockerSandbox.sync_tar_archive 在 gzipped=True 时自动解压为标准 tar 流再交给 put_archive。"""
    from atribot.LLMchat.sandbox.docker_sandbox import DockerSandbox

    skills_dir = _make_sample_skills_dir(tmp_path)
    skills_mgr = SkillsManager(skill_dir=skills_dir)
    gz_bytes = skills_mgr.build_skills_tar_bytes(gzipped=True)
    raw_bytes = skills_mgr.build_skills_tar_bytes(gzipped=False)
    assert gz_bytes is not None and raw_bytes is not None
    assert gz_bytes[:2] == b"\x1f\x8b"  # gzip magic header

    received_payloads: list[tuple[str, bytes]] = []

    class _FakeContainer:
        def put_archive(self, *, path: str, data: bytes) -> bool:
            received_payloads.append((path, data))
            return True

        def stop(self, **kwargs: Any) -> None:
            return None

        def remove(self, **kwargs: Any) -> None:
            return None

    sb = DockerSandbox({"work_dir": "/workspace"})
    sb.is_running = True
    sb.container = _FakeContainer()  # type: ignore[assignment]

    async def _noop_mkdir(*dirs: str) -> None:
        return None

    monkeypatch.setattr(sb, "mkdir", _noop_mkdir)

    try:
        await sb.sync_tar_archive(gz_bytes, "/workspace/skills", gzipped=True)
        await sb.sync_tar_archive(raw_bytes, "/workspace/skills", gzipped=False)
    finally:
        await sb.stop()

    assert len(received_payloads) == 2
    for dest, payload in received_payloads:
        assert dest == "/workspace/skills"
        assert payload[:2] != b"\x1f\x8b"
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:") as tar:
            names = set(tar.getnames())
            assert "data-helper/SKILL.md" in names
            assert "data-helper/scripts/clean.py" in names

