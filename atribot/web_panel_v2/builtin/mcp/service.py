"""M7.8 MCP 服务配置（mcp_server.json）读写、校验、热同步与单服务启停队列投递"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from atribot.core.service_container import container
from atribot.web_panel_v2.core import config_io
from atribot.web_panel_v2.core.errors import ApiError

log = logging.getLogger("atri-bot.WebPanel.ext.mcp")


def _mcp_manager() -> Optional[Any]:
    if not container.exists("MCP"):
        return None
    try:
        return container.get("MCP")
    except Exception:
        return None


def _preset_mcp_servers() -> List[str]:
    from atribot.LLMchat.MCP.mcp_tool_manager import ToolManager

    try:
        presets = (getattr(config_io.get_config(), "_raw_config", None) or {}).get("tool_presets")
        return sorted(ToolManager.collect_preset_mcp_servers(presets))
    except Exception:
        return []


def validate_mcp_config(data: Dict[str, Any]) -> None:
    if not isinstance(data, dict):
        raise ApiError("mcp.invalid_json", "MCP 配置顶层必须是 JSON 对象", 400)
    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        raise ApiError("mcp.validation_failed", "mcpServers 必须是对象", 400)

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
                if tval is not None and (isinstance(tval, bool) or not isinstance(tval, (int, float)) or tval <= 0):
                    errors.append(f"mcpServers.{name}.{tfield} 必须是大于 0 的数字")
        else:
            cmd = server.get("command")
            if not isinstance(cmd, str) or not cmd.strip():
                errors.append(f"mcpServers.{name}.command 必须是非空字符串")

            args = server.get("args")
            if args is not None and (not isinstance(args, list) or not all(isinstance(a, str) for a in args)):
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
        raise ApiError("mcp.validation_failed", "；".join(errors), 400, details={"errors": errors})


def get_runtime_snapshot() -> Dict[str, Any]:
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


def _strip_active(cfg_item: Any) -> dict:
    out = dict(cfg_item) if isinstance(cfg_item, dict) else {}
    out.pop("active", None)
    return out


def sync_mcp_servers(before_data: Dict[str, Any], after_data: Dict[str, Any]) -> bool:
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
        log.warning("MCP 配置热同步投递失败（重启后生效）: %s", exc)
        return False


def get_mcp_config() -> Dict[str, Any]:
    cfg = config_io.get_config()
    path = Path(cfg.file_path.mcp_config)
    runtime = get_runtime_snapshot()
    backup = path.with_suffix(path.suffix + ".bak")
    if not path.is_file():
        empty = {"mcpServers": {}}
        return {
            "path": str(path),
            "exists": False,
            "valid": True,
            "masked": False,
            "has_backup": backup.is_file(),
            "data": empty,
            "content": json.dumps(empty, ensure_ascii=False, indent=4),
            "runtime": runtime,
        }
    raw_text, parsed, valid = config_io.read_json_file(path)
    masked = False
    if valid and config_io.mask_secrets_enabled():
        parsed = config_io.mask_secrets("mcp", parsed)
        raw_text = json.dumps(parsed, ensure_ascii=False, indent=4)
        masked = True
    return {
        "path": str(path),
        "exists": True,
        "valid": valid,
        "masked": masked,
        "has_backup": backup.is_file(),
        "data": parsed if valid else {"mcpServers": {}},
        "content": raw_text,
        "runtime": runtime,
    }


def save_mcp_config(*, data: Optional[Dict[str, Any]] = None, content: Optional[str] = None) -> Dict[str, Any]:
    cfg = config_io.get_config()
    path = Path(cfg.file_path.mcp_config)
    before_mcp = config_io.current_disk_json(path)

    if data is not None:
        parsed = data
    elif content is not None:
        try:
            parsed = json.loads(content)
        except Exception as exc:
            raise ApiError("mcp.invalid_json", f"JSON 语法错误：{exc}", 400) from exc
    else:
        raise ApiError("mcp.empty_body", "请提供 data 或 content", 400)

    if not isinstance(parsed, dict):
        raise ApiError("mcp.invalid_json", "MCP 配置顶层必须是 JSON 对象", 400)

    if config_io.mask_secrets_enabled():
        config_io.restore_secrets("mcp", parsed, before_mcp)
    else:
        for server in (parsed.get("mcpServers") or {}).values():
            if isinstance(server, dict):
                server.pop("__prev_name__", None)

    validate_mcp_config(parsed)
    backup = config_io.backup_file(path)
    config_io.write_json_file(path, parsed)
    reloaded = sync_mcp_servers(before_mcp, parsed)
    return {
        "saved": True,
        "backup": str(backup),
        "hot_reloaded": reloaded,
        "needs_restart": not reloaded,
    }


def rollback_mcp_config() -> Dict[str, Any]:
    cfg = config_io.get_config()
    path = Path(cfg.file_path.mcp_config)
    before_mcp = config_io.current_disk_json(path)
    backup = config_io.rollback_backup(path)
    reloaded = sync_mcp_servers(before_mcp, config_io.current_disk_json(path))
    return {
        "rolled_back": True,
        "restored_from": str(backup),
        "hot_reloaded": reloaded,
    }


def control_mcp_server(name: str, action: str) -> Dict[str, Any]:
    """对单个已配置的 MCP 服务执行立即启动/重启（init）或停止（terminate）队列投递"""
    mgr = _mcp_manager()
    if mgr is None or not hasattr(mgr, "mcp_service_queue"):
        raise ApiError("mcp.unavailable", "MCP 服务管理器未运行（独立开发模式或尚未启动）", 503)

    cfg = config_io.get_config()
    path = Path(cfg.file_path.mcp_config)
    disk = config_io.current_disk_json(path)
    servers = disk.get("mcpServers") if isinstance(disk.get("mcpServers"), dict) else {}

    if action == "stop":
        mgr.mcp_service_queue.put_nowait({"type": "terminate", "name": name})
        return {"name": name, "action": "stop", "queued": True}

    if action in ("start", "restart"):
        server_cfg = servers.get(name)
        if not isinstance(server_cfg, dict):
            raise ApiError("mcp.not_found", f"配置文件中未找到 MCP 服务 '{name}'", 404)
        mgr.mcp_service_queue.put_nowait({"type": "init", "name": name, "cfg": server_cfg})
        return {"name": name, "action": action, "queued": True}

    raise ApiError("mcp.bad_action", f"不支持的操作：{action}", 400)
