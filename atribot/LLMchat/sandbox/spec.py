"""沙盒后端标准契约：能力枚举、按后端分块配置模型、不可变 EnvDescriptor 与配置归一化。

设计核心：
1. 按 ``sand_box.type`` 直接指定当前全局使用的环境后端（``local`` / ``docker`` / ``e2b`` 或自定义注册后端），
   各后端参数保存在各自的固定配置子块（``sand_box.local`` / ``sand_box.docker`` / ``sand_box.e2b`` / ``sand_box.backends.<name>``），
   切换 ``type`` 时各后端配置互不覆盖、随时可切回；
2. ``EnvDescriptor`` 是完全不可变且可哈希（``frozen=True``）的环境快照：
   - 即使后端处于 ``lazy`` 未启动或空闲休眠状态，也能仅凭配置产出确定性 ``EnvDescriptor``；
   - ``EnvToolCache`` 直接以 ``EnvDescriptor`` 为 L1 缓存键，相同描述符只渲染一次提示词与三协议 Schema；
3. 向下兼容旧版顶层扁平字段（如顶层 ``image`` / ``work_dir`` / ``shell`` / ``api_key`` / ``template``）。
"""
from __future__ import annotations

import os
import posixpath
import shutil
import sys
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, Mapping

OsFamily = Literal["posix", "windows"]
ShellKind = Literal["sh", "bash", "cmd", "powershell"]
AutoStartPolicy = Literal["lazy", "eager", "manual"]

LOCAL_SANDBOX_TYPES = ("none", "no_sandbox", "nosandbox", "local")
DOCUMENT_WORK_SUBDIR = "work"
DEFAULT_CONTAINER_WORK_DIR = "/workspace"
DEFAULT_E2B_WORK_DIR = "/home/user"


class Capability(StrEnum):
    """标准环境能力标签（配置中亦可自由填写自定义字符串标签）。"""

    FILESYSTEM = "filesystem"
    SHELL = "shell"
    PYTHON = "python"
    MULTIMODAL_READ = "multimodal_read"
    STATEFUL_REPL = "stateful_repl"
    BROWSER = "browser"
    GPU = "gpu"
    HOST_ACCESS = "host_access"


DEFAULT_BACKEND_CAPABILITIES: dict[str, frozenset[str]] = {
    "docker": frozenset({
        Capability.FILESYSTEM,
        Capability.SHELL,
        Capability.PYTHON,
        Capability.MULTIMODAL_READ,
    }),
    "local": frozenset({
        Capability.FILESYSTEM,
        Capability.SHELL,
        Capability.PYTHON,
        Capability.MULTIMODAL_READ,
        Capability.HOST_ACCESS,
    }),
    "e2b": frozenset({
        Capability.FILESYSTEM,
        Capability.SHELL,
        Capability.PYTHON,
        Capability.MULTIMODAL_READ,
        Capability.STATEFUL_REPL,
    }),
}


def normalize_backend_type(raw_type: str | None) -> str:
    """将配置中的后端类型字符串归一化为标准后端名。

    Args:
        raw_type: 原始后端类型字符串（如 ``"none"``、``"no_sandbox"``、``"docker"``）。

    Returns:
        归一化后的小写后端标识（``"local"`` / ``"docker"`` / ``"e2b"`` 或自定义名）。
    """
    value = str(raw_type or "docker").strip().lower()
    if value in LOCAL_SANDBOX_TYPES or value == "no-sandbox":
        return "local"
    if value == "e2b":
        return "e2b"
    if not value:
        return "docker"
    return value


def detect_host_os_family() -> OsFamily:
    """检测当前宿主机所属的操作系统族。

    Returns:
        Windows 返回 ``"windows"``，其余平台返回 ``"posix"``。
    """
    return "windows" if os.name == "nt" else "posix"


def detect_local_shell_kind(configured_shell: str = "") -> ShellKind:
    """在不启动后端实例的情况下静态推导本机 Shell 方言（与 ``NoSandbox._resolve_shell`` 保持一致）。

    Args:
        configured_shell: 用户显式配置的 Shell 程序名或路径，留空时自动探测。

    Returns:
        ``"cmd"`` / ``"powershell"`` / ``"bash"`` / ``"sh"`` 之一。
    """
    if isinstance(configured_shell, str) and configured_shell.strip():
        prog = os.path.basename(configured_shell.strip()).lower()
        if "cmd" in prog:
            return "cmd"
        if "powershell" in prog or prog == "pwsh":
            return "powershell"
        if "bash" in prog:
            return "bash"
        return "sh"

    if os.name == "nt":
        if find_windows_git_bash() is not None:
            return "bash"
        return "cmd"
    return "sh"


def find_windows_git_bash() -> str | None:
    """在 Windows 上寻找可用的 Git Bash / MSYS2 ``bash.exe``，排除全部 WSL 存根。

    Returns:
        可用的 ``bash.exe`` 绝对路径；未找到或非 Windows 系统时返回 ``None``。
    """
    if os.name != "nt":
        return None
    candidates: list[str] = []
    for path_dir in os.environ.get("PATH", "").split(os.pathsep):
        if not path_dir:
            continue
        cand = os.path.join(path_dir, "bash.exe")
        if os.path.isfile(cand):
            candidates.append(cand)
    which_bash = shutil.which("bash")
    if which_bash and which_bash not in candidates:
        candidates.insert(0, which_bash)

    git_exe = shutil.which("git")
    if git_exe:
        git_root = Path(git_exe).resolve().parents[1]
        git_bash = git_root / "bin" / "bash.exe"
        if git_bash.is_file():
            candidates.append(str(git_bash))

    for common in (
        r"C:\Program Files\Git\bin\bash.exe",
        r"D:\Program Files\Git\bin\bash.exe",
        r"E:\Git\bin\bash.exe",
    ):
        if os.path.isfile(common):
            candidates.append(common)

    for bash in candidates:
        low = bash.lower().replace("/", "\\")
        if "\\system32\\" in low or "\\windowsapps\\" in low:
            continue
        return bash
    return None


def _normalize_prompt_overrides(
    base_prompts: Mapping[str, Any] | None,
    profile_prompts: Mapping[str, Any] | None,
) -> tuple[tuple[str, str, str], ...]:
    """合并全局与 Profile 级的 tool_prompts，产出有序不可变元组供 EnvDescriptor 哈希。"""
    merged: dict[str, tuple[str, str]] = {}
    for src in (base_prompts, profile_prompts):
        if not isinstance(src, Mapping):
            continue
        for tool_name, val in src.items():
            if not isinstance(tool_name, str) or val is None:
                continue
            prev_full, prev_append = merged.get(tool_name, ("", ""))
            if isinstance(val, str):
                merged[tool_name] = (prev_full, f"{prev_append}\n{val}".strip() if prev_append else val)
            elif isinstance(val, Mapping):
                full = str(val.get("description") or "") or prev_full
                app = str(val.get("append") or "")
                combined_app = f"{prev_append}\n{app}".strip() if (prev_append and app) else (app or prev_append)
                merged[tool_name] = (full, combined_app)
    return tuple(sorted((k, v[0], v[1]) for k, v in merged.items() if v[0] or v[1]))


def _normalize_disabled_tools(
    base_tools: Mapping[str, Any] | None,
    profile_tools: Mapping[str, Any] | None,
) -> frozenset[str]:
    """合并全局与 Profile 级的 tools 开关字典，返回显式禁用的工具名集合。"""
    enabled_map: dict[str, bool] = {}
    for src in (base_tools, profile_tools):
        if not isinstance(src, Mapping):
            continue
        for tool_name, flag in src.items():
            if isinstance(tool_name, str) and flag is not None:
                enabled_map[tool_name] = bool(flag)
    return frozenset(name for name, active in enabled_map.items() if not active)


@dataclass(frozen=True, slots=True)
class EnvDescriptor:
    """环境事实与提示词渲染指纹（不可变、可哈希，直接用作 ``EnvToolCache`` 缓存键）。

    Attributes:
        env_id: 环境槽位标识（通常与 ``backend`` 同名）。
        backend: 后端类型标识（如 ``"local"`` / ``"docker"`` / ``"e2b"``）。
        display_name: 面向用户与提示词的可读环境名称。
        os_family: 操作系统族（``"posix"`` 或 ``"windows"``）。
        shell_kind: Shell 方言（``"sh"`` / ``"bash"`` / ``"cmd"`` / ``"powershell"``）。
        work_dir: 环境内工作区根目录。
        python_bin: 环境内 Python 解释器命令或路径。
        capabilities: 该环境具备的能力标签不可变集合。
        installed_hint: 注入给 LLM 的环境预装库说明。
        runtime_notes: 附加运行时注意事项文本。
        available: 环境是否已配置且处于启用状态。
        prompt_overrides: ``(工具名, 全量覆盖描述, 追加描述)`` 有序不可变元组。
        disabled_tools: 显式禁用的工具名不可变集合。
    """

    env_id: str
    backend: str
    display_name: str
    os_family: OsFamily
    shell_kind: ShellKind
    work_dir: str
    python_bin: str
    capabilities: frozenset[str]
    installed_hint: str = ""
    runtime_notes: str = ""
    available: bool = True
    prompt_overrides: tuple[tuple[str, str, str], ...] = ()
    disabled_tools: frozenset[str] = frozenset()

    @property
    def is_local(self) -> bool:
        """是否为本机无隔离直执行后端。"""
        return self.backend == "local"

    @property
    def is_container(self) -> bool:
        """是否为容器或云端隔离沙盒后端。"""
        return self.backend not in ("none", "local")

    def has_capabilities(self, required: frozenset[str] | set[str]) -> bool:
        """判断当前环境是否启用且满足指定的能力标签集合。

        Args:
            required: 工具或功能包要求具备的能力集合。

        Returns:
            环境可用且包含全部要求能力时返回 ``True``。
        """
        if not self.available:
            return False
        return required.issubset(self.capabilities)

    def is_tool_enabled(self, tool_name: str) -> bool:
        """判断指定工具在当前环境中是否允许启用（未被配置显式禁用）。

        Args:
            tool_name: 工具名称。

        Returns:
            环境可用且工具不在 ``disabled_tools`` 中时返回 ``True``。
        """
        return self.available and (tool_name not in self.disabled_tools)

    def get_prompt_override(self, tool_name: str) -> tuple[str | None, str]:
        """查询指定工具在当前环境下的提示词覆盖与追加片段。

        Args:
            tool_name: 工具名称。

        Returns:
            ``(全量替换描述或 None, 追加描述字符串)`` 二元组。
        """
        for name, full_desc, append_text in self.prompt_overrides:
            if name == tool_name:
                return (full_desc or None), append_text
        return None, ""

    def to_facts_dict(self) -> dict[str, Any]:
        """导出为字典供管理面板与调试 API 展示。

        Returns:
            包含平台、Shell、工作目录、能力列表等环境事实的字典。
        """
        return {
            "env_id": self.env_id,
            "backend": self.backend,
            "display": self.display_name,
            "os_family": self.os_family,
            "platform": "windows" if self.os_family == "windows" else "linux",
            "shell": self.shell_kind,
            "work_dir": self.work_dir,
            "python_bin": self.python_bin,
            "capabilities": sorted(self.capabilities),
            "installed_hint": self.installed_hint,
            "runtime_notes": self.runtime_notes,
            "ready": self.available,
            "container": self.is_container,
            "disabled_tools": sorted(self.disabled_tools),
        }


UNAVAILABLE_ENV_DESCRIPTOR = EnvDescriptor(
    env_id="none",
    backend="none",
    display_name="无可用环境",
    os_family="posix",
    shell_kind="sh",
    work_dir=DEFAULT_CONTAINER_WORK_DIR,
    python_bin="python3",
    capabilities=frozenset(),
    available=False,
)


@dataclass(slots=True)
class EnvProfileConfig:
    """单个命名环境 Profile 的完整标准化配置。"""

    env_id: str
    backend: str = "docker"
    display: str = ""
    enabled: bool = True
    auto_start: AutoStartPolicy = "lazy"
    idle_ttl_seconds: int = 1800
    work_dir: str = ""
    shell: str = ""
    python_bin: str = ""
    installed_hint: str = ""
    runtime_notes: str = ""
    capabilities: list[str] | None = None
    # Docker 专有
    image: str = "python:3.12-slim"
    container_name: str = ""
    mem_limit: str = "1024m"
    cpu_period: int = 100000
    cpu_quota: int = 100000
    pids_limit: int = 64
    network_mode: str = "bridge"
    cleanup_stale_on_start: bool = True
    # E2B 专有
    api_key: str = ""
    template: str = "code-interpreter-v1"
    # 扩展后端透传字典
    extra: dict[str, Any] = field(default_factory=dict)
    # Profile 级工具定制
    tools: dict[str, bool] = field(default_factory=dict)
    tool_prompts: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(
        cls,
        env_id: str,
        raw: Mapping[str, Any] | None,
        *,
        default_idle_ttl: int = 1800,
    ) -> EnvProfileConfig:
        """从配置字典构建 ``EnvProfileConfig``，未知扩展键归入 ``extra`` 透传自定义后端。"""
        data = raw or {}
        backend = normalize_backend_type(data.get("backend") or data.get("type") or "docker")
        raw_auto = str(data.get("auto_start") or "lazy").strip().lower()
        if raw_auto in ("true", "1", "eager", "always"):
            auto_start: AutoStartPolicy = "eager"
        elif raw_auto in ("false", "0", "manual", "never"):
            auto_start = "manual"
        else:
            auto_start = "lazy"

        ttl_val = data.get("idle_ttl_seconds")
        idle_ttl = 0 if backend == "local" else (
            int(ttl_val) if isinstance(ttl_val, int) and ttl_val > 0 else default_idle_ttl
        )

        caps_raw = data.get("capabilities")
        caps = [c for c in caps_raw if c] if isinstance(caps_raw, (list, tuple, set, frozenset)) else None

        known_keys = {
            "backend", "type", "display", "enabled", "auto_start", "idle_ttl_seconds",
            "work_dir", "shell", "python_bin", "installed_hint", "runtime_notes",
            "capabilities", "image", "container_name", "mem_limit", "cpu_period",
            "cpu_quota", "pids_limit", "network_mode", "cleanup_stale_on_start",
            "api_key", "template", "tools", "tool_prompts", "extra",
        }
        extra = dict(data["extra"]) if isinstance(data.get("extra"), Mapping) else {}
        for k, v in data.items():
            if k not in known_keys:
                extra[k] = v

        shell_val = data.get("shell")
        return cls(
            env_id=env_id,
            backend=backend,
            display=data.get("display") or "",
            enabled=data.get("enabled", True) is not False,
            auto_start=auto_start,
            idle_ttl_seconds=idle_ttl,
            work_dir=data.get("work_dir") or "",
            shell=shell_val if isinstance(shell_val, str) else "",
            python_bin=data.get("python_bin") or "",
            installed_hint=data.get("installed_hint") or "",
            runtime_notes=data.get("runtime_notes") or "",
            capabilities=caps,
            image=data.get("image") or "python:3.12-slim",
            container_name=data.get("container_name") or "",
            mem_limit=data.get("mem_limit") or "1024m",
            cpu_period=int(data.get("cpu_period") or 100000),
            cpu_quota=int(data.get("cpu_quota") or 100000),
            pids_limit=int(data.get("pids_limit") or 64),
            network_mode=data.get("network_mode") or "bridge",
            cleanup_stale_on_start=data.get("cleanup_stale_on_start", True) is not False,
            api_key=data.get("api_key") or "",
            template=data.get("template") or "code-interpreter-v1",
            extra=extra,
            tools=dict(data["tools"]) if isinstance(data.get("tools"), Mapping) else {},
            tool_prompts=dict(data["tool_prompts"]) if isinstance(data.get("tool_prompts"), Mapping) else {},
        )

    def resolve_work_dir(self, document_root: Path | str | None = None) -> str:
        """推导该后端的有效工作区根目录（统一使用正斜杠）。"""
        if self.work_dir:
            if self.backend == "local":
                return Path(self.work_dir).expanduser().resolve().as_posix()
            return posixpath.normpath(self.work_dir.replace("\\", "/"))

        if self.backend == "local":
            if document_root:
                base = Path(document_root) / DOCUMENT_WORK_SUBDIR
            else:
                base = Path(__file__).resolve().parents[3] / "sandbox_workspace"
            target = base if self.env_id in ("local", "default") else (base / self.env_id)
            return target.expanduser().resolve().as_posix()

        if self.backend == "e2b":
            return DEFAULT_E2B_WORK_DIR
        return DEFAULT_CONTAINER_WORK_DIR

    def resolve_capabilities(self) -> frozenset[str]:
        if self.capabilities:
            return frozenset(self.capabilities)
        return DEFAULT_BACKEND_CAPABILITIES.get(
            self.backend,
            frozenset({Capability.FILESYSTEM, Capability.SHELL}),
        )

    def resolve_display_name(self) -> str:
        if self.display:
            return self.display
        if self.backend == "local":
            return "本机直执行"
        if self.backend == "e2b":
            return f"E2B 云端沙盒({self.template})"
        if self.backend == "docker":
            return f"Docker 容器({self.image})"
        return self.backend

    def resolve_python_bin(self) -> str:
        if self.python_bin:
            return self.python_bin
        if self.backend == "local" and os.name == "nt":
            return f'"{sys.executable}"' if sys.executable else "python"
        return "python3"

    def resolve_installed_hint(self) -> str:
        if self.installed_hint:
            return self.installed_hint
        if self.backend == "local":
            return "可用库取决于本机当前 Python 环境"
        if self.backend == "e2b":
            return f"可用库取决于 E2B 云端模板({self.template})"
        if self.backend == "docker":
            return (
                f"镜像 {self.image}; 默认预装 numpy,pandas,matplotlib,seaborn,"
                "pillow,opencv-python-headless,ffmpeg 及中文字体 fonts-wqy-zenhei"
            )
        return ""

    def to_backend_config(self, document_root: Path | str | None = None) -> dict[str, Any]:
        """转换为传给底层 ExecutionEnvironment 构造器的字典。"""
        cfg: dict[str, Any] = {
            **self.extra,
            "env_id": self.env_id,
            "type": self.backend,
            "backend": self.backend,
            "display": self.resolve_display_name(),
            "work_dir": self.resolve_work_dir(document_root),
            "shell": self.shell,
            "python_bin": self.resolve_python_bin(),
            "image": self.image,
            "mem_limit": self.mem_limit,
            "cpu_period": self.cpu_period,
            "cpu_quota": self.cpu_quota,
            "pids_limit": self.pids_limit,
            "network_mode": self.network_mode,
            "cleanup_stale_on_start": self.cleanup_stale_on_start,
            "template": self.template,
        }
        if self.container_name:
            cfg["container_name"] = self.container_name
        if self.api_key:
            cfg["api_key"] = self.api_key
        return cfg

    def build_static_descriptor(
        self,
        *,
        document_root: Path | str | None = None,
        global_tools: Mapping[str, Any] | None = None,
        global_tool_prompts: Mapping[str, Any] | None = None,
    ) -> EnvDescriptor:
        """在不启动容器或远端连接的前提下生成确定性的静态 ``EnvDescriptor``。

        Args:
            document_root: 项目 ``document`` 根目录，用于推导 ``local`` 默认工作目录。
            global_tools: 顶层 ``sand_box.tools`` 全局工具启停开关字典。
            global_tool_prompts: 顶层 ``sand_box.tool_prompts`` 全局提示词覆盖字典。

        Returns:
            可用于工具编译缓存的不可变 ``EnvDescriptor``。
        """
        if self.backend == "local":
            os_family = detect_host_os_family()
            shell_kind = detect_local_shell_kind(self.shell)
        else:
            os_family = "posix"
            shell_kind = "sh"

        return EnvDescriptor(
            env_id=self.env_id,
            backend=self.backend,
            display_name=self.resolve_display_name(),
            os_family=os_family,
            shell_kind=shell_kind,
            work_dir=self.resolve_work_dir(document_root),
            python_bin=self.resolve_python_bin(),
            capabilities=self.resolve_capabilities(),
            installed_hint=self.resolve_installed_hint(),
            runtime_notes=self.runtime_notes,
            available=self.enabled,
            prompt_overrides=_normalize_prompt_overrides(global_tool_prompts, self.tool_prompts),
            disabled_tools=_normalize_disabled_tools(global_tools, self.tools),
        )

    def to_backend_block_dict(self, default_idle_ttl: int = 1800) -> dict[str, Any]:
        """序列化为写入 config.json ``sand_box.<backend>`` 的简洁配置子块。"""
        out: dict[str, Any] = {}
        if self.backend == "local":
            out["work_dir"] = self.work_dir
            out["shell"] = self.shell
            if self.python_bin:
                out["python_bin"] = self.python_bin
        elif self.backend == "docker":
            out["image"] = self.image
            out["work_dir"] = self.work_dir or DEFAULT_CONTAINER_WORK_DIR
            if self.container_name:
                out["container_name"] = self.container_name
            out["mem_limit"] = self.mem_limit
            out["cpu_period"] = self.cpu_period
            out["cpu_quota"] = self.cpu_quota
            out["pids_limit"] = self.pids_limit
            out["network_mode"] = self.network_mode
            if not self.cleanup_stale_on_start:
                out["cleanup_stale_on_start"] = False
            if self.python_bin and self.python_bin != "python3":
                out["python_bin"] = self.python_bin
        elif self.backend == "e2b":
            out["template"] = self.template
            out["api_key"] = self.api_key
            if self.work_dir and self.work_dir != DEFAULT_E2B_WORK_DIR:
                out["work_dir"] = self.work_dir
            if self.python_bin and self.python_bin != "python3":
                out["python_bin"] = self.python_bin
        else:
            out["backend"] = self.backend
            if self.work_dir:
                out["work_dir"] = self.work_dir
            if self.python_bin:
                out["python_bin"] = self.python_bin

        if self.auto_start != "lazy":
            out["auto_start"] = self.auto_start
        if self.idle_ttl_seconds != default_idle_ttl and self.backend != "local":
            out["idle_ttl_seconds"] = self.idle_ttl_seconds
        if self.display:
            out["display"] = self.display
        if self.installed_hint:
            out["installed_hint"] = self.installed_hint
        if self.runtime_notes:
            out["runtime_notes"] = self.runtime_notes
        if self.capabilities:
            out["capabilities"] = list(self.capabilities)
        if self.tools:
            out["tools"] = dict(self.tools)
        if self.tool_prompts:
            out["tool_prompts"] = dict(self.tool_prompts)
        if self.extra:
            out.update(self.extra)
        return out


@dataclass(slots=True)
class NormalizedSandboxConfig:
    """归一化后的沙盒总配置（按后端名分块 + 当前全局 type）。"""

    active_type: str
    idle_ttl_seconds: int
    backends: dict[str, EnvProfileConfig]
    global_tools: dict[str, bool]
    global_tool_prompts: dict[str, Any]


_BUILTIN_BACKENDS: tuple[str, ...] = ("local", "docker", "e2b")


def normalize_sandbox_config(raw_config: Mapping[str, Any] | None) -> NormalizedSandboxConfig:
    """将 ``config.sand_box`` 解析为按后端名索引的标准结构（同时自动兼容旧版扁平字段）。"""
    from atribot.LLMchat.sandbox.factory import registered_backends

    data = raw_config or {}
    default_ttl = max(0, int(data.get("idle_ttl_seconds", 1800)))
    global_tools = dict(data["tools"]) if isinstance(data.get("tools"), Mapping) else {}
    global_prompts = dict(data["tool_prompts"]) if isinstance(data.get("tool_prompts"), Mapping) else {}
    active_type = normalize_backend_type(data.get("type") or "docker")

    known_names: list[str] = list(_BUILTIN_BACKENDS)
    for name in registered_backends():
        if name not in known_names:
            known_names.append(name)
    extra_backends_map = data.get("backends")
    if isinstance(extra_backends_map, Mapping):
        for name in extra_backends_map:
            norm_name = normalize_backend_type(name)
            if norm_name and norm_name not in known_names:
                known_names.append(norm_name)
    if active_type not in known_names:
        known_names.append(active_type)

    # 兼容旧版顶层扁平字段：当对应后端子块未显式填写某字段时，从顶层旧字段吸收
    legacy_keys_by_backend: dict[str, tuple[str, ...]] = {
        "docker": ("image", "container_name", "mem_limit", "cpu_period", "cpu_quota", "pids_limit", "network_mode"),
        "local": ("shell",),
        "e2b": ("api_key", "template"),
    }
    backends: dict[str, EnvProfileConfig] = {}
    for bname in known_names:
        sub_raw = data.get(bname)
        if not isinstance(sub_raw, Mapping) and isinstance(extra_backends_map, Mapping):
            sub_raw = extra_backends_map.get(bname)
        merged: dict[str, Any] = dict(sub_raw) if isinstance(sub_raw, Mapping) else {}
        merged["backend"] = bname

        for k in legacy_keys_by_backend.get(bname, ()):
            if not merged.get(k) and data.get(k) is not None:
                merged[k] = data[k]

        if bname == active_type:
            for k in ("work_dir", "auto_start", "python_bin", "installed_hint", "capabilities"):
                if not merged.get(k) and data.get(k):
                    merged[k] = data[k]

        backends[bname] = EnvProfileConfig.from_dict(
            bname,
            merged,
            default_idle_ttl=default_ttl,
        )

    return NormalizedSandboxConfig(
        active_type=active_type,
        idle_ttl_seconds=default_ttl,
        backends=backends,
        global_tools=global_tools,
        global_tool_prompts=global_prompts,
    )
