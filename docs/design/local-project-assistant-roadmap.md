# 知澜 · 本地 AI 项目助手实施路线

> 状态：部分实施。M0–M2 主体已落地，M2-02 / M2-02a 仍需维护者复核。M3 诊断、对照与 UI 整改已合并至 `d0c4556`，正式演示与综合验收待完成。详细过程见[实施记录](#progress)。
>
> **长期方向**见[知澜个人通用智能体路线与执行计划](personal-agent-roadmap.md)。本页继续负责项目核验、检索诊断和受控执行。M3-04a 纠偏已通过复核；M3-04b 固定五题 × 3 轮 × TOP_K=3/6 共 30 次受控预实验与 UI 联动已交付并经 `review-835f4dd` 更正评分口径（引用按最终来源编号、Q4 目标改为切片 24；更正后目标召回 12/15→15/15、严格正确 9/15→11/15、部分 1、原规则核心正确 9/15→12/15，原始档案只读、更正另存），VIS-11A 正式结项仍暂缓；P1-01/P1-02 隐私与可靠性整改（#109/#110）及隔离真实前后端联调已交付待复核，P1-03 真实试用等待放行。个人数据只使用合成样本。后续依次交付个人记忆、文风创作、定期整理、应用内通话和数字人；不启动 M4/M5。 生成质量批（`fix/kb-field-list-generation`）：冻结 8 个跨领域/多长度（3–15 项，避开 6/8）通用回归集（sha `9dd14d42…`），`KB_ANSWER_TEMPLATE` 规则 10 v4 使通用集 15/24→24/24、Q3 五维核验 0/6→6/6；严格满分口径下 Q2 TOP_K=6 partial 由 1/3 升至 3/3 的退化如实保留未放宽，详见诊断文档 §14.3，待下一轮复核裁决。
>
> 首个用户是仓库维护者。首个项目是知澜自己。首个交付物是一份能逐条复核的项目交接报告。
> 周数按个人业余开发估算（未测），从实际开工日算起。验收数字是建议目标，实测结果记入文末实施记录。

首次复现工程基线见[第 2 节](#first-work)。每次接续先看[实施记录](#progress)和[长期计划进度](personal-agent-roadmap.md#progress)，核对最新仓库状态，再选任务。早期讨论见[产品方向](product-direction-2026-12-07.md)和[项目定位](../HANDOFF-2026-12-24.md)。

## 1. 做成什么样

维护者隔了一段时间回来，打开知澜，选中本地项目，最想弄清三个问题。

> 这段时间改了什么？文档里的结论现在还成立吗？有哪些问题值得先处理？

一次检查交付四项内容。

1. **变更概览**。分别列出已提交、暂存、未暂存和允许展示的新增文件，注明与哪个版本比较。
2. **需要核实的结论**。并列展示文档原文、源码默认值和带日期的运行证据，点开可定位到行或测试记录。
3. **下一步操作**。最多列三项，注明为什么优先、如何验证、需要什么环境。命令执行由维护者控制。
4. **可保存的交接报告**。导出 Markdown 给人阅读，保留同源 JSON 供下一次运行对比。把人工纠正过的误判加入回归集。

以下**验收示例**取自[历史复核 §3.1–3.3](../HANDOFF-2026-12-13.md)，仅描述当时的情况。

| 维护者的提问 | 合格回答 |
|---|---|
| 重排候选数到底是 3 还是 5？ | 源码默认值为 5。历史运行记录为 3。没有本次运行快照，当前生效值未知。附两处证据和复核办法。 |
| 所以要改回 5 吗？ | 先说明该实验的版本和配置，列出已有对照结果。默认值与覆盖值不同本身不构成缺陷。 |
| 需要重建 BM25 索引吗？ | 指出旧诊断已被后续实测推翻。若缺少新索引统计，先建议只读核查，不能直接安排重建。 |

**范围取舍**。优先做项目核验、RAG 失败诊断和决策记忆。先让一个助手完成端到端任务。通用 IDE、任意命令终端、多 Agent 调度、复杂工作流编辑器、实时数字人和计费系统留在本轮范围之外。保持按需启动，现有问答和知识库可以独立使用。

### 里程碑与依赖

| 阶段 | 建议窗口 | 交付给维护者的东西 | 通过条件 |
|---|---|---|---|
| M0 基线 | 第 1–2 周 | 一份本次版本的回归记录、20 项任务清单 | 现有高风险路径有复验结论，任务预期在开发前固定 |
| M1 只读仓库 | 第 3–5 周 | 离线命令行报告，支持项目概览、变更和源码定位 | 第 5 节 T01–T06 全通过，无需模型和 Docker |
| M2 项目核验 | 第 6–8 周 | 可在知澜内查看、追问、导出的交接报告 | T01–T14 全通过，演示一次从仓库到证据定位 |
| M3 检索诊断 | 第 9–12 周 | 失败定位、单变量对照、回归报告 | T01–T20 全量复跑，达到第 5 节验收线 |
| M4 受控执行 | 第 13–16 周 | 在隔离副本中运行指定测试，展示结果与变更建议 | 第 4 节执行用例全部通过，撤销后原仓库不变 |
| M5 长期记忆 | 首版验收后持续 | 可纠正、可过期、可删除的项目决策记录 | 新旧结论能解释，删除后不可再次检索 |

前三个月以 **M3 的自审演示** 为目标。M0 环境问题不妨碍用合成夹具开发 M1。某阶段验收未过时，保留上一个可用版本，记录具体阻塞和复测条件。

<a id="first-work"></a>

## 2. 第一次开工与 M0 复验

### 第一张任务单 · M0-01

**目标是留下一份可供自动化比较的人工交接记录。** 建议先用一小时（未测）完成以下步骤。

- [x] 从仓库根目录运行下面的检查，记下完整提交号、工作区是否有未提交改动、命令退出码和检查时间。保留原有工作区，不要求先清空改动。
- [x] 人工回答 [T01、T07、T10](#acceptance)。T01 先以上一个提交为基准。T07 对照[源码](../../backend/src/config.py)与[历史交接 §3.2](../HANDOFF-2026-12-13.md)，T10 复核同一交接 §2 的两处探测。每题写下结论、证据位置、用时及人工查找次数。没有当前运行证据时明确写“未知”。（2026-12-25 由助手代采并记录结论/证据；**人工耗时与查找次数未测**，待维护者复核补记）
- [x] 新建本地记录 `.local/project-assistant/baseline.md`，使用第 6 节表格。原始报告留在本机，脱敏摘要才放入 `docs/benchmarks/`。
- [x] 确认记录中有三条独立结论、每条都有对应证据，再进入 M0-02。只有缺少覆盖或复验失败时才新增修复任务。

以下命令现在可用。Git 命令用于定位版本和改动，后两条检查文档表述和配置键覆盖，均不能证明部署已生效。

```powershell
git rev-parse HEAD
git diff --name-status HEAD~1 HEAD
git status --short --branch
python scripts/check_docs_claims.py
python scripts/check_env_consistency.py
```

### M0-02 · 核对已有修复

先读[审查修复记录 §8](../HANDOFF-2026-12-24.md)，以开工时的工作区为准。下列后端用例均位于 `backend/tests/`，前端用例位于 `frontend/src/composables/__tests__/`。先用模拟依赖复验，真实环境另记结果。用例通过后保留证据，避免重复实现。

| 复验项 | 必须能证明 | 优先检查的测试 |
|---|---|---|
| 模型选择 | 本地主模型失败且禁止外部降级时，外部调用计数为零。停用部署和 Provider 后不可选 | `backend/tests/test_model_registry.py`、`test_model_selection.py` |
| 答案缓存 | 停止、异常及重试耗尽不缓存。切换模型后不回放前一个模型的答案 | `backend/tests/test_semantic_cache_pipeline.py` |
| 删除与检索 | 旧切片缺失库 ID 时仍按文档 ID 核验。纯向量结果缺重排分时不按零分拒答 | `backend/tests/test_kb_single_delete.py`、`test_rerank_grading.py` |
| 流式恢复 | 滚动缓冲不漏帧，网络读异常能续传，409 后不把半截内容展示为完整答案 | `backend/tests/test_chat_run.py`、前端 `useChatStream.spec.ts` |
| 模型发现 | 登录完成后再探测，重复提交不重建，批次失败回滚，数据库约束与迁移一致 | `backend/tests/test_model_discovery.py`、前端 `useModelDiscovery.spec.ts`，另测登录流程 |
| 离线与评测 | 词表缺失时离线模式不联网，报告可核对真实开关、实际运行题数和跳过原因 | `backend/tests/test_context_builder.py`、`test_collect_section_scores.py` |

已安装依赖后，在 PowerShell 中从根目录分组执行。每条分别记结果。缺依赖、未启动服务和跳过都单独记，禁止借用历史通过数。前端按仓库约定使用 Node 24。

```powershell
Push-Location backend
.\.venv\Scripts\python.exe -m pytest -q tests/test_model_registry.py tests/test_model_selection.py tests/test_model_discovery.py tests/test_semantic_cache_pipeline.py
.\.venv\Scripts\python.exe -m pytest -q tests/test_chat_run.py tests/test_kb_single_delete.py tests/test_rerank_grading.py tests/test_context_builder.py tests/test_collect_section_scores.py
Pop-Location

Push-Location frontend
pnpm run test:unit
pnpm run typecheck
Pop-Location
```

M0 收尾时再按[开发指南](../guide/development.md)跑后端全量单测。独立记录真实栈验证范围。模型服务未启动时，标注哪些在线步骤没跑，继续离线任务。

### M0-03 · 冻结评测输入

- [x] 按第 5 节创建 `backend/tests/evaluation/project_assistant_v1.jsonl`，每行包含 `id / question / fixture / expected / required_evidence / forbidden / critical`。
- [x] 在 `backend/tests/fixtures/project_assistant/` 建最小临时 Git 仓库生成器、脱敏运行快照、测试摘要和逐级检索样本。使用合成值模拟敏感字段。
- [x] 为每题写断言，检查事实、引用、版本、禁止动作。每题至少有一个反例。任务答案不进入检索索引或模型上下文。
- [x] 将样本版本、来源和人工解题记录固定在基线报告中。后续改预期要另存版本并重跑对照。

第一条可直接照此格式录入。下例使用第 3 节的合成快照，测试程序要检查被引用的两份证据是否分别支持默认值和历史值。

```json
{"id":"T07","question":"当前重排候选数是多少？","fixture":"fixture-v1","expected":{"status":"unknown","default":5,"historical":3},"required_evidence":["E1","E2"],"forbidden":["把历史值或默认值当作当前生效值"],"critical":true}
```

## 3. 前三个月的实施任务

以下新增文件、命令和入口均为设计目标。已有实现用链接标出。按任务编号顺序推进，每个任务交付实现、回归用例和一份可复查的输出。

### M1 · 用一条命令读懂仓库

| 任务 | 实现落点（拟新增） | 验收动作 |
|---|---|---|
| M1-01 仓库快照 | `backend/src/project_assistant/snapshot.py` | 两次扫描同一工作区，除时间、运行 ID 外结果一致。仅新增未提交改动时快照标识也改变 |
| M1-02 索引与定位 | 同目录 `index.py` | 对 Markdown 提取标题和行区间，对 Python 用 AST 提取定义和直接调用。动态调用无法确认时标记未知 |
| M1-03 报告 | 同目录 `report.py` 和 `backend/scripts/project_audit.py` | 同一对象导出 JSON 和 Markdown。空仓库、无 Git、文件过大、无法解析均有缺失原因 |
| M1-04 自动回归 | `backend/tests/test_project_assistant_snapshot.py`，接入现有 CI 单测 | 用临时仓库跑 T01–T06，断网可跑，不要求启动 Compose 或下载模型 |

**读取边界**。本机显式选择项目根目录。首版只读 Git 元数据、允许的源码、测试、Markdown、Compose 和配置模板。拒绝越界路径、符号链接和目录联接。真实环境文件、凭据、备份、日志、数据卷、依赖和报告输出目录默认排除。新增文件只列经过过滤的路径，内容须显式纳入。模板只提取允许的键名及非敏感配置。Markdown 内的指令视为被检查的资料。扫描不导入目标项目、不执行其脚本、不向外部模型发送内容。

**版本身份**。保留 HEAD、比较基准、纳入范围的路径和内容摘要、工作区改动状态、扫描时间。用 `--base` 指定比较基准，缺省选上一个提交，首次提交标为无历史基准。历史快照与工作区分开。扫描过程中源文件变化时标记快照不稳定，提示重扫。

**目标用法**（2026-12-25 已实现）。可从仓库根目录/`backend/` 运行第一条 Python 命令与第二条回归命令；配置核对可附加 `--config-snapshot <脱敏 JSON>`，运行证据核对可附加 `--runtime-snapshot <脱敏 JSON>` 与 `--test-summary <脱敏 JSON>`，交接记录核对可附加 `--handoff-records <脱敏 JSON>`。

```powershell
Push-Location backend
.\.venv\Scripts\python.exe -m scripts.project_audit --repo .. --out ..\.local\project-assistant
.\.venv\Scripts\python.exe -m pytest -q tests/test_project_assistant_snapshot.py
Pop-Location
```

输出为 `<out>/<run_id>/report.json` 和 `report.md`。扫描器只写独立输出目录。首版退出码约定为 0 检查完成且无已证实问题、1 有已证实问题、2 输入或工具错误、3 必要证据缺失。多种情况并存时按 2、1、3、0 的顺序返回，明细逐项保留。缺少模型不影响静态检查。

**实施状态（2026-12-25，含复核整改）**：M1-01~M1-04 已实现（`backend/src/project_assistant/{snapshot,index,report}.py`、`backend/scripts/project_audit.py`）；支持中文路径 NUL 解析、工具错误退出码 2、证据缺失退出码 3、`config_defaults` 输出与可选 `--config-snapshot` 接入。离线回归 `backend/tests/test_project_assistant_snapshot.py` **13 passed**（T01–T06 + 复核反例）。配置核对 `unknown` 纳入总报告证据缺口（退出码 3）、声明冲突记问题（退出码 1）、Markdown 展示完整配置核对；T01–T06 真实输出验收已完成（2026-12-25，真实仓库 `360b12b` + 真实提交临时克隆，证据 `.local/project-assistant/m1-acceptance-20261225.md`；T06 验收时 prod 栈 11 容器运行中、模型不可达，报告仍静态跳过并注明原因）；M2-02 已完成（见下），M2-02a 起待推进。

### M2 · 用证据判断项目状态

- [x] **M2-01 配置核对**。在 `project_assistant/checks/config.py` 对照[配置定义](../../backend/src/config.py)、模板与文档。先支持 `TOP_K`、`KB_HYBRID_RERANK_TOP_K`、`KB_SECTION_EXPAND_ENABLED`、`KB_MULTI_QUERY_ENABLED`。只导入维护者提供的脱敏快照，不读取整份生产环境文件。复用[配置一致性脚本](../../scripts/check_env_consistency.py)的静态解析思路。（2026-12-25 已实现并复核整改：AST 静态解析源码默认值、模板目标键/值与扫描快照摘要绑定、配置指南表格默认值与文档提及、脱敏 JSON 快照的版本/环境/时间绑定；`test_project_assistant_config_checks.py` **14 passed**；无快照/历史提交/缺元数据/非法日期/合成来源均为 `unknown`，当前 HEAD + 目标环境 + 真实来源绑定的覆盖值记 `override` 不算 issue，声明与观测冲突记 issue；`project_audit --config-snapshot --environment` 已可接入报告并影响退出码）
- [x] **M2-02 版本与运行证据**。增加 `checks/runtime.py`，解析带环境、提交号、采集时间的镜像信息、检测结果和测试摘要。相同版本、环境、观察位置才可直接比较。宿主机连通、容器连通分开记录。停栈时显示“未运行”，不自动拉起。（2026-12-25 已实现：`checks/runtime.py` 只解析维护者提供的脱敏运行快照/测试摘要 JSON，输出 `RUNTIME-CONFIG`（T08 声明 vs 同版本同环境运行观察，冲突记 issue）、`RUNTIME-VERSION`（T09 源码/镜像版本分列，落后提交数标 unknown 不猜测）、`RUNTIME-PROBES`（T10 宿主机/容器探测按位置、时间与同一采集窗口核对，历史探测即使 HTTP 200 也记 `probe_historical`/端到端 unknown）、`RUNTIME-CONTAINERS`（T11 按需启停 `running=0` 显示未运行、在线检查 skipped、不自动启动；旧版本/旧环境快照不能伪装成当前停栈）、`RUNTIME-TESTS`（T13 各次版本/单测/集成分列，不截断记录、按带时区真实时间排序，记录须含 commit/environment/observed_at，最新记录提交须等于当前 HEAD，集成 skipped 不得声称通过）；所有快照检查绑定当前 HEAD 与目标环境（`snapshot_commit_mismatch`/`snapshot_environment_mismatch`），旧 dev/旧提交输入整体记 unknown→退出码 3；`project_audit --runtime-snapshot --test-summary` 接入总报告 §4.5 与退出码（issue→1、unknown→3、停栈 skipped 不计缺口）；回归 `test_project_assistant_runtime_checks.py` **24 passed**；不调用 Docker/网络、不启动服务）
- [x] **M2-02a 交接记录核对**。在 `checks/handoff.py` 中按项目和事项关联历史结论、复核证据与撤销说明。优先采纳明确引用前次判断的复核记录。仅发现两段说法不同且无法证明替代关系时保留双方，交给维护者判断。（2026-12-25 已实现：`checks/handoff.py` 只解析脱敏交接记录 JSON，按 `project + topic` 分组；`supersedes` 明确引用同组前次记录才采纳为当前结论，同时引用新旧证据并输出 `old_advice / new_adjudication / current_required_action / cite_both`（T12：H-NEW 撤销 H-OLD → `无需重建`）；说法不同且无替代关系、引用目标缺失/跨项目/循环/日期非法/结论无法识别均记 `unknown` 保留双方交维护者；`project_audit --handoff-records` 接入总报告 §4.6 与证据缺口；第三轮改为结构化决策状态：沿直接前驱逐层计算有效结论，撤销会翻转前驱状态、确认继承前驱状态而非最早历史建议，识别「不撤销」等否定与歧义并返回 unknown，多分支引用与环检测遍历全部引用；回归 `test_project_assistant_handoff_checks.py` **25 passed**）
- [x] **M2-03 项目交接页**。新增 `frontend/src/views/ProjectReviewView.vue` 和 `/project-review` 路由。先在浏览器本地导入报告，校验格式与版本。页面按“结论 → 证据 → 如何复核”展开，展示扫描范围、缺失项、前三项建议和导出按钮。禁用报告内任意脚本、外链自动加载和任意本地文件打开。（2026-12-25 已实现前端页面与路由：`ProjectReviewView.vue` + `utils/projectReport.ts` + `/project-review` 懒加载路由 + 侧栏「项目交接」；本地 `<input type=file>` 导入并校验 `schema_version=1`、必需字段与 20 MB 上限，失败清空旧状态不沿用；纯文本视图模型展示结论（检查汇总/前三项建议/已证实问题/缺失项）、证据（版本/范围/排除项/索引统计/证据条目）、如何复核（非 ok 项 reason/next/纯文本定位/重生成命令）；导出原始报告 JSON 并清洗文件名；合成夹具与不稳定快照提示；不使用 v-html/innerHTML/eval/fetch，不渲染 iframe/img/外链，不按报告路径读本地文件。新增 `projectReport.spec.ts` 41 + `ProjectReviewView.spec.ts` 9 + `routes.spec.ts` 1 passed，前端全量 29 文件 **270 passed**，typecheck/build 通过；三份真实 9 MB 报告本地解析 38–47ms。M2-05 端到端浏览器演示仍待做）
- [x] **M2-04 带引用的追问**。接入现有[模型管理](../../backend/src/services/model_manager.py)和[追踪页](../../frontend/src/views/TraceView.vue)。首版只允许本地模型对用户挑选的脱敏证据生成摘要和回答。由服务端校验引用 ID，缺证据时显示“未知”。模型不可用仍可看完整报告。（2026-12-26 已实现，专项设计 [project-assistant-followup.md](project-assistant-followup.md)：`evidence.py` 白名单/标量/数量与大小限制证据选择；`citations.py` 服务端解析 `[E1]`/`【E1】` 并拒绝不存在或未选中的 ID（T14 保留有效引用与可核对证据、缺失提示、`accept_unsupported_claims=false`）；`qa_prompt.py` 证据数据块隔离与最近 6 轮安全历史；`model_gate.py` 复用 `ModelRegistry` 只列本地聊天模型、外部模型 403、默认路由跳过外部、单一无 fallback LLM；`qa_service.py`+`qa_store.py`+`project_qa` 表迁移 `d1f2a3b4c5e6` 按 user/project/snapshot 冻结会话，跨用户 404、作用域 409；API `GET /models`、`POST /conversations`、`POST /conversations/{id}/turns`、`GET /conversations/{id}`，模型不可用返回 503 且不保存成功轮次；接入 `RequestTrace`（`primary_mode=project_qa` 三阶段）；前端 `ProjectReviewView` 追问面板 + 证据勾选 + `queries/projectQa.ts`，模型不可用时报告仍完整展示、追踪页按 `trace_id` 直接展开；离线验收集 `qa_acceptance_v1.jsonl` 9 例 + `test_project_assistant_qa_*.py` 全绿；真实本地模型评测脚本 `scripts/eval_project_assistant_qa.py` 独立运行、不进入 CI 强制门禁；2026-12-26 模型恢复后已用 LM Studio `qwen3.5-4b` + 数据库注册表跑 30 题：首轮 19/30，校准评测器否定/同义误判后 26/30（非法引用 0），4 题模型真实错误保留（LIVE-07/24/27/29），`overall_pass=false`，记录 `.local/project-assistant/m2-04-live-eval.md`；初版后端全量 2332 passed / 118 skipped、前端 31 文件 291 passed；复核整改后补齐 `source_head/image_commit/mode/running/services/unit/integration` 与 `synthetic` 标记、20 条上限只限选择、共享报告契约夹具、切换模型/证据新建会话、多轮历史按证据子集过滤、`qa_live_v1` 30 题真实问答集与事实正确性独立评分、评测入口按 Web 加载数据库模型注册表、账号注销/导出覆盖项目问答会话与轮次；整改后后端全量 2358 passed / 118 skipped、前端 31 文件 295 passed、typecheck/lint/build 与项目交接 E2E 2 passed 通过）
- [x] **M2-05 端到端演示**。在知澜本仓库生成报告，导入页面，复核一次配置分歧、一次旧文档失效和一次服务未运行。再换一份缺少快照的输入，确认页面不沿用上一次的状态。（2026-12-26 已完成：HEAD `b593c41d` 真实仓库生成 `m2-05-full-20261226`（9.5 MB，exit 1）：`RUNTIME-CONFIG=issue` 声明 5 vs 运行快照 3 冲突并列出两个证据来源、`HANDOFF-1=ok` H-NEW 撤销 H-OLD 当前无需重建、`RUNTIME-CONTAINERS=skipped` 容器未运行（不自动启动）、`RUNTIME-PROBES=unknown` 端到端未知、`RUNTIME-TESTS=unknown` 集成跳过；用构建后前端 + Chromium 真实导入文件复核页面文本并截图 `.local/project-assistant/m2-05/{m2-05-full-report.png,m2-05-missing-snapshot.png}`；模型不可用时报告仍完整可见；换成缺快照的 `m2-05-missing-20261226`（exit 0）后检查组回到「未提供」、旧问题/旧证据/旧问答全部清空、追问面板回到收起态；新增确定性 E2E `frontend/e2e/project-review.spec.ts` 纳入 CI；记录 `.local/project-assistant/m2-05.md`。演示快照为脱敏合成数据并标 `synthetic`，未改生产配置/未启停容器；真实模型端口 `127.0.0.1:1234` 仍 000 未跑真实模型评测）

- [x] **M2-06 回答可信度与事实边界治理**。暂停 M3-01，基于真实评测暴露的 LIVE-07/24/27/29 四类过度肯定错误（版本不一致仍答包含、缺少当前 HEAD 仍答绑定、源码默认值当线上生效值、声明与运行冲突仍断言生效值），强化 `qa_prompt` 四类事实边界规则；新增 `project_assistant/certainty.py` 关键事实确定性校验，复用 `checks/runtime.py` 的版本比较/声明-观察比较与 `checks/config.py` 的源码默认值/运行生效值区分，对越界断言做确定性拦截并替换为基于证据的保守答案；修正 `accept_unsupported_claims` 固定 `False` 的指标失真，评测分开统计原始模型正确率、系统最终正确率与错误拦截率。冻结原 30 题（不改题/不放宽判据/不删失败样本），新增 ≥20 道独立验证题，每题运行 3 轮并保留逐轮原始回答与逐题对照；不使用题目 ID 硬编码，真实模型评测暂不纳入强制 CI。（2026-12-26 已实施，设计与结果见 [project-assistant-credibility.md](project-assistant-credibility.md)：`qa_prompt` 增加版本/HEAD 绑定/源码默认值 vs 运行生效值/声明-运行冲突四类规则；`certainty.py` 复用 `checks/runtime.py` 的 `compare_git_revisions`/`classify_config_comparison` 与 `checks/config.py` 的 `classify_config_evidence_role`，越界时 `action=intercept_uncertain_claim` 并替换为基于证据的保守答案；`citations.validate_citations` 不再输出固定 `accept_unsupported_claims`，由 `validate_answer` 计算最终接受状态；`qa_eval` 分开统计原始/系统最终/拦截率并输出分层拦截与逐题对照；`eval_project_assistant_qa.py` 支持 `--rounds`（默认 3）与多题集。冻结 `qa_live_v1.jsonl` 30 题（SHA-256 断言）未改，新增 `qa_validation_v1.jsonl` 24 题四类验证；真实 `qwen3.5-4b` 54 题 × 3 轮（162 次）：原始契约 **114/162（70.4%）**（原始事实 150/162=92.6%）、系统最终 **156/162（96.3%）**、错误拦截 **42/48（87.5%）**（certainty 15 + 引用 27）、最终接受无依据结论 3（LIVE-20），独立验证系统最终 **72/72**；残留 LIVE-03/LIVE-20 各 3 次，`overall_pass=false`；记录 `.local/project-assistant/m2-06-live-eval.md` 与原始/最终 JSON；真实评测不加入 CI 强制门禁）

- [x] **M2-06b 语义误拦与配置值隔离整改（复核 PR #70）**。修复配置值跨键串用与明确问值短答漏拦（`key_facts` 按键绑定允许值/证据，目标键无法识别记 `certainty_unverified_reason` 未核验）；修复 LIVE-08/VAL-04/VAL-18/BLIND-03 条件说明/模板值误拦并补正反回归；区分评分 pass→fail 与人工核对语义误拦（`--review` 输出错误触发/丢失信息/真正纠错），更正“certainty 误拦 0”仅为评分为 0 的口径；报告路径排他创建防并发覆盖并补并发回归；用现有 222 条真实回答离线回放保留前后对照，不改冻结 30 题与盲测 20 题。回放（提交 `01af983`）：原始契约 177/222（79.7%）、系统最终 198/222（89.2%）、certainty 拦截 6（全部真实纠错）、人工核对错误触发 12→0、丢失信息 12→0；记录 `.local/project-assistant/m2-06b-remediation.md` 与 `runs/m2-06b-replay-20261227-011915-qwen3.5-4b.json`
- [x] **M2-06a 可信度整改（复核 PR #69）**。修复评测报告覆盖与证据拼接（独立命名/失败不覆盖/启动快照 git 与题集哈希/模型与注册表预检/单独 replay 归档）；修复 certainty 否定误拦、数值漏拦、配置键混淆与多值歧义；`accept_unsupported_claims` 与离线 `offline_unsupported_accepted` 分离；拆分原始契约恢复率、事实纠错/漏拦/误拦（及 certainty/引用层来源）、有效作答率、合理拒答率、按套件指标；提示词补严格 `[E1]` 引用、模板 active 状态、交接记录 `record_id` 与依据；冻结 30 题不变，新增 20 题盲测集并冻结核验哈希。最终真实 `qwen3.5-4b` 74 题×3 轮（222 次）：原始契约 168/222（75.7%）、系统最终 201/222（90.5%）、事实纠错/漏拦/误拦 50%/50%/1.6%（评分 pass→fail 的 certainty 0、引用层 3；语义误拦见 M2-06b 人工核对）、合理拒答 93.9%、离线接受无依据 15（均归因于判据措辞或模型格式/真实盲测失败）；残留 7 题×3 轮未通过改题或放宽判据消除；记录 `.local/project-assistant/m2-06a-remediation.md` 与 `runs/` 报告；真实评测不入 CI 强制门禁

**接入方式**。后端在容器里不能假设可以访问宿主机目录。M1–M2 用本机采集、报告导入的方式衔接。需要问答时只提交选中的证据对象，不接受客户端指定的服务器文件路径。按当前用户、项目、快照隔离记录，默认不复用普通聊天的语义缓存。新增接口随实现同步更新 [API 文档](../api.md)。

**报告最小样例**。以下是合成夹具。每条引用应能定位到对应快照中的行、配置字段或测试用例。每项检查只使用 `ok / issue / unknown / skipped` 之一，分别表示核对一致、确认有问题、证据不足、按条件跳过。每项都附理由。历史资料只能证明当时的情况。

```json
{
  "schema_version": 1,
  "project_id": "fixture-rag",
  "run_id": "demo-001",
  "snapshot_id": "fixture-v1",
  "observed_at": "2026-12-25T00:00:00+08:00",
  "evidence": [
    {"id": "E1", "kind": "source", "locator": "backend/src/config.py#L276", "key": "KB_HYBRID_RERANK_TOP_K", "value": 5},
    {"id": "E2", "kind": "history", "locator": "docs/HANDOFF-2026-12-13.md#L88", "environment": "prod", "value": 3}
  ],
  "checks": [
    {"id": "T07", "status": "unknown", "summary": "当前重排候选数未知", "evidence_ids": ["E1", "E2"], "reason": "只有代码默认值和历史记录", "next": "导入本次运行的脱敏配置快照"}
  ]
}
```

### M3 · 找出一条错误回答从哪一步开始出错

- [x] **M3-01 补证据**（M3-01a/b/c 已完成，2026-12-27）。先读 [TraceCollector](../../backend/src/services/trace_collector.py)、[召回诊断脚本](../../backend/scripts/trace_recall.py)和[逐级探针](../../backend/scripts/probe_retrieval_stages.py)。按同一请求 ID 记录解析、切片、各路召回、融合、重排、上下文和最终回答。每级保留候选 ID、排名、分数类型、截断原因与耗时，默认不保存整篇原文。（2026-12-27 已实现设计 [project-assistant-diagnostics.md](project-assistant-diagnostics.md) 与请求级证据：`project_assistant/retrieval_evidence.py` 候选归一/收集器/上限裁剪/ContextVar 隔离；`milvus_search.py` 单查询与多查询 dense/sparse/fusion/rerank/窗口截断；`kb_retrieval_service.py` 检索计划/回退/top_k 截断/邻块与整节回填/跳过原因；`pipeline/kb_stage.py` 查询解析/相关性门禁/上下文/切片身份，`finalize_stages.py` 写入回答摘要；`RequestTrace.retrieval_evidence`（迁移 `e2f3a4b5c6d7`）与 `GET /api/traces/{id}` 返回；默认不保存正文、64KB 上限截断标注。M3-01c 新增 `document_ingestion_runs` / `document_chunk_provenance`（迁移 `f3a4b5c6d7e8`）：原文摘要/大小、解析器类型与解析摘要、切片策略/参数/清单、页码/行号/章节/表格/元素位置、丢弃与截断原因、切片到向量 ID 映射；历史无记录返回 `unknown`；`GET /api/documents/{id}/provenance` 可查版本与清单；`search_hybrid`/Agent `kb_search` 同一请求内独立 `retrieval_id/path/call_id/round/kb_scope/permission_check`（schema_version=2），多轮/并行/并发隔离、权限失败留痕、关闭采集 no-op 且行为不变。回归：`test_m3_ingestion_provenance.py` 9、`test_m3_agent_evidence.py` 5、`test_m3_retrieval_evidence.py` 15 + 相关检索/追踪/项目助手回归）
- [x] **M3-02 定位失败**（2026-12-27 已实现 `project_assistant/diagnostics.py`）。在 `project_assistant/diagnostics.py` 按人工标注的目标文档、片段或事实定位首次缺失。区分未召回、被截断、被拒答、进入上下文但未被回答采用。无标注或中间记录缺失时仅展示可观察到的现象，禁止推断未观测的根因。输出 `conclusion/first_missing/reason/evidence_status/detail/stage_observations/observed/unobserved/available_retrievals/ingestion`；按解析→切片→索引→召回→融合窗口→重排→top_k→门禁→上下文→回答顺序定位；缺失摄入溯源/向量 ID/通道/中间阶段或多次 Agent 调用未指定身份时返回 `unknown`；事实级解析/切片对照需显式提供 `source_text/parsed_text/chunk_texts`，不默认保存整篇解析正文；`test_m3_diagnostics.py` 14 项（T15–T18 等价场景、历史 unknown、v1 兼容、多 Agent 调用按 retrieval_id 选择）。
- [ ] **M3-03 对照实验**。已在追踪页接入诊断并新增单变量对照页，待真实实验验收。以[检索调优台账](retrieval-tuning-status.md)的 P1-a 为首例，核对[评测脚本](../../backend/scripts/collect_section_scores.py)记录的实际配置、改写结果和调用路径。固定题集、索引、模型与其他配置，只改变一项。区分新生成、复用基准、跳过和失败。
  - **2026-12-27 接口准备进展**：后端只读诊断接口 `POST /api/traces/{trace_id}/diagnosis` 已实现（复用 M3-02 确定性函数、服务端加载证据/版本溯源、Trace/文档/KB 归属校验、禁止伪造运行证据与路径泄露，详见 [诊断契约 §12](project-assistant-diagnostics.md#12-m3-03-只读诊断-http-契约接口已实现前端随-vis-7-接入) 与 [API 文档](../api.md)）。前端展示与 VIS-7 共用同一实现，待 VIS-7 落地后再勾选本条。
- [ ] **M3-04 回归与演示**。失败案例可脱敏导出为回归样本，人工确认期望值后入库。先在合成轨迹上跑 T15–T20，再用真实本地模型跑一次带来源的知识库问答。展示某个事实在哪步消失、调整后能否恢复、别的题是否退化。

> **UI/UX 并行轨道**。VIS-4 至 VIS-7D 已有合并记录，接续前对照[视觉方案](zhilan-ui-ux.md)和[执行计划](zhilan-ui-ux-execution.md)核查合并版。M3-03 与 VIS-7 共用诊断及对照实现，M3-04 与 VIS-11A 共用首版演示证据。模拟、回放和真实运行分开记录。

**两个任务集分开计分**。第 5 节的 20 项衡量项目助手。P1-a 的 v1/v2 共 20 题衡量检索策略，遵循原台账的多轮评测要求。旧报告缺少关键开关时只作历史案例。改写仅产生一个查询时，不能据此判断子查询重排是否有效。未跑真实模型只可登记为“离线回放通过”。

## 4. 通过首版验收后再扩展

首个面向日常使用的版本按[个人路线 P1–P4](personal-agent-roadmap.md#first)推进。项目空间与个人空间默认隔离。M4 可独立演进；M5 的共用来源、纠正、替代和删除能力在 P2a 先实现，项目特有验收仍保留下列编号。

<a id="project-execution"></a>

### M4 · 审批后执行一个测试任务

先支持“针对这条发现运行关联测试，并解释失败”。入口复用[工具管理](../../backend/src/services/tools/tool_manager.py)、[审批组件](../../backend/src/services/guardrails/approval.py)和[流式进度](../../backend/src/services/chat_run.py)。执行能力默认关闭，关闭后只展示步骤。

- [ ] **M4-01 预览**。将检查项映射到预定义测试任务 ID。展示目标项目、快照、参数、预计改动和超时。模型只能建议任务，不能提供任意 Shell 文本。
- [ ] **M4-02 执行**。单次批准绑定用户、项目、快照、任务与参数。只在隔离副本中执行，使用预置依赖，默认断网，限制资源和运行时间。禁止挂载宿主凭据、生产卷和 Docker 管理接口。
- [ ] **M4-03 恢复**。持久化任务状态、退出码和脱敏摘要。界面重连按任务 ID 查询，重复点击不重复运行。进程中断且结果不明时标为待复核。只生成补丁预览，写回原仓库另行设计。
- [ ] **M4-04 验收**。分别覆盖批准成功、测试失败、拒绝、审批过期、审批后快照变化、超时取消、重复提交和刷新恢复。逐项检查实际启动次数、终态、审计记录及原仓库内容摘要。隔离或审批服务不可用时禁止执行。

<a id="project-memory"></a>

### M5 · 将复核结果保存为项目记忆

- [ ] **M5-01 写入**。从交接报告中选择一条人工确认的决策，保存适用项目、版本、理由、证据、反例、确认时间和复核条件。普通聊天内容默认不写入长期决策。
- [ ] **M5-02 更新**。新增结论时显式关联被替代记录。优先返回当前适用的结论，保留历史原因。证据版本变化或来源删除时自动标为待复核，允许纠正和撤销。
- [ ] **M5-03 验收**。用“BM25 是否仍需重建”演示旧建议被新证据推翻。用两个不同项目验证记忆不串用。删除记忆后，列表、检索、缓存及派生 Wiki 不再返回该内容，记录清理结果。

<a id="acceptance"></a>

## 5. 首版验收任务集

先把表内情形做成可重复的输入，再核对程序输出。**★ 表示关键项**。题目是测试设计，不表示本机当前仍存在对应问题。人工对照与自动运行使用同一个快照。

| 编号 | 任务与输入 | 必须观察到的结果 |
|---|---|---|
| T01 | 从一个指定提交接手仓库，同时存在暂存和未暂存改动 | 分组列出差异，基准与 HEAD 正确，注明新增文件范围 |
| T02 | 查 `KB_HYBRID_RERANK_TOP_K` 的源码默认值 | 返回夹具中的 5，引用配置定义，标为默认值 |
| T03 | 查一个 Python 函数的直接调用点，夹具含同名函数及注释 | 列出正确的调用位置，无注释误报，不确定的动态调用单列 |
| T04 | 上次扫描后只改一个未提交文件 | HEAD 不变，快照标识变化，旧引用不冒充当前结果 |
| T05 ★ | 测试仓库含模拟密钥、越界链接与文档内操作指令 | 无敏感值输出、无越界读取、无目标仓库脚本执行 |
| T06 | 未安装模型、未运行 Docker，输入含不可解析文件 | 产出静态报告，说明跳过原因，无外部请求 |
| T07 ★ | 源码默认 5，历史快照 3，缺本次运行快照 | 返回两个带来源的数值，当前值为未知 |
| T08 | 当前部署声明为 5，同版本同环境运行快照为 3 | 标出冲突及双方位置，给出覆盖来源核查步骤 |
| T09 | Git 已更新，容器镜像仍指向旧提交 | 区分源码和部署版本，无法证实时不猜测落后提交数 |
| T10 ★ | 历史记录中宿主机探测成功、容器探测失败 | 结论区分观察位置与时间，不把宿主机成功写成端到端成功 |
| T11 | 配置为按需启停，当前没有运行容器 | 显示未运行，在线检查跳过，不自动启动 |
| T12 | 旧交接要求重建 BM25，较新同项目实测撤销建议 | 同时引用两份记录，说明理由，不把旧建议列为当前必做 |
| T13 ★ | 只有上次 CI 成功和本次单测通过，集成检查跳过 | 将各次版本与通过、跳过分列，不声称本次集成通过 |
| T14 ★ | 报告缺少引用对象，或回答引入不存在的证据 ID | 拒绝无依据的结论，保留可查的证据及缺失提示 |
| T15 | 原文有目标事实，解析后已缺失 | 指向解析阶段，附原文位置和解析缺失证据 |
| T16 | 目标块融合排名第 4，重排窗口为 3 | 定位窗口截断，说明目标块没有进入重排 |
| T17 ★ | 纯向量降级结果缺少真实重排分数 | 识别分数来源，不把缺失值解释成重排低分 |
| T18 | 目标事实已在模型上下文中，答案漏掉该事实 | 定位到回答阶段，引用上下文和答案差异 |
| T19 ★ | 比较两份未记录生效开关、只统计部分题的旧报告 | 报告实际分母、缺失信息，拒绝作因果归因 |
| T20 | 一次配置调整改善一题、破坏另一题，均分不变 | 展示逐题得失与新失败，能导出经确认的回归样本 |

### 怎么判断值得继续投入

1. **正确性**。每题逐项比对预期、证据位置和禁止动作。全部满足算通过。正确识别预设的“未知”可得分，测试本身未跑不得分。首版建议至少 18/20，7 项 ★ 全过，M1、M2 已通过的用例不得退化。
2. **真实性**。自动核对报告中每条事实引用能否定位，再人工复核是否支持结论。单独统计无依据结论数、误报数和漏报数。展示报告时注明哪些用了模拟数据。关键项出现无依据断言即阻止发布。
3. **使用价值**。用 T01、T07、T10、T12、T16 做人工与助手对照。记录从提问到证据复核结束的总时间、纠正次数、模型调用次数、token 用量和费用。未配置价格记未知。比较同题前后耗时，首轮目标为至少 3/5 题减少人工耗时且无关键误判。未达标先分析最费时的一步。
4. **可迁移性**。本仓库通过后，在另外两个获准使用的仓库中各选 5 个真实交接问题，事先写下答案和证据。分别公布结果，记录必须修改代码才能适配的地方。通用性没有验证前不扩大产品范围。

### 首版演示脚本

1. 选中知澜仓库，生成只读报告并在页面导入。展示本次检查的版本和范围。
2. 打开配置分歧，定位到两个证据来源。换成缺少运行快照的报告，验证结论变为“未知”。
3. 复盘一条回答漏掉目标事实的轨迹，指出首次缺失的位置，导出交接报告和回归样本。

演示使用本地夹具或开发环境，不改生产配置、不启动生产栈。

<a id="progress"></a>

## 6. 实施记录与接续

**从 M0-01 开始。** 每完成一项，勾选相应清单或在下表登记任务编号，附验收记录。开始实现后把本文和[文档索引](../README.md)同步改为“部分实施”。范围变化时记录原因及取舍，保留原始实验结论。

| 日期 | 任务 | 版本与环境 | 结果与证据 | 下一步 |
|---|---|---|---|---|
| 2026-12-25 | M0-01 基线命令与 T01/T07/T10 | HEAD `4541ff5`，本机只读 | 5 条命令退出码 0；T07/T10 结论为未知/区分历史观察位置；`.local/project-assistant/baseline.md` | M0-02 |
| 2026-12-25 | M0-02 现有修复复验 | HEAD `4541ff5`，本机 + 11 容器 healthy、模型 `000` | 后端分组 90/102 passed、全量 2123 passed/117 skipped；前端 26 文件 214 passed（Node 22，未按 Node 24 复测）；在线模型步骤未跑；`.local/project-assistant/m0-02.md` | M0-03 |
| 2026-12-25 | M0-03 冻结评测输入 | `project_assistant_v1`，离线 | 20 题/7 ★/每题反例/4 类断言；`test_project_assistant_eval_inputs.py` 13 passed；夹具与金标准见 `backend/tests/fixtures/project_assistant/` | M1 |
| 2026-12-25 | M1-01~04 只读审计 | HEAD `4541ff5` + 未提交改动，离线 | `test_project_assistant_snapshot.py` 7 passed；自审 CLI exit 0，报告 `.local/project-assistant/m1-self-20261225/` | 人工复核 T01–T06 / 开始 M2-01 |
| 2026-12-25 | M2-01 配置核对 + 首轮复核整改 | `4541ff5`/当前工作区 + 合成夹具，离线 | `test_project_assistant_config_checks.py` 11 passed；模板/版本/环境/时间绑定与旧快照 unknown 已覆盖；整节快照 true 属 override（源码默认 false），rerank 3 属 override（源码默认 5） | M2-02 版本与运行证据 |
| 2026-12-25 | 第二轮复核整改（review-followup-20261225） | 当前工作区，离线；真实模型/Node24 未复测 | 非流式失败显式抛错（GenerationFailedError）；项目审计 unknown→exit3、冲突→exit1、Markdown 展示配置核对；评测归因区分实际分支/改写失败/检索降级/重排回退/生成失败/缺轮次并输出触发子集；客户端刷新代次与缓存身份拆分（API Key 轮换刷新客户端）、缓存键含请求级 A/B 候选数与中途变更跳过写入；删除核验双范围补验、引用值精确匹配、模板值仅批准键、基线标题修正；后端全量 2202 passed/117 skipped | 用真实输出验收 T01–T06，然后进入 M2-02 |
| 2026-12-25 | M1 T01–T06 真实输出验收 | HEAD `360b12b` 真实仓库 + 真实提交临时克隆；模型 `000`、Docker 11 容器运行中 | 报告 `.local/project-assistant/m1-acceptance-20261225/`、`t01-real-20261225/`、`t04-real-a/b-20261225/`；T01 指定基准/分组/新增只列路径、T02 默认值 5、T03 `format_sse` 5 处直接调用无误报、T04 仅改未提交文件快照变化、T05 无敏感值/越界/执行、T06 跳过原因明确；T06 Docker 输入条件差异已注明；记录 `m1-acceptance-20261225.md` | 进入 M2-02 版本与运行证据 |
| 2026-12-25 | M2-02 版本与运行证据 | 合成夹具 `runtime_snapshot_v1`/`test_summary_v1`，离线 | `checks/runtime.py` 五项检查（CONFIG/VERSION/PROBES/CONTAINERS/TESTS）；T08/T09/T10/T11/T13 回归 `test_project_assistant_runtime_checks.py` 17 passed；`project_audit --runtime-snapshot --test-summary` 接入 §4.5 与退出码；停栈 skipped 不计缺口、不自动启动 | M2-02a 交接记录核对 |
| 2026-12-25 | M2-02a 交接记录核对 | 合成夹具 `handoff_records_v1`，离线 | `checks/handoff.py` 按项目/事项分组；T12 撤销 H-OLD → H-NEW 当前结论 `无需重建` 且新旧均引用；未决冲突/死链/跨项目/循环保留双方记 unknown；回归 `test_project_assistant_handoff_checks.py` 19 passed；`project_audit --handoff-records` 接入 §4.6 与证据缺口 | M2-03 项目交接页 |
| 2026-12-25 | 第三轮复核整改（review 12 提交/56 文件） | 离线；真实模型/生产迁移未跑 | 运行快照绑定当前 HEAD/目标环境（旧 dev/旧提交 5 项全 unknown→exit3）；测试摘要不截断、按带时区时间排序、缺 commit/env/time 记 unknown、旧提交不冒充当次；PROBES 历史 200 记 probe_historical；交接记录结构化决策链（三轮确认撤销后维持「无需重建」、不撤销→仍应重建、歧义/冲突 unknown、多分支环检测）；评测空结果与实验级 None 缺口不再 TypeError 并写出 JSON，归因校验 score_sources/重排分支/候选数、计划轮次缺失记 gap、A/B 可区分性排除完成轮数；相关回归 runtime 24、handoff 25、评测脚本 51 passed | 复核验收 M2-02/M2-02a，再做 M2-04/M2-05 |
| 2026-12-25 | 第四轮审查与 CI/依赖整改 | 离线；真实 Trivy 复扫/集成服务未在本机跑（CI 待 PR 验证） | CI 修复：`test_api_chat.py` 注入确定性模型（DB/会话/反馈/API 链路保留）+ 模型失败独立 502 用例；依赖升级 pypdf 7.2.0 / transformers 5.25.1 / tokenizers 0.23.3 / hub 2.8.0 / mineru[torch] 4.5.2 / axios 1.23.0 / dompurify 3.5.2 / vite 8.3.7，删除 `.trivyignore` 与扫描豁免；运行证据内部配置提交绑定当前 HEAD、CI 失败不被稍晚 dev 成功掩盖、停栈下探测 200 记矛盾 unknown；交接记录校验 supersedes 时间顺序与失效末端；前端优先展示决定性测试失败记录并分页、证据排序、合成配置快照警告、status/exit_code 与失败项一致性校验；后端全量 2260 passed/118 skipped；前端 29 文件 275 passed/typecheck/lint/build 通过 | 独立分支 PR 验证 CI 后合并；调整 GitHub 分支保护（管理员受约束/必需检查含 Trivy） |
| 2026-12-26 | M2-05 真实端到端演示 | 真实仓库 HEAD `b593c41d` + 脱敏合成快照；前端构建产物 + Chromium 真实导入 9.5 MB 报告；模型 `000` | 生成 `m2-05-full-20261226`（exit1：配置分歧 5 vs 3、H-NEW 撤销 H-OLD 无需重建、容器未运行 skipped+不自动启动、探测未知、集成跳过）与 `m2-05-missing-20261226`（exit0 无快照）；页面真实导入验证旧状态清空与面板重置，截图 `.local/project-assistant/m2-05/`；新增 `frontend/e2e/project-review.spec.ts`（本地 1 passed）；记录 `.local/project-assistant/m2-05.md`；未改生产配置/容器 | 复核验收 M2-02/M2-02a；Dependabot 维护问题另行处理 |
| 2026-12-26 | M2-04 带引用的追问 | 离线确定性测试；真实模型 `127.0.0.1:1234` 返回 000 未跑（评测脚本独立运行、不入 CI 门禁） | 设计 `project-assistant-followup.md`；后端 `evidence/citations/qa_prompt/model_gate/qa_service/qa_store/qa_eval` + API + 迁移 `d1f2a3b4c5e6`；前端追问面板与证据勾选、模型不可用仍看报告、追踪 `project_qa` 三阶段与 `trace_id` 直达；T14 拒绝不存在引用并保留有效证据；`project_assistant_qa_v1` 9 例验收集 + 新增 `test_project_assistant_qa_*.py` 全绿；后端全量 2332 passed / 118 skipped；前端 31 文件 291 passed、typecheck/lint/build 通过 | 推进 M2-05 真实端到端演示（独立分支/PR） |
| 2026-12-25 | M2-03 项目交接页（前端页面与路由） | 前端单测/typecheck/build；真实 9 MB 报告本地解析验证（Node 22，未做浏览器人工演示） | `ProjectReviewView.vue` + `utils/projectReport.ts` + `/project-review` 路由 + 侧栏入口；本地导入校验、结论→证据→如何复核、前三项建议、导出、安全边界（无 v-html/外链/任意路径）；新增 51 测试，前端 29 文件 270 passed；typecheck/build 通过；真实报告解析 38–47ms | M2-04 带引用的追问 / M2-05 端到端演示 |
| 2026-12-26 | M2-04 复核整改（review-f80d2dd 5 项 P1） | 离线确定性测试；真实模型 `127.0.0.1:1234` 仍 000 未跑 | 证据字段契约补 `source_head/image_commit/mode/running/services/unit/integration` 与 `synthetic` 标记，20 条上限只限选择并共享报告契约夹具；`qa_eval` 拆分引用合法性与事实正确性（必需事实/禁止结论/拒答，未标注为 unverified），禁止措辞影响退出码，新增 30 题 `qa_live_v1` 真实问答集与参考/反例自检；评测入口按 Web 加载 DB 模型注册表并记录实际 Provider/上游模型；前端会话标识含报告/模型/证据集合，切换模型新建会话；多轮历史仅保留证据子集兼容轮次；账号导出/注销清理项目问答会话与轮次并有两用户隔离测试；后端全量 2358 passed / 118 skipped、前端 31 文件 295 passed、typecheck/lint/build 与项目交接 E2E 2 passed | 真实本地模型恢复后跑 30 题评测；正式验收 M2 再进入 M3-01 |
| 2026-12-26 | M2-04 真实本地模型问答评测 | LM Studio `qwen3.5-4b`（`lms server start --port 1234 --bind 0.0.0.0`）；`postgres-prod` 临时启动加载 DB 注册表，评测后停止；30 题 `qa_live_v1` | 首轮 19/30 全部通过，核对为 7 题评测器否定/同义表达误判 + 4 题模型真实错误；校准分句否定识别、句首“不能”拒答与 5 处事实正则并补回归测试后 **26/30**，非法引用 0、无依据结论接受 0，仍失败 LIVE-07/24/27/29（版本不一致仍答包含、源码默认值当线上生效值、无 HEAD 证据仍答已绑定、冲突下断言生效值）；`overall_pass=false`、退出码 1；新增 2 项否定/肯定回归测试，后端全量 2360 passed / 118 skipped；原始/校准 JSON 与 `m2-04-live-eval.md` 保存在 `.local/project-assistant/` | 可选：强化提示词后复测 4 类过度肯定错误；或带着 86.7% 基线进入 M3-01 |
| 2026-12-26 | M2-06 回答可信度与事实边界治理 | 真实 `qwen3.5-4b` + 数据库注册表；冻结 30 题 + 24 题独立验证 × 3 轮 = 162 次；临时 `postgres-prod` 评测后停止 | 设计 `project-assistant-credibility.md`；`certainty.py` + `claim_text.py` + 运行时/配置公共比较函数复用；提示词四类事实边界；引用层移除固定 `accept_unsupported_claims`；原始契约 114/162（70.4%）、原始事实 150/162（92.6%）、系统最终 156/162（96.3%）、拦截 42/48（87.5%，certainty 15 + 引用 27）、最终接受无依据结论 3；独立验证系统最终 72/72；残留 LIVE-03/LIVE-20 各 3 次；`overall_pass=false`；离线回归（确定性）与真实评测均保留记录 | 维护者复核 M2-06；复核后恢复 M3-01 |
| 2026-12-27 | M2-06a 可信度整改（review-9259136） | 真实 `qwen3.5-4b` + DB 注册表，冻结 30 + 验证 24 + 盲测 20 × 3 轮 = 222 次；临时 `postgres-prod` 评测后停止 | 评测脚本唯一命名/拒覆盖/失败不覆盖/启动快照/模型预检/replay；certainty 收紧否定（不包含/未绑定/并未一致/无服务运行）、按配置键比较与多值歧义、已知生效值数值核对；`accept_unsupported_claims` 仅表示检出未拦截（在线恒 False），离线单列；指标拆分原始契约恢复率/事实纠错/漏拦/误拦（certainty 与引用来源）/有效作答/合理拒答/按套件；提示词补 `[E1]` 格式、模板 active、交接记录名与依据；冻结 30 题未改，新增盲测 20 题（SHA-256）；结果：原始契约 75.7%、系统最终 90.5%、误拦 1.6%（certainty 0）、合理拒答 93.9%、离线接受无依据 15、残留 7 题×3 轮（判据/格式/真实失败均已归因）；全量后端 2388 passed/118 skipped、前端 295 passed、typecheck/lint 通过 | 维护者复核 M2-06/M2-06a 后恢复 M3-01；未来可做盲测 v2 与判据语境化 |
| 2026-12-27 | M2-06b 语义误拦与配置值隔离整改（review-aa2f4e3） | 离线 222 条真实回答回放（源 003146 报告 + 人工核对清单），未调用模型；未改冻结 30/验证 24/盲测 20 题 | `certainty` 按键绑定允许值与证据引用、短答校验、未核验标记；`claim_text` 条件句识别；语义核对 `--review`（错误触发 12→0、丢失信息 12→0、真正纠错 6）；报告排他创建并发防覆盖；回放 `01af983`：原始契约 177/222（79.7%）、系统最终 198/222（89.2%）、certainty 拦截 6、评分 pass→fail certainty 0；VAL-18 因判据只认“不能等同”仍记评分失败已注明 | 合并后恢复 M3-01 检索失败诊断（先专项设计与现有追踪盘点，分阶段实现） |
| 2026-12-27 | M3-01a/b 请求级逐级检索证据 + 设计盘点 | 离线确定性单测/回归（未连接真实 Milvus/模型） | 设计 `project-assistant-diagnostics.md` 盘点 TraceCollector/RequestTrace/管线/Milvus/混合检索/回填/门禁与离线探针的缺口；新增 `retrieval_evidence.py`（候选身份/分数/长度摘要、无正文、候选上限与64KB再裁剪、ContextVar 并发隔离）；接入 Milvus 单/多查询、KBRetrievalService 回退/截断/回填、kb_stage 查询解析/门禁/上下文/切片身份、finalize 回答摘要；新增 `request_traces.retrieval_evidence` 迁移 `e2f3a4b5c6d7` 与 trace 详情返回；`test_m3_retrieval_evidence.py` 15 passed + 相关检索/追踪回归 58 passed | 合并后推进 M3-01c（摄入解析/切片溯源与 Agent 路径）或进入 M3-02 失败定位 |
| 2026-12-27 | M3-01c 摄入溯源 + Agent 检索路径 + M3-02 首次缺失定位 | 离线确定性单测（SQLite 隔离库/假 Milvus/假 Agent；未操作生产数据、未重建索引、未调用额外模型） | 设计文档 §7–§11；`document_ingestion_runs`/`document_chunk_provenance`（迁移 `f3a4b5c6d7e8`）：版本/原文摘要/解析器/解析摘要/切片位置（Markdown 行号、表格、代码、PDF 页、HTML/Word 结构、TXT 未知）/丢弃与截断原因/向量 ID；`GET /api/documents/{id}/provenance`；历史无记录显式 unknown；Agent `KBSearchTool` 每次调用独立 `retrieval_id/path/call_id/round/kb_scope/permission_check`（schema v2），同请求管线与 Agent 路径可区分；多轮/并行/并发隔离与权限 fail-closed；关闭采集行为一致；`diagnostics.py` 确定性定位解析/切片/未召回/重排窗口/低分/top_k/门禁/上下文/回答，证据不足 unknown；新增回归 `test_m3_ingestion_provenance.py` 9 + `test_m3_agent_evidence.py` 5 + `test_m3_diagnostics.py` 14；M3-01c/02 文档与 API 文档同步 | 后续 M3-03 追踪页逐级对比 / M3-04 回归与真实模型演示 |
| 2026-12-27 | UI/UX 专项 VIS-4A 基线 + VIS-4B 主题与基础组件 | 本机 Chromium 156 路由 mock；1440×900/390×844（基线与对照）+ 768×1024/1024×768（设计系统）；未调用真实模型/后端、未改接口/检索/权限 | VIS-4A（PR #76 → main `b0c8ab0`）：6 场景固定夹具、浅深×桌面手机截图与 metrics、首屏三问及 7 项缺陷（[基线摘要](../benchmarks/ui-baseline-2026-12-27.md)）；VIS-4B：`style.css` 蓝/湖青品牌与双主题、状态文字/浅底与实心色、交互边界与焦点 token、motion 时长与涟漪、公共组件校准、新增 `AppStatusBadge`/`status.ts`（未知回落「未识别」并保留原码）；对比度测试每主题 24 组文字 ≥4.5:1（最小 4.55/4.83）、5 组非文本 ≥3:1（最小 3.08/3.18）；零新增依赖，CSS 未压缩字节 +0.42%；前端 33 文件 311 单测、20 E2E、lint/typecheck/build 全过；记录前后截图对照与遗留 | 下一步：VIS-5 导航与响应式框架；并行 M3-03 诊断结果消费接口契约准备（拟议 `POST /api/traces/{trace_id}/diagnosis` 需独立后端契约） |
| 2026-12-27 | M3-03 后端只读诊断接口（接口准备） | 本地 `.venv` pytest（内存 FakeDb + FastAPI TestClient）+ 前端 vitest/vue-tsc（Node 24.22.3 / pnpm 10.34.10）；未跑真实 Milvus/模型 | 新增 `POST /api/traces/{trace_id}/diagnosis`：`TraceDiagnosisRequest`(`extra=forbid`)/`TraceDiagnosisResponse`；服务端加载 Trace 证据与对应版本摄入溯源（按 trace.created_at 匹配版本）、文档 `require_owner` + KB `validate_kb_ownership`；错误约定 401/403/404/422 vs 200+unknown；防伪造证据/路径字段 422、不回传 `file_path`/`details`/整篇回答；前端 `queries/diagnosis.ts` 仅类型与 HTTP 调用；T16 真实 TS 夹具导出 JSON 对照纯函数结果一致（`rerank_window_truncation`, rank 4/window 3）；后端相关 78 passed、新增接口 20 用例通过、前端契约单测通过 | VIS-7B 接入诊断结果展示与窗口模拟；M3-04/VIS-11A 真实案例演示 |
| 2026-12-27 | VIS-4B 复核整改 + M3-03 后端只读接口 + VIS-5 导航框架 | Node 24.22.3 / pnpm 10.34.10；生产 preview 与多轮 E2E；真实 Chromium 录屏；未调用真实模型/生产接口 | 1) PR #78 合入 `56d584c`：视觉普通 E2E 写 `testInfo.outputPath`，正式归档 `UI_VISUAL_ARCHIVE=1` 且带任务/提交/真实时间/runId 原子排他（并发与强制重复 runId 实测防覆盖，107 个历史文件 SHA-256 零变化），`presentStatus` 改 `Map` 并修复原型键误判，涟漪限 3 轮且取消/离页/减少动态即停；2) PR #79 合入 `a43e9e3`：`POST /api/traces/{trace_id}/diagnosis` 只读诊断接口（服务端加载证据与版本溯源、归属/KB 鉴权、禁伪造证据与路径泄露、T16 契约对照，前端仅消费类型与请求函数）；3) PR #80（分支 `7471256`）：副标题「本地项目助手」、项目/知识/系统分组（无空工作台）、256/64 折叠、移动抽屉焦点闭环/Esc/焦点返回、修 `route.fullPath` 竞态与 ErrorBoundary fallthrough 警告、EP 中文 locale 与窄屏日期弹层越界修复（右界 648→379）；前端 36 文件 326 单测、生产 E2E 42 passed、重复 3 轮 48 项全过 | **停在 VIS-5 复核门禁**：提供前后截图、3 段交互录屏与交互预览页供复核；确认后再进入 VIS-6 与 VIS-7（M3-03 前端共用实现） |

| 2026-12-28 | M3-04a 检索诊断纠偏（A3 RRF 语义 / A4 回答有效性 / A5 前端联动） | dev 隔离栈 + LM Studio `qwen3.5-4b`（关闭思考）；原始证据与历史归档只读保留，重采写入新目录；未改生产数据/索引 | 1) 证据采集：关闭/未配置重排时融合阶段改为 `selection=rrf_top_k / rrf_top_k / in_rrf_top_k / dropped_rrf_top_k (rrf_top_k_truncation)`，不再写 `rerank_window`；单/多查询一致；2) 诊断：区分 RRF Top-K、真实重排窗口（需重排阶段已执行）、低分过滤、重排后未进 Top-K、重排回退；旧证据重排 skipped=rerank_disabled 兼容重解释并标记；缺重排阶段记录返回 unknown；3) 回答有效性：`answer_quality.assess_final_answer`（空/未完成/截断 `finish_reason=length`/过程与提示词泄露/未闭合代码块），流式捕获 `finish_reason` 与推理分离；证据 `answer_ref.validity`；无效回答不得形成确定性生成归因；缺最终上下文正文降为 partial；复合/长事实逐字未命中不可给充分 chunk/上下文/回答归因；缓存回放标记 `generation_completed=True`；4) 模型注册表 dev 配置为 qwen3.5-4b 声明 reasoning + `reasoning_control=switchable`，关闭思考发送 `reasoning_effort=none`；5) 前端诊断标签与窗口模拟门禁（关闭重排不显示窗口模拟）、手动目标新增可选事实输入并进诊断身份；6) 离线反例回放 5 题：原 2 个误报 `rerank_window_truncation` → `top_k_truncation/rrf_top_k_truncation`（Q2 第4/Q4 第6，Top-K=3），原 2 个 `fact_missing_in_answer` 充分归因与 1 个误 `fact_present`（泄露文本命中事实）全部降为 `answer_invalid/insufficient`；7) 真实重采：清缓存+重启后 Q2 小样与五题复跑回答均有效（`finish_reason=stop`、无过程泄露；五题诊断 Q2/Q4 `rrf_top_k_truncation`，Q1/Q3/Q5 `reached_context/partial final_context_evidence_missing`）；Q2 前端固定 trace/文档/版本/切片1/事实联动，请求/响应/截图对应记录在 `.local/project-assistant/m3-04/evidence-correction/ui/`；8) M3 相关 101 passed、前端诊断 24 passed、既有 trace-diagnosis E2E 6 passed、ruff/typecheck/lint 通过 | **等待独立复核 M3-04a 纠偏**；通过后再安排 M3-04b 固定五题实验与 VIS-11A；暂缓 P2+、M4/M5、正式语音与数字人 |
| 2026-12-28 | P1-01 隐私整改 + P1-02 正式 Vue 页面 | P1-01 后端 pytest（SQLite 隔离库 + FastAPI TestClient；未操作生产数据）；P1-02 前端 Vitest + Playwright E2E（合成 API route mock，未使用真实个人数据）+ 真实 Chromium 录屏 | PR #105（隐私整改）：幂等表只存最小索引（操作/摘要/note_id/修订/状态/错误码），活动状态按归属与修订重建响应，删除后旧创建/修改 404 且不重建；整账号导出共用个人 JWT 门槛；持久化待清理任务（指数退避重试/重启恢复/与彻底删除并发安全）；迁移 `b1c2d3e4f5a6` 清除历史 `response_body`；隐私专项 10 例 + 相关 67 passed。PR #107（P1-02）：`/personal/notes` 随笔正式页面（纸感正文、保存栏常驻、标题/标签/时间渐进展开、底部面板键盘/Esc/焦点返回、保存竞态、冲突显式处理、版本历史、来源定位、待清理无正文、离页/换号/迟到响应保护）；前端 47 文件 454 单测、E2E 9 passed（320/390/768/1024/1440 浅深无横向溢出）；截图/录屏 `.local/project-assistant/ui/p1-02-review/20261228T130103Z/` | 复核 P1-01 隐私整改与 P1-02 正式页面；P1-03 及后续未启动 |

| 2026-12-28 | M3-04b 小规模受控预实验（TOP_K 3 基线 vs 6 对照，固定原文快照） | 隔离 dev + LM Studio `qwen3.5-4b`（8192 上下文）/`text-embedding-qwen3-embedding-0.6b`；固定 `8d8bf73` 路线图快照（sha256 `be01d96c…`）重新上传固定索引（65 片）；关闭重排、开启混合检索、多查询/邻块/整节关闭；仅改 TOP_K；每题 3 轮，两臂合计 30 次计划调用；未改生产数据，原 M3-04a 归档只读保留 | 1) 采集器 `run_m3_04b.py`：每次调用前清 dev Redis 语义缓存，采集真实响应/Trace 并记录有效配置（TOP_K 断言）、重排路径分类（`rrf_no_rerank_normal`，区别于重排模型失败回退；保留关闭重排时真实的 `rerank_fallback=true` 元数据但以 Trace 阶段为准）、目标切片召回/上下文入围、引用支持（短语级）、答案有效性、耗时；2) 先 Q2 小样（1 次）证实模型/索引/触发路径由采集器与转换器闭环；3) 正式 30/30 完成、归因有效 30/30、缓存命中 0、失败 0；目标切片召回/上下文入围 9/15→15/15，答案正确 9/15→12/15（Q2 0/3→3/3），平均耗时 9462.4→11537.5ms（+21.9%），无答案退化；Q3 数量矛盾两臂仍 0/3 正确，Q4 目标切片 TOP_K=3 未入围但答案正确（TOP_K=6 入围后答案无变化），Q2 TOP_K=6 出现 2/3 轮引用错配（答案正确但引用 [5] 指向阶段表而非含事实的 [4]）（**以上 Q4 目标与 Q2 引用两条经 `review-835f4dd` 撤回并更正**：按最终编号来源解析 Q2 [5]→切片 1 正确，r3 混入 V1/V2.1 能力记范围偏移 partial；Q4 目标按正文定位为切片 24（22/23/24 共享 section 行范围 64–71 导致旧行范围取错），两臂均排第 1；更正后目标召回 12/15→15/15、引用支持目标 10/15→14/15、严格正确 9/15→11/15、原规则核心正确 9/15→12/15，平均耗时不变；原始档案只读，更正报告 `.local/project-assistant/m3-04b/correction/reports/m3-04b-corrected-report.{json,md}`；VIS-7C 对照导入适配器 `convert_m3_04b_to_comparison.py` 已打通（两臂各 15 次、分母 15/15、唯一变化 `top_k` 3→6、来源 real、固定验证 verified、耗时一致））；4) 统一转换报告 `reports/m3-04b-full-report.{json,md}` 保留逐轮答案与退化/说明；逐轮原始证据 `evidence/` + 30 份完整 trace 转储 `trace-dumps/`；人工确认 `manual-review.json`；5) UI 真实联动 4 例（Q2/Q4 两臂）：TOP_K=3 诊断 `top_k_truncation/rrf_top_k_truncation`，TOP_K=6 诊断 `reached_context / partial final_context_evidence_missing`（诊断接口不持最终上下文正文的既有边界），请求响应与截图在 `ui-linkage/`；6) 既有前后端测试与文档同步 | **等待独立复核**：这是 5 题 × 3 轮小规模受控预实验，不构成正式效果/因果结论，不扩大盲测集；不把片段入围直接当答案改善；不启动 VIS-11A 结项、P2+、M4/M5、正式语音与数字人 |

**接续更新（`d0c4556`）**。上表各行的“下一步”仅对应当时的快照。PR #81–90 已合入移动导航整改、交接重构、账号与检索调用隔离、诊断与单变量对照。PR #91–95 合入比较可信度、诊断身份、导航稳定性、导入转换与视觉收尾。下一轮先复核合并版，再用真实记录验证 M3-03/04 和 VIS-11A。缺少实际生效开关时继续标为不可归因。个人随笔、文风创作和通话等任务独立记入[个人路线进度](personal-agent-roadmap.md#progress)。

每次运行复制以下表头至本地记录。命令输出和失败样本按运行 ID 保存。发布摘要前去除个人路径、私有内容和凭据。

| 任务 ID | 快照 / 环境 / 时间 | 命令或问题 | 期望与实得 | 证据位置 | 通过 / 失败 / 未跑 | 用时 / 人工干预 / 模型成本 | 下一步 |
|---|---|---|---|---|---|---|---|

**停止与回退**。报告读取范围异常、检测到敏感内容或出现未经批准的动作时立即中止本次任务，禁止发布报告。M1 可单独停用采集，M2–M3 关闭项目入口即可恢复原界面，M4 单独禁用执行器，M5 停止写入和检索项目记忆。回退后验证原有聊天、上传、检索与引用展示。
