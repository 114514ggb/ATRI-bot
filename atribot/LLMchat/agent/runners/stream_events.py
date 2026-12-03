"""流式响应累加器

把 ``client_post_stream`` 产出的 ``ChatCompletionChunk`` 逐步累积成可用的
assistant 消息，同时在累积过程中产出 Agent 事件增量。

LLMCoordinator 与 SubAgentRunner 共用此实现，保证两处流式解析行为一致。
"""
import json
from typing import Any, Dict, List, Optional

from atribot.LLMchat.agent.runners.response import (
    AgentEvent,
    reasoning_delta,
    text_delta,
    tool_call_start,
)
from atribot.LLMchat.model_api.llm_types import ChatCompletion, ChatCompletionChunk


def _append_delta(current: str, delta: Optional[str]) -> str:
    """拼接流式片段，并忽略供应商重复下发的同值片段"""
    if not delta:
        return current
    if current == delta:
        return current
    return current + delta


class StreamAccumulator:
    """把流式 chunk 累积为完整消息，并按需产出增量事件

    Attributes:
        step_index: 产出的增量事件携带的步序号
        reasoning_content: 已累积的思考过程
        content: 已累积的正文
        tool_calls: 已累积的工具调用(按 index 对齐)
        usage: 最后一个 chunk 携带的用量信息
        finish_reason: 最后一个 chunk 携带的结束原因
        extra_content: Google 模型的额外元数据
    """

    def __init__(self, step_index: int = 0) -> None:
        self.step_index = step_index
        self.reasoning_content: str = ""
        self.content: str = ""
        self.tool_calls: List[Dict[str, Any]] = []
        self.usage: Optional[Dict[str, Any]] = None
        self.finish_reason: Optional[str] = None
        self.extra_content: Any = None
        self._started_tools: Dict[int, str] = {}

    @property
    def has_output(self) -> bool:
        """是否已经产出过任何可见内容(正文或思考过程)"""
        return bool(self.content or self.reasoning_content)

    def feed(self, chunk: ChatCompletionChunk) -> List[AgentEvent]:
        """消费一个流式 chunk

        Returns:
            该 chunk 触发的增量事件列表(可能为空)
        """
        events: List[AgentEvent] = []

        if usage := chunk.get("usage"):
            self.usage = usage

        choices = chunk.get("choices") or []
        if not choices:
            return events

        choice = choices[0]
        if finish_reason := choice.get("finish_reason"):
            self.finish_reason = finish_reason

        delta = choice.get("delta") or {}

        # OpenRouter / Ollama 等使用 reasoning 字段
        if dr := (delta.get("reasoning_content") or delta.get("reasoning")):
            self.reasoning_content += dr
            events.append(reasoning_delta(delta=dr, step_index=self.step_index))

        if dc := delta.get("content"):
            self.content += dc
            events.append(text_delta(delta=dc, step_index=self.step_index))

        if dtc := delta.get("tool_calls"):
            events.extend(self._merge_tool_calls(dtc))

        # 谷歌兼容字段
        if extra_content := delta.get("extra_content"):
            self.extra_content = extra_content

        return events

    def _merge_tool_calls(self, deltas: List[Dict[str, Any]]) -> List[AgentEvent]:
        """合并工具调用增量，首次拿到完整工具名时产出开始事件"""
        events: List[AgentEvent] = []

        for tool_call_delta in deltas:
            index: int = tool_call_delta.get("index", len(self.tool_calls))

            while len(self.tool_calls) <= index:
                self.tool_calls.append({
                    "id": "",
                    "type": "function",
                    "function": {"name": "", "arguments": ""},
                    "index": len(self.tool_calls),
                })

            current = self.tool_calls[index]

            current["id"] = _append_delta(current["id"], tool_call_delta.get("id"))

            if tool_call_delta.get("type"):
                current["type"] = tool_call_delta["type"]

            if function_delta := tool_call_delta.get("function"):
                current_function = current["function"]
                current_function["name"] = _append_delta(
                    current_function["name"], function_delta.get("name")
                )
                current_function["arguments"] = _append_delta(
                    current_function["arguments"], function_delta.get("arguments")
                )

            # 谷歌额外兼容
            if "extra_content" in tool_call_delta:
                current["extra_content"] = tool_call_delta["extra_content"]

            tool_name = current["function"]["name"]
            if tool_name and index not in self._started_tools:
                self._started_tools[index] = tool_name
                events.append(tool_call_start(
                    tool_name=tool_name,
                    tool_call_id=current["id"] or tool_name,
                    arguments={},
                    step_index=self.step_index,
                ))

        return events

    def is_tool_call_complete(self, tool_call: Dict[str, Any]) -> bool:
        """工具调用是否完整(id / name / 可解析的 arguments 三者齐备)"""
        function = tool_call.get("function") or {}
        if not tool_call.get("id") or not function.get("name"):
            return False
        try:
            json.loads(function.get("arguments") or "{}")
        except (json.JSONDecodeError, TypeError):
            return False
        return True

    def drop_incomplete_tool_calls(self) -> List[Dict[str, Any]]:
        """丢弃尚未完整的工具调用(流式中断的残留)

        Returns:
            被丢弃的工具调用列表
        """
        dropped = [tc for tc in self.tool_calls if not self.is_tool_call_complete(tc)]
        if dropped:
            self.tool_calls = [tc for tc in self.tool_calls if self.is_tool_call_complete(tc)]
            self._started_tools = {}
        return dropped

    def seed(self, content: str = "", reasoning_content: str = "") -> None:
        """预置已有输出作为续写起点(不会产出增量事件)"""
        self.content = content
        self.reasoning_content = reasoning_content

    def to_assistant_message(self) -> Dict[str, Any]:
        """组装为兼容非流式的 assistant 消息"""
        message: Dict[str, Any] = {"role": "assistant"}

        if self.reasoning_content:
            message["reasoning_content"] = self.reasoning_content

        if self.content:
            message["content"] = self.content

        if self.tool_calls:
            message["tool_calls"] = [
                {k: v for k, v in tc.items() if k != "index"} for tc in self.tool_calls
            ]

        if self.extra_content:
            message["extra_content"] = self.extra_content

        return message

    def to_chat_completion(self) -> ChatCompletion:
        """组装为兼容非流式的响应体"""
        choice: Dict[str, Any] = {"index": 0, "message": self.to_assistant_message()}
        if self.finish_reason:
            choice["finish_reason"] = self.finish_reason

        result: Dict[str, Any] = {"choices": [choice]}
        if self.usage:
            result["usage"] = self.usage
        return result  # type: ignore[return-value]

    def prefix_message(self) -> Optional[Dict[str, Any]]:
        """构造续写用的助手前缀消息(只保留正文,不含半截工具调用)"""
        if not self.content:
            return None
        return {"role": "assistant", "content": self.content}

    def reset(self) -> None:
        """清空全部累积状态(重试整轮时使用)"""
        self.reasoning_content = ""
        self.content = ""
        self.tool_calls = []
        self.usage = None
        self.finish_reason = None
        self.extra_content = None
        self._started_tools = {}
