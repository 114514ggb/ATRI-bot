"""M7.5 日志查询业务层（内存环形缓冲读取 + 落盘日志文件列表与历史过滤查询，输出统一经 redact 脱敏）"""

from __future__ import annotations

from datetime import datetime
import logging
from pathlib import Path
import re
from typing import Any, Dict, List, Optional

from atribot.web_panel_v2.core.errors import ApiError
from atribot.web_panel_v2.core.logs import StreamLogHandler
from atribot.web_panel_v2.core.response import Page
from atribot.web_panel_v2.core.security.redact import redact
from atribot.web_panel_v2.core.stream import StreamHub

DEFAULT_LOG_DIR = Path(__file__).resolve().parents[3] / "log"

_LINE_RE = re.compile(
    r"^(?P<time>\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}(?:\.\d+)?)\s+\[(?P<level>[A-Z]+)\]\s+(?P<name>[^|]+?)\s*\|\s*(?P<message>.*)$"
)
_FILE_NAME_RE = re.compile(r"^[\w.\-]+$")

LEVEL_RANK: Dict[str, int] = {
    "DEBUG": 10,
    "INFO": 20,
    "WARNING": 30,
    "WARN": 30,
    "ERROR": 40,
    "CRITICAL": 50,
}

MAX_HISTORY_LIMIT = 1000


def get_log_dir(override: Optional[Path] = None) -> Path:
    if override is not None:
        return Path(override).resolve()
    return DEFAULT_LOG_DIR.resolve()


def list_log_files(log_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    """列出日志目录下可查阅的日志文件（按修改时间倒序）"""
    folder = get_log_dir(log_dir)
    if not folder.is_dir():
        return []

    items: List[tuple[float, Dict[str, Any]]] = []
    for entry in folder.iterdir():
        if not entry.is_file() or entry.name.startswith("."):
            continue
        if not (entry.name.startswith("atri_log_") or entry.suffix == ".log"):
            continue
        try:
            st = entry.stat()
        except OSError:
            continue
        items.append(
            (
                st.st_mtime,
                {
                    "name": entry.name,
                    "size": int(st.st_size),
                    "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                    "is_current": entry.name == "atri_log_",
                },
            )
        )
    items.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in items]


def resolve_log_file(file_name: str, log_dir: Optional[Path] = None) -> Path:
    clean = (file_name or "").strip()
    if not clean or not _FILE_NAME_RE.match(clean) or clean.startswith("."):
        raise ApiError("logs.invalid_file", f"非法的日志文件名: {file_name!r}", 400)
    folder = get_log_dir(log_dir)
    target = (folder / clean).resolve()
    try:
        target.relative_to(folder)
    except ValueError as exc:
        raise ApiError("logs.invalid_file", "禁止越界访问日志目录外的文件", 400) from exc
    if target.parent != folder or not (target.name.startswith("atri_log_") or target.suffix == ".log"):
        raise ApiError("logs.invalid_file", f"不支持访问文件: {clean!r}", 400)
    if not target.is_file():
        raise ApiError("logs.not_found", f"日志文件 '{clean}' 不存在", 404)
    return target


def parse_log_file_entries(path: Path) -> List[Dict[str, Any]]:
    """把日志文件解析为结构化记录列表（多行堆栈自动归并到上一条记录，文本全部脱敏）"""
    text = path.read_text(encoding="utf-8", errors="replace")
    entries: List[Dict[str, Any]] = []
    seq = 0
    for raw_line in text.splitlines():
        m = _LINE_RE.match(raw_line)
        if m:
            seq += 1
            entries.append(
                {
                    "seq": seq,
                    "time": m.group("time"),
                    "level": m.group("level").upper(),
                    "name": m.group("name").strip(),
                    "message": redact(m.group("message")),
                }
            )
        elif entries:
            entries[-1]["message"] += "\n" + redact(raw_line)
        elif raw_line.strip():
            seq += 1
            entries.append(
                {
                    "seq": seq,
                    "time": "",
                    "level": "INFO",
                    "name": "",
                    "message": redact(raw_line),
                }
            )
    return entries


def get_memory_buffer_entries(hub: Optional[StreamHub] = None) -> List[Dict[str, Any]]:
    """从挂在根日志器上的 StreamLogHandler 读取当前内存环形缓冲"""
    root = logging.getLogger()
    for handler in root.handlers:
        if isinstance(handler, StreamLogHandler):
            if hub is None or handler.hub is hub:
                return handler.history()
    return []


def query_history_logs(
    *,
    file_name: Optional[str] = None,
    level: Optional[str] = None,
    search: Optional[str] = None,
    cursor: Optional[str] = None,
    limit: int = 200,
    hub: Optional[StreamHub] = None,
    log_dir: Optional[Path] = None,
) -> tuple[Page[Dict[str, Any]], str]:
    """查询历史日志（支持从文件末尾向前游标翻页）

    - ``file_name`` 为空或 ``"@memory"``：查询内存环形缓冲
    - 否则读取指定落盘日志文件
    - ``cursor``：取 ``seq < int(cursor)`` 的更早记录，返回结果保持按 ``seq`` 升序以便阅读
    """
    page_limit = max(1, min(int(limit or 200), MAX_HISTORY_LIMIT))
    before_seq: Optional[int] = None
    if cursor:
        try:
            before_seq = int(cursor)
        except (TypeError, ValueError) as exc:
            raise ApiError("logs.invalid_cursor", f"非法日志游标: {cursor!r}", 400) from exc

    source = (file_name or "").strip()
    if not source or source == "@memory":
        raw_entries = get_memory_buffer_entries(hub)
        resolved_source = "@memory"
    else:
        target = resolve_log_file(source, log_dir=log_dir)
        raw_entries = parse_log_file_entries(target)
        resolved_source = target.name

    min_rank = LEVEL_RANK.get((level or "").strip().upper(), 0)
    kw = (search or "").strip().casefold()

    matched: List[Dict[str, Any]] = []
    for item in raw_entries:
        seq = int(item.get("seq", 0))
        if before_seq is not None and seq >= before_seq:
            continue
        if min_rank and LEVEL_RANK.get(str(item.get("level", "INFO")).upper(), 20) < min_rank:
            continue
        if kw:
            hay = f"{item.get('time', '')} {item.get('level', '')} {item.get('name', '')} {item.get('message', '')}".casefold()
            if kw not in hay:
                continue
        matched.append(item)

    has_older = len(matched) > page_limit
    window = matched[-page_limit:] if has_older else matched
    next_cursor = str(window[0]["seq"]) if has_older and window else None
    return Page(items=window, next_cursor=next_cursor, limit=page_limit), resolved_source
