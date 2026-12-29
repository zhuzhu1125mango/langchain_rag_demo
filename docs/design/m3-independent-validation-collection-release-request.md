# 真实 60 次采集放行申请（M3 下一批独立验证预登记 v1，review-pr133-135 整改及 review-pr134-135-v2 阻断项修复后）

> 性质：**放行申请**（`request_id = m3-ind-val-collection-request-2026-12-29-v1`），不是授权本身。
> 当前状态：`pending_independent_authorization`；`collection_allowed_now = false`；`real_collection_started = false`。
> 机器可读申请：`backend/tests/fixtures/m3_independent_validation_collection_request_v1.json`。
> 申请状态与独立授权记录分开保存：在独立复核方通过本次整改、维护者确认并另行签发独立授权记录（引用冻结哈希、
> A2 提交与证据摘要）之前，不得开始任何真实采集；本文件及申请中 `granted` 保持 false。

## 1. 申请依据（冻结底座，只读不改）

- 冻结预登记原件：`backend/tests/fixtures/m3_independent_validation_prereg_v1.json`
- `prereg_id`: `m3-ind-val-2026-12-29-v1`
- **LF 规范化 UTF-8 SHA-256**：`adf9f3510c971173e7a1dbbafad27ca6b20e52008ee60a801f33e0708a6a403b`
- 组件规范 JSON SHA-256：
  - `execution_order`：`547a2a4d238654e9157fe21262bfca24c3856dc9383af663b723addf15eb8da6`
  - `questions`：`988046b32aeaec31d2cddb99c9b327f996b9ebe510f5014208274532ea86220a`
  - `metrics_and_scoring`：`5c933bd49fab7315f77c6193a2dc5987b912c2f7346ef8fcf1d984378cf15b79`
- 快照 `snapshot_sha256`：`be01d96cc42d63cc761bad4b2b34f4ea9bf635ae6a5f16fb1b260d29f48d22e1`
- 模型注册表 SHA-256：`54fff238e819fac3ae8112c5ddd6282cb379e639cd491b01443ea467292eb845`
- 上述冻结原件保持只读；本申请不修改题目、评分依据、配额、轮次、执行顺序、默认 `TOP_K` 与冻结哈希。

## 2. 前置门禁完成情况（已按 review-pr133-135 整改及 review-pr134-135-v2 唯一阻断项修复并提交最终放行核验）

| 门禁 | 交付 | 状态 |
| --- | --- | --- |
| A1b 严格观测契约 v3 与四类反例 | PR #133（`feat/m3-a1b-observation-contract`，commit `93ff114b86016f567b1aa409de2b83831f9ca8c2`）已合并入 main，merge commit `3747783c850a516f7c42821b111820e8af020050` | 已合并；A1b 验收通过 |
| A2 60 单元离线确定性模拟演练 v2 | PR #134（`feat/m3-a2-validation-drill`，commit `8da17b365fb9a0413229114e98d90bb8b10977f4`，已合并入 main，merge commit `d416a8eeceba70b634e6d894cb9e3ab53cd3311a`，基于 `3747783`）；文档 `docs/design/m3-independent-validation-drill.md` | 已按 review-pr133-135 整改及 review-pr134-135-v2 唯一阻断项修复并合并，等待最终放行核验 |
| 演练确定性证据（仅模拟） | 原目录 `.local/project-assistant/m3-ind-validation-drill-sim-v2-20261229/`（14 个 JSON；旧目录 `m3-ind-validation-drill-sim-20261229/` 保留不覆盖）；新重跑目录 `.local/project-assistant/m3-ind-validation-drill-sim-v2-20261229-rerun/` 与既有 v2 归档 14/14 逐字节一致，故保留现有 14 项证据摘要；`simulated=true, real_collection_performed=false` | 已重跑核对逐字节一致并保留盲包/受控引用映射/批次封存绑定摘要 |

A1b 覆盖：整批缺失模板哈希、空哈希、登记实例与运行实例不一致、登记模型与运行身份映射四类反例，以及旧 A3 仅限历史查看模式。

A2 v2 整改覆盖（review-pr133-135 及 review-pr134-135-v2）：
- **统计前完整执行记录复验（review-pr134-135-v2 唯一阻断项）**：`compute_metrics` 接收完整执行文档、盲包、双映射、
  受控引用映射与标签原件，先按 `unblind_labels` 全流程重新校验批次绑定、封存材料、执行记录字节摘要与揭盲文档，
  仅使用通过校验的执行快照计算指标；新增四项回归反例，分别改动检索来源（移除第 3 步 MS-1 臂 6 切片 22）、回答正文
  （改为无引用文本并保留旧解析）、单元状态（第 30 步 failed→not_run）及引用解析结果（清空 resolved_citations），
  均在统计前被 `BlindProtocolError` 拒绝；正常档案重跑与既有 14 份 JSON 逐字节一致，指标不变。
- **P0 盲评身份与封存绑定**：发包前固定并单独保存 `blind-batch-binding.json`（批次标识、冻结计划、执行记录、盲包、
  盲评映射、受控引用映射摘要）；封存文件引用同一批次绑定；揭盲/统计前逐项校验材料摘要、60 个身份唯一性与冻结顺序
  一致；同题两臂交换、跨题错配、重复/缺失身份、旧包配新标签或统计前篡改均在揭盲或出指标前拒绝。
- **P1 实际正文引用与判据一致性**：回答正文、`end_event.sources` 与 `kb_results` 使用真实采集形状，引用解析复用正式
  `m3_04b_scoring.resolve_final_sources` / `resolve_citations`，只使用回答实际 `[n]` 并回连正文；双来源题离线反例覆盖
  无引用、仅引用一个来源、错误事实、缺少事实短语与未知编号；保留原始人工盲评标签，揭盲后另列按冻结
  `target_recall_at_k` 判据推导的 `derived_strict` 与 `retrieval_miss`（MS-1 臂 3 三步人工 partial 保留、派生 incorrect；
  检索齐全但只引用一个来源与缺事实短语均不混入 `retrieval_miss`），并分别报告两套分布与配对不一致计数。
- **P1 真实盲包兼容性**：结构白名单 + 明确元数据检查，正常换行、普通斜线 `P50/P95`、`ASR/TTS` 不再误判；每份盲评
  回答只对实际引用做局部连续重编号并同步更新展示来源，重复引用保持同一编号；正文与来源分别做路径脱敏（切片 11
  相对路径等脱敏为 `[路径已脱敏]`，不损失事实短语），原始编号↔原引用编号/切片/正文哈希的可逆映射保存在独立受控
  `blind-citation-map.json`（`secret=true`，摘要纳入批次绑定与封存）；单独 `[5]`、路径泄露、额外字段或引用编号
  不一致仍被拒绝。
- **P1/P4 联合离线复验**：基于合入 #133 后的最新 main，演练直接调用真实 v3 观测契约
  （`m3-04b-strict-observation-contract-v3` / 转换器 `m3-04b-comparison-v3`）与正式引用解析
  （`m3-04b-scoring-v2` / `final-sources-v1`）。`v3-incomplete-report.json` 保留默认注入场景计划分母 30/30
  （answered 28/26，6 项缺轮冲突）并被 validate 拒绝；`v3-full-simulation-report.json` 验证 60 全完成模拟观测的
  登记实例/生效模板哈希/模型注册表映射正向字段，但因 `source_kind="synthetic"` 被真实转换器拒绝对外归因；
  两份报告与 `v3-joint-validation.json` 归档，证明并非仅靠演练脚本自报守卫。原冻结 v1、题目、判据、执行顺序、
  默认 `TOP_K` 与授权开关均未改变。

## 3. 本次重跑演练证据摘要与绑定（新目录，不覆盖旧演练）

目录：`.local/project-assistant/m3-ind-validation-drill-sim-v2-20261229/`（14 个文件，SHA-256 如下，全部记录于申请与
`drill-manifest.json.files_sha256`）：

| 文件 | SHA-256 |
| --- | --- |
| `blind-batch-binding.json` | `c9a627d8b107dae5561254de524c4c0f8e6de9b4fb9991d603083e92805f9849` |
| `blind-citation-map.json` | `69f679c65c21d36c3e3d0b742dc2a5d75cbc657807bde9d376b5bc4c1101c1dd` |
| `blind-mapping.json` | `5ed7eaa43d0951745e52166e56834c26d10ffe86b8781d99e2d6f13a52087c89` |
| `blind-packet.json` | `2a865eb1ee1cb40afdc68419dfc31a1403f0c1a78e4047caac12c62c84d6ae01` |
| `derived-strict-labels.json` | `0b50f2f8a78eb0d2a223f43be5ebb16e0d259b2fad531d2a8823d8fcdb363671` |
| `drill-manifest.json` | `6bc30f1614538eedec0e3c23668f74d376410838c2a2003b357e9ee234766266` |
| `manual-labels-seal.json` | `281e51e396e6d6158b7679b9613a7577cd128d9eb74e7e2019e5a217b205aa91` |
| `manual-labels.json` | `4644c1949b9a2ad1bd12ed21539b89cdd982fb0e7587a83d5d0315ebe68bb2d5` |
| `metrics-report.json` | `fc133666fa054d456ff4980aa57b18d88f73422e050c3d02f20d130c209c8bec` |
| `unblinded-labels.json` | `31bbcc378e11d9605eef17de51b369e0deb351270ba87a3d7b41b169fc9f9cb7` |
| `unit-records.json` | `6f64728d2e3f0cfa69bbf1915c7673c477a6034d5048b8b22837f45852125825` |
| `v3-full-simulation-report.json` | `c6dceee54e634681ff834dad178eab0f3e082195262013f4990c8b3476b708c9` |
| `v3-incomplete-report.json` | `5cdc1e5dcac06bd2ea54f5552b63953c39aadf146e4e59bd58c06e478f23150c` |
| `v3-joint-validation.json` | `f7f658bfc490e2f87b5747ebf34aab68f8619a4bf1b350f39d674242852e97de` |

额外绑定关系（`evidence_binding`）：批次标识 `m3-ind-batch-3f1e0606fdecb4a5`；盲包摘要
`2a865eb1ee1cb40afdc68419dfc31a1403f0c1a78e4047caac12c62c84d6ae01`；受控引用映射摘要
`69f679c65c21d36c3e3d0b742dc2a5d75cbc657807bde9d376b5bc4c1101c1dd`；批次绑定摘要
`c9a627d8b107dae5561254de524c4c0f8e6de9b4fb9991d603083e92805f9849`；`manual-labels.json` 规范化标签摘要
`e15d7fcd361dbde50992db709449a81deb757bd49309e3d7e4232695c1644dc1`（封存件与揭盲记录共同绑定）；
`manual-labels.json` 字节 SHA-256 `4644c1949b9a2ad1bd12ed21539b89cdd982fb0e7587a83d5d0315ebe68bb2d5`；
其余文件摘要见上表。旧演练档案未修改、未覆盖。

## 4. 申请放行的采集范围（严格按冻结预登记）

- 总计 **60 次计划调用**：baseline `top_k=3` 30 次 + variant `top_k=6` 30 次；10 道冻结题目 × 3 轮；每对 `pair_id`
  两臂顺序与整体顺序直接读取冻结 `design.execution_order`（不重新生成、不修改）。
- 单一切换变量：仅 `top_k`（`baseline_arm_top_k=3` / `variant_arm_top_k=6`）；**不修改仓库默认 `TOP_K`**。
- 模型：chat `qwen3.5-4b`、embedding `text-embedding-qwen3-embedding-0.6b`，严格绑定冻结模型注册表 SHA-256 与登记
  实例/运行实例一致性。
- 独立隔离环境：独立分支、工作树、实例、数据卷与账号；**禁止操作本人 P1-03 七天试用的数据卷、账号、正文、导出文件
  与运行实例**。
- 采集过程要求（与冻结预登记一致）：失败、守卫拒绝、缺轮单元在 calls 中原样保留并保留在计划分母，不替换、不补跑；
  `not_run` 单列；覆盖率与异常率并报；盲评材料仅含 `blind_id`、题目、回答与局部连续引用编号的脱敏展示来源
  （不含臂/TOP_K/切片排名/原始顺序/路径），发包前固定批次绑定，全部盲评完成并封存 `manual_labels.json`
  （记录字节 SHA-256 并引用同一批次绑定）后才允许揭盲；自动正则与自动引用解析仅作辅助交叉核验，不覆盖人工盲评标签；
  揭盲后按冻结检索未命中判据另列派生 strict 结果，不静默改写原人工标签。

## 5. 明确禁止事项

- 不修改冻结预登记原件、题目、评分依据、轮次或冻结执行顺序；
- 不按既有五题调整提示词；
- 不修改默认 `TOP_K`；
- 不隐藏、替换、补跑或从计划分母剔除失败/守卫拒绝/未运行单元；
- 不覆盖旧演练档案，不把模拟演练数值或 synthetic 证据当真实结果发布，不发布正式因果结论；
- 不触碰 P1-03 七天试用数据卷、账号、正文、导出文件与运行实例；
- 不启动 VIS-11A、P2+、M4/M5、语音与数字人。

## 6. 请求签发的独立授权记录

独立复核方需另行签发**独立授权记录**（与放行申请、冻结预登记原件分文件保存），至少包含：

1. 类型 `independent_authorization_record`；
2. 引用冻结 LF SHA-256 `adf9f3510c971173e7a1dbbafad27ca6b20e52008ee60a801f33e0708a6a403b`、
   `request_id = m3-ind-val-collection-request-2026-12-29-v1` 与 A2 最终提交
   `8da17b365fb9a0413229114e98d90bb8b10977f4`（合并提交 `d416a8eeceba70b634e6d894cb9e3ab53cd3311a`）；
3. 引用盲包摘要 `2a865eb1ee1cb40afdc68419dfc31a1403f0c1a78e4047caac12c62c84d6ae01`、受控引用映射摘要
   `69f679c65c21d36c3e3d0b742dc2a5d75cbc657807bde9d376b5bc4c1101c1dd`、批次绑定摘要
   `c9a627d8b107dae5561254de524c4c0f8e6de9b4fb9991d603083e92805f9849`、封存标签字节摘要
   `4644c1949b9a2ad1bd12ed21539b89cdd982fb0e7587a83d5d0315ebe68bb2d5` 及 14 文件演练证据摘要；
4. 授权范围（60 次、30/臂、冻结顺序、top_k=3/6、模型注册表哈希）与限制条件；
5. 授权人身份/角色与日期；
6. 明确 `granted: true` 的生效声明（在本记录签发前保持 `granted: false` / `collection_allowed_now: false`）。

本申请提交最终复核后不执行任何真实采集；需独立复核通过、维护者确认并单独签发授权记录后，再按冻结顺序启动真实
60 次采集。