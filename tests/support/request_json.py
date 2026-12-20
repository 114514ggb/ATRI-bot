"""真实聊天请求快照的加载、校验与离线重放辅助。

该文件是一份 OpenAI Chat Completions 请求快照，不是 OneBot 事件。
这里只负责把快照转换成测试需要的请求、响应脚本和工具假实现，
不修改生产代码，也不访问真实 LLM。
"""

from __future__ import annotations

import copy
import datetime
import html
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from atribot.core.platform.onebot.cqcode import cq_to_segments
from atribot.core.type.llm_message_types import ChatMessages
from atribot.LLMchat.agent.context.context import ChatContext
from atribot.LLMchat.LLM_supervisor import GenerationRequestSimplify
from atribot.LLMchat.MCP.tool_model import LocalTool, ToolSet
from tests.support.fakes import FakeToolCalls

REQUEST_JSON_PATH = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "chat_request.json"
"""真实聊天请求快照（图片已替换为最小占位图）。"""

FAKE_USAGE = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
"""脚本化响应使用的固定 token 用量。"""

_EXPECTED_TOOL_NAMES = (
    "load_skill_prompt",
    "memory_search",
    "memory_storage",
    "tool_search",
    "mock_web_search",
    "sub_agent",
)


@dataclass(slots=True)
class RequestSnapshot:
    """一份已校验的 OpenAI 请求快照。"""

    source_path: Path
    model: str
    messages: ChatMessages
    tools: list[dict[str, Any]]
    parameters: dict[str, Any]
    user_id: str

    @classmethod
    def load(cls, path: Path = REQUEST_JSON_PATH) -> "RequestSnapshot":
        """读取并校验真实请求快照。"""
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError(f"{path} 顶层必须是 JSON object")

        model = payload.get("model")
        messages = payload.get("messages")
        tools = payload.get("tools")
        user_id = payload.get("user_id")
        if not isinstance(model, str) or not model:
            raise ValueError(f"{path} 缺少有效 model")
        if not isinstance(messages, list) or not messages:
            raise ValueError(f"{path} 缺少有效 messages")
        if not isinstance(tools, list) or not tools:
            raise ValueError(f"{path} 缺少有效 tools")
        if not isinstance(user_id, str) or not user_id:
            raise ValueError(f"{path} 缺少有效 user_id")

        parameters = {
            key: copy.deepcopy(value)
            for key, value in payload.items()
            if key not in {"model", "messages", "tools", "user_id"}
        }
        snapshot = cls(
            source_path=path,
            model=model,
            messages=copy.deepcopy(messages),
            tools=copy.deepcopy(tools),
            parameters=parameters,
            user_id=user_id,
        )
        snapshot.validate()
        return snapshot

    def validate(self) -> None:
        """校验消息、工具和历史函数调用配对。"""
        if len(self.messages) != 20:
            raise ValueError(f"真实请求应包含 20 条消息，实际 {len(self.messages)} 条")
        if self.messages[0].get("role") != "system":
            raise ValueError("真实请求第一条消息应为 system")

        tool_names = tuple(
            tool.get("function", {}).get("name")
            for tool in self.tools
            if tool.get("type") == "function"
        )
        if tool_names != _EXPECTED_TOOL_NAMES:
            raise ValueError(f"真实请求工具列表不符合预期: {tool_names!r}")

        call_ids = {call["id"] for call in self.tool_call_message.get("tool_calls", [])}
        result_ids = {message.get("tool_call_id") for message in self.tool_messages}
        if len(call_ids) != 2 or call_ids != result_ids:
            raise ValueError(f"历史 tool_call 与 tool 消息未正确配对: {call_ids!r} != {result_ids!r}")

        final_content = self.final_action_message.get("content")
        if not isinstance(final_content, str) or '"actions"' not in final_content:
            raise ValueError("真实请求缺少最终 actions JSON")

        last_content = self.messages[-1].get("content")
        if not isinstance(last_content, list):
            raise ValueError("真实请求最后一条 user 消息应为多模态 content 列表")
        image_parts = [part for part in last_content if part.get("type") == "image_url"]
        if len(image_parts) != 2:
            raise ValueError(f"真实请求最后一条消息应包含 2 张图片，实际 {len(image_parts)} 张")
        for part in image_parts:
            url = part.get("image_url", {}).get("url", "")
            if not url.startswith("data:image/jpeg;base64,"):
                raise ValueError("真实请求图片应为 JPEG data URI")

    @property
    def tool_call_message(self) -> dict[str, Any]:
        """历史中发起两次 ``mock_web_search`` 的 assistant 消息。"""
        for message in self.messages:
            calls = message.get("tool_calls") or []
            if message.get("role") == "assistant" and any(
                call.get("function", {}).get("name") == "mock_web_search" for call in calls
            ):
                return message
        raise ValueError("真实请求中未找到 mock_web_search tool call")

    @property
    def tool_messages(self) -> list[dict[str, Any]]:
        """历史中的两条工具结果消息。"""
        return [message for message in self.messages if message.get("role") == "tool"]

    @property
    def final_action_message(self) -> dict[str, Any]:
        """工具结果之后的最终 actions 回复。"""
        tool_indexes = [index for index, message in enumerate(self.messages) if message.get("role") == "tool"]
        if not tool_indexes:
            raise ValueError("真实请求中未找到 tool 消息")
        for message in self.messages[max(tool_indexes) + 1 :]:
            content = message.get("content")
            if message.get("role") == "assistant" and isinstance(content, str) and '"actions"' in content:
                return message
        raise ValueError("真实请求中未找到最终 actions 回复")

    @property
    def group_id(self) -> int:
        """从最后一条消息的环境说明中提取群号。"""
        text = self._last_text()
        match = re.search(r"群号是(\d+)", text)
        if not match:
            raise ValueError("无法从真实请求提取群号")
        return int(match.group(1))

    @property
    def bot_id(self) -> int:
        """从最后一条消息的环境说明中提取 Bot QQ 号。"""
        text = self._last_text()
        match = re.search(r"你的QQ号是:(\d+)", text)
        if not match:
            raise ValueError("无法从真实请求提取 Bot QQ 号")
        return int(match.group(1))

    @property
    def group_event(self) -> dict[str, Any]:
        """把快照中的第一条群消息还原成 OneBot 原始事件。"""
        message = self.messages[2]
        content = message.get("content")
        if not isinstance(content, str):
            raise ValueError("快照第一条群消息应为纯文本")
        match = re.search(r"<MESSAGE\b([^>]*)>(.*?)</MESSAGE>", content, re.DOTALL)
        if not match:
            raise ValueError("快照第一条群消息缺少 MESSAGE 标签")
        attrs = {
            key: html.unescape(value)
            for key, value in re.findall(r'([A-Za-z_][A-Za-z0-9_]*)="([^"]*)"', match.group(1))
        }
        user_match = re.search(r"<user_message>(.*?)</user_message>", match.group(2), re.DOTALL)
        if not user_match:
            raise ValueError("快照第一条群消息缺少 user_message 标签")
        user_message = html.unescape(user_match.group(1))
        timestamp = int(datetime.datetime.strptime(attrs["time"], "%Y-%m-%d %H:%M:%S").timestamp())
        user_id = int(attrs["user_id"])
        return {
            "post_type": "message",
            "message_type": "group",
            "sub_type": "normal",
            "self_id": self.bot_id,
            "group_id": self.group_id,
            "user_id": user_id,
            "message_id": int(attrs["message_id"]),
            "time": timestamp,
            "message": cq_to_segments(user_message),
            "raw_message": user_message,
            "sender": {
                "user_id": user_id,
                "nickname": attrs.get("nickname", ""),
                "card": attrs.get("sender_card", ""),
                "role": attrs.get("sender_role", "member"),
            },
        }

    def build_generation_request(
        self,
        *,
        messages: ChatMessages | None = None,
        stream: bool | None = None,
        model_api: Any | None = None,
        message_data: Any | None = None,
    ) -> GenerationRequestSimplify:
        """将快照转换为 ``LLMCoordinator`` 请求。"""
        parameters = copy.deepcopy(self.parameters)
        if stream is not None:
            parameters["stream"] = stream
        raw_messages = copy.deepcopy(self.messages if messages is None else messages)
        return GenerationRequestSimplify(
            model=self.model,
            messages=ChatContext.from_openai_dicts(raw_messages, user_max_record=-1),
            increment_messages=ChatContext(),
            model_api=model_api,
            tool_json=ToolSet(name="request_json"),
            parameter=parameters,
            user_id=self.user_id,
            message_data=message_data,
            visual_sense=True,
        )

    def tool_result_for_query(self, query: str) -> str:
        """按历史搜索查询返回对应的真实工具结果。"""
        for call in self.tool_call_message.get("tool_calls", []):
            function = call.get("function") or {}
            if function.get("name") != "mock_web_search":
                continue
            arguments = json.loads(function.get("arguments") or "{}")
            if arguments.get("query") != query:
                continue
            for message in self.tool_messages:
                if message.get("tool_call_id") == call.get("id"):
                    return str(message.get("content", ""))
        raise KeyError(f"真实请求中没有 query={query!r} 的搜索结果")

    def _last_text(self) -> str:
        content = self.messages[-1].get("content")
        if not isinstance(content, list):
            raise ValueError("最后一条消息不是多模态内容")
        return "\n".join(str(part.get("text", "")) for part in content if part.get("type") == "text")


class RequestJsonToolCalls(FakeToolCalls):
    """使用真实工具 schema 和真实执行引擎的离线工具管理器。"""

    def __init__(self, snapshot: RequestSnapshot) -> None:
        super().__init__()
        self.snapshot = snapshot
        self.search_calls: list[dict[str, Any]] = []
        web_schema = next(
            tool for tool in snapshot.tools if tool.get("function", {}).get("name") == "mock_web_search"
        )
        self._web_search = LocalTool(
            name="mock_web_search",
            description=web_schema["function"].get("description", ""),
            parameters=web_schema["function"].get("parameters"),
            handler=self._run_web_search,
            concurrent=True,
        )

    async def _run_web_search(
        self,
        query: str,
        max_results: int = 8,
        message_data: Any | None = None,
    ) -> str:
        self.search_calls.append(
            {
                "query": query,
                "max_results": max_results,
                "message_data": message_data,
            }
        )
        return self.snapshot.tool_result_for_query(query)

    def get_func(self, name: str) -> Any:
        return self._web_search if name == "mock_web_search" else None

    def resolve_toolset(self, preset: str | None = None, chat_type: str | None = None) -> ToolSet:
        self.calls.append(f"resolve_toolset:{preset}")
        return ToolSet(name=preset or "request_json", tools=[self._web_search])

    def get_openai(self, toolset: Any = None) -> list[dict[str, Any]]:
        return copy.deepcopy(self.snapshot.tools)


def completion_from_message(
    message: dict[str, Any],
    model: str,
    *,
    usage: dict[str, int] | None = None,
) -> dict[str, Any]:
    """把历史 assistant 消息包装成 OpenAI 非流式响应。"""
    assistant = copy.deepcopy(message)
    assistant["role"] = "assistant"
    return {
        "id": "request-json-replay",
        "object": "chat.completion",
        "created": 0,
        "model": model,
        "choices": [
            {
                "index": 0,
                "finish_reason": "tool_calls" if assistant.get("tool_calls") else "stop",
                "message": assistant,
            }
        ],
        "usage": copy.deepcopy(usage or FAKE_USAGE),
    }


def stream_chunks_from_message(
    message: dict[str, Any],
    model: str,
    *,
    usage: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """把历史 assistant 消息拆成 OpenAI 流式 chunk。

    工具参数故意拆成两段，以覆盖 ``StreamAccumulator`` 的增量合并逻辑。
    """
    chunks: list[dict[str, Any]] = []

    def append(delta: dict[str, Any], finish_reason: str | None = None) -> None:
        chunks.append(
            {
                "id": "request-json-replay",
                "object": "chat.completion.chunk",
                "created": 0,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "delta": delta,
                        "finish_reason": finish_reason,
                    }
                ],
            }
        )

    append({"role": "assistant"})
    if reasoning := message.get("reasoning_content"):
        append({"reasoning_content": reasoning})
    if content := message.get("content"):
        if len(content) > 1:
            split = max(1, len(content) // 2)
            first, second = content[:split], content[split:]
            if first != second:
                append({"content": first})
                append({"content": second})
            else:
                append({"content": content})
        else:
            append({"content": content})

    for index, call in enumerate(message.get("tool_calls") or []):
        function = call.get("function") or {}
        arguments = function.get("arguments") or "{}"
        split = max(1, len(arguments) // 2)
        first, second = arguments[:split], arguments[split:]
        if first == second:
            split = 1
            first, second = arguments[:split], arguments[split:]
        append(
            {
                "tool_calls": [
                    {
                        "index": index,
                        "id": call.get("id", ""),
                        "type": "function",
                        "function": {
                            "name": function.get("name", ""),
                            "arguments": first,
                        },
                    }
                ]
            }
        )
        append(
            {
                "tool_calls": [
                    {
                        "index": index,
                        "function": {"arguments": second},
                    }
                ]
            }
        )

    finish_reason = "tool_calls" if message.get("tool_calls") else "stop"
    append({}, finish_reason)
    chunks[-1]["usage"] = copy.deepcopy(usage or FAKE_USAGE)
    return chunks


def install_tool_round_script(model_api: Any, snapshot: RequestSnapshot, *, stream: bool) -> None:
    """安装两轮脚本：历史 tool call -> 历史最终 actions。"""
    if stream:
        model_api.stream_scripts = [
            stream_chunks_from_message(snapshot.tool_call_message, snapshot.model),
            stream_chunks_from_message(snapshot.final_action_message, snapshot.model),
        ]
    else:
        model_api.response_scripts = [
            completion_from_message(snapshot.tool_call_message, snapshot.model),
            completion_from_message(snapshot.final_action_message, snapshot.model),
        ]


__all__ = [
    "FAKE_USAGE",
    "REQUEST_JSON_PATH",
    "RequestJsonToolCalls",
    "RequestSnapshot",
    "completion_from_message",
    "install_tool_round_script",
    "stream_chunks_from_message",
]
