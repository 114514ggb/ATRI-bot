"""离线机器人运行环境

把生产代码里除「网络 / 数据库 / LLM」之外的部分全部跑起来：

    假适配器注入原始事件
      → OneBotAdapter._on_raw_message（真实解析）
      → MessageQueue（真实队列）
      → Pipeline（真实白名单 + ChatManager 上下文中间件）
      → EventBus（真实路由 / 优先级 / stop_propagation）
      → GroupChat / PrivateChat / CommandSystem（真实业务）
      → 假发送客户端（记录）+ 假数据库（记录 SQL）+ 假模型 API（脚本化回复）
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from tests.support import events as ev_builder
from tests.support.fakes import (
    FAKE_BOT_ID,
    FAKE_BOT_NICKNAME,
    FakeAdapter,
    FakeDB,
    FakeLLMConnectionManager,
    FakeMediaProcessor,
    FakeMemorySystem,
    FakeSkillsManager,
    FakeToolCalls,
    FakeUserSystem,
)
from tests.support.helpers import wait_for_coro, wait_until

CONFIG_ENV = "ATRI_CONFIG_PATH"
FILE_LOG_ENV = "ATRI_FILE_LOG"


class BotEnv:
    """一次集成测试的机器人运行环境"""

    def __init__(
        self,
        *,
        tmp_path: Path,
        config: Any,
        db: FakeDB,
        platform_manager: Any,
        supervisor: Any,
        chat_manager: Any,
        group_chat: Any,
        private_chat: Any,
        command_system: Any,
        adapter: FakeAdapter,
        supplier: FakeLLMConnectionManager,
        framework: Any,
        preexisting_services: set[str],
        env_backup: dict[str, str | None],
    ) -> None:
        self.tmp_path = tmp_path
        self.config = config
        self.db = db
        self.platform_manager = platform_manager
        self.pm = platform_manager
        """PlatformManager 的短别名"""
        self.supervisor = supervisor
        self.chat_manager = chat_manager
        self.group_chat = group_chat
        self.private_chat = private_chat
        self.command_system = command_system
        self.adapter = adapter
        self.supplier = supplier
        self.framework = framework
        self._preexisting_services = preexisting_services
        self._env_backup = env_backup

    # ---------------- 断言辅助 ----------------

    @property
    def model_api(self) -> Any:
        """假模型 API（记录每次请求）"""
        return self.supplier.model_api

    @property
    def send_client(self) -> Any:
        """假发送客户端（记录每次发送）"""
        return self.adapter.send_client

    @property
    def queue(self) -> Any:
        return self.platform_manager.queue

    @property
    def event_bus(self) -> Any:
        return self.platform_manager.event_bus

    async def settle(self, timeout: float = 5.0) -> None:
        """等待队列排空、全部消息处理完毕，并等待增量上下文空闲

        增量 run 在独立 task 中执行，``settle`` 必须等它结束，否则断言
        ``model_api.calls`` / 发送记录时会落在任务启动之前。
        """
        bus = self.platform_manager.event_bus

        async def _idle() -> bool:
            await bus.wait_pending()
            return self.queue.depth == 0 and not bus._pending_tasks

        await wait_for_coro(_idle, timeout=timeout, message="消息总线未在超时内处理完积压消息")

        await wait_until(
            lambda: all(
                context.is_idle
                for context in self.chat_manager.iter_increment_contexts()
            ),
            timeout=timeout,
            message="增量上下文未在超时内进入空闲状态",
        )
        await self.flush_storage()

    async def flush_storage(self) -> None:
        """把 MessageStore 的批量缓冲区立即写出（否则断言数据库时会漏掉未 flush 的消息）"""
        from atribot.core.cache.message_store import MessageStore
        from atribot.core.service_container import container

        if container.exists("MessageStore"):
            await container.get_by_type(MessageStore).flush_now()

    async def wait_sql(self, keyword: str, count: int = 1, timeout: float = 5.0) -> None:
        """等待数据库记录中出现至少 count 条匹配 keyword 的调用"""
        await wait_until(
            lambda: len(self.db.sql_calls(keyword)) >= count,
            timeout=timeout,
            message=f"等待数据库写入超时: {keyword} (期望 {count} 条, 实际 {len(self.db.sql_calls(keyword))})",
        )

    async def wait_sent(self, count: int = 1, timeout: float = 5.0) -> None:
        """等待真实文本消息被发送至少 count 条"""
        await wait_until(
            lambda: len(self.send_client.sent_texts) >= count,
            timeout=timeout,
            message=f"等待发送超时: 期望 {count} 条文本, 实际 {len(self.send_client.sent_texts)} 条",
        )

    async def wait_llm(self, count: int = 1, timeout: float = 5.0) -> None:
        """等待模型 API 被调用至少 count 次"""
        await wait_until(
            lambda: len(self.model_api.calls) >= count,
            timeout=timeout,
            message=f"等待模型调用超时: 期望 {count} 次, 实际 {len(self.model_api.calls)}",
        )

    # ---------------- 事件注入 ----------------

    async def inject_group(self, **kwargs: Any) -> bool:
        """注入一条群聊消息（参数见 ``events.group_message``）"""
        return await self.adapter.inject(ev_builder.group_message(**kwargs))

    async def inject_private(self, **kwargs: Any) -> bool:
        """注入一条私聊消息（参数见 ``events.private_message``）"""
        return await self.adapter.inject(ev_builder.private_message(**kwargs))

    async def inject_command(self, **kwargs: Any) -> bool:
        """注入一条 ``@bot /cmd`` 消息（参数见 ``events.group_command``）"""
        return await self.adapter.inject(ev_builder.group_command(**kwargs))

    async def build_private_envelope(self, **kwargs: Any) -> Any:
        """只构造私聊事件信封（不入队），供直接驱动触发器使用"""
        return await self.adapter.build_envelope(ev_builder.private_message(**kwargs))

    async def build_group_envelope(self, **kwargs: Any) -> Any:
        """只构造群聊事件信封（不入队）"""
        return await self.adapter.build_envelope(ev_builder.group_message(**kwargs))

    # ---------------- 关闭 ----------------

    async def shutdown(self) -> None:
        """停止总线与调度器，并把本次启动注册进容器的服务全部注销"""
        from atribot.core.service_container import container

        try:
            await self.platform_manager.stop_all()
        finally:
            await self.supervisor.stop()

        try:
            from atribot.core.cache.message_store import MessageStore
            from atribot.core.service_container import container as _container

            if _container.exists("MessageStore"):
                await _container.get_by_type(MessageStore).cleanup()
        except Exception:
            pass

        for name in reversed(list(container._services)):
            if name in self._preexisting_services:
                continue
            container.unregister(name)

        for key, value in self._env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _write_config(
    tmp_path: Path,
    *,
    group_white_list: tuple[int, ...],
    private_white_list: tuple[int, ...],
    root_user_id: int,
    supplier: str,
    model: str,
    user_global_context: bool = False,
    chat_parameter: dict[str, Any] | None = None,
) -> Path:
    config_dir = tmp_path / "config"
    persona_dir = tmp_path / "personas"
    emoji_dir = tmp_path / "emoji"
    for directory in (config_dir, persona_dir, emoji_dir):
        directory.mkdir(parents=True, exist_ok=True)
    (persona_dir / "ATRI-test.txt").write_text("你是ATRI，这是集成测试用的人设。", encoding="utf-8")

    config_data: dict[str, Any] = {
        "platforms": {
            "fake": {
                "adapter": "fake",
                "connection_type": "WebSocket_client",
                "url": "127.0.0.1:1",
            }
        },
        "web_panel": {"enable": False},
        "root_user_id": root_user_id,
        "database": {
            "host": "127.0.0.1",
            "port": 5432,
            "user": "postgres",
            "password": "test",
            "database": "atri",
        },
        "file_path": {
            "emoji": str(emoji_dir),
            "relative_to_root": {
                "chat_manager": str(persona_dir),
                "supplier_config_path": str(config_dir / "supplier_config.json"),
                "mcp_config": str(config_dir / "mcp_server.json"),
            },
        },
        "model": {
            "connect": {
                "supplier": supplier,
                "model_name": model,
                "user_global_context": user_global_context,
            },
            "group_chat": {"supplier": "", "model_name": ""},
            "private_chat": {"supplier": "", "model_name": ""},
            "chat_parameter": chat_parameter or {
                "temperature": 0.5,
                "top_p": 0.9,
                "max_tokens": 512,
                "stream": False,
                "tool_choice": "auto",
            },
            "standby_model": [],
        },
        "ai_chat": {
            "playRole": "none",
            "ai_max_record": 6,
            "group_max_record": 10,
            "private_max_record": 10,
            "history_image_limit": 0,
            "history_audio_limit": 0,
            "history_video_limit": 0,
        },
        "group_white_list": list(group_white_list),
        "group_initiative_chat_white_list": list(group_white_list),
        "group_information_extraction": [],
        "private_chat_white_list": list(private_white_list),
        "tool_presets": [],
        "sand_box": {"type": "none"},
    }

    config_path = config_dir / "config.json"
    config_path.write_text(json.dumps(config_data, ensure_ascii=False, indent=4), encoding="utf-8")

    supplier_data = {
        "api": [
            {
                "name": supplier,
                "base_url": "http://127.0.0.1:1/v1/chat/completions",
                "api_key": ["sk-fake"],
                "models": {
                    model: {"visual_sense": False, "audio_sense": False, "video_sense": False}
                },
            }
        ]
    }
    (config_dir / "supplier_config.json").write_text(
        json.dumps(supplier_data, ensure_ascii=False, indent=4), encoding="utf-8"
    )
    (config_dir / "mcp_server.json").write_text(
        json.dumps({"mcpServers": {}}, ensure_ascii=False, indent=4), encoding="utf-8"
    )
    return config_path


async def boot_bot(
    tmp_path: Path,
    *,
    group_white_list: tuple[int, ...] = (1001,),
    private_white_list: tuple[int, ...] = (2001,),
    root_user_id: int = 1,
    supplier: str = "fake-supplier",
    model: str = "fake-model",
    user_global_context: bool = False,
    bot_id: int = FAKE_BOT_ID,
    bot_nickname: str = FAKE_BOT_NICKNAME,
    chat_parameter: dict[str, Any] | None = None,
) -> BotEnv:
    """启动一个完全离线的机器人环境

    Args:
        tmp_path: pytest 的临时目录（配置、人设、表情目录都放这里）
        group_white_list: 群白名单
        private_white_list: 私聊白名单
        root_user_id: root 用户（可绕过白名单）
        supplier: 假供应商名（需与 config.model.connect 一致）
        model: 假模型名
        user_global_context: 群聊是否按用户隔离上下文
        bot_id: 假适配器登录的 QQ 号
        bot_nickname: 假适配器登录的昵称
        chat_parameter: 可选的聊天请求参数覆盖

    Returns:
        BotEnv: 已启动的运行环境，用完必须 ``await env.shutdown()``
    """
    from atribot.bot_framework import BotFramework
    from atribot.core.atri_config import atriConfig
    from atribot.core.cache.management_chat_example import ChatManager
    from atribot.core.command.async_permissions_management import PermissionsManagement
    from atribot.core.command.command_parsing import CommandSystem
    from atribot.core.platform.manager import PlatformManager
    from atribot.core.service_container import container
    from atribot.core.time_trigger import TimeTriggerSupervisor
    from atribot.LLMchat.chat import GroupChat, PrivateChat

    env_backup = {key: os.environ.get(key) for key in (CONFIG_ENV, FILE_LOG_ENV)}
    preexisting_services = set(container._services)

    config_path = _write_config(
        tmp_path,
        group_white_list=group_white_list,
        private_white_list=private_white_list,
        root_user_id=root_user_id,
        supplier=supplier,
        model=model,
        user_global_context=user_global_context,
        chat_parameter=chat_parameter,
    )
    os.environ[CONFIG_ENV] = str(config_path)
    os.environ[FILE_LOG_ENV] = "0"

    # 1) 数据库必须先注册：MessageStore 通过容器类型注入拿到它
    db = FakeDB()
    container.register("database", db)

    # 2) 配置
    config = atriConfig()
    container.register("config", config)

    # 3) 边界假服务（网络 / LLM / 记忆 / 工具 / 技能 / 用户画像）
    supplier_mgr = FakeLLMConnectionManager()
    supplier_mgr.install(supplier=supplier, model=model)
    container.register("LLMSupplier", supplier_mgr)
    container.register("MemorySystem", FakeMemorySystem())
    container.register("MediaProcessor", FakeMediaProcessor())
    container.register("ToolCalls", FakeToolCalls())
    container.register("SkillsManager", FakeSkillsManager())
    container.register("UserSystem", FakeUserSystem())

    # 4) 平台管理器（构造时按 config.platforms 实例化假适配器）
    platform_manager = PlatformManager(config)
    container.register("PlatformManager", platform_manager)
    container._type_map[PlatformManager] = "PlatformManager"

    # 5) 真实服务：调度器 / 上下文管理 / 权限 / 命令 / 聊天
    supervisor = TimeTriggerSupervisor()
    container.register("TimeTriggerSupervisor", supervisor)

    # resolve 会自动调用 ServiceBase.initialize()（注册上下文中间件与监听器）
    chat_manager = await container.resolve(ChatManager)

    permissions = PermissionsManagement()
    container.register("PermissionsManagement", permissions)

    command_system = CommandSystem()
    container.register("CommandSystem", command_system)

    group_chat = await container.resolve(GroupChat)
    private_chat = await container.resolve(PrivateChat)

    # 6) 复用生产的消息存储 / 白名单 / 路由装配
    framework = BotFramework()
    framework._platform_manager = platform_manager
    await framework._register_message_storage()
    framework._register_at_routes()

    # 7) 启动适配器与事件总线主循环
    adapter = platform_manager.get_adapter("fake")
    if not isinstance(adapter, FakeAdapter):
        raise AssertionError(f"假适配器未生效: {adapter!r}")
    adapter.send_client.login = {"user_id": bot_id, "nickname": bot_nickname}
    await platform_manager.start_all()
    config.set_account(bot_id, bot_nickname)

    return BotEnv(
        tmp_path=tmp_path,
        config=config,
        db=db,
        platform_manager=platform_manager,
        supervisor=supervisor,
        chat_manager=chat_manager,
        group_chat=group_chat,
        private_chat=private_chat,
        command_system=command_system,
        adapter=adapter,
        supplier=supplier_mgr,
        framework=framework,
        preexisting_services=preexisting_services,
        env_backup=env_backup,
    )


__all__ = ["BotEnv", "boot_bot", "FAKE_BOT_ID"]
