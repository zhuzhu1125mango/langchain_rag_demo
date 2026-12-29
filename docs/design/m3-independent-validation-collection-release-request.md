# 真实 60 次采集放行申请（M3 下一批独立验证预登记 v1）

> 性质：**放行申请**（`request_id = m3-ind-val-collection-request-2026-12-29-v1`），不是授权本身。
> 当前状态：`pending_independent_authorization`；`collection_allowed_now = false`；`real_collection_started = false`。
> 机器可读申请：`backend/tests/fixtures/m3_independent_validation_collection_request_v1.json`。
> 在独立复核方签发独立授权记录（引用冻结哈希）之前，不得开始任何真实采集。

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
- 上述冻结原件保持只读；本申请不修改题目、评分依据、配额、轮次、执行顺序与冻结哈希。

## 2. 前置门禁完成情况

| 门禁 | 交付 | 状态 |
| --- | --- | --- |
| A1b 严格观测契约 v3 与四类反例 | PR #133（`feat/m3-a1b-observation-contract`，commit `93ff114`） | 已提交，等待独立复核 |
| A2 60 单元离线确定性模拟演练 | PR #134（`feat/m3-a2-validation-drill`，commit `5de8987`）；文档 `docs/design/m3-independent-validation-drill.md` | 已提交，等待独立复核 |
| 演练确定性证据（仅模拟） | 本地目录 `.local/project-assistant/m3-ind-validation-drill-sim-20261229/`；`manual-labels.json` SHA-256 `55c91ec251a025c86bd1e4fc1924a33b0c68edfc2922cf29525c411704299621` | 已生成，`simulated=true, real_collection_performed=false` |

A1b 覆盖：整批缺失模板哈希、空哈希、登记实例与运行实例不一致、登记模型与运行身份映射四类反例，以及旧 A3 仅限历史查看模式。
A2 覆盖：缺轮、失败与守卫拒绝保留计划分母、实例切换、规则哈希漂移、多来源题双来源同时命中、盲包匿名性、封存后揭盲、未运行单列、覆盖率与异常率并报。

## 3. 申请放行的采集范围（严格按冻结预登记）

- 总计 **60 次计划调用**：baseline `top_k=3` 30 次 + variant `top_k=6` 30 次；10 道冻结题目 × 3 轮；每对 `pair_id` 两臂顺序与整体顺序直接读取冻结 `design.execution_order`（不重新生成、不修改）。
- 单一切换变量：仅 `top_k`（`baseline_arm_top_k=3` / `variant_arm_top_k=6`）；**不修改仓库默认 `TOP_K`**。
- 模型：chat `qwen3.5-4b`、embedding `text-embedding-qwen3-embedding-0.6b`，严格绑定冻结模型注册表 SHA-256 与登记实例/运行实例一致性。
- 独立隔离环境：独立分支、工作树、实例、数据卷与账号；**禁止操作本人 P1-03 七天试用的数据卷、账号、正文、导出文件与运行实例**。
- 采集过程要求（与冻结预登记一致）：失败、守卫拒绝、缺轮单元在 calls 中原样保留并保留在计划分母，不替换、不补跑；`not_run` 单列；覆盖率与异常率并报；盲评材料不含臂/TOP_K/切片排名/原始顺序/路径，全部盲评完成并封存 `manual_labels.json`（记录字节 SHA-256）后才允许揭盲；自动正则仅作辅助交叉核验，不覆盖人工盲评标签。

## 4. 明确禁止事项

- 不修改冻结预登记原件、题目、评分依据、轮次或冻结执行顺序；
- 不按既有五题调整提示词；
- 不修改默认 `TOP_K`；
- 不隐藏、替换、补跑或从计划分母剔除失败/守卫拒绝/未运行单元；
- 不把本次模拟演练数值当真实结果发布，不发布正式因果结论；
- 不触碰 P1-03 七天试用数据卷、账号、正文、导出文件与运行实例；
- 不启动 VIS-11A、P2+、M4/M5、语音与数字人。

## 5. 请求签发的独立授权记录

独立复核方需另行签发**独立授权记录**（与冻结预登记原件分文件保存），至少包含：

1. 类型 `independent_authorization_record`；
2. 引用冻结 LF SHA-256 `adf9f3510c971173e7a1dbbafad27ca6b20e52008ee60a801f33e0708a6a403b` 与 `request_id = m3-ind-val-collection-request-2026-12-29-v1`；
3. 授权范围（60 次、30/臂、冻结顺序、top_k=3/6、模型注册表哈希）与限制条件；
4. 授权人身份/角色与日期；
5. 明确 `granted: true` 的生效声明（在本记录签发前保持 `granted: false` / `collection_allowed_now: false`）。

本申请提交后不执行任何真实采集；收到独立授权并完成独立复核意见整改（如有）后，再按冻结顺序启动真实 60 次采集。