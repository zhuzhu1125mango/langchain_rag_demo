"""B2b-00a 离线生成契约测试（仅测试用，纯标准库，无网络/真实模型/数据库）。

pytest 发现：backend 目录下 ``pytest tests/b2b_offline``。
覆盖：
1. 原 B2b-00 22 项：成功链路、确定性、故障注入、幂等、并发锁、取消、门禁、校验器；
2. review-f139676 复核 8 项：1 正常对照 + 7 反例（空白名单/缺 validity/执行中撤回/
   执行中取消/refused/未知字段/重复 pid）；
3. B2b-00a 新增：取消键重放、双版本原子性、并行取消与删除、重启恢复、
   refused/partial 组合、段落级未知字段、user_stated 服务端依据。
"""

from __future__ import annotations

import threading
import time
import unittest

from .mock_model import (
    MockBatchStore,
    MockGenerationModel,
    MockHttpError,
    make_material,
    quote_hash,
    validate_generation_output,
)

SNAPSHOT = "snap-b2b00-test"
OUTLINE_ID = "ver-outline-1"
OUTLINE_SHA = "a" * 64
SNAPSHOT_SHA = "b" * 64


def build_fixture():
    materials = [
        make_material(
            snapshot_id=SNAPSHOT,
            note_id="note-a",
            note_version=1,
            note_text="合成笔记A：周末在南京老门东散步，看到城墙下的梧桐叶。",
            paragraph_id="p-a1",
        ),
        make_material(
            snapshot_id=SNAPSHOT,
            note_id="note-b",
            note_version=2,
            note_text="合成笔记B：咖啡馆的手冲带有柑橘和蜂蜜香气。",
            paragraph_id="p-b1",
        ),
    ]
    outline_content = {
        "title": "合成周末随笔",
        "paragraphs": [
            {"paragraph_id": "o1", "role": "heading", "text": "一、城墙与梧桐"},
            {
                "paragraph_id": "o2",
                "role": "paragraph",
                "text": "老门东的午后",
                "source_hints": [{"note_id": "note-a", "note_version": 1, "paragraph_id": "p-a1"}],
            },
            {
                "paragraph_id": "o3",
                "role": "paragraph",
                "text": "咖啡与香气",
                "source_hints": [{"note_id": "note-b", "note_version": 2, "paragraph_id": "p-b1"}],
            },
        ],
    }
    return materials, outline_content


def base_payload(request_id="gen-test-0001", **overrides):
    payload = {
        "client_request_id": request_id,
        "snapshot_id": SNAPSHOT,
        "outline_version_id": OUTLINE_ID,
        "outline_sha256": OUTLINE_SHA,
        "variants": ["original_voice"],
        "model_route": "default",
    }
    payload.update(overrides)
    return payload


def base_context(materials, outline_content, **overrides):
    ctx = {
        "account_active": True,
        "writing_status": "active",
        "writing_snapshot_id": SNAPSHOT,
        "snapshot_validity": {"valid": True},
        "snapshot_sha256": SNAPSHOT_SHA,
        "outline": {"id": OUTLINE_ID, "sha256": OUTLINE_SHA, "is_latest": True,
                    "kind": "outline", "version": 1},
        "confirmation": {"matched": True, "reasons": []},
        "materials": materials,
        "outline_content": outline_content,
    }
    ctx.update(overrides)
    return ctx


def run_blocking_submit(store, *, user_id="u-a", writing_id="wri-lock", payload=None, ctx=None):
    """在线程中提交一个 block_until_cancel 批次，返回 (thread, result_dict)。"""
    result = {}

    def worker():
        try:
            status, body, _ = store.submit(
                user_id=user_id, writing_id=writing_id,
                payload=payload or base_payload("gen-lock-1"),
                context=ctx or base_context(*build_fixture()),
            )
            result["status"] = status
            result["batch"] = body["batch"]
        except Exception as exc:  # noqa: BLE001
            result["error"] = exc

    thread = threading.Thread(target=worker)
    thread.start()
    deadline = time.time() + 5
    while time.time() < deadline:
        active = [b for b in store.batches.values() if b["writing_id"] == writing_id]
        if active and active[0]["status"] == "running":
            break
        time.sleep(0.02)
    return thread, result


# ---------------------------------------------------------------------------
# 原 22 项
# ---------------------------------------------------------------------------


class HappyPathTests(unittest.TestCase):
    def setUp(self):
        self.materials, self.outline = build_fixture()
        self.store = MockBatchStore()

    def test_01_success_schema_and_citations(self):
        status, body, replay = self.store.submit(
            user_id="u-a", writing_id="wri-1", payload=base_payload(),
            context=base_context(self.materials, self.outline),
        )
        self.assertEqual(status, 200)
        self.assertFalse(replay)
        batch = body["batch"]
        self.assertEqual(batch["status"], "succeeded")
        self.assertEqual(batch["status_alias"], "completed")
        self.assertEqual(len(batch["versions_summary"]), 1)
        version = batch["versions_summary"][0]
        self.assertEqual(version["kind"], "draft")
        self.assertEqual(version["variant"], "original_voice")
        self.assertEqual(version["generation_batch_id"], batch["id"])

        model = MockGenerationModel()
        request = {
            "client_request_id": "gen-validate",
            "snapshot_id": SNAPSHOT,
            "outline": self.outline,
            "materials": self.materials,
        }
        output = model.generate(request, "original_voice")
        errors = validate_generation_output(
            output, snapshot_id=SNAPSHOT, materials=self.materials, user_stated_base_ids=set()
        )
        self.assertEqual(errors, [], msg=errors)

        citations = [c for p in output["paragraphs"] for c in p["citations"]]
        self.assertEqual(len(citations), 2)
        for cite in citations:
            self.assertEqual(cite["snapshot_id"], SNAPSHOT)
            self.assertEqual(cite["quote_hash"], quote_hash(cite["quote"]))
            material = next(m for m in self.materials if m["note_id"] == cite["note_id"])
            self.assertEqual(material["note_text"][cite["char_start"]:cite["char_end"]], cite["quote"])

    def test_02_deterministic_content_hash(self):
        def run():
            store = MockBatchStore()
            _, body, _ = store.submit(
                user_id="u-a", writing_id="wri-1", payload=base_payload("gen-det-1"),
                context=base_context(*build_fixture()),
            )
            return body["batch"]["versions_summary"][0]["content_sha256"]

        self.assertEqual(run(), run())


class FaultInjectionTests(unittest.TestCase):
    def setUp(self):
        self.materials, self.outline = build_fixture()

    def _submit_with_fault(self, fault, request_id="gen-fault-1"):
        model = MockGenerationModel(faults={fault})
        store = MockBatchStore(model=model)
        _, body, _ = store.submit(
            user_id="u-a", writing_id="wri-1", payload=base_payload(request_id),
            context=base_context(self.materials, self.outline),
        )
        return store, body["batch"]

    def test_03_unknown_citation_rejected_no_version(self):
        _, batch = self._submit_with_fault("unknown_citation")
        self.assertEqual(batch["status"], "failed")
        self.assertEqual(batch["error_code"], "citation_invalid")
        self.assertEqual(batch["versions_summary"], [])

    def test_04_invalid_json_failed(self):
        _, batch = self._submit_with_fault("invalid_json")
        self.assertEqual(batch["status"], "failed")
        self.assertEqual(batch["error_code"], "model_invalid_response")
        self.assertEqual(batch["versions_summary"], [])

    def test_05_timeout_then_new_key_retry_succeeds(self):
        model = MockGenerationModel(faults={"timeout"})
        store = MockBatchStore(model=model)
        _, failed, _ = store.submit(
            user_id="u-a", writing_id="wri-1", payload=base_payload("gen-timeout-1"),
            context=base_context(self.materials, self.outline),
        )
        self.assertEqual(failed["batch"]["status"], "failed")
        self.assertEqual(failed["batch"]["error_code"], "model_timeout")

        replay_status, replay_body, is_replay = store.submit(
            user_id="u-a", writing_id="wri-1", payload=base_payload("gen-timeout-1"),
            context=base_context(self.materials, self.outline),
        )
        self.assertEqual(replay_status, 200)
        self.assertTrue(is_replay)
        self.assertEqual(replay_body["batch"]["id"], failed["batch"]["id"])
        self.assertEqual(len(model.calls), 1)

        model.faults.clear()
        _, ok, _ = store.submit(
            user_id="u-a", writing_id="wri-1", payload=base_payload("gen-timeout-2"),
            context=base_context(self.materials, self.outline),
        )
        self.assertEqual(ok["batch"]["status"], "succeeded")

    def test_06_partial_failure_no_partial_versions(self):
        _, batch = self._submit_with_fault("partial_failure")
        self.assertEqual(batch["status"], "failed")
        self.assertEqual(batch["error_code"], "model_partial")
        self.assertEqual(batch["versions_summary"], [])

    def test_07_malformed_schema_rejected(self):
        _, batch = self._submit_with_fault("malformed_schema")
        self.assertEqual(batch["status"], "failed")
        self.assertIn(batch["error_code"], {"output_schema_invalid", "citation_invalid"})


class IdempotencyAndLockTests(unittest.TestCase):
    def setUp(self):
        self.materials, self.outline = build_fixture()
        self.store = MockBatchStore()
        self.ctx = base_context(self.materials, self.outline)

    def test_08_replay_same_key_digest(self):
        payload = base_payload("gen-idem-1")
        _, first, replay1 = self.store.submit(user_id="u-a", writing_id="wri-1", payload=payload, context=self.ctx)
        _, second, replay2 = self.store.submit(user_id="u-a", writing_id="wri-1", payload=payload, context=self.ctx)
        self.assertFalse(replay1)
        self.assertTrue(replay2)
        self.assertEqual(first["batch"]["id"], second["batch"]["id"])

    def test_09_same_key_changed_digest_conflict(self):
        payload = base_payload("gen-idem-2")
        self.store.submit(user_id="u-a", writing_id="wri-1", payload=payload, context=self.ctx)
        changed = base_payload("gen-idem-2", variants=["literary_prose"])
        with self.assertRaises(MockHttpError) as cm:
            self.store.submit(user_id="u-a", writing_id="wri-1", payload=changed, context=self.ctx)
        self.assertEqual(cm.exception.status_code, 409)
        self.assertEqual(cm.exception.code, "idempotency_conflict")

    def test_10_scope_conflict_other_writing(self):
        payload = base_payload("gen-idem-3")
        self.store.submit(user_id="u-a", writing_id="wri-1", payload=payload, context=self.ctx)
        with self.assertRaises(MockHttpError) as cm:
            self.store.submit(user_id="u-a", writing_id="wri-2", payload=payload, context=self.ctx)
        self.assertEqual(cm.exception.code, "idempotency_scope_conflict")

    def test_11_concurrency_lock_409(self):
        model = MockGenerationModel(faults={"block_until_cancel"})
        store = MockBatchStore(model=model)
        thread, result = run_blocking_submit(store)
        self.addCleanup(thread.join, 5)

        with self.assertRaises(MockHttpError) as cm:
            store.submit(
                user_id="u-a", writing_id="wri-lock", payload=base_payload("gen-lock-2"),
                context=base_context(*build_fixture()),
            )
        self.assertEqual(cm.exception.status_code, 409)
        self.assertEqual(cm.exception.code, "generation_in_progress")
        self.assertIn("batch_id", cm.exception.extra)

        batch_id = cm.exception.extra["batch_id"]
        store.cancel_batch(user_id="u-a", writing_id="wri-lock", batch_id=batch_id)
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(result["batch"]["status"], "cancelled")

    def test_12_cancel_terminal_batch_409(self):
        _, body, _ = self.store.submit(
            user_id="u-a", writing_id="wri-1", payload=base_payload("gen-cancel-1"), context=self.ctx
        )
        with self.assertRaises(MockHttpError) as cm:
            self.store.cancel_batch(user_id="u-a", writing_id="wri-1", batch_id=body["batch"]["id"])
        self.assertEqual(cm.exception.status_code, 409)
        self.assertEqual(cm.exception.code, "batch_not_cancelable")


class GateTests(unittest.TestCase):
    def setUp(self):
        self.materials, self.outline = build_fixture()

    def test_13_source_invalidated_409_and_replay_sealed(self):
        store = MockBatchStore()
        ctx = base_context(self.materials, self.outline,
                            snapshot_validity={"valid": False, "invalid_reason": "note_deleted"})
        with self.assertRaises(MockHttpError) as cm:
            store.submit(user_id="u-a", writing_id="wri-1", payload=base_payload("gen-src-1"), context=ctx)
        self.assertEqual(cm.exception.status_code, 409)
        self.assertEqual(cm.exception.code, "source_invalidated")
        with self.assertRaises(MockHttpError) as cm2:
            store.submit(user_id="u-a", writing_id="wri-1", payload=base_payload("gen-src-1"), context=ctx)
        self.assertEqual(cm2.exception.code, "source_invalidated")

    def test_14_outline_stale(self):
        store = MockBatchStore()
        ctx = base_context(self.materials, self.outline,
                           outline={"id": OUTLINE_ID, "sha256": "f" * 64, "is_latest": True,
                                    "kind": "outline", "version": 2})
        with self.assertRaises(MockHttpError) as cm:
            store.submit(user_id="u-a", writing_id="wri-1", payload=base_payload("gen-stale-1"), context=ctx)
        self.assertEqual(cm.exception.code, "outline_stale")

    def test_15_outline_not_confirmed(self):
        store = MockBatchStore()
        ctx = base_context(self.materials, self.outline,
                           confirmation={"matched": False, "reasons": ["outline_not_confirmed"]})
        with self.assertRaises(MockHttpError) as cm:
            store.submit(user_id="u-a", writing_id="wri-1", payload=base_payload("gen-conf-1"), context=ctx)
        self.assertEqual(cm.exception.code, "outline_not_confirmed")

    def test_16_route_whitelist(self):
        store = MockBatchStore()
        with self.assertRaises(MockHttpError) as cm:
            store.submit(
                user_id="u-a", writing_id="wri-1",
                payload=base_payload("gen-route-1", model_route="external-evil"),
                context=base_context(self.materials, self.outline),
            )
        self.assertEqual(cm.exception.status_code, 400)
        self.assertEqual(cm.exception.code, "external_provider_not_allowed")

    def test_17_disabled_returns_503_and_persists_failed_batch(self):
        store = MockBatchStore(enabled=False)
        with self.assertRaises(MockHttpError) as cm:
            store.submit(
                user_id="u-a", writing_id="wri-1", payload=base_payload("gen-off-1"),
                context=base_context(self.materials, self.outline),
            )
        self.assertEqual(cm.exception.status_code, 503)
        self.assertEqual(cm.exception.code, "model_unavailable")
        batch = cm.exception.extra["batch"]
        self.assertEqual(batch["status"], "failed")
        self.assertEqual(batch["error_code"], "model_unavailable")
        self.assertEqual(batch["versions_summary"], [])

    def test_18_quota_429(self):
        store = MockBatchStore(daily_limit=1)
        ctx = base_context(self.materials, self.outline)
        store.submit(user_id="u-a", writing_id="wri-1", payload=base_payload("gen-quota-1"), context=ctx)
        with self.assertRaises(MockHttpError) as cm:
            store.submit(user_id="u-a", writing_id="wri-1", payload=base_payload("gen-quota-2"), context=ctx)
        self.assertEqual(cm.exception.status_code, 429)
        self.assertEqual(cm.exception.code, "generation_quota_exceeded")

    def test_19_deleted_account_late_write_rejected(self):
        store = MockBatchStore()
        ctx = base_context(self.materials, self.outline, account_active=False)
        with self.assertRaises(MockHttpError) as cm:
            store.submit(user_id="u-gone", writing_id="wri-1", payload=base_payload("gen-gone-1"), context=ctx)
        self.assertEqual(cm.exception.status_code, 403)
        self.assertEqual(cm.exception.code, "account_not_found")

    def test_20_writing_deleted_rejected(self):
        store = MockBatchStore()
        ctx = base_context(self.materials, self.outline, writing_status="deleted")
        with self.assertRaises(MockHttpError) as cm:
            store.submit(user_id="u-a", writing_id="wri-1", payload=base_payload("gen-del-1"), context=ctx)
        self.assertEqual(cm.exception.status_code, 409)
        self.assertEqual(cm.exception.code, "generation_not_allowed_in_state")


class ValidatorUnitTests(unittest.TestCase):
    def test_21_hash_and_range_detection(self):
        materials, outline = build_fixture()
        model = MockGenerationModel()
        request = {"client_request_id": "gen-v", "snapshot_id": SNAPSHOT,
                   "outline": outline, "materials": materials}
        output = model.generate(request, "original_voice")
        self.assertEqual(
            validate_generation_output(output, snapshot_id=SNAPSHOT, materials=materials,
                                       user_stated_base_ids=set()),
            [],
        )
        output["paragraphs"][1]["citations"][0]["quote"] = "被篡改的引用"
        errors = validate_generation_output(output, snapshot_id=SNAPSHOT, materials=materials)
        self.assertTrue(any("quote" in e for e in errors), errors)

    def test_22_snapshot_identity_mismatch(self):
        materials, outline = build_fixture()
        model = MockGenerationModel()
        request = {"client_request_id": "gen-v2", "snapshot_id": SNAPSHOT,
                   "outline": outline, "materials": materials}
        output = model.generate(request, "original_voice")
        output["paragraphs"][1]["citations"][0]["snapshot_id"] = "snap-other"
        errors = validate_generation_output(output, snapshot_id=SNAPSHOT, materials=materials)
        self.assertTrue(any("snapshot_identity" in e for e in errors), errors)


# ---------------------------------------------------------------------------
# review-f139676 复核 8 项（与 review-f139676/test_b2b_contract_review.py 同构）
# ---------------------------------------------------------------------------


class ReviewRegressionTests(unittest.TestCase):
    def check_case(self, case):
        materials, outline = build_fixture()
        ctx = base_context(materials, outline)
        if case == "missing_validity":
            ctx.pop("snapshot_validity")

        class Stub(MockGenerationModel):
            def generate(self, *args, **kwargs):
                out = super().generate(*args, **kwargs)
                if case == "unknown_field":
                    out["extra"] = "unexpected"
                if case == "refusal":
                    return {"title": "no material", "status": "refused", "paragraphs": []}
                if case == "duplicate":
                    out["paragraphs"][1]["paragraph_id"] = out["paragraphs"][0]["paragraph_id"]
                if case == "withdraw":
                    ctx["snapshot_validity"]["valid"] = False
                if case == "cancel":
                    bid = next(iter(store.batches))
                    store.cancel_batch(user_id="fixture", writing_id="wri", batch_id=bid,
                                       client_request_id="cancel-test-0001")
                return out

        model = Stub()
        store = MockBatchStore(model=model,
                               allowed_routes=set() if case == "empty_allowlist" else {"default"})
        try:
            _, response, _ = store.submit(
                user_id="fixture", writing_id="wri", payload=base_payload(), context=ctx
            )
            batch = response["batch"]
        except MockHttpError as ex:
            if case not in ("missing_validity", "empty_allowlist"):
                raise
            self.assertEqual(model.calls, [])
            self.assertIn(ex.code, {
                "model_unavailable", "source_invalidated",
                "snapshot_mismatch", "external_provider_not_allowed",
            })
            return

        if case == "control":
            self.assertEqual(batch["status"], "succeeded")
            self.assertEqual(len(batch["versions_summary"]), 1)
            return
        if case in ("missing_validity", "empty_allowlist"):
            self.assertEqual(len(model.calls), 0)
        if case == "withdraw":
            self.assertEqual(batch["status"], "invalidated")
        if case == "cancel":
            self.assertEqual(batch["status"], "cancelled")
        self.assertNotEqual(batch["status"], "succeeded")
        self.assertFalse(batch["versions_summary"])

    def test_r01_control(self):
        self.check_case("control")

    def test_r02_empty_route_allowlist(self):
        self.check_case("empty_allowlist")

    def test_r03_missing_validity(self):
        self.check_case("missing_validity")

    def test_r04_unexpected_field(self):
        self.check_case("unknown_field")

    def test_r05_refusal_is_not_a_draft(self):
        self.check_case("refusal")

    def test_r06_duplicate_paragraph_identity(self):
        self.check_case("duplicate")

    def test_r07_withdraw_during_call(self):
        self.check_case("withdraw")

    def test_r08_cancel_during_call(self):
        self.check_case("cancel")


# ---------------------------------------------------------------------------
# B2b-00a 新增覆盖
# ---------------------------------------------------------------------------


class CancelIdempotencyTests(unittest.TestCase):
    def test_cancel_same_key_replay_and_other_key_409(self):
        model = MockGenerationModel(faults={"block_until_cancel"})
        store = MockBatchStore(model=model)
        thread, result = run_blocking_submit(store, writing_id="wri-cancel-idem")
        self.addCleanup(thread.join, 5)
        bid = next(iter(store.batches))

        first = store.cancel_batch(user_id="u-a", writing_id="wri-cancel-idem",
                                   batch_id=bid, client_request_id="cancel-key-0001")
        self.assertFalse(first["replay"])
        second = store.cancel_batch(user_id="u-a", writing_id="wri-cancel-idem",
                                    batch_id=bid, client_request_id="cancel-key-0001")
        self.assertTrue(second["replay"])
        self.assertEqual(second["batch"]["id"], bid)

        thread.join(timeout=5)
        self.assertEqual(result["batch"]["status"], "cancelled")

        # 终态后异键取消 → 409。
        with self.assertRaises(MockHttpError) as cm:
            store.cancel_batch(user_id="u-a", writing_id="wri-cancel-idem",
                               batch_id=bid, client_request_id="cancel-key-0002")
        self.assertEqual(cm.exception.status_code, 409)
        self.assertEqual(cm.exception.code, "batch_not_cancelable")


class AtomicVariantsTests(unittest.TestCase):
    def test_second_variant_failure_no_versions(self):
        materials, outline = build_fixture()
        model = MockGenerationModel()
        model.faults_by_variant = {"literary_prose": {"invalid_json"}}
        store = MockBatchStore(model=model)
        payload = base_payload("gen-two-variants",
                               variants=["original_voice", "literary_prose"])
        _, body, _ = store.submit(
            user_id="u-a", writing_id="wri-two", payload=payload,
            context=base_context(materials, outline),
        )
        batch = body["batch"]
        self.assertEqual(batch["status"], "failed")
        self.assertEqual(batch["error_code"], "model_invalid_response")
        self.assertEqual(batch["versions_summary"], [])
        self.assertEqual(len(model.calls), 2)

    def test_all_variants_success_produces_two_versions(self):
        materials, outline = build_fixture()
        store = MockBatchStore()
        payload = base_payload("gen-two-ok",
                               variants=["original_voice", "literary_prose"])
        _, body, _ = store.submit(
            user_id="u-a", writing_id="wri-two-ok", payload=payload,
            context=base_context(materials, outline),
        )
        self.assertEqual(body["batch"]["status"], "succeeded")
        self.assertEqual(len(body["batch"]["versions_summary"]), 2)
        self.assertEqual(
            {v["variant"] for v in body["batch"]["versions_summary"]},
            {"original_voice", "literary_prose"},
        )


class ParallelCancelAndDeleteTests(unittest.TestCase):
    def test_cancel_and_withdraw_converge_terminal_no_versions(self):
        materials, outline = build_fixture()
        ctx = base_context(materials, outline)
        model = MockGenerationModel(faults={"block_until_cancel"})
        store = MockBatchStore(model=model)
        thread, result = run_blocking_submit(
            store, writing_id="wri-parallel", ctx=ctx,
            payload=base_payload("gen-parallel-1"),
        )
        self.addCleanup(thread.join, 5)
        bid = next(iter(store.batches))

        # 并行：取消请求 + 来源撤回（模拟删除/撤回并发）。
        store.cancel_batch(user_id="u-a", writing_id="wri-parallel", batch_id=bid,
                           client_request_id="cancel-parallel-1")
        ctx["snapshot_validity"]["valid"] = False

        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertIn(result["batch"]["status"], {"cancelled", "invalidated"})
        self.assertEqual(result["batch"]["versions_summary"], [])


class RestartRecoveryTests(unittest.TestCase):
    def test_interrupted_batch_reclaimed_and_retry_new_key(self):
        materials, outline = build_fixture()
        store = MockBatchStore()
        batch = store._new_batch(
            user_id="u-a", writing_id="wri-restart",
            payload=base_payload("gen-stuck-1"), digest="d" * 64,
            snapshot_sha=SNAPSHOT_SHA, outline_sha=OUTLINE_SHA, route="default",
        )
        batch["status"] = "running"
        batch["started_at"] = "2026-12-31T00:00:00Z"

        state = store.export_state()
        restored = MockBatchStore.restore_state(state)
        self.assertEqual(restored.recover_interrupted(), 1)
        recovered = restored.get_batch(user_id="u-a", writing_id="wri-restart", batch_id=batch["id"])
        self.assertEqual(recovered["batch"]["status"], "failed")
        self.assertEqual(recovered["batch"]["error_code"], "stale_batch_reclaimed")

        # 新实例上用新幂等键重试成功。
        _, body, _ = restored.submit(
            user_id="u-a", writing_id="wri-restart", payload=base_payload("gen-restart-2"),
            context=base_context(materials, outline),
        )
        self.assertEqual(body["batch"]["status"], "succeeded")

    def test_terminal_batch_survives_restart_and_replays(self):
        materials, outline = build_fixture()
        model = MockGenerationModel(faults={"timeout"})
        store = MockBatchStore(model=model)
        _, failed, _ = store.submit(
            user_id="u-a", writing_id="wri-restart2", payload=base_payload("gen-restart-fail"),
            context=base_context(materials, outline),
        )
        batch_id = failed["batch"]["id"]
        state = store.export_state()

        restored = MockBatchStore.restore_state(state, model=MockGenerationModel())
        self.assertEqual(restored.recover_interrupted(), 0)
        _, replay, is_replay = restored.submit(
            user_id="u-a", writing_id="wri-restart2", payload=base_payload("gen-restart-fail"),
            context=base_context(materials, outline),
        )
        self.assertTrue(is_replay)
        self.assertEqual(replay["batch"]["id"], batch_id)
        self.assertEqual(replay["batch"]["status"], "failed")


class RefusedPartialTests(unittest.TestCase):
    def _store_with_output(self, output, request_id="gen-refuse-1"):
        materials, outline = build_fixture()

        class Stub(MockGenerationModel):
            def generate(self, *args, **kwargs):
                return output

        store = MockBatchStore(model=Stub())
        _, body, _ = store.submit(
            user_id="u-a", writing_id="wri-refuse", payload=base_payload(request_id),
            context=base_context(materials, outline),
        )
        return body["batch"]

    def test_refused_empty_not_draft(self):
        batch = self._store_with_output(
            {"title": "no material", "status": "refused", "paragraphs": []}
        )
        self.assertNotEqual(batch["status"], "succeeded")
        self.assertEqual(batch["error_code"], "generation_refused")
        self.assertEqual(batch["versions_summary"], [])

    def test_partial_not_succeeded(self):
        materials, outline = build_fixture()
        model = MockGenerationModel()
        good = model.generate(
            {"client_request_id": "x", "snapshot_id": SNAPSHOT, "outline": outline,
             "materials": materials},
            "original_voice",
        )
        good["status"] = "partial"
        batch = self._store_with_output(good, request_id="gen-partial-1")
        self.assertEqual(batch["status"], "failed")
        self.assertEqual(batch["error_code"], "output_partial")
        self.assertEqual(batch["versions_summary"], [])

    def test_refused_in_second_variant_atomic(self):
        materials, outline = build_fixture()

        class Stub(MockGenerationModel):
            def generate(self, request, variant, cancel_event=None):
                if variant == "original_voice":
                    return super().generate(request, variant, cancel_event)
                return {"title": "x", "status": "refused", "paragraphs": []}

        store = MockBatchStore(model=Stub())
        _, body, _ = store.submit(
            user_id="u-a", writing_id="wri-refuse2",
            payload=base_payload("gen-refuse-2", variants=["original_voice", "literary_prose"]),
            context=base_context(materials, outline),
        )
        self.assertEqual(body["batch"]["status"], "failed")
        self.assertEqual(body["batch"]["error_code"], "generation_refused")
        self.assertEqual(body["batch"]["versions_summary"], [])


class StrictSchemaTests(unittest.TestCase):
    def test_top_level_unknown_field_rejected(self):
        materials, outline = build_fixture()

        class Stub(MockGenerationModel):
            def generate(self, *args, **kwargs):
                out = super().generate(*args, **kwargs)
                out["unexpected_top"] = 1
                return out

        store = MockBatchStore(model=Stub())
        _, body, _ = store.submit(
            user_id="u-a", writing_id="wri-schema", payload=base_payload("gen-schema-1"),
            context=base_context(materials, outline),
        )
        self.assertEqual(body["batch"]["status"], "failed")
        self.assertEqual(body["batch"]["error_code"], "output_schema_invalid")
        self.assertTrue(any("unknown_top_level_fields" in e
                            for e in body["batch"].get("validation_errors", [])))

    def test_paragraph_unknown_field_rejected(self):
        materials, outline = build_fixture()

        class Stub(MockGenerationModel):
            def generate(self, *args, **kwargs):
                out = super().generate(*args, **kwargs)
                out["paragraphs"][0]["bogus_field"] = "x"
                return out

        store = MockBatchStore(model=Stub())
        _, body, _ = store.submit(
            user_id="u-a", writing_id="wri-schema2", payload=base_payload("gen-schema-2"),
            context=base_context(materials, outline),
        )
        self.assertEqual(body["batch"]["status"], "failed")
        self.assertTrue(any("unknown_fields" in e
                            for e in body["batch"].get("validation_errors", [])))

    def test_duplicate_paragraph_id_rejected(self):
        materials, outline = build_fixture()

        class Stub(MockGenerationModel):
            def generate(self, *args, **kwargs):
                out = super().generate(*args, **kwargs)
                out["paragraphs"][1]["paragraph_id"] = out["paragraphs"][0]["paragraph_id"]
                return out

        store = MockBatchStore(model=Stub())
        _, body, _ = store.submit(
            user_id="u-a", writing_id="wri-dup", payload=base_payload("gen-dup-1"),
            context=base_context(materials, outline),
        )
        self.assertEqual(body["batch"]["status"], "failed")
        self.assertTrue(any("duplicate_paragraph_id" in e
                            for e in body["batch"].get("validation_errors", [])))


class UserStatedBasisTests(unittest.TestCase):
    def test_model_user_stated_requires_server_basis(self):
        materials, outline = build_fixture()
        # 提纲中显式标记用户手述段落。
        outline["paragraphs"].append({
            "paragraph_id": "o9", "role": "paragraph",
            "text": "这是我本人的陈述", "user_stated": True,
        })
        store = MockBatchStore()
        _, body, _ = store.submit(
            user_id="u-a", writing_id="wri-us", payload=base_payload("gen-us-1"),
            context=base_context(materials, outline),
        )
        self.assertEqual(body["batch"]["status"], "succeeded",
                         msg=body["batch"].get("validation_errors"))

    def test_model_user_stated_without_basis_rejected(self):
        materials, outline = build_fixture()
        # 无标记：模型不得自行声明 user_stated（模拟器此时给 rewritten，校验拒绝无引述段）。
        outline["paragraphs"].append({
            "paragraph_id": "o9", "role": "paragraph", "text": "无依据的陈述",
        })
        store = MockBatchStore()
        _, body, _ = store.submit(
            user_id="u-a", writing_id="wri-us2", payload=base_payload("gen-us-2"),
            context=base_context(materials, outline),
        )
        self.assertEqual(body["batch"]["status"], "failed")

    def test_validator_direct_user_stated_without_basis(self):
        output = {
            "title": "t", "status": "ok", "warnings": [], "missing_points": [],
            "paragraphs": [{
                "paragraph_id": "p-o9", "role": "paragraph", "text": "x",
                "provenance": "user_stated", "citations": [],
                "review": {"status": "ok", "reason": None},
            }],
        }
        errors = validate_generation_output(
            output, snapshot_id=SNAPSHOT, materials=[], user_stated_base_ids=set()
        )
        self.assertTrue(any("user_stated_without_server_basis" in e for e in errors), errors)


class PreflightZeroCallTests(unittest.TestCase):
    def test_empty_allowlist_zero_calls(self):
        materials, outline = build_fixture()
        model = MockGenerationModel()
        store = MockBatchStore(model=model, allowed_routes=set())
        with self.assertRaises(MockHttpError) as cm:
            store.submit(
                user_id="u-a", writing_id="wri-z", payload=base_payload("gen-zero-1"),
                context=base_context(materials, outline),
            )
        self.assertEqual(cm.exception.code, "external_provider_not_allowed")
        self.assertEqual(model.calls, [])

    def test_missing_validity_zero_calls(self):
        materials, outline = build_fixture()
        model = MockGenerationModel()
        store = MockBatchStore(model=model)
        ctx = base_context(materials, outline)
        ctx.pop("snapshot_validity")
        with self.assertRaises(MockHttpError) as cm:
            store.submit(
                user_id="u-a", writing_id="wri-z2", payload=base_payload("gen-zero-2"), context=ctx
            )
        self.assertEqual(cm.exception.code, "source_invalidated")
        self.assertEqual(model.calls, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
