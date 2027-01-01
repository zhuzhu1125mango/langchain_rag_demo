"""B2b-02 生成输出严格 Schema 校验 + 服务端来源引用独立核对。

安全边界：
- 本模块只产出**字段名/枚举/ID/索引**级别的错误码，绝不回显模型正文、quote、
  提示词或 SQL 参数；
- citation 的 note 归属、版本、区间、quote 文本与 hash、快照成员身份全部由
  服务端从快照表 + 笔记修订表独立核对，不信任模型自报；
- ``user_stated`` 只能命中服务端从已确认提纲显式标记派生的 base_id 集合。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy import select

from src.models.personal_memory import (
    PersonalMaterialSnapshotItem,
    PersonalMaterialSnapshotParagraph,
)
from src.models.personal_note import PersonalNote, PersonalNoteRevision
from src.services.personal_memory_service import normalize_quote_text, quote_hash

PID_RE = re.compile(r"^p-[A-Za-z0-9_-]{1,64}$")

# R14：生成侧角色集合与保存侧 personal_writing_service._ROLES 完全一致。
ALLOWED_ROLES = {"heading", "paragraph", "quote"}

# 严格输出 Schema（additionalProperties=false），与 tests/b2b_offline 修正契约一致。
TOP_LEVEL_FIELDS = {"title", "status", "warnings", "missing_points", "paragraphs"}
TOP_LEVEL_REQUIRED = {"title", "status", "paragraphs"}
PARAGRAPH_FIELDS = {
    "paragraph_id",
    "role",
    "text",
    "provenance",
    "citations",
    "review",
}
PARAGRAPH_REQUIRED = {
    "paragraph_id",
    "role",
    "text",
    "provenance",
    "citations",
    "review",
}
CITATION_FIELDS = {
    "snapshot_id",
    "note_id",
    "note_version",
    "char_start",
    "char_end",
    "quote",
    "quote_hash",
    "paragraph_id",
}
CITATION_REQUIRED = {
    "snapshot_id",
    "note_id",
    "note_version",
    "char_start",
    "char_end",
    "quote",
    "quote_hash",
}
REVIEW_FIELDS = {"status", "reason"}
ALLOWED_WARNINGS = {
    "possible_prompt_injection",
    "input_truncated",
    "some_paragraphs_unverified",
    "insufficient_material",
    "style_adjusted",
}
ALLOWED_PROVENANCE = {
    "auto_heading",
    "auto_excerpt",
    "rewritten_pending_review",
    "user_stated",
}
ALLOWED_REVIEW_STATUS = {"ok", "needs_verification", "insufficient_evidence"}
FACT_PROVENANCE = {"auto_excerpt", "rewritten_pending_review"}


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def derive_user_stated_base_ids(outline_content: Optional[Dict[str, Any]]) -> Set[str]:
    """从已确认提纲段落显式标记派生 user_stated 依据（模型无权自行声明）。"""
    basis: Set[str] = set()
    if not isinstance(outline_content, dict):
        return basis
    for op in outline_content.get("paragraphs", []) or []:
        if not isinstance(op, dict):
            continue
        if (
            op.get("user_stated") is True
            or op.get("user_authored") is True
            or op.get("source") == "user_stated"
            or op.get("provenance") == "user_stated"
        ):
            pid = op.get("paragraph_id")
            if isinstance(pid, str) and pid:
                basis.add(pid)
    return basis


def _base_pid(pid: str) -> str:
    return pid[2:] if pid.startswith("p-") else pid


def validate_output_schema(
    output: Any,
    *,
    user_stated_base_ids: Optional[Set[str]] = None,
    heading_base_ids: Optional[Set[str]] = None,
) -> List[str]:
    """纯结构/语义校验，返回**固定安全错误码**列表（空列表表示通过）。

    错误码只含枚举名与受控数字位置（``paragraph[i]`` / ``citation[j]``），
    绝不拼接输入的未知键名、正文或 provider 原始消息。
    不做数据库引用核对（见 :func:`verify_citations`）。
    """
    errors: List[str] = []
    if not isinstance(output, dict):
        return ["output_not_object"]

    # 未知键名只计数、不回显键名（R12 泄露修复）。
    if set(output) - TOP_LEVEL_FIELDS:
        errors.append("unknown_top_level_field")
    if TOP_LEVEL_REQUIRED - set(output):
        errors.append("missing_top_level_field")

    title = output.get("title")
    if "title" in output and (
        not isinstance(title, str) or len(title) > 200 or not title.strip()
    ):
        errors.append("bad_title")
    status = output.get("status")
    if not isinstance(status, str) or status not in {"ok", "partial", "refused"}:
        errors.append("bad_status")

    warnings = output.get("warnings")
    if warnings is not None:
        if (
            not isinstance(warnings, list)
            or any(not isinstance(w, str) or w not in ALLOWED_WARNINGS for w in warnings)
        ):
            errors.append("bad_warnings")

    missing_points = output.get("missing_points")
    if missing_points is not None and (
        not isinstance(missing_points, list)
        or any(not isinstance(x, str) for x in missing_points)
    ):
        errors.append("bad_missing_points")

    paragraphs = output.get("paragraphs")
    if not isinstance(paragraphs, list):
        errors.append("paragraphs_not_list")
        return errors

    heading_basis = heading_base_ids or set()
    seen_pids: Set[str] = set()
    for i, para in enumerate(paragraphs):
        where = f"paragraph[{i}]"
        if not isinstance(para, dict):
            errors.append(f"{where}_not_object")
            continue

        if set(para) - PARAGRAPH_FIELDS:
            errors.append(f"{where}_unknown_field")
        if PARAGRAPH_REQUIRED - set(para):
            errors.append(f"{where}_missing_field")

        pid = para.get("paragraph_id")
        pid_valid = isinstance(pid, str) and bool(PID_RE.fullmatch(pid))
        if not pid_valid:
            errors.append(f"{where}_bad_paragraph_id")
        elif pid in seen_pids:
            # 跨段重复 ID（即使文本不同）一律拒绝，防止谱系串段。
            errors.append(f"{where}_duplicate_paragraph_id")
        else:
            seen_pids.add(pid)

        role = para.get("role")
        role_valid = isinstance(role, str) and role in ALLOWED_ROLES
        if not role_valid:
            errors.append(f"{where}_bad_role")
        provenance = para.get("provenance")
        prov_valid = isinstance(provenance, str) and provenance in ALLOWED_PROVENANCE
        if not prov_valid:
            errors.append(f"{where}_bad_provenance")

        text = para.get("text")
        if not isinstance(text, str) or len(text) > 12000:
            errors.append(f"{where}_bad_text")

        review = para.get("review")
        review_status = None
        if not isinstance(review, dict):
            errors.append(f"{where}_review_not_object")
        else:
            if set(review) - REVIEW_FIELDS:
                errors.append(f"{where}_review_unknown_field")
            review_status = review.get("status")
            if not isinstance(review_status, str) or review_status not in ALLOWED_REVIEW_STATUS:
                errors.append(f"{where}_bad_review_status")
            if review.get("reason") is not None and not isinstance(review.get("reason"), str):
                errors.append(f"{where}_bad_review_reason")

        citations = para.get("citations")
        if not isinstance(citations, list):
            errors.append(f"{where}_citations_not_list")
            citations = []

        base_id = _base_pid(pid) if pid_valid else ""

        # auto_heading 只能是服务端/提纲派生的标题段：role=heading 且 pid 命中提纲标题。
        if prov_valid and provenance == "auto_heading":
            if not role_valid or role != "heading" or base_id not in heading_basis:
                errors.append(f"{where}_auto_heading_not_server_derived")
            if citations:
                errors.append(f"{where}_auto_heading_must_not_cite")
        elif role_valid and role == "heading" and prov_valid and provenance != "auto_heading":
            errors.append(f"{where}_heading_must_use_auto_heading")

        # user_stated 必须命中服务端派生依据，且不得携带 citation。
        if prov_valid and provenance == "user_stated":
            if user_stated_base_ids is not None and base_id not in user_stated_base_ids:
                errors.append(f"{where}_user_stated_without_server_basis")
            if citations:
                errors.append(f"{where}_user_stated_must_not_cite")

        # 事实/改写段必须有引用；auto_heading 与有依据的 user_stated 允许空。
        if prov_valid and provenance in FACT_PROVENANCE and not citations:
            errors.append(f"{where}_fact_paragraph_without_citation")

        # rewritten_pending_review 必须独立标记措辞待复核。
        if (
            prov_valid
            and provenance == "rewritten_pending_review"
            and isinstance(review, dict)
            and review_status != "needs_verification"
        ):
            errors.append(f"{where}_rewritten_requires_needs_verification")

        # auto_excerpt 正文必须是可核验原文摘录（P1-A）：规范化后与 citation.quote 完全一致。
        # 禁止双向包含：追加新事实、否定前缀、改数字、截短但沿用整段引用区间都会让
        # “核实原文”标签失真。若返回更短摘录，citation 自身必须绑定准确子区间/quote/hash
        # （随后 verify_citations 会逐字核对源文区间与哈希）。
        if (
            prov_valid
            and provenance == "auto_excerpt"
            and isinstance(text, str)
            and citations
            and all(isinstance(c, dict) for c in citations)
        ):
            normalized_text = normalize_quote_text(text)
            grounded = False
            for cite in citations:
                quote = cite.get("quote")
                if isinstance(quote, str) and quote:
                    normalized_quote = normalize_quote_text(quote)
                    if (
                        normalized_text
                        and normalized_quote
                        and normalized_text == normalized_quote
                    ):
                        grounded = True
                        break
            if not grounded:
                errors.append(f"{where}_excerpt_text_not_grounded")

        for j, cite in enumerate(citations):
            cwhere = f"{where}.citation[{j}]"
            if not isinstance(cite, dict):
                errors.append(f"{cwhere}_not_object")
                continue
            if set(cite) - CITATION_FIELDS:
                errors.append(f"{cwhere}_unknown_field")
            if CITATION_REQUIRED - set(cite):
                errors.append(f"{cwhere}_missing_field")
                continue
            if not isinstance(cite.get("snapshot_id"), str) or not cite["snapshot_id"]:
                errors.append(f"{cwhere}_bad_snapshot_id")
            if not isinstance(cite.get("note_id"), str) or not cite["note_id"]:
                errors.append(f"{cwhere}_bad_note_id")
            if not _is_int(cite.get("note_version")) or cite["note_version"] < 1:
                errors.append(f"{cwhere}_bad_note_version")
            if not (_is_int(cite.get("char_start")) and _is_int(cite.get("char_end"))):
                errors.append(f"{cwhere}_bad_range_type")
            elif not (0 <= cite["char_start"] < cite["char_end"]):
                errors.append(f"{cwhere}_bad_range")
            if not isinstance(cite.get("quote"), str):
                errors.append(f"{cwhere}_bad_quote")
            if not isinstance(cite.get("quote_hash"), str) or not cite["quote_hash"]:
                errors.append(f"{cwhere}_bad_quote_hash")
            if "paragraph_id" in cite and cite["paragraph_id"] is not None and not isinstance(
                cite["paragraph_id"], str
            ):
                errors.append(f"{cwhere}_bad_paragraph_id_ref")

    return errors


async def load_snapshot_materials(
    db: Any, *, user_id: str, snapshot_id: str
) -> List[Dict[str, Any]]:
    """从快照表 + 笔记修订表装载服务端权威素材（含 note_text，仅内存使用）。"""
    item_rows = list(
        (
            await db.execute(
                select(PersonalMaterialSnapshotItem)
                .where(
                    PersonalMaterialSnapshotItem.snapshot_id == snapshot_id,
                    PersonalMaterialSnapshotItem.user_id == str(user_id),
                )
                .order_by(PersonalMaterialSnapshotItem.item_index.asc())
            )
        )
        .scalars()
        .all()
    )
    if not item_rows:
        return []

    item_ids = [row.id for row in item_rows]
    paragraph_rows = list(
        (
            await db.execute(
                select(PersonalMaterialSnapshotParagraph).where(
                    PersonalMaterialSnapshotParagraph.snapshot_item_id.in_(item_ids)
                )
            )
        )
        .scalars()
        .all()
    )
    paras_by_item: Dict[str, List[PersonalMaterialSnapshotParagraph]] = {}
    for row in paragraph_rows:
        paras_by_item.setdefault(row.snapshot_item_id, []).append(row)

    note_ids = {row.note_id for row in item_rows}
    active_notes = set(
        (
            await db.execute(
                select(PersonalNote.id).where(
                    PersonalNote.id.in_(note_ids),
                    PersonalNote.user_id == str(user_id),
                    PersonalNote.delete_state == "active",
                )
            )
        )
        .scalars()
        .all()
    )
    revision_rows = list(
        (
            await db.execute(
                select(PersonalNoteRevision).where(
                    PersonalNoteRevision.note_id.in_(note_ids),
                    PersonalNoteRevision.user_id == str(user_id),
                )
            )
        )
        .scalars()
        .all()
    )
    revisions: Dict[Tuple[str, int], PersonalNoteRevision] = {
        (row.note_id, int(row.version)): row for row in revision_rows
    }

    materials: List[Dict[str, Any]] = []
    for item in item_rows:
        revision = revisions.get((item.note_id, int(item.note_version)))
        note_text = revision.body if revision is not None else ""
        member_paragraphs = [
            {
                "paragraph_id": p.paragraph_id,
                "char_start": int(p.char_start),
                "char_end": int(p.char_end),
                "quote_hash": p.quote_hash,
            }
            for p in paras_by_item.get(item.id, [])
        ]
        materials.append(
            {
                "snapshot_id": snapshot_id,
                "note_id": item.note_id,
                "note_version": int(item.note_version),
                "note_active": item.note_id in active_notes,
                "note_text": note_text,
                "paragraphs": member_paragraphs,
            }
        )
    return materials


def _locator_key(locator: Dict[str, Any]) -> Tuple[str, int, int, int]:
    return (
        str(locator.get("note_id")),
        int(locator.get("note_version") or 0),
        int(locator.get("char_start") or 0),
        int(locator.get("char_end") or 0),
    )


def verify_citations(
    output: Any,
    *,
    snapshot_id: str,
    materials: List[Dict[str, Any]],
    outline_bindings: Optional[Dict[str, List[Dict[str, Any]]]] = None,
) -> List[str]:
    """逐条独立核对 citation；返回安全错误码列表（空列表表示全部有效）。

    ``outline_bindings`` 以提纲段落 base_id 为键，值为服务端提纲来源定位列表；
    存在绑定时，citation 必须命中对应提纲段的来源，且多来源需全部覆盖。
    """
    errors: List[str] = []
    if not isinstance(output, dict) or not isinstance(output.get("paragraphs"), list):
        return errors  # 结构错误由 schema 校验负责

    index: Dict[Tuple[str, int], Dict[str, Any]] = {}
    for material in materials:
        if isinstance(material, dict) and isinstance(material.get("note_id"), str):
            try:
                index[(material["note_id"], int(material.get("note_version")))] = material
            except (TypeError, ValueError):
                continue

    bindings = outline_bindings or {}

    for i, para in enumerate(output["paragraphs"]):
        if not isinstance(para, dict) or not isinstance(para.get("citations"), list):
            continue
        pid = para.get("paragraph_id")
        base_pid = _base_pid(pid) if isinstance(pid, str) else ""
        bound_locators = bindings.get(base_pid) if base_pid else None
        covered_bound: set = set()

        for j, cite in enumerate(para["citations"]):
            where = f"paragraph[{i}].citation[{j}]"
            if not isinstance(cite, dict):
                continue
            # 结构字段缺失/类型错误已由 schema 报错；此处只做权威核对，且不抛异常。
            required = (
                "snapshot_id",
                "note_id",
                "note_version",
                "char_start",
                "char_end",
                "quote",
                "quote_hash",
            )
            if not all(key in cite for key in required):
                continue
            if not isinstance(cite.get("snapshot_id"), str) or not isinstance(
                cite.get("note_id"), str
            ):
                continue
            if not _is_int(cite.get("note_version")):
                continue
            if not (_is_int(cite.get("char_start")) and _is_int(cite.get("char_end"))):
                continue
            if not isinstance(cite.get("quote"), str) or not isinstance(
                cite.get("quote_hash"), str
            ):
                continue

            if cite.get("snapshot_id") != snapshot_id:
                errors.append(f"{where}_snapshot_identity_mismatch")
                continue

            material = index.get((cite["note_id"], cite["note_version"]))
            if material is None:
                # 同文异篇/跨快照/不存在的 note 一律按 note_id+版本身份拒绝，
                # 绝不允许仅凭 quote 文本相似放行。
                errors.append(f"{where}_note_not_in_snapshot")
                continue
            if not material.get("note_active"):
                errors.append(f"{where}_note_unavailable")
                continue

            start, end = cite["char_start"], cite["char_end"]
            note_text = material.get("note_text") or ""
            if not (0 <= start < end <= len(note_text)):
                errors.append(f"{where}_range_out_of_bounds")
                continue

            quote = cite["quote"]
            if note_text[start:end] != quote:
                errors.append(f"{where}_quote_range_mismatch")
                continue
            if quote_hash(quote) != str(cite["quote_hash"]).strip().lower():
                errors.append(f"{where}_quote_hash_mismatch")
                continue

            # 快照成员段落包含关系 + paragraph_id 身份一致。
            contained = [
                member
                for member in material.get("paragraphs", [])
                if _is_int(member.get("char_start"))
                and _is_int(member.get("char_end"))
                and member["char_start"] <= start
                and end <= member["char_end"]
            ]
            if not contained:
                errors.append(f"{where}_snapshot_membership_denied")
                continue

            # 服务端快照成员 hash 必须与笔记原文一致（防快照行被篡改/漂移）。
            member_hash_ok = any(
                quote_hash(note_text[m["char_start"] : m["char_end"]]) == m["quote_hash"]
                for m in contained
            )
            if not member_hash_ok:
                errors.append(f"{where}_snapshot_member_hash_mismatch")
                continue

            cite_pid = cite.get("paragraph_id")
            if isinstance(cite_pid, str) and cite_pid:
                if not any(m["paragraph_id"] == cite_pid for m in contained):
                    errors.append(f"{where}_paragraph_identity_mismatch")

            # 提纲段身份绑定：citation 必须落在该提纲段服务端来源定位内。
            if bound_locators:
                matched_binding = None
                for locator in bound_locators:
                    try:
                        bnid, bver, bs, be = _locator_key(locator)
                    except (TypeError, ValueError):
                        continue
                    if (
                        bnid == cite["note_id"]
                        and bver == cite["note_version"]
                        and bs <= start
                        and end <= be
                    ):
                        matched_binding = (bnid, bver, bs, be)
                        break
                if matched_binding is None:
                    errors.append(f"{where}_not_bound_to_outline_paragraph")
                else:
                    covered_bound.add(matched_binding)

        # 多来源提纲段：每个服务端定位都必须被至少一条合法 citation 覆盖，
        # 禁止“只引用首个片段”。
        if bound_locators:
            for locator in bound_locators:
                try:
                    key = _locator_key(locator)
                except (TypeError, ValueError):
                    continue
                if key not in covered_bound:
                    errors.append(
                        f"paragraph[{i}]_missing_outline_binding:{key[0]}:{key[1]}"
                    )
    return errors


async def validate_generation_output(
    db: Any,
    *,
    user_id: str,
    snapshot_id: str,
    output: Any,
    materials: Optional[List[Dict[str, Any]]] = None,
    user_stated_base_ids: Optional[Set[str]] = None,
    heading_base_ids: Optional[Set[str]] = None,
    outline_bindings: Optional[Dict[str, List[Dict[str, Any]]]] = None,
) -> Tuple[List[str], List[str]]:
    """返回 (schema_errors, citation_errors)；调用方按类别映射错误码。

    结构校验失败时停止该变体的引用解析（R14 类型健壮性），避免对畸形结构做
    成员检查而抛 TypeError/ValueError。
    """
    schema_errors = validate_output_schema(
        output,
        user_stated_base_ids=user_stated_base_ids,
        heading_base_ids=heading_base_ids,
    )
    if schema_errors:
        return schema_errors, []
    if materials is None:
        materials = await load_snapshot_materials(
            db, user_id=user_id, snapshot_id=snapshot_id
        )
    citation_errors = verify_citations(
        output,
        snapshot_id=snapshot_id,
        materials=materials,
        outline_bindings=outline_bindings,
    )
    return schema_errors, citation_errors
