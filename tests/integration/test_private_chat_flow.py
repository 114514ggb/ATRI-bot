"""私聊链路冒烟：7s 聚合窗口（手动 flush）→ 真实 PrivateChat → 假模型"""

from __future__ import annotations

import pytest

from atribot.core.type.chat_types import WindowCloseReason
from atribot.LLMchat.private_chat_trigger import privateChatTrigger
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
