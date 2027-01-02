"""缓存优化与上下文生命周期按需持久化专项测试

覆盖以下 4 项机制：
1. ToolCalls.on_tools_changed 回调与 ChatBasics._prepare_round_toolset / tools_offset 缓存及 .copy() 隔离
2. ContextLifecycleManager 统一 time.time() 归档修复与 ChatContext 按需落盘/空上下文跳过
3. UserSystem 进程内 LRU 缓存（MAX_CACHE_SIZE=100、深拷贝隔离、save 同步更新与淘汰）
4. BaseMessage 消息级 Token 估算缓存与修改自动失效
"""
import json
import logging
import time
from typing import Any

import pytest

from atribot.common_utils import message_utils
from atribot.core.cache.context_lifecycle_manager import ContextLifecycleManager
from atribot.core.service_container import container
from atribot.core.type.chat_types import GroupContext, PrivateContext
from atribot.LLMchat.agent import message as agent_message_module
from atribot.LLMchat.agent.context.context import AgentContext, ChatContext
from atribot.LLMchat.agent.message import ToolMessage, UserMessage
from atribot.LLMchat.chat import ChatBasics
from atribot.LLMchat.MCP.tool_calls import (
    ToolCalls,
    ToolPresetManager,
    ToolRegistry,
    ToolSchemaCache,
)
from atribot.LLMchat.MCP.tool_model import LocalTool, MCPTool, ToolSet
from atribot.LLMchat.memory.user_info_system import MAX_CACHE_SIZE, UserSystem


def _ensure_logger() -> logging.Logger:
    logger = logging.getLogger("test.cache_optimizations")
    if not container.exists("log"):
        container.register("log", logger)
    return logger


def _make_stub_tool_calls() -> ToolCalls:
    """不依赖磁盘扫描与 MCP 服务，构造轻量真实 ToolCalls 实例"""
    logger = _ensure_logger()
    tc = ToolCalls.__new__(ToolCalls)
    tc.log = logger
    tc._registry = ToolRegistry(logger)
    tc._preset_manager = ToolPresetManager(logger)
    tc._schema_cache = ToolSchemaCache(logger)
    tc._deferred_prompt_cache = {}
    tc._env_toolset_cache = {}
    tc._change_listeners = []

    async def _noop(**kwargs: Any) -> str:
        return "ok"

    tc._registry.add_func(
        name="web_search",
        func_args={"query": {"type": "string", "description": "关键词"}},
        desc="搜索网页",
        handler=_noop,
        chat_scope="both",
    )
    tc._registry.add_func(
        name="set_group_ban",
        func_args={"user_id": {"type": "integer"}},
        desc="群禁言",
        handler=_noop,
        chat_scope="group",
    )
    tc._registry.add_func(
        name="run_python_code",
        func_args={"code": {"type": "string"}},
        desc="执行 Python",
        handler=_noop,
        chat_scope="both",
    )
    tc._schema_cache.build_tool_description_cache(tc._registry.func_list)
    tc.load_presets_from_config(
        {
            "group_chat": {
                "default": ["web_search", "set_group_ban"],
                "deferred": ["run_python_code"],
            },
            "private_chat": {
                "default": ["web_search", "set_group_ban"],
                "deferred": ["run_python_code"],
            },
        }
    )
    return tc


class _DummyChat(ChatBasics):
    async def step(self) -> None:
        return None

    async def prompt_structure(self) -> Any:
        return None

    def _static_rules(self) -> str:
        return "dummy rules"

    async def send_reply_message_separator(self) -> None:
        return None

    async def trigger_internal_thought(self, custom_prompt: str, event: Any) -> None:
        return None


def _make_dummy_chat(tc: ToolCalls, preset: str = "group_chat", chat_type: str = "group") -> _DummyChat:
    chat = _DummyChat.__new__(_DummyChat)
    chat.tool_calls = tc
    chat._tool_preset_name = preset
    chat._tool_chat_type = chat_type
    chat._cached_toolset_template = None
    chat._cached_tool_names = ()
    chat._cached_tools_offset = 0
    tc.on_tools_changed(chat._invalidate_toolset_cache)
    return chat


# ---------- 1. ToolCalls 回调与 _prepare_round_toolset 缓存 ----------


async def test_round_toolset_cached_and_refreshed_on_callbacks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tc = _make_stub_tool_calls()
    chat = _make_dummy_chat(tc, preset="private_chat", chat_type="private")

    resolve_calls = 0
    orig_resolve = tc.resolve_toolset

    def _counted_resolve(*args: Any, **kwargs: Any) -> ToolSet:
        nonlocal resolve_calls
        resolve_calls += 1
        return orig_resolve(*args, **kwargs)

    monkeypatch.setattr(tc, "resolve_toolset", _counted_resolve)

    estimate_calls = 0
    orig_est = message_utils.estimate_tools_tokens

    def _counted_est(tools: Any) -> int:
        nonlocal estimate_calls
        estimate_calls += 1
        return orig_est(tools)

    monkeypatch.setattr("atribot.LLMchat.chat.estimate_tools_tokens", _counted_est)

    # 首次获取：触发一次 resolve_toolset 与一次 estimate_tools_tokens，且已按 private 过滤掉 group 专属工具
    round1 = chat._prepare_round_toolset()
    assert round1.names() == ["web_search"]
    assert resolve_calls == 1
    assert estimate_calls == 1

    # 模拟本轮内 tool_search 动态向 round1 注入 deferred 工具，不应污染模板缓存
    matched = tc.enable_deferred_tools(
        query="run_python",
        limit=5,
        target_toolset=round1,
        preset_name="private_chat",
        chat_type="private",
    )
    assert [t.name for t in matched] == ["run_python_code"]
    assert round1.names() == ["web_search", "run_python_code"]

    # 下一轮再次获取：直接命中模板缓存并浅拷贝，不重新调用 resolve_toolset，且还原为默认工具列表
    round2 = chat._prepare_round_toolset()
    assert round2.names() == ["web_search"]
    assert round2 is not round1
    assert resolve_calls == 1

    # 未扩容的 round2 估算工具 token 直接命中缓存；扩容过的 round1 则动态重算
    cached_offset = chat._estimate_toolset_tokens(round2)
    assert cached_offset > 0
    assert estimate_calls == 1
    expanded_offset = chat._estimate_toolset_tokens(round1)
    assert expanded_offset > cached_offset
    assert estimate_calls == 2

    # 预设配置热更新：回调自动使缓存失效，下一轮重新构建
    tc.load_presets_from_config({"private_chat": ["web_search", "run_python_code"]})
    assert chat._cached_toolset_template is None
    round3 = chat._prepare_round_toolset()
    assert round3.names() == ["web_search", "run_python_code"]
    assert resolve_calls == 2

    # MCP 工具同步回调同样触发失效与重建
    mcp_dummy = LocalTool(name="mcp_weather", description="天气", handler=lambda **_: None)
    await tc._on_mcp_tools_changed("weather_srv", [mcp_dummy])
    assert chat._cached_toolset_template is None


@pytest.mark.asyncio
async def test_mcp_dict_preset_expands_and_starts_servers(tmp_path) -> None:
    from atribot.LLMchat.MCP.mcp_tool_manager import ToolManager
    from atribot.web_panel.core.config_io import validate_tool_presets_dict as _validate_tool_presets

    tc = _make_stub_tool_calls()
    mcp_cfg_path = tmp_path / "mcp_server.json"
    mcp_cfg_path.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "fetch": {
                        "command": "uvx",
                        "args": ["mcp-server-fetch"],
                        "active": False,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    tm = ToolManager(mcp_cfg_path)
    tc._tool_manager = tm

    presets_cfg = {
        "group_chat": {
            "default": ["web_search", "tool_search", {"mcp": ["fetch"]}],
            "deferred": [{"mcp": ["maps"]}],
        }
    }
    assert _validate_tool_presets({"tool_presets": presets_cfg}) == []
    assert ToolManager.collect_preset_mcp_servers(presets_cfg) == {"fetch", "maps"}

    tc.load_presets_from_config(presets_cfg)
    queued = tm.mcp_service_queue.get_nowait()
    assert queued["type"] == "init" and queued["name"] == "fetch"

    fetch_t1 = MCPTool("fetch_url", "抓取网页", {}, None, None, "fetch")  # type: ignore[arg-type]
    fetch_t2 = MCPTool("fetch_html", "抓取HTML", {}, None, None, "fetch")  # type: ignore[arg-type]
    maps_t1 = MCPTool("maps_geo", "地理编码", {}, None, None, "maps")  # type: ignore[arg-type]

    await tc._on_mcp_tools_changed("fetch", [fetch_t1, fetch_t2])
    await tc._on_mcp_tools_changed("maps", [fetch_t1, fetch_t2, maps_t1])

    assert tc.resolve_toolset(preset="group_chat").names() == [
        "web_search",
        "fetch_url",
        "fetch_html",
    ]
    assert [t.name for t in tc.get_deferred_tools("group_chat")] == ["maps_geo"]


# ---------- 2. ContextLifecycleManager 统一 time.time() 归档与按需存储 ----------


class _FakeLifecycleDB:
    """记录所有上下文读写 SQL 调用的假数据库"""

    def __init__(self) -> None:
        self.saved_users: list[tuple[int, list[dict[str, Any]], int, str | None]] = []
        self.saved_groups: list[tuple[int, list[dict[str, Any]], int, str | None]] = []

    async def __aenter__(self) -> _FakeLifecycleDB:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None

    async def execute_with_pool(
        self, query: str, params: tuple[Any, ...] = (), fetch_type: str | None = None
    ) -> Any:
        if "INSERT INTO chat_context" in query:
            if "VALUES ($1, NULL" in query:
                uid = int(params[0])
                ctx = json.loads(params[1])
                tokens = int(params[2])
                role = params[3] if len(params) > 3 else None
                self.saved_users.append((uid, ctx, tokens, role))
            else:
                gid = int(params[0])
                ctx = json.loads(params[1])
                tokens = int(params[2])
                role = params[3] if len(params) > 3 else None
                self.saved_groups.append((gid, ctx, tokens, role))
        return None

    async def executemany_with_pool(self, query: str, args_list: list[tuple[Any, ...]]) -> None:
        for params in args_list:
            if "VALUES ($1, NULL" in query:
                self.saved_users.append(
                    (int(params[0]), json.loads(params[1]), int(params[2]), params[3])
                )
            else:
                self.saved_groups.append(
                    (int(params[0]), json.loads(params[1]), int(params[2]), params[3])
                )


def _make_lifecycle_manager(
    fake_db: _FakeLifecycleDB,
    archival_after: float = 60.0,
    default_play_role: str = "ATRI",
) -> ContextLifecycleManager:
    logger = _ensure_logger()
    mgr = ContextLifecycleManager.__new__(ContextLifecycleManager)
    mgr.log = logger
    mgr.database = fake_db  # type: ignore[assignment]
    mgr.archival_after = archival_after
    mgr.default_play_role = default_play_role
    return mgr


async def test_lifecycle_manager_skips_clean_and_empty_and_archives_with_wall_clock() -> None:
    fake_db = _FakeLifecycleDB()
    mgr = _make_lifecycle_manager(fake_db, archival_after=60.0, default_play_role="ATRI")

    # 场景 A：群聊仅流过普通消息（ChatContext 从未落库、消息为空、默认人设）
    empty_group_ctx = GroupContext(
        group_id=10001,
        chat_context=ChatContext.from_openai_dicts(
            messages=(), play_role="ATRI", persisted_in_db=False
        ),
        group_max_record=20,
    )
    # 场景 B：从 DB 加载的已有历史群上下文，但加载后未发生任何新 LLM 对话
    loaded_clean_group_ctx = GroupContext(
        group_id=10002,
        chat_context=ChatContext.from_openai_dicts(
            messages=[{"role": "user", "content": "旧消息"}],
            play_role="ATRI",
            persisted_in_db=True,
        ),
        group_max_record=20,
    )
    # 场景 C：产生了新对话的活跃群上下文
    dirty_group_ctx = GroupContext(
        group_id=10003,
        chat_context=ChatContext.from_openai_dicts(
            messages=(), play_role="ATRI", persisted_in_db=False
        ),
        group_max_record=20,
    )
    dirty_group_ctx.chat_context.add_user_message("你好亚托莉")
    dirty_group_ctx.chat_context.add_assistant_message(content="你好呀！")

    groups = {
        10001: empty_group_ctx,
        10002: loaded_clean_group_ctx,
        10003: dirty_group_ctx,
    }

    # 1) 定期备份 backup_data：只应写入 10003，跳过空上下文 10001 与未修改上下文 10002
    results = await mgr.backup_data(groups, is_user_context=False)
    assert results == {10003: True}
    assert [item[0] for item in fake_db.saved_groups] == [10003]

    # 备份完成后 10003 变为干净状态，紧接着再次 backup_data 不应产生任何 DB 写入
    fake_db.saved_groups.clear()
    results_again = await mgr.backup_data(groups, is_user_context=False)
    assert results_again == {}
    assert fake_db.saved_groups == []

    # 2) 验证统一使用 time.time() 的归档：
    assert empty_group_ctx.last_msg_at > 1_000_000_000
    stale_ts = time.time() - 120.0
    empty_group_ctx.last_msg_at = stale_ts
    loaded_clean_group_ctx.last_msg_at = stale_ts

    # 给 10003 再加一条新消息并同样置为超期不活跃
    dirty_group_ctx.chat_context.add_user_message("再聊一句")
    dirty_group_ctx.last_msg_at = stale_ts

    await mgr.conduct_data_persistence(groups, is_user_context=False)

    # 10001 与 10002 无未保存修改，应在不写库的情况下直接从内存字典移除；
    # 10003 有新修改，应写库一次后从内存字典移除
    assert groups == {}
    assert [item[0] for item in fake_db.saved_groups] == [10003]
    assert len(fake_db.saved_groups[0][1]) == 3


async def test_clearing_previously_persisted_context_triggers_db_overwrite() -> None:
    """数据库中已有旧历史记录时，执行 clear() 重置必须被视为脏数据写回空列表"""
    fake_db = _FakeLifecycleDB()
    mgr = _make_lifecycle_manager(fake_db, archival_after=60.0, default_play_role="ATRI")

    priv = PrivateContext(
        user_id=20001,
        chat_context=ChatContext.from_openai_dicts(
            messages=[{"role": "user", "content": "需要被重置的历史"}],
            play_role="ATRI",
            persisted_in_db=True,
        ),
    )
    assert not priv.chat_context.needs_persistence("ATRI")

    # 用户执行 /chat reset -> clear()
    priv.chat_context.clear()
    assert priv.chat_context.needs_persistence("ATRI")

    res = await mgr.backup_data({20001: priv}, is_user_context=True)
    assert res == {20001: True}
    assert fake_db.saved_users == [(20001, [], 0, "ATRI")]
    assert not priv.chat_context.needs_persistence("ATRI")


# ---------- 3. UserSystem LRU 缓存（MAX_CACHE_SIZE = 100） ----------


class _FakeUserDB:
    def __init__(self) -> None:
        self.rows: dict[int, str] = {}
        self.select_calls = 0
        self.upsert_calls = 0
        self.add_user_calls = 0

    async def __aenter__(self) -> _FakeUserDB:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None

    async def add_user(self, user_id: int, nickname: str) -> None:
        self.add_user_calls += 1

    async def execute_with_pool(
        self, query: str, params: tuple[Any, ...] = (), fetch_type: str | None = None
    ) -> Any:
        if "SELECT" in query and "FROM user_info" in query:
            self.select_calls += 1
            uid = int(params[0])
            if uid in self.rows:
                return (self.rows[uid],)
            return None
        if "INSERT INTO user_info" in query:
            self.upsert_calls += 1
            self.rows[int(params[0])] = params[1]
            return None
        return None


async def test_user_system_lru_cache_deepcopy_and_eviction() -> None:
    assert MAX_CACHE_SIZE == 100

    fake_db = _FakeUserDB()
    fake_db.rows[1001] = json.dumps(
        {
            "appellation": ["主人"],
            "relation": "熟人",
            "personality": "随和",
            "recent_topics": "Python",
            "evaluation": "靠谱",
            "prefs": {"style": "简洁", "avoid": "无"},
        },
        ensure_ascii=False,
    )

    us = UserSystem.__new__(UserSystem)
    us.log = _ensure_logger()
    us.database = fake_db  # type: ignore[assignment]
    us.base_json_data = UserSystem.get_base_user_json()
    us._max_cache_size = 3
    from collections import OrderedDict
    us._cache = OrderedDict()

    # 首次读取查库，第二次读取直接命中内存缓存
    info1 = await us.get_user_info(1001)
    assert fake_db.select_calls == 1
    assert info1["relation"] == "熟人"

    # 缓存直接返回引用，不额外深拷贝
    info2 = await us.get_user_info(1001)
    assert fake_db.select_calls == 1
    assert info2 is info1
    assert info2["prefs"]["style"] == "简洁"

    # update_user_info 更新落库后，缓存同步刷新，后续读取无需再查库
    changed = await us.update_user_info(1001, info2, {"relation": "挚友"})
    assert changed is True
    assert fake_db.upsert_calls == 1
    info3 = await us.get_user_info(1001)
    assert fake_db.select_calls == 1
    assert info3["relation"] == "挚友"

    # 容量上限与 LRU 淘汰验证（容量=3：写入 1002, 1003，访问 1001 保活，再写 1004 应淘汰最久未用的 1002）
    await us.get_user_info(1002)  # 新用户占位并入缓存
    await us.get_user_info(1003)
    await us.get_user_info(1001)  # 刷新 1001 为最近使用
    await us.get_user_info(1004)  # 挤出 1002
    assert list(us._cache.keys()) == [1003, 1001, 1004]


# ---------- 4. BaseMessage 消息级 Token 估算缓存 ----------


def test_base_message_token_cache_and_invalidation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0
    orig_fn = agent_message_module.estimate_message_tokens

    def _counted(msg_dict: Any) -> int:
        nonlocal calls
        calls += 1
        return orig_fn(msg_dict)

    monkeypatch.setattr(agent_message_module, "estimate_message_tokens", _counted)

    ctx = AgentContext(play_role="")
    user_msg = UserMessage(content="第一段提问内容")
    tool_msg = ToolMessage(tool_call_id="c1", name="web_search", content="搜索返回的一长串正文")
    ctx.append(user_msg)
    ctx.append(tool_msg)

    first_total = ctx.count_estimate_tokens()
    assert first_total > 0
    assert calls == 2

    # 再次计算上下文总 Token：两条历史消息全部命中缓存，零次重新正则估算
    assert ctx.count_estimate_tokens() == first_total
    assert calls == 2

    # 修改 ToolMessage 内容并 refresh_cache（如工具输出截断策略所做），仅重算被修改的这条消息
    tool_msg.content = "短结果"
    tool_msg.refresh_cache()
    second_total = ctx.count_estimate_tokens()
    assert second_total < first_total
    assert calls == 3
