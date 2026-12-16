"""群聊链路冒烟：@ 消息 → 真实 GroupChat → 假模型 → 发送 + token 统计"""

from __future__ import annotations

import pytest

from tests.support.bot_env import BotEnv

pytestmark = pytest.mark.integration


async def test_group_at_message_runs_group_chat(bot: BotEnv) -> None:
    """被 @ 的群消息走完整 GroupChat.step：贴表情 → 模型 → 格式化发送 → token 落库"""
    assert await bot.inject_group(group_id=1001, user_id=5001, text="你好呀", at=True, message_id=401)
    await bot.settle()

    assert bot.model_api.calls, "GroupChat 未向模型发起请求"
    assert bot.model_api.calls[0]["entry"] in {"generate_json_ample", "generate_json_ample_stream"}

    # token 写入是 step 的最后一步，等到它就说明整轮链路跑完了
    await bot.wait_sql("INSERT INTO token_statistics")
    await bot.wait_sent()
    assert "你好呀，我是ATRI" in bot.send_client.sent_text

    # GroupChat.step 开头会给消息贴表情，证明走的是真实业务方法
    assert bot.send_client.calls_named("set_msg_emoji_like")

    token_params = bot.db.params_of("INSERT INTO token_statistics")
    assert token_params, "token 用量未落库"
    user_id, group_id, _model, prompt_tokens, completion_tokens, cache_hit_tokens = token_params[0]
    assert user_id == 5001
    assert group_id == 1001
    assert (prompt_tokens, completion_tokens) == (11, 7)
    assert cache_hit_tokens == 0

    # 上下文被更新（ChatManager 中间件 + GroupChat 写回）
    group_context = bot.chat_manager.group_dict[1001]
    assert group_context.chat_context.messages


async def test_group_context_archived_to_db(bot: BotEnv) -> None:
    """ChatManager 的定时归档入口能把手上的上下文 UPSERT 进 chat_context"""
    assert await bot.inject_group(group_id=1001, user_id=5001, text="今天天气不错", at=True, message_id=402)
    await bot.settle()

    bot.db.clear()
    await bot.chat_manager.context_storage()

    assert bot.db.params_of("INSERT INTO chat_context"), "上下文未归档到 chat_context"
