"""私聊链路冒烟：7s 聚合窗口（手动 flush）→ 真实 PrivateChat → 假模型"""

from __future__ import annotations

import pytest

from atribot.core.type.chat_types import WindowCloseReason
from atribot.LLMchat.private_chat_trigger import privateChatTrigger
from atribot.LLMchat.turn_manager import TurnPhase
from tests.support.bot_env import BotEnv

pytestmark = pytest.mark.integration


async def test_private_window_flush_triggers_private_chat(bot: BotEnv) -> None:
    """白名单用户的私聊先入聚合窗口，窗口关闭后整批交给 PrivateChat"""
    trigger = privateChatTrigger()
    envelope = await bot.build_private_envelope(user_id=2001, text="在吗", message_id=601)

    # 等价于 ChatManager._ContextLoader 的私聊分支
    private_context = await bot.chat_manager.get_private_context(2001)
    private_context.time_window.add()
    envelope._extra["private_context"] = private_context

    assert await trigger.decision(envelope) is True, "白名单用户应由聚合窗口接管"
    assert trigger.message_window.pending(2001) == 1
    assert bot.model_api.calls == [], "窗口未关闭前不应调用模型"

    snapshot = trigger.message_window.flush(2001, WindowCloseReason.MANUAL)
    assert snapshot and len(snapshot) == 1

    await bot.wait_llm(1)
    await bot.wait_sql("INSERT INTO token_statistics")
    await bot.wait_sent()

    assert "你好呀，我是ATRI" in bot.send_client.sent_text
    assert bot.send_client.calls_named("set_input_status"), "PrivateChat.step 应先同步输入状态"
    assert bot.db.params_of("INSERT INTO token_statistics"), "私聊 token 用量未落库"


async def test_private_non_whitelisted_user_skipped(bot: BotEnv) -> None:
    """非白名单用户的私聊不进入 LLM"""
    trigger = privateChatTrigger()
    envelope = await bot.build_private_envelope(user_id=2999, text="你好", message_id=602)

    assert await trigger.decision(envelope) is False
    assert trigger.message_window.pending(2999) == 0
    assert bot.model_api.calls == []


async def test_private_message_through_bus_stays_in_window(bot: BotEnv) -> None:
    """走完整总线：私聊白名单用户的消息被聚合窗口接管（stop_propagation），不立刻回复"""
    assert await bot.inject_private(user_id=2001, text="喂喂", message_id=603)
    await bot.settle()

    assert bot.model_api.calls == [], "7s 窗口内不应立刻调用模型"
    assert 2001 in bot.chat_manager.private_dict, "私聊上下文应由 ChatManager 中间件加载"


async def test_private_message_during_requesting_preempts_immediately_without_aggregation(
    bot: BotEnv,
) -> None:
    """请求迭代阶段(REQUESTING)收到新私聊消息：不走聚合窗口，单条立即打断当前轮次"""
    import asyncio

    trigger = privateChatTrigger()
    # 把窗口设得极长：若第二条错误地走了聚合窗口，本测试会直接超时失败
    trigger.message_window.window_seconds = 30.0

    first_llm_entered = asyncio.Event()
    release_first_llm = asyncio.Event()
    orig_respond = bot.model_api._respond
    call_no = 0

    async def slow_first_respond(entry, model, payload, headers=None, user_id=None):
        nonlocal call_no
        call_no += 1
        if call_no == 1:
            bot.model_api.calls.append({
                "entry": entry,
                "model": model,
                "payload": payload,
                "headers": headers,
                "user_id": user_id,
            })
            first_llm_entered.set()
            await release_first_llm.wait()
            return {
                "id": "fake-completion-old",
                "object": "chat.completion",
                "created": 0,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": '{"decision": "speak", "content": ["旧轮次不应发出"], "reason": "old"}',
                        },
                    }
                ],
                "usage": dict(bot.model_api.usage),
            }
        return await orig_respond(entry, model, payload, headers=headers, user_id=user_id)

    bot.model_api._respond = slow_first_respond  # type: ignore[method-assign]

    private_context = await bot.chat_manager.get_private_context(2001)

    # 1) 空闲状态首条消息：进入聚合窗口
    ev1 = await bot.build_private_envelope(user_id=2001, text="第一条消息", message_id=620)
    ev1._extra["private_context"] = private_context
    assert await trigger.decision(ev1) is True
    assert trigger.message_window.pending(2001) == 1

    # 聚合完成，进入 REQUESTING 阶段
    assert trigger.message_window.flush(2001, WindowCloseReason.TIMEOUT) == [ev1]
    await asyncio.wait_for(first_llm_entered.wait(), timeout=2.0)
    handle1 = bot.chat_manager.turns._handles["user:2001"]
    assert bot.chat_manager.turns.get_phase("user:2001") is TurnPhase.REQUESTING

    # 2) 请求迭代阶段来一条新消息：不应入窗(pending == 0)，而是单条立即触发抢占
    ev2 = await bot.build_private_envelope(user_id=2001, text="补充打断消息", message_id=621)
    ev2._extra["private_context"] = private_context
    second_task = asyncio.create_task(trigger.decision(ev2))

    await asyncio.wait_for(handle1.preempt.wait(), timeout=1.0)
    assert trigger.message_window.pending(2001) == 0, "请求迭代阶段的新消息不应进入聚合窗口"

    # 放行第一轮旧请求结束，第二轮接管增量上下文完成回复
    release_first_llm.set()
    assert await asyncio.wait_for(second_task, timeout=3.0) is True
    await bot.wait_llm(2)
    await bot.wait_sent(1)

    assert "旧轮次不应发出" not in bot.send_client.sent_text
    assert "你好呀，我是ATRI" in bot.send_client.sent_text


async def test_private_message_during_finishing_enters_new_aggregation_window(
    bot: BotEnv,
) -> None:
    """最后回复发送/收尾阶段(FINISHING)收到新私聊消息：不打断当前发送，而是进入新一轮聚合窗口"""
    import asyncio

    trigger = privateChatTrigger()
    trigger.message_window.window_seconds = 0.08

    sending_entered = asyncio.Event()
    release_sending = asyncio.Event()
    orig_send_private_msg = bot.send_client.send_private_msg

    first_send = True

    async def slow_first_send(user_id: int, message: str | list, auto_escape: bool = False):
        nonlocal first_send
        if first_send:
            first_send = False
            sending_entered.set()
            await release_sending.wait()
        return await orig_send_private_msg(user_id=user_id, message=message, auto_escape=auto_escape)

    bot.send_client.send_private_msg = slow_first_send  # type: ignore[method-assign]

    private_context = await bot.chat_manager.get_private_context(2001)

    ev1 = await bot.build_private_envelope(user_id=2001, text="第一条", message_id=630)
    ev1._extra["private_context"] = private_context
    assert await trigger.decision(ev1) is True
    assert trigger.message_window.flush(2001, WindowCloseReason.TIMEOUT) == [ev1]

    # 等第一轮进入最终发送阶段：此时应已切为 FINISHING，不再是 REQUESTING
    await asyncio.wait_for(sending_entered.wait(), timeout=2.0)
    handle1 = bot.chat_manager.turns._handles["user:2001"]
    assert bot.chat_manager.turns.get_phase("user:2001") is TurnPhase.FINISHING

    # 发送期间收到新消息：应进入新一轮聚合窗口，不打断正在发送的第一轮
    ev2 = await bot.build_private_envelope(user_id=2001, text="发送期间的新消息", message_id=631)
    ev2._extra["private_context"] = private_context
    assert await trigger.decision(ev2) is True
    assert trigger.message_window.pending(2001) == 1
    assert handle1.preempted is False

    # 放行第一轮发送完成，新一轮聚合窗口到期后正常触发第二次 LLM 回复
    release_sending.set()
    await bot.wait_llm(2)
    await bot.wait_sent(2)
