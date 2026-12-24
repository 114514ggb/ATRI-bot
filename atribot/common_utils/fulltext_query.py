"""全文检索查询清洗与关键词提取工具

基于公开停用词数据集 `stopwords-iso`（MIT License，中英文词表存放于
``atribot/common_utils/data/stopwords_{zh,en}.txt``）与 ``pyahocorasick`` AC 自动机，
将自然语言查询文本清洗为 PGroonga ``&@~`` 支持的多关键词 ``OR`` 查询表达式。
"""
import re
from functools import lru_cache
from pathlib import Path

import ahocorasick

_DATA_DIR = Path(__file__).resolve().parent / "data"
_ZH_STOPWORDS_PATH = _DATA_DIR / "stopwords_zh.txt"
_EN_STOPWORDS_PATH = _DATA_DIR / "stopwords_en.txt"

_CJK_WORD_RE = re.compile(r"^[\u4e00-\u9fff]+$")
_TOKEN_BLOCK_RE = re.compile(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]+")
_PGROONGA_SPECIAL_CHARS_RE = re.compile(r'["\'()+\-*~<>:@\\/\[\]{}|^!?&$%=,;]+')

_CJK_BOUNDARY_PARTICLES: frozenset[str] = frozenset(
    "的了呢吗吧啊呀哦嘛着过之乎哉焉兮呗啦哇哟喔哩把被让给对向从跟与和或及在"
)

# 口语聊天高频提问词补充
_EXTRA_CHAT_PHRASE_STOPWORDS: tuple[str, ...] = (
    "有没有",
    "是不是",
    "能不能",
    "可不可以",
    "什么时候",
    "请问",
    "记得",
    "告诉",
    "一下",
)


def _read_word_lines(path: Path) -> list[str]:
    """读取停用词表文件并过滤空行与注释行。

    Args:
        path: 词表文件的绝对路径。

    Returns:
        list[str]: 去除首尾空白后的非空词条列表；文件不存在时返回空列表。
    """
    if not path.is_file():
        return []
    return [
        line
        for raw in path.read_text(encoding="utf-8").splitlines()
        if (line := raw.strip()) and not line.startswith("#")
    ]


@lru_cache(maxsize=1)
def load_stopwords() -> tuple[frozenset[str], frozenset[str], ahocorasick.Automaton]:
    """加载公开中英文停用词表并构建多字中文停用词 AC 自动机。

    Returns:
        (all_stopwords_lower, zh_single_stopwords, zh_multi_automaton)
    """
    zh_words = _read_word_lines(_ZH_STOPWORDS_PATH)
    en_words = _read_word_lines(_EN_STOPWORDS_PATH)

    all_stopwords: set[str] = {w.lower() for w in en_words}
    zh_single: set[str] = set()
    automaton = ahocorasick.Automaton()
    multi_count = 0

    for word in (*zh_words, *_EXTRA_CHAT_PHRASE_STOPWORDS):
        all_stopwords.add(word.lower())
        if not _CJK_WORD_RE.fullmatch(word):
            continue
        if len(word) == 1:
            zh_single.add(word)
        else:
            automaton.add_word(word, len(word))
            multi_count += 1

    if multi_count > 0:
        automaton.make_automaton()

    return frozenset(all_stopwords), frozenset(zh_single), automaton


def _strip_zh_phrase_stopwords(block: str, automaton: ahocorasick.Automaton) -> list[str]:
    """利用 AC 自动机最长不重叠匹配剥离中文块中的多字停用词，再按高频单字虚词切分。

    Args:
        block: 纯中文连续字符片段。
        automaton: 已构建完成的多字中文停用词 AC 自动机。

    Returns:
        list[str]: 剥离多字停用词与单字边界虚词后的中文子片段列表。
    """
    if len(automaton) > 0:
        chars: list[str] | None = None
        last_end = -1
        for end_idx, length in automaton.iter_long(block):
            start_idx = end_idx - length + 1
            if start_idx >= last_end:
                if chars is None:
                    chars = list(block)
                chars[start_idx : end_idx + 1] = [" "] * length
                last_end = end_idx + 1
        if chars is not None:
            block = "".join(chars)

    pieces: list[str] = []
    buf: list[str] = []
    for ch in block:
        if ch.isspace() or ch in _CJK_BOUNDARY_PARTICLES:
            if buf:
                pieces.append("".join(buf))
                buf.clear()
        else:
            buf.append(ch)
    if buf:
        pieces.append("".join(buf))
    return pieces


def extract_fulltext_terms(query_text: str, max_terms: int = 16) -> list[str]:
    """从自然语言查询中提取去停用词后的检索词项列表。

    Args:
        query_text: 原始自然语言查询文本（超过 200 字符会自动截断）。
        max_terms: 最多提取的不重复词项数量，默认 16。

    Returns:
        list[str]: 按出现顺序去重后的检索关键词与中文二元切分词项列表。
    """
    raw = (query_text or "").strip()[:200]
    if not raw:
        return []

    all_stopwords, zh_single, automaton = load_stopwords()
    blocks = _TOKEN_BLOCK_RE.findall(_PGROONGA_SPECIAL_CHARS_RE.sub(" ", raw))

    terms: list[str] = []
    seen: set[str] = set()

    def _add_term(term: str, *, skip_stopwords: bool = True) -> None:
        key = term.lower()
        if not term or key in seen or (skip_stopwords and key in all_stopwords) or len(terms) >= max_terms:
            return
        seen.add(key)
        terms.append(term)

    for block in blocks:
        if block.isascii():
            # 过滤英文公开停用词与单字符噪音（保留纯数字）
            if len(block) >= 2 or block.isdigit():
                _add_term(block)
            continue

        for piece in _strip_zh_phrase_stopwords(block, automaton):
            n = len(piece)
            if n == 1:
                if piece not in zh_single:
                    _add_term(piece)
            elif n <= 3:
                _add_term(piece)
            else:
                if n <= 6:
                    _add_term(piece)
                for i in range(n - 1):
                    _add_term(piece[i : i + 2])

    if not terms:
        # 极端情况（整句全由停用词组成，如“为什么呢”）：回退过滤掉单字标点后的原始词块
        for block in blocks:
            if not block.isascii() or len(block) >= 2 or block.isdigit():
                _add_term(block, skip_stopwords=False)

    return terms


def build_pgroonga_query(query_text: str, max_terms: int = 16) -> str:
    """将自然语言输入清洗并切分为 PGroonga ``&@~`` 的 ``OR`` 查询表达式。

    PGroonga 对命中更多词项的记录自动累加 ``pgroonga_score``，既避免整句默认
    ``AND`` 导致自然语言问句 0 命中，又让高重合度记录排在最前。

    Args:
        query_text: 原始自然语言查询文本。
        max_terms: 参与拼接 ``OR`` 表达式的最大词项数，默认 16。

    Returns:
        str: 以 ``" OR "`` 连接的 PGroonga 查询表达式；无有效词项时返回空字符串。
    """
    return " OR ".join(extract_fulltext_terms(query_text, max_terms=max_terms))
