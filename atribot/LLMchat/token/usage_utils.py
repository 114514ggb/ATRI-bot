"""LLM token 用量归一化与累计工具。

供应商的 usage 结构不统一：缓存命中可能位于
``prompt_tokens_details.cached_tokens``、``prompt_cache_hit_tokens`` 或
``cache_read_input_tokens``。这里统一提取到 ``cache_hit_tokens`` 字段，
并提供多轮用量的累加函数。
"""
from typing import Any, Mapping

USAGE_KEYS = ("prompt_tokens", "completion_tokens", "total_tokens", "cache_hit_tokens")


def extract_cache_hit_tokens(usage: Mapping[str, Any] | None) -> int:
    """从供应商 usage 中提取缓存命中的 token 数。"""
    if not usage:
        return 0
    if usage.get("cache_hit_tokens"):
        return usage["cache_hit_tokens"] or 0

    details = usage.get("prompt_tokens_details") or {}
    if isinstance(details, Mapping):
        cached = details.get("cached_tokens")
        if cached:
            return cached or 0

    for key in ("prompt_cache_hit_tokens", "cache_read_input_tokens"):
        value = usage.get(key)
        if value:
            return value or 0

    return 0


def normalize_usage(usage: Mapping[str, Any] | None) -> dict[str, int]:
    """把单轮 usage 归一化为统一的计数字典。"""
    usage = usage or {}
    normalized = {key: usage.get(key) or 0 for key in USAGE_KEYS}
    normalized["cache_hit_tokens"] = extract_cache_hit_tokens(usage)
    return normalized


def accumulate_usage(
    total: Mapping[str, Any] | None,
    usage: Mapping[str, Any] | None,
) -> dict[str, int]:
    """把单轮 usage 累加进累计用量字典，返回新字典。"""
    total = total or {}
    result = {key: total.get(key) or 0 for key in USAGE_KEYS}
    result["cache_hit_tokens"] = extract_cache_hit_tokens(total)
    round_usage = normalize_usage(usage)
    for key in USAGE_KEYS:
        result[key] += round_usage[key]
    return result
