# M3 下一批独立小样本验证预登记（设计冻结 v1，未采集）

> 状态：**设计已冻结，尚未执行任何真实模型采集**。冻结文件：`backend/tests/fixtures/m3_independent_validation_prereg_v1.json`（LF 规范化 UTF-8 SHA-256：`adf9f3510c971173e7a1dbbafad27ca6b20e52008ee60a801f33e0708a6a403b`）。
>
> **采集放行条件（硬门禁）**：A0a、A1a 合入 main 并经独立复核确认保护整改通过后，方可另行授权执行真实采集。`collection_allowed_now=false` 写入冻结文件并由完整性测试锁定。

## 1. 目的与边界

- A3 固定五题回归已正式通过，保留 Q2 K3 检索未命中（目标切片 rank=4 未进 TOP_K=3）的失败事实。对已有五题**停止继续调提示词**，默认 `TOP_K=3` 不改，不提前发布 M3 正式因果结论。
- 本预登记针对 A3 暴露出的五类泛化风险：**缺失证据（2 题）、相邻阶段（2 题）、同义提问（2 题）、多来源事实（2 题）、正确拒答（2 题，含错误前提纠正）**，共 10 个全新问题（不复用原五题题干）。
- 模型、嵌入、注册表、快照文档与切片数全部冻结（沿用同一冻结知识库文档 `be01d96c…`、65 切片，模型 `qwen3.5-4b`，Embedding `text-embedding-qwen3-embedding-0.6b`），保证实验只改变预登记的自变量。
- 10 题是小样本预登记检查，不能替代大规模功效分析；不据此提前承诺跨场景通用结论。

## 2. 单变量、配对轮换顺序与样本量

- 两臂唯一变化开关：`TOP_K`（baseline=3，variant=6，仅实验后端环境变量设置，仓库默认 `TOP_K=3` 不变）。
- 每题 × 每臂 × 3 轮 = 60 个计划单元（每臂 30 次）。
- **配对轮换顺序**：`pair_id = r{round}-{question_id}`，同题同轮两臂构成匹配对；使用 `random.Random(20261229)` 在每轮打乱题目顺序，并在每个配对内随机决定 `[3,6]` 或 `[6,3]` 谁先执行。冻结的 60 步 `execution_order` 已写入 JSON，并由完整性测试用同一种子重算核对（30 对中首个执行臂分布均衡）。
- 采集隔离：独立实验 Redis 实例（非共享 `redis-dev`、非个人试用 Redis），实验后端 `SEMANTIC_CACHE_ENABLED=false`，两臂后端重启时沿用同一 `APP_INSTANCE_ID`（适配器实例一致性绑定要求），采集器显式传 `--expected-instance-id` 并由 A0a 守卫在一切写入前核验。

## 3. 判据口径、盲评与指标（冻结）

- **标签**：每单元给出 `correct / partial / incorrect` 与 flags（`false_affirmation`、`wrong_refusal`、`citation_unsupported`、`foreign_contamination`、`missing_required_fact`、`retrieval_miss` 等）。
- **盲评**：生成固定 `blind_id` 映射后评审仅看 `blind_id`、题目、回答与引用解析文本（隐藏 TOP_K 臂标签）；60 个计划单元全部评审完并封存 `manual_labels.json` 后才合并臂标签。所有失败/超时/守卫拒绝/未运行样本**原样保留在 `calls` 中并计入计划分母**，不换题、不补跑掩盖失败。
- **核心指标**（详见冻结 JSON `metrics_and_scoring.metrics`）：
  1. `correct_refusal_rate`（refusal 4 题，12 轮/臂：盲评 correct 且无 `false_affirmation`）；
  2. `false_affirmation_rate`（refusal 4 题，12 轮/臂：错误肯定/接受错误前提比例，越低越好）；
  3. `citation_support_strict_rate`（answer 6 题，18 轮/臂：最终引用来源均在允许集合内、多来源题必须同时覆盖两个必需来源切片且各来源正文包含对应事实短语，引用编号按 `end_event.sources` + `resolve_citations` 解析）；
  4. `foreign_contamination_rate`（相邻阶段 2 题，6 轮/臂：混入相邻对象标签或引用禁用来源的比例）；
  5. 五类各自 strict 计数（分母固定 6/臂）与配对不一致计数 `b/c`（精确二项检验仅作探索参考）。
- **检索与生成分开报告**：另报 `target_recall_at_k`（目标切片是否进入 `kb_results`）解释检索未命中，但检索未命中单元仍记 strict 失败，不豁免。
- 自动正则（如拒答提示词、`false_affirmation_patterns`、引用切片匹配）只做辅助交叉核验，**绝不自动覆盖人工盲评标签**。

## 4. 停止规则与防调优约束

每个臂严格按冻结顺序执行一遍即停；任何因看到本集结果而修改的提示词或规则，必须另起新预登记与新样本，旧结果原样保留为只读档案。完整性测试：`backend/tests/test_m3_independent_validation_prereg.py`（锁定 LF 哈希、禁止提前采集标志、类别配额、引用集合约束与配对顺序重算）。
