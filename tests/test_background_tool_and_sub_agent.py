"""通用后台工具标准体系（BackgroundTool / BackgroundTaskCoordinator）与并行 sub_agent 单元测试。

覆盖验证：
1. BackgroundTool 继承标准：默认后台立即返回回执（不阻塞）、完成后触发回流通知，以及 background=False 前台同步等待
2. 统一通知屏障 & 动态追加合并：当任务 A 正在运行时又新建任务 B（均默认统一通知），A 先完成时不提前打断会话，等 A、B 都完成后一次性合并通知
3. 单个选择立即通知（immediate_notify=True）：完成即刻单独通知，不等待其他慢任务，也不阻塞其他任务的统一通知组
4. 并发数量限制：单会话与全局并发上限原子校验，超出时立即拒绝并返回剩余槽位提示
5. SubAgentTool 并行批量 tasks / 单任务 / 超时保护 / deliver_merge_text 正确 await / ToolRegistry 注册与 Schema 导出
6. ShellJobManager 后台命令与 SubAgentTool 同会话跨工具协同统一通知
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from atribot.core.config_schema import SubAgentRuntimeConfig
from atribot.core.type.context_types import RunFinishReason, TaskExecutionStatus
from atribot.LLMchat.agent.runners.response import run_summary
from atribot.LLMchat.MCP.background_tool import (
    BackgroundJob,
    BackgroundJobSpec,
    BackgroundOrigin,
    BackgroundTaskCoordinator,
    BackgroundTool,
    ConcurrencyQuota,
)
from atribot.LLMchat.MCP.tool_calls import ToolRegistry
from atribot.LLMchat.MCP.tool_model import ToolSet
from atribot.LLMchat.sandbox.no_sandbox import NoSandbox
from atribot.LLMchat.tools.sandbox_tools.shell_jobs import ShellJobManager, ShellOrigin
from atribot.LLMchat.tools.sub_agent import SubAgentTool


class _DummyMessageEvent:
    def __init__(
        self,
        group_id: int | None = 10001,
        user_id: int = 20002,
        chat_scope: str = "group",
        source: str = "napcat",
    ) -> None:
        self.group_id = group_id
        self.user_id = user_id
        self.chat_scope = chat_scope
        self.source = source
        self.delivered_cards: list[tuple[str, str]] = []

    async def deliver_merge_text(self, message: str, source: str = "ATRI") -> None:
        self.delivered_cards.append((source, message))


class _DemoBackgroundTool(BackgroundTool):
    """用于测试通用后台工具继承契约的示例子类。"""

    def __init__(
        self,
        coordinator: BackgroundTaskCoordinator,
        quota: ConcurrencyQuota = ConcurrencyQuota(max_global=4, max_per_session=2),
        debounce_seconds: float = 0.05,
    ) -> None:
        self._quota = quota
        self._debounce = debounce_seconds
        super().__init__(
            name="demo_bg_tool",
            tool_display_name="示例后台工具",
            id_prefix="demo",
            description="测试后台工具标准",
            properties={
                "name": {"type": "string", "description": "任务名"},
                "delay": {"type": "number", "description": "模拟耗时秒数"},
            },
            required=["name"],
            coordinator=coordinator,
        )

    def get_concurrency_quota(self) -> ConcurrencyQuota:
        return self._quota

    def get_notify_debounce_seconds(self) -> float:
        return self._debounce

    async def prepare_jobs(
        self,
        *,
        message_data: Any,
        name: str,
        delay: float = 0.1,
    ) -> list[BackgroundJobSpec] | str:
        if not name.strip():
            return "name 不能为空"

        async def _work(job: BackgroundJob) -> str:
            await asyncio.sleep(delay)
            return f"结果:{name}"

        return [BackgroundJobSpec(coro_factory=_work, label=name, summary=f"执行 {name}")]


@pytest.mark.asyncio
async def test_background_tool_immediate_return_and_dynamic_join_unified_notify() -> None:
    """核心场景：子代理 A 运行期间新建子代理 B（未设立即通知），必须立刻返回提示，且等 A、B 都完成后统一通知一次。"""
    notified: list[tuple[str, Any]] = []

    class _FakeChat:
        async def trigger_internal_thought(self, prompt: str, event: Any) -> None:
            notified.append((prompt, event))

    coord = BackgroundTaskCoordinator(
        default_debounce_seconds=0.05,
        chat_resolver=lambda _scope: _FakeChat(),
    )
    tool = _DemoBackgroundTool(
        coord,
        quota=ConcurrencyQuota(max_global=6, max_per_session=4),
        debounce_seconds=0.05,
    )
    event = _DummyMessageEvent()

    try:
        # 1. 启动任务 A（耗时 0.15s）-> 应立刻返回已启动回执（耗时远小于 0.15s）
        t0 = asyncio.get_running_loop().time()
        receipt_a = await tool.execute(message_data=event, name="任务A", delay=0.15)
        elapsed_a = asyncio.get_running_loop().time() - t0
        assert elapsed_a < 0.08
        assert "[后台任务已启动]" in receipt_a
        assert "统一汇总通知" in receipt_a

        # 2. 在 A 仍在运行时（0.05s 后），又创建任务 B（耗时 0.30s）
        await asyncio.sleep(0.05)
        assert coord.running_count("demo_bg_tool") == 1
        receipt_b = await tool.execute(message_data=event, name="任务B", delay=0.30)
        assert "[后台任务已启动]" in receipt_b
        assert "共有 2 个待汇总后台任务在运行" in receipt_b

        # 3. 等到 0.18s 时：A 已经跑完，但 B 仍在运行 -> 此时绝不能提前通知！
        await asyncio.sleep(0.18)
        assert coord.running_count("demo_bg_tool") == 1
        assert len(notified) == 0

        # 4. 等 B 也完成并度过 50ms 防抖窗口 -> 应当合并为 1 条汇总通知，同时包含 A 与 B 的结果
        await asyncio.sleep(0.25)
        assert coord.running_count("demo_bg_tool") == 0
        assert len(notified) == 1
        merged_prompt, target_event = notified[0]
        assert target_event is event
        assert "共 2 项" in merged_prompt
        assert "结果:任务A" in merged_prompt
        assert "结果:任务B" in merged_prompt
    finally:
        await coord.cleanup()


@pytest.mark.asyncio
async def test_immediate_notify_fires_alone_without_blocking_unified_group() -> None:
    """混合场景：A、B 为默认统一通知，C 显式设 immediate_notify=True -> C 完即单独通知，A、B 彼此等齐后合并通知。"""
    notified: list[str] = []

    class _FakeChat:
        async def trigger_internal_thought(self, prompt: str, event: Any) -> None:
            notified.append(prompt)

    coord = BackgroundTaskCoordinator(
        default_debounce_seconds=0.04,
        chat_resolver=lambda _scope: _FakeChat(),
    )
    tool = _DemoBackgroundTool(
        coord,
        quota=ConcurrencyQuota(max_global=6, max_per_session=6),
        debounce_seconds=0.04,
    )
    event = _DummyMessageEvent()

    try:
        await tool.execute(message_data=event, name="统一1", delay=0.18)
        await tool.execute(message_data=event, name="统一2", delay=0.26)
        receipt_fast = await tool.execute(
            message_data=event,
            name="快任务立即报",
            delay=0.05,
            immediate_notify=True,
        )
        assert "immediate_notify=true" in receipt_fast

        # 0.10s 时：快任务已完成并立即单独通知，而统一1/统一2 仍在运行
        await asyncio.sleep(0.10)
        assert len(notified) == 1
        assert "单条立即完成通知" in notified[0]
        assert "结果:快任务立即报" in notified[0]
        assert "结果:统一1" not in notified[0]

        # 等统一1 和 统一2 都完成 -> 收到第 2 条合并汇总通知
        await asyncio.sleep(0.28)
        assert len(notified) == 2
        assert "共 2 项" in notified[1]
        assert "结果:统一1" in notified[1]
        assert "结果:统一2" in notified[1]
    finally:
        await coord.cleanup()


@pytest.mark.asyncio
async def test_concurrency_limit_session_and_global_rejection() -> None:
    """并发限制：单会话上限 2、全局上限 3 时，超额请求立即拒绝且不影响在途任务。"""
    coord = BackgroundTaskCoordinator(
        default_debounce_seconds=0.04,
        chat_resolver=lambda _scope: None,
    )
    tool = _DemoBackgroundTool(
        coord,
        quota=ConcurrencyQuota(max_global=3, max_per_session=2),
    )
    ev_s1 = _DummyMessageEvent(group_id=1001, user_id=1)
    ev_s2 = _DummyMessageEvent(group_id=1002, user_id=2)

    try:
        r1 = await tool.execute(message_data=ev_s1, name="s1_1", delay=0.25)
        r2 = await tool.execute(message_data=ev_s1, name="s1_2", delay=0.25)
        assert "[后台任务已启动]" in r1 and "[后台任务已启动]" in r2

        # 会话 1 第 3 个 -> 触发单会话上限(2)拒绝
        r_sess_reject = await tool.execute(message_data=ev_s1, name="s1_3", delay=0.25)
        assert "[demo_bg_tool 并行受限]" in r_sess_reject
        assert "当前会话" in r_sess_reject
        assert "2/2" in r_sess_reject

        # 会话 2 第 1 个 -> 成功（全局达到 3/3）
        r3 = await tool.execute(message_data=ev_s2, name="s2_1", delay=0.25)
        assert "[后台任务已启动]" in r3

        # 会话 2 第 2 个 -> 触发全局上限(3)拒绝
        r_glob_reject = await tool.execute(message_data=ev_s2, name="s2_2", delay=0.25)
        assert "[demo_bg_tool 并行受限]" in r_glob_reject
        assert "全局" in r_glob_reject
        assert "3/3" in r_glob_reject

        # 前台模式 background=False 在槽位释放后正常同步返回结果
        await asyncio.sleep(0.32)
        fg_res = await tool.execute(message_data=ev_s1, name="同步任务", delay=0.02, background=False)
        assert fg_res == "结果:同步任务"
    finally:
        await coord.cleanup()


@pytest.mark.asyncio
async def test_sub_agent_tool_parallel_batch_timeout_and_schema(monkeypatch: pytest.MonkeyPatch) -> None:
    """SubAgentTool：支持 tasks 批量并行、超时终止、deliver_merge_text await 投递及三协议 Schema 生成。"""
    notified: list[str] = []

    class _FakeChat:
        async def trigger_internal_thought(self, prompt: str, event: Any) -> None:
            notified.append(prompt)

    coord = BackgroundTaskCoordinator(
        default_debounce_seconds=0.04,
        chat_resolver=lambda _scope: _FakeChat(),
    )
    sa_tool = SubAgentTool(coordinator=coord)

    # 校验注册表与三协议 Schema 兼容性（仅保留 tasks + background / immediate_notify）
    reg = ToolRegistry(logger=SimpleNamespace(info=lambda *_: None, warning=lambda *_: None, error=lambda *_: None))
    reg.add_tool_instance(sa_tool)
    ts = ToolSet(tools=list(reg.func_list))
    openai_defs = ts.openai_schema()
    google_defs = ts.google_schema()
    assert openai_defs[0]["function"]["name"] == "sub_agent"
    params_schema = openai_defs[0]["function"]["parameters"]
    props = params_schema["properties"]
    assert set(props.keys()) == {"tasks", "background", "immediate_notify"}
    assert params_schema["required"] == ["tasks"]
    assert props["tasks"]["items"] == {"type": "string"}
    assert google_defs["function_declarations"][0]["name"] == "sub_agent"

    # Mock 模型解析与运行时配置
    monkeypatch.setattr(
        SubAgentTool,
        "_resolve_model_and_preset",
        staticmethod(lambda _log: ("mock-model", "mock-supplier", None, True)),
    )
    monkeypatch.setattr(
        "atribot.LLMchat.tools.sub_agent._get_runtime_cfg",
        lambda: SubAgentRuntimeConfig(
            max_concurrent_global=5,
            max_concurrent_per_session=3,
            default_max_turns=10,
            task_timeout_seconds=60,
            notify_debounce_ms=40,
        ),
    )

    async def _fake_exec_single(self, *, job: BackgroundJob, task_text: str, **_: Any) -> str:
        if "慢超时" in task_text:
            await asyncio.sleep(5.0)
        await asyncio.sleep(0.06)
        job.metadata["steps_used"] = 2
        return f"子代理完成({task_text})"

    monkeypatch.setattr(SubAgentTool, "_execute_single_sub_agent", _fake_exec_single)

    event = _DummyMessageEvent()
    try:
        # 1. 一次调用批量提交 4 个任务 -> 超出单会话上限 3，整批原子拒绝且不占用任何槽位
        over_res = await sa_tool.execute(
            message_data=event,
            tasks=["t1", "t2", "t3", "t4"],
        )
        assert "[sub_agent 并行受限]" in over_res
        assert coord.running_count("sub_agent") == 0

        # 2. 批量提交 2 个并行子任务 -> 立即返回 2 个 job_id，且合并转发启动卡片已 await 送达
        batch_receipt = await sa_tool.execute(
            message_data=event,
            tasks=["查文档A", "查记忆B"],
        )
        assert "[后台并行任务已批量启动]" in batch_receipt
        assert "本次启动 2 个任务" in batch_receipt
        await asyncio.sleep(0)
        assert len(event.delivered_cards) == 1
        assert "并行启动 2 个子代理任务" in event.delivered_cards[0][0]

        await asyncio.sleep(0.18)
        assert len(notified) == 1
        assert "子任务#1" in notified[0] and "子代理完成(查文档A)" in notified[0]
        assert "子任务#2" in notified[0] and "子代理完成(查记忆B)" in notified[0]

        # 3. 测试超时自动终止并通知（由配置 task_timeout_seconds 控制）
        monkeypatch.setattr(
            "atribot.LLMchat.tools.sub_agent._get_runtime_cfg",
            lambda: SubAgentRuntimeConfig(
                max_concurrent_global=5,
                max_concurrent_per_session=3,
                default_max_turns=10,
                task_timeout_seconds=1,
                notify_debounce_ms=40,
            ),
        )
        timeout_receipt = await sa_tool.execute(
            message_data=event,
            tasks=["测试慢超时任务"],
        )
        assert "[后台任务已启动]" in timeout_receipt
        await asyncio.sleep(1.2)
        assert len(notified) == 2
        assert "超时终止" in notified[1]
        assert "测试慢超时任务" in notified[1]
    finally:
        await coord.cleanup()


@pytest.mark.asyncio
async def test_shell_job_and_sub_agent_share_unified_session_barrier(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """跨后台工具协同：同会话下后台 Shell 命令与后台 sub_agent 同时运行时，自动等待两者均完成后统一合并通知。"""
    notified: list[str] = []

    class _FakeChat:
        async def trigger_internal_thought(self, prompt: str, event: Any) -> None:
            notified.append(prompt)

    coord = BackgroundTaskCoordinator(
        default_debounce_seconds=0.05,
        chat_resolver=lambda _scope: _FakeChat(),
    )
    sb = NoSandbox({"work_dir": str(tmp_path)})
    await sb.start()
    shell_mgr = ShellJobManager(log_dir=tmp_path / "logs", coordinator=coord)
    monkeypatch.setattr(
        ShellJobManager,
        "_resolve_chat_service",
        staticmethod(lambda _scope: _FakeChat()),
    )
    demo_tool = _DemoBackgroundTool(coord, debounce_seconds=0.05)

    event = _DummyMessageEvent(group_id=8888, user_id=9999)
    shell_origin = ShellOrigin(event=event, chat_scope="group", group_id=8888, user_id=9999)

    try:
        # 启动一个耗时 ~0.35s 的后台 shell 命令
        cmd = f'"{sys.executable}" -c "import time; time.sleep(0.35); print(\'shell_ok\', flush=True)"'
        sh_job = await shell_mgr.start_job(
            sb,
            cmd,
            workdir=str(tmp_path),
            origin=shell_origin,
            notify_on_complete=True,
        )
        # 同时启动一个仅需 0.08s 的后台子任务
        await demo_tool.execute(message_data=event, name="快速子代理", delay=0.08)

        # 0.16s 时：快速子代理已完成，但后台 shell 仍在跑 -> 不应提前发出通知
        await asyncio.sleep(0.16)
        assert sh_job.status is TaskExecutionStatus.RUNNING
        assert len(notified) == 0

        # 等 shell 命令也结束 -> 收到包含快速子代理 + shell_ok 的同一条合并通知
        assert sh_job.task is not None
        await asyncio.wait_for(sh_job.task, timeout=10.0)
        assert sh_job.status is TaskExecutionStatus.COMPLETED
        await asyncio.sleep(0.6)
        assert len(notified) == 1
        assert "结果:快速子代理" in notified[0]
        assert "shell_ok" in notified[0]
    finally:
        await shell_mgr.cleanup()
        await coord.cleanup()
        await sb.stop()


def test_common_enums_labels_and_serialization() -> None:
    """通用枚举 TaskExecutionStatus 与 RunFinishReason 的中文标签、状态谓词与序列化兼容性。"""
    assert TaskExecutionStatus.RUNNING.is_running is True
    assert TaskExecutionStatus.RUNNING.is_notifiable_terminal is False
    assert TaskExecutionStatus.COMPLETED.label == "完成"
    assert TaskExecutionStatus.TIMEOUT.label == "超时终止"
    assert TaskExecutionStatus.KILLED.is_notifiable_terminal is False
    assert TaskExecutionStatus.FAILED.is_notifiable_terminal is True

    summary = run_summary(total_content="done", finish_reason=RunFinishReason.MAX_TURNS)
    assert summary.finish_reason is RunFinishReason.MAX_TURNS
    assert summary.finish_reason.label == "达到最大轮次"
    assert summary.to_dict()["finish_reason"] == "max_turns"


@pytest.mark.asyncio
async def test_bool_coercion_handles_string_false() -> None:
    """布尔参数传入字符串 'false'/'0' 时按 false 解析，不能误走后台模式。"""
    coord = BackgroundTaskCoordinator(default_debounce_seconds=0.02, chat_resolver=lambda _: None)
    tool = _DemoBackgroundTool(coord, debounce_seconds=0.02)
    event = _DummyMessageEvent()
    try:
        fg = await tool.execute(message_data=event, name="字符串假后台", delay=0.02, background="false")
        assert isinstance(fg, str) and fg.startswith("结果:")
        assert "[后台任务已启动]" not in fg

        bg = await tool.execute(message_data=event, name="字符串真后台", delay=0.02, background="true")
        assert "[后台任务已启动]" in bg
        await asyncio.sleep(0.15)
    finally:
        await coord.cleanup()


def test_session_key_aligns_with_chat_manager_context_key() -> None:
    """BackgroundOrigin.session_key 应与 ChatManager.context_key 口径一致（含 user_global_context 开关）。"""
    from atribot.core.cache.management_chat_example import ChatManager
    from atribot.core.service_container import container as global_container

    cm = object.__new__(ChatManager)
    cm.user_global_context = False
    global_container.register("ChatManager", cm)
    try:
        ev = _DummyMessageEvent(group_id=10001, user_id=20001, chat_scope="")
        origin = BackgroundOrigin.from_message_data(ev)
        assert origin.chat_scope == "group"
        assert origin.session_key == cm.context_key(group_id=10001, user_id=20001) == "group:10001"

        # 私聊/group_id 缺失且 chat_scope 为空时回退 private，session_key 与 context_key 保持一致
        ev_priv = _DummyMessageEvent(group_id=None, user_id=30003, chat_scope="")
        priv_origin = BackgroundOrigin.from_message_data(ev_priv)
        assert priv_origin.chat_scope == "private"
        assert priv_origin.session_key == cm.context_key(group_id=None, user_id=30003) == "user:30003"

        # user_global_context=True 时群聊按用户聚合，与 context_key 一致
        cm.user_global_context = True
        assert origin.session_key == cm.context_key(group_id=10001, user_id=20001) == "user:20001"

        # WebUI 保持 webui:<session_id>
        ev_webui = _DummyMessageEvent(group_id=None, user_id=7, chat_scope="private", source="webui")
        assert BackgroundOrigin.from_message_data(ev_webui).session_key == "webui:7"
    finally:
        global_container.unregister("ChatManager")


@pytest.mark.asyncio
async def test_on_jobs_started_does_not_block_or_preempt_before_receipt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """后台模式启动钩子（发卡）不应阻塞工具返回，且完成通知不得早于工具启动回执。"""
    order: list[str] = []

    class _SlowCardEvent(_DummyMessageEvent):
        async def deliver_merge_text(self, message: str, source: str = "ATRI") -> None:
            await asyncio.sleep(0.15)
            order.append("CARD")

    class _FakeChat:
        async def trigger_internal_thought(self, prompt: str, event: Any) -> None:
            order.append("NOTIFY")

    coord = BackgroundTaskCoordinator(default_debounce_seconds=0.02, chat_resolver=lambda _: _FakeChat())
    sa_tool = SubAgentTool(coordinator=coord)

    async def _fast_sub(self, *, job: BackgroundJob, task_text: str, **_: Any) -> str:
        await asyncio.sleep(0.02)
        return f"done:{task_text}"

    monkeypatch.setattr(
        SubAgentTool,
        "_resolve_model_and_preset",
        staticmethod(lambda _log: ("mock-model", "mock-supplier", None, True)),
    )
    monkeypatch.setattr(
        "atribot.LLMchat.tools.sub_agent._get_runtime_cfg",
        lambda: SubAgentRuntimeConfig(notify_debounce_ms=20),
    )
    monkeypatch.setattr(SubAgentTool, "_execute_single_sub_agent", _fast_sub)
    ev = _SlowCardEvent()
    try:
        t0 = asyncio.get_running_loop().time()
        receipt = await sa_tool.execute(message_data=ev, tasks=["快任务"])
        elapsed = asyncio.get_running_loop().time() - t0
        assert "[后台任务已启动]" in receipt
        assert elapsed < 0.1, f"on_jobs_started 阻塞了工具返回: {elapsed:.3f}s"
        # 工具已返回回执但卡尚未发完时，完成通知也不应插队
        order.append("RECEIPT")
        await asyncio.sleep(0.3)
        assert "NOTIFY" in order and "CARD" in order
        assert order.index("RECEIPT") < order.index("NOTIFY"), f"通知早于工具回执返回: {order}"
    finally:
        await coord.cleanup()


@pytest.mark.asyncio
async def test_webui_pump_retries_on_busy_and_drops_stale_generation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """WebUI 回流：busy 竞态不丢通知且重试成功；旧代际（已删会话）通知被丢弃。"""
    from atribot.web_panel.services import chat_service as chat_engine

    session = chat_engine.ChatSession(999001)
    chat_engine.registry.sessions[999001] = session
    calls: list[str] = []

    async def _flaky_start(session, text, settings, source="后台任务完成通知"):  # type: ignore[no-untyped-def]
        calls.append(text)
        if len(calls) == 1:
            return False
        return True

    monkeypatch.setattr(chat_engine, "start_background_notification_turn", _flaky_start)
    coord = BackgroundTaskCoordinator(default_debounce_seconds=0.01)
    try:
        await coord._deliver_webui_notification(999001, "first_notice", generation_id=session.generation_id)
        await asyncio.sleep(0.2)
        assert calls == ["first_notice", "first_notice"], "busy 返回 False 后应保留队列并重试成功"
        assert 999001 not in coord._webui_pending

        calls.clear()
        await coord._deliver_webui_notification(999001, "stale_notice", generation_id="old-generation-id")
        await asyncio.sleep(0.08)
        assert calls == [], "旧代际通知必须被丢弃，防止 session_id 复用串台"
    finally:
        chat_engine.registry.sessions.pop(999001, None)
        await coord.cleanup()


@pytest.mark.asyncio
async def test_webui_session_delete_cancels_background_jobs() -> None:
    """删除 WebUI 会话应联动取消该会话在途后台任务，防止僵尸任务占用配额与串台。"""
    from atribot.core.service_container import container as global_container
    from atribot.web_panel.services import chat_service as chat_engine

    coord = BackgroundTaskCoordinator(default_debounce_seconds=0.01, chat_resolver=lambda _: None)
    global_container.register("BackgroundTaskCoordinator", coord)
    session = chat_engine.ChatSession(999002)
    chat_engine.registry.sessions[999002] = session
    tool = _DemoBackgroundTool(coord, debounce_seconds=0.01)
    ev = _DummyMessageEvent(group_id=None, user_id=999002, chat_scope="private", source="webui")
    try:
        await tool.execute(message_data=ev, name="webui_long", delay=2.0)
        assert coord.running_count("demo_bg_tool") == 1
        await chat_engine.registry.delete(999002)
        await asyncio.sleep(0.02)
        assert coord.running_count("demo_bg_tool") == 0
        assert 999002 not in coord._webui_pending
    finally:
        chat_engine.registry.sessions.pop(999002, None)
        global_container.unregister("BackgroundTaskCoordinator")
        await coord.cleanup()


@pytest.mark.asyncio
async def test_shell_start_job_atomic_quota_and_wait_foreground_race(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ShellJobManager：并发 start_job 原子配额不超卖；wait_foreground 超时同 Tick 完成闭环。"""
    from types import SimpleNamespace

    sb = NoSandbox({"work_dir": str(tmp_path)})
    await sb.start()
    coord = BackgroundTaskCoordinator(default_debounce_seconds=0.01, chat_resolver=lambda _: None)
    mgr = ShellJobManager(log_dir=tmp_path / "logs", coordinator=coord)
    orig_start = sb.start_command_stream

    async def _delayed_start(*args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(0.05)
        return await orig_start(*args, **kwargs)

    try:
        cfg = SimpleNamespace(
            max_concurrent_jobs=2,
            max_tail_chars=4000,
            log_retention_count=50,
            notify_debounce_ms=50,
        )
        with monkeypatch.context() as m:
            m.setattr("atribot.LLMchat.tools.sandbox_tools.shell_jobs._get_shell_config", lambda: cfg)
            m.setattr(sb, "start_command_stream", _delayed_start)
            cmd = f'"{sys.executable}" -c "import time; time.sleep(0.2)"'
            results = await asyncio.gather(
                *[mgr.start_job(sb, cmd, workdir=str(tmp_path)) for _ in range(5)],
                return_exceptions=True,
            )
        ok = [r for r in results if not isinstance(r, BaseException)]
        failed = [r for r in results if isinstance(r, BaseException)]
        assert len(ok) == 2 and len(failed) == 3

        # wait_foreground：任务在超时返回点已结束时应返回 True（而非误报“转后台”）
        job = await mgr.start_job(
            sb,
            f'"{sys.executable}" -c "import time; time.sleep(0.02); print(\'ok\')"',
            workdir=str(tmp_path),
            notify_on_complete=False,
        )

        async def _fake_wait_for(awaitable: Any, timeout: float) -> Any:
            await awaitable
            raise asyncio.TimeoutError

        with monkeypatch.context() as m:
            m.setattr(asyncio, "wait_for", _fake_wait_for)
            done = await mgr.wait_foreground(job, timeout_ms=50)
        assert done is True
        assert job.status is TaskExecutionStatus.COMPLETED
    finally:
        await mgr.cleanup()
        await coord.cleanup()
        await sb.stop()


@pytest.mark.asyncio
async def test_shell_origin_scope_fallback_and_resolver_not_overridden(tmp_path: Path) -> None:
    """私聊空 chat_scope 回退 private；ShellJob 通知不覆盖 Coordinator 注入的 chat_resolver。"""
    notified: list[str] = []

    class _FakeChat:
        async def trigger_internal_thought(self, prompt: str, event: Any) -> None:
            notified.append(prompt)

    ev = _DummyMessageEvent(group_id=None, user_id=40004, chat_scope="")
    origin = ShellOrigin(event=ev, chat_scope="", group_id=None, user_id=40004)
    bg = origin.to_background_origin()
    assert bg.chat_scope == "private"
    assert bg.session_key == "private:40004"

    coord = BackgroundTaskCoordinator(default_debounce_seconds=0.02, chat_resolver=lambda _: _FakeChat())
    sb = NoSandbox({"work_dir": str(tmp_path)})
    await sb.start()
    mgr = ShellJobManager(log_dir=tmp_path / "logs", coordinator=coord)
    try:
        cmd = f'"{sys.executable}" -c "print(\'hi\', flush=True)"'
        job = await mgr.start_job(
            sb,
            cmd,
            workdir=str(tmp_path),
            origin=ShellOrigin(event=ev, chat_scope="private", group_id=None, user_id=40004),
            notify_on_complete=True,
        )
        assert job.task is not None
        await asyncio.wait_for(job.task, timeout=10.0)
        await asyncio.sleep(0.8)
        assert len(notified) == 1 and "hi" in notified[0]
    finally:
        await mgr.cleanup()
        await coord.cleanup()
        await sb.stop()


@pytest.mark.asyncio
async def test_sub_agent_max_turns_partial_error_and_no_message_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """子代理：纯工具调用耗尽 max_turns 保留状态、中途报错保留 partial_summary、无会话前台可执行。"""
    from atribot.LLMchat.agent.runners.response import agent_error, step_summary

    coord = BackgroundTaskCoordinator(default_debounce_seconds=0.02, chat_resolver=lambda _: None)
    sa = SubAgentTool(coordinator=coord)
    monkeypatch.setattr(
        SubAgentTool,
        "_resolve_model_and_preset",
        staticmethod(lambda _log: ("mock-m", "mock-s", None, True)),
    )

    class _RunnerMaxTurns:
        def __init__(self, *a: Any, **kw: Any) -> None:
            pass

        async def run(self, max_turns: int = 20):  # type: ignore[no-untyped-def]
            for i in range(max_turns):
                yield step_summary(content="", step_index=i)
            yield run_summary(total_content="", finish_reason=RunFinishReason.MAX_TURNS)

    class _RunnerMidwayError:
        def __init__(self, *a: Any, **kw: Any) -> None:
            pass

        async def run(self, max_turns: int = 20):  # type: ignore[no-untyped-def]
            yield step_summary(content="阶段1关键结论XYZ", step_index=0)
            partial = run_summary(total_content="阶段1关键结论XYZ", finish_reason=RunFinishReason.ERROR)
            yield agent_error(error_message="API 502", partial_summary=partial, step_index=1)

    try:
        monkeypatch.setattr(
            "atribot.LLMchat.tools.sub_agent._get_runtime_cfg",
            lambda: SubAgentRuntimeConfig(default_max_turns=3),
        )
        monkeypatch.setattr("atribot.LLMchat.tools.sub_agent.SubAgentRunner", _RunnerMaxTurns)
        res = await sa.execute(message_data=None, tasks=["纯工具调用"], background=False)
        assert "最大轮次" in res, f"应保留 MAX_TURNS 提示: {res}"

        monkeypatch.setattr("atribot.LLMchat.tools.sub_agent.SubAgentRunner", _RunnerMidwayError)
        res_err = await sa.execute(message_data=None, tasks=["中途报错"], background=False)
        assert "API 502" in res_err and "阶段1关键结论XYZ" in res_err
    finally:
        await coord.cleanup()


def test_tool_registry_loads_sub_agent_without_warning_and_same_class() -> None:
    """扫描内置工具目录时 sub_agent 不应误报缺少 main，且注册实例与包类同源。"""
    warnings: list[str] = []
    logger = SimpleNamespace(
        info=lambda *_: None,
        warning=lambda msg, *_: warnings.append(str(msg)),
        error=lambda *_: None,
    )
    orig_registry = list(ToolRegistry._registry)
    orig_instances = list(ToolRegistry._tool_instances)
    try:
        reg = ToolRegistry(logger=logger)  # type: ignore[arg-type]
        tools_dir = Path(__file__).resolve().parent.parent / "atribot" / "LLMchat" / "tools"
        reg.get_files_in_folder(str(tools_dir))
        reg._load_registered_tools()
        loaded = reg.get_func("sub_agent")
        assert loaded is not None and isinstance(loaded, SubAgentTool)
        assert not any("sub_agent" in w for w in warnings), warnings
    finally:
        ToolRegistry._registry[:] = orig_registry
        ToolRegistry._tool_instances[:] = orig_instances


@pytest.mark.asyncio
async def test_call_tool_result_passthrough_and_notify_tracking() -> None:
    """CallToolResult 前台原样返回；remaining_active 计入立即通知任务；旧 origin 无 event 不连坐。"""
    from mcp.types import CallToolResult, TextContent

    class _McpResultTool(BackgroundTool):
        def __init__(self, coordinator: BackgroundTaskCoordinator) -> None:
            super().__init__(
                name="mcp_res_tool",
                description="test",
                properties={},
                coordinator=coordinator,
            )

        async def prepare_jobs(self, *, message_data: Any, **_: Any) -> list[BackgroundJobSpec]:
            async def _work(job: BackgroundJob) -> Any:
                return CallToolResult(content=[TextContent(type="text", text="结构化结果")])

            return [BackgroundJobSpec(coro_factory=_work, label="mcp")]

    coord = BackgroundTaskCoordinator(default_debounce_seconds=0.01, chat_resolver=lambda _: None)
    tool = _McpResultTool(coord)
    try:
        fg = await tool.execute(message_data=None, background=False)
        assert isinstance(fg, CallToolResult)
        assert fg.content[0].text == "结构化结果"
    finally:
        await coord.cleanup()

    # remaining_active 需要计入仍在运行的 immediate_notify=True 任务
    notified: list[str] = []

    class _FakeChat:
        async def trigger_internal_thought(self, prompt: str, event: Any) -> None:
            notified.append(prompt)

    coord2 = BackgroundTaskCoordinator(default_debounce_seconds=0.02, chat_resolver=lambda _: _FakeChat())
    demo = _DemoBackgroundTool(coord2, debounce_seconds=0.02)
    ev = _DummyMessageEvent()
    try:
        await demo.execute(message_data=ev, name="imm_fast", delay=0.02, immediate_notify=True)
        await demo.execute(message_data=ev, name="imm_slow", delay=0.25, immediate_notify=True)
        await asyncio.sleep(0.1)
        assert len(notified) == 1 and "仍有 1 个" in notified[0]
    finally:
        await coord2.cleanup()

    # cleanup 应取消正在执行 trigger_internal_thought 的统一通知协程
    started = asyncio.Event()
    cancelled = False

    class _HangingChat:
        async def trigger_internal_thought(self, prompt: str, event: Any) -> None:
            nonlocal cancelled
            started.set()
            try:
                await asyncio.sleep(30.0)
            except asyncio.CancelledError:
                cancelled = True
                raise

    coord3 = BackgroundTaskCoordinator(default_debounce_seconds=0.01, chat_resolver=lambda _: _HangingChat())
    demo3 = _DemoBackgroundTool(coord3, debounce_seconds=0.01)
    try:
        await demo3.execute(message_data=ev, name="hang", delay=0.01)
        await asyncio.wait_for(started.wait(), timeout=2.0)
        await coord3.cleanup()
        await asyncio.sleep(0.02)
        assert cancelled is True
    finally:
        await coord3.cleanup()

    # jobs[-1].origin.event 为 None 时，仍应使用前序有效 origin 派发整批通知
    seen: list[str] = []

    class _ResolverChat:
        async def trigger_internal_thought(self, prompt: str, event: Any) -> None:
            seen.append(prompt)

    coord4 = BackgroundTaskCoordinator(default_debounce_seconds=0.01, chat_resolver=lambda _: _ResolverChat())
    origin_ok = BackgroundOrigin.from_message_data(ev)
    job_ok = BackgroundJob(
        job_id="j1", category="c", tool_display_name="t", origin=origin_ok,
        result_text="r1", status=TaskExecutionStatus.COMPLETED,
    )
    origin_none = BackgroundOrigin(event=None, chat_scope="group", group_id=10001, user_id=20002)
    job_none = BackgroundJob(
        job_id="j2", category="c", tool_display_name="t", origin=origin_none,
        result_text="r2", status=TaskExecutionStatus.COMPLETED,
    )
    try:
        await coord4._dispatch_jobs_notify([job_ok, job_none], mode="unified")
        assert len(seen) == 1 and "r1" in seen[0] and "r2" in seen[0]
    finally:
        await coord4.cleanup()


@pytest.mark.asyncio
async def test_final_round_hint_injected_on_penultimate_round_last_tool_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """倒数第二轮结束时，仅向该轮最后一个工具结果末尾注入最后一轮提示（覆盖 LLMCoordinator 与 SubAgentRunner）。"""
    import logging

    import atribot.LLMchat.LLM_supervisor as sup_mod
    from atribot.core.service_container import container
    from atribot.LLMchat.agent.agent_data import AgentData
    from atribot.LLMchat.agent.context.context import AgentContext, ChatContext
    from atribot.LLMchat.agent.runners.response import GenerationCompleted, RunSummary
    from atribot.LLMchat.agent.runners.subagent.sub_agent_runner import SubAgentRunner
    from atribot.LLMchat.LLM_supervisor import GenerationRequestSimplify, LLMCoordinator
    from atribot.LLMchat.MCP.tool_repeat_guard import build_final_round_hint

    # 1. 验证 LLMCoordinator：设 _MAX_TOOL_ROUNDS = 3
    # round 0: 调用 2 个工具 -> 不含提示
    # round 1 (倒数第二轮): 并发调用 2 个工具（故意乱序返回）-> 仅原始顺序最后一个工具末尾含提示
    # round 2 (最后一轮): 模型收到提示后停止调用工具并给出结论，且请求仍保留 tools
    monkeypatch.setattr(sup_mod, "_MAX_TOOL_ROUNDS", 3)

    seen_payloads: list[dict[str, Any]] = []
    scripted_replies = [
        {
            "choices": [{
                "index": 0,
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"id": "r0_c1", "type": "function", "function": {"name": "t_a", "arguments": "{}"}},
                        {"id": "r0_c2", "type": "function", "function": {"name": "t_b", "arguments": "{}"}},
                    ],
                },
            }],
        },
        {
            "choices": [{
                "index": 0,
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"id": "r1_c1", "type": "function", "function": {"name": "t_a", "arguments": "{}"}},
                        {"id": "r1_c2", "type": "function", "function": {"name": "t_b", "arguments": "{}"}},
                    ],
                },
            }],
        },
        {
            "choices": [{
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": "已完成总结，部分未完成原因如下"},
            }],
        },
    ]

    class _FakeModelAPI:
        def __init__(self, scripts: list[dict[str, Any]]) -> None:
            self._scripts = list(scripts)

        async def generate_json_ample(self, model: str, remainder: dict[str, Any], **_: Any) -> dict[str, Any]:
            seen_payloads.append(remainder)
            return self._scripts.pop(0)

        async def generate_text_tools(self, model: str, messages: list[dict[str, Any]], tools: list[Any], **_: Any) -> dict[str, Any]:
            seen_payloads.append({"messages": messages, "tools": tools})
            return self._scripts.pop(0)

    class _FakeExecutor:
        async def execute_batch(self, tool_calls: list[dict[str, Any]], **_: Any) -> list[Any]:
            items = []
            for idx, tc in enumerate(tool_calls):
                t_name = (tc.get("function") or {}).get("name", "")
                tc_id = tc.get("id", t_name)
                items.append(
                    SimpleNamespace(
                        tool_name=t_name,
                        tool_call_id=tc_id,
                        result=f"out:{tc_id}",
                        is_error=False,
                        exception=None,
                        index=idx,
                    )
                )
            return items

    fake_toolset = ToolSet([
        SimpleNamespace(
            name="t_a",
            description="tool a",
            active=True,
            to_openai_Reading_format=lambda: {"type": "function", "function": {"name": "t_a"}},
        )
    ])

    coordinator = LLMCoordinator.__new__(LLMCoordinator)
    coordinator.log = logging.getLogger("atri-bot.TestMaxRoundHint")
    coordinator.tool_management = SimpleNamespace(
        executor=_FakeExecutor(),
        get_func=lambda _n: None,
        get_openai=lambda toolset=None: [{"type": "function", "function": {"name": "t_a"}}],
    )

    req = GenerationRequestSimplify(
        model="fake-model",
        messages=ChatContext(static_prompt="sys"),
        increment_messages=ChatContext.from_openai_dicts([{"role": "user", "content": "开始任务"}]),
        model_api=_FakeModelAPI(scripted_replies),  # type: ignore[arg-type]
        tool_json=fake_toolset,
        parameter={"stream": False},
    )

    events = [ev async for ev in coordinator.run(req)]
    assert isinstance(events[-1], GenerationCompleted)
    resp = events[-1].response
    assert resp.tool_rounds_exhausted is True
    assert resp.reply_text == ["已完成总结，部分未完成原因如下"]
    # 收尾提示只在本轮内部最后一次请求可见，返回/写回历史的响应已自动剥离
    assert all(
        "<max_tool_rounds_hint>" not in str(m.get("content"))
        for m in resp.messages.to_history_dicts()
        if m.get("role") == "tool"
    )

    # 检查最后一轮请求看到的 messages 与 tools
    assert len(seen_payloads) == 3
    last_req_payload = seen_payloads[2]
    assert last_req_payload.get("tools"), "最后一轮仍应保留 tools 定义"
    tool_msgs = [m for m in last_req_payload["messages"] if m.get("role") == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == ["r0_c1", "r0_c2", "r1_c1", "r1_c2"]

    expected_hint = build_final_round_hint(3)
    assert expected_hint not in tool_msgs[0]["content"]
    assert expected_hint not in tool_msgs[1]["content"]
    assert expected_hint not in tool_msgs[2]["content"]
    assert tool_msgs[3]["content"] == f"out:r1_c2\n\n{expected_hint}"

    # 2. 验证 SubAgentRunner.run(max_turns=3) 与 max_turns=1 边界
    sub_payloads: list[dict[str, Any]] = []
    sub_api = _FakeModelAPI([
        {
            "choices": [{
                "index": 0,
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"id": "s0_c1", "type": "function", "function": {"name": "t_a", "arguments": "{}"}},
                    ],
                },
            }],
        },
        {
            "choices": [{
                "index": 0,
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"id": "s1_c1", "type": "function", "function": {"name": "t_a", "arguments": "{}"}},
                        {"id": "s1_c2", "type": "function", "function": {"name": "t_b", "arguments": "{}"}},
                    ],
                },
            }],
        },
        {
            "choices": [{
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": "子代理最终结论"},
            }],
        },
    ])

    async def _sub_gen_ample(model: str, remainder: dict[str, Any], **_: Any) -> dict[str, Any]:
        sub_payloads.append(remainder)
        return sub_api._scripts.pop(0)

    sub_api.generate_json_ample = _sub_gen_ample  # type: ignore[method-assign]

    fake_tool_calls_svc = SimpleNamespace(
        executor=_FakeExecutor(),
        _registry=SimpleNamespace(get_func=lambda _n: None),
        resolve_toolset=lambda **_: fake_toolset,
        get_openai=lambda toolset=None: [{"type": "function", "function": {"name": "t_a"}}],
    )
    fake_supplier_svc = SimpleNamespace(
        connections={
            "fake_sup": SimpleNamespace(
                connection_object=sub_api,
                model_dict={"fake-model": {}},
            )
        }
    )

    def _fake_get_by_type(cls: type) -> Any:
        name = getattr(cls, "__name__", "")
        if name == "Logger":
            return logging.getLogger("atri-bot")
        if name == "ToolCalls":
            return fake_tool_calls_svc
        if name == "MediaProcessor":
            return SimpleNamespace()
        if name == "LLMConnectionManager":
            return fake_supplier_svc
        raise ValueError(f"unexpected service lookup: {cls}")

    monkeypatch.setattr(container, "get_by_type", _fake_get_by_type)

    sub_ctx = AgentContext()
    sub_ctx.add_user_message("执行子任务")
    agent_data = AgentData(
        context=sub_ctx,
        model_name="fake-model",
        supplier="fake_sup",
        tool_preset="agency_Agent",
        kwargs={"temperature": 0.3},
    )
    runner = SubAgentRunner(agent_data=agent_data, message_data=None)
    sub_events = [ev async for ev in runner.run(max_turns=3)]
    final_run = next(ev for ev in sub_events if isinstance(ev, RunSummary))
    assert final_run.finish_reason is RunFinishReason.COMPLETED
    assert final_run.total_content == "子代理最终结论"

    assert len(sub_payloads) == 3
    sub_last_payload = sub_payloads[2]
    assert sub_last_payload.get("tools"), "SubAgentRunner 最后一轮仍应保留 tools"
    sub_tool_msgs = [m for m in sub_last_payload["messages"] if m.get("role") == "tool"]
    assert [m["tool_call_id"] for m in sub_tool_msgs] == ["s0_c1", "s1_c1", "s1_c2"]
    assert expected_hint not in sub_tool_msgs[0]["content"]
    assert expected_hint not in sub_tool_msgs[1]["content"]
    assert sub_tool_msgs[2]["content"] == f"out:s1_c2\n\n{expected_hint}"

    # max_turns=1 边界：不应误加提示且以 MAX_TURNS 结束
    sub_api_one = _FakeModelAPI([
        {
            "choices": [{
                "index": 0,
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"id": "one_c1", "type": "function", "function": {"name": "t_a", "arguments": "{}"}},
                    ],
                },
            }],
        },
    ])
    fake_supplier_svc.connections["fake_sup"].connection_object = sub_api_one
    sub_ctx_one = AgentContext()
    sub_ctx_one.add_user_message("单轮任务")
    runner_one = SubAgentRunner(
        agent_data=AgentData(
            context=sub_ctx_one,
            model_name="fake-model",
            supplier="fake_sup",
            tool_preset="agency_Agent",
            kwargs={"temperature": 0.3},
        ),
        message_data=None,
    )
    one_events = [ev async for ev in runner_one.run(max_turns=1)]
    one_summary = next(ev for ev in one_events if isinstance(ev, RunSummary))
    assert one_summary.finish_reason is RunFinishReason.MAX_TURNS
    one_tool_msgs = [m for m in sub_ctx_one.to_openai_list() if m.get("role") == "tool"]
    assert len(one_tool_msgs) == 1
    assert "<max_tool_rounds_hint>" not in one_tool_msgs[0]["content"]


@pytest.mark.asyncio
async def test_final_round_hint_edge_cases_and_hygiene(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """覆盖审核发现的边界条件：
    1. 空 MessageSegment 列表与纯多模态段追加提示后 ToolMessage.refresh_cache() 不崩溃，且完成后持久化上下文剥离提示；
    2. 缺失/空串 tool_call_id 的并发同名工具按原始索引保序，仅最后一个工具追加提示；
    3. 倒数第二轮工具执行期间被 preempt 置位抢占时，不注入 <max_tool_rounds_hint>；多轮抢占后重新享有完整 _MAX_TOOL_ROUNDS；
    4. 同轮内备用模型续写 (_restore_resume) 自动剥离残留提示并重新拥有完整轮数；
    5. ToolCallResultChunk 事件 / on_tool_return 钩子与发给最后一轮模型的消息一致，且 SubAgentRunner 请求前携带 tools_est 修正值检查预算。
    """
    import logging

    import atribot.LLMchat.LLM_supervisor as sup_mod
    from atribot.core.service_container import container
    from atribot.LLMchat.agent.agent_data import AgentData
    from atribot.LLMchat.agent.context.context import AgentContext, ChatContext
    from atribot.LLMchat.agent.message import ImageURLSegment, TextSegment, ToolMessage
    from atribot.LLMchat.agent.runners.response import (
        GenerationCompleted,
        RunSummary,
        ToolCallResultChunk,
    )
    from atribot.LLMchat.agent.runners.subagent.sub_agent_runner import SubAgentRunner
    from atribot.LLMchat.LLM_supervisor import (
        GenerationRequestSimplify,
        GenerationResponse,
        LLMCoordinator,
    )
    from atribot.LLMchat.MCP.tool_executor import ToolExecutionEngine
    from atribot.LLMchat.MCP.tool_model import LocalTool
    from atribot.LLMchat.MCP.tool_repeat_guard import (
        append_hint_to_output,
        build_final_round_hint,
        strip_final_round_hint,
    )
    from atribot.LLMchat.turn_manager import TurnPreempted

    # --- 1. 空列表与多模态 MessageSegment 追加和剥离提示安全，refresh_cache 不报错 ---
    hint_text = build_final_round_hint(3)
    empty_tool_msg = ToolMessage(name="mcp_img", tool_call_id="c_empty", content=[])
    empty_tool_msg.content = append_hint_to_output(empty_tool_msg.content, hint_text)
    empty_tool_msg.refresh_cache()
    assert empty_tool_msg.to_openai_dict()["content"] == [{"type": "text", "text": hint_text}]
    empty_tool_msg.content = strip_final_round_hint(empty_tool_msg.content)
    empty_tool_msg.refresh_cache()
    assert empty_tool_msg.to_openai_dict()["content"] == []

    media_tool_msg = ToolMessage(
        name="mcp_img",
        tool_call_id="c_media",
        content=[TextSegment("图描述"), ImageURLSegment(url="https://example.com/a.png")],
    )
    media_tool_msg.content = append_hint_to_output(media_tool_msg.content, hint_text)
    media_tool_msg.refresh_cache()
    assert media_tool_msg.to_openai_dict()["content"][-1] == {
        "type": "text",
        "text": f"\n\n{hint_text}",
    }
    media_tool_msg.content = strip_final_round_hint(media_tool_msg.content)
    media_tool_msg.refresh_cache()
    assert len(media_tool_msg.to_openai_dict()["content"]) == 2

    # --- 2. 真实 ToolExecutionEngine：并发同名工具且 id="" 时严格按原始索引保序 ---
    engine = ToolExecutionEngine(logging.getLogger("atri-bot.TestExecOrder"))

    async def _variable_delay_tool(tag: str, delay: float) -> str:
        await asyncio.sleep(delay)
        return f"res:{tag}"

    ft_dup = LocalTool(
        name="dup_tool",
        description="concurrent dup",
        handler=_variable_delay_tool,
        concurrent=True,
    )
    batch_results = await engine.execute_batch(
        tool_calls=[
            {"id": "", "type": "function", "function": {"name": "dup_tool", "arguments": '{"tag":"first","delay":0.04}'}},
            {"id": "", "type": "function", "function": {"name": "dup_tool", "arguments": '{"tag":"second","delay":0.005}'}},
        ],
        get_func=lambda n: ft_dup if n == "dup_tool" else None,
        message_data=None,
    )
    assert [r.result for r in batch_results] == ["res:first", "res:second"]
    assert [r.index for r in batch_results] == [0, 1]

    # --- 3. 倒数第二轮工具执行期间被抢占：不注入收尾提示；抢占继承后新轮次重新刷新完整配额 ---
    monkeypatch.setattr(sup_mod, "_MAX_TOOL_ROUNDS", 2)
    preempt_ev = asyncio.Event()

    async def _preempting_tool() -> str:
        preempt_ev.set()
        return "tool_done_before_preempt"

    ft_preempt = LocalTool(
        name="p_tool",
        description="sets preempt",
        handler=_preempting_tool,
    )
    coord = LLMCoordinator.__new__(LLMCoordinator)
    coord.log = logging.getLogger("atri-bot.TestPreemptHint")
    coord.tool_management = SimpleNamespace(
        executor=engine,
        get_func=lambda n: ft_preempt if n == "p_tool" else None,
        get_openai=lambda toolset=None: [{"type": "function", "function": {"name": "p_tool"}}],
    )

    class _ScriptAPI:
        def __init__(self, replies: list[dict[str, Any]], payloads: list[dict[str, Any]]) -> None:
            self._replies = list(replies)
            self._payloads = payloads

        async def generate_json_ample(self, model: str, remainder: dict[str, Any], **_: Any) -> dict[str, Any]:
            self._payloads.append(remainder)
            return self._replies.pop(0)

    p_payloads: list[dict[str, Any]] = []
    req_preempt = GenerationRequestSimplify(
        model="fake-model",
        messages=ChatContext(static_prompt="sys"),
        increment_messages=ChatContext.from_openai_dicts([{"role": "user", "content": "问题1"}]),
        model_api=_ScriptAPI(
            [{
                "choices": [{
                    "index": 0,
                    "finish_reason": "tool_calls",
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [{"id": "p_c1", "type": "function", "function": {"name": "p_tool", "arguments": "{}"}}],
                    },
                }],
            }],
            p_payloads,
        ),  # type: ignore[arg-type]
        tool_json=ToolSet([ft_preempt]),
        parameter={"stream": False},
        preempt=preempt_ev,
    )

    with pytest.raises(TurnPreempted) as exc_info:
        _ = [ev async for ev in coord.run(req_preempt)]
    assert exc_info.value.response is not None
    inherited_dicts = exc_info.value.response.messages.to_history_dicts()
    assert all("<max_tool_rounds_hint>" not in str(m.get("content")) for m in inherited_dicts)

    # 模拟多轮抢占接管后的新轮次：即使继承了 1 轮工具历史，因 generation_response=None，仍重新享有完整 2 轮配额
    next_turn_inc = exc_info.value.response.messages.copy()
    next_turn_inc.add_user_message("追问问题2")
    next_payloads: list[dict[str, Any]] = []
    async def _plain_tool() -> str:
        return "ok2"

    ft_plain = LocalTool(name="p_tool", description="plain", handler=_plain_tool)
    coord.tool_management.get_func = lambda n: ft_plain if n == "p_tool" else None
    req_next_turn = GenerationRequestSimplify(
        model="fake-model",
        messages=ChatContext(static_prompt="sys"),
        increment_messages=next_turn_inc,
        model_api=_ScriptAPI(
            [
                {
                    "choices": [{
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [{"id": "n_c1", "type": "function", "function": {"name": "p_tool", "arguments": "{}"}}],
                        },
                    }],
                },
                {
                    "choices": [{
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "抢占后新轮次完成两步"},
                    }],
                },
            ],
            next_payloads,
        ),  # type: ignore[arg-type]
        tool_json=ToolSet([ft_plain]),
        parameter={"stream": False},
    )
    next_events = [ev async for ev in coord.run(req_next_turn)]
    assert isinstance(next_events[-1], GenerationCompleted)
    assert next_events[-1].response.reply_text == ["抢占后新轮次完成两步"]
    assert len(next_payloads) == 2

    # --- 4. 同轮备用模型续写 (_restore_resume)：自动剥离主模型残留的 <max_tool_rounds_hint>，重新拥有完整轮数 ---
    monkeypatch.setattr(sup_mod, "_MAX_TOOL_ROUNDS", 3)
    stale_hint = build_final_round_hint(3)
    resumed_ctx = ChatContext.from_openai_dicts([
        {"role": "user", "content": "主模型问题"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "m1", "type": "function", "function": {"name": "p_tool", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "m1", "content": "r1"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "m2", "type": "function", "function": {"name": "p_tool", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "m2", "content": f"r2\n\n{stale_hint}"},
    ])
    resume_payloads: list[dict[str, Any]] = []
    req_resume = GenerationRequestSimplify(
        model="standby-model",
        messages=ChatContext(static_prompt="sys"),
        increment_messages=ChatContext.from_openai_dicts([{"role": "user", "content": "主模型问题"}]),
        generation_response=GenerationResponse(model="primary", messages=resumed_ctx),
        model_api=_ScriptAPI(
            [{
                "choices": [{
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": "备用模型收尾完成"},
                }],
            }],
            resume_payloads,
        ),  # type: ignore[arg-type]
        tool_json=ToolSet([ft_plain]),
        parameter={"stream": False},
    )
    resume_events = [ev async for ev in coord.run(req_resume)]
    assert isinstance(resume_events[-1], GenerationCompleted)
    assert len(resume_payloads) == 1
    resumed_tools = [m for m in resume_payloads[0]["messages"] if m.get("role") == "tool"]
    assert resumed_tools[-1]["content"] == "r2"

    # --- 5. SubAgentRunner：ToolCallResultChunk 事件与最后一轮请求一致、运行结束后上下文无残留提示、且请求前传入 extra_tokens ---
    sub_payloads: list[dict[str, Any]] = []
    sub_api = _ScriptAPI(
        [
            {
                "choices": [{
                    "index": 0,
                    "finish_reason": "tool_calls",
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"id": "", "type": "function", "function": {"name": "dup_tool", "arguments": '{"tag":"a","delay":0.02}'}},
                            {"id": "", "type": "function", "function": {"name": "dup_tool", "arguments": '{"tag":"b","delay":0.001}'}},
                        ],
                    },
                }],
            },
            {
                "choices": [{
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": "子代理收尾完成"},
                }],
            },
        ],
        sub_payloads,
    )
    fake_toolset = ToolSet([ft_dup])
    fake_tool_calls_svc = SimpleNamespace(
        executor=engine,
        _registry=SimpleNamespace(get_func=lambda n: ft_dup if n == "dup_tool" else None),
        resolve_toolset=lambda **_: fake_toolset,
        get_openai=lambda toolset=None: [
            {"type": "function", "function": {"name": "dup_tool", "description": "concurrent dup"}}
        ],
    )
    fake_supplier_svc = SimpleNamespace(
        connections={
            "fake_sup": SimpleNamespace(
                connection_object=sub_api,
                model_dict={"fake-model": {}},
            )
        }
    )

    def _fake_get_by_type(cls: type) -> Any:
        name = getattr(cls, "__name__", "")
        if name == "Logger":
            return logging.getLogger("atri-bot")
        if name == "ToolCalls":
            return fake_tool_calls_svc
        if name == "MediaProcessor":
            return SimpleNamespace()
        if name == "LLMConnectionManager":
            return fake_supplier_svc
        raise ValueError(f"unexpected service lookup: {cls}")

    monkeypatch.setattr(container, "get_by_type", _fake_get_by_type)

    sub_ctx = AgentContext()
    sub_ctx.add_user_message("并发无ID工具测试")
    seen_extra_tokens: list[int] = []
    orig_compress = AgentContext.compress_if_needed

    async def _tracked_compress(self_ctx, *, current_tokens=None, extra_tokens: int = 0, strategies=None):
        if self_ctx is sub_ctx:
            seen_extra_tokens.append(extra_tokens)
        return await orig_compress(
            self_ctx,
            current_tokens=current_tokens,
            extra_tokens=extra_tokens,
            strategies=strategies,
        )

    monkeypatch.setattr(AgentContext, "compress_if_needed", _tracked_compress)

    runner = SubAgentRunner(
        agent_data=AgentData(
            context=sub_ctx,
            model_name="fake-model",
            supplier="fake_sup",
            tool_preset="agency_Agent",
            kwargs={"temperature": 0.2},
        ),
        message_data=None,
    )
    sub_events = [ev async for ev in runner.run(max_turns=2)]
    run_sum = next(ev for ev in sub_events if isinstance(ev, RunSummary))
    assert run_sum.finish_reason is RunFinishReason.COMPLETED
    assert len(seen_extra_tokens) == 2 and all(t > 0 for t in seen_extra_tokens)

    result_chunks = [ev for ev in sub_events if isinstance(ev, ToolCallResultChunk)]
    assert len(result_chunks) == 2
    expected_sub_hint = build_final_round_hint(2)
    assert result_chunks[0].result == "res:a"
    assert result_chunks[1].result == f"res:b\n\n{expected_sub_hint}"

    # 最后一轮发送给模型的 payload 包含提示，但 run() 退出后持久化 context 已自动剥离提示避免污染后续轮次
    sent_tools_in_last_req = [m for m in sub_payloads[1]["messages"] if m.get("role") == "tool"]
    assert sent_tools_in_last_req[1]["content"] == f"res:b\n\n{expected_sub_hint}"
    persisted_tools = [m for m in sub_ctx.to_openai_list() if m.get("role") == "tool"]
    assert persisted_tools[1]["content"] == "res:b"


