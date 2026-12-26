"""共享文本断言匹配：分句级否定限定识别。

用于评测禁止结论与 M2-06 关键事实确定性校验：
- 同一分句内、匹配文本之前出现否定/不确定限定词时，不视为肯定断言；
- 逗号/分号/句号等分句后的肯定断言仍视为肯定断言；
- 仅做轻量正则，不构成完整自然语言理解。
"""

from __future__ import annotations

import re

NEGATION_CUE_PATTERN = re.compile(
    r"无法|不能|不可(?!能)|不足以|不代表|并非|不是|未必|难以|否认|没有|尚未|"
    r"未能|未见|未提供|未发现|未证实|未确认|未说明|未包含|未显示|缺少|缺乏|"
    r"无证据|无.{0,6}证据",
    re.IGNORECASE,
)
CLAUSE_BREAK_PATTERN = re.compile(r"[。；，,;!?！？\n]")
NON_ASSERTIVE_PREFIX_PATTERN = re.compile(r"是否|能否|可否|有没有")


def iter_affirmative_matches(text: str, pattern: str):
    """返回 non-negated 的匹配对象；用于需要读取捕获值的断言检测。"""
    if not isinstance(text, str) or not text:
        return []
    hits = []
    for match in re.finditer(pattern, text, re.IGNORECASE):
        prefix_start = 0
        for boundary in CLAUSE_BREAK_PATTERN.finditer(text, 0, match.start()):
            prefix_start = boundary.end()
        prefix = text[prefix_start:match.start()]
        if NEGATION_CUE_PATTERN.search(prefix):
            continue
        if NON_ASSERTIVE_PREFIX_PATTERN.search(prefix):
            continue
        # “不包含/不一致”等紧邻否定：匹配文本前一个字符是“不”
        if prefix.rstrip().endswith("不"):
            continue
        hits.append(match)
    return hits


def has_affirmative_match(text: str, pattern: str) -> bool:
    """正则是否在 text 中至少命中一次非否定的肯定断言。"""
    return bool(iter_affirmative_matches(text, pattern))
