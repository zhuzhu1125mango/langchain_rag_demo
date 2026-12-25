"""整节回填判据采集脚本的纯函数（2026-11-25）。

这个脚本的作用是把「0.4 这条线只有一道题撑着」变成可复现的采集：小节父块分数、
各阈值下的上下文规模、以及答案覆盖率。真正决定结论对不对的是三处口径，所以只钉这三处：

1. **覆盖率**对大小写/空白/标点不敏感——文档写 `rag:semcache:*`，答案写
   「清空 rag:semcache 缓存」，不该因为冒号星号判成没命中；
2. **父块分数只取原始命中块**——邻块/整节块继承父块分数，让它们参与取最大值
   不改变结果，但「命中几块」会被放大（一节看着命中 5 块，其实只有 1 块带进 4 个邻块）；
3. **汇总只平均评估过的题**——没跑答案的题按 0 计入，会让「题少」看起来像「答得差」。
"""

import json
import os
import sys

import pytest
from langchain_core.documents import Document

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scripts.collect_section_scores import (  # noqa: E402
    InputError,
    aggregate_runs,
    fact_coverage,
    load_questions,
    normalize,
    pick_group,
    pool_thresholds,
    section_table,
    summarize,
)


def _doc(idx, score, heading, text="正文", **extra):
    return Document(
        page_content=text,
        metadata={
            "document_id": "d1",
            "chunk_index": idx,
            "heading_path": heading,
            "rerank_score": score,
            **extra,
        },
    )


class TestCoverage:
    def test_punctuation_and_case_insensitive(self):
        cov = fact_coverage("清空 RAG:SEMCACHE 缓存；核对 embedding_dimension", ["rag:semcache"])
        assert cov["ratio"] == 1.0
        assert cov["missing"] == []

    def test_missing_fact_is_reported(self):
        cov = fact_coverage("只有 restore.sh 这一条", ["restore.sh", "停写", "P95"])
        assert cov["ratio"] == pytest.approx(1 / 3, rel=1e-3)
        assert set(cov["missing"]) == {"停写", "P95"}

    def test_empty_facts_is_not_a_zero_score(self):
        # 没有 facts 时 ratio=0 但 matched/missing 都空：调用方据此跳过评判，
        # 而不是把它当成「答错了」。
        cov = fact_coverage("任意答案", [])
        assert cov == {"ratio": 0.0, "matched": [], "missing": []}

    def test_blank_fact_never_matches(self):
        # 空串在 normalize 后为空，`"" in flat` 恒真——不排除就会白送一条命中
        assert fact_coverage("答案", ["  "])["ratio"] == 0.0

    def test_normalize_keeps_cjk_and_digits(self):
        assert normalize("4.1 恢复顺序（第 7~8 步）") == "41恢复顺序第78步"

    def test_chinese_numeral_matches_arabic(self):
        # 2026-11-26：生产校验题的答案写「至少三种不同类型」，fact 写「3 种字符类型」，
        # 纯字面比对判成没答对。数词归一后这条应当命中。
        assert normalize("至少三种不同类型的字符") == "至少3种不同类型的字符"
        cov = fact_coverage("长度至少为 32 字符，并且包含至少三种不同类型的字符", ["32", "3 种"])
        assert cov["ratio"] == 1.0

    def test_chinese_numeral_with_unit(self):
        assert normalize("十三种") == "13种"
        assert normalize("二十三种") == "23种"
        assert normalize("十种") == "10种"  # 单个单位字也要归一，否则「十种」对不上「10 种」

    def test_ambiguous_digit_run_is_left_alone(self):
        # 「三四种」没有单位、也不是单字：并成 4 或 34 都是错的，保持原样
        assert normalize("三四种") == "三四种"

    def test_fullwidth_digits_folded(self):
        assert normalize("１２３") == "123"


class TestLoadQuestions:
    def _write(self, tmp_path, payload):
        p = tmp_path / "q.json"
        p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return str(p)

    def test_file_level_kb_ids_and_thresholds(self, tmp_path):
        path = self._write(
            tmp_path,
            {
                "kb_ids": ["kb1"],
                "thresholds": [0.5, 0.3, 0.5],
                "questions": [{"question": "怎么恢复？", "facts": ["restore.sh"]}],
            },
        )
        questions, kb, thresholds = load_questions(path, [], [])
        assert questions[0]["kb_ids"] == ["kb1"]
        assert questions[0]["facts"] == ["restore.sh"]
        assert kb == ["kb1"]
        assert thresholds == [0.3, 0.5]  # 去重且升序

    def test_question_level_kb_ids_win(self, tmp_path):
        path = self._write(
            tmp_path,
            {"kb_ids": ["kb1"], "questions": [{"question": "q", "kb_ids": ["kb2"]}]},
        )
        questions, _, _ = load_questions(path, [], ["kb-cli"])
        assert questions[0]["kb_ids"] == ["kb2"]

    def test_cli_questions_append(self, tmp_path):
        path = self._write(tmp_path, {"kb_ids": ["kb1"], "questions": [{"question": "a"}]})
        questions, _, _ = load_questions(path, ["b"], [])
        assert [q["question"] for q in questions] == ["a", "b"]

    def test_bare_list_payload(self, tmp_path):
        path = self._write(tmp_path, [{"question": "a"}])
        questions, _, _ = load_questions(path, [], ["kb1"])
        assert questions[0]["kb_ids"] == ["kb1"]

    def test_missing_question_rejected(self, tmp_path):
        path = self._write(tmp_path, {"questions": [{"facts": ["x"]}]})
        with pytest.raises(InputError, match="question"):
            load_questions(path, [], ["kb1"])

    def test_threshold_out_of_range_rejected(self, tmp_path):
        path = self._write(tmp_path, {"thresholds": [1.5], "questions": [{"question": "a"}]})
        with pytest.raises(InputError, match="0~1"):
            load_questions(path, [], ["kb1"])

    def test_no_questions_rejected(self):
        with pytest.raises(InputError, match="没有题目"):
            load_questions(None, [], ["kb1"])


class TestSectionTable:
    def test_groups_by_h2_section_and_takes_max_score(self):
        # 4.1 与 4.2 同属「4. 恢复」这一节：分桶键是 H2，父块分数取节内最高重排分。
        # 这不是实现细节，而是 min_section_score 的作用单位——它筛的是整节。
        docs = [
            _doc(24, 0.50, "部署 > 4. 恢复 > 4.1 恢复顺序"),
            _doc(25, 0.42, "部署 > 4. 恢复 > 4.1 恢复顺序"),
            _doc(28, 0.34, "部署 > 4. 恢复 > 4.2 恢复后必做"),
        ]
        rows, unclassified = section_table(docs)
        assert unclassified == 0
        assert len(rows) == 1
        row = rows[0]
        assert row["prefix"] == "部署 > 4. 恢复"
        assert row["title"] == "4. 恢复"  # 不是 4.1/4.2 的名字
        assert row["score"] == 0.50
        assert row["hits"] == [24, 25, 28]
        assert row["children"] == ["4.1 恢复顺序", "4.2 恢复后必做"]

    def test_two_sections_are_ordered_by_score(self):
        docs = [
            _doc(10, 0.31, "部署 > 5. 回滚 > 5.1 决策矩阵"),
            _doc(24, 0.50, "部署 > 4. 恢复 > 4.1 恢复顺序"),
        ]
        rows, _ = section_table(docs)
        assert [r["title"] for r in rows] == ["4. 恢复", "5. 回滚"]

    def test_inherited_blocks_do_not_inflate_original_count(self):
        docs = [
            _doc(25, 0.50, "部署 > 4. 恢复 > 4.1 恢复顺序"),
            _doc(24, 0.50, "部署 > 4. 恢复 > 4.1 恢复顺序", neighbor_expand=True),
            _doc(26, 0.50, "部署 > 4. 恢复 > 4.1 恢复顺序", section_expand=True),
        ]
        rows, _ = section_table(docs)
        assert rows[0]["originals"] == 1
        assert rows[0]["inherited"] == 2
        assert rows[0]["score"] == 0.50

    def test_two_level_heading_is_unclassified(self):
        # 只有 H1 > H2 时 section_prefix 返回空串：这类块不属于任何「二级小节」，
        # 整节回填也不会碰它们，必须计入 unclassified 而不是硬塞进某一节。
        rows, unclassified = section_table([_doc(1, 0.9, "部署 > 4. 恢复")])
        assert rows == []
        assert unclassified == 1


class TestAggregateRuns:
    """`--rounds` 的聚合语义：均值而非末次，且不稳定的 fact 要被看见。"""

    def _run(self, cov, matched, missing, chars=100):
        return {
            "coverage": cov,
            "matched": matched,
            "missing": missing,
            "answer_len": chars,
            "elapsed_s": 10.0,
        }

    def test_mean_not_last_run(self):
        agg = aggregate_runs(
            [
                self._run(0.67, ["a", "b"], ["c"]),
                self._run(0.67, ["a", "b"], ["c"]),
                self._run(1.0, ["a", "b", "c"], []),
            ],
            ["a", "b", "c"],
        )
        # 末次是 1.0；均值才是 0.78
        assert agg["coverage"] == pytest.approx(0.78, abs=1e-3)
        assert agg["coverage_runs"] == [0.67, 0.67, 1.0]
        assert agg["coverage_min"] == 0.67 and agg["coverage_max"] == 1.0

    def test_unstable_fact_reported(self):
        agg = aggregate_runs(
            [self._run(0.5, ["a"], ["b"]), self._run(1.0, ["a", "b"], [])],
            ["a", "b"],
        )
        # b 在 2 次里命中 1 次：这种边缘点最该被看见，而不是按末次判成「命中」
        assert agg["fact_hit_rate"]["b"] == 0.5
        assert agg["unstable_facts"] == ["b"]

    def test_stable_facts_not_flagged(self):
        agg = aggregate_runs(
            [self._run(0.5, ["a"], ["b"]), self._run(0.5, ["a"], ["b"])],
            ["a", "b"],
        )
        assert agg["unstable_facts"] == []
        assert agg["fact_hit_rate"] == {"a": 1.0, "b": 0.0}

    def test_empty_runs_rejected(self):
        with pytest.raises(ValueError):
            aggregate_runs([], ["a"])


class TestPoolThresholds:
    """同上下文阈值必须合并后再比——分开比只会比出抽样噪声。"""

    def _records(self, specs):
        # specs: [(chunks, chars, coverage_runs)]，所有题共用同一组阈值
        records = [{"question": "q", "simulations": {}}]
        for t, (chunks, chars, runs) in specs.items():
            records[0]["simulations"][t] = {
                "chunks": chunks,
                "chars": chars,
                "added_sections": [],
                "coverage_runs": runs,
                "coverage": sum(runs) / len(runs),
            }
        return records

    def test_same_context_is_pooled(self):
        records = self._records(
            {0.4: (7, 2769, [0.67, 0.67, 1.0]), 0.5: (7, 2769, [0.67, 0.67, 0.67])}
        )
        groups = pool_thresholds(records, [0.4, 0.5])
        assert len(groups) == 1
        group = groups[0]
        assert group["thresholds"] == [0.4, 0.5]
        assert group["runs"] == 6  # 两档各 3 次，合并后噪声按 sqrt 收缩
        assert group["coverage"] == pytest.approx(0.725, abs=1e-3)

    def test_different_context_stays_separate(self):
        records = self._records(
            {0.4: (7, 2769, [1.0]), 0.5: (17, 4921, [0.25])}
        )
        groups = pool_thresholds(records, [0.4, 0.5])
        assert len(groups) == 2
        assert {tuple(g["thresholds"]) for g in groups} == {(0.4,), (0.5,)}

    def test_pick_prefers_fewer_chars_then_lower_threshold(self):
        groups = [
            {"thresholds": [0.4, 0.5], "coverage": 0.747, "avg_chars": 2780, "runs": 30},
            {"thresholds": [0.3], "coverage": 0.583, "avg_chars": 3246, "runs": 15},
        ]
        pick = pick_group(groups, tolerance=0.05)
        assert pick["thresholds"][0] == 0.4  # 等价组里取小

    def test_pick_none_without_coverage(self):
        assert pick_group([{"thresholds": [0.4], "coverage": None}], 0.05) is None


class TestSummarize:
    def _record(self, sims):
        return {"simulations": sims}

    def test_averages_only_answered_questions(self):
        records = [
            self._record({0.4: {"chunks": 6, "chars": 2000, "coverage": 0.8}}),
            self._record({0.4: {"chunks": 10, "chars": 4000, "coverage": None}}),
        ]
        row = summarize(records, [0.4])[0]
        assert row["questions"] == 2
        assert row["answered"] == 1
        assert row["avg_coverage"] == 0.8  # 不是 0.4
        assert row["avg_chars"] == 3000

    def test_missing_threshold_is_skipped(self):
        row = summarize([self._record({0.3: {"chunks": 4, "chars": 900}})], [0.3, 0.9])[1]
        assert row["questions"] == 0
        assert row["avg_coverage"] is None


class TestRuntimeConfigAndMultiQuery:
    """评测口径：记录真实生效配置、多查询走真实改写路径、清缓存只清评估用户。"""

    def test_clear_semantic_cache_scoped_to_eval_user(self, monkeypatch):
        from src.config import settings
        from src.services import context_builder  # noqa: F401
        from scripts import collect_section_scores as script

        scanned = []

        class _FakeRedis:
            def scan_iter(self, pattern):
                scanned.append(pattern)
                return iter(["rag:semcache:anonymous:all:m123", "rag:semcache:anonymous:kb:m456"])

            def delete(self, *keys):
                return len(keys)

        monkeypatch.setitem(sys.modules, "redis", type("R", (), {"Redis": lambda **kw: _FakeRedis()}))
        removed = script.clear_semantic_cache()

        assert removed == 2
        assert scanned == ["rag:semcache:anonymous:*"]
        assert settings is not None

    def test_resolve_kb_queries_uses_rewriter_when_enabled(self, monkeypatch):
        from src.config import settings
        from scripts.collect_section_scores import resolve_kb_queries

        monkeypatch.setattr(settings.processing, "KB_MULTI_QUERY_ENABLED", True)
        called = []

        class _Rewriter:
            async def rewrite_for_kb(self, question):
                called.append(question)
                return [question, "子问题A", "子问题B"]

        import asyncio

        result = asyncio.run(resolve_kb_queries("原问题", _Rewriter()))
        assert result == ["原问题", "子问题A", "子问题B"]
        assert called == ["原问题"]

    def test_resolve_kb_queries_disabled_or_failed_falls_back_single(self, monkeypatch):
        from src.config import settings
        from scripts.collect_section_scores import resolve_kb_queries

        class _NeverCalled:
            async def rewrite_for_kb(self, question):
                raise AssertionError("关闭时不应调用改写")

        import asyncio

        monkeypatch.setattr(settings.processing, "KB_MULTI_QUERY_ENABLED", False)
        assert asyncio.run(resolve_kb_queries("原问题", _NeverCalled())) == ["原问题"]

        class _Broken:
            async def rewrite_for_kb(self, question):
                raise RuntimeError("model down")

        monkeypatch.setattr(settings.processing, "KB_MULTI_QUERY_ENABLED", True)
        assert asyncio.run(resolve_kb_queries("原问题", _Broken())) == ["原问题"]

    def test_raw_hits_passes_multi_queries_and_restores_settings(self, monkeypatch):
        from src.config import settings
        from scripts.collect_section_scores import raw_hits

        captured = {}

        class _Service:
            async def retrieve(self, question, **kwargs):
                captured["question"] = question
                captured["kwargs"] = kwargs
                return []

        import asyncio

        monkeypatch.setattr(settings.processing, "KB_NEIGHBOR_EXPAND_ENABLED", True)
        monkeypatch.setattr(settings.processing, "KB_SECTION_EXPAND_ENABLED", True)
        monkeypatch.setattr(settings.processing, "TOP_K", 5)

        asyncio.run(raw_hits(_Service(), "原问题", ["kb1"], 8, queries=["原问题", "子问题"]))

        assert captured["question"] == "原问题"
        assert captured["kwargs"]["queries"] == ["原问题", "子问题"]
        assert captured["kwargs"]["kb_ids"] == ["kb1"]
        # 取原始命中时临时关回填、改 TOP_K，结束后必须还原
        assert settings.processing.KB_NEIGHBOR_EXPAND_ENABLED is True
        assert settings.processing.KB_SECTION_EXPAND_ENABLED is True
        assert settings.processing.TOP_K == 5

    def test_runtime_config_snapshot_records_effective_switches(self):
        from src.config import settings
        from scripts.collect_section_scores import runtime_config_snapshot

        snap = runtime_config_snapshot(7)
        assert snap["top_k"] == 7
        assert settings is not None
        for key in (
            "kb_multi_query_enabled",
            "kb_rerank_enabled",
            "kb_rerank_top_k",
            "kb_enable_hybrid_search",
            "kb_neighbor_expand_enabled",
            "kb_section_expand_enabled",
            "search_enable_multi_query",
        ):
            assert key in snap


class TestExperimentAttribution:
    def test_overrides_applied_before_runtime_snapshot(self, monkeypatch):
        from types import SimpleNamespace

        from src.config import settings
        from scripts.collect_section_scores import apply_cli_overrides, runtime_config_snapshot

        monkeypatch.setattr(settings.processing, "TOP_K", 3)
        monkeypatch.setattr(settings.processing, "KB_SECTION_EXPAND_SKIP_SCORE", 0.6)
        monkeypatch.setattr(settings.processing, "KB_MULTI_QUERY_RERANK_MAX_SUBQUERY", False)
        args = SimpleNamespace(top_k=7, skip_score=0.9)

        overrides = apply_cli_overrides(args, settings.processing)
        snap = runtime_config_snapshot(settings.processing.TOP_K)

        assert overrides == {"TOP_K": 7, "KB_SECTION_EXPAND_SKIP_SCORE": 0.9}
        assert settings.processing.TOP_K == 7
        assert snap["top_k"] == 7
        assert snap["kb_section_expand_skip_score"] == 0.9
        assert snap["kb_multi_query_rerank_max_subquery"] is False

        monkeypatch.setattr(settings.processing, "KB_MULTI_QUERY_RERANK_MAX_SUBQUERY", True)
        snap_on = runtime_config_snapshot(7)
        assert snap_on["kb_multi_query_rerank_max_subquery"] is True
        assert snap_on != snap

    def test_answer_with_threshold_records_actual_chain_runtime(self, monkeypatch):
        from src.config import settings
        from scripts.collect_section_scores import answer_with_threshold

        script = __import__("scripts.collect_section_scores", fromlist=["x"])
        monkeypatch.setattr(script, "clear_semantic_cache", lambda *a, **k: 0)

        captured = {}

        class _Chain:
            async def run(self, question, **kwargs):
                captured.update(kwargs)
                kwargs["runtime_holder"].update(
                    {
                        "rewritten_queries": [question, "子问题"],
                        "multi_query_attempted": True,
                        "multi_query_rewrite_error": None,
                        "score_sources": ["rerank"],
                        "rerank_fallback": False,
                        "semantic_cache_hit": False,
                    }
                )
                return "答案含 restore.sh", ["s"], [{}], "knowledge_base"

        monkeypatch.setattr(settings.processing, "TOP_K", 7)
        monkeypatch.setattr(settings.processing, "KB_MULTI_QUERY_RERANK_MAX_SUBQUERY", True)
        result = __import__("asyncio").run(
            answer_with_threshold(
                _Chain(), "问题", ["kb1"], None, ["restore.sh"], expand=False
            )
        )

        assert captured["runtime_holder"] is not None
        runtime = result["runtime"]
        assert runtime["top_k"] == 7
        assert runtime["rewritten_queries"] == ["问题", "子问题"]
        assert runtime["score_sources"] == ["rerank"]
        assert runtime["multi_query_rerank_max_subquery"] is True
        assert runtime["semantic_cache_hit"] is False
        assert result["coverage"] == 1.0

    def test_round_attribution_gaps_detects_missing_mismatch_and_cache_hit(self):
        from scripts.collect_section_scores import round_attribution_gaps

        cfg = {
            "top_k": 7,
            "kb_multi_query_enabled": True,
            "kb_rerank_enabled": True,
            "kb_rerank_top_k": 5,
            "kb_multi_query_rerank_max_subquery": True,
        }
        good = {
            "top_k": 7,
            "rewritten_queries": ["q", "q2"],
            "multi_query_enabled": True,
            "multi_query_attempted": True,
            "multi_query_rewrite_error": None,
            "multi_query_rerank_max_subquery": True,
            "rerank_enabled": True,
            "rerank_top_k": 5,
            "score_sources": ["rerank"],
            "rerank_fallback": False,
            "rerank_branch": "multi_max_subquery",
            "rerank_candidates": 5,
            "generation_failed": False,
            "semantic_cache_hit": False,
        }
        assert round_attribution_gaps(good, cfg) == []
        assert "missing:rewritten_queries" in round_attribution_gaps(
            {k: v for k, v in good.items() if k != "rewritten_queries"}, cfg
        )
        assert "mismatch:top_k" in round_attribution_gaps({**good, "top_k": 3}, cfg)
        assert "semantic_cache_hit" in round_attribution_gaps(
            {**good, "semantic_cache_hit": True}, cfg
        )

    def test_aggregate_preserves_runtime_runs_and_collect_gaps(self):
        from scripts.collect_section_scores import aggregate_runs, collect_attribution_gaps

        per_run = [
            {"coverage": 0.5, "matched": ["a"], "missing": ["b"], "runtime": {"top_k": 3}},
            {"coverage": 1.0, "matched": ["a", "b"], "missing": [], "runtime": {"top_k": 3}},
        ]
        agg = aggregate_runs(per_run, ["a", "b"])
        assert len(agg["runtime_runs"]) == 2

        records = [
            {
                "question": "Q1",
                "baseline": {"coverage": None, "runtime_runs": []},
                "simulations": {
                    0.4: {"coverage": 0.5, "runtime_runs": [{}]},
                    0.5: {"coverage": 0.5, "skipped_expansion": True},
                },
            }
        ]
        cfg = {
            "top_k": 7,
            "kb_multi_query_enabled": False,
            "kb_rerank_enabled": False,
            "kb_rerank_top_k": 5,
            "kb_multi_query_rerank_max_subquery": False,
        }
        gaps = collect_attribution_gaps(records, cfg, answer_enabled=True)
        assert gaps and gaps[0]["cell"] == "baseline"
        assert gaps[0]["gaps"] == ["runtime_runs_missing"]
        target = next(g for g in gaps if g["cell"] == "threshold:0.4")
        assert "missing:rewritten_queries" in target["gaps"]
        assert all(g["cell"] != "threshold:0.5" for g in gaps)


class TestAttributionExecutionProof:
    """第二轮复核：字段完整不等于实验真的执行，必须证明实际分支/降级/失败。"""

    def _cfg(self, **over):
        cfg = {
            "top_k": 3,
            "kb_multi_query_enabled": True,
            "kb_rerank_enabled": True,
            "kb_rerank_top_k": 3,
            "kb_multi_query_rerank_max_subquery": True,
        }
        cfg.update(over)
        return cfg

    def _runtime(self, **over):
        rt = {
            "top_k": 3,
            "rewritten_queries": ["q", "子问题"],
            "multi_query_enabled": True,
            "multi_query_attempted": True,
            "multi_query_rewrite_error": None,
            "multi_query_rerank_max_subquery": True,
            "rerank_enabled": True,
            "rerank_top_k": 3,
            "score_sources": ["rerank"],
            "rerank_fallback": False,
            "rerank_branch": "multi_max_subquery",
            "rerank_candidates": 3,
            "generation_failed": False,
            "semantic_cache_hit": False,
        }
        rt.update(over)
        return rt

    def test_rewrite_failure_dense_and_rerank_fallback_are_degraded_not_ready(self):
        from scripts.collect_section_scores import round_attribution_gaps, summarize_attribution

        bad = self._runtime(
            rewritten_queries=["q"],
            multi_query_rewrite_error="RuntimeError",
            score_sources=["dense"],
            rerank_fallback=True,
            rerank_branch="dense_fallback",
            rerank_candidates=None,
        )
        gaps = round_attribution_gaps(bad, self._cfg())
        for code in (
            "multi_query_rewrite_failed",
            "multi_query_not_effective",
            "retrieval_degraded:dense",
            "rerank_fallback",
            "rerank_not_executed",
            "subquery_rerank_not_triggered",
        ):
            assert code in gaps, code
        assert "subquery_rerank_not_triggered" in gaps

        records = [
            {
                "question": "Q",
                "baseline": {"coverage": 0.5, "runtime_runs": [bad]},
                "simulations": {},
            }
        ]
        summary = summarize_attribution(records, self._cfg(), answer_enabled=True)
        assert summary["ready"] is False
        for cat in (
            "rewrite_failed",
            "no_subquery",
            "retrieval_degraded",
            "rerank_failed",
            "experiment_not_triggered",
        ):
            assert summary["counts"].get(cat, 0) >= 1, cat
        assert summary["triggered_questions"] == []

    def test_failed_question_without_rounds_is_counted(self):
        from scripts.collect_section_scores import collect_attribution_gaps, summarize_attribution

        records = [{"question": "失败题", "error": "GenerationFailedError: x"}]
        gaps = collect_attribution_gaps(records, self._cfg(), answer_enabled=True)
        assert gaps == [
            {
                "question": "失败题",
                "cell": "question",
                "round": None,
                "gaps": ["question_failed_missing_rounds"],
                "categories": ["missing_rounds"],
            }
        ]
        summary = summarize_attribution(records, self._cfg(), answer_enabled=True)
        assert summary["ready"] is False
        assert summary["counts"]["missing_rounds"] == 1
        assert summary["counts"]["experiment_not_triggered"] == 1

    def test_all_rounds_not_triggered_and_partial_subset(self):
        from scripts.collect_section_scores import summarize_attribution

        not_triggered = self._runtime(
            rewritten_queries=["q"],
            rerank_branch="single",
            multi_query_rewrite_error=None,
        )
        records = [
            {"question": "Q1", "baseline": {"coverage": 0.5, "runtime_runs": [not_triggered]}}
        ]
        summary = summarize_attribution(records, self._cfg(), answer_enabled=True)
        assert summary["ready"] is False
        assert summary["counts"]["no_subquery"] >= 1
        assert summary["counts"]["experiment_not_triggered"] == 1
        assert summary["triggered_questions"] == []

        good = self._runtime()
        records_partial = [
            {"question": "Q1", "baseline": {"coverage": 0.5, "runtime_runs": [good]}},
            {"question": "Q2", "baseline": {"coverage": 0.5, "runtime_runs": [not_triggered]}},
        ]
        partial = summarize_attribution(records_partial, self._cfg(), answer_enabled=True)
        assert partial["ready"] is False  # Q2 有缺口
        assert partial["triggered_questions"] == ["Q1"]
        assert partial["triggered_rounds"] == 1 and partial["total_rounds"] == 2
        assert partial["actual_branches"] == ["multi_max_subquery", "single"]

    def test_two_groups_same_actual_branch_not_distinguishable(self):
        from scripts.collect_section_scores import branch_groups_distinguishable, summarize_attribution

        single_cfg = self._cfg(kb_multi_query_rerank_max_subquery=False)
        rt_single = self._runtime(
            multi_query_rerank_max_subquery=False,
            rerank_branch="single",
        )
        # 两组配置不同，但实际都只走了 single 分支，且都未触发多查询实验
        a = summarize_attribution(
            [{"question": "Q", "baseline": {"coverage": 0.5, "runtime_runs": [rt_single]}}],
            single_cfg,
            answer_enabled=True,
        )
        b = summarize_attribution(
            [{"question": "Q", "baseline": {"coverage": 0.5, "runtime_runs": [rt_single]}}],
            single_cfg,
            answer_enabled=True,
        )
        assert branch_groups_distinguishable(a, b) is False

        good = self._runtime()
        on = summarize_attribution(
            [{"question": "Q", "baseline": {"coverage": 0.5, "runtime_runs": [good]}}],
            self._cfg(),
            answer_enabled=True,
        )
        assert on["ready"] is True
        assert on["triggered_questions"] == ["Q"]
        other = summarize_attribution(
            [{"question": "Q", "baseline": {"coverage": 0.5, "runtime_runs": [good]}}],
            self._cfg(),
            answer_enabled=True,
        )
        other["actual_branches"] = ["single"]
        assert branch_groups_distinguishable(on, other) is True

    def test_failed_runs_are_separate_from_zero_coverage(self):
        from scripts.collect_section_scores import aggregate_runs

        agg = aggregate_runs(
            [
                {"coverage": None, "failed": True, "matched": [], "answer_len": 0, "elapsed_s": 1.0},
                {"coverage": 1.0, "failed": False, "matched": ["a"], "answer_len": 10, "elapsed_s": 2.0},
            ],
            ["a"],
        )
        assert agg["coverage"] == 1.0
        assert agg["failed_runs"] == 1 and agg["total_runs"] == 2
        all_failed = aggregate_runs(
            [{"coverage": None, "failed": True, "matched": [], "answer_len": 0, "elapsed_s": 1.0}],
            ["a"],
        )
        assert all_failed["coverage"] is None and all_failed["failed_runs"] == 1


class TestEvalFailureHandling:
    def test_answer_with_threshold_marks_generation_failure_not_zero(self, monkeypatch):
        import asyncio

        from src.services.rag_chain import GenerationFailedError
        from scripts import collect_section_scores as script

        monkeypatch.setattr(script, "clear_semantic_cache", lambda *a, **k: 0)

        class _FailingChain:
            async def run(self, question, **kwargs):
                kwargs["runtime_holder"].update(
                    {
                        "top_k": 3,
                        "rewritten_queries": ["q"],
                        "multi_query_enabled": False,
                        "multi_query_attempted": False,
                        "multi_query_rewrite_error": None,
                        "rerank_enabled": True,
                        "rerank_top_k": 3,
                        "multi_query_rerank_max_subquery": False,
                        "score_sources": ["rerank"],
                        "rerank_fallback": False,
                        "rerank_branch": "single",
                        "rerank_candidates": 3,
                        "generation_failed": True,
                        "generation_error": "模型调用失败: boom",
                        "semantic_cache_hit": False,
                    }
                )
                raise GenerationFailedError("模型调用失败: boom", partial_answer="半截")

        result = asyncio.run(
            script.answer_with_threshold(
                _FailingChain(), "问题", ["kb1"], None, ["fact"], expand=False
            )
        )
        assert result["failed"] is True
        assert result["coverage"] is None
        assert result["runtime"]["generation_failed"] is True
        assert "boom" in (result["error"] or "")

        agg = script.aggregate_runs([result], ["fact"])
        assert agg["coverage"] is None
        assert agg["failed_runs"] == 1
        assert agg["total_runs"] == 1


class TestEvalRegressionRobustness:
    """第三轮复核：评测入口不能因空结果崩溃，归因不能漏掉未执行的重排/缺轮次。"""

    def _cfg(self, **over):
        cfg = {
            "top_k": 3,
            "kb_multi_query_enabled": True,
            "kb_rerank_enabled": True,
            "kb_rerank_top_k": 3,
            "kb_multi_query_rerank_max_subquery": False,
        }
        cfg.update(over)
        return cfg

    def _runtime(self, **over):
        rt = {
            "top_k": 3,
            "rewritten_queries": ["q", "子问题"],
            "multi_query_enabled": True,
            "multi_query_attempted": True,
            "multi_query_rewrite_error": None,
            "multi_query_rerank_max_subquery": False,
            "rerank_enabled": True,
            "rerank_top_k": 3,
            "score_sources": ["rerank"],
            "rerank_fallback": False,
            "rerank_branch": "single",
            "rerank_candidates": 3,
            "generation_failed": False,
            "semantic_cache_hit": False,
        }
        rt.update(over)
        return rt

    def test_rerank_enabled_with_missing_branch_candidates_or_sources_is_not_ready(self):
        from scripts.collect_section_scores import round_attribution_gaps, summarize_attribution

        broken = self._runtime(
            rerank_branch=None,
            rerank_candidates=None,
            score_sources=[],
            rewritten_queries=["q"],
        )
        gaps = round_attribution_gaps(broken, self._cfg())
        assert "rerank_not_executed" in gaps
        assert "invalid_rerank_candidates" in gaps
        assert "score_sources_missing" in gaps
        records = [
            {
                "question": "Q",
                "baseline": {"coverage": 0.5, "runtime_runs": [broken]},
                "simulations": {},
            }
        ]
        summary = summarize_attribution(records, self._cfg(), answer_enabled=True)
        assert summary["ready"] is False
        assert summary["triggered_rounds"] == 0

    def test_planned_rounds_missing_is_gap_not_ready(self):
        from scripts.collect_section_scores import summarize_attribution

        good = self._runtime()
        records = [
            {
                "question": "Q",
                "baseline": {"coverage": 0.5, "runtime_runs": [good]},
                "simulations": {},
            }
        ]
        cfg = self._cfg(planned_rounds=3)
        summary = summarize_attribution(records, cfg, answer_enabled=True)
        assert summary["ready"] is False
        assert summary["planned_rounds"] == 3
        assert summary["counts"].get("missing_rounds", 0) >= 1
        assert summary["triggered_rounds"] == 1

    def test_completed_rounds_alone_do_not_make_branch_groups_distinguishable(self):
        from scripts.collect_section_scores import branch_groups_distinguishable

        a = {
            "actual_branches": ["multi_max_subquery"],
            "actual_candidates": [5],
            "triggered_rounds": 3,
            "triggered_questions": ["Q"],
        }
        b = {
            "actual_branches": ["multi_max_subquery"],
            "actual_candidates": [5],
            "triggered_rounds": 1,
            "triggered_questions": ["Q"],
        }
        assert branch_groups_distinguishable(a, b) is False
        b["actual_candidates"] = [10]
        assert branch_groups_distinguishable(a, b) is True

    def test_summary_row_and_gap_line_handle_none(self):
        from scripts.collect_section_scores import format_gap_line, format_summary_row

        row = summarize(
            [
                {
                    "question": "Q",
                    "simulations": {},
                }
            ],
            [0.4],
        )[0]
        assert row["avg_chunks"] is None and row["avg_chars"] is None
        line = format_summary_row(row)
        assert "0.40" in line and "-" in line
        gap_line = format_gap_line(
            {
                "question": None,
                "cell": "experiment",
                "round": None,
                "gaps": ["experiment_not_triggered"],
            }
        )
        assert "（全局）" in gap_line and "experiment_not_triggered" in gap_line

    def test_main_entry_writes_json_when_no_hits(self, tmp_path, monkeypatch):
        import asyncio

        from scripts import collect_section_scores as script

        questions = tmp_path / "questions.json"
        questions.write_text(
            json.dumps(
                {
                    "thresholds": [0.4],
                    "questions": [{"question": "无命中问题", "facts": ["fact"]}],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        out = tmp_path / "out.json"

        class _FakeModelManager:
            async def load_from_db(self):
                return None

        class _FakeVectorStore:
            milvus_service = None

        class _FakeVSManager:
            @staticmethod
            async def get_instance():
                return _FakeVectorStore()

        class _FakeRetrieval:
            def __init__(self, vs):
                self.vs = vs

        class _FakeRewriter:
            pass

        async def _no_hits(*args, **kwargs):
            return []

        class _FakeRAGChain:
            @staticmethod
            async def get_instance(vs):
                return _FakeRAGChain()

            async def run(self, question, **kwargs):
                kwargs["runtime_holder"].update(
                    self_placeholder_runtime()
                )
                return "answer", [], {}, ""

        def self_placeholder_runtime():
            return {
                "top_k": 3,
                "rewritten_queries": ["无命中问题"],
                "multi_query_enabled": False,
                "multi_query_attempted": False,
                "multi_query_rewrite_error": None,
                "multi_query_rerank_max_subquery": False,
                "rerank_enabled": False,
                "rerank_top_k": 3,
                "score_sources": ["rerank"],
                "rerank_fallback": False,
                "rerank_branch": "single",
                "rerank_candidates": 3,
                "generation_failed": False,
                "semantic_cache_hit": False,
            }

        import src.services.kb_retrieval_service as kb_service_mod
        import src.services.model_manager as mm_mod
        import src.services.query_rewriter as qr_mod
        import src.services.rag_chain as rag_mod
        import src.services.vector_store as vs_mod

        monkeypatch.setattr(mm_mod, "model_manager", _FakeModelManager())
        monkeypatch.setattr(vs_mod, "VectorStoreManager", _FakeVSManager)
        monkeypatch.setattr(kb_service_mod, "KBRetrievalService", _FakeRetrieval)
        monkeypatch.setattr(qr_mod, "QueryRewriter", _FakeRewriter)
        monkeypatch.setattr(rag_mod, "RAGChain", _FakeRAGChain)
        monkeypatch.setattr(script, "raw_hits", _no_hits)
        monkeypatch.setattr(script, "clear_semantic_cache", lambda *a, **k: 0)

        args = script.build_parser().parse_args(
            [
                "--questions",
                str(questions),
                "--kb",
                "kb1",
                "--answer",
                "--rounds",
                "1",
                "--out",
                str(out),
            ]
        )
        rc = asyncio.run(script.main_async(args))
        assert rc == 1
        payload = json.loads(out.read_text(encoding="utf-8"))
        assert payload["records"][0]["error"].startswith("检索无命中")
        assert "attribution" in payload

    def test_main_entry_writes_json_when_multi_query_not_triggered(
        self, tmp_path, monkeypatch
    ):
        import asyncio

        from langchain_core.documents import Document

        from scripts import collect_section_scores as script

        questions = tmp_path / "questions.json"
        questions.write_text(
            json.dumps(
                {
                    "thresholds": [0.4],
                    "questions": [{"question": "多查询未触发", "facts": ["fact"]}],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        out = tmp_path / "out.json"

        class _FakeModelManager:
            async def load_from_db(self):
                return None

        class _FakeVectorStore:
            milvus_service = None

        class _FakeVSManager:
            @staticmethod
            async def get_instance():
                return _FakeVectorStore()

        class _FakeRetrieval:
            def __init__(self, vs):
                self.vs = vs

        class _FakeRewriter:
            async def rewrite_for_kb(self, question):
                return [question]

        async def _one_hit(*args, **kwargs):
            return [
                Document(
                    page_content="doc text",
                    metadata={
                        "document_id": "d1",
                        "chunk_index": 1,
                        "heading_path": "H1 > H2",
                        "rerank_score": 0.5,
                    },
                )
            ]

        async def _fake_simulate(*args, **kwargs):
            return {
                "chunks": 1,
                "chars": 10,
                "added_chunks": 0,
                "added_sections": [],
                "coverage": None,
                "answer_len": None,
                "elapsed_s": None,
            }

        class _FakeRAGChain:
            @staticmethod
            async def get_instance(vs):
                return _FakeRAGChain()

            async def run(self, question, **kwargs):
                kwargs["runtime_holder"].update(
                    {
                        "top_k": 3,
                        "rewritten_queries": [question],
                        "multi_query_enabled": True,
                        "multi_query_attempted": True,
                        "multi_query_rewrite_error": None,
                        "multi_query_rerank_max_subquery": False,
                        "rerank_enabled": False,
                        "rerank_top_k": 3,
                        "score_sources": ["rerank"],
                        "rerank_fallback": False,
                        "rerank_branch": "single",
                        "rerank_candidates": 3,
                        "generation_failed": False,
                        "semantic_cache_hit": False,
                    }
                )
                return "answer fact", [], {}, ""

        import src.services.kb_retrieval_service as kb_service_mod
        import src.services.model_manager as mm_mod
        import src.services.query_rewriter as qr_mod
        import src.services.rag_chain as rag_mod
        import src.services.vector_store as vs_mod

        monkeypatch.setattr(mm_mod, "model_manager", _FakeModelManager())
        monkeypatch.setattr(vs_mod, "VectorStoreManager", _FakeVSManager)
        monkeypatch.setattr(kb_service_mod, "KBRetrievalService", _FakeRetrieval)
        monkeypatch.setattr(qr_mod, "QueryRewriter", _FakeRewriter)
        monkeypatch.setattr(rag_mod, "RAGChain", _FakeRAGChain)
        monkeypatch.setattr(script, "raw_hits", _one_hit)
        monkeypatch.setattr(script, "clear_semantic_cache", lambda *a, **k: 0)
        monkeypatch.setattr(script, "section_table", lambda docs: ([], 0))
        monkeypatch.setattr(script, "simulate", _fake_simulate)
        p = script.settings.processing
        monkeypatch.setattr(p, "KB_MULTI_QUERY_ENABLED", True, raising=False)
        monkeypatch.setattr(p, "KB_ENABLE_HYBRID_SEARCH", True, raising=False)
        monkeypatch.setattr(p, "KB_RERANK_ENABLED", False, raising=False)
        monkeypatch.setattr(p, "KB_HYBRID_RERANK_TOP_K", 3, raising=False)
        monkeypatch.setattr(p, "KB_MULTI_QUERY_RERANK_MAX_SUBQUERY", False, raising=False)
        monkeypatch.setattr(p, "KB_SECTION_EXPAND_SKIP_SCORE", 0.9, raising=False)

        args = script.build_parser().parse_args(
            [
                "--questions",
                str(questions),
                "--kb",
                "kb1",
                "--answer",
                "--rounds",
                "3",
                "--out",
                str(out),
            ]
        )
        rc = asyncio.run(script.main_async(args))
        assert rc == 0
        payload = json.loads(out.read_text(encoding="utf-8"))
        assert payload["attribution"]["ready"] is False
        assert any(
            gap.get("cell") == "experiment"
            and "experiment_not_triggered" in gap.get("gaps", [])
            for gap in payload["attribution"]["gaps"]
        )
