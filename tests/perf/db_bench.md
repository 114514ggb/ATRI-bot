# 数据库性能基准（db_bench）

连接 `assets/config.json` 里配置的 PostgreSQL，**新建一个一次性库**跑完整基准，
跑完自动 `DROP DATABASE`；同时对现有库做**只读 A/B 对比**。

- 一次性库名：`atri_bench_<时间戳>`（强制前缀，防止误删配置库）
- schema 来源：`docker/db/info.sql`（运行时解析改写，不额外维护一份 SQL）
- 现有库默认**只读**：不做任何写入、不跑迁移
- 脚本不是 `test_*.py`，pytest 不会收集，不进 CI

## 运行方式

必须在项目根目录以模块方式运行：

```powershell
# 1) 只做连通性/扩展/表结构检查，不建库
uv run python -m tests.perf.db_bench --dry-run

# 2) 基础读写 + 并发 + A/B（默认灌 20000 条消息）
uv run python -m tests.perf.db_bench

# 3) 叠加向量/全文/hybrid_recall 基准（使用配置里的 embedding 模型）
uv run python -m tests.perf.db_bench --include-memory

# 4) 冒烟（几十秒内结束）
uv run python -m tests.perf.db_bench --seed-rows 2000 --seed-memories 200 `
  --batch-rows 1000 --iterations 50 --warmup 10 --duration 1 --concurrency 1,4 `
  --memory-samples 5 --memory-iterations 3
```

## 流程

1. 连接维护库 `postgres`，检查服务器版本 / 扩展 / 关键 GUC
2. `CREATE DATABASE atri_bench_*`，按 `docker/db/info.sql` 建 schema
   （过滤 psql 元命令与建库/建用户语句，`ALTER DATABASE atri` 改写为目标库）
3. **迁移验证**：在临时库里先删掉 `chat_context.play_role` 与
   `idx_atri_memory_created`，再跑 `run_migrations()`，断言两者被恢复
4. 灌测试数据（users / user_group / message；`--include-memory` 时再灌 atri_memory）
5. `ANALYZE` 后跑基础基准：`SELECT 1`（含/不含借还连接）、用户 upsert、
   单条消息插入、按用户查消息、`chat_context` JSONB upsert/select、
   `token_statistics` 插入、`executemany` 批量插入（rows/s）
6. 并发扫描：每个并发度持续 `--duration` 秒打 `SELECT 1`，记录 QPS 与延迟分位
7. `--include-memory` 时：`embed_single`、HNSW `vector_topk`、pgroonga `fulltext_topk`、
   `hybrid_recall` 端到端（embedding + 混合 SQL）
8. 关闭临时库连接池后，对现有库做只读基准 + 并发 + 记忆检索，输出 A/B 对比表
9. `finally` 中删除临时库（`--keep` 保留并打印手工清理命令）

## 参数

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--source-config` | 无 | 配置文件路径（否则用 `ATRI_CONFIG_PATH` / `assets/config.json`） |
| `--host` / `--port` / `--user` / `--password` | 跟随配置 | 覆盖 `config.database.*` |
| `--source-database` | 跟随配置 | A/B 对比用的现有库（默认 `atri`） |
| `--admin-db` | `postgres` | 建库/删库时连接的维护库 |
| `--database` | `atri_bench_<时间戳>` | 一次性库名（必须以 `atri_bench_` 开头） |
| `--allow-any-name` | 关 | 允许任意库名（危险，仅在明确知道自己做什么时用） |
| `--reuse` | 关 | 复用已存在的同名库（不重建 schema） |
| `--dry-run` | 关 | 只做连通性与结构检查 |
| `--keep` | 关 | 跑完保留一次性库 |
| `--seed-users` / `--seed-groups` | 200 / 20 | 灌入的用户/群数 |
| `--seed-rows` | 20000 | `message` 行数 |
| `--seed-memories` | 1000 | `atri_memory` 行数（`--include-memory`） |
| `--embed-batch` | 16 | embedding 批量大小 |
| `--batch` | 1000 | `executemany` 单批行数 |
| `--batch-rows` | 5000 | 批量插入基准的总行数（也是吞吐口径） |
| `--iterations` / `--warmup` | 200 / 50 | 点操作计时次数 / 预热次数 |
| `--memory-samples` / `--memory-iterations` | 20 / 10 | 记忆基准计时次数 |
| `--concurrency` | `1,2,4,8` | 并发度列表 |
| `--duration` | 3.0 | 每个并发度持续时间（秒） |
| `--include-memory` | 关 | 启用向量/全文/`hybrid_recall` 基准 |
| `--json` / `--save-baseline` / `--compare` | 无 | 机读结果 / 保存基线 / 基线对比 |
| `--max-regression-pct` | 无 | 基线劣化超过该百分比时退出码为 2 |
| `--log-level` | `WARNING` | atri-bot 日志级别 |

## 指标释义

| 指标 | 含义 |
|---|---|
| `select_1_acquire` | 每次从连接池借一条连接再执行 `SELECT 1`（含池借还开销） |
| `select_1_context` | 复用同一连接连续执行 `SELECT 1`（纯查询开销） |
| `user_upsert` / `message_insert` / `chat_context_upsert` / `token_statistics_insert` | 真实业务写入路径（走 `AsyncPostgreSQL` 包装） |
| `message_batch_insert` | `executemany` 每批 `--batch` 行，输出吞吐（行/秒） |
| `message_by_user` | 命中 `idx_message_user_time` 的按用户查最近消息 |
| `QPS` / `peak_pool_size` | 固定并发下的每秒查询数与连接池峰值连接数 |
| `embed_single` | 单条文本调用配置里的 embedding 模型的端到端耗时（含网络） |
| `vector_topk` | HNSW 余弦距离 top10（纯 DB） |
| `fulltext_topk` | pgroonga `&@~` 全文 top10（纯 DB） |
| `hybrid_recall_e2e` | `MemoryRetriever.hybrid_recall()` 端到端（embedding + 混合 SQL + RRF） |

## 基线对比方向

- 越低越好：`mean_ms` / `p50_ms` / `p95_ms` / `p99_ms` / `max_ms` / `errors`
- 越高越好：`per_s`（写入吞吐）/ `qps`

```powershell
uv run python -m tests.perf.db_bench --include-memory --save-baseline temp/db-baseline.json
uv run python -m tests.perf.db_bench --include-memory --compare temp/db-baseline.json --max-regression-pct 30
```

## 注意事项

- **新库 vs 现有库的公平性**：临时库刚灌完数据、页可能还在磁盘，现有库的数据
  大概率已在 `shared_buffers` 中。脚本会在灌数后 `ANALYZE` 保证统计信息正确，
  但这仍不是严格的同温对比；看趋势时建议多跑几次。
- **一次只测一台服务器**：`AsyncPostgreSQL._pool` 是类级单例，脚本切库前会
  `cleanup()`；如果以后要对比另一个实例，用 `--host/--port` 分两次运行。
- **扩展要求**：`vector` 必需（否则退出码 3）；`pgroonga` 缺失时自动跳过
  全文索引与全文基准。当前 docker 镜像（PG18 + pgvector + pgroonga）都满足。
- **`--include-memory` 依赖模型可用**：embedding 接口不可达时会降级为随机向量，
  只跑 DB 侧向量/全文查询，并在报告里明确标注 `embedding 可用 : False`。
- **现有库只读**：A/B 阶段只执行 SELECT；`hybrid_recall` 使用
  `update_stats=False`，不会改写 `access_count`。
- **`synchronous_commit=on` 的写入数字包含 WAL 落盘**；报告里的 GUC 段位记录了
  当时的服务器参数，跨机器比较前先对齐。
- **Windows 计时粒度**较粗，亚毫秒级差异请以多次运行的相对趋势为准。
