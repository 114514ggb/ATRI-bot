"""Token 统计口径测试：总量 = 输入 + 输出，排行按总量倒序"""

import pytest

from atribot.LLMchat.token.token_manage import TokenManager


class _FakeDB:
    def __init__(self, rows=None):
        self.rows = rows or []
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute_with_pool(self, query, params=None, fetch_type="all"):
        self.calls.append((query, params, fetch_type))
        if fetch_type == "one":
            return self.rows[0] if self.rows else None
        return list(self.rows)


def _manager(db):
    manager = TokenManager.__new__(TokenManager)
    manager.log = type("Log", (), {"error": lambda *a, **k: None})()
    manager.db = db
    return manager


def test_normalize_stats_total_is_prompt_plus_completion():
    manager = TokenManager.__new__(TokenManager)
    stats = manager._normalize_stats(
        {
            "prompt_tokens": 1000,
            "completion_tokens": 250,
            "cache_hit_tokens": 800,
        }
    )
    assert stats == {
        "prompt_tokens": 1000,
        "completion_tokens": 250,
        "cache_hit_tokens": 800,
        "total_tokens": 1250,
    }


@pytest.mark.asyncio
async def test_period_statistics_adds_total_tokens_and_filters():
    db = _FakeDB([{"prompt_tokens": 120, "completion_tokens": 30, "cache_hit_tokens": 60}])
    manager = _manager(db)

    stats = await manager.get_period_token_statistics(user_id=10086, group_id=123456, days=30)

    assert stats["total_tokens"] == 150
    query, params, fetch_type = db.calls[0]
    assert "COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens" in query
    assert "COALESCE(SUM(completion_tokens), 0) AS completion_tokens" in query
    assert params == (30, 10086, 123456)
    assert fetch_type == "one"


@pytest.mark.asyncio
async def test_model_breakdown_ranks_by_total_tokens_in_database():
    rows = [
        {
            "model": "model-a",
            "prompt_tokens": 700,
            "completion_tokens": 200,
            "cache_hit_tokens": 100,
            "total_tokens": 900,
            "rank": 1,
            "percent": 75.0,
        }
    ]
    db = _FakeDB(rows)
    manager = _manager(db)

    result = await manager.get_model_token_breakdown(user_id=10086, days=7)

    assert result == rows
    query, params, fetch_type = db.calls[0]
    assert "AS total_tokens" in query
    assert "DENSE_RANK() OVER (ORDER BY total_tokens DESC)" in query
    assert "ORDER BY total_tokens DESC" in query
    assert "ORDER BY SUM(cache_hit_tokens)" not in query
    assert params == (7, 10086)
    assert fetch_type == "all"


@pytest.mark.asyncio
async def test_daily_breakdown_returns_total_tokens_from_database():
    db = _FakeDB([])
    manager = _manager(db)

    await manager.get_daily_token_breakdown(group_id=123456, days=7)

    query, params, _ = db.calls[0]
    assert "AS total_tokens" in query
    assert "COALESCE(SUM(cache_hit_tokens), 0) AS cache_hit_tokens" in query
    assert params == (7, 123456)
