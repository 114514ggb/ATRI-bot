"""IncrementContext 状态机单元测试"""
import asyncio
from typing import Any

import pytest

from atribot.LLMchat.increment_context import (
    IncrementContext,
    Notification,
)
from atribot.LLMchat.LLM_supervisor import (
    GenerationRequestSimplify,
    GenerationResponse,
)


def _notification(text: str, *, commit: bool = True, kind: str = "user") -> Notification:
    return Notification(
        kind=kind,  # type: ignore[arg-type]
        model_message={"role": "user", "content": text},
        commit_message={"role": "user", "content": f"stored:{text}"} if commit else None,
        interrupt=kind == "user",
    )


class FakeRunner:
    """可阻塞的假 runner"""

    def __init__(
        self,
        *,
        blocked: bool = False,
        fail: bool = False,
        add_assistant: bool = True,
    ) -> None:
        self.blocked = blocked
        self.fail = fail
        self.add_assistant = add_assistant
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        if not blocked:
            self.release.set()

        self.requests: list[list[dict[str, Any]]] = []
        self.commits = 0
        self.committed: list[list[dict[str, Any]]] = []
        self.finalized = 0
        self.errors: list[BaseException] = []
        self.cancelled = 0

    async def build_request(self, context: IncrementContext) -> GenerationRequestSimplify:
        return GenerationRequestSimplify(
            model="fake",
            messages=[],
            increment_messages=context.model_messages,
        )

    async def execute(self, request: GenerationRequestSimplify) -> GenerationResponse:
        self.requests.append(list(request.increment_messages or []))
        self.started.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        if self.fail:
            raise RuntimeError("boom")
        if self.add_assistant:
            # 模拟 LLMCoordinator 写入共享 history
            request.increment_messages.append({"role": "assistant", "content": "ok"})
        return GenerationResponse(
            model="fake",
            messages=request.increment_messages or [],
            reply_text=["ok"],
            metadata={"total_tokens": 3},
        )

    async def commit(self, context: IncrementContext) -> None:
        self.commits += 1
        self.committed.append(list(context.build_commit_messages()))

    async def finalize(
        self, context: IncrementContext, response: GenerationResponse
    ) -> None:
        self.finalized += 1

    async def on_error(self, context: IncrementContext, error: BaseException) -> None:
        self.errors.append(error)


async def wait_idle(context: IncrementContext, timeout: float = 2.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if context.is_idle:
            return
        await asyncio.sleep(0.005)
    raise AssertionError(f"context 未在 {timeout}s 内空闲: state={context.state}")


async def test_submit_idle_creates_single_run_and_commits() -> None:
    context = IncrementContext()
    runner = FakeRunner()

    await context.submit(_notification("A"), runner)
    await wait_idle(context)

    assert len(runner.requests) == 1
    assert runner.commits == 1
    assert runner.finalized == 1
    assert context.model_messages == []
    assert context.commit_messages == []
    assert context.state == "idle"


async def test_submit_while_running_cancels_and_reuses_history() -> None:
    context = IncrementContext()
    first = FakeRunner(blocked=True)
    second = FakeRunner()

    await context.submit(_notification("A"), first)
    await first.started.wait()

    await context.submit(_notification("B"), second)
    await wait_idle(context)

    assert first.cancelled == 1
    assert len(second.requests) == 1
    assert [m["content"] for m in second.requests[0]] == ["A", "B"]
    assert second.commits == 1
    # 取消的旧 run 不能提交；新 run 一次提交 A/B
    assert first.commits == 0
    stored_users = [m["content"] for m in second.committed[0] if m["role"] == "user"]
    assert stored_users == ["stored:A", "stored:B"]


async def test_stale_generation_cannot_commit() -> None:
    context = IncrementContext()
    runner = FakeRunner(blocked=True)

    await context.submit(_notification("A"), runner)
    await runner.started.wait()

    # 模拟另一个输入推进代际（不取消 task），旧 run 恢复后必须放弃提交
    context.generation += 1
    runner.release.set()
    await wait_idle(context)

    assert runner.commits == 0
    assert context.model_messages, "旧 run 未提交时不能清空上下文"


async def test_notify_while_running_does_not_cancel_and_drains() -> None:
    context = IncrementContext()
    runner = FakeRunner(blocked=True)

    await context.submit(_notification("A"), runner)
    await runner.started.wait()

    internal = _notification("shell-done", kind="shell")
    await context.notify(internal, runner)

    assert len(runner.requests) == 1, "通知不应触发新的请求"
    assert len(context.pending) == 1
    assert runner.cancelled == 0

    assert await context.drain_notifications() is True
    assert [m["content"] for m in context.model_messages] == ["A", "shell-done"]

    runner.release.set()
    await wait_idle(context)
    assert runner.commits == 1


async def test_notify_idle_debounces_and_merges() -> None:
    context = IncrementContext(notify_debounce_seconds=0.02)
    runner = FakeRunner()

    await context.notify(_notification("n1", kind="internal"), runner)
    await context.notify(_notification("n2", kind="internal"), runner)
    await wait_idle(context)

    assert len(runner.requests) == 1, "多个通知应合并为一次 run"
    assert [m["content"] for m in runner.requests[0]] == ["n1", "n2"]
    assert runner.commits == 1


async def test_duplicate_notification_id_is_drained_once() -> None:
    context = IncrementContext()
    notification = _notification("once", kind="shell")

    assert await context.drain_notifications() is False
    # 直接放入两次相同 id 的副本，模拟重复投递
    async with context.lock:
        context.pending.append(notification)
        context.pending.append(notification)

    assert await context.drain_notifications() is True
    assert [m["content"] for m in context.model_messages] == ["once"]


async def test_error_returns_to_idle_and_allows_next_submit() -> None:
    context = IncrementContext()
    failing = FakeRunner(fail=True)

    await context.submit(_notification("A"), failing)
    await wait_idle(context)
    assert failing.errors
    assert context.state == "idle"

    healthy = FakeRunner()
    await context.submit(_notification("B"), healthy)
    await wait_idle(context)
    assert healthy.commits == 1


async def test_shutdown_cancels_tasks() -> None:
    context = IncrementContext()
    runner = FakeRunner(blocked=True)

    await context.submit(_notification("A"), runner)
    await runner.started.wait()

    await context.shutdown()
    assert context.state == "closed"
    assert runner.cancelled == 1


async def test_notification_without_commit_is_not_written_back() -> None:
    context = IncrementContext(notify_debounce_seconds=0.01)
    runner = FakeRunner()

    await context.notify(_notification("silent", commit=False, kind="shell"), runner)
    await wait_idle(context)

    assert runner.commits == 1
    assert all(m["role"] != "user" for m in runner.committed[0])


@pytest.mark.asyncio
async def test_submit_after_close_is_ignored() -> None:
    context = IncrementContext()
    await context.shutdown()

    runner = FakeRunner()
    await context.submit(_notification("A"), runner)

    assert context.model_messages == []
    assert runner.requests == []
