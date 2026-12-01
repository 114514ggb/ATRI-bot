import asyncio
from contextvars import ContextVar
from logging import Logger
from typing import List, Literal, Optional, Tuple, overload

import asyncpg
from asyncpg import Record
from asyncpg.exceptions import (
    CharacterNotInRepertoireError,
    ForeignKeyViolationError,
    UniqueViolationError,
)

from atribot.common_utils.text_sanitize import sanitize_db_params
from atribot.core.atri_config import atriConfig
from atribot.core.db.async_db_basics import AsyncDatabaseBase
from atribot.core.service_container import ServiceBase, container

POOL_MIN_SIZE = 2
"""连接池最小连接数"""

POOL_MAX_SIZE = 8
"""连接池最大连接数"""

POOL_WATCHDOG_INTERVAL = 60.0
"""连接池看门狗巡检间隔(秒)"""

CLOSE_TIMEOUT = 10.0
"""关闭连接池时等待连接归还的上限(秒)，超时强制终止"""

ACQUIRE_TIMEOUT = 5.0
"""预热/补连时单次 acquire 的等待上限(秒)"""


def _db_logger() -> Logger:
    """数据库模块日志器(与 AsyncDatabaseBase.__init__ 指向同一个 atri-bot.DB)"""
    return container.get_by_type(Logger).getChild("DB")


class AsyncPostgreSQL(AsyncDatabaseBase, ServiceBase):
    """PostgreSQL异步数据库实现"""

    _pool: Optional[asyncpg.Pool] = None
    _init_lock = asyncio.Lock()
    _context_conn: ContextVar[Optional[asyncpg.Connection]] = ContextVar('conn', default=None)
    _conn_owner: ContextVar[Optional[asyncio.Task]] = ContextVar('conn_owner', default=None)
    """当前持有连接的任务"""
    _conn_depth: ContextVar[int] = ContextVar('conn_depth', default=0)
    """同一任务内 `async with` 的嵌套深度"""

    def __init__(self):
        super().__init__()
        self._watchdog_task: Optional[asyncio.Task] = None

    @classmethod
    async def factory(cls, config: atriConfig) -> "AsyncPostgreSQL":
        """从配置提取连接参数(库名取自 config.database.database)"""
        return await cls.create(
            host=config.database.host,
            user=config.database.user,
            port=config.database.port,
            password=config.database.password,
            database=config.database.database,
        )
        
    async def cleanup(self) -> None:
        await self._stop_watchdog()
        await self.close_pool()

    async def initialize(self) -> None:
        """连接池就绪后：执行表结构迁移 → 预热到下限 → 启动连接池看门狗"""
        from atribot.core.db.schema_migration import run_migrations

        try:
            await run_migrations(self, log=self.log)
        except Exception as e:
            self.log.warning(f"数据库表结构迁移执行失败(不阻断启动): {e}")

        await self._ensure_pool_floor()
        self.log.info(f"数据库连接池状态：{self._describe_pool()}")
        self._start_watchdog()

    @classmethod
    async def create(
        cls, 
        host: str = "localhost",
        port: int = 5432,
        user: str = "atri",
        password: str = "180710",
        database: str = "atri",
        min_size: int = POOL_MIN_SIZE,
        max_size: int = POOL_MAX_SIZE,
        init_size: Optional[int] = None,
        **kwargs
    ) -> "AsyncPostgreSQL":
        """
        创建并初始化一个 PostgreSQL 连接池(单例模式)

        Args:
            host (str): 数据库主机地址,默认为 "localhost"
            port (int): 数据库端口,默认为 5432
            user (str): 数据库用户名,默认为 "postgres"
            password (str): 数据库密码,默认为空字符串。
            database (str): 数据库名称,默认为 "postgres"
            min_size (int): 连接池最小连接数(下限),默认为 2
            max_size (int): 连接池最大连接数,默认为 8
            init_size (int | None): 创建时预连接的条数,缺省等于 min_size(asyncpg 0.32 起 min_size 只表示下限)
            **kwargs: 其他传递给 `asyncpg.create_pool` 的关键字参数,如 `command_timeout`、`server_settings` 等

        Returns:
            atriAsyncPostgreSQL: 返回当前类的一个实例,后续可通过该实例执行 SQL。

        Raises:
            Exception: 如果连接池创建失败
        """
        
        async with cls._init_lock:
            if cls._pool is None:
                if init_size is None:
                    init_size = min_size
                try:
                    cls._pool = await asyncpg.create_pool(
                        host=host,
                        port=port,
                        user=user,
                        password=password,
                        database=database,
                        min_size=min_size,
                        max_size=max_size,
                        init_size=init_size,
                        **kwargs
                    )
                except Exception as e:
                    raise Exception(f"创建数据库连接池失败: {e}") from e
                pool = cls._pool
                _db_logger().info(
                    f"PostgreSQL连接池已创建(参数 {min_size}-{max_size}，预热 {init_size}；"
                    f"实测连接 {pool.get_size()}/{pool.get_min_size()} 条)"
                )
            return cls()
    
    @classmethod
    async def close_pool(cls) -> None:
        """关闭连接池"""
        pool = cls._pool
        if pool is None:
            return
        cls._pool = None
        try:
            await asyncio.wait_for(pool.close(), timeout=CLOSE_TIMEOUT)
        except Exception as e:
            _db_logger().warning(f"关闭连接池失败({CLOSE_TIMEOUT:.0f}s 内未全部归还)，强制终止: {e}")
            pool.terminate()
    
    async def __aenter__(self):
        """获取连接"""
        if self._pool is None:
            raise RuntimeError("数据库连接池未初始化")
        
        if self._context_conn.get() is not None and self._conn_owner.get() is asyncio.current_task():
            self._conn_depth.set(self._conn_depth.get() + 1)
            return self
        
        conn = await self._pool.acquire()
        self._context_conn.set(conn)
        self._conn_owner.set(asyncio.current_task())
        self._conn_depth.set(1)
        return self
    
    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """释放连接回池"""
        if self._conn_owner.get() is not asyncio.current_task():
            return  # ContextVar 副本来自别的任务，不能替它释放

        depth = self._conn_depth.get() - 1
        if depth > 0:
            self._conn_depth.set(depth)
            return

        conn = self._context_conn.get()
        self._conn_depth.set(0)
        self._context_conn.set(None)
        self._conn_owner.set(None)
        if conn is not None and self._pool is not None:
            await self._pool.release(conn)
    
    def _current_conn(self) -> Optional[asyncpg.Connection]:
        """当前任务在上下文里持有的连接"""
        conn = self._context_conn.get()
        if conn is None:
            return None
        if self._conn_owner.get() is not asyncio.current_task():
            return None
        return conn

    def get_connection(self) -> asyncpg.Connection:
        """获取当前上下文连接"""
        conn = self._current_conn()
        if conn is None:
            raise RuntimeError("未在异步上下文管理器中使用数据库连接")
        return conn


    def _describe_pool(self) -> str:
        """连接池状态摘要(日志与监控共用)"""
        pool = self._pool
        if pool is None:
            return "未创建"
        return ",".join([
            f"连接 {pool.get_size()}",
            f"空闲 {pool.get_idle_size()}",
            f"下限 {pool.get_min_size()}",
            f"上限 {pool.get_max_size()}",
            f"预热 {pool.get_init_size()}",
        ])

    async def _ensure_pool_floor(self) -> bool:
        """确保池内连接数不低于 min_size"""
        pool = self._pool
        if pool is None:
            return False

        min_size = pool.get_min_size()
        if pool.get_size() >= min_size:
            return True

        acquired: List[asyncpg.Connection] = []
        try:
            for _ in range(pool.get_max_size()):
                if pool.get_size() >= min_size:
                    break
                acquired.append(
                    await asyncio.wait_for(pool.acquire(), timeout=ACQUIRE_TIMEOUT)
                )
        except Exception as e:
            self.log.warning(f"连接池补连失败({self._describe_pool()}): {e}")
        finally:
            await asyncio.gather(*(pool.release(conn) for conn in acquired), return_exceptions=True)

        if pool.get_size() >= min_size:
            return True
        self.log.warning(f"连接池仍低于下限：{self._describe_pool()}")
        return False

    def _start_watchdog(self) -> None:
        """启动连接池看门狗(幂等)"""
        if self._watchdog_task is not None and not self._watchdog_task.done():
            return
        self._watchdog_task = asyncio.create_task(
            self._pool_watchdog(), name="AsyncPostgreSQL.pool_watchdog"
        )

    async def _stop_watchdog(self) -> None:
        """取消连接池看门狗"""
        task, self._watchdog_task = self._watchdog_task, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _pool_watchdog(self) -> None:
        """定期巡检：连接数低于下限时补连"""
        while True:
            await asyncio.sleep(POOL_WATCHDOG_INTERVAL)
            pool = self._pool
            if pool is None or pool.is_closing():
                return
            if pool.get_size() >= pool.get_min_size():
                continue
            self.log.warning(f"连接池低于下限：{self._describe_pool()}，开始补连")
            await self._ensure_pool_floor()

    @overload
    async def _execute_with_pool(
        self,
        query: str,
        params: Optional[Tuple],
        fetch_type: Literal["one"]
    ) -> Optional[Record]: ...

    @overload
    async def _execute_with_pool(
        self,
        query: str,
        params: Optional[Tuple],
        fetch_type: Literal["all"]
    ) -> tuple[Record]: ...

    @overload
    async def _execute_with_pool(
        self,
        query: str,
        params: Optional[Tuple],
        fetch_type: None
    ) -> None: ...

    async def _execute_with_pool(
        self,
        query: str,
        params: Tuple = None,
        fetch_type: Literal["one","all"] | None = None
    ) -> tuple[Record] | Record | None:
        """优先复用上下文连接，没有则临时从池里借一条"""
        conn = self._current_conn()
        if conn is not None:
            return await self._guarded(conn, query, params or (), fetch_type)
        async with self._pool.acquire() as conn:
            return await self._guarded(conn, query, params or (), fetch_type)

    async def _dispatch_execute(
        self,
        conn: asyncpg.Connection,
        query: str,
        args: Tuple,
        fetch_type: Literal["one", "all"] | None,
    ) -> tuple[Record] | Record | None:
        """按 fetch_type 将单条语句分发到 fetchrow / fetch / execute"""
        if fetch_type == "one":
            return await conn.fetchrow(query, *args)
        if fetch_type == "all":
            return await conn.fetch(query, *args)
        await conn.execute(query, *args)
        return None

    async def _execute_with_retry(
        self,
        conn: asyncpg.Connection,
        query: str,
        args: Tuple,
        fetch_type: Literal["one", "all"] | None,
    ) -> tuple[Record] | Record | None:
        """执行单条语句；仅当因非法字符编码错误失败时，清洗参数后重试一次"""
        try:
            return await self._dispatch_execute(conn, query, args, fetch_type)
        except CharacterNotInRepertoireError as e:
            cleaned_args, removed = sanitize_db_params(args)
            if removed == 0:
                raise
            self.log.warning(
                f"检测到非法字符导致执行失败，已清洗 {removed} 个字符并重试: {query[:200]}"
            )
            self.log.debug(f"清洗后参数: {cleaned_args} (原始错误: {e})")
            return await self._dispatch_execute(conn, query, cleaned_args, fetch_type)

    async def _executemany_with_retry(
        self,
        conn: asyncpg.Connection,
        query: str,
        args_list: List[Tuple],
    ) -> None:
        """批量执行；仅当因非法字符编码错误失败时，清洗全部参数后重试一次"""
        try:
            await conn.executemany(query, args_list)
        except CharacterNotInRepertoireError as e:
            cleaned_list, removed = sanitize_db_params(args_list)
            if removed == 0:
                raise
            self.log.warning(
                f"检测到非法字符导致批量执行失败，已清洗 {removed} 个字符并重试: {query[:200]}"
            )
            self.log.debug(f"清洗后参数: {cleaned_list} (原始错误: {e})")
            await conn.executemany(query, cleaned_list)

    async def _guarded(
        self,
        conn: Optional[asyncpg.Connection],
        query: str,
        params: Tuple,
        fetch_type: Literal["one", "all"] | None,
    ) -> tuple[Record] | Record | None:
        """执行单条语句并统一记录错误"""
        try:
            return await self._execute_with_retry(conn, query, params, fetch_type)
        except (UniqueViolationError, ForeignKeyViolationError) as e:
            self.log.error(f"数据库约束冲突: {e}")
            raise
        except Exception as e:
            self.log.error(f"SQL执行错误: {e}, 查询: {query}, 参数: {params}")
            raise

    async def _guarded_many(
        self,
        conn: Optional[asyncpg.Connection],
        query: str,
        args_list: List[Tuple],
    ) -> None:
        """批量执行并统一记录错误"""
        try:
            await self._executemany_with_retry(conn, query, args_list)
        except (UniqueViolationError, ForeignKeyViolationError) as e:
            self.log.error(f"数据库约束冲突: {e}")
            raise
        except Exception as e:
            self.log.error(f"SQL executemany 错误: {e}, 查询: {query}")
            raise

    @overload
    async def execute_with_pool(
        self,
        query: str,
        params: Optional[Tuple],
        fetch_type: Literal["one"]
    ) -> Optional[Record]: ...

    @overload
    async def execute_with_pool(
        self,
        query: str,
        params: Optional[Tuple],
        fetch_type: Literal["all"]
    ) -> tuple[Record]: ...

    @overload
    async def execute_with_pool(
        self,
        query: str,
        params: Optional[Tuple],
        fetch_type: None
    ) -> None: ...

    async def execute_with_pool(
        self,
        query: str,
        params: Optional[Tuple] = None,
        fetch_type: Literal["one","all"] | None = None
    ) -> tuple[Record] | Record | None:
        return await self._guarded(self._current_conn(), query, params or (), fetch_type)

    async def executemany_with_pool(
        self,
        query: str,
        args_list: List[Tuple]
    ) -> None:
        """
        批量执行同一条 SQL,需要提前获取浮标
        Args:
            query: 含有占位符的 SQL,例如
                INSERT INTO atri_memory (group_id,user_id,event_time,event,event_vector)
                VALUES ($1,$2,$3,$4,$5)
            args_list: 每条记录对应的参数元组
        """
        await self._guarded_many(self._current_conn(), query, args_list)
    
    
    async def execute_SQL(self, sql: str, argument: Tuple = None) -> list[Record]:
        """执行SQL语句,返回所有结果行"""
        return await self._execute_with_pool(sql, argument, fetch_type="all")

    async def get_user(self, user_id: int) -> Optional[Record]:
        """查询单个用户"""
        return await self._execute_with_pool(
            "SELECT * FROM users WHERE user_id = $1",
            (user_id,),
            fetch_type="one"
        )

    async def get_group(self, group_id: int) -> Optional[Record]:
        """查询单个群组"""
        return await self._execute_with_pool(
            "SELECT * FROM user_group WHERE group_id = $1",
            (group_id,),
            fetch_type="one"
        )

    async def get_all_group(self) -> list[Record]:
        """查询所有群组"""
        return await self._execute_with_pool(
            "SELECT * FROM user_group",
            fetch_type="all"
        )

    async def get_messages_by_user(self, user_id: int, limit: int = 50) -> list[Record]:
        """查询用户最近消息"""
        return await self._execute_with_pool(
            """SELECT * FROM message
            WHERE user_id = $1
            ORDER BY time DESC
            LIMIT $2""",
            (user_id, limit),
            fetch_type="all"
        )

    async def get_messages_by_group(self, group_id: int, limit: int = 50) -> list[Record]:
        """查询群组最近消息"""
        return await self._execute_with_pool(
            """SELECT * FROM message
            WHERE group_id = $1
            ORDER BY time DESC
            LIMIT $2""",
            (group_id, limit),
            fetch_type="all"
        )

    async def add_user(self, user_id: int, nickname: str) -> bool:
        """添加用户"""
        await self._execute_with_pool(
            """
            INSERT INTO users (user_id, nickname) 
            VALUES ($1, $2)
            ON CONFLICT (user_id) DO UPDATE SET 
                nickname = EXCLUDED.nickname,
                last_updated = CURRENT_TIMESTAMP
            """,
            (user_id, nickname)
        )
        return True
    
    async def add_group(self, group_id: int, group_name: str) -> bool:
        """添加群组"""
        await self._execute_with_pool(
            """
            INSERT INTO user_group (group_id, group_name) 
            VALUES ($1, $2)
            ON CONFLICT (group_id) DO UPDATE SET 
                group_name = EXCLUDED.group_name
            """,
            (group_id, group_name)
        )
        return True
        
    async def add_message(
        self, 
        message_id: int, 
        user_id: int, 
        group_id: int,
        timestamp: int, 
        content: str
    ) -> bool:
        """添加消息"""
        await self._execute_with_pool(
            """INSERT INTO message 
            (message_id, user_id, group_id, time, message_content)
            VALUES ($1, $2, $3, $4, $5)""",
            (message_id, user_id, group_id, timestamp, content)
        )
        return True

    async def execute_transaction(self, queries: List[Tuple[str, Tuple]]) -> bool:
        """执行事务"""
        conn = self.get_connection()
        async with conn.transaction():
            try:
                for query, params in queries:
                    if params:
                        await conn.execute(query, *params)
                    else:
                        await conn.execute(query)
                return True
            except Exception as e:
                self.log.error(f"事务执行失败: {e}")
                return False
            