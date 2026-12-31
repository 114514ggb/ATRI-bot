"""M7.11 交互终端业务层（主机 Shell 终端与沙盒环境终端会话、Tab 补全与审计日志）"""

from __future__ import annotations

import asyncio
import getpass
import logging
import os
import re
import socket
import subprocess
import sys
import time
from typing import Any, Callable, Dict, List, Optional

from atribot.core.service_container import container
from atribot.LLMchat.sandbox.stream_exec import LocalCommandStream

log = logging.getLogger("atri-bot.Terminal")

IS_WINDOWS = sys.platform == "win32"
CMD_TIMEOUT = 600
COMPLETION_LIMIT = 100

_UNIX_BUILTINS = (
    "cd", "ls", "pwd", "echo", "cat", "grep", "rm", "cp", "mv", "mkdir", "rmdir", "touch",
    "chmod", "chown", "ps", "kill", "top", "df", "du", "tar", "curl", "wget", "ssh", "scp",
    "nano", "vim", "head", "tail", "wc", "find", "sed", "awk", "sort", "uniq", "man", "which",
    "env", "export", "source", "alias", "history", "clear", "exit", "sudo", "systemctl",
    "journalctl", "apt", "apt-get", "yum", "dnf", "pacman", "docker", "git", "python", "python3",
    "pip", "pip3", "node", "npm", "uv",
)

_WIN_BUILTINS = (
    "cd", "dir", "echo", "type", "copy", "del", "ren", "md", "rd", "move", "cls", "set", "ver",
    "where", "findstr", "more", "tasklist", "taskkill", "exit", "rem", "mklink", "robocopy",
    "attrib", "chcp", "color", "title", "call", "start", "pause", "shift", "for", "if", "goto",
    "pushd", "popd", "setlocal", "endlocal", "sc", "net", "reg", "schtasks", "curl", "tar", "uv",
)

_commands_cache: Optional[frozenset[str]] = None


def scan_path_commands() -> frozenset[str]:
    global _commands_cache
    if _commands_cache is not None:
        return _commands_cache
    names = set(_WIN_BUILTINS if IS_WINDOWS else _UNIX_BUILTINS)
    exts = {e.lower() for e in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";")} if IS_WINDOWS else set()
    for path_dir in os.environ.get("PATH", "").split(os.pathsep):
        if not path_dir:
            continue
        try:
            with os.scandir(path_dir) as it:
                for entry in it:
                    try:
                        if IS_WINDOWS:
                            stem, ext = os.path.splitext(entry.name)
                            if ext.lower() in exts and stem:
                                names.add(stem.lower())
                        elif entry.is_file() and os.access(entry.path, os.X_OK):
                            names.add(entry.name)
                    except OSError:
                        continue
        except OSError:
            continue
    names.discard("")
    _commands_cache = frozenset(names)
    return _commands_cache


def complete_host_path(msg: Dict[str, Any], cwd: str) -> List[Dict[str, Any]]:
    frag = str(msg.get("frag") or "")
    frag_match = frag.lower() if IS_WINDOWS else frag

    if msg.get("first"):
        names = sorted(scan_path_commands())
        return [
            {"name": n, "dir": False}
            for n in names
            if (n.lower().startswith(frag_match) if IS_WINDOWS else n.startswith(frag))
        ][:COMPLETION_LIMIT]

    dir_part = str(msg.get("dir") or "").strip().strip('"')
    if dir_part.startswith("~"):
        base = os.path.expanduser(dir_part)
    else:
        base = dir_part if os.path.isabs(dir_part) else os.path.join(cwd, dir_part)
    base = os.path.normpath(base)
    if not os.path.isdir(base):
        return []

    items: List[Dict[str, Any]] = []
    try:
        with os.scandir(base) as it:
            for entry in it:
                name = entry.name
                matched = name.lower().startswith(frag_match) if IS_WINDOWS else name.startswith(frag)
                if not matched:
                    continue
                if name.startswith(".") and not frag.startswith("."):
                    continue
                try:
                    is_dir = entry.is_dir()
                except OSError:
                    is_dir = False
                items.append({"name": name, "dir": is_dir})
                if len(items) >= 300:
                    break
    except OSError:
        return []
    items.sort(key=lambda x: (not x["dir"], x["name"].lower()))
    return items[:COMPLETION_LIMIT]


async def build_host_hello(cwd: str) -> Dict[str, Any]:
    try:
        user = await asyncio.to_thread(getpass.getuser)
    except Exception:
        user = "?"
    commands = await asyncio.to_thread(lambda: sorted(scan_path_commands())[:4000])
    return {
        "type": "hello",
        "target": "host",
        "platform": sys.platform,
        "isWindows": IS_WINDOWS,
        "cwd": cwd,
        "home": os.path.expanduser("~"),
        "user": user,
        "host": socket.gethostname(),
        "sep": os.sep,
        "commands": commands,
    }


def list_terminal_targets() -> Dict[str, Any]:
    """返回终端可选目标：宿主机 + 已启用的沙盒环境列表"""
    targets: List[Dict[str, Any]] = [
        {"id": "host", "label": f"宿主机终端 ({socket.gethostname()})", "kind": "host", "available": True}
    ]
    active_sandbox = ""
    try:
        from atribot.LLMchat.sandbox.manager import SandboxManager

        mgr = container.get_by_type(SandboxManager)
        active_sandbox = mgr.active_env_id
        for eid in mgr.env_ids():
            slot = mgr.get_slot(eid)
            if slot is None or not slot.profile.enabled:
                continue
            running = bool(slot.instance and slot.instance.is_running)
            targets.append(
                {
                    "id": f"sandbox:{eid}",
                    "env_id": eid,
                    "label": f"沙盒: {slot.profile.display or eid} ({'运行中' if running else '按需拉起'})",
                    "kind": "sandbox",
                    "running": running,
                    "available": True,
                }
            )
    except Exception:
        pass
    return {"targets": targets, "active_sandbox": active_sandbox}


class HostTerminalSession:
    def __init__(self) -> None:
        self.cwd = os.path.expanduser("~")
        self.busy = False
        self.stream: Optional[LocalCommandStream] = None

    async def run(self, send_json: Callable[[Dict[str, Any]], Any], cmd: str) -> None:
        self.busy = True
        started = time.monotonic()
        code = -1
        try:
            clean = cmd.replace("\r", " ").replace("\n", " ").strip()
            if not clean:
                code = 0
                return

            if IS_WINDOWS and (m := re.fullmatch(r"([A-Za-z]):\\?", clean)):
                root = f"{m.group(1).upper()}:\\"
                if os.path.isdir(root):
                    self.cwd = root
                code = 0
                return

            spawn_kwargs = (
                {"creationflags": subprocess.CREATE_NO_WINDOW}
                if IS_WINDOWS
                else {"start_new_session": True}
            )
            stream = LocalCommandStream(
                cwd=self.cwd,
                posix=not IS_WINDOWS,
                timeout=CMD_TIMEOUT,
                spawn_kwargs=spawn_kwargs,
            )
            stream.start(clean, lambda text: send_json({"type": "output", "data": text}))
            self.stream = stream
            code = await stream.wait()
            if stream.new_cwd and os.path.isdir(stream.new_cwd):
                self.cwd = os.path.normpath(stream.new_cwd)
        finally:
            if self.stream is not None:
                self.stream.kill()
            self.stream = None
            self.busy = False
            await send_json(
                {
                    "type": "exit",
                    "code": code,
                    "ms": round((time.monotonic() - started) * 1000),
                    "cwd": self.cwd,
                }
            )

    def kill(self) -> None:
        if self.stream is not None:
            self.stream.kill()


class SandboxTerminalSession:
    def __init__(self, sandbox: Any, env_id: str, unpin: Optional[Callable[[], None]] = None) -> None:
        self.sandbox = sandbox
        self.env_id = env_id
        self.cwd = sandbox.panel_terminal_info().get("cwd", "/")
        self.busy = False
        self.handle: Optional[Any] = None
        self.unpin = unpin

    def hello_payload(self) -> Dict[str, Any]:
        return {"type": "hello", "target": f"sandbox:{self.env_id}", "commands": [], **self.sandbox.panel_terminal_info()}

    async def run(self, send_json: Callable[[Dict[str, Any]], Any], cmd: str) -> None:
        self.busy = True
        started = time.monotonic()
        code = -1
        try:
            async def send_out(text: str) -> None:
                await send_json({"type": "output", "data": text})

            try:
                handle = await self.sandbox.panel_exec_stream(cmd, send_out, cwd=self.cwd)
            except NotImplementedError:
                await send_out("[atri] 当前沙盒后端不支持终端执行\n")
                return
            except RuntimeError as exc:
                await send_out(f"[atri] 沙盒不可用：{exc}\n")
                return

            self.handle = handle
            code = await handle.wait()
            if handle.new_cwd:
                self.cwd = handle.new_cwd
        except Exception as exc:
            await send_json({"type": "output", "data": f"\n[atri] 执行出错：{exc}\n"})
            code = -1
        finally:
            self.handle = None
            self.busy = False
            await send_json(
                {
                    "type": "exit",
                    "code": code,
                    "ms": round((time.monotonic() - started) * 1000),
                    "cwd": self.cwd,
                }
            )

    def kill(self) -> None:
        if self.handle is not None:
            self.handle.kill()

    def close(self) -> None:
        self.kill()
        if self.unpin is not None:
            self.unpin()
            self.unpin = None
