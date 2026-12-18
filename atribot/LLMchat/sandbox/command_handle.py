"""统一流式命令句柄协议与辅助工具。

供所有沙盒后端（NoSandbox / DockerSandbox / E2BSandbox）的
``start_command_stream()`` 返回，同时服务于 AI 终端工具（ShellJobManager）
与 Web 管理面板终端（panel_exec_stream）。
"""
import inspect
from typing import Awaitable, Callable, Protocol, runtime_checkable

from atribot.LLMchat.sandbox.sandbox_base import ExecutionResult

OutputCallback = Callable[[str], Awaitable[None] | None]


async def emit_output(callback: OutputCallback | None, text: str) -> None:
    """安全调用同步或异步输出回调。"""
    if callback is None or not text:
        return
    res = callback(text)
    if inspect.isawaitable(res):
        await res


@runtime_checkable
class CommandHandle(Protocol):
    """统一的流式命令执行句柄。"""

    shell_id: str
    pid: int | None
    new_cwd: str | None

    async def wait(self) -> ExecutionResult:
        """等待命令结束并返回完整执行结果（不带超时，超时策略由上层控制）。"""

    def kill(self) -> None:
        """强制终止命令及其子进程树（幂等、非阻塞）。"""

    @property
    def returncode(self) -> int | None:
        """已结束时返回退出码，运行中返回 None。"""


class PanelHandleAdapter:
    """将统一 CommandHandle 适配为 Web 面板旧的 panel_exec_stream 句柄接口。

    旧接口约定：``await handle.wait() -> int``、``handle.kill()``、``handle.new_cwd``。
    """

    def __init__(self, inner: CommandHandle) -> None:
        self._inner = inner

    @property
    def new_cwd(self) -> str | None:
        return self._inner.new_cwd

    @property
    def pid(self) -> int | None:
        return self._inner.pid

    async def wait(self) -> int:
        res = await self._inner.wait()
        return res.exit_code

    def kill(self) -> None:
        self._inner.kill()
