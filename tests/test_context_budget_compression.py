"""双段上下文参考 Token 估算、复用压缩策略链与每次请求前分级压缩测试"""

from __future__ import annotations

import json
import logging
from typing import Any

from atribot.common_utils.message_utils import (
    AUDIO_TOKEN_ESTIMATE,
    FILE_TOKEN_ESTIMATE,
    IMAGE_LOW_DETAIL_TOKEN_ESTIMATE,
    IMAGE_TOKEN_ESTIMATE,
    VIDEO_TOKEN_ESTIMATE,
    count_estimate_tokens,
    estimate_tokens,
    estimate_tools_tokens,
)
from atribot.LLMchat.agent.context.context import (
    DEFAULT_MAX_CONTEXT_TOKENS,
    DEFAULT_MAX_OUTPUT_TOKENS,
    AgentContext,
    ChatContext,
)
from atribot.LLMchat.agent.context.summarize_compression import (
    SummaryCompressionStrategy,
)
from atribot.LLMchat.agent.context.tool_truncate_compression import (
    ToolTruncateCompressionStrategy,
)
from atribot.LLMchat.LLM_supervisor import (
    GenerationRequestSimplify,
    LLMCoordinator,
)
from atribot.LLMchat.MCP.tool_executor import ToolExecutionEngine
from atribot.LLMchat.MCP.tool_model import LocalTool, ToolSet


class _StubMemorySystem:
    def __init__(self, summary_text: str = "历史对话摘要：用户之前询问过天气。") -> None:
        self.summary_text = summary_text
        self.calls: list[str] = []

    async def summarize_context(self, text: str) -> str:
        self.calls.append(text)
        return self.summary_text


def test_default_budget_is_256k_and_32k() -> None:
    """ChatContext 与 AgentContext 默认预算均为 256k 总上下文 + 32k 输出预留"""
    assert DEFAULT_MAX_CONTEXT_TOKENS == 262144
    assert DEFAULT_MAX_OUTPUT_TOKENS == 32768

    ctx = ChatContext()
    assert ctx.max_context_tokens == 262144
    assert ctx.max_output_tokens == 32768

    agent_ctx = AgentContext()
    assert agent_ctx.max_context_tokens == 262144
    assert agent_ctx.max_output_tokens == 32768


def test_new_token_estimator_handles_base64_multimodal_and_tools() -> None:
    """内联 base64 data URI 不会按英文字符暴算，且多模态段与工具 Schema 均有合理估算"""
    huge_b64 = "A" * 200_000
    inline_img = f"前缀说明 data:image/jpeg;base64,{huge_b64} 后缀"
    est_inline = estimate_tokens(inline_img)
    # 若按 0.3*len 暴算会超过 60000，正确识别后应只折算 IMAGE_TOKEN_ESTIMATE + 少量文字
    assert IMAGE_TOKEN_ESTIMATE < est_inline < IMAGE_TOKEN_ESTIMATE + 50

    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "你好世界 hello"},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{huge_b64}", "detail": "auto"}},
                {"type": "image_url", "image_url": {"url": "https://example.com/a.jpg", "detail": "low"}},
                {"type": "input_audio", "input_audio": {"data": "B" * 1000, "format": "mp3"}},
                {"type": "video_url", "video_url": {"url": "https://example.com/v.mp4"}},
                {"type": "file", "file": {"url": "/tmp/a.pdf"}},
            ],
        },
        {
            "role": "assistant",
            "content": "",
            "reasoning_content": "先调用搜索工具查询",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "web_search", "arguments": '{"query":"ATRI"}'},
                }
            ],
        },
    ]
    msg_tokens = count_estimate_tokens(messages)
    expected_floor = (
        IMAGE_TOKEN_ESTIMATE
        + IMAGE_LOW_DETAIL_TOKEN_ESTIMATE
        + AUDIO_TOKEN_ESTIMATE
        + VIDEO_TOKEN_ESTIMATE
        + FILE_TOKEN_ESTIMATE
    )
    assert expected_floor < msg_tokens < expected_floor + 300

    tools = [
        {
            "type": "function",
            "function": {
                "name": "web_search",
                "description": "搜索互联网网页内容",
                "parameters": {
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                    "required": ["query"],
                },
            },
        }
    ]
    assert estimate_tools_tokens(tools) > 20
    assert estimate_tools_tokens([]) == 0


async def test_chat_context_reuses_tool_truncate_and_summary_strategies() -> None:
    """ChatContext(BaseContext) 直接复用 ToolTruncate + Summary 责任链"""
    stub_mem = _StubMemorySystem("压缩后的前文摘要")
    strategies = [
        ToolTruncateCompressionStrategy(max_chars=200, head_chars=60, tail_chars=40),
        SummaryCompressionStrategy(
            memory_system=stub_mem,
            log=logging.getLogger("atri-bot.TestCtxCompress"),
        ),
    ]
    ctx = ChatContext.from_openai_dicts(
        messages=[
            {"role": "user", "content": "问题1"},
            {
                "role": "assistant",
                "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "t", "arguments": "{}"}}],
            },
            {"role": "tool", "tool_call_id": "c1", "content": "X" * 1000},
            {"role": "assistant", "content": "回答1"},
            {"role": "user", "content": "问题2"},
            {"role": "assistant", "content": "回答2"},
        ],
        user_max_record=-1,
        max_context_tokens=2000,
        max_output_tokens=500,
        compression_strategies=strategies,
    )

    # 1) 仅工具消息超长但总预算未超限时：ToolTruncate 生效改写工具内容，但不触发 Summary 删除消息
    removed = await ctx.compress_if_needed(extra_tokens=100)
    assert removed is None
    assert len(stub_mem.calls) == 0
    assert "...[已省略 " in ctx.to_history_dicts()[2]["content"]
    assert len(ctx.messages) == 6

    # 2) 当「共享参考量 + 外部增量 extra_tokens + 输出预留」超过 max_context_tokens 时：触发 Summary
    removed = await ctx.compress_if_needed(extra_tokens=1450)
    assert removed is not None
    assert len(stub_mem.calls) == 1
    # 摘要插在开头，紧随其后必定是 user 消息，不会留下孤立 tool/assistant
    history_dicts = ctx.to_history_dicts()
    assert history_dicts[0] == {"role": "assistant", "content": "压缩后的前文摘要"}
    assert history_dicts[1] == {"role": "user", "content": "问题2"}
    # 压缩完成后，api_total_tokens 已置空，参考 Token 回退为自身完整估算值
    assert ctx.api_total_tokens is None
    assert ctx.get_reference_tokens() == ctx.count_estimate_tokens()

    # 3) 极端情况：外部 extra_tokens 直接逼近/超过可用窗口 -> 一步将整个历史总结清空，仅保留 1 条摘要
    removed_all = await ctx.compress_if_needed(extra_tokens=1505)
    assert removed_all is not None
    assert len(stub_mem.calls) == 2
    assert ctx.to_history_dicts() == [{"role": "assistant", "content": "压缩后的前文摘要"}]


async def test_pre_request_compresses_prefix_first_then_three_stage_increment() -> None:
    """请求前压缩优先级：
    1. 优先压缩前缀 request.messages（直至极端情况整个总结清空）；
    2. 前缀清空后若增量仍超预算，在 increment_messages 内执行三段式压缩（1.工具头尾截断 -> 2.早期步骤总结 -> 3.硬裁剪）。
    """
    stub_mem = _StubMemorySystem("前缀整段清空后的摘要")
    shared = ChatContext.from_openai_dicts(
        messages=[
            {"role": "user", "content": "早期历史提问1 " + "甲" * 300},
            {"role": "assistant", "content": "早期历史回答1 " + "乙" * 300},
            {"role": "user", "content": "早期历史提问2 " + "丙" * 300},
            {"role": "assistant", "content": "早期历史回答2 " + "丁" * 300},
        ],
        user_max_record=-1,
        max_context_tokens=4000,
        max_output_tokens=1000,  # 安全输入水位 = 3000
        static_prompt="静态规则提示",
        api_total_tokens=1000,
        compression_strategies=[
            ToolTruncateCompressionStrategy(),
            SummaryCompressionStrategy(
                memory_system=stub_mem,
                log=logging.getLogger("atri-bot.TestPreReq"),
            ),
        ],
    )

    async def big_tool() -> str:
        # 返回 12000 字符（约 3600 tokens），即便前缀整个总结清空（剩几十 tokens），
        # 总参考值仍超过 3000 -> 进而触发增量上下文的第一段「工具头尾截断」（压到 ~1230 tokens < 3000）
        return "A" * 12000

    local_tool = LocalTool(
        name="big_tool",
        description="返回大文本",
        parameters={"type": "object", "properties": {}},
        handler=big_tool,
    )

    class _MiniToolMgmt:
        def __init__(self) -> None:
            self.executor = ToolExecutionEngine(logging.getLogger("atri-bot.TestExec"))

        def get_func(self, name: str) -> Any:
            return local_tool if name == "big_tool" else None

        def get_openai(self, toolset: Any = None) -> list[dict[str, Any]]:
            return [
                {
                    "type": "function",
                    "function": {
                        "name": "big_tool",
                        "description": "返回大文本",
                        "parameters": local_tool.parameters,
                    },
                }
            ]

    sent_payloads: list[list[dict[str, Any]]] = []

    class _ScriptedAPI:
        async def generate_json_ample(self, model: str, remainder: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            sent_payloads.append([dict(m) for m in remainder["messages"]])
            if len(sent_payloads) == 1:
                return {
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "call_big",
                                        "type": "function",
                                        "function": {"name": "big_tool", "arguments": "{}"},
                                    }
                                ],
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 1050, "completion_tokens": 20, "total_tokens": 1070},
                }
            return {
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "完成"},
                    }
                ],
                "usage": {"prompt_tokens": 1500, "completion_tokens": 10, "total_tokens": 1510},
            }

    coord = LLMCoordinator.__new__(LLMCoordinator)
    coord.log = logging.getLogger("atri-bot.TestCoord")
    coord.tool_management = _MiniToolMgmt()

    # 直接把 ChatContext 实例传给 messages
    req = GenerationRequestSimplify(
        model="fake-model",
        model_api=_ScriptedAPI(),
        messages=shared,
        increment_messages=ChatContext.from_openai_dicts([{"role": "user", "content": "请调用大工具"}]),
        tool_json=ToolSet(name="test", tools=[local_tool]),
        parameter={"temperature": 0.1},
    )

    resp = await coord.collect(req)
    assert resp.reply_text == ["完成"]
    assert len(sent_payloads) == 2
    # 1) 前缀历史已优先压缩并整段总结清空为 1 条摘要消息
    assert shared.to_history_dicts() == [{"role": "assistant", "content": "前缀整段清空后的摘要"}]
    # 2) 前缀清空后仍超预算，继而在增量上下文中触发第 1 段「工具头尾截断」
    second_round_tool_msgs = [m for m in sent_payloads[1] if m.get("role") == "tool"]
    assert len(second_round_tool_msgs) == 1
    assert "...[已省略 " in second_round_tool_msgs[0]["content"]


async def test_pre_request_check_summarizes_prefix_context_directly() -> None:
    """当 messages 传入 ChatContext 且总参考量超过预算时，请求发出前直接压缩 messages 并在 payload 中生效"""
    stub_mem = _StubMemorySystem("前文总结摘要")

    shared = ChatContext.from_openai_dicts(
        messages=[
            {"role": "user", "content": "旧问题1 " + "甲" * 400},
            {"role": "assistant", "content": "旧回答1 " + "乙" * 400},
            {"role": "user", "content": "旧问题2 " + "丙" * 400},
            {"role": "assistant", "content": "旧回答2 " + "丁" * 400},
        ],
        user_max_record=-1,
        max_context_tokens=2200,
        max_output_tokens=500,  # 安全水位 1700
        api_total_tokens=1500,  # 上次 API 更新的参考总 Token 1500
        compression_strategies=[
            ToolTruncateCompressionStrategy(),
            SummaryCompressionStrategy(
                memory_system=stub_mem,
                log=logging.getLogger("atri-bot.TestSharedPreReq"),
            ),
        ],
    )

    sent_payloads: list[list[dict[str, Any]]] = []

    class _SimpleAPI:
        async def generate_json_ample(self, model: str, remainder: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            sent_payloads.append([dict(m) for m in remainder["messages"]])
            return {
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "OK"}}],
                "usage": {"prompt_tokens": 900, "completion_tokens": 10, "total_tokens": 910},
            }

    class _EmptyToolMgmt:
        def get_openai(self, toolset: Any = None) -> list[dict[str, Any]]:
            return []

    coord = LLMCoordinator.__new__(LLMCoordinator)
    coord.log = logging.getLogger("atri-bot.TestCoord2")
    coord.tool_management = _EmptyToolMgmt()

    req_active = GenerationRequestSimplify(
        model="fake-model",
        model_api=_SimpleAPI(),
        messages=shared,
        increment_messages=ChatContext.from_openai_dicts([{"role": "user", "content": "新提示 " + "戊" * 500}]),  # + ~330 > 1700
        parameter={"temperature": 0.1},
    )
    await coord.collect(req_active)
    assert len(stub_mem.calls) == 1
    assert shared.to_history_dicts()[0] == {"role": "assistant", "content": "前文总结摘要"}
    assert sent_payloads[0][0] == {"role": "assistant", "content": "前文总结摘要"}
    assert "旧问题1" not in json.dumps(sent_payloads[0], ensure_ascii=False)


async def test_increment_three_stage_summarizes_and_trims_when_prefix_exhausted(
    monkeypatch: Any,
) -> None:
    """当 messages 前缀已空且增量多步工具输出经第1段截断后仍超预算时，自动执行第2段(早期步骤总结)与第3段(硬裁剪)"""
    stub_mem = _StubMemorySystem("早期步骤总结结论")
    monkeypatch.setattr(
        SummaryCompressionStrategy,
        "memory_system",
        property(lambda self: stub_mem),
    )

    empty_prefix = ChatContext(
        user_max_record=-1,
        max_context_tokens=1200,
        max_output_tokens=400,  # 安全输入水位 = 800
    )

    call_counter = {"n": 0}

    async def medium_tool() -> str:
        call_counter["n"] += 1
        # 每次返回 1500 字符（< 8000，不触发第1段头尾截断，但约 450 tokens；两步累计 ~950 > 800 触发第2段步骤总结）
        return f"STEP{call_counter['n']}_" + ("M" * 1500)

    local_tool = LocalTool(
        name="medium_tool",
        description="返回中等文本",
        parameters={"type": "object", "properties": {}},
        handler=medium_tool,
    )

    class _MiniToolMgmt:
        def __init__(self) -> None:
            self.executor = ToolExecutionEngine(logging.getLogger("atri-bot.TestExec3"))

        def get_func(self, name: str) -> Any:
            return local_tool if name == "medium_tool" else None

        def get_openai(self, toolset: Any = None) -> list[dict[str, Any]]:
            return []

    sent_payloads: list[list[dict[str, Any]]] = []

    class _ThreeRoundAPI:
        async def generate_json_ample(self, model: str, remainder: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            sent_payloads.append([dict(m) for m in remainder["messages"]])
            round_no = len(sent_payloads)
            round_prompt = 100 if round_no == 1 else 550
            if round_no <= 2:
                return {
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": f"call_{round_no}",
                                        "type": "function",
                                        "function": {"name": "medium_tool", "arguments": "{}"},
                                    }
                                ],
                            },
                        }
                    ],
                    "usage": {
                        "prompt_tokens": round_prompt,
                        "completion_tokens": 10,
                        "total_tokens": round_prompt + 10,
                    },
                }
            return {
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "最终完成"}}],
                "usage": {"prompt_tokens": 600, "completion_tokens": 10, "total_tokens": 610},
            }

    coord = LLMCoordinator.__new__(LLMCoordinator)
    coord.log = logging.getLogger("atri-bot.TestCoord3")
    coord.tool_management = _MiniToolMgmt()

    req = GenerationRequestSimplify(
        model="fake-model",
        model_api=_ThreeRoundAPI(),
        messages=empty_prefix,
        increment_messages=ChatContext.from_openai_dicts([{"role": "user", "content": "开始多步任务"}]),
        tool_json=ToolSet(name="test", tools=[local_tool]),
        parameter={"temperature": 0.1},
    )

    resp = await coord.collect(req)
    assert resp.reply_text == ["最终完成"]
    assert len(sent_payloads) == 3
    # 第 3 轮请求前：第 1 步已被总结浓缩进开头 user 提示的 <earlier_tool_steps_summary>，第 2 步完整保留
    third_round = sent_payloads[2]
    assert "<earlier_tool_steps_summary>早期步骤总结结论</earlier_tool_steps_summary>" in third_round[0]["content"]
    remaining_tool_ids = [m.get("tool_call_id") for m in third_round if m.get("role") == "tool"]
    assert remaining_tool_ids == ["call_2"]


def test_message_builder_produces_typed_base_messages_and_merges_text() -> None:
    """MessageBuilder 内部基于 MessageSegment 双端拼接，可直接构建 BaseMessage 或写入 ChatContext"""
    from atribot.LLMchat.agent.message import (
        ImageBase64Segment,
        MessageBuilder,
        TextSegment,
        ToolMessage,
        UserMessage,
    )

    left_part = MessageBuilder.user().add_text("前段A").add_text("前段B")
    builder = (
        MessageBuilder.user()
        .add_text("中段")
        .add_image_base64("YWJj", "image/jpeg")
        .add_text("尾段1")
        .add_text("尾段2")
        .merge_left(left_part)
        .add_text_left("最左-")
    )

    msg = builder.build_message()
    assert isinstance(msg, UserMessage)
    assert isinstance(msg.content, list)
    assert len(msg.content) == 3
    assert isinstance(msg.content[0], TextSegment) and msg.content[0].text == "最左-前段A前段B中段"
    assert isinstance(msg.content[1], ImageBase64Segment)
    assert isinstance(msg.content[2], TextSegment) and msg.content[2].text == "尾段1尾段2"

    ctx = ChatContext()
    builder.build_and_add(ctx)
    assert len(ctx) == 1
    assert ctx.to_history_dicts()[0] == builder.build()

    tool_msg = MessageBuilder.tool().add_text("[SUCCESS]结果").build_message(
        tool_call_id="call_99", name="web_search"
    )
    assert isinstance(tool_msg, ToolMessage)
    assert tool_msg.name == "web_search"
    assert tool_msg.content == "[SUCCESS]结果"
    assert tool_msg.to_openai_dict() == {
        "role": "tool",
        "tool_call_id": "call_99",
        "content": "[SUCCESS]结果",
    }


def test_chat_context_play_role_and_reference_tokens(
    monkeypatch: Any,
) -> None:
    """ChatContext:
    1. play_role 仅存角色名，完整估算直接读取 ChatManager.play_role_list；
    2. 未获取 API Token 时 api_total_tokens 为 None，参考值 = count_estimate_tokens() + 修正值(工具等开销)；
    3. API 有提供值时直接信任 api_total_tokens（不叠加估算用的 token_offset）。
    """
    from types import SimpleNamespace

    from atribot.core.service_container import container

    fake_mgr = SimpleNamespace(
        play_role_list={
            "none": "",
            "ATRI": "我是高性能机器人亚托莉（ATRI），请多指教！",
        }
    )
    monkeypatch.setattr(container, "exists", lambda name: name == "ChatManager")
    monkeypatch.setattr(container, "get", lambda name: fake_mgr if name == "ChatManager" else None)

    ctx = ChatContext(play_role="ATRI", static_prompt="输出必须是 JSON")
    ctx.add_user_message("你好")

    assert ctx.play_role == "ATRI"
    assert ctx.api_total_tokens is None
    openai_list = ctx.to_openai_list(inject_text="附加提示")
    assert openai_list[0] == {
        "role": "system",
        "content": "我是高性能机器人亚托莉（ATRI），请多指教！\n\n输出必须是 JSON\n\n附加提示",
    }
    assert openai_list[1] == {"role": "user", "content": "你好"}
    assert ctx.to_history_dicts() == [{"role": "user", "content": "你好"}]

    # 未获取 API Token 时：count_estimate_tokens() + token_offset(工具等估算修正值) + extra_tokens
    est_short = ctx.count_estimate_tokens()
    ctx.token_offset = 120
    assert ctx.get_reference_tokens() == est_short + 120
    assert ctx.get_reference_tokens(extra_tokens=10) == est_short + 130

    # API 有提供值时直接信任 api_total_tokens（不再叠加估算修正值 token_offset）
    ctx.update_api_tokens({"prompt_tokens": 300, "completion_tokens": 80})
    assert ctx.api_total_tokens == 380
    assert ctx.get_reference_tokens() == 380
    assert ctx.get_reference_tokens(extra_tokens=20) == 400

    # 无有效 usage 时置回 None，自动回退 count_estimate_tokens() + token_offset
    ctx.update_api_tokens(None)
    assert ctx.api_total_tokens is None
    assert ctx.get_reference_tokens() == ctx.count_estimate_tokens() + 120
    fake_mgr.play_role_list["ATRI"] = "我是高性能机器人亚托莉！" * 50
    assert ctx.count_estimate_tokens() > est_short
