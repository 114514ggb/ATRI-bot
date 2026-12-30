import traceback
from logging import Logger
from typing import Optional

from atribot.core.db.async_postgresql import AsyncPostgreSQL
from atribot.core.service_container import container


class TokenManager:
    """Token 消耗统计日志与管理服务"""

    def __init__(self):
        self.log: Logger = container.get_by_type(Logger).getChild("Token")
        self.db:AsyncPostgreSQL = container.get("database")

    async def record_token_usage(
        self,
        user_id: Optional[int],
        group_id: Optional[int],
        prompt_tokens: int,
        completion_tokens: int,
        cache_hit_tokens: int,
        model_name: str
    ) -> bool:
        """记录 Token 使用量统计"""
        try:
            async with self.db as db:
                await db.execute_with_pool(
                    """
                    INSERT INTO token_statistics (user_id, group_id, model, prompt_tokens, completion_tokens, cache_hit_tokens)
                    VALUES ($1, $2, $3, $4, $5, $6)
                    """,
                    (user_id, group_id, model_name, prompt_tokens, completion_tokens, cache_hit_tokens)
                )
            return True
        except Exception as e:
            self.log.error(f"记录 token 消耗统计失败: {e}\n{traceback.format_exc()}")
            return False

    @staticmethod
    def _normalize_stats(row) -> dict:
        """把数据库汇总行归一化为统一字段（总量 = 输入 + 输出，缓存命中仅作子指标）"""
        if not row:
            return {"prompt_tokens": 0, "completion_tokens": 0, "cache_hit_tokens": 0, "total_tokens": 0}
        prompt_tokens = int(row["prompt_tokens"] or 0)
        completion_tokens = int(row["completion_tokens"] or 0)
        return {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "cache_hit_tokens": int(row["cache_hit_tokens"] or 0),
            "total_tokens": prompt_tokens + completion_tokens,
        }

    async def get_token_statistics(self, user_id: Optional[int] = None, group_id: Optional[int] = None) -> dict:
        """获取 Token 使用量统计"""
        try:
            query = """
            SELECT
                COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                COALESCE(SUM(cache_hit_tokens), 0) AS cache_hit_tokens
            FROM token_statistics WHERE 1=1
            """
            params = []
            if user_id is not None:
                params.append(user_id)
                query += f" AND user_id = ${len(params)}"
            if group_id is not None:
                params.append(group_id)
                query += f" AND group_id = ${len(params)}"
            async with self.db as db:
                row = await db.execute_with_pool(query, tuple(params), fetch_type="one")

            return self._normalize_stats(row)
        except Exception as e:
            self.log.error(f"获取 token 消耗统计失败: {e}\n{traceback.format_exc()}")
            return {"prompt_tokens": 0, "completion_tokens": 0, "cache_hit_tokens": 0, "total_tokens": 0}

    async def get_period_token_statistics(self, user_id: Optional[int] = None, group_id: Optional[int] = None, days: int = 30) -> dict:
        """获取指定时间范围内的 Token 使用量统计"""
        try:
            query = """
            SELECT
                COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                COALESCE(SUM(cache_hit_tokens), 0) AS cache_hit_tokens
            FROM token_statistics
            WHERE created_at >= NOW() - $1 * interval '1 day'
            """
            params = [days]
            if user_id is not None:
                params.append(user_id)
                query += f" AND user_id = ${len(params)}"
            if group_id is not None:
                params.append(group_id)
                query += f" AND group_id = ${len(params)}"

            async with self.db as db:
                row = await db.execute_with_pool(query, tuple(params), fetch_type="one")

            return self._normalize_stats(row)
        except Exception as e:
            self.log.error(f"获取时期 token 消耗统计失败: {e}\n{traceback.format_exc()}")
            return {"prompt_tokens": 0, "completion_tokens": 0, "cache_hit_tokens": 0, "total_tokens": 0}

    async def get_daily_token_breakdown(self, user_id: Optional[int] = None, group_id: Optional[int] = None, days: int = 7) -> list:
        """获取最近N天按天的消耗明细（总量由数据库直接计算）"""
        try:
            query = """
            SELECT
                DATE(created_at) AS date,
                COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                COALESCE(SUM(cache_hit_tokens), 0) AS cache_hit_tokens,
                COALESCE(SUM(prompt_tokens), 0) + COALESCE(SUM(completion_tokens), 0) AS total_tokens
            FROM token_statistics
            WHERE created_at >= CURRENT_DATE - $1 * interval '1 day'
            """
            params = [days]
            if user_id is not None:
                params.append(user_id)
                query += f" AND user_id = ${len(params)}"
            if group_id is not None:
                params.append(group_id)
                query += f" AND group_id = ${len(params)}"

            query += " GROUP BY DATE(created_at) ORDER BY DATE(created_at) ASC"

            async with self.db as db:
                rows = await db.execute_with_pool(query, tuple(params), fetch_type="all")
            return rows if rows else []
        except Exception as e:
            self.log.error(f"获取按日 token 消耗明细失败: {e}\n{traceback.format_exc()}")
            return []

    async def get_model_token_breakdown(self, user_id: Optional[int] = None, group_id: Optional[int] = None, days: int = 7) -> list:
        """获取最近N天按模型总量排行的消耗明细（数据库直接返回排名与占比）"""
        try:
            query = """
            WITH model_stats AS (
                SELECT
                    COALESCE(NULLIF(model, ''), '未知模型') AS model,
                    COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                    COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                    COALESCE(SUM(cache_hit_tokens), 0) AS cache_hit_tokens,
                    COALESCE(SUM(prompt_tokens), 0) + COALESCE(SUM(completion_tokens), 0) AS total_tokens
                FROM token_statistics
                WHERE created_at >= CURRENT_DATE - $1 * interval '1 day'
            """
            params = [days]
            if user_id is not None:
                params.append(user_id)
                query += f" AND user_id = ${len(params)}"
            if group_id is not None:
                params.append(group_id)
                query += f" AND group_id = ${len(params)}"

            query += """
                GROUP BY COALESCE(NULLIF(model, ''), '未知模型')
            )
            SELECT
                model,
                prompt_tokens,
                completion_tokens,
                cache_hit_tokens,
                total_tokens,
                DENSE_RANK() OVER (ORDER BY total_tokens DESC) AS rank,
                CASE
                    WHEN SUM(total_tokens) OVER () > 0
                    THEN ROUND(total_tokens * 100.0 / SUM(total_tokens) OVER (), 1)
                    ELSE 0
                END AS percent
            FROM model_stats
            ORDER BY total_tokens DESC, model ASC
            """
            async with self.db as db:
                rows = await db.execute_with_pool(query, tuple(params), fetch_type="all")
            return rows if rows else []
        except Exception as e:
            self.log.error(f"获取按模型 token 消耗明细失败: {e}\n{traceback.format_exc()}")
            return []
