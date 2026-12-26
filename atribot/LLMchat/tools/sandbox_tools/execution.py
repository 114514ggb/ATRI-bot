"""沙盒内 Python 代码执行引擎(供 ``PythonExecutionFeature`` 与 ``run_python_code`` 工具使用)"""

from atribot.common_utils import resolve_file_to_bytes
from atribot.core.service_container import container
from atribot.core.type.bot_types import atriMessageEvent
from atribot.core.type.chat_message_types import FileMessageSegment
from atribot.LLMchat.sandbox.sandbox_base import ExecutionEnvironment, ExecutionResult
from atribot.LLMchat.tools.sandbox_tools.runtime import (
    new_run_id,
    require_sandbox,
)

_COLLECT_MAX_BYTES = 200 * 1024 * 1024
"""输入文件进沙盒的大小上限(与 send_file 的 200MB 读取上限对齐)"""


async def collect_context_file_segments(
    message_data: atriMessageEvent,
    names: list[str],
) -> list[FileMessageSegment]:
    """按文件名从聊天上下文或 WebUI 附件注册表中收集输入文件段。

    优先使用事件上注入的 ``file_resolver``（WebUI 附件注册表，返回本地路径段），
    未注入时回退到 ``ChatManager`` 聊天上下文检索（QQ 平台，``url`` 为网络地址）。

    Args:
        message_data: 当前聊天消息事件信封。
        names: 待查找的文件名列表。

    Returns:
        匹配到的 ``FileMessageSegment`` 列表。
    """
    resolver = message_data.get_extra("file_resolver")
    if callable(resolver):
        return list(resolver(names) or [])

    from atribot.core.cache.management_chat_example import ChatManager

    chat_manager: ChatManager = container.get_by_type(ChatManager)
    remaining = set(names)
    if message_data.group_id is not None:
        context_messages = (await chat_manager.get_group_context(message_data.group_id)).messages
    else:
        context_messages = (await chat_manager.get_private_context(message_data.user_id)).messages

    segments: list[FileMessageSegment] = []
    for message in list(context_messages):
        for segment in message.segments:
            if isinstance(segment, FileMessageSegment) and segment.file_name in remaining:
                segments.append(segment)
                remaining.remove(segment.file_name)
                if not remaining:
                    return segments
    return segments


async def run_python_code_with_segments(
    code: str,
    group_id: int | None = None,
    user_id: int | None = None,
    file_segments: list[FileMessageSegment] | None = None,
    timeout: int = 30,
    max_file_size: int = 100 * 1024 * 1024,
    max_total_size: int = 200 * 1024 * 1024,
    *,
    env: ExecutionEnvironment | None = None,
) -> ExecutionResult:
    """在目标环境的会话临时目录中执行 Python 代码，同时注入会话持久化目录环境变量与输入附件。

    Args:
        code: 要执行的 Python 源码文本。
        group_id: 群号（私聊为 ``None``）。
        user_id: 用户 QQ 号。
        file_segments: 需要下载并拷贝到脚本同级目录的聊天文件段列表。
        timeout: 执行超时时间（秒）。
        max_file_size: 单个生成文件的最大允许字节数。
        max_total_size: 全部生成文件的合计最大允许字节数。
        env: 目标执行环境实例，为 ``None`` 时取当前激活沙盒。

    Returns:
        包含输出文本及收集到的生成文件的 ``ExecutionResult``。

    Raises:
        ValueError: 输入文件段缺失文件名或下载地址时抛出。
    """
    sand_box = env if env is not None else require_sandbox()
    if not sand_box.is_running:
        await sand_box.start()

    ws = sand_box.workspace.session_info(group_id, user_id)
    run_dir = f"{ws.tmp_dir}/run_{new_run_id()}"
    script_name = "main.py"
    script_path = f"{run_dir}/{script_name}"
    ignored_names: set[str] = {script_name}

    try:
        await sand_box.mkdir(ws.data_dir, ws.shared_dir, run_dir)

        for segment in file_segments or []:
            if not segment.file_name:
                raise ValueError("file_name为空")
            if not segment.url:
                raise ValueError(f"文件 {segment.file_name} 缺少可下载的 url")

            _, content = await resolve_file_to_bytes(
                segment.url, segment.file_name, max_bytes=_COLLECT_MAX_BYTES
            )
            await sand_box.write_bytes(f"{run_dir}/{segment.file_name}", content)
            ignored_names.add(segment.file_name)

        await sand_box.write_bytes(script_path, code.encode("utf-8"))

        exec_result = await sand_box.exec_command(
            f"{sand_box.python_bin} -u {script_name}",
            cwd=run_dir,
            env=ws.to_env_vars(sand_box.env_id),
            timeout=timeout,
        )

        generated_files, warning_msg = await sand_box.collect_directory_files(
            run_dir,
            ignored_names=ignored_names,
            max_file_size=max_file_size,
            max_total_size=max_total_size,
        )

        if warning_msg:
            exec_result.stderr += warning_msg
            exec_result.text += warning_msg

        exec_result.files = generated_files
        return exec_result
    finally:
        if run_dir.startswith(ws.tmp_dir) and "run_" in run_dir:
            await sand_box.rmtree(run_dir)
