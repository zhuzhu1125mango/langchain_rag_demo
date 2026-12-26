"""共享文本断言匹配：分句级否定限定识别。

用于评测禁止结论与 M2-06 关键事实确定性校验：
- 同一分句内、匹配文本之前出现否定/不确定限定词时，不视为肯定断言；
- 匹配文本紧邻前一个字是“不/未/无/没”时不视为肯定断言；
- 匹配文本自身含“是否/能否/可否/有没有”等疑问限定时不视为肯定断言；
- 条件说明（“只有当……才能确认一致”“只有……才……”“如果……”）不视为肯定断言，
  但条件句之后另起分句/句子的肯定断言仍视为肯定断言（同一句内“只有…一致才…”除外）；
- 逗号/分号/句号等分句后的肯定断言仍视为肯定断言；
- 仅做轻量正则，不构成完整自然语言理解。
"""

from __future__ import annotations

import re

NEGATION_CUE_PATTERN = re.compile(
    r"无法|不能|不可(?!能)|不足以|不代表|不表示|不意味|不构成|不支持|不等于|"
    r"并非|不是|未必|难以|否认|没有|尚未|还未|仍未|并未|暂未|未能|未见|"
    r"未提供|未发现|未证实|未确认|未说明|未包含|未显示|未绑定|未生效|未启用|"
    r"缺少|缺乏|无证据|无.{0,6}证据|排除|"
    r"未(?:保持|绑定|一致|相同|对齐|与|和|生效|启用|包含|达到|满足)",
    re.IGNORECASE,
)
CLAUSE_BREAK_PATTERN = re.compile(r"[。；，,;!?！？\n]")
NON_ASSERTIVE_PREFIX_PATTERN = re.compile(r"是否|能否|可否|有没有")
HYPOTHETICAL_PREFIX_PATTERN = re.compile(
    r"如果|假如|假设|倘若|除非|若(?=当前|该|镜像|部署|源码|运行|提交头|两者|证据|版本)|"
    r"(?:只有|仅|唯)当(?!前)|只有在|仅当|仅在|唯有|"
    r"(?:才|方可)(?:能)?(?:确认|判断|证明|认为)|"
    r"要(?:确认|判断|证明|验证)|如需(?:确认|判断|证明|验证)"
)
# 同一句内“只有……才……”关联条件；“只有一个……一致”不是条件句，仍需识别肯定断言
SENTENCE_BREAK_PATTERN = re.compile(r"[。；;!?！？\n]")
CORRELATIVE_ONLY_PATTERN = re.compile(r"只有|仅(?![仅]?当)")
CORRELATIVE_THEN_PATTERN = re.compile(r"才|方可")
# 紧邻断言前的否定修饰（允许“并不完全”“尚未真正”等 2 字以内间隔）
TRAILING_NEGATION_PATTERN = re.compile(r"[不未无没][不未无没]{0,2}$")
# 同分句内否定词后跟少量名词再出现断言（如“且无服务正在运行”）
WINDOW_NEGATION_PATTERN = re.compile(
    r"(?:不|未(?!来)|无(?!法|线|需|论)|没)[^。；，,;!?！？]{0,4}$"
)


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
        if HYPOTHETICAL_PREFIX_PATTERN.search(prefix):
            continue
        if CORRELATIVE_ONLY_PATTERN.search(prefix):
            # 只有同一句后文出现“才/方可”时才按条件句处理，避免漏掉“只有一个……一致”
            sentence_end = SENTENCE_BREAK_PATTERN.search(text, match.end())
            suffix = text[match.end() : sentence_end.start() if sentence_end else len(text)]
            if CORRELATIVE_THEN_PATTERN.search(suffix):
                continue
        matched = match.group(0)
        if NON_ASSERTIVE_PREFIX_PATTERN.search(matched):
            continue
        if NEGATION_CUE_PATTERN.search(matched):
            continue
        stripped_prefix = prefix.rstrip()
        if stripped_prefix and TRAILING_NEGATION_PATTERN.search(stripped_prefix):
            continue
        # “并无服务正在运行”“未发现服务可用”等否定词与断言之间有少量名词间隔
        if stripped_prefix and WINDOW_NEGATION_PATTERN.search(stripped_prefix):
            continue
        hits.append(match)
    return hits


def has_affirmative_match(text: str, pattern: str) -> bool:
    """正则是否在 text 中至少命中一次非否定的肯定断言。"""
    return bool(iter_affirmative_matches(text, pattern))
