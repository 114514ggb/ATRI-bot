"""连续重复工具调用检测

当模型在单轮工具循环中连续多次调用同一工具时(参数可以不同),
在该次工具结果末尾追加一次提示,要求其确认重复调用是否必要。

检测器由调用方(主聊天 ``LLMCoordinator.tool_calls_while`` 与 Agent
``SubAgentRunner``)各自持有一个实例,因此计数只在单轮对话内累计。
"""

import re
from typing import TYPE_CHECKING, Any, Sequence

from atribot.core.type.llm_message_types import ChatContent, TextContentPart
from atribot.LLMchat.agent.message import MessageSegment as AgentMessageSegment
from atribot.LLMchat.agent.message import TextSegment, ToolMessage

if TYPE_CHECKING:
    from atribot.LLMchat.agent.message import MessageSegment

REPEAT_CALL_THRESHOLD = 3
"""连续调用同一工具的提示阈值"""

_FINAL_ROUND_HINT_RE = re.compile(
    r"(?:\n\n)?<max_tool_rounds_hint>.*?</max_tool_rounds_hint>",
    re.DOTALL,
)


def build_repeat_hint(tool_name: str, streak: int) -> str:
    """构建注入给模型的重复调用提示文本

    Args:
        tool_name: 被重复调用的工具名
        streak: 当前连续调用次数

    Returns:
        str: 提示文本
    """
    return (
        "<repeat_tool_hint>"
        f"你已连续多次调用工具「{tool_name}」。"
        "请先确认继续调用是否必要:若已有结果足够完成任务,请立即停止调用工具并直接给出结论;"
        "若确实需要继续,请调整参数或换用其他方式,避免无意义的重复调用。"
        "</repeat_tool_hint>"
    )


def build_final_round_hint(max_rounds: int) -> str:
    """构建到达工具调用轮数上限前(倒数第二轮结束时)注入给模型的提示文本

    Args:
        max_rounds: 允许的最大轮数上限

    Returns:
        str: 提示文本
    """
    return (
        "<max_tool_rounds_hint>"
        f"注意：下一轮将达到工具调用最大轮数上限（共 {max_rounds} 轮）。"
        "请在下一轮停止调用任何工具，直接基于目前已获取的信息给出最终回答；"
        "如果当前信息仍不足以完全完成任务，请在回答中如实说明已完成的进展、现有结论以及尚未完成的部分与原因"
        "</max_tool_rounds_hint>"
    )


def is_penultimate_round(current_round: int, max_rounds: int) -> bool:
    """判断当前是否为到达最大轮数前的倒数第二轮（下一轮即最后一轮）

    Args:
        current_round: 当前 0-based 轮次索引
        max_rounds: 允许的最大轮数上限

    Returns:
        bool: 当 ``max_rounds >= 2`` 且 ``current_round == max_rounds - 2`` 时返回 True
    """
    return max_rounds >= 2 and current_round == max_rounds - 2


def append_hint_to_output(
    content: ChatContent | Sequence[MessageSegment],
    hint: str,
) -> ChatContent | list[MessageSegment]:
    """把提示追加到工具结果尾部

    提示直接作为工具结果的一部分返回,不额外插入一条消息,
    因此不会打断 assistant tool_calls 与 tool 消息的对应关系。

    Args:
        content: 工具输出(纯文本、MessageSegment 列表或 OpenAI 内容段列表)
        hint: 提示文本

    Returns:
        追加提示后的工具输出
    """
    if isinstance(content, str):
        return f"{content}\n\n{hint}" if content else hint

    if not content:
        return [TextSegment(hint)]

    if isinstance(content[0], AgentMessageSegment):
        sep_hint = f"\n\n{hint}" if any(isinstance(seg, TextSegment) and seg.text for seg in content) else hint
        return [*content, TextSegment(sep_hint)]

    sep_hint = (
        f"\n\n{hint}"
        if any(isinstance(part, dict) and part.get("type") == "text" and part.get("text") for part in content)
        else hint
    )
    text_part: TextContentPart = {"type": "text", "text": sep_hint}
    return [*content, text_part]


def strip_final_round_hint(
    content: ChatContent | Sequence[MessageSegment],
) -> ChatContent | list[MessageSegment]:
    """剥离工具输出末尾临时注入的 ``<max_tool_rounds_hint>`` 提示标签

    用于抢占继承清洗或写回长期共享历史时，避免将单轮收尾指令带入后续对话轮次。

    Args:
        content: 工具输出(纯文本、MessageSegment 列表或 OpenAI 内容段列表)

    Returns:
        剥离收尾提示后的工具输出（未包含该标签时原样返回）
    """
    if isinstance(content, str):
        if "<max_tool_rounds_hint>" not in content:
            return content
        return _FINAL_ROUND_HINT_RE.sub("", content)

    if not content:
        return list(content)

    if isinstance(content[0], AgentMessageSegment):
        changed = False
        cleaned_segments: list[MessageSegment] = []
        for seg in content:
            if isinstance(seg, TextSegment) and "<max_tool_rounds_hint>" in seg.text:
                changed = True
                new_text = _FINAL_ROUND_HINT_RE.sub("", seg.text)
                if new_text:
                    cleaned_segments.append(TextSegment(new_text))
            else:
                cleaned_segments.append(seg)
        return cleaned_segments if changed else list(content)

    changed = False
    cleaned_parts: list[Any] = []
    for part in content:
        if isinstance(part, dict) and part.get("type") == "text":
            raw_text = str(part.get("text") or "")
            if "<max_tool_rounds_hint>" in raw_text:
                changed = True
                new_text = _FINAL_ROUND_HINT_RE.sub("", raw_text)
                if new_text:
                    cleaned_parts.append({**part, "text": new_text})
                continue
        cleaned_parts.append(part)
    return cleaned_parts if changed else list(content)


def strip_hint_from_tool_message(msg: ToolMessage) -> ToolMessage:
    """返回剥离收尾提示后的工具消息（未包含提示时原样返回同一对象）"""
    cleaned = strip_final_round_hint(msg.content)
    if cleaned == msg.content:
        return msg
    return ToolMessage(name=msg.name, tool_call_id=msg.tool_call_id, content=cleaned)


class ToolRepeatGuard:
    """连续重复工具调用检测器

    每次工具调用后调用 :meth:`observe`;当同一工具连续出现
    ``threshold`` 次时返回提示文本,不要求参数完全相同。
    同一连续序列只提示一次;工具名发生变化即重置计数。
    """

    def __init__(self, threshold: int = REPEAT_CALL_THRESHOLD) -> None:
        """初始化检测器

        Args:
            threshold: 连续调用同一工具的提示阈值(至少为 2)
        """
        if threshold < 2:
            raise ValueError("threshold 必须大于等于 2")

        self.threshold: int = threshold
        self._last_tool: str | None = None
        self._streak: int = 0
        self._hinted: bool = False

    def observe(self, tool_name: str) -> str | None:
        """记录一次工具调用

        Args:
            tool_name: 工具名

        Returns:
            str | None: 达到阈值且本连续序列尚未提示时返回提示文本,否则返回 None
        """
        if tool_name == self._last_tool:
            self._streak += 1
        else:
            self._last_tool = tool_name
            self._streak = 1
            self._hinted = False

        if self._streak >= self.threshold and not self._hinted:
            self._hinted = True
            return build_repeat_hint(tool_name, self._streak)

        return None

    def reset(self) -> None:
        """重置检测状态(新的一轮工具循环开始时调用)"""
        self._last_tool = None
        self._streak = 0
        self._hinted = False
