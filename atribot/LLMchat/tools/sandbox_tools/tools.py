"""沙盒工具直接调用入口"""
from atribot.core.type.bot_types import atriMessageEvent
from atribot.LLMchat.sandbox.sandbox_base import ExecutionEnvironment
from atribot.LLMchat.tools.sandbox_tools.builtin_features import (
    handle_add_file as add_file,
)
from atribot.LLMchat.tools.sandbox_tools.builtin_features import (
    handle_check_command,
    handle_kill_command,
    handle_run_command,
)
from atribot.LLMchat.tools.sandbox_tools.builtin_features import (
    handle_read_multimodal_content as read_multimodal_content,
)
from atribot.LLMchat.tools.sandbox_tools.builtin_features import (
    handle_run_python_code as run_python_code,
)
from atribot.LLMchat.tools.sandbox_tools.builtin_features import (
    handle_send_file as send_file,
)
from atribot.LLMchat.tools.sandbox_tools.runtime import require_sandbox
from atribot.LLMchat.tools.sandbox_tools.shell_jobs import get_shell_job_manager


async def run_command(
    command: str,
    message_data: atriMessageEvent,
    workdir: str | None = None,
    timeout: int | None = None,
    background: bool = False,
    env: ExecutionEnvironment | None = None,
) -> str:
    """在目标或当前默认激活环境中流式执行 Shell 命令的便捷入口。

    Args:
        command: 要执行的 Shell 命令字符串。
        message_data: 当前聊天消息事件信封。
        workdir: 工作目录路径，留空使用会话持久化工作目录。
        timeout: 前台等待超时时间（毫秒）。
        background: 是否立即转为后台执行。
        env: 显式指定的执行环境实例。

    Returns:
        格式化后的命令执行结果文本。
    """
    return await handle_run_command(
        command=command,
        message_data=message_data,
        workdir=workdir,
        timeout=timeout,
        background=background,
        env=env if env is not None else require_sandbox(),
        job_manager=get_shell_job_manager(),
    )


async def check_command(
    shell_id: str,
    message_data: atriMessageEvent | None = None,
    tail_chars: int = 3000,
) -> str:
    """查询指定后台命令状态与最新输出尾部的便捷入口。

    Args:
        shell_id: 后台命令任务 ID。
        message_data: 聊天消息事件信封（可选）。
        tail_chars: 返回尾部最大字符数。

    Returns:
        命令状态与最新输出摘要文本。
    """
    return await handle_check_command(
        shell_id=shell_id,
        message_data=message_data,
        tail_chars=tail_chars,
        job_manager=get_shell_job_manager(),
    )


async def kill_command(
    shell_id: str,
    message_data: atriMessageEvent | None = None,
) -> str:
    """强制终止指定后台命令及其子进程树的便捷入口。

    Args:
        shell_id: 后台命令任务 ID。
        message_data: 聊天消息事件信封（可选）。

    Returns:
        终止结果提示文本。
    """
    return await handle_kill_command(
        shell_id=shell_id,
        message_data=message_data,
        job_manager=get_shell_job_manager(),
    )


__all__ = [
    "add_file",
    "check_command",
    "get_shell_job_manager",
    "kill_command",
    "read_multimodal_content",
    "require_sandbox",
    "run_command",
    "run_python_code",
    "send_file",
]
