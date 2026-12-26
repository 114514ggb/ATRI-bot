"""离线集成测试的假实现

设计原则：**只在「网络 / 数据库 / LLM」边界做假**，管道、事件路由、上下文管理、
消息格式化全部使用生产代码。假对象尽量直接继承真实类，这样容器的
``get_by_type`` isinstance 回退可以直接命中，不需要改动生产代码。
"""

from __future__ import annotations

import functools
import inspect
import logging
from typing import Any, Optional

from atribot.core.db.async_postgresql import AsyncPostgreSQL
from atribot.core.platform import register_adapter
from atribot.core.platform.message_queue import MessageQueue
from atribot.core.platform.onebot.adapter import OneBotAdapter
from atribot.core.platform.send_client import SendClientBase
from atribot.core.type.chat_message_types import SendMessage
from atribot.core.type.onebot_event_types import OneBotEvent
from atribot.LLMchat.MCP.tool_calls import ToolCalls
from atribot.LLMchat.MCP.tool_executor import ToolExecutionEngine
from atribot.LLMchat.MCP.tool_model import ToolSet
from atribot.LLMchat.media_processor import MediaProcessor
from atribot.LLMchat.memory.memory_system import MemorySystem
from atribot.LLMchat.memory.user_info_system import UserSystem
from atribot.LLMchat.model_api.ai_connection_manager import (
    LLMConnectionManager,
    ai_api_connection,
)
from atribot.LLMchat.skills.skills_manager import SkillsManager

FAKE_BOT_ID = 10001
"""假适配器登录的 QQ 号（与事件构造器默认 self_id 一致，@ 判定才生效）"""

FAKE_BOT_NICKNAME = "ATRI"

DEFAULT_LLM_REPLY = '{"decision": "speak", "content": ["你好呀，我是ATRI"], "reason": "集成测试默认回复"}'
"""默认的模型回复：符合 GroupChat/PrivateChat 的 action 协议"""


class FakeDB(AsyncPostgreSQL):
    """记录全部 SQL 的假数据库（不连接 Postgres）"""

    def __init__(self) -> None:
        # 刻意不调用 super().__init__()：父类会去容器取 Logger，且会初始化真实连接池
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.scripted: dict[str, Any] = {}
        """SQL 关键字 -> 预设返回值（fetch_type="one"/"all" 时命中即返回）"""

    # ---- 基类抽象方法 ----

    @classmethod
    async def create(cls, **kwargs: Any) -> "FakeDB":
        return cls()

    @classmethod
    async def close_pool(cls) -> None:
        return None

    async def __aenter__(self) -> "FakeDB":
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        return None

    async def _execute_with_pool(
        self, query: str, params: Optional[tuple] = None, fetch_type: str | None = None
    ) -> Any:
        return self._record(query, params, fetch_type)

    async def execute_with_pool(
        self, query: str, params: Optional[tuple] = None, fetch_type: str | None = None
    ) -> Any:
        return self._record(query, params, fetch_type)

    async def executemany_with_pool(self, query: str, args_list: Any) -> None:
        self.calls.append((" ".join(str(query).split()), tuple(args_list)))
        return None

    async def execute_transaction(self, queries: Any) -> bool:
        for query, params in queries:
            self._record(query, params, None)
        return True

    # ---- 便捷写库方法：表名即断言关键字 ----

    async def add_user(self, user_id: int, nickname: str) -> bool:
        self.calls.append(("INSERT INTO users (user_id, nickname)", (user_id, nickname)))
        return True

    async def add_group(self, group_id: int, group_name: str) -> bool:
        self.calls.append(("INSERT INTO user_group (group_id, group_name)", (group_id, group_name)))
        return True

    async def add_message(
        self,
        message_id: int,
        user_id: int,
        group_id: int | None,
        timestamp: int,
        content: str,
    ) -> bool:
        self.calls.append(
            (
                "INSERT INTO message (message_id, user_id, group_id, time, message_content)",
                (message_id, user_id, group_id, timestamp, content),
            )
        )
        return True

    async def get_user(self, user_id: int) -> Any:
        return await self._record("SELECT * FROM users WHERE user_id = $1", (user_id,), "one")

    # ---- 断言辅助 ----

    def _record(self, query: Any, params: Any, fetch_type: str | None) -> Any:
        sql = " ".join(str(query).split())
        self.calls.append((sql, tuple(params or ())))
        for keyword, value in self.scripted.items():
            if keyword in sql:
                return value
        if fetch_type == "all":
            return []
        return None

    def sql_calls(self, keyword: str) -> list[tuple[str, tuple[Any, ...]]]:
        """返回 SQL 中包含 keyword 的调用记录"""
        return [call for call in self.calls if keyword in call[0]]

    def params_of(self, keyword: str) -> list[tuple[Any, ...]]:
        """返回 SQL 中包含 keyword 的调用的参数列表"""
        return [call[1] for call in self.sql_calls(keyword)]

    def clear(self) -> None:
        self.calls.clear()

    def __repr__(self) -> str:
        return f"FakeDB(calls={len(self.calls)})"


class FakeSendClient(SendClientBase):
    """记录所有发送动作的假发送客户端

    只手写 5 个抽象方法与少数需要返回真实结构的查询；其余「默认抛
    NotImplementedError」的平台方法由 ``_install_recorders`` 反射接管，
    后续生产代码新增接口时测试不会因为 NotImplementedError 静默失败。
    """

    _MANUAL: frozenset[str] = frozenset(
        {
            "send",
            "async_send",
            "send_group_msg",
            "send_private_msg",
            "close",
            "get_login_info",
            "get_group_info",
            "get_stranger_info",
        }
    )
    """需要手写实现（而不是记录器）的方法名"""

    def __init__(self, login: dict[str, Any] | None = None) -> None:
        self.login: dict[str, Any] = login or {
            "user_id": FAKE_BOT_ID,
            "nickname": FAKE_BOT_NICKNAME,
        }
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._install_recorders()

    def _install_recorders(self) -> None:
        for name, func in vars(SendClientBase).items():
            if name.startswith("_") or name in self._MANUAL:
                continue
            if not inspect.iscoroutinefunction(func):
                continue
            if getattr(func, "__isabstractmethod__", False):
                continue
            setattr(self, name, functools.partial(self._record, name))

    async def _record(self, name: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        self.calls.append((name, {"args": args, **kwargs}))
        return {}

    # ---- 抽象方法 ----

    async def send(self, message: SendMessage) -> Optional[dict]:
        self.calls.append(("send", {"message": message}))
        return {}

    async def async_send(self, action: str, params: dict) -> Optional[dict]:
        self.calls.append(("async_send", {"action": action, "params": params}))
        return {}

    async def send_group_msg(self, group_id: int, message: str | list) -> Optional[dict]:
        self.calls.append(("send_group_msg", {"group_id": group_id, "message": message}))
        return {}

    async def send_private_msg(self, user_id: int, message: str | list, auto_escape: bool = False) -> Optional[dict]:
        self.calls.append(("send_private_msg", {"user_id": user_id, "message": message}))
        return {}

    async def close(self) -> None:
        return None

    # ---- 查询类 ----

    async def get_login_info(self) -> dict[str, Any]:
        return dict(self.login)

    async def get_group_info(self, group_id: int) -> dict[str, Any]:
        return {"group_id": group_id, "group_name": "测试群"}

    async def get_stranger_info(self, qq_id: int | str) -> dict[str, Any]:
        return {"user_id": int(qq_id), "nickname": "测试用户"}

    # ---- 断言辅助 ----

    def calls_named(self, name: str) -> list[dict[str, Any]]:
        """返回指定方法的调用参数列表"""
        return [payload for called, payload in self.calls if called == name]

    @property
    def sent_texts(self) -> list[str]:
        """收集发送出去的纯文本（含字符串消息与 SendMessage 的 text 段）"""
        texts: list[str] = []
        for _name, payload in self.calls:
            message = payload.get("message")
            if isinstance(message, str):
                texts.append(message)
            elif isinstance(message, SendMessage):
                for segment in message.data:
                    if segment.get("type") == "text":
                        texts.append(str(segment.get("data", {}).get("text", "")))
            elif isinstance(message, list):
                for segment in message:
                    if isinstance(segment, dict) and segment.get("type") == "text":
                        texts.append(str(segment.get("data", {}).get("text", "")))
        return texts

    @property
    def sent_text(self) -> str:
        """所有发送文本拼成一条，便于 ``in`` 断言"""
        return "\n".join(self.sent_texts)


class _FakeConnection:
    """假连接：只提供适配器读取状态所需的属性"""

    is_connected = True
    is_running = True
    retry_count = 0

    def set_event_sink(self, sink: Any) -> None:
        self.sink = sink

    def clear_event_sink(self) -> None:
        self.sink = None

    def pump_stats(self) -> dict[str, Any]:
        return {}


@register_adapter("fake")
class FakeAdapter(OneBotAdapter):
    """假平台适配器：复用 OneBotAdapter 的真实解析与入队逻辑，不建立任何连接"""

    _log_name = "FakeAdapter"

    def __init__(self, config: Any, queue: MessageQueue) -> None:
        super().__init__(config=config, queue=queue)
        self.sent: list[SendMessage] = []

    # ---- 覆写连接构建：不创建 aiohttp 资源 ----

    def _build_connection(self) -> tuple[Any, str]:
        return _FakeConnection(), "http://fake"

    def _build_send_client(self, http_base_url: str) -> FakeSendClient:
        return FakeSendClient()

    # ---- 生命周期 ----

    async def start(self) -> None:
        self._started = True

    async def stop(self) -> None:
        self._started = False

    @property
    def is_connected(self) -> bool:
        return True

    async def get_login_info(self) -> dict[str, Any]:
        return {"user_id": FAKE_BOT_ID, "nickname": FAKE_BOT_NICKNAME}

    async def send(self, message: SendMessage) -> Any:
        self.sent.append(message)
        return await self._send_client.send(message)

    # ---- 测试注入 ----

    @property
    def send_client(self) -> FakeSendClient:
        return self._send_client  # type: ignore[return-value]

    async def inject(self, primeval: dict[str, Any]) -> bool:
        """按生产路径注入一条原始 OneBot 事件，返回是否成功入队"""
        before = self._queue.total_pushed
        await self._on_raw_message(primeval)
        return self._queue.total_pushed > before

    async def build_envelope(self, primeval: dict[str, Any]) -> Any:
        """只构造事件信封（不入队），供直接调用触发器/命令系统的用例使用"""
        data = await self._normalize_event(primeval)
        event = OneBotEvent.from_dict(data)
        return self._message_event_cls(
            event=event,
            source=self._source_name,
            direction="incoming",
            send_client=self._send_client,
        )


class FakeModelApi:
    """假模型 API：只实现 LLMCoordinator 实际会调用的入口"""

    def __init__(self, reply: str | None = None, usage: dict[str, int] | None = None) -> None:
        self.reply = reply or DEFAULT_LLM_REPLY
        self.usage = usage or {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
        self.calls: list[dict[str, Any]] = []
        self.fail_times = 0
        """剩余需要抛异常的调用次数（用于验证备用模型降级）"""
        self.parameters: dict[str, Any] = {}
        """ai_api_connection 初始化时会调用 update_parameters 注入模型参数"""
        self.stream_chunks: list[dict[str, Any]] | None = None
        """脚本化流式 chunk；设置后 ``client_post_stream`` 逐个产出"""
        self.stream_scripts: list[list[dict[str, Any]]] | None = None
        """多轮流式脚本(每次调用消费一个)；元素为 ``{"__error__": "..."}`` 时抛出异常"""
        self.response_scripts: list[dict[str, Any]] | None = None
        """非流式脚本(每次调用消费一个)；元素为 ``{"__error__": "..."}`` 时抛出异常"""

    def update_parameters(self, new_parameters: dict[str, Any] | None) -> None:
        self.parameters = dict(new_parameters or {})

    async def generate_json_ample(
        self,
        model: str,
        remainder: dict[str, Any],
        headers: dict[str, Any] | None = None,
        user_id: str | None = None,
    ) -> dict[str, Any]:
        return await self._respond(
            "generate_json_ample",
            model,
            remainder,
            headers=headers,
            user_id=user_id,
        )

    async def generate_json_ample_stream(
        self,
        model: str,
        remainder: dict[str, Any],
        headers: dict[str, Any] | None = None,
        user_id: str | None = None,
    ) -> dict[str, Any]:
        return await self._respond(
            "generate_json_ample_stream",
            model,
            remainder,
            headers=headers,
            user_id=user_id,
        )

    async def generate_text_tools(
        self,
        model: str,
        messages: Any,
        tools: Any = None,
        user_id: Any = None,
        headers: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return await self._respond(
            "generate_text_tools",
            model,
            {"messages": messages, "tools": tools},
            headers=headers,
            user_id=user_id,
        )

    async def client_post_stream(self, data: dict[str, Any] | None = None, *args: Any, **kwargs: Any):
        """脚本化流式接口：按 ``stream_scripts`` / ``stream_chunks`` 逐个产出 chunk"""
        payload = data or {}
        self.calls.append({
            "entry": "client_post_stream",
            "model": payload.get("model"),
            "payload": payload,
            "headers": kwargs.get("headers"),
            "user_id": kwargs.get("user_id"),
        })

        if self.stream_scripts is not None:
            if not self.stream_scripts:
                raise AssertionError("stream_scripts 已耗尽")
            script = self.stream_scripts.pop(0)
        elif self.stream_chunks is not None:
            script = self.stream_chunks
        else:
            raise AssertionError("集成测试不应走真实网络流式接口")

        for chunk in script:
            if "__error__" in chunk:
                raise RuntimeError(chunk["__error__"])
            yield chunk

    async def _respond(
        self,
        entry: str,
        model: str,
        payload: dict[str, Any],
        headers: dict[str, Any] | None = None,
        user_id: str | None = None,
    ) -> dict[str, Any]:
        self.calls.append({
            "entry": entry,
            "model": model,
            "payload": payload,
            "headers": headers,
            "user_id": user_id,
        })
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("模拟模型请求失败")
        if self.response_scripts is not None:
            if not self.response_scripts:
                raise AssertionError("response_scripts 已耗尽")
            scripted = self.response_scripts.pop(0)
            if "__error__" in scripted:
                raise RuntimeError(scripted["__error__"])
            return scripted
        return {
            "id": "fake-completion",
            "object": "chat.completion",
            "created": 0,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": self.reply},
                }
            ],
            "usage": dict(self.usage),
        }


class FakeLLMConnectionManager(LLMConnectionManager):
    """假供应商管理器：connections 中全是假连接"""

    def __init__(self) -> None:
        # 不调用父类：父类会读取 supplier_config.json 并建立真实 api 对象
        self.connections: dict[str, ai_api_connection] = {}
        self.model_api = FakeModelApi()

    def install(
        self,
        supplier: str = "fake-supplier",
        model: str = "fake-model",
        extra_models: tuple[str, ...] = (),
    ) -> None:
        """注册一个假供应商条目"""
        models: dict[str, dict[str, Any]] = {
            model: {"visual_sense": False, "audio_sense": False, "video_sense": False}
        }
        for name in extra_models:
            models[name] = {"visual_sense": False, "audio_sense": False, "video_sense": False}
        self.connections[supplier] = ai_api_connection(
            name=supplier,
            model_dict=models,
            connection_object=self.model_api,  # type: ignore[arg-type]
        )

    async def close(self) -> None:
        return None


class FakeMemorySystem(MemorySystem):
    """假记忆系统：不触发 embedding / LLM 提取，只记录调用"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def query_user_recently_memory(
        self,
        user_id: int,
        text: str,
        limit: int = 5,
        *,
        headers: Any = None,
    ) -> list[Any]:
        self.calls.append((
            "query_user_recently_memory",
            {"user_id": user_id, "limit": limit, "headers": headers},
        ))
        return []

    async def query_recently_memory(
        self,
        text: str,
        limit: int = 5,
        *,
        headers: Any = None,
    ) -> list[Any]:
        self.calls.append((
            "query_recently_memory",
            {"limit": limit, "headers": headers},
        ))
        return []

    async def summarize_context(
        self,
        context: str,
        *,
        headers: Any = None,
    ) -> str:
        self.calls.append((
            "summarize_context",
            {"length": len(context), "headers": headers},
        ))
        return ""

    async def extract_stored_message(
        self,
        messages: Any,
        user_id: int | str,
        *,
        headers: Any = None,
    ) -> None:
        self.calls.append((
            "extract_stored_message",
            {"user_id": user_id, "headers": headers},
        ))

    async def extract_stored_group_message(
        self,
        messages_str: str,
        bot_id: int | str,
        group_id: int | str,
        *,
        headers: Any = None,
    ) -> None:
        self.calls.append((
            "extract_stored_group_message",
            {"group_id": group_id, "headers": headers},
        ))

    async def extract_stored_group_message_advanced(
        self,
        messages_str: str,
        bot_id: int | str,
        group_id: int | str,
        *,
        headers: Any = None,
    ) -> None:
        self.calls.append((
            "extract_stored_group_message_advanced",
            {"group_id": group_id, "headers": headers},
        ))

    async def query_memories(self, query_text: str = "", **kwargs: Any) -> list[Any]:
        self.calls.append(("query_memories", dict(kwargs)))
        return []

    async def update_memory(
        self,
        memory_id: int,
        *,
        event: str | None = None,
        event_time: int | None = None,
        category: Any = None,
        importance: int | None = None,
        credibility: int | None = None,
        headers: Any = None,
    ) -> bool:
        self.calls.append((
            "update_memory",
            {
                "memory_id": memory_id,
                "event": event,
                "event_time": event_time,
                "category": category,
                "importance": importance,
                "credibility": credibility,
                "headers": headers,
            },
        ))
        return True

    async def delete_memory(self, memory_id: int) -> bool:
        self.calls.append(("delete_memory", {"memory_id": memory_id}))
        return True


class FakeMediaProcessor(MediaProcessor):
    """假多模态处理器：固定返回占位文本"""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def image_to_text(self, image_url: str, file_name: str | None = None) -> str:
        self.calls.append("image_to_text")
        return "（测试图片描述）"

    async def audio_to_text(self, audio_url: str) -> str:
        self.calls.append("audio_to_text")
        return "（测试音频转写）"

    async def video_to_text(self, video_url: str) -> str:
        self.calls.append("video_to_text")
        return "（测试视频描述）"


class FakeToolCalls(ToolCalls):
    """假工具管理：不加载任何本地工具与 MCP"""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self._change_listeners: list[Any] = []
        self._fake_executor = ToolExecutionEngine(
            logging.getLogger("atri-bot.TestToolExec")
        )

    @property
    def executor(self) -> ToolExecutionEngine:
        return self._fake_executor

    def get_func(self, name: str) -> Any:
        return None

    def resolve_toolset(self, preset: str | None = None, chat_type: str | None = None) -> ToolSet:
        self.calls.append(f"resolve_toolset:{preset}")
        return ToolSet()

    def get_openai(self, toolset: Any = None) -> list[dict[str, Any]]:
        return []

    def get_deferred_tools_prompt(self, preset: str | None = None, chat_type: str | None = None) -> str:
        return ""

    def enable_deferred_tools(self, *args: Any, **kwargs: Any) -> int:
        self.calls.append("enable_deferred_tools")
        return 0


class FakeSkillsManager(SkillsManager):
    """假技能管理：不扫描技能目录"""

    def __init__(self) -> None:
        self.prompt = ""
        self.skills_dict: dict[str, Any] = {}

    def get_prompt(self) -> str:
        return ""

    def get_skill_md_prompt(self, skill_name: str) -> str:
        raise ValueError(f"技能不存在: {skill_name}")

    def render_activated_skill(
        self,
        skill_name: str,
        descriptor: Any = None,
        *,
        max_listed_files: int = 50,
    ) -> str:
        raise ValueError(f"技能不存在: {skill_name}")

    def build_skills_tar_bytes(self, *, gzipped: bool = False) -> bytes | None:
        return None


class FakeUserSystem(UserSystem):
    """假用户画像：不读写 user_info 表"""

    def __init__(self) -> None:
        self.updated: list[dict[str, Any]] = []

    async def get_user_info(self, user_id: int) -> str:
        return "（测试用户画像）"

    async def update_user_info(
        self, user_id: int, current_info: dict[str, Any], new_info_json: dict[str, Any]
    ) -> bool:
        self.updated.append(new_info_json)
        return False

    async def save_user_info(self, user_id: int, info: dict[str, Any]) -> None:
        return None


def get_fake_logger(name: str) -> logging.Logger:
    """测试用日志器（不依赖容器）"""
    return logging.getLogger(f"atri-test.{name}")
