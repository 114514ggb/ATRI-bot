# 向量检索性能问题与修改方案

> 本文只记录「问题结论 + 需要改哪里」的**修改计划**，不包含代码改动。
> 由 2026-12-08 实测得出，测试对象为 Bot 正在使用的数据库 `atri` 与
> `dengcao/Qwen3-Embedding-0.6B:F16`（ollama，1024 维）。

---

## 一、结论（一句话）

**`atri_memory` 的 HNSW 向量索引当前完全没有生效**，所有向量查询都在做全表
`Seq Scan`。原因是 PostgreSQL 默认 `random_page_cost = 4.0`（机械盘假设），
规划器认为全表扫描比走 HNSW 索引更便宜。

改一行配置后：**单次 hybrid_recall 从 ~97ms → ~3ms（33 倍）**，召回质量不变。

---

## 二、实测数据

### 环境

| 项目 | 值 |
|---|---|
| PostgreSQL | 18.6 (Ubuntu) |
| pgvector | 0.8.1 |
| pgroonga | 4.0.5 |
| `atri_memory` 行数 | 35,081（7 个群，无空向量） |
| 表大小 / HNSW 索引 | 551 MB / 321 MB |
| HNSW 参数 | `m=16`, `ef_construction=64`, `vector_cosine_ops` |
| 索引状态 | `indisvalid=true`, `indisready=true`（索引本身没问题） |
| `event` 平均长度 | 69.9 字符 |

### 1. 现状：索引没被使用

```
EXPLAIN ANALYZE
  SELECT memory_id FROM atri_memory
  WHERE (event_vector <=> $1::vector(1024)) <= 0.5
  ORDER BY event_vector <=> $1::vector(1024) LIMIT 10;

→ Seq Scan on atri_memory  (actual time=0.136..124.463 rows=5392)
  Buffers: shared hit=179,614        ← 相当于扫了约 1.2GB 缓冲
  Execution Time: 125.493 ms
```

强制走索引（`enable_seqscan=off`）只作为上界参考：

```
→ Index Scan using idx_atri_memory_vector
  Execution Time: 3.942 ms          ← 快 32 倍
```

### 2. 参数矩阵（关键证据）

| random_page_cost | hnsw.ef_search | 是否走 HNSW | 耗时 |
|---|---|---|---|
| 4（默认） | 100（默认） | ❌ Seq Scan | 97 ~ 108 ms |
| 4 | 20 | ✅ HNSW | 1.0 ms |
| 2.0 | 40 | ✅ HNSW | 1.4 ms |
| **1.1** | **40** | ✅ HNSW | **0.9 ~ 3.0 ms** |

> 只要 `random_page_cost` 降到 2.0 以下，索引立刻被选中；`hnsw.ef_search`
> 只影响索引内部的候选宽度，不影响是否走索引。

### 3. 完整 hybrid_recall（Bot 真实链路）

`MemoryRetriever.hybrid_recall()` 的整条 CTE SQL：

| 场景 | 现状 | 调参后 | 提升 |
|---|---|---|---|
| 单次 hybrid_recall | 99.6 ms | **3.0 ms** | 33× |
| 热门词（"亚托莉"/"主人"/"游戏"） | 109 ms | 5.0 ms | 22× |
| 16 并发吞吐 | 49 qps | **291 qps** | 6× |
| 端到端（embed + hybrid） | 134.6 ms | **30.8 ms** | 4.4× |

### 4. 召回质量（确认降 ef_search 无损）

以「禁用索引、暴力全扫 top10」为真值基准：

| ef_search | top-10 召回率 |
|---|---|
| 10 | 93.8% |
| 20 | 97.5% |
| **40** | **100.0%** |
| 100 | 100.0% |

→ `ef_search = 40` 已 100% 召回，默认的 100 只是更慢。

### 5. 其他子系统（均正常，无需改）

| 项目 | 实测 | 评价 |
|---|---|---|
| Embedding 单条（1024 维） | 25.8 ms | 正常 |
| Embedding 批量 | 8 条 288ms / 32 条 1210ms ≈ **26 条/秒** | ⚠️ 批量不涨吞吐（线性），是记忆提取的瓶颈，但**与本文索引问题无关** |
| pgroonga 全文 top40 | 0.5 ~ 1.6 ms | 很快 |
| pgroonga 热门词（"亚托莉" 2769 命中） | 30 ms | 排序开销，可接受 |
| 单条 INSERT（含 HNSW 维护） | 1.3 ~ 2.1 ms | 正常 |
| `executemany` 批量写入 | 1.2 ms/条 | 略优于单条 |
| `idx_atri_memory_event_pgroonga` 报 0 字节 | 正常 | pgroonga 数据在独立 groonga 存储；查询确实走了 Bitmap Index Scan |

---

## 三、要改的地方

### 改动 1（核心，必做）：建库脚本里的参数写法

**文件（两份内容一致，都要改）：**

- `assets/PostgreSQL基础.sql`
- `atribot/docs/PostgreSQL基础.sql`

**位置：** 文件开头的 `-- 启用扩展` 之后、`1. 清理与枚举定义` 之前。

**现状的写法（第 28-30 行附近）：**

```sql
-- 启用扩展
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pgroonga;

-- 向量索引配置
ALTER SYSTEM SET hnsw.ef_search = 100;
-- SELECT pg_reload_conf();
```

**要改成：**

```sql
-- 启用扩展
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pgroonga;

/* --------------------------------------------------------------------------
   向量检索性能参数（必须！否则 HNSW 索引形同虚设）

   PostgreSQL 默认 random_page_cost = 4.0（按机械硬盘假设），会让规划器认为
   “全表 Seq Scan + Top-N 排序”比“HNSW 索引随机访问”更便宜，导致向量查询
   完全不走 idx_atri_memory_vector（实测 35k 行：97ms → 3ms，快 30 倍以上）。

   用 ALTER DATABASE 而不是 ALTER SYSTEM：
     - 只影响本库，不污染同实例的其他数据库
     - 立即对新建立的连接生效，无需 reload / 重启
     - 无需超级用户（库所有者即可）
     - 若库名不是 atri，请替换为实际库名
   -------------------------------------------------------------------------- */
ALTER DATABASE atri SET random_page_cost = 1.1;   -- SSD 代价模型，HNSW 索引才会被选中
ALTER DATABASE atri SET hnsw.ef_search = 40;      -- 默认 100 偏大；40 已实测 top10 召回率 100%

-- 无法定位库名时，也可在本库内用角色级设置（等价效果）：
--   ALTER ROLE CURRENT_USER SET random_page_cost = 1.1;
--   ALTER ROLE CURRENT_USER SET hnsw.ef_search = 40;

-- 生效校验（重连后执行，应分别返回 1.1 与 40）：
--   SHOW random_page_cost;
--   SELECT current_setting('hnsw.ef_search', true);
```

**为什么去掉 `ALTER SYSTEM SET hnsw.ef_search = 100`：**

1. `ALTER SYSTEM` 是**实例级**的，污染同实例其他库；
2. 需要超级用户 + `pg_reload_conf()`，多一步易忘；
3. `100` 的值本身偏大（40 已 100% 召回）；
4. 它**没解决**真正的瓶颈 `random_page_cost`。

> 现状其实已经存在 `ALTER SYSTEM SET hnsw.ef_search = 100` 的残留
> （在 `/var/lib/postgresql/18/main/postgresql.auto.conf` 里），新方案的
> `ALTER DATABASE` 优先级高于 `ALTER SYSTEM`，会自动覆盖，无需手动清理。

### 改动 2（可选但推荐）：首次部署的初始化脚本

若项目有 Docker 部署的初始化脚本（`docker/db/` 目录），需要确认新建库时

- **顺序**：先 `CREATE DATABASE atri`，再连到 `atri` 执行 `ALTER DATABASE atri SET ...`
  （`ALTER DATABASE` 必须在目标库存在之后执行）；
- 本轮实测：在 **未安装 vector 扩展的库** 上也能成功 `ALTER DATABASE ... SET hnsw.ef_search`，
  不会报错，所以放在 `CREATE EXTENSION` 之前/之后都可以。

### 改动（可选）：老库的在线修复

已经存在的生产库不需要重建，直接执行一次即可（**无需重启、无需停机**）：

```sql
-- 连到 postgres 库执行
ALTER DATABASE atri SET random_page_cost = 1.1;
ALTER DATABASE atri SET hnsw.ef_search = 40;

-- 之后所有新建连接自动生效；已连接的旧连接需重连（Bot 重启即可）
```

校验（重连后）：

```sql
SHOW random_page_cost;                              -- 期望 1.1
SELECT current_setting('hnsw.ef_search', true);     -- 期望 40

-- 期望出现 "Index Scan using idx_atri_memory_vector"
EXPLAIN
SELECT memory_id FROM atri_memory
WHERE (event_vector <=> '[0.01,0.01,...]'::vector(1024)) <= 0.5
ORDER BY event_vector <=> '[0.01,0.01,...]'::vector(1024)
LIMIT 10;
```

### 改动（可选）：代码里做兜底

如果不希望依赖「部署时手改数据库」，可在 `AsyncPostgreSQL.create()` 的
`asyncpg.create_pool(...)` 里加 `server_settings`，让 Bot 自己带上参数：

```python
cls._pool = await asyncpg.create_pool(
    ...,
    server_settings={
        "random_page_cost": "1.1",
        "hnsw.ef_search": "40",
    },
)
```

注意事项（实测确认）：

- `random_page_cost` 是核心 GUC，可从 `pg_settings` 读到 `source`；
  建议**仅当 `source == 'default'` 时**才注入，避免覆盖 DBA 的设置。
- `hnsw.ef_search` **不在 `pg_settings` 视图里**（pgvector 的 GUC 未注册到该视图），
  只能用 `SELECT current_setting('hnsw.ef_search', true) IS NOT NULL` 探测是否存在
  （返回 `NULL` 说明本库没装 vector，应跳过）。
- 如果参数名写错但值不生效不会报错，容易静默失效，所以务必加校验日志。
- 传入 `server_settings` 的优先级**高于** `ALTER DATABASE`（实测：
  `ALTER DATABASE` 设 2.0、`server_settings` 设 1.1 → 实际生效 1.1）。

---

## 四、一句话验收标准

重连数据库后执行 `SHOW random_page_cost;` 返回 `1.1`，且 `EXPLAIN` 向量查询
计划里出现 `Index Scan using idx_atri_memory_vector`（不再是 `Seq Scan`）。

---