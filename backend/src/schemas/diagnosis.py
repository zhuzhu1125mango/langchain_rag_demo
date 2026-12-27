"""M3-03 检索失败只读诊断 HTTP 契约（POST /api/traces/{trace_id}/diagnosis）。

安全边界：
- ``extra='forbid'``：客户端不能提交 ``retrieval_evidence``/``stages``/``ingestion``/``source_text``
  或 ``file_path`` 等伪造运行证据、正文或服务器路径字段，伪造即 422；
- 目标文档 ID 必须是合法 UUID（与 ``documents.id`` 一致）；``chunk_key`` 必须与文档 ID 匹配；
- 响应只返回脱敏诊断结果与溯源元数据摘要，不回传服务器路径、原文或整篇回答。
"""

from __future__ import annotations

import re
import uuid
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# 诊断结果中每个检索调用的描述（与 diagnostics._retrieval_descriptor 对齐）
RetrievalDescriptor = Dict[str, Any]


class TraceDiagnosisRequest(BaseModel):
    """只读诊断请求：只做检索调用选择与目标/事实标注，证据一律由服务端加载。"""

    model_config = ConfigDict(extra="forbid")

    retrieval_id: Optional[str] = Field(
        None, min_length=1, max_length=64, description="目标检索调用 ID（如 r1）；Agent 多次调用时推荐显式指定"
    )
    call_id: Optional[str] = Field(
        None, min_length=1, max_length=128, description="工具调用 ID（Agent kb_search 的 call_id）"
    )
    path: Optional[str] = Field(
        None,
        min_length=1,
        max_length=32,
        pattern=r"^[a-z0-9_]+$",
        description="检索路径过滤（如 pipeline_kb / agent_kb_search）；匹配多条时需再用 retrieval_id 指定",
    )
    document_id: Optional[str] = Field(
        None, max_length=64, description="目标文档 UUID（对应 documents.id）；跨文档 chunk_key 会被拒绝"
    )
    document_version: Optional[int] = Field(
        None, ge=1, description="目标文档摄入溯源版本；省略时服务端按 Trace 创建时间匹配对应版本"
    )
    chunk_index: Optional[int] = Field(None, ge=0, description="目标切片序号（0 起），与 document_id 组合定位切片")
    chunk_key: Optional[str] = Field(
        None, min_length=3, max_length=80, description="可选切片键 '<document_id>#<chunk_index>'；必须属于同一 document_id"
    )
    fact: Optional[str] = Field(
        None, min_length=1, max_length=200, description="可选人工标注事实短语；未提供事实时只定位到目标去向，不推断事实丢失"
    )

    @field_validator("document_id")
    @classmethod
    def _normalize_document_id(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        try:
            return str(uuid.UUID(value.strip()))
        except (ValueError, TypeError, AttributeError):
            raise ValueError("document_id 必须为合法 UUID") from None

    @field_validator("fact")
    @classmethod
    def _strip_fact(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("fact 不能为空白字符串")
        return stripped

    @model_validator(mode="after")
    def _check_target_consistency(self) -> "TraceDiagnosisRequest":
        doc_id = self.document_id
        idx = self.chunk_index
        if self.chunk_key is not None:
            parts = self.chunk_key.split("#")
            if len(parts) != 2 or not parts[1].isdigit():
                raise ValueError("chunk_key 格式必须为 '<document_id>#<非负整数>'")
            key_doc = parts[0].strip()
            try:
                key_doc_norm = str(uuid.UUID(key_doc))
            except (ValueError, TypeError, AttributeError):
                raise ValueError("chunk_key 中的文档 ID 必须为合法 UUID") from None
            key_idx = int(parts[1])
            if doc_id is not None and doc_id != key_doc_norm:
                raise ValueError("chunk_key 属于其他文档，与 document_id 不一致")
            if idx is not None and idx != key_idx:
                raise ValueError("chunk_index 与 chunk_key 后缀不一致")
            doc_id = key_doc_norm
            idx = key_idx
            self.document_id = doc_id
            self.chunk_index = idx
        if self.chunk_index is not None and self.document_id is None:
            raise ValueError("提供 chunk_index 时必须同时提供 document_id")
        return self

    @property
    def canonical_chunk_key(self) -> Optional[str]:
        if self.document_id is None or self.chunk_index is None:
            return None
        return f"{self.document_id}#{self.chunk_index}"


class DiagnosisResultModel(BaseModel):
    """``diagnose_retrieval_failure`` 原样输出结构（不改写、不补充推断）。"""

    model_config = ConfigDict(extra="allow")

    schema_version: int
    conclusion: str
    first_missing: Optional[str] = None
    reason: str
    evidence_status: str
    detail: Any = None
    retrieval: Optional[RetrievalDescriptor] = None
    target: Dict[str, Any] = Field(default_factory=dict)
    stage_observations: List[Dict[str, Any]] = Field(default_factory=list)
    observed: List[str] = Field(default_factory=list)
    unobserved: List[str] = Field(default_factory=list)
    available_retrievals: List[RetrievalDescriptor] = Field(default_factory=list)
    ingestion: Optional[Dict[str, Any]] = None


class DiagnosisProvenanceSummary(BaseModel):
    """本次诊断实际使用的摄入溯源版本摘要（不含正文、不含 details 内部字段）。"""

    document_id: str
    document_version: Optional[int] = None
    version_basis: str = Field(
        description="explicit（客户端指定）/ at_trace_time（按 Trace 时间匹配）/ earliest_recorded_after_trace / latest_no_trace_time / none"
    )
    provenance_status: str
    latest_version: Optional[int] = None
    available_versions: List[int] = Field(default_factory=list)
    reason: Optional[str] = None


class TraceDiagnosisResponse(BaseModel):
    """诊断 HTTP 响应。mode 固定 recorded_trace，表明基于已记录 Trace 而非模拟。"""

    api_version: int = 1
    mode: str = Field(description="固定 recorded_trace：基于真实运行留下的 Trace 证据诊断，非参数模拟")
    is_simulation: bool = False
    trace_id: str
    trace_created_at: Optional[str] = None
    provenance: Optional[DiagnosisProvenanceSummary] = None
    diagnosis: DiagnosisResultModel
