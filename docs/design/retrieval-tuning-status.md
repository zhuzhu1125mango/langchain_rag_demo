# 检索调优：现状、结论与待办

> 状态：部分实施（2026-12-02 整理；代码已就绪，多项能力默认关闭，线上未生效）
>
> 本轮工作的**总交接**（含时间线、方法论、失误记录与产品方向讨论）在
> [../HANDOFF.md](../HANDOFF.md)；本文是检索专题的深入台账。

这份文档是给**下一次接手检索调优的人或会话**看的，只回答三个问题：

1. 现在什么开着、什么关着（以及线上到底跑的是哪版）；
2. 哪些结论已经被数据钉死，不要再重做一遍；
3. 下一步该做什么，以及每件事的前置条件。

背景与逐次实验的原始记录在 [deployment.md §7.13~7.16](../guide/deployment.md)；
重排结构偏置的完整数据在 [rerank-table-bias-2026-11-30.md](../benchmarks/rerank-table-bias-2026-11-30.md)。

## 1. 一句话现状

**线上行为与 2026-11-24 完全一致。** `backend-prod` 仍是旧镜像，容器内连
`KB_RERANK_TABLE_TIE_EPS` / `KB_MULTI_QUERY_PER_QUERY_QUOTA` / `QUERY_REWRITE_CACHE_ENABLED`
这些属性都不存在；即使重建后端，下面这些新能力也全部是「默认关闭」。

也就是说：这半个月的工作**没有改变线上答案的任何一位**，产出的是「哪些路走不通」的证据
和几个默认关闭的开关。这是刻意的——每一项都要求先有 A/B 证据才动默认值。

## 2. 开关矩阵

| 能力 | 开关 | 默认 | 现在开到生产了吗 | 结论一句话 |
|---|---|---|---|---|
| 相邻块回填 | `KB_NEIGHBOR_EXPAND_ENABLED` | `true` | 是（早于本批） | 保留 |
| 整节回填 | `KB_SECTION_EXPAND_ENABLED` | `false` | 否 | 20 题 holdout 无一变差，但 90% 题被 `SKIP_SCORE` 挡在门外；收益接近 0 |
| 跳过判据 | `KB_SECTION_EXPAND_SKIP_SCORE` | `0.9` | — | 0.9/0.8/0.7 三档等价；抬到「不跳过」净亏，**不要往多铺方向调** |
| 子节标题闸门 | `KB_SECTION_EXPAND_TITLE_GAP` | `None` | 否 | 只在「skip 没触发且小节分够」的窄缝生效，实测 10% 题 |
| 多查询检索 | `KB_MULTI_QUERY_ENABLED` | `false` | 否 | 概念成立（检索层 20/30→23/30），端到端 +0.05 在噪声内 |
| 子查询保底配额 | `KB_MULTI_QUERY_PER_QUERY_QUOTA` | `0` | 否 | 抢占窗口会打崩答案（0.670→0.156）；占额外名额与基线等价 |
| 子查询感知重排 | `KB_MULTI_QUERY_RERANK_MAX_SUBQUERY` | `false` | 否 | 端口题 top3 变 3 张表行（0.031→0.981），但未做 20 题与答级评测 |
| 改写低温 | `QUERY_REWRITE_TEMPERATURE` | `0.0` | 否（旧镜像无此项） | 方差归零，均值不变；定位是可复现性工具 |
| 改写缓存 | `QUERY_REWRITE_CACHE_ENABLED` | `true` | 否（同上） | 同上，另省一次推理 |
| ε 内表格优先 | `KB_RERANK_TABLE_TIE_EPS` | `0.02` | 否 | 24 题覆盖率零变化，救不了端口题 |
| 重排候选数 | `KB_HYBRID_RERANK_TOP_K` | `5` | 是 | 5/10/20 三档合计往下走（0.697→0.660→0.646），耗时 ×3，**保持 5** |

> **2026-12-10 复核：上表的「默认」与「生产生效值」是两个口径，有三行没区分开。**
> 以下取值全部从运行中的 `backend-prod` 进程读出（`settings.processing`），不是文档推断。
>
> | 项 | 上表写的 | 实际生效 | 证据 |
> |---|---|---|---|
> | 邻块回填 | 默认 `true` | 代码默认 `False`；生产靠 `.env.prod` 覆盖成 `true` | `config.py` L291、`.env.prod` L162（11-23 开启） |
> | 整节回填 | 「没开到生产」= 否 | **生产是开着的** | `.env.prod` L167（11-24 开启）；镜像内字段存在，进程读到 `True` |
> | 重排候选数 | `5`、是 | **生产 `3`**，且 `rerank_n = max(TOP_K, 3) = 3` | `.env.prod` L81；`config.py` L279 |
>
> - 第 1 行不是错误，是表述不严：`true` 是**生产生效值**，**代码默认值**是 `False`。
> - 第 2 行是真错：生产 11-24 就开了，上表「否」会让人以为线上没跑整节回填。
> - 第 3 行影响最大：`TOP_K=3` 且 `KB_HYBRID_RERANK_TOP_K=3` ⇒ **重排池 = 最终块数**，
>   重排只能排序、不能换人（`config.py` L279 注释原话）。而 §3.4 的 5/10/20 是**显式覆盖**
>   出来的候选池：`collect_section_scores.py` 只覆盖 `--top-k`，不覆盖 `KB_HYBRID_RERANK_TOP_K`。
>   ⇒ **「保持 5」应读作「不要放宽到 10/20」，不是「生产跑 5」。**
>
> **未决（需要评测产物才能定）**：那批 0.697 的基线到底跑在 5 还是 3？取决于当时有没有
> `-e KB_HYBRID_RERANK_TOP_K=5`。在定下来之前，**不要把 §3.4 的绝对数字当成生产口径**；
> 相对结论（放宽池净亏、耗时 ×3）不受影响，因为三档同尺。
>
> 连带的解读修正：在 `rerank_n = 最终块数` 的生产配置下，「排序层无解」比 §3.8 写的更强——
> 不只是 gap 0.84 跨两个量级，而是**根本没有多余候选可换**。

## 3. 已钉死的结论

按「结论强度」排序。每条都给了证据位置，不要凭印象重跑。

### 3.1 覆盖率这把尺子本身有偏差（先修尺子再量）

`facts` 是字符串匹配，语义正确但换了说法就判错。已修：`normalize()` 加 NFKC + 中文数字归一。

| 题 | 修前 | 修后 |
|---|---|---|
| Agent 最多几步 / 循环范式 | 0.444 | **1.00**（三个 fact 三轮全中） |
| 生产模式启动校验 / SECRET_KEY | 0.333 | **0.667**（真漏的是 `IN_DOCKER`） |

后果：**§7.13.1~7.13.3 里的覆盖率都是旧匹配器量的，应视为下界**。那几轮 A/B 两边同尺，
相对结论不受影响；但「某题只答对 0.33」这类绝对判断不能再用。
证据：提交 `f0171ad`，[deployment §7.14](../guide/deployment.md)。

仍有残留偏差：facts 仍按字面比路径（答案写 `/app/src/data/bm25`，文档写 `backend/src/data/bm25`）。

### 3.2 `SKIP_SCORE=0.9` 这条线上没有可调空间

20 题（10 调参 + 10 holdout）三档对比，上下文逐题完全相同：

| | 0.9 | 0.8 | 0.7 |
|---|---|---|---|
| 平均上下文 | 5.8 块 1406 字 | 同 | 同 |
| 上下文有差异的题 | — | 0/20 | 0/20 |

原因是 rerank 分数双峰：13 题 ≥0.90、5 题 ≤0.62，只有 0.855 / 0.790 两题落在 0.7~0.9。
反方向（`--skip-score 1.01`，永不跳过）则净亏：v1 0.781→0.728、v2 0.628→0.617，
平均上下文 1406→2964 字（+111%）。
证据：提交 `61318fd`，[deployment §7.13.3](../guide/deployment.md)。

### 3.3 整节回填在自然提问上「既没帮上忙也没帮倒忙」

累计 5 调参 + 20 holdout 题：只有第一批 2 题（10%）真正改变行为，无一题变差。
它的实际作用是挡掉「高分题的多铺」——而这件事 `SKIP_SCORE` 单独也能做到。
证据：提交 `80557d9` / `92a2eee`，[deployment §7.13.2](../guide/deployment.md)。

### 3.4 放宽重排候选池是净亏

同一批 20 题只换 `KB_HYBRID_RERANK_TOP_K`：

| | N=5 | N=10 | N=20 |
|---|---|---|---|
| v1 单点题 | **0.725** | 0.592 | 0.559 |
| v2 复合题 | 0.670 | 0.728 | 0.733 |
| 20 题合计 | **0.697** | 0.660 | 0.646 |
| 检索中位耗时 | 4.9s | 15.3s | 11.3s |

宽池 = 拿精度换召回：单点题的「高分窄块」被顶掉。**保持 5。**

> 2026-12-10 注：生产 `KB_HYBRID_RERANK_TOP_K=3`、`rerank_n=max(TOP_K,3)=3`，**不是 5**。
> 「保持 5」应读作「别再放宽到 10/20」；生产口径下的候选池是 3。见 §2 复核块。

证据：提交 `988984d`，[deployment §7.15](../guide/deployment.md)。

### 3.5 换改写器（3B→7B）对检索零影响

改写文本确实更干净（带「教程/常见问题」后缀 8/24 → 5/24），但端到端 **8/8 题上下文
块数与字符完全相同**，覆盖率 0.611→0.580 只能是同上下文下的生成噪声；改写耗时 1.0s→3.6s。
结论：`query_rewrite` 保持 3B。**改写质量被跨查询 RRF 融合抹平了。**
证据：提交 `3196460`，[deployment §7.16.1](../guide/deployment.md)。

### 3.6 多查询的收益是真的，但要靠「机制」而不是「调配额」

- 检索层（手写子查询，top-3 事实命中）：20/30 → **23/30**；
- 端到端 8 复合题：0.642 → **0.694**，其中「会话消息 / BM25 词表」**0.00 → 0.78**；
- 代价是「一张表答完」的题退步（端口 0.75→0.58、版本 0.42→0.25）。

保底配额两版都试过：抢占窗口 0.156 / 0.174（两次复现，门禁清空 6→19/18 次），
占额外名额 0.708 / 0.656（自身波动 0.052，与基线等价）。**默认 0。**
证据：提交 `3151d7d` / `c89a049`，[deployment §7.16 / §7.16.2](../guide/deployment.md)。

### 3.7 固定改写解决的是方差，不是质量

`temperature=0` + 进程内 LRU 缓存后，每题三轮覆盖逐位相同（8/8），此前同配置跑两遍单题能差 0.33。
但均值 0.667 vs 基线 0.670，且把单题结果**固化**：会话 0.56→1.00、密钥 0.89→1.00，
端口题 0.58→0.00。端口题根因不是改写——三条子查询都正确命中「附录：端口汇总」，
是重排把它压到第三。
证据：提交 `27f6aa8`，[deployment §7.16.3](../guide/deployment.md)。

### 3.8 端口题是「打分层塌陷」，不是「排序边界」

这是本批最重要的量化结论，直接决定「别做什么」：

| 块 | 结构 | 长问句分数 | 子查询分数 |
|---|---|---|---|
| 附录：端口汇总（Milvus） | 表格行 | **0.031** | **0.981**（`Milvus 端口`） |
| 6.4.2 启动强校验 | 段落 | **0.9165** | — |

gap 0.84，跨两个量级。所以：

- 「ε 内表格优先」在 24 题上覆盖率**零变化**（0.451 / 0.792 三档 ε 全同），也救不了这题；
- 给表格统一加分到能覆盖 0.84，等于宣布「表格永远第一」，会改掉 22 道有表格候选的题；
- **整表合并更差**：附录表合并后同一问题只有 0.0001。

真正有效的是打分层「子查询取 max」：top3 变成 3 张端口表行（0.981 / 0.977 / 0.940），
启动强校验降到第 4。**已实现，默认关闭。**

> 2026-12-10 注：生产 `rerank_n = max(TOP_K, KB_HYBRID_RERANK_TOP_K) = 3 = 最终块数`，
> 所以「排序层无解」在生产口径下比本节写的更强——不只是 gap 0.84 跨两个量级，
> 而是**重排池里没有第 4 个候选可换**。这也是「子查询取 max」属于打分层、不属于排序层的原因。

证据：[rerank-table-bias-2026-11-30.md](../benchmarks/rerank-table-bias-2026-11-30.md)。

### 3.9 检索命中侧的真实缺口（按修起来的成本排序）

`trace_recall.py` 对 v2 十题的判定把根因分成四类：

1. **表格行切片**：表头与行分开切，行块 `dense_score=0`，只能靠 sparse 进池，重排 0.14~0.24；
   「RPO 表」「保留策略表」这类答案整段丢失。**未修**。
2. **`TOP_K=3` 对复合问题太窄**：会话题的 `JSONB` 排池内第 4 被截。**未修**。
3. **dense 无区分度**：20 条候选 dense 全在 0.54~0.67，排序实际由 sparse 与 RRF 决定。
   **未修**（要动 embedding，成本最高）。
4. **文档未重灌**：`architecture.md` §4 是旧版。**已修**（19903→21315 B，71→75 块，
   `backend/src/data/bm25` 从 0 块到 1 块）。

证据：提交 `bd49176` / `aea4957`，[deployment §7.14](../guide/deployment.md)。

## 4. 未完成

> 2026-12-02 本轮：P1-d 已收口（filelock 升级 + 豁免清理 + 红测转绿）；
> P1-b 的诊断前提被推翻（表头已在行块正文里，`dense_score=0` 只是没进 dense top-k）；
> P2-c 已实现（单节块数上限，默认 0）。P1-a / P1-c 仍受限于本机模型服务未启动
> （registry source=database，全部任务路由到 LM Studio `host.docker.internal:1234/v1`，
> 该端口当前拒绝连接），无法做 20 题端到端与稀疏索引重建。
>
> **2026-12-10 复核更正：P1-c 已收口，不要重做**（词表 11-24 已重建，实测 3634 词 /
> 平均非零维 40.5 / 稀疏通道功能正常，见下）。仍受模型服务阻塞的只有 P1-a 与 P1-d。
>
> **工具口径（2026-12-02 已修）**：`run_channel_ab.embed_texts` 现在同时支持
> Ollama `/api/embed` 与 OpenAI 兼容 `/v1/embeddings`（按 base_url 是否以 `/v1` 结尾判断）；
> `probe_retrieval_stages.py` / `analyze_table_combo.py` 增加了 `--embed-base-url` 别名。
> 跑 dense 实验只需：
> `EVAL_EMBED_BASE_URL=http://127.0.0.1:1234/v1 EVAL_EMBED_MODEL=text-embedding-bge-m3`。
> 这与「恢复 Ollama」是两件事——当前 registry 里根本没有 Ollama Provider。
> **仍待迁移**：`migrate_hybrid_index.py` 还直接 new `OllamaEmbeddings`（一次性迁移脚本，
> 下次重灌时再换）。

按「值得做的顺序」排。每条都写了前置条件——多数前置条件本身就是另一件事。

### P1-a 子查询感知重排的 20 题全量复测与答级评测

`KB_MULTI_QUERY_RERANK_MAX_SUBQUERY` 目前只有离线模拟证据（单个目标题 + 25 题分布）。
要开它必须先补：

1. 20 题（v1 + v2）× `--answer --rounds 3`，与 `false` 组对比；
2. 答级评估（不只是 fact 命中）：看「启动强校验被降级」会不会让别的问题变差；
3. 打分耗时实测（pair 数 × 子查询数，5×3=15 对 vs 5 对）。

**注意**：这条路依赖多查询，而多查询本身默认关闭。所以顺序是
`先决定多查询开不开 → 再决定子查询重排开不开`。

> **2026-12-24 复核（评测脚本口径）**：`docs/benchmarks/p1a-2026-12-24/` 的四份结果由
> 旧版 `collect_section_scores.py` 产出：`summary.answered` 只覆盖未触发 `skip_score`
> 的题（4/10、1/10），且 `config` 未记录实际生效的多查询/重排开关与改写查询。
> 因此其中的覆盖率差异**不能归因于子查询感知重排**（也不能当成 2.64pp 的因果证据）；
> 脚本已修复为记录 `runtime_config` + 逐题 `rewritten_queries`、多查询走
> `QueryRewriter.rewrite_for_kb`、skip 题复用基准覆盖率并只清评估用户缓存。
> 要定这条线仍需用修复后的脚本重跑 20 题 `--answer --rounds 3`。
>
> **2026-12-25 复核整改（仍未重跑真实模型）**：`apply_cli_overrides` 先应用
> `--top-k`/`--skip-score` 并同步 `settings.processing.TOP_K`（修复报告记 7、问答链仍读 3）；
> `runtime_config` 记录 `kb_multi_query_rerank_max_subquery` 等变量；`RAGChain.run(runtime_holder=...)`
> 与 `kb_stage` 每轮记录实际改写查询、分数来源、rerank 降级与缓存命中；
> 缺字段/参数不一致/缓存命中的轮次会进入 `attribution.gaps` 并禁止给出阈值推荐。

> **2026-12-25 第二轮复核整改（仍未重跑真实模型）**：归因不再只比对字段，还要求
> 证明实验动作实际执行——记录 `rerank_branch`（`single`/`multi_max_subquery`/`rrf_fallback`/
> `rrf_no_rerank`/`dense_fallback`）与 `rerank_candidates`；`summarize_attribution` 分别统计
> 改写失败、未产出子查询、检索降级、重排回退、生成失败、缺轮次，并另列真正触发实验的
> 子集与 `experiment_not_triggered`（全轮未触发则禁止推荐）。`branch_groups_distinguishable`
> 可检查 A/B 两组实际分支是否真的不同。A/B 候选数等请求级参数已纳入缓存键
> （`collect_cache_params` 读取 A/B 覆盖），请求中途参数变化跳过写缓存；客户端刷新代次
> 改用含密钥摘要的 `client_generation`，与缓存身份分离。

> **2026-12-25 第三轮复核整改（仍未重跑真实模型）**：评测入口在无命中/实验未触发时
> 不再对 `None` 做数字格式化或字符串切片，仍写出 JSON；`round_attribution_gaps`
> 校验 `score_sources` 非空与重排分支/候选数有效（开关开启但分支/候选缺失记
> `rerank_not_executed`/`invalid_rerank_candidates`/`score_sources_missing`）；
> `runtime_config` 记录 `planned_rounds`，实际轮次不足记 `rounds_incomplete`；
> `branch_signature` 只比较实际分支与候选数，不再把完成轮次不同当成 A/B 可区分。
> 回归 `test_collect_section_scores.py` **51 passed**。

### P1-b 表格行切片带表头（2026-12-02 复核：诊断前提不成立，暂缓）

**原判断**：行块 `dense_score=0`，只能靠 sparse 进池，怀疑「表头与行分开切」。
**复核结果**：现行切分器**已经把表头写进行块正文**——
`chunking.py::_split_markdown_structured` 生成的是 `f"{header}\n{row}"`，
`_make_chunk` 还会把 `heading_path` 前置。离线复核 4 篇文档 834 块：
`backup-restore.md#1~#6` 的 RPO 表行正文明确含 `| 对象 | 备份方式 | RPO | RTO 目标 | 可重建 |`。

`trace_recall.py` 里的 `dense_score=0` 语义是**「没进 dense 通道 top-k」**
（字段缺省值就是 0），不是「embedding 相似度为 0」。因此不能用它证明行块不可被 dense 召回，
更不能据此改切片器 + 全量重灌。

**下一步（需要当前 embedding 服务 + Milvus，未做）**：单独测一次 dense 通道召回率——
把行块直接作为 query 的候选，看它是否进 top-k、相似度多少；区分「行块 embedding 弱」与
「dense 池太小/被长块挤掉」。测完再决定是否动切片，别先改再找证据。
注意：当前 embedding 走 registry 的 LM Studio（OpenAI 兼容），不是 Ollama；
评测脚本的 dense 实现尚未迁移，见 §4 开头的「工具口径漂移」。

### P1-c 重建 BM25 稀疏索引（2026-12-10 复核：已完成，勿重做）

**结论：词表在 2026-11-24 13:13 已经用本脚本 `--commit` 重建过。**
证据是脚本 `backup_vocab()` 自己生成的 `bm25_documents.json.bak.20261124-131346`——
该备份只出现在 `--commit` 路径，预演不会写。

旧文里的「`corpus_size=5` / 59 词 / 平均 3.9 非零维」是 **2026-11-09 的诊断快照**，
被当成当前状态抄进了台账。2026-12-10 实测（预演 + 直读 Milvus，全程只读）：

| 指标 | 旧文（11-09） | 当前实测（12-10） |
|---|---|---|
| `corpus_size` | 5 | **610** |
| 词表词数 | 59 | **3634**（avgdl 52.37） |
| 存量 sparse 平均非零维 | 3.9 | **40.5**（614 条，0 条为空，min 9 / max 173） |
| 重新拟合的结果 | — | 3676 词 / 40.6 非零维 |

「存量 40.5」与「旧词表重新编码存量 40.5」逐位吻合，说明**切片向量就用当前词表编码**，
不存在「词表换了、存量没重算」的错位。

功能验证（纯稀疏通道，不经改写/LLM）：`Milvus 端口` → 命中 5.1 / 5.2 Compose 服务说明（端口表）；
`备份 RPO` → 备份 Runbook §3.1/3.2；`会话消息 JSONB` → 6.4.1 `sessions.messages` 迁移。
`is_suspect(610, 614) = False`。

**因此不要执行 `--commit`**：重拟合只多 42 个词、+0.1 非零维，却会重写 614 条 sparse
并要求重启——零可测收益的行为变更，违反「没有 A/B 不动默认值」。
旧文「新块只能靠 dense 召回」的说法同时作废。

### P1-d `.trivyignore` 豁免到期（2026-12-02 已处理，红测转绿）

**已完成**：

1. `unstructured==0.27.34 → 0.27.37`、`filelock==3.32.7 → 4.3.2` 两处 pin 同时抬，
   `uv lock` 成功；filelock 4.3.2 修复 `CVE-2026-112940`，该条从 `.trivyignore` 删除；
2. 0.27.37 新增「首次解析 Word/文本时按需下载 `en_core_web_sm`」行为。不处理的话
   CI（`uv sync --frozen`）与离线容器会在运行时联网拉 GitHub。已把同一固定 wheel
   写入 `pyproject.toml` 直接依赖，`uv sync` 可从 lock 安装；
3. transformers 3 条 CVE 仍在：2026-12-02 重查 PyPI，4.x 仍无 4.57.7；
   mineru 4.3.0 仍要求 gradio>=6.21 → gradio 6.9.0 要求 aiofiles<25，
   与 `aiofiles==25.1.0` 硬冲突。约束链未松动，按季度续期到 `2027-03-15`；
4. `tests/test_trivyignore_check.py` 13 例全绿，`scripts/check_trivyignore.py` 报
   3 条 CVE、剩余 103 天。

**仍未做**：本机没有 trivy（扫描器未安装），未做升级后的真实 Trivy 复扫；
`unstructured` 升级影响的是 Word/PDF/HTML 解析，**需要一次文档重灌并比对块数/正文**
（MD 路径不经过 unstructured，4 篇 MD 仍是 834 块，可作反证）。

**2026-12-25 后续（依赖安全升级，仍未本机安装 trivy）**：`pypdf 6.21.4→7.2.0`、
`transformers 4.57.6→5.25.1`（连带 `tokenizers 0.23.3`、`huggingface-hub 2.8.0`、
`mineru[torch] 4.5.2`）、前端 `axios 1.23.0` / `dompurify 3.5.2` / `vite 8.3.7`；
上游约束已松动，`.trivyignore` 三项 transformers 豁免删除（文件移除，CI 不再传
`trivyignores`），`check_trivyignore.py` 保留供未来重新引入豁免时使用。
`uv lock --check`、后端全量 2260 passed / 118 skipped、前端 275 passed / typecheck /
lint / build 通过；真实 Trivy 复扫与 OCR 真实后端未在本机执行。

### P2-a `TOP_K=3` 与多查询的配额冲突

`TOP_K=3` 对「一个问题问两件事」太窄（会话题 `JSONB` 排第 4 被截）。
但 §7.15 已证明单靠放宽窗口会伤单点题。可行方向：**多查询时按子查询配额分配**（每条子查询
保 1 个位置），而不是全局抬 `TOP_K`——§7.16.2 的扩窗版已验证「不抢占原候选」的前提下
与基线等价，说明名额本身不是瓶颈，**排序才是**。

### P2-b `.env.prod` 的两项手工配置

`secrets`/`.env.prod` 不进 git，换环境或重建部署时要手动补：

- `KB_SECTION_EXPAND_TITLE_GAP=0.15`（此前追加被安全策略拦截，未写入）；
- `KB_SECTION_EXPAND_ENABLED=true`（若决定开整节回填）。

### P2-c 单节块数上限（治「巨节」，2026-12-02 已实现，默认关闭）

Q3 那类题会命中 43 块 / 8524 字符的巨节，`MAX_SECTIONS=5` 挡不住单节过大。
已加 `KB_SECTION_EXPAND_MAX_BLOCKS_PER_SECTION`（0=不限）：按节内距离升序保留最近的 N 块，
原地块始终在前、不会被截掉。默认 0，因为「截到几块」还没有 A/B 证据；
`tests/test_neighbor_expand.py` 三个边界用例（保留最近、0=不限、不丢原地块）。

### P3-a 生产库测试会话清理

ops-admin 名下 `2eaad5d5` / `11a0f1f2` / `6a99584e` 等测试会话，需 owner 点头后清。
不影响功能，只是列表脏。

### P3-b `title_generation` 是否并到 7B

`query_rewrite` 已测过（不值得，见 §3.5），`title_generation` 未测。它不在关键路径上，
优先级低；真要测，方法与 §7.16.1 相同（改路由 → 比上下文/耗时）。

### 明确不做

- 给表格类块统一加分（结构不是相关性证据，会伤 22 道题）；
- 把 `ε` 放大到能覆盖端口题的 0.84 gap（等于「表格永远第一」）；
- 继续在改写器/改写温度上打磨（§3.5 / §3.7 已证明收益≈0）。

## 5. 复现手册

### 5.1 题集

| 文件 | 题数 | 用途 |
|---|---|---|
| `backend/scripts/eval_questions/title_gap_holdout.json` | 10 | 第一批 holdout（已回放过，结论已固化） |
| `backend/scripts/eval_questions/title_gap_holdout_v2.json` | 10 | 第二批 holdout（与调参题无重叠） |
| 临时 8 题（`q_compound.json`） | 8 | 跨小节复合题，从上面两套里挑出来，用于多查询/配额/改写实验 |

**规矩**：改动闸门/阈值后，用**没参与调参**的题重跑，不要回放同一批。两套 holdout 的
结论已经写进文档，再回放只会把旧噪声当新证据。

### 5.2 脚本

| 脚本 | 用途 |
|---|---|
| `collect_section_scores.py` | 主评测：逐题输出小节分数、各阈值下的上下文规模与覆盖率；`--answer --rounds 3` 取平均，`--title-gap` / `--skip-score` / `--questions` 覆盖参数 |
| `trace_recall.py` | 召回诊断：候选池逐条摊开（重排/dense/sparse/RRF + 小节），对每个 fact 反查全库落点 |
| `compare_section_runs.py` | 把 A/B 两份 JSON 摊成题×组对照表，标出每题被谁挡下 |
| `analyze_rerank_table_bias.py` | 重排结构偏置：表行 vs 段落的分差、25 题 gap 分布、ε 策略模拟 |
| `reingest_documents.py` | 重灌单文档（预演默认不写，`--commit` 才落库） |

### 5.3 在容器里跑（本机直跑缺凭据）

DB/Redis/MinIO 密码通过 secrets 注入且不可读，本机直跑会失败。做法是把当前源码与脚本
复制进容器，网络与凭据沿用容器自身：

```bash
# 每次用**新目录**：/tmp/eval2 曾被旧文件的属主权限锁死，删不掉也覆盖不了
docker exec backend-prod sh -c "rm -rf /tmp/evalN; mkdir -p /tmp/evalN"
docker cp backend/src backend-prod:/tmp/evalN/src
docker cp backend/scripts/collect_section_scores.py backend-prod:/tmp/evalN/
docker cp backend/scripts/eval_questions/title_gap_holdout_v2.json backend-prod:/tmp/evalN/q2.json

MSYS_NO_PATHCONV=1 docker exec -w /tmp/evalN -e PYTHONPATH=/tmp/evalN \
  backend-prod /app/.venv/bin/python collect_section_scores.py \
  --questions /tmp/evalN/q2.json --kb <KB_ID> --answer --rounds 3 --title-gap 0.15
```

进程级覆盖开关不要改 `.env`，直接加 `-e KB_XXX=...` 即可（pydantic 会读环境变量）。

### 5.4 判读三条硬规矩

1. **上下文一字不差（块数 + 字符逐一相同）时，覆盖率差异只能是生成噪声**——不要当信号。
2. **单轮覆盖率噪声 ±0.33**，比较方案一律 `--rounds 3`；差异 <2 点不下结论。
3. **先看门禁次数**：`grep -c relevance_gate_suppressed`。它比覆盖率更早暴露「是不是打分层出事」。

## 6. 踩坑清单

| 坑 | 表现 | 正解 |
|---|---|---|
| 语义缓存骗人 | 改了配置答案不变 | 跑评测前清 `rag:semcache*`；`answer_with_threshold` 每轮自动清 |
| 重灌写入 0 块 | 文档 status=failed | 脚本进程不复用 Web 的在线 registry，必须先 `model_manager.load_from_db()`（已在 `main_async` 里修） |
| 诊断口径 ≠ 端到端 | 诊断显示 1/8 题跌破门禁，端到端 6/8 归零 | 端到端每次提问都重新改写，诊断复用了同一次改写。**要还原调用时序再下结论** |
| 覆盖率对次序不敏感 | ε 内对调后覆盖率不变，误判「策略无效」 | 覆盖率只看 top-3 集合；次序类改动用答级评估 |
| 表格行分数塌陷 | 长复合问句下同一行 0.031，子查询下 0.981 | 打分层解决（子查询取 max），排序层无解 |
| 容器内目录权限 | `rm: Permission denied` | 换新目录 `/tmp/evalN`，不要在旧目录上 `rm -rf` |
| 中文数字匹配 | 「至少三种字符」判不中「3 种」 | `normalize()` 已归一；写 facts 用短键（`32` / `3 步`），不要整句 |
| 重排分数被当相关性分 | 门禁清空、答「未找到」 | `rerank_fallback=True` 时分数是 RRF 量级（≈0.05），不能做门禁依据 |

## 7. 相关文件索引

| 内容 | 位置 |
|---|---|
| 逐次实验记录（§7.13~7.16） | [guide/deployment.md](../guide/deployment.md) |
| 重排结构偏置完整数据 | [benchmarks/rerank-table-bias-2026-11-30.md](../benchmarks/rerank-table-bias-2026-11-30.md) |
| 参数说明与默认值 | [guide/configuration.md](../guide/configuration.md) |
| 检索层实现 | `backend/src/services/{milvus_search,hybrid_search,vector_store,table_chunks,chunk_expand}.py` |
| 改写层实现 | `backend/src/services/query_rewriter.py` + `src/prompts/query_rewriter{,_kb}.txt` |
| 管线接线 | `backend/src/services/pipeline/{retrieval,kb_stage}.py` |
