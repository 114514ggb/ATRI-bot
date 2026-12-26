"""标准化环境功能包（SandboxFeature）与按 EnvDescriptor 驱动的提示词/Schema 缓存（EnvToolCache）

设计目标：
1. **标准化扩展契约**：任何随环境切换的新功能只需继承 ``SandboxFeature``、声明
   ``required_capabilities`` 并实现 ``build_tools(descriptor) -> list[EnvToolSpec]``；
   框架自动根据当前会话绑定的 ``EnvDescriptor`` 判断是否启用该功能包，并在调用时将
   路由到的 ``ExecutionEnvironment`` 作为首参 ``env`` 注入 handler！
2. **O(1) 缓存复用**：``EnvToolCache`` 以不可变 ``EnvDescriptor`` 为 L1 缓存键：
   - 相同 ``EnvDescriptor`` 的工具提示词（description）、``BoundEnvTool`` 实例与
     OpenAI / Anthropic / Google 三种协议的单工具 Schema 只构建一次；
   - 当 ``SandboxManager.on_env_changed(env_id)`` 触发时，仅精准淘汰对应环境的缓存条目
"""
import inspect
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from mcp.types import CallToolResult

from atribot.core.service_container import container
from atribot.core.type.bot_types import atriMessageEvent
from atribot.LLMchat.MCP.tool_model import LocalTool, ToolSet
from atribot.LLMchat.sandbox.manager import SandboxManager
from atribot.LLMchat.sandbox.sandbox_base import ExecutionEnvironment
from atribot.LLMchat.sandbox.spec import EnvDescriptor

EnvToolHandler = Callable[..., Awaitable[Any]]

_UNAVAILABLE_TOOL_DESC = (
    "沙盒环境当前不可用(未配置或已被禁用)，该工具已被禁用"
    "请检查 config.json 的 sand_box 配置或联系管理员"
)


def apply_prompt_overrides(descriptor: EnvDescriptor, tool_name: str, base_desc: str) -> str:
    """将 ``EnvDescriptor`` 中携带的全局或 Profile 级 ``tool_prompts`` 覆盖或追加到基础描述。

    Args:
        descriptor: 目标环境的不可变描述符。
        tool_name: 工具名称。
        base_desc: 由功能包渲染的默认描述文本。

    Returns:
        最终暴露给 LLM 的工具描述字符串。
    """
    if not descriptor.available:
        return _UNAVAILABLE_TOOL_DESC
    full_override, append_text = descriptor.get_prompt_override(tool_name)
    desc = full_override if full_override else base_desc
    if append_text:
        desc = f"{desc}\n{append_text}"
    return desc


def describe_runtime_header(desc: EnvDescriptor) -> str:
    """根据 ``EnvDescriptor`` 渲染标准的执行环境一句话头部说明。

    Args:
        desc: 目标环境描述符。

    Returns:
        说明当前环境名称、后端与隔离属性的短句。
    """
    if not desc.available:
        return "沙盒当前不可用"
    if desc.is_local:
        os_label = "Windows" if desc.os_family == "windows" else "Linux/POSIX"
        return (
            f"在环境 [{desc.env_id}: {desc.display_name}] (本机 {os_label} 直执行，无隔离，共享宿主机文件系统与环境变量) 中执行"
        )
    if desc.backend == "e2b":
        return f"在环境 [{desc.env_id}: {desc.display_name}] (E2B 云端隔离沙盒) 中执行"
    return f"在环境 [{desc.env_id}: {desc.display_name}] (隔离容器) 中执行"


def describe_shell_hint(desc: EnvDescriptor) -> str:
    """根据 ``EnvDescriptor`` 渲染对应的 Shell 语法提示。

    Args:
        desc: 目标环境描述符。

    Returns:
        提示 LLM 使用 POSIX / cmd / PowerShell 哪种命令语法的说明文本。
    """
    if desc.os_family == "windows":
        if desc.shell_kind == "cmd":
            return (
                "命令由 cmd.exe 执行，请使用 Windows 原生命令(如 dir/type/findstr),"
                "不要使用 ls/rm/mkdir -p 等 POSIX 语法"
            )
        if desc.shell_kind == "powershell":
            return (
                "命令由 PowerShell 执行，请使用 PowerShell 语法(如 Get-ChildItem/Remove-Item),"
                "不要使用 cmd 或 POSIX 专有语法"
            )
        return "命令由 Git Bash 执行，支持 mkdir -p、rm -rf 等 POSIX 语法，请勿使用 cmd 专有命令"
    return f"命令由 /{desc.shell_kind if desc.shell_kind in ('sh', 'bash') else 'bin/sh'} 执行"


def describe_workspace_hint(
    desc: EnvDescriptor,
    *,
    env_exports: bool = False,
    env_style: str = "python",
) -> str:
    """根据 ``EnvDescriptor`` 渲染会话持久化工作区与环境变量注入提示。

    Args:
        desc: 目标环境描述符。
        env_exports: 是否追加 ``SESSION_WORKSPACE`` / ``SHARED_DIR`` 环境变量访问说明。
        env_style: 环境变量引用语法风格（``"python"`` 或 ``"shell"``）。

    Returns:
        工作区路径与变量注入说明字符串。
    """
    scope = "本机" if desc.is_local else "环境内"
    text = (
        f"每个会话(群聊按群/私聊按用户)拥有独立持久化工作区，"
        f"目录位于{scope} {desc.work_dir} 下，跨次调用保留文件"
    )
    if env_exports:
        if env_style == "shell":
            if desc.os_family == "windows" and desc.shell_kind == "cmd":
                var_hint = "%SESSION_WORKSPACE% 与 %SHARED_DIR%"
            elif desc.os_family == "windows" and desc.shell_kind == "powershell":
                var_hint = "$env:SESSION_WORKSPACE 与 $env:SHARED_DIR"
            else:
                var_hint = "$SESSION_WORKSPACE 与 $SHARED_DIR"
            text += (
                f"，已注入环境变量({var_hint}):"
                "SESSION_WORKSPACE=当前会话持久目录, SHARED_DIR=当前环境共享目录"
            )
        else:
            text += (
                "，可通过 os.environ 访问："
                "SESSION_WORKSPACE=当前会话持久目录, SHARED_DIR=当前环境共享目录"
            )
    return text


@dataclass(slots=True)
class EnvToolSpec:
    """由 ``SandboxFeature`` 产出的单个环境工具声明。

    Attributes:
        name: 全局唯一的工具名。
        description: 随 ``EnvDescriptor`` 动态生成的工具描述。
        properties: JSON Schema ``properties`` 参数定义字典。
        handler: 工具异步执行函数。
        required: 必填参数名列表。
        required_capabilities: 单工具额外依赖的能力标签集合。
        auto_start_env: 执行该工具前是否自动唤醒/获取目标 ``ExecutionEnvironment``。
        concurrent: 是否允许同批次并发执行。
        background: 是否作为后台工具调度。
        chat_scope: 适用会话范围（``"group"`` / ``"private"`` / ``"both"``）。
    """

    name: str
    description: str
    properties: dict[str, Any]
    handler: EnvToolHandler
    required: list[str] | None = None
    required_capabilities: frozenset[str] = field(default_factory=frozenset)
    auto_start_env: bool = True
    concurrent: bool = False
    background: bool = False
    chat_scope: str = "both"


class BoundEnvTool(LocalTool):
    """绑定了特定 EnvDescriptor 的动态环境工具

    执行时：
    1. 优先使用自身绑定的 ``bound_env_id``，否则使用全局统一激活的 ``mgr.resolve_env_id()``；
    2. 若 handler 声明了 ``env`` 参数且 ``auto_start_env=True``，自动 ``await mgr.acquire(resolved_id)``
       并加引用保护（``pin_env``）防止执行中途被 Idle TTL 休眠！
    """

    def __init__(
        self,
        *,
        spec: EnvToolSpec,
        descriptor: EnvDescriptor,
        bound_env_id: str | None,
        active: bool,
        final_description: str,
    ) -> None:
        params: dict[str, Any] = {
            "type": "object",
            "properties": spec.properties,
        }
        if spec.required:
            params["required"] = list(spec.required)

        super().__init__(
            name=spec.name,
            description=final_description,
            handler=spec.handler,
            parameters=params,
            concurrent=spec.concurrent,
            background=spec.background,
            active=active,
            chat_scope=spec.chat_scope,
            handler_module_path=getattr(spec.handler, "__module__", None),
        )
        self.spec: EnvToolSpec = spec
        self.descriptor: EnvDescriptor = descriptor
        self.bound_env_id: str | None = bound_env_id
        self._sig_params = set(inspect.signature(spec.handler).parameters.keys())

    async def execute(
        self,
        message_data: atriMessageEvent | None,
        **kwargs: Any,
    ) -> str | CallToolResult | Any:
        """按绑定环境或当前全局激活环境路由并执行工具处理函数。

        若处理函数签名包含 ``env``，自动在执行期加引用保护（``pin_env``）并获取/唤醒目标环境实例。

        Args:
            message_data: 触发本次工具调用的消息事件信封（面板测试时可为 ``None``）。
            **kwargs: LLM 传入的工具调用参数。

        Returns:
            工具处理函数返回的文本、``CallToolResult`` 或结构化结果。
        """
        mgr = container.get_by_type(SandboxManager) if container.exists("SandboxManager") else None
        target_env_id = self.bound_env_id or (mgr.resolve_env_id() if mgr is not None else None)

        unpin: Callable[[], None] | None = None
        try:
            if "env" in self._sig_params:
                if mgr is not None:
                    resolved_id = target_env_id or mgr.active_env_id
                    unpin = mgr.pin_env(resolved_id)
                    env_inst: ExecutionEnvironment = await mgr.acquire(
                        resolved_id,
                        auto_start=self.spec.auto_start_env,
                    )
                else:
                    # 兼容单测中未启动 SandboxManager、仅通过 runtime/container 注册了单实例的场景
                    from atribot.LLMchat.tools.sandbox_tools.runtime import require_sandbox

                    env_inst = require_sandbox()
                    if self.spec.auto_start_env and not env_inst.is_running:
                        await env_inst.start()
                kwargs["env"] = env_inst

            if "env_id" in self._sig_params and "env_id" not in kwargs:
                kwargs["env_id"] = target_env_id or (
                    kwargs["env"].env_id if "env" in kwargs else "default"
                )

            if "message_data" in self._sig_params:
                kwargs["message_data"] = message_data

            return await self.spec.handler(**kwargs)
        finally:
            if unpin is not None:
                unpin()


class SandboxFeature(ABC):
    """标准化环境功能包抽象基类

    子类声明 ``feature_id`` 与 ``required_capabilities``：
    - 当环境的 ``EnvDescriptor.capabilities`` 包含 ``required_capabilities`` 时，
      该功能包下的工具在该环境中激活（仍受单工具 ``required_capabilities`` 与 ``disabled_tools`` 约束）；
    - 当切换到不具备该能力的环境时，工具自动设为 ``active=False``（不会暴露给该会话的 LLM）
    """

    feature_id: str = "base"
    required_capabilities: frozenset[str] = frozenset()

    def is_supported(self, descriptor: EnvDescriptor) -> bool:
        return descriptor.has_capabilities(self.required_capabilities)

    @abstractmethod
    def build_tools(self, descriptor: EnvDescriptor) -> list[EnvToolSpec]:
        """基于给定的不可变 EnvDescriptor 构建工具规格列表"""


@dataclass(slots=True)
class MaterializedEnvBundle:
    """单个 EnvDescriptor 编译并缓存后的完整产物(L1 缓存条目）"""

    descriptor: EnvDescriptor
    tools: dict[str, BoundEnvTool]
    """tool_name -> BoundEnvTool(含 active=False 的未满足能力工具，便于注册表完整查询)"""
    openai_full: dict[str, dict[str, Any]]
    """active 工具的 OpenAI schema (omit_empty=False)"""
    openai_compact: dict[str, dict[str, Any]]
    """active 工具的 OpenAI schema (omit_empty=True)"""
    anthropic_map: dict[str, dict[str, Any]]
    """active 工具的 Anthropic schema"""
    google_map: dict[str, dict[str, Any]]
    """active 工具的 Google function_declaration 单项"""


class FeatureRegistry:
    """全局 SandboxFeature 功能包注册表"""

    def __init__(self) -> None:
        self._features: dict[str, SandboxFeature] = {}

    def register(self, feature: SandboxFeature) -> SandboxFeature:
        self._features[feature.feature_id] = feature
        return feature

    def unregister(self, feature_id: str) -> None:
        self._features.pop(feature_id, None)

    def features(self) -> list[SandboxFeature]:
        return list(self._features.values())

    def all_known_tool_names(self) -> tuple[str, ...]:
        """使用全能力虚拟描述符探测当前所有已注册 Feature 提供的工具名集合"""
        probe_desc = EnvDescriptor(
            env_id="__probe__",
            backend="docker",
            display_name="probe",
            os_family="posix",
            shell_kind="sh",
            work_dir="/workspace",
            python_bin="python3",
            capabilities=frozenset(),
            available=False,
        )
        names: list[str] = []
        for feat in self._features.values():
            for spec in feat.build_tools(probe_desc):
                if spec.name not in names:
                    names.append(spec.name)
        return tuple(names)


class EnvToolCache:
    """以不可变 EnvDescriptor 为键的提示词与多协议 Schema 缓存器"""

    def __init__(self, registry: FeatureRegistry) -> None:
        self._registry = registry
        self._cache: dict[EnvDescriptor, MaterializedEnvBundle] = {}
        self.hits: int = 0
        self.misses: int = 0

    def clear(self, env_id: str | None = None) -> None:
        """清空全部缓存，或仅精准淘汰指定 env_id 的缓存条目"""
        if env_id is None:
            self._cache.clear()
            return
        stale_keys = [desc for desc in self._cache if desc.env_id == env_id]
        for k in stale_keys:
            self._cache.pop(k, None)

    def get_bundle(
        self,
        descriptor: EnvDescriptor,
        *,
        bind_env_id: bool = True,
    ) -> MaterializedEnvBundle:
        """获取指定 ``EnvDescriptor`` 的编译产物（命中缓存时 O(1) 直接返回）。

        Args:
            descriptor: 目标环境的不可变描述符。
            bind_env_id: 是否将编译出的 ``BoundEnvTool`` 固定绑定到 ``descriptor.env_id``；
                为 ``False`` 时生成不固定环境的全局注册表副本，且不写入 L1 缓存。

        Returns:
            包含绑定工具字典与 OpenAI / Anthropic / Google 三套协议 Schema 的编译产物。
        """
        if bind_env_id:
            cached = self._cache.get(descriptor)
            if cached is not None:
                self.hits += 1
                return cached
            self.misses += 1

        from atribot.LLMchat.MCP.tool_calls import ToolSchemaCache

        tools_map: dict[str, BoundEnvTool] = {}
        active_tools: list[BoundEnvTool] = []

        for feat in self._registry.features():
            feat_ok = feat.is_supported(descriptor)
            for spec in feat.build_tools(descriptor):
                cap_ok = feat_ok and descriptor.has_capabilities(spec.required_capabilities)
                is_active = cap_ok and descriptor.is_tool_enabled(spec.name)
                final_desc = apply_prompt_overrides(descriptor, spec.name, spec.description)
                bound = BoundEnvTool(
                    spec=spec,
                    descriptor=descriptor,
                    bound_env_id=(descriptor.env_id if (bind_env_id and descriptor.available) else None),
                    active=is_active,
                    final_description=final_desc,
                )
                tools_map[spec.name] = bound
                if is_active:
                    active_tools.append(bound)

        active_set = ToolSet(tools=list(active_tools))
        oai_full_list = active_set.openai_schema(omit_empty_parameter_field=False)
        oai_compact_list = active_set.openai_schema(omit_empty_parameter_field=True)
        anth_list = active_set.anthropic_schema()
        google_decl = ToolSchemaCache._format_google(active_tools).get("function_declarations", [])

        bundle = MaterializedEnvBundle(
            descriptor=descriptor,
            tools=tools_map,
            openai_full={item["function"]["name"]: item for item in oai_full_list},
            openai_compact={item["function"]["name"]: item for item in oai_compact_list},
            anthropic_map={item["name"]: item for item in anth_list},
            google_map={item["name"]: item for item in google_decl},
        )
        if bind_env_id:
            self._cache[descriptor] = bundle
        return bundle


# 全局单例 Feature 注册表与 EnvDescriptor 缓存
feature_registry = FeatureRegistry()
env_tool_cache = EnvToolCache(feature_registry)


def register_sandbox_feature(feature: SandboxFeature) -> SandboxFeature:
    """注册一个标准化沙盒功能包并清空旧编译缓存。

    Args:
        feature: 要注册的 ``SandboxFeature`` 子类实例。

    Returns:
        原样返回已注册的 ``feature`` 实例。
    """
    feature_registry.register(feature)
    env_tool_cache.clear()
    return feature
