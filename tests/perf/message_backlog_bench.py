"""消息积压性能基准脚本（手动运行，pytest 不会收集）

跑法（必须从项目根目录用模块方式启动，否则 ``tests.*`` 导入会失败）::

    uv run python -m tests.perf.message_backlog_bench --scenario all

两个场景：

- ``burst``：一次性连续注入 N 条群消息，观察队列（默认上限 200）填满后的
  溢出落库、峰值积压深度与排空耗时。
- ``slow``：按 ``--rate`` 匀速注入，同时在 EventBus 上挂一个耗时
  ``--handler-delay`` 的监听器，制造"服务速率 < 到达速率"的持续积压，
  观察延迟分位数与过期丢弃。

环境边界沿用 ``tests/support/bot_env.py``：真实 OneBotAdapter 解析 → MessageQueue
→ Pipeline（白名单 + 上下文中间件）→ EventBus → GroupChat，只有数据库 / LLM /
网络边界用假实现，全程离线。

注意：
- 本脚本不是 ``test_*.py``，不进 CI，避免计时抖动拖慢流水线。
- 队列上限保持生产默认 ``MAX_QUEUE_SIZE``，不改生产代码。
- 延迟指标取 ``atriMessageEvent.latency_seconds``（入队 → dispatch 入口）。
"""

from __future__ import annotations

import argparse
import asyncio
import atexit
import contextlib
import json
import logging
import math
import platform
import statistics
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from atribot.core.platform.message_queue import MessageQueue
from tests.support.bot_env import BotEnv, boot_bot

PIPELINE_CONCURRENCY = 50
"""与 EventBus.MAX_PIPELINE_CONCURRENCY 保持一致（仅用于元信息记录）"""

DISPATCH_CONCURRENCY = 50
"""与 EventBus.MAX_DISPATCH_CONCURRENCY 保持一致（仅用于元信息记录）"""

QUIET_ROUNDS = 3
"""排空判定需要连续满足的静默轮数"""

QUIET_INTERVAL = 0.05
"""排空判定静默轮间隔（秒）"""

WORSE_IF_HIGHER_KEYS = frozenset(
    {
        "drain_seconds",
        "peak_depth",
        "peak_inflight",
        "overflow",
        "dropped",
        "stale_dropped",
        "loop_lag_max_ms",
    }
)
"""数值越大越差的指标（用于基线对比的回归判定）"""

WORSE_IF_HIGHER_PREFIXES = ("latency_ms.",)
"""数值越大越差的嵌套指标前缀"""

NEUTRAL_KEYS = frozenset(
    {
        "messages",
        "maxsize",
        "accepted",
        "dispatched",
        "db_inserts",
        "injection_seconds",
    }
)
"""只报告不参与回归判定的指标"""


@dataclass(slots=True)
class LatencyStats:
    """端到端延迟统计（毫秒）"""

    p50: float
    p95: float
    p99: float
    mean: float
    max: float


@dataclass(slots=True)
class ScenarioResult:
    """单个场景的测量结果"""

    scenario: str
    messages: int
    accepted: int
    dispatched: int
    overflow: int
    dropped: int
    stale_dropped: int
    db_inserts: int
    peak_depth: int
    peak_inflight: int
    maxsize: int
    injection_seconds: float
    drain_seconds: float
    throughput_per_s: float
    latency_ms: LatencyStats
    loop_lag_max_ms: float
    timed_out: bool
    error: str | None = None

    @classmethod
    def failed(cls, scenario: str, exc: BaseException) -> ScenarioResult:
        """构造一条失败记录，保证报告仍可输出"""
        empty = LatencyStats(p50=0.0, p95=0.0, p99=0.0, mean=0.0, max=0.0)
        return cls(
            scenario=scenario,
            messages=0,
            accepted=0,
            dispatched=0,
            overflow=0,
            dropped=0,
            stale_dropped=0,
            db_inserts=0,
            peak_depth=0,
            peak_inflight=0,
            maxsize=0,
            injection_seconds=0.0,
            drain_seconds=0.0,
            throughput_per_s=0.0,
            latency_ms=empty,
            loop_lag_max_ms=0.0,
            timed_out=False,
            error=f"{type(exc).__name__}: {exc}",
        )


class DepthSampler:
    """后台采样队列深度与在途任务数，并顺带统计事件循环滞后峰值"""

    def __init__(self, queue: MessageQueue, bus: Any, interval: float) -> None:
        self._queue = queue
        self._bus = bus
        self._interval = max(float(interval), 0.001)
        self._task: asyncio.Task[None] | None = None
        self._stop = False
        self.peak_depth = 0
        self.peak_inflight = 0
        self.loop_lag_max = 0.0

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="bench.depth_sampler")

    async def stop(self) -> None:
        self._stop = True
        if self._task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        next_tick = loop.time()
        while not self._stop:
            now = loop.time()
            self.peak_depth = max(self.peak_depth, self._queue.depth)
            # Pipeline 很快时，队列会被抽干成"在途任务"（dispatch 信号量前排队），
            # 积压体现在 pending 任务数而不是 queue.depth。
            self.peak_inflight = max(self.peak_inflight, len(self._bus._pending_tasks))
            self.loop_lag_max = max(self.loop_lag_max, now - next_tick)
            next_tick += self._interval
            if next_tick < now:
                # 事件循环被打断过久，重置基准，避免补偿式连发采样
                next_tick = now + self._interval
            await asyncio.sleep(max(0.0, next_tick - loop.time()))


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


def _summarize_latency(seconds: Sequence[float]) -> LatencyStats:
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


def _configure_logging(level_name: str) -> None:
    """抑制 atri-bot 日志噪声，避免日志 I/O 干扰计时"""
    level = getattr(logging, str(level_name).upper(), logging.ERROR)
    logging.getLogger("atri-bot").setLevel(level)


def _ensure_console_encoding() -> None:
    """让 Windows 控制台与 Python 的输出编码保持一致

    ``uv run`` 会让 Python 进入 UTF-8 模式（sys.stdout.encoding=utf-8），
    而中文 Windows 控制台默认代码页是 cp936，直接输出会乱码。这里仅在
    交互终端（isatty）且 Python 处于 UTF-8 模式时把控制台输出代码页临时
    切到 65001，并在进程退出时还原，避免影响后续命令。
    """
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


async def _wait_drained(bus: Any, queue: MessageQueue, *, timeout: float) -> bool:
    """等待队列排空且没有在途任务，返回是否在超时内完成

    单看 ``queue.depth`` 不够：EventBus 会把消息从队列取走后等待
    ``_process_semaphore`` 才建任务，这个瞬间既不在队列里也不在 pending 集合中。
    因此要求连续若干轮"深度为 0 且无 pending 任务"才判定为排空。
    ``_pending_tasks`` 是私有属性，但 ``BotEnv.settle`` 已在用，这里保持一致。
    """

    async def _loop() -> None:
        quiet = 0
        while quiet < QUIET_ROUNDS:
            await bus.wait_pending()
            if queue.depth == 0 and not bus._pending_tasks:
                quiet += 1
            else:
                quiet = 0
            await asyncio.sleep(QUIET_INTERVAL)

    try:
        await asyncio.wait_for(_loop(), timeout=timeout)
        return True
    except asyncio.TimeoutError:
        return False


async def _measure_scenario(env: BotEnv, args: argparse.Namespace, scenario: str) -> ScenarioResult:
    """在一个已启动的离线环境里跑指定场景"""
    bus = env.event_bus
    queue = env.queue
    latencies: list[float] = []
    dispatched = 0

    async def _probe(event: Any) -> None:
        nonlocal dispatched
        dispatched += 1
        latencies.append(event.latency_seconds)

    # AlwaysRule(order=50) + priority=1000：同 order 内最先执行，
    # 早于落库(101) / 聊天决策(100)，量到的是"入队 → dispatch 入口"的端到端延迟。
    bus.on_message(priority=1000)(_probe)

    slow_handler: Callable[[Any], Awaitable[None]] | None = None
    if scenario == "slow":

        async def _slow(event: Any) -> None:
            await asyncio.sleep(args.handler_delay)

        slow_handler = _slow
        bus.on_message(priority=0)(_slow)

    sampler = DepthSampler(queue, bus, args.queue_sample_interval)
    sampler.start()

    injection_seconds = 0.0
    drain_seconds = 0.0
    timed_out = False
    observed_peak_depth = 0
    try:
        base_id = 100_000 if scenario == "burst" else 1_000_000
        loop = asyncio.get_running_loop()
        started = time.perf_counter()
        pacing_start = loop.time()
        for index in range(args.messages):
            if scenario == "slow" and args.rate > 0:
                # 按绝对时间表推进：Windows 定时器粒度约 15.6ms，逐条 sleep(1/rate)
                # 会把实际速率压到几十条每秒；这里落后时立即补发，保证平均速率准确。
                target = pacing_start + index / args.rate
                while (remaining := target - loop.time()) > 0:
                    await asyncio.sleep(remaining)
            await env.inject_group(
                group_id=args.group_id,
                user_id=5000 + index % args.users,
                text=f"压测消息 {scenario}-{index}",
                message_id=base_id + index,
            )
            # burst 注入只要几毫秒，后台采样器可能错过峰值，这里直接记录
            observed_peak_depth = max(observed_peak_depth, queue.depth)
        injection_seconds = time.perf_counter() - started

        drain_started = time.perf_counter()
        timed_out = not await _wait_drained(bus, queue, timeout=args.drain_timeout)
        drain_seconds = time.perf_counter() - drain_started
    finally:
        await sampler.stop()
        bus.remove_listener(_probe)
        if slow_handler is not None:
            bus.remove_listener(slow_handler)

    stats = queue.stats()
    overflow = int(stats["overflow_count"])
    dropped = int(stats["dropped_count"])
    accepted = int(stats["total_pushed"]) - overflow - dropped
    total_seconds = injection_seconds + drain_seconds
    throughput = dispatched / total_seconds if total_seconds > 0 else 0.0

    return ScenarioResult(
        scenario=scenario,
        messages=args.messages,
        accepted=accepted,
        dispatched=dispatched,
        overflow=overflow,
        dropped=dropped,
        stale_dropped=int(stats["stale_dropped"]),
        db_inserts=len(env.db.sql_calls("INSERT INTO message")),
        peak_depth=max(sampler.peak_depth, observed_peak_depth),
        peak_inflight=sampler.peak_inflight,
        maxsize=int(stats["maxsize"]),
        injection_seconds=injection_seconds,
        drain_seconds=drain_seconds,
        throughput_per_s=throughput,
        latency_ms=_summarize_latency(latencies),
        loop_lag_max_ms=sampler.loop_lag_max * 1000.0,
        timed_out=timed_out,
    )


async def _run_scenario(args: argparse.Namespace, scenario: str) -> ScenarioResult:
    """为单个场景启动一套全新的离线环境，跑完立刻清理"""
    with tempfile.TemporaryDirectory(prefix=f"atri-bench-{scenario}-") as tmp_dir:
        env = await boot_bot(
            Path(tmp_dir),
            group_white_list=(args.group_id,),
            private_white_list=(),
            root_user_id=1,
        )
        try:
            _configure_logging(args.log_level)
            return await _measure_scenario(env, args, scenario)
        except Exception as exc:  # 单场景失败不影响其它场景出报告
            logging.getLogger("atri-bench").exception("场景 %s 执行失败", scenario)
            return ScenarioResult.failed(scenario, exc)
        finally:
            try:
                await env.shutdown()
            except Exception:
                logging.getLogger("atri-bench").exception("场景 %s 清理失败", scenario)


async def _run_all(args: argparse.Namespace) -> list[ScenarioResult]:
    scenarios = ["burst", "slow"] if args.scenario == "all" else [args.scenario]
    results: list[ScenarioResult] = []
    for scenario in scenarios:
        print(f"\n正在运行场景: {scenario} ...", flush=True)
        result = await _run_scenario(args, scenario)
        results.append(result)
        _print_report(result)
    return results


def _print_report(result: ScenarioResult) -> None:
    """打印单个场景的指标报告"""
    print(f"\n=== 场景: {result.scenario} ===")
    if result.error:
        print(f"  执行失败        : {result.error}")
        return

    print(f"  注入消息        : {result.messages}")
    print(f"  成功入队        : {result.accepted}")
    print(f"  完成分发        : {result.dispatched}")
    print(f"  溢出落库        : {result.overflow}（队列满，走 overflow handler）")
    print(f"  非消息事件丢弃  : {result.dropped}")
    print(f"  过期丢弃        : {result.stale_dropped}")
    print(f"  数据库写入      : {result.db_inserts} 条 INSERT INTO message")
    print(f"  峰值队列深度    : {result.peak_depth} / {result.maxsize}")
    print(f"  峰值在途任务    : {result.peak_inflight}（已出队、尚未完成分发的任务数）")
    print(f"  注入耗时        : {result.injection_seconds:.3f}s")
    print(f"  排空耗时        : {result.drain_seconds:.3f}s" + ("（超时）" if result.timed_out else ""))
    print(f"  吞吐            : {result.throughput_per_s:.1f} msg/s（按注入+排空全程计算）")
    latency = result.latency_ms
    print(
        "  端到端延迟      : "
        f"p50={latency.p50:.2f}ms  p95={latency.p95:.2f}ms  p99={latency.p99:.2f}ms  "
        f"max={latency.max:.2f}ms  mean={latency.mean:.2f}ms"
    )
    print(f"  事件循环滞后峰值: {result.loop_lag_max_ms:.2f}ms")


def _flatten_numeric(payload: dict[str, Any]) -> dict[str, float]:
    """把结果字典里的数值叶子拍平成 dotted key（跳过布尔与字符串）"""
    flat: dict[str, float] = {}
    for key, value in payload.items():
        if isinstance(value, bool):
            continue
        if isinstance(value, dict):
            for sub_key, sub_value in value.items():
                if isinstance(sub_value, bool) or not isinstance(sub_value, (int, float)):
                    continue
                flat[f"{key}.{sub_key}"] = float(sub_value)
        elif isinstance(value, (int, float)):
            flat[key] = float(value)
    return flat


def _is_worse_if_higher(key: str) -> bool:
    return key in WORSE_IF_HIGHER_KEYS or key.startswith(WORSE_IF_HIGHER_PREFIXES)


def _format_delta(base: float, current: float) -> str:
    if base == 0:
        return "n/a" if current == 0 else "inf"
    return f"{(current - base) / base * 100:+.1f}%"


def _compare_baseline(baseline_path: str, payload: dict[str, Any], threshold_pct: float | None) -> bool:
    """打印基线对比，返回是否存在超过阈值的回归"""
    try:
        baseline_payload = json.loads(Path(baseline_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\n读取基线失败: {baseline_path} ({exc})")
        return False

    baseline_scenarios: dict[str, Any] = baseline_payload.get("scenarios", {})
    regressed = False
    print("\n=== 基线对比（baseline → current） ===")
    for name, current in payload.get("scenarios", {}).items():
        if name not in baseline_scenarios:
            print(f"\n[{name}] 基线中不存在该场景，跳过")
            continue
        base_flat = _flatten_numeric(baseline_scenarios[name])
        current_flat = _flatten_numeric(current)
        print(f"\n[{name}]")
        for key in sorted(current_flat):
            if key in NEUTRAL_KEYS or key not in base_flat:
                continue
            base_value = base_flat[key]
            current_value = current_flat[key]
            delta_text = _format_delta(base_value, current_value)
            flag = ""
            if threshold_pct is not None:
                if key == "throughput_per_s":
                    drop = (base_value - current_value) / base_value * 100 if base_value else 0.0
                    if drop > threshold_pct:
                        flag = "  [吞吐下降超阈值]"
                        regressed = True
                elif _is_worse_if_higher(key):
                    rise = (
                        (current_value - base_value) / abs(base_value) * 100
                        if base_value
                        else (math.inf if current_value > 0 else 0.0)
                    )
                    if rise > threshold_pct:
                        flag = "  [劣化超阈值]"
                        regressed = True
            print(f"  {key:24s} {base_value:>12.3f} → {current_value:>12.3f}  ({delta_text}){flag}")
    return regressed


def _build_payload(args: argparse.Namespace, results: Sequence[ScenarioResult]) -> dict[str, Any]:
    meta = {
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "pipeline_concurrency": PIPELINE_CONCURRENCY,
        "dispatch_concurrency": DISPATCH_CONCURRENCY,
        "queue_maxsize": results[0].maxsize if results else None,
        "args": {
            "scenario": args.scenario,
            "messages": args.messages,
            "rate": args.rate,
            "handler_delay": args.handler_delay,
            "group_id": args.group_id,
            "users": args.users,
            "queue_sample_interval": args.queue_sample_interval,
            "drain_timeout": args.drain_timeout,
        },
    }
    return {
        "meta": meta,
        "scenarios": {result.scenario: asdict(result) for result in results},
    }


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="ATRI-bot 消息积压性能基准（离线，手动运行）",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--scenario", choices=["burst", "slow", "all"], default="all", help="压测场景")
    parser.add_argument("--messages", type=int, default=2000, help="每个场景注入的消息条数")
    parser.add_argument("--rate", type=float, default=800.0, help="slow 场景注入速率（条/秒）")
    parser.add_argument("--handler-delay", type=float, default=0.1, help="slow 场景单条处理延迟（秒）")
    parser.add_argument("--group-id", type=int, default=1001, help="压测目标群（自动加入白名单）")
    parser.add_argument("--users", type=int, default=8, help="轮转使用的发送者数量")
    parser.add_argument("--queue-sample-interval", type=float, default=0.01, help="队列深度采样间隔（秒）")
    parser.add_argument("--drain-timeout", type=float, default=120.0, help="排空等待上限（秒）")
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
        default="ERROR",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="atri-bot 日志级别（降低日志 I/O 干扰；溢出时适配器会逐条 WARNING）",
    )
    args = parser.parse_args(argv)
    if args.messages <= 0:
        parser.error("--messages 必须大于 0")
    if args.rate <= 0:
        parser.error("--rate 必须大于 0")
    if args.handler_delay < 0:
        parser.error("--handler-delay 不能为负数")
    if args.users <= 0:
        parser.error("--users 必须大于 0")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    _ensure_console_encoding()
    _configure_logging(args.log_level)

    results = asyncio.run(_run_all(args))
    payload = _build_payload(args, results)

    for target in (args.json, args.save_baseline):
        if not target:
            continue
        path = Path(target)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n已写入: {path}")

    exit_code = 1 if any(result.error for result in results) else 0
    if args.compare:
        regressed = _compare_baseline(args.compare, payload, args.max_regression_pct)
        if regressed and args.max_regression_pct is not None:
            exit_code = 2
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
