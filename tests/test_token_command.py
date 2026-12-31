"""End-to-end command tests for /token card rendering and OneBot message dispatch."""

import runpy
from base64 import b64decode
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image

from atribot.commands.bromidic.token_report import render_report
from atribot.core.command.command_parsing import CommandSystem
from atribot.core.platform.onebot.message_event import OneBotMessageEvent
from atribot.core.platform.onebot.send import OneBotSendClient
from atribot.core.service_container import container


def _ctx(role: str):
    return SimpleNamespace(chat_context=SimpleNamespace(play_role=role))


@pytest.fixture
def token_command(monkeypatch):
    # 保留命令解析、角色选择、统计汇总以及真实 OneBot 消息序列化，隔离数据库和网络。
    monkeypatch.setattr(container, "get_by_type", Mock())
    command = CommandSystem()
    tokens = AsyncMock()
    usage = {
        "prompt_tokens": 100000,
        "completion_tokens": 2500,
        "cache_hit_tokens": 80000,
        "total_tokens": 102500,
    }
    tokens.get_period_token_statistics.return_value = dict(usage)
    tokens.get_model_token_breakdown.return_value = [dict(usage, model="m1", rank=1, percent=100.0)]
    chat = AsyncMock()
    chat.get_private_context.return_value = _ctx("洛可可")
    config = Mock()
    config.model.connect.user_global_context = True
    services = {
        "CommandSystem": command,
        "TokenManager": tokens,
        "ChatManager": chat,
        "config": config,
    }
    monkeypatch.setattr(container, "get", services.__getitem__)
    render = Mock(wraps=render_report)
    monkeypatch.setattr("atribot.commands.bromidic.token_report.render_report", render)
    runpy.run_module("atribot.commands.bromidic.token_command")

    client = object.__new__(OneBotSendClient)
    client._send_impl = AsyncMock(return_value={"status": "ok"})
    event = OneBotMessageEvent(
        SimpleNamespace(time=0, user_id=42, group_id=100, pure_text="/token"),
        send_client=client,
    )
    return SimpleNamespace(
        dispatch=command.dispatch_command,
        event=event,
        send=client._send_impl,
        tokens=tokens,
        chat=chat,
        config=config,
        render=render,
    )


@pytest.mark.parametrize(("text", "group", "user"), [
    ("/token", None, 42),
    ("/tokens --user 73", None, 73),
    ("/token -g 82", 82, None),
])
async def test_token_command_renders_png_and_reports_cache_hit(token_command, text, group, user):
    cmd = token_command
    cmd.event.event.pure_text = text
    cmd.event.set_extra("group_context", _ctx("ATRI"))
    await cmd.dispatch(cmd.event)

    cmd.chat.get_private_context.assert_awaited_once_with(42)
    cmd.tokens.get_period_token_statistics.assert_awaited_once_with(user_id=user, group_id=group, days=30)
    cmd.tokens.get_model_token_breakdown.assert_awaited_once_with(user_id=user, group_id=group, days=7)
    _, kind, target, report = cmd.render.call_args.args
    assert (kind, target) == (("群", group) if group else ("用户", user))
    for stats in (report.period, report.models[0]):
        assert (stats.cached, stats.hit_rate, stats.uncached, stats.output) == (80000, 80, 20000, 2500)
    cmd.send.assert_awaited_once()
    action, payload = cmd.send.await_args.args
    assert action == "send_group_msg" and payload["group_id"] == 100
    segment, = payload["message"]
    assert segment["type"] == "image"
    url = segment["data"]["file"]
    assert url.startswith("base64://")
    with Image.open(BytesIO(b64decode(url.removeprefix("base64://"), validate=True))) as card:
        assert card.format == "PNG" and card.size == (1920, 1080)
        card.verify()


async def test_token_command_follows_role_changes_with_default_fallback(token_command):
    cmd = token_command
    cmd.config.model.connect.user_global_context = False
    context = _ctx("未制作的人设")
    cmd.event.set_extra("group_context", context)
    await cmd.dispatch(cmd.event)
    assert cmd.render.call_args.args[0].portrait == "猫娘ATRI.png"
    fallback_segment, = cmd.send.await_args.args[1]["message"]
    assert fallback_segment["type"] == "image"

    images = [fallback_segment["data"]["file"]]
    for role, portrait in (("洛可可", "洛可可.png"), ("Molili", "Molili.png"), ("千绘莉", "千绘莉.png")):
        context.chat_context.play_role = role
        await cmd.dispatch(cmd.event)
        assert cmd.render.call_args.args[0].portrait == portrait
        segment, = cmd.send.await_args.args[1]["message"]
        assert segment["type"] == "image"
        images.append(segment["data"]["file"])
    assert len(set(images)) == 4
    cmd.chat.get_private_context.assert_not_awaited()
    cmd.chat.get_group_context.assert_not_awaited()
    assert cmd.render.call_count == 4


async def test_token_command_handles_zero_and_unknown_cache_in_private_message(token_command):
    cmd = token_command
    cmd.config.model.connect.user_global_context = False
    cmd.event.group_id = None
    cmd.tokens.get_period_token_statistics.return_value = {"prompt_tokens": 100}
    cmd.tokens.get_model_token_breakdown.return_value[0]["cache_hit_tokens"] = 0
    await cmd.dispatch(cmd.event)
    report = cmd.render.call_args.args[-1]
    assert report.period.cached is None and report.period.uncached is None
    assert report.models[0].hit_rate == 0 and report.models[0].uncached == 100000
    cmd.send.assert_awaited_once()
    action, payload = cmd.send.await_args.args
    assert action == "send_private_msg" and payload["user_id"] == 42
    segment, = payload["message"]
    assert segment["type"] == "image" and segment["data"]["file"].startswith("base64://")


async def test_token_command_reports_failed_send(token_command):
    cmd = token_command
    cmd.send.return_value = {"status": "failed"}
    await cmd.dispatch(cmd.event)
    assert cmd.send.await_count == 2
    error, = cmd.send.await_args.args[1]["message"]
    assert error["type"] == "text" and "发送失败" in error["data"]["text"]
