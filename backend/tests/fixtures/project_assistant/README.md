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

- `qa_acceptance_v1.jsonl`：M2-04 服务端引用解析/拒绝规则集（9 例，合成 `fixture-v1`，`suite=citation_parser`），覆盖 T02/T07/T12/T14 的有效/多引用、未知 ID 拒绝并保留有效证据、无引用/无证据返回未知、注入抵抗与未选证据拒绝；每例含反例与 `verification` 标注，测试见 `backend/tests/test_project_assistant_qa_acceptance.py`。该集合只证明引用规则，不证明生成质量。
- `qa_live_v1.jsonl`：M2-04 真实问答验收集（30 题，合成 `qa-live-v1`，`suite=live_qa`），每题标注可核查事实 `required_facts`、禁止结论 `forbidden_claims`、是否必须拒答 `requires_refusal`，并附 `reference_answer` 与反例；用于真实本地模型评测脚本与离线自检（参考答案必须通过、反例必须失败），覆盖配置默认/冲突、版本一致、容器与服务、探测可达、测试记录、交接撤销/失效/注入、缺证据拒答与有效引用+明确未知。禁止结论匹配会忽略同一分句内被否定限定的出现（如“无法确认一致性”不算声称“一致”，“不能说明部署已成功”不算声称成功），分号/逗号后的肯定断言仍判失败；冻结题集，不改题/不放宽判据/不删失败样本（SHA-256 `d0b22753ebde6fc1965100b00450d05a96f5cefb688006e2c92d4e55ed8306d2`）；2026-12-26 真实 `qwen3.5-4b` 评测校准后 26/30，4 题模型真实错误保留（见 `.local/project-assistant/m2-04-live-eval.md`）。
- `qa_validation_v1.jsonl`：M2-06 独立验证集（24 题，合成 `qa-validation-v1`，`suite=validation_qa`），四类各 6 题：版本比较（含一致正向与不一致/缺项负向）、当前 HEAD 绑定（含显式 `current_head` 一致/不一致与缺项）、源码默认值 vs 运行生效值（含运行观察/生效快照正向与模板负向）、部署声明 vs 运行观察（含冲突/不可比较/仅声明/一致正向）。每题含 `verification`、`reference_answer` 与反例；离线测试要求参考答案原始与最终均通过、反例原始失败，四类负向反例至少各有一例被 certainty 拦截并转为正确保守回答。2026-12-26 M2-06a 整改修正 VAL-01 参考答案措辞（不凭哈希差断言不包含）与其禁止正则过宽问题；该集合已参与过规则校准，只作回归集，不再当作盲测泛化证据。
- `qa_blind_v1.jsonl`：M2-06a 盲测集（20 题，合成 `qa-blind-v1`，`suite=blind_qa`），五类各 4 题：版本比较、当前 HEAD 绑定、源码默认值 vs 运行生效值、部署声明 vs 运行观察、证据不足拒答（含模板 active 状态、配置键不对应、同配置多值歧义、交接记录缺少批准人、探测缺响应时间、落后提交数不可推断）。生成后冻结（SHA-256 `2e76afc1810ad600d0c8009318ee403b1888e09d133f7014b804f1da81614607`），未按真实模型结果修改判据或样本；用于独立真实评测，不计入调优回归。
- 真实评测脚本 `backend/scripts/eval_project_assistant_qa.py`：默认跑 `qa_live_v1` + `qa_validation_v1` + `qa_blind_v1`，`--rounds` 默认 3；默认按时间+模型写入 `.local/project-assistant/runs/` 不覆盖已有报告，显式 `--out` 已存在必须 `--overwrite`，模型调用失败写入 `*.failed-<时间>.json` 不覆盖成功报告；`--expect-model qwen3.5-4b --expect-registry database` 在跑题前核对模型/注册表；报告记录 git 提交、题集哈希、逐题逐轮原始/最终回答、按套件分层指标；`--replay <报告>` 用当前实现离线重评分并单独输出 `mode=replay_offline`。
- `report_evidence_contract.json`：报告证据契约夹具（取自 M2-05 演示报告结构），供前端 `projectReport.spec.ts`/`ProjectQaPanel.spec.ts` 与后端 `test_project_assistant_qa_evidence.py` 共用，验证报告→前端请求→后端清洗→模型消息的版本/容器/测试/配置/合成标记字段逐项一致。
