"""沙盒依赖工具统一定义（run_python_code / run_command / send_file / add_file / read_multimodal_content）

五个工具的 handler 统一在此定义，并以 ``SANDBOX_TOOL_SPECS`` 导出给
:class:`ToolCalls` 显式注册；描述与启用状态由 :func:`env.build_tool_json`
按当前沙盒环境(后端 x 平台 x shell)在加载/重载时生成。
"""
import base64
from typing import Any

from mcp.types import CallToolResult

from atribot.common_utils import resolve_file_to_bytes
from atribot.core.type.bot_types import atriMessageEvent
from atribot.LLMchat.sandbox.sandbox_base import ExecutionResult
from atribot.LLMchat.tools.sandbox_tools.env import MAX_OUTPUT_CHARS
from atribot.LLMchat.tools.sandbox_tools.execution import (
    _COLLECT_MAX_BYTES,
    _upload_bytes_to_sandbox,
    collect_context_file_segments,
    read_sandbox_bytes,
    run_python_code_with_segments,
)
from atribot.LLMchat.tools.sandbox_tools.media_read import read_workspace_media
from atribot.LLMchat.tools.sandbox_tools.runtime import require_sandbox
from atribot.LLMchat.tools.sandbox_tools.shell_jobs import (
    ShellOrigin,
    _get_shell_config,
    get_shell_job_manager,
)
from atribot.LLMchat.tools.sandbox_tools.workspace import session_dirs

_IMAGE_EXTS = {"png", "jpg", "jpeg", "gif"}
_MAX_SEND_BYTES = 200 * 1024 * 1024

_RUN_PYTHON_CODE_PROPERTIES = {
    "code": {"type": "string", "description": "The Python code to execute"},
    "files": {
        "type": "array",
        "description": "你在上下文中看到的要临时使用文件名称列表，会自动把对应文件名的文件放在脚本同级目录,脚本运行完后删除",
        "items": {"type": "string"},
    },
}

_RUN_COMMAND_PROPERTIES = {
    "command": {"type": "string", "description": "要执行的 Shell 命令"},
    "workdir": {
        "type": "string",
        "description": "执行命令的工作目录(环境内绝对路径)，不填时默认使用当前会话(群聊按群/私聊按用户)的持久化目录,使用这个不要用cd命令",
    },
    "timeout": {
        "type": "integer",
        "description": "前台等待时长(毫秒)，默认 120000,最大 600000。仅控制前台等待,超时不杀进程而是自动转为后台并返回 shell_id",
        "default": 120000,
        "minimum": 1000,
        "maximum": 600000,
    },
    "background": {
        "type": "boolean",
        "description": "是否立即放到后台执行，默认 false。为 true 时立即返回 shell_id,完成后会自动通知当前会话",
        "default": False,
    },
}

_CHECK_COMMAND_PROPERTIES = {
    "shell_id": {"type": "string", "description": "run_command 返回的后台命令 shell_id"},
    "tail_chars": {
        "type": "integer",
        "description": "返回最新输出的末尾字符数，默认 3000",
        "default": 3000,
        "minimum": 200,
        "maximum": 10000,
    },
}

_KILL_COMMAND_PROPERTIES = {
    "shell_id": {"type": "string", "description": "要强制终止的后台命令 shell_id"},
}

_SEND_FILE_PROPERTIES = {
    "path": {"type": "string", "description": "环境内文件的绝对路径"},
}

_ADD_FILE_PROPERTIES = {
    "file_name": {"type": "string", "description": "要上传的文件名(需在聊天上下文中存在)"},
    "dest": {"type": "string", "description": "环境内目标绝对路径，留空时默认上传到工作区根目录"},
}

_READ_MULTIMODAL_CONTENT_PROPERTIES = {
    "path": {
        "type": "string",
        "description": (
            "要读取的图片、音频或视频文件路径。相对路径基于当前会话工作区"
            "也可传环境内绝对路径"
        ),
    },
}


async def run_python_code(code: str, message_data: atriMessageEvent, files: list[str] | None = None) -> str:
    """在沙盒中执行 Python 代码并回传生成文件"""
    require_sandbox()

    file_segments = []
    if files:
        file_segments = await collect_context_file_segments(message_data, files)

    execution_result: ExecutionResult = await run_python_code_with_segments(
        code=code,
        group_id=message_data.group_id,
        user_id=message_data.user_id,
        file_segments=file_segments,
    )

    output_text = execution_result.text
    if len(output_text) > MAX_OUTPUT_CHARS:
        output_text = f"[截取末尾{MAX_OUTPUT_CHARS}字符]\n...{output_text[-MAX_OUTPUT_CHARS:]}"

    await message_data.deliver_merge_text(
        message=f"{code}\n\n执行的输出:\n{output_text}",
        source="执行的代码",
    )

    if execution_result.files:
        file = execution_result.files[0]
        filename = file.path

        if (filename.rsplit(".", 1)[-1].lower() if "." in filename else "") in _IMAGE_EXTS:
            await message_data.deliver_image("base64://" + file.to_base64(), local_Path_type=False)
            return f"代码执行结果是:{output_text}\n并且已经发送代码生成图片:{filename}"
        else:
            await message_data.deliver_file(
                url_file="base64://" + file.to_base64(),
                name=file.path,
                local_Path_type=False,
            )
            return f"代码执行结果是:{output_text}\n并且已经打包发送代码生成文件:{filename}"

    return f"代码执行结果是:{output_text}"


async def run_command(
    command: str,
    message_data: atriMessageEvent,
    workdir: str | None = None,
    timeout: int | None = None,
    background: bool = False,
) -> str:
    """在沙盒中流式执行 Shell 命令（支持超时转后台、立即后台、日志落盘与完成通知）。"""
    sand_box = require_sandbox()
    if not sand_box.is_running:
        await sand_box.start()

    data_dir, shared_dir, session_type, session_id = session_dirs(
        message_data.group_id, message_data.user_id
    )
    if not workdir:
        workdir = data_dir

    # 本机直执行时提前确保共享目录存在（隔离后端由 start_command_stream 按 env 确保）
    if getattr(sand_box, "backend", "") == "no-sandbox":
        import os

        os.makedirs(shared_dir, exist_ok=True)

    session_env = {
        "GROUP_ID": session_id,
        "GROUP_WORKSPACE": data_dir,
        "SESSION_TYPE": session_type,
        "SESSION_ID": session_id,
        "SESSION_WORKSPACE": data_dir,
        "SHARED_DIR": shared_dir,
    }

    shell_cfg = _get_shell_config()
    wait_ms = shell_cfg["default_timeout_ms"] if timeout is None else int(timeout)
    wait_ms = max(1000, min(wait_ms, shell_cfg["max_timeout_ms"]))

    await message_data.deliver_merge_text(
        message=f"在 {workdir} 目录执行命令:\n{command}",
        source="执行Shell命令",
    )

    origin = ShellOrigin(
        event=message_data,
        chat_scope=str(getattr(message_data, "chat_scope", "group") or "group"),
        group_id=message_data.group_id,
        user_id=message_data.user_id,
    )
    mgr = get_shell_job_manager()
    job = await mgr.start_job(
        sand_box,
        command,
        workdir=workdir,
        env=session_env,
        origin=origin,
        source="ai",
        notify_on_complete=bool(background),
    )

    if background:
        return (
            f"[后台运行中] shell_id={job.shell_id}\n"
            f"目录: {job.workdir}\n"
            f"日志: {job.log_path}\n"
            "命令已放入后台执行，完成后会自动通知当前会话；也可随时用 check_command 查看进度或 kill_command 终止。"
        )

    finished = await mgr.wait_foreground(job, wait_ms)
    if not finished:
        tail = job.get_tail(MAX_OUTPUT_CHARS).strip()
        tail_block = f"\n当前输出尾部:\n{tail}" if tail else "\n(暂未产生输出)"
        return (
            f"[前台等待超时({wait_ms}ms)，已转为后台继续执行] shell_id={job.shell_id}\n"
            f"目录: {job.workdir}\n"
            f"日志: {job.log_path}"
            f"{tail_block}\n"
            "命令仍在后台运行，完成后会自动通知；可用 check_command 查询最新输出或 kill_command 终止。"
        )

    output = job.get_tail(MAX_OUTPUT_CHARS).strip()
    if job._total_chars > MAX_OUTPUT_CHARS:
        output = f"[输出过长，截取末尾 {MAX_OUTPUT_CHARS} 字符，完整日志: {job.log_path}]\n...{output}"

    status = "成功" if job.exit_code == 0 else f"失败(exit_code={job.exit_code})"
    header = f"[{status}] shell_id={job.shell_id} (耗时 {job.duration_seconds:.1f}s)"
    return f"{header}\n{output}" if output else f"{header}\n(无输出)"


async def check_command(
    shell_id: str,
    message_data: atriMessageEvent,
    tail_chars: int = 3000,
) -> str:
    """查询指定后台命令的状态与最新输出。"""
    mgr = get_shell_job_manager()
    job = mgr.get_job(shell_id)
    if job is None:
        return f"[Error] 未找到 shell_id={shell_id} 的命令任务"

    limit = max(200, min(int(tail_chars), 10000))
    tail = job.get_tail(limit).strip() or "(无输出)"
    exit_info = "" if job.exit_code is None else f", exit_code={job.exit_code}"
    return (
        f"[状态: {job.status}{exit_info}] shell_id={job.shell_id} (耗时 {job.duration_seconds:.1f}s)\n"
        f"命令: {job.command}\n"
        f"目录: {job.workdir}\n"
        f"日志: {job.log_path}\n"
        f"最新输出:\n{tail}"
    )


async def kill_command(shell_id: str, message_data: atriMessageEvent) -> str:
    """强制终止指定后台命令及其子进程树。"""
    mgr = get_shell_job_manager()
    job = mgr.get_job(shell_id)
    if job is None:
        return f"[Error] 未找到 shell_id={shell_id} 的命令任务"
    if job.status != "running":
        return f"[提示] shell_id={shell_id} 当前状态为 {job.status}，无需终止"

    mgr.kill_job(shell_id)
    return f"[已终止] shell_id={shell_id} ({job.command})"


async def send_file(path: str, message_data: atriMessageEvent) -> str:
    """将沙盒内生成的文件发送给用户"""
    sand_box = require_sandbox()
    if not sand_box.is_running:
        return "[Error]沙盒未运行"

    try:
        read_result = await read_sandbox_bytes(path, _MAX_SEND_BYTES)
    except Exception as e:
        return f"[Error]读取沙盒文件失败:{e}"

    if read_result is None:
        return f"[Error]文件不存在:{path}"
    content, filename = read_result

    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    b64_content = f"base64://{base64.b64encode(content).decode()}"
    if ext in _IMAGE_EXTS:
        await message_data.deliver_image(b64_content, local_Path_type=False)
        return f"已发送图片:{filename}"
    else:
        await message_data.deliver_file(url_file=b64_content, name=filename, local_Path_type=False)
        return f"已发送文件: {filename}"


async def add_file(file_name: str, message_data: atriMessageEvent, dest: str = "") -> str:
    """将聊天上下文中的文件上传到沙盒内指定路径"""
    sand_box = require_sandbox()

    if not sand_box.is_running:
        await sand_box.start()

    segments = await collect_context_file_segments(message_data, [file_name])
    segment = segments[0] if segments else None

    if not segment:
        return f"[Error]在聊天上下文中未找到文件: {file_name}"
    if not segment.url:
        return f"[Error]文件{file_name}没有可下载的地址"

    remote_path = dest if dest else f"{sand_box.work_dir}/{file_name}"
    try:
        _, content = await resolve_file_to_bytes(
            segment.url, file_name, max_bytes=_COLLECT_MAX_BYTES
        )
    except Exception as e:
        return f"[Error]读取文件{file_name}失败: {e}"
    await _upload_bytes_to_sandbox(content=content, remote_path=remote_path)
    return f"已上传 {file_name} → {remote_path} ({len(content)} 字节)"


async def read_multimodal_content(path: str, message_data: atriMessageEvent) -> CallToolResult:
    """读取工作区媒体；模型能力判断与不支持时的文本降级由结果格式化层负责。"""
    return await read_workspace_media(
        path,
        group_id=message_data.group_id,
        user_id=message_data.user_id,
    )


SANDBOX_TOOL_SPECS: list[tuple[str, Any, dict, dict]] = [
    ("run_python_code", run_python_code, _RUN_PYTHON_CODE_PROPERTIES, {"required": ["code"]}),
    ("run_command", run_command, _RUN_COMMAND_PROPERTIES, {"required": ["command"]}),
    ("check_command", check_command, _CHECK_COMMAND_PROPERTIES, {"required": ["shell_id"]}),
    ("kill_command", kill_command, _KILL_COMMAND_PROPERTIES, {"required": ["shell_id"]}),
    ("send_file", send_file, _SEND_FILE_PROPERTIES, {"required": ["path"]}),
    ("add_file", add_file, _ADD_FILE_PROPERTIES, {"required": ["file_name"]}),
    (
        "read_multimodal_content",
        read_multimodal_content,
        _READ_MULTIMODAL_CONTENT_PROPERTIES,
        {"required": ["path"]},
    ),
]
