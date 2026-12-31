"""B2b-01 生成模型 provider 接口与离线确定性模拟器。

- 默认 ``DisabledProvider``：不发起任何网络调用；
- ``SimulatedGenerationModel`` 仅在显式允许 mock（APP_ENV=test 或
  PERSONAL_WRITING_ALLOW_MOCK=true）且路由别名为 mock 时使用，纯本地、确定性；
- 真实模型 provider 本轮只保留接口，调用即失败（NotImplemented/503），禁止 lib 网络调用。

provider 输出只包含合成正文结构；引用校验与严格 Schema 在 B2b-02 服务端落地。
"""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional

from src.services.personal_generation_config import GenerationSettings


class ProviderError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        http_status: int = 502,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.http_status = http_status


@dataclass
class ProviderResult:
    # variant -> {"title": str, "paragraphs": list[dict]}
    variants: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    token_usage: Dict[str, int] = field(default_factory=dict)
    status: str = "ok"  # ok | partial | refused
    error_code: Optional[str] = None


CancelCheck = Callable[[], Awaitable[bool]]


class GenerationModelProvider:
    """可替换 provider 接口；真实实现后续 PR 接入受信服务端路由。"""

    async def generate(self, *, request: Dict[str, Any]) -> ProviderResult:  # pragma: no cover
        raise ProviderError(
            "model_unavailable",
            "生成模型尚未接入；当前仅开放离线模拟路由",
            http_status=503,
        )


class DisabledProvider(GenerationModelProvider):
    async def generate(self, *, request: Dict[str, Any]) -> ProviderResult:
        raise ProviderError(
            "model_unavailable",
            "生成服务未启用或未配置可用路由，未调用模型、未产生草稿版本",
            http_status=503,
        )


def _stable_pid(seed: str) -> str:
    return "b2b-p-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]


class SimulatedGenerationModel(GenerationModelProvider):
    """纯本地确定性合成稿，支持测试注入故障。

    fault:
    - timeout：抛 model_timeout（可重试）
    - invalid_json：抛 model_invalid_response
    - refused：返回 status=refused 空稿
    - partial：只返回第一个变体
    - block_until_cancel：轮询 cancel_check，取消后抛 cancelled_by_user
    - delayed：按 delay_sec 等待（期间响应取消）
    """

    def __init__(self, *, fault: Optional[str] = None, delay_sec: float = 0.0):
        self.fault = fault
        self.delay_sec = delay_sec
        self.calls = 0

    async def _sleep_or_cancel(self, request: Dict[str, Any], seconds: float) -> None:
        cancel_check: Optional[CancelCheck] = request.get("cancel_check")
        waited = 0.0
        step = 0.05
        while waited < seconds:
            if cancel_check is not None and await cancel_check():
                raise ProviderError("cancelled_by_user", "生成已被用户取消")
            await asyncio.sleep(min(step, seconds - waited))
            waited += step

    async def generate(self, *, request: Dict[str, Any]) -> ProviderResult:
        self.calls += 1
        variants: List[str] = list(request.get("variants") or [])
        cancel_check = request.get("cancel_check")

        if self.fault == "timeout":
            await self._sleep_or_cancel(request, 0.05)
            raise ProviderError(
                "model_timeout", "模拟模型超时", retryable=True, http_status=504
            )
        if self.fault == "invalid_json":
            raise ProviderError("model_invalid_response", "模拟模型返回非法结构")
        if self.fault == "block_until_cancel":
            deadline = float(request.get("timeout_sec", 60))
            waited = 0.0
            while waited < deadline:
                if cancel_check is not None and await cancel_check():
                    raise ProviderError("cancelled_by_user", "生成已被用户取消")
                await asyncio.sleep(0.05)
                waited += 0.05
            raise ProviderError("model_timeout", "等待取消超时", retryable=True, http_status=504)
        if self.delay_sec:
            await self._sleep_or_cancel(request, self.delay_sec)

        if self.fault == "refused":
            return ProviderResult(status="refused", error_code="model_refused", variants={})

        outline_paragraphs = list(request.get("outline_paragraphs") or [])
        snapshot_items = list(request.get("snapshot_items") or [])
        source_text = ""
        for item in snapshot_items:
            for para in item.get("paragraphs", []) or []:
                if para.get("quote"):
                    source_text = str(para["quote"])
                    break
            if source_text:
                break
        if not source_text and outline_paragraphs:
            source_text = str(outline_paragraphs[0].get("text") or "")

        result_variants: Dict[str, Dict[str, Any]] = {}
        for index, variant in enumerate(variants):
            if self.fault == "partial" and index > 0:
                break
            paragraphs: List[Dict[str, Any]] = []
            heading = next(
                (p for p in outline_paragraphs if p.get("role") == "heading"),
                None,
            )
            title = (heading.get("text") if heading else None) or "模拟生成草稿"
            paragraphs.append(
                {
                    "paragraph_id": _stable_pid(f"{request.get('batch_id')}:{variant}:h"),
                    "role": "heading",
                    "text": f"{title}（{variant}）",
                    "provenance": "rewritten_pending_review",
                    "review": {"needs_verification": True, "reason": "simulated_draft"},
                }
            )
            body_text = (
                f"【{variant} 合成稿】基于已确认提纲与快照素材组织的模拟段落。"
                f"素材要点：{source_text[:80]}"
            )
            paragraphs.append(
                {
                    "paragraph_id": _stable_pid(f"{request.get('batch_id')}:{variant}:p1"),
                    "role": "paragraph",
                    "text": body_text,
                    # PR1 模拟稿不伪造 auto_excerpt 引用；统一待核对，PR2 接入引用校验。
                    "provenance": "rewritten_pending_review",
                    "review": {"needs_verification": True, "reason": "simulated_draft"},
                }
            )
            result_variants[variant] = {"title": title, "paragraphs": paragraphs}

        if self.fault == "partial" and len(result_variants) < len(variants):
            return ProviderResult(
                status="partial",
                error_code="model_partial_output",
                variants=result_variants,
                token_usage={"prompt_tokens": 12, "completion_tokens": 34, "total_tokens": 46},
            )
        return ProviderResult(
            status="ok",
            variants=result_variants,
            token_usage={"prompt_tokens": 12, "completion_tokens": 34, "total_tokens": 46},
        )


_test_provider: Optional[GenerationModelProvider] = None


def set_test_provider(provider: Optional[GenerationModelProvider]) -> None:
    """测试注入脚本化 provider；传 None 恢复按配置解析。"""
    global _test_provider
    _test_provider = provider


def get_provider(settings: GenerationSettings, route: Optional[str]) -> GenerationModelProvider:
    if _test_provider is not None:
        return _test_provider
    alias = (route or settings.default_route or "default").strip() or "default"
    if alias == "mock":
        if settings.allow_mock:
            return SimulatedGenerationModel()
        return DisabledProvider()
    # 真实受信 provider 后续 PR 接入；当前任何非 mock 别名均不发起网络调用。
    return DisabledProvider()
