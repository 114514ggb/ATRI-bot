"""三大标准内置环境功能包（Shell / Python / WorkspaceFiles）。

通过 ``register_sandbox_feature`` 自动登记到全局 ``feature_registry``。
后续要增加任何“随环境能力切换”的新功能（如浏览器自动化、持久化 Jupyter REPL、
远程运维、GPU 媒体处理等），只需同样继承 ``SandboxFeature`` 并注册即可。
"""
import base64
from typing import Any

from mcp.types import CallToolResult

from atribot.common_utils import resolve_file_to_bytes
from atribot.core.type.bot_types import atriMessageEvent
from atribot.core.type.context_types import TaskExecutionStatus
from atribot.LLMchat.sandbox.sandbox_base import ExecutionEnvironment, ExecutionResult
from atribot.LLMchat.sandbox.spec import Capability, EnvDescriptor
from atribot.LLMchat.tools.sandbox_tools.execution import (
    _COLLECT_MAX_BYTES,
    collect_context_file_segments,
    run_python_code_with_segments,
)
from atribot.LLMchat.tools.sandbox_tools.feature_base import (
    EnvToolSpec,
    SandboxFeature,
    describe_runtime_header,
    describe_shell_hint,
    describe_workspace_hint,
    register_sandbox_feature,
)
from atribot.LLMchat.tools.sandbox_tools.media_read import read_workspace_media
from atribot.LLMchat.tools.sandbox_tools.runtime import require_sandbox
from atribot.LLMchat.tools.sandbox_tools.shell_jobs import (
    ShellOrigin,
    _get_shell_config,
    get_shell_job_manager,
)

MAX_OUTPUT_CHARS = 3000
_IMAGE_EXTS = {"png", "jpg", "jpeg", "gif"}
_MAX_SEND_BYTES = 200 * 1024 * 1024


RUN_PYTHON_CODE_PROPERTIES: dict[str, Any] = {
    "code": {"type": "string", "description": "The Python code to execute"},
    "files": {
        "type": "array",
        "description": "你在上下文中看到的要临时使用文件名称列表，会自动把对应文件名的文件放在脚本同级目录,脚本运行完后删除",
        "items": {"type": "string"},
    },
}

RUN_COMMAND_PROPERTIES: dict[str, Any] = {
    "command": {"type": "string", "description": "要执行的 Shell 命令"},
    "workdir": {
        "type": "string",
        "description": "执行命令的工作目录(环境内绝对路径)，不填时默认使用当前会话(群聊按群/私聊按用户)的持久化目录,使用这个不要用cd命令",
    },
    "timeout": {
        "type": "integer",
        "description": "前台等待时长(毫秒)，仅控制前台等待,超时不杀进程而是自动转为后台并返回 shell_id",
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

CHECK_COMMAND_PROPERTIES: dict[str, Any] = {
    "shell_id": {"type": "string", "description": "run_command 返回的后台命令 shell_id"},
    "tail_chars": {
        "type": "integer",
        "description": "返回最新输出的末尾字符数，默认 3000",
        "default": 3000,
        "minimum": 200,
        "maximum": 10000,
    },
}

KILL_COMMAND_PROPERTIES: dict[str, Any] = {
    "shell_id": {"type": "string", "description": "要强制终止的后台命令 shell_id"},
}

SEND_FILE_PROPERTIES: dict[str, Any] = {
    "path": {"type": "string", "description": "环境内文件的路径（相对会话工作区或环境内绝对路径）"},
}

ADD_FILE_PROPERTIES: dict[str, Any] = {
    "file_name": {"type": "string", "description": "要上传的文件名(需在聊天上下文中存在)"},
    "dest": {"type": "string", "description": "环境内目标路径，留空时默认上传到当前会话持久化工作区"},
}

READ_MULTIMODAL_CONTENT_PROPERTIES: dict[str, Any] = {
    "path": {
        "type": "string",
        "description": "要读取的图片、音频或视频文件路径。相对路径基于当前会话工作区，也可传环境内绝对路径",
    },
}


async def handle_run_python_code(
    code: str,
    message_data: atriMessageEvent,
    files: list[str] | None = None,
    env: ExecutionEnvironment | None = None,
) -> str:
    """在目标环境中执行 Python 代码并自动回传新生成的图片或文件。

    Args:
        code: 要执行的 Python 源码文本。
        message_data: 当前聊天消息事件信封。
        files: 需要从聊天上下文临时拷贝到脚本同级目录的文件名列表。
        env: 注入的执行环境实例，为 ``None`` 时获取当前激活沙盒。

    Returns:
        截断保护后的标准输出与文件发送提示文本。
    """
    sand_box = env if env is not None else require_sandbox()
    if not sand_box.is_running:
        await sand_box.start()

    file_segments = []
    if files:
        file_segments = await collect_context_file_segments(message_data, files)

    execution_result: ExecutionResult = await run_python_code_with_segments(
        code=code,
        group_id=message_data.group_id,
        user_id=message_data.user_id,
        file_segments=file_segments,
        env=sand_box,
    )

    output_text = execution_result.text
    if len(output_text) > MAX_OUTPUT_CHARS:
        output_text = f"[截取末尾{MAX_OUTPUT_CHARS}字符]\n...{output_text[-MAX_OUTPUT_CHARS:]}"

    await message_data.deliver_merge_text(
        message=f"[环境: {sand_box.env_id}]\n{code}\n\n执行的输出:\n{output_text}",
        source="执行的代码",
    )

    if execution_result.files:
        file = execution_result.files[0]
        filename = file.path
        if (filename.rsplit(".", 1)[-1].lower() if "." in filename else "") in _IMAGE_EXTS:
            await message_data.deliver_image("base64://" + file.to_base64(), local_Path_type=False)
            return f"代码执行结果是:{output_text}\n并且已经发送代码生成图片:{filename}"
        await message_data.deliver_file(
            url_file="base64://" + file.to_base64(),
            name=file.path,
            local_Path_type=False,
        )
        return f"代码执行结果是:{output_text}\n并且已经打包发送代码生成文件:{filename}"

    return f"代码执行结果是:{output_text}"


async def handle_run_command(
    command: str,
    message_data: atriMessageEvent,
    workdir: str | None = None,
    timeout: int | None = None,
    background: bool = False,
    env: ExecutionEnvironment | None = None,
    job_manager=None,
) -> str:
    """在目标环境中流式执行 Shell 命令，支持前台等待超时自动转后台。

    Args:
        command: 要执行的 Shell 命令字符串。
        message_data: 当前聊天消息事件信封。
        workdir: 指定执行目录，留空时默认使用会话持久化工作目录。
        timeout: 前台等待时长（毫秒），超时不杀进程而是转为后台继续运行。
        background: 是否立即放入后台运行并在结束时回调通知会话。
        env: 注入的执行环境实例，为 ``None`` 时获取当前激活沙盒。
        job_manager: 可选的 ``ShellJobManager`` 实例（单测注入用）。

    Returns:
        包含 ``shell_id``、运行状态及输出尾部的格式化结果文本。
    """
    sand_box = env if env is not None else require_sandbox()
    if not sand_box.is_running:
        await sand_box.start()

    ws = sand_box.workspace.session_info(message_data.group_id, message_data.user_id)
    effective_workdir = workdir or ws.data_dir
    await sand_box.mkdir(effective_workdir, ws.shared_dir)

    session_env = ws.to_env_vars(sand_box.env_id)
    shell_cfg = _get_shell_config()
    wait_ms = shell_cfg.default_timeout_ms if timeout is None else int(timeout)
    wait_ms = max(1000, min(wait_ms, shell_cfg.max_timeout_ms))

    await message_data.deliver_merge_text(
        message=f"[环境: {sand_box.env_id}] 在 {effective_workdir} 目录执行命令:\n{command}",
        source="执行Shell命令",
    )

    effective_scope = (
        message_data.chat_scope
        if getattr(message_data, "chat_scope", None) in ("group", "private")
        else ("group" if getattr(message_data, "group_id", None) else "private")
    )
    origin = ShellOrigin(
        event=message_data,
        chat_scope=effective_scope,
        group_id=message_data.group_id,
        user_id=message_data.user_id,
    )
    mgr = job_manager if job_manager is not None else get_shell_job_manager()
    job = await mgr.start_job(
        sand_box,
        command,
        workdir=effective_workdir,
        env=session_env,
        origin=origin,
        source="ai",
        notify_on_complete=bool(background),
        env_id=sand_box.env_id,
    )

    if background:
        return (
            f"[后台运行中] shell_id={job.shell_id} (环境: {job.env_id})\n"
            f"目录: {job.workdir}\n"
            f"日志: {job.log_path}\n"
            "命令已放入后台执行，完成后会自动通知当前会话；也可随时用 check_command 查看进度或 kill_command 终止。"
        )

    finished = await mgr.wait_foreground(job, wait_ms)
    if not finished:
        tail = job.get_tail(MAX_OUTPUT_CHARS).strip()
        tail_block = f"\n当前输出尾部:\n{tail}" if tail else "\n(暂未产生输出)"
        return (
            f"[前台等待超时({wait_ms}ms)，已转为后台继续执行] shell_id={job.shell_id} (环境: {job.env_id})\n"
            f"目录: {job.workdir}\n"
            f"日志: {job.log_path}"
            f"{tail_block}\n"
            "命令仍在后台运行，完成后会自动通知；可用 check_command 查询最新输出或 kill_command 终止。"
        )

    output = job.get_tail(MAX_OUTPUT_CHARS).strip()
    if job._total_chars > MAX_OUTPUT_CHARS:
        output = f"[输出过长，截取末尾 {MAX_OUTPUT_CHARS} 字符，完整日志: {job.log_path}]\n...{output}"

    status = "成功" if job.exit_code == 0 else f"失败(exit_code={job.exit_code})"
    header = f"[{status}] shell_id={job.shell_id} (环境: {job.env_id}, 耗时 {job.duration_seconds:.1f}s)"
    return f"{header}\n{output}" if output else f"{header}\n(无输出)"


async def handle_check_command(
    shell_id: str,
    message_data: atriMessageEvent | None = None,
    tail_chars: int = 3000,
    job_manager=None,
) -> str:
    """查询指定后台命令的状态与最新输出（纯内存查询，无需唤醒环境容器）。

    Args:
        shell_id: ``run_command`` 返回的命令任务 ID。
        message_data: 消息事件信封（可选）。
        tail_chars: 返回输出末尾的最大字符数（200~10000）。
        job_manager: 可选的 ``ShellJobManager`` 实例。

    Returns:
        任务状态、退出码、耗时及最新输出摘要文本。
    """
    mgr = job_manager if job_manager is not None else get_shell_job_manager()
    job = mgr.get_job(shell_id)
    if job is None:
        return f"[Error] 未找到 shell_id={shell_id} 的命令任务"

    limit = max(200, min(int(tail_chars), 10000))
    tail = job.get_tail(limit).strip() or "(无输出)"
    exit_info = "" if job.exit_code is None else f", exit_code={job.exit_code}"
    return (
        f"[状态: {job.status}{exit_info}] shell_id={job.shell_id} (环境: {job.env_id}, 耗时 {job.duration_seconds:.1f}s)\n"
        f"命令: {job.command}\n"
        f"目录: {job.workdir}\n"
        f"日志: {job.log_path}\n"
        f"最新输出:\n{tail}"
    )


async def handle_kill_command(
    shell_id: str,
    message_data: atriMessageEvent | None = None,
    job_manager=None,
) -> str:
    """强制终止指定后台命令及其子进程树。

    Args:
        shell_id: 要终止的命令任务 ID。
        message_data: 消息事件信封（可选）。
        job_manager: 可选的 ``ShellJobManager`` 实例。

    Returns:
        终止操作执行结果提示文本。
    """
    mgr = job_manager if job_manager is not None else get_shell_job_manager()
    job = mgr.get_job(shell_id)
    if job is None:
        return f"[Error] 未找到 shell_id={shell_id} 的命令任务"
    if job.status is not TaskExecutionStatus.RUNNING:
        return f"[提示] shell_id={shell_id} 当前状态为 {job.status.value}，无需终止"

    mgr.kill_job(shell_id)
    return f"[已终止] shell_id={shell_id} (环境: {job.env_id}, 命令: {job.command})"


async def handle_send_file(
    path: str,
    message_data: atriMessageEvent,
    env: ExecutionEnvironment | None = None,
) -> str:
    """将目标环境内的图片或文件发送到当前聊天会话。

    Args:
        path: 环境内文件路径（支持相对会话持久化工作区或环境内绝对路径）。
        message_data: 当前聊天消息事件信封。
        env: 注入的执行环境实例，为 ``None`` 时获取当前激活沙盒。

    Returns:
        发送成功或错误原因提示文本。
    """
    sand_box = env if env is not None else require_sandbox()
    if not sand_box.is_running:
        await sand_box.start()

    try:
        resolved = sand_box.workspace.resolve_path(
            path, message_data.group_id, message_data.user_id
        )
        read_result = await sand_box.read_bytes(resolved, max_bytes=_MAX_SEND_BYTES)
    except Exception as e:
        return f"[Error]读取环境文件失败:{e}"

    if read_result is None:
        return f"[Error]文件不存在:{path}"
    content, filename = read_result

    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    b64_content = f"base64://{base64.b64encode(content).decode()}"
    if ext in _IMAGE_EXTS:
        await message_data.deliver_image(b64_content, local_Path_type=False)
        return f"已发送图片:{filename}"
    await message_data.deliver_file(url_file=b64_content, name=filename, local_Path_type=False)
    return f"已发送文件: {filename}"


async def handle_add_file(
    file_name: str,
    message_data: atriMessageEvent,
    dest: str = "",
    env: ExecutionEnvironment | None = None,
) -> str:
    """将聊天上下文中的附件或媒体上传写入到目标环境指定路径。

    Args:
        file_name: 聊天上下文中出现的文件名。
        message_data: 当前聊天消息事件信封。
        dest: 目标保存路径（相对会话工作区或绝对路径），留空时默认写入会话持久化目录。
        env: 注入的执行环境实例，为 ``None`` 时获取当前激活沙盒。

    Returns:
        上传结果路径与字节数说明，或错误提示文本。
    """
    sand_box = env if env is not None else require_sandbox()
    if not sand_box.is_running:
        await sand_box.start()

    segments = await collect_context_file_segments(message_data, [file_name])
    segment = segments[0] if segments else None

    if not segment:
        return f"[Error]在聊天上下文中未找到文件: {file_name}"
    if not segment.url:
        return f"[Error]文件{file_name}没有可下载的地址"

    if dest:
        remote_path = sand_box.workspace.resolve_path(
            dest, message_data.group_id, message_data.user_id
        )
    else:
        ws = sand_box.workspace.session_info(message_data.group_id, message_data.user_id)
        remote_path = f"{ws.data_dir}/{file_name}"

    try:
        _, content = await resolve_file_to_bytes(
            segment.url, file_name, max_bytes=_COLLECT_MAX_BYTES
        )
    except Exception as e:
        return f"[Error]读取文件{file_name}失败: {e}"

    await sand_box.write_bytes(remote_path, content)
    return f"已上传 {file_name} → [{sand_box.env_id}] {remote_path} ({len(content)} 字节)"


async def handle_read_multimodal_content(
    path: str,
    message_data: atriMessageEvent,
    env: ExecutionEnvironment | None = None,
) -> CallToolResult:
    """读取目标环境工作区中的图片、音频或视频文件并返回 MCP 多模态内容块。

    Args:
        path: 媒体文件路径（相对会话持久化目录或环境内绝对路径）。
        message_data: 当前聊天消息事件信封。
        env: 注入的执行环境实例。

    Returns:
        包含文本说明与转码后媒体内容块的 ``CallToolResult``。
    """
    return await read_workspace_media(
        path,
        group_id=message_data.group_id,
        user_id=message_data.user_id,
        env=env,
    )


class ShellExecutionFeature(SandboxFeature):
    """通用流式终端与后台任务功能包。"""

    feature_id = "shell_execution"
    required_capabilities = frozenset({Capability.SHELL})

    def build_tools(self, descriptor: EnvDescriptor) -> list[EnvToolSpec]:
        extra_note = f":{descriptor.runtime_notes}" if descriptor.runtime_notes else ""
        run_desc = (
            f"执行 Shell 命令(流式输出落盘，支持后台执行)。"
            f"{describe_runtime_header(descriptor)},{describe_shell_hint(descriptor)}{extra_note}。"
            f"{describe_workspace_hint(descriptor, env_exports=True, env_style='shell')};"
            "不填 workdir 时默认在当前会话持久化目录(SESSION_WORKSPACE)中执行，"
            "每次调用独立进程(切目录请传 workdir 参数而非 cd);"
            "期间可用 check_command 查看进度、用 kill_command 终止任务。"
        )
        check_desc = (
            "查询由 run_command 启动的命令任务状态、所属环境、退出码、日志路径与最新输出尾部。"
            "传入 run_command 返回的 shell_id 即可随时查看后台进度或最终结果。"
        )
        kill_desc = (
            "强制终止由 run_command 启动且仍在后台运行的命令及其子进程树。传入对应的 shell_id。"
        )
        return [
            EnvToolSpec(
                name="run_command",
                description=run_desc,
                properties=RUN_COMMAND_PROPERTIES,
                required=["command"],
                handler=handle_run_command,
                auto_start_env=True,
            ),
            EnvToolSpec(
                name="check_command",
                description=check_desc,
                properties=CHECK_COMMAND_PROPERTIES,
                required=["shell_id"],
                handler=handle_check_command,
                auto_start_env=False,
                concurrent=True,
            ),
            EnvToolSpec(
                name="kill_command",
                description=kill_desc,
                properties=KILL_COMMAND_PROPERTIES,
                required=["shell_id"],
                handler=handle_kill_command,
                auto_start_env=False,
                concurrent=True,
            ),
        ]


class PythonExecutionFeature(SandboxFeature):
    """一次性 Python 脚本执行与自动产物收集功能包。"""

    feature_id = "python_execution"
    required_capabilities = frozenset({
        Capability.FILESYSTEM,
        Capability.SHELL,
        Capability.PYTHON,
    })

    def build_tools(self, descriptor: EnvDescriptor) -> list[EnvToolSpec]:
        libs_note = descriptor.installed_hint or "标准 Python 环境"
        py_desc = (
            f"一次性执行 Python 代码，可传入输入文件并返回执行结果与新生成文件，然后删除脚本和文件"
            f"{describe_runtime_header(descriptor)}，解释器 {descriptor.python_bin}({libs_note})"
            f"{describe_workspace_hint(descriptor, env_exports=True, env_style='python')};"
            "生成文件直接写在脚本同级目录且不超过限制时会自动发送给用户"
        )
        return [
            EnvToolSpec(
                name="run_python_code",
                description=py_desc,
                properties=RUN_PYTHON_CODE_PROPERTIES,
                required=["code"],
                handler=handle_run_python_code,
                auto_start_env=True,
            ),
        ]


class WorkspaceFilesFeature(SandboxFeature):
    """工作区文件收发与多模态媒体检视功能包"""

    feature_id = "workspace_files"
    required_capabilities = frozenset({Capability.FILESYSTEM})

    def build_tools(self, descriptor: EnvDescriptor) -> list[EnvToolSpec]:
        scope = "本机" if descriptor.is_local else "环境内"
        send_desc = (
            f"将 [{descriptor.env_id}] {scope}的文件发送给用户。"
            f"path 支持相对当前会话工作区路径或{scope}绝对路径（根目录 {descriptor.work_dir}）。"
        )
        add_desc = (
            f"提供文件名后，将聊天上下文中存在的文件、图片、音频或视频上传到 [{descriptor.env_id}] {scope}。"
            f"dest 支持相对会话工作区或绝对路径，留空默认放在当前会话持久化工作区下。"
        )
        read_mm_desc = (
            f"查看存在于 [{descriptor.env_id}] {scope}工作区中的图片、音频或视频文件，"
            "把指定路径的媒体加载到当前对话上下文供你查看或聆听。"
            f"path 为相对路径时基于当前会话工作区，也可传{scope}绝对路径（根目录 {descriptor.work_dir}）。"
            "仅支持图片(30MB)、音频(50MB)、视频(200MB)，会统一压缩/转码。"
        )
        return [
            EnvToolSpec(
                name="send_file",
                description=send_desc,
                properties=SEND_FILE_PROPERTIES,
                required=["path"],
                handler=handle_send_file,
                auto_start_env=True,
            ),
            EnvToolSpec(
                name="add_file",
                description=add_desc,
                properties=ADD_FILE_PROPERTIES,
                required=["file_name"],
                handler=handle_add_file,
                auto_start_env=True,
            ),
            EnvToolSpec(
                name="read_multimodal_content",
                description=read_mm_desc,
                properties=READ_MULTIMODAL_CONTENT_PROPERTIES,
                required=["path"],
                required_capabilities=frozenset({Capability.MULTIMODAL_READ}),
                handler=handle_read_multimodal_content,
                auto_start_env=True,
                concurrent=True,
            ),
        ]


# 模块导入即完成三大核心功能包注册（无容器访问副作用）
register_sandbox_feature(ShellExecutionFeature())
register_sandbox_feature(PythonExecutionFeature())
register_sandbox_feature(WorkspaceFilesFeature())
