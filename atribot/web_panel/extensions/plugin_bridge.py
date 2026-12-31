"""M6.14 与 PluginManager 的面板联动桥接

活跃的 ``PanelState``（由 ``PanelServer`` 或测试应用在 lifespan 中激活）登记在进程级集合中；
``PluginLoader`` 加载 / 卸载 / 重载带 ``panel = PanelExtension(...)`` 属性的插件时，
通过本模块的钩子自动在所有活跃面板实例中同步注册或移除该面板扩展。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Dict, List

from .spec import PanelExtension

if TYPE_CHECKING:
    from ..core.deps import PanelState

log = logging.getLogger("atri-bot.WebPanel.PluginBridge")

_ACTIVE_STATES: Dict[int, "PanelState"] = {}


def attach_panel_state(state: "PanelState") -> None:
    _ACTIVE_STATES[id(state)] = state


def detach_panel_state(state: "PanelState") -> None:
    _ACTIVE_STATES.pop(id(state), None)


def active_panel_states() -> List["PanelState"]:
    return list(_ACTIVE_STATES.values())


async def notify_plugin_loaded(plugin: Any) -> None:
    """插件加载完成钩子：若声明了 ``plugin.panel``，同步接入所有活跃面板实例"""
    panel = getattr(plugin, "panel", None)
    if not isinstance(panel, PanelExtension):
        return
    for state in list(_ACTIVE_STATES.values()):
        try:
            await state.loader.register_plugin_panel(plugin)
        except Exception as exc:
            log.exception("同步插件 '%s' 的面板扩展 '%s' 失败", plugin, panel.id, exc_info=exc)


async def notify_plugin_unloaded(plugin: Any) -> None:
    """插件卸载钩子：若声明了 ``plugin.panel``，从所有活跃面板实例排空移除"""
    panel = getattr(plugin, "panel", None)
    if not isinstance(panel, PanelExtension):
        return
    for state in list(_ACTIVE_STATES.values()):
        try:
            await state.loader.unregister_plugin_panel(plugin)
        except Exception as exc:
            log.exception("卸载插件 '%s' 的面板扩展 '%s' 失败", plugin, panel.id, exc_info=exc)
