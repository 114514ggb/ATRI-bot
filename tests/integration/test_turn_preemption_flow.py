"""轮次抢占链路：被抢占轮次不发送任何内容（含无法解析兜底）、不写回上下文"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from tests.support.bot_env import BotEnv

pytestmark = pytest.mark.integration


def _completion(content: str) -> dict[str, Any]:
    return {
        "id": "preemption-flow",
        "object": "chat.completion",
        "created": 0,
        "model": "fake-model",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": content},
            }
        ],
        "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
    }


async def test_preempted_turn_does_not_send_unparseable_fallback(
    bot: BotEnv,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """旧轮次返回无法解析的格式时，若已被抢占则不能发兜底合并转发"""
    started = asyncio.Event()
    release = asyncio.Event()
    calls = {"n": 0}

    async def scripted(model: str, remainder: dict, *args: Any, **kwargs: Any) -> dict:
        calls["n"] += 1
        if calls["n"] == 1:
            started.set()
            await release.wait()
            return _completion("这不是 JSON，无法解析")
        return _completion(
            '{"decision": "speak", "content": ["第二次回复"], "reason": "r"}'
        )

    monkeypatch.setattr(bot.model_api, "generate_json_ample", scripted)

    first_event = await bot.build_group_envelope(
        group_id=1001, user_id=5001, text="第一条", at=True, message_id=901
    )
    second_event = await bot.build_group_envelope(
        group_id=1001, user_id=5001, text="第二条", at=True, message_id=902
    )
    prompt = "你现在被群里的人@到了，最好回复一下别人"

    first_task = asyncio.create_task(
        bot.group_chat.step(event=first_event, prompt=prompt, group_id=1001)
    )
    await asyncio.wait_for(started.wait(), timeout=2)

    second_task = asyncio.create_task(
        bot.group_chat.step(event=second_event, prompt=prompt, group_id=1001)
    )
    # 给第二条消息走到 turns.submit 并置位抢占标志
    await asyncio.sleep(0.05)
    release.set()

    await asyncio.gather(first_task, second_task)
    await bot.wait_sent()

    texts = "".join(bot.send_client.sent_texts)
    assert "第二次回复" in texts
    assert "无法解析" not in texts
    assert not bot.send_client.calls_named("send_group_merge_text")

    # 被抢占轮次的回复不应写进共享上下文
    group_context = bot.chat_manager.group_dict[1001]
    stored = str(group_context.chat_context.messages)
    assert "这不是 JSON" not in stored
