"""测试通用辅助函数（非夹具）"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any


async def wait_until(
    predicate: Callable[[], Any],
    *,
    timeout: float = 5.0,
    interval: float = 0.02,
    message: str = "",
) -> None:
    """轮询等待 ``predicate()`` 返回真值

    用于等待异步链路（队列消费、DB 写入）跑完，避免用例里写死 ``sleep``。

    Args:
        predicate: 同步判定函数
        timeout: 超时秒数
        interval: 轮询间隔秒数
        message: 超时时的断言信息

    Raises:
        AssertionError: 超时仍未满足
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return
        await asyncio.sleep(interval)
    if not predicate():
        raise AssertionError(message or f"等待超时({timeout}s)")


async def wait_for_coro(
    factory: Callable[[], Awaitable[bool]],
    *,
    timeout: float = 5.0,
    interval: float = 0.02,
    message: str = "",
) -> None:
    """轮询等待异步判定函数返回真值

    Args:
        factory: 返回 awaitable[bool] 的函数
        timeout: 超时秒数
        interval: 轮询间隔秒数
        message: 超时时的断言信息

    Raises:
        AssertionError: 超时仍未满足
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if await factory():
            return
        await asyncio.sleep(interval)
    if not await factory():
        raise AssertionError(message or f"等待超时({timeout}s)")
