"""M7.9a LLM 工具管理业务层：工具清单、本地工具热重载、在线测试调用与 tool_presets 读写"""

from __future__ import annotations

import asyncio
from copy import deepcopy
import inspect
import json
import logging
from pathlib import Path
import time
from typing import Any, Dict, List, Optional

from atribot.core.service_container import container
from atribot.web_panel_v2.core import config_io
from atribot.web_panel_v2.core.errors import ApiError

log = logging.getLogger("atri-bot.WebPanel.ext.tools")


def _tool_calls_service() -> Optional[Any]:
    if not container.exists("ToolCalls"):
        return None
    try:
        return container.get("ToolCalls")
    except Exception:
        return None


def _local_tool_needs_message_data(tool: Any) -> bool:
    try:
        return "message_data" in inspect.signature(tool.handler).parameters
    except (TypeError, ValueError):
        return True


def _serialize_tool(tc: Any, tool: Any) -> Dict[str, Any]:
    from atribot.LLMchat.MCP.tool_model import MCPTool

    is_mcp = isinstance(tool, MCPTool)
    entry: Dict[str, Any] = {
        "name": tool.name,
        "description": tool.description or "",
        "parameters": tool.parameters or {"type": "object", "properties": {}},
        "active": bool(tool.active),
        "concurrent": bool(getattr(tool, "concurrent", False)),
        "background": bool(getattr(tool, "background", False)),
        "chat_scope": getattr(tool, "chat_scope", None),
        "source": "mcp" if is_mcp else "local",
        "mcp_server": getattr(tool, "mcp_server_name", None) if is_mcp else None,
        "source_detail": None,
        "testable": True,
        "testable_reason": None,
        "presets": {},
    }
    if is_mcp:
        entry["source_detail"] = f"MCP 服务: {tool.mcp_server_name}"
    else:
        entry["source_detail"] = (
            getattr(tool, "handler_module_path", None)
            or getattr(tool.handler, "__module__", "")
            or None
        )
        if _local_tool_needs_message_data(tool):
            entry["testable"] = False
            entry["testable_reason"] = "依赖聊天消息上下文 (message_data)"

    pm = getattr(tc, "_preset_manager", None)
    if pm is not None:
        for preset_name, toolset in getattr(pm, "presets", {}).items():
            try:
                if tool.name in toolset.names():
                    entry["presets"][preset_name] = "default"
            except Exception:
                continue
        for preset_name in getattr(pm, "deferred", None) or {}:
            try:
                if tool.name in tc.get_preset_deferred_names(preset_name):
                    entry["presets"][preset_name] = "deferred"
            except Exception:
                continue
    return entry


def _sandbox_tools_info() -> Dict[str, Any]:
    try:
        from atribot.LLMchat.sandbox.manager import SandboxManager
        from atribot.LLMchat.tools.sandbox_tools import env_facts, feature_registry, sandbox_active

        names = list(feature_registry.all_known_tool_names())
        facts = env_facts(None)
        mgr = container.get_by_type(SandboxManager)
        return {
            "names": names,
            "facts": facts,
            "active": {name: sandbox_active(name, None) for name in names},
            "work_dir": facts.get("work_dir"),
            "active_env": mgr.active_env_id,
            "env_ids": mgr.env_ids(),
        }
    except Exception as exc:
        return {"names": [], "facts": {}, "active": {}, "error": str(exc)}


def list_tools() -> Dict[str, Any]:
    tc = _tool_calls_service()
    if tc is None:
        return {"available": False, "tools": [], "mcp_servers": [], "sandbox_tools": {}}

    tools: List[Dict[str, Any]] = []
    server_count: Dict[str, int] = {}
    for tool in tc._registry.func_list:
        entry = _serialize_tool(tc, tool)
        if entry["mcp_server"]:
            server_count[entry["mcp_server"]] = server_count.get(entry["mcp_server"], 0) + 1
        tools.append(entry)
    tools.sort(key=lambda x: (x["source"], x["mcp_server"] or "", x["name"]))
    mcp_servers = [{"name": n, "tool_count": c} for n, c in sorted(server_count.items())]
    return {
        "available": True,
        "tools": tools,
        "mcp_servers": mcp_servers,
        "sandbox_tools": _sandbox_tools_info(),
    }


def refresh_local_tools() -> Dict[str, Any]:
    tc = _tool_calls_service()
    if tc is None:
        raise ApiError("tools.unavailable", "ToolCalls 服务未就绪（独立开发模式或未启动）", 503)
    try:
        changed = tc.reload_local_tools()
    except Exception as exc:
        raise ApiError("tools.reload_failed", f"重载本地工具失败：{exc}", 500) from exc
    return {"status": "reloaded", "changed_tools": changed or []}


def _tool_result_to_json(result: Any) -> Any:
    if result is None:
        return None
    if isinstance(result, str):
        try:
            return json.loads(result)
        except (ValueError, TypeError):
            return result
    if hasattr(result, "model_dump"):
        try:
            return result.model_dump(mode="json")
        except Exception:
            pass
    try:
        json.dumps(result)
        return result
    except (TypeError, ValueError):
        return str(result)


async def test_invoke_tool(name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    from atribot.LLMchat.MCP.tool_model import LocalTool

    tc = _tool_calls_service()
    if tc is None:
        raise ApiError("tools.unavailable", "工具系统不可用（ToolCalls 未注册）", 503)
    tool = tc._registry.get_func(name)
    if tool is None:
        raise ApiError("tools.not_found", f"工具 '{name}' 不存在", 404)
    if isinstance(tool, LocalTool) and _local_tool_needs_message_data(tool):
        raise ApiError("tools.not_testable", f"工具 '{name}' 依赖聊天消息上下文 (message_data)，无法在面板独立测试", 400)

    start = time.monotonic()
    try:
        raw = await asyncio.wait_for(
            tc.calls(name, json.dumps(arguments or {}, ensure_ascii=False), None),
            timeout=60.0,
        )
    except asyncio.TimeoutError:
        return {"ok": False, "error": "执行超时（60 秒）", "duration_ms": 60000}
    except Exception as exc:
        return {
            "ok": False,
            "error": str(exc) or repr(exc),
            "duration_ms": int((time.monotonic() - start) * 1000),
        }
    return {
        "ok": True,
        "result": _tool_result_to_json(raw),
        "duration_ms": int((time.monotonic() - start) * 1000),
    }


def _known_mcp_server_names() -> List[str]:
    names: set[str] = set()
    try:
        cfg = config_io.get_config()
        mcp_path = Path(cfg.file_path.mcp_config)
        _, parsed, valid = config_io.read_json_file(mcp_path)
        if valid and isinstance(parsed.get("mcpServers"), dict):
            names.update(parsed["mcpServers"].keys())
    except Exception:
        pass
    if container.exists("MCP"):
        try:
            mgr = container.get("MCP")
            names.update(getattr(mgr, "mcp_client_dict", {}).keys())
            names.update(getattr(mgr, "mcp_client_event", {}).keys())
        except Exception:
            pass
    return sorted(names)


def get_tool_presets() -> Dict[str, Any]:
    cfg = config_io.get_config()
    path = Path(cfg.config_file_path)
    disk = config_io.current_disk_json(path)
    presets = deepcopy(disk.get("tool_presets") or {})
    if not presets:
        raw = getattr(cfg, "_raw_config", None) or {}
        presets = deepcopy(raw.get("tool_presets") or {})

    tc = _tool_calls_service()
    local_names: List[str] = []
    if tc is not None:
        from atribot.LLMchat.MCP.tool_model import MCPTool

        local_names = sorted(t.name for t in tc._registry.func_list if not isinstance(t, MCPTool))
    return {
        "presets": presets,
        "local_tools": local_names,
        "mcp_servers": _known_mcp_server_names(),
        "runtime_available": tc is not None,
    }


def save_tool_presets(presets: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(presets, dict):
        raise ApiError("tools.invalid_presets", "tool_presets 必须是对象", 400)
    errors = config_io.validate_tool_presets_dict({"tool_presets": presets})
    if errors:
        raise ApiError("tools.invalid_presets", "；".join(errors), 400, details={"errors": errors})

    cfg = config_io.get_config()
    path = Path(cfg.config_file_path)
    disk = config_io.current_disk_json(path)
    if not disk and isinstance(getattr(cfg, "_raw_config", None), dict):
        disk = deepcopy(cfg._raw_config)
    disk["tool_presets"] = presets

    backup = config_io.backup_file(path)
    config_io.write_json_file(path, disk)

    reloaded = False
    if container.exists("ToolCalls"):
        try:
            cfg.reload_section("tool_presets")
            reloaded = True
        except Exception as exc:
            log.warning("工具预设热重载失败（重启后生效）: %s", exc)
    else:
        try:
            cfg._raw_config["tool_presets"] = deepcopy(presets)
        except Exception:
            pass

    return {
        "saved": True,
        "backup": str(backup),
        "hot_reloaded": reloaded,
    }
