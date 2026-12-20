"""上下文回收能力端到端验收测试

面向本次上下文架构更新（双段上下文、Token 预算估算、分层回收策略链、
请求前分级压缩、API usage 校准与落库恢复），通过注入大量多轮/工具/长文本上下文，
系统性验收不同压力场景下的上下文回收、安全水位收敛、消息结构合法性与持久化恢复能力。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest

from atribot.LLMchat.agent.context.context import ChatContext
from atribot.LLMchat.agent.context.summarize_compression import (
    SummaryCompressionStrategy,
)
from atribot.LLMchat.agent.context.tool_truncate_compression import (
    ToolTruncateCompressionStrategy,
)
from atribot.LLMchat.context_debug import log_context_messages
from atribot.LLMchat.LLM_supervisor import (
    GenerationRequestSimplify,
    LLMCoordinator,
)
from atribot.LLMchat.MCP.tool_executor import ToolExecutionEngine
from atribot.LLMchat.MCP.tool_model import LocalTool, ToolSet
from tests.support.bot_env import BotEnv

pytestmark = pytest.mark.integration

ACCEPTANCE_LOG_PATH = (
    Path(__file__).resolve().parents[2] / "atribot" / "log" / "context_reclaim_acceptance.log"
)


def _get_acceptance_logger() -> logging.Logger:
    """获取验收测试专用日志器，同步落盘到 atribot/log/context_reclaim_acceptance.log"""
    logger = logging.getLogger("atri-bot.ContextReclaimAcceptance")
    logger.setLevel(logging.INFO)
    if not any(
        isinstance(h, logging.FileHandler)
        and Path(h.baseFilename).resolve() == ACCEPTANCE_LOG_PATH.resolve()
        for h in logger.handlers
    ):
        ACCEPTANCE_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(ACCEPTANCE_LOG_PATH, mode="w", encoding="utf-8")
        handler.setLevel(logging.INFO)
        handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(name)s | %(message)s")
        )
        logger.addHandler(handler)
    return logger


def _log_ctx_snapshot(
    title: str,
    messages: list[dict[str, Any]],
    *,
    ctx: ChatContext | None = None,
    max_chars: int = 800,
) -> None:
    """使用 context_debug.log_context_messages 打印上下文状态与 Token 统计"""
    logger = _get_acceptance_logger()
    if ctx is not None:
        logger.info(
            "[%s] msgs=%d | est_tokens=%d | api_total_tokens=%s | ref_tokens=%d | budget=%d/%d (safe=%d)",
            title,
            len(ctx.messages),
            ctx.count_estimate_tokens(),
            ctx.api_total_tokens,
            ctx.get_reference_tokens(),
            ctx.max_context_tokens,
            ctx.max_output_tokens,
            ctx.max_context_tokens - ctx.max_output_tokens,
        )
    log_context_messages(logger, title, messages, max_chars=max_chars)


def _make_reply_payload(text: str, *, prompt_tokens: int, completion_tokens: int = 80) -> dict[str, Any]:
    """构造带固定 usage 的单轮最终回复"""
    return {
        "choices": [
            {
                "finish_reason": "stop",
                "message": {
                    "role": "assistant",
                    "content": json.dumps(
                        {
                            "decision": {
                                "reason": "验收测试回复",
                                "actions": [{"type": "reply", "text": text}],
                            }
                        },
                        ensure_ascii=False,
                    ),
                },
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


def _assert_openai_history_well_formed(messages: list[dict[str, Any]]) -> None:
    """校验压缩/回收后的 OpenAI 消息序列不包含孤儿 tool 或断裂的 tool_calls"""
    pending_tool_ids: list[str] = []
    for idx, msg in enumerate(messages):
        role = msg.get("role")
        if pending_tool_ids:
            assert role == "tool", (
                f"第 {idx} 条消息期望为 tool（待匹配 {pending_tool_ids}），实际为 {role}"
            )
            call_id = msg.get("tool_call_id")
            assert call_id in pending_tool_ids, (
                f"第 {idx} 条 tool 消息 id={call_id!r} 不在待匹配集合 {pending_tool_ids}"
            )
            pending_tool_ids.remove(call_id)
            continue

        assert role != "tool", f"第 {idx} 条消息出现孤儿 tool（前文无对应 tool_calls）"
        if role == "assistant" and msg.get("tool_calls"):
            pending_tool_ids = [tc["id"] for tc in msg["tool_calls"]]

    assert not pending_tool_ids, f"消息序列末尾存在未闭合的 tool_calls: {pending_tool_ids}"


async def test_acceptance_long_session_user_turn_limit_reclaims_and_stays_bounded(
    bot: BotEnv,
) -> None:
    """验收 1：连续注入远超 user_max_record 的多轮群聊，验证按轮数持续回收且上下文长度受控"""
    shared = await bot.group_chat.get_chat_context(group_id=1001, user_id=5001)
    shared.user_max_record = 6
    shared.max_context_tokens = 262144
    shared.max_output_tokens = 32768

    summary_calls: list[str] = []

    async def fake_summarize(text: str) -> str:
        idx = len(summary_calls) + 1
        summary_calls.append(text)
        return f"【阶段摘要#{idx}】已回收早期群聊记录"

    bot.group_chat.memory_system.summarize_context = fake_summarize  # type: ignore[attr-defined]

    total_rounds = 18
    bot.model_api.response_scripts = [
        _make_reply_payload(f"第{i}轮回复完成", prompt_tokens=400 + i * 20)
        for i in range(1, total_rounds + 1)
    ]
    for i in range(1, total_rounds + 1):
        event = await bot.build_group_envelope(
            group_id=1001,
            user_id=5001,
            text=f"第{i}轮提问：请记住编号 ITEM-{i:02d} " + ("内容" * 20),
            at=True,
            message_id=10_000 + i,
        )
        await bot.group_chat.step(event=event, prompt="被@了请回复", group_id=1001)
        if i in (6, 7, 12, 18):
            _log_ctx_snapshot(
                f"验收1-长会话第{i}轮后共享上下文",
                shared.to_history_dicts(),
                ctx=shared,
                max_chars=300,
            )

    await bot.wait_sent(count=total_rounds)

    # 18 轮远超 user_max_record=6，必须触发多次阶段性总结回收
    assert len(summary_calls) >= 2, f"期望至少触发 2 次摘要回收，实际 {len(summary_calls)} 次"

    history = shared.to_history_dicts()
    _assert_openai_history_well_formed(history)

    user_turns = [m for m in history if m.get("role") == "user"]
    assert len(user_turns) <= shared.user_max_record, (
        f"回收后 user 轮数应 <= {shared.user_max_record}，实际 {len(user_turns)}"
    )
    assert history[0]["role"] == "assistant"
    assert "【阶段摘要#" in history[0]["content"]
    # 最早的提问已被回收，最新几轮仍完整保留
    dumped = json.dumps(history, ensure_ascii=False)
    assert "ITEM-01" not in dumped
    assert f"ITEM-{total_rounds:02d}" in dumped


async def test_acceptance_large_context_with_tool_outputs_two_tier_reclaim(
    bot: BotEnv,
) -> None:
    """验收 2：灌入大量含超长工具输出的历史上下文，验证『先工具截断、再摘要回收、再校准』全链路"""
    shared = await bot.group_chat.get_chat_context(group_id=1001, user_id=5001)
    shared.clear()
    shared.user_max_record = -1
    shared.max_context_tokens = 12_000
    shared.max_output_tokens = 2_000  # 安全输入水位 = 10_000

    # 预置 10 轮带超长工具结果的庞大历史（每条 tool 输出 15_000 字符，总估算远超 10_000 tokens）
    for i in range(1, 11):
        call_id = f"hist_call_{i}"
        shared.add_user_message(f"历史任务{i}：检索日志片段 LOG-{i:02d} " + ("背景" * 120))
        shared.add_assistant_message(
            content="",
            tool_calls=[
                {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": "search_logs", "arguments": json.dumps({"idx": i})},
                }
            ],
        )
        shared.add_tool_message(
            name="search_logs",
            tool_call_id=call_id,
            content=f"HEAD-{i:02d}-" + ("L" * 15_000) + f"-TAIL-{i:02d}",
        )
        shared.add_assistant_message(content=f"历史结论{i}：LOG-{i:02d} 已归档 " + ("总结" * 80))

    initial_tokens = shared.count_estimate_tokens()
    _log_ctx_snapshot(
        "验收2-大历史回收前共享上下文",
        shared.to_history_dicts(),
        ctx=shared,
        max_chars=300,
    )
    assert initial_tokens > shared.max_context_tokens * 2, (
        f"测试前置条件未满足：初始估算 {initial_tokens} 应远超预算 {shared.max_context_tokens}"
    )

    summary_calls: list[str] = []

    async def fake_summarize(text: str) -> str:
        summary_calls.append(text)
        return "【大历史回收摘要】已整合早期日志检索结论。"

    bot.group_chat.memory_system.summarize_context = fake_summarize  # type: ignore[attr-defined]
    bot.model_api.response_scripts = [
        _make_reply_payload("已基于回收后的上下文完成回答", prompt_tokens=3200)
    ]

    event = await bot.build_group_envelope(
        group_id=1001,
        user_id=5001,
        text="请基于前面日志给出最终汇总",
        at=True,
        message_id=20_001,
    )
    await bot.group_chat.step(event=event, prompt="被@了请回复", group_id=1001)
    await bot.wait_sent()

    # 1) 摘要回收必须触发
    assert len(summary_calls) >= 1

    # 2) 实际发给模型的 payload 必须结构合法、保留摘要，且残存工具消息已被头尾截断
    sent_messages = bot.model_api.calls[-1]["payload"]["messages"]
    _log_ctx_snapshot("验收2-大历史回收后发往模型的Payload", sent_messages, max_chars=400)
    _log_ctx_snapshot(
        "验收2-大历史本轮结束校准后共享上下文",
        shared.to_history_dicts(),
        ctx=shared,
        max_chars=400,
    )
    non_system_sent = [m for m in sent_messages if m.get("role") != "system"]
    _assert_openai_history_well_formed(non_system_sent)
    assert any(
        m.get("role") == "assistant" and "【大历史回收摘要】" in (m.get("content") or "")
        for m in non_system_sent
    )
    remaining_tools = [m for m in non_system_sent if m.get("role") == "tool"]
    for tool_msg in remaining_tools:
        assert "...[已省略 " in tool_msg["content"]
        assert len(tool_msg["content"]) < 6000

    # 3) 回收后估算 Token 显著下降，且轮次结束后 api_total_tokens 被 usage 校准
    after_est = shared.count_estimate_tokens()
    assert after_est < initial_tokens * 0.5
    assert shared.api_total_tokens == 3280
    assert shared.get_reference_tokens() == 3280


async def test_acceptance_three_stage_increment_reclaim_under_extreme_tool_flood(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验收 3：极端单轮工具洪峰（多步大输出），验证前缀清空 + 增量三段式回收（截断 -> 总结 -> 硬裁剪）"""
    summary_calls: list[str] = []

    class _StubMemory:
        async def summarize_context(self, text: str) -> str:
            idx = len(summary_calls) + 1
            summary_calls.append(text)
            return f"【洪峰摘要#{idx}】已压缩早期上下文"

    stub_mem = _StubMemory()
    monkeypatch.setattr(
        SummaryCompressionStrategy,
        "memory_system",
        property(lambda self: stub_mem),
    )

    # 预置较重的历史前缀 + 较紧的预算，确保前缀先被清空，随后增量进入三段式回收
    shared = ChatContext.from_openai_dicts(
        messages=[
            {"role": "user", "content": "历史话题A " + ("甲" * 600)},
            {"role": "assistant", "content": "历史回复A " + ("乙" * 600)},
            {"role": "user", "content": "历史话题B " + ("丙" * 600)},
            {"role": "assistant", "content": "历史回复B " + ("丁" * 600)},
        ],
        user_max_record=-1,
        max_context_tokens=4_500,
        max_output_tokens=1_000,  # 安全输入水位 = 3_500
        static_prompt="系统规则提示",
        compression_strategies=[
            ToolTruncateCompressionStrategy(max_chars=1200, head_chars=400, tail_chars=200),
            SummaryCompressionStrategy(
                memory_system=stub_mem,
                log=logging.getLogger("atri-bot.AcceptanceFlood"),
            ),
        ],
    )

    tool_invocations = 0

    async def flood_tool(step: int = 0) -> str:
        nonlocal tool_invocations
        tool_invocations += 1
        # 每步返回 14_000 字符的超大结果，连续 4 步制造单轮工具洪峰
        return f"STEP-{step}-START-" + ("Z" * 14_000) + f"-STEP-{step}-END"

    local_tool = LocalTool(
        name="flood_tool",
        description="返回超大工具输出用于压测回收",
        parameters={
            "type": "object",
            "properties": {"step": {"type": "integer"}},
        },
        handler=flood_tool,
    )

    class _MiniToolMgmt:
        def __init__(self) -> None:
            self.executor = ToolExecutionEngine(logging.getLogger("atri-bot.AcceptanceExec"))

        def get_func(self, name: str) -> Any:
            return local_tool if name == "flood_tool" else None

        def get_openai(self, toolset: Any = None) -> list[dict[str, Any]]:
            return [
                {
                    "type": "function",
                    "function": {
                        "name": local_tool.name,
                        "description": local_tool.description,
                        "parameters": local_tool.parameters,
                    },
                }
            ]

    sent_payloads: list[list[dict[str, Any]]] = []

    class _FloodScriptedAPI:
        async def generate_json_ample(
            self, model: str, remainder: dict[str, Any], **kwargs: Any
        ) -> dict[str, Any]:
            round_no = len(sent_payloads) + 1
            sent_payloads.append([dict(m) for m in remainder["messages"]])
            if round_no <= 4:
                return {
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": f"准备执行第 {round_no} 步检索",
                                "tool_calls": [
                                    {
                                        "id": f"flood_call_{round_no}",
                                        "type": "function",
                                        "function": {
                                            "name": "flood_tool",
                                            "arguments": json.dumps({"step": round_no}),
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 2200 + round_no * 300,
                        "completion_tokens": 60,
                        "total_tokens": 2260 + round_no * 300,
                    },
                }
            return {
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "全部 4 步洪峰检索完成"},
                    }
                ],
                "usage": {"prompt_tokens": 2600, "completion_tokens": 40, "total_tokens": 2640},
            }

    coord = LLMCoordinator.__new__(LLMCoordinator)
    coord.log = logging.getLogger("atri-bot.AcceptanceCoord")
    coord.tool_management = _MiniToolMgmt()

    req = GenerationRequestSimplify(
        model="fake-model",
        model_api=_FloodScriptedAPI(),
        messages=shared,
        increment_messages=ChatContext.from_openai_dicts(
            [{"role": "user", "content": "请连续执行 4 步大体积检索并汇总结果"}]
        ),
        tool_json=ToolSet(name="acceptance", tools=[local_tool]),
        parameter={"temperature": 0.1},
    )

    resp = await coord.collect(req)
    for round_idx, payload in enumerate(sent_payloads, start=1):
        _log_ctx_snapshot(
            f"验收3-工具洪峰第{round_idx}轮发往模型的Payload",
            payload,
            max_chars=400,
        )
    _log_ctx_snapshot(
        "验收3-工具洪峰结束后前缀共享上下文",
        shared.to_history_dicts(),
        ctx=shared,
        max_chars=400,
    )
    assert resp.reply_text[-1] == "全部 4 步洪峰检索完成"
    assert tool_invocations == 4
    assert len(sent_payloads) == 5

    # 1) 每一轮发往模型的消息都必须结构合法（无孤儿 tool / 断裂 tool_calls）
    for payload in sent_payloads:
        non_sys = [m for m in payload if m.get("role") != "system"]
        _assert_openai_history_well_formed(non_sys)

    # 2) 前缀历史已被压缩为单条摘要
    assert len(shared.messages) == 1
    assert shared.to_history_dicts()[0]["role"] == "assistant"
    assert "【洪峰摘要#" in shared.to_history_dicts()[0]["content"]

    # 3) 最后一轮发往模型的消息中，超长工具输出已被截断，且触发了摘要回收
    assert len(summary_calls) >= 2
    final_tools = [m for m in sent_payloads[-1] if m.get("role") == "tool"]
    for tool_msg in final_tools:
        assert "...[已省略 " in tool_msg["content"]
        assert len(tool_msg["content"]) < 5000


async def test_acceptance_db_roundtrip_preserves_tokens_and_triggers_reclaim_after_restart(
    bot: BotEnv,
) -> None:
    """验收 4：持久化落库 -> 模拟进程重启恢复 total_tokens -> 下一轮立即按预算回收并写回新水位"""
    lifecycle = bot.chat_manager.lifecycle_manager

    # 构造 12 轮历史并写入 chat_context，附带高水位 total_tokens
    persisted_history: list[dict[str, Any]] = []
    for i in range(1, 13):
        persisted_history.append({"role": "user", "content": f"重启前提问{i} " + ("旧" * 60)})
        persisted_history.append({"role": "assistant", "content": f"重启前回答{i} " + ("答" * 60)})

    saved = await lifecycle.save_group_context(
        group_id=1001,
        context_data=persisted_history,
        total_tokens=235_000,  # 超过默认 256k - 32k = 224k 安全水位
        play_role="none",
    )
    assert saved is True

    # 模拟进程重启：清空内存缓存，脚本化数据库返回刚落库的记录
    bot.db.scripted["SELECT context_data, play_role, total_tokens"] = (
        json.dumps(persisted_history, ensure_ascii=False),
        "none",
        235_000,
    )
    bot.chat_manager.group_dict.clear()
    bot.chat_manager.private_dict.clear()

    reloaded = await bot.group_chat.get_chat_context(group_id=1001, user_id=5001)
    _log_ctx_snapshot(
        "验收4-模拟重启冷启动恢复后共享上下文",
        reloaded.to_history_dicts(),
        ctx=reloaded,
        max_chars=300,
    )
    assert len(reloaded.messages) == 24
    assert reloaded.api_total_tokens == 235_000
    assert reloaded.is_dangerous() is True

    summary_calls: list[str] = []

    async def fake_summarize(text: str) -> str:
        summary_calls.append(text)
        return "【重启恢复后回收摘要】早期 12 轮历史已归档。"

    bot.group_chat.memory_system.summarize_context = fake_summarize  # type: ignore[attr-defined]
    bot.model_api.response_scripts = [
        _make_reply_payload("重启后已自动回收旧上下文", prompt_tokens=1800)
    ]

    event = await bot.build_group_envelope(
        group_id=1001,
        user_id=5001,
        text="重启后的第一条消息",
        at=True,
        message_id=30_001,
    )
    await bot.group_chat.step(event=event, prompt="被@了请回复", group_id=1001)
    await bot.wait_sent()
    _log_ctx_snapshot(
        "验收4-重启后触发回收并完成新轮次后的共享上下文",
        reloaded.to_history_dicts(),
        ctx=reloaded,
        max_chars=300,
    )

    assert len(summary_calls) == 1
    history = reloaded.to_history_dicts()
    _assert_openai_history_well_formed(history)
    assert history[0] == {"role": "assistant", "content": "【重启恢复后回收摘要】早期 12 轮历史已归档。"}
    assert len(history) < 24
    # 回收后完成新一轮请求，api_total_tokens 回归健康水位
    assert reloaded.api_total_tokens == 1880
    assert reloaded.is_dangerous() is False
