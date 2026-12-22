"""存储层最小无损清洗与 AsyncPostgreSQL 编码异常重试单元测试"""

import json
import logging
from typing import Any

import pytest
from asyncpg.exceptions import (
    CharacterNotInRepertoireError,
    DataError,
    InvalidTextRepresentationError,
    UntranslatableCharacterError,
)

from atribot.common_utils.text_sanitize import sanitize_db_params, sanitize_text
from atribot.core.db.async_postgresql import AsyncPostgreSQL


def test_preserves_all_valid_unicode_and_control_chars() -> None:
    """除 NUL 与孤立代理外，控制字符(0x01-0x1f)、RTL 标记、颜文字、Emoji 均 100% 原样保留"""
    # 复现真实报错日志中的花式群名片（仅末尾 \x00 属于非法字节，其余 \x07/\x1e/\x12/\x1c/\x10/\u2067/\u202d 均合法）
    fancy_card = "\n\t\n\x07$\xff\u0100B \n\x1e\x12\x1c星火燃愿\u3000\u2067~喵\u2067\u202d\x10\x00"
    expected = "\n\t\n\x07$\xff\u0100B \n\x1e\x12\x1c星火燃愿\u3000\u2067~喵\u2067\u202d\x10"

    cleaned, removed = sanitize_db_params(fancy_card)
    assert cleaned == expected
    assert removed == 1

    # 完全合法的任意字符不应触发任何修改（保持原对象引用且 removed == 0）
    valid_all = "Hello 𠀀 😀 (◕ ω＜)☆ \x01\x07\x1b\x1f \u2067\u202d"
    same_val, zero_removed = sanitize_db_params((123, valid_all))
    assert zero_removed == 0
    assert same_val[1] is valid_all


def test_cleans_json_escaped_nul_without_touching_literal_backslash_u0000() -> None:
    """json.dumps(ensure_ascii=True/False) 产出的 JSON \u0000 转义被清除，但用户输入的字面量 '\\u0000' 必须保留"""
    payload = [
        {
            "role": "user",
            "sender_card": "星火\x07\x10\x00",
            "literal_discuss": r"PostgreSQL 报错 \u0000 和 \\u0000 测试",
        }
    ]

    for ensure_ascii in (True, False):
        dumped = json.dumps(payload, ensure_ascii=ensure_ascii)
        assert "\\u0000" in dumped

        cleaned, removed = sanitize_db_params(dumped)
        assert removed == 1

        parsed = json.loads(cleaned)
        assert parsed[0]["sender_card"] == "星火\x07\x10"
        assert parsed[0]["literal_discuss"] == r"PostgreSQL 报错 \u0000 和 \\u0000 测试"


def test_preserves_valid_surrogate_pairs_and_strips_lone_surrogates() -> None:
    """合法 UTF-16 高低代理对原样保留，孤立代理码点（原生或 JSON 转义）被安全剥离"""
    # 1. JSON 字符串：含合法代理对 \ud83d\ude00 (😀)，以及孤立高代理 \ud83d、孤立低代理 \ude00、以及字面量 \\ud83d
    raw_json = r'{"emoji": "\ud83d\ude00", "broken_hi": "A\ud83dB", "broken_lo": "C\ude00D", "chained": "\ud83d\ud83d\ude00", "literal": "\\ud83d"}'
    cleaned_json, removed = sanitize_db_params(raw_json)
    assert removed == 3  # broken_hi(1) + broken_lo(1) + chained 首个孤立高代理(1)

    parsed = json.loads(cleaned_json)
    assert parsed["emoji"] == "😀"
    assert parsed["broken_hi"] == "AB"
    assert parsed["broken_lo"] == "CD"
    assert parsed["chained"] == "😀"
    assert parsed["literal"] == r"\ud83d"

    # 2. Python 原生字符串中的孤立 surrogate（无法 encode utf-8）
    broken_py_str = "前缀\ud83d后缀\x00"
    with pytest.raises(UnicodeEncodeError):
        broken_py_str.encode("utf-8")

    fixed = sanitize_text(broken_py_str)
    assert fixed == "前缀后缀"
    assert fixed.encode("utf-8") == "前缀后缀".encode("utf-8")


class _FakeConn:
    """模拟真实 asyncpg.Connection + PostgreSQL：还原全部 4 种真实异常"""

    def __init__(self) -> None:
        self.execute_calls: list[tuple[str, tuple[Any, ...]]] = []
        self.executemany_calls: list[tuple[str, list[tuple[Any, ...]]]] = []

    @staticmethod
    def _validate_param(val: Any) -> None:
        if not isinstance(val, str):
            return
        # 1. asyncpg Cython 编码器遇到原生孤立 surrogate -> 抛 asyncpg.exceptions.DataError (cause=UnicodeEncodeError)
        try:
            val.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise DataError(f"invalid input for query argument: {exc}") from exc
        # 2. 原生 NUL -> PG 22021 CharacterNotInRepertoireError
        if "\x00" in val:
            raise CharacterNotInRepertoireError('invalid byte sequence for encoding "UTF8": 0x00')
        # 3. JSONB 解析侧：
        #    - 孤立代理转义 \ud83d -> PG 22P02 InvalidTextRepresentationError
        #    - 未转义 \u0000 -> PG 22P05 UntranslatableCharacterError
        if val.startswith(("[", "{")):
            def _check_jsonb_node(node: Any) -> None:
                if isinstance(node, str):
                    for ch in node:
                        if 0xD800 <= ord(ch) <= 0xDFFF:
                            raise InvalidTextRepresentationError(
                                "invalid input syntax for type json"
                            )
                    if "\x00" in node:
                        raise UntranslatableCharacterError("不支持的 Unicode 转义序列")
                elif isinstance(node, list):
                    for item in node:
                        _check_jsonb_node(item)
                elif isinstance(node, dict):
                    for k, v in node.items():
                        _check_jsonb_node(k)
                        _check_jsonb_node(v)

            _check_jsonb_node(json.loads(val))

    async def execute(self, query: str, *args: Any) -> str:
        self.execute_calls.append((query, args))
        for arg in args:
            self._validate_param(arg)
        return "INSERT 0 1"

    async def executemany(self, query: str, args_list: list[tuple[Any, ...]]) -> None:
        self.executemany_calls.append((query, list(args_list)))
        for row in args_list:
            for arg in row:
                self._validate_param(arg)


def _make_db() -> AsyncPostgreSQL:
    inst = object.__new__(AsyncPostgreSQL)
    inst.log = logging.getLogger("atri-test.DB")
    inst._watchdog_task = None
    return inst


@pytest.mark.parametrize("ensure_ascii", [True, False])
async def test_executemany_and_execute_retry_on_untranslatable_jsonb_nul(ensure_ascii: bool) -> None:
    """复现线上 chat_context 批量保存与单条保存遇到 UntranslatableCharacterError 时的清洗重试"""
    db = _make_db()
    conn = _FakeConn()

    dirty_context = [
        {
            "role": "user",
            "content": 'sender_card="\x07\x10\x00星火\u2067~喵" 讨论字面量 \\u0000',
        }
    ]
    json_param = json.dumps(dirty_context, ensure_ascii=ensure_ascii)

    # 批量 executemany 重试
    await db._executemany_with_retry(
        conn,  # type: ignore[arg-type]
        "INSERT INTO chat_context VALUES ($1, NULL, $2)",
        [(2925774824, json_param)],
    )
    assert len(conn.executemany_calls) == 2
    saved_batch_payload = json.loads(conn.executemany_calls[-1][1][0][1])
    assert saved_batch_payload[0]["content"] == 'sender_card="\x07\x10星火\u2067~喵" 讨论字面量 \\u0000'

    # 单条 execute 重试
    await db._execute_with_retry(
        conn,  # type: ignore[arg-type]
        "INSERT INTO chat_context VALUES ($1, NULL, $2)",
        (2925774824, json_param),
        None,
    )
    assert len(conn.execute_calls) == 2
    saved_single_payload = json.loads(conn.execute_calls[-1][1][1])
    assert saved_single_payload[0]["content"] == 'sender_card="\x07\x10星火\u2067~喵" 讨论字面量 \\u0000'


async def test_execute_retry_on_raw_surrogate_and_jsonb_lone_surrogate() -> None:
    """覆盖真实 PG 的 asyncpg.DataError 与 JSONB InvalidTextRepresentationError 重试"""
    db = _make_db()

    # 1. 原生孤立 surrogate (asyncpg DataError) + JSONB 孤立代理转义 (InvalidTextRepresentationError)
    conn = _FakeConn()
    await db._execute_with_retry(
        conn,  # type: ignore[arg-type]
        "INSERT INTO _t VALUES ($1, $2)",
        ("正常文字\ud83d结尾", r'[{"lone": "A\ud83dB", "ok": "\ud83d\ude00"}]'),
        None,
    )
    assert len(conn.execute_calls) == 2
    assert conn.execute_calls[-1][1][0] == "正常文字结尾"
    assert json.loads(conn.execute_calls[-1][1][1]) == [{"lone": "AB", "ok": "😀"}]

    # 2. 仅 JSONB 含孤立代理转义 (InvalidTextRepresentationError)
    conn2 = _FakeConn()
    await db._execute_with_retry(
        conn2,  # type: ignore[arg-type]
        "INSERT INTO _t VALUES ($1)",
        (r'[{"lone": "X\ud83dY"}]',),
        None,
    )
    assert len(conn2.execute_calls) == 2
    assert json.loads(conn2.execute_calls[-1][1][0]) == [{"lone": "XY"}]
