import asyncio
import importlib.util
import json
import os
import re
import shutil
from logging import Logger
from pathlib import Path
from typing import Any, Callable, Dict, List

from mcp.types import CallToolResult

from atribot.core.atri_config import atriConfig
from atribot.core.service_container import ServiceBase, container
from atribot.core.type.bot_types import atriMessageEvent
from atribot.LLMchat.MCP.mcp_tool_manager import ToolManager
from atribot.LLMchat.MCP.tool_executor import ToolExecutionEngine
from atribot.LLMchat.MCP.tool_model import FunctionTool, LocalTool, MCPTool
from atribot.LLMchat.MCP.tool_model import ToolSet as ToolSetModel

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

    # 多词查询：每个词在名称中出现则按比例加分
    words = [w for w in re.split(r"[_\-.\s]+", q) if w]
    if len(words) > 1:
        matched = sum(1 for w in words if w in name_l)
        if matched:
            score += SCORE_WORD_MATCH * matched // len(words)

    return score


class ToolRegistry:
    """工具注册表"""

    _registry: list[tuple[dict, Any]] = []

    def __init__(self, logger: Logger) -> None:
        self.log = logger
        self.func_list: List[FunctionTool] = []

    def add_func(
        self,
        name: str,
        func_args: Dict,
        desc: str,
        handler,
        concurrent: bool = False,
        background: bool = False,
        active: bool = True,
        chat_scope: str = "both",
        handler_module_path: str | None = None,
        required: List[str] | None = None,
    ) -> None:
        """添加本地函数调用工具

        Args:
            name: 函数名
            func_args: 参数 properties 字典
            desc: 函数描述
            handler: 异步处理函数
            concurrent: 是否允许并发执行
            background: 是否为后台任务
            active: 是否启用
            chat_scope: 适用会话场景,"group"/"private"/"both"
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
        _func = LocalTool(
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
        self.func_list.append(_func)
        self.log.info(f"添加本地函数调用工具: {name} (chat_scope={_func.chat_scope})")

    def remove_func(self, name: str) -> None:
        """按名称删除工具"""
        for i, f in enumerate(self.func_list):
            if f.name == name:
                self.func_list.pop(i)
                break

    def get_func(self, name: str) -> FunctionTool | None:
        """按名称获取工具对象"""
        for f in self.func_list:
            if f.name == name:
                return f
        return None

    def empty(self) -> bool:
        """返回工具列表是否为空"""
        return len(self.func_list) == 0

    def sync_mcp_tools(
        self, tools: List[FunctionTool], server_name: str | None = None
    ) -> None:
        """同步 MCP 工具

        Args:
            tools: 新的 MCP 工具列表
            server_name: 指定服务名；为 None 时替换全部 MCP 工具
        """
        if server_name is not None:
            self.func_list = [
                f
                for f in self.func_list
                if not (isinstance(f, MCPTool) and f.mcp_server_name == server_name)
            ]
        else:
            self.func_list = [f for f in self.func_list if not isinstance(f, MCPTool)]
        self.func_list.extend(tools)

    def get_files_in_folder(self, folder_path: str) -> None:
        """扫描工具目录，动态加载每个子目录中的 ``__init__.py``

        每个工具子目录应导出：
        - ``tool_json`` (dict): 工具的名称、描述和参数 JSON Schema
        - ``main`` (async function): 工具处理函数

        未导出 ``main`` / ``tool_json`` 的子目录（如改用装饰器注册的工具、
        共享代码包）不会被注册，仅打印提示日志。

        Args:
            folder_path: 工具根目录
        """
        default_module_name = "main"

        for name in sorted(os.listdir(folder_path)):
            dir_path = os.path.join(folder_path, name)
            if not os.path.isdir(dir_path):
                continue
            if name.startswith(".") or name.startswith("_"):
                # 隐藏/私有目录
                continue

            file_path = os.path.join(dir_path, "__init__.py")
            if not os.path.exists(file_path):
                self.log.error(f"文件夹{dir_path}中没有__init__.py文件")
                continue

            spec = importlib.util.spec_from_file_location(name, file_path)
            if spec is None:
                self.log.error(f"导入模块{file_path} 失败！")
                continue

            module = importlib.util.module_from_spec(spec)
            if module is None:
                self.log.error(f"获取模块{file_path}中的loader 失败！")
                continue

            try:
                spec.loader.exec_module(module)
            except Exception as e:
                self.log.error(f"加载模块时发生错误：{e}")
                continue

            func = getattr(module, default_module_name, None)
            if func is None:
                self.log.warning(
                    f"获取模块{file_path}中的函数{default_module_name} 失败！\n因为不一定会通过这种方式导入所以不一定会有问题"
                )
                continue

            tool_json = getattr(module, "tool_json", None)
            if tool_json is None:
                self.log.error(f"获取模块{file_path}中的函数tool_json 失败！")
                continue

            self.add_func(
                name=tool_json["name"],
                func_args={}
                if tool_json.get("properties") is None
                else tool_json["properties"],
                desc=tool_json["description"],
                handler=func,
                concurrent=tool_json.get("concurrent", False),
                background=tool_json.get("background", False),
                active=tool_json.get("active", True),
                chat_scope=tool_json.get("chat_scope", "both"),
                handler_module_path=spec.origin,
                required=tool_json.get("required"),
            )

    def _load_registered_tools(self) -> None:
        """加载通过 ``@register`` / ``@register_tool`` 装饰器注册的工具"""
        for tool_json, func in self._registry:
            self.add_func(
                name=tool_json["name"],
                func_args={}
                if tool_json.get("properties") is None
                else tool_json["properties"],
                desc=tool_json["description"],
                handler=func,
                concurrent=tool_json.get("concurrent", False),
                background=tool_json.get("background", False),
                active=tool_json.get("active", True),
                chat_scope=tool_json.get("chat_scope", "both"),
                required=tool_json.get("required"),
            )

    @classmethod
    def _store(cls, tool_json: dict, func: Any) -> None:
        """按工具名幂等登记：全量重载会重新 exec 装饰器模块，避免同名条目累积"""
        name = tool_json.get("name")
        cls._registry[:] = [e for e in cls._registry if e[0].get("name") != name]
        cls._registry.append((tool_json, func))

    @classmethod
    def register(cls, tool_json: dict):
        """工具注册装饰器（完整 dict 参数）

        用法::

            @ToolRegistry.register({
                "name": "my_tool",
                "description": "工具描述",
                "properties": {
                    "param": {"type": "string", "description": "参数描述"}
                }
            })
            async def my_tool(param: str):
                ...
        """

        def decorator(func: Any) -> Any:
            cls._store(tool_json, func)
            return func

        return decorator

    @classmethod
    def register_tool(
        cls,
        name: str,
        description: str,
        properties: dict | None = None,
        concurrent: bool = False,
        background: bool = False,
        active: bool = True,
        chat_scope: str = "both",
        required: List[str] | None = None,
    ):
        """工具注册装饰器（便捷版）

        用法::

            @ToolRegistry.register_tool(
                name="my_tool",
                description="工具描述",
                properties={
                    "param": {"type": "string", "description": "参数描述"}
                }
            )
            async def my_tool(param: str):
                ...
        """
        tool_json = {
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

        def decorator(func: Any) -> Any:
            cls._store(tool_json, func)
            return func

        return decorator


class ToolPresetManager:
    """工具预设组管理"""

    def __init__(self, logger: Logger) -> None:
        self.log = logger
        self.presets: Dict[str, ToolSetModel] = {}
        self.deferred: Dict[str, List[str]] = {}
        """预设名 -> 待发现(deferred)工具名单（仅 dict 型预设存在）"""
        self._registry: ToolRegistry | None = None
        self._preset_lock = asyncio.Lock()

    def register_preset(self, preset_name: str, toolset: ToolSetModel) -> None:
        """注册一个工具预设组"""
        toolset.name = preset_name
        self.presets[preset_name] = toolset
        self.log.info(f"注册工具预设 '{preset_name}': {toolset.names()}")

    def remove_preset(self, preset_name: str) -> None:
        """删除一个工具预设组"""
        self.presets.pop(preset_name, None)

    def load_presets_from_config(self, presets_config: Dict[str, Any], registry: "ToolRegistry") -> None:
        """从配置字典批量加载预设组

        兼容三种配置形式：
        - 列表：``{"group_chat": ["tool_a", ...]}`` → 全部作为默认启用工具，无待发现
        - 字典：``{"group_chat": {"default": [...], "deferred": [...]}}`` → 拆分为默认启用与待发现两组
        - null:``{"group_chat": None}`` → 不限制，注册当前全部已加载工具（省略该键则不会注册，视为无工具）

        Args:
            presets_config: 预设配置（见上方说明）
            registry: 工具注册表，用于将工具名解析为 FunctionTool 实例
        """
        self._registry = registry
        self.deferred = {}
        for name, value in presets_config.items():
            if value is None:
                toolset = ToolSetModel()
                for func_tool in registry.func_list:
                    toolset.add_tool(func_tool)
                self.register_preset(name, toolset)
                self.log.info(f"工具预设 '{name}' 为 null,已注册全部 {len(toolset)} 个已加载工具")
                continue
            if isinstance(value, dict):
                default_names = value.get("default", [])
                deferred_names = value.get("deferred", [])
                if not isinstance(default_names, list) or not isinstance(deferred_names, list):
                    self.log.warning(f"工具预设 '{name}' 的 default/deferred 内容不是列表，将被跳过")
                    continue
                self.deferred[name] = list(deferred_names)
            elif isinstance(value, list):
                default_names = value
            else:
                self.log.warning(f"工具预设 '{name}' 的内容不是列表或字典，将被跳过")
                continue
            toolset = ToolSetModel()
            for tool_name in default_names:
                func_tool = registry.get_func(tool_name)
                if func_tool is not None:
                    toolset.add_tool(func_tool)
                else:
                    self.log.warning(f"工具 '{tool_name}' 未在注册表中找到，跳过")
            self.register_preset(name, toolset)
        self.log.info(f"工具预设共加载 {len(self.presets)} 个")

    async def modify_preset_tools(
        self, preset_name: str, op: str, tools: List[str], group: str = "default"
    ) -> None:
        """修改工具预设内的工具 (增/删)，并持久化到 config.json

        Args:
            preset_name: 预设组名称（不可新建）
            op: ``"add"`` 添加工具（自动去重），``"remove"`` 移除工具
            tools: 要操作的工具名称列表
            group: ``"default"`` 默认启用组；``"deferred"`` 待发现组。
                两组互斥：把工具加入任一组时会自动从另一组移除

        Raises:
            ValueError: 预设名称不存在、操作类型/分组不支持，或配置文件中找不到预设信息
            RuntimeError: ToolPresetManager 未绑定 ToolRegistry
        """
        if self._registry is None:
            raise RuntimeError("ToolPresetManager 未绑定 ToolRegistry，请先调用 load_presets_from_config")

        async with self._preset_lock:
            if preset_name not in self.presets:
                raise ValueError(f"预设 '{preset_name}' 不存在，禁止非法创建预设")

            toolset = self.presets[preset_name]
            deferred_names = self.deferred.setdefault(preset_name, [])
            if group == "deferred":
                if op == "add":
                    for t in tools:
                        if t not in deferred_names:
                            deferred_names.append(t)
                        toolset.remove_tool(t)  # 两组互斥
                elif op == "remove":
                    for t in tools:
                        if t in deferred_names:
                            deferred_names.remove(t)
                else:
                    raise ValueError(f"不支持的操作类型: {op}")
            elif group == "default":
                if op == "add":
                    for t in tools:
                        func_tool = self._registry.get_func(t)
                        if func_tool is not None:
                            toolset.add_tool(func_tool)
                        else:
                            self.log.warning(f"工具 '{t}' 未在注册表中找到，无法添加")
                        if t in deferred_names:
                            deferred_names.remove(t)  # 两组互斥
                elif op == "remove":
                    for t in tools:
                        toolset.remove_tool(t)
                else:
                    raise ValueError(f"不支持的操作类型: {op}")
            else:
                raise ValueError(f"不支持的预设分组: {group}")

            config_path: Path = container.get("config").config_file_path
            with open(config_path, "r", encoding="utf-8") as f:
                data = json.load(f)

            if "tool_presets" not in data or preset_name not in data["tool_presets"]:
                raise ValueError(f"config.json 中找不到预设 '{preset_name}'")

            if preset_name in self.deferred:
                data["tool_presets"][preset_name] = {
                    "default": toolset.names(),
                    "deferred": list(self.deferred.get(preset_name, [])),
                }
            else:
                data["tool_presets"][preset_name] = toolset.names()

            # 持久化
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
            工具集合，若预设不存在则返回 None
        """
        return self.presets.get(preset_name)

    def resolve_toolset(
        self,
        full_toolset: ToolSetModel,
        names: List[str] | None = None,
        preset: str | None = None,
        chat_type: str | None = None,
    ) -> ToolSetModel:
        """解析工具集合:preset 优先于 names,均未指定时返回全量集合

        Args:
            full_toolset: 全量工具集合（用于按 names 筛选）
            names: 工具名称列表
            preset: 预设名称
            chat_type: 会话场景("group"/"private"),指定后剔除不适用该场景的工具

        Returns:
            解析后的工具集合
        """
        if preset is not None:
            if toolset := self.presets.get(preset):
                resolved = toolset
            else:
                self.log.warning(f"工具预设 '{preset}' 不存在，将返回空工具集合")
                return ToolSetModel()
        elif names is not None:
            resolved = full_toolset.filter_by_names(names)
        else:
            resolved = full_toolset

        if chat_type is not None:
            resolved = resolved.filter_by_chat_scope(chat_type)
        return resolved


class ToolSchemaCache:
    """Schema 格式化与缓存"""

    def __init__(self, logger: Logger) -> None:
        self.log = logger
        self._openai_cache: tuple[list, list] | None = None
        self._anthropic_cache: list | None = None
        self._google_cache: dict | None = None

    def build_tool_description_cache(self, func_list: List[FunctionTool]) -> None:
        """基于给定的工具列表构建三种 API 格式的 Schema 缓存"""
        self._openai_cache = (
            self._format_openai(func_list, omit_empty_parameter_field=False),
            self._format_openai(func_list, omit_empty_parameter_field=True),
        )
        self._anthropic_cache = self._format_anthropic(func_list)
        self._google_cache = self._format_google(func_list)
        self.log.info("已缓存所有激活的 MCP 和本地工具描述")

    @staticmethod
    def _format_openai(
        func_list: List[FunctionTool], omit_empty_parameter_field: bool = False
    ) -> list:
        """转换为 OpenAI function calling 格式"""
        _l = []
        for f in func_list:
            if not f.active:
                continue
            func_ = {
                "type": "function",
                "function": {
                    "name": f.name,
                    "description": f.description,
                },
            }
            func_["function"]["parameters"] = f.parameters
            if not f.parameters.get("properties") and omit_empty_parameter_field:
                del func_["function"]["parameters"]
            _l.append(func_)
        return _l

    @staticmethod
    def _format_anthropic(func_list: List[FunctionTool]) -> list:
        """转换为 Anthropic API 格式"""
        tools = []
        for f in func_list:
            if not f.active:
                continue
            tool = {
                "name": f.name,
                "description": f.description,
                "input_schema": {
                    "type": "object",
                    "properties": f.parameters.get("properties", {}),
                    "required": f.parameters.get("required", []),
                },
            }
            tools.append(tool)
        return tools

    @staticmethod
    def _format_google(func_list: List[FunctionTool]) -> dict:
        """转换为 Google GenAI API 格式"""

        supported_types = {
            "string", "number", "integer", "boolean", "array", "object", "null",
        }
        supported_formats = {
            "string": {"enum", "date-time"},
            "integer": {"int32", "int64"},
            "number": {"float", "double"},
        }

        def convert_schema(schema: dict) -> dict:
            if "anyOf" in schema:
                return {"anyOf": [convert_schema(s) for s in schema["anyOf"]]}

            result: dict[str, Any] = {}
            schema_type = schema.get("type")
            if isinstance(schema_type, list):
                supported = [t for t in schema_type if t in supported_types]
                if "null" in supported:
                    result["nullable"] = True
                    supported = [t for t in supported if t != "null"]
                if len(supported) == 1:
                    result["type"] = supported[0]
                elif len(supported) > 1:
                    result["type"] = supported
                else:
                    result["type"] = "null"
            elif schema_type in supported_types:
                result["type"] = schema_type
                if "format" in schema and schema["format"] in supported_formats.get(
                    schema_type, set()
                ):
                    result["format"] = schema["format"]
            else:
                result["type"] = "null"

            for k in (
                "title", "description", "enum", "minimum", "maximum",
                "maxItems", "minItems", "nullable", "required",
            ):
                if k in schema:
                    result[k] = schema[k]

            if "properties" in schema:
                properties = {}
                for key, value in schema["properties"].items():
                    prop_value = convert_schema(value)
                    if "default" in prop_value:
                        del prop_value["default"]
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
                **({"parameters": convert_schema(f.parameters)}),
            }
            for f in func_list
            if f.active
        ]

        declarations: dict[str, Any] = {}
        if tools:
            declarations["function_declarations"] = tools
        return declarations


    def get_openai(
        self,
        omit_empty_parameter_field: bool = False,
        toolset: ToolSetModel | None = None,
    ) -> list:
        """获取 OpenAI 格式工具描述，可按 ToolSet 过滤"""
        if self._openai_cache is None:
            return []
        cache_list = (
            self._openai_cache[1] if omit_empty_parameter_field else self._openai_cache[0]
        )
        if toolset is None:
            return cache_list
        names_set = {t.name for t in toolset}
        return [t for t in cache_list if t["function"]["name"] in names_set]

    def get_anthropic(self, toolset: ToolSetModel | None = None) -> list:
        """获取 Anthropic 格式工具描述，可按 ToolSet 过滤"""
        if self._anthropic_cache is None:
            return []
        if toolset is None:
            return self._anthropic_cache
        names_set = {t.name for t in toolset}
        return [t for t in self._anthropic_cache if t["name"] in names_set]

    def get_google(self, toolset: ToolSetModel | None = None) -> dict:
        """获取 Google GenAI 格式工具描述，可按 ToolSet 过滤"""
        if self._google_cache is None:
            return {}
        if toolset is None:
            return self._google_cache

        names_set = {t.name for t in toolset}
        declarations: dict[str, Any] = {}
        if "function_declarations" in self._google_cache:
            filtered = [
                t
                for t in self._google_cache["function_declarations"]
                if t["name"] in names_set
            ]
            if filtered:
                declarations["function_declarations"] = filtered
        return declarations


class ToolCalls(ServiceBase):
    """工具调用"""

    @classmethod
    def factory(cls, config: atriConfig) -> ToolCalls:
        instance = cls(config.file_path.tool_calls)
        instance._preset_manager.load_presets_from_config(
            config.tool_presets, instance._registry
        )
        # 配置段变更时由回调重建预设，WebUI 保存后无需手动刷新
        config.on_change("tool_presets", instance._on_presets_config_changed)
        return instance

    def __init__(self, tool_path: Path) -> None:
        self.log: Logger = container.get_by_type(Logger).getChild("ToolCalls")
        self._tool_manager: ToolManager = container.get("MCP")

        # 子组件
        self._registry = ToolRegistry(self.log)
        self._preset_manager = ToolPresetManager(self.log)
        self._schema_cache = ToolSchemaCache(self.log)
        self._executor = ToolExecutionEngine(self.log)
        self._deferred_prompt_cache: Dict[str, str] = {}
        """待发现工具提示词段落缓存"""
        self._change_listeners: List[Callable[[], None]] = []
        """工具或预设变更回调订阅列表"""
        self._tool_path: Path = tool_path
        """本地工具根目录"""

        self._registry.get_files_in_folder(
            str(tool_path)
        )
        self._registry._load_registered_tools()
        self._load_sandbox_tools()

        # 同步 MCP 工具（可能尚未发现，后续通过回调增量更新）
        mcp_tools = self._tool_manager.get_mcp_func_tools()
        if mcp_tools:
            self._registry.sync_mcp_tools(mcp_tools, server_name=None)

        # 构建初始缓存
        self._schema_cache.build_tool_description_cache(self._registry.func_list)

        # 注册 MCP 工具变更回调
        self._tool_manager.set_on_tools_changed(self._on_mcp_tools_changed)


    @classmethod
    def register(cls, tool_json: dict):
        """工具注册装饰器"""
        return ToolRegistry.register(tool_json)

    @classmethod
    def register_tool(
        cls,
        name: str,
        description: str,
        properties: dict | None = None,
        concurrent: bool = False,
        background: bool = False,
        active: bool = True,
        chat_scope: str = "both",
        required: List[str] | None = None,
    ):
        """工具注册装饰器（便捷版）

        Args:
            name: 工具名称，全局唯一标识
            description: 工具功能描述，供 LLM 理解工具用途
            properties: 工具参数 properties 字典，默认为 None
            concurrent: 是否允许并发执行，默认为 False
            background: 是否为后台任务，默认为 False
            active: 是否启用，默认为 True
            required: 必填参数名列表，默认为 None

        Usage::

            @ToolCalls.register_tool(
                name="my_tool",
                description="工具描述",
                properties={
                    "param": {"type": "string", "description": "参数描述"}
                }
            )
            async def my_tool(param: str):
                ...
        """
        return ToolRegistry.register_tool(
            name, description, properties,
            concurrent=concurrent,
            background=background,
            active=active,
            chat_scope=chat_scope,
            required=required,
        )


    async def calls(
        self, tool_name: str, arguments_str: str, message_data: atriMessageEvent
    ) -> CallToolResult | Any:
        """调用工具

        Args:
            tool_name: 工具名
            arguments_str: JSON 字符串参数
            message_data: 聊天消息事件上下文

        Returns:
            工具执行结果

        Raises:
            Exception: 工具未找到
        """
        func_tool = self._registry.get_func(tool_name)
        if func_tool is None:
            raise Exception(f"Request function {tool_name} not found.")
        return await self._execute_tool(func_tool, arguments_str, message_data)

    async def _execute_tool(
        self, func_tool: FunctionTool, arguments_str: str, message_data: atriMessageEvent
    ) -> Any:
        """统一工具执行分发 —— 委托给 func_tool.execute() 多态方法

        - LocalTool: 调用 handler,自动注入 message_data
        - MCPTool: 通过 MCP 客户端会话调用远程工具
        """
        args: dict = json.loads(arguments_str)
        return await func_tool.execute(message_data=message_data, **args)

    def on_tools_changed(self, callback: Callable[[], None]) -> Callable[[], None]:
        """订阅工具或预设变更事件

        当本地工具重载、MCP 工具同步、预设重载或预设工具增删时触发回调。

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

    async def _on_mcp_tools_changed(
        self, server_name: str | None, mcp_func_list: List[FunctionTool]
    ) -> None:
        """当 ToolManager 中 MCP 工具发生变更时触发"""
        self._registry.sync_mcp_tools(mcp_func_list, server_name=server_name)
        self._schema_cache.build_tool_description_cache(self._registry.func_list)
        self._deferred_prompt_cache.clear()
        self._notify_tools_changed()
        self.log.info(
            f"MCP 工具已同步 (server={server_name}, total={len(self._registry.func_list)})"
        )

    def _build_full_toolset(self) -> ToolSetModel:
        """从当前注册表构建全量工具集合"""
        toolset = ToolSetModel()
        for func_tool in self._registry.func_list:
            toolset.add_tool(func_tool)
        return toolset

    def resolve_toolset(
        self,
        full_toolset: ToolSetModel | None = None,
        names: List[str] | None = None,
        preset: str | None = None,
        chat_type: str | None = None,
    ) -> ToolSetModel:
        """解析工具集合:preset 优先于 names,均未指定时返回全量集合

        Args:
            full_toolset: 全量工具集合（用于按 names 筛选），为 None 时自动从当前注册表构建
            names: 工具名称列表
            preset: 预设名称
            chat_type: 会话场景("group"/"private"),指定后剔除不适用该场景的工具

        Returns:
            解析后的工具集合
        """
        if full_toolset is None:
            full_toolset = self._build_full_toolset()
        return self._preset_manager.resolve_toolset(full_toolset, names, preset, chat_type)

    def get_openai(
        self,
        toolset: ToolSetModel | None = None,
        omit_empty_parameter_field: bool = False,
    ) -> list:
        """获取 OpenAI 格式工具描述，可按 ToolSet 过滤

        Args:
            toolset: 工具集合，为 None 时返回全量缓存
            omit_empty_parameter_field: 是否省略空参数工具

        Returns:
            OpenAI 格式工具描述列表
        """
        return self._schema_cache.get_openai(
            omit_empty_parameter_field, toolset=toolset
        )

    def get_func_desc_openai_style(
        self,
        omit_empty_parameter_field: bool = False,
        names: List[str] | None = None,
        preset: str | None = None,
        chat_type: str | None = None,
    ) -> list:
        """获取 OpenAI 格式工具描述，支持按 preset 或 names 过滤"""
        full = self._build_full_toolset()
        resolved = self._preset_manager.resolve_toolset(full, names, preset, chat_type)
        return self._schema_cache.get_openai(omit_empty_parameter_field, toolset=resolved)

    def get_func_desc_anthropic_style(
        self,
        names: List[str] | None = None,
        preset: str | None = None,
        chat_type: str | None = None,
    ) -> list:
        """获取 Anthropic 格式工具描述，支持按 preset 或 names 过滤"""
        full = self._build_full_toolset()
        resolved = self._preset_manager.resolve_toolset(full, names, preset, chat_type)
        return self._schema_cache.get_anthropic(toolset=resolved)

    def get_func_desc_google_genai_style(
        self,
        names: List[str] | None = None,
        preset: str | None = None,
        chat_type: str | None = None,
    ) -> dict:
        """获取 Google GenAI 格式工具描述，支持按 preset 或 names 过滤"""
        full = self._build_full_toolset()
        resolved = self._preset_manager.resolve_toolset(full, names, preset, chat_type)
        return self._schema_cache.get_google(toolset=resolved)

    def get_deferred_tools(
        self, preset_name: str, chat_type: str | None = None
    ) -> List[FunctionTool]:
        """返回指定预设的待发现(deferred)工具列表

        按预设配置的 deferred 名单从注册表解析，跳过未注册或未激活的工具；
        指定 ``chat_type`` 时同时剔除不适用该场景的工具。

        Args:
            preset_name: 预设名
            chat_type: 会话场景("group"/"private"),None 表示不过滤

        Returns:
            待发现且可用的工具列表
        """
        names = self._preset_manager.deferred.get(preset_name, [])
        tools = [
            t
            for n in names
            if (t := self._registry.get_func(n)) is not None and t.active
        ]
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
    ) -> List[FunctionTool]:
        """搜索待发现工具并将命中项加入目标工具集合（本轮生效）

        Args:
            query: 搜索关键词
            limit: 最多启用工具数量
            target_toolset: 目标工具集合（本轮副本），命中工具将加入其中
            preset_name: 预设名，用于定位待发现名单
            chat_type: 会话场景("group"/"private"),None 表示不过滤

        Returns:
            命中并已加入目标集合的工具列表
        """
        if preset_name:
            deferred_tools = self.get_deferred_tools(preset_name, chat_type)
        else:
            full = self._build_full_toolset()
            deferred_tools = [t for t in full if t.active]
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
        self, preset_name: str, chat_type: str | None = None
    ) -> str:
        """构建并缓存"待发现工具"提示词段落

        Args:
            preset_name: 预设名
            chat_type: 会话场景("group"/"private"),None 表示不过滤

        Returns:
            提示词段落文本；无待发现工具时返回空字符串
        """
        cache_key = f"{preset_name}|{chat_type or 'all'}"
        if cache_key in self._deferred_prompt_cache:
            return self._deferred_prompt_cache[cache_key]

        deferred = self.get_deferred_tools(preset_name, chat_type)
        if not deferred:
            text = ""
        else:
            lines = [
                "<待发现执行工具>",
                "以下工具当前未直接暴露给你，但可以通过 tool_search 工具发现并在后续轮次中使用：",
            ]
            lines += [
                f"{i + 1}. {t.name}: {t.description}"
                for i, t in enumerate(deferred)
            ]
            lines += [
                "",
                "如需其中某个工具，请先调用 tool_search。tool_search 只负责发现工具，不直接执行",
                "</待发现执行工具>",
            ]
            text = "\n".join(lines)

        self._deferred_prompt_cache[cache_key] = text
        return text

    def build_tool_description_cache(self) -> None:
        """重建工具描述缓存"""
        self._schema_cache.build_tool_description_cache(self._registry.func_list)
        self._deferred_prompt_cache.clear()
        self._notify_tools_changed()

    def _load_sandbox_tools(self) -> None:
        """加载/重载沙盒依赖工具（run_python_code / run_command / send_file / add_file）

        按当前沙盒环境重新生成 tool_json（描述与 active），并注册到注册表；
        add_func 按工具名去重，因此初始化与 reload_local_tools 可重复调用。
        """
        from atribot.LLMchat.tools.sandbox_tools import tools as sandbox_tools
        from atribot.LLMchat.tools.sandbox_tools.env import build_tool_json

        for name, handler, properties, defaults in sandbox_tools.SANDBOX_TOOL_SPECS:
            tool_json = build_tool_json(name, properties, defaults)
            self._registry.add_func(
                name=name,
                func_args=properties,
                desc=tool_json["description"],
                handler=handler,
                active=tool_json.get("active", True),
                chat_scope=tool_json.get("chat_scope", "both"),
                required=tool_json.get("required"),
            )

    def reload_local_tools(self) -> List[str]:
        """全量重载本地工具（保留 MCP 工具）

        移除全部本地工具后重新扫描工具目录、重跑装饰器注册与沙盒工具注册，
        再按 config 重新解析预设、重建 schema 缓存并清空待发现提示词缓存。
        MCP 工具不参与重载（其有独立的增量同步/重连回调）。

        Returns:
            本次重载的本地工具名列表
        """
        # 保留 MCP 工具，丢弃全部本地工具
        self._registry.func_list = [
            t for t in self._registry.func_list if isinstance(t, MCPTool)
        ]

        # 重扫目录工具
        self._registry.get_files_in_folder(
            str(self._tool_path)
        )
        # 装饰器注册的静态工具（sub_agent 等）
        self._registry._load_registered_tools()
        # 沙盒依赖工具（按当前环境重新生成描述与 active）
        self._load_sandbox_tools()

        # 预设重解析（ToolSet 持有 LocalTool 引用，需重绑到新对象）
        config = container.get("config")
        self._preset_manager.presets.clear()
        self.load_presets_from_config(config.tool_presets, _notify=False)

        # 重建 schema 缓存后再统一触发一次通知（确保订阅者读取到新 schema）
        self._schema_cache.build_tool_description_cache(self._registry.func_list)
        self._notify_tools_changed()

        return [
            t.name for t in self._registry.func_list if not isinstance(t, MCPTool)
        ]

    def register_preset(self, preset_name: str, toolset: ToolSetModel) -> None:
        """注册一个工具预设组"""
        self._preset_manager.register_preset(preset_name, toolset)
        self._deferred_prompt_cache.clear()
        self._notify_tools_changed()

    def remove_preset(self, preset_name: str) -> None:
        """删除一个工具预设组"""
        self._preset_manager.remove_preset(preset_name)
        self._deferred_prompt_cache.clear()
        self._notify_tools_changed()

    def load_presets_from_config(
        self, presets_config: Dict[str, Any], *, _notify: bool = True
    ) -> None:
        """从配置字典批量加载预设组（先清空，保证被删掉的预设不残留）"""
        self._preset_manager.presets.clear()
        self._preset_manager.load_presets_from_config(presets_config, self._registry)
        self._deferred_prompt_cache.clear()
        if _notify:
            self._notify_tools_changed()

    def _on_presets_config_changed(self, presets_config: Any) -> None:
        """`tool_presets` 配置段变更回调（WebUI 保存后立即生效）"""
        self.load_presets_from_config(presets_config or {})

    async def modify_preset_tools(
        self, preset_name: str, op: str, tools: List[str], group: str = "default"
    ) -> None:
        """修改工具预设内的工具 (增/删)，并持久化到 config.json

        group 可选 ``"default"``（默认启用组）或 ``"deferred"``（待发现组），两组互斥。
        """
        await self._preset_manager.modify_preset_tools(preset_name, op, tools, group=group)
        self._schema_cache.build_tool_description_cache(self._registry.func_list)
        self._deferred_prompt_cache.clear()
        self._notify_tools_changed()

    @property
    def presets(self) -> Dict[str, ToolSetModel]:
        """工具预设字典"""
        return self._preset_manager.presets

    def get_preset_deferred_names(self, preset_name: str) -> List[str]:
        """获取预设的待发现（deferred）工具名单；未配置时返回空列表"""
        return list((self._preset_manager.deferred or {}).get(preset_name, []))

    @property
    def func_list(self) -> List[FunctionTool]:
        """当前所有已加载工具列表"""
        return self._registry.func_list

    @property
    def executor(self) -> ToolExecutionEngine:
        """获取工具执行引擎实例"""
        return self._executor

    def get_func(self, name: str) -> FunctionTool | None:
        """按名称获取已注册的工具

        Args:
            name: 工具名称

        Returns:
            工具对象，未找到时为 None
        """
        return self._registry.get_func(name)