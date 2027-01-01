"""P4-C LM Studio 非流式协议映射验收（离线，仅本机模拟 HTTP，不调用真实模型）。

覆盖：
1. LM Studio JSON Schema 非空 properties/required/类型/additionalProperties=false；
2. 出站请求最小化：无私人全文/内部 ID/鉴权/未选记忆/可信标题，仅 [Pn]/[Sn] 占位；
3. 非流式响应解析、拒答/partial/违规响应映射、usage 范围；
4. 引用回连：模型 [Sn] 占位映射回服务端权威 citation 并通过严格 Schema/引用校验；
5. 服务层 + 127.0.0.1 模拟 LM Studio：每变体一次请求、双稿原子性、
   第二版失败整批零稿、同键重放不重复请求；
6. 工厂协议开关默认关闭与显式 lms 装配约束。
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import pytest

from src.models.personal_writing import (
    PersonalWritingGenerationBatch,
    PersonalWritingVersion,
)
from src.services import personal_generation_config as gen_config
from src.services import personal_generation_provider as gen_provider
from src.services import personal_generation_validation as gen_validation
from src.services import personal_writing_service as writing_svc
from src.services.personal_lmstudio_protocol import (
    LMSTUDIO_CHAT_COMPLETIONS_PATH,
    LmStudioNonStreamingProvider,
    build_lmstudio_response_format_schema,
    build_lmstudio_wire_payload,
    build_wire_projection,
    parse_lmstudio_response,
    validate_model_json_payload,
)
from src.services.personal_local_model_adapter import (
    LocalModelAdapter,
    LoopbackHttpTransport,
)
from src.services.personal_memory_service import quote_hash
from test_p3a_b2b01_generation_batches import _gen_payload, _setup_writing
from test_p3a_local_model_adapter_offline import _local_settings
from test_p3a_writing import (  # noqa: F401
    _client,
    _confirm,
    _create_writing,
    _note,
    _snapshot,
    env,
)

FIXTURES = (
    Path(__file__).resolve().parents[2]
    / "docs"
    / "design"
    / "p4-local-protocol-fixtures"
)


@pytest.fixture(autouse=True)
def _reset_generation_globals():
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)
    yield
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)


def _sample_request() -> Dict[str, Any]:
    note_text = "合成来源第一段。"
    material = {
        "snapshot_id": "snap-synth-0001",
        "note_id": "note-secret-id-0001",
        "note_version": 1,
        "note_active": True,
        "note_text": note_text + "\nPRIVATE_FULL_TEXT_MARKER_0001",
        "paragraphs": [
            {
                "paragraph_id": "src-p1",
                "char_start": 0,
                "char_end": len(note_text),
                "quote_hash": quote_hash(note_text),
            }
        ],
    }
    return {
        "batch_id": "batch-secret-id-0001",
        "snapshot_id": "snap-synth-0001",
        "writing_id": "writing-secret-id-0001",
        "trusted_title": "PRIVATE_TITLE_MARKER_0001",
        "variants": ["original_voice", "literary_prose"],
        "outline_paragraphs": [
            {
                "paragraph_id": "h1",
                "role": "heading",
                "text": "合成小节标题",
            },
            {
                "paragraph_id": "p1",
                "role": "paragraph",
                "text": note_text,
            },
        ],
        "materials": [material],
        "snapshot_items": [
            {"marker": "UNSELECTED_MEMORY_MARKER_0001", "kind": "note"}
        ],
        "outline_bindings": {
            "p1": [
                {
                    "note_id": "note-secret-id-0001",
                    "note_version": 1,
                    "char_start": 0,
                    "char_end": len(note_text),
                    "quote_hash": quote_hash(note_text),
                }
            ]
        },
        "user_stated_base_ids": [],
        "heading_base_ids": ["h1"],
        "cancel_check": None,
        "timeout_sec": 30,
    }


def _sample_payload(text: Optional[str] = None) -> Dict[str, Any]:
    return {
        "status": "ok",
        "paragraphs": [
            {
                "paragraph_id": "[P1]",
                "role": "heading",
                "text": "合成标题",
                "provenance": "auto_heading",
                "source_refs": [],
                "review": {"status": "ok", "reason": None},
            },
            {
                "paragraph_id": "[P2]",
                "role": "paragraph",
                "text": text or "合成来源第一段。",
                "provenance": "auto_excerpt",
                "source_refs": ["[S1]"],
                "review": {"status": "ok", "reason": None},
            },
        ],
    }


def _openai_response(content: Any, *, finish_reason: str = "stop", usage: Any = None) -> Dict[str, Any]:
    if content is None or isinstance(content, str):
        serialized_content = content
    else:
        serialized_content = json.dumps(content, ensure_ascii=False)
    response: Dict[str, Any] = {
        "id": "chatcmpl-synth-0001",
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "finish_reason": finish_reason,
                "message": {
                    "role": "assistant",
                    "content": serialized_content,
                },
            }
        ],
    }
    if usage is not None:
        response["usage"] = usage
    return response


# ---------------------------------------------------------------------------
# 1) Schema 与请求投影最小化
# ---------------------------------------------------------------------------


def test_lmstudio_json_schema_has_nonempty_properties_and_strict_rules():
    schema = build_lmstudio_response_format_schema()
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {"status", "paragraphs"}
    assert set(schema["properties"]) == {"status", "paragraphs"}
    para_schema = schema["properties"]["paragraphs"]["items"]
    assert para_schema["additionalProperties"] is False
    assert set(para_schema["properties"]) == {
        "paragraph_id",
        "role",
        "text",
        "provenance",
        "source_refs",
        "review",
    }
    assert set(para_schema["required"]) == set(para_schema["properties"])
    assert para_schema["properties"]["role"]["enum"] == [
        "heading",
        "paragraph",
        "quote",
    ]
    assert para_schema["properties"]["text"]["type"] == "string"
    assert para_schema["properties"]["source_refs"]["type"] == "array"
    assert (
        para_schema["properties"]["review"]["additionalProperties"] is False
    )
    # 夹具中的设计样例必须与实现 schema 一致（修复只有空 properties 的旧样例）。
    fixture = json.loads(
        (FIXTURES / "requests" / "04-wire-minimization.expected.json").read_text(
            encoding="utf-8"
        )
    )
    fixture_schema = fixture["lmstudio_chat_completions"]["body"][
        "response_format"
    ]["json_schema"]["schema"]
    assert fixture_schema == schema


def test_wire_projection_minimizes_outbound_bytes():
    request = _sample_request()
    projection = build_wire_projection(request)
    wire = build_lmstudio_wire_payload(
        projection, variant="original_voice", model="synth-lms-model"
    )
    raw = json.dumps(wire, ensure_ascii=False).encode("utf-8")

    assert set(wire) == {
        "model",
        "stream",
        "temperature",
        "response_format",
        "messages",
    }
    assert wire["model"] == "synth-lms-model"
    assert wire["stream"] is False
    assert [m["role"] for m in wire["messages"]] == ["system", "user"]
    user_text = wire["messages"][1]["content"]
    assert "变体：original_voice" in user_text
    assert "literary_prose" not in user_text
    assert "[P1] heading: 合成小节标题" in user_text
    assert "[P2] paragraph: 合成来源第一段。" in user_text
    assert "来源占位: [S1]" in user_text
    for marker in (
        "PRIVATE_FULL_TEXT_MARKER_0001",
        "UNSELECTED_MEMORY_MARKER_0001",
        "PRIVATE_TITLE_MARKER_0001",
        "batch-secret-id-0001",
        "snap-synth-0001",
        "writing-secret-id-0001",
        "note-secret-id-0001",
        "src-p1",
        quote_hash("合成来源第一段。"),
        "materials",
        "snapshot_items",
        "outline_bindings",
        "cancel_check",
        "authorization",
        "api_key",
        "endpoint",
    ):
        assert marker not in raw.decode("utf-8"), marker
    # 每个变体 wire 只携带自己的变体名；来源真实定位仅在内存映射中。
    other = build_lmstudio_wire_payload(
        projection, variant="literary_prose", model="synth-lms-model"
    )
    other_user = other["messages"][1]["content"]
    assert "变体：literary_prose" in other_user
    assert "original_voice" not in other_user


def test_wire_projection_cleans_controls_rejects_overflow_and_bad_inputs():
    request = _sample_request()
    request["outline_paragraphs"][0]["text"] = "标题\x00含控制\x07字符\t保留"
    projection = build_wire_projection(request)
    wire = build_lmstudio_wire_payload(
        projection, variant="original_voice", model="synth-lms-model"
    )
    user_text = wire["messages"][1]["content"]
    assert "标题含控制字符\t保留" in user_text
    assert "\x00" not in user_text and "\x07" not in user_text

    too_long = _sample_request()
    too_long["outline_paragraphs"][1]["text"] = "长" * 12001
    with pytest.raises(gen_provider.ProviderError) as exc_info:
        build_wire_projection(too_long)
    assert exc_info.value.code == "model_invalid_request"

    unknown_variant = _sample_request()
    projection = build_wire_projection(unknown_variant)
    with pytest.raises(gen_provider.ProviderError) as exc_info:
        build_lmstudio_wire_payload(
            projection, variant="other_variant", model="synth-lms-model"
        )
    assert exc_info.value.code == "model_invalid_request"


# ---------------------------------------------------------------------------
# 2) 响应解析、违规拒绝、用量映射与引用回连
# ---------------------------------------------------------------------------


def test_parse_reattaches_authoritative_citations_and_passes_strict_validation():
    request = _sample_request()
    projection = build_wire_projection(request)
    raw = _openai_response(
        _sample_payload(),
        usage={"prompt_tokens": 42, "completion_tokens": 58, "total_tokens": 100},
    )
    kind, output, usage = parse_lmstudio_response(
        raw, projection, trusted_title=request["trusted_title"]
    )
    assert kind == "ok"
    assert usage == {
        "prompt_tokens": 42,
        "completion_tokens": 58,
        "total_tokens": 100,
    }
    assert output is not None
    assert [p["paragraph_id"] for p in output["paragraphs"]] == ["p-h1", "p-p1"]
    paragraph = output["paragraphs"][1]
    assert paragraph["citations"] == [
        {
            "snapshot_id": "snap-synth-0001",
            "note_id": "note-secret-id-0001",
            "note_version": 1,
            "char_start": 0,
            "char_end": len("合成来源第一段。"),
            "quote": "合成来源第一段。",
            "quote_hash": quote_hash("合成来源第一段。"),
            "paragraph_id": "src-p1",
        }
    ]
    assert paragraph["review"] == {"status": "ok", "reason": None}

    schema_errors = gen_validation.validate_output_schema(
        output,
        user_stated_base_ids=set(),
        heading_base_ids={"h1"},
    )
    citation_errors = gen_validation.verify_citations(
        output,
        snapshot_id="snap-synth-0001",
        materials=request["materials"],
        outline_bindings=request["outline_bindings"],
    )
    assert schema_errors == []
    assert citation_errors == []


def test_parse_missing_usage_is_empty_and_invalid_usage_rejected():
    request = _sample_request()
    projection = build_wire_projection(request)
    kind, output, usage = parse_lmstudio_response(
        _openai_response(_sample_payload()), projection, trusted_title="t"
    )
    assert kind == "ok" and output is not None and usage == {}

    for bad_usage in (
        {"prompt_tokens": "42"},
        {"prompt_tokens": True},
        {"total_tokens": -1},
        {"prompt_tokens": 2_147_483_648},
        {"prompt_tokens": 1.5},
        "not-a-dict",
    ):
        with pytest.raises(gen_provider.ProviderError) as exc_info:
            parse_lmstudio_response(
                _openai_response(_sample_payload(), usage=bad_usage),
                projection,
                trusted_title="t",
            )
        assert exc_info.value.code == "model_invalid_response"


@pytest.mark.parametrize(
    "mutator",
    [
        lambda p: p.update(extra_field=True),
        lambda p: p.pop("status"),
        lambda p: p["paragraphs"][1].update(extra=1),
        lambda p: p["paragraphs"][1].update(paragraph_id="[P9]"),
        lambda p: p["paragraphs"][1].update(source_refs=["[S9]"]),
        lambda p: p["paragraphs"][1].update(source_refs=["[S1]", "[S1]"]),
        lambda p: p["paragraphs"][1].update(text=""),
        lambda p: p["paragraphs"][1].update(provenance="unknown"),
        lambda p: p["paragraphs"][1]["review"].update(status="invalid"),
        lambda p: p["paragraphs"].pop(0),  # 缺失 heading 段落
        lambda p: p["paragraphs"].append(copy.deepcopy(p["paragraphs"][0])),
    ],
)
def test_parse_rejects_schema_violations(mutator):
    request = _sample_request()
    projection = build_wire_projection(request)
    payload = _sample_payload()
    mutator(payload)
    with pytest.raises(gen_provider.ProviderError) as exc_info:
        parse_lmstudio_response(
            _openai_response(payload), projection, trusted_title="t"
        )
    assert exc_info.value.code == "model_invalid_response"


def test_parse_rejects_cross_paragraph_source_ref_and_invalid_json():
    request = _sample_request()
    projection = build_wire_projection(request)
    payload = _sample_payload()
    payload["paragraphs"][0]["source_refs"] = ["[S1]"]
    with pytest.raises(gen_provider.ProviderError) as exc_info:
        parse_lmstudio_response(
            _openai_response(payload), projection, trusted_title="t"
        )
    assert exc_info.value.code == "model_invalid_response"

    with pytest.raises(gen_provider.ProviderError) as exc_info:
        parse_lmstudio_response(
            _openai_response('{"status": "ok", "paragraphs": ['),
            projection,
            trusted_title="t",
        )
    assert exc_info.value.code == "model_invalid_response"


def test_parse_maps_refusal_partial_and_empty_content():
    request = _sample_request()
    projection = build_wire_projection(request)
    ref = _openai_response({"status": "refused", "paragraphs": []}, usage={"total_tokens": 3})
    kind, output, usage = parse_lmstudio_response(ref, projection, trusted_title="t")
    assert kind == "refused" and output is None and usage == {"total_tokens": 3}

    for empty_content in (None, "", "   "):
        kind, output, usage = parse_lmstudio_response(
            _openai_response(empty_content), projection, trusted_title="t"
        )
        assert kind == "refused" and output is None and usage == {}

    empty_ok = _openai_response({"status": "ok", "paragraphs": []})
    kind, output, usage = parse_lmstudio_response(empty_ok, projection, trusted_title="t")
    assert kind == "refused" and output is None

    partial = _openai_response('{"truncated":', finish_reason="length")
    kind, output, usage = parse_lmstudio_response(partial, projection, trusted_title="t")
    assert kind == "partial" and output is None


# ---------------------------------------------------------------------------
# 3) 模拟 LM Studio HTTP 服务端到端（每变体一次请求、双稿原子性）
# ---------------------------------------------------------------------------


def _content_from_wire_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """按收到的最小化 wire 提纲生成完全合法的合成模型输出 JSON。"""

    user_text = payload["messages"][1]["content"]
    lines = user_text.splitlines()
    paragraphs: List[Dict[str, Any]] = []
    index = 0
    while index < len(lines):
        match = re.match(r"^(\[P\d+\]) (heading|paragraph|quote): (.*)$", lines[index])
        if not match:
            index += 1
            continue
        placeholder, role, text = match.group(1), match.group(2), match.group(3)
        source_refs: List[str] = []
        if index + 1 < len(lines) and lines[index + 1].strip().startswith("来源占位:"):
            refs = lines[index + 1].split("来源占位:", 1)[1].strip()
            source_refs = [item.strip() for item in refs.split(",") if item.strip()]
        if role == "heading":
            paragraphs.append(
                {
                    "paragraph_id": placeholder,
                    "role": role,
                    "text": text or "合成小节标题",
                    "provenance": "auto_heading",
                    "source_refs": [],
                    "review": {"status": "ok", "reason": None},
                }
            )
        else:
            paragraphs.append(
                {
                    "paragraph_id": placeholder,
                    "role": role,
                    "text": text,
                    "provenance": "auto_excerpt" if source_refs else "user_stated",
                    "source_refs": source_refs,
                    "review": {"status": "ok", "reason": None},
                }
            )
        index += 1
    return {"status": "ok", "paragraphs": paragraphs}


class _FakeLmStudioHandler(BaseHTTPRequestHandler):
    server_version = "SynthLmStudio/1.0"

    def log_message(self, *args: Any) -> None:
        return

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        raw_body = self.rfile.read(length) if length else b""
        headers = {k.lower(): v for k, v in self.headers.items()}
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            payload = {}
        index = len(self.server.requests)  # type: ignore[attr-defined]
        self.server.requests.append(  # type: ignore[attr-defined]
            {
                "path": self.path,
                "headers": headers,
                "raw": raw_body,
                "payload": payload,
                "text": raw_body.decode("utf-8", errors="replace"),
            }
        )
        status_code = int(getattr(self.server, "status_code", 200))
        if status_code != 200:
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error":"synthetic"}')
            return
        responder: Callable[[Dict[str, Any], int], Any] = self.server.responder  # type: ignore[attr-defined]
        result = responder(payload, index)
        if isinstance(result, dict):
            response_obj = result
        else:
            response_obj = _openai_response(
                result,
                usage={"prompt_tokens": 21, "completion_tokens": 34, "total_tokens": 55},
            )
        body = json.dumps(
            response_obj,
            ensure_ascii=False,
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _FakeLmStudioServer:
    def __init__(
        self,
        *,
        responder: Optional[Callable[[Dict[str, Any], int], str]] = None,
        status_code: int = 200,
    ):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _FakeLmStudioHandler)
        self.httpd.daemon_threads = True
        self.httpd.requests = []
        self.httpd.status_code = status_code
        self.httpd.responder = responder or (
            lambda payload, _index: json.dumps(
                _content_from_wire_payload(payload), ensure_ascii=False
            )
        )
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}"

    @property
    def requests(self) -> List[Dict[str, Any]]:
        return self.httpd.requests

    def __enter__(self) -> "_FakeLmStudioServer":
        self.thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


def _setup_protocol_writing(env):
    client, _ = _client(env, env["user_a"])
    nid = _note(
        env,
        env["user_a"],
        "p4-lms-note",
        title="PRIVATE_NOTE_TITLE_MARKER_P4",
        body="合成协议第一段。\n\n合成协议第二段。",
    )
    unselected_id = _note(
        env,
        env["user_a"],
        "p4-lms-note-unselected",
        title="未选记忆标题",
        body="UNSELECTED_MEMORY_MARKER_P4",
    )
    snap = _snapshot(client, [nid], "p4-lms-snap")
    created = _create_writing(
        client, snap["snapshot"]["id"], "p4-lms-w", title="PRIVATE_WORK_TITLE_MARKER_P4"
    )
    wid = created["writing"]["id"]
    outline = created["version"]
    conf = _confirm(client, wid, outline["version"], "p4-lms-conf")
    assert conf.status_code == 201, conf.text
    return client, nid, unselected_id, snap, wid, outline


def test_nonstream_service_success_two_variants_atomic_and_wire_minimized(env):
    with _FakeLmStudioServer() as server:
        _local_settings(
            local_endpoint=server.base_url,
            local_model="synth-lms-model",
            local_protocol="lms",
            timeout_sec=30,
        )
        client, nid, unselected_id, snap, wid, outline = _setup_protocol_writing(env)
        payload = _gen_payload(
            snap, outline, req_id="p4-lms-ok-1", route="local"
        )

        response = client.post(
            f"/api/personal/writings/{wid}/generate", json=payload
        )
        assert response.status_code == 201, response.text
        body = response.json()
        assert body["batch"]["status"] == "succeeded"
        assert len(body["versions_summary"]) == 2
        batch_id = body["batch"]["id"]

        assert len(server.requests) == 2
        internal_markers = (
            nid,
            unselected_id,
            snap["snapshot"]["id"],
            wid,
            outline["id"],
            batch_id,
            "PRIVATE_NOTE_TITLE_MARKER_P4",
            "PRIVATE_WORK_TITLE_MARKER_P4",
            "UNSELECTED_MEMORY_MARKER_P4",
            "materials",
            "snapshot_items",
            "note_text",
            "outline_bindings",
            "cancel_check",
            "authorization",
            "api_key",
            "local-offline-adapter",
        )
        for index, recorded in enumerate(server.requests):
            assert recorded["path"] == LMSTUDIO_CHAT_COMPLETIONS_PATH
            assert "authorization" not in recorded["headers"]
            assert "cookie" not in recorded["headers"]
            assert recorded["headers"].get("content-type", "").startswith(
                "application/json"
            )
            wire = recorded["payload"]
            assert set(wire) == {
                "model",
                "stream",
                "temperature",
                "response_format",
                "messages",
            }
            assert wire["model"] == "synth-lms-model"
            assert wire["stream"] is False
            assert wire["response_format"]["type"] == "json_schema"
            schema = wire["response_format"]["json_schema"]["schema"]
            assert schema["properties"] and schema["required"]
            assert schema["additionalProperties"] is False
            user_text = wire["messages"][1]["content"]
            expected_variant = (
                "original_voice" if index == 0 else "literary_prose"
            )
            assert f"变体：{expected_variant}" in user_text
            other_variant = (
                "literary_prose" if index == 0 else "original_voice"
            )
            assert other_variant not in user_text
            assert "[P1]" in user_text and "[P2]" in user_text
            for marker in internal_markers:
                assert marker not in recorded["text"], (marker, index)

        drafts = (
            env["session"]
            .query(PersonalWritingVersion)
            .filter_by(writing_id=wid, kind="draft")
            .all()
        )
        assert len(drafts) == 2
        for draft in drafts:
            paragraphs = draft.content_json["paragraphs"]
            assert paragraphs
            cited = [
                cite
                for paragraph in paragraphs
                for cite in (paragraph.get("citations") or [])
            ]
            assert cited, draft.variant
            assert all(cite["snapshot_id"] == snap["snapshot"]["id"] for cite in cited)
            assert all(cite["note_id"] == nid for cite in cited)

        # 同键重放：返回既有成功批次，不再外发模型请求。
        replay = client.post(f"/api/personal/writings/{wid}/generate", json=payload)
        assert replay.status_code == 200, replay.text
        assert replay.json()["replay"] is True
        assert replay.json()["batch"]["id"] == batch_id
        assert len(server.requests) == 2
        assert (
            env["session"].query(PersonalWritingGenerationBatch).count() == 1
        )


def test_nonstream_second_variant_failure_yields_zero_drafts(env):
    def responder(payload: Dict[str, Any], index: int) -> str:
        valid = json.dumps(_content_from_wire_payload(payload), ensure_ascii=False)
        if index == 0:
            return valid
        # 第二版返回非空但违反严格 Schema 的响应：多出顶层字段。
        broken = _content_from_wire_payload(payload)
        broken["extra_field"] = "SYNTH_MODEL_VIOLATION_MARKER"
        return json.dumps(broken, ensure_ascii=False)

    with _FakeLmStudioServer(responder=responder) as server:
        _local_settings(
            local_endpoint=server.base_url,
            local_model="synth-lms-model",
            local_protocol="lms",
            timeout_sec=30,
        )
        client, _, _, snap, wid, outline = _setup_protocol_writing(env)
        payload = _gen_payload(snap, outline, req_id="p4-lms-fail-1", route="local")
        response = client.post(f"/api/personal/writings/{wid}/generate", json=payload)
        assert response.status_code == 409, response.text
        detail = response.json()["detail"]
        assert detail["code"] == "model_invalid_response"
        assert detail["batch"]["status"] == "failed"
        assert detail["versions_summary"] == []
        assert "SYNTH_MODEL_VIOLATION_MARKER" not in response.text
        assert len(server.requests) == 2
        assert (
            env["session"]
            .query(PersonalWritingVersion)
            .filter_by(writing_id=wid, kind="draft")
            .count()
            == 0
        )
        row = env["session"].query(PersonalWritingGenerationBatch).one()
        assert row.status == "failed"
        assert row.error_code == "model_invalid_response"


# ---------------------------------------------------------------------------
# 4) 工厂协议开关门禁与夹具实测
# ---------------------------------------------------------------------------


def test_factory_keeps_default_off_and_requires_explicit_protocol_model(env):
    # 默认 protocol 空：仍为无 transport 的 LocalModelAdapter（503 不触网）。
    settings = _local_settings()
    provider = gen_provider.get_provider(settings, "local")
    assert isinstance(provider, LocalModelAdapter)
    assert provider.transport is None

    # 显式 lms + 默认占位模型名：预检 400，零批次零调用。
    _local_settings(local_protocol="lms", local_model="local-offline-adapter")
    client, _, _, snap, wid, outline = _setup_protocol_writing(env)
    payload = _gen_payload(snap, outline, req_id="p4-lms-bad-model-1", route="local")
    response = client.post(f"/api/personal/writings/{wid}/generate", json=payload)
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["code"] == "model_invalid_request"
    assert env["session"].query(PersonalWritingGenerationBatch).count() == 0

    # 显式 lms + 配置模型：工厂装配非流式协议 provider，默认关闭开关时仍 Disabled。
    with _FakeLmStudioServer() as server:
        on = _local_settings(
            local_endpoint=server.base_url,
            local_model="synth-lms-model",
            local_protocol="lms",
        )
        provider = gen_provider.get_provider(on, "local")
        assert isinstance(provider, LmStudioNonStreamingProvider)
        assert provider.endpoint == server.base_url
        assert provider.model == "synth-lms-model"

        off = _local_settings(
            enabled=False,
            local_endpoint=server.base_url,
            local_model="synth-lms-model",
            local_protocol="lms",
        )
        assert isinstance(
            gen_provider.get_provider(off, "local"), gen_provider.DisabledProvider
        )


def test_fixture_nonempty_success_and_violation_response_are_executed():
    request = _sample_request()
    projection = build_wire_projection(request)

    success_fixture = json.loads(
        (
            FIXTURES / "responses" / "07-lmstudio-nonstream-success.response.json"
        ).read_text(encoding="utf-8")
    )
    assert success_fixture["synthetic"] is True
    raw = success_fixture["response"]
    kind, output, usage = parse_lmstudio_response(
        raw, projection, trusted_title="t"
    )
    assert kind == "ok"
    assert output is not None
    assert len(output["paragraphs"]) == 2
    assert output["paragraphs"][1]["citations"][0]["note_id"] == "note-secret-id-0001"
    assert usage == {"prompt_tokens": 42, "completion_tokens": 58, "total_tokens": 100}

    invalid_fixture = json.loads(
        (
            FIXTURES / "responses" / "08-lmstudio-nonstream-invalid.response.json"
        ).read_text(encoding="utf-8")
    )
    assert invalid_fixture["synthetic"] is True
    with pytest.raises(gen_provider.ProviderError) as exc_info:
        parse_lmstudio_response(
            invalid_fixture["response"], projection, trusted_title="t"
        )
    assert exc_info.value.code == "model_invalid_response"
