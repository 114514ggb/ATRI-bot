"""通用终端底座与后台任务管理器单元测试。

覆盖：
1. NoSandbox.start_command_stream() 流式回调与退出码
2. ShellJobManager 前台完成、超时转后台（不杀进程）、立即后台、日志落盘、check/kill
3. 后台任务完成后通过 trigger_internal_thought() 防抖合并通知
4. run_command / check_command / kill_command 工具层行为
"""
import asyncio
import sys
from pathlib import Path

import pytest

from atribot.LLMchat.sandbox.no_sandbox import NoSandbox
from atribot.LLMchat.tools.sandbox_tools.shell_jobs import (
    ShellJobManager,
    ShellOrigin,
)
from atribot.LLMchat.tools.sandbox_tools.tools import (
    check_command,
    kill_command,
    run_command,
)


class _DummyEvent:
    def __init__(self, group_id: int = 10001, user_id: int = 20002, chat_scope: str = "group") -> None:
        self.group_id = group_id
        self.user_id = user_id
        self.chat_scope = chat_scope
        self.delivered: list[tuple[str, str]] = []

    async def deliver_merge_text(self, message: str, source: str = "ATRI") -> None:
        self.delivered.append((source, message))


@pytest.mark.asyncio
async def test_no_sandbox_start_command_stream_outputs_and_exit_code(tmp_path: Path) -> None:
    # 回归保护：即使 config 里带了旧/误配的非字符串 shell 字典，也不会被 str() 成非法可执行文件名
    sb = NoSandbox({"work_dir": str(tmp_path), "shell_jobs": {"default_timeout_ms": 120000}})
    assert isinstance(sb._shell_args[0], str) and not sb._shell_args[0].startswith("{")
    await sb.start()
    chunks: list[str] = []
    try:
        handle = await sb.start_command_stream(
            "echo hello_stream_terminal",
            workdir=str(tmp_path),
            on_output=lambda s: chunks.append(s),
        )
        res = await handle.wait()
        assert res.exit_code == 0
        assert "hello_stream_terminal" in res.text
        assert "hello_stream_terminal" in "".join(chunks)
        assert handle.returncode == 0
    finally:
        await sb.stop()


@pytest.mark.asyncio
async def test_shell_job_manager_timeout_to_background_and_notify(tmp_path: Path, monkeypatch) -> None:
    sb = NoSandbox({"work_dir": str(tmp_path)})
    await sb.start()
    mgr = ShellJobManager(log_dir=tmp_path / "logs")

    notified_calls: list[tuple[str, object]] = []

    class _FakeChat:
        async def trigger_internal_thought(self, prompt: str, event) -> None:
            notified_calls.append((prompt, event))

    monkeypatch.setattr(ShellJobManager, "_resolve_chat_service", staticmethod(lambda scope: _FakeChat()))

    event = _DummyEvent()
    origin = ShellOrigin(event=event, chat_scope="group", group_id=10001, user_id=20002)

    try:
        # 运行约 0.8s 的命令，前台只等 150ms -> 超时转后台，不应杀进程
        cmd = f'"{sys.executable}" -c "import time; print(\'start\', flush=True); time.sleep(0.6); print(\'done\', flush=True)"'
        job = await mgr.start_job(sb, cmd, workdir=str(tmp_path), origin=origin)
        finished = await mgr.wait_foreground(job, timeout_ms=150)
        assert finished is False
        assert job.status == "running"
        assert job.notify_on_complete is True

        # 等待后台任务自然完成并触发防抖通知
        assert job.task is not None
        await asyncio.wait_for(job.task, timeout=10.0)
        assert job.status == "completed"
        assert job.exit_code == 0
        assert "done" in job.get_tail()
        assert job.log_path.exists()
        assert "done" in job.log_path.read_text(encoding="utf-8")

        # 等防抖窗口（默认 500ms）过去
        await asyncio.sleep(0.8)
        assert len(notified_calls) == 1
        assert job.shell_id in notified_calls[0][0]
        assert notified_calls[0][1] is event
    finally:
        await mgr.cleanup()
        await sb.stop()


@pytest.mark.asyncio
async def test_shell_job_manager_kill_job(tmp_path: Path) -> None:
    sb = NoSandbox({"work_dir": str(tmp_path)})
    await sb.start()
    mgr = ShellJobManager(log_dir=tmp_path / "logs")
    try:
        cmd = f'"{sys.executable}" -c "import time; time.sleep(30)"'
        job = await mgr.start_job(sb, cmd, workdir=str(tmp_path))
        await asyncio.sleep(0.2)
        assert job.status == "running"

        killed = mgr.kill_job(job.shell_id)
        assert killed is not None
        assert killed.status == "killed"
        assert job.task is not None
        await asyncio.wait_for(job.task, timeout=5.0)
    finally:
        await mgr.cleanup()
        await sb.stop()


@pytest.mark.asyncio
async def test_run_check_kill_command_tools(tmp_path: Path, monkeypatch) -> None:
    sb = NoSandbox({"work_dir": str(tmp_path)})
    await sb.start()
    mgr = ShellJobManager(log_dir=tmp_path / "logs")

    monkeypatch.setattr(
        "atribot.LLMchat.tools.sandbox_tools.tools.require_sandbox",
        lambda: sb,
    )
    monkeypatch.setattr(
        "atribot.LLMchat.tools.sandbox_tools.runtime.get_sandbox",
        lambda: sb,
    )
    monkeypatch.setattr(
        "atribot.LLMchat.tools.sandbox_tools.tools.get_shell_job_manager",
        lambda: mgr,
    )

    event = _DummyEvent()
    try:
        # 1. 前台短命令 + 验证 SESSION_WORKSPACE / SHARED_DIR 环境变量已注入
        env_cmd = f'"{sys.executable}" -c "import os; print(os.environ.get(\'SESSION_WORKSPACE\'), os.environ.get(\'SHARED_DIR\'))"'
        out = await run_command(
            command=env_cmd,
            message_data=event,
            timeout=10000,
            background=False,
        )
        assert "[成功]" in out
        assert "groups/10001/data" in out
        assert "shared" in out

        # 2. 立即后台 + check + kill
        bg_out = await run_command(
            command=f'"{sys.executable}" -c "import time; time.sleep(30)"',
            message_data=event,
            workdir=str(tmp_path),
            background=True,
        )
        assert "[后台运行中]" in bg_out
        shell_id = bg_out.split("shell_id=", 1)[1].split()[0].strip()

        check_out = await check_command(shell_id=shell_id, message_data=event)
        assert shell_id in check_out
        assert "running" in check_out

        kill_out = await kill_command(shell_id=shell_id, message_data=event)
        assert "[已终止]" in kill_out
    finally:
        await mgr.cleanup()
        await sb.stop()
