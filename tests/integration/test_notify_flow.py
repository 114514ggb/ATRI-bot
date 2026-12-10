"""ChatBasics 通知入口（notify / notify_chat）集成测试

覆盖：
- 私聊纯文本通知：写入用户级增量上下文，并写回长期上下文；
- 群级通知（无 user_id）：落到群上下文；
- 群 + user_id：落到该用户的用户级增量上下文（与聊天入口一致）；
- 缺少目标 / 目标与服务不匹配：明确报错；
- 图片消息段：主模型有视觉能力时直传 base64，无能力时降级为文字描述；
- ``interrupt=False`` 时正在跑的 run 在轮次边界 drain，不额外起请求；
- ``interrupt=True`` 时取消旧 run 并继承已有增量重跑；
- ``notify_chat`` 扁平入口按 source 解析发送客户端。
"""

from __future__ import annotations

import asyncio
import json

import pytest

from atribot.core.type.chat_message_types import ImageSegment, RecordSegment
from atribot.core.type.chat_target import ChatTarget
from tests.support.bot_env import BotEnv
from tests.support.helpers import wait_until

pytestmark = pytest.mark.integration


async def test_text_notification_is_written_back_to_private_context(bot: BotEnv) -> None:
    ok = await bot.private_chat.notify(
        ChatTarget(user_id=3001),
        "后台任务完成：exit_code=0",
        send_client=bot.send_client,
        kind="tool",
        commit_text="后台任务完成：exit_code=0",
    )
    assert ok is True

    context = (await bot.chat_manager.get_private_context(3001)).increment_context
    await wait_until(lambda: context.is_idle, timeout=5.0, message="通知 run 未结束")

    assert len(bot.model_api.calls) == 1
    payload = json.dumps(bot.model_api.calls[0]["payload"], ensure_ascii=False)
    assert "后台任务完成" in payload

    stored = bot.chat_manager.private_dict[3001].chat_context.messages
    assert "后台任务完成" in json.dumps(stored, ensure_ascii=False)


async def test_notification_without_user_falls_back_to_group_context(bot: BotEnv) -> None:
    ok = await bot.group_chat.notify(
        ChatTarget(group_id=1101),
        "群后台任务完成",
        send_client=bot.send_client,
        kind="tool",
        commit_text="群后台任务完成",
    )
    assert ok is True

    context = (await bot.chat_manager.get_group_context(1101)).increment_context
    await wait_until(lambda: context.is_idle, timeout=5.0, message="群通知 run 未结束")

    assert len(bot.model_api.calls) == 1
    payload = json.dumps(bot.model_api.calls[0]["payload"], ensure_ascii=False)
    assert "群后台任务完成" in payload

    stored = bot.chat_manager.group_dict[1101].chat_context.messages
    assert "群后台任务完成" in json.dumps(stored, ensure_ascii=False)


async def test_group_notification_with_user_uses_user_increment_context(bot: BotEnv) -> None:
    ok = await bot.group_chat.notify(
        ChatTarget(group_id=1102, user_id=3101),
        "用户级群通知",
        send_client=bot.send_client,
        kind="tool",
    )
    assert ok is True

    context = (await bot.chat_manager.get_private_context(3101)).increment_context
    await wait_until(lambda: context.is_idle, timeout=5.0, message="通知 run 未结束")

    payload = json.dumps(bot.model_api.calls[0]["payload"], ensure_ascii=False)
    assert "用户级群通知" in payload


def test_chat_target_requires_an_id() -> None:
    with pytest.raises(ValueError):
        ChatTarget()


def test_chat_target_scope() -> None:
    assert ChatTarget(group_id=1).scope == "group"
    assert ChatTarget(group_id=1, user_id=2).scope == "group"
    assert ChatTarget(user_id=2).scope == "private"


async def test_chat_target_from_event_copies_ids_and_source(bot: BotEnv) -> None:
    envelope = await bot.build_private_envelope(
        user_id=3099, text="触发", message_id=899
    )
    target = ChatTarget.from_event(envelope)

    assert target.group_id is None
    assert target.user_id == 3099
    assert target.source == envelope.source


async def test_notify_rejects_mismatched_scene(bot: BotEnv) -> None:
    with pytest.raises(ValueError):
        await bot.private_chat.notify(
            ChatTarget(group_id=1103), "错场景", send_client=bot.send_client
        )


async def test_image_segment_is_passed_through_when_model_supports_vision(
    bot: BotEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    import atribot.LLMchat.chat as chat_module

    class _Converted:
        data = "ZmFrZQ=="
        mime = "image/jpeg"

    async def fake_convert(*args: object, **kwargs: object) -> _Converted:
        return _Converted()

    monkeypatch.setattr(chat_module, "url_to_image_jpeg", fake_convert)

    bot.private_chat.visual_sense = True
    segment = ImageSegment(
        file=None,  # type: ignore[arg-type]  # 测试不真正下载
        url="https://example.com/chart.png",
        summary="图表",
    )

    ok = await bot.private_chat.notify(
        ChatTarget(user_id=3002), [segment], send_client=bot.send_client, kind="tool"
    )
    assert ok is True

    context = (await bot.chat_manager.get_private_context(3002)).increment_context
    await wait_until(lambda: context.is_idle, timeout=5.0, message="通知 run 未结束")

    payload = bot.model_api.calls[0]["payload"]
    blocks = [
        part
        for message in payload["messages"]
        if isinstance(message.get("content"), list)
        for part in message["content"]
    ]
    assert any(part.get("type") == "image_url" for part in blocks), (
        "有视觉能力时应直传图片内容段"
    )


async def test_image_segment_is_described_when_model_lacks_vision(bot: BotEnv) -> None:
    bot.private_chat.visual_sense = False
    segment = ImageSegment(
        file=None,  # type: ignore[arg-type]
        url="https://example.com/chart.png",
        summary="图表",
    )
    segment._text_description = "（测试图片描述）"

    await bot.private_chat.notify(
        ChatTarget(user_id=3003), [segment], send_client=bot.send_client, kind="tool"
    )
    context = (await bot.chat_manager.get_private_context(3003)).increment_context
    await wait_until(lambda: context.is_idle, timeout=5.0, message="通知 run 未结束")

    payload = json.dumps(bot.model_api.calls[0]["payload"], ensure_ascii=False)
    assert "（测试图片描述）" in payload


async def test_audio_segment_is_rendered(bot: BotEnv) -> None:
    bot.private_chat.audio_sense = False
    segment = RecordSegment(
        file=None,  # type: ignore[arg-type]
        url="https://example.com/voice.mp3",
    )
    segment._text_description = "（测试音频转写）"

    await bot.private_chat.notify(
        ChatTarget(user_id=3004), [segment], send_client=bot.send_client, kind="tool"
    )
    context = (await bot.chat_manager.get_private_context(3004)).increment_context
    await wait_until(lambda: context.is_idle, timeout=5.0, message="通知 run 未结束")

    payload = json.dumps(bot.model_api.calls[0]["payload"], ensure_ascii=False)
    assert "（测试音频转写）" in payload


async def test_non_interrupt_notification_drains_into_running_round(bot: BotEnv) -> None:
    gate = asyncio.Event()
    bot.model_api.gate = gate

    envelope = await bot.build_private_envelope(
        user_id=3005, text="在吗", message_id=851
    )
    await bot.private_chat.step([envelope], "测试私聊")
    await bot.wait_llm(1)

    ok = await bot.private_chat.notify(
        ChatTarget(user_id=3005), "后台结果已就绪", send_client=bot.send_client, kind="tool"
    )
    assert ok is True

    context = (await bot.chat_manager.get_private_context(3005)).increment_context
    assert len(context.pending) == 1, "运行中的通知应排队"
    assert len(bot.model_api.calls) == 1, "通知不应立刻额外起一次 run"

    gate.set()
    await wait_until(lambda: context.is_idle, timeout=5.0, message="增量上下文未空闲")

    assert len(bot.model_api.calls) == 2, "通知应在轮次边界注入后再请求一次"
    payload = json.dumps(bot.model_api.calls[1]["payload"], ensure_ascii=False)
    assert "后台结果已就绪" in payload


async def test_interrupt_notification_cancels_and_reuses_history(bot: BotEnv) -> None:
    gate = asyncio.Event()
    bot.model_api.gate = gate

    envelope = await bot.build_private_envelope(
        user_id=3006, text="第一条", message_id=861
    )
    await bot.private_chat.step([envelope], "测试私聊")
    await bot.wait_llm(1)

    context = (await bot.chat_manager.get_private_context(3006)).increment_context
    assert context.state == "running"

    await bot.private_chat.notify(
        ChatTarget(user_id=3006),
        "插队消息",
        send_client=bot.send_client,
        kind="user",
        interrupt=True,
    )

    assert context.generation == 2, "interrupt 应推进代际并重跑"

    gate.set()
    await wait_until(lambda: context.is_idle, timeout=5.0, message="增量上下文未空闲")

    payload = json.dumps(bot.model_api.calls[1]["payload"], ensure_ascii=False)
    assert "第一条" in payload, "继承的增量上下文应保留旧内容"
    assert "插队消息" in payload


async def test_notify_chat_resolves_send_client_from_source(bot: BotEnv) -> None:
    from atribot.LLMchat.notify import notify_chat

    ok = await notify_chat(
        "扁平入口通知",
        user_id=3007,
        source=bot.adapter.source_name,
        kind="tool",
    )
    assert ok is True, "应按 source 解析到假适配器的发送客户端"

    context = (await bot.chat_manager.get_private_context(3007)).increment_context
    await wait_until(lambda: context.is_idle, timeout=5.0, message="通知 run 未结束")

    payload = json.dumps(bot.model_api.calls[0]["payload"], ensure_ascii=False)
    assert "扁平入口通知" in payload


async def test_notify_chat_rejects_target_and_ids_together() -> None:
    from atribot.LLMchat.notify import notify_chat

    with pytest.raises(ValueError):
        await notify_chat("x", target=ChatTarget(user_id=1), user_id=2)
