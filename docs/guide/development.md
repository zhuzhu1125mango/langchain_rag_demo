# 开发与测试指南

> 定位：本地开发、测试执行、CI 说明与已知踩坑。部署见 [deployment.md](deployment.md)。
> 更新时间：2026-12-27

## 1. 环境准备

```bash
# 后端（uv + uv.lock，精确复现）
cd backend
uv sync --frozen

# 前端（pnpm）
cd frontend
pnpm install

# Ollama 模型清单见 deployment.md 3.3 节

开发环境一键启动：`scripts/start-dev.ps1`（或 .bat / .sh），基础设施单独启动见 deployment.md。

## 2. 运行测试

### 2.1 单元测试（无外部依赖）

```bash
cd backend
uv run pytest -q            # 全量
uv run pytest tests/test_rag_chain.py -q   # 单文件

# 模型 Provider/Route registry（P1/P2/P2.1/P3）
uv run pytest tests/test_model_registry.py tests/test_model_config_service.py \
  tests/test_model_health.py tests/test_model_usage_pricing.py \
  tests/test_embedding_migration.py tests/test_milvus_embedding_migration.py -q

# SEC-1~5 专项回归（学习隔离 / 配额 / 文档状态 / Agent 出站 / 限流）
uv run pytest tests/test_learning_isolation.py tests/test_quota.py \
  tests/test_document_state_consistency.py tests/test_agent_security.py \
  tests/test_security_hardening.py -q
# SEC P2 安全回归（实验/通知/SSRF/JWT/缓存索引/健康/密码日志）
uv run pytest tests/test_security_p2.py tests/test_jwt_auth.py \
  tests/test_security_utils.py tests/test_experiment.py -q
```

基线（2026-11-13 复核）：`uv run pytest -q` 共收集 **2016** 例。CI 最近一次（`5a475b7`）backend-unit **1900 passed / 117 skipped**、backend-integration **1993 passed / 24 skipped**，覆盖率 **70.81%**（阈值 65%，2026-11-13 run `43271138407`）。Linux CI 跑全量。
单测默认在 `tests/conftest.py` 设置 `QUOTA_ENFORCEMENT_ENABLED=false`，避免跨用例累计触发 429；配额逻辑由 `test_quota.py` 直接覆盖。

### 2.2 集成测试（需容器）

本地集成环境使用独立端口与密码，**避免与开发环境（5433/dev_*）冲突**：

| 服务 | 地址 | 凭据 |
|---|---|---|
| PostgreSQL | localhost:15432 | 见 .env 覆盖变量 |
| Redis | localhost:16379 | 密码 rag_ci_password |
| MinIO | localhost:9001（API 9000） | rag_ci_minio / rag_ci_minio_password |

需用环境变量覆盖 `.env.dev`（后端默认读取，见 [deployment.md](deployment.md) §6.2）中的开发配置后再跑集成测试；测试入口统一使用 `tests/conftest.py` 的 session 级 `integration_client` fixture（TestClient 共享，避免跨事件循环单例崩溃）。

### 2.3 检索质量评估（全离线）

```bash
cd backend
uv run python scripts/run_eval.py --report eval_report.json
```

基于 `tests/evaluation/kb_eval_dataset.jsonl`（问题 + golden 文档）与 `eval_corpus.jsonl`（评估语料），使用与生产一致的 BM25 稀疏检索栈计算 hit_rate@5 / mrr@5 / recall@5，低于阈值（`EVAL_MIN_HIT_RATE` / `EVAL_MIN_MRR` / `EVAL_MIN_RECALL`，默认 0.83 / 0.70 / 0.83，取自 2026-11-02 基线减约 4pp）时非零退出。同一逻辑以 `tests/evaluation/test_retrieval_quality.py` 纳入单测，CI 中另有独立 `rag-eval` job 输出指标报告并卡点。

评测集规模与基线数字见 [benchmarks/retrieval-baseline-2026-11-02.md](../benchmarks/retrieval-baseline-2026-11-02.md)：90 题 / 78 篇（40 制度问法 + 20 口语化 + **20 精确匹配** + 4 多跳 + 6 无答案），有答案题与无答案题分开统计，并按题型拆分（`--show-misses` 只打印未命中题目，改检索逻辑后先看这个）。精确匹配类来自生产真实 traces：**真实流量六成在问「型号 + 字段」**，改动评测集前先看 `request_traces` 的实际分布，别在正交语料上调优。

通道对比（sparse / dense / hybrid / hybrid+rerank）另见 [benchmarks/channel-ab-2026-11-02.md](../benchmarks/channel-ab-2026-11-02.md)，用 `scripts/run_channel_ab.py` 复现——该脚本依赖本机 Ollama，不进 CI。

另有多查询检索离线 A/B（`scripts/run_multiquery_ab.py` + `tests/evaluation/mq_eval_dataset.jsonl`，16 题含 query_variants），实测无增益（RRF 口径），**多查询保持默认关闭**（`KB_MULTI_QUERY_ENABLED=false`）；CI `rag-eval` 中以信息性步骤运行（continue-on-error，产出 mq-ab-report），非卡点。

### 2.4 分块行为说明（P0-2a 结构化分块）

- 文档加载：txt/md/csv/json/pdf 走本地直读加载器 `src/services/document_loaders.py`（PDF 基于 pypdf）；Office/HTML/EPUB 暂走 langchain-community unstructured（待迁）
- Markdown（`.md`，TextFileLoader 直读保留原始语法）：按标题栈切分，chunk 内容前置 `heading_path`（如 `员工手册 > 请假制度`），超长正文二次切分并传播路径；fenced 代码块整块保留；表格按行拆分（内容 = 表头 + 该行）
- HTML：header 切分 + 表格行级还原 + 正文二次切分
- Word（elements 模式加载）：Title 元素构建章节路径（启发式标题栈），Table 整块保留
- Milvus `heading_path` 字段对旧集合在线补加（`add_collection_field`），失败自动降级；检索结果 metadata 含 `heading_path`
- 修改分块逻辑后运行 `uv run pytest tests/test_structured_chunking.py tests/evaluation/test_structured_vs_recursive.py` 验证

### 2.5 OCR 深度解析（P0-2b 扫描版 PDF）

扫描版 PDF 自动检测（pypdf 字符密度）并分流 OCR 管线，输出 Markdown 后复用 Markdown 结构化分块；文本型 PDF 走内置 PdfFileLoader（pypdf）解析不变。OCR 后端为**可选依赖组**，默认不安装、CI 不装：

```bash
cd backend
uv sync --group ocr-mineru        # MinerU pipeline 后端（torch，约 2GB）
uv sync --group ocr-paddle        # PaddleOCR PP-StructureV3（paddlepaddle，约 1GB）
uv run python scripts/download_ocr_models.py --backend all   # 模型预热 + 冒烟验证（首次联网下载）
```

- 未安装后端 / 解析失败时自动回退内置解析器（warning 日志），不阻断上传
- 注意：不带 `--group` 的 `uv sync --frozen` 会把 OCR 后端从本地环境清除，需重新带组安装；`uv run` 为非精确同步不会清除
- 关键配置（`.env`，完整见 `.env.example`）：`DEEP_PARSING_ENABLED`（总开关，关闭即整体回退旧管线）、`OCR_BACKEND=auto|mineru|paddle`、`OCR_DEVICE=auto|cpu|cuda`
- e2e 对比测试：`uv run pytest tests/evaluation/test_ocr_backend_comparison.py -m e2e`（需双后端，否则跳过）
- 已知依赖取舍：`transformers==5.25.1`、`tokenizers==0.23.3`、`huggingface_hub>=2.4,<3`（2026-12-25 安全升级后解析到 hub 2.8.0）、`mineru[torch]>=4.5.2,<5`；`PyYAML>=6.0.2`（paddlex 锁定 6.0.2）。OCR 组仍为可选依赖，默认不安装
- paddle 后端注意：`paddleocr` 3.x 不自带 paddle 框架（组内显式声明 `paddlepaddle`），PP-StructureV3 需 `paddlex[ocr]` 附加依赖（组内已含）；paddle 3.x Windows CPU 推理必须禁用 MKLDNN（`enable_mkldnn=False`，否则 `NotImplementedError: ConvertPirAttribute2RuntimeAttribute not support`，代码已处理）
- 模型缓存默认写用户主目录（`~/.modelscope`、`~/.paddlex`），可用环境变量重定向：`MODELSCOPE_HOME` / `MODELSCOPE_CACHE` / `PADDLE_PDX_CACHE_HOME`
- 样例实测（1 页中文扫描件，CPU）：mineru 90.1s（相似度 0.8235，表格还原 2 行）、paddle 110.6s（相似度 0.8375，无表格还原），耗时主要为模型初始化；正式选型结论需用真实扫描件复测

### 2.6 Milvus 注意事项

- Milvus 容器依赖 etcd + MinIO，首次启动需 1-2 分钟
- 若遇 Docker DNS 问题导致 Milvus 无法组网，可用 IP 直连重建：
  `ETCD_ENDPOINTS=<etcd容器IP>:2379, MINIO_ADDRESS=<minio容器IP>:9000`

## 3. CI 结构（.github/workflows/ci.yml）

| Job | 内容 | 关键点 |
|---|---|---|
| env-consistency | 用 `.env.example` 生成占位 env 校验键集合一致 | `.env.dev/.env.prod` 被 gitignore 不入库；脚本对缺失文件容错跳过 |
| lint | backend ruff（`uvx ruff --select E9,F63,F7,F82`）+ 前端 eslint / typecheck | 真错误级规则集，零风格噪音；runner 无预装 uvx，须先 setup-uv |
| secrets-scan | gitleaks `detect --no-git --redact` | 只扫工作树不扫历史；误报按 fingerprint 登记到 `.gitleaksignore` 并注明原因 |
| backend-unit | `uv sync --frozen` + pytest 单测 + 覆盖率卡点 | 阈值已收敛至 `backend/pyproject.toml` `[tool.coverage.report]` `fail_under=65`（实测 71%），CI 命令仅 `--cov=src`；干净安装暴露隐性依赖缺失 |
| backend-integration | docker run 启动 MinIO(pgsty fork)/etcd/Milvus/Redis + pytest 集成测试 | 不用 GHA services（镜像无默认 CMD）；Redis 必须带密码；pytest-timeout 120s 防挂死 + step timeout-minutes 40 |
| rag-eval | 离线检索质量评估（依赖 backend-unit） | `scripts/run_eval.py` 阈值卡点 + 上传 eval_report.json；另有信息性多查询 A/B 步骤（continue-on-error，非卡点） |
| frontend | `vitest run --coverage`（阈值 35/40/25/34 卡点）+ build（含 vue-tsc -b）+ Playwright E2E | 依赖变更时需 `--build` 重建镜像 |

> **CI 状态（2026-11-13 复核）：7/7 全绿**（`5a475b7`，unit 1900 / integration 1993 / 覆盖率 70.81%）。
> 上一轮（`38d3f7d`）红过 3 个 job，根因两条，都已修并留了回归：
> backend-unit 与 backend-integration 同因「进程启动 60s 内的首次 `/health/e2e` 探针被判成限流」——
> `_e2e_last_run_at` 初值 `0.0` 与 `time.monotonic()`（起点是开机时间）相减，
> 容器刚起来时 `wait` 为正数；这是真实缺陷（重启后一分钟内探针静默失效，nightly 把 429 当限流跳过）；
> frontend 是 Playwright 的会话列表 mock 用精确匹配 `/api/sessions/$`，漏了分页参数 `?skip=0&limit=50`。
> 下次看到红，先分清「产品缺陷」还是「测试桩没跟上契约」——两者这次的修法就完全不同。

全部 job 均设 `timeout-minutes`（5~45），防挂死耗尽上限；backend 各 job 另设 `UV_HTTP_TIMEOUT=120`——清华 PyPI 镜像在托管 runner 上偶发解析/下载超时（2026-10-27 复盘，曾致 Dependabot PR 假红）。

**CI 不跑什么**（这一条比上面那张表更容易被误解）：

- `scripts/*_drill.sh`（恢复 / 回滚 / 删除链 / 故障注入）与**真实链路版**的 `/health/e2e`
  都不在 CI 里：它们需要完整栈（11 容器 + 5.6GB 模型），托管 runner 起不来。
  注意 `/health/e2e` 有一个**打桩版**在 CI 里跑（`tests/test_health_e2e.py`，monkeypatch 掉
  Ollama 与 RAGChain），它验的是限流/降级分支，不验模型是否真活着——别把它当成端到端。
  **CI 绿只代表单测 / 集成 / 构建过了，不代表演练过。**
- 端到端探针的定时入口是 `scripts/nightly_e2e.sh`（退出码 0/1/2/3，其中 2 与 3 都不是通过）；
  挂 cron 或 Windows 计划任务，见 `docs/guide/fault-injection.md`。
- `nightly.yml` 里有一行显式声明「本次未执行 e2e」，没有留 `if: false` 的占位 step——
  那种 step 在状态页上和「真跑过」长得一模一样，属于假绿。
- `nightly.yml` 里的**性能门禁有两把尺子**：计数器必须逐位相等（确定性）；
  耗时必须「比例超 1.6× **且** 绝对增量 ≥ 5ms」才判红，否则只打 `::warning`。
  别把耗时的比例阈值当成唯一判据——0.2ms 的微基准靠 runner 噪声就能凑出 1.76×，
  2026-11-08 因此假红过一次（详见 `docs/benchmarks/perf-baseline.md` §3）。

## 4. 已知踩坑记录（改代码前先看）

1. **隐性依赖**：pymilvus-model 的 BM25 tokenizers 模块级依赖 nltk 但未声明，必须显式保留 `nltk==3.10.4`（3.10.4 修复 GHSA-j456-xh4h-cpf2）；本地残留环境会掩盖缺失，验证依赖以 `uv sync --frozen` 干净安装为准
2. **pymilvus-model 0.3.2 导入路径**：`from pymilvus.model.sparse import BM25EmbeddingFunction, build_default_analyzer`（类名 Tokenizer 是单数），不是 `pymilvus_model` 顶层模块
3. **Windows 编码**：测试临时文件必须显式 `encoding='utf-8'`（默认 GBK 会导致文档解析失败）
4. **content-type 断言**：Starlette 会给 text/* 追加 `'; charset=utf-8'`，断言用 `startswith`
5. **异步处理**：文档上传接口为后台异步处理，返回「文件上传成功，正在后台处理」，测试断言用前缀匹配
6. **事件循环作用域**：进程级单例（CacheService/DB engine）绑定首次创建的事件循环，测试中禁止每个用例新建 client，统一用 `integration_client`
7. **沙箱删除限制**：PowerShell `Remove-Item` 对部分 site-packages 文件可能 Access denied，改用 .NET API `[System.IO.File]::Delete` / `[System.IO.Directory]::Delete`
8. **scripts 目录脚本运行方式**：`scripts/` 下脚本（如 `run_agent_ab.py`）需用 `python -m scripts.run_agent_ab`（把 backend 加入 sys.path）运行；直接 `python scripts/xxx.py` 会 `ModuleNotFoundError: src`
9. **pydantic-settings List[str] 解析**：.env 中 List 类型按 JSON 解析；对 CORS 等列表配置已加 `field_validator(mode="before")` 支持逗号分隔，新增 List 配置键时注意同样处理
10. **vue-tsc --noEmit 是空检查假绿**：根 tsconfig（references + 空 files）上跑 `--noEmit` 不检查任何文件；类型检查必须用 `pnpm typecheck`（`vue-tsc -b`）——曾因假绿漏过模板解构缺失导致 CI Frontend Build 失败
11. **vitest coverage 版本耦合**：`@vitest/coverage-v8` 大版本必须与 vitest 一致（5.x 配 vitest 4 启动即报 `coverageFilesDirectory is required`）；v8 provider 对 .vue SFC sourcemap 映射失真会稀释覆盖率，配置 include 收窄到逻辑层目录
12. **本机代理 Fake-IP 陷阱**：Clash 类代理的 Fake-IP 模式把外网域名解析到 198.18.0.0/15（is_private=True）→ `validate_url_safe` 判受限，联网搜索在本机开代理时不可用（环境限制非缺陷）；URL 安全测试需 mock `getaddrinfo` 消除对真实 DNS 的依赖
13. **宿主端口占用静默失效**：本地已有 redis（如 WSL 内实例）占 6379 时，docker compose 的端口发布可能静默不生效（容器正常跑但 `docker port` 为空、宿主连到的是另一个无密码实例）；排查用 `docker port <容器>` 与 `netstat` 对照，勿假设 compose ports 必然生效
14. **GHA runner 无预装 uv/uvx**：CI 里用 `uvx ruff` 等必须先 `astral-sh/setup-uv`；PowerShell 不支持 bash heredoc，Windows 本地写多行 commit message 用 `git commit -F <文件>`
15. **Windows python-magic 挂死**：本机 `.venv` 若残留 `python-magic`（与 `python-magic-bin` 冲突），全量测试会卡在 document loader/OCR 的 `magic/compat.py` 并以 access violation 退出；先用 `uv sync --frozen` 重建环境。临时跑其余全量可排除 `test_document_loaders.py`、`test_ocr_parsing.py`、`test_document_processor.py`、`test_structured_chunking.py`、`evaluation/test_structured_vs_recursive.py`；Linux CI 不受影响
16. **模型 registry 三层优先级**：DB（设置页/管理 API 保存并应用）> `MODEL_REGISTRY_FILE`/`backend/data/model_registry.json` > `.env` 的 `OLLAMA_*` legacy。只要设置页保存过 Provider，改 `.env` 或文件都不再生效；排查“模型没换”先看 `GET /api/config` 的 `registry_source`，必要时清空 `model_providers`/`model_deployments`/`model_routes` 后重启
17. **`MODEL_SECRET_ENC_KEY` 轮换代价**：Provider Key 用该密钥 Fernet 加密；未配置时从 `SECRET_KEY` 派生。换 `SECRET_KEY`/`MODEL_SECRET_ENC_KEY` 会导致已存 Key 无法解密（API 返回需重录），生产请单独备份该密钥。测试用临时密钥，不依赖真实 Provider
18. **新增外部 Provider 依赖**：P1 引入 `langchain-openai`（OpenAI-Compatible 适配），拉代码后必须 `uv sync --frozen`；registry 单测全部 mock，不联网。`agent_decision` 主模型未声明 `tools` 会 apply 校验 400；`route.reasoning=native` 而主模型未声明 `reasoning` 仅告警，不阻断应用
19. **熔断/用量是进程内状态**：Provider 连续失败 3 次会熔断 60s，跳过后自动走 fallback；断言“模型不可用”类测试记得重置 `provider_health`（`tests/test_model_health.py` 已用 autouse fixture）。`GET /api/admin/models/usage` 的用量和熔断状态在应用 registry/重启后清零，不做持久化；调试时先看 `health` 再判断是否为网络问题
20. **流式 Token 可能为 0**：非流式调用可从 `usage_metadata` / Ollama `prompt_eval_count` 取值；流式调用只有 Provider 在末尾分片返回用量时才有值，ChatOpenAI 未开启 `stream_usage` 时可能缺失，不应据此判断计费
21. **dev 栈 NLTK 语料必须来自镜像内副本**：nltk 3.9+ 的 `pathsec.ENFORCE` 会拒绝读取「组/他人可写」的数据目录，而 Windows 上挂进容器的 `./backend/data` 权限是 777 → `stopwords` 加载失败 → BM25 稀疏向量缺失 → `DataNotMatchException: Insert missed an field sparse_embedding` → **上传文档直接 failed**。语料已固化到镜像内 `/opt/nltk_data`（`chmod -R go-w`），`NLTK_DATA` 指向那里；`.dockerignore` 里 `data/**` 必须放行 `data/nltk_data`，否则构建时那段 COPY/`cp` 会失败
22. **dev 栈 MinIO 有两套凭据变量**：`.env.dev` 同时存在给 minio 容器的 `MINIO_ROOT_USER/PASSWORD` 和给后端的 `MINIO_ACCESS_KEY/SECRET_KEY`；两者不一致时后端能连上 9000 但返回 `InvalidAccessKeyId`，表现是 `/health/ready` 503、上传与删除全挂。compose 已把后端凭据显式绑定到 `${MINIO_ROOT_*}`；改凭据后 minio 与 backend 两个容器都要重建（旧容器不会因 env 变化自动更新）
23. **`/health/ready` 从站点侧探是假绿**：nginx 只代理 `/api/`，`GET :8080/health/ready` 会落到 SPA 的 `try_files` 返回 `index.html`（HTTP 200），`/api/health/ready` 是 404。判断后端是否真健康只能看容器 healthcheck（容器内 `127.0.0.1:8000`）或直连后端端口

## 5. 代码约定

- 路由层（`api/`）不写业务逻辑，业务在 `services/`
- IO 必须异步：`aiofiles`、`ainvoke`、异步 SDK；CPU 密集用 `run_in_executor`
- 服务单例继承 `AsyncSingleton`，实现异步初始化/清理
- 提示词放 `prompts/`，用 prompt_loader 异步加载
- 新增依赖必须开源可离线；改动依赖后运行 `uv lock` 并提交 uv.lock
- 重大设计改动先写 `docs/design/<主题>.md`（小写 kebab-case）评审，再实施

## 6. Git 协作与上下文恢复约定（2026-12-27 长期确认）

1. **先核实事实再开发**：每次上下文恢复、会话切换、收到后台任务延迟通知或开始新阶段前，必须先执行 `git status -sb`、`git rev-parse HEAD`、`git fetch origin`、`git log --oneline -5 origin/main`（并查 `gh pr status` / `gh pr checks`）核对真实分支、远端 main、未提交改动与已合并 PR，再读路线图/执行计划的最新实施记录。不得以旧上下文假定某任务“未完成”而重做，也不得以旧假定覆盖他人未提交修改。
2. **独立分支与回退粒度**：每个可独立回退的任务一个分支一个 PR；禁止直接推送 `main`，必需 CI 全绿后合并。合并后同步本地 main 并清理已合并分支与临时 worktree。
3. **并行工作隔离**：多个分支同时修改时使用独立 `git worktree`；不在其他执行者运行测试期间切换共享工作区分支。临时开发服务器用受管后台任务启动，验证结束立即关闭并确认端口已释放，避免遗留 Vite 进程导致后续 webServer 端口冲突。
4. **未提交改动保护**：接手时若工作区有他人未提交改动，先确认归属并原样保留（或迁到独立分支/worktree），不得 `checkout --`、`reset --hard` 或覆盖式重写。

## 7. 前端 Node/pnpm 与视觉归档约定（2026-12-27）

- **版本对齐**：仓库 `.nvmrc` 与 CI 为 Node 24 / pnpm 10（`frontend/package.json` engines `>=24`）。本机默认 `Program Files/nodejs` 若为 Node 26（26.15.1 已实测出现 jsdom localStorage 不可用批量失败），运行前端测试/构建前请把 Node 24 放到 `PATH` 最前，并用 pnpm 10。本机已在主仓 `.local/toolchains/` 放置隔离工具链（`node24/node.exe` 24.22.3、`pnpm10` 10.34.10），用法：先 `export PATH="<repo>/.local/toolchains/node24:<repo>/.local/toolchains/pnpm10/node_modules/.bin:$PATH"` 再执行 `pnpm ...`。记录测试结论时写明实际 `node -v` / `pnpm -v`，暂不扩大 Node 26 兼容改造。
- **临时 Vite 进程**：Playwright 本地默认自起 `127.0.0.1:5199`（`CI=true` 用 4173 `vite preview`），非受管手动启动的 dev server 用完必须按端口 PID 关闭，避免占用端口或触发旧版本包管理器误改 `node_modules`。
