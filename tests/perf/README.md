# 消息积压性能基准

离线性能脚本，用于观察"大量消息同时涌入"时链路的实际表现。复用
`tests/support/bot_env.py` 的完整离线链路：

> 数据库性能基准（临时库 + 现有库 A/B）见 [`db_bench.md`](db_bench.md)。

```
假适配器注入原始事件 → OneBotAdapter 解析 → MessageQueue
  → Pipeline（白名单 + ChatManager 上下文中间件）
  → EventBus（路由 / 优先级 / stop_propagation）
  → GroupChat / 命令系统 → 假发送客户端 + 假数据库 + 假模型
```

只有网络 / 数据库 / LLM 边界是假实现，其余全部是生产代码，全程不需要
NapCat、Postgres 或模型 API。

> 脚本不是 `test_*.py`，pytest 不会收集，不会影响 CI。

## 运行方式

必须在**项目根目录**以模块方式运行（直接执行文件会因 `tests.*` 导入失败）：

```powershell
uv run python -m tests.perf.message_backlog_bench --scenario all
```

## 场景

| 场景 | 说明 |
|---|---|
| `burst` | 连续注入 N 条群消息，不等待处理。队列（默认上限 200）很快被填满，多出的消息走 overflow handler 直接落库。用于观察溢出计数、峰值深度与排空耗时。 |
| `slow` | 按 `--rate` 匀速注入，同时在 EventBus 上挂一个耗时 `--handler-delay` 的监听器，制造"服务速率 < 到达速率"的持续积压。用于观察延迟分位数、在途任务峰值与过期丢弃。 |

> 注意：Pipeline 很快时，EventBus 会把消息从队列迅速抽走并创建任务，积压表现为
> **在途任务数上涨**（等待 dispatch 信号量）而不是 `queue.depth` 上涨。因此
> "队列满溢出"主要出现在 `burst` 场景；`slow` 场景要看"峰值在途任务"和延迟分位。

## 参数

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--scenario` | `all` | `burst` / `slow` / `all` |
| `--messages` | `2000` | 每个场景注入的条数 |
| `--rate` | `800` | `slow` 场景注入速率（条/秒） |
| `--handler-delay` | `0.1` | `slow` 场景单条处理延迟（秒）；处理并发上限 50，服务速率约 50/delay |
| `--group-id` | `1001` | 压测目标群，脚本会自动加入白名单 |
| `--users` | `8` | 轮转使用的发送者数量 |
| `--queue-sample-interval` | `0.01` | 队列深度采样间隔（秒） |
| `--drain-timeout` | `120` | 排空等待上限（秒），超时仍会输出已采集指标 |
| `--json` | 无 | 机读结果输出路径 |
| `--save-baseline` | 无 | 保存为基线 JSON |
| `--compare` | 无 | 与基线 JSON 对比并打印变化 |
| `--max-regression-pct` | 无 | 允许的最大劣化百分比；超过时退出码为 2 |
| `--log-level` | `ERROR` | `atri-bot` 日志级别，降低日志 I/O 干扰（溢出时适配器会逐条打 WARNING） |

## 指标释义

| 指标 | 含义 |
|---|---|
| 成功入队 | `total_pushed - overflow - dropped`，真正进入 `MessageQueue` 的消息数 |
| 完成分发 | 探针监听器统计的、真正进入 `EventBus.dispatch` 的消息数 |
| 溢出落库 | 队列满时被 overflow handler（`MessageStore.store`，进落库缓冲区）的条数 |
| 非消息事件丢弃 | 队列满时非 `message` 类事件被直接丢弃的条数（本脚本注入的都是消息，通常为 0） |
| 过期丢弃 | 出队时 `is_discardable()`（默认接收超过 60s）判定过期的条数 |
| 峰值队列深度 | 后台采样得到的 `queue.depth` 峰值，与 `maxsize` 对照 |
| 峰值在途任务 | 后台采样得到的 `EventBus._pending_tasks` 峰值（已出队、未完成分发的任务） |
| 吞吐 | `完成分发 / (注入耗时 + 排空耗时)`（msg/s），即端到端平均处理速率 |
| 端到端延迟 | `latency_seconds`：消息进入队列 → 探针在 dispatch 入口被调用 |
| 事件循环滞后峰值 | 采样任务理论唤醒时刻与实际唤醒时刻的最大偏差，可粗略反映事件循环阻塞 |

## 示例

快速冒烟（300 条，几秒内结束）：

```powershell
uv run python -m tests.perf.message_backlog_bench --scenario burst --messages 300 --drain-timeout 30
```

制造持续积压（默认参数即可：到达 800/s > 服务约 500/s）：

```powershell
uv run python -m tests.perf.message_backlog_bench --scenario slow --messages 2000
```

可以观察到 `peak_depth` 很低但 `peak_inflight` 随消息量上涨、p95/p99 延迟明显升高。

保存基线并对比：

```powershell
uv run python -m tests.perf.message_backlog_bench --scenario all --save-baseline temp/bench-baseline.json
uv run python -m tests.perf.message_backlog_bench --scenario all --compare temp/bench-baseline.json --max-regression-pct 30
```

## 注意事项

- **基线对比方向**：`throughput_per_s` 越高越好；`drain_seconds`、`peak_depth`、
  `peak_inflight`、`overflow`、`dropped`、`stale_dropped`、`loop_lag_max_ms`、
  `latency_ms.*` 越高越差。
- **过期丢弃在出队时判定**：`stale_dropped` 来自 `MessageQueue.consume()` 的
  `is_discardable()`（接收超过 60s）。Pipeline 很快时消息会立即出队变成在途任务，
  即使 dispatch 排队很久也不会被判过期；本脚本的 `slow` 延迟发生在 dispatch 阶段，
  因此默认看不到过期丢弃。若要观察该路径，需要人为让 Pipeline（而不是 dispatch）变慢。
- **Windows 计时粒度**较粗，几十毫秒级的延迟结论请以多次运行的相对趋势为准。
- 延迟指标是"入队 → dispatch 入口"的端到端值，未拆分 Pipeline 排队与 dispatch
  等待；`slow` 场景的延迟主要来自 dispatch 并发上限（50）与单条处理延迟。
- 队列上限保持生产默认 `MAX_QUEUE_SIZE = 200`，脚本不改生产代码。
- 每个场景都会启动一套全新的离线环境并在结束后清理，容器是全局单例，
  所以场景只能串行执行。
