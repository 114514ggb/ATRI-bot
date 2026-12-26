"""沙盒环境事实查询辅助函数（供管理面板展示当前环境状态与工具启用表）"""

from typing import Any

from atribot.LLMchat.tools.sandbox_tools import runtime
from atribot.LLMchat.tools.sandbox_tools.feature_base import (
    env_tool_cache,
    feature_registry,
)

SANDBOX_TOOL_NAMES: tuple[str, ...] = feature_registry.all_known_tool_names()


def env_facts(env_id: str | None = None) -> dict[str, Any]:
    """获取指定环境（默认全局 ``active`` 环境）的 ``EnvDescriptor`` 事实字典。

    Args:
        env_id: 目标环境标识，为 ``None`` 时取全局激活环境。

    Returns:
        供面板与调试接口展示的环境事实字典。
    """
    return runtime.get_descriptor(env_id).to_facts_dict()


def sandbox_active(tool_name: str | None = None, env_id: str | None = None) -> bool:
    """判断沙盒整体或指定沙盒工具在目标环境下是否满足能力契约并处于启用状态。

    Args:
        tool_name: 工具名称；为空时仅检查目标环境自身是否可用。
        env_id: 目标环境标识，为 ``None`` 时取全局激活环境。

    Returns:
        环境可用且（若指定了 ``tool_name``）该工具激活时返回 ``True``。
    """
    desc = runtime.get_descriptor(env_id)
    if not desc.available:
        return False
    if not tool_name:
        return True
    bound = env_tool_cache.get_bundle(desc).tools.get(tool_name)
    return bound.active if bound is not None else desc.is_tool_enabled(tool_name)