"""M7.6a 主配置（config.json）读写、校验、回滚、热重载及 ConfigSchema -> JSON Schema 生成器"""

from __future__ import annotations

import ast
from dataclasses import MISSING, fields, is_dataclass
import inspect
import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union, get_args, get_origin, get_type_hints

from atribot.core.atri_config import CONFIG_DEFAULTS, _fill_defaults, normalize_section
from atribot.core.config_schema import ConfigSchema, FreeForm
from atribot.core.service_container import container
from atribot.web_panel.core import config_io
from atribot.web_panel.core.errors import ApiError

log = logging.getLogger("atri-bot.WebPanel.ext.config")

_VALID_CONN_TYPES = {"WebSocket_client", "WebSocket_server", "http", "qqbot"}
_VALID_DNS_MODES = {"system", "custom", "cares"}

_SECTION_META: List[Tuple[str, str, str]] = [
    ("basic", "基础与名单", "Root 账号、群聊/私聊白名单与主动聊天关键词触发"),
    ("platforms", "平台连接", "OneBot / LuckyLillia / SnowLuma / QQ 官方机器人多适配器配置"),
    ("network", "网络与代理", "全局 DNS 解析模式、HTTP 代理与超时控制"),
    ("model", "模型与检索", "主聊天/群聊/私聊/多模态模型、备用模型、子代理与 RAG 参数"),
    ("ai_chat", "对话与上下文", "默认人设、上下文窗口上限与多模态历史保留条数"),
    ("sand_box", "沙盒环境", "代码执行沙盒后端（docker / local / e2b）与后台任务参数"),
    ("database", "数据库", "PostgreSQL 连接主机、端口、账号与库名"),
    ("web_panel", "管理面板", "Web 管理面板监听地址、会话时长与安全策略"),
    ("tts", "语音合成", "GPT-SoVITS 接口地址与情感参考音频映射"),
]

_FIELD_LABELS: Dict[str, str] = {
    "root_user_id": "Root 用户 QQ 号",
    "group_white_list": "群消息处理白名单",
    "group_initiative_chat_white_list": "群主动聊天白名单",
    "group_information_extraction": "群话题自动提取名单",
    "private_chat_white_list": "私聊 LLM 白名单",
    "initiative_chat_keyword_trigger": "主动聊天触发关键词",
    "supplier": "供应商名称",
    "model_name": "模型名称",
    "user_global_context": "群内独立用户上下文",
    "connect": "主聊天模型",
    "group_chat": "群聊专用模型（留空回退主模型）",
    "private_chat": "私聊专用模型（留空回退主模型）",
    "chat_parameter": "默认请求参数",
    "detection_image": "图片识别模型",
    "detection_audio": "音频识别模型",
    "detection_video": "视频识别模型",
    "tavily_search_API_key": "Tavily 搜索 API Key",
    "standby_model": "备用模型列表",
    "memory": "记忆系统模型",
    "summarize_model": "记忆摘要模型",
    "agency_Agent": "子代理模型",
    "sub_agent": "子代理并发与运行参数",
    "max_concurrent_global": "全局并发子代理上限",
    "max_concurrent_per_session": "单会话并发子代理上限",
    "default_max_turns": "子代理默认最大轮数",
    "task_timeout_seconds": "子代理任务超时（秒）",
    "notify_debounce_ms": "后台任务通知防抖（毫秒）",
    "RAG": "RAG 向量检索配置",
    "dimensions": "向量维度",
    "use_embedding_model": "嵌入模型",
    "use_reranker_model": "重排序模型",
    "vector_database": "向量库扩展参数",
    "playRole": "默认人设名称",
    "ai_max_record": "群聊上下文保留轮数",
    "group_max_record": "群消息环境缓存条数",
    "private_max_record": "私聊上下文保留轮数",
    "max_context_tokens": "上下文 Token 预算上限",
    "max_output_tokens": "单次输出预留 Token 上限",
    "history_image_limit": "历史真实图片保留上限",
    "history_audio_limit": "历史真实音频保留上限",
    "history_video_limit": "历史真实视频保留上限",
    "enable": "启用",
    "enabled": "启用",
    "host": "主机地址",
    "port": "端口",
    "user": "用户名",
    "password": "密码",
    "database": "数据库名",
    "access_token": "主访问口令",
    "session_ttl_hours": "会话有效期（小时）",
    "mask_secrets": "配置接口密钥打码",
    "block_weak_token": "拒绝弱口令登录",
    "db_console_readonly": "SQL 控制台只读模式",
    "extensions": "面板扩展状态与设置",
    "api_url": "GPT-SoVITS 接口地址",
    "emotions": "情感参考音频配置",
    "type": "当前激活沙盒后端",
    "idle_ttl_seconds": "空闲自动休眠秒数",
    "shell_jobs": "终端与后台任务参数",
    "local": "本机直执行后端",
    "docker": "Docker 容器后端",
    "e2b": "E2B 云端后端",
    "display": "显示名称",
    "work_dir": "工作区目录",
    "shell": "Shell 程序路径",
    "python_bin": "Python 解释器路径",
    "auto_start": "启动策略",
    "installed_hint": "预装依赖提示词",
    "runtime_notes": "运行环境补充说明",
    "capabilities": "能力标签",
    "tools": "工具启用开关",
    "tool_prompts": "工具描述覆盖",
    "image": "容器镜像",
    "container_name": "固定容器名称",
    "mem_limit": "内存上限",
    "cpu_period": "CPU 周期（微秒）",
    "cpu_quota": "CPU 配额（微秒）",
    "pids_limit": "进程数上限",
    "network_mode": "网络模式",
    "cleanup_stale_on_start": "启动前清理遗留容器",
    "template": "云端模板",
    "api_key": "API 密钥",
    "backends": "第三方自定义后端",
    "default_timeout_ms": "命令默认等待时长（毫秒）",
    "max_timeout_ms": "前台等待上限（毫秒）",
    "max_concurrent_jobs": "最大并发后台任务数",
    "max_tail_chars": "输出缓冲上限（字符）",
    "log_retention_count": "任务记录保留条数",
}

_PASSWORD_FIELDS = {"password", "access_token", "api_key", "tavily_search_API_key", "app_secret"}
_ENUM_FIELDS: Dict[str, List[Any]] = {
    "sand_box.type": ["docker", "local", "e2b"],
    "auto_start": ["lazy", "eager", "manual"],
    "dns_mode": ["system", "custom", "cares"],
}


def _extract_dataclass_field_docs(cls: type) -> Dict[str, str]:
    """从 dataclass 源码 AST 中提取属性下方的字符串字面量说明"""
    docs: Dict[str, str] = {}
    try:
        src = inspect.getsource(cls)
        tree = ast.parse(src)
    except Exception:
        return docs
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == cls.__name__:
            body = node.body
            for idx, stmt in enumerate(body):
                target_name: Optional[str] = None
                if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                    target_name = stmt.target.id
                elif isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                    target_name = stmt.targets[0].id
                if (
                    target_name
                    and idx + 1 < len(body)
                    and isinstance(body[idx + 1], ast.Expr)
                    and isinstance(body[idx + 1].value, ast.Constant)
                    and isinstance(body[idx + 1].value.value, str)
                ):
                    clean = " ".join(line.strip() for line in body[idx + 1].value.value.strip().splitlines())
                    docs[target_name] = clean
            break
    return docs


def _default_of_field(f: Any) -> Any:
    if f.default is not MISSING:
        return f.default
    if f.default_factory is not MISSING:
        return f.default_factory()
    return None


def _is_freeform_field(f: Any, default_val: Any) -> bool:
    return f.default_factory is FreeForm or isinstance(default_val, FreeForm)


def _unwrap_optional(tp: Any) -> Tuple[Any, bool]:
    origin = get_origin(tp)
    if origin is Union:
        args = [a for a in get_args(tp) if a is not type(None)]
        if len(args) == 1:
            return args[0], True
    # Python 3.10+ X | None (types.UnionType)
    if hasattr(tp, "__args__") and type(None) in getattr(tp, "__args__", ()):
        args = [a for a in tp.__args__ if a is not type(None)]
        if len(args) == 1:
            return args[0], True
    return tp, False


def dataclass_to_json_schema(cls: type, path_prefix: str = "") -> Dict[str, Any]:
    """将 ``config_schema.py`` 中的 dataclass 自动转换为 ``atri-form`` 支持的 JSON Schema"""
    try:
        hints = get_type_hints(cls)
    except Exception:
        hints = {}
    field_docs = _extract_dataclass_field_docs(cls)
    props: Dict[str, Any] = {}

    for f in fields(cls):
        name = f.name
        full_path = f"{path_prefix}.{name}" if path_prefix else name
        raw_type = hints.get(name, f.type)
        base_type, is_nullable = _unwrap_optional(raw_type)
        default_val = _default_of_field(f)
        title = _FIELD_LABELS.get(name, name)
        desc = field_docs.get(name, "")

        if _is_freeform_field(f, default_val):
            prop: Dict[str, Any] = {
                "type": "object",
                "title": title,
                "default": {},
                "x-widget": "json",
            }
        elif isinstance(base_type, type) and is_dataclass(base_type):
            prop = dataclass_to_json_schema(base_type, full_path)
            prop["title"] = title
        elif base_type is bool or isinstance(default_val, bool):
            prop = {"type": "boolean", "title": title, "default": bool(default_val)}
        elif base_type is int or (isinstance(default_val, int) and not isinstance(default_val, bool)):
            prop = {"type": "integer", "title": title}
            if default_val is not None:
                prop["default"] = int(default_val)
            if name == "session_ttl_hours":
                prop["minimum"] = 1
                prop["maximum"] = 24
            elif name == "port":
                prop["minimum"] = 1
                prop["maximum"] = 65535
        elif base_type is float or isinstance(default_val, float):
            prop = {"type": "number", "title": title}
            if default_val is not None:
                prop["default"] = float(default_val)
        elif base_type is str or isinstance(default_val, str):
            prop = {"type": "string", "title": title, "default": default_val or ""}
            if name in _PASSWORD_FIELDS:
                prop["format"] = "password"
        elif get_origin(base_type) in (list, List):
            item_args = get_args(base_type)
            item_tp = item_args[0] if item_args else Any
            # List[str] 用 tags-input，其余（如 WhitelistIds List[int|str]、List[Dict]）用 json-editor
            if item_tp is str:
                prop = {
                    "type": "array",
                    "title": title,
                    "items": {"type": "string"},
                    "default": list(default_val) if isinstance(default_val, list) else [],
                }
            else:
                prop = {
                    "type": "array",
                    "title": title,
                    "items": {},
                    "default": list(default_val) if isinstance(default_val, list) else [],
                    "x-widget": "json",
                }
        else:
            prop = {
                "type": "object",
                "title": title,
                "default": dict(default_val) if isinstance(default_val, dict) else {},
                "x-widget": "json",
            }

        if desc:
            prop["description"] = desc
        if full_path in _ENUM_FIELDS:
            prop["enum"] = _ENUM_FIELDS[full_path]
        elif name in _ENUM_FIELDS:
            prop["enum"] = _ENUM_FIELDS[name]
        if is_nullable and prop.get("type") == "integer":
            prop["type"] = ["integer", "null"]

        props[name] = prop

    cls_doc = (inspect.getdoc(cls) or "").splitlines()
    return {
        "type": "object",
        "title": cls.__name__,
        "description": cls_doc[0].strip() if cls_doc else "",
        "properties": props,
    }


def build_config_schema_bundle() -> Dict[str, Any]:
    """构建完整的主配置分节 JSON Schema（由 ``ConfigSchema`` 动态生成 + ``platforms``/``network`` 补充）"""
    root_schema = dataclass_to_json_schema(ConfigSchema)
    root_props = root_schema["properties"]

    basic_keys = (
        "root_user_id",
        "group_white_list",
        "group_initiative_chat_white_list",
        "group_information_extraction",
        "private_chat_white_list",
        "initiative_chat_keyword_trigger",
    )
    basic_schema = {
        "type": "object",
        "title": "基础与名单",
        "properties": {k: root_props[k] for k in basic_keys if k in root_props},
        "required": ["root_user_id"],
    }

    network_schema = {
        "type": "object",
        "title": "网络与代理",
        "properties": {
            "dns_mode": {
                "type": "string",
                "title": "DNS 解析模式",
                "description": "system 走系统 getaddrinfo（推荐）；custom 使用自定义 DNS 服务器；cares 使用 c-ares",
                "enum": ["system", "custom", "cares"],
                "default": "system",
            },
            "dns_nameservers": {
                "type": "array",
                "title": "自定义 DNS 服务器",
                "description": "仅在 dns_mode=custom 时生效，例如 223.5.5.5",
                "items": {"type": "string"},
                "default": [],
            },
            "proxy": {
                "type": "string",
                "title": "HTTP 代理地址",
                "description": "留空表示不使用代理，例如 http://127.0.0.1:7890",
                "default": "",
            },
            "proxy_bypass": {
                "type": "array",
                "title": "免代理域名/主机列表",
                "items": {"type": "string"},
                "default": [
                    "bots.qq.com",
                    "api.sgroup.qq.com",
                    "sandbox.api.sgroup.qq.com",
                    "localhost",
                    "127.0.0.1",
                    "::1",
                ],
            },
            "trust_env": {
                "type": "boolean",
                "title": "读取系统环境变量代理 (HTTP_PROXY 等)",
                "default": False,
            },
            "connect_timeout": {
                "type": "number",
                "title": "连接超时（秒）",
                "minimum": 0.5,
                "default": 10,
            },
            "total_timeout": {
                "type": "number",
                "title": "总请求超时（秒）",
                "minimum": 0.5,
                "default": 30,
            },
            "probe_hosts": {
                "type": "array",
                "title": "启动网络自检探测域名",
                "items": {"type": "string"},
                "default": [
                    "bots.qq.com",
                    "api.sgroup.qq.com",
                ],
            },
        },
    }

    platforms_schema = {
        "type": "object",
        "title": "平台适配器字典",
        "description": "键为平台实例名（如 napcat / luckylillia / qqbot），值为连接配置对象",
        "properties": {
            "platforms": {
                "type": "object",
                "title": "平台连接配置",
                "description": "支持 connection_type: WebSocket_client / WebSocket_server / http / qqbot；密钥哨兵 __KEEP__ 保存时自动还原旧值",
                "x-widget": "json",
                "default": {},
            }
        },
    }

    section_schemas: Dict[str, Dict[str, Any]] = {
        "basic": basic_schema,
        "platforms": platforms_schema,
        "network": network_schema,
        "model": root_props["model"],
        "ai_chat": root_props["ai_chat"],
        "sand_box": root_props["sand_box"],
        "database": root_props["database"],
        "web_panel": root_props["web_panel"],
        "tts": root_props["tts"],
    }

    sections = [
        {
            "id": sec_id,
            "title": title,
            "description": desc,
            "mode": "root_fields" if sec_id in ("basic", "platforms") else "nested_section",
            "schema": section_schemas[sec_id],
        }
        for sec_id, title, desc in _SECTION_META
    ]
    return {"sections": sections, "root_schema": root_schema}


# ---------------- 校验逻辑 ----------------


def _validate_tts(data: Dict[str, Any]) -> List[str]:
    tts = data.get("tts")
    if tts is None:
        return []
    if not isinstance(tts, dict):
        return ["tts 必须是对象"]

    errors: List[str] = []
    api_url = tts.get("api_url")
    if api_url is not None:
        if not isinstance(api_url, str) or not api_url.strip():
            errors.append("tts.api_url 必须是非空字符串")
        elif not api_url.strip().lower().startswith(("http://", "https://")):
            errors.append("tts.api_url 必须是 http:// 或 https:// 开头的地址")

    emotions = tts.get("emotions")
    if emotions is None:
        return errors
    if not isinstance(emotions, dict):
        errors.append("tts.emotions 必须是对象（情感名 → 参考音频配置）")
        return errors

    for name, item in emotions.items():
        if not isinstance(name, str) or not name.strip():
            errors.append("tts.emotions 的情感名不能为空")
            continue
        if any(ch.isspace() for ch in name):
            errors.append(f"tts.emotions.{name} 的情感名不能包含空白字符")
        if not isinstance(item, dict):
            errors.append(f"tts.emotions.{name} 必须是对象")
            continue
        path = item.get("refer_wav_path")
        if not isinstance(path, str) or not path.strip():
            errors.append(f"tts.emotions.{name}.refer_wav_path 不能为空")
        for fld in ("prompt_text", "prompt_language"):
            value = item.get(fld)
            if value is not None and not isinstance(value, str):
                errors.append(f"tts.emotions.{name}.{fld} 必须是字符串")
    return errors


def _validate_chat_model_overrides(data: Dict[str, Any]) -> List[str]:
    model = data.get("model")
    if model is None:
        return []
    if not isinstance(model, dict):
        return ["model 必须是对象"]

    errors: List[str] = []
    for scope in ("group_chat", "private_chat"):
        override = model.get(scope)
        if override is None:
            continue
        if not isinstance(override, dict):
            errors.append(f"model.{scope} 必须是对象（{{supplier, model_name}}）")
            continue
        for field_name in ("supplier", "model_name"):
            value = override.get(field_name)
            if value is not None and not isinstance(value, str):
                errors.append(f"model.{scope}.{field_name} 必须是字符串")
    return errors


def _validate_network(data: Dict[str, Any]) -> List[str]:
    network = data.get("network")
    if network is None:
        return []
    if not isinstance(network, dict):
        return ["network 必须是对象"]

    errors: List[str] = []
    mode = network.get("dns_mode", "system")
    if mode not in _VALID_DNS_MODES:
        errors.append(f"network.dns_mode 必须是 {'/'.join(sorted(_VALID_DNS_MODES))} 之一")
    elif mode == "custom" and not network.get("dns_nameservers"):
        errors.append("network.dns_mode=custom 时必须提供非空的 dns_nameservers")

    for field_name in ("dns_nameservers", "proxy_bypass", "probe_hosts"):
        value = network.get(field_name)
        if value is None:
            continue
        if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
            errors.append(f"network.{field_name} 必须是字符串数组（元素不能为空）")

    proxy = network.get("proxy")
    if proxy is not None and not isinstance(proxy, str):
        errors.append("network.proxy 必须是字符串")

    for field_name in ("connect_timeout", "total_timeout"):
        value = network.get(field_name)
        if value is None:
            continue
        if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
            errors.append(f"network.{field_name} 必须是大于 0 的数字（秒）")
    return errors


def _validate_ai_chat(data: Dict[str, Any]) -> List[str]:
    ai_chat = data.get("ai_chat")
    if not isinstance(ai_chat, dict):
        return []
    errors: List[str] = []
    for field_name in ("history_image_limit", "history_audio_limit", "history_video_limit"):
        value = ai_chat.get(field_name)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int) or value < -1:
            errors.append(f"ai_chat.{field_name} 必须是 >= -1 的整数（-1 表示不限制）")

    max_ctx = ai_chat.get("max_context_tokens")
    max_out = ai_chat.get("max_output_tokens")
    if max_ctx is not None and (isinstance(max_ctx, bool) or not isinstance(max_ctx, int) or max_ctx <= 0):
        errors.append("ai_chat.max_context_tokens 必须是正整数")
    if max_out is not None and (isinstance(max_out, bool) or not isinstance(max_out, int) or max_out <= 0):
        errors.append("ai_chat.max_output_tokens 必须是正整数")
    if (
        isinstance(max_ctx, int)
        and not isinstance(max_ctx, bool)
        and max_ctx > 0
        and isinstance(max_out, int)
        and not isinstance(max_out, bool)
        and max_out > 0
        and max_out >= max_ctx
    ):
        errors.append("ai_chat.max_output_tokens 必须小于 ai_chat.max_context_tokens")
    return errors


def validate_main_config(data: Dict[str, Any]) -> None:
    if not isinstance(data, dict):
        raise ApiError("config.invalid_json", "主配置顶层必须是 JSON 对象", 400)

    errors: List[str] = []
    platforms = data.get("platforms")
    if not isinstance(platforms, dict) or not platforms:
        errors.append("platforms 必须是非空对象")
    else:
        for key, platform in platforms.items():
            if not isinstance(platform, dict):
                errors.append(f"platforms.{key} 必须是对象")
                continue
            conn = platform.get("connection_type")
            if conn not in _VALID_CONN_TYPES:
                errors.append(
                    f"platforms.{key}.connection_type 必须是 {'/'.join(sorted(_VALID_CONN_TYPES))} 之一"
                )
            elif conn == "qqbot":
                if not platform.get("app_id"):
                    errors.append(f"platforms.{key}.app_id 不能为空")
                if not platform.get("app_secret"):
                    errors.append(f"platforms.{key}.app_secret 不能为空")
            elif not platform.get("access_token"):
                errors.append(f"platforms.{key}.access_token 不能为空")

    root_uid = data.get("root_user_id")
    if isinstance(root_uid, bool) or not isinstance(root_uid, int):
        errors.append("root_user_id 必须是整数（Root 用户 QQ 号）")

    database = data.get("database")
    if not isinstance(database, dict):
        errors.append("database 必须是对象")
    else:
        for fld in ("host", "port", "user", "password"):
            if fld not in database:
                errors.append(f"database.{fld} 不能为空")

    errors.extend(config_io.validate_tool_presets_dict(data))
    errors.extend(_validate_tts(data))
    errors.extend(_validate_chat_model_overrides(data))
    errors.extend(_validate_network(data))
    errors.extend(_validate_ai_chat(data))

    keywords = data.get("initiative_chat_keyword_trigger")
    if keywords is not None and (
        not isinstance(keywords, list) or not all(isinstance(k, str) and k.strip() for k in keywords)
    ):
        errors.append("initiative_chat_keyword_trigger 必须是字符串数组，元素不能为空字符串（空数组表示关闭触发）")

    if errors:
        raise ApiError("config.validation_failed", "；".join(errors), 400, details={"errors": errors})


def hot_reload_main_config(before: Dict[str, Any]) -> List[str]:
    """对比并重载发生变化的顶层配置段，触发订阅者回调"""
    cfg = config_io.get_config()
    path = Path(cfg.config_file_path)
    _, after, valid = config_io.read_json_file(path)
    if not valid:
        return []

    changed = sorted(
        key
        for key in set(before) | set(after)
        if normalize_section(key, before.get(key)) != normalize_section(key, after.get(key))
    )
    reloaded: List[str] = []
    for key in changed:
        try:
            cfg.reload_section(key)
            reloaded.append(key)
        except Exception as exc:
            log.warning("配置段 %s 热重载失败（重启后生效）: %s", key, exc)
    return reloaded


# ---------------- 对外服务 API ----------------


def get_main_config() -> Dict[str, Any]:
    cfg = config_io.get_config()
    path = Path(cfg.config_file_path)
    raw_text, parsed, valid = config_io.read_json_file(path)
    masked = False
    if valid:
        # 补齐 schema 默认值以供前端表单展示完整字段
        filled, _ = _fill_defaults(CONFIG_DEFAULTS, parsed)
        if config_io.mask_secrets_enabled():
            filled = config_io.mask_secrets("main", filled)
            masked_raw = config_io.mask_secrets("main", parsed)
            raw_text = json.dumps(masked_raw, ensure_ascii=False, indent=4)
            masked = True
    else:
        filled = {}

    backup = path.with_suffix(path.suffix + ".bak")
    return {
        "path": str(path),
        "valid": valid,
        "masked": masked,
        "has_backup": backup.is_file(),
        "data": filled,
        "content": raw_text,
    }


def save_main_config(*, data: Optional[Dict[str, Any]] = None, content: Optional[str] = None) -> Dict[str, Any]:
    cfg = config_io.get_config()
    path = Path(cfg.config_file_path)
    before = dict(getattr(cfg, "_raw_config", None) or {})

    if data is not None:
        parsed = data
    elif content is not None:
        try:
            parsed = json.loads(content)
        except Exception as exc:
            raise ApiError("config.invalid_json", f"JSON 语法错误：{exc}", 400) from exc
    else:
        raise ApiError("config.empty_body", "请提供 data 或 content", 400)

    if not isinstance(parsed, dict):
        raise ApiError("config.invalid_json", "配置顶层必须是 JSON 对象", 400)

    if config_io.mask_secrets_enabled():
        config_io.restore_secrets("main", parsed, config_io.current_disk_json(path))

    validate_main_config(parsed)
    backup = config_io.backup_file(path)
    config_io.write_json_file(path, parsed)
    hot_reloaded = hot_reload_main_config(before)
    return {
        "saved": True,
        "backup": str(backup),
        "hot_reloaded": hot_reloaded,
        "presets_reloaded": "tool_presets" in hot_reloaded and container.exists("ToolCalls"),
        "keywords_reloaded": "initiative_chat_keyword_trigger" in hot_reloaded,
    }


def rollback_main_config() -> Dict[str, Any]:
    cfg = config_io.get_config()
    path = Path(cfg.config_file_path)
    before = dict(getattr(cfg, "_raw_config", None) or {})
    backup = config_io.rollback_backup(path)
    hot_reloaded = hot_reload_main_config(before)
    return {
        "rolled_back": True,
        "restored_from": str(backup),
        "hot_reloaded": hot_reloaded,
    }
