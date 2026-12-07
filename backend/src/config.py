"""项目配置中心。

使用 pydantic-settings 管理数据库/MinIO/Milvus/Redis/安全/CORS/模型/处理/标题生成/搜索等配置，
所有子配置统一从根目录 .env.{APP_ENV} 文件读取（APP_ENV=dev|prod，默认 dev 读 .env.dev；
容器内由 compose 显式注入环境变量，优先级高于 env 文件）。
"""

from pydantic_settings import BaseSettings, SettingsConfigDict, NoDecode
from pydantic import field_validator
from typing import Annotated, Optional, List, Dict
import json
import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(os.path.dirname(BASE_DIR))
# 环境切换：本地裸跑默认读 .env.dev；生产以 APP_ENV=prod 显式声明
APP_ENV = os.getenv("APP_ENV", "dev")          # dev | prod
ENV_FILE = os.path.join(PROJECT_ROOT, f".env.{APP_ENV}")

# Docker secrets 注入目录（W2-11）：prod compose 将凭据以文件形式挂载到
# /run/secrets/<FIELD_NAME>，pydantic-settings 的 secrets_dir 按字段名读取
# 并以最高优先级覆盖 env 文件值。目录不存在（本地裸跑/CI/开发容器）时为
# None，全部配置回退 .env.{APP_ENV}，行为不变。
# 凭据与字段的对应关系见 docs/guide/deployment.md「Docker Secrets」章节。
_DOCKER_SECRETS_DIR = "/run/secrets"
SECRETS_DIR: Optional[str] = _DOCKER_SECRETS_DIR if os.path.isdir(_DOCKER_SECRETS_DIR) else None


class SecretsFirstMixin:
    """Docker secrets 优先 mixin（W2-11）。

    pydantic-settings 默认优先级为 init > env > dotenv > secrets_dir，
    即 env 文件残留的旧凭据会覆盖 secrets 注入值——与"凭据以 secrets 为
    唯一事实来源"的迁移目标相悖。本 mixin 将 secrets source 提到最高：
    /run/secrets/<FIELD> 存在即胜出，env 文件仅作回退。
    """

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls,
        init_settings,
        env_settings,
        dotenv_settings,
        file_secret_settings,
    ):
        return (
            file_secret_settings,
            init_settings,
            env_settings,
            dotenv_settings,
        )

class DatabaseSettings(SecretsFirstMixin, BaseSettings):
    """PostgreSQL 数据库连接配置。"""

    POSTGRES_USER: str = "postgres"
    POSTGRES_PASSWORD: str = ""
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5432
    POSTGRES_DB: str = "langchain_rag_db"
    # SQLAlchemy 连接池参数（W6 #77：由硬编码抽出为环境变量，可按部署规格调优）
    DB_POOL_SIZE: int = 20
    DB_MAX_OVERFLOW: int = 50
    # SQLAlchemy 回显 SQL 语句；生产保持 False（默认），开发可在 .env.dev 打开
    SQL_ECHO: bool = False
    
    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore", secrets_dir=SECRETS_DIR)

class MinIOSettings(SecretsFirstMixin, BaseSettings):
    MINIO_ENDPOINT: str = "localhost:9000"
    # 无默认凭据：缺失时由启动校验拦截（生产模式），避免弱凭据静默上线
    MINIO_ACCESS_KEY: str = ""
    MINIO_SECRET_KEY: str = ""
    MINIO_BUCKET_NAME: str = "documents"
    # W6 #11：安全默认 True（TLS）；compose 内网部署在 .env 显式设 false（明文仅限内网）
    MINIO_SECURE: bool = True

    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore", secrets_dir=SECRETS_DIR)

class MilvusSettings(BaseSettings):
    MILVUS_HOST: str = "localhost"
    MILVUS_PORT: int = 19530
    MILVUS_DATABASE: str = "default"
    MILVUS_COLLECTION_NAME: str = "documents"
    MILVUS_INDEX_NAME: str = "document_index"

    # HNSW 索引参数（知识库数据量增大后适当提升以平衡召回与性能）
    MILVUS_HNSW_M: int = 16
    MILVUS_EF_CONSTRUCTION: int = 128
    MILVUS_EF: int = 128

    # Flush 限速与退避配置：Milvus 默认对单集合 flush 限流 0.1 QPS，
    # 客户端通过令牌桶限速 + 指数退避避免触发服务端限流。
    # 注意：aiolimiter.AsyncLimiter(max_rate, time_period) 中 max_rate 既是速率也是最大容量，
    # 因此配置为 0.15 时 async with（默认获取 1 容量）会触发 ValueError。
    # 代码中将其转换为 max_rate=1, time_period=1/MILVUS_FLUSH_RATE_LIMIT 使用。
    MILVUS_FLUSH_RATE_LIMIT: float = 0.15        # 每秒允许的最大 flush 次数（需 <= 服务端 0.1 的倒数窗口）
    MILVUS_FLUSH_MAX_RETRY: int = 3              # rate limit 触发后的最大重试次数
    MILVUS_FLUSH_BASE_WAIT: float = 1.5          # 首次退避等待秒数

    # BM25 sparse 词表持久化目录；留空使用 backend/src/data/bm25。
    # 词表与 collection 绑定落盘，服务重启后加载，保证历史 sparse 向量与查询编码空间一致。
    MILVUS_BM25_VOCAB_DIR: str = ""

    # 集合 schema/维度不匹配时是否允许删除重建（破坏性操作，旧向量数据全部丢失）。
    # 默认 False：不匹配时启动失败并给出明确提示，避免静默清空知识库数据。
    # 确认可接受数据丢失（或已完成迁移备份）后显式设为 true 重启以自动重建。
    MILVUS_REBUILD_ON_MISMATCH: bool = False

    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore", secrets_dir=SECRETS_DIR)

class RedisSettings(SecretsFirstMixin, BaseSettings):
    REDIS_HOST: str = "localhost"
    REDIS_PORT: int = 6379
    REDIS_DB: int = 0
    REDIS_PASSWORD: Optional[str] = None
    
    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore", secrets_dir=SECRETS_DIR)

class SecuritySettings(SecretsFirstMixin, BaseSettings):
    # 无默认值：生产模式缺失/弱值时启动失败；开发模式由启动逻辑生成临时随机密钥
    SECRET_KEY: str = ""
    # JWT access token 有效期（分钟）。P2 收紧为 60：短时 access token +
    # /auth/refresh 滑动窗口续期（ACCESS_TOKEN_REFRESH_MAX_AGE_DAYS），
    # 被盗 token 最长存活受刷新窗口约束而非 24h
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60
    # 刷新窗口（天）：首签（orig_iat）后 N 天内可凭未过期 token 换新；
    # 0 = 关闭刷新接口（到期即重新登录）
    ACCESS_TOKEN_REFRESH_MAX_AGE_DAYS: int = 7
    # 认证接口限流（次/分钟/IP）：login 暴力破解、register 滥刷防护；0 = 不限流
    AUTH_RATE_LIMIT_LOGIN: int = 5
    AUTH_RATE_LIMIT_REGISTER: int = 3
    API_KEY: Optional[str] = None  # 全局 API Key（自托管单实例认证）
    # 管理操作密钥（全局配置修改、/metrics/reset 等）。
    # 生产模式未设置时管理接口一律 403；设置后请求须携带匹配的 X-Admin-Key 头。
    ADMIN_KEY: Optional[str] = None
    # /metrics 抓取令牌（W2-12）：prod compose 经 secrets 注入后强制鉴权，
    # Prometheus 以 authorization.credentials_file 携带同名令牌；
    # 留空 = 不鉴权（本地/开发/无 Prometheus 场景）
    METRICS_TOKEN: str = ""
    # 是否开放 /api/auth/register 注册接口（关闭后仅能由已有账号或直接写库建号）
    AUTH_ALLOW_REGISTRATION: bool = True
    # 生产环境显式允许开放注册（默认 False：生产开启注册会在启动时拒绝）
    ALLOW_OPEN_REGISTRATION_IN_PROD: bool = False
    # 受信代理网段（逗号分隔 CIDR/IP）：仅当直连 peer 属于这些网段时才解析
    # X-Forwarded-For / X-Real-IP；公网直连客户端伪造转发头会被忽略。
    # Docker 部署需把 Nginx 所在内网网段加入（见 compose env）。
    TRUSTED_PROXY_CIDRS: str = "127.0.0.1/32,::1/128"
    # 聊天资源配额（SEC-2；按 user_id 计数；0 = 不限）
    QUOTA_ENFORCEMENT_ENABLED: bool = True
    CHAT_RATE_LIMIT_PER_MINUTE: int = 10
    CHAT_MAX_CONCURRENT_STREAMS_PER_USER: int = 2
    CHAT_DAILY_MESSAGE_QUOTA: int = 200
    # 上传配额（SEC-2）
    UPLOAD_MAX_FILES_PER_BATCH: int = 20
    UPLOAD_MAX_BATCH_MB: int = 200
    UPLOAD_DAILY_MB_PER_USER: int = 500
    # P2：模型 Provider API Key 的加密密钥（Fernet，独立于 JWT SECRET_KEY）。
    # 未配置时回退从 SECRET_KEY 派生并告警；生产建议单独配置并妥善备份，
    # 更换后已存 Provider Key 将无法解密。
    MODEL_SECRET_ENC_KEY: str = ""
    # 用户级 API Key（E.6，阶段二 MCP 前置）：每用户可发放/吊销自己的 Key，
    # 认证链在全局 API_KEY 未命中时解析出真实 user_id（owner 隔离与 JWT 一致）。
    # 关闭时认证链跳过该分支（零开销）、/auth/api-keys 端点 404。
    USER_API_KEYS_ENABLED: bool = False
    # 每用户有效（未吊销）Key 数量上限
    USER_API_KEYS_MAX_PER_USER: int = 5
    # /auth/api-keys 发放端点限流（次/分/IP），沿用自研滑动窗口；0 = 不限流
    AUTH_RATE_LIMIT_API_KEY_CREATE: int = 5
    # SEC-17：评估 API 配额（按 user_id 计数；0 = 不限）
    EVAL_RATE_LIMIT_PER_MINUTE: int = 10
    EVAL_DAILY_QUOTA: int = 200
    EVAL_BATCH_MAX_SAMPLES: int = 100
    # SEC-18：会话/文档批量删除单次 ID 上限（防超大批量请求拖垮 DB/后台任务）
    BATCH_DELETE_MAX_IDS: int = 200
    # SEC-14：应用文件日志保留天数（开发文件轮转）；生产 stdout 由平台保留策略控制
    LOG_RETENTION_DAYS: int = 30
    # 请求 trace / 审计日志的数据库保留期（天）与清扫间隔（秒）
    TRACE_RETENTION_DAYS: int = 30
    AUDIT_RETENTION_DAYS: int = 365
    RETENTION_SWEEP_INTERVAL_S: int = 86400

    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore", secrets_dir=SECRETS_DIR)

class CorsSettings(BaseSettings):
    """跨域配置。

    ALLOW_METHODS/ALLOW_HEADERS 不用 "*"：ALLOW_CREDENTIALS=true 时通配符
    不符合 CORS 规范（浏览器会拒绝），星号仅依赖中间件回退实现；显式清单
    覆盖前端实际使用的 Authorization / Content-Type / X-API-Key 等头。
    """

    # NoDecode：否则 pydantic-settings 会在**取值阶段**就对 List[str] 做 JSON 解码，
    # 逗号分隔直接抛 SettingsError，根本轮不到下面的 _split_csv 兜底。
    # 这是「.env.example 里写逗号、validator 却永远不被调用」的根因——
    # 全新 clone 起容器时 backend 直接退出（error parsing value for field "ALLOWED_ORIGINS"）。
    ALLOWED_ORIGINS: Annotated[List[str], NoDecode] = ["http://localhost:5173", "http://localhost:8080", "http://127.0.0.1:5173"]
    ALLOW_CREDENTIALS: bool = True
    ALLOW_METHODS: Annotated[List[str], NoDecode] = ["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"]
    ALLOW_HEADERS: Annotated[List[str], NoDecode] = [
        "Authorization",
        "Content-Type",
        "Accept",
        "X-Requested-With",
        "X-API-Key",
        "X-Admin-Key",
    ]

    @field_validator("ALLOWED_ORIGINS", "ALLOW_METHODS", "ALLOW_HEADERS", mode="before")
    @classmethod
    def _split_csv(cls, v):
        """兼容 JSON 数组与逗号分隔两种写法。

        常见的 .env 写法一直是 ``ALLOWED_ORIGINS=a,b``，但 pydantic-settings 对 List[str]
        默认按 JSON 解析取值，非 JSON 直接抛 SettingsError（字段类型标了 ``NoDecode``
        才轮到这里）。两种写法都收：以 ``[`` 开头先按 JSON 试，失败再按逗号切。
        """
        if isinstance(v, str):
            text = v.strip()
            if text.startswith("["):
                try:
                    parsed = json.loads(text)
                    if isinstance(parsed, list):
                        return [str(item).strip() for item in parsed]
                except json.JSONDecodeError:
                    pass
            return [item.strip() for item in text.split(",") if item.strip()]
        return v

    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore", secrets_dir=SECRETS_DIR)

class ModelSettings(BaseSettings):
    # 模型名一律由 .env 提供（无内置默认，A1 去硬编码），启动时经 /api/tags 校验存在性
    EMBEDDING_MODEL_NAME: Optional[str] = None
    # Embedding 向量维度，需与 EMBEDDING_MODEL_NAME 对应。bge-m3 为 1024，nomic-embed-text 为 768。
    EMBEDDING_DIMENSION: int = 1024
    OLLAMA_MODEL_NAME: Optional[str] = None
    # 深度思考关闭时使用的非思考专用模型（如 Qwen3-2507 指令版，从不生成思考块）。
    # 混合思考模型（如 qwen3:4b）无法通过提示词真正跳过思考；留空时回退主模型并绑定 reasoning=False。
    OLLAMA_DIRECT_MODEL_NAME: Optional[str] = None
    # 用于意图路由、标题生成、Query改写等轻量/结构化任务
    FAST_LLM_MODEL_NAME: Optional[str] = None
    # Ollama 服务地址，None 时使用 ollama 包默认行为
    OLLAMA_HOST: Optional[str] = None
    # 模型是否支持思考模式（qwen3、deepseek-r1 等思考类模型设 true；qwen2.5 等设 false）。
    # 设 false 时不向模型传递 think/reasoning 参数（否则触发 Ollama 400 错误）。
    OLLAMA_SUPPORTS_THINKING: bool = True
    # Ollama 上下文窗口（num_ctx）。RAG 单次请求 = 检索片段 + 历史对话 + 回答预留，
    # Ollama 默认约 4096 易截断检索内容；4GB 显存 + q8_0 KV cache 下 6144 为稳妥值。
    OLLAMA_NUM_CTX: int = 6144
    # P1 模型注册文件（Provider/Model/Route）；相对路径以 backend/ 为根。
    # 文件不存在时自动从上面的 OLLAMA_* 生成 legacy registry，行为不变。
    MODEL_REGISTRY_FILE: Optional[str] = None
    # 模型用量增量落库间隔（秒）；0 表示关闭周期落库（查询仍会叠加进程内增量）
    MODEL_USAGE_FLUSH_INTERVAL_S: float = 60.0
    
    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore", secrets_dir=SECRETS_DIR)

class ProcessingSettings(BaseSettings):
    CHUNK_SIZE: int = 512
    CHUNK_OVERLAP: int = 64
    TOP_K: int = 3

    # 单文件上传大小上限（MB）。服务端按实际接收字节数校验，不信任客户端声明。
    MAX_UPLOAD_SIZE_MB: int = 100

    # W6 #19：单文档解析后总字符数上限——loader 层（pypdf/unstructured）为全量
    # 加载，无法流式；超限直接拒绝处理，防止超大文档把内存打爆（API 层已有
    # 文件字节上限，此处在直接以本地路径调用 load_document 时兜底）
    MAX_DOCUMENT_CHARS: int = 2000000

    # 混合检索相关配置
    KB_ENABLE_HYBRID_SEARCH: bool = True
    KB_HYBRID_SEARCH_TOP_K: int = 20
    KB_HYBRID_RERANK_TOP_K: int = 5
    KB_RRF_K: int = 60
    # 融合后折叠同表行级块（2026-11-11）：同一 (文档, 表头) 只占 1 个重排名额。
    # 背景：生产 rerank_n = max(k, KB_HYBRID_RERANK_TOP_K) = 3 = 最终块数，重排只能排序
    # 不能换人，所以「谁进 3 个名额」由 RRF 顺序决定。不折叠时，「监控哪些指标、有哪些告警」
    # 的 3 个名额被同一张指标表的三行（0.970/0.969/0.968）占满，答案在另一张表里。
    # 默认关闭：离线 24 题上概览 0.556→0.598、细节持平、其余题目不变，收益约半道题，
    # 证据不足以直接改线上默认行为；用 KB_TABLE_FOLD_ENABLED=true 可开启验证。
    KB_TABLE_FOLD_ENABLED: bool = False
    # 邻块回填（2026-11-12）：给入选的块补上同文档 chunk_index ± 1。
    # 离线 24 题（606 块、窗口 3）：单独用概览 0.556→0.597 / 细节 0.792→0.833；
    # 与折叠同开 0.681（+12.5pp）。对「同表占满窗口」那类题单独用完全无效
    # （邻块还是同一张表的行），必须配合折叠。
    # 默认关闭：噪声代价没有被验证过——覆盖率只回答「该有的有没有」，
    # 不回答「多塞进来的有没有害」。用 KB_NEIGHBOR_EXPAND_ENABLED=true 开启。
    KB_NEIGHBOR_EXPAND_ENABLED: bool = False
    # 回填的总字符预算（含原地块）。1200 = 性价比拐点（0.639，多 350 字符），
    # 2000 = 收益拐点（0.681，多 968 字符）；无预算会到 2028 字符且收益不再涨。
    KB_NEIGHBOR_EXPAND_BUDGET_CHARS: int = 2000
    # 整节回填（2026-11-24）：把入选块所属**二级小节**的其余块一并带上。
    #
    # 为什么 ±1 不够：`chunk_index ± 1` 只补物理相邻块，而「小节被切成 6 块、最相关
    # 的那块排在第 12 名」这种情况，±1 补不到。实测（backup-restore.md，问「数据库备份
    # 怎么恢复？恢复后要确认什么？」）：§4.2「恢复后必做」是 chunk 28，重排分 0.064、
    # 排名第 12（候选池 20 条），TOP_K 从 3 提到 5 也进不来；而它正是「恢复后要确认
    # 什么」的唯一答案。原因是 bge-reranker-base 偏字面重叠：chunk 28 是四条命令清单，
    # 不含「数据库/备份/恢复」这些字面词，于是被一个含「PG 恢复」表头的演练记录碎片
    # （0.746）压过。整节回填绕开重排判断，直接按文档结构补齐。
    # 取数方式：`heading_path like "<父级前缀> > %"`（同文档内），不走向量召回。
    KB_SECTION_EXPAND_ENABLED: bool = False
    # 整节回填的字符预算（含原地块与邻块）。取值依据（2026-11-24 实测）：
    # 原地块 6 块 1780 字符；§4「恢复」要补的 4.2/4.3 排在 §5、§7.3 的相邻块之后，
    # 4000 时仍被 §7.3 的表格行抢走（§4.2 进不来），5000 才能容下完整的 §4。
    KB_SECTION_EXPAND_BUDGET_CHARS: int = 5000
    # 一次最多回填多少个小节（原地块可能分属多个文档/小节）。
    KB_SECTION_EXPAND_MAX_SECTIONS: int = 5
    # 单个小节最多取多少块（含原地块，按节内距离升序保留）。0 = 不限。
    #
    # `MAX_SECTIONS` 管「补几个小节」，管不住单个巨节：实测有题命中 43 块 / 8524 字符的
    # 小节，5 个小节的上限形同虚设，预算被一个节吃光。这个开关按节内量纲截断，
    # 保留离原地块最近的块（原地块本身始终在前，不会被截掉）。
    # 默认 0：还没有 A/B 证据说明截到几块合适，先保留开关，不动线上行为。
    KB_SECTION_EXPAND_MAX_BLOCKS_PER_SECTION: int = 0
    # 只补离原地块 `chunk_index` 差不超过该值的块：同一 H2 下相距很远的块
    # 往往是另一张表/另一个子主题（实测 7.3 演练记录里相距 40 块的两段表格）。
    KB_SECTION_EXPAND_MAX_DISTANCE: int = 12
    # 高分跳过：**原始入选块**的最高重排分达到该值时不回填整节。
    #
    # 依据（2026-11-24 两条实测）：重排把答案找准时（「前后端监听哪个端口」首块 0.972），
    # 整节回填把 5 块涨到 24 块 / 4817 字符，答案并未变好；而重排没找准时
    # （备份恢复题首块 0.746，那个 0.746 还是「演练记录表头」空壳），回填才是必需的。
    # 取 0.9 的依据是 bge-reranker-base 的打分分布：强相关档在 0.9 以上，
    # 0.7~0.9 这一段既有真答案也有字面重叠的空壳，不能作为「重排已找准」的证据。
    # 注意这不是「按问题类型猜」，只看分数——意图路由判错也不会误伤。
    KB_SECTION_EXPAND_SKIP_SCORE: float | None = 0.9
    # 小节分数下限：只补父块分数 ≥ 该值的整节。
    #
    # 依据（2026-11-24 重灌后实测）：同一题同时命中 §4（0.5，正文）与 §5（0.338，回滚），
    # 两个小节都铺开后 16 块里 9 块来自 §5，答案从 7 步缩成 3 行；只补 §4 则 7 步 + 4 项确认。
    # 0.4 的取值落在「0.338 的沾边小节」与「0.5 的正文小节」之间；与 SKIP_SCORE 是两条
    # 独立判据（那个管「整体够不够好」，这个管「这一节值不值得铺」）。
    # None 表示不筛。
    KB_SECTION_EXPAND_MIN_SECTION_SCORE: float | None = 0.4
    # 子节标题闸门：逐节算「未命中子节标题」与问题子句的最高相似度，减去「已命中
    # 子节标题」的最高相似度；差值 < 该值的节不铺。
    #
    # 为什么需要（2026-11-25 实测，5 题 × 3 轮）：两题的小节几何完全一致
    # （命中块都在 4.1、该节 6 块、命中覆盖率 3/6），一个该铺一个不该铺——
    # 「备份怎么恢复？恢复后要确认什么？」0.25→0.92（答案在未命中的 4.2），
    # 「恢复第一步做什么？备份文件怎么导入？」1.00→0.67（答案全在已命中的 4.1）。
    # 分数、块数、节内覆盖率都分不开；只有「未命中子节的标题是否比已命中的更贴问题」
    # 能分开：前者 +0.247，后者 +0.053。
    #
    # 0.15 落在实测的 0.053（不该铺的最大值）与 0.247（该铺的最小值）之间。
    # 代价与边界：需要一次额外 embedding（批量，~50ms）；无法识别「检索整体失败」
    # 那类（未命中子节与问题都不贴，差值仍为负），这类题会漏掉。
    # None 表示不启用本闸门（退回只看 MIN_SECTION_SCORE 的旧行为）。
    KB_SECTION_EXPAND_TITLE_GAP: float | None = None
    # 知识库答案的采样温度。None = 不传给模型、用它自己的默认值
    # （langchain_ollama 默认 0.8），仅保留给确实需要多样性的场景。
    #
    # 为什么默认 0.1：0.8 让「同一个问题问两次」给出不同答案（条目数、数字都会变），
    # 用户可感；同时使生成侧的改动无法判定。2026-11-14 用池化口径复核（事实点池化，
    # 概览 30 点、细节 18 点，1 点 = 3.3pp）：
    #   T=0.8 四轮：概览 8 / 13 / 9 / 8（均值 9.5），细节 10 / 12 / 9 / 10
    #   T=0.1 四轮：概览 11 / 11 / 9 / 10（均值 10.25），细节 9 / 9 / 10 / 11
    # 0.1 把概览的波动从 8~13（5 点 = 16.7pp）收到 9~11（2 点 = 6.7pp），均值还略高。
    # **但没有做到逐位可复现**：同配置两轮仍可能差 1 点（3.3pp）。要完全复现得同时固定
    # seed（目前未做）。所以判定实验时，差异小于 2 点仍不能下结论。
    # 生产设置（折叠/回填均关）下同温度对照：0.8 是 8.33/30、9.67/18、答案均值 364 字符，
    # 0.1 是 9/30、11/18、答案均值 308 字符——低温答案更短、覆盖率反而更高，不是靠话多。
    # 那轮 13/30 的 0.8 样本（折叠+回填开，仅 1 个样本）曾像「多样性有益」，但它 438 字符、
    # 比同配置 0.1 的 424 还长却只多 2 点，且是 4 轮里的上沿，不足以支撑保留 0.8。
    KB_ANSWER_TEMPERATURE: Optional[float] = 0.1
    KB_RERANK_MIN_SCORE: float = 0.0  # 重排序最低置信度，低于此值的结果将被过滤
    # 是否启用知识库重排序（C1）：关闭或未配置模型时按 RRF 分数直接截断，不加载 reranker
    KB_RERANK_ENABLED: bool = True
    # 知识库重排序模型及加载方式：sentence_transformers | ollama
    # 留空/None 时自动关闭 rerank（按 RRF 截断），不隐式拉取用户未声明的模型
    KB_RERANK_MODEL: Optional[str] = None
    KB_RERANK_PROVIDER: str = "ollama"
    # CrossEncoder 打分输入的最大 token 数（kb_retrieval 优化）：未设时用模型默认
    # 512 满前向；设小（如 256）可近似减半 CPU 前向耗时，长块尾部不参与相关性打分
    KB_RERANK_MAX_LENGTH: Optional[int] = None
    # 重排分数接近时「表格类块」优先（2026-11-30）。
    #
    # 结构信号从正文实时识别（table_row / table_block / text），不依赖 Milvus schema：
    # 生产集合没有 is_table_row 字段，改 schema 要全量重灌。同一张表的多行共享
    # table_key=(document_id, 表头)，供折叠与trace诊断复用。
    #
    # 排序规则：按 rerank_score 降序；**相邻分差 ≤ ε 的连续段内**表格类优先，
    # 段外完全不动（ε=0 关闭）。不做「表格统一加分」——结构不是相关性证据。
    #
    # 2026-11-30 实测（833 chunks / BM25 池 20 / bge-reranker-base）：
    # - 25 题里 top1 是表格仅 3 题；top1 文本但池内有表格 22 题，其中 gap≤0.02 只有 3 题；
    # - 24 题 top3 事实点覆盖率：基线 0.451/0.792，ε=0.01/0.02/0.05 均不变；
    # - **它救不了端口题**：端口表行 0.031、启动强校验段落 0.917，gap 0.84。
    #   那是重排对表格行的分数塌陷（同一表格行在子查询「Milvus 端口」下是 0.981），
    #   不是排序边界问题，需要在打分层（子查询感知/结构化打分）解决。
    KB_RERANK_TABLE_TIE_EPS: float = 0.02

    @field_validator("KB_RERANK_MAX_LENGTH", mode="before")
    @classmethod
    def _empty_rerank_max_length_to_none(cls, v):
        # .env 中该键留空（空串）时按未配置处理：Optional[int] 不接受空串，
        # 不容错会导致按 .env.example 空值模板配置后启动即校验失败
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        return v
    # rerank 分数相关性阈值（C8）：所有检索结果分数均低于此值时判定"无高度相关内容"
    KB_RELEVANCE_SCORE_THRESHOLD: float = 0.3

    # 多查询并行检索（P2-2）：QueryRewriter 改写出多个查询并行召回，跨查询 RRF 融合，
    # 单次 rerank 仍用原始问题。默认关闭。
    # 2026-11-27 复测：检索层（手写子查询，top-3 事实命中）20/30 → 23/30；端到端 8 道复合题
    # 0.642 → 0.694（会话/BM25 题 0.00 → 0.78，代价是端口/版本题 −0.17）。样本仍小，未改默认。
    # 注意两条坑：① 必须走 QueryRewriter.rewrite_for_kb（rewrite() 会命中联网搜索的
    # 「A 评测 / A vs B / … 教程」规则，且规则命中后 LLM 根本不执行）；
    # ② query_rewrite 换 7B 已复测无收益：改写后缀 8/24 → 5/24，但 8 题上下文（块数+字符）
    # 与 3B 完全相同、覆盖 0.611 → 0.580 属同上下文噪声，而改写耗时 1.0s → 3.6s 压在首字延迟上。
    # 故保持 3B；改写质量被跨查询 RRF 融合抹平，要提收益应给子查询留保底配额（deployment §7.16.1）。
    KB_MULTI_QUERY_ENABLED: bool = False
    # 多查询时每个 query 每路（dense/sparse）的召回数；单查询路径仍用 KB_HYBRID_SEARCH_TOP_K
    KB_MULTI_QUERY_CHANNEL_TOP_K: int = 10
    # 子查询保底配额：RRF 融合后，先给每条子查询留 N 个候选名额（0=关闭）。
    # 背景：融合后统一截断到 rerank_n，原问题的高分块会挤掉子查询召回的块，
    # 「一张表答完」的题因此退步（deployment §7.16）。
    # 2026-11-27 A/B：保底若**抢占**窗口（8 题、rerank_n=5、3 条子查询），窗口 3/5 被低分块占住，
    # 首块分跌破门禁 0.3 → 答案变「未找到」，覆盖 0.670 → 0.156/0.174（两次复现）；
    # 改为占**额外**名额后 0.708/0.656（自身波动 0.052），与基线等价。
    # 故默认 0：机制成立（会话/BM25 题稳定 0.56→0.78），但收益被改写随机性吃掉，
    # 要先用 temperature=0 或缓存把改写固定下来。详见 deployment §7.16.2。
    KB_MULTI_QUERY_PER_QUERY_QUOTA: int = 0
    # 子查询感知重排（2026-11-30）：多查询路径下，每个候选分别与每条子查询打分取 **max**。
    #
    # 为什么需要：bge-reranker-base 对长复合问句里的表格行会分数塌陷。端口题实测
    # （833 chunks / bge-reranker-base / BM25 池 20）：
    # - 原始长问句：端口表行 0.031、启动强校验段落 0.9165（gap 0.84，排序层无解）；
    # - `Milvus 端口` 子查询：同一表行 0.981；
    # - 子查询取 max 后 top3 = Milvus 表行 0.981 / PostgreSQL 表行 0.977 / Redis 表行 0.940，
    #   启动强校验降到第 4（0.939）——三个事实点全部进入窗口。
    #
    # 代价：打分 pair 数 × 子查询数（rerank_n=5、3 条子查询 = 15 对），只影响多查询路径。
    # 默认关闭：多查询本身默认关闭（KB_MULTI_QUERY_ENABLED=false），要开需先做 20 题
    # 全量复测与答级评测；离线证据见 docs/benchmarks/rerank-table-bias-2026-11-30.md。
    KB_MULTI_QUERY_RERANK_MAX_SUBQUERY: bool = False

    # E-1 W2 entity/topic 退主池：主检索默认排除的 source_kind 集合（逗号分隔）。
    # 现状 "wiki_syn"（仅排除综合页，entity/topic 编译页仍与 raw 同池竞争）；
    # 退池 "wiki,wiki_syn"（编译页全退主池，仅经 wiki_lookup 导航触达）。
    # 依据 wiki_multihop 离线 A/B：raw-only recall@5=0.938 ＞ raw+wiki 0.812（hit/mrr 持平）
    # ——编译页混入主池稀释跨文档召回，故取退池为默认（见 docs/design/e1-navigable-lookup-gap.md §6）。
    KB_RETRIEVAL_EXCLUDE_SOURCE_KINDS: str = "wiki,wiki_syn"

    # 上下文构建相关配置
    CONTEXT_TOKEN_BUDGET: int = 4000
    CONTEXT_COMPRESSION_ENABLED: bool = False
    # 指代消解 LLM 兜底开关（C3）：false 时仅做规则前置（问题不含指代词零 LLM 调用），
    # 历史上下文仍随提示词携带；true 时含指代词的问题走 LLM 消解
    CONTEXT_RESOLVE_USE_LLM: bool = False

    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore", secrets_dir=SECRETS_DIR)

class TitleGenerationSettings(BaseSettings):
    TITLE_GENERATION_ENABLED: bool = True
    TITLE_MAX_LENGTH: int = 30
    TITLE_FALLBACK_LENGTH: int = 30
    # 覆盖默认模型（None 则使用 settings.model.FAST_LLM_MODEL_NAME）
    TITLE_GENERATION_MODEL: Optional[str] = None
    
    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore", secrets_dir=SECRETS_DIR)

class IntentRouterSettings(BaseSettings):
    """意图路由配置。"""

    # 是否启用 LLM 语义路由层
    INTENT_ROUTER_USE_LLM: bool = True
    # LLM 路由超时时间（秒），超时自动降级到规则路由。
    # 演进：3.0 → 5.0（C6，为冷启动留余量）→ 15.0（2026-11-23，实测值定的）。
    # 为什么是 15 而不是 5：本地 LM Studio 上 3B 冷加载实测 3.9~6.4s（机器空闲
    # 3.9s；7B 同时驻留、内存吃紧时 5.9~6.4s）——5s 这条线正好跨在冷加载时间上，
    # 于是"冷启动的第一个请求有时降级、有时不降级"，降级后静默绕过检索，
    # 只在日志里留一行 WARNING，用户只看到"回答没有引用来源"。间歇性故障最难查。
    # 为什么不是更大（如 60）：超时是"白等"的上限——2026-10 曾有 60s 版本，
    # 首字延迟被拖到 105s。15s 覆盖冷加载上限（~6.4s）+ 一次慢推理（~4s），
    # 留在人类还能等的区间内。
    INTENT_ROUTER_LLM_TIMEOUT: float = 15.0
    # 最低置信度阈值，低于此值走 DIRECT_LLM
    INTENT_ROUTER_CONFIDENCE_THRESHOLD: float = 0.4
    # 两意图最高分差小于此值时触发澄清
    INTENT_ROUTER_AMBIGUITY_GAP: float = 0.15
    # 覆盖默认模型（None 则使用 settings.model.FAST_LLM_MODEL_NAME）
    INTENT_ROUTER_LLM_MODEL: Optional[str] = None
    # LLM 路由参考的最大历史轮数
    INTENT_ROUTER_MAX_HISTORY_TURNS: int = 5
    # 是否启用规则冲突检测，冲突时转 LLM 裁决
    INTENT_ROUTER_RULE_CONFLICT_DETECTION: bool = True
    # 工具推荐时所需实体的最低完整度（0~1），低于此值从 suggested_tools 中移除
    INTENT_ROUTER_TOOL_ENTITY_THRESHOLD: float = 0.5
    # 是否启用 Embedding 意图分类层
    INTENT_ROUTER_USE_EMBEDDING: bool = True
    # Embedding 意图分类相似度阈值，低于此值退化为 LLM 路由
    INTENT_ROUTER_EMBEDDING_THRESHOLD: float = 0.55
    # Embedding 分类歧义阈值，最高与次高分差小于此值触发澄清
    INTENT_ROUTER_EMBEDDING_AMBIGUITY_GAP: float = 0.08

    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore", secrets_dir=SECRETS_DIR)

class EvaluationSettings(BaseSettings):
    """检索与生成评估配置。"""

    # 是否启用 RAG 链路自动评估
    EVALUATION_ENABLED: bool = True
    # 检索评估 embedding 相似度阈值
    EVALUATION_RETRIEVAL_SIMILARITY_THRESHOLD: float = 0.6
    # 生成评估使用的任务角色（覆盖默认 fast 模型）
    EVALUATION_JUDGE_MODEL: Optional[str] = None
    # 自动评估时 faithfulness 低分阈值
    EVALUATION_FAITHFULNESS_LOW: float = 0.4
    # 自动评估时 relevance 低分阈值
    EVALUATION_RELEVANCE_LOW: float = 0.4

    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore", secrets_dir=SECRETS_DIR)


class OcrSettings(BaseSettings):
    """OCR 深度解析配置（P0-2b：扫描版 PDF 走 OCR 分流管线）。

    两个后端均为可选依赖（uv group: ocr-mineru / ocr-paddle），懒导入；
    未安装或解析失败时由 load_document 回退内置 PyPDF 解析，不阻断上传。
    """

    # 是否启用扫描版 PDF 的 OCR 深度解析；关闭即整体回退旧解析管线（回退开关）
    DEEP_PARSING_ENABLED: bool = True
    # OCR 后端：auto（按已安装后端自动选择）| mineru | paddle
    OCR_BACKEND: str = "auto"
    # 推理设备：auto | cpu | cuda（paddle 后端将 cuda 映射为 gpu:0）
    OCR_DEVICE: str = "auto"
    # 扫描版判定阈值：平均每页可抽取字符数低于该值视为扫描版
    OCR_SCANNED_CHAR_THRESHOLD: int = 10
    # 扫描版判定采样的最大页数（大文件只读前 N 页）
    OCR_DETECT_MAX_PAGES: int = 20
    # mineru 子进程超时（秒）；paddle 为进程内调用，不受此项控制
    MINERU_TIMEOUT_SECONDS: int = 600
    # 模型下载源：modelscope | huggingface（离线部署先跑 scripts/download_ocr_models.py 预热缓存）
    MINERU_MODEL_SOURCE: str = "modelscope"
    PADDLE_MODEL_SOURCE: str = "modelscope"

    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore", secrets_dir=SECRETS_DIR)


class SearchSettings(BaseSettings):
    SEARCH_PROVIDER: str = "tavily"   # searxng | tavily；SearXNG 已弃用，默认 tavily
    SEARCH_API_KEY: Optional[str] = None
    SEARCH_MAX_RESULTS: int = 10
    # SearXNG 已弃用；字段仍保留仅供 _search_searxng 分支向后兼容（默认 tavily 不触达）
    SEARXNG_BASE_URL: Optional[str] = None
    SEARXNG_TIMEOUT: int = 10
    SEARCH_FETCH_TIMEOUT: int = 10
    # SEC-9：网页抓取响应上限与内容类型白名单，防大响应/二进制内容拖垮服务
    SEARCH_FETCH_MAX_BYTES: int = 2_000_000
    SEARCH_FETCH_MAX_REDIRECTS: int = 5
    SEARCH_FETCH_ALLOWED_CONTENT_TYPES: str = "text/html,text/plain,application/xhtml+xml"
    SEARCH_MAX_FETCH: int = 5
    SEARCH_MIN_CONTENT_LENGTH: int = 100
    SEARCH_ENABLE_MULTI_QUERY: bool = True
    SEARCH_NUM_QUERIES: int = 3
    SEARCH_ENABLE_RERANK: bool = True
    # 留空/None 时自动关闭搜索结果重排（按原文顺序截断），不隐式拉取用户未声明的模型
    SEARCH_RERANK_MODEL: Optional[str] = None
    SEARCH_RERANK_PROVIDER: str = "ollama"  # sentence_transformers | ollama
    SEARCH_RERANK_TOP_K: int = 5
    # 注入 LLM 上下文的最终搜索结果条数（与 SEARCH_MAX_RESULTS 区分：
    # 后者是向搜索引擎请求的条数，前者是经重排后实际喂给模型的条数）
    SEARCH_CONTEXT_RESULTS: int = 5
    SEARCH_CACHE_TTL: int = 3600
    SEARCH_CONTENT_CACHE_TTL: int = 86400

    # Phase 3：Function Calling / ReAct Agent
    SEARCH_ENABLE_FUNCTION_CALLING: bool = True
    SEARCH_ENABLE_REACT: bool = False
    SEARCH_REACT_MAX_STEPS: int = 3
    SEARCH_AGENT_FALLBACK_TO_PHASE2: bool = True
    # 原生 function calling（Ollama tools API）；模型不支持/未返回 tool_calls 时
    # 自动回退 prompt 约定 JSON 模式
    SEARCH_AGENT_NATIVE_FC: bool = True

    # Agent 演进（P2 有界循环，默认关闭灰度开启）
    # W6 灰度转正（2026-09-29）：A/B live 验收 PASS（agent-ab-evaluation §7.1，
    # hit/mrr/recall=1.0）+ 生产实跑无回归，默认改开（有界循环自带降级链：
    # 空输出/污染 → Phase 2 搜索 → LLM 直答）
    AGENT_ORCHESTRATOR_ENABLED: bool = True
    AGENT_TIME_BUDGET_MS: int = 30000          # 循环时间预算（毫秒）
    AGENT_OBS_MAX_CHARS: int = 2000            # 单工具观察截断字符数
    AGENT_TOOLS_ENABLED: str = "web_search,fetch_webpage,kb_search,wiki_lookup,calculator"
    # SEC-5：fetch_webpage 默认关闭（深度抓取是主要外泄通道；需要时显式开启）
    AGENT_WEB_FETCH_ENABLED: bool = False

    # L2 分层规划（默认关闭灰度开启）：循环首步产 ≤3 步提纲并注入后续 DECIDE。
    # 仅 AGENT_RESEARCH/复杂 web 判定才启用，保 P95 不劣化（见 docs/design/agent-evolution.md §11.5）。
    AGENT_PLAN_ENABLED: bool = False

    # L1-a 跨请求记忆（默认关闭灰度开启）：
    # 复用主 Milvus collection，source_kind="memory" + document_id="memory:{session_id}" 精确隔离会话，
    # 零 schema 变更（见 docs/design/agent-evolution.md §11.2）
    AGENT_MEMORY_ENABLED: bool = False
    AGENT_MEMORY_TOP_K: int = 3            # 每次会话注入的最近记忆条数
    AGENT_MEMORY_COLLECTION: str = ""      # 预留：为空则复用主 collection（当前实现）

    # AM-1 Agent 轨迹级评测（默认关闭灰度）：仅控制「轨迹判分是否参与 A/B compare 判定门」，
    # 不影响回答链路；判分走 fast llm（守 4B 红线）。设计见 docs/design/agent-eval-trace.md
    AGENT_TRAJ_EVAL_ENABLED: bool = False
    # 轨迹判分通过门：四维均值 ≥ 该值记 pass
    AGENT_TRAJ_EVAL_PASS_THRESHOLD: float = 0.7

    # 引用补全
    CITATION_MATCH_THRESHOLD: float = 0.65       # embedding 相似度阈值
    CITATION_ENABLE_EMBEDDING: bool = True        # 是否用 embedding 匹配（False 退化为关键词）

    # 答案校验
    ANSWER_VERIFIER_LLM_THRESHOLD: int = 200      # 答案字数超过此值才触发 LLM 复核
    ANSWER_CONFIDENCE_WARNING: float = 0.7        # 正常阈值
    ANSWER_CONFIDENCE_LOW: float = 0.4            # 低置信度阈值

    # Query 改写
    QUERY_REWRITE_MODEL: Optional[str] = None     # None 则使用 settings.model.FAST_LLM_MODEL_NAME
    QUERY_REWRITE_MAX_QUERIES: int = 4            # 改写后最多保留的 query 数
    QUERY_REWRITE_CONTEXT_TURNS: int = 3          # 上下文补全回溯轮数
    # 改写采样温度。0 = 同一问题永远拆出同一组子查询：
    # 2026-11-27 实测同一配置跑两遍、单题覆盖率差到 0.33，就是改写抖动被下游放大的结果
    # （deployment §7.16.2）。改写是「把问题拆成子问题」，不是创作，不需要多样性。
    QUERY_REWRITE_TEMPERATURE: float = 0.0
    # 进程内缓存「问题 → 子查询」：同一问题在缓存有效期内不再调用 LLM。
    # 除了省一次推理，更要紧的是让多轮/重复提问拿到同一组子查询（配额、回填等下游
    # 逻辑才可比）。缓存键含改写条数，改配置不会串味；进程重启即失效。
    QUERY_REWRITE_CACHE_ENABLED: bool = True

    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore", secrets_dir=SECRETS_DIR)

class DecisionSettings(BaseSettings):
    """问答决策与策略投票配置。"""

    # 用户显式勾选知识库时是否仍走多策略投票（C5）。
    # false：直接检索知识库（回答模板已保证结合模型自身知识），跳过投票以降低首字延迟。
    DECISION_VOTE_WHEN_KB_SELECTED: bool = False
    # 语义相似度策略开关（C8）：默认关闭——该策略依赖 sentence-transformers MiniLM，
    # 离线环境加载失败时会永久弃权，关闭后投票权重自然归一到其余策略
    STRATEGY_SEMANTIC_ENABLED: bool = False
    # 策略投票 LLM 调用超时（秒，C4）：超时按弃权处理（低置信度），不阻塞决策
    STRATEGY_LLM_TIMEOUT: float = 5.0
    # LEARN W-A：启动时/学习后从 strategy_configs 回载持久化权重与决策阈值
    # （灰度默认关；开启后学到的权重才会作用于在线决策）
    LEARNING_WEIGHT_RELOAD_ENABLED: bool = False
    # LEARN W-B：KB 勾选短路路径后台补采各策略结果（默认关）。
    # KB 勾选时决策短路、strategy_results 恒空 → 学习无输入；开启后补采使样本可用。
    LEARNING_SAMPLE_COLLECT_BG_ENABLED: bool = False

    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore", secrets_dir=SECRETS_DIR)


class SemanticCacheSettings(BaseSettings):
    """语义缓存配置（P1-3）。仅纯知识库问答参与读写，Redis 不可用时 fail-open。"""

    # 总开关（false 时查找/写入全部跳过）
    SEMANTIC_CACHE_ENABLED: bool = True
    # 语义命中相似度阈值（bge-m3 余弦）
    SEMANTIC_CACHE_SIMILARITY_THRESHOLD: float = 0.92
    # 条目过期时间（小时），读取时惰性过滤
    SEMANTIC_CACHE_TTL_HOURS: int = 24
    # 单缓存范围（user + kb 范围）条目上限，超限删最旧
    SEMANTIC_CACHE_MAX_ENTRIES: int = 200
    # 命中回放切片长度（字符）
    SEMANTIC_CACHE_REPLAY_CHUNK_CHARS: int = 120

    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore", secrets_dir=SECRETS_DIR)


class ChatRunSettings(BaseSettings):
    """流式运行注册表（AGT-1：会话可恢复 + 可取消）。

    生成与 HTTP 连接解耦：连接断开不再取消生成，事件进缓冲，
    客户端凭 run_id + 序号重连续传。所有缓冲都在进程内（单 worker 部署），
    进程重启即丢——需要跨重启恢复要等 AM-4 持久执行。
    """

    # 总开关：false 时退化为「连接即生命周期」的旧行为
    CHAT_RUN_ENABLED: bool = True
    # 终态后保留可重连窗口（秒）。小于客户端重试间隔会让「刚答完刷新」拿不到
    CHAT_RUN_RETENTION_SECONDS: int = 300
    # 运行中空闲超时（秒）：长时间无新事件视为卡死，回收并取消
    CHAT_RUN_IDLE_TIMEOUT_SECONDS: int = 900
    # 单用户并发运行上限：超限返回 429，避免一个人打满 LLM
    CHAT_RUN_MAX_PER_USER: int = 5
    # 单 run 事件缓冲上限（帧数）：超出丢弃最旧并记录 dropped，
    # 重连方若游标早于最旧帧会被告知从头读取（resume_gap）
    CHAT_RUN_MAX_FRAMES: int = 4000
    # 重连时的心跳间隔（秒）：注释帧保活，防代理空闲超时掐断
    CHAT_RUN_HEARTBEAT_SECONDS: int = 15

    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore", secrets_dir=SECRETS_DIR)


class GuardrailSettings(BaseSettings):
    """Agent 输入/输出/工具护栏与 HITL 审批（AM-2，见 docs/design/agent-guardrails-hitl.md）。

    全部判定走确定性规则（零额外 LLM 调用）；审批模式默认 off，名单为空时不触发。
    """

    # 总开关：关闭后三处护栏全部旁路（保留代码路径，便于线上快速回退）
    GUARDRAIL_ENABLED: bool = True
    # 输入护栏：注入/越权特征、超长、控制字符 → 拒答
    GUARDRAIL_INPUT_ENABLED: bool = True
    # 输出护栏：凭证/系统提示泄漏 → 脱敏
    GUARDRAIL_OUTPUT_ENABLED: bool = True
    # 工具护栏：参数长度/URL/路径穿越 → 拒绝执行
    GUARDRAIL_TOOL_ENABLED: bool = True
    # SEC-19：URL 参数域名解析校验（DNS fail-closed，防解析到内网/解析失败放行）
    GUARDRAIL_TOOL_DNS_CHECK_ENABLED: bool = True
    # 输入长度上限（字符）
    GUARDRAIL_INPUT_MAX_CHARS: int = 4000
    # 工具护栏：参数 JSON 长度上限（字符）
    GUARDRAIL_TOOL_MAX_ARG_CHARS: int = 4000
    # SEC-5：工具出站域名策略（逗号分隔；allowlist 为空 = 允许任意公网域名）
    GUARDRAIL_TOOL_DOMAIN_ALLOWLIST: str = ""
    GUARDRAIL_TOOL_DOMAIN_DENYLIST: str = ""
    # URL 总长度 / 单个查询参数值长度 / 文本型参数长度上限（防把 KB 片段拼进外链）
    GUARDRAIL_TOOL_URL_MAX_CHARS: int = 2000
    GUARDRAIL_TOOL_URL_MAX_TEXT_CHARS: int = 300
    GUARDRAIL_TOOL_ARG_MAX_TEXT_CHARS: int = 1000
    # HITL：off=不检查 | reject=高危工具直接拒绝 | wait=SSE 内等待人工批准
    AGENT_APPROVAL_MODE: str = "off"
    # 强制审批的工具名单（逗号分隔；risk_level=write 的工具自动纳入）
    # SEC-5：fetch_webpage 默认纳入；审批模式仍由 AGENT_APPROVAL_MODE 决定
    AGENT_APPROVAL_TOOLS: str = "fetch_webpage"
    # wait 模式等待审批的超时（秒），超时按拒绝处理
    AGENT_APPROVAL_TIMEOUT_S: int = 60

    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore", secrets_dir=SECRETS_DIR)


class WikiCompileSettings(BaseSettings):
    """LLM-Wiki 编译层配置（P2 前置编译增强，Phase 1）。默认全关，零风险合入。"""

    # 总开关（false 时文档摄入管线跳过编译阶段）
    WIKI_COMPILE_ENABLED: bool = False
    # 编译模型名，空 = 复用主模型（OLLAMA_MODEL_NAME）
    WIKI_COMPILE_MODEL: str = ""
    # 单文档触发的页面更新数上限（控 token 成本）
    WIKI_COMPILE_MAX_PAGES_PER_DOC: int = 10
    # 单文档编译总超时（秒），超时仅放弃编译，不阻断上传
    WIKI_COMPILE_TIMEOUT_SECONDS: int = 300
    # WiCER 式诊断探针（事实保留率自检，仅日志，不影响编译产物）
    WIKI_DIAGNOSTIC_PROBES: bool = False
    # P4 迭代精炼轮数（0 = 关闭）：弱页（事实保留率 < 0.9）按缺失事实重生成，
    # 开启时探针自动启用
    WIKI_COMPILE_REFINEMENT_ITERATIONS: int = 0
    # P3 KB 推荐覆盖先验权重：final = chunk_avg×(1−w) + index_sim×w（0 = 关闭）
    WIKI_ROUTE_PRIOR_WEIGHT: float = 0.3
    # P3 交叉链接检索扩展（rerank 后按 wiki 页 links 追加目标页分块）。
    # 默认 false：2026-09-23 多跳 A/B D 臂证伪（recall 0.562 < 基线 0.938，
    # 且互链正文稀释 BM25 使 B/C 臂同步退化），证据见
    # docs/design/wiki-navigable-workspace.md §10；机制保留可配置启用
    WIKI_LINK_EXPANSION: bool = False
    # E-1 图边元数据化（L1，灰度默认关）：编译期按「其他页标题出现在本页正文」
    # 生成 links（JSONB）图边，**不改正文**（红线：互链严禁内联正文），供
    # navigator 的 Related 逐页导航；与查询期 WIKI_LINK_EXPANSION 解耦。
    # 设计见 docs/design/wiki-link-metadata-edges.md。
    WIKI_LINK_METADATA_ENABLED: bool = False
    # P5 编译去抖（秒）：>0 时上传管线不再立即编译，由调度器合并窗口内文档一次编译
    WIKI_COMPILE_DEBOUNCE_SECONDS: int = 20
    # P5 Redis 分布式锁（多副本/多 worker 部署时开启；false 仅进程内锁）
    WIKI_DISTRIBUTED_LOCK: bool = False
    # P5 源文档删除后级联重写（从剩余来源重推导受影响页面；false 仅剪源）
    WIKI_CASCADE_REWRITE: bool = False
    # P5 编译期 LLM 矛盾抽查（仅诊断：warning 日志 + 指标，不改页面内容）；观察期默认开启
    WIKI_CONTRADICTION_CHECK: bool = True
    # P5 级联重写材料上限（字符）：重写为低频操作，独立于编译的 8000 上限放宽
    WIKI_REWRITE_MATERIAL_CHARS: int = 16000
    # 阶段一 D1 导航式 wiki_lookup：按页取读时的正文截断上限（字符）
    WIKI_NAV_PAGE_MAX_CHARS: int = 4000
    # E-1 W1 索引页优先入口（灰度默认关）：wiki_lookup 入口检索先返回索引页（目录，
    # 经 PG/MinIO 直读——索引页不进向量库），供 Agent 按目录选页导航；属工具内部
    # 导航，不混入主检索，无需 A/B 即可灰度开启（A/B 用于 E1V 多跳验收）。
    WIKI_NAV_INDEX_FIRST_ENABLED: bool = False
    # 阶段一 D3 答案回流（synthesis 页）：灰度开关，默认关
    WIKI_SYNTHESIS_ENABLED: bool = False
    # 回流最短答案长度（字符）：过短答案不值得合成
    WIKI_SYNTHESIS_MIN_ANSWER_CHARS: int = 200
    # 阶段一 D4 lint 周期调度（小时；0 = 关闭，仅保留手动 GET /api/wiki/lint）
    WIKI_LINT_INTERVAL_HOURS: int = 24

    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore", secrets_dir=SECRETS_DIR)

class ExperimentSettings(BaseSettings):
    """A/B 实验接入问答链路配置（LEARN W-C）。默认全关，零行为变更。"""

    # 总开关（false 时 chat 路径不查实验、不分流）
    AB_EXPERIMENT_CHAT_ENABLED: bool = False
    # 部署级指定的实验 ID（UUID）；为空则不分流。须为 running 状态。
    AB_CHAT_EXPERIMENT_ID: str = ""

    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore", secrets_dir=SECRETS_DIR)


class ConsistencyAuditSettings(BaseSettings):
    """一致性巡检周期调度（P1-3）。默认关闭，由部署侧显式开启。

    为什么不靠 Windows 计划任务：`schtasks` 在受限机器上会被安全策略直接拦死
    （不可绕过），于是「每天巡检一次」这件事就挂在了某台机器的任务计划里——
    换台机器、换个人就静默消失。放进进程内循环，巡检跟着服务走。
    """

    # 间隔小时数；0 = 关闭（默认），生产建议 24
    CONSISTENCY_AUDIT_INTERVAL_HOURS: int = 0
    # 报告输出目录；空 = <backend>/data/consistency（生产 /app/data 已挂载到宿主机）
    CONSISTENCY_AUDIT_OUTPUT_DIR: str = ""
    # 保留最近多少份报告（按文件名排序，超出即删）
    CONSISTENCY_AUDIT_KEEP_FILES: int = 30
    # 单轮超时（秒）：扫描卡住时不能把后台循环永久占住
    CONSISTENCY_AUDIT_TIMEOUT_SECONDS: int = 1800

    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore", secrets_dir=SECRETS_DIR)


class LoggingSettings(BaseSettings):
    """结构化日志配置（OPS-3）。"""

    # 日志级别（DEBUG/INFO/WARNING/ERROR）
    LOG_LEVEL: str = "INFO"
    # 输出格式：text（默认，便于本地阅读）| json（单行 JSON，便于采集端解析）
    LOG_FORMAT: str = "text"

    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore", secrets_dir=SECRETS_DIR)


class HealthProbeSettings(BaseSettings):
    """端到端健康探针（P1-4：补「容器全绿但问答全废」的盲区）。"""

    # 是否启用 /health/e2e。默认启用：它只有被调用时才产生真实 LLM 调用，
    # 关掉反而把这个盲区重新盖回去。
    HEALTH_E2E_ENABLED: bool = True
    # 固定问题：不绑定具体知识库——有库走检索、没库走直答，两条链路都会被覆盖
    HEALTH_E2E_QUESTION: str = "请用一句话说明你能做什么。"
    # 单次超时（秒）：模型首次加载可能要 20s+，别把它当性能指标
    HEALTH_E2E_TIMEOUT_SECONDS: int = 90
    # 最短调用间隔（秒）：每分钟最多一次，避免被误当压测接口
    HEALTH_E2E_MIN_INTERVAL_SECONDS: int = 60

    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore", secrets_dir=SECRETS_DIR)


class Settings(BaseSettings):
    """聚合所有子配置的根配置类。"""

    database: DatabaseSettings = DatabaseSettings()
    minio: MinIOSettings = MinIOSettings()
    milvus: MilvusSettings = MilvusSettings()
    redis: RedisSettings = RedisSettings()
    security: SecuritySettings = SecuritySettings()
    logging: LoggingSettings = LoggingSettings()
    cors: CorsSettings = CorsSettings()
    model: ModelSettings = ModelSettings()
    processing: ProcessingSettings = ProcessingSettings()
    title_generation: TitleGenerationSettings = TitleGenerationSettings()
    intent_router: IntentRouterSettings = IntentRouterSettings()
    search: SearchSettings = SearchSettings()
    semantic_cache: SemanticCacheSettings = SemanticCacheSettings()
    chat_run: ChatRunSettings = ChatRunSettings()
    guardrail: GuardrailSettings = GuardrailSettings()
    wiki_compile: WikiCompileSettings = WikiCompileSettings()
    decision: DecisionSettings = DecisionSettings()
    evaluation: EvaluationSettings = EvaluationSettings()
    ocr: OcrSettings = OcrSettings()
    experiment: ExperimentSettings = ExperimentSettings()
    consistency_audit: ConsistencyAuditSettings = ConsistencyAuditSettings()
    health_probe: HealthProbeSettings = HealthProbeSettings()

    IN_DOCKER: bool = False
    # 显式环境标记：dev | prod（与上方模块级 APP_ENV 同源）。未设置时按 IN_DOCKER 推断。
    # 非 Docker 的生产部署（裸跑 uvicorn/systemd）必须设置 APP_ENV=prod，
    # 否则启动时不执行强密钥/凭据校验；兼容旧值 "production"。
    APP_ENV: Optional[str] = None
    # 任务级模型角色映射（可选），key 为任务名，value 为 settings.model 中的字段名
    MODEL_TASK_ROLES: Optional[Dict[str, str]] = None

    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore", secrets_dir=SECRETS_DIR)

    @property
    def IS_PRODUCTION(self) -> bool:
        """是否以生产级标准运行（决定启动时是否强制安全校验）。"""
        if self.APP_ENV:
            return self.APP_ENV in ("prod", "production")
        return self.IN_DOCKER

settings = Settings()

DATA_DIR = os.path.join(BASE_DIR, "data")
VECTOR_DB_DIR = os.path.join(BASE_DIR, "vector_db")
# 日志落盘目录统一为 backend/logs（后端根）。容器内 /app 即 backend，/app/logs 被
# compose 挂载持久化；此前指向 BASE_DIR/logs（backend/src/logs）偏离挂载语义。
# 注意用 BASE_DIR 的上级（后端根），PROJECT_ROOT 是项目根（其 logs 会落到外层）。
LOG_DIR = os.path.join(BASE_DIR, "..", "logs")

os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(VECTOR_DB_DIR, exist_ok=True)
os.makedirs(LOG_DIR, exist_ok=True)