import ast
import json
import re
from typing import Any

import json_repair

# 截断恢复时最多回退尝试的安全点数量
_MAX_SAFE_POINTS = 8

# 外层字符串二次编码最多递归解包层数
_MAX_UNWRAP_DEPTH = 3

# 匹配 Markdown 代码围栏（```json ... ``` / ```python ... ``` / ``` ... ```）
_FENCE_BLOCK_RE = re.compile(
    r"```(?:[a-zA-Z0-9_+-]+)?[ \t]*\r?\n(.*?)```|```(.*?)```",
    re.DOTALL,
)


def _next_non_ws(text: str, pos: int) -> tuple[int, str]:
    """跳过空白字符，返回首个非空白字符的下标及字符本身（越界返回空串）。"""
    n = len(text)
    while pos < n and text[pos] in " \t\r\n":
        pos += 1
    return pos, (text[pos] if pos < n else "")


def _skip_comments_and_ws(text: str, pos: int) -> tuple[int, str]:
    """在字符串外部跳过空白以及 `//`、`#`、`/* ... */` 注释。"""
    n = len(text)
    while pos < n:
        pos, ch = _next_non_ws(text, pos)
        if ch == "/" and pos + 1 < n and text[pos + 1] == "/":
            pos += 2
            while pos < n and text[pos] not in "\r\n":
                pos += 1
            continue
        if ch == "/" and pos + 1 < n and text[pos + 1] == "*":
            end_comment = text.find("*/", pos + 2)
            pos = (end_comment + 2) if end_comment >= 0 else n
            continue
        if ch == "#":
            pos += 1
            while pos < n and text[pos] not in "\r\n":
                pos += 1
            continue
        return pos, ch
    return n, ""


def _looks_like_next_key_or_end(text: str, pos: int) -> bool:
    """对象值遇到 `,` 后，前瞻后续是否紧跟合法的对象键名 + `:` 或对象尾 `}`。"""
    idx, ch = _skip_comments_and_ws(text, pos)
    if ch == "}":
        return True
    n = len(text)
    if ch in ('"', "'"):
        q = ch
        i = idx + 1
        while i < n:
            c = text[i]
            if c == "\\":
                i += 2
                continue
            if c == q:
                _, after_key = _skip_comments_and_ws(text, i + 1)
                return after_key == ":"
            if c in "\r\n":
                return False
            i += 1
        return False
    if ch and (ch.isalpha() or ch == "_"):
        i = idx + 1
        while i < n and (text[i].isalnum() or text[i] in "_-"):
            i += 1
        _, after_key = _skip_comments_and_ws(text, i)
        return after_key == ":"
    return False


def _is_structural_outer_boundary(text: str, pos: int) -> bool:
    """校验容器闭合符 `}` / `]` 之后是否处于合法的外部结构边界。"""
    _, after = _skip_comments_and_ws(text, pos)
    return after in ("", ",", "}", "]", "`")


def _closing_quote_leads_to_valid_obj_val_after(text: str, quote_pos: int) -> bool:
    """判断 OBJECT_VALUE 字符串中的引号是否为真正的结束引号。"""
    j, nxt = _skip_comments_and_ws(text, quote_pos + 1)
    if nxt == "":
        return True
    if nxt == "}":
        return _is_structural_outer_boundary(text, j + 1)
    if nxt == ",":
        return _looks_like_next_key_or_end(text, j + 1)
    return False


def _closing_quote_leads_to_valid_array_after(
    text: str, quote_pos: int, *, has_open_inner_quote: bool = False
) -> bool:
    """判断 ARRAY 字符串元素中的引号是否为真正的结束引号。

    解决的核心痛点：
    1. 字符串内含未转义引号且后跟方括号标签，如 `"根本没有"排UV的工人"这一号人。[ponder] ..."`
       -> 引号后不是 `,` / `]`，判定为内嵌裸引号并转义，避免 `[ponder]` 被拆为数组；
    2. 字符串内含 `[tag="val"] 后面还有话` -> `]` 后紧跟普通文本而非外部结构边界，判定为内嵌引号；
    3. 同一字符串内含逗号与另一组裸引号 `"他说"你好", "再见"也没说"`（此时 `has_open_inner_quote=True`）
       vs 当前字符串内部引号已成对闭合后紧接下一单行含裸引号元素（`has_open_inner_quote=False`）。
    """
    j, nxt = _skip_comments_and_ws(text, quote_pos + 1)
    if nxt == "":
        return True
    if nxt == "]":
        return _is_structural_outer_boundary(text, j + 1)
    if nxt != ",":
        return False

    k, elem_start = _skip_comments_and_ws(text, j + 1)
    if elem_start == "]":
        return _is_structural_outer_boundary(text, k + 1)
    if elem_start in ("{", "[", "-"):
        return True
    if elem_start.isdigit():
        return True
    for kw in ("true", "false", "null", "True", "False", "None"):
        if text.startswith(kw, k):
            end = k + len(kw)
            if end == len(text) or not (text[end].isalnum() or text[end] == "_"):
                return True
    if elem_start in ('"', "'"):
        # 逗号与下一引号之间存在换行，或当前字符串内并无未配对的裸引号：必然是下一个数组元素
        if "\n" in text[j + 1 : k] or not has_open_inner_quote:
            return True
        q2 = elem_start
        m = k + 1
        n = len(text)
        while m < n:
            ch = text[m]
            if ch == "\\":
                m += 2
                continue
            if ch in "\r\n":
                break
            if ch == q2:
                _, after_q2 = _skip_comments_and_ws(text, m + 1)
                if after_q2 in (",", "]", ""):
                    return True
                # 下一元素以连续双引号开头（句首引用词语）：`, ""会了..."`
                if m == k + 1:
                    return True
                return False
            m += 1
        return True
    return False


def _strip_trailing_comma(out: list[str]) -> None:
    """移除输出缓冲末尾（闭合 `}` / `]` 之前）多余的尾随逗号。"""
    j = len(out) - 1
    while j >= 0 and out[j] in (" ", "\t", "\r", "\n"):
        j -= 1
    if j >= 0 and out[j] == ",":
        out[j] = ""


def _scan_and_sanitize_object(
    text: str, start: int
) -> tuple[str | None, list[tuple[str, str]]]:
    """从 `start` 处的 `{` 起做上下文感知扫描，同步完成引号/Python字面量/注释/尾逗号修复。

    Args:
        text (str): 原始文本，`text[start]` 必须为 `{`
        start (int): 起始 `{` 下标

    Returns:
        tuple[str | None, list[tuple[str, str]]]:
            - 第 1 项：顶层 `{` 正常配对闭合时返回修复后的标准 JSON 字符串，否则为 None
            - 第 2 项：顶层未闭合（截断）时返回最近若干个安全点的 `(prefix_json, closers)`
    """
    out: list[str] = []
    # 栈元素取值: "OBJ_KEY" | "OBJ_COLON" | "OBJ_VAL" | "ARRAY"
    stack: list[str] = []
    raw_safe_points: list[tuple[int, str]] = []
    in_str = False
    str_quote = '"'
    str_role = ""  # "KEY" | "OBJ_VAL" | "ARR_ITEM" | ""
    inner_quote_parity = False
    i = start
    n = len(text)

    while i < n:
        c = text[i]
        if in_str:
            if c == "\\":
                if i + 1 < n:
                    nxt = text[i + 1]
                    if str_quote == "'" and nxt == "'":
                        out.append("'")
                        i += 2
                        continue
                    if nxt == '"':
                        out.append('\\"')
                        i += 2
                        continue
                    if nxt in ("\\", "/", "b", "f", "n", "r", "t"):
                        out.append("\\" + nxt)
                        i += 2
                        continue
                    if (
                        nxt == "u"
                        and i + 5 < n
                        and all(
                            ch in "0123456789abcdefABCDEF"
                            for ch in text[i + 2 : i + 6]
                        )
                    ):
                        out.append(text[i : i + 6])
                        i += 6
                        continue
                    # 非标准 JSON 转义（如 \d、Windows 路径 C:\Users）：保留字面反斜杠
                    out.append("\\\\" + nxt)
                    i += 2
                    continue
                out.append("\\\\")
                i += 1
                continue

            if c == '"' and str_quote == "'":
                out.append('\\"')
                i += 1
                continue
            if c == "\n":
                out.append("\\n")
                i += 1
                continue
            if c == "\r":
                out.append("\\r")
                i += 1
                continue
            if c == "\t":
                out.append("\\t")
                i += 1
                continue

            if c == str_quote:
                if str_role == "KEY":
                    _, nxt = _skip_comments_and_ws(text, i + 1)
                    is_closing = nxt == ":"
                elif str_role == "OBJ_VAL":
                    is_closing = _closing_quote_leads_to_valid_obj_val_after(text, i)
                elif str_role == "ARR_ITEM":
                    is_closing = _closing_quote_leads_to_valid_array_after(
                        text, i, has_open_inner_quote=inner_quote_parity
                    )
                else:
                    _, nxt = _skip_comments_and_ws(text, i + 1)
                    is_closing = nxt in ("", ",", "}", "]", ":")

                if is_closing:
                    out.append('"')
                    in_str = False
                    inner_quote_parity = False
                    if stack and stack[-1] == "OBJ_KEY":
                        stack[-1] = "OBJ_COLON"
                else:
                    out.append('\\"' if str_quote == '"' else "'")
                    inner_quote_parity = not inner_quote_parity
                i += 1
                continue

            out.append(c)
            i += 1
            continue

        # 字符串外部：跳过注释
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] not in "\r\n":
                i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "*":
            end_comment = text.find("*/", i + 2)
            i = (end_comment + 2) if end_comment >= 0 else n
            continue
        if c == "#" and stack:
            i += 1
            while i < n and text[i] not in "\r\n":
                i += 1
            continue

        if c in ('"', "'"):
            in_str = True
            str_quote = c
            top = stack[-1] if stack else ""
            if top == "OBJ_KEY":
                str_role = "KEY"
            elif top == "OBJ_VAL":
                str_role = "OBJ_VAL"
            elif top == "ARRAY":
                str_role = "ARR_ITEM"
            else:
                str_role = ""
            out.append('"')
            i += 1
            continue

        if c == "{":
            stack.append("OBJ_KEY")
            out.append("{")
        elif c == "}":
            if not stack or stack[-1] not in ("OBJ_KEY", "OBJ_COLON", "OBJ_VAL"):
                return None, []
            _strip_trailing_comma(out)
            stack.pop()
            out.append("}")
            if not stack:
                return "".join(out), []
            closers = "".join("]" if s == "ARRAY" else "}" for s in reversed(stack))
            raw_safe_points.append((len(out), closers))
        elif c == "[":
            stack.append("ARRAY")
            out.append("[")
        elif c == "]":
            if not stack or stack[-1] != "ARRAY":
                return None, []
            _strip_trailing_comma(out)
            stack.pop()
            out.append("]")
            if not stack:
                return None, []
            closers = "".join("]" if s == "ARRAY" else "}" for s in reversed(stack))
            raw_safe_points.append((len(out), closers))
        elif c == ":":
            if stack and stack[-1] == "OBJ_COLON":
                stack[-1] = "OBJ_VAL"
            out.append(":")
        elif c == ",":
            if stack and stack[-1] == "OBJ_VAL":
                stack[-1] = "OBJ_KEY"
            out.append(",")
        elif c in ("T", "F", "N"):
            matched = False
            for py_kw, js_kw in (("True", "true"), ("False", "false"), ("None", "null")):
                if text.startswith(py_kw, i):
                    end_kw = i + len(py_kw)
                    prev_ok = i == start or not (
                        text[i - 1].isalnum() or text[i - 1] == "_"
                    )
                    next_ok = end_kw == n or not (
                        text[end_kw].isalnum() or text[end_kw] == "_"
                    )
                    if prev_ok and next_ok:
                        out.append(js_kw)
                        i = end_kw
                        matched = True
                        break
            if not matched:
                out.append(c)
                i += 1
            continue
        else:
            # 支持无引号标识符键名，如 {actions: [...]}
            if stack and stack[-1] == "OBJ_KEY" and (c.isalpha() or c == "_"):
                k_end = i + 1
                while k_end < n and (text[k_end].isalnum() or text[k_end] in "_-"):
                    k_end += 1
                _, after_k = _skip_comments_and_ws(text, k_end)
                if after_k == ":":
                    out.append(f'"{text[i:k_end]}"')
                    stack[-1] = "OBJ_COLON"
                    i = k_end
                    continue
            out.append(c)
        i += 1

    # 顶层未闭合（截断）：截取最近安全点的已修复前缀供补齐闭合括号
    if raw_safe_points:
        recovered_points = [
            ("".join(out[:idx]), closers)
            for idx, closers in raw_safe_points[-_MAX_SAFE_POINTS:]
        ]
        return None, recovered_points
    return None, []


def _try_direct_parse_dict(candidate: str) -> dict[str, Any] | str | None:
    """尝试用标准 `json.loads` 或 `ast.literal_eval` 直接解析完整字面量。

    Returns:
        - `dict`: 直接得到字典
        - `str`: 被二次序列化包裹的内部字符串（供外层继续解包）
        - `None`: 无法直接无损解析
    """
    stripped = candidate.strip()
    if not stripped:
        return None

    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, (dict, str)):
            return parsed
    except json.JSONDecodeError:
        pass

    if stripped[0] in ("{", "'", '"'):
        try:
            literal = ast.literal_eval(stripped)
            if isinstance(literal, (dict, str)):
                return literal
        except (ValueError, SyntaxError, MemoryError, RecursionError):
            pass

    return None


def _unwrap_candidate_text(text: str) -> dict[str, Any] | str:
    """若输入本身是被引号包裹/二次转义的 JSON 字符串，先递归解包最多 `_MAX_UNWRAP_DEPTH` 层。"""
    current = text
    for _ in range(_MAX_UNWRAP_DEPTH):
        direct = _try_direct_parse_dict(current)
        if isinstance(direct, dict):
            return direct
        if isinstance(direct, str) and direct != current:
            current = direct
            continue
        break
    return current


def _iter_fenced_blocks(text: str) -> list[str]:
    """提取文本中所有 Markdown 围栏代码块内容。"""
    blocks: list[str] = []
    for match in _FENCE_BLOCK_RE.finditer(text):
        body = match.group(1) if match.group(1) is not None else match.group(2)
        if body and body.strip():
            blocks.append(body.strip())
    return blocks


def _parse_object_from_segment(segment: str) -> dict[str, Any] | None:
    """从单个候选文本段中提取并修复 JSON 对象。"""
    unwrapped = _unwrap_candidate_text(segment)
    if isinstance(unwrapped, dict):
        return unwrapped

    work = unwrapped
    brace = work.find("{")
    if brace < 0:
        return None

    sanitized, safe_points = _scan_and_sanitize_object(work, brace)
    if sanitized is not None:
        try:
            parsed = json.loads(sanitized)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass

        try:
            repaired = json_repair.loads(sanitized)
            if isinstance(repaired, dict):
                return repaired
        except Exception:
            pass

    # 顶层未闭合（例如 max_tokens 截断）：从最新安全闭合点回退并补齐括号
    for prefix, closers in reversed(safe_points):
        if not isinstance(prefix, str):
            continue
        candidate = prefix.rstrip()
        if candidate.endswith(","):
            candidate = candidate[:-1]
        try:
            parsed = json.loads(candidate + closers)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed

    # 兜底：结构错乱但非简单截断时，尝试对从 `{` 起的子串做 json_repair
    try:
        repaired = json_repair.loads(work[brace:])
        if isinstance(repaired, dict):
            return repaired
        if isinstance(repaired, str) and "{" in repaired:
            nested = _unwrap_candidate_text(repaired)
            if isinstance(nested, dict):
                return nested
    except Exception:
        pass

    return None


def extract_json_from_text(text: str) -> dict[str, Any] | str:
    """尝试将 LLM 输出文本中的 JSON（或类 Python 字典）解析为 `dict`。

    解析管线（按优先级）：
    1. 尝试直接解析（`json.loads` / `ast.literal_eval`），支持最多 3 层二次转义字符串解包。
    2. 优先在 ```json / ``` 代码围栏块内做上下文感知扫描修复（自动转义字符串内未转义裸引号、
       转换单引号定界符、`True`/`False`/`None`、无引号键名、注释与尾随逗号），再用 `json.loads`
       或 `json_repair` 解析。
    3. 若无围栏代码块或块内无对象，对全文首个 `{` 执行同样的扫描修复与截断安全点恢复
       （保留已完成元素、丢弃被 `max_tokens` 截断的尾部残片）。
    4. 全部失败时原样返回输入文本 `text`。

    Args:
        text (str): 包含可能 JSON 内容的原始文本

    Returns:
        dict[str, Any] | str: 解析成功返回字典，失败时返回原始文本
    """
    if not text or not text.strip():
        return text

    unwrapped = _unwrap_candidate_text(text)
    if isinstance(unwrapped, dict):
        return unwrapped

    working_text = unwrapped

    # 优先尝试 Markdown 围栏块（包括围栏内再次包了一层字符串字面量的情况）
    for block in _iter_fenced_blocks(working_text):
        parsed = _parse_object_from_segment(block)
        if parsed is not None:
            return parsed

    # 未命中闭合围栏（如无围栏，或围栏本身因截断未闭合 ```）：去掉开头残留围栏后从首个 `{` 解析
    stripped = working_text.strip()
    if stripped.startswith("```"):
        first_nl = stripped.find("\n")
        if first_nl >= 0:
            stripped = stripped[first_nl + 1 :]
        else:
            stripped = stripped[3:]

    parsed = _parse_object_from_segment(stripped)
    if parsed is not None:
        return parsed

    return text
