import asyncio
import base64
import os
import posixpath
import shlex
import uuid
from typing import Optional

from atribot.LLMchat.sandbox.command_handle import OutputCallback, emit_output
from atribot.LLMchat.sandbox.sandbox_base import (
    ExecutionResult,
    GeneratedFile,
    SandBoxBase,
    pack_collected_files,
)

try:
    from e2b_code_interpreter import AsyncSandbox
except ImportError as _e2b_import_error:  # pragma: no cover - 取决于可选依赖
    # 注意:这里不能用 sys.exit(),否则 sand_box.type == "e2b" 且缺少依赖时会直接杀掉整个 Bot 进程
    # (SystemExit 不被 sandbox/factory.py 与 bot_framework 的 except Exception 捕获)。
    # 改为抛 ImportError,由上层捕获后降级为"沙盒不可用",不阻断启动。
    raise ImportError(
        "e2b_code_interpreter 模块未安装，无法使用 E2B 云端沙盒。"
        "请执行 `pip install e2b-code-interpreter`，或把 assets/config.json 的 "
        "sand_box.type 改为 docker / none。"
    ) from _e2b_import_error


class E2BSandbox(SandBoxBase):
    """
    基于 E2B (e2b_code_interpreter) 的沙盒实现。
    """

    backend = "e2b"
    backend_display = "E2B 云端沙盒"
    shell_kind = "sh"

    def __init__(self, config: dict = None):
        super().__init__(config)
        self._sandbox: Optional[AsyncSandbox] = None
        self._api_key = self.config.get("api_key", os.environ.get("E2B_API_KEY"))
        self._template = self.config.get("template", "code-interpreter-v1")
        # 云端实例的文件系统根目录，供工具层拼接会话工作区路径
        self.work_dir: str = str(self.config.get("work_dir") or "/home/user")

    def panel_capabilities(self) -> dict:
        """E2B 云端后端不支持 Docker 风格的资源指标与本地终端"""
        return {"start_stop": True, "terminal": False, "metrics": False}

    async def panel_status(self) -> dict:
        return {
            "env_id": self.env_id,
            "backend": self.backend,
            "display": self.backend_display,
            "running": self.is_running,
            "rows": [
                ("模板", self._template),
                ("工作目录", self.work_dir),
            ],
        }

    async def start(self):
        """启动 E2B 沙盒实例"""
        if not self._sandbox:
            self._sandbox = await AsyncSandbox.create(
                api_key=self._api_key,
                template=self._template
            )
        self.is_running = True
        self.touch()

    async def stop(self):
        """关闭沙盒连接"""
        if self._sandbox:
            await self._sandbox.close()
            self._sandbox = None
        self.is_running = False

    async def run_code(self, code: str, language: str = 'python', timeout: int = 30) -> ExecutionResult:
        """
        执行代码。
        注意：E2B 主要针对 Python 进行了富媒体优化 (run_code)。
        如果是 Bash，底层会转发给 run_command。
        """
        if not self._sandbox:
            await self.start()

        # 1. 处理 Bash
        if language.lower() in ['bash', 'sh', 'shell']:
            return await self.run_command(code, timeout=timeout)

        # 2. 处理 Python (使用 Code Interpreter 特性)
        if language.lower() == 'python':
            try:
                # E2B 的 run_code 类似于 Jupyter cell 执行
                execution = await self._sandbox.run_code(code, timeout=timeout)
            except Exception as e:
                # 处理超时或其他系统级错误
                return ExecutionResult(
                    stdout="",
                    stderr=str(e),
                    exit_code=1,
                    text=str(e)
                )

            # 提取标准输出和错误
            stdout_str = "\n".join(execution.logs.stdout)
            stderr_str = "\n".join(execution.logs.stderr)
            
            # 处理运行时错误 (Python Exception)
            exit_code = 0
            if execution.error:
                exit_code = 1
                # 将 Python 异常堆栈追加到 stderr
                tb = execution.error.traceback
                stderr_str += f"\n{execution.error.name}: {execution.error.value}\n{tb}"

            # 处理生成的文件 (主要是图表/图像)
            generated_files = []
            
            # E2B 将 plt.show() 等结果放在 execution.results 中
            for idx, result in enumerate(execution.results):
                # 检查常见的图像格式
                formats = [
                    ('png', 'image/png'),
                    ('jpeg', 'image/jpeg'),
                    ('svg', 'image/svg+xml'),
                    ('pdf', 'application/pdf')
                ]
                
                for attr, mime_type in formats:
                    if hasattr(result, attr) and getattr(result, attr):
                        data_b64 = getattr(result, attr)
                        # E2B 返回的是 base64 字符串，需要解码为 bytes
                        file_content = base64.b64decode(data_b64)
                        
                        # 生成一个文件名 (因为 plt.show() 没有文件名)
                        filename = f"chart_{uuid.uuid4().hex[:8]}_{idx}.{attr}"
                        
                        generated_files.append(GeneratedFile(
                            path=filename,
                            content=file_content,
                            type=mime_type
                        ))
                        break # 一个 result 通常只是一种格式

            return ExecutionResult(
                stdout=stdout_str,
                stderr=stderr_str,
                exit_code=exit_code,
                text=f"{stdout_str}\n{stderr_str}",
                files=generated_files
            )

        else:
            return ExecutionResult(
                stdout="",
                stderr=f"Language {language} not supported in run_code mode.",
                exit_code=1,
                text="Unsupported language"
            )

    async def run_command(self, command: str, timeout: int = 30) -> ExecutionResult:
        """在终端默认工作目录执行 Shell 命令"""
        return await self.exec_command(command, cwd=self.work_dir, timeout=timeout)

    async def exec_command(
        self,
        command: str,
        *,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout: int = 30,
    ) -> ExecutionResult:
        """在 E2B 云端沙盒指定目录与环境变量下执行 Shell 命令。

        Args:
            command: 要执行的 Shell 命令字符串。
            cwd: 云端实例工作目录。
            env: 注入命令上下文的环境变量映射。
            timeout: 超时时间（秒）。

        Returns:
            命令执行结果 ``ExecutionResult``。
        """
        self.touch()
        if not self._sandbox:
            await self.start()

        try:
            kwargs: dict = {"timeout": timeout}
            if cwd:
                kwargs["cwd"] = cwd
            if env:
                kwargs["envs"] = {str(k): str(v) for k, v in env.items()}
            cmd_result = await self._sandbox.commands.run(command, **kwargs)
            return ExecutionResult(
                stdout=cmd_result.stdout,
                stderr=cmd_result.stderr,
                exit_code=cmd_result.exit_code,
                text=f"{cmd_result.stdout}\n{cmd_result.stderr}".strip(),
            )
        except Exception as e:
            return ExecutionResult(
                stdout="",
                stderr=str(e),
                exit_code=1,
                text=str(e),
            )

    async def upload_file(self, local_path: str, remote_path: str):
        """上传文件"""
        if not self._sandbox:
            await self.start()
            
        if not os.path.exists(local_path):
            raise FileNotFoundError(f"Local file not found: {local_path}")

        with open(local_path, 'rb') as f:
            data = f.read()
        
        await self._sandbox.files.write(remote_path, data)

    async def download_file(self, remote_path: str, local_path: str):
        """下载文件"""
        if not self._sandbox:
            await self.start()

        try:
            # 读取沙盒文件 (指定 format='bytes' 以获取二进制数据)
            # 注意：E2B SDK 的 read 方法根据版本可能行为略有不同，
            # 但通常支持读取为 bytes 或 str。这里假设 read 返回 bytes 或有 format 参数
            # 在最新版中，通常直接 read() 返回 str，read_bytes() 或类似机制存在
            # 这里的实现基于通用逻辑，具体视 SDK 版本微调
            content = await self._sandbox.files.read(remote_path, format='bytes')
            
            # 确保目录存在
            os.makedirs(os.path.dirname(os.path.abspath(local_path)), exist_ok=True)
            
            with open(local_path, 'wb') as f:
                f.write(content)
        except Exception as e:
            raise IOError(f"Failed to download file {remote_path}: {str(e)}")

    async def read_file(self, remote_path: str) -> str:
        """读取文本文件内容"""
        if not self._sandbox:
            await self.start()
        
        # 默认 format='text' (utf-8)
        content = await self._sandbox.files.read(remote_path, format='text')
        return content

    async def file_exists(self, remote_path: str) -> bool:
        """检查文件是否存在"""
        self.touch()
        if not self._sandbox:
            await self.start()
        return await self._sandbox.files.exists(remote_path)

    async def write_bytes(self, remote_path: str, content: bytes) -> None:
        """向 E2B 云端实例指定路径写入二进制内容（自动确保父目录存在）。

        Args:
            remote_path: 云端实例目标路径。
            content: 要写入的二进制内容。
        """
        self.touch()
        if not self._sandbox:
            await self.start()
        parent = posixpath.dirname(remote_path.replace("\\", "/"))
        if parent:
            await self.mkdir(parent)
        await self._sandbox.files.write(remote_path, content)

    async def read_bytes(
        self,
        remote_path: str,
        max_bytes: int | None = None,
    ) -> tuple[bytes, str] | None:
        """从 E2B 云端实例读取二进制文件。

        Args:
            remote_path: 云端实例文件路径。
            max_bytes: 允许读取的最大字节数，``None`` 表示不限制。

        Returns:
            ``(二进制内容, 文件名)`` 二元组；文件不存在时返回 ``None``。

        Raises:
            ValueError: 文件大小超过 ``max_bytes`` 限制时抛出。
        """
        self.touch()
        if not self._sandbox:
            await self.start()
        if not await self._sandbox.files.exists(remote_path):
            return None
        raw = await self._sandbox.files.read(remote_path, format="bytes")
        content = bytes(raw) if not isinstance(raw, bytes) else raw
        if max_bytes is not None and len(content) > max_bytes:
            raise ValueError(f"文件过大(超过{max_bytes} bytes)")
        filename = posixpath.basename(remote_path.replace("\\", "/")) or "file"
        return content, filename

    async def mkdir(self, *dirs: str) -> None:
        """在 E2B 云端实例内递归创建目录。

        Args:
            *dirs: 要创建的云端目录路径。
        """
        self.touch()
        valid = [d for d in dirs if d]
        if not valid:
            return
        if not self._sandbox:
            await self.start()
        quoted = " ".join(shlex.quote(d) for d in valid)
        await self._sandbox.commands.run(f"mkdir -p {quoted}", timeout=10)

    async def rmtree(self, dir_path: str) -> None:
        """递归删除 E2B 云端实例内指定目录。

        Args:
            dir_path: 云端目录路径。
        """
        self.touch()
        if not dir_path:
            return
        if not self._sandbox:
            await self.start()
        await self._sandbox.commands.run(f"rm -rf {shlex.quote(dir_path)}", timeout=10)

    async def collect_directory_files(
        self,
        dir_path: str,
        ignored_names: set[str],
        max_file_size: int,
        max_total_size: int,
    ) -> tuple[list[GeneratedFile], str]:
        """收集 E2B 云端实例运行目录下新生成的文件并打包。

        Args:
            dir_path: 云端待扫描目录路径。
            ignored_names: 需排除的文件名集合。
            max_file_size: 单文件最大允许字节数。
            max_total_size: 全部文件合计最大允许字节数。

        Returns:
            ``(GeneratedFile 列表, 告警文本)`` 二元组。
        """
        self.touch()
        if not self._sandbox:
            return [], ""
        res = await self.exec_command(
            f"find {shlex.quote(dir_path)} -type f",
            timeout=10,
        )
        if res.exit_code != 0 or not res.stdout.strip():
            return [], ""

        warnings: list[str] = []
        candidates: list[tuple[str, bytes]] = []
        running_total = 0
        for line in res.stdout.splitlines():
            fpath = line.strip()
            if not fpath:
                continue
            fname = posixpath.basename(fpath)
            if fname in ignored_names:
                continue
            try:
                read_res = await self.read_bytes(fpath, max_bytes=max_file_size)
            except ValueError:
                warnings.append(
                    f"\n[System Warning] File '{fname}' ignored. Exceeds limit ({max_file_size} bytes)."
                )
                continue
            if read_res is None:
                continue
            content, _ = read_res
            running_total += len(content)
            if running_total > max_total_size:
                return [], (
                    f"\n[System Warning] Generated files ignored. Total size ({running_total} bytes) "
                    f"exceeds limit ({max_total_size} bytes)."
                )
            candidates.append((fname, content))
        return pack_collected_files(candidates, warnings, max_total_size)

    async def start_command_stream(
        self,
        command: str,
        *,
        workdir: str | None = None,
        env: dict[str, str] | None = None,
        on_output: OutputCallback | None = None,
        track_cwd: bool = False,
        timeout: int | None = None,
    ):
        """流式启动 E2B 云端命令并返回统一 CommandHandle。"""
        if not self._sandbox:
            await self.start()

        effective_cwd = workdir or self.work_dir
        try:
            dirs = [effective_cwd]
            if env and env.get("SHARED_DIR"):
                dirs.append(str(env["SHARED_DIR"]))
            mkdir_cmd = "mkdir -p " + " ".join(repr(d) for d in dirs)
            await self._sandbox.commands.run(mkdir_cmd, timeout=10)
        except Exception:
            pass

        return _E2BCommandHandle(
            sandbox=self._sandbox,
            command=command,
            cwd=effective_cwd,
            env={k: str(v) for k, v in env.items()} if env else None,
            on_output=on_output,
            timeout=timeout,
        )


class _E2BCommandHandle:
    """E2B 云端沙盒的流式命令句柄。"""

    def __init__(
        self,
        *,
        sandbox,
        command: str,
        cwd: str,
        env: dict[str, str] | None = None,
        on_output: OutputCallback | None = None,
        timeout: int | None = None,
    ) -> None:
        self.shell_id: str = f"sh_{uuid.uuid4().hex[:8]}"
        self.pid: int | None = None
        self.new_cwd: str | None = None
        self._sandbox = sandbox
        self._command = command
        self._cwd = cwd
        self._env = env
        self._on_output = on_output
        self._timeout = timeout
        self._process = None
        self._killed = False
        self._returncode: int | None = None
        self._stdout_chunks: list[str] = []
        self._stderr_chunks: list[str] = []
        self._combined_chunks: list[str] = []
        self._result: ExecutionResult | None = None
        self._task: asyncio.Task = asyncio.create_task(self._run())

    @property
    def returncode(self) -> int | None:
        return self._returncode

    async def wait(self) -> ExecutionResult:
        await self._task
        if self._result is None:
            return ExecutionResult(
                stdout="".join(self._stdout_chunks),
                stderr="".join(self._stderr_chunks),
                exit_code=self._returncode if self._returncode is not None else -1,
                text="".join(self._combined_chunks),
            )
        return self._result

    def kill(self) -> None:
        self._killed = True
        proc = self._process
        if proc is None:
            return
        try:
            asyncio.get_running_loop().create_task(proc.kill())
        except Exception:
            pass

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()

        def _on_stdout(data: str) -> None:
            text = str(data)
            self._stdout_chunks.append(text)
            self._combined_chunks.append(text)
            if self._on_output is not None:
                loop.create_task(emit_output(self._on_output, text))

        def _on_stderr(data: str) -> None:
            text = str(data)
            self._stderr_chunks.append(text)
            self._combined_chunks.append(text)
            if self._on_output is not None:
                loop.create_task(emit_output(self._on_output, text))

        try:
            kwargs: dict = {
                "background": True,
                "cwd": self._cwd,
                "on_stdout": _on_stdout,
                "on_stderr": _on_stderr,
            }
            if self._env:
                kwargs["envs"] = self._env
            if self._timeout is not None:
                kwargs["timeout"] = self._timeout

            self._process = await self._sandbox.commands.run(self._command, **kwargs)
            self.pid = getattr(self._process, "pid", None)
            if self._killed:
                await self._process.kill()
            res = await self._process.wait()
            code = getattr(res, "exit_code", 0)
            if self._killed and code == 0:
                code = -9
            self._returncode = code
            self._result = ExecutionResult(
                stdout="".join(self._stdout_chunks) or getattr(res, "stdout", ""),
                stderr="".join(self._stderr_chunks) or getattr(res, "stderr", ""),
                exit_code=code,
                text="".join(self._combined_chunks)
                or f"{getattr(res, 'stdout', '')}{getattr(res, 'stderr', '')}",
            )
        except Exception as exc:
            self._returncode = -1
            err_text = f"{type(exc).__name__}: {exc}"
            self._stderr_chunks.append(err_text)
            self._combined_chunks.append(err_text)
            await emit_output(self._on_output, err_text)
            self._result = ExecutionResult(
                stdout="".join(self._stdout_chunks),
                stderr="".join(self._stderr_chunks),
                exit_code=-1,
                text="".join(self._combined_chunks),
            )