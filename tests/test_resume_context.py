"""中断后的临时上下文恢复

覆盖 ``LLMCoordinator._restore_resume`` 的策略：

- 直接复用上一轮的消息（含 user turn），不做挑选或改写
- 只做一次 ``sanitize_tool_messages``：残缺工具步骤 / 末尾半截正文丢弃
- 不会额外拼出一条 user 消息，也不会出现连续两个 user
- 无可继承内容时按全新请求走完整提示
- ``_RunState.snapshot()`` 不产生副作用
"""

from __future__ import annotations

import logging

from atribot.LLMchat.agent.context.context import ChatContext
from atribot.LLMchat.agent.runners.stream_events import StreamAccumulator
from atribot.LLMchat.LLM_supervisor import (
    GenerationRequestSimplify,
    GenerationResponse,
    LLMCoordinator,
    _RunState,
)

_FULL_PROMPT = "<QQ_chat_history>旧提示</QQ_chat_history>"


def _coordinator() -> LLMCoordinator:
    """只构造 coordinator 的日志依赖，不触碰容器里的其它服务"""
    coordinator = LLMCoordinator.__new__(LLMCoordinator)
    coordinator.log = logging.getLogger("atri-bot.TestResume")
    return coordinator


def _make_request(
    generation_response: GenerationResponse | None,
    *,
    stream: bool = True,
) -> GenerationRequestSimplify:
    """构造带中断继承的请求"""
    return GenerationRequestSimplify(
        model="fake-model",
        messages=ChatContext(static_prompt="system prompt"),
        increment_messages=ChatContext.from_openai_dicts([{"role": "user", "content": _FULL_PROMPT}]),
        parameter={"stream": stream},
        generation_response=generation_response,
    )


def _partial(messages: list[dict]) -> GenerationResponse:
    """构造一次中断留下的响应"""
    return GenerationResponse(
        model="fake-model",
        messages=ChatContext.from_openai_dicts(messages),
        reply_text=[],
    )


def test_restore_reuses_previous_messages_as_is():
    """续写直接沿用上一轮消息（含 user turn），不另外拼 user"""
    tool_step = {
        "role": "assistant",
        "content": "先查一下",
        "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "web_search", "arguments": "{}"}}],
    }
    partial = _partial([
        {"role": "user", "content": _FULL_PROMPT},
        tool_step,
        {"role": "tool", "tool_call_id": "c1", "content": "搜索结果"},
    ])
    state = _RunState(_make_request(partial))

    _coordinator()._restore_resume(state)

    history_dicts = state.history.to_history_dicts()
    assert history_dicts == partial.messages.to_history_dicts()
    assert [msg["role"] for msg in history_dicts] == ["user", "assistant", "tool"]
    assert sum(1 for msg in history_dicts if msg["role"] == "user") == 1


def test_restore_drops_truncated_text_assistant():
    """中断点留下的半截纯文本 assistant 整条丢弃，不进入新上下文"""
    tool_step = {
        "role": "assistant",
        "content": "先查一下",
        "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "web_search", "arguments": "{}"}}],
    }
    tool_result = {"role": "tool", "tool_call_id": "c1", "content": "搜索结果"}

    state = _RunState(_make_request(
        _partial([
            {"role": "user", "content": _FULL_PROMPT},
            tool_step,
            tool_result,
            {"role": "assistant", "content": "结论是半截"},
        ])
    ))

    _coordinator()._restore_resume(state)

    history_dicts = state.history.to_history_dicts()
    assert [msg["role"] for msg in history_dicts] == ["user", "assistant", "tool"]
    assert "结论是半截" not in str(history_dicts)


def test_restore_drops_incomplete_tool_step():
    """只有 assistant(tool_calls) 没有配对的 tool 结果时整步丢弃"""
    state = _RunState(_make_request(
        _partial([
            {"role": "user", "content": _FULL_PROMPT},
            {
                "role": "assistant",
                "content": "先查",
                "tool_calls": [{"id": "c1", "function": {"name": "web_search", "arguments": "{}"}}],
            },
        ])
    ))

    _coordinator()._restore_resume(state)

    # 残缺 step 丢弃后已无已完成步骤 → 退回本轮完整提示
    assert state.history.to_history_dicts() == [{"role": "user", "content": _FULL_PROMPT}]


def test_restore_keeps_user_turn_when_nothing_else_inherited():
    """只剩 user turn（没有已完成步骤）时退回完整提示，不继承悬空提问"""
    state = _RunState(_make_request(
        _partial([{"role": "user", "content": _FULL_PROMPT}])
    ))

    _coordinator()._restore_resume(state)

    assert state.history.to_history_dicts() == [{"role": "user", "content": _FULL_PROMPT}]


def test_restore_adds_user_turn_when_missing():
    """继承内容里完全没有 user 时用增量提示兜底，保证不以 assistant 开头"""
    state = _RunState(_make_request(
        _partial([
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": "c1", "function": {"name": "web_search"}}],
            },
            {"role": "tool", "tool_call_id": "c1", "content": "结果"},
        ])
    ))

    _coordinator()._restore_resume(state)

    history_dicts = state.history.to_history_dicts()
    assert [msg["role"] for msg in history_dicts] == ["user", "assistant", "tool"]
    assert history_dicts[0] == {"role": "user", "content": _FULL_PROMPT}


def test_restore_no_consecutive_user_messages():
    """上一轮消息本身只有一条 user 时，恢复后不会变成两条连续 user"""
    state = _RunState(_make_request(
        _partial([
            {"role": "user", "content": _FULL_PROMPT},
            {"role": "assistant", "content": "已完成的回复"},
            {"role": "user", "content": "上一轮补充"},
            {"role": "assistant", "content": "半截"},
        ])
    ))

    _coordinator()._restore_resume(state)

    roles = [msg["role"] for msg in state.history.to_history_dicts()]
    assert roles == ["user", "assistant", "user"]
    assert all(
        not (roles[i] == "user" and roles[i + 1] == "user")
        for i in range(len(roles) - 1)
    )


def test_restore_uses_media_rebuilt_increment_when_user_turn_missing():
    """没有 user turn 时用请求的增量提示兜底（备用模型重建后的完整提示）"""
    rebuilt = [{"role": "user", "content": [{"type": "text", "text": "重建后的提示"}]}]
    request = GenerationRequestSimplify(
        model="fake-model",
        messages=ChatContext(static_prompt="system prompt"),
        increment_messages=ChatContext.from_openai_dicts(rebuilt),
        parameter={"stream": True},
        generation_response=_partial([
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": "c1", "function": {"name": "web_search"}}],
            },
            {"role": "tool", "tool_call_id": "c1", "content": "结果"},
        ]),
    )
    state = _RunState(request)

    _coordinator()._restore_resume(state)

    assert state.history.to_history_dicts()[0] == rebuilt[0]


def test_snapshot_does_not_mutate_state():
    """snapshot() 只产出副本，不往自身状态里追加内容"""
    state = _RunState(_make_request(None))
    state.history.add_assistant_message("已有一轮")
    state.reply_text.append("已有一轮")

    accumulator = StreamAccumulator()
    accumulator.seed("半截正文")

    snapshot = state.snapshot(accumulator)

    assert snapshot.reply_text == ["已有一轮", "半截正文"]
    assert state.reply_text == ["已有一轮"]
    assert len(state.history.messages) == 2
    assert snapshot.messages.to_history_dicts() != state.history.to_history_dicts()
