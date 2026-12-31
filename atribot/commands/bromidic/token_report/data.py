"""把 /token 的两组查询结果转换为卡片和环图共用的统计数据。"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace

TOP_MODELS = 3


@dataclass(frozen=True, slots=True)
class Usage:
    total: int
    prompt: int
    output: int
    cached: int | None
    cache_prompt: int
    model: str = ""
    share: float = 0.0
    is_other: bool = False

    @property
    def uncached(self) -> int | None:
        """只统计确实记录了缓存信息的请求，旧记录不能当作全部未命中。"""
        return self.cache_prompt - self.cached if self.cached is not None else None

    @property
    def unknown(self) -> int:
        return self.prompt - self.cache_prompt

    @property
    def hit_rate(self) -> float | None:
        return self.cached * 100 / self.cache_prompt if self.cached is not None else None


@dataclass(frozen=True, slots=True)
class TokenReport:
    period: Usage
    models: tuple[Usage, ...]
    week_total: int


def _usage(row: Mapping, *, by_model: bool = False) -> Usage:
    prompt = int(row.get("prompt_tokens") or 0)
    output = int(row.get("completion_tokens") or 0)
    total = row.get("total_tokens")
    if total is None and by_model:
        total = row.get("model_total")

    if "cache_prompt_tokens" in row:
        cache_prompt = int(row.get("cache_prompt_tokens") or 0)
        raw_cached = row.get("cached_tokens", row.get("cache_hit_tokens"))
    elif "cache_hit_tokens" in row:
        # 上游 token_statistics 直接存储 cache_hit_tokens（与 prompt_tokens 同口径汇总）。
        cache_prompt = prompt
        raw_cached = row.get("cache_hit_tokens")
    else:
        cache_prompt = 0
        raw_cached = None

    cached = int(raw_cached) if raw_cached is not None else None
    if cached is None or not (0 < cache_prompt <= prompt and 0 <= cached <= cache_prompt):
        cache_prompt, cached = 0, None

    return Usage(
        total=int(total) if total is not None else prompt + output,
        prompt=prompt,
        output=output,
        cached=cached,
        cache_prompt=cache_prompt,
        model=str(row.get("model") or "未知模型") if by_model else "",
    )


def _others(rows: list[Usage]) -> Usage:
    # 合并后再算命中率，不能对各模型的百分比取平均。
    cache_prompt = sum(row.cache_prompt for row in rows)
    return Usage(
        total=sum(row.total for row in rows),
        prompt=sum(row.prompt for row in rows),
        output=sum(row.output for row in rows),
        cached=sum(row.cached or 0 for row in rows) if cache_prompt else None,
        cache_prompt=cache_prompt,
        model="其它模型",
        is_other=True,
    )


def build_report(period_stats: Mapping, model_stats: Iterable[Mapping]) -> TokenReport:
    """保留原始查询数据，按近 7 天的完整用量计算各行占比。"""
    rows = sorted(
        (_usage(row, by_model=True) for row in model_stats),
        key=lambda row: (-row.total, row.model),
    )
    if len(rows) > TOP_MODELS:
        rows[TOP_MODELS:] = [_others(rows[TOP_MODELS:])]
    week_total = sum(row.total for row in rows)
    models = tuple(replace(row, share=row.total * 100 / week_total if week_total else 0.0) for row in rows)
    return TokenReport(period=_usage(period_stats), models=models, week_total=week_total)
