# 数据库表结构改动记录

本文件集中记录对数据库表结构的所有改动。每次修改表结构时，需同时：

1. 在 `atribot/core/db/schema_migration.py` 的 `MIGRATIONS` 注册表中追加一条迁移记录（幂等，可重复执行）。
2. 在本文件追加一条改动说明。
3. 若涉及新库初始化，同步更新 `docker/db/info.sql` 与 `docker/db/init/01-init.sh` 中的建表语句。

> 迁移在数据库连接池创建后（`AsyncPostgreSQL.initialize()`）自动执行，失败只记 warning，不阻断启动。

---

## 001 - chat_context 表新增 play_role 列

- **日期**：2026-09-12
- **目的**：持久化 `/chat role <人设>` 切换的人设名称，使 Bot 重启后仍能按名字载入人设（无则使用默认人设）。
- **改动**：`chat_context` 表新增 `play_role VARCHAR(255)` 列，存储人设名称。
- **SQL**：

```sql
ALTER TABLE chat_context
ADD COLUMN IF NOT EXISTS play_role VARCHAR(255);
```

- **说明**：该列可为 `NULL`（旧数据无值），读取时若为空或不在人设列表内则回退默认人设。切换人设时通过 `save_user_role` / `save_group_role` 立即持久化。

---

## 002 - atri_memory 表新增 created_at DESC 索引

- **日期**：2026-09-17
- **目的**：加速无向量浏览查询（`query_memories` 的 `query_vector=None` 路径，即 `/查记忆` 无文本与 memory_search 工具无问题时按 `created_at DESC` 取最近记忆）。此前所有索引都无法提供该排序，必然全表扫描 + Top-N 排序。
- **改动**：新增普通 btree 索引 `idx_atri_memory_created (created_at DESC)`。
- **SQL**：

```sql
CREATE INDEX IF NOT EXISTS idx_atri_memory_created
ON atri_memory (created_at DESC);
```

---

## 003 - 设置向量检索性能参数（random_page_cost / hnsw.ef_search）

- **日期**：2026-12-16
- **目的**：PostgreSQL 默认 `random_page_cost = 4.0`（机械盘假设），规划器认为全表 `Seq Scan` 比走 HNSW 索引更便宜，导致 `idx_atri_memory_vector` 完全未被使用（实测 35k 行：97ms → 3ms）。同时把 `hnsw.ef_search` 从 100 降到 40（实测 top-10 召回率仍为 100%）。
- **改动**：使用 `ALTER DATABASE <当前库>` 设置两个库级参数，只影响当前库、对新连接立即生效，不再使用实例级 `ALTER SYSTEM SET hnsw.ef_search = 100`。
- **SQL**：

```sql
DO $$
DECLARE dbname text := current_database();
BEGIN
    EXECUTE format('ALTER DATABASE %I SET random_page_cost = 1.1', dbname);
    EXECUTE format('ALTER DATABASE %I SET hnsw.ef_search = 40', dbname);
END $$;
```

- **说明**：
  - 迁移通过 `pg_db_role_setting` 检查当前库是否已设置这两个值，已设置则跳过，幂等可重复执行。
  - 动态取 `current_database()` 执行，兼容 Docker 中自定义的 `ATRI_DB_NAME`。
  - 数据库级参数对**新建连接**生效；迁移执行时连接池可能已建立旧连接，Bot 重启（或重连）后生效。
  - 同步更新了新建库脚本：`docker/db/info.sql`、`docker/db/init/01-init.sh`、`atribot/docs/PostgreSQL基础.sql`。
  - 校验（重连后）：`SHOW random_page_cost;` 返回 `1.1`，`SELECT current_setting('hnsw.ef_search', true);` 返回 `40`；`EXPLAIN` 向量查询应出现 `Index Scan using idx_atri_memory_vector`。