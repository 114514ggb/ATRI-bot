"""软抢占在轮次边界退出，且工具结果完整移交给下一轮"""

import asyncio

import pytest

from atribot.LLMchat.turn_manager import (
    ChatTurnManager,
    TurnHandle,
    TurnPhase,
    TurnPreempted,
)


class _Log:
    def getChild(self, _name):
        return self

    def info(self, *a, **k):
        pass

    warning = error = debug = exception = info


@pytest.mark.asyncio
async def test_waiter_released_when_task_cancelled_before_body_runs():
    """任务在执行体启动前被取消时，等待方不能被永久挂住"""
    manager = ChatTurnManager(_Log(), grace_seconds=0.01)

    async def stubborn(handle: TurnHandle) -> None:
        await asyncio.sleep(10)

    handle = await manager.submit("user:1", stubborn)
    handle.task.cancel()
    await manager.wait_idle(handle, timeout=1)
    assert handle.done is not None and handle.done.done()


@pytest.mark.asyncio
async def test_preempt_finishes_after_tools_complete():
    """抢占发生在整批工具写入之后：旧轮次仍能把完整消息交出去"""
    manager = ChatTurnManager(_Log(), grace_seconds=1.0)
    tools_done = asyncio.Event()

    async def patient(handle: TurnHandle) -> None:
        handle.add_user_message("帮我算个数")
        handle.phase = TurnPhase.REQUESTING
        #模拟：工具已执行完 → 写回 → 此时才发现被抢占
        await tools_done.wait()
        if handle.preempted:
            raise TurnPreempted(type("R", (), {
                "messages": [
                    {"role": "user", "content": "帮我算个数(原始多模态)"},
                    {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [{"id": "t1", "function": {"name": "run_python_code"}}],
                    },
                    {"role": "tool", "tool_call_id": "t1", "name": "run_python_code",
                     "content": "42"},
                ]
            })())

    await manager.submit("user:9", patient)

    captured: dict[str, list] = {}

    async def next_turn(handle: TurnHandle) -> None:
        captured["messages"] = handle.incremental_messages
        captured["user_message"] = handle.user_message

    submit_task = asyncio.create_task(manager.submit("user:9", next_turn))
    await asyncio.sleep(0)
    tools_done.set()
    second = await submit_task
    await manager.wait_idle(second)

    # 增量上下文原样传递（含本轮原始 user 内容，role="tool" 序列化时剥离 name）
    assert captured["messages"].to_history_dicts() == [
        {"role": "user", "content": "帮我算个数(原始多模态)"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "t1", "type": "function", "function": {"name": "run_python_code"}}],
        },
        {"role": "tool", "tool_call_id": "t1", "content": "42"},
    ]
    assert captured["messages"][2].name == "run_python_code"
    # 写回文本用累积值
    assert captured["user_message"] == "帮我算个数"
