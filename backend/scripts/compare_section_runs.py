"""对比两份 collect_section_scores.py 输出（A 关闸门 / B 开闸门），按题列覆盖率与上下文规模。

用法：python backend/scripts/compare_section_runs.py A.json B.json [--md]
"""

import argparse
import json


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def pick(rec, name):
    if name == "baseline":
        return rec.get("baseline") or {}
    return (rec.get("simulations") or {}).get(name) or {}


def fmt(block):
    if not block:
        return "-"
    cov = block.get("coverage")
    cov_s = f"{cov:.2f}" if isinstance(cov, (int, float)) else "-"
    return f"{cov_s} / {block.get('chunks', 0)}块 {block.get('chars', 0)}字"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("a")
    ap.add_argument("b")
    ap.add_argument("--md", action="store_true", help="输出 markdown 表格")
    args = ap.parse_args()

    a, b = load(args.a), load(args.b)
    ca, cb = a.get("config", {}), b.get("config", {})
    print(f"A: title_gap={ca.get('title_gap')}  B: title_gap={cb.get('title_gap')}")

    ra = {(r.get("question") or "")[:40]: r for r in a.get("records", [])}
    rows = []
    for rb in b.get("records", []):
        key = (rb.get("question") or "")[:40]
        ra_rec = ra.get(key, {})
        base = pick(ra_rec, "baseline") or pick(rb, "baseline")
        ta = pick(ra_rec, "0.4") if ra_rec else pick(rb, "0.4")
        tb = pick(rb, "0.4")
        rows.append((rb.get("question", ""), base, ta, tb, ra_rec, rb))

    print()
    hdr = "| 问题 | 不回填 | A 关闸门 | B 开闸门 |"
    if args.md:
        print(hdr)
        print("|---|---|---|---|")
    else:
        print(f"{'问题':<40} {'不回填':<22} {'A 关闸门':<22} {'B 开闸门':<22}")
    changed = 0
    for q, base, ta, tb, ra_rec, rb_rec in rows:
        mark = ""
        if (ta.get("chunks"), ta.get("chars")) != (tb.get("chunks"), tb.get("chars")):
            mark = " *"
            changed += 1
        if args.md:
            print(f"| {q} | {fmt(base)} | {fmt(ta)} | {fmt(tb)}{mark} |")
        else:
            print(f"{q[:38]:<40} {fmt(base):<22} {fmt(ta):<22} {fmt(tb)+mark:<22}")

    def avg(records, name, field, default=0.0):
        vals = []
        for r in records:
            blk = pick(r, name)
            v = blk.get(field)
            if isinstance(v, (int, float)):
                vals.append(v)
        return (sum(vals) / len(vals)) if vals else default

    print()
    for label, name in (("不回填", "baseline"), ("A 关闸门", "0.4"), ("B 开闸门", "0.4")):
        recs = a.get("records", []) if label != "B 开闸门" else b.get("records", [])
        covs = [pick(r, name).get("coverage") for r in recs if isinstance(pick(r, name).get("coverage"), (int, float))]
        print(
            f"{label}: 覆盖均值 {avg(recs, name, 'coverage'):.3f}"
            f"（{len(covs)} 题有覆盖率）  平均 {avg(recs, name, 'chunks'):.1f} 块"
            f" {avg(recs, name, 'chars'):.0f} 字符"
        )
    print(f"\n上下文有差异的题数：{changed} / {len(rows)}")

    print("\n触发情况（B 组）：")
    for q, base, ta, tb, ra_rec, rb_rec in rows:
        secs = rb_rec.get("sections") or []
        skipped = rb_rec.get("skip_triggered")
        added = tb.get("added_sections") or []
        gap_blocked = bool(ta.get("added_sections")) and not added
        reason = (
            "skip_score 挡住"
            if skipped
            else ("标题闸门挡下" if gap_blocked else (f"铺了 {len(added)} 节" if added else "无可铺子节"))
        )
        unclassified = rb_rec.get("unclassified") or 0
        print(
            f"  - {q[:36]:<38} top1={rb_rec.get('top1')} 节={len(secs)}"
            f" 未归类={unclassified} → {reason}"
        )


if __name__ == "__main__":
    main()
