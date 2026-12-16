"""数据库性能基准脚本（手动运行，pytest 不会收集）

跑法（必须从项目根目录用模块方式启动）::

    uv run python -m tests.perf.db_bench --dry-run
    uv run python -m tests.perf.db_bench
    uv run python -m tests.perf.db_bench --include-memory

脚本在 ``assets/config.json`` 指向的 PostgreSQL 上做三件事：

1. 连通性检查：服务器版本、扩展、关键 GUC、表结构/迁移状态
2. 新建一次性库 ``atri_bench_<时间戳>``，按 ``docker/db/info.sql`` 建完整 schema，
   灌测试数据后跑基础读写 / 并发连接池基准，跑完 ``DROP DATABASE``（``--keep`` 可保留）
3. 对现有库（``config.database.database``）做**只读** A/B 对比

``--include-memory`` 会使用配置里的向量模型
（``config.model.RAG.use_embedding_model``）生成真实 1024 维向量，额外测
embedding 延迟、HNSW 向量检索、pgroonga 全文检索与 ``hybrid_recall`` 端到端。

注意：
- 本脚本不是 ``test_*.py``，不进 CI，避免计时抖动与环境依赖拖慢流水线。
- ``AsyncPostgreSQL._pool`` 是类级单例，脚本切库前必须 ``close_pool()``。
- 现有库默认只读，不做任何写入；``--write-existing`` 未实现（预留）。
"""
import argparse
import asyncio
import atexit
import contextlib
import json
import logging
import math
import os
import platform
import random
import re
import statistics
import sys
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import asyncpg

from atribot.core.atri_config import atriConfig
from atribot.core.db.async_postgresql import AsyncPostgreSQL
from atribot.core.db.schema_migration import run_migrations
from atribot.core.service_container import container

BENCH_DB_PREFIX = "atri_bench_"
"""一次性基准库名前缀（也是清理时的安全白名单）"""

ADMIN_DB = "postgres"
"""建库/删库时连接的维护库"""

EXPECTED_TABLES = (
    "user_group",
    "users",
    "user_info",
    "permissions",
    "message",
    "atri_memory",
    "chat_context",
    "token_statistics",
)
"""schema 应包含的业务表"""

GUC_KEYS = (
    "server_version",
    "shared_buffers",
    "work_mem",
    "maintenance_work_mem",
    "effective_cache_size",
    "random_page_cost",
    "synchronous_commit",
    "max_connections",
    "max_parallel_workers_per_gather",
    "jit",
)
"""对比性能时最值得记录的服务器参数"""

DEFAULT_QUERY_TEXTS = (
    "海边的旅行记忆",
    "深夜聊天的内容",
    "游戏开黑的经历",
    "学习计划的安排",
    "机器人维护记录",
    "用户偏好和习惯",
    "群聊里讨论的话题",
    "过去的情绪变化",
)
"""记忆检索基准使用的查询文本（与灌入的记忆内容共享关键词）"""

MEMORY_TOPICS = (
    "海边旅行",
    "深夜聊天",
    "游戏开黑",
    "学习计划",
    "机器人维护",
    "用户偏好",
    "群聊话题",
    "情绪变化",
)

MEMORY_TEMPLATES = (
    "关于{topic}的记忆：第{n}次提到这件事，我们一起聊了很多细节。",
    "用户提起{topic}时情绪明显变好，这次对话持续了很久。",
    "群友围绕{topic}展开了讨论，最后达成了一个共同的看法。",
    "{topic}相关的知识条目：需要记录下来以便之后检索。",
)

WORSE_IF_HIGHER_KEYS = frozenset(
    {
        "mean_ms",
        "p50_ms",
        "p95_ms",
        "p99_ms",
        "max_ms",
        "errors",
        "seconds",
        "seed_seconds",
    }
)
"""数值越大越差的指标"""

BETTER_IF_HIGHER_KEYS = frozenset({"per_s", "qps", "row_estimate", "size_bytes"})
"""数值越大越好的指标"""

NEUTRAL_KEYS = frozenset({"count", "concurrency", "queries", "rows", "seeded_memories"})


class BenchSetupError(RuntimeError):
    """环境/参数问题，脚本无法继续（退出码 3）"""


@dataclass(slots=True)
class LatencyStats:
    """延迟统计（毫秒）"""

    p50: float
    p95: float
    p99: float
    mean: float
    max: float


@dataclass(slots=True)
class OpStats:
    """单个操作的测量结果"""

    count: int
    mean_ms: float
    p50_ms: float
    p95_ms: float
    p99_ms: float
    max_ms: float
    per_s: float | None = None
    error: str | None = None


def _percentile(values: Sequence[float], fraction: float) -> float:
    """线性插值分位数（values 为空时返回 0）"""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * fraction
    lower = math.floor(rank)
    upper = math.ceil(rank)
    if lower == upper:
        return ordered[int(rank)]
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (rank - lower)


def _summarize(seconds: Sequence[float]) -> LatencyStats:
    """把秒级延迟列表汇总成毫秒统计"""
    if not seconds:
        return LatencyStats(p50=0.0, p95=0.0, p99=0.0, mean=0.0, max=0.0)
    millis = [value * 1000.0 for value in seconds]
    return LatencyStats(
        p50=_percentile(millis, 0.50),
        p95=_percentile(millis, 0.95),
        p99=_percentile(millis, 0.99),
        mean=statistics.fmean(millis),
        max=max(millis),
    )


async def _time_calls(
    func: Callable[[], Awaitable[Any]],
    iterations: int,
    warmup: int,
    *,
    per_s: float | None = None,
    count: int | None = None,
) -> OpStats:
    """重复调用 func 并统计延迟

    Args:
        func: 零参协程函数
        iterations: 计时次数
        warmup: 计时前的预热次数（不计入统计）
        per_s: 吞吐（次/秒或行/秒），为 None 时不输出
        count: 统计口径的条数，缺省等于 iterations
    """
    for _ in range(max(0, warmup)):
        await func()
    latencies: list[float] = []
    for _ in range(max(1, iterations)):
        started = time.perf_counter()
        await func()
        latencies.append(time.perf_counter() - started)
    stats = _summarize(latencies)
    return OpStats(
        count=count if count is not None else iterations,
        mean_ms=stats.mean,
        p50_ms=stats.p50,
        p95_ms=stats.p95,
        p99_ms=stats.p99,
        max_ms=stats.max,
        per_s=per_s,
    )


def _configure_logging(level_name: str) -> None:
    """抑制 atri-bot 日志噪声，避免日志 I/O 干扰计时"""
    level = getattr(logging, str(level_name).upper(), logging.WARNING)
    logging.getLogger("atri-bot").setLevel(level)


def _ensure_console_encoding() -> None:
    """让 Windows 控制台与 Python 的输出编码保持一致（同 message_backlog_bench）"""
    if sys.platform != "win32" or not sys.stdout.isatty():
        return
    if (sys.stdout.encoding or "").lower().replace("-", "") not in {"utf8", "utf_8"}:
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        previous_cp = int(kernel32.GetConsoleOutputCP())
        if not kernel32.SetConsoleOutputCP(65001):
            return

        def _restore() -> None:
            with contextlib.suppress(Exception):
                sys.stdout.flush()
                sys.stderr.flush()
            with contextlib.suppress(Exception):
                kernel32.SetConsoleOutputCP(previous_cp)

        atexit.register(_restore)
    except Exception:
        pass


def _register_service(name: str, service: Any) -> None:
    """覆盖式注册容器服务（避免同名覆盖警告）"""
    if container.exists(name):
        container.unregister(name)
    container.register(name, service)


def _track_supplier(args: argparse.Namespace, supplier: Any) -> None:
    """记录 LLMSupplier，脚本退出时统一关闭其 aiohttp 会话"""
    suppliers = getattr(args, "_suppliers", None)
    if suppliers is None:
        suppliers = []
        setattr(args, "_suppliers", suppliers)
    suppliers.append(supplier)


async def _close_suppliers(args: argparse.Namespace) -> None:
    """关闭本次基准创建的所有供应商连接"""
    for supplier in getattr(args, "_suppliers", []):
        with contextlib.suppress(Exception):
            await supplier.cleanup()
    setattr(args, "_suppliers", [])


def _connection_params(config: atriConfig, args: argparse.Namespace) -> dict[str, Any]:
    """合并配置与命令行覆盖项，得到服务器连接参数"""
    return {
        "host": args.host or config.database.host,
        "port": args.port or config.database.port,
        "user": args.user or config.database.user,
        "password": args.password or config.database.password,
        "database": args.source_database or config.database.database,
    }


def _validate_bench_name(name: str, allow_any: bool) -> str:
    """校验一次性库名，避免误删配置库"""
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", name):
        raise BenchSetupError(f"库名不合法（仅允许小写字母/数字/下划线）: {name!r}")
    if not allow_any and not name.startswith(BENCH_DB_PREFIX):
        raise BenchSetupError(
            f"出于安全考虑，库名必须以 {BENCH_DB_PREFIX!r} 开头（或用 --allow-any-name 覆盖）: {name!r}"
        )
    return name


def _new_bench_name() -> str:
    """生成默认的一次性库名"""
    return f"{BENCH_DB_PREFIX}{time.strftime('%Y%m%d_%H%M%S')}"


def _random_vector(dimensions: int = 1024) -> list[float]:
    """生成单位长度的随机向量（embedding 不可用时的降级替代）"""
    vec = [random.uniform(-1.0, 1.0) for _ in range(dimensions)]
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


async def _server_info(conn: asyncpg.Connection) -> dict[str, Any]:
    """读取服务器版本与数据库列表"""
    version = await conn.fetchval("SHOW server_version")
    full_version = await conn.fetchval("SELECT version()")
    databases = await conn.fetch(
        "SELECT datname, pg_size_pretty(pg_database_size(datname)) AS size "
        "FROM pg_database WHERE datistemplate = false ORDER BY pg_database_size(datname) DESC"
    )
    return {
        "server_version": version,
        "version_string": full_version,
        "databases": [
            {"name": row["datname"], "size": row["size"]} for row in databases
        ],
    }


async def _extension_versions(conn: asyncpg.Connection) -> dict[str, str]:
    """当前库已安装扩展及版本"""
    rows = await conn.fetch("SELECT extname, extversion FROM pg_extension ORDER BY extname")
    return {row["extname"]: row["extversion"] for row in rows}


async def _available_extensions(conn: asyncpg.Connection) -> dict[str, str | None]:
    """服务器上可安装的扩展及默认版本"""
    rows = await conn.fetch(
        "SELECT name, default_version FROM pg_available_extensions "
        "WHERE name IN ('vector', 'pgroonga')"
    )
    return {row["name"]: row["default_version"] for row in rows}


async def _guc_snapshot(conn: asyncpg.Connection) -> dict[str, str]:
    """读取关键服务器参数（不存在的参数跳过）"""
    values: dict[str, str] = {}
    for key in GUC_KEYS:
        value = await conn.fetchval("SELECT current_setting($1, true)", key)
        if value is not None:
            values[key] = str(value)
    ef_search = await conn.fetchval("SELECT current_setting('hnsw.ef_search', true)")
    if ef_search is not None:
        values["hnsw.ef_search"] = str(ef_search)
    return values


async def _table_names(conn: asyncpg.Connection) -> list[str]:
    """public schema 下的普通表"""
    rows = await conn.fetch(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"
    )
    return [row["tablename"] for row in rows]


async def _table_estimates(conn: asyncpg.Connection) -> dict[str, int]:
    """各表近似行数（pg_class.reltuples，避免全表 COUNT）"""
    rows = await conn.fetch(
        "SELECT relname, GREATEST(reltuples, 0)::bigint AS rows FROM pg_class "
        "WHERE relkind = 'r' AND relnamespace = 'public'::regnamespace ORDER BY relname"
    )
    return {row["relname"]: int(row["rows"]) for row in rows}


async def _index_sizes(conn: asyncpg.Connection) -> list[dict[str, Any]]:
    """public schema 索引体积（降序）"""
    rows = await conn.fetch(
        "SELECT relname, pg_relation_size(oid) AS size_bytes, "
        "pg_size_pretty(pg_relation_size(oid)) AS size "
        "FROM pg_class WHERE relkind = 'i' AND relnamespace = 'public'::regnamespace "
        "ORDER BY pg_relation_size(oid) DESC LIMIT 15"
    )
    return [
        {"name": row["relname"], "bytes": int(row["size_bytes"]), "size": row["size"]}
        for row in rows
    ]


def _split_sql_statements(text: str) -> list[str]:
    """按顶层分号切分 SQL 语句（识别单引号与 $tag$ 块）"""
    statements: list[str] = []
    buffer: list[str] = []
    index = 0
    length = len(text)
    in_single = False
    dollar_tag: str | None = None

    while index < length:
        char = text[index]

        if dollar_tag is not None:
            if text.startswith(dollar_tag, index):
                buffer.append(dollar_tag)
                index += len(dollar_tag)
                dollar_tag = None
                continue
            buffer.append(char)
            index += 1
            continue

        if in_single:
            buffer.append(char)
            if char == "'":
                if index + 1 < length and text[index + 1] == "'":
                    buffer.append("'")
                    index += 2
                    continue
                in_single = False
            index += 1
            continue

        if char == "'":
            in_single = True
            buffer.append(char)
            index += 1
            continue

        if char == "$":
            match = re.match(r"\$[A-Za-z_0-9]*\$", text[index:])
            if match:
                dollar_tag = match.group(0)
                buffer.append(dollar_tag)
                index += len(dollar_tag)
                continue

        if char == ";":
            statement = "".join(buffer).strip()
            if statement:
                statements.append(statement)
            buffer = []
            index += 1
            continue

        buffer.append(char)
        index += 1

    tail = "".join(buffer).strip()
    if tail:
        statements.append(tail)
    return statements


def _quote_ident(name: str) -> str:
    """SQL 标识符加双引号（调用前已通过白名单校验）"""
    return '"' + name.replace('"', '""') + '"'


def _build_schema_statements(
    sql_text: str,
    database: str,
    pgroonga_available: bool,
) -> list[str]:
    """把 ``docker/db/info.sql`` 转换成可在目标库执行的语句列表

    过滤：psql 元命令、建库/建用户/授权（目标库已由脚本创建）、
    服务器不支持的扩展相关语句；并把 ``ALTER DATABASE atri`` 改写为目标库。
    """
    lines = [line for line in sql_text.splitlines() if not line.lstrip().startswith("\\")]
    statements = _split_sql_statements("\n".join(lines))

    kept: list[str] = []
    for statement in statements:
        upper = statement.upper()
        words = upper.split(None, 3)
        head = words[:2]

        if head in (["DROP", "DATABASE"], ["DROP", "USER"], ["CREATE", "DATABASE"], ["CREATE", "USER"]):
            continue
        if upper.startswith("GRANT ALL ON SCHEMA"):
            continue
        if "CREATE EXTENSION" in upper and "VECTOR" in upper:
            continue  # 扩展由调用方统一创建并检查版本
        if "CREATE EXTENSION" in upper and "PGROONGA" in upper:
            continue
        if not pgroonga_available and "USING PGROONGA" in upper:
            continue

        statement = re.sub(
            r"(?i)ALTER\s+DATABASE\s+atri\b",
            f"ALTER DATABASE {_quote_ident(database)}",
            statement,
        )
        kept.append(statement)
    return kept


async def _apply_statements(conn: asyncpg.Connection, statements: Sequence[str]) -> None:
    """逐条执行 DDL，失败时给出语句片段便于定位"""
    for statement in statements:
        try:
            await conn.execute(statement)
        except Exception as exc:
            snippet = " ".join(statement.split())[:160]
            raise BenchSetupError(f"执行 SQL 失败: {snippet} -> {exc}") from exc


async def _create_database(admin: asyncpg.Connection, name: str, *, reuse: bool) -> None:
    """创建一次性库（已存在时按 --reuse 决定跳过或报错）"""
    exists = await admin.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", name)
    if exists:
        if not reuse:
            raise BenchSetupError(
                f"数据库 {name!r} 已存在；请先 DROP DATABASE 或加 --reuse 复用"
            )
        print(f"[提示] 复用已存在的库: {name}")
        return
    await admin.execute(f"CREATE DATABASE {_quote_ident(name)}")
    print(f"[提示] 已创建一次性库: {name}")


async def _drop_database(admin: asyncpg.Connection, name: str) -> None:
    """强制断开连接后删除一次性库"""
    await admin.execute(
        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
        "WHERE datname = $1 AND pid <> pg_backend_pid()",
        name,
    )
    await admin.execute(f"DROP DATABASE IF EXISTS {_quote_ident(name)}")
    print(f"[提示] 已删除一次性库: {name}")


async def _connect(params: dict[str, Any], *, database: str) -> asyncpg.Connection:
    """建立单条 asyncpg 连接"""
    return await asyncpg.connect(
        host=params["host"],
        port=params["port"],
        user=params["user"],
        password=params["password"],
        database=database,
        timeout=10.0,
    )


def _seed_reference_rows(
    users: int,
    groups: int,
    *,
    user_base: int = 5_000_000,
    group_base: int = 1_000_000,
) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    """生成 users / user_group 的种子行"""
    user_rows = [(user_base + index, f"bench-user-{index}") for index in range(users)]
    group_rows = [(group_base + index, f"bench-group-{index}") for index in range(groups)]
    return user_rows, group_rows


def _seed_message_rows(
    total: int,
    user_rows: Sequence[tuple[int, str]],
    group_rows: Sequence[tuple[int, str]],
) -> list[tuple[int, int, int, int, str]]:
    """生成 message 种子行（message_id/user_id/group_id/time/content）"""
    now = int(time.time())
    rows: list[tuple[int, int, int, int, str]] = []
    for index in range(total):
        user_id = user_rows[index % len(user_rows)][0]
        group_id = group_rows[index % len(group_rows)][0]
        rows.append(
            (
                10_000_000 + index,
                user_id,
                group_id,
                now - index * 10,
                f"基准消息内容 {index} 关于第 {index % 97} 个话题的讨论",
            )
        )
    return rows


def _seed_memory_texts(total: int) -> list[str]:
    """生成记忆文本（带关键词，便于 pgroonga 命中）"""
    texts: list[str] = []
    for index in range(total):
        topic = MEMORY_TOPICS[index % len(MEMORY_TOPICS)]
        template = MEMORY_TEMPLATES[index % len(MEMORY_TEMPLATES)]
        texts.append(template.format(topic=topic, n=index))
    return texts


def _memory_rows(
    texts: Sequence[str],
    vectors: Sequence[list[float] | None],
    user_rows: Sequence[tuple[int, str]],
    group_rows: Sequence[tuple[int, str]],
) -> list[tuple[int, int, int, str, str, str, int, int]]:
    """生成 atri_memory 插入行（user/group/事件时间/文本/向量/分类/质量）"""
    now = int(time.time())
    categories = ("fact", "preference", "experience", "emotion", "group_topic", "knowledge")
    rows: list[tuple[int, int, int, str, str, str, int, int]] = []
    for index, text in enumerate(texts):
        user_id = user_rows[index % len(user_rows)][0]
        group_id = group_rows[index % len(group_rows)][0]
        vector = vectors[index]
        rows.append(
            (
                user_id,
                group_id,
                now - index * 3600,
                text,
                str(vector) if vector is not None else None,
                categories[index % len(categories)],
                index % 10 + 1,
                index % 10 + 1,
            )
        )
    return rows


async def _bulk_insert(
    db: AsyncPostgreSQL,
    sql: str,
    rows: Sequence[Any],
    batch_size: int,
) -> None:
    """分批 executemany（分块避免单次参数过多）"""
    async with db:
        for start in range(0, len(rows), batch_size):
            chunk = rows[start : start + batch_size]
            if chunk:
                await db.executemany_with_pool(sql, list(chunk))


async def _verify_migrations(db: AsyncPostgreSQL) -> dict[str, Any]:
    """验证 schema_migration 在临时库上真的能应用

    先把目标对象删回"迁移前"状态，再跑 ``run_migrations``，最后断言恢复。
    """
    await db.execute_SQL("ALTER TABLE chat_context DROP COLUMN IF EXISTS play_role")
    await db.execute_SQL("DROP INDEX IF EXISTS idx_atri_memory_created")
    await run_migrations(db, log=db.log)
    play_role = await db.execute_SQL(
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'chat_context' AND column_name = 'play_role'"
    )
    index_row = await db.execute_SQL(
        "SELECT 1 FROM pg_indexes "
        "WHERE tablename = 'atri_memory' AND indexname = 'idx_atri_memory_created'"
    )
    return {
        "play_role_restored": bool(play_role),
        "idx_atri_memory_created_restored": bool(index_row),
    }


async def _collect_checks(conn: asyncpg.Connection) -> dict[str, Any]:
    """收集连通性/结构检查项"""
    extensions = await _extension_versions(conn)
    available = await _available_extensions(conn)
    tables = await _table_names(conn)
    current_database = await conn.fetchval("SELECT current_database()")
    missing = [table for table in EXPECTED_TABLES if table not in tables]
    return {
        "database": current_database,
        "extensions": extensions,
        "available_extensions": available,
        "tables": tables,
        "missing_tables": missing,
        "guc": await _guc_snapshot(conn),
    }


async def _prepare_memory_tools(config: atriConfig) -> tuple[Any, Any]:
    """构造 RAGManager / MemoryRetriever

    依赖容器里的 ``config`` / ``LLMSupplier`` / ``database``。
    """
    from atribot.LLMchat.memory.memory_retriever import MemoryRetriever
    from atribot.LLMchat.RAG.rag import RAGManager

    rag = RAGManager()
    retriever = MemoryRetriever(rag)
    return rag, retriever


async def _seed_memories(
    db: AsyncPostgreSQL,
    config: atriConfig,
    args: argparse.Namespace,
    user_rows: Sequence[tuple[int, str]],
    group_rows: Sequence[tuple[int, str]],
) -> dict[str, Any]:
    """生成真实向量并灌入 atri_memory，返回后续记忆基准需要的句柄"""
    texts = _seed_memory_texts(args.seed_memories)
    rag = None
    retriever = None
    embedding_ok = False

    try:
        from atribot.LLMchat.model_api.ai_connection_manager import LLMConnectionManager

        supplier = await LLMConnectionManager.factory(config)
        _track_supplier(args, supplier)
        _register_service("LLMSupplier", supplier)
        rag, retriever = await _prepare_memory_tools(config)

        probe = await asyncio.wait_for(rag.calculate_embedding(DEFAULT_QUERY_TEXTS[0]), timeout=30.0)
        embedding_ok = bool(probe)
        print("[提示] 向量模型可用，开始生成真实 embedding ...")
    except Exception as exc:
        logging.getLogger("atri-bench").warning("向量模型不可用，降级为随机向量: %s", exc)
        rag = None
        retriever = None

    vectors: list[list[float] | None] = []
    if embedding_ok and rag is not None:
        try:
            for start in range(0, len(texts), args.embed_batch):
                chunk = texts[start : start + args.embed_batch]
                embedded = await rag.calculate_embedding(chunk)
                vectors.extend(embedded)
        except Exception as exc:
            logging.getLogger("atri-bench").warning("批量 embedding 失败，降级为随机向量: %s", exc)
            vectors = [_random_vector(config.model.RAG.dimensions) for _ in texts]
            embedding_ok = False
            retriever = None
    else:
        vectors = [_random_vector(config.model.RAG.dimensions) for _ in texts]

    rows = _memory_rows(texts, vectors, user_rows, group_rows)
    await _bulk_insert(
        db,
        """
        INSERT INTO atri_memory
            (user_id, group_id, event_time, event, event_vector, category, importance, credibility)
        VALUES ($1, $2, $3, $4, $5::vector(1024), $6::memory_category, $7, $8)
        ON CONFLICT DO NOTHING
        """,
        rows,
        args.batch,
    )

    return {
        "rag": rag,
        "retriever": retriever,
        "embedding_ok": embedding_ok,
        "seeded_memories": len(rows),
        "query_texts": list(DEFAULT_QUERY_TEXTS),
    }


async def _measure_basic_ops(
    db: AsyncPostgreSQL,
    args: argparse.Namespace,
    user_rows: Sequence[tuple[int, str]],
    group_rows: Sequence[tuple[int, str]],
) -> dict[str, Any]:
    """基础读写与索引查询基准"""
    iterations = args.iterations
    warmup = args.warmup
    user_id = user_rows[0][0]
    group_id = group_rows[0][0]
    now = int(time.time())
    counter = [0]

    async def _select_acquire() -> Any:
        async with db:
            return await db.execute_with_pool("SELECT 1")

    async def _select_query() -> Any:
        return await db.execute_with_pool("SELECT 1")

    async def _user_upsert() -> Any:
        counter[0] += 1
        async with db:
            return await db.add_user(user_id, f"bench-user-{counter[0] % 7}")

    async def _user_lookup() -> Any:
        async with db:
            return await db.get_user(user_id)

    async def _message_insert() -> Any:
        counter[0] += 1
        async with db:
            return await db.add_message(
                20_000_000 + counter[0],
                user_id,
                group_id,
                now + counter[0],
                f"插入基准消息 {counter[0]}",
            )

    async def _message_by_user() -> Any:
        async with db:
            return await db.get_messages_by_user(user_id, 50)

    async def _chat_context_upsert() -> Any:
        payload = json.dumps([{"role": "user", "content": f"基准上下文 {counter[0]}"}], ensure_ascii=False)
        counter[0] += 1
        async with db:
            return await db.execute_with_pool(
                "INSERT INTO chat_context (group_id, context_data, total_tokens) "
                "VALUES ($1, $2::jsonb, $3) "
                "ON CONFLICT (group_id) DO UPDATE SET "
                "context_data = EXCLUDED.context_data, total_tokens = EXCLUDED.total_tokens",
                (group_id, payload, 128),
            )

    async def _chat_context_select() -> Any:
        async with db:
            return await db.execute_with_pool(
                "SELECT context_id, total_tokens FROM chat_context WHERE group_id = $1",
                (group_id,),
                fetch_type="one",
            )

    async def _token_insert() -> Any:
        counter[0] += 1
        async with db:
            return await db.execute_with_pool(
                "INSERT INTO token_statistics (group_id, model, prompt_tokens, completion_tokens, cache_hit_tokens) "
                "VALUES ($1, $2, $3, $4, $5)",
                (group_id, "bench-model", 100, 50, 150),
            )

    results: dict[str, Any] = {}
    results["select_1_acquire"] = asdict(await _time_calls(_select_acquire, iterations, warmup))
    async with db:
        results["select_1_context"] = asdict(await _time_calls(_select_query, iterations, warmup))
    results["user_upsert"] = asdict(await _time_calls(_user_upsert, iterations, warmup))
    results["user_lookup"] = asdict(await _time_calls(_user_lookup, iterations, warmup))
    results["message_insert"] = asdict(await _time_calls(_message_insert, iterations, warmup))
    results["message_by_user"] = asdict(await _time_calls(_message_by_user, iterations, warmup))
    results["chat_context_upsert"] = asdict(await _time_calls(_chat_context_upsert, iterations, warmup))
    results["chat_context_select"] = asdict(await _time_calls(_chat_context_select, iterations, warmup))
    results["token_statistics_insert"] = asdict(await _time_calls(_token_insert, iterations, warmup))

    rows = _seed_message_rows(args.batch_rows, user_rows, group_rows)
    chunks = max(1, args.batch_rows // args.batch)
    latencies: list[float] = []
    started_total = time.perf_counter()
    async with db:
        for index in range(chunks):
            chunk = rows[index * args.batch : (index + 1) * args.batch]
            started = time.perf_counter()
            await db.executemany_with_pool(
                "INSERT INTO message (message_id, user_id, group_id, time, message_content) "
                "VALUES ($1, $2, $3, $4, $5)",
                list(chunk),
            )
            latencies.append(time.perf_counter() - started)
    elapsed = time.perf_counter() - started_total
    stats = _summarize(latencies)
    results["message_batch_insert"] = asdict(
        OpStats(
            count=len(rows),
            mean_ms=stats.mean,
            p50_ms=stats.p50,
            p95_ms=stats.p95,
            p99_ms=stats.p99,
            max_ms=stats.max,
            per_s=len(rows) / elapsed if elapsed > 0 else None,
        )
    )
    results["pool"] = {
        "size": db._pool.get_size() if db._pool else 0,
        "idle": db._pool.get_idle_size() if db._pool else 0,
        "min": db._pool.get_min_size() if db._pool else 0,
        "max": db._pool.get_max_size() if db._pool else 0,
    }
    return results


async def _measure_concurrency(
    db: AsyncPostgreSQL,
    concurrency_levels: Sequence[int],
    duration: float,
) -> dict[str, Any]:
    """并发扫描：固定并发度下持续打 SELECT 1，记录 QPS 与延迟分位"""
    results: dict[str, Any] = {}
    for level in concurrency_levels:
        if level <= 0:
            continue
        latencies: list[float] = []
        errors = 0
        completed = 0
        peak_size = 0
        stop = asyncio.Event()

        async def _sampler() -> None:
            nonlocal peak_size
            while not stop.is_set():
                if db._pool is not None:
                    peak_size = max(peak_size, db._pool.get_size())
                await asyncio.sleep(0.02)

        async def _worker() -> None:
            nonlocal errors, completed
            while not stop.is_set():
                started = time.perf_counter()
                try:
                    async with db:
                        await db.execute_with_pool("SELECT 1")
                    latencies.append(time.perf_counter() - started)
                    completed += 1
                except Exception:
                    errors += 1

        tasks = [asyncio.create_task(_worker()) for _ in range(level)]
        sampler = asyncio.create_task(_sampler())
        started_total = time.perf_counter()
        await asyncio.sleep(duration)
        stop.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        elapsed = time.perf_counter() - started_total
        sampler.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await sampler

        stats = _summarize(latencies)
        results[str(level)] = {
            "concurrency": level,
            "seconds": elapsed,
            "queries": completed,
            "errors": errors,
            "qps": completed / elapsed if elapsed > 0 else 0.0,
            "latency_ms": asdict(stats),
            "peak_pool_size": peak_size,
        }
    return results


async def _measure_memory(
    db: AsyncPostgreSQL,
    handles: dict[str, Any],
    args: argparse.Namespace,
) -> dict[str, Any]:
    """向量检索 / 全文检索 / hybrid_recall 端到端基准"""
    results: dict[str, Any] = {
        "seeded_memories": handles["seeded_memories"],
        "embedding_available": handles["embedding_ok"],
    }
    rag = handles["rag"]
    retriever = handles["retriever"]
    texts: list[str] = handles["query_texts"]
    cursor = [0]

    def _next_text() -> str:
        text = texts[cursor[0] % len(texts)]
        cursor[0] += 1
        return text

    query_vector: list[float] | None = None
    if handles["embedding_ok"] and rag is not None:
        results["embed_single"] = asdict(
            await _time_calls(
                lambda: rag.calculate_embedding(_next_text()),
                args.memory_samples,
                2,
            )
        )
        try:
            query_vector = await rag.calculate_embedding(texts[0])
        except Exception as exc:
            logging.getLogger("atri-bench").warning("查询向量生成失败: %s", exc)
            query_vector = None

    if query_vector is None:
        query_vector = _random_vector(1024)

    vector_sql = (
        "SELECT memory_id FROM atri_memory "
        "WHERE event_vector <=> $1::vector(1024) <= 0.5 "
        "ORDER BY event_vector <=> $1::vector(1024) ASC LIMIT $2"
    )
    vector_param = str(query_vector)
    results["vector_topk"] = asdict(
        await _time_calls(
            lambda: db.execute_SQL(vector_sql, (vector_param, 10)),
            args.memory_samples,
            2,
        )
    )

    fulltext_sql = "SELECT memory_id FROM atri_memory WHERE event &@~ $1 LIMIT 10"
    fulltext_ok = True
    try:
        results["fulltext_topk"] = asdict(
            await _time_calls(
                lambda: db.execute_SQL(fulltext_sql, (_next_text(),)),
                args.memory_samples,
                2,
            )
        )
    except Exception as exc:
        fulltext_ok = False
        results["fulltext_topk"] = {"error": str(exc)}
        logging.getLogger("atri-bench").warning("pgroonga 全文检索不可用: %s", exc)

    if handles["embedding_ok"] and retriever is not None:
        results["hybrid_recall_e2e"] = asdict(
            await _time_calls(
                lambda: retriever.hybrid_recall(_next_text(), limit=10),
                args.memory_iterations,
                1,
            )
        )
    results["fulltext_available"] = fulltext_ok
    return results


async def _measure_existing_db(
    params: dict[str, Any],
    args: argparse.Namespace,
    config: atriConfig,
) -> dict[str, Any]:
    """对现有库做只读 A/B 测量（不写入、不跑迁移）"""
    db = await AsyncPostgreSQL.create(
        host=params["host"],
        port=params["port"],
        user=params["user"],
        password=params["password"],
        database=params["database"],
    )
    _register_service("database", db)
    result: dict[str, Any] = {}
    try:
        conn = await _connect(params, database=params["database"])
        try:
            result["checks"] = await _collect_checks(conn)
            result["table_estimates"] = await _table_estimates(conn)
            result["index_sizes"] = await _index_sizes(conn)
            sample_user = await conn.fetchval("SELECT user_id FROM users LIMIT 1")
            sample_group = await conn.fetchval("SELECT group_id FROM user_group LIMIT 1")
            has_context = await conn.fetchval("SELECT 1 FROM chat_context LIMIT 1")
            has_memory = await conn.fetchval("SELECT 1 FROM atri_memory LIMIT 1")
        finally:
            await conn.close()

        async def _select_acquire() -> Any:
            async with db:
                return await db.execute_with_pool("SELECT 1")

        async def _select_query() -> Any:
            return await db.execute_with_pool("SELECT 1")

        ops: dict[str, Any] = {}
        ops["select_1_acquire"] = asdict(
            await _time_calls(_select_acquire, args.iterations, args.warmup)
        )
        async with db:
            ops["select_1_context"] = asdict(
                await _time_calls(_select_query, args.iterations, args.warmup)
            )

        if sample_user is not None:

            async def _user_lookup() -> Any:
                async with db:
                    return await db.get_user(int(sample_user))

            async def _message_by_user() -> Any:
                async with db:
                    return await db.get_messages_by_user(int(sample_user), 50)

            ops["user_lookup"] = asdict(
                await _time_calls(_user_lookup, args.iterations, args.warmup)
            )
            ops["message_by_user"] = asdict(
                await _time_calls(_message_by_user, args.iterations, args.warmup)
            )

        if has_context and sample_group is not None:

            async def _chat_context_select() -> Any:
                async with db:
                    return await db.execute_with_pool(
                        "SELECT context_id, total_tokens FROM chat_context WHERE group_id = $1",
                        (int(sample_group),),
                        fetch_type="one",
                    )

            ops["chat_context_select"] = asdict(
                await _time_calls(_chat_context_select, args.iterations, args.warmup)
            )

        result["ops"] = ops
        result["concurrency"] = await _measure_concurrency(db, args.concurrency, args.duration)

        if args.include_memory and has_memory:
            try:
                from atribot.LLMchat.model_api.ai_connection_manager import LLMConnectionManager

                supplier = await LLMConnectionManager.factory(config)
                _track_supplier(args, supplier)
                _register_service("LLMSupplier", supplier)
                rag, retriever = await _prepare_memory_tools(config)
                handles = {
                    "rag": rag,
                    "retriever": retriever,
                    "embedding_ok": True,
                    "seeded_memories": 0,
                    "query_texts": list(DEFAULT_QUERY_TEXTS),
                }
                try:
                    await rag.calculate_embedding(DEFAULT_QUERY_TEXTS[0])
                except Exception as exc:
                    logging.getLogger("atri-bench").warning("现有库记忆基准跳过（embedding 不可用）: %s", exc)
                    handles["embedding_ok"] = False
                    handles["retriever"] = None
                result["memory"] = await _measure_memory(db, handles, args)
            except Exception as exc:
                logging.getLogger("atri-bench").exception("现有库记忆基准失败: %s", exc)
    finally:
        await AsyncPostgreSQL.close_pool()
    return result


def _flatten_numeric(payload: dict[str, Any]) -> dict[str, float]:
    """把结果字典里的数值叶子拍平成 dotted key（跳过布尔与字符串）"""
    flat: dict[str, float] = {}

    def _walk(prefix: str, value: Any) -> None:
        if isinstance(value, bool):
            return
        if isinstance(value, dict):
            for key, sub_value in value.items():
                _walk(f"{prefix}.{key}" if prefix else str(key), sub_value)
            return
        if isinstance(value, (int, float)):
            flat[prefix] = float(value)

    _walk("", payload)
    return flat


def _format_delta(base: float, current: float) -> str:
    if base == 0:
        return "n/a" if current == 0 else "inf"
    return f"{(current - base) / abs(base) * 100:+.1f}%"


def _compare_baseline(
    baseline_path: str,
    payload: dict[str, Any],
    threshold_pct: float | None,
) -> bool:
    """打印基线对比，返回是否存在超过阈值的回归"""
    try:
        baseline_payload = json.loads(Path(baseline_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\n读取基线失败: {baseline_path} ({exc})")
        return False

    regressed = False
    print("\n=== 基线对比（baseline → current） ===")
    for section, current in payload.get("sections", {}).items():
        base_section = baseline_payload.get("sections", {}).get(section)
        if not isinstance(base_section, dict):
            continue
        base_flat = _flatten_numeric(base_section)
        current_flat = _flatten_numeric(current)
        shown = 0
        for key in sorted(current_flat):
            if key in base_flat and key.split(".")[-1] not in NEUTRAL_KEYS:
                if shown == 0:
                    print(f"\n[{section}]")
                shown += 1
                base_value = base_flat[key]
                current_value = current_flat[key]
                flag = ""
                if threshold_pct is not None:
                    leaf = key.split(".")[-1]
                    if leaf in BETTER_IF_HIGHER_KEYS:
                        drop = (base_value - current_value) / base_value * 100 if base_value > 0 else 0.0
                        if drop > threshold_pct:
                            flag = "  [下降超阈值]"
                            regressed = True
                    elif leaf in WORSE_IF_HIGHER_KEYS:
                        rise = (
                            (current_value - base_value) / abs(base_value) * 100
                            if base_value
                            else (math.inf if current_value > 0 else 0.0)
                        )
                        if rise > threshold_pct:
                            flag = "  [劣化超阈值]"
                            regressed = True
                print(
                    f"  {key:34s} {base_value:>12.3f} → {current_value:>12.3f}"
                    f"  ({_format_delta(base_value, current_value)}){flag}"
                )
    return regressed


def _print_checks(title: str, checks: dict[str, Any]) -> None:
    """打印连通性/结构检查结果"""
    print(f"\n=== {title} ===")
    extensions = checks.get("extensions", {})
    print(f"  扩展            : {', '.join(f'{k}={v}' for k, v in extensions.items()) or '无'}")
    missing = checks.get("missing_tables", [])
    print(f"  缺失表          : {', '.join(missing) if missing else '无'}")
    guc = checks.get("guc", {})
    if guc:
        print(f"  server_version  : {guc.get('server_version', '?')}")
        print(
            "  关键参数        : "
            + ", ".join(
                f"{key}={guc[key]}"
                for key in ("shared_buffers", "work_mem", "synchronous_commit", "random_page_cost")
                if key in guc
            )
        )
        if "hnsw.ef_search" in guc:
            print(f"  hnsw.ef_search  : {guc['hnsw.ef_search']}")
    migrations = checks.get("migrations")
    if migrations is not None:
        print(
            "  迁移验证        : "
            f"play_role={'OK' if migrations.get('play_role_restored') else 'FAIL'}, "
            f"idx_atri_memory_created={'OK' if migrations.get('idx_atri_memory_created_restored') else 'FAIL'}"
        )


def _print_ops_table(title: str, ops: dict[str, Any]) -> None:
    """打印操作延迟表"""
    print(f"\n=== {title} ===")
    print(f"  {'操作':<24}{'次数':>8}{'mean':>10}{'p50':>10}{'p95':>10}{'p99':>10}{'吞吐':>12}")
    for name, stats in ops.items():
        if not isinstance(stats, dict) or "p50_ms" not in stats:
            continue
        per_s = stats.get("per_s")
        per_s_text = f"{per_s:,.1f}/s" if isinstance(per_s, (int, float)) else "-"
        print(
            f"  {name:<24}{int(stats.get('count', 0)):>8}"
            f"{stats['mean_ms']:>9.2f}ms{stats['p50_ms']:>8.2f}ms"
            f"{stats['p95_ms']:>8.2f}ms{stats['p99_ms']:>8.2f}ms{per_s_text:>12}"
        )


def _print_concurrency(title: str, results: dict[str, Any]) -> None:
    """打印并发扫描表"""
    print(f"\n=== {title} ===")
    print(f"  {'并发':>6}{'QPS':>12}{'p50':>10}{'p95':>10}{'p99':>10}{'错误':>8}{'池峰值':>10}")
    for level, row in results.items():
        if not isinstance(row, dict) or "qps" not in row:
            continue
        latency = row.get("latency_ms", {})
        print(
            f"  {level:>6}{row['qps']:>11.1f}{latency.get('p50', 0.0):>9.2f}ms"
            f"{latency.get('p95', 0.0):>8.2f}ms{latency.get('p99', 0.0):>8.2f}ms"
            f"{row.get('errors', 0):>8}{row.get('peak_pool_size', 0):>10}"
        )


def _print_comparison(bench: dict[str, Any], existing: dict[str, Any]) -> None:
    """打印新库与现有库的同口径只读对比"""
    existing_ops = existing.get("ops", {})
    common = [name for name in bench if name in existing_ops]
    if not common:
        return
    print("\n=== A/B 对比（现有库 → 新库） ===")
    print(f"  {'操作':<24}{'现有 p50':>12}{'新库 p50':>12}{'差异':>10}{'现有 p95':>12}{'新库 p95':>12}{'差异':>10}")
    for name in common:
        left = existing_ops[name]
        right = bench[name]
        if not isinstance(left, dict) or not isinstance(right, dict):
            continue
        if "p50_ms" not in left or "p50_ms" not in right:
            continue
        print(
            f"  {name:<24}{left['p50_ms']:>10.2f}ms{right['p50_ms']:>10.2f}ms"
            f"{_format_delta(left['p50_ms'], right['p50_ms']):>10}"
            f"{left['p95_ms']:>10.2f}ms{right['p95_ms']:>10.2f}ms"
            f"{_format_delta(left['p95_ms'], right['p95_ms']):>10}"
        )

    bench_conc = bench.get("concurrency", {})
    existing_conc = existing.get("concurrency", {})
    shared_levels = [level for level in bench_conc if level in existing_conc]
    if shared_levels:
        print(f"\n  {'并发':>6}{'现有 QPS':>12}{'新库 QPS':>12}{'差异':>10}{'现有 p95':>12}{'新库 p95':>12}")
        for level in shared_levels:
            left_conc = existing_conc[level]
            right_conc = bench_conc[level]
            if not isinstance(left_conc, dict) or not isinstance(right_conc, dict):
                continue
            left_p95 = (left_conc.get("latency_ms") or {}).get("p95", 0.0)
            right_p95 = (right_conc.get("latency_ms") or {}).get("p95", 0.0)
            print(
                f"  {level:>6}{left_conc.get('qps', 0.0):>11.1f}{right_conc.get('qps', 0.0):>11.1f}"
                f"{_format_delta(left_conc.get('qps', 0.0), right_conc.get('qps', 0.0)):>10}"
                f"{left_p95:>10.2f}ms{right_p95:>10.2f}ms"
            )


def _print_memory(title: str, memory: dict[str, Any]) -> None:
    """打印记忆检索基准"""
    if not memory:
        return
    print(f"\n=== {title} ===")
    print(
        f"  embedding 可用 : {memory.get('embedding_available')}，"
        f"灌入记忆 : {memory.get('seeded_memories', 0)} 条"
    )
    for name in ("embed_single", "vector_topk", "fulltext_topk", "hybrid_recall_e2e"):
        stats = memory.get(name)
        if not isinstance(stats, dict):
            continue
        if stats.get("error"):
            print(f"  {name:<20}: 不可用 ({stats['error']})")
            continue
        if "p50_ms" not in stats:
            continue
        print(
            f"  {name:<20}: p50={stats['p50_ms']:.2f}ms  p95={stats['p95_ms']:.2f}ms  "
            f"mean={stats['mean_ms']:.2f}ms  n={stats.get('count', 0)}"
        )


def _install_quiet_loop_handler() -> None:
    """忽略 Windows Proactor 关闭 keep-alive 连接时的 ConnectionResetError

    embedding 模型（Ollama）会主动关闭空闲连接，脚本退出时关闭 aiohttp 会话
    可能触发 ``_call_connection_lost`` 里的 ``ConnectionResetError``。这是无害的
    收尾噪声，不影响基准结果。
    """
    loop = asyncio.get_running_loop()
    default_handler = loop.get_exception_handler()

    def _handler(loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
        if isinstance(context.get("exception"), ConnectionResetError):
            return
        if default_handler is not None:
            default_handler(loop, context)
        else:
            loop.default_exception_handler(context)

    loop.set_exception_handler(_handler)


async def _run(args: argparse.Namespace) -> dict[str, Any]:
    """执行完整基准流程，返回机读 payload"""
    _install_quiet_loop_handler()
    config = atriConfig()
    _register_service("config", config)
    params = _connection_params(config, args)
    payload: dict[str, Any] = {
        "meta": {
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "python": platform.python_version(),
            "platform": platform.platform(),
            "host": params["host"],
            "port": params["port"],
            "source_database": params["database"],
            "include_memory": args.include_memory,
            "seed_rows": args.seed_rows,
            "seed_memories": args.seed_memories,
            "iterations": args.iterations,
            "batch": args.batch,
            "batch_rows": args.batch_rows,
            "concurrency": list(args.concurrency),
            "duration": args.duration,
        }
    }

    try:
        admin = await _connect(params, database=args.admin_db)
    except Exception as exc:
        raise BenchSetupError(f"无法连接 PostgreSQL {params['host']}:{params['port']} -> {exc}") from exc

    bench_name = _validate_bench_name(args.database or _new_bench_name(), args.allow_any_name)
    bench_created = False
    bench_pool: AsyncPostgreSQL | None = None
    try:
        payload["server"] = await _server_info(admin)
        available = await _available_extensions(admin)
        if "vector" not in available:
            raise BenchSetupError(
                "服务器缺少 pgvector（vector）扩展；请使用 docker/db 的 PostgreSQL 18 镜像"
            )
        pgroonga_available = "pgroonga" in available
        if not pgroonga_available:
            logging.getLogger("atri-bench").warning("服务器缺少 pgroonga，全文检索基准将跳过")

        if args.dry_run:
            conn = await _connect(params, database=params["database"])
            try:
                checks = await _collect_checks(conn)
            finally:
                await conn.close()
            payload["checks"] = checks
            payload["sections"] = {"checks": checks}
            _print_checks(f"连通性检查（{params['database']}）", checks)
            print("\n[dry-run] 不创建临时库、不跑压测")
            return payload

        await _create_database(admin, bench_name, reuse=args.reuse)
        bench_created = True

        bench_conn = await _connect(params, database=bench_name)
        try:
            if not args.reuse:
                schema_path = config.file_path.project_root / "docker" / "db" / "info.sql"
                statements = _build_schema_statements(
                    schema_path.read_text(encoding="utf-8"),
                    bench_name,
                    pgroonga_available,
                )
                await bench_conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
                if pgroonga_available:
                    await bench_conn.execute("CREATE EXTENSION IF NOT EXISTS pgroonga")
                await _apply_statements(bench_conn, statements)
        finally:
            await bench_conn.close()

        bench_pool = await AsyncPostgreSQL.create(
            host=params["host"],
            port=params["port"],
            user=params["user"],
            password=params["password"],
            database=bench_name,
        )
        _register_service("database", bench_pool)
        await bench_pool.initialize()

        checks_conn = await _connect(params, database=bench_name)
        try:
            checks = await _collect_checks(checks_conn)
        finally:
            await checks_conn.close()
        checks["migrations"] = await _verify_migrations(bench_pool)
        payload["checks"] = checks
        _print_checks(f"新库检查（{bench_name}）", checks)

        user_rows, group_rows = _seed_reference_rows(args.seed_users, args.seed_groups)
        seed_started = time.perf_counter()
        async with bench_pool:
            await bench_pool.executemany_with_pool(
                "INSERT INTO users (user_id, nickname) VALUES ($1, $2) ON CONFLICT (user_id) DO NOTHING",
                user_rows,
            )
            await bench_pool.executemany_with_pool(
                "INSERT INTO user_group (group_id, group_name) "
                "VALUES ($1, $2) ON CONFLICT (group_id) DO NOTHING",
                group_rows,
            )
        await _bulk_insert(
            bench_pool,
            "INSERT INTO message (message_id, user_id, group_id, time, message_content) "
            "VALUES ($1, $2, $3, $4, $5)",
            _seed_message_rows(args.seed_rows, user_rows, group_rows),
            args.batch,
        )
        payload["seed_seconds"] = time.perf_counter() - seed_started

        memory_handles: dict[str, Any] | None = None
        if args.include_memory:
            memory_handles = await _seed_memories(
                bench_pool, config, args, user_rows, group_rows
            )

        # 让优化器拿到真实统计信息，避免新库因默认估算值误判索引
        await bench_pool.execute_SQL("ANALYZE")

        print("\n正在运行基础基准 ...", flush=True)
        bench_ops = await _measure_basic_ops(bench_pool, args, user_rows, group_rows)
        bench_ops["concurrency"] = await _measure_concurrency(
            bench_pool, args.concurrency, args.duration
        )
        _print_ops_table("基础基准（新库）", bench_ops)
        _print_concurrency("并发扫描（新库）", bench_ops["concurrency"])

        memory_payload: dict[str, Any] = {}
        if memory_handles is not None:
            print("\n正在运行记忆检索基准 ...", flush=True)
            memory_payload = await _measure_memory(bench_pool, memory_handles, args)
            _print_memory(f"记忆检索（新库，{memory_handles['seeded_memories']} 条）", memory_payload)

        await bench_pool.cleanup()
        bench_pool = None

        print("\n正在对现有库做只读 A/B 测量 ...", flush=True)
        existing = await _measure_existing_db(params, args, config)
        payload["existing"] = existing
        _print_ops_table(f"只读基准（现有库 {params['database']}）", existing.get("ops", {}))
        _print_concurrency(f"并发扫描（现有库 {params['database']}）", existing.get("concurrency", {}))
        if existing.get("memory"):
            _print_memory("记忆检索（现有库，只读）", existing["memory"])

        _print_comparison(bench_ops, existing)

        payload["sections"] = {
            "bench": bench_ops,
            "existing": existing,
            "memory": memory_payload,
        }
        return payload
    finally:
        await _close_suppliers(args)
        if bench_pool is not None:
            with contextlib.suppress(Exception):
                await bench_pool.cleanup()
        else:
            await AsyncPostgreSQL.close_pool()
        if bench_created:
            if args.keep:
                print(
                    f"\n[提示] --keep 已保留临时库 {bench_name}；"
                    f'手工清理: DROP DATABASE "{bench_name}";'
                )
            else:
                with contextlib.suppress(Exception):
                    await _drop_database(admin, bench_name)
        with contextlib.suppress(Exception):
            await admin.close()


def _parse_concurrency(text: str) -> list[int]:
    """解析 --concurrency 1,2,4,8"""
    levels: list[int] = []
    for part in str(text).split(","):
        part = part.strip()
        if not part:
            continue
        try:
            levels.append(int(part))
        except ValueError as exc:
            raise argparse.ArgumentTypeError(f"并发度必须是整数: {part!r}") from exc
    if not levels:
        raise argparse.ArgumentTypeError("--concurrency 不能为空")
    return levels


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="ATRI-bot 数据库性能基准（手动运行，会创建并删除一次性库）",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--source-config", default=None, help="配置文件路径（缺省用 ATRI_CONFIG_PATH / assets/config.json）")
    parser.add_argument("--host", default=None, help="覆盖 config.database.host")
    parser.add_argument("--port", type=int, default=None, help="覆盖 config.database.port")
    parser.add_argument("--user", default=None, help="覆盖 config.database.user")
    parser.add_argument("--password", default=None, help="覆盖 config.database.password")
    parser.add_argument("--source-database", default=None, help="覆盖 config.database.database（A/B 现有库）")
    parser.add_argument("--admin-db", default=ADMIN_DB, help="建库/删库时连接的维护库")
    parser.add_argument("--database", default=None, help=f"一次性库名（默认 {BENCH_DB_PREFIX}<时间戳>）")
    parser.add_argument("--allow-any-name", action="store_true", help="允许非 atri_bench_ 前缀的库名（危险）")
    parser.add_argument("--reuse", action="store_true", help="允许复用已存在的同名库（不重建 schema）")
    parser.add_argument("--dry-run", action="store_true", help="只做连通性/结构检查，不建库不压测")
    parser.add_argument("--keep", action="store_true", help="跑完保留一次性库（默认自动 DROP）")
    parser.add_argument("--seed-users", type=int, default=200, help="灌入的用户数")
    parser.add_argument("--seed-groups", type=int, default=20, help="灌入的群数")
    parser.add_argument("--seed-rows", type=int, default=20000, help="灌入的 message 行数")
    parser.add_argument("--seed-memories", type=int, default=1000, help="灌入的 atri_memory 行数（--include-memory）")
    parser.add_argument("--embed-batch", type=int, default=16, help="embedding 批量大小（--include-memory）")
    parser.add_argument("--batch", type=int, default=1000, help="executemany 单批行数")
    parser.add_argument("--batch-rows", type=int, default=5000, help="批量插入基准的总行数")
    parser.add_argument("--iterations", type=int, default=200, help="点操作的计时次数")
    parser.add_argument("--warmup", type=int, default=50, help="点操作的预热次数")
    parser.add_argument("--memory-samples", type=int, default=20, help="embedding/向量/全文检索的计时次数")
    parser.add_argument("--memory-iterations", type=int, default=10, help="hybrid_recall 端到端计时次数")
    parser.add_argument("--concurrency", type=_parse_concurrency, default=[1, 2, 4, 8], help="并发度列表")
    parser.add_argument("--duration", type=float, default=3.0, help="每个并发度持续时间（秒）")
    parser.add_argument("--include-memory", action="store_true", help="启用向量/全文/hybrid_recall 基准")
    parser.add_argument("--json", default=None, help="把机读结果写入该 JSON 路径")
    parser.add_argument("--save-baseline", default=None, help="把本次结果保存为基线 JSON")
    parser.add_argument("--compare", default=None, help="与指定基线 JSON 做对比")
    parser.add_argument(
        "--max-regression-pct",
        type=float,
        default=None,
        help="基线对比允许的最大劣化百分比，超过则退出码为 2（默认只报告）",
    )
    parser.add_argument(
        "--log-level",
        default="WARNING",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="atri-bot 日志级别（降低日志 I/O 干扰）",
    )
    args = parser.parse_args(argv)

    if args.iterations <= 0:
        parser.error("--iterations 必须大于 0")
    if args.batch <= 0:
        parser.error("--batch 必须大于 0")
    if args.seed_rows < 0 or args.seed_memories < 0:
        parser.error("--seed-rows / --seed-memories 不能为负数")
    if args.duration <= 0:
        parser.error("--duration 必须大于 0")
    if args.seed_rows > 0 and args.seed_users <= 0:
        parser.error("--seed-users 必须大于 0")
    if args.seed_rows > 0 and args.seed_groups <= 0:
        parser.error("--seed-groups 必须大于 0")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    _ensure_console_encoding()
    _configure_logging(args.log_level)

    if args.source_config:
        os.environ["ATRI_CONFIG_PATH"] = args.source_config

    try:
        payload = asyncio.run(_run(args))
    except BenchSetupError as exc:
        print(f"\n[环境错误] {exc}")
        return 3
    except Exception:
        logging.getLogger("atri-bench").exception("基准执行失败")
        return 1

    for target in (args.json, args.save_baseline):
        if not target:
            continue
        path = Path(target)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        print(f"\n已写入: {path}")

    if args.compare:
        regressed = _compare_baseline(args.compare, payload, args.max_regression_pct)
        if regressed and args.max_regression_pct is not None:
            return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
