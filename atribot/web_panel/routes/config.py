"""配置管理：主配置 / 供应商配置 / MCP 配置的读写与回滚"""

import json
import logging
import shutil
from pathlib import Path
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from atribot.core.atri_config import normalize_section

from ..deps import _auth, _backup_file, _cfg, _parse_json_or_400, _read_config_text, _write_json

router = APIRouter()

log = logging.getLogger("atri-bot.WebPanelConfig")

_VALID_CONN_TYPES = {"WebSocket_client", "WebSocket_server", "http", "qqbot"}

_VALID_DNS_MODES = {"system", "custom", "cares"}
"""network.dns_mode 允许的取值"""

_PLATFORM_SECRET_KEYS = ("access_token", "app_secret")
"""平台条目中需要打码的密钥字段（OneBot 的 access_token / QQ 官方机器人的 app_secret)"""

_TOOL_SEARCH_NAME = "tool_search"

_KEEP_SENTINEL = "__KEEP__"
"""密钥打码哨兵：GET 用哨兵替换真实密钥,POST 保存时哨兵还原为磁盘上的旧值"""


def _mask_secrets_enabled() -> bool:
    """web_panel.mask_secrets（默认 true)：配置接口是否对密钥打码"""
    try:
        return (_cfg()._raw_config.get("web_panel") or {}).get("mask_secrets", True) is not False
    except Exception:
        return True


def _current_json(path) -> dict:
    """读磁盘上的当前配置（用于哨兵还原);不可读时返回空 dict"""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def mask_secrets(kind: str, data: dict) -> dict:
    """按配置类型把敏感字段换成哨兵（就地修改并返回入参)"""
    if kind == "main":
        wp = data.get("web_panel")
        if isinstance(wp, dict) and wp.get("access_token"):
            wp["access_token"] = _KEEP_SENTINEL
        db = data.get("database")
        if isinstance(db, dict) and db.get("password"):
            db["password"] = _KEEP_SENTINEL
        for platform in (data.get("platforms") or {}).values():
            if not isinstance(platform, dict):
                continue
            for secret_key in _PLATFORM_SECRET_KEYS:
                if platform.get(secret_key):
                    platform[secret_key] = _KEEP_SENTINEL
        sb = data.get("sand_box")
        if isinstance(sb, dict):
            if sb.get("api_key"):
                sb["api_key"] = _KEEP_SENTINEL
            e2b = sb.get("e2b")
            if isinstance(e2b, dict) and e2b.get("api_key"):
                e2b["api_key"] = _KEEP_SENTINEL
            for bconf in (sb.get("backends") or {}).values():
                if isinstance(bconf, dict) and bconf.get("api_key"):
                    bconf["api_key"] = _KEEP_SENTINEL
    elif kind == "supplier":
        for item in data.get("api") or []:
            if isinstance(item, dict) and item.get("api_key"):
                item["api_key"] = [_KEEP_SENTINEL] if isinstance(item["api_key"], list) else _KEEP_SENTINEL
    elif kind == "mcp":
        for server in (data.get("mcpServers") or {}).values():
            if not isinstance(server, dict):
                continue
            for secret_map_key in ("env", "headers"):
                secret_map = server.get(secret_map_key)
                if isinstance(secret_map, dict):
                    for map_key, value in list(secret_map.items()):
                        if value:
                            secret_map[map_key] = _KEEP_SENTINEL
    return data


def _restore_secret_field(
    target: Any,
    key: str,
    path_label: str,
    *fallback_sources: Any,
) -> None:
    if not isinstance(target, dict) or target.get(key) != _KEEP_SENTINEL:
        return
    for src in fallback_sources:
        if isinstance(src, dict) and src.get(key):
            target[key] = src[key]
            return
    raise HTTPException(400, f"{path_label} 是占位符但没有可还原的旧值,请填写真实密钥")


def restore_secrets(kind: str, new: dict, old: dict) -> None:
    """保存前把哨兵还原为磁盘旧值;哨兵但无旧值时报 400（不落盘半套密钥)"""
    if kind == "main":
        _restore_secret_field(new.get("web_panel"), "access_token", "web_panel.access_token", old.get("web_panel"))
        _restore_secret_field(new.get("database"), "password", "database.password", old.get("database"))
        platforms_old = old.get("platforms") or {}
        for name, platform in (new.get("platforms") or {}).items():
            if not isinstance(platform, dict):
                continue
            old_platform = platforms_old.get(name)
            for secret_key in _PLATFORM_SECRET_KEYS:
                _restore_secret_field(platform, secret_key, f"platforms.{name}.{secret_key}", old_platform)
        sb_new, sb_old = new.get("sand_box"), old.get("sand_box")
        if isinstance(sb_new, dict):
            _restore_secret_field(sb_new, "api_key", "sand_box.api_key", sb_old)
            e2b_old = sb_old.get("e2b") if isinstance(sb_old, dict) else None
            _restore_secret_field(sb_new.get("e2b"), "api_key", "sand_box.e2b.api_key", e2b_old, sb_old)
            bks_old = (sb_old.get("backends") or {}) if isinstance(sb_old, dict) else {}
            for bname, bconf in (sb_new.get("backends") or {}).items():
                _restore_secret_field(bconf, "api_key", f"sand_box.backends.{bname}.api_key", bks_old.get(bname))
    elif kind == "supplier":
        old_keys = {
            item.get("name"): item.get("api_key")
            for item in old.get("api") or []
            if isinstance(item, dict) and item.get("name")
        }
        for item in new.get("api") or []:
            if not isinstance(item, dict):
                continue
            key = item.get("api_key")
            masked = key == _KEEP_SENTINEL or (
                isinstance(key, list) and bool(key) and all(k == _KEEP_SENTINEL for k in key)
            )
            if not masked:
                continue
            previous = old_keys.get(item.get("name"))
            if not previous:
                raise HTTPException(400, f"供应商 {item.get('name')} 的 api_key 是占位符但没有可还原的旧值,请填写真实密钥")
            item["api_key"] = previous
    elif kind == "mcp":
        old_servers = old.get("mcpServers") or {}
        for name, server in (new.get("mcpServers") or {}).items():
            if not isinstance(server, dict):
                continue
            lookup_name = server.pop("__prev_name__", None)
            old_server = old_servers.get(name)
            if not isinstance(old_server, dict) and isinstance(lookup_name, str) and lookup_name in old_servers:
                old_server = old_servers.get(lookup_name)
            for secret_map_key in ("env", "headers"):
                secret_map = server.get(secret_map_key)
                if not isinstance(secret_map, dict):
                    continue
                old_map = (
                    old_server.get(secret_map_key)
                    if isinstance(old_server, dict) and isinstance(old_server.get(secret_map_key), dict)
                    else {}
                )
                for map_key, value in list(secret_map.items()):
                    if value != _KEEP_SENTINEL:
                        continue
                    if not old_map.get(map_key):
                        raise HTTPException(
                            400,
                            f"mcpServers.{name}.{secret_map_key}.{map_key} 是占位符但没有可还原的旧值,请填写真实值",
                        )
                    secret_map[map_key] = old_map[map_key]


def mask_text(kind: str, content: str, valid: bool) -> tuple:
    """把合法配置文本打码后重新序列化;返回 (content, masked)"""
    if not valid or not _mask_secrets_enabled():
        return content, False
    parsed = json.loads(content)
    if not isinstance(parsed, dict):
        return content, False
    return json.dumps(mask_secrets(kind, parsed), ensure_ascii=False, indent=2), True


def _name_list(key: str, group: str, raw: Any, errors: List[str]) -> tuple[List[str], bool]:
    """校验某个分组的条目列表，返回 (普通工具名列表, 是否有任何有效条目/非空 mcp 引用)"""
    if raw is None:
        return [], False
    if not isinstance(raw, list):
        errors.append(f"tool_presets.{key}.{group} 必须是列表")
        return [], False

    names: List[str] = []
    has_content = False
    for item in raw:
        if isinstance(item, str):
            names.append(item)
            has_content = True
        elif isinstance(item, dict) and set(item.keys()) == {"mcp"} and isinstance(item["mcp"], list) and all(isinstance(s, str) for s in item["mcp"]):
            if any(s.strip() for s in item["mcp"]):
                has_content = True
        else:
            errors.append(
                f'tool_presets.{key}.{group} 的元素必须是工具名字符串或 {{"mcp": ["服务名", ...]}}'
            )
            return [], False
    return names, has_content


def _validate_tool_presets(data: dict) -> List[str]:
    """校验 tool_presets：每项须为 null / 列表 / {default,deferred},且 tool_search 与 deferred 成对

    列表元素支持工具名字符串或 {"mcp": ["服务名", ...]}。
    """
    presets = data.get("tool_presets")
    if presets is None:
        return []
    if not isinstance(presets, dict):
        return ["tool_presets 必须是对象"]

    errors: List[str] = []
    for key, value in presets.items():
        if value is None:  # null = 不限制（全部工具)
            continue
        if isinstance(value, list):  # 单列表 = 只有默认组
            value = {"default": value}
        elif not isinstance(value, dict):
            errors.append(f"tool_presets.{key} 必须是 null、列表或 {{default, deferred}} 对象")
            continue

        unknown = [group for group in value if group not in ("default", "deferred")]
        if unknown:
            errors.append(f"tool_presets.{key} 含未知分组: {', '.join(sorted(unknown))}")
        default_names, _ = _name_list(key, "default", value.get("default"), errors)
        _, has_deferred = _name_list(key, "deferred", value.get("deferred"), errors)
        if _TOOL_SEARCH_NAME in default_names and not has_deferred:
            errors.append(f"tool_presets.{key}：default 含 tool_search 但 deferred 为空,没有可发现的内容")
        elif _TOOL_SEARCH_NAME not in default_names and has_deferred:
            errors.append(f"tool_presets.{key}：配置了 deferred 但 default 缺少 tool_search,这些工具无法被模型发现")
    return errors


def _validate_tts(data: dict) -> List[str]:
    """校验 tts 区块：缺省合法（运行时回退内置三情感),配置了则要求字段形态正确"""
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
        errors.append("tts.emotions 必须是对象（情感名 → 参考音频配置)")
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
        for field in ("prompt_text", "prompt_language"):
            value = item.get(field)
            if value is not None and not isinstance(value, str):
                errors.append(f"tts.emotions.{name}.{field} 必须是字符串")
    return errors


def _has_tool_calls_service() -> bool:
    """运行中的 bot 是否注册了 ToolCalls（独立面板/开发模式下没有)"""
    from atribot.core.service_container import container

    return container.exists("ToolCalls")


def _reload_tool_presets() -> bool:
    """重载工具预设段,由订阅了 `tool_presets` 的 ToolCalls 完成实际刷新

    面板与 bot 同进程才有运行时消费者;独立面板/开发模式下返回 False,
    表示「仅写盘,重启后生效」。
    """
    if not _has_tool_calls_service():
        return False
    try:
        _cfg().reload_section("tool_presets")
    except Exception as exc:  # 热重载失败不应影响保存结果
        log.warning("工具预设热重载失败（配置已写入磁盘,重启后生效): %s", exc)
        return False
    return True


def _hot_reload_main_config(before: Dict[str, Any]) -> List[str]:
    """重载保存/回滚后发生变化的顶层配置段,并触发 atriConfig 的订阅者回调

    Args:
        before (Dict[str, Any]): 变更前的顶层配置快照

    Returns:
        List[str]: 成功热重载的段名
    """
    cfg = _cfg()
    try:
        with open(cfg.config_file_path, "r", encoding="utf-8") as file_handler:
            after = json.load(file_handler)
    except Exception as exc:
        log.warning("配置热重载失败（磁盘内容不可读,重启后生效): %s", exc)
        return []
    if not isinstance(after, dict):
        return []

    changed = sorted(
        key
        for key in set(before) | set(after)
        # 两侧都按 CONFIG_DEFAULTS 规范化后再比较：用户省略缺省键不算"改动"
        if normalize_section(key, before.get(key)) != normalize_section(key, after.get(key))
    )
    reloaded: List[str] = []
    for key in changed:
        try:
            cfg.reload_section(key)  # 内部通知订阅者
        except Exception as exc:
            log.warning("配置段 %s 热重载失败（重启后生效): %s", key, exc)
            continue
        reloaded.append(key)
    return reloaded


def _validate_chat_model_overrides(data: dict) -> List[str]:
    """校验 model.group_chat / model.private_chat 覆盖块

    两块均可选;填了就必须是对象,supplier / model_name 若出现必须是非空字符串
    （留空或省略即回退 model.connect)。
    """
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
            errors.append(f"model.{scope} 必须是对象（{{supplier, model_name}})")
            continue
        for field_name in ("supplier", "model_name"):
            value = override.get(field_name)
            if value is not None and not isinstance(value, str):
                errors.append(f"model.{scope}.{field_name} 必须是字符串（留空回退主聊天模型)")
    return errors


def _validate_network(data: dict) -> List[str]:
    """校验顶层 network 段（DNS / 代理)

    整个段可缺省;填了就必须是对象,dns_mode 限于 system/custom/cares,
    nameservers / proxy_bypass / probe_hosts 必须是字符串数组。
    """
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
        if not isinstance(value, list) or not all(
            isinstance(item, str) and item.strip() for item in value
        ):
            errors.append(f"network.{field_name} 必须是字符串数组（元素不能为空)")

    proxy = network.get("proxy")
    if proxy is not None and not isinstance(proxy, str):
        errors.append("network.proxy 必须是字符串（留空表示不使用代理)")

    for field_name in ("connect_timeout", "total_timeout"):
        value = network.get(field_name)
        if value is None:
            continue
        if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
            errors.append(f"network.{field_name} 必须是大于 0 的数字（秒)")

    return errors


def _validate_ai_chat(data: dict) -> List[str]:
    """校验 ai_chat 历史多模态保留数量与上下文预算参数"""
    ai_chat = data.get("ai_chat")
    if not isinstance(ai_chat, dict):
        return []
    errors: List[str] = []
    for field_name in (
        "history_image_limit",
        "history_audio_limit",
        "history_video_limit",
    ):
        value = ai_chat.get(field_name)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int) or value < -1:
            errors.append(
                f"ai_chat.{field_name} 必须是 >= -1 的整数（-1 表示不限制)"
            )

    max_ctx = ai_chat.get("max_context_tokens")
    max_out = ai_chat.get("max_output_tokens")
    if max_ctx is not None and (isinstance(max_ctx, bool) or not isinstance(max_ctx, int) or max_ctx <= 0):
        errors.append("ai_chat.max_context_tokens 必须是正整数")
    if max_out is not None and (isinstance(max_out, bool) or not isinstance(max_out, int) or max_out <= 0):
        errors.append("ai_chat.max_output_tokens 必须是正整数")
    if (
        isinstance(max_ctx, int) and not isinstance(max_ctx, bool) and max_ctx > 0
        and isinstance(max_out, int) and not isinstance(max_out, bool) and max_out > 0
        and max_out >= max_ctx
    ):
        errors.append("ai_chat.max_output_tokens 必须小于 ai_chat.max_context_tokens")
    return errors


def _validate_main_config(data: dict) -> None:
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

    if not isinstance(data.get("root_user_id"), int):
        errors.append("root_user_id 必须是整数（root 用户 QQ 号)")

    database = data.get("database")
    if not isinstance(database, dict):
        errors.append("database 必须是对象")
    else:
        for field in ("host", "port", "user", "password"):
            if field not in database:
                errors.append(f"database.{field} 不能为空")

    errors.extend(_validate_tool_presets(data))
    errors.extend(_validate_tts(data))
    errors.extend(_validate_chat_model_overrides(data))
    errors.extend(_validate_network(data))
    errors.extend(_validate_ai_chat(data))

    keywords = data.get("initiative_chat_keyword_trigger")
    if keywords is not None and (
        not isinstance(keywords, list)
        or not all(isinstance(k, str) and k.strip() for k in keywords)
    ):
        # 空数组合法：表示关闭关键词触发;缺键则回退内置默认词
        errors.append("initiative_chat_keyword_trigger 必须是字符串数组,元素不能为空字符串（空数组表示关闭关键词触发)")

    if errors:
        raise HTTPException(status_code=400, detail=";".join(errors))


def _is_valid_json_value(value: Any) -> bool:
    """递归检查是否为合法的 JSON 值类型"""
    if value is None or isinstance(value, (str, int, float, bool)):
        return True
    if isinstance(value, list):
        return all(_is_valid_json_value(item) for item in value)
    if isinstance(value, dict):
        return all(
            isinstance(k, str) and _is_valid_json_value(v)
            for k, v in value.items()
        )
    return False


def _validate_supplier_config(data: dict) -> None:
    api = data.get("api")
    if not isinstance(api, list) or not api:
        raise HTTPException(status_code=400, detail="api 必须是非空数组,至少包含一个供应商")
    for i, supplier in enumerate(api):
        if not isinstance(supplier, dict):
            raise HTTPException(status_code=400, detail=f"api[{i}] 必须是对象")
        if not supplier.get("name"):
            raise HTTPException(status_code=400, detail=f"api[{i}].name 不能为空")
        if not supplier.get("base_url"):
            raise HTTPException(status_code=400, detail=f"api[{i}].base_url 不能为空")
        if not supplier.get("api_key"):
            raise HTTPException(status_code=400, detail=f"api[{i}].api_key 不能为空")
        headers = supplier.get("headers")
        if headers is not None:
            if not isinstance(headers, dict):
                raise HTTPException(status_code=400, detail=f"api[{i}].headers 必须是对象")
            for key, value in headers.items():
                if not isinstance(key, str) or not key.strip():
                    raise HTTPException(status_code=400, detail=f"api[{i}].headers 的键必须是非空字符串")
                if value is not None and not isinstance(value, (str, int, float, bool)):
                    raise HTTPException(
                        status_code=400,
                        detail=f"api[{i}].headers.{key} 必须是字符串/数字/布尔或 null",
                    )
        extra_body = supplier.get("extra_body")
        if extra_body is not None:
            if not isinstance(extra_body, dict):
                raise HTTPException(status_code=400, detail=f"api[{i}].extra_body 必须是对象")
            for key, value in extra_body.items():
                if not isinstance(key, str) or not key.strip():
                    raise HTTPException(status_code=400, detail=f"api[{i}].extra_body 的键必须是非空字符串")
                if not _is_valid_json_value(value):
                    raise HTTPException(
                        status_code=400,
                        detail=f"api[{i}].extra_body.{key} 必须是合法的 JSON 值",
                    )


@router.get("/api/config")
async def api_get_config(_: None = Depends(_auth)) -> Dict[str, Any]:
    path = _cfg().config_file_path
    content, valid = _read_config_text(path)
    content, masked = mask_text("main", content, valid)
    return {"content": content, "path": str(path), "valid": valid, "masked": masked}


class ConfigBody(BaseModel):
    content: str


@router.post("/api/config")
async def api_save_config(body: ConfigBody, _: None = Depends(_auth)) -> Dict[str, Any]:
    cfg = _cfg()
    path = cfg.config_file_path
    before = dict(cfg._raw_config)
    parsed = _parse_json_or_400(body.content)
    if _mask_secrets_enabled():
        restore_secrets("main", parsed, _current_json(path))
    _validate_main_config(parsed)
    backup = _backup_file(path)
    _write_json(path, parsed)
    # 变化的配置段统一热重载：订阅者（工具预设/关键词/模型/白名单…)在回调里刷新
    hot_reloaded = _hot_reload_main_config(before)
    return {
        "status": "ok",
        "needs_restart": True,
        "backup": str(backup),
        "presets_reloaded": "tool_presets" in hot_reloaded and _has_tool_calls_service(),
        "keywords_reloaded": "initiative_chat_keyword_trigger" in hot_reloaded,
        "hot_reloaded": hot_reloaded,
    }


@router.get("/api/supplier_config")
async def api_get_supplier_config(_: None = Depends(_auth)) -> Dict[str, Any]:
    path = _cfg().file_path.supplier_config_path
    content, valid = _read_config_text(path)
    content, masked = mask_text("supplier", content, valid)
    data = json.loads(content) if valid else {}

    suppliers = []
    for item in (data.get("api") or []):
        if not isinstance(item, dict):
            continue
        models = {}
        for model_name, model_cfg in (item.get("models") or {}).items():
            models[model_name] = {
                "visual_sense": bool((model_cfg or {}).get("visual_sense")),
                "audio_sense": bool((model_cfg or {}).get("audio_sense")),
                "video_sense": bool((model_cfg or {}).get("video_sense")),
                "document_sense": bool((model_cfg or {}).get("document_sense")),
            }
        suppliers.append(
            {
                "name": item.get("name", ""),
                "base_url": item.get("base_url", ""),
                "headers": item.get("headers") if isinstance(item.get("headers"), dict) else {},
                "extra_body": item.get("extra_body") if isinstance(item.get("extra_body"), dict) else {},
                "models": models,
            }
        )
    return {"content": content, "path": str(path), "valid": valid, "suppliers": suppliers, "masked": masked}


@router.post("/api/supplier_config")
async def api_save_supplier_config(body: ConfigBody, _: None = Depends(_auth)) -> Dict[str, Any]:
    path = _cfg().file_path.supplier_config_path
    parsed = _parse_json_or_400(body.content)
    if _mask_secrets_enabled():
        restore_secrets("supplier", parsed, _current_json(path))
    _validate_supplier_config(parsed)
    backup = _backup_file(path)
    _write_json(path, parsed)
    return {"status": "ok", "needs_restart": True, "backup": str(backup)}


def _validate_mcp_config(data: dict) -> None:
    """校验 mcp_server.json 结构"""
    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        raise HTTPException(status_code=400, detail="mcpServers 必须是对象")

    errors: List[str] = []
    for name, server in servers.items():
        if not isinstance(name, str) or not name.strip():
            errors.append("mcpServers 的服务名必须是非空字符串")
            continue
        if not isinstance(server, dict):
            errors.append(f"mcpServers.{name} 必须是对象")
            continue

        active = server.get("active", True)
        if not isinstance(active, bool):
            errors.append(f"mcpServers.{name}.active 必须是布尔值")

        has_url = "url" in server
        has_command = "command" in server
        if not has_url and not has_command:
            errors.append(f"mcpServers.{name} 必须配置 command（本地进程）或 url（远程服务）")
            continue

        if has_url:
            url = server.get("url")
            if not isinstance(url, str):
                errors.append(f"mcpServers.{name}.url 必须是字符串")
            elif active is not False:
                if not url.strip():
                    errors.append(f"mcpServers.{name} 已启用，url 不能为空")
                elif not url.strip().lower().startswith(("http://", "https://")):
                    errors.append(f"mcpServers.{name}.url 必须是 http:// 或 https:// 开头")

            transport = server.get("transport")
            if transport is not None and transport not in ("sse", "streamable_http"):
                errors.append(f"mcpServers.{name}.transport 必须是 sse 或 streamable_http")

            headers = server.get("headers")
            if headers is not None:
                if not isinstance(headers, dict):
                    errors.append(f"mcpServers.{name}.headers 必须是对象")
                else:
                    for hk, hv in headers.items():
                        if not isinstance(hk, str) or not hk.strip() or not isinstance(hv, str):
                            errors.append(f"mcpServers.{name}.headers 的键值都必须是字符串")
                            break

            for tfield in ("timeout", "sse_read_timeout"):
                tval = server.get(tfield)
                if tval is not None and (
                    isinstance(tval, bool) or not isinstance(tval, (int, float)) or tval <= 0
                ):
                    errors.append(f"mcpServers.{name}.{tfield} 必须是大于 0 的数字")
        else:
            cmd = server.get("command")
            if not isinstance(cmd, str) or not cmd.strip():
                errors.append(f"mcpServers.{name}.command 必须是非空字符串")

            args = server.get("args")
            if args is not None and (
                not isinstance(args, list) or not all(isinstance(a, str) for a in args)
            ):
                errors.append(f"mcpServers.{name}.args 必须是字符串数组")

            cwd = server.get("cwd")
            if cwd is not None and not isinstance(cwd, str):
                errors.append(f"mcpServers.{name}.cwd 必须是字符串")

            env = server.get("env")
            if env is not None:
                if not isinstance(env, dict):
                    errors.append(f"mcpServers.{name}.env 必须是对象")
                else:
                    for ek, ev in env.items():
                        if not isinstance(ek, str) or not ek.strip() or not isinstance(ev, str):
                            errors.append(f"mcpServers.{name}.env 的键值都必须是字符串")
                            break

    if errors:
        raise HTTPException(status_code=400, detail="; ".join(errors))


def _mcp_manager():
    """惰性获取运行中的 ToolManager（服务名 MCP）；未启动或独立面板时返回 None"""
    from atribot.core.service_container import container

    if not container.exists("MCP"):
        return None
    try:
        return container.get("MCP")
    except Exception:
        return None


def _preset_mcp_servers() -> List[str]:
    """提取当前 config.tool_presets 中显式引用的 MCP 服务名"""
    from atribot.LLMchat.MCP.mcp_tool_manager import ToolManager

    try:
        presets = (_cfg()._raw_config or {}).get("tool_presets")
        return sorted(ToolManager.collect_preset_mcp_servers(presets))
    except Exception:
        return []


def _mcp_runtime_snapshot() -> Dict[str, Any]:
    """从 ToolManager 现有字段直接汇总各 MCP 服务连接状态与已发现工具"""
    mgr = _mcp_manager()
    referenced = _preset_mcp_servers()
    if mgr is None:
        return {"available": False, "preset_referenced": referenced, "servers": {}}
    try:
        tools_by_server: Dict[str, List[str]] = {}
        for tool in mgr.get_mcp_func_tools():
            srv = getattr(tool, "mcp_server_name", None)
            if srv:
                tools_by_server.setdefault(srv, []).append(tool.name)

        servers: Dict[str, Dict[str, Any]] = {}
        all_names = set(mgr.mcp_client_dict.keys()) | set(mgr.mcp_client_event.keys())
        for name in sorted(all_names):
            client = mgr.mcp_client_dict.get(name)
            tools = tools_by_server.get(name, [])
            if client is not None and getattr(client, "session", None) is not None:
                state = "running"
            elif name in mgr.mcp_client_event:
                state = "connecting"
            else:
                state = "stopped"
            servers[name] = {"state": state, "tool_count": len(tools), "tools": tools}
    except Exception as exc:
        log.warning("读取 MCP 运行时状态失败: %s", exc)
        servers = {}
    return {"available": True, "preset_referenced": referenced, "servers": servers}


def _strip_active(cfg: Any) -> dict:
    out = dict(cfg) if isinstance(cfg, dict) else {}
    out.pop("active", None)
    return out


def _sync_mcp_servers(before_data: dict, after_data: dict) -> bool:
    """对比保存前后的 mcpServers，直接向 ToolManager.mcp_service_queue 投递 init / terminate"""
    mgr = _mcp_manager()
    if mgr is None or not hasattr(mgr, "mcp_service_queue"):
        return False
    try:
        extra = set(_preset_mcp_servers())
        before_servers = before_data.get("mcpServers") if isinstance(before_data, dict) else {}
        after_servers = after_data.get("mcpServers") if isinstance(after_data, dict) else {}
        before_servers = before_servers if isinstance(before_servers, dict) else {}
        after_servers = after_servers if isinstance(after_servers, dict) else {}

        desired = {
            name: cfg
            for name, cfg in after_servers.items()
            if isinstance(cfg, dict) and (cfg.get("active", True) or name in extra)
        }
        running = set(mgr.mcp_client_event.keys()) | set(mgr.mcp_client_dict.keys())

        for name in sorted(running - set(desired.keys())):
            mgr.mcp_service_queue.put_nowait({"type": "terminate", "name": name})

        for name, cfg in desired.items():
            old_cfg = before_servers.get(name)
            if name not in running or _strip_active(old_cfg) != _strip_active(cfg):
                mgr.mcp_service_queue.put_nowait({"type": "init", "name": name, "cfg": cfg})
        return True
    except Exception as exc:
        log.warning("MCP 配置热同步投递失败（重启后生效): %s", exc)
        return False


@router.get("/api/mcp_config")
async def api_get_mcp_config(_: None = Depends(_auth)) -> Dict[str, Any]:
    path = _cfg().file_path.mcp_config
    runtime = _mcp_runtime_snapshot()
    if not path.exists():
        return {
            "content": "{\n  \"mcpServers\": {}\n}\n",
            "path": str(path),
            "valid": True,
            "exists": False,
            "masked": False,
            "runtime": runtime,
        }
    content, valid = _read_config_text(path)
    content, masked = mask_text("mcp", content, valid)
    return {
        "content": content,
        "path": str(path),
        "valid": valid,
        "exists": True,
        "masked": masked,
        "runtime": runtime,
    }


@router.post("/api/mcp_config")
async def api_save_mcp_config(body: ConfigBody, _: None = Depends(_auth)) -> Dict[str, Any]:
    path = _cfg().file_path.mcp_config
    before_mcp = _current_json(path)
    parsed = _parse_json_or_400(body.content)
    if _mask_secrets_enabled():
        restore_secrets("mcp", parsed, before_mcp)
    else:
        for server in (parsed.get("mcpServers") or {}).values():
            if isinstance(server, dict):
                server.pop("__prev_name__", None)
    _validate_mcp_config(parsed)
    backup = _backup_file(path)
    _write_json(path, parsed)
    reloaded = _sync_mcp_servers(before_mcp, parsed)
    return {
        "status": "ok",
        "needs_restart": not reloaded,
        "hot_reloaded": reloaded,
        "backup": str(backup),
    }


class RollbackBody(BaseModel):
    target: str  # config / supplier / mcp


@router.post("/api/config/rollback")
async def api_config_rollback(body: RollbackBody, _: None = Depends(_auth)) -> Dict[str, Any]:
    cfg = _cfg()
    targets = {
        "config": Path(cfg.config_file_path),
        "supplier": Path(cfg.file_path.supplier_config_path),
        "mcp": Path(cfg.file_path.mcp_config),
    }
    if body.target not in targets:
        raise HTTPException(status_code=400, detail="target 必须是 config / supplier / mcp")

    path = targets[body.target]
    backup = path.with_suffix(path.suffix + ".bak")
    if not backup.exists():
        raise HTTPException(status_code=404, detail=f"备份文件不存在: {backup}")

    # 先取出当前内容,恢复备份后再把它写回 .bak,
    # 使 rollback 成为"当前 ↔ 备份"的切换,可以再次回滚撤销
    before = dict(cfg._raw_config)
    before_mcp = _current_json(path) if body.target == "mcp" else {}
    previous = path.read_text(encoding="utf-8") if path.exists() else None
    shutil.copy2(backup, path)
    if previous is not None:
        backup.write_text(previous, encoding="utf-8")
    hot_reloaded = _hot_reload_main_config(before) if body.target == "config" else []
    mcp_reloaded = _sync_mcp_servers(before_mcp, _current_json(path)) if body.target == "mcp" else False
    return {
        "status": "ok",
        "restored_from": str(backup),
        "needs_restart": not mcp_reloaded if body.target == "mcp" else True,
        "mcp_reloaded": mcp_reloaded,
        "presets_reloaded": "tool_presets" in hot_reloaded and _has_tool_calls_service(),
        "hot_reloaded": hot_reloaded,
    }
