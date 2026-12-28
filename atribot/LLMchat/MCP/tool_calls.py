import asyncio
import importlib
import importlib.util
import json
import os
import re
import shutil
import sys
from logging import Logger
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal, TypeAlias, TypedDict

from mcp.types import CallToolResult

from atribot.core.atri_config import atriConfig
from atribot.core.service_container import ServiceBase, container
from atribot.core.type.bot_types import atriMessageEvent
from atribot.LLMchat.MCP.mcp_tool_manager import ToolManager
from atribot.LLMchat.MCP.tool_executor import ToolExecutionEngine
from atribot.LLMchat.MCP.tool_model import FunctionTool, LocalTool
from atribot.LLMchat.MCP.tool_model import ToolSet as ToolSetModel
from atribot.LLMchat.sandbox.manager import SandboxManager

ChatScope: TypeAlias = Literal["group", "private", "both"]
PresetGroup: TypeAlias = Literal["default", "deferred"]
PresetOp: TypeAlias = Literal["add", "remove"]
ToolHandler: TypeAlias = Callable[..., Awaitable[Any]]


class MCPServerEntry(TypedDict):
    """工具预设中按 MCP 服务名整批引入工具的配置项"""

    mcp: list[str]


PresetEntry: TypeAlias = str | MCPServerEntry


class PresetDictConfig(TypedDict, total=False):
    """拆分为默认组与待发现组的预设配置"""

    default: list[PresetEntry]
    deferred: list[PresetEntry]


PresetConfigValue: TypeAlias = list[PresetEntry] | PresetDictConfig | None

# 工具匹配评分权重
SCORE_EXACT_NAME = 100      # 名称精确匹配
SCORE_NAME_PREFIX = 75      # 名称前缀匹配
SCORE_NAME_CONTAINS = 50    # 名称包含
SCORE_DESC_CONTAINS = 25    # 描述包含
SCORE_WORD_MATCH = 20       # 查询中每个词都出现在名称中（按比例）


def score_tool(name: str, description: str, query: str) -> int:
    """按名称与描述对工具进行匹配评分（大小写不敏感）

    匹配规则（分数可叠加，权重见模块常量）：
    - 名称精确匹配
    - 名称前缀匹配
    - 名称包含关键词
    - 描述包含关键词
    - 多词查询时每个词在名称中出现的比例加分

    Args:
        name: 工具名称
        description: 工具描述
        query: 搜索关键词

    Returns:
        匹配分数,0 表示不匹配
    """
    name_l = name.lower()
    desc_l = description.lower()
    q = query.lower().strip()
    if not q:
        return 0

    score = 0
    if name_l == q:
        score += SCORE_EXACT_NAME
    elif name_l.startswith(q):
        score += SCORE_NAME_PREFIX
    if q in name_l:
        score += SCORE_NAME_CONTAINS
    if q in desc_l:
        score += SCORE_DESC_CONTAINS

    words = [w for w in re.split(r"[_\-.\s]+", q) if w]
    if len(words) > 1:
        matched = sum(1 for w in words if w in name_l)
        if matched:
            score += SCORE_WORD_MATCH * matched // len(words)

    return score


class ToolRegistry:
    """本地与 MCP 工具注册表"""

    _registry: list[tuple[dict[str, Any], ToolHandler]] = []
    _tool_instances: list[FunctionTool] = []

    def __init__(self, logger: Logger) -> None:
        """初始化工具注册表

        Args:
            logger: 日志记录器
        """
        self.log: Logger = logger
        self.func_list: list[FunctionTool] = []

    def add_tool_instance(self, tool: FunctionTool) -> None:
        """直接注册一个已构造的 :class:`FunctionTool`（如 :class:`BackgroundTool` 子类实例）

        Args:
            tool: 已构造的工具对象（同名工具会被覆盖）
        """
        self.remove_func(tool.name)
        self.func_list.append(tool)
        self.log.info(
            f"添加面向对象工具实例: {tool.name} "
            f"(type={tool.__class__.__name__}, chat_scope={tool.chat_scope}, background={tool.background})"
        )

    def add_func(
        self,
        name: str,
        func_args: dict[str, Any],
        desc: str,
        handler: ToolHandler,
        concurrent: bool = False,
        background: bool = False,
        active: bool = True,
        chat_scope: ChatScope = "both",
        handler_module_path: str | None = None,
        required: list[str] | None = None,
    ) -> None:
        """添加本地函数调用工具（同名工具会被覆盖）

        Args:
            name: 函数名
            func_args: 参数 properties 字典
            desc: 函数描述
            handler: 异步处理函数
            concurrent: 是否允许并发执行
            background: 是否为后台任务
            active: 是否启用
            chat_scope: 适用会话场景，"group" / "private" / "both"
            handler_module_path: handler 所在模块路径
            required: 必填参数名列表，写入 parameters.required
        """
        self.remove_func(name)

        params: dict[str, Any] = {
            "type": "object",
            "properties": func_args,
        }
        if required:
            params["required"] = required
        tool = LocalTool(
            name=name,
            parameters=params,
            description=desc,
            handler=handler,
            concurrent=concurrent,
            background=background,
            active=active,
            chat_scope=chat_scope,
            handler_module_path=handler_module_path,
        )
        self.func_list.append(tool)
        self.log.info(f"添加本地函数调用工具: {name} (chat_scope={tool.chat_scope})")

    def _add_from_tool_json(
        self,
        tool_json: dict[str, Any],
        handler: ToolHandler,
        handler_module_path: str | None = None,
    ) -> None:
        """按标准 ``tool_json`` 字典构造并注册本地工具

        Args:
            tool_json: 工具元数据字典
            handler: 异步处理函数
            handler_module_path: handler 所在模块路径
        """
        properties = tool_json.get("properties")
        self.add_func(
            name=tool_json["name"],
            func_args={} if properties is None else properties,
            desc=tool_json["description"],
            handler=handler,
            concurrent=tool_json.get("concurrent", False),
            background=tool_json.get("background", False),
            active=tool_json.get("active", True),
            chat_scope=tool_json.get("chat_scope", "both"),
            handler_module_path=handler_module_path,
            required=tool_json.get("required"),
        )

    def remove_func(self, name: str) -> None:
        """按名称删除工具

        Args:
            name: 工具名称
        """
        for i, tool in enumerate(self.func_list):
            if tool.name == name:
                self.func_list.pop(i)
                break

    def get_func(self, name: str) -> FunctionTool | None:
        """按名称获取工具对象

        Args:
            name: 工具名称

        Returns:
            匹配的工具对象，未找到时返回 ``None``
        """
        for tool in self.func_list:
            if tool.name == name:
                return tool
        return None

    def get_mcp_tools_by_server(self, server_name: str) -> list[FunctionTool]:
        """按 MCP 服务名获取所属的全部工具

        Args:
            server_name: MCP 服务名称

        Returns:
            属于该 MCP 服务的工具列表
        """
        return [
            tool
            for tool in self.func_list
            if tool.mcp_server_name == server_name
        ]

    def empty(self) -> bool:
        """返回工具列表是否为空

        Returns:
            列表为空时返回 ``True``
        """
        return not self.func_list

    def sync_mcp_tools(
        self, tools: list[FunctionTool], server_name: str | None = None
    ) -> None:
        """同步 MCP 工具列表

        ``ToolManager`` 在单个服务变更时也会传入全量 ``_mcp_func_list``，
        因此统一保留本地工具（``mcp_server_name is None``）并替换为最新的 MCP 工具集合

        Args:
            tools: 最新的全量 MCP 工具列表
            server_name: 触发本次变更的服务名（``None`` 表示全量同步）
        """
        self.func_list = [
            tool for tool in self.func_list if tool.mcp_server_name is None
        ]
        self.func_list.extend(tools)

    def get_files_in_folder(
        self,
        folder_path: str,
        *,
        force_reload: bool = False,
    ) -> None:
        """扫描工具目录，动态加载每个子目录中的 ``__init__.py``

        每个工具子目录应导出：
        - ``tool_json`` (dict): 工具的名称、描述和参数 JSON Schema
        - ``main`` (async function): 工具处理函数
        - 或 ``tool`` (:class:`FunctionTool` 实例)

        未导出 ``main`` / ``tool_json`` 的子目录（如改用装饰器注册的工具、
        共享代码包）不会被注册，仅打印提示日志

        Args:
            folder_path: 工具根目录路径
            force_reload: 为 ``True`` 时对已在 ``sys.modules`` 中的工具模块执行热重载
        """
        abs_folder = os.path.abspath(folder_path)
        default_tools_root = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "tools")
        )
        is_builtin_tools_dir = os.path.normcase(abs_folder) == os.path.normcase(default_tools_root)

        for name in sorted(os.listdir(folder_path)):
            if name.startswith((".", "_")):
                continue
            dir_path = os.path.join(folder_path, name)
            if not os.path.isdir(dir_path):
                continue

            file_path = os.path.join(dir_path, "__init__.py")
            if not os.path.exists(file_path):
                self.log.error(f"文件夹{dir_path}中没有__init__.py文件")
                continue

            qual_mod_name = f"atribot.LLMchat.tools.{name}" if is_builtin_tools_dir else name
            registered_before = len(self._registry) + len(self._tool_instances)

            existing_mod = sys.modules.get(qual_mod_name) if is_builtin_tools_dir else None
            if (
                existing_mod is not None
                and getattr(existing_mod, "__file__", None)
                and os.path.normcase(os.path.abspath(existing_mod.__file__))
                == os.path.normcase(os.path.abspath(file_path))
            ):
                if force_reload:
                    try:
                        module = importlib.reload(existing_mod)
                    except Exception as e:
                        self.log.error(f"重载模块时发生错误：{e}")
                        continue
                else:
                    module = existing_mod
                spec_origin: str | None = getattr(module, "__file__", file_path)
            else:
                spec = importlib.util.spec_from_file_location(
                    qual_mod_name,
                    file_path,
                    submodule_search_locations=[dir_path],
                )
                if spec is None or spec.loader is None:
                    self.log.error(f"导入模块{file_path} 失败！")
                    continue

                module = importlib.util.module_from_spec(spec)
                if is_builtin_tools_dir:
                    sys.modules[qual_mod_name] = module
                try:
                    spec.loader.exec_module(module)
                except Exception as e:
                    if is_builtin_tools_dir:
                        sys.modules.pop(qual_mod_name, None)
                    self.log.error(f"加载模块时发生错误：{e}")
                    continue
                spec_origin = spec.origin

            module_dict = vars(module)
            if isinstance(module_dict.get("tool"), FunctionTool):
                self.add_tool_instance(module_dict["tool"])
                continue

            func = module_dict.get("main")
            if func is None:
                registered_after = len(self._registry) + len(self._tool_instances)
                has_self_registered = (
                    registered_after > registered_before
                    or any(
                        getattr(t, "handler_module_path", None) == qual_mod_name
                        or t.__class__.__module__ == qual_mod_name
                        for t in self._tool_instances
                    )
                    or any(getattr(fn, "__module__", None) == qual_mod_name for _, fn in self._registry)
                )
                if not has_self_registered:
                    self.log.warning(
                        f"获取模块{file_path}中的函数main 失败！\n因为不一定会通过这种方式导入所以不一定会有问题"
                    )
                continue

            tool_json = module_dict.get("tool_json")
            if tool_json is None:
                self.log.error(f"获取模块{file_path}中的函数tool_json 失败！")
                continue

            self._add_from_tool_json(tool_json, func, handler_module_path=spec_origin)

    def _load_registered_tools(self) -> None:
        """加载通过 ``@register`` / ``@register_tool`` 或 ``register_tool_instance`` 注册的工具"""
        for tool_json, func in self._registry:
            self._add_from_tool_json(tool_json, func)
        for tool in self._tool_instances:
            self.add_tool_instance(tool)

    @classmethod
    def register_tool_instance(cls, tool: FunctionTool) -> FunctionTool:
        """按工具名幂等登记面向对象工具实例（如 ``BackgroundTool`` 子类），支持热重载

        Args:
            tool: 工具实例

        Returns:
            原样返回传入的工具实例
        """
        cls._tool_instances[:] = [t for t in cls._tool_instances if t.name != tool.name]
        cls._tool_instances.append(tool)
        return tool

    @classmethod
    def _store(cls, tool_json: dict[str, Any], func: ToolHandler) -> None:
        """按工具名幂等登记装饰器工具，避免全量重载时同名条目累积

        Args:
            tool_json: 工具元数据字典
            func: 异步处理函数
        """
        name = tool_json.get("name")
        cls._registry[:] = [e for e in cls._registry if e[0].get("name") != name]
        cls._registry.append((tool_json, func))

    @classmethod
    def register(
        cls, tool_json: dict[str, Any]
    ) -> Callable[[ToolHandler], ToolHandler]:
        """工具注册装饰器（完整 dict 参数）

        Args:
            tool_json: 包含 ``name``、``description``、``properties`` 等字段的工具定义字典

        Returns:
            原样返回被装饰函数的注册装饰器
        """

        def decorator(func: ToolHandler) -> ToolHandler:
            cls._store(tool_json, func)
            return func

        return decorator

    @classmethod
    def register_tool(
        cls,
        name: str,
        description: str,
        properties: dict[str, Any] | None = None,
        concurrent: bool = False,
        background: bool = False,
        active: bool = True,
        chat_scope: ChatScope = "both",
        required: list[str] | None = None,
    ) -> Callable[[ToolHandler], ToolHandler]:
        """工具注册装饰器（关键字参数便捷版）

        Args:
            name: 工具名称，全局唯一标识
            description: 工具功能描述
            properties: 工具参数 properties 字典
            concurrent: 是否允许并发执行
            background: 是否为后台任务
            active: 是否启用
            chat_scope: 适用会话场景
            required: 必填参数名列表

        Returns:
            原样返回被装饰函数的注册装饰器
        """
        tool_json: dict[str, Any] = {
            "name": name,
            "description": description,
            "properties": properties or {},
            "concurrent": concurrent,
            "background": background,
            "active": active,
            "chat_scope": chat_scope,
        }
        if required:
            tool_json["required"] = required
        return cls.register(tool_json)


class ToolPresetManager:
    """工具预设组管理与持久化"""

    def __init__(self, logger: Logger) -> None:
        """初始化预设管理器

        Args:
            logger: 日志记录器
        """
        self.log: Logger = logger
        self.presets: dict[str, ToolSetModel] = {}
        self.deferred: dict[str, list[PresetEntry]] = {}
        """预设名 -> 待发现(deferred)配置项列表（仅 dict 型预设存在）"""
        self._raw_presets_config: dict[str, PresetConfigValue] = {}
        """最近一次加载的预设原始配置，供 MCP 工具异步就绪/重连时重新展开"""
        self._registry: ToolRegistry | None = None
        self._preset_lock = asyncio.Lock()

    @staticmethod
    def _split_preset_entries(
        entries: list[PresetEntry],
    ) -> tuple[list[str], list[str], bool]:
        """拆分预设列表中的普通工具名与 ``{"mcp": [...]}`` 中的 MCP 服务名

        Args:
            entries: 预设配置项列表

        Returns:
            ``(普通工具名列表, MCP 服务名列表, 原列表是否显式包含 mcp 字典)`` 三元组
        """
        tool_names: list[str] = []
        mcp_servers: list[str] = []
        had_mcp_dict = False
        for entry in entries:
            if type(entry) is str:
                if entry not in tool_names:
                    tool_names.append(entry)
            elif type(entry) is dict and "mcp" in entry:
                had_mcp_dict = True
                servers = entry["mcp"]
                if type(servers) is list:
                    for server in servers:
                        if type(server) is str and (cleaned := server.strip()):
                            if cleaned not in mcp_servers:
                                mcp_servers.append(cleaned)
        return tool_names, mcp_servers, had_mcp_dict

    @staticmethod
    def _compose_preset_entries(
        tool_names: list[str], mcp_servers: list[str], had_mcp_dict: bool = False
    ) -> list[PresetEntry]:
        """将普通工具名与 MCP 服务名组装回配置文件列表格式

        Args:
            tool_names: 普通工具名列表
            mcp_servers: MCP 服务名列表
            had_mcp_dict: 原配置是否包含 ``{"mcp": [...]}`` 占位字典

        Returns:
            可写回 ``config.json`` 的预设条目列表
        """
        result: list[PresetEntry] = list(tool_names)
        if mcp_servers or had_mcp_dict:
            result.append({"mcp": list(mcp_servers)})
        return result

    def resolve_entries(
        self,
        entries: list[PresetEntry],
        registry: ToolRegistry,
        *,
        warn_missing: bool = False,
    ) -> list[FunctionTool]:
        """将预设配置项列表（含工具名字符串与 ``{"mcp": [...]}``）解析为工具实例列表

        Args:
            entries: 预设配置项列表
            registry: 工具注册表
            warn_missing: 未找到工具或条目格式不支持时是否记录告警日志

        Returns:
            去重后的 ``FunctionTool`` 列表
        """
        resolved: list[FunctionTool] = []
        seen: set[str] = set()
        for entry in entries:
            if type(entry) is str:
                func_tool = registry.get_func(entry)
                if func_tool is not None:
                    if func_tool.name not in seen:
                        resolved.append(func_tool)
                        seen.add(func_tool.name)
                elif warn_missing:
                    self.log.warning(f"工具 '{entry}' 未在注册表中找到，跳过")
            elif type(entry) is dict and type(entry.get("mcp")) is list:
                for server_name in entry["mcp"]:
                    if type(server_name) is str and (cleaned := server_name.strip()):
                        for mcp_tool in registry.get_mcp_tools_by_server(cleaned):
                            if mcp_tool.name not in seen:
                                resolved.append(mcp_tool)
                                seen.add(mcp_tool.name)
            elif warn_missing:
                self.log.warning(f"不支持的工具预设条目 '{entry!r}'，跳过")
        return resolved

    def register_preset(self, preset_name: str, toolset: ToolSetModel) -> None:
        """注册一个工具预设组

        Args:
            preset_name: 预设组名称
            toolset: 工具集合实例
        """
        toolset.name = preset_name
        self.presets[preset_name] = toolset
        self.log.info(f"注册工具预设 '{preset_name}': {toolset.names()}")

    def remove_preset(self, preset_name: str) -> None:
        """删除一个工具预设组

        Args:
            preset_name: 预设组名称
        """
        self.presets.pop(preset_name, None)

    def refresh_loaded_presets(self) -> None:
        """在 MCP 工具异步同步后按原始预设配置重新展开预设组"""
        if self._registry is None or not self._raw_presets_config:
            return
        self.presets.clear()
        self.load_presets_from_config(self._raw_presets_config, self._registry)

    def load_presets_from_config(
        self, presets_config: dict[str, Any], registry: ToolRegistry
    ) -> None:
        """从配置字典批量加载预设组

        兼容三种配置形式：
        - 列表：``{"group_chat": ["tool_a", {"mcp": ["fetch"]}]}`` → 全部作为默认启用工具
        - 字典：``{"group_chat": {"default": [...], "deferred": [...]}}`` → 默认启用与待发现两组
        - ``None``：``{"group_chat": None}`` → 不限制，注册当前全部已加载工具

        Args:
            presets_config: ``config.tool_presets`` 配置字典
            registry: 工具注册表，用于将工具名与 MCP 服务名解析为工具实例
        """
        self._registry = registry
        self._raw_presets_config = dict(presets_config)
        self.deferred = {}
        for name, value in presets_config.items():
            if value is None:
                toolset = ToolSetModel()
                for func_tool in registry.func_list:
                    toolset.add_tool(func_tool)
                self.register_preset(name, toolset)
                self.log.info(f"工具预设 '{name}' 为 null,已注册全部 {len(toolset)} 个已加载工具")
                continue
            if type(value) is list:
                default_entries: list[PresetEntry] = value
            elif hasattr(value, "get"):
                default_raw = value.get("default", [])
                deferred_raw = value.get("deferred", [])
                if type(default_raw) is not list or type(deferred_raw) is not list:
                    self.log.warning(f"工具预设 '{name}' 的 default/deferred 内容不是列表，将被跳过")
                    continue
                default_entries = default_raw
                self.deferred[name] = list(deferred_raw)
            else:
                self.log.warning(f"工具预设 '{name}' 的内容不是列表或字典，将被跳过")
                continue

            toolset = ToolSetModel()
            for func_tool in self.resolve_entries(default_entries, registry, warn_missing=True):
                toolset.add_tool(func_tool)
            self.register_preset(name, toolset)
        self.log.info(f"工具预设共加载 {len(self.presets)} 个")

    async def modify_preset_tools(
        self,
        preset_name: str,
        op: PresetOp,
        tools: list[str],
        group: PresetGroup = "default",
    ) -> None:
        """修改工具预设内的工具（增/删），并持久化到 ``config.json``

        Args:
            preset_name: 预设组名称（不可新建）
            op: ``"add"`` 添加工具（自动去重），``"remove"`` 移除工具
            tools: 要操作的工具名称列表
            group: ``"default"`` 默认启用组；``"deferred"`` 待发现组
                两组互斥：把工具加入任一组时会自动从另一组移除

        Raises:
            ValueError: 预设名称不存在、操作类型/分组不支持，或配置文件中找不到预设信息
            RuntimeError: ``ToolPresetManager`` 未绑定 ``ToolRegistry``
        """
        if self._registry is None:
            raise RuntimeError("ToolPresetManager 未绑定 ToolRegistry，请先调用 load_presets_from_config")
        if group not in ("default", "deferred"):
            raise ValueError(f"不支持的预设分组: {group}")
        if op not in ("add", "remove"):
            raise ValueError(f"不支持的操作类型: {op}")

        async with self._preset_lock:
            if preset_name not in self.presets:
                raise ValueError(f"预设 '{preset_name}' 不存在，禁止非法创建预设")

            config_path: Path = container.get("config").config_file_path
            with open(config_path, "r", encoding="utf-8") as f:
                data: dict[str, Any] = json.load(f)

            if "tool_presets" not in data or preset_name not in data["tool_presets"]:
                raise ValueError(f"config.json 中找不到预设 '{preset_name}'")

            raw_preset = data["tool_presets"][preset_name]
            is_dict_preset = type(raw_preset) is dict or preset_name in self.deferred or group == "deferred"
            if type(raw_preset) is dict:
                raw_def = list(raw_preset.get("default", []))
                raw_deferred = list(raw_preset.get("deferred", []))
            elif type(raw_preset) is list:
                raw_def = list(raw_preset)
                raw_deferred = list(self.deferred.get(preset_name, []))
            else:
                raw_def = self.presets[preset_name].names()
                raw_deferred = []

            def_names, def_mcp, had_def_mcp = self._split_preset_entries(raw_def)
            deferred_names, deferred_mcp, had_deferred_mcp = self._split_preset_entries(raw_deferred)

            target_names, other_names = (
                (deferred_names, def_names) if group == "deferred" else (def_names, deferred_names)
            )
            if op == "add":
                for tool_name in tools:
                    if group == "default" and self._registry.get_func(tool_name) is None:
                        self.log.warning(f"工具 '{tool_name}' 未在注册表中找到，无法添加")
                    elif tool_name not in target_names:
                        target_names.append(tool_name)
                    if tool_name in other_names:
                        other_names.remove(tool_name)
            else:
                for tool_name in tools:
                    if tool_name in target_names:
                        target_names.remove(tool_name)

            new_def_entries = self._compose_preset_entries(def_names, def_mcp, had_def_mcp)
            new_deferred_entries = self._compose_preset_entries(
                deferred_names, deferred_mcp, had_deferred_mcp
            )

            new_raw_value: PresetConfigValue
            if is_dict_preset:
                new_raw_value = {
                    "default": new_def_entries,
                    "deferred": new_deferred_entries,
                }
                self.deferred[preset_name] = list(new_deferred_entries)
            else:
                new_raw_value = new_def_entries

            data["tool_presets"][preset_name] = new_raw_value
            self._raw_presets_config[preset_name] = new_raw_value

            toolset = ToolSetModel(name=preset_name)
            for func_tool in self.resolve_entries(new_def_entries, self._registry):
                toolset.add_tool(func_tool)
            self.presets[preset_name] = toolset

            if config_path.exists():
                shutil.copy2(config_path, config_path.with_suffix(config_path.suffix + ".bak"))
            with open(config_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=4)

            self.log.info(
                f"预设 '{preset_name}' 成功执行 {op} 操作（{group} 组），"
                f"当前默认: {toolset.names()}，待发现: {self.deferred.get(preset_name, [])}"
            )

    def get_preset(self, preset_name: str) -> ToolSetModel | None:
        """获取预设对应的工具集合

        Args:
            preset_name: 预设名称

        Returns:
            工具集合，若预设不存在则返回 ``None``
        """
        return self.presets.get(preset_name)

    def resolve_toolset(
        self,
        full_toolset: ToolSetModel,
        names: list[str] | None = None,
        preset: str | None = None,
        chat_type: str | None = None,
    ) -> ToolSetModel:
        """解析工具集合：``preset`` 优先于 ``names``，均未指定时返回全量集合

        Args:
            full_toolset: 全量工具集合（用于按 ``names`` 筛选）
            names: 工具名称列表
            preset: 预设名称
            chat_type: 会话场景（"group" / "private"），指定后剔除不适用该场景的工具

        Returns:
            解析后的工具集合
        """
        if preset is not None:
            if (toolset := self.presets.get(preset)) is None:
                self.log.warning(f"工具预设 '{preset}' 不存在，将返回空工具集合")
                return ToolSetModel()
            resolved = toolset
        elif names is not None:
            resolved = full_toolset.filter_by_names(names)
        else:
            resolved = full_toolset

        if chat_type is not None:
            resolved = resolved.filter_by_chat_scope(chat_type)
        return resolved


class ToolSchemaCache:
    """工具 Schema 格式化与多协议缓存（OpenAI / Anthropic / Google GenAI）"""

    def __init__(self, logger: Logger) -> None:
        """初始化 Schema 缓存器

        Args:
            logger: 日志记录器
        """
        self.log: Logger = logger
        self._openai_cache: tuple[list[dict[str, Any]], list[dict[str, Any]]] | None = None
        self._anthropic_cache: list[dict[str, Any]] | None = None
        self._google_cache: dict[str, Any] | None = None

    def build_tool_description_cache(self, func_list: list[FunctionTool]) -> None:
        """基于给定的工具列表构建三种 API 格式的 Schema 缓存

        Args:
            func_list: 已注册的工具对象列表（自动跳过 ``active=False`` 的工具）
        """
        active_set = ToolSetModel(tools=[tool for tool in func_list if tool.active])
        self._openai_cache = (
            active_set.openai_schema(omit_empty_parameter_field=False),
            active_set.openai_schema(omit_empty_parameter_field=True),
        )
        self._anthropic_cache = active_set.anthropic_schema()
        # Google 缓存需要保留多类型列表与 nullable 标记（区别于 ToolSet.google_schema 的单类型回退）
        self._google_cache = self._format_google(active_set.tools)
        self.log.info("已缓存所有激活的 MCP 和本地工具描述")

    @staticmethod
    def _format_google(func_list: list[FunctionTool]) -> dict[str, Any]:
        """将激活工具列表转换为 Google GenAI API 声明格式

        Args:
            func_list: 已过滤为 ``active=True`` 的工具列表

        Returns:
            包含 ``function_declarations`` 键的声明字典（无工具时为空字典）
        """
        supported_types = {
            "string", "number", "integer", "boolean", "array", "object", "null",
        }
        supported_formats: dict[str, set[str]] = {
            "string": {"enum", "date-time"},
            "integer": {"int32", "int64"},
            "number": {"float", "double"},
        }
        copied_fields = (
            "title", "description", "enum", "minimum", "maximum",
            "maxItems", "minItems", "nullable", "required",
        )

        def convert_schema(schema: dict[str, Any]) -> dict[str, Any]:
            if "anyOf" in schema:
                return {"anyOf": [convert_schema(s) for s in schema["anyOf"]]}

            result: dict[str, Any] = {}
            schema_type = schema.get("type")
            if type(schema_type) is list:
                supported = [t for t in schema_type if t in supported_types]
                if "null" in supported:
                    result["nullable"] = True
                    supported = [t for t in supported if t != "null"]
                result["type"] = (
                    supported[0] if len(supported) == 1 else (supported or "null")
                )
            elif type(schema_type) is str and schema_type in supported_types:
                result["type"] = schema_type
                fmt = schema.get("format")
                if fmt in supported_formats.get(schema_type, set()):
                    result["format"] = fmt
            else:
                result["type"] = "null"

            for key in copied_fields:
                if key in schema:
                    result[key] = schema[key]

            if "properties" in schema:
                properties: dict[str, Any] = {}
                for key, value in schema["properties"].items():
                    prop_value = convert_schema(value)
                    prop_value.pop("default", None)
                    properties[key] = prop_value
                if properties:
                    result["properties"] = properties

            if "items" in schema:
                result["items"] = convert_schema(schema["items"])

            return result

        tools = [
            {
                "name": f.name,
                "description": f.description,
                "parameters": convert_schema(f.parameters),
            }
            for f in func_list
        ]
        return {"function_declarations": tools} if tools else {}

    @staticmethod
    def _filter_by_toolset(
        toolset: ToolSetModel,
        cache_map: dict[str, dict[str, Any]],
        bundle_selector: Callable[[Any], dict[str, dict[str, Any]]],
    ) -> list[dict[str, Any]]:
        from atribot.LLMchat.tools.sandbox_tools.feature_base import (
            BoundEnvTool,
            env_tool_cache,
        )

        result: list[dict[str, Any]] = []
        for tool in toolset:
            if not tool.active:
                continue
            if isinstance(tool, BoundEnvTool):
                src = bundle_selector(env_tool_cache.get_bundle(tool.descriptor))
                if item := src.get(tool.name):
                    result.append(item)
            elif item := cache_map.get(tool.name):
                result.append(item)
        return result

    def get_openai(
        self,
        omit_empty_parameter_field: bool = False,
        toolset: ToolSetModel | None = None,
    ) -> list[dict[str, Any]]:
        """获取 OpenAI 格式工具描述，可按 ``ToolSet`` 过滤

        Args:
            omit_empty_parameter_field: 无属性参数时是否省略 ``parameters`` 字段
            toolset: 工具集合，为 ``None`` 时返回全量激活缓存

        Returns:
            OpenAI 函数调用格式的工具描述列表
        """
        if self._openai_cache is None:
            return []
        cache_list = (
            self._openai_cache[1] if omit_empty_parameter_field else self._openai_cache[0]
        )
        if toolset is None:
            return cache_list
        return self._filter_by_toolset(
            toolset,
            {t["function"]["name"]: t for t in cache_list},
            lambda b: b.openai_compact if omit_empty_parameter_field else b.openai_full,
        )

    def get_anthropic(
        self, toolset: ToolSetModel | None = None
    ) -> list[dict[str, Any]]:
        """获取 Anthropic 格式工具描述，可按 ``ToolSet`` 过滤

        Args:
            toolset: 工具集合，为 ``None`` 时返回全量激活缓存

        Returns:
            Anthropic 格式的工具描述列表
        """
        if self._anthropic_cache is None:
            return []
        if toolset is None:
            return self._anthropic_cache
        return self._filter_by_toolset(
            toolset,
            {t["name"]: t for t in self._anthropic_cache},
            lambda b: b.anthropic_map,
        )

    def get_google(self, toolset: ToolSetModel | None = None) -> dict[str, Any]:
        """获取 Google GenAI 格式工具描述，可按 ``ToolSet`` 过滤

        Args:
            toolset: 工具集合，为 ``None`` 时返回全量激活缓存

        Returns:
            Google GenAI 格式的声明字典
        """
        if self._google_cache is None:
            return {}
        if toolset is None:
            return self._google_cache
        filtered = self._filter_by_toolset(
            toolset,
            {t["name"]: t for t in self._google_cache.get("function_declarations", ())},
            lambda b: b.google_map,
        )
        return {"function_declarations": filtered} if filtered else {}


class ToolCalls(ServiceBase):
    """工具调用服务门面:聚合工具注册表、预设管理、Schema 缓存与执行引擎"""

    _tool_manager: ToolManager | None = None

    @classmethod
    def factory(cls, config: atriConfig) -> ToolCalls:
        """由依赖注入容器构造 ``ToolCalls`` 服务实例并绑定配置热更新回调

        Args:
            config: 全局配置对象

        Returns:
            初始化完成的 ``ToolCalls`` 实例
        """
        instance = cls(config.file_path.tool_calls)
        instance.load_presets_from_config(config.tool_presets, _notify=False)
        config.on_change("tool_presets", instance._on_presets_config_changed)
        return instance

    def __init__(self, tool_path: Path) -> None:
        """初始化工具调用服务，扫描本地工具、同步 MCP 工具并构建 Schema 缓存

        Args:
            tool_path: 本地工具根目录
        """
        self.log: Logger = container.get_by_type(Logger).getChild("ToolCalls")
        self._tool_manager: ToolManager | None = container.get("MCP")

        self._registry = ToolRegistry(self.log)
        self._preset_manager = ToolPresetManager(self.log)
        self._schema_cache = ToolSchemaCache(self.log)
        self._executor = ToolExecutionEngine(self.log)
        self._deferred_prompt_cache: dict[tuple[Any, ...], str] = {}
        self._env_toolset_cache: dict[tuple[Any, ...], ToolSetModel] = {}
        self._change_listeners: list[Callable[[], None]] = []
        self._tool_path: Path = tool_path

        self._registry.get_files_in_folder(str(tool_path))
        self._registry._load_registered_tools()
        self._load_sandbox_tools()

        mcp_tools = self._tool_manager.get_mcp_func_tools()
        if mcp_tools:
            self._registry.sync_mcp_tools(mcp_tools, server_name=None)

        self._schema_cache.build_tool_description_cache(self._registry.func_list)
        self._tool_manager.set_on_tools_changed(self._on_mcp_tools_changed)
        self._bind_sandbox_manager_events()

    def _bind_sandbox_manager_events(self) -> None:
        """订阅 SandboxManager 的环境描述符与全局激活环境变更事件，按需精准失效缓存"""
        container.get_by_type(SandboxManager).on_env_changed(self._on_sandbox_env_changed)

    def _on_sandbox_env_changed(self, env_id: str | None) -> None:
        """当某个环境配置/探测信息或路由绑定变化时，精准清理缓存并刷新默认注册表快照"""
        from atribot.LLMchat.tools.sandbox_tools.feature_base import env_tool_cache

        env_tool_cache.clear(env_id)
        if env_id is None:
            self._deferred_prompt_cache.clear()
            self._env_toolset_cache.clear()
        else:
            for k in [k for k in self._deferred_prompt_cache if k[0].env_id == env_id]:
                self._deferred_prompt_cache.pop(k, None)
            for k in [k for k in self._env_toolset_cache if k[0].env_id == env_id]:
                self._env_toolset_cache.pop(k, None)

        self._load_sandbox_tools()
        self._preset_manager.refresh_loaded_presets()
        self._invalidate_and_notify(rebuild_schema=True)

    @classmethod
    def register_tool_instance(cls, tool: FunctionTool) -> FunctionTool:
        """登记一个面向对象工具实例（如继承 ``BackgroundTool`` 的工具）

        Args:
            tool: 工具实例

        Returns:
            原样返回该工具实例
        """
        return ToolRegistry.register_tool_instance(tool)

    @classmethod
    def register(
        cls, tool_json: dict[str, Any]
    ) -> Callable[[ToolHandler], ToolHandler]:
        """工具注册装饰器（完整 dict 参数）

        Args:
            tool_json: 工具定义字典

        Returns:
            工具注册装饰器
        """
        return ToolRegistry.register(tool_json)

    @classmethod
    def register_tool(
        cls,
        name: str,
        description: str,
        properties: dict[str, Any] | None = None,
        concurrent: bool = False,
        background: bool = False,
        active: bool = True,
        chat_scope: ChatScope = "both",
        required: list[str] | None = None,
    ) -> Callable[[ToolHandler], ToolHandler]:
        """工具注册装饰器（便捷版）

        Args:
            name: 工具名称，全局唯一标识
            description: 工具功能描述，供 LLM 理解工具用途
            properties: 工具参数 properties 字典，默认为 ``None``
            concurrent: 是否允许并发执行，默认为 ``False``
            background: 是否为后台任务，默认为 ``False``
            active: 是否启用，默认为 ``True``
            chat_scope: 适用会话场景，默认为 ``"both"``
            required: 必填参数名列表，默认为 ``None``

        Returns:
            工具注册装饰器
        """
        return ToolRegistry.register_tool(
            name,
            description,
            properties,
            concurrent=concurrent,
            background=background,
            active=active,
            chat_scope=chat_scope,
            required=required,
        )

    async def calls(
        self,
        tool_name: str,
        arguments_str: str,
        message_data: atriMessageEvent | None,
    ) -> CallToolResult | Any:
        """按工具名与 JSON 参数字符串执行工具

        Args:
            tool_name: 工具名
            arguments_str: JSON 字符串参数
            message_data: 聊天消息事件上下文（面板独立测试时可为 ``None``）

        Returns:
            工具执行结果

        Raises:
            Exception: 工具未找到或执行异常
        """
        func_tool = self._registry.get_func(tool_name)
        if func_tool is None:
            raise Exception(f"Request function {tool_name} not found.")
        args: dict[str, Any] = json.loads(arguments_str)
        return await func_tool.execute(message_data=message_data, **args)

    def on_tools_changed(self, callback: Callable[[], None]) -> Callable[[], None]:
        """订阅工具或预设变更事件

        当本地工具重载、MCP 工具同步、预设重载或预设工具增删时触发回调

        Args:
            callback: 无参同步回调函数

        Returns:
            取消订阅函数
        """
        if callback not in self._change_listeners:
            self._change_listeners.append(callback)

        def _unsubscribe() -> None:
            if callback in self._change_listeners:
                self._change_listeners.remove(callback)

        return _unsubscribe

    def _notify_tools_changed(self) -> None:
        """通知所有已注册的工具变更订阅者（单个回调异常仅记日志）"""
        for callback in list(self._change_listeners):
            try:
                callback()
            except Exception as e:
                self.log.error(f"工具变更回调执行失败 ({callback!r}): {e}", exc_info=True)

    def _invalidate_and_notify(self, *, rebuild_schema: bool = False) -> None:
        """统一清理待发现提示词与按环境派生的工具集缓存（可选重建 Schema 缓存）并通知订阅者"""
        if rebuild_schema:
            self._schema_cache.build_tool_description_cache(self._registry.func_list)
        self._deferred_prompt_cache.clear()
        self._env_toolset_cache.clear()
        self._notify_tools_changed()

    async def _on_mcp_tools_changed(
        self, server_name: str | None, mcp_func_list: list[FunctionTool]
    ) -> None:
        """当 ``ToolManager`` 中 MCP 工具发生变更时同步注册表、预设与缓存

        Args:
            server_name: 变更的 MCP 服务名，``None`` 表示全量同步
            mcp_func_list: 最新 MCP 工具列表
        """
        self._registry.sync_mcp_tools(mcp_func_list, server_name=server_name)
        self._preset_manager.refresh_loaded_presets()
        self._invalidate_and_notify(rebuild_schema=True)
        self.log.info(
            f"MCP 工具已同步 (server={server_name}, total={len(self._registry.func_list)})"
        )

    def _build_full_toolset(self) -> ToolSetModel:
        """从当前注册表构建全量工具集合

        Returns:
            包含当前全部已注册工具的 ``ToolSet``
        """
        toolset = ToolSetModel()
        for func_tool in self._registry.func_list:
            toolset.add_tool(func_tool)
        return toolset

    @staticmethod
    def _rebind_tools_for_env(
        tools: Any,
        env_id: str | None = None,
    ) -> list[FunctionTool]:
        """将工具序列中的沙盒工具替换为目标 ``EnvDescriptor`` 编译缓存中的激活 ``BoundEnvTool``"""
        from atribot.LLMchat.tools.sandbox_tools import runtime as sb_runtime
        from atribot.LLMchat.tools.sandbox_tools.feature_base import (
            BoundEnvTool,
            env_tool_cache,
            feature_registry,
        )

        has_runtime_sb = container.exists("SandboxManager") or (sb_runtime.get_sandbox(env_id) is not None)
        bundle = env_tool_cache.get_bundle(sb_runtime.get_descriptor(env_id)) if has_runtime_sb else None
        sandbox_names = set(feature_registry.all_known_tool_names())

        out: list[FunctionTool] = []
        for tool in tools:
            if isinstance(tool, BoundEnvTool) or (has_runtime_sb and tool.name in sandbox_names):
                if bundle is not None:
                    bound = bundle.tools.get(tool.name)
                    if bound is not None and bound.active:
                        out.append(bound)
            elif tool.active:
                out.append(tool)
        return out

    def _rebind_toolset_for_env(
        self,
        base_toolset: ToolSetModel,
        env_id: str | None = None,
    ) -> ToolSetModel:
        """将工具集合中的沙盒工具替换为目标 ``EnvDescriptor`` 编译缓存中的 ``BoundEnvTool``"""
        out = ToolSetModel(name=base_toolset.name)
        for tool in self._rebind_tools_for_env(base_toolset, env_id=env_id):
            out.add_tool(tool)
        return out

    def resolve_toolset(
        self,
        full_toolset: ToolSetModel | None = None,
        names: list[str] | None = None,
        preset: str | None = None,
        chat_type: str | None = None,
        *,
        env_id: str | None = None,
    ) -> ToolSetModel:
        """解析工具集合（按 ``env_id`` 绑定对应环境的 ``EnvDescriptor`` 编译缓存产物）

        仅传入 ``preset`` + ``chat_type`` 的高频路径会命中 L2 ``(EnvDescriptor, preset, chat_type)`` 缓存

        Args:
            full_toolset: 可选的基础全量工具集，为 ``None`` 时从当前注册表构建
            names: 显式筛选的工具名列表
            preset: 工具预设组名称
            chat_type: 会话场景过滤（``"group"`` 或 ``"private"``）
            env_id: 目标环境标识，为 ``None`` 时使用当前全局激活环境

        Returns:
            已完成预设筛选与沙盒环境绑定的 ``ToolSet``
        """
        from atribot.LLMchat.tools.sandbox_tools import runtime as sb_runtime

        # 仅 preset + chat_type 的高频路径走 L2 (EnvDescriptor, preset, chat_type) 缓存
        if full_toolset is None and names is None and preset is not None:
            desc = sb_runtime.get_descriptor(env_id)
            cache_key = (desc, preset, chat_type or "all")
            cached = self._env_toolset_cache.get(cache_key)
            if cached is not None:
                return cached
            raw = self._preset_manager.resolve_toolset(
                self._build_full_toolset(), None, preset, chat_type
            )
            rebound = self._rebind_toolset_for_env(raw, env_id=desc.env_id if desc.available else env_id)
            self._env_toolset_cache[cache_key] = rebound
            return rebound

        if full_toolset is None:
            full_toolset = self._build_full_toolset()
        resolved = self._preset_manager.resolve_toolset(full_toolset, names, preset, chat_type)
        return self._rebind_toolset_for_env(resolved, env_id=env_id)

    def get_openai(
        self,
        toolset: ToolSetModel | None = None,
        omit_empty_parameter_field: bool = False,
    ) -> list[dict[str, Any]]:
        """获取 OpenAI 格式工具描述，可按 ``ToolSet`` 过滤

        Args:
            toolset: 工具集合，为 ``None`` 时返回全量缓存
            omit_empty_parameter_field: 是否省略空参数工具的 ``parameters`` 字段

        Returns:
            OpenAI 格式工具描述列表
        """
        return self._schema_cache.get_openai(
            omit_empty_parameter_field, toolset=toolset
        )

    def get_func_desc_openai_style(
        self,
        omit_empty_parameter_field: bool = False,
        names: list[str] | None = None,
        preset: str | None = None,
        chat_type: str | None = None,
    ) -> list[dict[str, Any]]:
        """获取 OpenAI 格式工具描述，支持按 ``preset`` 或 ``names`` 过滤

        Args:
            omit_empty_parameter_field: 是否省略空参数工具的 ``parameters`` 字段
            names: 工具名称列表
            preset: 预设名称
            chat_type: 会话场景（"group" / "private"）

        Returns:
            OpenAI 格式工具描述列表
        """
        resolved = self.resolve_toolset(names=names, preset=preset, chat_type=chat_type)
        return self._schema_cache.get_openai(omit_empty_parameter_field, toolset=resolved)

    def get_func_desc_anthropic_style(
        self,
        names: list[str] | None = None,
        preset: str | None = None,
        chat_type: str | None = None,
    ) -> list[dict[str, Any]]:
        """获取 Anthropic 格式工具描述，支持按 ``preset`` 或 ``names`` 过滤

        Args:
            names: 工具名称列表
            preset: 预设名称
            chat_type: 会话场景（"group" / "private"）

        Returns:
            Anthropic 格式工具描述列表
        """
        resolved = self.resolve_toolset(names=names, preset=preset, chat_type=chat_type)
        return self._schema_cache.get_anthropic(toolset=resolved)

    def get_func_desc_google_genai_style(
        self,
        names: list[str] | None = None,
        preset: str | None = None,
        chat_type: str | None = None,
    ) -> dict[str, Any]:
        """获取 Google GenAI 格式工具描述，支持按 ``preset`` 或 ``names`` 过滤

        Args:
            names: 工具名称列表
            preset: 预设名称
            chat_type: 会话场景（"group" / "private"）

        Returns:
            Google GenAI 格式工具描述字典
        """
        resolved = self.resolve_toolset(names=names, preset=preset, chat_type=chat_type)
        return self._schema_cache.get_google(toolset=resolved)

    def get_deferred_tools(
        self,
        preset_name: str,
        chat_type: str | None = None,
        *,
        env_id: str | None = None,
    ) -> list[FunctionTool]:
        """返回指定预设在目标环境（默认全局 ``active`` 环境）下的待发现工具列表

        Args:
            preset_name: 工具预设组名称
            chat_type: 会话场景过滤（``"group"`` / ``"private"``）
            env_id: 目标环境标识

        Returns:
            在该环境与会话场景下可被发现激活的 ``FunctionTool`` 列表
        """
        entries = self._preset_manager.deferred.get(preset_name, [])
        raw_tools = self._preset_manager.resolve_entries(entries, self._registry)
        tools = self._rebind_tools_for_env(raw_tools, env_id=env_id)
        if chat_type is not None:
            tools = [t for t in tools if t.chat_scope in ("both", chat_type)]
        return tools

    def enable_deferred_tools(
        self,
        query: str,
        limit: int,
        target_toolset: ToolSetModel,
        preset_name: str = "",
        chat_type: str | None = None,
        *,
        env_id: str | None = None,
    ) -> list[FunctionTool]:
        """搜索待发现工具并将目标环境绑定的命中项原地加入本轮工具集合

        Args:
            query: 搜索关键词或自然语言查询
            limit: 本次最多启用的工具数量上限
            target_toolset: 当前对话轮次持有的独立 ``ToolSet`` 副本
            preset_name: 所属预设组名称（为空时在全量可用工具中检索）
            chat_type: 会话场景过滤（``"group"`` / ``"private"``）
            env_id: 目标环境标识

        Returns:
            本次匹配成功并新加入 ``target_toolset`` 的工具列表
        """
        if preset_name:
            deferred_tools = self.get_deferred_tools(preset_name, chat_type, env_id=env_id)
        else:
            rebound_full = self._rebind_toolset_for_env(self._build_full_toolset(), env_id=env_id)
            deferred_tools = [t for t in rebound_full if t.active]
            if chat_type is not None:
                deferred_tools = [
                    t for t in deferred_tools if t.chat_scope in ("both", chat_type)
                ]

        current_names = set(target_toolset.names())
        candidates = [t for t in deferred_tools if t.name not in current_names]

        scored = sorted(
            ((score_tool(t.name, t.description, query), t) for t in candidates),
            key=lambda item: -item[0],
        )
        matched = [t for score, t in scored if score > 0][:limit]

        for t in matched:
            target_toolset.add_tool(t)
        return matched

    def get_deferred_tools_prompt(
        self,
        preset_name: str,
        chat_type: str | None = None,
        *,
        env_id: str | None = None,
    ) -> str:
        """基于 ``(EnvDescriptor, preset_name, chat_type)`` 构建并缓存待发现工具提示词段落

        Args:
            preset_name: 工具预设组名称
            chat_type: 会话场景过滤（``"group"`` / ``"private"``）
            env_id: 目标环境标识

        Returns:
            注入 system 提示词的 ``<待发现执行工具>`` 文本块；无待发现工具时返回空串
        """
        from atribot.LLMchat.tools.sandbox_tools import runtime as sb_runtime

        desc = sb_runtime.get_descriptor(env_id)
        cache_key = (desc, preset_name, chat_type or "all")
        if cache_key in self._deferred_prompt_cache:
            return self._deferred_prompt_cache[cache_key]

        deferred = self.get_deferred_tools(preset_name, chat_type, env_id=env_id)
        if not deferred:
            text = ""
        else:
            lines = [
                "<待发现执行工具>",
                "以下工具当前未直接暴露给你，但可以通过 tool_search 工具发现并在后续轮次中使用：",
                *(f"{i + 1}. {t.name}: {t.description}" for i, t in enumerate(deferred)),
                "",
                "如需其中某个工具，请先调用 tool_searchtool_search 只负责发现工具，不直接执行",
                "</待发现执行工具>",
            ]
            text = "\n".join(lines)

        self._deferred_prompt_cache[cache_key] = text
        return text

    def build_tool_description_cache(self) -> None:
        """重建工具描述缓存并通知订阅者"""
        self._invalidate_and_notify(rebuild_schema=True)

    def _load_sandbox_tools(self) -> None:
        """将所有已注册 SandboxFeature 在当前默认 active 环境下的 BoundEnvTool 同步进全局注册表

        注意：全局注册表中的副本设 ``bound_env_id=None``，若通过 ``calls()`` 等入口直接调用，
        会在 ``BoundEnvTool.execute`` 内根据 ``message_data`` 动态路由环境；
        而对话轮次通过 ``resolve_toolset(..., env_id=...)`` 拿到的是绑定了具体 ``env_id`` 的缓存实例
        """
        import atribot.LLMchat.tools.sandbox_tools.builtin_features as _bf  # noqa: F401
        from atribot.LLMchat.tools.sandbox_tools import runtime as sb_runtime
        from atribot.LLMchat.tools.sandbox_tools.feature_base import env_tool_cache

        active_desc = sb_runtime.get_descriptor(None)
        unbound_bundle = env_tool_cache.get_bundle(active_desc, bind_env_id=False)
        for name, bound_tool in unbound_bundle.tools.items():
            self._registry.remove_func(name)
            self._registry.func_list.append(bound_tool)
            self.log.info(
                f"同步环境功能包工具: {name} (env={active_desc.env_id}, active={bound_tool.active})"
            )

    def reload_local_tools(self) -> list[str]:
        """全量重载本地工具（保留已连接的 MCP 工具）

        移除全部本地工具后重新扫描工具目录、重跑装饰器注册与沙盒工具注册，
        再按当前配置重新解析预设、重建 Schema 缓存并通知订阅者

        Returns:
            本次重载后的本地工具名列表
        """
        self._registry.func_list = [
            t for t in self._registry.func_list if t.mcp_server_name is not None
        ]

        self._registry.get_files_in_folder(str(self._tool_path), force_reload=True)
        self._registry._load_registered_tools()
        self._load_sandbox_tools()

        config: atriConfig = container.get("config")
        self.load_presets_from_config(config.tool_presets, _notify=False)
        self._invalidate_and_notify(rebuild_schema=True)

        return [
            t.name for t in self._registry.func_list if t.mcp_server_name is None
        ]

    def register_preset(self, preset_name: str, toolset: ToolSetModel) -> None:
        """注册一个工具预设组并刷新缓存

        Args:
            preset_name: 预设名称
            toolset: 工具集合实例
        """
        self._preset_manager.register_preset(preset_name, toolset)
        self._invalidate_and_notify()

    def remove_preset(self, preset_name: str) -> None:
        """删除一个工具预设组并刷新缓存

        Args:
            preset_name: 预设名称
        """
        self._preset_manager.remove_preset(preset_name)
        self._invalidate_and_notify()

    def load_presets_from_config(
        self, presets_config: dict[str, Any], *, _notify: bool = True
    ) -> None:
        """从配置字典批量加载预设组（先清空旧预设与按环境缓存，并按需拉起引用的 MCP 服务）

        Args:
            presets_config: 预设配置字典
            _notify: 是否触发工具变更通知回调
        """
        mcp_servers = ToolManager.collect_preset_mcp_servers(presets_config)
        if mcp_servers and self._tool_manager is not None:
            self._tool_manager.ensure_servers_started(mcp_servers)
        self._preset_manager.presets.clear()
        self._preset_manager.load_presets_from_config(presets_config, self._registry)
        self._deferred_prompt_cache.clear()
        self._env_toolset_cache.clear()
        if _notify:
            self._notify_tools_changed()

    def _on_presets_config_changed(self, presets_config: dict[str, Any] | None) -> None:
        """响应 ``tool_presets`` 配置段热更新回调

        Args:
            presets_config: 更新后的预设配置字典
        """
        self.load_presets_from_config(presets_config or {})

    async def modify_preset_tools(
        self,
        preset_name: str,
        op: PresetOp,
        tools: list[str],
        group: PresetGroup = "default",
    ) -> None:
        """修改工具预设内的工具（增/删），并持久化到 ``config.json``

        Args:
            preset_name: 预设组名称
            op: 操作类型（``"add"`` 或 ``"remove"``）
            tools: 工具名列表
            group: 目标分组（``"default"`` 或 ``"deferred"``），两组互斥
        """
        await self._preset_manager.modify_preset_tools(preset_name, op, tools, group=group)
        self._invalidate_and_notify(rebuild_schema=True)

    @property
    def presets(self) -> dict[str, ToolSetModel]:
        """获取所有已注册的工具预设字典"""
        return self._preset_manager.presets

    def get_preset_deferred_names(self, preset_name: str) -> list[str]:
        """获取预设待发现（deferred）组展开后的工具名称列表

        Args:
            preset_name: 预设名称

        Returns:
            展开后的工具名列表（含尚未加载的普通工具名字符串）；未配置时返回空列表
        """
        entries = self._preset_manager.deferred.get(preset_name, [])
        if not entries:
            return []
        resolved = [
            t.name
            for t in self._preset_manager.resolve_entries(entries, self._registry)
        ]
        for entry in entries:
            if type(entry) is str and entry not in resolved:
                resolved.append(entry)
        return resolved

    @property
    def func_list(self) -> list[FunctionTool]:
        """获取当前所有已加载的工具列表"""
        return self._registry.func_list

    @property
    def executor(self) -> ToolExecutionEngine:
        """获取工具批量执行引擎实例"""
        return self._executor

    def get_func(self, name: str) -> FunctionTool | None:
        """按名称获取已注册的工具

        Args:
            name: 工具名称

        Returns:
            工具对象，未找到时为 ``None``
        """
        return self._registry.get_func(name)