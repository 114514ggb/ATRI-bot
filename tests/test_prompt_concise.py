"""继承上一轮增量上下文时的精简提示词模式"""

from types import SimpleNamespace

from atribot.LLMchat.prepare_model_prompt import build_prompt


def _prompt() -> build_prompt:
    prompt = build_prompt.__new__(build_prompt)
    prompt.config = SimpleNamespace(account=SimpleNamespace(id=12345, name="ATRI"))
    return prompt


def test_json_reminder_concise_is_shorter_but_keeps_actions():
    full = build_prompt.json_output_reminder()
    concise = build_prompt.json_output_reminder(concise=True)

    assert '"actions"' in concise
    assert len(concise) < len(full)
    assert '"actions"' in full


def test_group_environment_concise_keeps_group_id():
    prompt = _prompt()
    concise = prompt.group_environment_block(999, concise=True)

    assert "999" in concise
    assert "<environment>" in concise
    assert len(concise) < len(prompt.group_environment_block(999))


def test_private_environment_concise_keeps_user_id():
    prompt = _prompt()
    concise = prompt.private_environment_block(888, concise=True)

    assert "888" in concise
    assert "<environment>" in concise
    assert len(concise) < len(prompt.private_environment_block(888))
