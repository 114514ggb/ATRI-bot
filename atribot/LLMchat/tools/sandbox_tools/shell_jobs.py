"""通用终端后台任务管理器（ShellJobManager）。

统一管理 AI 终端工具（run_command / check_command / kill_command）与 Web 面板
观测/控制的流式命令任务：
- 维护 ``shell_id -> ShellJob`` 生命周期
- 输出实时写入日志文件并维护定长尾部缓冲
- 前台等待超时不杀进程，自动转为后台任务
- 后台任务完成后通过短时防抖调用 ``GroupChat`` / ``PrivateChat`` 的
  ``trigger_internal_thought()`` 回流原会话（复用 ChatTurnManager 抢占与上下文继承）
- 进程关闭时通过容器 cleanup 统一终止残留后台任务
"""
import asyncio
import logging
import tempfile
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from atribot.core.service_container import container
from atribot.core.type.context_types import TaskExecutionStatus
from atribot.LLMchat.MCP.background_tool import (
    BackgroundJob,
    BackgroundOrigin,
    BackgroundTaskCoordinator,
    get_background_coordinator,
    resolve_chat_service,
)
from atribot.LLMchat.sandbox.command_handle import CommandHandle
from atribot.LLMchat.sandbox.sandbox_base import ExecutionResult, SandBoxBase


def _get_logger() -> logging.Logger:
    try:
        return container.get_by_type(logging.Logger).getChild("ShellJobs")
    except Exception:
        return logging.getLogger("atri-bot.ShellJobs")


def _get_shell_config():
    """获取 shell_jobs 配置对象（容器未初始化时回退 SandboxShellJobsConfig 默认实例）。"""
    from atribot.core.atri_config import atriConfig
    from atribot.core.config_schema import SandboxShellJobsConfig

    if container.exists("config"):
        return container.get_by_type(atriConfig).sand_box.shell_jobs
    return SandboxShellJobsConfig()


def _default_log_dir() -> Path:
    from atribot.core.atri_config import atriConfig

    if container.exists("config"):
        log_dir = container.get_by_type(atriConfig).file_path.temp / "shell_logs"
    else:
        log_dir = Path(tempfile.gettempdir()) / "atri_shell_logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir


@dataclass(slots=True)
class ShellOrigin:
    """触发后台命令的会话来源，用于完成后回流通知。"""

    event: Any
    chat_scope: str  # "group" | "private"
    group_id: int | None = None
    user_id: int | None = None

    @property
    def source(self) -> str:
        return getattr(self.event, "source", "") or ""

    def to_background_origin(
        self,
        chat_resolver: Any | None = None,
    ) -> BackgroundOrigin:
        base = BackgroundOrigin.from_message_data(self.event)
        raw_scope = self.chat_scope if self.chat_scope in ("group", "private") else (
            "group" if (self.group_id if self.group_id is not None else base.group_id) else "private"
        )
        return BackgroundOrigin(
            event=self.event,
            chat_scope=raw_scope,
            group_id=self.group_id if self.group_id is not None else base.group_id,
            user_id=self.user_id if self.user_id is not None else base.user_id,
            source=self.source or base.source,
            webui_generation_id=base.webui_generation_id,
            chat_resolver=chat_resolver,
        )

    @property
    def session_key(self) -> str:
        return self.to_background_origin().session_key


@dataclass
class ShellJob:
    """单个终端命令任务的状态与缓冲。"""

    shell_id: str
    command: str
    workdir: str
    source: str
    log_path: Path
    started_at: float
    env_id: str = "default"
    max_tail_chars: int = 4000
    origin: ShellOrigin | None = None
    status: TaskExecutionStatus = TaskExecutionStatus.RUNNING
    finished_at: float | None = None
    exit_code: int | None = None
    notify_on_complete: bool = False
    immediate_notify: bool = False
    notified: bool = False
    handle: CommandHandle | None = None
    task: asyncio.Task | None = None
    _tail_chunks: deque[str] = field(default_factory=deque)
    _tail_len: int = 0
    _total_chars: int = 0

    def append_output(self, chunk: str) -> None:
        if not chunk:
            return
        self._total_chars += len(chunk)
        self._tail_chunks.append(chunk)
        self._tail_len += len(chunk)
        while self._tail_len > self.max_tail_chars and self._tail_chunks:
            excess = self._tail_len - self.max_tail_chars
            head = self._tail_chunks[0]
            if len(head) <= excess:
                self._tail_chunks.popleft()
                self._tail_len -= len(head)
            else:
                self._tail_chunks[0] = head[excess:]
                self._tail_len -= excess

    def get_tail(self, limit: int | None = None) -> str:
        text = "".join(self._tail_chunks)
        if limit is not None and limit > 0 and len(text) > limit:
            return text[-limit:]
        return text

    @property
    def duration_seconds(self) -> float:
        end = self.finished_at if self.finished_at is not None else time.monotonic()
        return max(0.0, end - self.started_at)

    def to_summary_dict(self, tail_chars: int = 1000) -> dict[str, Any]:
        return {
            "shell_id": self.shell_id,
            "env_id": self.env_id,
            "command": self.command,
            "workdir": self.workdir,
            "source": self.source,
            "status": str(self.status),
            "exit_code": self.exit_code,
            "duration_seconds": round(self.duration_seconds, 2),
            "log_path": str(self.log_path),
            "total_chars": self._total_chars,
            "tail": self.get_tail(tail_chars),
            "pid": self.handle.pid if self.handle is not None else None,
        }


class ShellJobManager:
    """通用终端任务管理器。"""

    def __init__(
        self,
        log_dir: Path | None = None,
        coordinator: BackgroundTaskCoordinator | None = None,
    ) -> None:
        self._log_dir = log_dir
        self._injected_coordinator = coordinator
        self._jobs: dict[str, ShellJob] = {}
        self._order: list[str] = []
        self._starting_count: int = 0
        self._log = _get_logger()

    @property
    def _coordinator(self) -> BackgroundTaskCoordinator:
        if self._injected_coordinator is not None:
            return self._injected_coordinator
        return get_background_coordinator()

    def _resolve_log_dir(self) -> Path:
        if self._log_dir is not None:
            self._log_dir.mkdir(parents=True, exist_ok=True)
            return self._log_dir
        return _default_log_dir()

    def running_count(self, env_id: str | None = None) -> int:
        return sum(
            1
            for j in self._jobs.values()
            if j.status is TaskExecutionStatus.RUNNING and (env_id is None or j.env_id == env_id)
        )

    async def start_job(
        self,
        sandbox: SandBoxBase,
        command: str,
        *,
        workdir: str | None = None,
        env: dict[str, str] | None = None,
        origin: ShellOrigin | None = None,
        source: str = "ai",
        notify_on_complete: bool = False,
        immediate_notify: bool = False,
        env_id: str | None = None,
    ) -> ShellJob:
        """启动一个流式命令任务并立即返回 ShellJob。"""
        cfg = _get_shell_config()
        if self.running_count() + self._starting_count >= cfg.max_concurrent_jobs:
            raise RuntimeError(
                f"当前运行中的后台命令已达上限({cfg.max_concurrent_jobs})，"
                "请先等待部分任务结束或使用 kill_command 终止不需要的任务。"
            )

        # 同步原子预占并发槽位，消除 await start_command_stream 期间的 TOCTOU 并发超卖
        self._starting_count += 1
        try:
            shell_id = f"sh_{uuid.uuid4().hex[:8]}"
            effective_workdir = workdir or sandbox.work_dir
            effective_env_id = env_id or sandbox.env_id or "default"
            log_path = self._resolve_log_dir() / f"{shell_id}.log"

            job = ShellJob(
                shell_id=shell_id,
                command=command,
                workdir=effective_workdir,
                source=source,
                log_path=log_path,
                started_at=time.monotonic(),
                env_id=effective_env_id,
                max_tail_chars=cfg.max_tail_chars,
                origin=origin,
                notify_on_complete=notify_on_complete,
                immediate_notify=immediate_notify,
            )

            # 打开日志文件（逐块写入并 flush，便于实时查看）
            log_file = open(log_path, "w", encoding="utf-8", errors="replace")

            def _on_output(chunk: str) -> None:
                job.append_output(chunk)
                try:
                    log_file.write(chunk)
                    log_file.flush()
                except Exception:
                    pass

            try:
                handle = await sandbox.start_command_stream(
                    command,
                    workdir=effective_workdir,
                    env=env,
                    on_output=_on_output,
                    track_cwd=False,
                    timeout=None,
                )
            except Exception:
                try:
                    log_file.close()
                except Exception:
                    pass
                raise

            job.handle = handle
            self._jobs[shell_id] = job
            self._order.append(shell_id)
        finally:
            self._starting_count = max(0, self._starting_count - 1)

        self._prune_old_jobs(cfg.log_retention_count)
        if notify_on_complete and origin is not None:
            self._coordinator.register_external_barrier(
                origin.session_key,
                shell_id,
                immediate_notify=immediate_notify,
            )

        async def _monitor() -> ExecutionResult:
            try:
                result = await handle.wait()
                job.exit_code = result.exit_code
                if job.status is not TaskExecutionStatus.KILLED:
                    job.status = (
                        TaskExecutionStatus.COMPLETED
                        if result.exit_code == 0
                        else TaskExecutionStatus.FAILED
                    )
                return result
            except Exception as exc:
                job.exit_code = -1
                if job.status is not TaskExecutionStatus.KILLED:
                    job.status = TaskExecutionStatus.FAILED
                err = f"\n[ShellJobManager] 监控异常: {exc}\n"
                _on_output(err)
                return ExecutionResult(stdout="", stderr=err, exit_code=-1, text=err)
            finally:
                job.finished_at = time.monotonic()
                try:
                    log_file.close()
                except Exception:
                    pass
                if (
                    job.notify_on_complete
                    and not job.notified
                    and job.status.is_notifiable_terminal
                    and job.origin is not None
                ):
                    job.notified = True
                    self._schedule_notify(job)
                elif job.origin is not None:
                    self._coordinator.release_external_barrier(
                        job.origin.session_key,
                        job.shell_id,
                    )

        job.task = asyncio.create_task(_monitor(), name=f"shell-job-{shell_id}")
        return job

    async def wait_foreground(self, job: ShellJob, timeout_ms: int) -> bool:
        """前台等待指定毫秒数；返回 True 表示已结束，False 表示超时转后台（不杀进程）。"""
        if job.task is None:
            return True
        if job.task.done() or job.status is not TaskExecutionStatus.RUNNING:
            return True
        timeout_sec = max(0.05, timeout_ms / 1000.0)
        try:
            await asyncio.wait_for(asyncio.shield(job.task), timeout=timeout_sec)
            return True
        except asyncio.TimeoutError:
            # 防止同 Tick 竞态：若进程在 wait_for 超时切换点恰好已结束，直接按前台完成返回真实结果
            if job.task.done() or job.status is not TaskExecutionStatus.RUNNING:
                return True
            job.notify_on_complete = True
            if job.origin is not None:
                self._coordinator.register_external_barrier(
                    job.origin.session_key,
                    job.shell_id,
                    immediate_notify=job.immediate_notify,
                )
            return False

    def get_job(self, shell_id: str) -> ShellJob | None:
        return self._jobs.get(shell_id)

    def list_jobs(
        self,
        include_finished: bool = True,
        env_id: str | None = None,
    ) -> list[ShellJob]:
        jobs = [self._jobs[sid] for sid in reversed(self._order) if sid in self._jobs]
        if env_id is not None:
            jobs = [j for j in jobs if j.env_id == env_id]
        if not include_finished:
            jobs = [j for j in jobs if j.status is TaskExecutionStatus.RUNNING]
        return jobs

    def kill_job(self, shell_id: str) -> ShellJob | None:
        job = self._jobs.get(shell_id)
        if job is None:
            return None
        if job.status is TaskExecutionStatus.RUNNING:
            job.status = TaskExecutionStatus.KILLED
            job.notify_on_complete = False
            if job.origin is not None:
                self._coordinator.release_external_barrier(job.origin.session_key, job.shell_id)
            if job.handle is not None:
                job.handle.kill()
        return job

    def kill_jobs_by_env(self, env_id: str) -> list[str]:
        """仅终止归属指定环境的运行中后台任务（多环境独立启停不误伤其他环境）。

        Args:
            env_id: 目标环境标识。

        Returns:
            本次被强制终止的任务 ``shell_id`` 列表。
        """
        killed_ids: list[str] = []
        for sid, job in list(self._jobs.items()):
            if job.env_id == env_id and job.status is TaskExecutionStatus.RUNNING:
                self.kill_job(sid)
                killed_ids.append(sid)
        return killed_ids

    def kill_jobs_by_session(self, session_key: str) -> list[str]:
        """终止归属指定会话（如已删除的 WebUI 会话）的全部运行中后台任务。"""
        killed_ids: list[str] = []
        for sid, job in list(self._jobs.items()):
            if (
                job.status is TaskExecutionStatus.RUNNING
                and job.origin is not None
                and job.origin.session_key == session_key
            ):
                self.kill_job(sid)
                killed_ids.append(sid)
        return killed_ids

    async def cleanup(self) -> None:
        """关闭所有运行中的后台命令。"""
        running = [j for j in self._jobs.values() if j.status is TaskExecutionStatus.RUNNING]
        for job in running:
            job.status = TaskExecutionStatus.KILLED
            job.notify_on_complete = False
            if job.origin is not None:
                self._coordinator.release_external_barrier(job.origin.session_key, job.shell_id)
            if job.handle is not None:
                try:
                    job.handle.kill()
                except Exception:
                    pass

        tasks = [j.task for j in running if j.task is not None and not j.task.done()]
        if tasks:
            done, pending = await asyncio.wait(tasks, timeout=3.0)
            for t in pending:
                t.cancel()

    def _prune_old_jobs(self, retention_count: int) -> None:
        finished_ids = [
            sid for sid in self._order
            if sid in self._jobs and self._jobs[sid].status is not TaskExecutionStatus.RUNNING
        ]
        while len(finished_ids) > retention_count:
            oldest = finished_ids.pop(0)
            job = self._jobs.pop(oldest, None)
            if oldest in self._order:
                self._order.remove(oldest)
            if job is not None:
                try:
                    job.log_path.unlink(missing_ok=True)
                except Exception:
                    pass

    def _schedule_notify(self, job: ShellJob) -> None:
        origin = job.origin
        if origin is None:
            return
        debounce_sec = max(0.0, _get_shell_config().notify_debounce_ms / 1000.0)
        custom_resolver = (
            self._resolve_chat_service
            if self._resolve_chat_service is not resolve_chat_service
            else None
        )

        bg_job = BackgroundJob(
            job_id=job.shell_id,
            category="run_command",
            tool_display_name="后台终端命令",
            origin=origin.to_background_origin(chat_resolver=custom_resolver),
            label=job.env_id,
            summary=job.command,
            immediate_notify=job.immediate_notify,
            notify_on_complete=True,
            status=(
                TaskExecutionStatus.COMPLETED
                if job.status is TaskExecutionStatus.COMPLETED
                else TaskExecutionStatus.FAILED
            ),
            started_at=job.started_at,
            finished_at=job.finished_at,
            result_text=self._format_single_job_block(job),
            format_block=lambda _bg, _sj=job: self._format_single_job_block(_sj),
        )
        self._coordinator.release_external_barrier(
            origin.session_key,
            job.shell_id,
            bg_job,
            immediate_notify=job.immediate_notify,
            debounce_seconds=debounce_sec,
        )

    _resolve_chat_service = staticmethod(resolve_chat_service)

    @staticmethod
    def _format_single_job_block(job: ShellJob) -> str:
        status_label = (
            "成功"
            if job.status is TaskExecutionStatus.COMPLETED
            else f"{job.status.label}(exit_code={job.exit_code})"
        )
        tail = job.get_tail(1500).strip() or "(无输出)"
        return (
            f"### [后台终端命令] `{job.shell_id}` (环境: {job.env_id})\n"
            f"- 命令: `{job.command}`\n"
            f"- 目录: `{job.workdir}`\n"
            f"- 状态: {status_label}，耗时 {job.duration_seconds:.1f}s\n"
            f"- 完整日志: `{job.log_path}`\n"
            f"- 输出尾部:\n{tail}"
        )


def get_shell_job_manager() -> ShellJobManager:
    """惰性获取或注册全局 ShellJobManager 单例。"""
    try:
        return container.get_by_type(ShellJobManager)
    except Exception:
        mgr = ShellJobManager()
        container.register("ShellJobManager", mgr, cleanup=mgr.cleanup)
        return mgr
