"""用户级唯一增量上下文集成测试

覆盖：
- 并发 get_private_context 只创建一个实例；
- 用户新消息中断正在运行的 run，并用同一个增量上下文重跑；
- 运行中的内部通知排队，等模型轮次之间 drain，而不是并发再开一个 run。
"""

from __future__ import annotations

import asyncio
import json

import pytest

from tests.support.bot_env import BotEnv
from tests.support.helpers import wait_until

pytestmark = pytest.mark.integration


async def test_concurrent_get_private_context_creates_one_instance(bot: BotEnv) -> None:
    results = await asyncio.gather(
        *(bot.chat_manager.get_private_context(7777) for _ in range(8))
    )

    assert len({id(context) for context in results}) == 1
    assert bot.chat_manager.private_dict[7777] is results[0]


async def test_new_private_message_interrupts_and_reuses_increment_context(
    bot: BotEnv,
) -> None:
    gate = asyncio.Event()
    bot.model_api.gate = gate
    private = bot.private_chat

    first = await bot.build_private_envelope(
        user_id=2001, text="第一条消息", message_id=701
    )
    await private.step([first], "测试私聊")

    await bot.wait_llm(1)
    context = (await bot.chat_manager.get_private_context(2001)).increment_context
    assert context.state == "running", "首轮 run 应正在进行"

    second = await bot.build_private_envelope(
        user_id=2001, text="第二条消息", message_id=702
    )
    await private.step([second], "测试私聊")

    # submit 会取消旧 run 并立即启动新 run（generation+1）
    assert context.generation == 2

    gate.set()
    await wait_until(lambda: context.is_idle, timeout=5.0, message="增量上下文未空闲")

    assert len(bot.model_api.calls) == 2, "第一个 run 被取消，只应产生两次模型请求"
    second_payload = json.dumps(
        bot.model_api.calls[1]["payload"], ensure_ascii=False
    )
    assert "第一条消息" in second_payload
    assert "第二条消息" in second_payload

    sent = "".join(bot.send_client.sent_texts)
    assert sent.count("你好呀，我是ATRI") == 1, "中断后不应重复发送"

    private_context = bot.chat_manager.private_dict[2001]
    stored = private_context.chat_context.messages
    user_messages = [m for m in stored if m["role"] == "user"]
    assistant_messages = [m for m in stored if m["role"] == "assistant"]
    assert len(user_messages) == 2
    assert "第一条消息" in user_messages[0]["content"]
    assert "第二条消息" in user_messages[1]["content"]
    assert len(assistant_messages) == 1, "被取消的 run 不能提交 assistant 消息"


async def test_internal_notification_is_drained_within_running_round(
    bot: BotEnv,
) -> None:
    gate = asyncio.Event()
    bot.model_api.gate = gate

    first = await bot.build_private_envelope(
        user_id=2001, text="在吗", message_id=711
    )
    await bot.private_chat.step([first], "测试私聊")
    await bot.wait_llm(1)

    internal_event = await bot.build_private_envelope(
        user_id=2001, text="定时提醒", message_id=712
    )
    await bot.private_chat.trigger_internal_thought("提醒我喝水", internal_event)

    context = (await bot.chat_manager.get_private_context(2001)).increment_context
    assert len(context.pending) == 1, "运行中的内部通知应排队"
    assert len(bot.model_api.calls) == 1, "内部通知不应立即额外起一次 run"

    gate.set()
    await wait_until(lambda: context.is_idle, timeout=5.0, message="增量上下文未空闲")

    assert len(bot.model_api.calls) == 2, "通知应在本轮内 drain 后追加一次模型请求"
    notification_payload = json.dumps(
        bot.model_api.calls[1]["payload"], ensure_ascii=False
    )
    assert "提醒我喝水" in notification_payload

    stored = bot.chat_manager.private_dict[2001].chat_context.messages
    stored_text = json.dumps(stored, ensure_ascii=False)
    assert "在吗" in stored_text
    assert "提醒我喝水" in stored_text


async def test_idle_internal_notification_starts_debounced_run(bot: BotEnv) -> None:
    internal_event = await bot.build_private_envelope(
        user_id=2001, text="定时提醒", message_id=721
    )
    context = (await bot.chat_manager.get_private_context(2001)).increment_context
    context.notify_debounce_seconds = 0.02

    await bot.private_chat.trigger_internal_thought("该睡觉了", internal_event)
    await wait_until(lambda: context.is_idle, timeout=5.0, message="通知 run 未结束")

    assert len(bot.model_api.calls) == 1
    payload = json.dumps(bot.model_api.calls[0]["payload"], ensure_ascii=False)
    assert "该睡觉了" in payload


async def test_group_internal_thought_with_user_uses_user_context(bot: BotEnv) -> None:
    internal_event = await bot.build_group_envelope(
        group_id=1001, user_id=5001, text="定时提醒", message_id=731
    )
    context = (await bot.chat_manager.get_private_context(5001)).increment_context
    context.notify_debounce_seconds = 0.02

    await bot.group_chat.trigger_internal_thought("群提醒", internal_event)
    await wait_until(lambda: context.is_idle, timeout=5.0, message="群通知 run 未结束")

    assert len(bot.model_api.calls) == 1
    payload = json.dumps(bot.model_api.calls[0]["payload"], ensure_ascii=False)
    assert "群提醒" in payload
    stored = bot.chat_manager.group_dict[1001].chat_context.messages
    assert "群提醒" in json.dumps(stored, ensure_ascii=False)
