import asyncio
import base64
import os
import uuid
from typing import Optional

from atribot.LLMchat.sandbox.command_handle import OutputCallback, emit_output
from atribot.LLMchat.sandbox.sandbox_base import ExecutionResult, GeneratedFile, SandBoxBase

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
        self._sessions: dict[str, dict] = {}  # session_name -> {process, buffer}
        # 云端实例的文件系统根目录，供工具层拼接会话工作区路径
        self.work_dir: str = str(self.config.get("work_dir") or "/home/user")

    def panel_capabilities(self) -> dict:
        """E2B 云端后端不支持 Docker 风格的资源指标与本地终端"""
        return {"start_stop": True, "terminal": False, "metrics": False}

    async def start(self):
        """启动 E2B 沙盒实例"""
        if not self._sandbox:
            self._sandbox = await AsyncSandbox.create(
                api_key=self._api_key,
                template=self._template
            )
        self.is_running = True

    async def stop(self):
        """关闭沙盒连接，并清理所有活跃会话"""
        for name in list(self._sessions.keys()):
            await self.session_kill(name)
        if self._sandbox:
            await self._sandbox.close()
            self._sandbox = None
        self.is_running = False

    async def restart(self):
        """重启沙盒 (E2B 通常是销毁后重建)"""
        await self.stop()
        await self.start()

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
        """在终端执行 Shell 命令"""
        if not self._sandbox:
            await self.start()

        try:
            # E2B commands.run 返回 stdout, stderr, exit_code
            cmd_result = await self._sandbox.commands.run(command, timeout=timeout)
            
            return ExecutionResult(
                stdout=cmd_result.stdout,
                stderr=cmd_result.stderr,
                exit_code=cmd_result.exit_code,
                text=f"{cmd_result.stdout}\n{cmd_result.stderr}"
            )
        except Exception as e:
            return ExecutionResult(
                stdout="",
                stderr=str(e),
                exit_code=1,
                text=str(e)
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
        if not self._sandbox:
            await self.start()
            
        return await self._sandbox.files.exists(remote_path)

    async def session_start(self, session_name: str, command: str, timeout: int = 10) -> ExecutionResult:
        """新建一个后台进程会话并在其中运行命令。

        E2B 不含 tmux，通过 commands.run(background=True) + 回调缓冲输出来模拟会话。
        若同名会话已存在则先销毁。

        Args:
            session_name: 会话名称，后续 send/read/kill 通过此名称引用。
            command: 要在会话中运行的命令（如 'python3'、'bash' 等）。
            timeout: 等待会话启动的秒数，默认 10。

        Returns:
            ExecutionResult(text 为启动后的初始屏幕内容）
        """
        if not self._sandbox:
            await self.start()

        await self.session_kill(session_name)

        buffer: list[str] = []

        def on_stdout(output) -> None:
            buffer.append(output.line)

        def on_stderr(output) -> None:
            buffer.append(output.line)

        try:
            process = await self._sandbox.commands.run(
                command,
                background=True,
                on_stdout=on_stdout,
                on_stderr=on_stderr,
            )
        except Exception as e:
            return ExecutionResult(stdout="", stderr=str(e), exit_code=1, text=str(e))

        self._sessions[session_name] = {"process": process, "buffer": buffer}
        await asyncio.sleep(1.0)

        text = "\n".join(buffer)
        return ExecutionResult(stdout=text, stderr="", exit_code=0, text=text)

    async def session_send(self, session_name: str, input_text: str, wait: float = 0.5) -> ExecutionResult:
        """向会话进程发送一行输入（自动追加换行），并返回发送后的输出缓冲。

        Args:
            session_name: 目标会话名称。
            input_text: 要发送的文本。
            wait: 发送后等待程序响应的秒数，默认 0.5。

        Returns:
            ExecutionResult(text 为缓冲中的全部输出）
        """
        if session_name not in self._sessions:
            msg = f"Session '{session_name}' not found"
            return ExecutionResult(stdout="", stderr=msg, exit_code=1, text=msg)

        session = self._sessions[session_name]
        try:
            await session["process"].send_stdin(f"{input_text}\n")
        except Exception as e:
            return ExecutionResult(stdout="", stderr=str(e), exit_code=1, text=str(e))

        await asyncio.sleep(wait)
        return await self.session_read(session_name)

    async def session_read(self, session_name: str) -> ExecutionResult:
        """返回会话进程当前的全部输出缓冲内容。

        Args:
            session_name: 目标会话名称。

        Returns:
            ExecutionResult(text 为当前缓冲文本）
        """
        if session_name not in self._sessions:
            msg = f"Session '{session_name}' not found"
            return ExecutionResult(stdout="", stderr=msg, exit_code=1, text=msg)

        text = "\n".join(self._sessions[session_name]["buffer"])
        return ExecutionResult(stdout=text, stderr="", exit_code=0, text=text)

    async def session_kill(self, session_name: str) -> ExecutionResult:
        """终止并删除一个会话进程。

        Args:
            session_name: 要终止的会话名称。

        Returns:
            ExecutionResult
        """
        if session_name not in self._sessions:
            return ExecutionResult(stdout="", stderr="", exit_code=0, text="")

        session = self._sessions.pop(session_name)
        try:
            await session["process"].kill()
        except Exception:
            pass

        return ExecutionResult(stdout="", stderr="", exit_code=0, text="")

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