# 文档索引

> 命名与组织方式参考 Django / Vue / FastAPI 等项目惯例：核心参考置于顶层，其余按性质分目录；文件名使用小写 kebab-case。

## 目录与命名规则

| 目录 | 职责 | 归档/流转规则 |
|---|---|---|
| 顶层（`architecture.md`、`api.md`、`FINAL-REPORT.md`、`HANDOFF.md`、`HANDOFF-2026-12-13.md`、`HANDOFF-2026-12-24.md`） | 核心参考；`FINAL-REPORT.md` 是结项说明（是什么 / 做到了什么 / 没做什么），2026-11-07 冻结；**交接按轮次各留一份、旧档顶部互指不覆盖**：`HANDOFF-2026-12-24.md` 是**最新一轮**（2026-12-13~12-24 Docker 磁盘治理与现状总览：按需启停、vhdx 17.76 GB、踩坑；§8 附 2026-12-24 审查修复：模型停用/外部降级、缓存隔离、删除并集校验、续传、dense 门禁、模型发现、tiktoken、评测脚本口径）；`HANDOFF-2026-12-13.md` 是上一轮（2026-12-10~12-13 复核：P1-c 作废、代码默认值≠生产生效值）；`HANDOFF.md` 是主线（2026-11-24~12-09 检索调优：结论 / 方法论 / 失误） | 代码结构或接口变更时必须同步更新；结项说明不再改；每轮交接新建一份并把旧文顶部的「最新」指针前移，接手入口只指向最新一份 |
| 顶层 `project-status.md` | **已归档**的跳转页，全文见 `archive/project-status-2026-11-07.md` | 不再更新（保留原路径以免旧链接 404） |
| `guide/` | 操作指南（部署、开发、监控、备份/回滚/容量） | 与实际操作流程保持一致，流程变更即更新 |
| `design/` | 设计文档（对标 RFC），一文一事 | 遵循「设计先行 → 确认后实施」；实施完成后回写实施记录章节并更新状态；完全落地且不再单独演进后可移入 `archive/` |
| `archive/` | 归档（一次性报告、已完结文档） | 只读封存，不再更新；文件名可带日期后缀 |

**命名**：小写 kebab-case，见名知义（如 `env-isolation-and-workflow-refactor.md`）。

## 写作约定（2026-11-08 定，适用于除 `archive/` 外的全部文档）

这三条不是文风问题，是**这个项目真实翻过车的地方**：一份文档里同时有实测数字和没量过的判断，
读者没法区分，最后连实测的那部分也不被信了。

### 1. 实测数字必须带口径

写「恢复 22s」时，必须能指出这是怎么量的：命令、报告链接，或同段落里说明样本规模。
没有口径的数字等于没写——它不能复现，也不能用来判断"是不是变慢了"。

- ✅ `PG 915MB/60 万行 → 备份 46s、恢复 22s（scripts/scale_rto_drill.sh MODE=pg，结果见 docs/benchmarks/rto-scale-2026-11-05.md）`
- ❌ `恢复很快，几十秒`

### 2. 判断句要么给口径，要么标「（未测）」

性能/容量/规模类判断，**不许**用「可接受 / 性能足够 / 不会成为瓶颈 / 足够快」这类词
代替测量。确实只能估的，写成：

> 单用户 1 万会话下的列表响应（未测）：预计在 100ms 量级，依据是索引覆盖了 `(user_id, updated_at)`。

标「（未测）」不是免责声明，是告诉读者这条结论还需要什么才能成立。

`scripts/check_docs_claims.py` 会扫这几个词（只扫结论类文档，`archive/` 与 `audit/` 除外），
CI 里在 `lint` job 第一步执行。词表刻意很短：误报多了就没人看，反而更糟。

### 3. 「完成」= 有可执行的验收

写「已实现 / 已修复」时，要能指出验收方式：一条测试、一个脚本、一次实测。
只有"看起来能跑"的，写「已接上（未验证）」。

**CI 覆盖边界**：CI 跑 lint / 单测 / 集成 / 构建；**演练脚本与 `/health/e2e` 不在 CI 里**
（托管 runner 起不了完整栈）。CI 绿不等于演练过——反过来，演练失败不会让 CI 变红，
这是刻意的取舍，写在 [development.md](guide/development.md) 与 README 的验证段。

**设计文档状态规范**（头部必须有一行 `> 状态：`，与 `docs/README.md` 状态表双向同步）：

| 状态 | 含义 |
|---|---|
| 草稿 | 设计编写中，未定稿 |
| 待确认 | 设计定稿，等待确认后实施 |
| 部分实施 | 部分条目落地；文档内须逐项标注进度（如 ✅） |
| 已实施 | 全部落地；注明完成日期，实施记录回写文档末尾 |
| 已归档 | 移入 `archive/`，不再维护 |

## 目录结构

```
docs/
├── README.md            # 本索引
├── architecture.md      # 架构总览：服务拓扑、RAG 决策管线、代码地图
├── api.md               # API 参考：全部接口说明
├── FINAL-REPORT.md      # ★ 结项说明（2026-11-07）：是什么 / 做到了什么 / 没做什么 / 遗留风险
├── HANDOFF.md           # ★ 交接（2026-11-24~12-09 主线）：检索调优结论 / 方法论 / 失误
├── HANDOFF-2026-12-13.md # ★ 交接（2026-12-10~12-13 复核轮）：P1-c 作废 / 默认值≠生产值 / 踩坑
├── HANDOFF-2026-12-24.md # ★ 最新一轮交接（2026-12-13~12-24）：Docker 磁盘治理 / 按需启停 / 项目现状总览
├── project-status.md    # 已归档跳转页 —— 全文见 archive/project-status-2026-11-07.md（417 行台账，冻结）
├── e2e-verification-2026-11-03.md # 端到端真机验证报告（10 个真实问题、4 好/2 偏/4 差、两个缺陷）
├── articles/            # 对外可读的长文（叙事性，非规范文档）
│   └── silent-failures.md   #   删除可对账 / 失败可判定 / 断连可续（参考实现的技术叙事）
├── audit/               # 对抗性检查与审计报告（假设声称是假的，去证伪）
│   ├── adversarial-2026-11-07.md  # 结项后对抗检查：6 项不成立 + 8 项不足与方案（含 sessions 索引缺失）
│   ├── plan-2026-11-07.md         # 8 项不足的整改排期（A/B/C 三批 + 可穿插的工程债）
│   └── answer-side-2026-11-12.md  # 答案侧核查：抖动来源与三条被数据否掉的修法
├── benchmarks/          # 评测与实测数据（结论 + 可复现的 JSON）
│   ├── quality-and-cost-2026-11-04.md  # 汇总页：四份评测收成一页，含「不显著不写成结论」的口径
│   ├── retrieval-baseline-2026-11-02.md    # 90 题合成集基线（hit@5 0.869 / MRR@5 0.739）
│   ├── channel-ab-2026-11-02.md            # 通道 A/B（10 个臂）
│   ├── channel-ab-2026-11-10.md            # 生产索引上复跑通道 A/B
│   ├── channel-fusion-2026-11-02.md        # 融合策略 + McNemar 显著性
│   ├── stage-probe-2026-11-03.md           # 真实文档逐级探针：概览题丢在哪一级（24 题 / 6 个修法）
│   ├── stage-probe-2026-11-10.md           # 泛问逐级探针：加宽重排窗口反而更差
│   ├── trace-inventory-2026-11-10.md       # 生产轨迹盘点：73 条撑不起 100 题评测集
│   ├── prod-probe-2026-11-10.md            # 生产索引 24 题探针：与本地夹具逐位一致
│   ├── relevance-gate-2026-11-10.md        # 低置信兜底被数据否掉，改为给拒答加留痕
│   ├── fold-expand-2026-11-11.md           # 表格行级折叠：收益约半道题，默认关闭
│   ├── table-selection-2026-11-11.md       # 表格感知选择的两个动作都被证伪
│   ├── table-combo-2026-11-11.md           # 折叠与邻块回填互补，含上下文成本实测
│   ├── neighbor-expand-2026-11-12.md       # 邻块回填：与折叠同开 0.681，接进生产但默认关
│   ├── rto-scale-2026-11-05.md             # 真实规模 RTO：PG 915MB/22s、Milvus 2 万向量/29~33s、MinIO 195MB/18s
│   ├── ui-baseline-2026-12-27.md           # UI/UX 基线（VIS-4A）：场景夹具、首屏指标、7 项基线缺陷与复现命令
│   └── perf-baseline.md                    # 性能基线与夜间回归：量什么、怎么判、红了怎么查（附 perf-baseline.json）
├── guide/               # 操作指南
│   ├── deployment.md    #   部署（开发/生产环境）
│   ├── configuration.md #   配置（env 文件加载机制、核心参数、端口）
│   ├── development.md   #   开发与测试（含踩坑记录）
│   ├── fault-injection.md #  故障注入演练：三类注入、判据、六次假通过的复盘
│   ├── docker-disk-reclaim.md # Docker 磁盘回收（构建缓存 / 悬空镜像 / 卷 / vhdx 压缩；两轮实测）
│   ├── monitoring.md    #   监控运维（指标、告警、处置）
│   ├── quickstart-verification-2026-11-04.md # 干净目录复现验证记录（7 轮，找出 7 处问题）
│   └── backup-restore.md #  备份 / 恢复 / 回滚 / 容量与演练（运维 Runbook）
├── design/              # 设计文档（对标 RFC），状态见下表
│   ├── improvement-roadmap.md
│   ├── rag-enhancement.md
│   ├── intent-router-upgrade.md
│   ├── search-optimization.md
│   ├── price-trustworthiness.md
│   ├── llm-wiki-compile.md
│   ├── env-isolation-and-workflow-refactor.md
│   ├── chat-latency-and-model-config.md
│   ├── frontend-test-plan.md
│   ├── semantic-cache.md
│   ├── severe-fixes.md
│   ├── agent-evolution.md
│   ├── agent-ab-evaluation.md
│   ├── agent-maturity-gap-analysis.md
│   ├── agent-eval-trace.md
│   ├── agent-guardrails-hitl.md
│   ├── security-multitenancy-hardening-2026-10.md
│   ├── ui-visual-polish-2026-10.md
│   ├── zhilan-ui-ux.md
│   ├── zhilan-ui-ux-execution.md
│   ├── model-provider-registry-2026-10.md
│   ├── evolution-roadmap-2026-10.md
│   ├── evolution-research-2026-09.md
│   ├── wiki-navigable-workspace.md
│   ├── e1-navigable-lookup-gap.md
│   ├── retrieval-tuning-status.md
│   ├── product-direction-2026-12-07.md
│   ├── p4-local-model-protocol-plan.md      # P4 真实本地模型（LM Studio/Ollama）协议接入方案（草稿，默认关闭，未接真实模型）
│   ├── p4-local-protocol-synthetic-acceptance.md # P4 合成素材验收集说明与 AC-01~15 验收清单
│   ├── p4-local-protocol-fixtures/          # P4 完全合成 JSON/YAML 夹具、manifest 与离线校验脚本
│   ├── local-project-assistant-roadmap.md
│   ├── personal-agent-roadmap.md
│   ├── personal-notes.md
│   ├── personal-notes-prototypes.html
│   ├── project-assistant-followup.md
│   ├── project-assistant-credibility.md
│   ├── learning-loop-wiring.md
│   ├── prod-schema-drift-repair.md
│   ├── wiki-link-metadata-edges.md
│   └── special-projects-2026-09.md
└── archive/             # 归档（一次性报告、已收官计划）
    ├── code-review-2026-08.md      # 代码审查报告（已全部修复）
    ├── code-review-2026-09.md      # 代码审查报告（4 项阻断问题已修复；文档漂移已全量回写）
    ├── code-review-2026-09-23.md   # 代码审查报告（P0×1 + P1×5 + P2×17；P1 已修复入库）
    ├── code-review-2026-09-24.md   # 代码审查报告（已全部修复：W1~W6 全部落地）
    ├── fix-plan-2026-09-24.md      # 四份评审综合修复计划（2026-09-29 收官，78 项 P2 全部落账）
    ├── project-readthrough-2026-09-30.md  # 项目通读报告（2026-09-30 只读代码审查）
    ├── self-check-2026-11-04.md    # 项目自检报告（收尾后对抗性核对；查出 CI 红、测试未隔离、生产无管理员）
    ├── project-status-2026-11-07.md # 项目状态台账全文（417 行，P0-1~P2-3 全部条目 + DEPLOY 记录 + 红线表），结项冻结
    ├── README-dev-2026-11-07.md    # 旧版开发向 README 全文（三种启动方式逐步说明、脚本参数、项目结构树）
    └── direct-model-switch-plan-2026-10-03.md  # 直答模型切换与 A/B 验证（已完结计划，2026-10-15 归档）
```

## design/ 文档状态表

| 文档 | 状态 | 说明 |
|---|---|---|
| [personal-agent-roadmap.md](design/personal-agent-roadmap.md) | 执行中 | P1-03 持续试用与开发并行。M3 事故已收尾。个人记录、记忆、创作、定期整理、语音与数字人分阶段推进。 |
| [v2-personal-delivery-plan.md](design/v2-personal-delivery-plan.md) | 待确认 | 下一批交付建议。优先手动选材成稿，分开验证记忆、图片、删除与本地生成。 |
| [personal-notes.md](design/personal-notes.md) | 实施中 | P1-00 个人随笔契约与交互设计（2026-12-28）：盘点账号/权限/记忆/存储/删除/模型/追踪现状；定义个人空间隔离、不可变修订、标签、事件时间与时区、游标 API、导出/删除与文章段落来源版本关系；附三视图交互原型 [personal-notes-prototypes.html](design/personal-notes-prototypes.html)、PA01–PA06 合成正反例及 §9 隐私整改补充（幂等不落敏感响应、整账号导出仅个人 JWT、待清理持久化任务、历史迁移 `b1c2d3e4f5a6`、P1-01a 降级保留非敏感索引与 409 重放语义、P1-02a/b 草稿保护/重试冻结/双凭据仅 JWT）；P1-02 正式视觉方向与实现见 [personal-notes-p1-02-ui.md](design/personal-notes-p1-02-ui.md)。 |
| [personal-notes-p1-02-ui.md](design/personal-notes-p1-02-ui.md) | 已复核（正式页面已实现并完成可靠性整改） | P1-02 个人空间视觉前置设计与复核单；`review-7461925` B3 有条件通过允许正式 Vue 开发，`review-89030a4` 视觉通过；正式页面 `/personal/notes`（PR #107）保留纸感正文、品牌蓝、手机优先与桌面时间线方向，移除原型说明/演示标记；PR #109 补草稿保护、重试冻结快照、版本一致性与沉浸阅读。 |
| [zhilan-ui-ux.md](design/zhilan-ui-ux.md) | 部分实施 | VIS-4 至 VIS-11 视觉与交互方案（2026-12-27 确认）：蓝/湖青品牌、双主题、涟漪动效、交接与诊断页面草图；VIS-4A/VIS-4B（含整改 PR #78）已完成；VIS-5（PR #80）与 M3-03 接口（PR #79）已落地，VIS-5 复核后推广 VIS-6/7 |
| [zhilan-ui-ux-execution.md](design/zhilan-ui-ux-execution.md) | 部分实施 | UI/UX 分阶段任务、M3-03 接口依赖、场景验收、测试与回退；已回填 VIS-4A/VIS-4B、归档防覆盖与状态/涟漪整改（PR #78）、VIS-5（PR #80）实施记录与复核门禁 |
| [local-project-assistant-roadmap.md](design/local-project-assistant-roadmap.md) | 部分实施 | 知澜本地 AI 项目助手（2026-12-25 确认方向）。M0 基线/评测输入、M1 只读审计与 T01–T06 真实输出验收、M2-01 配置核对、M2-02 版本与运行证据、M2-02a 交接记录核对、M2-03 项目交接页前端页面与路由已落地并完成三轮复核整改（`project_assistant_v1` 20 题、`test_project_assistant_snapshot.py` 13 passed、`test_project_assistant_config_checks.py` 14 passed、`test_project_assistant_runtime_checks.py` 25 passed、`test_project_assistant_handoff_checks.py` 27 passed；运行快照绑定当前 HEAD/目标环境与内部配置提交、测试摘要完整元数据/带时区排序且 CI 失败不被 dev 成功掩盖、历史探测与停栈矛盾不冒充可用、交接决策沿直接前驱逐层计算并校验时间顺序/失效状态；交接页优先展示决定性失败记录并分页、校验状态与退出码及合成配置快照；前端全量 29 文件 275 passed、typecheck/lint/build 通过；含中文路径/工具错误/精确引用值/模板白名单/配置核对接入退出码与双范围删除核验；T01–T06 验收证据 `.local/project-assistant/m1-acceptance-20261225.md`；运行证据核对支持 `--runtime-snapshot`/`--test-summary` 并接入 §4.5 与退出码；交接记录核对支持 `--handoff-records` 接入 §4.6，未决冲突保留双方交维护者；交接页本地导入报告校验格式并禁用脚本/外链/任意本地路径）；M2-04 带引用的追问已落地（2026-12-26，设计 [project-assistant-followup.md](design/project-assistant-followup.md)：`evidence/citations/qa_prompt/model_gate/qa_service/qa_store/qa_eval` + API + 迁移 `d1f2a3b4c5e6` + 前端追问面板/证据勾选 + `RequestTrace` 三阶段；T14 拒绝不存在引用；`qa_acceptance_v1` 9 例解析器规则集 + `qa_live_v1` 30 题真实问答集；后端全量 2358 passed/118 skipped，前端 31 文件 295 passed，项目交接 E2E 2 passed；M2-04 复核整改补齐证据字段契约/合成标记、模型切换新建会话、多轮证据隔离、事实正确性独立评测与账号注销/导出清理）；M2-05 真实端到端演示已完成（2026-12-26：真实仓库 `b593c41d` 生成完整/缺快照报告，Chromium 真实导入复核配置分歧 5 vs 3、H-NEW 撤销 H-OLD、容器未运行与缺快照不沿用旧状态，证据 `.local/project-assistant/m2-05.md`；新增 E2E `frontend/e2e/project-review.spec.ts`）；M2-06 回答可信度与事实边界治理已实施（2026-12-26，设计 [project-assistant-credibility.md](design/project-assistant-credibility.md)），并完成 M2-06a 复核整改（2026-12-27：证据完整性/否定与数值校验/分层指标/在线离线分离/20 题盲测；最终 74 题×3 轮原始契约 75.7%、系统最终 90.5%、评分误拦 1.6%、合理拒答 93.9%，残留 7 题×3 轮已归因；`.local/project-assistant/m2-06a-remediation.md`）及 M2-06b 小范围整改（配置值按键绑定/短答校验/条件与模板值误拦/语义人工核对/并发防覆盖；222 条回放原始契约 79.7%、系统最终 89.2%、错误触发 12→0；`.local/project-assistant/m2-06b-remediation.md`）；从本仓库自审开始，分阶段交付只读交接报告、证据核验、RAG 诊断、受控执行和项目记忆 |
| [project-assistant-followup.md](design/project-assistant-followup.md) | 已实施（含复核整改） | M2-04 带引用追问专项设计（2026-12-26）：只提交用户选择的脱敏证据对象（真实报告版本/容器/测试/配置字段与合成标记完整保留，20 条只限选择）；服务端引用校验（T14）；仅本地模型、无外部降级；多轮会话按 user/project/snapshot 隔离，历史仅保留证据子集兼容轮次；评测分离引用解析（9 例）与真实问答（30 题，事实/禁止结论/拒答独立判定）；离线确定性测试入 CI，真实模型评测 `scripts/eval_project_assistant_qa.py` 独立运行不入强制门禁并按 Web 加载 DB 模型注册表（2026-12-26 qwen3.5-4b 30 题校准后 26/30，4 题模型真实错误保留）；账号注销/导出覆盖项目问答数据；M2-06 在其上增加关键事实确定性校验与分层评测指标（见 project-assistant-credibility.md） |
| [project-assistant-diagnostics.md](design/project-assistant-diagnostics.md) | M3-01/M3-02 已实施；M3-04a 纠偏待复核 | 检索失败诊断专项设计与盘点；M3-01a/b 请求级逐级检索证据（候选 ID/排名/分数类型/截断原因/耗时/生效配置，默认无正文、64KB 上限、ContextVar 隔离；`request_traces.retrieval_evidence` 迁移 `e2f3a4b5c6d7`）；M3-01c 摄入溯源（`document_ingestion_runs`/`document_chunk_provenance`，版本/原文摘要/解析器/切片位置/丢弃与截断/向量 ID，迁移 `f3a4b5c6d7e8`，历史无记录返回 unknown，API `GET /api/documents/{id}/provenance`）与 Agent kb_search 多轮/并行独立调用身份（path/call_id/round/kb_scope/permission_check；schema_version=2）；M3-02 确定性首次缺失定位 `diagnostics.py`（未召回/窗口截断/低分/门禁/上下文/回答，证据不足返回 unknown，不引入额外模型）；M3-04a 纠偏（PR #106）已通过复核：区分 RRF Top-K 截断/真实重排窗口/低分过滤/重排回退，新增回答有效性（过程泄露/截断/未完成）与复合事实/缺上下文证据分层；M3-04b 固定五题 × 3 轮 × TOP_K=3/6 受控预实验、转换报告与 UI 联动见 §14 与 `.local/project-assistant/m3-04b-controlled-pretest.md` |
| [project-assistant-credibility.md](design/project-assistant-credibility.md) | 已实施（含 M2-06a/M2-06b 整改） | M2-06 回答可信度与事实边界治理 + M2-06a/M2-06b 复核整改（2026-12-26/27）：提示词四类事实边界与 `[E1]`/模板 active/交接记录规则；`certainty.py` 复用 `checks/runtime.py` 与 `checks/config.py` 比较语义，收紧否定/假设识别、按配置键比较、多值歧义保留未知、核对已知生效值数值一致；`accept_unsupported_claims` 只表示检出未拦截，离线单列 `offline_unsupported_accepted`；评测脚本唯一命名/拒覆盖/失败不覆盖/启动快照 git 与题集哈希/模型与注册表预检/replay 归档；指标拆分原始契约恢复率、事实纠错/漏拦/误拦（certainty vs 引用）、有效作答、合理拒答、按套件；冻结 30 题 + 24 题验证（回归）+ 20 题盲测；M2-06a 222 次：原始契约 75.7%、系统最终 90.5%、评分误拦 1.6%、合理拒答 93.9%；M2-06b 配置值按键绑定与引用绑定、明确问值短答校验、条件说明/模板值不误拦、无法识别目标键记 `certainty_unverified_reason`、报告排他创建防并发覆盖、人工核对清单区分错误触发(12→0)/丢失信息(12→0)/真正纠错(6)；222 条离线回放原始契约 79.7%、系统最终 89.2%、certainty 拦截 6 均为真实纠错，残留判据措辞限制已注明；真实模型评测不加入 CI 强制门禁 |
| [improvement-roadmap.md](design/improvement-roadmap.md) | 部分实施 | 执行计划；P0-1/P1-1/P1-2/P1-3 及 P2-3~P2-6 已完成（多查询检索经 A/B 评估保持默认关闭），进度以各条目 ✅ 标记为准 |
| [rag-enhancement.md](design/rag-enhancement.md) | 部分实施 | 混合检索/重排序/评估闭环/意图路由已落地（16 项中 15 项完成，剩前端分块策略选择）；分阶段进度并入 roadmap 推进 |
| [intent-router-upgrade.md](design/intent-router-upgrade.md) | 已实施 | `backend/src/services/intent_router/`（LLMRouter / ConfidenceGate / 历史上下文增强） |
| [search-optimization.md](design/search-optimization.md) | 已实施 | 通用联网搜索链路优化（Query 改写 / 引用补全 / AnswerVerifier）；逐项核对见 §5.1 |
| [price-trustworthiness.md](design/price-trustworthiness.md) | 已实施 | 垂类结构化工具（金价/汇率/天气/时间）已落地于 `backend/src/services/tools/plugins/` |
| [llm-wiki-compile.md](design/llm-wiki-compile.md) | 已实施 | Phase 1~5 全部完成（2026-09-07 ~ 09-09），实施记录见 §8/§10/§11/§13/§14 |
| [env-isolation-and-workflow-refactor.md](design/env-isolation-and-workflow-refactor.md) | 已实施 | P0+P1 完成（2026-09-08），dev/prod 双栈并存验证通过，CI 已接入 env-consistency |
| [chat-latency-and-model-config.md](design/chat-latency-and-model-config.md) | 已实施 | 首字延迟治理 + 模型配置去硬编码（2026-09-07，记录见 §10）；2026-10-03 二次优化 + generate 瓶颈诊断与小模型选型建议见 §11；直答模型 A/B 定稿见 §12，reranker 换型等后续实测见 §13 |
| [frontend-test-plan.md](design/frontend-test-plan.md) | 已实施 | 前端单测 + E2E 体系（P2-6，2026-09-06） |
| [semantic-cache.md](design/semantic-cache.md) | 已实施 | 语义缓存 P1-3（2026-09-07），记录见 §8 |
| [severe-fixes.md](design/severe-fixes.md) | 已实施 | 严重问题 1~9 修复；来源报告归档于 archive/code-review-2026-08.md |
| [agent-evolution.md](design/agent-evolution.md) | 部分实施 | Agent 有界循环 Phase 1/2 已落地，L1-a 记忆已实施（见 archive/code-review-2026-09.md §6.5） |
| [agent-ab-evaluation.md](design/agent-ab-evaluation.md) | 已执行验收 | A/B 两臂 live 对比完成（2026-09-14），结果与未达标项见 §7.1 |
| [agent-maturity-gap-analysis.md](design/agent-maturity-gap-analysis.md) | 已确认 | Agent 成熟度对标与差距分析（2026-10-20）：对标业界做法与主流产品，给出能力矩阵/差距清单/优先级；落地项见 [project-status.md](project-status.md) §二「Agent 成熟度差距」 |
| [agent-eval-trace.md](design/agent-eval-trace.md) | 部分实施 | Agent 轨迹级评测（AM-1）：①②③ 已实施（2026-10-20，单测 +16；`AGENT_TRAJ_EVAL_ENABLED` 默认关）；④ 在线抽样待办 |
| [agent-guardrails-hitl.md](design/agent-guardrails-hitl.md) | 已实施 | Agent 护栏与 HITL（AM-2，2026-10-22）：输入/工具/输出三层确定性护栏 + 审批闸门（`AGENT_APPROVAL_MODE` 默认 off，审批名单为空时不触发）；端到端 SSE `approval_required` + 回执 API + 前端审批卡片 |
| [security-multitenancy-hardening-2026-10.md](design/security-multitenancy-hardening-2026-10.md) | 已实施 | 安全与多租户加固（2026-10-24 对抗性审查）：P1×5、P2×10、P3×6 全部完成（2026-10-27，实施记录见 §10/§11）；公网多租户仍受 TLS/HSTS 与最小权限边界约束。任务台账见 [project-status.md](project-status.md)「安全与多租户加固专项」 |
| [ui-visual-polish-2026-10.md](design/ui-visual-polish-2026-10.md) | 已实施 | 前端视觉收口（VIS-3，2026-10-24）：8px 网格/768px 聊天主列、EP 弹窗/下拉/表单/表格 token 化、侧栏与知识库/设置页密度收口；浅深色与移动端截图验证 |
| [model-provider-registry-2026-10.md](design/model-provider-registry-2026-10.md) | 部分实施 | 模型 Provider/Model/Route 三层：P1/P2/P2.1/P3 已完成（2026-10-26）；含熔断、用量/成本持久化、设置页展示、Embedding 影子集合重建/回滚与可选 rerank 路由；剩余 P4（Anthropic/Gemini/Azure、租户/成本策略） |
| [evolution-roadmap-2026-10.md](design/evolution-roadmap-2026-10.md) | 已确认 | 全项目演进与完善路线（2026-10-22 审计）：业界「标配/差异化/避免」对标 + 代码/UX/视觉/运维差距证据 + 三批次执行序；任务条目见 [project-status.md](project-status.md) §二「全项目完善与演进专项」 |
| [evolution-research-2026-09.md](design/evolution-research-2026-09.md) | 已确认 | 演进方向调研（2026-09-23）：从 RAG 问答到自进化知识运行时，四阶段路线于 2026-09-29 owner 拍板转正，立项见 special-projects-2026-09.md |
| [wiki-navigable-workspace.md](design/wiki-navigable-workspace.md) | 已实施 | 阶段一：Wiki 升级为 Agent 可导航工作空间（D1/D3/D4 落地；D2/D5 经 A/B 证伪后回退默认值，见 §10） |
| [special-projects-2026-09.md](design/special-projects-2026-09.md) | 部分实施 | 技术债与演进专项立项 A~E；C / D / E.6 已完成；E-1 的 W1/W2/W3 与 Agent e2e 验收已完成（无增益，W1 保持默认关闭，见 e1-navigable-lookup-gap.md）；A/B 按触发器挂起 |
| [e1-navigable-lookup-gap.md](design/e1-navigable-lookup-gap.md) | 已实施 | E-1 导航式 wiki_lookup：W1/W2/W3 已实施（2026-10-15）；E1V 离线两轮修编译覆盖后 C 臂 0.188→0.938；**Agent e2e 已于 2026-10-21 完成：无增益，W1 保持默认关闭** |
| [wiki-link-metadata-edges.md](design/wiki-link-metadata-edges.md) | 部分实施 | Wiki 图边「仅元数据建边」（L1 已实施 + 编译覆盖修复 + 离线验证，2026-10-20）；Agent e2e 已完成且无增益，L2 暂缓 |
| [learning-loop-wiring.md](design/learning-loop-wiring.md) | 已实施 | 学习闭环接入（LEARN）：W-A 权重回载 / W-B 样本补采 / W-C A/B 接入 chat（2026-10-16 单测 + dev 端到端验证通过），三开关灰度默认关 |
| [prod-schema-drift-repair.md](design/prod-schema-drift-repair.md) | 已实施 | 生产库 schema 漂移修复：代码侧（幂等对账迁移 + 去 start-prod stamp + CI `alembic check` 卡点）+ prod 窗口执行（`upgrade head` 后 `alembic check` 无漂移）全部完成（2026-10-19） |
| [retrieval-tuning-status.md](design/retrieval-tuning-status.md) | 部分实施 | 检索调优现状与待办（2026-11-26~12-02）：回填/多查询/改写/重排四条线的结论已钉死（多项默认关闭、线上未生效）。2026-12-02 复核更新：P1-d 已收口、**表格行切片的诊断前提被推翻（暂缓）**、单节块数上限已实现；剩余子查询重排 20 题与答级复测、BM25 索引重建、dense 通道召回率测量 |
| [product-direction-2026-12-07.md](design/product-direction-2026-12-07.md) | 草稿 | 两个产品方向与可行性：通用智能体工作台（瓶颈在「可开发」L3：零沙箱/零写工具）与实时语音数字人（瓶颈在延迟：检索中位 4.9s vs 语音 1s 预算，须另建裁剪通道）。含差距矩阵、最小验证切片、资源冲突与 5 个待决策问题 |
| [p4-local-model-protocol-plan.md](design/p4-local-model-protocol-plan.md) | 草稿（仅方案+合成夹具，未接真实模型） | P4 个人写作本地模型真实协议接入：LM Studio `/v1/chat/completions` 与 Ollama `/api/chat` 映射、`/v1/models`/`/api/tags` 只读发现与显式配置优先级、回环/禁重定向/禁外部回退/响应上限/请求最小化与占位符、超时与流式取消两层终止、零稿与双稿原子性、默认关闭装配开关、P1 门禁与授权试跑分阶段；配套[合成验收清单](design/p4-local-protocol-synthetic-acceptance.md)与[夹具目录](design/p4-local-protocol-fixtures/manifest.json)。本批无真实调用，P1 修复与另行授权前不试跑 |
| [fix-plan-2026-09-24.md](archive/fix-plan-2026-09-24.md) | 已归档 | 四份评审综合修复计划（2026-09-29 收官：W0-2 完成、W1~W5 全部完成、W6 八个批次完成，78 项 P2 全部落账）；剩余仅用户侧操作 W0-1/W0-3，见文档头部状态 |
| [project-readthrough-2026-09-30.md](archive/project-readthrough-2026-09-30.md) | 已归档 | 项目通读报告（2026-09-30 只读代码审查） |
| [direct-model-switch-plan-2026-10-03.md](archive/direct-model-switch-plan-2026-10-03.md) | 已归档 | 直答模型切换与 A/B 验证执行方案（2026-10-03 定稿；2026-10-15 移入 archive/ 封存） |

## 按场景查找

| 场景 | 阅读顺序 |
|---|---|
| 规划个人通用智能体与随笔创作 | [长期路线](design/personal-agent-roadmap.md) → [P1-00 首张任务单](design/personal-agent-roadmap.md#first) → [验收场景](design/personal-agent-roadmap.md#acceptance) → [进度](design/personal-agent-roadmap.md#progress) |
| 优化知澜界面与交互 | [视觉方案](design/zhilan-ui-ux.md) → [首张任务单](design/zhilan-ui-ux-execution.md#start) → [实施记录](design/zhilan-ui-ux-execution.md#record) |
| 开发本地 AI 项目助手 | [实施路线与首张任务单](design/local-project-assistant-roadmap.md#first-work) → [验收任务集与实施记录](design/local-project-assistant-roadmap.md#acceptance) |
| 新人上手 | 根 [README](../README.md) → [FINAL-REPORT.md](FINAL-REPORT.md)（先看哪些没做）→ [architecture.md](architecture.md) → [guide/deployment.md](guide/deployment.md) |
| **接手当前工作（第一站）** | 先读 [HANDOFF-2026-12-24.md](HANDOFF-2026-12-24.md)（最新：项目现状总览 + Docker 治理 + 接手第一小时）；上一轮复核结论看 [HANDOFF-2026-12-13.md](HANDOFF-2026-12-13.md)；主线历史与 11 条负结论看 [HANDOFF.md](HANDOFF.md)；检索细节按专题查 [design/retrieval-tuning-status.md](design/retrieval-tuning-status.md) |
| 本地开发/跑测试 | [guide/development.md](guide/development.md) |
| 排查线上问题 | [guide/monitoring.md](guide/monitoring.md) → [guide/development.md](guide/development.md) 踩坑记录 |
| 备份/恢复/回滚/扩容 | [guide/backup-restore.md](guide/backup-restore.md)（RPO/RTO、恢复顺序、回滚矩阵、容量模型与演练） |
| 查接口 | [api.md](api.md)（另有 Swagger UI: `http://localhost:8000/docs`） |
| 配置/切换模型 | 设置 → 模型服务（`/settings/models`）→ [design/model-provider-registry-2026-10.md](design/model-provider-registry-2026-10.md) → [guide/deployment.md](guide/deployment.md) §6.3.2 |
| 了解技术决策/规划 | [FINAL-REPORT.md](FINAL-REPORT.md) §3（没做什么与原因）→ [design/special-projects-2026-09.md](design/special-projects-2026-09.md) → [design/improvement-roadmap.md](design/improvement-roadmap.md) |
| 跟进实施状态 | [archive/project-status-2026-11-07.md](archive/project-status-2026-11-07.md)（已冻结的台账全文）→ 本文件「design/ 文档状态表」→ 对应文档的实施记录章节 |
| 接续 RAG 检索调优 | [design/retrieval-tuning-status.md](design/retrieval-tuning-status.md)（现状/开关矩阵/已钉死结论/未完成与前置/复现与踩坑）→ [guide/deployment.md](guide/deployment.md) §7.13~7.16（逐次实验）→ [benchmarks/rerank-table-bias-2026-11-30.md](benchmarks/rerank-table-bias-2026-11-30.md) |
| 回看方向取舍（工作台 / 数字人） | [最初的方向讨论](design/product-direction-2026-12-07.md) → [工程首版](design/local-project-assistant-roadmap.md) → [个人通用智能体](design/personal-agent-roadmap.md) |
| 公网上线/安全评估 | [security-multitenancy-hardening-2026-10.md](design/security-multitenancy-hardening-2026-10.md) → [archive/project-status-2026-11-07.md](archive/project-status-2026-11-07.md)「安全与多租户加固专项」→ [agent-guardrails-hitl.md](design/agent-guardrails-hitl.md) |
