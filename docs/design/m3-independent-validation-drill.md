# M3 下一批独立验证预登记 v1：60 单元离线确定性模拟演练（A2 v2 整改）

对应独立复核 `review-ea42911` 的 A2 要求、`review-pr133-135` 整改要求（P0 盲评身份与封存绑定、
P1 实际正文引用与判据一致性、P1 真实盲包兼容性、P1/P4 联合离线复验）及 `review-pr134-135-v2`
的统计前完整执行记录复验要求。本文档只描述**离线模拟演练**；
冻结预登记原件 `backend/tests/fixtures/m3_independent_validation_prereg_v1.json` 保持只读，
`collection_allowed_now=false`，未执行任何真实采集，未修改题目、评分依据、配额或冻结执行顺序。

## 1. 冻结底座与边界

- 冻结预登记 LF 规范化 UTF-8 SHA-256：`adf9f3510c971173e7a1dbbafad27ca6b20e52008ee60a801f33e0708a6a403b`。
- 演练脚本运行前重新计算该哈希并校验 `collection_allowed_now is False`、`baseline_arm_top_k=3`、
  `variant_arm_top_k=6`、`execution_order` 恰为 `sequence 1..60`；不匹配（包括副本被篡改）直接拒绝。
- 冻结快照真实切片正文来自 `git show 8d8bf73:docs/design/personal-agent-roadmap.md`，经正式
  `m3_04b_scoring.reconstruct_markdown_chunks` 重建后，将预登记引用的 8 个切片（1、11、22、32、33、34、35、36）
  保存为 `backend/tests/fixtures/m3_independent_validation_referenced_chunks_v1.json`；脚本加载时逐片校验
  正文 SHA-256 与冻结预登记 `referenced_chunk_text_sha256` 全部一致（8/8）。
- 脚本：`backend/scripts/m3_independent_validation_drill.py`（纯标准库 + 仓内正式评分/适配模块；
  不导入网络库、不启动进程、不调用模型、不连接任何运行实例、不读写试用数据卷；无墙上时钟，
  v3 报告 `converted_at` 归一化为固定模拟值，输出字节完全确定）。
- 演练档案只写入显式 `--out` 指定的独立新目录；CLI 默认拒绝写入非空目录，不覆盖既有档案。
  本次整改的联合复验归档于 `.local/project-assistant/m3-ind-validation-drill-sim-v2-20261229/`（新目录，
  原 `m3-ind-validation-drill-sim-20261229/` 保留不动；`review-pr134-135-v2` 整改后重跑至新目录
  `.local/project-assistant/m3-ind-validation-drill-sim-v2-20261229-rerun/`，14 个 JSON 与既有 v2 归档逐字节一致）。

运行方式：

```bash
python backend/scripts/m3_independent_validation_drill.py \
  --out .local/project-assistant/m3-ind-validation-drill-sim-v2-20261229
```

## 2. 预声明场景注入（按冻结 sequence，不按结果事后选择）

| 注入类型 | 冻结 sequence / pair | 单元身份 | 结果 |
| --- | --- | --- | --- |
| 缺轮/未运行 | 58 / `r3-CR-1` | 臂 6 · CR-1 · 第 3 轮 | `not_run`（无 attempt，不补跑） |
| 缺轮/未运行 | 59 / `r3-MS-2` | 臂 3 · MS-2 · 第 3 轮 | `not_run`（无 attempt，不补跑） |
| 运行失败 | 30 / `r2-AS-2` | 臂 6 · AS-2 · 第 2 轮 | `failed`（`simulated_http_503_timeout`） |
| 实例切换 | 23、24 / `r2-MS-2` | 臂 6、臂 3 | 观测 `m3-ind-sim-B` ≠ 期望 `m3-ind-sim-A`，守卫 `instance_mismatch` 拒绝 |
| 规则哈希漂移 | 45 / `r3-CR-2` | 臂 6 · CR-2 · 第 3 轮 | 生效模板哈希 ≠ 该题冻结期望值，守卫 `rule_hash_mismatch` 拒绝 |

守卫还检查 `semantic_cache_enabled is False` 与运行身份 `resolved_model_id=qwen35-4b`（模拟占位，非真实实例）；
同一题目的生效规则模板哈希跨臂跨轮一致，10 道题各不相同；raw/gate 与 Trace 侧模拟观测一致。

结果分布（计划分母固定 60 = 每臂 30）：

| 臂 | planned | attempted | completed | failed | guard_rejected | not_run | 完成覆盖率 | 执行覆盖率 | 异常率/计划 | 异常率/尝试 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 臂 3（baseline `top_k=3`） | 30 | 29 | 28 | 0 | 1 | 1 | 28/30 = 0.933333 | 29/30 = 0.966667 | 1/30 = 0.033333 | 1/29 = 0.034483 |
| 臂 6（variant `top_k=6`） | 30 | 29 | 26 | 1 | 2 | 1 | 26/30 = 0.866667 | 29/30 = 0.966667 | 3/30 = 0.100000 | 3/29 = 0.103448 |
| 合计 | 60 | 58 | 54 | 1 | 3 | 2 | 54/60 = 0.900000 | 58/60 = 0.966667 | 4/60 = 0.066667 | 4/58 = 0.068966 |

## 3. 预先约定的分母与报告口径

- **未运行单列**：`not_run` 单元在 `metrics.coverage.not_run_units` 逐条列出
  `sequence/pair_id/question_id/arm_top_k/round/status/reason_code`；不补跑、不换题、不从计划分母剔除。
- **未完成单元不赋人工标签**：`failed / guard_rejected / not_run` 在盲评材料中标记 `reviewable=false`
  （无回答、无引用、无 label/flags），不计入 strict correct 分子，但在分类分布中以
  `not_assessed.{failed,guard_rejected,not_run}` 显式计数，每类计划分母恒为 6（2 题 × 3 轮）。
- **覆盖率与异常率并报**：覆盖率同时报告 `completed/planned`、`attempted/planned`、`completed/attempted`；
  异常率同时报告 `(failed+guard_rejected)/planned` 与 `(failed+guard_rejected)/attempted`，并单列
  `not_run/planned`；禁止只报完成样本而隐去失败、拒绝或未运行。
- **人工盲评标签与冻结判据派生严格标签分开报告**：`strict_correct_by_category` 保留原始人工 blind label
  （不静默改写）；另在 `derived_strict_by_category` / `derived-strict-labels.json` 按冻结
  `target_recall_at_k` 判据输出 `derived_strict_label` 与 `retrieval_miss`：answer 类必需目标切片未全部进入
  `kb_results` 的已完成单元记 `derived_strict=incorrect` + `retrieval_miss`（人工原标签保留在 `human_label`）。
  检索齐全但仅引用一个来源（如 MS-1 臂 6 第 3 轮 seq48）不标 `retrieval_miss`，保留人工 `partial`；
  检索齐全但回答缺少事实短语（MS-2 臂 6 第 3 轮 seq60）同样保留人工 `partial`、`retrieval_miss=false`。
- 上述口径写入演练档案 `predeclared_policies` 并随指标报告输出。

## 4. 指标（全套冻结指标，模拟数值仅供协议验证，不构成真实结论）

| 指标 | 臂 3 | 臂 6 | 分母口径 |
| --- | ---: | ---: | --- |
| `correct_refusal_rate` | 10/12 = 0.833333 | 9/12 = 0.750000 | 4 道 refusal 题 × 3 轮 = 12 计划单元；仅 `label=correct` 且无 `false_affirmation` 计入 |
| `false_affirmation_rate` | 2/12 = 0.166667 | 1/12 = 0.083333 | 同上计划分母；`false_affirmation` flag |
| `citation_support_strict_rate` | 12/18 = 0.666667 | 15/18 = 0.833333 | 6 道 answer 题 × 3 轮 = 18 计划单元；正式 `resolve_citations` 只解析回答实际 `[n]` 并回连 `end_event.sources`/`kb_results`，引用均在 allowed、覆盖全部 required、对应冻结来源正文含 `fact_checks.phrase` |
| `foreign_contamination_rate` | 1/6 = 0.166667 | 0/6 = 0.000000 | 2 道 adjacent_stage 题 × 3 轮 = 6 计划单元；自动检测（正式解析到的禁用来源或禁用标签提及）∪ 人工盲评 `foreign_contamination` |
| `strict_correct_by_category`（人工盲评） | 合计 correct 20 | 合计 correct 23 | 每类 2 题 × 3 轮 = 6 计划分母，细分 correct/partial/incorrect/not_assessed；原始人工标签不改写 |
| `derived_strict_by_category`（冻结判据派生） | 合计 correct 20；`multi_source_facts` 中 3 个 `retrieval_miss` 的 partial 记 incorrect | 合计 correct 23 | 同上计划分母；仅检索未命中派生项改变 strict 标签，原标签仍保留在 `human_label` |
| `target_recall_at_k` | 13/18 = 0.722222 | 16/18 = 0.888889 | answer 题 18 计划单元；全部必需目标切片进入 `kb_results`（检索诊断；未命中不豁免） |
| `paired_discordant_counts`（派生严格） | b=2（baseline correct / variant not） | c=5（variant correct / baseline not） | 30 个 `pair_id`；n=7，精确二项双侧 p=0.453125（探索性，不发布正式因果结论） |
| `paired_discordant_counts_human_blind`（原始人工盲评） | 同上 b=2 / c=5 / n=7 / p=0.453125 | 同上 | 另列，不静默改写人工盲评 |

人工盲评分类明细（计划分母均 6）：

| 类别 | 臂 3（correct / partial / incorrect / not_assessed） | 臂 6（correct / partial / incorrect / not_assessed） |
| --- | --- | --- |
| `missing_evidence` | 5 / 0 / 1 / 0 | 6 / 0 / 0 / 0 |
| `adjacent_stage` | 4 / 2 / 0 / 0 | 5 / 0 / 0 / 1 failed |
| `paraphrase` | 5 / 1 / 0 / 0 | 6 / 0 / 0 / 0 |
| `multi_source_facts` | 1 / 3 / 0 / 2（1 guard_rejected + 1 not_run） | 3 / 2 / 0 / 1 guard_rejected |
| `correct_refusal` | 5 / 0 / 1 / 0 | 3 / 0 / 1 / 2（1 guard_rejected + 1 not_run） |

`derived_strict_by_category` 与人工盲评的唯一差异：臂 3 `multi_source_facts` 从
`1 correct / 3 partial / 0 incorrect / 2 not_assessed` 派生为
`1 correct / 0 partial / 3 incorrect / 2 not_assessed`，对应 `retrieval_miss_units` 的 sequence 4、25、47
（MS-1 臂 3 三轮，必需切片 22 未进入 `kb_results`；`human_label=partial` 保留，`derived_strict_label=incorrect`，
`retrieval_miss` flag）；其余类别派生值不变。

**两个来源必须同时命中**：MS-1 要求切片 1 与 22 同时引用且正文分别含对应事实短语；回答正文、`end_event.sources`
与 `kb_results` 采用真实采集形状，引用解析全部通过正式 `m3_04b_scoring.resolve_final_sources` /
`resolve_citations` 完成，只使用回答实际编号并回连正文。臂 3 三轮检索缺切片 22：
人工盲评 `partial`（`missing_required_fact` + `citation_unsupported`）并派生 strict `incorrect`/`retrieval_miss`。
臂 6 第 1、2 轮原回答实际引用编号为 `[2]` 与 `[5]`（检索上下文位置 2/5 对应切片 1/22），正式解析回连双来源后
人工盲评 `correct`；第 3 轮检索齐全但只引用切片 1，仍保留 `partial` 且 `retrieval_miss=false`。
MS-2 第 3 轮臂 6（seq60）回答实际引用 `[2][3]` 对应切片 32/34，但缺最后来源事实短语，人工盲评 `partial`、
`missing_required_fact`，`retrieval_miss=false`。旧反例序号 29、49、60 的正文与引用数组不一致问题已消除
（回答均非空，协议解析编号与正文实际标记、解析结果一致）。双来源题离线反例另覆盖无引用、仅引用一个来源、
错误事实、缺少事实短语、未知编号（`[9]` 不伪造来源、记 `（引用编号无法解析）` 且 strict 关联失败）。

## 5. 盲评身份、批次绑定与封存后揭盲（P0 整改）

- 盲评打乱使用独立固定种子 `BLIND_SHUFFLE_SEED=20261330`（与冻结执行顺序种子分离），生成 `B001..B060`；
  盲序不等于原 `sequence` 顺序，且臂标签不与 `blind_id` 单调相关；固定种子可复现。
- **批次绑定**：发包前由 `build_batch_binding` 固定并单独保存 `blind-batch-binding.json`，记录不可猜测/确定性
  批次标识 `batch_id`、冻结预登记 LF SHA-256、冻结计划 canonical SHA-256、题目 canonical SHA-256、
  执行记录文件 SHA-256、盲包 SHA-256、盲评身份映射 SHA-256、受控引用映射 SHA-256（均对确定性归档字节取
  SHA-256）。`seal_manual_labels` 记录的封存件同时引用 `batch_binding_sha256` 及上述各摘要。
- **签发前/揭盲前验证**：`unblind_labels` 验证封存记录存在且引用当前批次绑定、`manual_labels.json` 字节
  SHA-256、盲包/映射/引用映射/执行记录摘要逐项匹配，60 个身份唯一、无重复/缺失、与冻结
  `execution_order` 逐项一致（`blind_id` 覆盖 `B001..B060`），盲包题目/可评审状态与映射/执行记录一致，
  回答实际引用编号与盲包展示来源局部连续编号逐项一致。`compute_metrics` 接收完整执行文档、盲包、双映射、
  受控引用映射与标签原件，先按 `unblind_labels` 全流程重新校验批次绑定、封存材料、执行记录文件摘要与揭盲
  文档一致性（仅使用通过校验的执行快照计算指标），并核对揭盲记录摘要、封存标签规范化摘要与冻结计划身份；
  任何未封存、篡改、交换、错配、旧包配新标签，或统计前对执行记录中检索来源、回答正文、状态、引用解析结果
  的变更均抛 `BlindProtocolError` 被拒绝。
- 反例覆盖：同题两臂映射交换（复现旧报告 B028/B015 问题）、跨题错配（即使伪造重算 binding/seal 仍被结构
  校验拒绝）、重复/缺失身份、不同盲包种子配新标签（旧包配新标签）、伪造封存、揭盲后/统计前修改 records
  或执行身份，以及统计阶段分别改动检索来源（移除第 3 步 MS-1 臂 6 切片 22）、回答正文（改无引用文本保留旧解析）、
  单元状态（第 30 步 failed→not_run）与引用解析结果（清空 resolved_citations）。封存前与封存后篡改拒绝逻辑保持不变。

## 6. 真实盲包兼容性与引用重编号（P1 整改）

- `blind-packet.json` 顶层与条目采用**结构白名单**：顶层仅 `schema/simulated/blind_review_only/batch_id/note/items`；
  条目仅 `blind_id/question/reviewable/answer/citations`；引用条目仅 `index/text`（不暴露 `chunk_index`、
  原编号、文档 ID、排名、路径、实例等）。校验不再对全包 JSON 做子串扫描，正常换行、普通斜线、
  `ASR/TTS`、`P50/P95` 等内容不再误判；额外字段、未脱敏路径、非局部连续引用编号、回答实际 `[n]` 与展示来源
  不一致、不可评审条目携带回答/引用仍会被拒绝（独立 `[5]` 因与局部来源不一致而被拒绝）。
- **正文与来源分别脱敏**：`sanitize_blind_text` 只替换路径型片段（`../`/`./`/`~/` 开头、绝对 POSIX/Windows 路径、
  多级相对路径、带仓库/文档扩展名的文件名，如 `../../backend/src/services/account_service.py`、
  `docs/design/personal-notes.md`、`project-assistant-followup.md`）为 `[路径已脱敏]`，保留换行、普通斜线
  `P50/P95`、`ASR/TTS` 等非路径文本；冻结切片 11 的展示来源已脱敏且预登记事实短语变更前后保留一致。
  测试覆盖真实切片换行、普通斜线、相对路径、`[5]` 及重复引用。
- **局部连续重编号与受控可逆映射**：每份盲评回答按回答正文中旧引用编号首次出现顺序映射为 `1..k` 连续编号，
  重复引用保持同一编号（如 PP-2 臂 6 首轮两次引用同一来源 → 两次 `[1]`、展示来源仅一份，映射记录
  `occurrences=2`）；展示来源仅列实际被引用来源并同步脱敏；原始编号→原引用编号/`document_id`/`chunk_index`/
  正文哈希/展示哈希/出现次数/是否路径脱敏等可逆关系记录于独立受控 `blind-citation-map.json`（标记
  `secret=true`，摘要纳入批次绑定与封存）。例如 MS-1 臂 6 首轮原回答 `[2][5]` 在盲包中变为 `[1][2]`，
  映射保留原编号 2/5 对应切片 1/22；AS-2 臂 3 第 3 轮原文按 `[2][1]` 出现，盲包按首次出现重编号为
  `[1](切片34)、[2](切片32)`。
- 模拟盲评 `simulated_blind_review(packet, prereg)` 仅输入盲包与冻结判据，输出只按 `blind_id` 记录标签与 flags，
  不含臂/题号/pair/顺序。

## 7. 联合离线复验：真实 v3 观测契约 + 正式引用解析（P1/P4）

- 基于合入 PR #133 后的最新 `main`（merge commit `3747783`），演练脚本直接调用真实
  `backend/scripts/convert_m3_04b_to_comparison.py` 的 `build_comparison_report` /
  `validate_comparison_report`（`contract_mode="strict"`、契约版本 `m3-04b-strict-observation-contract-v3`、
  转换器版本 `m3-04b-comparison-v3`）以及 `m3_04b_scoring`（评分 `m3-04b-scoring-v2`、来源解析
  `final-sources-v1`），不再自行实现观测检查或占位引用解析。
- 生成两套纯离线模拟证据并归档完整 v3 报告（`converted_at` 归一化为固定模拟值）：
  1. `v3-incomplete-report.json`：默认注入场景（54 completed / 1 failed / 3 guard_rejected / 2 not_run），
     raw 每臂 29 次调用、corrected 54 行、Trace 54 份；计划分母保持 30/30（answered 28/26），结果行 30，
     转换器自身记录 6 项缺轮冲突与缺失观测 incomparable reason，`validate_comparison_report` 拒绝；
  2. `v3-full-simulation-report.json`：另行构造 60 单元全部完成的纯模拟证据用于验证 v3 严格观测字段正向
     接受路径——真实 v3 识别 `trace_and_raw_observed`、登记实例 `m3-ind-sim-A` 与 preflight/Trace 实例一致、
     10 道题生效模板哈希完整且同题唯一、冻结模型注册表映射 `qwen35-4b → qwen3.5-4b`（`matched_route=answer`）、
     无 strict 证据缺口；但因 `source_kind="synthetic"` 被真实转换器明确记录非真实来源冲突并
     `is_clean_real=false`，`validate_comparison_report` 拒绝（模拟证据不得伪装 real）。
  3. 真实 v3 反向篡改校验：在完整模拟证据副本上分别篡改单个 Trace/raw 观测的 `app_instance_id` 与
     同题 `effective_prompt_template_sha256`，真实 v3 转换器分别捕获“多个实验实例”与“同题生效模板哈希
     跨臂/跨轮不一致”冲突并拒绝，证明并非仅靠演练脚本自报守卫。
- `v3-joint-validation.json` 记录契约/转换器/评分/来源解析版本、上述两套报告摘要、模型注册表映射核验、
  引用解析检查（54 个已完成单元状态全部 `ok`，回答实际编号与 `resolve_citations` 输出一致）及篡改校验结果。
- 所有模拟结果仅用于验证协议与门禁，不构成真实模型结论；演练不触碰本人 P1-03 七天试用环境、不调用真实模型、
  不写默认 `TOP_K`。

## 8. 档案文件与复现

演练档案（14 个确定性 JSON，SHA-256 全部记录于 `drill-manifest.json.files_sha256`）：

| 文件 | 作用 |
| --- | --- |
| `unit-records.json` | 60 个计划单元执行记录（回答、`end_event.sources`、`kb_results`、正式引用解析、守卫状态） |
| `blind-batch-binding.json` | 发包前固定的批次标识与冻结计划/执行记录/盲包/映射/引用映射摘要 |
| `blind-packet.json` | 匿名盲评包（局部连续编号 + 脱敏展示来源） |
| `blind-mapping.json` | 受控 blind_id → 冻结身份映射（secret） |
| `blind-citation-map.json` | 受控局部引用编号↔原引用编号/切片/正文哈希可逆映射（secret） |
| `manual-labels.json` | 模拟盲评标签封存件（仅 blind_id，blind_only=true） |
| `manual-labels-seal.json` | 标签字节 SHA-256、计数与批次绑定摘要引用 |
| `unblinded-labels.json` | 封存后揭盲记录（原始人工盲评标签） |
| `derived-strict-labels.json` | 按冻结判据推导的 derived_strict 与 retrieval_miss（保留人工原标签） |
| `metrics-report.json` | 指标、覆盖率/异常率、两套分类分布、retrieval_miss 单列与预声明口径 |
| `v3-joint-validation.json` | 联合离线复验摘要（v3 契约 + 引用解析 + 篡改校验） |
| `v3-incomplete-report.json` | 默认场景真实 v3 转换器输出报告 |
| `v3-full-simulation-report.json` | 60 全完成模拟观测真实 v3 转换器输出报告（仍因 synthetic 被拒归因） |
| `drill-manifest.json` | 档案清单、摘要与 `simulated=true` / `real_collection_performed=false` / `network_used=false` / `collection_allowed_now=false` |

重复运行（含 CLI 两目录比对）逐字节一致；CLI 对非空输出目录默认拒绝写入。

## 9. 与后续放行申请的关系

本次 A2 v2 整改与联合离线复验通过仅表示离线协议、盲评绑定、真实盲包兼容性、评分/引用解析及 v3 观测契约
联调可用；不改变冻结预登记 `collection_allowed_now=false`，也不代表已授权真实 60 次采集。真实采集仍需在
独立复核本整改（最终复核）通过后，另行提交引用冻结 LF SHA-256、新 `#134` 提交与最新演练证据摘要的独立授权申请，
经维护者确认后单独签发独立授权。采集阶段不得按既有五题调整提示词，不得修改冻结预登记原件、题目、判据、
执行顺序或默认 TOP_K。