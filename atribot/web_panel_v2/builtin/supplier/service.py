"""M7.7 LLM 供应商配置（supplier_config.json）读写、校验、密钥打码还原与 .bak 回滚"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from atribot.web_panel_v2.core import config_io
from atribot.web_panel_v2.core.errors import ApiError


def _is_valid_json_value(value: Any) -> bool:
    if value is None or isinstance(value, (str, int, float, bool)):
        return True
    if isinstance(value, list):
        return all(_is_valid_json_value(item) for item in value)
    if isinstance(value, dict):
        return all(isinstance(k, str) and _is_valid_json_value(v) for k, v in value.items())
    return False


def validate_supplier_config(data: Dict[str, Any]) -> None:
    if not isinstance(data, dict):
        raise ApiError("supplier.invalid_json", "供应商配置顶层必须是 JSON 对象", 400)
    api = data.get("api")
    if not isinstance(api, list) or not api:
        raise ApiError("supplier.validation_failed", "api 必须是非空数组，至少包含一个供应商", 400)

    seen_names: set[str] = set()
    for i, supplier in enumerate(api):
        if not isinstance(supplier, dict):
            raise ApiError("supplier.validation_failed", f"api[{i}] 必须是对象", 400)
        name = str(supplier.get("name") or "").strip()
        if not name:
            raise ApiError("supplier.validation_failed", f"api[{i}].name 不能为空", 400)
        if name in seen_names:
            raise ApiError("supplier.validation_failed", f"供应商名称重复：{name}", 400)
        seen_names.add(name)

        base_url = str(supplier.get("base_url") or "").strip()
        if not base_url:
            raise ApiError("supplier.validation_failed", f"供应商 {name} 的 base_url 不能为空", 400)

        api_key = supplier.get("api_key")
        if not api_key or (isinstance(api_key, list) and not any(str(k).strip() for k in api_key)):
            raise ApiError("supplier.validation_failed", f"供应商 {name} 的 api_key 不能为空", 400)

        headers = supplier.get("headers")
        if headers is not None:
            if not isinstance(headers, dict):
                raise ApiError("supplier.validation_failed", f"供应商 {name} 的 headers 必须是对象", 400)
            for key, value in headers.items():
                if not isinstance(key, str) or not key.strip():
                    raise ApiError("supplier.validation_failed", f"供应商 {name} 的 headers 键必须是非空字符串", 400)
                if value is not None and not isinstance(value, (str, int, float, bool)):
                    raise ApiError(
                        "supplier.validation_failed",
                        f"供应商 {name} 的 headers.{key} 必须是字符串/数字/布尔或 null",
                        400,
                    )

        extra_body = supplier.get("extra_body")
        if extra_body is not None:
            if not isinstance(extra_body, dict):
                raise ApiError("supplier.validation_failed", f"供应商 {name} 的 extra_body 必须是对象", 400)
            for key, value in extra_body.items():
                if not isinstance(key, str) or not key.strip():
                    raise ApiError("supplier.validation_failed", f"供应商 {name} 的 extra_body 键必须是非空字符串", 400)
                if not _is_valid_json_value(value):
                    raise ApiError(
                        "supplier.validation_failed",
                        f"供应商 {name} 的 extra_body.{key} 必须是合法 JSON 值",
                        400,
                    )

        models = supplier.get("models")
        if models is not None and not isinstance(models, dict):
            raise ApiError("supplier.validation_failed", f"供应商 {name} 的 models 必须是对象", 400)


def _summarize_suppliers(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    summaries: List[Dict[str, Any]] = []
    for item in data.get("api") or []:
        if not isinstance(item, dict):
            continue
        models: Dict[str, Dict[str, bool]] = {}
        for model_name, model_cfg in (item.get("models") or {}).items():
            cfg_obj = model_cfg if isinstance(model_cfg, dict) else {}
            models[model_name] = {
                "visual_sense": bool(cfg_obj.get("visual_sense")),
                "audio_sense": bool(cfg_obj.get("audio_sense")),
                "video_sense": bool(cfg_obj.get("video_sense")),
                "document_sense": bool(cfg_obj.get("document_sense")),
            }
        raw_key = item.get("api_key")
        key_mode = "pool" if isinstance(raw_key, list) else "single"
        summaries.append(
            {
                "name": item.get("name", ""),
                "base_url": item.get("base_url", ""),
                "key_mode": key_mode,
                "model_count": len(models),
                "models": models,
            }
        )
    return summaries


def get_supplier_config() -> Dict[str, Any]:
    cfg = config_io.get_config()
    path = Path(cfg.file_path.supplier_config_path)
    raw_text, parsed, valid = config_io.read_json_file(path)
    masked = False
    if valid and config_io.mask_secrets_enabled():
        parsed = config_io.mask_secrets("supplier", parsed)
        raw_text = json.dumps(parsed, ensure_ascii=False, indent=4)
        masked = True
    backup = path.with_suffix(path.suffix + ".bak")
    return {
        "path": str(path),
        "valid": valid,
        "masked": masked,
        "has_backup": backup.is_file(),
        "data": parsed if valid else {"api": []},
        "content": raw_text,
        "suppliers": _summarize_suppliers(parsed if valid else {}),
    }


def save_supplier_config(*, data: Optional[Dict[str, Any]] = None, content: Optional[str] = None) -> Dict[str, Any]:
    cfg = config_io.get_config()
    path = Path(cfg.file_path.supplier_config_path)

    if data is not None:
        parsed = data
    elif content is not None:
        try:
            parsed = json.loads(content)
        except Exception as exc:
            raise ApiError("supplier.invalid_json", f"JSON 语法错误：{exc}", 400) from exc
    else:
        raise ApiError("supplier.empty_body", "请提供 data 或 content", 400)

    if not isinstance(parsed, dict):
        raise ApiError("supplier.invalid_json", "供应商配置顶层必须是 JSON 对象", 400)

    if config_io.mask_secrets_enabled():
        config_io.restore_secrets("supplier", parsed, config_io.current_disk_json(path))
    else:
        for item in parsed.get("api") or []:
            if isinstance(item, dict):
                item.pop("__prev_name__", None)

    validate_supplier_config(parsed)
    backup = config_io.backup_file(path)
    config_io.write_json_file(path, parsed)
    return {
        "saved": True,
        "needs_restart": True,
        "backup": str(backup),
    }


def rollback_supplier_config() -> Dict[str, Any]:
    cfg = config_io.get_config()
    path = Path(cfg.file_path.supplier_config_path)
    backup = config_io.rollback_backup(path)
    return {
        "rolled_back": True,
        "needs_restart": True,
        "restored_from": str(backup),
    }
