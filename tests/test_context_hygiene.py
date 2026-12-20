"""工具调用消息清洗：保证回灌给模型的 step 是完整的"""

from atribot.LLMchat.agent.context.context import ChatContext
from atribot.LLMchat.context_hygiene import (
    merge_boundary_user_turns,
    sanitize_tool_messages,
)


def _assistant(*tool_ids: str, content: str = "思考") -> dict:
    return {
        "role": "assistant",
        "content": content,
        "tool_calls": [
            {"id": tid, "type": "function", "function": {"name": f"tool_{tid}", "arguments": "{}"}}
            for tid in tool_ids
        ],
    }


def _tool(tool_id: str, content: str = "结果") -> dict:
    return {"role": "tool", "tool_call_id": tool_id, "content": content}


def test_keeps_complete_step_untouched():
    messages = [_assistant("a", "b"), _tool("a"), _tool("b")]
    cleaned = sanitize_tool_messages(messages)
    assert isinstance(cleaned, ChatContext)
    assert cleaned.to_history_dicts() == messages


def test_drops_assistant_with_missing_tool_result():
    messages = [_assistant("a", "b"), _tool("a")]
    assert sanitize_tool_messages(messages).to_history_dicts() == []


def test_drops_orphan_tool_message():
    messages = [{"role": "user", "content": "hi"}, _tool("x")]
    assert sanitize_tool_messages(messages).to_history_dicts() == [
        {"role": "user", "content": "hi"}
    ]


def test_keeps_previous_turns_when_last_turn_is_incomplete():
    messages = [
        {"role": "user", "content": "hi"},
        _assistant("a"),
        _tool("a"),
        _assistant("b"),
    ]
    assert sanitize_tool_messages(messages).to_history_dicts() == [
        {"role": "user", "content": "hi"},
        _assistant("a"),
        _tool("a"),
    ]


def test_plain_text_assistant_message_is_preserved():
    messages = [{"role": "assistant", "content": "普通回复"}]
    assert sanitize_tool_messages(messages).to_history_dicts() == messages


def test_keeps_user_turns_untouched():
    messages = [
        {"role": "user", "content": "旧提问"},
        {"role": "assistant", "content": "旧回复"},
        {"role": "user", "content": "新提问"},
    ]
    assert sanitize_tool_messages(messages).to_history_dicts() == messages


def test_drop_partial_tail_removes_last_truncated_assistant():
    messages = [
        {"role": "user", "content": "提问"},
        _assistant("a"),
        _tool("a"),
        {"role": "assistant", "content": "半截正文"},
    ]
    assert sanitize_tool_messages(messages, drop_partial_tail=True).to_history_dicts() == [
        {"role": "user", "content": "提问"},
        _assistant("a"),
        _tool("a"),
    ]


def test_drop_partial_tail_keeps_tool_step_as_last():
    messages = [
        {"role": "user", "content": "提问"},
        _assistant("a"),
        _tool("a"),
    ]
    assert sanitize_tool_messages(messages, drop_partial_tail=True).to_history_dicts() == messages


def test_drop_partial_tail_is_opt_in():
    messages = [{"role": "user", "content": "提问"}, {"role": "assistant", "content": "半截"}]
    assert sanitize_tool_messages(messages).to_history_dicts() == messages
    assert sanitize_tool_messages(messages, drop_partial_tail=True).to_history_dicts() == [
        {"role": "user", "content": "提问"}
    ]


def test_merge_boundary_user_turns_only_joins_the_seam():
    base = [
        {"role": "user", "content": "历史提问"},
        {"role": "assistant", "content": "历史回复"},
        {"role": "user", "content": "接力提问"},
    ]
    extra = [{"role": "user", "content": "本轮提问"}]

    merged = merge_boundary_user_turns(base, extra)
    assert isinstance(merged, ChatContext)
    assert merged.to_history_dicts() == [
        {"role": "user", "content": "历史提问"},
        {"role": "assistant", "content": "历史回复"},
        {"role": "user", "content": "接力提问\n\n本轮提问"},
    ]


def test_merge_boundary_user_turns_appends_multimodal_parts():
    image = {"type": "image_url", "image_url": {"url": "base64://abc", "detail": "auto"}}
    base = [{"role": "user", "content": [{"type": "text", "text": "旧图"}]}]
    extra = [{"role": "user", "content": [image]}]

    assert merge_boundary_user_turns(base, extra).to_history_dicts() == [
        {"role": "user", "content": [{"type": "text", "text": "旧图"}, image]}
    ]


def test_merge_boundary_user_turns_keeps_content_when_not_user():
    base = [{"role": "user", "content": "提问"}, {"role": "assistant", "content": "回复"}]
    extra = [{"role": "user", "content": "新提问"}]
    assert merge_boundary_user_turns(base, extra).to_history_dicts() == [*base, *extra]
