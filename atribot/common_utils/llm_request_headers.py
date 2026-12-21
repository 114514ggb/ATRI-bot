"""LLM API 自定义请求头与请求体的模板解析

配置在 supplier_config.json 每个供应商的 ``headers`` 与 ``extra_body`` 字段，支持占位符：

- ``{{session_uuid}}``：由请求的 user_id 派生的固定 UUID v4（会话隔离 / 缓存用）
- ``{{user_id}}``：请求的 user_id 原样

缺失 user_id 时，含占位符的该条字段会被跳过（不发送）；静态值照常发送。
"""

from collections.abc import Mapping
from typing import Any

from atribot.common_utils.api_identity import session_uuid_for_user

SESSION_UUID_PLACEHOLDER = "{{session_uuid}}"
"""按 user_id 派生固定 UUID v4 的占位符"""

USER_ID_PLACEHOLDER = "{{user_id}}"
"""请求侧 user_id 的占位符"""

_OMIT = object()
"""模板解析结果为空/需跳过的内部哨兵"""


def _substitute(value: str, user_id: str | int | None) -> str | None:
    """替换占位符；需要的 user_id 缺失时返回 None 表示该头不发送"""
    if SESSION_UUID_PLACEHOLDER not in value and USER_ID_PLACEHOLDER not in value:
        return value
    if user_id is None or not (uid := str(user_id)):
        return None
    value = value.replace(SESSION_UUID_PLACEHOLDER, session_uuid_for_user(uid))
    return value.replace(USER_ID_PLACEHOLDER, uid)


def _write_header(target: dict[str, str], name: str, value: str | None) -> None:
    """按大小写不敏感写入（避免同名不同大小写重复发送）；value 为 None 表示移除"""
    for existing in [key for key in target if key.lower() == name.lower()]:
        if value is not None and existing == name:
            continue
        target.pop(existing)
    if value is not None:
        target[name] = value


def resolve_request_headers(
    headers: Mapping[str, Any] | None,
    *,
    user_id: str | int | None = None,
    overrides: Mapping[str, Any] | None = None,
) -> dict[str, str]:
    """解析本次请求实际要发送的自定义请求头

    Args:
        headers: 配置中的自定义请求头(值可为任意标量,None / 空串跳过）
        user_id: 本次请求的 user_id,用于解析占位符
        overrides: 调用方覆盖的请求头；同名（大小写不敏感）覆盖配置值，
            None 或空串表示移除该请求头

    Returns:
        dict[str, str]: 解析后的请求头；没有任何自定义头时为空字典
    """
    resolved: dict[str, str] = {}

    for source, allow_remove in ((headers, False), (overrides, True)):
        if not source:
            continue
        for raw_name, raw_value in source.items():
            if not isinstance(raw_name, str) or not raw_name.strip():
                continue
            name = raw_name.strip()
            if raw_value is None or raw_value == "":
                if allow_remove:
                    _write_header(resolved, name, None)
                continue
            _write_header(resolved, name, _substitute(str(raw_value), user_id))

    return resolved


def _resolve_body_value(value: Any, user_id: str | int | None) -> Any:
    """递归解析请求体中的单个值；需要跳过时返回 ``_OMIT``"""
    if value is None:
        return _OMIT
    if isinstance(value, str):
        if value == "":
            return _OMIT
        substituted = _substitute(value, user_id)
        return _OMIT if substituted is None else substituted
    if isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, Mapping):
        if not value:
            return _OMIT
        nested: dict[str, Any] = {}
        for raw_key, raw_item in value.items():
            if not isinstance(raw_key, str) or not raw_key.strip():
                continue
            resolved_item = _resolve_body_value(raw_item, user_id)
            if resolved_item is not _OMIT:
                nested[raw_key.strip()] = resolved_item
        return nested if nested else _OMIT
    if isinstance(value, list):
        items = [
            resolved_item
            for raw_item in value
            if (resolved_item := _resolve_body_value(raw_item, user_id)) is not _OMIT
        ]
        if not items and value:
            return _OMIT
        return items
    return _OMIT


def resolve_request_body(
    extra_body: Mapping[str, Any] | None,
    *,
    user_id: str | int | None = None,
) -> dict[str, Any]:
    """解析本次聊天请求需要合并进 JSON 请求体的自定义字段

    Args:
        extra_body: 配置中的自定义请求体字段（支持标量、嵌套对象、数组及字符串占位符）
        user_id: 本次请求的 user_id,用于解析 ``{{session_uuid}}`` 与 ``{{user_id}}`` 占位符

    Returns:
        dict[str, Any]: 解析后的额外请求体字典；未配置或全部被跳过时返回空字典
    """
    if not extra_body or not isinstance(extra_body, Mapping):
        return {}

    resolved: dict[str, Any] = {}
    for raw_name, raw_value in extra_body.items():
        if not isinstance(raw_name, str) or not raw_name.strip():
            continue
        resolved_val = _resolve_body_value(raw_value, user_id)
        if resolved_val is not _OMIT:
            resolved[raw_name.strip()] = resolved_val

    return resolved
