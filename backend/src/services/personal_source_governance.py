"""R18 来源治理：标题 / 审核字段 / 自由文本的服务端固定口径。

设计原则（review-f48e4ec R18）：

- 受信默认标题只来自用户手写作品名或固定中性枚举，绝不使用笔记标题、正文、
  来源片段或模型输出；
- 审核字段（``review.reason`` 等）只接受固定枚举，模型自由文本一律不持久化、
  不回显，未知值回退安全枚举且不保留原值；
- 本模块保持无 DB 依赖的纯函数，供写作服务、账号导出与测试复用，避免循环导入。
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Set

# 固定中性标题（禁止拼接来源标题/模型标题）。
NEUTRAL_DRAFT_TITLE = "自动生成草稿"
NEUTRAL_SOURCE_HEADING = "素材摘录"
# 读时遮蔽占位（不包含任何来源原文）。
REDACTED_TITLE_PLACEHOLDER = "已失效来源标题"

# 审核状态白名单（与 personal_generation_validation.ALLOWED_REVIEW_STATUS 对齐，
# 另兼容历史数据中的 pending_review）。
ALLOWED_REVIEW_STATUS = {
    "ok",
    "needs_verification",
    "insufficient_evidence",
    "pending_review",
}

# 审核理由只允许固定枚举；模型/历史自由文本不得进入响应、批次或导出。
ALLOWED_REVIEW_REASONS = {
    "needs_verification",
    "source_invalidated",
    "manual_review",
    "model_review",
    "insufficient_evidence",
    "user_requested",
    "cancelled_by_user",
    "stale_batch_reclaimed",
}
SAFE_REVIEW_REASON = "needs_verification"

# review 对象中允许保留的键；其余自由文本键（summary/note/detail/message 等）丢弃。
REVIEW_ALLOWED_KEYS = {"status", "reason"}


def trusted_work_title(value: Any) -> str:
    """用户手写作品名（作品表 title）是唯一受信标题来源；缺失时用固定枚举。"""
    if isinstance(value, str) and value.strip():
        return value.strip()[:200]
    return NEUTRAL_DRAFT_TITLE


def is_generated_version(row: Any) -> bool:
    """生成草稿（kind=draft 或回指批次）的标题属于系统派生，不允许保留模型/来源标题。"""
    kind = getattr(row, "kind", None)
    batch_id = getattr(row, "generation_batch_id", None)
    return kind == "draft" or bool(batch_id)


def sanitize_review(review: Any) -> Optional[Dict[str, str]]:
    """把任意 review 值收敛为 ``{status, reason?}`` 固定枚举结构。

    - 非对象/缺 status：回退 ``needs_verification``；
    - reason 缺失：不凭空注入；reason 非白名单（含标记/自由文本/类型错配）：
      替换为安全枚举，绝不保留原值；
    - 未知键一律丢弃。
    """
    if not isinstance(review, dict):
        return {"status": "needs_verification", "reason": SAFE_REVIEW_REASON}
    status = review.get("status")
    if not isinstance(status, str) or status not in ALLOWED_REVIEW_STATUS:
        status = "needs_verification"
    clean: Dict[str, str] = {"status": status}
    if "reason" in review:
        reason = review.get("reason")
        if isinstance(reason, str) and reason in ALLOWED_REVIEW_REASONS:
            clean["reason"] = reason
        else:
            # 未知/带标记/非字符串 reason 均不落原值，统一安全枚举。
            clean["reason"] = SAFE_REVIEW_REASON
    return clean


def sanitize_reviews_in_paragraphs(paragraphs: Any) -> List[Any]:
    """复制段落列表并收敛其中的 review 对象（不修改入参 ORM JSON）。"""
    if not isinstance(paragraphs, list):
        return []
    result: List[Any] = []
    for paragraph in paragraphs:
        if isinstance(paragraph, dict) and isinstance(paragraph.get("review"), dict):
            copied = dict(paragraph)
            copied["review"] = sanitize_review(paragraph["review"])
            result.append(copied)
        else:
            result.append(paragraph)
    return result


def _normalized_source_titles(source_titles: Optional[Iterable[str]]) -> Set[str]:
    titles: Set[str] = set()
    for item in source_titles or []:
        if isinstance(item, str):
            value = item.strip()
            # 过短标题不做子串匹配，避免误伤正常手写。
            if len(value) >= 2:
                titles.add(value)
    return titles


def title_matches_source(title: Any, source_titles: Optional[Iterable[str]]) -> bool:
    if not isinstance(title, str) or not title.strip():
        return False
    candidate = title.strip()
    for source in _normalized_source_titles(source_titles):
        if candidate == source or source in candidate:
            return True
    return False


def is_source_derived_title(
    title: Any, source_titles: Optional[Iterable[str]] = None
) -> bool:
    """判断作品/版本标题是否命中已知来源标题（含“素材：标题”等派生形式）。"""
    return title_matches_source(title, source_titles)


def derive_safe_writing_title(
    current_title: Any,
    candidate_titles: Optional[Iterable[Any]] = None,
    *,
    source_titles: Optional[Iterable[str]] = None,
    source_invalid: bool = False,
    preserved: bool = False,
) -> str:
    """推导作品表标题的安全展示/持久化值。

    旧数据可能在整版采纳时把来源派生标题直接写入 ``personal_writings.title``。
    只有在来源失效且当前标题命中来源谱系时才判定为自动继承；用户主动改成的、
    不命中来源标题的名称保持不变。若能从旧提纲/版本谱系找回更早的非来源标题，
    优先恢复该标题；否则回退固定中性枚举。
    """
    current = trusted_work_title(current_title)
    if preserved or not source_invalid:
        return current
    if not is_source_derived_title(current, source_titles):
        return current

    sources = _normalized_source_titles(source_titles)
    for candidate in candidate_titles or []:
        if not isinstance(candidate, str) or not candidate.strip():
            continue
        value = candidate.strip()[:200]
        if value in {NEUTRAL_DRAFT_TITLE, NEUTRAL_SOURCE_HEADING}:
            continue
        if any(source == value or source in value for source in sources):
            continue
        return value
    return NEUTRAL_DRAFT_TITLE


def govern_version_title(
    title: Any,
    *,
    trusted_title: str,
    generated: bool,
    source_titles: Optional[Iterable[str]] = None,
    source_invalid: bool = False,
) -> tuple[Any, bool]:
    """返回 (安全标题, 是否发生替换)。

    - 生成草稿标题始终以受信作品名/固定枚举为准（新写入本就如此，旧数据读时兜底）；
    - 非生成版本仅在来源失效且标题命中已知来源标题时替换，避免误删手写标题；
    - 其余手写标题原样保留。
    """
    if generated:
        safe = trusted_work_title(trusted_title)
        if title != safe:
            return safe, True
        return title, False
    if source_invalid and title_matches_source(title, source_titles):
        return trusted_work_title(trusted_title), True
    return title, False


def govern_content_json(
    content: Any,
    *,
    trusted_title: str,
    generated: bool,
    source_titles: Optional[Iterable[str]] = None,
    source_invalid: bool = False,
) -> tuple[Any, bool]:
    """治理版本 ``content_json``：title + 全部段落 review 字段。返回 (content, changed)。"""
    if not isinstance(content, dict):
        return content, False
    changed = False
    governed = dict(content)
    safe_title, title_changed = govern_version_title(
        governed.get("title"),
        trusted_title=trusted_title,
        generated=generated,
        source_titles=source_titles,
        source_invalid=source_invalid,
    )
    if title_changed:
        governed["title"] = safe_title
        changed = True
    paragraphs = governed.get("paragraphs")
    if isinstance(paragraphs, list):
        cleaned_paragraphs = sanitize_reviews_in_paragraphs(paragraphs)
        if cleaned_paragraphs != paragraphs:
            governed["paragraphs"] = cleaned_paragraphs
            changed = True
    return governed, changed


def scrub_source_strings(
    value: Any,
    source_titles: Optional[Iterable[str]],
    *,
    replacement: str = REDACTED_TITLE_PLACEHOLDER,
) -> Any:
    """递归把任意 JSON 结构中出现的已知来源标题替换为固定占位（用于批次进度/账号导出）。"""
    titles = sorted(_normalized_source_titles(source_titles), key=len, reverse=True)
    if not titles:
        return value
    if isinstance(value, str):
        result = value
        for title in titles:
            if title in result:
                result = result.replace(title, replacement)
        return result
    if isinstance(value, dict):
        return {k: scrub_source_strings(v, titles, replacement=replacement) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub_source_strings(v, titles, replacement=replacement) for v in value]
    return value


def sanitize_generation_output(
    output: Any,
    *,
    trusted_title: str,
    heading_text_by_pid: Optional[Dict[str, str]] = None,
) -> Any:
    """模型输出进入严格校验前的服务端治理（原地修改并返回）。

    - 顶层 title 一律替换为受信标题（模型无权决定版本标题）；
    - auto_heading 段落正文按已确认提纲段落身份由服务端派生，替换被篡改正文；
    - review 自由文本收敛为固定枚举。
    """
    if not isinstance(output, dict):
        return output
    output["title"] = trusted_work_title(trusted_title)
    heading_map = heading_text_by_pid or {}
    paragraphs = output.get("paragraphs")
    if isinstance(paragraphs, list):
        for paragraph in paragraphs:
            if not isinstance(paragraph, dict):
                continue
            if isinstance(paragraph.get("review"), dict):
                paragraph["review"] = sanitize_review(paragraph["review"])
            if paragraph.get("provenance") == "auto_heading":
                pid = paragraph.get("paragraph_id")
                base_pid = pid[2:] if isinstance(pid, str) and pid.startswith("p-") else pid
                authoritative = heading_map.get(str(base_pid)) if base_pid else None
                if isinstance(authoritative, str) and authoritative.strip():
                    paragraph["text"] = authoritative
    return output
