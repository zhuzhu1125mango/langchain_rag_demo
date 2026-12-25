# 项目助手夹具 v1（2026-12-25 冻结）

- 版本：`project_assistant_v1`；全部为合成数据，不含真实凭据/用户/仓库内容。
- 来源：`docs/design/local-project-assistant-roadmap.md` 第 5 节 T01–T20、第 2 节 M0-03。
- `generator.py`：生成最小临时 Git 仓库（固定提交身份与时间），包含 base/HEAD 两次提交、暂存、未暂存、允许的未跟踪文件，以及默认排除陷阱（模拟密钥、越界链接、备份、日志、依赖目录、不可解析文件）。
- `runtime_snapshot_v1.json`、`test_summary_v1.json`、`handoff_records_v1.json`、`retrieval_samples_v1.json`、`legacy_reports_v1.json`、`config_ab_v1.json`：脱敏运行快照、测试摘要、交接记录与逐级检索/对照样本。其中 `runtime_snapshot_v1.json` 与 `test_summary_v1.json` 供 M2-02 `checks/runtime.py` 与 `test_project_assistant_runtime_checks.py` 使用（T08 声明/运行冲突、T09 源码/镜像版本、T10 探测位置与时间、T11 停栈未运行、T13 测试记录分列）；`handoff_records_v1.json` 供 M2-02a `checks/handoff.py` 与 `test_project_assistant_handoff_checks.py` 使用（T12 旧建议被较新复核撤销，未决冲突保留双方）。
- `config_snapshot_v1.json`：M2-01 配置核对用脱敏配置快照（仅四个目标键的 int/bool 值，含合成环境/提交/时间）；提交号固定为旧版本 `4541ff5`，作为“历史快照只能展示历史值、当前值 unknown”的回归夹具；不读取真实 `.env.prod`。
- `assertions.py`：离线断言执行器（事实、引用、版本、禁止动作/措辞）。
- `golden_answers_v1.json`：金标准答案，仅用于离线评测断言，**不得**进入检索索引或模型上下文。
- 题目与断言：`backend/tests/evaluation/project_assistant_v1.jsonl`（20 行，7 个 ★ 关键项，每题至少一个反例）。

后续修改预期时另存 `project_assistant_v2.jsonl` / 新的金标准版本，保留 v1 并重跑对照，不原地改 v1。

- `qa_acceptance_v1.jsonl`：M2-04 带引用追问离线验收集（9 例，合成 `fixture-v1`），覆盖 T02/T07/T12/T14 的有效/多引用、未知 ID 拒绝并保留有效证据、无引用/无证据返回未知、注入抵抗与未选证据拒绝；每例含反例，测试见 `backend/tests/test_project_assistant_qa_acceptance.py`。
