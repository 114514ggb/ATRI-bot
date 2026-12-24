from typing import Literal, Optional, get_args

from asyncpg.exceptions import UniqueViolationError

from atribot.core.service_container import container
from atribot.LLMchat.memory.memory_system import MemorySystem
from atribot.LLMchat.RAG.vector_store import MemoryCategory

VALID_CATEGORIES: tuple[str, ...] = get_args(MemoryCategory)

tool_json = {
    "name": "memory_update",
    "description": "修改或删除已有长期记忆的工具当发现旧有记忆过时、存在错误、需要补充修正或彻底删除时,根据获取的memory_id 进行原地修改更新或删除",
    "properties": {
        "memory_id": {
            "type": "integer",
            "description": "目标记忆的唯一 ID",
        },
        "action": {
            "type": "string",
            "enum": ["update", "delete"],
            "description": "操作类型：'update' 修改更新该条记忆的内容或属性（默认）；'delete' 删除该条错误或作废的旧记忆",
            "default": "update",
        },
        "content_text": {
            "type": "string",
            "description": "修改后的新记忆文本内容(需要更新才填写,不传则保留原内容)",
            "default": None
        },
        "category": {
            "type": "string",
            "enum": list(VALID_CATEGORIES),
            "description": "可选,修改记忆类型:preference、fact、experience、emotion、group_topic、knowledge、domain、guideline",
        },
        "importance": {
            "type": "integer",
            "description": "可选，修改记忆的重要度(1~10)",
            "minimum": 1,
            "maximum": 10,
        },
        "credibility": {
            "type": "integer",
            "description": "可选，修改记忆的可信度(1~10)",
            "minimum": 1,
            "maximum": 10,
        },
    },
    "required": ["memory_id"],
}


async def main(
    memory_id: int | str,
    action: Literal["update", "delete"] = "update",
    content_text: Optional[str] = None,
    category: Optional[MemoryCategory] = None,
    importance: Optional[int] = None,
    credibility: Optional[int] = None,
) -> str:
    """根据 memory_id 原地修改或删除单条长期记忆。

    Args:
        memory_id: 目标记忆的唯一正整数 ID。
        action: 操作类型，``"update"`` 更新内容/属性，``"delete"`` 删除该条记忆。
        content_text: 修改后的记忆文本；传入时自动去除首尾空白并触发语义向量重算。
        category: 修改后的记忆分类（8 种 ``MemoryCategory`` 之一）。
        importance: 修改后的重要度（1~10）。
        credibility: 修改后的可信度（1~10）。

    Returns:
        str: 执行结果提示文本（成功摘要或可读的校验/冲突错误信息）。
    """
    try:
        target_id = int(memory_id)
    except (TypeError, ValueError):
        return f"记忆操作失败：无效的 memory_id '{memory_id}'，必须为整数"

    if target_id <= 0:
        return "记忆操作失败:memory_id 必须为正整数"

    memory_system = container.get_by_type(MemorySystem)

    if action == "delete":
        deleted = await memory_system.delete_memory(target_id)
        if not deleted:
            return f"未找到 memory_id={target_id} 的记忆，删除失败（请先通过 memory_search 确认正确的 memory_id）"
        return f"已成功删除记忆 (memory_id={target_id})"

    if action != "update":
        return f"记忆操作失败：不支持的 action '{action}'，仅支持 'update' 或 'delete'"

    cleaned_text: str | None = None
    if content_text is not None:
        cleaned_text = content_text.strip()
        if not cleaned_text:
            return "记忆修改失败:content_text 不能为空白字符串；如需移除该记忆请使用 action='delete'"

    if category is not None and category not in VALID_CATEGORIES:
        return f"记忆修改失败：无效的 category '{category}'，可选值为 {', '.join(VALID_CATEGORIES)}"

    scores: dict[str, int | None] = {"importance": None, "credibility": None}
    for name, raw in (("importance", importance), ("credibility", credibility)):
        if raw is not None:
            val = int(raw)
            if not 1 <= val <= 10:
                return f"记忆修改失败:{name} 必须在 1~10 之间，当前值 {raw}"
            scores[name] = val

    updated_fields = [
        label
        for label, present in (
            (f"内容='{cleaned_text}'", cleaned_text is not None),
            (f"category={category}", category is not None),
            (f"importance={scores['importance']}", scores["importance"] is not None),
            (f"credibility={scores['credibility']}", scores["credibility"] is not None),
        )
        if present
    ]
    if not updated_fields:
        return "记忆修改失败:action='update' 时至少需要提供 content_text、category、importance、credibility 中的一项"

    try:
        updated = await memory_system.update_memory(
            target_id,
            event=cleaned_text,
            category=category,
            importance=scores["importance"],
            credibility=scores["credibility"],
        )
    except UniqueViolationError:
        return (
            f"记忆修改失败：修改后的内容与该用户现有的另一条记忆完全重复 (memory_id={target_id})"
            f"若本条旧记忆已冗余，可改用 action='delete' 将其删除"
        )

    if not updated:
        return f"未找到 memory_id={target_id} 的记忆，修改失败(请确认memory_id的正确性)"

    return f"成功更新记忆 (memory_id={target_id}):{', '.join(updated_fields)}"
