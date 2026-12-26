import asyncio
import atexit
import base64
import gzip
import io
import os
import shlex
import sys
import tarfile
import threading
import time
import uuid
from logging import Logger
from typing import List

from docker.errors import DockerException, ImageNotFound, NotFound

import docker
from atribot.core.service_container import container
from atribot.LLMchat.sandbox.command_handle import OutputCallback, emit_output
from atribot.LLMchat.sandbox.sandbox_base import (
    ExecutionResult,
    GeneratedFile,
    SandBoxBase,
    pack_collected_files,
)
from atribot.LLMchat.sandbox.stream_exec import (
    MAX_STREAM_OUTPUT as MAX_PANEL_OUTPUT,
)
from atribot.LLMchat.sandbox.stream_exec import (
    MarkerStreamFilter,
    StreamDecoder,
    container_sentinel_line,
)


def _docker_connection_hint() -> str:
    """构造 Docker daemon 连接失败时的可操作提示

    Windows 原生部署最容易卡在这里：Docker Desktop 未运行、未开启
    "Expose daemon on tcp://localhost:2375",或者只装了 WSL 里的 docker 而
    宿主机进程连不上 named pipe原始报错只有一串 socket 信息,故补充提示

    Returns:
        str: 面向用户的错误信息
    """
    if sys.platform == "win32":
        return (
            "无法连接 Docker daemon,AI 沙盒不可用\n"
            "  1. 确认 Docker Desktop 已启动（托盘图标为运行中）；\n"
            "  2. 确认 Docker Desktop 的 named pipe 可用"
            "（默认 npipe:////./pipe/docker_engine,无需额外配置）；\n"
            "  3. 若 Docker 只装在 WSL 发行版内,请改把 Bot 也放进 WSL 运行,"
            "或设置环境变量 DOCKER_HOST 指向可达的 daemon;\n"
            "  4. 不想用 Docker 时可把 assets/config.json 的 "
            "sand_box.type 改为 \"none\"（本机直执行,无隔离）"
        )
    return (
        "无法连接 Docker daemon,AI 沙盒不可用请确认 Docker 服务已启动、"
        "当前用户有权限访问 /var/run/docker.sock,或设置 DOCKER_HOST 环境变量；"
        "也可把 assets/config.json 的 sand_box.type 改为 \"none\""
    )


class DockerSandbox(SandBoxBase):
    """基于 Docker 容器的沙盒实现"""

    backend = "docker"
    backend_display = "Docker 容器"
    def __init__(self, config: dict = None):
        """初始化 Docker 沙盒实例

        Args:
            config: 配置字典,包含以下可选键：
                - image: Docker 镜像名称,默认为 'python:3.12-slim'
                - container_name: 容器名称,默认为随机生成的名称
                - mem_limit: 内存限制,默认为 '1024m'
                - cpu_period: CPU 周期,默认为 100000
                - cpu_quota: CPU 配额,默认为 100000
                - pids_limit: 进程数限制,默认为 64
                - network_mode: 网络模式,默认为 'bridge'
        """
        super().__init__(config)
        try:
            self.log: Logger = container.get_by_type(Logger).getChild("SandBox")
        except Exception:  # 容器未初始化时（如单测直接构造）退回模块日志器
            import logging

            self.log = logging.getLogger("atri-bot.SandBox")
        try:
            self.client = docker.from_env()
        except DockerException as error:
            raise RuntimeError(_docker_connection_hint()) from error
        self.image = self.config.get('image', 'python:3.12-slim')
        safe_env = "".join(c if c.isalnum() or c in "-_" else "_" for c in self.env_id)
        self.container_name = self.config.get(
            'container_name',
            f"atri_sb_{safe_env}_{uuid.uuid4().hex[:6]}",
        )
        self.container = None
        self.work_dir = str(self.config.get('work_dir') or "/workspace")
        self.container_labels = {
            "atri.sandbox.managed": "true",
            "atri.sandbox.backend": "docker",
            "atri.sandbox.env_id": self.env_id,
            "atri.sandbox.image": self.image,
        }
        self.cleanup_stale_on_start = self.config.get('cleanup_stale_on_start', True)
        atexit.register(self._cleanup_container_sync)
        
        # 资源限制配置
        self.mem_limit = self.config.get('mem_limit', '1024m')
        self.cpu_period = self.config.get('cpu_period', 100000)
        self.cpu_quota = self.config.get('cpu_quota', 100000)
        self.pids_limit = self.config.get('pids_limit', 64)
        self.network_mode = self.config.get('network_mode', 'bridge') #网络

    async def start(self):
        """启动 Docker 容器

        如果容器不存在,会先拉取镜像再创建并启动容器

        Raises:
            RuntimeError: 容器启动失败时抛出
        """
        if self.is_running and self.container:
            return

        try:
            if self.cleanup_stale_on_start:
                await asyncio.to_thread(self._cleanup_stale_sandboxes_sync)

            # 检查镜像是否存在,不存在则拉取
            try:
                await asyncio.to_thread(self.client.images.get, self.image)
            except ImageNotFound:
                print(f"Pulling image {self.image}...")
                await asyncio.to_thread(self.client.images.pull, self.image)

            # 启动容器
            self.container = await asyncio.to_thread(
                self.client.containers.run,
                self.image,
                name=self.container_name,
                detach=True,
                tty=True,
                command="tail -f /dev/null",
                working_dir=self.work_dir,
                mem_limit=self.mem_limit,
                cpu_period=self.cpu_period,
                cpu_quota=self.cpu_quota,
                pids_limit=self.pids_limit,
                network_mode=self.network_mode,
                labels=self.container_labels,
                # cap_drop=['ALL'] # 丢弃所有 Linux 能力
            )

            self.is_running = True
            
        except Exception as e:
            self.is_running = False
            await self.stop()
            if isinstance(e, DockerException):
                raise RuntimeError(f"{_docker_connection_hint()}\n原始错误: {e}") from e
            raise RuntimeError(f"Failed to start Docker sandbox: {e}")

    async def stop(self):
        """停止并删除容器

        如果容器不存在或已经停止,会静默处理
        """
        await asyncio.to_thread(self._cleanup_container_sync)

    async def run_command(self, command: str, timeout: int = 30) -> ExecutionResult:
        """在容器默认工作目录执行 Shell 命令"""
        return await self.exec_command(command, cwd=self.work_dir, timeout=timeout)

    async def exec_command(
        self,
        command: str,
        *,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout: int = 30,
    ) -> ExecutionResult:
        """在容器指定目录与环境变量下执行 Shell 命令（使用 Linux ``timeout`` 强杀超时子进程）。

        Args:
            command: 要执行的 Shell 命令字符串。
            cwd: 容器内工作目录，为 ``None`` 时使用 ``self.work_dir``。
            env: 附加注入到容器进程中的环境变量映射。
            timeout: 超时时间（秒），超时退出码为 ``124``。

        Returns:
            包含标准输出、错误输出与退出码的 ``ExecutionResult``。

        Raises:
            RuntimeError: 容器尚未启动时抛出。
        """
        self.touch()
        if not self.is_running or not self.container:
            raise RuntimeError("Sandbox is not running")

        effective_cwd = cwd or self.work_dir
        safe_command = (
            f"timeout -k 5s {timeout}s /bin/sh -c {shlex.quote(command)}"
            if timeout
            else command
        )
        env_map = {str(k): str(v) for k, v in env.items()} if env else None

        try:
            exec_future = asyncio.to_thread(
                self.container.exec_run,
                cmd=["/bin/sh", "-c", safe_command],
                workdir=effective_cwd,
                environment=env_map,
                demux=True,
            )
            wait_limit = (timeout + 5) if timeout else None
            exit_code, output = await asyncio.wait_for(exec_future, timeout=wait_limit)
            stdout_bytes, stderr_bytes = output if output else (b"", b"")
            stdout = stdout_bytes.decode("utf-8", errors="replace") if stdout_bytes else ""
            stderr = stderr_bytes.decode("utf-8", errors="replace") if stderr_bytes else ""

            if exit_code == 124:
                return ExecutionResult(
                    stdout=stdout,
                    stderr=f"{stderr}\nExecution timed out (killed by sandbox)",
                    exit_code=124,
                    text="Execution timed out",
                )

            return ExecutionResult(
                stdout=stdout,
                stderr=stderr,
                exit_code=exit_code,
                text=f"{stdout}\n{stderr}".strip(),
            )
        except asyncio.TimeoutError:
            return ExecutionResult(
                stdout="",
                stderr="Docker API timed out",
                exit_code=124,
                text="Execution timed out",
            )
        except Exception as e:
            return ExecutionResult(
                stdout="",
                stderr=str(e),
                exit_code=-1,
                text=str(e),
            )

    async def mkdir(self, *dirs: str) -> None:
        """在容器内递归创建目录。

        Args:
            *dirs: 要创建的容器内目录路径。
        """
        self.touch()
        valid = [d for d in dirs if d]
        if not valid:
            return
        quoted = " ".join(shlex.quote(d) for d in valid)
        await self.exec_command(f"mkdir -p {quoted}", cwd="/", timeout=10)

    async def rmtree(self, dir_path: str) -> None:
        """递归删除容器内目录（不存在时静默忽略）。

        Args:
            dir_path: 容器内目录路径。
        """
        self.touch()
        if not dir_path:
            return
        await self.exec_command(f"rm -rf {shlex.quote(dir_path)}", cwd="/", timeout=10)

    async def write_bytes(self, remote_path: str, content: bytes) -> None:
        """使用内存 tar 归档流直写容器文件（无需宿主机临时文件或 base64 shell 拼接）。

        Args:
            remote_path: 容器内目标文件路径。
            content: 要写入的二进制内容。

        Raises:
            RuntimeError: 容器尚未启动时抛出。
            ValueError: 目标路径缺失文件名时抛出。
        """
        self.touch()
        if not self.is_running or not self.container:
            raise RuntimeError("Sandbox container is not initialized")

        import posixpath

        norm_path = remote_path.replace("\\", "/")
        remote_dir = posixpath.dirname(norm_path) or self.work_dir
        file_name = posixpath.basename(norm_path)
        if not file_name:
            raise ValueError(f"无效的目标文件路径: {remote_path}")

        tar_stream = io.BytesIO()
        with tarfile.open(fileobj=tar_stream, mode="w") as tar:
            info = tarfile.TarInfo(name=file_name)
            info.size = len(content)
            info.mtime = int(time.time())
            tar.addfile(info, io.BytesIO(content))
        tar_stream.seek(0)

        await self.mkdir(remote_dir)
        await asyncio.to_thread(
            self.container.put_archive,
            path=remote_dir,
            data=tar_stream,
        )

    async def sync_tar_archive(
        self,
        archive_bytes: bytes,
        dest_dir: str,
        *,
        gzipped: bool = False,
    ) -> None:
        """通过 Docker Engine ``put_archive`` 直接将内存 Tar 流解包进容器目录（兼容 DooD）。"""
        self.touch()
        if not archive_bytes:
            return
        if not self.is_running or not self.container:
            raise RuntimeError("Sandbox container is not initialized")

        payload = gzip.decompress(archive_bytes) if gzipped else archive_bytes
        norm_dest = dest_dir.replace("\\", "/").rstrip("/") or self.work_dir
        await self.mkdir(norm_dest)
        await asyncio.to_thread(
            self.container.put_archive,
            path=norm_dest,
            data=payload,
        )

    async def read_bytes(
        self,
        remote_path: str,
        max_bytes: int | None = None,
    ) -> tuple[bytes, str] | None:
        """从容器 tar 归档流直接读取二进制文件，实施严格内存上限保护。

        Args:
            remote_path: 容器内文件路径。
            max_bytes: 允许读取的最大字节数，``None`` 表示不限制。

        Returns:
            ``(二进制内容, 文件名)`` 二元组；文件或路径不存在时返回 ``None``。

        Raises:
            RuntimeError: 容器未初始化或无法提取文件内容时抛出。
            ValueError: 文件大小超过 ``max_bytes`` 限制时抛出。
        """
        self.touch()
        if not self.is_running or not self.container:
            raise RuntimeError("Sandbox container is not initialized")

        try:
            bits, stat = await asyncio.to_thread(self.container.get_archive, remote_path)
        except NotFound:
            return None

        if max_bytes is not None and isinstance(stat, dict):
            stat_size = int(stat.get("size") or 0)
            if stat_size > max_bytes:
                raise ValueError(f"文件过大(超过{max_bytes} bytes)")

        file_obj = io.BytesIO()
        hard_cap = (max_bytes + 2 * 1024 * 1024) if max_bytes is not None else None
        downloaded = 0
        for chunk in bits:
            file_obj.write(chunk)
            downloaded += len(chunk)
            if hard_cap is not None and downloaded > hard_cap:
                raise ValueError(f"文件过大(超过{max_bytes} bytes)")
        file_obj.seek(0)

        with tarfile.open(fileobj=file_obj, mode="r") as tar:
            members = [m for m in tar.getmembers() if m.isfile()]
            if not members:
                return None
            member = members[0]
            if max_bytes is not None and member.size > max_bytes:
                raise ValueError(f"文件过大(超过{max_bytes} bytes)")
            extracted = tar.extractfile(member)
            if not extracted:
                raise RuntimeError("无法提取容器内文件内容")
            content = extracted.read((max_bytes + 1) if max_bytes is not None else -1)
            if max_bytes is not None and len(content) > max_bytes:
                raise ValueError(f"文件过大(超过{max_bytes} bytes)")
            filename = member.name.split("/")[-1] or os.path.basename(remote_path) or "file"
            return content, filename

    async def collect_directory_files(
        self,
        dir_path: str,
        ignored_names: set[str],
        max_file_size: int,
        max_total_size: int,
    ) -> tuple[list[GeneratedFile], str]:
        """从容器内指定目录流式提取并打包新生成的文件（带内存下载安全上限）。

        Args:
            dir_path: 容器内待收集目录路径。
            ignored_names: 需要忽略的文件名集合。
            max_file_size: 单文件最大允许字节数。
            max_total_size: 全部文件合计最大允许字节数。

        Returns:
            ``(GeneratedFile 列表, 告警文本)`` 二元组。
        """
        self.touch()
        if not self.is_running or not self.container:
            return [], ""

        try:
            bits, _ = await asyncio.to_thread(self.container.get_archive, dir_path)
        except NotFound:
            return [], ""

        file_obj = io.BytesIO()
        downloaded_size = 0
        safe_download_limit = max_total_size + 2 * 1024 * 1024
        for chunk in bits:
            file_obj.write(chunk)
            downloaded_size += len(chunk)
            if downloaded_size > safe_download_limit:
                return [], "\n[System Warning] Archive download aborted. Size exceeds memory safety limit."

        file_obj.seek(0)
        warnings: list[str] = []
        candidates: list[tuple[str, bytes]] = []
        running_total = 0

        with tarfile.open(fileobj=file_obj, mode="r") as tar:
            for member in tar.getmembers():
                if not member.isfile():
                    continue
                filename = os.path.basename(member.name)
                if filename in ignored_names:
                    continue
                if member.size > max_file_size:
                    warnings.append(
                        f"\n[System Warning] File '{filename}' ignored. "
                        f"Size ({member.size} bytes) exceeds limit ({max_file_size} bytes)."
                    )
                    continue
                running_total += member.size
                if running_total > max_total_size:
                    return [], (
                        f"\n[System Warning] Generated files ignored. Total size ({running_total} bytes) "
                        f"exceeds limit ({max_total_size} bytes)."
                    )
                extracted = tar.extractfile(member)
                if extracted is not None:
                    candidates.append((filename, extracted.read()))

        return pack_collected_files(candidates, warnings, max_total_size)

    async def run_code(self, code: str, language: str = 'python', timeout: int = 30) -> ExecutionResult:
        """在沙盒中执行一次性代码,会执行清理

        根据语言类型生成对应的文件并执行,但是目前环境应该只有py

        Args:
            code: 要执行的代码字符串
            language: 编程语言,支持 'python', 'nodejs'/'javascript', 'bash',默认为 'python'
            timeout: 执行超时时间（秒）,默认 30 秒

        Returns:
            ExecutionResult: 包含执行结果的对象
        """
        run_id = uuid.uuid4().hex[:8]
        temp_dir = f"/tmp/code_{run_id}"
        
        filename = f"script_{run_id}"
        interpreter = ""
        
        if language == 'python':
            filename += ".py"
            interpreter = "python3 -u"
        elif language in ['nodejs', 'javascript']:
            filename += ".js"
            interpreter = "node"
        elif language == 'bash':
            filename += ".sh"
            interpreter = "bash"
        else:

            raise ValueError(f"不支持的编程语言类型: {language}")

        file_path = f"{temp_dir}/{filename}"

        try:
            await self.run_command(f"mkdir -p {temp_dir}")
            
            await self.run_command(f"echo {base64.b64encode(code.encode('utf-8')).decode('utf-8')} | base64 -d > {file_path}")

            run_cmd = f"cd {temp_dir} && {interpreter} ./{filename}"
            
            return await self.run_command(run_cmd, timeout=timeout)

        finally:
            if temp_dir and temp_dir.startswith("/tmp/code_"):
                await self.run_command(f"rm -rf {temp_dir}", timeout=5)

    async def upload_file(self, local_path: str, remote_path: str):
        """上传本地文件到容器

        Args:
            local_path: 本地文件路径
            remote_path: 容器内目标路径

        Raises:
            FileNotFoundError: 本地文件不存在时抛出
            RuntimeError: 沙盒未运行或上传失败时抛出
        """
        if not os.path.exists(local_path):
            raise FileNotFoundError(f"Local file {local_path} not found")

        tar_stream = io.BytesIO()
        with tarfile.open(fileobj=tar_stream, mode='w') as tar:
            tar.add(local_path, arcname=os.path.basename(remote_path))
        tar_stream.seek(0)

        remote_dir = os.path.dirname(remote_path)
        if not remote_dir:
            remote_dir = self.work_dir
            
        await self.run_command(f"mkdir -p {remote_dir}")

        await asyncio.to_thread(
            self.container.put_archive,
            path=remote_dir,
            data=tar_stream
        )

    async def download_file(self, remote_path: str, local_path: str):
        """从容器下载文件到本地（流式处理）

        使用临时 tar 文件进行流式处理,避免全部加载到内存

        Args:
            remote_path: 容器内文件路径
            local_path: 本地保存路径

        Raises:
            RuntimeError: 沙盒未运行或下载失败时抛出
            FileNotFoundError: 容器内文件不存在时抛出
        """
        if not self.is_running:
            raise RuntimeError("Sandbox is not running")

        try:
            # 获取数据流
            bits, stat = await asyncio.to_thread(self.container.get_archive, remote_path)
            
            os.makedirs(os.path.dirname(local_path), exist_ok=True)
            
            # 使用临时文件流式解压是比较复杂的,因为 get_archive 返回的是 tar 流
            # 简单优化：先写入临时 tar 文件,再解压,避免全部加载到 RAM
            temp_tar = local_path + ".tar.tmp"
            with open(temp_tar, 'wb') as f:
                for chunk in bits:
                    f.write(chunk)
            
            try:
                with tarfile.open(temp_tar, 'r') as tar:
                    # 更加安全的解压方式
                    member = tar.next() # 获取第一个文件
                    if member.isfile():
                        f_src = tar.extractfile(member)
                        with open(local_path, 'wb') as f_dst:
                            while True:
                                chunk = f_src.read(8192) # 分块读取
                                if not chunk: 
                                    break
                                f_dst.write(chunk)
            finally:
                if os.path.exists(temp_tar):
                    os.remove(temp_tar)

        except NotFound:
            raise FileNotFoundError(f"Remote file {remote_path} not found")
        except Exception as e:
            raise RuntimeError(f"Download failed: {e}")

    async def read_file(self, remote_path: str, max_size: int = 1024 * 1024) -> str:
        """读取容器内文件内容

        Args:
            remote_path: 容器内文件路径
            max_size: 最大读取字节数,默认 1MB

        Returns:
            str: UTF-8 编码的文件内容字符串如果文件超过最大限制,返回错误信息

        Raises:
            RuntimeError: 沙盒未运行时抛出
        """
        if not self.is_running:
            raise RuntimeError("Sandbox is not running")
        
        try:
            bits, stat = await asyncio.to_thread(self.container.get_archive, remote_path)
            
            if stat['size'] > max_size:
                return f"Error: File too large ({stat['size']} bytes). Limit is {max_size} bytes."

            file_obj = io.BytesIO()
            for chunk in bits:
                file_obj.write(chunk)
            file_obj.seek(0)
            
            with tarfile.open(fileobj=file_obj, mode='r') as tar:
                content = tar.extractfile(tar.next()).read(max_size) 
                return content.decode('utf-8', errors='replace')
        except Exception as e:
            return f"Error reading file: {str(e)}"


    async def file_exists(self, remote_path: str) -> bool:
        """检查沙盒内文件是否存在

        Args:
            remote_path: 容器内文件路径

        Returns:
            bool: 文件存在返回 True,否则返回 False
        """
        if not self.is_running:
            return False

        cmd = f"test -e {shlex.quote(remote_path)}"
        
        result = await self.run_command(cmd, timeout=5)
        
        # exit_code 为 0 表示命令执行成功
        # exit_code 为 1 表示文件不存在
        return result.exit_code == 0

    def _cleanup_stale_sandboxes_sync(self):
        """清理上次运行遗留的同 env_id 沙盒容器（避免多环境并发时误杀其他环境的容器）"""
        label_filters = [
            "atri.sandbox.managed=true",
            "atri.sandbox.backend=docker",
            f"atri.sandbox.env_id={self.env_id}",
        ]
        try:
            stale_containers = self.client.containers.list(
                all=True,
                filters={"label": label_filters},
            )
            # 兼容升级过渡期：default 环境额外清理旧版未打 env_id 标签的遗留容器
            if self.env_id == "default":
                legacy = self.client.containers.list(
                    all=True,
                    filters={
                        "label": [
                            "atri.sandbox.managed=true",
                            "atri.sandbox.backend=docker",
                        ]
                    },
                )
                seen_ids = {c.id for c in stale_containers}
                for c in legacy:
                    if "atri.sandbox.env_id" not in (c.labels or {}) and c.id not in seen_ids:
                        stale_containers.append(c)
        except Exception as e:
            print(f"Error listing stale sandbox containers: {e}")
            return

        current_id = self.container.id if self.container is not None else None
        for stale_container in stale_containers:
            if stale_container.id == current_id:
                continue

            try:
                stale_container.stop(timeout=1)
            except NotFound:
                continue
            except Exception:
                pass

            try:
                stale_container.remove(force=True)
            except NotFound:
                continue
            except Exception as e:
                print(f"Error removing stale sandbox container {stale_container.name}: {e}")

    def _cleanup_container_sync(self):
        """同步清理当前容器,供退出钩子和 stop 复用"""
        container_ref = self.container
        if not container_ref:
            self.is_running = False
            return

        try:
            container_ref.reload()
        except NotFound:
            self.container = None
            self.is_running = False
            return
        except Exception:
            pass

        try:
            container_ref.stop(timeout=1)
        except NotFound:
            pass
        except Exception as e:
            print(f"Error stopping container: {e}")

        try:
            container_ref.remove(force=True)
        except NotFound:
            pass
        except Exception as e:
            print(f"Error removing container: {e}")
        finally:
            self.container = None
            self.is_running = False


    def panel_capabilities(self) -> dict:
        return {"start_stop": True, "terminal": True, "metrics": True}

    async def panel_status(self) -> dict:
        running = False
        state = "未创建"
        rows: List[tuple] = [
            ("镜像", self.image),
            ("容器名", self.container_name),
        ]
        if self.container is not None:
            try:
                await asyncio.to_thread(self.container.reload)
                state = self.container.status
                running = state == "running"
            except NotFound:
                self.container = None
                state = "已移除"
            except Exception as e:
                state = f"查询失败（{e}）"
        rows.append(("容器状态", state))
        if running:
            try:
                attrs = self.container.attrs
                rows.append(("启动时间", str(attrs.get("State", {}).get("StartedAt", ""))[:19].replace("T", " ")))
            except Exception:
                pass
        cpu_percent = round(self.cpu_quota / self.cpu_period * 100) if self.cpu_period else 0
        rows.extend([
            ("内存限制", self.mem_limit),
            ("CPU 限制", f"{cpu_percent}%（1 核）" if cpu_percent else f"quota={self.cpu_quota}"),
            ("进程数限制", str(self.pids_limit)),
            ("网络模式", self.network_mode),
            ("工作目录", self.work_dir),
        ])
        self.is_running = running
        return {
            "env_id": self.env_id,
            "backend": self.backend,
            "display": self.backend_display,
            "running": running,
            "rows": rows,
        }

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
        """流式启动容器内 Shell 命令并返回统一 CommandHandle"""
        if not self.is_running or not self.container:
            raise RuntimeError("Sandbox is not running")

        effective_cwd = workdir or self.work_dir
        dirs_to_ensure = [effective_cwd]
        if env and env.get("SHARED_DIR"):
            dirs_to_ensure.append(str(env["SHARED_DIR"]))
        mkdir_targets = " ".join(shlex.quote(d) for d in dirs_to_ensure)
        await self.run_command(f"mkdir -p {mkdir_targets}", timeout=10)
        return _DockerCommandHandle(
            self,
            command,
            on_output=on_output,
            cwd=effective_cwd,
            env=env,
            track_cwd=track_cwd,
            timeout=timeout,
        )

    async def panel_exec_stream(self, command: str, send, cwd: str | None = None):
        if not self.is_running or not self.container:
            raise RuntimeError("Sandbox is not running")
        return await super().panel_exec_stream(command, send, cwd=cwd)

    def panel_terminal_info(self) -> dict:
        container_id = ""
        try:
            container_id = (self.container.id or "")[:12] if self.container else ""
        except Exception:
            pass
        return {
            "env_id": self.env_id,
            "cwd": self.work_dir,
            "home": "/root",
            "user": "root",
            "host": container_id or self.container_name,
            "isWindows": False,
            "platform": "linux",
            "sep": "/",
        }


class _DockerCommandHandle:
    """统一的 Docker 流式命令句柄：支持带哨兵（面板终端）与无哨兵（AI 工具）两种模式"""

    def __init__(
        self,
        sandbox: DockerSandbox,
        command: str,
        *,
        on_output: OutputCallback | None = None,
        timeout: int | None = None,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        track_cwd: bool = False,
    ):
        self.shell_id: str = f"sh_{uuid.uuid4().hex[:8]}"
        self._sb = sandbox
        self._command = command
        self._on_output = on_output
        self._timeout = timeout
        self._cwd = cwd or sandbox.work_dir
        self._env = {k: str(v) for k, v in env.items()} if env else None
        self._track_cwd = track_cwd
        self._exec_id: str | None = None
        self.pid: int | None = None
        self._pid_file: str = f"/tmp/.atri_pid_{self.shell_id}"
        self._killed = False
        self._returncode: int | None = None
        self.new_cwd: str | None = None
        self._stdout_chunks: list[str] = []
        self._stderr_chunks: list[str] = []
        self._combined_chunks: list[str] = []
        self._result: ExecutionResult | None = None
        self._task = asyncio.create_task(self._run())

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
        """强杀当前 exec 在容器内的进程组（基于容器内记录的 $$ PID 与 shell 内建 kill）"""
        self._killed = True
        try:
            asyncio.get_running_loop().create_task(self._kill_remote())
        except RuntimeError:
            pass

    async def _kill_remote(self) -> None:
        container_ref = self._sb.container
        if container_ref is None:
            return
        pf = shlex.quote(self._pid_file)
        kill_script = (
            f"for _i in 1 2 3 4 5; do [ -f {pf} ] && break; sleep 0.05; done; "
            f"if [ -f {pf} ]; then "
            f"p=$(cat {pf} 2>/dev/null); rm -f {pf}; "
            f"[ -n \"$p\" ] && (kill -9 -\"$p\" 2>/dev/null || kill -9 \"$p\" 2>/dev/null || true); "
            f"fi"
        )
        try:
            await asyncio.to_thread(
                container_ref.exec_run,
                ["/bin/sh", "-c", kill_script],
            )
        except Exception:
            pass

    async def _run(self) -> None:
        try:
            api = self._sb.container.client.api
            if self._track_cwd:
                inner_line = container_sentinel_line(self._command, self._timeout or 600)
            elif self._timeout is not None:
                inner_line = f"timeout -k 5s {self._timeout}s /bin/sh -c {shlex.quote(self._command)}"
            else:
                inner_line = self._command

            pf = shlex.quote(self._pid_file)
            line = (
                f"echo $$ > {pf}; "
                f"/bin/sh -c {shlex.quote(inner_line)}; "
                f"_ec=$?; rm -f {pf}; exit $_ec"
            )

            async def _setup():
                exec_data = await asyncio.to_thread(
                    api.exec_create,
                    self._sb.container.id,
                    ["/bin/sh", "-c", line],
                    workdir=self._cwd,
                    environment=self._env,
                    stdout=True,
                    stderr=True,
                )
                self._exec_id = exec_data["Id"]
                stream = await asyncio.to_thread(api.exec_start, self._exec_id, stream=True, demux=True)
                try:
                    inspect = await asyncio.to_thread(api.exec_inspect, self._exec_id)
                    self.pid = inspect.get("Pid") or None
                except Exception:
                    pass
                return stream

            try:
                stream = await asyncio.wait_for(_setup(), timeout=15)
            except asyncio.TimeoutError:
                self._returncode = -1
                msg = "\n[atri] 容器命令建立超时,请重试\n"
                self._stderr_chunks.append(msg)
                self._combined_chunks.append(msg)
                await emit_output(self._on_output, msg)
                self._result = ExecutionResult(
                    stdout="",
                    stderr=msg,
                    exit_code=-1,
                    text=msg,
                )
                return

            if self._killed:
                await self._kill_remote()

            loop = asyncio.get_running_loop()
            queue: asyncio.Queue = asyncio.Queue()

            def _pump_thread() -> None:
                try:
                    for out, err in stream:
                        if out:
                            asyncio.run_coroutine_threadsafe(queue.put(("out", out)), loop).result()
                        if err:
                            asyncio.run_coroutine_threadsafe(queue.put(("err", err)), loop).result()
                except Exception:
                    pass
                finally:
                    asyncio.run_coroutine_threadsafe(queue.put(None), loop).result()

            threading.Thread(target=_pump_thread, daemon=True).start()

            decoder = StreamDecoder()
            marker = MarkerStreamFilter() if self._track_cwd else None
            total = 0
            truncated = False
            marker_exit: int | None = None

            while True:
                item = await queue.get()
                if item is None:
                    break
                kind, chunk = item
                total += len(chunk)
                decoded = decoder.feed(chunk)
                if marker is not None:
                    out, new_cwd, code = marker.feed(decoded)
                    if new_cwd:
                        self.new_cwd = new_cwd
                    if code is not None:
                        marker_exit = code
                else:
                    out = decoded

                if self._track_cwd and total > MAX_PANEL_OUTPUT:
                    if not truncated:
                        truncated = True
                        notice = "\n[atri] 输出超过 4 MB,后续内容已截断\n"
                        self._combined_chunks.append(notice)
                        await emit_output(self._on_output, notice)
                elif out:
                    if kind == "err":
                        self._stderr_chunks.append(out)
                    else:
                        self._stdout_chunks.append(out)
                    self._combined_chunks.append(out)
                    await emit_output(self._on_output, out)

            flushed = decoder.flush()
            if marker is not None:
                tail = marker.feed(flushed)[0] + marker.flush()
            else:
                tail = flushed
            if tail:
                self._stdout_chunks.append(tail)
                self._combined_chunks.append(tail)
                await emit_output(self._on_output, tail)

            if marker_exit is not None:
                code = marker_exit
            else:
                try:
                    inspect = await asyncio.to_thread(api.exec_inspect, self._exec_id)
                    code = int(inspect.get("ExitCode", -1))
                except Exception:
                    code = -1

            if self._killed and code == 0:
                code = -9
            self._returncode = code
            self._result = ExecutionResult(
                stdout="".join(self._stdout_chunks),
                stderr="".join(self._stderr_chunks),
                exit_code=code,
                text="".join(self._combined_chunks),
            )
        except Exception as e:
            self._returncode = -1
            msg = f"\n[atri] 容器命令执行出错：{e}\n"
            self._stderr_chunks.append(msg)
            self._combined_chunks.append(msg)
            try:
                await emit_output(self._on_output, msg)
            except Exception:
                pass
            self._result = ExecutionResult(
                stdout="".join(self._stdout_chunks),
                stderr="".join(self._stderr_chunks),
                exit_code=-1,
                text="".join(self._combined_chunks),
            )


