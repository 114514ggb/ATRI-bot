"""离线集成测试夹具

用法::

    async def test_xxx(bot: BotEnv) -> None: ...
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from atribot.core.service_container import container
from tests.support.bot_env import BotEnv, boot_bot
from tests.support.helpers import log_shared_contexts, trace_chat_contexts


@pytest.fixture
async def bot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[BotEnv]:
    """启动一套完整的离线机器人环境，用例结束后彻底清理容器

    同时把每轮临时/继承上下文以人类可读形式打到日志（检索关键字 TestContext）。
    """
    env = await boot_bot(tmp_path)
    trace_chat_contexts(env, monkeypatch)
    try:
        yield env
    finally:
        log_shared_contexts(env)
        await env.shutdown()
        assert not container.exists("PlatformManager"), "PlatformManager 未清理"
        assert not container.exists("database"), "database 未清理"
