"""存储层文本最小无损清洗工具

平台侧传入的文本混入未截断的二进制数据时，可能包含 PostgreSQL 在物理层硬性禁止的非法码点：
1. NUL 空字节 ``U+0000``（原生 ``\\x00`` 或 JSON 字符串中的 ``\\u0000`` 转义）；
2. 孤立的半截 UTF-16 代理码点 ``U+D800``–``U+DFFF``（原生孤立 surrogate 字符或 JSON 中未成对的代理转义）。

其余所有合法 Unicode 字符（包括 ``0x01``–``0x1F`` 控制字符、RTL 标记、特殊符号、Emoji、
成对合法 JSON 代理对以及用户正常输入的字面文本 ``\\\\u0000``）均 100% 原样保留。
本模块仅在数据库写入因字符编码错误失败时按需调用，正常路径不做任何处理。
"""

import re
from typing import Any

# 原生非法字符：U+0000 或 UTF-16 代理区 U+D800-U+DFFF（Python str 中出现的 surrogate 必为孤立非法码点）
_RAW_ILLEGAL_CHAR_RE = re.compile(r"[\x00\ud800-\udfff]")

# 匹配前导偶数个反斜杠 group(1) + 连续的 (\u0000 | \uD800-\uDFFF)+ 转义序列 group(2)
_JSON_ILLEGAL_ESCAPE_RUN_RE = re.compile(
    r"(?<!\\)((?:\\\\)*)((?:\\u(?:0000|[dD][89a-fA-F][0-9a-fA-F]{2}))+)"
)
_SINGLE_UNICODE_ESCAPE_RE = re.compile(r"\\u([0-9a-fA-F]{4})")


def _sanitize_str(value: str) -> tuple[str, int]:
    """清洗单个字符串并返回 ``(清洗后字符串, 移除的非法码点/转义个数)``"""
    value, removed = _RAW_ILLEGAL_CHAR_RE.subn("", value)
    if "\\u" not in value:
        return value, removed

    def _replace_run(match: re.Match[str]) -> str:
        nonlocal removed
        tokens = _SINGLE_UNICODE_ESCAPE_RE.findall(match.group(2))
        kept: list[str] = []
        idx = 0
        total = len(tokens)

        while idx < total:
            hex_code = tokens[idx]
            code = int(hex_code, 16)
            # 高代理 U+D800..U+DBFF 紧跟低代理 U+DC00..U+DFFF：合法代理对，成对保留
            if 0xD800 <= code <= 0xDBFF and idx + 1 < total:
                next_hex = tokens[idx + 1]
                if 0xDC00 <= int(next_hex, 16) <= 0xDFFF:
                    kept.append(f"\\u{hex_code}\\u{next_hex}")
                    idx += 2
                    continue
            removed += 1
            idx += 1

        return match.group(1) + "".join(kept)

    return _JSON_ILLEGAL_ESCAPE_RUN_RE.sub(_replace_run, value), removed


def sanitize_text(value: str) -> str:
    """仅删除 PostgreSQL 物理禁止的 NUL(``U+0000``) 与孤立 UTF-16 代理码点，其余字符全部原样保留。"""
    cleaned, _ = _sanitize_str(value)
    return cleaned


def sanitize_db_params(params: Any) -> tuple[Any, int]:
    """递归清洗数据库参数中字符串的非法码点（支持 str / tuple / list / dict）"""
    if isinstance(params, str):
        return _sanitize_str(params)

    if isinstance(params, (tuple, list)):
        removed = 0
        cleaned_items: list[Any] = []
        for item in params:
            cleaned_item, item_removed = sanitize_db_params(item)
            cleaned_items.append(cleaned_item)
            removed += item_removed
        return (type(params)(cleaned_items), removed) if removed else (params, 0)

    if isinstance(params, dict):
        removed = 0
        cleaned_dict: dict[Any, Any] = {}
        for key, value in params.items():
            cleaned_key, key_removed = sanitize_db_params(key)
            cleaned_value, value_removed = sanitize_db_params(value)
            cleaned_dict[cleaned_key] = cleaned_value
            removed += key_removed + value_removed
        return (cleaned_dict, removed) if removed else (params, 0)

    return params, 0
