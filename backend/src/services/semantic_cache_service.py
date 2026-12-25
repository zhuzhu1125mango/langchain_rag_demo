"""语义缓存服务（P1-3）。

相似问题命中缓存答案：精确匹配快路径 + embedding 余弦相似度匹配。
仅纯知识库问答参与读写（调用方负责条件判断），Redis 不可用时 fail-open。

存储结构：Redis HASH，每 scope（user + kb 范围）一个 key，
field 为规范化问题的确定性 md5（B2-1，精确命中单次 HGET），value 为条目 JSON（含 1024 维问题 embedding）。

安全（W6 #17）：value 含用户问题与答案全文，Redis 落盘前以 Fernet 对称
加密（密钥由 SECRET_KEY 经 SHA-256 派生）；读取时优先解密，解密失败回退
明文 JSON（旧版条目平滑过渡），无法解析即跳过该条目。
"""

import asyncio
import base64
import hashlib
import json
import logging
import math
import time
from dataclasses import dataclass, field as dataclass_field
from typing import Any, Dict, List, Optional, Sequence

from src.config import settings

# 导入 Prometheus 指标模块（缺依赖时静默降级，与 rag_chain 导入方式一致）
try:
    from src.middleware.prometheus import (
        record_semantic_cache_hit,
        record_semantic_cache_miss,
        record_semantic_cache_store,
    )
    _METRICS_AVAILABLE = True
except ImportError:
    _METRICS_AVAILABLE = False

logger = logging.getLogger(__name__)

from src.utils.error_handling import ErrorSeverity, log_exception
# 缓存 key 前缀：rag:semcache:{user_id}:{kb_scope}
KEY_PREFIX = "rag:semcache"
# SEC-11：kb_id → scope keys 反向索引（Redis Set），避免失效时全库 SCAN
INDEX_PREFIX = "rag:semcache:index"
INDEX_ALL = f"{INDEX_PREFIX}:all"

# Redis 操作兜底超时（秒），与 CacheService 的操作超时保持一致量级
REDIS_OPERATION_TIMEOUT = 3.0
# question embedding 计算超时（秒）。LLM 与 embedding 模型在显存互换时
# Ollama 需重新加载模型，远慢于常规 Redis 操作，需独立更长超时
EMBEDDING_TIMEOUT_SECONDS = 10.0


# ---------------------------------------------------------------------------
# value 加密（W6 #17）：缓存条目含用户问题/答案全文，落 Redis 前加密
# ---------------------------------------------------------------------------
_fernet_instance = None


def _get_fernet():
    """懒加载 Fernet 实例：密钥由 SECRET_KEY 经 SHA-256 派生（32 字节 → urlsafe）。

    SECRET_KEY 未配置时为 None（开发兜底会生成临时随机密钥，重启后旧缓存
    解密失败——仅损失缓存命中，fail-open 无功能影响）。
    """
    global _fernet_instance
    if _fernet_instance is None:
        from cryptography.fernet import Fernet

        secret = getattr(settings, "SECRET_KEY", "") or getattr(settings.security, "SECRET_KEY", "")
        if not secret:
            logger.warning("语义缓存加密跳过：SECRET_KEY 未配置，条目将明文存储")
            return None
        key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode("utf-8")).digest())
        _fernet_instance = Fernet(key)
    return _fernet_instance


def _encode_entry(entry: Dict[str, Any]) -> str:
    """条目序列化 + 加密；加密不可用时降级明文 JSON（保持可用性）。"""
    payload = json.dumps(entry, ensure_ascii=False)
    fernet = _get_fernet()
    if fernet is None:
        return payload
    return fernet.encrypt(payload.encode("utf-8")).decode("ascii")


def _decode_entry(value: str) -> Optional[Dict[str, Any]]:
    """条目解码：优先 Fernet 解密，失败回退明文 JSON（旧版条目平滑过渡）。"""
    try:
        fernet = _get_fernet()
        if fernet is not None:
            try:
                value = fernet.decrypt(value.encode("ascii")).decode("utf-8")
            except Exception:
                pass  # 非 Fernet token（旧明文条目）→ 用原始值继续
        entry = json.loads(value)
        return entry if isinstance(entry, dict) else None
    except (json.JSONDecodeError, TypeError):
        return None


@dataclass
class SemanticCacheHit:
    """语义缓存命中结果。"""

    question: str            # 缓存的原始问题（resolved_question）
    answer: str              # 完整答案文本
    source_texts: List[str] = dataclass_field(default_factory=list)
    source_metadata: List[Dict[str, Any]] = dataclass_field(default_factory=list)
    score: float = 0.0       # 相似度（精确匹配为 1.0）
    match_type: str = "semantic"  # exact | semantic
    model_key: str = ""      # 命中条目所属的模型/配置隔离键


class SemanticCacheService:
    """语义缓存读写与失效。无状态，方法级线程安全（Redis 操作原子性由 Redis 保证）。"""

    def __init__(self):
        self._embeddings = None

    # ------------------------------------------------------------------
    # 依赖获取
    # ------------------------------------------------------------------
    async def _get_cache(self):
        from src.services.cache_service import CacheService
        return await CacheService.get_instance()

    def _get_embeddings(self):
        """复用 model_manager 共享 OllamaEmbeddings 单例（B2，与检索链路同源连接），失败返回 None。

        此前此处自建 OllamaEmbeddings 且未显式配置连接地址，容器部署时依赖
        OLLAMA_HOST 环境变量兜底；改走共享单例以与管线保持完全一致。
        """
        if self._embeddings is None:
            try:
                from src.services.model_manager import model_manager

                self._embeddings = model_manager.get_embeddings()
            except Exception as e:
                # 缓存不可用不影响主链路（fail-open）：瞬时故障记 warning，编程错误升级为 error
                log_exception(
                    logger, e, action="semantic_cache.embeddings_init",
                    message="语义缓存 Embedding 模型初始化失败",
                )
                self._embeddings = None
        return self._embeddings

    async def _embed_question(self, question: str) -> Optional[List[float]]:
        embeddings = self._get_embeddings()
        if embeddings is None:
            return None
        try:
            # 独立于 Redis 操作超时：4GB 显存下 LLM 与 embedding 模型互换加载可达数秒，
            # 复用 3s 的 REDIS_OPERATION_TIMEOUT 会导致 embedding 永远超时、缓存永不生效
            return await asyncio.wait_for(
                embeddings.aembed_query(question), timeout=EMBEDDING_TIMEOUT_SECONDS
            )
        except Exception as e:
            log_exception(
                logger, e, action="semantic_cache.embed_question",
                message="语义缓存问题 embedding 计算失败",
            )
            return None

    # ------------------------------------------------------------------
    # key 与工具
    # ------------------------------------------------------------------
    @staticmethod
    def scope_key(
        user_id: str,
        kb_ids: Optional[List[str]],
        model_key: str = "",
    ) -> str:
        """缓存范围 key：用户 + 知识库范围 + 模型/配置隔离键。

        ``model_key`` 为空时保留旧的 user+kb scope 形状（兼容旧调用与单测）；
        管线路径必须传入 :meth:`build_model_key` 的结果，否则不同模型/配置会
        共享同一批缓存条目（选了模型 B 却回放模型 A 的答案）。
        """
        if kb_ids:
            digest = hashlib.md5(",".join(sorted(kb_ids)).encode("utf-8")).hexdigest()[:12]
            scope = digest
        else:
            scope = "all"
        base = f"{KEY_PREFIX}:{user_id}:{scope}"
        return f"{base}:{model_key}" if model_key else base

    @staticmethod
    def collect_cache_params() -> Dict[str, Any]:
        """采集当前请求**实际生效**的缓存相关参数（含请求级 A/B 覆盖）。

        为什么不能直接读 settings：A/B 变体可通过 ``get_ab_config()`` 覆盖重排
        候选数（`kb_hybrid_rerank_top_k`），实际检索取 ``_ab_rerank_top_k()``；
        只读 settings 会让两组不同候选数（如 3 vs 12）算出同一个缓存键，互相回放。
        """
        p = settings.processing
        try:
            from src.services.pipeline.state import get_ab_config

            ab = get_ab_config() or {}
        except Exception:  # noqa: BLE001 —— 无 A/B 上下文等价于无覆盖
            ab = {}
        default_rerank_top_k = getattr(p, "KB_HYBRID_RERANK_TOP_K", "")
        override = ab.get("kb_hybrid_rerank_top_k")
        if override is not None:
            try:
                effective_rerank_top_k = int(override)
            except (TypeError, ValueError):
                effective_rerank_top_k = default_rerank_top_k
        else:
            effective_rerank_top_k = default_rerank_top_k
        return {
            "temperature": getattr(p, "KB_ANSWER_TEMPERATURE", ""),
            "top_k": getattr(p, "TOP_K", ""),
            "hybrid": bool(getattr(p, "KB_ENABLE_HYBRID_SEARCH", False)),
            "rerank": bool(getattr(p, "KB_RERANK_ENABLED", False)),
            "rerank_top_k": effective_rerank_top_k,
            "rerank_top_k_default": default_rerank_top_k,
            "rerank_top_k_ab_override": override,
            "multi_query": bool(getattr(p, "KB_MULTI_QUERY_ENABLED", False)),
            "multi_query_rerank_max_subquery": bool(
                getattr(p, "KB_MULTI_QUERY_RERANK_MAX_SUBQUERY", False)
            ),
            "neighbor_expand": bool(getattr(p, "KB_NEIGHBOR_EXPAND_ENABLED", False)),
            "section_expand": bool(getattr(p, "KB_SECTION_EXPAND_ENABLED", False)),
            "table_fold": bool(getattr(p, "KB_TABLE_FOLD_ENABLED", False)),
        }

    @staticmethod
    def build_model_key(
        model_id: str,
        *,
        registry_generation: str = "",
        params: Optional[Dict[str, Any]] = None,
    ) -> str:
        """把模型身份与请求级生效参数压成稳定隔离键。

        ``params`` 由调用方在请求开始时冻结（见 ``collect_cache_params``）；
        不传时按当前 settings/A-B 现算（兼容旧调用与单测）。模型切换、路由代次
        变化（管理员 apply 新配置）、温度/检索配置或 A/B 候选数变化都会改变
        ``model_key``，使旧条目自然不可见。
        """
        if not model_id:
            return ""
        effective = dict(params) if params is not None else SemanticCacheService.collect_cache_params()
        parts = [
            "schema:v4",
            f"model:{model_id}",
            f"registry:{registry_generation or ''}",
        ]
        for key in sorted(effective):
            parts.append(f"{key}:{effective[key]}")
        digest = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]
        return f"m{digest}"

    @staticmethod
    def normalize_question(question: str) -> str:
        return (question or "").strip().lower()

    @staticmethod
    def exact_field_id(question: str) -> str:
        """精确匹配条目字段名：规范化问题的 md5。

        B2-1：把条目固定存放在该确定性字段名下，使"同一问题"的精确命中退化为
        单次 Redis HGET（而非遍历整个 HASH）。存储时同样使用该字段名，重复问题
        自然覆盖去重。
        """
        q_norm = SemanticCacheService.normalize_question(question)
        return "exact:" + hashlib.md5(q_norm.encode("utf-8")).hexdigest()

    @staticmethod
    def cosine_similarity(vec_a: List[float], vec_b: List[float]) -> float:
        if not vec_a or not vec_b or len(vec_a) != len(vec_b):
            return 0.0
        dot = sum(a * b for a, b in zip(vec_a, vec_b))
        norm_a = math.sqrt(sum(a * a for a in vec_a))
        norm_b = math.sqrt(sum(b * b for b in vec_b))
        if norm_a == 0 or norm_b == 0:
            return 0.0
        return dot / (norm_a * norm_b)

    async def _execute(self, cache, coro):
        """带超时执行 Redis 命令；失败抛异常由上层 fail-open 捕获。"""
        return await asyncio.wait_for(coro, timeout=REDIS_OPERATION_TIMEOUT)

    # ------------------------------------------------------------------
    # 查找
    # ------------------------------------------------------------------
    async def lookup(
        self,
        user_id: str,
        kb_ids: Optional[List[str]],
        question: str,
        model_key: str = "",
    ) -> tuple[Optional[SemanticCacheHit], Optional[List[float]]]:
        """查找语义缓存。

        Returns:
            (hit, query_embedding)：hit 为 None 表示未命中；
            query_embedding 为本次问题 embedding（未命中时供 store 复用，避免重复计算）。
            Redis/Embedding 异常一律返回 (None, None)。
        """
        if not settings.semantic_cache.SEMANTIC_CACHE_ENABLED:
            return None, None

        start = time.time()
        try:
            cache = await self._get_cache()
            if not cache.available:
                return None, None

            key = self.scope_key(user_id, kb_ids, model_key)
            raw = await self._execute(cache, cache.client.hgetall(key))
            if not raw:
                self._record_miss(start)
                return None, None

            entries: List[tuple[str, Dict[str, Any]]] = []
            now = time.time()
            ttl_seconds = settings.semantic_cache.SEMANTIC_CACHE_TTL_HOURS * 3600
            for field_id, value in raw.items():
                entry = _decode_entry(value)
                if entry is None:
                    continue
                if now - entry.get("created_at", 0) > ttl_seconds:
                    continue  # 惰性过期：读取时跳过，写入时清理
                entries.append((field_id, entry))

            if not entries:
                self._record_miss(start)
                return None, None

            # 精确匹配快路径
            q_norm = self.normalize_question(question)
            for field_id, entry in entries:
                if entry.get("question_norm") == q_norm:
                    self._record_hit(start, "exact")
                    return self._to_hit(entry, 1.0, "exact", model_key), None

            # 语义匹配：条目过多时仅比较最近的 N 条
            entries.sort(key=lambda item: item[1].get("created_at", 0), reverse=True)
            entries = entries[: settings.semantic_cache.SEMANTIC_CACHE_MAX_ENTRIES]

            query_embedding = await self._embed_question(question)
            if not query_embedding:
                self._record_miss(start)
                return None, None

            threshold = settings.semantic_cache.SEMANTIC_CACHE_SIMILARITY_THRESHOLD
            best: Optional[tuple[str, Dict[str, Any], float]] = None
            for field_id, entry in entries:
                score = self.cosine_similarity(query_embedding, entry.get("embedding") or [])
                if score >= threshold and (best is None or score > best[2]):
                    best = (field_id, entry, score)

            if best is None:
                self._record_miss(start)
                return None, query_embedding

            self._record_hit(start, "semantic")
            return self._to_hit(best[1], best[2], "semantic", model_key), query_embedding
        except Exception as exc:
            log_exception(
                logger, exc, action="semantic_cache.lookup",
                message="语义缓存查找失败（fail-open）",
            )
            return None, None

    async def lookup_exact(
        self,
        user_id: str,
        kb_ids: Optional[List[str]],
        question: str,
        model_key: str = "",
    ) -> Optional[SemanticCacheHit]:
        """精确匹配快路径（B2-1）：单次 Redis HGET，无需计算 embedding。

        仅命中 normalized question 完全一致的条目；未命中/异常返回 None（fail-open）。
        供管线在最前置阶段调用——重复问题从"全链路"降为"一次 Redis GET"。
        """
        if not settings.semantic_cache.SEMANTIC_CACHE_ENABLED:
            return None
        start = time.time()
        try:
            cache = await self._get_cache()
            if not cache.available:
                return None

            key = self.scope_key(user_id, kb_ids, model_key)
            field_id = self.exact_field_id(question)
            raw = await self._execute(cache, cache.client.hget(key, field_id))
            if not raw:
                return None

            entry = _decode_entry(raw)
            if entry is None:
                return None
            ttl_seconds = settings.semantic_cache.SEMANTIC_CACHE_TTL_HOURS * 3600
            if time.time() - entry.get("created_at", 0) > ttl_seconds:
                return None  # 惰性过期

            self._record_hit(start, "exact")
            return self._to_hit(entry, 1.0, "exact", model_key)
        except Exception as exc:
            log_exception(
                logger, exc, action="semantic_cache.lookup_exact",
                message="语义缓存精确查找失败（fail-open）",
            )
            return None

    def _to_hit(
        self,
        entry: Dict[str, Any],
        score: float,
        match_type: str,
        model_key: str = "",
    ) -> SemanticCacheHit:
        return SemanticCacheHit(
            question=entry.get("question", ""),
            answer=entry.get("answer", ""),
            source_texts=entry.get("source_texts") or [],
            source_metadata=entry.get("source_metadata") or [],
            score=score,
            match_type=match_type,
            model_key=model_key or str(entry.get("model_key") or ""),
        )

    # ------------------------------------------------------------------
    # 命中校验（缓存与库内容的一致性最后一道闸）
    # ------------------------------------------------------------------
    async def _sources_alive(
        self, hit: SemanticCacheHit, kb_ids: Optional[List[str]]
    ) -> tuple[bool, List[str]]:
        """检查命中条目引用的来源是否仍可用；返回 (是否有效, 失效 id 列表)。

        为什么要在命中时再查一次库：失效是 best-effort 的（Redis 抖动、进程在
        异步失效任务执行前退出、scope 索引写入失败导致按库失效扫不到该 scope）。
        任何一次漏失效都会让「引用已删文档的答案」在 TTL（默认 24h）内继续被返回。
        与检索链路相比，这里只需一次轻量 SELECT，命中本来就是为了省一次 LLM 调用。

        判定口径与检索链路一致：文档必须仍是 published（下架/归档即已从索引移除）；
        wiki 页面由 wiki_pages 表判定（其 id 也写入 document_id）；来源全部无
        document_id 的旧条目无从判断，按有效处理（不能因字段缺失就丢掉缓存）。
        """
        raw_ids: set = set()
        wiki_ids: set = set()
        for meta in hit.source_metadata or []:
            if not isinstance(meta, dict):
                continue
            if meta.get("source_type") not in (None, "kb"):
                continue  # 联网/工具来源不落库，不参与校验
            doc_id = str(meta.get("document_id") or "").strip()
            if not doc_id:
                continue
            if meta.get("source_kind") == "wiki":
                wiki_ids.add(doc_id)
            else:
                raw_ids.add(doc_id)

        if not raw_ids and not wiki_ids:
            return True, []

        scope = {str(k) for k in (kb_ids or []) if k}
        try:
            import uuid as _uuid

            from sqlalchemy import select

            from src.database import async_session_maker
            from src.models import Document
            from src.models.wiki_page import WikiPage

            alive: set = set()
            async with async_session_maker() as db:
                if raw_ids:
                    wanted = []
                    for value in raw_ids:
                        try:
                            wanted.append(_uuid.UUID(value))
                        except ValueError:
                            continue  # 非 UUID 的 document_id 不可能存在于 documents 表
                    if wanted:
                        rows = await db.execute(
                            select(Document.id, Document.kb_id).where(
                                Document.id.in_(wanted),
                                Document.status == "published",
                            )
                        )
                        for doc_id, doc_kb_id in rows.all():
                            # 文档已移出本次查询范围：引用它等于跨库作答
                            if scope and doc_kb_id and str(doc_kb_id) not in scope:
                                continue
                            alive.add(str(doc_id))
                if wiki_ids:
                    rows = await db.execute(
                        select(WikiPage.id).where(
                            WikiPage.id.in_(list(wiki_ids)),
                            WikiPage.status != "deleted",
                        )
                    )
                    for (page_id,) in rows.all():
                        alive.add(str(page_id))

            missing = sorted((raw_ids | wiki_ids) - alive)
            return (not missing), missing
        except Exception as exc:
            # 库不可用属于全局故障：此时缓存是唯一还能出答案的路径，按有效放行
            log_exception(
                logger, exc,
                action="semantic_cache.validate_sources",
                message="无法校验缓存来源是否仍存在，本次按有效处理（fail-open）",
            )
            return True, []

    async def discard(
        self,
        hit: SemanticCacheHit,
        user_id: str,
        kb_ids: Optional[List[str]],
        model_key: str = "",
    ) -> bool:
        """删除单条缓存条目（来源失效时调用）。返回是否删除成功。"""
        try:
            cache = await self._get_cache()
            if not cache.available:
                return False
            effective_model_key = model_key or hit.model_key
            key = self.scope_key(user_id, kb_ids, effective_model_key)
            field_id = self.exact_field_id(hit.question)
            await self._execute(cache, cache.client.hdel(key, field_id))
            # 删掉最后一条时 Redis 会把这个 hash 整个删掉，索引里的成员随即悬空（C12）
            if not await self._execute(cache, cache.client.hlen(key)):
                await self._prune_empty_scopes(cache, [key])
            return True
        except Exception as exc:
            # 删不掉只是浪费一次校验，条目下次命中仍会被拦下
            log_exception(
                logger, exc, action="semantic_cache.discard",
                message="删除失效缓存条目失败", user_id=user_id,
            )
            return False

    async def validate_hit(
        self,
        hit: SemanticCacheHit,
        user_id: str,
        kb_ids: Optional[List[str]],
        model_key: str = "",
    ) -> bool:
        """命中回放前的有效性校验：来源已失效则就地删除条目并返回 False。

        返回 False 时调用方必须按「未命中」继续走正常链路，绝不能回放该答案。
        """
        ok, missing = await self._sources_alive(hit, kb_ids)
        if ok:
            return True

        discarded = await self.discard(hit, user_id, kb_ids, model_key)
        log_exception(
            logger,
            RuntimeError("语义缓存命中引用了已失效来源"),
            action="semantic_cache.stale_hit",
            severity=ErrorSeverity.REPORTABLE,
            message="语义缓存条目引用的文档已删除/下架，已丢弃该条目并重新走检索"
                    "（说明失效链路漏了一次，需排查）",
            user_id=user_id,
            kb_ids=",".join(sorted(str(k) for k in (kb_ids or []))[:5]),
            match_type=hit.match_type,
            missing_document_ids=",".join(missing[:10]),
            missing_count=len(missing),
            discarded=discarded,
        )
        return False

    def _record_hit(self, start: float, match_type: str):
        if _METRICS_AVAILABLE:
            record_semantic_cache_hit(match_type, time.time() - start)

    def _record_miss(self, start: float):
        if _METRICS_AVAILABLE:
            record_semantic_cache_miss(time.time() - start)

    # ------------------------------------------------------------------
    # 写入
    # ------------------------------------------------------------------
    async def store(
        self,
        user_id: str,
        kb_ids: Optional[List[str]],
        question: str,
        answer: str,
        source_texts: List[str],
        source_metadata: List[Dict[str, Any]],
        embedding: Optional[List[float]] = None,
        model_key: str = "",
    ) -> bool:
        """写入缓存条目。embedding 缺失时现场计算；任何失败静默返回 False。

        Args:
            embedding: 查找阶段已算好的问题 embedding，传入可避免重复计算。
            model_key: 模型/配置隔离键（调用方必须传，否则不同模型共享答案）。
        """
        if not settings.semantic_cache.SEMANTIC_CACHE_ENABLED:
            return False
        if not (answer or "").strip():
            return False
        try:
            cache = await self._get_cache()
            if not cache.available:
                return False

            if not embedding:
                embedding = await self._embed_question(question)
            if not embedding:
                return False

            key = self.scope_key(user_id, kb_ids, model_key)
            entry = {
                "question": question,
                "question_norm": self.normalize_question(question),
                "embedding": embedding,
                "answer": answer,
                "source_texts": source_texts or [],
                "source_metadata": source_metadata or [],
                # 用于失效匹配：实际引用的知识库范围；未选库为 all（全域查询）
                "kb_ids": sorted(kb_ids) if kb_ids else ["all"],
                "answer_type": "knowledge_base",
                "created_at": time.time(),
                "schema_version": "v2",
                "model_key": model_key,
            }
            # B2-1：字段名改为规范化问题的确定性 md5（同一问题覆盖去重），
            # 使精确命中退化为单次 HGET；语义匹配仍遍历全部字段。
            field_id = self.exact_field_id(question)
            await self._execute(cache, cache.client.hset(key, field_id, _encode_entry(entry)))
            await self._execute(cache, cache.client.expire(key, settings.semantic_cache.SEMANTIC_CACHE_TTL_HOURS * 3600 + 3600))
            await self._index_scope(cache, key, kb_ids)
            await self._trim(cache, key)
            if _METRICS_AVAILABLE:
                record_semantic_cache_store("success")
            return True
        except Exception as exc:
            log_exception(
                logger, exc, action="semantic_cache.store",
                message="语义缓存写入失败（fail-open）",
                kb_ids=kb_ids,
            )
            if _METRICS_AVAILABLE:
                record_semantic_cache_store("failed")
            return False

    async def _trim(self, cache, key: str) -> None:
        """写时惰性清理：删除过期条目；容量超限时删除最旧条目。"""
        raw = await self._execute(cache, cache.client.hgetall(key))
        if not raw:
            return

        now = time.time()
        ttl_seconds = settings.semantic_cache.SEMANTIC_CACHE_TTL_HOURS * 3600
        parsed: List[tuple[str, float]] = []
        expired: List[str] = []
        for field_id, value in raw.items():
            entry = _decode_entry(value)
            if entry is None:
                expired.append(field_id)
                continue
            created_at = entry.get("created_at", 0)
            if now - created_at > ttl_seconds:
                expired.append(field_id)
            else:
                parsed.append((field_id, created_at))

        max_entries = settings.semantic_cache.SEMANTIC_CACHE_MAX_ENTRIES
        if len(parsed) > max_entries:
            parsed.sort(key=lambda item: item[1])
            expired.extend(field_id for field_id, _ in parsed[: len(parsed) - max_entries])

        if expired:
            await self._execute(cache, cache.client.hdel(key, *expired))
            # 与 invalidate_kb 同一个坑：把 scope 删空后索引成员会悬空
            if len(raw) - len(expired) <= 0:
                await self._prune_empty_scopes(cache, [key])

    async def _index_scope(self, cache, scope_key: str, kb_ids: Optional[List[str]]) -> None:
        """维护 kb_id → scope keys 索引（SEC-11）；失败不影响缓存读写。"""
        try:
            ttl = settings.semantic_cache.SEMANTIC_CACHE_TTL_HOURS * 3600 + 3600
            if kb_ids:
                for kb_id in kb_ids:
                    index_key = f"{INDEX_PREFIX}:kb:{kb_id}"
                    await self._execute(cache, cache.client.sadd(index_key, scope_key))
                    await self._execute(cache, cache.client.expire(index_key, ttl))
            else:
                await self._execute(cache, cache.client.sadd(INDEX_ALL, scope_key))
                await self._execute(cache, cache.client.expire(INDEX_ALL, ttl))
        except Exception as exc:
            # 索引写不进去，这个 scope 从此不会被「按 kb 失效」命中（只要索引里
            # 还有别的 scope，失效逻辑就不会回退全库 SCAN）→ 缓存可能长期不更新。
            log_exception(
                logger, exc, action="semantic_cache.index_scope",
                severity=ErrorSeverity.REPORTABLE,
                message="语义缓存 scope 索引写入失败：该范围后续按知识库失效会漏掉它",
                scope=scope_key,
            )

    async def _candidate_scopes(self, cache, kb_id: str) -> List[str]:
        scopes: set[str] = set()
        for index_key in (f"{INDEX_PREFIX}:kb:{kb_id}", INDEX_ALL):
            try:
                members = await self._execute(cache, cache.client.smembers(index_key))
                scopes.update(members or [])
            except Exception as exc:
                # 单个索引读失败不影响其它 scope 的候选聚合
                log_exception(
                    logger, exc, action="semantic_cache.candidate_scopes",
                    message="读取缓存 scope 索引失败，跳过该索引",
                    index_key=index_key,
                )
                continue
        return sorted(scopes)

    # ------------------------------------------------------------------
    # 失效
    # ------------------------------------------------------------------
    async def _prune_empty_scopes(self, cache, scopes: Sequence[str]) -> None:
        """把已删空的 scope 从索引 SET 里摘掉，并清掉变空的索引键。

        为什么必须做（C12）：HDEL 掉**最后一个字段**时 Redis 会直接把整个 hash
        删掉，但索引 SET 里的成员不会跟着消失。于是巡检长期报 `dangling_cache_index`
        ——一条永远消不掉的差异，把「exit 0 = 健康」这个信号稀释掉了；而且每次按
        kb 失效都要为它白跑一次 HGETALL。

        只传**确认已删空**的 scope，不做「逐成员校验存在性」的兜底扫描：
        后者会在每次失效时对全部索引做 SMEMBERS + 每成员一次 EXISTS，
        为了一条残留把常规路径变贵。存量残留由运维一次性清理（见 monitoring 巡检章节）。
        """
        if not scopes:
            return
        try:
            index_keys: List[str] = []
            async for key in cache.client.scan_iter(match=f"{INDEX_PREFIX}:*"):
                index_keys.append(key)
            for index_key in index_keys:
                await self._execute(cache, cache.client.srem(index_key, *scopes))
                size = await self._execute(cache, cache.client.scard(index_key))
                if not size:
                    await self._execute(cache, cache.client.delete(index_key))
        except Exception as exc:
            # 条目已经删掉了，这里失败只是留下一条索引残留（巡检会报出来），
            # 不影响「已删内容不再被回放」这个主目标，所以是 RECOVERABLE 而非 REPORTABLE。
            log_exception(
                logger, exc, action="semantic_cache.prune_index",
                severity=ErrorSeverity.RECOVERABLE,
                message="清理缓存 scope 索引残留失败：条目已删除，索引成员会留到索引键 TTL 到期",
                scopes=len(scopes),
            )

    async def invalidate_kb(self, kb_id: str) -> int:
        """知识库内容变更后失效相关条目。

        SEC-11：优先按 kb_id 反向索引只处理相关 scope；索引缺失（存量数据）时
        回退到全库 SCAN。匹配规则：条目 kb_ids 包含该 kb_id，或为 all。
        """
        try:
            cache = await self._get_cache()
            if not cache.available:
                # 此处曾静默 return 0：Redis 抖动期间的删除/改状态不失效任何条目，
                # 恢复后旧答案继续命中到 TTL，日志里看不出「这次删除没清缓存」。
                log_exception(
                    logger,
                    RuntimeError("Redis 不可用，语义缓存失效被跳过"),
                    action="semantic_cache.invalidate_unavailable",
                    severity=ErrorSeverity.RECOVERABLE,
                    message="缓存不可用，本次未失效任何条目（旧条目将在 TTL 内继续命中，"
                            "命中侧会做来源校验兜底）",
                    kb_id=kb_id,
                )
                return 0

            deleted = 0
            emptied: List[str] = []
            candidate = await self._candidate_scopes(cache, kb_id)
            if candidate:
                keys = candidate
            else:
                keys = []
                async for key in cache.client.scan_iter(match=f"{KEY_PREFIX}:*"):
                    if not key.startswith(INDEX_PREFIX):
                        keys.append(key)
            for key in keys:
                raw = await self._execute(cache, cache.client.hgetall(key))
                if not raw:
                    continue
                to_delete: List[str] = []
                for field_id, value in raw.items():
                    entry = _decode_entry(value)
                    if entry is None:
                        continue
                    entry_kb_ids = entry.get("kb_ids") or []
                    if kb_id in entry_kb_ids or "all" in entry_kb_ids:
                        to_delete.append(field_id)
                if to_delete:
                    await self._execute(cache, cache.client.hdel(key, *to_delete))
                    deleted += len(to_delete)
                    # 用「删前快照 − 本次删除数」判断是否删空，不再多发一次 HLEN
                    if len(raw) - len(to_delete) <= 0:
                        emptied.append(key)
            if deleted:
                logger.info(f"语义缓存失效 [kb_id={kb_id}]: 删除 {deleted} 条")
            await self._prune_empty_scopes(cache, emptied)
            return deleted
        except Exception as exc:
            # 失效没做成 = 已删/已下架内容在 TTL 内仍可能被回放，不是「下次重试就好」
            log_exception(
                logger, exc, action="semantic_cache.invalidate_kb",
                severity=ErrorSeverity.REPORTABLE,
                message="语义缓存失效失败：相关条目可能在 TTL 内继续命中"
                        "（命中侧会做来源校验兜底）",
                kb_id=kb_id,
            )
            return 0


    async def invalidate_all(self) -> int:
        """Embedding 模型切换/索引重建后全量失效（旧向量与新查询不可比）。

        返回删除的 scope 数；任何失败静默返回 0（fail-open）。
        """
        try:
            cache = await self._get_cache()
            if not cache.available:
                # 全量失效用于 Embedding 模型切换：旧条目的向量与新模型不可比，
                # 静默跳过会让新查询按旧向量做相似度匹配，命中语义上无关的答案。
                log_exception(
                    logger,
                    RuntimeError("Redis 不可用，语义缓存全量失效被跳过"),
                    action="semantic_cache.invalidate_all_unavailable",
                    severity=ErrorSeverity.REPORTABLE,
                    message="缓存不可用，全量失效未执行：切换 Embedding 后旧条目可能被错误命中",
                )
                return 0
            deleted = 0
            index_keys: List[str] = []
            async for key in cache.client.scan_iter(match=f"{KEY_PREFIX}:*"):
                if key.startswith(INDEX_PREFIX):
                    index_keys.append(key)
                    continue
                await self._execute(cache, cache.client.delete(key))
                deleted += 1
            for key in index_keys:
                await self._execute(cache, cache.client.delete(key))
            if deleted:
                logger.info("语义缓存全量失效: 删除 %d 个 scope", deleted)
            return deleted
        except Exception as exc:
            log_exception(
                logger, exc, action="semantic_cache.invalidate_all",
                message="语义缓存全量失效失败（fail-open）",
            )
            return 0


# 后台失效任务引用集，防止 fire-and-forget 任务被垃圾回收
_invalidation_tasks: set = set()


def schedule_invalidation(kb_id: str) -> None:
    """知识库内容变更后失效相关条目（fire-and-forget 后台任务，失败仅告警）。

    供文档上传/删除/重建、知识库删除等 API 在内容变更后调用，不阻塞响应。
    """
    async def _invalidate():
        try:
            await SemanticCacheService().invalidate_kb(kb_id)
        except Exception as exc:
            log_exception(
                logger, exc, action="semantic_cache.invalidate_async",
                message="后台语义缓存失效失败", kb_id=kb_id,
            )

    task = asyncio.create_task(_invalidate())
    _invalidation_tasks.add(task)
    task.add_done_callback(_invalidation_tasks.discard)


def schedule_global_invalidation() -> None:
    """Embedding 模型/索引变更后全量失效语义缓存（fire-and-forget）。"""
    async def _invalidate():
        try:
            await SemanticCacheService().invalidate_all()
        except Exception as exc:
            log_exception(
                logger, exc, action="semantic_cache.invalidate_all_async",
                message="后台语义缓存全量失效失败",
            )

    task = asyncio.create_task(_invalidate())
    _invalidation_tasks.add(task)
    task.add_done_callback(_invalidation_tasks.discard)


async def drain_invalidations(timeout: float = 10.0) -> dict:
    """关机前等待未完成的后台失效任务。

    失效是 fire-and-forget：任务还排在事件循环里时进程退出，就等于这次删除/下架
    从来没清过缓存，且日志上完全看不出来。返回 ``{"pending","completed","cancelled"}``。
    """
    tasks = [t for t in _invalidation_tasks if not t.done()]
    if not tasks:
        return {"pending": 0, "completed": 0, "cancelled": 0}

    done, pending = await asyncio.wait(tasks, timeout=timeout)
    cancelled = 0
    if pending:
        for task in pending:
            task.cancel()
            cancelled += 1
        await asyncio.gather(*pending, return_exceptions=True)
        log_exception(
            logger,
            RuntimeError("关机时仍有未完成的缓存失效任务"),
            action="semantic_cache.invalidate_drain",
            severity=ErrorSeverity.REPORTABLE,
            message="关机前缓存失效超时未完成：已删/已下架内容的答案可能在 TTL 内继续命中",
            pending=len(pending),
        )
    return {"pending": len(tasks), "completed": len(done), "cancelled": cancelled}
