"""聊天轮次抢占：同上下文新消息接管旧轮次"""

import asyncio

import pytest

from atribot.LLMchat.context_hygiene import (
    merge_boundary_user_turns,
    sanitize_tool_messages,
)
from atribot.LLMchat.turn_manager import (
    ChatTurnManager,
    TurnHandle,
    TurnPhase,
    TurnPreempted,
)


class _Log:
    def getChild(self, _name):
        return self

    def info(self, *args, **kwargs):
        pass

    warning = error = debug = exception = info


def _manager(grace: float = 2.0) -> ChatTurnManager:
    return ChatTurnManager(_Log(), grace_seconds=grace)


@pytest.mark.asyncio
async def test_second_turn_preempts_first_at_round_boundary():
    manager = _manager()
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow(handle: TurnHandle) -> None:
        started.set()
        await release.wait()
        #模拟 LLM 在下一轮边界检查到抢占
        if handle.preempted:
            raise TurnPreempted(None)

    first = await manager.submit("user:1", slow)
    await started.wait()
    assert manager.is_busy("user:1")

    async def quick(handle: TurnHandle) -> None:
        assert len(handle.incremental_messages) == 0

    submit_task = asyncio.create_task(manager.submit("user:1", quick))
    await asyncio.sleep(0)
    #抢占标志已置位，旧轮次才会退出
    assert first.preempted
    release.set()
    second = await submit_task
    await manager.wait_idle(second)

    assert manager.is_busy("user:1") is False
    assert manager.is_current(first) is False
    assert manager.is_current(second) is True


@pytest.mark.asyncio
async def test_incremental_messages_are_handed_to_next_turn():
    manager = _manager()
    started = asyncio.Event()
    release = asyncio.Event()

    rich_prompt = [
        {"type": "text", "text": "看看这张图"},
        {"type": "image_url", "image_url": {"url": "base64://abc", "detail": "auto"}},
    ]

    async def with_tools(handle: TurnHandle) -> None:
        handle.add_user_message("<context><prompt>旧问题</prompt></context>")
        handle.phase = TurnPhase.REQUESTING
        started.set()
        await release.wait()
        if handle.preempted:
            raise TurnPreempted(type("R", (), {
                "messages": [
                    {"role": "user", "content": rich_prompt},
                    {"role": "assistant", "content": "", "tool_calls": [{"id": "a", "type": "function"}]},
                    {"role": "tool", "tool_call_id": "a", "name": "web_search", "content": "结果A"},
                ]
            })())

    await manager.submit("user:2", with_tools)
    await started.wait()

    captured: dict[str, object] = {}

    async def next_turn(handle: TurnHandle) -> None:
        captured["messages"] = handle.incremental_messages
        captured["user_message"] = handle.user_message

    submit_task = asyncio.create_task(manager.submit("user:2", next_turn))
    await asyncio.sleep(0)
    release.set()
    second = await submit_task
    await manager.wait_idle(second)

    # 增量上下文为 ChatContext，保留原始多模态，不做文本化替换（role="tool" 序列化时剥离 name）
    assert captured["messages"].to_history_dicts() == [
        {"role": "user", "content": rich_prompt},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "a", "type": "function"}]},
        {"role": "tool", "tool_call_id": "a", "content": "结果A"},
    ]
    assert captured["messages"][2].name == "web_search"
    # 写回文本按轮次累积
    assert captured["user_message"] == "<context><prompt>旧问题</prompt></context>"


@pytest.mark.asyncio
async def test_other_keys_are_independent():
    manager = _manager()
    release_a = asyncio.Event()

    async def blocking(handle: TurnHandle) -> None:
        await release_a.wait()

    await manager.submit("user:1", blocking)

    done = asyncio.Event()

    async def other(handle: TurnHandle) -> None:
        done.set()

    handle = await manager.submit("user:2", other)
    await asyncio.wait_for(done.wait(), timeout=1)

    assert manager.is_busy("user:1")
    assert manager.is_current(handle)
    release_a.set()
    await manager.wait_idle(handle)


@pytest.mark.asyncio
async def test_forced_cancel_after_grace():
    """软抢占不退出时，超过 grace 强制取消并把轮次释放掉"""
    manager = _manager(grace=0.05)
    started = asyncio.Event()

    async def stubborn(handle: TurnHandle) -> None:
        started.set()
        await asyncio.sleep(10)

    await manager.submit("user:3", stubborn)
    await started.wait()

    async def quick(handle: TurnHandle) -> None:
        pass

    handle = await manager.submit("user:3", quick)
    await manager.wait_idle(handle)
    assert manager.is_busy("user:3") is False


def test_sanitize_inherited_messages_keeps_full_steps():
    messages = sanitize_tool_messages(
        [
            {"role": "user", "content": "旧问题"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": "t1", "function": {"name": "web_search"}}],
            },
            {"role": "tool", "tool_call_id": "t1", "name": "web_search", "content": "x" * 5000},
        ],
        drop_partial_tail=True,
    )

    dicts = messages.to_history_dicts()
    assert [msg["role"] for msg in dicts] == ["user", "assistant", "tool"]
    assert dicts[0]["content"] == "旧问题"
    assert dicts[2]["content"] == "x" * 5000


def test_sanitize_inherited_messages_keeps_multimodal_content():
    """多模态内容原样保留，不做任何文本化替换"""
    rich = [
        {"type": "text", "text": "看看这张图"},
        {"type": "image_url", "image_url": {"url": "base64://abc", "detail": "auto"}},
    ]
    messages = sanitize_tool_messages(
        [
            {"role": "user", "content": rich},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "t1"}]},
            {"role": "tool", "tool_call_id": "t1", "content": "结果"},
        ],
        drop_partial_tail=True,
    )

    assert messages.to_history_dicts()[0]["content"] == rich


def test_increment_messages_accumulate_across_rounds():
    """多轮抢占靠 ``increment_messages`` 累积：更早的步骤不会丢"""
    a_increment = merge_boundary_user_turns(
        [], [{"role": "user", "content": "问题1"}]
    )
    a_increment.extend_openai_dicts([
        {"role": "assistant", "content": "", "tool_calls": [{"id": "t1"}]},
        {"role": "tool", "tool_call_id": "t1", "content": "结果1"},
    ])
    b_inherited = sanitize_tool_messages(a_increment, drop_partial_tail=True)

    b_increment = merge_boundary_user_turns(b_inherited, [{"role": "user", "content": "问题2"}])
    b_increment.extend_openai_dicts([
        {"role": "assistant", "content": "", "tool_calls": [{"id": "t2"}]},
        {"role": "tool", "tool_call_id": "t2", "content": "结果2"},
    ])
    c_inherited = sanitize_tool_messages(b_increment, drop_partial_tail=True)

    dicts = c_inherited.to_history_dicts()
    assert [msg["role"] for msg in dicts] == [
        "user", "assistant", "tool", "user", "assistant", "tool",
    ]
    assert dicts[0]["content"] == "问题1"
    assert dicts[3]["content"] == "问题2"
    assert dicts[2]["content"] == "结果1"
    assert dicts[5]["content"] == "结果2"


def test_inherited_user_merges_with_next_prompt_when_no_llm_messages():
    """本轮没有任何 LLM 消息就被抢占时，新 user 内容接到原 user 内容后面"""
    inherited = sanitize_tool_messages(
        [{"role": "user", "content": [{"type": "text", "text": "旧图"}]}],
        drop_partial_tail=True,
    )
    increment = merge_boundary_user_turns(
        inherited,
        [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "base64://new", "detail": "auto"}}]}],
    )

    dicts = increment.to_history_dicts()
    assert len(dicts) == 1
    assert dicts[0]["content"] == [
        {"type": "text", "text": "旧图"},
        {"type": "image_url", "image_url": {"url": "base64://new", "detail": "auto"}},
    ]


def test_inherited_plain_user_merges_with_blank_line():
    """纯文本 user 拼接时用空行连接"""
    inherited = sanitize_tool_messages(
        [{"role": "user", "content": "旧问题"}],
        drop_partial_tail=True,
    )
    increment = merge_boundary_user_turns(
        inherited, [{"role": "user", "content": "新问题"}]
    )

    assert increment.to_history_dicts() == [{"role": "user", "content": "旧问题\n\n新问题"}]


def test_sanitize_inherited_messages_drops_truncated_text():
    """中断点留下的半截纯文本 assistant 整条丢弃"""
    messages = sanitize_tool_messages(
        [
            {"role": "user", "content": "旧问题"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "t1"}]},
            {"role": "tool", "tool_call_id": "t1", "content": "结果"},
            {"role": "assistant", "content": "半截"},
        ],
        drop_partial_tail=True,
    )

    dicts = messages.to_history_dicts()
    assert [msg["role"] for msg in dicts] == ["user", "assistant", "tool"]
    assert "半截" not in str(dicts)


def test_sanitize_inherited_messages_empty_when_no_steps():
    assert len(sanitize_tool_messages([], drop_partial_tail=True)) == 0
    assert len(sanitize_tool_messages([{"role": "assistant", "content": "半截"}], drop_partial_tail=True)) == 0


def test_group_stored_messages_with_same_prompt_are_aggregated():
    """同一 prompt 的连续群消息合并到单个 MESSAGE 批次，只保留一份 context"""
    from atribot.LLMchat.chat import GroupChat

    rendered = GroupChat._format_group_stored_items([
        {
            "type": "group_message",
            "group_id": 1001,
            "prompt": "被@",
            "time": "2026-12-16 04:07:10",
            "message_id": 1,
            "user_id": 5001,
            "nickname": "群主",
            "sender_card": "",
            "sender_role": "owner",
            "content": "第一条",
            "receive_time": 10.0,
        },
        {
            "type": "group_message",
            "group_id": 1001,
            "prompt": "被@",
            "time": "2026-12-16 04:07:15",
            "message_id": 2,
            "user_id": 5001,
            "nickname": "群主",
            "sender_card": "",
            "sender_role": "owner",
            "content": "第二条",
            "receive_time": 15.0,
        },
    ])

    assert rendered.count("<context") == 1
    assert rendered.count("<MESSAGE") == 1
    assert 'count="2"' in rendered
    assert 'order="1"' in rendered and 'order="2"' in rendered
    assert "第一条" in rendered and "第二条" in rendered
    assert 'interval="5.0秒"' in rendered


def test_group_stored_messages_split_on_prompt_change():
    """prompt 不同的消息不合并，分别保留各自上下文"""
    from atribot.LLMchat.chat import GroupChat

    base = {
        "type": "group_message",
        "group_id": 1001,
        "time": "2026-12-16 04:07:10",
        "user_id": 5001,
        "nickname": "群主",
        "sender_card": "",
        "sender_role": "owner",
        "receive_time": 10.0,
    }
    rendered = GroupChat._format_group_stored_items([
        {**base, "prompt": "被@", "message_id": 1, "content": "第一条"},
        {**base, "prompt": "关键词", "message_id": 2, "content": "第二条"},
    ])

    assert rendered.count("<context") == 2
    assert rendered.count("<MESSAGE") == 2
    assert "<prompt>被@</prompt>" in rendered
    assert "<prompt>关键词</prompt>" in rendered


@pytest.mark.asyncio
async def test_finishing_turn_waits_to_complete_without_inheriting():
    """收尾存储阶段被抢占：旧轮次正常写完，下一轮不继承临时上下文"""
    manager = _manager()
    started = asyncio.Event()
    release = asyncio.Event()
    completed = asyncio.Event()

    async def finishing_turn(handle: TurnHandle) -> None:
        handle.add_user_message("用户消息A")
        handle.incremental_messages.add_user_message("用户消息A")
        handle.phase = TurnPhase.FINISHING
        started.set()
        await release.wait()
        completed.set()

    first = await manager.submit("user:4", finishing_turn)
    await started.wait()

    captured: dict[str, object] = {}

    async def next_turn(handle: TurnHandle) -> None:
        captured["messages"] = handle.incremental_messages
        captured["user_message"] = handle.user_message

    submit_task = asyncio.create_task(manager.submit("user:4", next_turn))
    await asyncio.sleep(0.05)
    #收尾阶段不打断旧轮次
    assert not first.preempted
    assert not submit_task.done()
    release.set()
    second = await submit_task
    await manager.wait_idle(second)

    assert completed.is_set()
    assert len(captured["messages"]) == 0
    assert captured["user_message"] == ""


@pytest.mark.asyncio
async def test_building_turn_preemption_does_not_inherit():
    """构建请求前被抢占：不继承未使用的临时上下文"""
    manager = _manager()
    started = asyncio.Event()
    release = asyncio.Event()

    async def building_turn(handle: TurnHandle) -> None:
        handle.add_user_message("用户消息A")
        handle.incremental_messages.add_user_message("用户消息A")
        started.set()
        await release.wait()

    first = await manager.submit("user:5", building_turn)
    await started.wait()

    captured: dict[str, object] = {}

    async def next_turn(handle: TurnHandle) -> None:
        captured["messages"] = handle.incremental_messages
        captured["user_message"] = handle.user_message

    submit_task = asyncio.create_task(manager.submit("user:5", next_turn))
    await asyncio.sleep(0)
    assert first.preempted
    release.set()
    second = await submit_task
    await manager.wait_idle(second)

    assert len(captured["messages"]) == 0
    assert captured["user_message"] == ""


@pytest.mark.asyncio
async def test_requesting_turn_preemption_keeps_full_incremental_messages_as_is():
    """请求迭代阶段被抢占：增量消息（含 user 与工具步骤）原样交给下一轮"""
    manager = _manager()
    started = asyncio.Event()
    release = asyncio.Event()
    inherited_payload = [
        {"role": "user", "content": "用户消息A"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "t1", "type": "function", "function": {"name": "run_python_code"}}],
        },
        {"role": "tool", "tool_call_id": "t1", "name": "run_python_code", "content": "42"},
    ]

    async def requesting_turn(handle: TurnHandle) -> None:
        handle.add_user_message("用户消息A")
        handle.phase = TurnPhase.REQUESTING
        started.set()
        await release.wait()
        if handle.preempted:
            raise TurnPreempted(type("R", (), {"messages": inherited_payload})())

    await manager.submit("user:6", requesting_turn)
    await started.wait()

    captured: dict[str, object] = {}

    async def next_turn(handle: TurnHandle) -> None:
        captured["messages"] = handle.incremental_messages
        captured["user_message"] = handle.user_message

    submit_task = asyncio.create_task(manager.submit("user:6", next_turn))
    await asyncio.sleep(0)
    release.set()
    second = await submit_task
    await manager.wait_idle(second)

    assert captured["messages"].to_history_dicts() == [
        {"role": "user", "content": "用户消息A"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "t1", "type": "function", "function": {"name": "run_python_code"}}],
        },
        {"role": "tool", "tool_call_id": "t1", "content": "42"},
    ]
    assert captured["messages"][2].name == "run_python_code"
    assert captured["user_message"] == "用户消息A"


@pytest.mark.asyncio
async def test_max_preempt_count_drops_only_enforced_group_triggers_and_allows_unrestricted():
    """连续抢占达到 MAX_PREEMPT_COUNT 后：
    1. 仅拦截 enforce_preempt_limit=True 的群聊用户消息触发，跑完或进入 FINISHING 后自动放行；
    2. 不开启 enforce_preempt_limit（私聊、后台任务完成通知、定时自触发）不受上限限制。
    """
    manager = ChatTurnManager(_Log(), grace_seconds=2.0, max_preempt_count=2)
    events: dict[int, tuple[asyncio.Event, asyncio.Event]] = {}
    executed_epochs: list[int] = []

    def make_runner(idx: int):
        started = asyncio.Event()
        release = asyncio.Event()
        events[idx] = (started, release)

        async def _runner(handle: TurnHandle) -> None:
            executed_epochs.append(handle.epoch)
            handle.phase = TurnPhase.REQUESTING
            started.set()
            await release.wait()
            if handle.preempted:
                raise TurnPreempted(None)

        return _runner

    # 初始群聊轮次 (preempt_count = 0)
    h0 = await manager.submit("group:1000", make_runner(0), enforce_preempt_limit=True)
    assert h0 is not None and h0.preempt_count == 0
    await events[0][0].wait()
    assert manager.can_preempt("group:1000") is True

    # 第 1 次群聊用户抢占 (preempt_count = 1)
    t1 = asyncio.create_task(manager.submit("group:1000", make_runner(1), enforce_preempt_limit=True))
    await asyncio.sleep(0)
    events[0][1].set()
    h1 = await t1
    assert h1 is not None and h1.preempt_count == 1
    await events[1][0].wait()
    assert manager.can_preempt("group:1000") is True

    # 第 2 次群聊用户抢占 (preempt_count = 2 == max_preempt_count)
    t2 = asyncio.create_task(manager.submit("group:1000", make_runner(2), enforce_preempt_limit=True))
    await asyncio.sleep(0)
    events[1][1].set()
    h2 = await t2
    assert h2 is not None and h2.preempt_count == 2
    await events[2][0].wait()
    assert manager.can_preempt("group:1000") is False

    # 第 3 次群聊用户新消息 (enforce_preempt_limit=True)：已达上限 2，直接返回 None，且不置位 h2.preempt
    dropped_called = False

    async def dropped_runner(_handle: TurnHandle) -> None:
        nonlocal dropped_called
        dropped_called = True

    h_dropped = await manager.submit("group:1000", dropped_runner, enforce_preempt_limit=True)
    assert h_dropped is None
    assert dropped_called is False
    assert h2.preempted is False
    assert manager.is_current(h2) is True

    # 此时后台任务完成通知 / 定时自触发 / 私聊（enforce_preempt_limit=False）到来：不受限制正常接管
    t_notify = asyncio.create_task(manager.submit("group:1000", make_runner(3)))
    await asyncio.sleep(0)
    events[2][1].set()
    h_notify = await t_notify
    assert h_notify is not None
    assert h_notify.preempt_count == 2  # 保留计数，直到整轮完成才重置
    await events[3][0].wait()

    # 进入 FINISHING 阶段后，can_preempt 恢复为 True，群聊新消息可正常排队等待收尾完成并重置计数
    h_notify.phase = TurnPhase.FINISHING
    assert manager.can_preempt("group:1000") is True

    done_fresh = asyncio.Event()

    async def fresh_runner(handle: TurnHandle) -> None:
        assert handle.preempt_count == 0
        done_fresh.set()

    t_fresh = asyncio.create_task(
        manager.submit("group:1000", fresh_runner, enforce_preempt_limit=True)
    )
    await asyncio.sleep(0)
    events[3][1].set()
    h_fresh = await t_fresh
    assert h_fresh is not None and h_fresh.preempt_count == 0
    await manager.wait_idle(h_fresh)
    assert done_fresh.is_set()
    assert manager.is_busy("group:1000") is False
    assert manager.can_preempt("group:1000") is True


def test_sanitize_tool_messages_strips_residual_final_round_hint():
    """抢占继承清洗时自动剥离旧轮次工具输出末尾的 <max_tool_rounds_hint>"""
    from atribot.LLMchat.MCP.tool_repeat_guard import build_final_round_hint

    hint = build_final_round_hint(20)
    messages = sanitize_tool_messages(
        [
            {"role": "user", "content": "旧问题"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": "t1", "function": {"name": "web_search"}}],
            },
            {
                "role": "tool",
                "tool_call_id": "t1",
                "name": "web_search",
                "content": f"搜索结果\n\n{hint}",
            },
        ],
        drop_partial_tail=True,
    )
    dicts = messages.to_history_dicts()
    assert dicts[2]["content"] == "搜索结果"
    assert "<max_tool_rounds_hint>" not in dicts[2]["content"]
