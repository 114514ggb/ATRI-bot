import base64
import io
import mimetypes
import os
import posixpath
import tempfile
import time
import uuid
import zipfile
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable, List

from atribot.LLMchat.sandbox.workspace import WorkspaceLayout


@dataclass(slots=True)
class GeneratedFile:
    """沙盒执行产生的单个文件对象。

    Attributes:
        path: 文件名或相对路径。
        content: 文件的二进制内容。
        type: MIME 类型字符串（未知时为 ``"unknown"``）。
    """

    path: str
    content: bytes
    type: str = "unknown"

    def save(self, local_dir: str) -> None:
        """将生成的文件写入宿主机本地目录。

        Args:
            local_dir: 目标保存目录路径。
        """
        full_path = os.path.join(local_dir, self.path)
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        with open(full_path, "wb") as f:
            f.write(self.content)

    def to_base64(self, encoding: str = "utf-8") -> str:
        """将文件二进制内容编码为 Base64 字符串。

        Args:
            encoding: 返回字符串的文本编码，默认 ``"utf-8"``。

        Returns:
            Base64 编码后的文本字符串。
        """
        return base64.b64encode(self.content).decode(encoding)

    @property
    def size(self) -> int:
        """返回文件字节大小。"""
        return len(self.content)


@dataclass(slots=True)
class ExecutionResult:
    """命令或代码在执行环境中的统一返回结果。

    Attributes:
        stdout: 标准输出文本。
        stderr: 标准错误文本。
        exit_code: 进程退出码（``0`` 表示成功，非 ``0`` 表示失败或超时）。
        text: 合并 ``stdout`` 与 ``stderr`` 后的可读输出文本。
        files: 执行期间收集到的新生成文件列表。
    """

    stdout: str
    stderr: str
    exit_code: int
    text: str
    files: List[GeneratedFile] = field(default_factory=list)


def pack_collected_files(
    candidates: list[tuple[str, bytes]],
    warnings: list[str],
    max_total_size: int,
) -> tuple[list[GeneratedFile], str]:
    """按统一规则打包目录收集到的产物文件。

    单个文件直接原样封装；多个文件压缩为单个 ``output.zip``；
    若所有候选文件总字节数超过 ``max_total_size`` 则整体丢弃并附加系统告警。

    Args:
        candidates: ``(文件名, 二进制内容)`` 候选列表。
        warnings: 收集阶段已累积的告警文本列表。
        max_total_size: 允许打包的最大总字节数上限。

    Returns:
        ``(打包后的 GeneratedFile 列表, 合并后的告警字符串)`` 二元组。
    """
    total_size = sum(len(data) for _, data in candidates)
    if total_size > max_total_size:
        return [], (
            f"\n[System Warning] Generated files ignored. Total size ({total_size} bytes) "
            f"exceeds limit ({max_total_size} bytes)."
        )

    if not candidates:
        return [], "".join(warnings)

    if len(candidates) == 1:
        filename, content = candidates[0]
        mime_type, _ = mimetypes.guess_type(filename)
        return [
            GeneratedFile(
                path=filename,
                content=content,
                type=mime_type or "application/octet-stream",
            )
        ], "".join(warnings)

    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zip_file:
        for filename, content in candidates:
            zip_file.writestr(filename, content)

    return [
        GeneratedFile(
            path="output.zip",
            content=zip_buffer.getvalue(),
            type="application/zip",
        )
    ], "".join(warnings)


class ExecutionEnvironment(ABC):
    """标准化执行环境的抽象基类（原 SandBoxBase，保留别名向下兼容）。

    所有具体后端实现均将文件系统原子操作与带 cwd/env 的进程执行内聚在本类中，
    工具层（FeaturePack）严禁对具体子类做 isinstance 特判。
    """

    backend: str = "base"
    backend_display: str = "未知沙盒后端"
    work_dir: str = "/workspace"
    shell_kind: str = "sh"

    def __init__(self, config: dict | None = None) -> None:
        """初始化执行环境基类状态。

        Args:
            config: 后端配置字典，支持 ``env_id``、``display``、``python_bin`` 等通用键。
        """
        self.config: dict = config if config is not None else {}
        self.env_id: str = str(self.config.get("env_id") or "default")
        if self.config.get("display"):
            self.backend_display = str(self.config["display"])
        self.python_bin: str = str(self.config.get("python_bin") or "python3")
        self.is_running: bool = False
        self.last_active_at: float = time.monotonic()

    @property
    def workspace(self) -> WorkspaceLayout:
        """当前环境的工作区路径布局器。"""
        return WorkspaceLayout(self.work_dir)

    def touch(self) -> None:
        """刷新环境最近活跃时间戳（供 SandboxManager 空闲 TTL 回收判定）。"""
        self.last_active_at = time.monotonic()

    @abstractmethod
    async def start(self) -> None:
        """启动环境并准备底层计算或目录资源。"""

    @abstractmethod
    async def stop(self) -> None:
        """停止并回收环境底层资源。"""

    async def restart(self) -> None:
        """重启环境（依次调用 ``stop()`` 与 ``start()``）。"""
        await self.stop()
        await self.start()

    @abstractmethod
    async def run_command(self, command: str, timeout: int = 30) -> ExecutionResult:
        """在环境默认工作目录执行一条 Shell 命令。

        Args:
            command: 要执行的 Shell 命令字符串。
            timeout: 超时时间（秒），默认 30。

        Returns:
            命令执行结果对象。
        """

    async def exec_command(
        self,
        command: str,
        *,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout: int = 30,
    ) -> ExecutionResult:
        """在指定工作目录与环境变量下执行单条命令。

        默认基于 ``start_command_stream`` 实现，具体后端可覆写为更轻量的直连调用。

        Args:
            command: 要执行的 Shell 命令字符串。
            cwd: 工作目录路径，为 ``None`` 时使用 ``self.work_dir``。
            env: 附加注入的环境变量字典。
            timeout: 超时时间（秒），默认 30。

        Returns:
            命令执行结果对象。
        """
        self.touch()
        handle = await self.start_command_stream(
            command,
            workdir=cwd,
            env=env,
            track_cwd=False,
            timeout=timeout,
        )
        return await handle.wait()

    async def run_code(self, code: str, language: str = "python", timeout: int = 30) -> ExecutionResult:
        """兼容旧接口：在临时目录执行一次性代码并在结束后清理临时目录。

        Args:
            code: 要执行的源码字符串。
            language: 语言标识（支持 ``"python"`` 与 ``"bash"``/``"sh"``/``"shell"``）。
            timeout: 超时时间（秒），默认 30。

        Returns:
            代码执行结果对象。

        Raises:
            ValueError: 传入了不支持的编程语言类型时抛出。
        """
        self.touch()
        if not self.is_running:
            await self.start()
        lang = (language or "python").lower()
        if lang in ("bash", "sh", "shell"):
            return await self.exec_command(code, timeout=timeout)
        if lang != "python":
            raise ValueError(f"不支持的编程语言类型: {language}")

        run_dir = f"{self.work_dir}/_tmp_code_{uuid.uuid4().hex[:8]}"
        script_path = f"{run_dir}/main.py"
        try:
            await self.mkdir(run_dir)
            await self.write_bytes(script_path, code.encode("utf-8"))
            return await self.exec_command(
                f"{self.python_bin} -u main.py",
                cwd=run_dir,
                timeout=timeout,
            )
        finally:
            await self.rmtree(run_dir)

    @abstractmethod
    async def start_command_stream(
        self,
        command: str,
        *,
        workdir: str | None = None,
        env: dict[str, str] | None = None,
        on_output: Callable[[str], Awaitable[None] | None] | None = None,
        track_cwd: bool = False,
        timeout: int | None = None,
    ):
        """流式启动一条 Shell 命令并返回统一的 ``CommandHandle``。

        Args:
            command: 要执行的 Shell 命令字符串。
            workdir: 命令执行目录，为 ``None`` 时使用 ``self.work_dir``。
            env: 附加注入的环境变量字典。
            on_output: 增量输出回调（同步或异步可调用对象）。
            track_cwd: 是否启用哨兵追踪命令结束后的工作目录变化（供面板终端使用）。
            timeout: 命令最大运行时长（秒），``None`` 表示不设句柄级超时。

        Returns:
            可用于等待结束或强制终止的 ``CommandHandle`` 实例。

        Raises:
            NotImplementedError: 当前后端不支持流式命令执行时抛出。
        """
        raise NotImplementedError(f"沙盒后端 {self.backend} 未实现流式命令执行(start_command_stream)")

    # ---------- 标准文件系统原语 ----------

    @abstractmethod
    async def upload_file(self, local_path: str, remote_path: str) -> None:
        """将宿主机本地文件上传到环境中。

        Args:
            local_path: 宿主机源文件路径。
            remote_path: 环境内目标文件路径。
        """

    @abstractmethod
    async def download_file(self, remote_path: str, local_path: str) -> None:
        """从环境中下载文件到宿主机本地。

        Args:
            remote_path: 环境内源文件路径。
            local_path: 宿主机目标保存路径。
        """

    @abstractmethod
    async def read_file(self, remote_path: str) -> str:
        """直接读取环境内文本文件内容。

        Args:
            remote_path: 环境内文件路径。

        Returns:
            解码后的文本内容字符串。
        """

    @abstractmethod
    async def file_exists(self, remote_path: str) -> bool:
        """检查环境内文件或目录是否存在。

        Args:
            remote_path: 环境内文件或目录路径。

        Returns:
            路径存在时返回 ``True``，否则返回 ``False``。
        """

    async def read_bytes(self, remote_path: str, max_bytes: int | None = None) -> tuple[bytes, str] | None:
        """读取环境内二进制文件。

        默认回退到 ``download_file`` 临时文件中转，Docker / Local / E2B 后端均已覆写为内存直读。

        Args:
            remote_path: 环境内文件路径。
            max_bytes: 允许读取的最大字节数，``None`` 表示不限制。

        Returns:
            ``(二进制内容, 文件名)`` 二元组；文件不存在时返回 ``None``。

        Raises:
            RuntimeError: 环境尚未启动时抛出。
            ValueError: 文件大小超过 ``max_bytes`` 限制时抛出。
        """
        self.touch()
        if not self.is_running:
            raise RuntimeError("沙盒未运行")
        if not await self.file_exists(remote_path):
            return None

        fd, tmp_path = tempfile.mkstemp(prefix="atri_download_")
        os.close(fd)
        try:
            await self.download_file(remote_path, tmp_path)
            size = os.path.getsize(tmp_path)
            if max_bytes is not None and size > max_bytes:
                raise ValueError(f"文件过大(超过{max_bytes} bytes)")
            import asyncio

            content = await asyncio.to_thread(Path(tmp_path).read_bytes)
            filename = posixpath.basename(remote_path.replace("\\", "/")) or "file"
            return content, filename
        finally:
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    async def write_bytes(self, remote_path: str, content: bytes) -> None:
        """将二进制数据直接写入环境指定路径（自动创建父目录）。

        默认回退到 ``upload_file`` 临时文件中转，具体后端应覆写实现内存直写。

        Args:
            remote_path: 环境内目标文件路径。
            content: 要写入的二进制内容。
        """
        self.touch()
        fd, tmp_path = tempfile.mkstemp(prefix="atri_upload_")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(content)
            await self.upload_file(tmp_path, remote_path)
        finally:
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    async def mkdir(self, *dirs: str) -> None:
        """确保环境内一个或多个目录存在（递归创建）。

        Args:
            *dirs: 要创建的环境内目录路径序列。
        """
        self.touch()
        valid = [d for d in dirs if d]
        if not valid:
            return
        import shlex

        quoted = " ".join(shlex.quote(d) for d in valid)
        await self.run_command(f"mkdir -p {quoted}", timeout=10)

    async def rmtree(self, dir_path: str) -> None:
        """递归删除环境内指定目录（不存在时静默忽略）。

        Args:
            dir_path: 要删除的环境内目录路径。
        """
        self.touch()
        if not dir_path:
            return
        import shlex

        await self.run_command(f"rm -rf {shlex.quote(dir_path)}", timeout=10)

    async def sync_tar_archive(
        self,
        archive_bytes: bytes,
        dest_dir: str,
        *,
        gzipped: bool = False,
    ) -> None:
        """将内存 Tar（或 ``.tar.gz``）归档流批量解压到环境内指定目录。

        默认实现基于标准原语 ``mkdir`` + ``write_bytes`` + ``exec_command("tar -xf ...")``，
        适用于 E2B 及任意远程 POSIX 沙盒后端；``DockerSandbox`` 覆写为 ``put_archive`` 直传。

        Args:
            archive_bytes: Tar 或 Gzip Tar 字节流。
            dest_dir: 环境内解压目标目录路径。
            gzipped: 传入字节流是否为 ``.tar.gz`` 压缩格式。

        Raises:
            RuntimeError: 解压命令退出码非 0 时抛出。
        """
        self.touch()
        if not archive_bytes:
            return
        import shlex

        norm_dest = dest_dir.replace("\\", "/").rstrip("/") or self.work_dir
        await self.mkdir(norm_dest)
        ext = "tar.gz" if gzipped else "tar"
        tmp_archive = f"{norm_dest}/._atri_sync_{uuid.uuid4().hex[:8]}.{ext}"
        tar_flags = "-xzf" if gzipped else "-xf"
        try:
            await self.write_bytes(tmp_archive, archive_bytes)
            res = await self.exec_command(
                f"tar {tar_flags} {shlex.quote(tmp_archive)} -C {shlex.quote(norm_dest)}",
                cwd=norm_dest,
                timeout=60,
            )
            if res.exit_code != 0:
                raise RuntimeError(
                    f"沙盒解压归档到 {norm_dest} 失败(exit={res.exit_code}): {res.stderr or res.text}"
                )
        finally:
            try:
                await self.exec_command(f"rm -f {shlex.quote(tmp_archive)}", timeout=10)
            except Exception:
                pass

    async def collect_directory_files(
        self,
        dir_path: str,
        ignored_names: set[str],
        max_file_size: int,
        max_total_size: int,
    ) -> tuple[list[GeneratedFile], str]:
        """收集环境内运行目录下新产生的文件（供 ``run_python_code`` 等自动回传产物）。

        Args:
            dir_path: 待扫描的环境内目录路径。
            ignored_names: 需排除的文件名集合（例如源码脚本与输入附件自身）。
            max_file_size: 单个文件允许收集的最大字节数。
            max_total_size: 全部文件合计允许收集的最大字节数。

        Returns:
            ``(GeneratedFile 列表, 告警信息字符串)`` 二元组。
        """
        return [], ""

    async def __aenter__(self):
        await self.start()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.stop()

    def panel_capabilities(self) -> dict:
        """声明本后端支持的 Web 管理面板能力开关。

        Returns:
            包含 ``start_stop``、``terminal``、``metrics`` 布尔标记的字典。
        """
        return {"start_stop": True, "terminal": False, "metrics": False}

    async def panel_status(self) -> dict:
        """汇总供 Web 管理面板展示的运行状态快照。

        Returns:
            包含 ``env_id``、``backend``、``display``、``running``、``rows`` 的状态字典。
        """
        return {
            "env_id": self.env_id,
            "backend": self.backend,
            "display": self.backend_display,
            "running": self.is_running,
            "rows": [],
        }

    async def panel_exec_stream(
        self,
        command: str,
        send: Callable[[str], Awaitable[None]],
        cwd: str | None = None,
    ):
        """在 Web 面板交互终端中流式执行命令并追踪工作目录（需 ``capabilities.terminal == True``）。

        Args:
            command: 终端输入的命令字符串。
            send: 向前端 WebSocket 推送增量文本的异步回调。
            cwd: 当前终端会话所在目录。

        Returns:
            适配面板协议的 ``PanelHandleAdapter`` 实例。
        """
        self.touch()
        from atribot.LLMchat.sandbox.command_handle import PanelHandleAdapter

        handle = await self.start_command_stream(
            command,
            workdir=cwd,
            on_output=send,
            track_cwd=True,
            timeout=600,
        )
        return PanelHandleAdapter(handle)

    def panel_terminal_info(self) -> dict:
        """返回 Web 面板沙盒终端连接时的初始握手元信息。

        Returns:
            包含用户、主机名、初始目录、路径分隔符等展示字段的字典。
        """
        return {
            "env_id": self.env_id,
            "cwd": self.work_dir,
            "home": "/",
            "user": "?",
            "host": f"{self.backend}:{self.env_id}",
            "isWindows": False,
            "platform": self.backend,
            "sep": "/",
        }


# 向下兼容旧类名导入
SandBoxBase = ExecutionEnvironment