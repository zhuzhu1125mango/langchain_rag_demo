"""查询改写器模块。

将用户原始问题改写为更适合搜索引擎的 query 列表，支持：
1. 多轮对话上下文补全（代词/省略实体）
2. 规则快速路径（时间/地点/价格/对比等模板）
3. LLM fallback（规则未命中时用 LLM 生成多角度 query）
4. 保底策略（始终包含原始问题作为第一个元素）

设计文档见 docs/design/search-optimization.md 第 3.1 节。
"""

import json
import logging
import re
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from src.config import settings
from src.services.model_manager import model_manager
from src.services.prompts.prompt_loader import PromptLoader
from src.utils.error_handling import log_exception

logger = logging.getLogger(__name__)

# 改写缓存上限：单条约 100 字节量级，512 条远小于一次检索的上下文，够覆盖活跃问题
_REWRITE_CACHE_MAX = 512

# 代词/指示词，命中后需从对话历史补全实体
_PRONOUN_PATTERN = re.compile(
    r"(?:它|这个|那个|这|那|其|此|该|上面|刚才)", re.UNICODE
)

# 省略实体特征：问题很短且不含动词/动作词
_VERB_KEYWORDS = {"是", "有", "在", "多少", "怎么", "如何", "为什么", "什么", "哪", "吗", "呢"}

# 规则模板匹配关键词
_TIME_KEYWORDS = {"今天", "今日", "现在", "当前", "实时", "最新", "最近"}
_PRICE_KEYWORDS = {"价格", "多少钱", "金价", "银价", "油价", "股价", "汇率"}
_COMPARE_PATTERN = re.compile(r"(.+?)\s*(?:和|与|vs|VS|对比|比较)\s*(.+)")
_CITY_KEYWORDS = {"天气", "气温", "温度", "预报", "下雨", "空气质量"}
_HOW_TO_KEYWORDS = {"怎么", "如何", "怎样", "教程", "学习", "入门", "使用", "配置", "安装", "部署"}
_DEFINITION_KEYWORDS = {"是什么", "什么是", "定义", "概念", "含义", "意思", "介绍"}
_TROUBLESHOOTING_KEYWORDS = {"报错", "错误", "异常", "失败", "无法", "不能", "bug", "exception", "error", "debug", "调试"}
_CODE_KEYWORDS = {"代码", "code", "示例", "demo", "实现", "函数", "库", "package", "github"}
_LOCATION_KEYWORDS = {"哪里", "在哪", "位置", "地址", "路线", "距离", "附近"}
_PERSON_KEYWORDS = {"是谁", "什么人", "生平", "简介", "经历", "成就"}
_PRODUCT_KEYWORDS = {"评测", "推荐", "对比", "怎么样", "好用吗", "值得买"}

# 常见同义词/缩写扩展
_SYNONYM_MAP = {
    "ai": ["人工智能", "artificial intelligence"],
    "人工智能": ["AI", "artificial intelligence"],
    "llm": ["大模型", "大语言模型", "large language model"],
    "大模型": ["LLM", "large language model"],
    "rag": ["检索增强生成", "retrieval augmented generation"],
    "gpu": ["显卡", "图形处理器"],
    "cpu": ["处理器", "中央处理器"],
}

# 简单停用词，用于基础去噪
_STOPWORDS = {
    "的", "了", "在", "是", "我", "你", "他", "她", "它", "们",
    "这", "那", "哪", "什么", "怎么", "为什么", "如何", "请", "一下",
    "能否", "可以", "告诉", "帮忙", "呢", "吗", "吧", "啊",
    "the", "a", "an", "is", "are", "was", "were", "be", "been",
    "have", "has", "had", "do", "does", "did", "will", "would",
    "could", "should", "may", "might", "can", "shall",
}


class QueryRewriter:
    """查询改写器：规则优先，LLM fallback，支持多轮上下文补全。

    核心保证：返回的 query 列表始终包含原始问题作为第一个元素，
    避免 LLM 改写丢失关键信息导致召回失败。
    """

    _UNSET = object()

    def __init__(self, llm: Any = _UNSET, num_queries: Optional[int] = None):
        """初始化改写器。

        Args:
            llm: LLM 实例（需支持 ainvoke），用于 fallback 改写。
                显式传入 None 表示禁用 LLM fallback；不传入则使用配置中的轻量模型。
            num_queries: 改写后最多保留的 query 数，None 时读取配置。
        """
        if llm is self._UNSET:
            # B3：默认 LLM 延迟到首次 rewrite 时经模型工厂异步构造
            self.llm = self._UNSET
        else:
            self.llm = llm
        # KB 路径的独立实例：它要低温（可复现），而联网搜索要的是多角度多样性，
        # 两者共用一个模型会把 temperature 互相带偏。
        self._kb_llm = self._UNSET
        self.num_queries = num_queries or settings.search.QUERY_REWRITE_MAX_QUERIES
        self.prompt_loader = PromptLoader()
        # 进程内改写缓存：键 (补全后的问题, 条数)。有界 LRU，避免长跑堆积。
        self._cache: "OrderedDict[tuple, List[str]]" = OrderedDict()

    @staticmethod
    async def _build_default_llm(temperature: Optional[float] = None) -> Optional[Any]:
        """经模型工厂异步构造默认轻量 LLM（query_rewrite 角色 + think=False）。

        ``temperature`` 只在显式传入时覆盖路由默认值：KB 拆分用 0（同一问题必须
        拆出同一组子查询），联网改写沿用原值（要多样性）。
        """
        try:
            kwargs: Dict[str, Any] = {"think": False}
            if temperature is not None:
                kwargs["temperature"] = temperature
            return await model_manager.get_chat_llm("query_rewrite", **kwargs)
        except Exception as e:
            # 返回 None 表示本次不改写（直接用原问题检索），属可接受降级
            log_exception(
                logger,
                e,
                action="query.rewrite.init",
                message="QueryRewriter 默认 LLM 初始化失败，本次跳过改写",
            )
            return None

    async def rewrite(
        self,
        question: str,
        conversation_context: Optional[List[Dict[str, Any]]] = None,
    ) -> List[str]:
        """改写用户问题为搜索 query 列表。

        Args:
            question: 用户原始问题。
            conversation_context: 最近 N 轮对话历史，格式 [{"role": "user"/"assistant", "content": "..."}]。

        Returns:
            去重后的 query 列表，第一个元素始终是原始问题。
        """
        if not question or not question.strip():
            return [question] if question else []

        question = question.strip()

        # B3：默认 LLM 懒加载（首次调用时经模型工厂异步构造）
        if self.llm is self._UNSET:
            self.llm = await self._build_default_llm()

        # 1. 上下文补全
        resolved_question = self._resolve_context(question, conversation_context)

        # 2. 同义词/缩写扩展（基于原始问题，避免被后续规则截断）
        synonym_queries = self._expand_synonyms(question)

        # 3. 规则快速路径
        rule_queries = self._rule_based_rewrite(resolved_question)

        # 4. LLM fallback（规则未命中时）
        llm_queries: List[str] = []
        if not rule_queries and self.llm and settings.search.SEARCH_ENABLE_MULTI_QUERY:
            llm_queries = await self._llm_rewrite(resolved_question, conversation_context)

        # 5. 合并：原始问题保底 + 同义词扩展 + 规则/LLM 结果
        all_queries = [question]  # 始终保留原始问题
        if resolved_question != question:
            all_queries.append(resolved_question)
        all_queries.extend(synonym_queries)
        all_queries.extend(rule_queries)
        all_queries.extend(llm_queries)

        # 6. 去重 + 截断
        return self._dedup_queries(all_queries)[: self.num_queries]

    async def rewrite_for_kb(
        self,
        question: str,
        conversation_context: Optional[List[Dict[str, Any]]] = None,
    ) -> List[str]:
        """知识库多查询：只做「子问题拆分」，不套联网搜索的改写规则。

        为什么不能直接用 `rewrite()`（2026-11-27 实测）：它先是规则快速路径，
        而规则是为联网搜索写的——「A 和 B 分别…」会命中对比模板，产出
        `A 评测` / `A vs B`；「怎么…」会命中教程模板，产出 `… 教程`。
        这些查询塞进内部文档库只会稀释 RRF 排序。更糟的是规则命中后
        **LLM 改写根本不会执行**（`if not rule_queries`），所以换提示词也没用。

        这里只走 LLM 拆子问题：原问题保底 + 模型给出的子查询，去重后截断。
        模型不可用或输出为空时返回 `[question]`，调用方据此回退单查询。
        """
        if not question or not question.strip():
            return [question] if question else []
        question = question.strip()

        resolved_question = self._resolve_context(question, conversation_context)
        use_cache = settings.search.QUERY_REWRITE_CACHE_ENABLED
        cache_key = (question, resolved_question, self.num_queries)
        if use_cache:
            hit = self._cache.get(cache_key)
            if hit is not None:
                # 命中即刷新 LRU 位置；返回副本，避免调用方就地改动污染缓存
                self._cache.move_to_end(cache_key)
                return list(hit)

        if self.llm is not self._UNSET:
            kb_llm = self.llm
        else:
            if self._kb_llm is self._UNSET:
                self._kb_llm = await self._build_default_llm(
                    temperature=settings.search.QUERY_REWRITE_TEMPERATURE
                )
            kb_llm = self._kb_llm

        llm_queries: List[str] = []
        if kb_llm and settings.search.SEARCH_ENABLE_MULTI_QUERY:
            # 用 KB 专用模板：联网搜索那份要求「换角度 + 加搜索引擎后缀」，这里要的是拆子问题
            llm_queries = await self._llm_rewrite(
                resolved_question, conversation_context, template="query_rewriter_kb", llm=kb_llm
            )

        queries: List[str] = [question]
        if resolved_question != question:
            queries.append(resolved_question)
        result = self._dedup_queries(queries + list(llm_queries))[: self.num_queries]

        # 只缓存「模型确实拆出了子查询」的结果：拆空的可能是这次的临时失败，
        # 缓存下来会让该问题在这条进程的生命周期内永久退化成单查询。
        if use_cache and llm_queries:
            self._cache[cache_key] = list(result)
            self._cache.move_to_end(cache_key)
            while len(self._cache) > _REWRITE_CACHE_MAX:
                self._cache.popitem(last=False)
        return result

    def _resolve_context(
        self,
        question: str,
        conversation_context: Optional[List[Dict[str, Any]]],
    ) -> str:
        """多轮对话上下文补全：检测代词/省略实体，从历史提取实体补全。

        Args:
            question: 当前问题。
            conversation_context: 对话历史。

        Returns:
            补全后的完整问题。若无补全需要则原样返回。
        """
        if not conversation_context or not self._needs_context_resolution(question):
            return question

        # 取最近一轮的 assistant 消息作为上下文来源
        recent_context = ""
        for msg in reversed(conversation_context):
            if msg.get("role") == "user" and msg.get("content"):
                recent_context = msg["content"]
                break
            if msg.get("role") == "assistant" and msg.get("content") and not recent_context:
                # 如果没有 user 消息，也用 assistant 的回答提取实体
                recent_context = msg["content"]

        if not recent_context:
            return question

        # 从历史中提取核心实体（简单实现：取名词性短语）
        entity = self._extract_entity_from_history(recent_context)
        if not entity:
            return question

        # 代词替换
        if _PRONOUN_PATTERN.search(question):
            resolved = _PRONOUN_PATTERN.sub(entity, question)
            return resolved.strip()

        # 省略实体补全：问题很短且不含动词
        if len(question) < 8 and not any(kw in question for kw in _VERB_KEYWORDS):
            return f"{entity} {question}".strip()

        return question

    def _needs_context_resolution(self, question: str) -> bool:
        """判断当前问题是否需要上下文补全。"""
        # 含代词
        if _PRONOUN_PATTERN.search(question):
            return True
        # 很短且不含动词
        if len(question) < 8 and not any(kw in question for kw in _VERB_KEYWORDS):
            return True
        return False

    def _extract_entity_from_history(self, history_text: str) -> str:
        """从历史对话中提取核心实体（简单实现）。

        优先提取已知的实体关键词（价格/天气/时间等），
        其次取第一个有意义的长词组。
        """
        if not history_text:
            return ""

        # 优先匹配已知实体关键词
        for kw in _PRICE_KEYWORDS:
            if kw in history_text:
                return kw
        for kw in _CITY_KEYWORDS:
            if kw in history_text:
                return kw

        # 退化：取历史中第一个长度 > 2 的中文词组
        words = re.findall(r"[\u4e00-\u9fff]{2,}", history_text)
        return words[0] if words else ""

    def _rule_based_rewrite(self, question: str) -> List[str]:
        """规则快速路径：命中模板直接生成精确搜索 query。

        Args:
            question: 已补全的问题。

        Returns:
            规则生成的 query 列表，未命中规则则返回空列表。
        """
        queries: List[str] = []
        now = datetime.now(timezone.utc)
        today = now.strftime("%Y-%m-%d")
        year = str(now.year)
        q_lower = question.lower()

        # 模板 1：时间 + 价格类
        if any(kw in q_lower for kw in _TIME_KEYWORDS) and any(
            kw in q_lower for kw in _PRICE_KEYWORDS
        ):
            entity = self._extract_price_entity(question)
            queries.append(f"{today} {entity} 价格 人民币")
            queries.append(f"今日{entity} 实时价格")

        # 模板 2：天气 + 城市
        elif any(kw in q_lower for kw in _CITY_KEYWORDS):
            city = self._extract_city(question)
            if city:
                queries.append(f"{city} 今天 天气预报 实时温度")
                queries.append(f"{city} weather today")

        # 模板 3：对比类 A 和/与/vs B
        elif _COMPARE_PATTERN.search(question):
            match = _COMPARE_PATTERN.search(question)
            if match:
                a, b = match.group(1).strip(), match.group(2).strip()
                # 截取核心词，避免过长
                a = a[:20] if len(a) > 20 else a
                b = b[:20] if len(b) > 20 else b
                queries.append(f"{a} 评测")
                queries.append(f"{b} 评测")
                queries.append(f"{a} vs {b}")

        # 模板 4：最新/最近 + 事件
        elif any(kw in q_lower for kw in {"最新", "最近", "新闻", "进展", "动态"}):
            # 去掉停用词后的核心词
            core = " ".join(
                w for w in question.split() if w not in _STOPWORDS and len(w) > 1
            )
            if core:
                queries.append(f"{core} 最新进展 {year}")
                queries.append(f"{core} 新闻 {year}")

        # 模板 5：定义/概念类（优先于 how_to，避免"什么是机器学习"被误判为教程）
        elif any(kw in question for kw in _DEFINITION_KEYWORDS):
            queries.extend(self._definition_rewrite(question))

        # 模板 6：报错/调试类（优先于 how_to，避免"怎么解决"被误判）
        elif any(kw in q_lower for kw in _TROUBLESHOOTING_KEYWORDS):
            queries.extend(self._troubleshooting_rewrite(question))

        # 模板 7：教程/操作类
        elif any(kw in q_lower for kw in _HOW_TO_KEYWORDS):
            queries.extend(self._how_to_rewrite(question))

        # 模板 8：代码/实现类
        elif any(kw in q_lower for kw in _CODE_KEYWORDS):
            queries.extend(self._code_rewrite(question))

        # 模板 9：地点/位置类
        elif any(kw in question for kw in _LOCATION_KEYWORDS):
            queries.extend(self._location_rewrite(question))

        # 模板 10：人物类
        elif any(kw in question for kw in _PERSON_KEYWORDS):
            queries.extend(self._person_rewrite(question))

        # 模板 11：产品/评测类
        elif any(kw in question for kw in _PRODUCT_KEYWORDS):
            queries.extend(self._product_rewrite(question))

        return queries

    def _extract_price_entity(self, question: str) -> str:
        """从价格类问题中提取具体实体（黄金/白银/石油等）。"""
        entity_map = {
            "金价": "黄金",
            "黄金": "黄金",
            "银价": "白银",
            "白银": "白银",
            "油价": "石油",
            "石油": "石油",
            "股价": "股票",
            "股票": "股票",
            "汇率": "汇率",
        }
        for key, val in entity_map.items():
            if key in question:
                return val
        return "黄金"  # 默认

    def _extract_city(self, question: str) -> str:
        """从天气类问题中提取城市名。"""
        # 复用 weather_tool 的城市提取逻辑
        try:
            from src.services.tools.plugins._weather_impl import _extract_city_name

            city = _extract_city_name(question)
            return city or ""
        except ImportError:
            return ""

    def _expand_synonyms(self, question: str) -> List[str]:
        """对问题中的常见缩写/同义词做扩展，生成额外 query。"""
        queries: List[str] = []
        q_lower = question.lower()
        for key, synonyms in _SYNONYM_MAP.items():
            if key in q_lower:
                for syn in synonyms:
                    queries.append(question.lower().replace(key, syn))
        return queries

    def _extract_core_terms(self, question: str) -> List[str]:
        """提取问题中的核心实体词（简单实现：去停用词后的长度 >1 的词）。"""
        tokens = re.findall(r"[\u4e00-\u9fff]{2,}|[a-zA-Z0-9]+", question)
        return [t for t in tokens if t.lower() not in _STOPWORDS and len(t) > 1]

    def _how_to_rewrite(self, question: str) -> List[str]:
        """教程/操作类问题改写。"""
        core = " ".join(self._extract_core_terms(question))
        queries = []
        if core:
            queries.append(f"{core} 教程")
            queries.append(f"{core} 入门指南")
            queries.append(f"{core} 官方文档")
        return queries

    def _definition_rewrite(self, question: str) -> List[str]:
        """定义/概念类问题改写。"""
        # 去掉"是什么"等询问词，保留核心实体
        cleaned = question
        for kw in {"是什么", "什么是", "的定义", "的意思", "的含义"}:
            cleaned = cleaned.replace(kw, "")
        core = " ".join(self._extract_core_terms(cleaned))
        queries = []
        if core:
            queries.append(f"{core} 定义")
            queries.append(f"{core} 维基百科")
            queries.append(f"{core} 介绍")
        return queries

    def _troubleshooting_rewrite(self, question: str) -> List[str]:
        """报错/调试类问题改写。"""
        core = " ".join(self._extract_core_terms(question))
        queries = []
        if core:
            queries.append(f"{core} 报错 解决方案")
            queries.append(f"{core} stackoverflow")
            queries.append(f"{core} 排查")
        return queries

    def _code_rewrite(self, question: str) -> List[str]:
        """代码/实现类问题改写。"""
        core = " ".join(self._extract_core_terms(question))
        queries = []
        if core:
            queries.append(f"{core} 代码示例")
            queries.append(f"{core} github")
            queries.append(f"{core} implementation")
        return queries

    def _location_rewrite(self, question: str) -> List[str]:
        """地点/位置类问题改写。"""
        core = " ".join(self._extract_core_terms(question))
        queries = []
        if core:
            queries.append(f"{core} 地址")
            queries.append(f"{core} 位置")
            queries.append(f"{core} 怎么去")
        return queries

    def _person_rewrite(self, question: str) -> List[str]:
        """人物类问题改写。"""
        core = " ".join(self._extract_core_terms(question))
        queries = []
        if core:
            queries.append(f"{core} 简介")
            queries.append(f"{core} 生平")
            queries.append(f"{core} wikipedia")
        return queries

    def _product_rewrite(self, question: str) -> List[str]:
        """产品/评测类问题改写。"""
        core = " ".join(self._extract_core_terms(question))
        queries = []
        if core:
            queries.append(f"{core} 评测")
            queries.append(f"{core} 用户评价")
            queries.append(f"{core} 推荐")
        return queries

    async def _llm_rewrite(
        self,
        question: str,
        conversation_context: Optional[List[Dict[str, Any]]],
        template: str = "query_rewriter",
        llm: Optional[Any] = None,
    ) -> List[str]:
        """LLM fallback：用大模型生成多角度搜索 query。

        Args:
            question: 已补全的问题。
            conversation_context: 对话历史。
            template: 提示词模板名（联网用 query_rewriter，KB 用 query_rewriter_kb）。
            llm: 指定模型实例；不传则用 self.llm（KB 路径会传低温实例）。
        """
        # 格式化对话历史
        history_text = ""
        if conversation_context:
            recent = conversation_context[-settings.search.QUERY_REWRITE_CONTEXT_TURNS :]
            history_text = "\n".join(
                f"{msg.get('role', 'user')}: {msg.get('content', '')}"
                for msg in recent
            )

        # 优先从模板文件加载
        if self.prompt_loader.exists(template):
            prompt = await self.prompt_loader.load(
                template,
                num=self.num_queries,
                question=question,
            )
        else:
            prompt = (
                f"请将用户问题改写为 {self.num_queries} 个适合搜索引擎的查询短语。\n"
                "要求：\n"
                "1. 每个短语聚焦不同角度，覆盖问题的不同方面（如定义、教程、示例、常见问题、官方文档）\n"
                "2. 必须保留原问题中的核心实体、技术术语和时间限定词\n"
                "3. 对缩写或技术概念可同时输出中英文查询，提高召回\n"
                "4. 直接返回 JSON 数组，不要任何解释\n\n"
                "示例：\n"
                '用户问题："什么是 RAG"\n'
                '输出：["RAG 检索增强生成 定义", "RAG retrieval augmented generation 介绍", "RAG 技术原理 教程"]\n\n'
                f"对话历史（最近3轮）：\n{history_text}\n\n"
                f"用户问题：{question}\n\n"
                '输出格式：["查询1", "查询2", "查询3"]'
            )

        try:
            target = llm or self.llm
            response = await target.ainvoke(prompt)
            content = response.content.strip()
            # 尝试提取 JSON 数组
            match = re.search(r"\[[\s\S]*\]", content)
            if match:
                queries = json.loads(match.group())
                if isinstance(queries, list):
                    return [str(q).strip() for q in queries if str(q).strip()]
        except Exception as e:
            # 多查询改写失败返回空列表 → 调用方退回单查询检索
            log_exception(
                logger,
                e,
                action="query.rewrite.multi",
                message="LLM 多查询改写失败，退回单查询检索",
                query_len=len(question or ""),
            )

        return []

    def _dedup_queries(self, queries: List[str]) -> List[str]:
        """对 query 列表去重（按归一化 key）。"""
        seen: set = set()
        unique: List[str] = []
        for q in queries:
            key = self._normalize_query(q)
            if key and key not in seen:
                seen.add(key)
                unique.append(q)
        return unique

    def _normalize_query(self, query: str) -> str:
        """归一化 query 用于去重比较。"""
        # 去除非字母数字中文的字符
        return re.sub(r"[^\w\u4e00-\u9fff]", "", query).strip().lower()
