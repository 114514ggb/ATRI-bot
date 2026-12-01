"""AsyncPostgreSQL 连接池行为单元测试

覆盖：嵌套 ``async with`` 只获取一次连接 / 子任务不误用、不误释放父任务连接 /
低于下限时的补连（看门狗使用的同一逻辑）
"""
import asyncio
import logging
from typing import Any

import pytest

from atribot.core.db.async_postgresql import AsyncPostgreSQL


class FakePool:
    """最小 asyncpg.Pool 替身：记录 acquire/release 并模拟连接下限"""

    def __init__(self, size: int = 2, min_size: int = 2, max_size: int = 8) -> None:
        self._size = size
        self._min = min_size
        self._max = max_size
        self.acquired: list[Any] = []
        self.released: list[Any] = []

    async def acquire(self) -> Any:
        conn = object()
        self.acquired.append(conn)
        # 真实池子里 acquire 会顺手重连掉线的 holder，因此连接数可能上升
        self._size = min(self._max, self._size + 1)
        return conn

    async def release(self, conn: Any) -> None:
        self.released.append(conn)

    def get_size(self) -> int:
        return self._size

    def get_idle_size(self) -> int:
        return self._size

    def get_min_size(self) -> int:
        return self._min

    def get_max_size(self) -> int:
        return self._max

    def get_init_size(self) -> int:
        return self._min

    def is_closing(self) -> bool:
        return False

    async def close(self) -> None:
        self._size = 0

    def terminate(self) -> None:
        self._size = 0


@pytest.fixture
def db() -> AsyncPostgreSQL:
    """绕过容器构造：只关心池状态与日志"""
    inst = object.__new__(AsyncPostgreSQL)
    inst.log = logging.getLogger("atri-test.DB")
    inst._watchdog_task = None
    return inst


async def test_nested_context_acquires_once(db: AsyncPostgreSQL) -> None:
    """同任务内嵌套进入只 acquire 一次，内层退出不得释放外层连接"""
    pool = FakePool(size=1)
    db._pool = pool  # type: ignore[assignment]

    async with db:
        first = db.get_connection()
        async with db:
            assert db.get_connection() is first
        # 内层已退出，但外层仍应持有同一连接
        assert db.get_connection() is first
        assert pool.released == []

    assert pool.acquired == [first]
    assert pool.released == [first]


async def test_child_task_gets_own_connection(db: AsyncPostgreSQL) -> None:
    """子任务继承的是 ContextVar 副本，不能复用更不能替父任务释放连接"""
    pool = FakePool(size=1)
    db._pool = pool  # type: ignore[assignment]

    async with db:
        parent_conn = db.get_connection()

        async def child() -> Any:
            async with db:
                return db.get_connection()

        child_conn = await asyncio.create_task(child())

        assert child_conn is not parent_conn
        assert db.get_connection() is parent_conn

    assert len(pool.acquired) == 2
    assert set(pool.released) == {child_conn, parent_conn}


async def test_ensure_pool_floor_reconnects(db: AsyncPostgreSQL) -> None:
    """池内连接低于下限时补连，达标后不再多余 acquire"""
    pool = FakePool(size=1, min_size=2)
    db._pool = pool  # type: ignore[assignment]

    assert await db._ensure_pool_floor() is True
    assert len(pool.acquired) >= 1
    assert len(pool.released) == len(pool.acquired)
    assert pool.get_size() >= pool.get_min_size()

    before = len(pool.acquired)
    assert await db._ensure_pool_floor() is True
    assert len(pool.acquired) == before, "已达下限不应再 acquire"
