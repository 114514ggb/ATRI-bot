from atribot.LLMchat.token.usage_utils import (
    accumulate_usage,
    extract_cache_hit_tokens,
    normalize_usage,
)


def test_extract_cache_hit_tokens_supports_provider_shapes() -> None:
    assert extract_cache_hit_tokens(
        {"prompt_tokens_details": {"cached_tokens": 12}}
    ) == 12
    assert extract_cache_hit_tokens({"prompt_cache_hit_tokens": 8}) == 8
    assert extract_cache_hit_tokens({"cache_read_input_tokens": 5}) == 5
    assert extract_cache_hit_tokens({"cache_hit_tokens": 3}) == 3
    assert extract_cache_hit_tokens(None) == 0
    assert extract_cache_hit_tokens({"prompt_tokens": 10}) == 0


def test_accumulate_usage_sums_all_rounds() -> None:
    total: dict[str, int] | None = None
    total = accumulate_usage(
        total,
        {
            "prompt_tokens": 10,
            "completion_tokens": 4,
            "total_tokens": 14,
            "prompt_tokens_details": {"cached_tokens": 3},
        },
    )
    total = accumulate_usage(
        total,
        {
            "prompt_tokens": 20,
            "completion_tokens": 6,
            "total_tokens": 26,
            "prompt_cache_hit_tokens": 8,
        },
    )

    assert total == {
        "prompt_tokens": 30,
        "completion_tokens": 10,
        "total_tokens": 40,
        "cache_hit_tokens": 11,
    }


def test_normalize_usage_extracts_cache_hit_from_existing_total() -> None:
    normalized = normalize_usage(
        {
            "prompt_tokens": 10,
            "completion_tokens": 2,
            "total_tokens": 12,
            "cache_hit_tokens": 6,
        }
    )
    assert normalized["cache_hit_tokens"] == 6
    assert normalized["total_tokens"] == 12
