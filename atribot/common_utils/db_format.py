"""
atri_memory 查询结果格式化工具
"""
from datetime import datetime
from typing import List

from asyncpg import Record


def _ts(ts: int | float | None) -> str:
    """将 Unix 时间戳格式化为可读日期时间字符串。

    Args:
        ts: Unix 时间戳（秒），可为 ``None`` 或 0。

    Returns:
        str: ``YYYY-MM-DD HH:MM:SS`` 格式的时间字符串；输入为空时返回 ``"None"``。
    """
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S") if ts else "None"


def format_memory_records(records: List[Record]) -> str:
    """把 atri_memory 查询结果格式化成 AI 易读的文本。

    显示字段:memory_id, user_id, group_id, event_time, event, category, importance, credibility

    每条格式：
        #1 [memory_id:42] 用户:123456 群组:654321 [2025-06-01 10:00:00][preference/重要:6/可信:8]:喜欢吃拉面

    Args:
        records: 查询返回的asyncpg.Record 列表

    Returns:
        格式化后的多行字符串records 为空时返回 "(无数据)"
    """
    if not records:
        return "(无数据)"

    lines = []
    for i, r in enumerate(records, 1):
        memory_id = r.get("memory_id")
        id_part = f"[memory_id:{memory_id}] " if memory_id is not None else ""
        src = " ".join(
            label
            for label, val in ((f"用户:{r.get('user_id')}", r.get("user_id")), (f"群组:{r.get('group_id')}", r.get("group_id")))
            if val
        ) or "知识库"
        meta_parts = [
            label
            for label, val in (
                (str(r.get("category")), r.get("category")),
                (f"重要:{r.get('importance')}", r.get("importance")),
                (f"可信:{r.get('credibility')}", r.get("credibility")),
            )
            if val is not None
        ]
        meta_str = f"[{'/'.join(meta_parts)}]" if meta_parts else ""

        lines.append(f"#{i} {id_part}{src} [{_ts(r.get('event_time'))}]{meta_str}:{r.get('event', '')}")

    return "\n".join(lines)