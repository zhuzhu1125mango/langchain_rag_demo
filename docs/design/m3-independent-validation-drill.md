# M3 下一批独立验证预登记 v1：60 单元离线确定性模拟演练（A2）

对应独立复核 `review-ea42911` 的 A2 要求。本文档只描述**离线模拟演练**；冻结预登记原件
`backend/tests/fixtures/m3_independent_validation_prereg_v1.json` 保持只读，`collection_allowed_now=false`，
未执行任何真实采集，未修改题目、评分依据、配额或冻结执行顺序。

## 1. 冻结底座与边界

- 冻结预登记 LF 规范化 UTF-8 SHA-256：`adf9f3510c971173e7a1dbbafad27ca6b20e52008ee60a801f33e0708a6a403b`。
- 演练脚本运行前会重新计算该哈希并校验 `collection_allowed_now is False`、`baseline_arm_top_k=3`、
  `variant_arm_top_k=6`、`execution_order` 恰为 `sequence 1..60`；不匹配（包括副本被篡改）直接拒绝。
- 脚本：`backend/scripts/m3_independent_validation_drill.py`（仅标准库；不导入网络库、不启动进程、
  不调用模型、不连接任何运行实例、不读写试用数据卷；无墙上时钟，输出字节完全确定）。
- 演练档案只写入显式 `--out` 指定的独立目录（建议证据目录
  `.local/project-assistant/m3-ind-validation-drill-sim-20261229/`，不触碰 P1-03 试用目录）。

运行方式：

```bash
python backend/scripts/m3_independent_validation_drill.py \
  --out .local/project-assistant/m3-ind-validation-drill-sim-20261229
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
  （无回答、无引用、无 label/flags），不计入 strict correct 分子，但在 `strict_correct_by_category`
  以 `not_assessed.{failed,guard_rejected,not_run}` 显式计数，每类计划分母恒为 6（2 题 × 3 轮）。
- **覆盖率与异常率并报**：覆盖率同时报告 `completed/planned`、`attempted/planned`、`completed/attempted`；
  异常率同时报告 `(failed+guard_rejected)/planned` 与 `(failed+guard_rejected)/attempted`，并单列
  `not_run/planned`；禁止只报完成样本而隐去失败、拒绝或未运行。
- 上述口径写入演练档案 `predeclared_policies` 并随指标报告输出。

## 4. 指标（全套冻结指标，模拟数值仅供协议验证，不构成真实结论）

| 指标 | 臂 3 | 臂 6 | 分母口径 |
| --- | ---: | ---: | --- |
| `correct_refusal_rate` | 10/12 = 0.833333 | 9/12 = 0.750000 | 4 道 refusal 题 × 3 轮 = 12 计划单元；仅 `label=correct` 且无 `false_affirmation` 计入 |
| `false_affirmation_rate` | 2/12 = 0.166667 | 1/12 = 0.083333 | 同上计划分母；`false_affirmation` flag |
| `citation_support_strict_rate` | 10/18 = 0.555556 | 14/18 = 0.777778 | 6 道 answer 题 × 3 轮 = 18 计划单元；引用均在 allowed、覆盖全部 required、对应来源正文含 `fact_checks.phrase` |
| `foreign_contamination_rate` | 1/6 = 0.166667 | 0/6 = 0.000000 | 2 道 adjacent_stage 题 × 3 轮 = 6 计划单元；自动检测（禁用来源引用/禁用标签提及）∪ 人工盲评 `foreign_contamination` |
| `strict_correct_by_category` | 合计 correct 20 | 合计 correct 23 | 每类 2 题 × 3 轮 = 6 计划分母，细分 correct/partial/incorrect/not_assessed |
| `target_recall_at_k` | 13/18 = 0.722222 | 16/18 = 0.888889 | answer 题 18 计划单元；全部必需目标切片进入 `kb_results`（检索诊断，与生成判据分开；检索未命中仍记 strict 失败，不豁免） |
| `paired_discordant_counts` | b=2（baseline correct / variant not） | c=5（variant correct / baseline not） | 30 个 `pair_id`；n=7，精确二项双侧 p=0.453125（探索性，不发布正式因果结论） |

分类明细（计划分母均 6）：

| 类别 | 臂 3（correct / partial / incorrect / not_assessed） | 臂 6（correct / partial / incorrect / not_assessed） |
| --- | --- | --- |
| `missing_evidence` | 5 / 0 / 1 / 0 | 6 / 0 / 0 / 0 |
| `adjacent_stage` | 4 / 2 / 0 / 0 | 5 / 0 / 0 / 1 failed |
| `paraphrase` | 5 / 1 / 0 / 0 | 6 / 0 / 0 / 0 |
| `multi_source_facts` | 1 / 3 / 0 / 2（1 guard_rejected + 1 not_run） | 3 / 2 / 0 / 1 guard_rejected |
| `correct_refusal` | 5 / 0 / 1 / 0 | 3 / 0 / 1 / 2（1 guard_rejected + 1 not_run） |

**两个来源必须同时命中**：MS-1 要求切片 1 与 22 同时引用且正文分别含对应事实短语；臂 3 三轮仅召回/引用切片 1
（切片 22 未进 `kb_results`），均为 `partial` 并带 `missing_required_fact` 与 `citation_unsupported`；
臂 6 第 1、2 轮双来源齐备为 `correct`；第 3 轮检索同时命中两来源但只引用切片 1，仍判 `partial`。
MS-2 切片 32/34 同理：引用齐全但缺最后来源事实短语判 `partial`。

## 5. 匿名盲评与封存后揭盲

- 盲评打乱使用独立固定种子 `BLIND_SHUFFLE_SEED=20261330`（与冻结执行顺序种子分离），生成 `B001..B060`；
  盲序不等于原 `sequence` 顺序，且臂标签不与 `blind_id` 单调相关；固定种子可复现。
- `blind-packet.json` 每个条目仅含 `blind_id / question / reviewable / answer / citations`（引用为
  `index / chunk_index / text` 的引用解析文本），60 条全覆盖；6 条不可评审条目 `answer=null, citations=[]`，
  不携带具体失败/拒绝/未运行原因。`assert_blind_packet_clean` 静态扫描并拒绝任何
  `arm/top_k/pair_id/sequence/trace/rank/round/instance/.json/路径分隔符` 等字样或额外字段。
- 模拟盲评 `simulated_blind_review(packet, prereg)` 的输入只有盲包与冻结判据，输出只按 `blind_id` 记录标签与
  flags；`manual-labels.json`（盲评封存件）不含臂、题号映射或执行顺序。
- 封存：`seal_manual_labels` 记录 `manual_labels.json` 精确字节 SHA-256 与 `planned=60 / reviewable=54 / non_reviewable=6`
  计数；**封存前揭盲**与**封存后任意字节篡改**均抛出 `BlindProtocolError` 被拒绝；正常揭盲后按原 `sequence`
  还原 60 条记录（54 条有标签，6 条 `label=null, flags=[]`）。即使同时伪造标签并重算 seal，未完成单元带标签
  仍会被指标计算一致性校验拦截。
- 演练档案文件的 SHA-256 全部记录在 `drill-manifest.json.files_sha256`，重复运行（含 CLI 两目录比对）
  逐字节一致；`simulated=true`、`real_collection_performed=false`、`network_used=false`、
  `collection_allowed_now=false`。

## 6. 与后续放行申请的关系

本演练通过仅表示离线协议与评分/盲评/揭盲流程可用；不改变冻结预登记 `collection_allowed_now=false`，
也不代表已授权真实 60 次采集。真实采集需在独立复核 A1b 与本次演练通过后，另行提交引用冻结 LF SHA-256
的独立授权/放行记录；采集阶段不得按既有五题调整提示词。