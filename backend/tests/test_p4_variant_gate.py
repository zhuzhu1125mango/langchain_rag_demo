"""P4 独立复核 review-d963b72f 定向整改验收（离线，仅回环模拟 HTTP 与进程内假传输）。

覆盖：
1. 每个变体返回后立即执行服务端业务校验：第一版缺引用/原文违规/审核状态错误
   时只调用一次模拟 HTTP，绝不发送第二次请求；
2. 两次请求之间短事务复核来源授权、取消状态、提纲确认与执行权，复核后立即
   释放连接（后续网络等待期间不持有数据库事务），最终提交前权威复核保留；
3. 严格处理 finish_reason、message.refusal、message.role、工具调用、段落顺序
   与段落角色，冲突响应不得落稿；
4. 真实回环模拟 HTTP 计数：首版失败仅 1 次 POST，第二版失败共 2 次 POST 且零稿，
   正常两稿且同键重放不增发请求。
"""

from __future__ import annotations

import copy
import json
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List

import pytest
from sqlalchemy import select

from src.models.personal_writing import (
    PersonalOutlineConfirmation,
    PersonalWritingGenerationBatch,
    PersonalWritingVersion,
)
from src.services import personal_generation_provider as gen_provider
from src.services.personal_lmstudio_protocol import LmStudioNonStreamingProvider
from src.services.personal_memory_service import withdraw_snapshot_authorization
from test_p3a_b2b01_generation_batches import _gen_payload
from test_p3a_local_model_adapter_offline import _local_settings
from test_p3a_writing import env  # noqa: F401
from test_p4_lmstudio_protocol import (  # noqa: F401
    _FakeLmStudioServer,
    _content_from_wire_payload,
    _openai_response,
    _setup_protocol_writing,
    _reset_generation_globals,
)


def _draft_count(env) -> int:
    return (
        env["session"]
        .query(PersonalWritingVersion)
        .filter_by(kind="draft")
        .count()
    )


def _first_fact(content: Dict[str, Any]) -> Dict[str, Any]:
    return next(p for p in content["paragraphs"] if p["role"] == "paragraph")


def _mut_missing_ref(payload: Dict[str, Any]) -> Dict[str, Any]:
    content = _content_from_wire_payload(payload)
    _first_fact(content)["source_refs"] = []
    return content


def _mut_false_excerpt(payload: Dict[str, Any]) -> Dict[str, Any]:
    content = _content_from_wire_payload(payload)
    fact = _first_fact(content)
    fact["text"] = "额外断言 " + fact["text"]
    return content


def _mut_bad_review(payload: Dict[str, Any]) -> Dict[str, Any]:
    content = _content_from_wire_payload(payload)
    fact = _first_fact(content)
    fact["provenance"] = "rewritten_pending_review"
    fact["review"] = {"status": "ok", "reason": None}
    return content


# ---------------------------------------------------------------------------
# 1) 首版业务校验失败：真实回环模拟 HTTP 只收到 1 次 POST
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "mutator",
    [
        pytest.param(_mut_missing_ref, id="missing-required-ref"),
        pytest.param(_mut_false_excerpt, id="false-excerpt-extra-claim"),
        pytest.param(_mut_bad_review, id="bad-review-status"),
    ],
)
def test_loopback_first_variant_business_failure_sends_single_request(env, mutator):
    def responder(payload: Dict[str, Any], index: int) -> str:
        if index == 0:
            broken = mutator(payload)
            return json.dumps(broken, ensure_ascii=False)
        return json.dumps(_content_from_wire_payload(payload), ensure_ascii=False)

    with _FakeLmStudioServer(responder=responder) as server:
        _local_settings(
            local_endpoint=server.base_url,
            local_model="synth-lms-model",
            local_protocol="lms",
            timeout_sec=30,
        )
        client, _, _, snap, wid, outline = _setup_protocol_writing(env)
        payload = _gen_payload(
            snap, outline, req_id="p4-gate-first-biz-fail", route="local"
        )
        response = client.post(
            f"/api/personal/writings/{wid}/generate", json=payload
        )
        assert response.status_code == 409, response.text
        detail = response.json()["detail"]
        assert detail["code"] == "output_schema_invalid"
        assert detail["batch"]["status"] == "failed"
        assert detail["versions_summary"] == []
        # 第一版不合格后不得再发第二次模型请求。
        assert len(server.requests) == 1
        assert _draft_count(env) == 0
        row = env["session"].query(PersonalWritingGenerationBatch).one()
        assert row.status == "failed"
        assert row.error_code == "output_schema_invalid"


# ---------------------------------------------------------------------------
# 2) 首版严格协议冲突：只发 1 次请求且不得成功落稿
# ---------------------------------------------------------------------------


def _resp_filtered(payload: Dict[str, Any], _index: int) -> Dict[str, Any]:
    return _openai_response(
        _content_from_wire_payload(payload), finish_reason="content_filter"
    )


def _resp_message_refusal(payload: Dict[str, Any], _index: int) -> Dict[str, Any]:
    response = _openai_response(_content_from_wire_payload(payload))
    response["choices"][0]["message"]["refusal"] = "synthetic refusal"
    return response


def _resp_length(payload: Dict[str, Any], _index: int) -> Dict[str, Any]:
    return _openai_response(
        _content_from_wire_payload(payload), finish_reason="length"
    )


def _resp_missing_finish(payload: Dict[str, Any], _index: int) -> Dict[str, Any]:
    response = _openai_response(_content_from_wire_payload(payload))
    response["choices"][0].pop("finish_reason")
    return response


def _resp_missing_role(payload: Dict[str, Any], _index: int) -> Dict[str, Any]:
    response = _openai_response(_content_from_wire_payload(payload))
    response["choices"][0]["message"].pop("role")
    return response


def _resp_user_role(payload: Dict[str, Any], _index: int) -> Dict[str, Any]:
    response = _openai_response(_content_from_wire_payload(payload))
    response["choices"][0]["message"]["role"] = "user"
    return response


def _resp_tool_calls(payload: Dict[str, Any], _index: int) -> Dict[str, Any]:
    response = _openai_response(_content_from_wire_payload(payload))
    response["choices"][0]["message"]["tool_calls"] = [{"id": "synthetic"}]
    return response


def _resp_reversed(payload: Dict[str, Any], _index: int) -> Dict[str, Any]:
    content = _content_from_wire_payload(payload)
    content["paragraphs"].reverse()
    return _openai_response(content)


def _resp_role_changed(payload: Dict[str, Any], _index: int) -> Dict[str, Any]:
    content = _content_from_wire_payload(payload)
    _first_fact(content)["role"] = "quote"
    return _openai_response(content)


def _resp_two_choices(payload: Dict[str, Any], _index: int) -> Dict[str, Any]:
    response = _openai_response(_content_from_wire_payload(payload))
    response["choices"].append(copy.deepcopy(response["choices"][0]))
    return response


@pytest.mark.parametrize(
    "responder,expected_code",
    [
        pytest.param(_resp_filtered, "model_refused", id="finish-content-filter"),
        pytest.param(_resp_message_refusal, "model_refused", id="message-refusal"),
        pytest.param(_resp_length, "output_partial", id="finish-length"),
        pytest.param(_resp_missing_finish, "model_invalid_response", id="missing-finish"),
        pytest.param(_resp_missing_role, "model_invalid_response", id="missing-role"),
        pytest.param(_resp_user_role, "model_invalid_response", id="non-assistant-role"),
        pytest.param(_resp_tool_calls, "model_invalid_response", id="tool-calls"),
        pytest.param(_resp_reversed, "model_invalid_response", id="paragraph-order"),
        pytest.param(_resp_role_changed, "model_invalid_response", id="paragraph-role"),
        pytest.param(_resp_two_choices, "model_invalid_response", id="two-choices"),
    ],
)
def test_loopback_first_variant_protocol_conflict_sends_single_request(
    env, responder, expected_code
):
    with _FakeLmStudioServer(responder=responder) as server:
        _local_settings(
            local_endpoint=server.base_url,
            local_model="synth-lms-model",
            local_protocol="lms",
            timeout_sec=30,
        )
        client, _, _, snap, wid, outline = _setup_protocol_writing(env)
        payload = _gen_payload(
            snap, outline, req_id="p4-gate-first-proto-fail", route="local"
        )
        response = client.post(
            f"/api/personal/writings/{wid}/generate", json=payload
        )
        assert response.status_code == 409, response.text
        detail = response.json()["detail"]
        assert detail["code"] == expected_code
        assert detail["batch"]["status"] == "failed"
        assert detail["versions_summary"] == []
        assert len(server.requests) == 1
        assert _draft_count(env) == 0
        row = env["session"].query(PersonalWritingGenerationBatch).one()
        assert row.status == "failed"
        assert row.error_code == expected_code


# ---------------------------------------------------------------------------
# 3) 第二版失败：真实回环模拟 HTTP 共 2 次 POST、零稿、首版不落库
# ---------------------------------------------------------------------------


def test_loopback_second_variant_business_failure_two_requests_zero_drafts(env):
    def responder(payload: Dict[str, Any], index: int) -> str:
        if index == 0:
            return json.dumps(_content_from_wire_payload(payload), ensure_ascii=False)
        broken = _mut_missing_ref(payload)
        return json.dumps(broken, ensure_ascii=False)

    with _FakeLmStudioServer(responder=responder) as server:
        _local_settings(
            local_endpoint=server.base_url,
            local_model="synth-lms-model",
            local_protocol="lms",
            timeout_sec=30,
        )
        client, _, _, snap, wid, outline = _setup_protocol_writing(env)
        payload = _gen_payload(
            snap, outline, req_id="p4-gate-second-biz-fail", route="local"
        )
        response = client.post(
            f"/api/personal/writings/{wid}/generate", json=payload
        )
        assert response.status_code == 409, response.text
        detail = response.json()["detail"]
        assert detail["code"] == "output_schema_invalid"
        assert detail["batch"]["status"] == "failed"
        assert detail["versions_summary"] == []
        assert len(server.requests) == 2
        assert _draft_count(env) == 0
        row = env["session"].query(PersonalWritingGenerationBatch).one()
        assert row.status == "failed"
        assert row.error_code == "output_schema_invalid"


# ---------------------------------------------------------------------------
# 4) 两次请求之间的短事务门禁：授权/取消/提纲确认/执行权
# ---------------------------------------------------------------------------


def _run_inprocess_gate_scenario(env, scenario: str):
    calls: List[Dict[str, Any]] = []
    snap_holder: Dict[str, Any] = {}

    async def fake(wire: Dict[str, Any]) -> Dict[str, Any]:
        calls.append(wire)
        if len(calls) == 1:
            if scenario == "withdraw":
                await withdraw_snapshot_authorization(
                    env["db"],
                    user_id=env["user_a"],
                    snapshot_id=snap_holder["snapshot"]["id"],
                )
            elif scenario == "cancel":
                row = (
                    await env["db"].execute(
                        select(PersonalWritingGenerationBatch)
                    )
                ).scalars().first()
                row.cancel_requested_at = datetime.now(timezone.utc)
                await env["db"].commit()
            elif scenario == "confirmation_removed":
                row = (
                    await env["db"].execute(select(PersonalOutlineConfirmation))
                ).scalars().first()
                await env["db"].delete(row)
                await env["db"].commit()
            elif scenario == "execution_right_changed":
                row = (
                    await env["db"].execute(
                        select(PersonalWritingGenerationBatch)
                    )
                ).scalars().first()
                row.attempt_count = int(row.attempt_count or 0) + 1
                await env["db"].commit()
        else:
            # 门禁复核结束即释放连接：发起第二次模型调用前不得持有数据库事务。
            assert not env["session"].in_transaction()
        return _openai_response(_content_from_wire_payload(wire))

    settings = _local_settings(
        local_endpoint="http://127.0.0.1:1",
        local_model="synth-lms-model",
        local_protocol="lms",
        timeout_sec=30,
    )
    gen_provider.set_test_provider(
        LmStudioNonStreamingProvider(
            endpoint=settings.local_endpoint,
            model=settings.local_model,
            transport=fake,
        )
    )
    client, _, _, snap, wid, outline = _setup_protocol_writing(env)
    snap_holder.update(snap)
    payload = _gen_payload(snap, outline, req_id=f"p4-gate-{scenario}", route="local")
    response = client.post(f"/api/personal/writings/{wid}/generate", json=payload)
    return response, calls


@pytest.mark.parametrize(
    "scenario,expected_code,expected_batch_status",
    [
        pytest.param("withdraw", "source_invalidated", "invalidated", id="withdraw"),
        pytest.param("cancel", "batch_cancelled", "cancelled", id="cancel"),
        pytest.param(
            "confirmation_removed",
            "outline_not_confirmed",
            "failed",
            id="confirmation-removed",
        ),
        pytest.param(
            "execution_right_changed",
            "batch_terminal_conflict",
            "running",
            id="execution-right-changed",
        ),
    ],
)
def test_between_variant_gate_stops_second_request(
    env, scenario, expected_code, expected_batch_status
):
    response, calls = _run_inprocess_gate_scenario(env, scenario)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == expected_code
    assert len(calls) == 1
    assert _draft_count(env) == 0
    row = env["session"].query(PersonalWritingGenerationBatch).one()
    assert row.status == expected_batch_status
    if scenario == "withdraw":
        assert row.error_code == "source_invalidated"
    elif scenario == "cancel":
        assert row.error_code == "cancelled_by_user"
        assert row.cancelled_at is not None
    elif scenario == "confirmation_removed":
        assert row.error_code == "outline_not_confirmed"
    else:
        # 新执行权接管后晚到结果不得覆盖批次终态/执行权。
        assert int(row.attempt_count or 0) == 2
        assert row.error_code is None


def test_between_variant_gate_releases_db_connection_on_normal_path(env):
    calls: List[Dict[str, Any]] = []

    async def fake(wire: Dict[str, Any]) -> Dict[str, Any]:
        calls.append(wire)
        if len(calls) == 2:
            # 第一版门禁复核结束后连接应已释放，第二次模型等待期间无事务/锁。
            assert not env["session"].in_transaction()
        return _openai_response(_content_from_wire_payload(wire))

    settings = _local_settings(
        local_endpoint="http://127.0.0.1:1",
        local_model="synth-lms-model",
        local_protocol="lms",
        timeout_sec=30,
    )
    gen_provider.set_test_provider(
        LmStudioNonStreamingProvider(
            endpoint=settings.local_endpoint,
            model=settings.local_model,
            transport=fake,
        )
    )
    client, _, _, snap, wid, outline = _setup_protocol_writing(env)
    payload = _gen_payload(snap, outline, req_id="p4-gate-normal", route="local")
    response = client.post(f"/api/personal/writings/{wid}/generate", json=payload)
    assert response.status_code == 201, response.text
    assert response.json()["batch"]["status"] == "succeeded"
    assert len(response.json()["versions_summary"]) == 2
    assert len(calls) == 2
    assert _draft_count(env) == 2
    # 同键重放不增加模型请求。
    replay = client.post(f"/api/personal/writings/{wid}/generate", json=payload)
    assert replay.status_code == 200, replay.text
    assert len(calls) == 2
    assert env["session"].query(PersonalWritingGenerationBatch).count() == 1
