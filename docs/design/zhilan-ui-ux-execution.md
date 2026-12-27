# 知澜 UI/UX 执行计划与验收清单

> 状态：部分实施（2026-12-27：VIS-4A 基线、VIS-4B（含复核整改）、M3-03 后端只读诊断接口（含历史时点归因整改）与 VIS-5/VIS-5a 已完成；VIS-6 项目交接与 VIS-7A 请求证据/阶段导航均已实现，待下一轮视觉复核；VIS-7A 仅展示观测事实，VIS-7B 根因展示门禁已随 M3-03 整改通过解除，前端接入随 VIS-7 推进）
>
> [视觉与交互方案](zhilan-ui-ux.md) · [M3 诊断设计](project-assistant-diagnostics.md) · [前端测试计划](frontend-test-plan.md) · [产品首版验收题](local-project-assistant-roadmap.md#acceptance)

## 1. 如何安排工作

第一批交付能复核项目状态、解释一次检索失败的界面。先做 VIS-4，再并行推进交接与诊断。VIS-5、VIS-6 只需共享样式稳定，VIS-7A 可提前用脱敏夹具开工。VIS-7B 依赖后端诊断结果。VIS-7C 与 M3-03 共用同一份对照界面。VIS-11 从首个 PR 开始执行，首批结束先验一次，不等所有页面做完。

| 批次 | 任务 | 建议投入（人日，未测） | 可交付结果 |
|---|---|---:|---|
| 基础 | VIS-4A/B、VIS-5 | 3–5 | 基线、色板、组件、导航与移动布局 |
| 交接 | VIS-6A/B | 2–4 | 从导入到核查、引用和追问 |
| 诊断 | VIS-7A/B/C | 5–9 | 请求证据、首次缺失和受限模拟、真实对照入口 |
| 首批验收 | VIS-11A | 1–2 | 两条主路径可演示，遗留问题分级 |
| 扩展 | VIS-8、VIS-9、VIS-10 | 6–10 | 问答引用、文档溯源与工作台 |
| 综合验收 | VIS-11B | 1–2 | 回归、可用性记录与项目演示 |

估算合计 18–32 人日，按单人有效开发时间估算，未包含新增后端接口、数据迁移、真实模型实验或 CI 等待。接口阻塞时先交付只读证据。没有实际对照数据时保留“尚无可比记录”，不得用模拟填补。

### 并行协作边界

- 从同步的 `main` 创建独立分支，每个可单独回退的切片一个 PR。开工先看工作区、当前提交、远端同名任务和本文记录。多个执行者同时工作时使用独立工作树，禁止在对方运行测试期间切换共享工作区分支。
- VIS-4/5 维护 `style.css`、`App.vue`、`AppSidebar.vue`、`components/ui/`。VIS-6 维护交接页。VIS-7 是 M3-03 的前端实现，统一维护 `TraceView.vue` 与 `queries/trace.ts`，M3 后端维护诊断函数、授权、接口和实验数据。接口变更先提交字段样例与契约测试。
- 每次交付附基线提交、截图对照、测试输出与未验证项。走现有 PR 和 CI 流程，合并后更新本文、[方案](zhilan-ui-ux.md)和索引。只有实现并有验收证据才勾选。

<a id="start"></a>

## 2. 可直接开工的第一张任务单

**VIS-4A · 建立可重复的页面基线**，建议分支 `feat/vis-4a-ui-baseline`。产物为可重跑的页面场景、基线截图和差异清单。这一批保持产品样式不变。

- [x] 记录 `git status -sb`、`git rev-parse HEAD`、Node、pnpm、浏览器、系统字体、缩放与设备像素比。工作树不匹配时分开归档。确认当前任务已覆盖哪些页面。
- [x] 复用 `frontend/e2e/fixtures.ts` 的登录和路由模拟、`project-review.spec.ts` 的两份报告。为追踪补一个旧记录和一个 T16 候选窗口夹具。固定时钟、匿名 ID、分数和网络结果，不依赖真实账号、模型或生产接口。
- [x] 录制交接页完整报告与缺快照、追踪列表与详情、带来源对话、知识库列表。首轮用 1440×900、390×844，各浅深两套。长页面同时保留首屏与关键区，标明动效是否关闭。
- [x] 为首屏记录三个问题。能否看见核心结论？从结论到证据需要几次操作？返回能否保留位置？记录移动溢出、焦点丢失、重复信息和现有用例失败。
- [x] 运行第 5 节命令，核对核心状态和文本断言。基线缺陷单列，不能用更新快照掩盖功能失败。截图归档到本机，仓库只留脱敏夹具、测试和摘要。

**退出条件**：另一位开发者可以在无模型、无生产服务的环境中重放相同页面。首个样式 PR 能与同一组数据逐页比较。

## 3. 分阶段实施

以下路径默认相对 `frontend/src/`。新增组件名称为建议，实施前先查同类组件与现有测试。

### VIS-4B · 主题与基础组件

- [x] 在 `style.css` 建立前景、表面、描边、焦点、状态、对照色和动效时长映射。优先调整语义变量，兼容现有 `primary-*`、暗色和 Element Plus 弹层。逐页清理与主题冲突的硬编码颜色，避免全库替换。
- [x] 用 `AppButton`、`AppBadge`、`AppCard`、`AppDialog`、`AppStateView`、`AppSkeleton` 校准主次操作、状态标签、加载、空态和错误。补检查项和诊断阶段状态到中文、图标和色值的映射，未知枚举回落到“未识别”并保留原码。
- [x] 在两套主题逐个检查默认、悬停、键盘焦点、禁用、加载、错误和选中。录制正常与减少动效两版，确认没有重复焦点框、布局跳动及无限装饰动画。核对登录、设置和下拉浮层未退化。

### VIS-5 · 导航与页面框架

- [x] 按方案调整 `AppSidebar.vue` 和 `App.vue`，提取页头、内容区与动作区约定。保留登录豁免、错误边界、跳过导航、当前路由、已有快捷键和会话切换。
- [x] 按路由逐一验证窄屏抽屉、Esc 关闭、焦点返回、折叠后图标名称、深链刷新、浏览器后退。移动菜单关闭时焦点不得留在隐藏菜单内。
- [x] 检查 1023/1024 px 断点和侧栏折叠前后，确保没有重复顶栏与双滚动条。暂不改默认路由。

### VIS-6A/B · 项目交接

- [x] **6A 信息布局**。在 `views/ProjectReviewView.vue` 复用 `utils/projectReport.ts` 的校验与排序。拆出摘要、检查项列表、证据详情。用报告身份与检查标识关联选中项，展示全部和待核实两种范围。切换筛选后选中项不可见时明确切换到可见项或空态。
- [x] **6B 复核与追问**。接入 `components/ProjectQaPanel.vue` 与 `queries/projectQa.ts`。允许从结论跳证据、从引用返回；保持证据勾选与查看分离、已选条数提示、模型不可用提示和原有导出。用户换报告、模型或账号后旧异步响应不能写回新会话。
- [x] 扩展 `views/__tests__/ProjectReviewView.spec.ts` 和 `frontend/e2e/project-review.spec.ts`。覆盖 201 条记录、冲突、合成、缺快照、切换中迟到响应、非法报告与窄屏返回。脱敏大报告仅本地复验。

### VIS-7A · 请求证据与阶段导航

- [x] 在 `queries/trace.ts` 为列表 `has_retrieval_evidence` 和详情 `retrieval_evidence` 补可空类型。增加纯转换函数及单测，输入非法或不支持的版本时保留基础追踪和明确提示。
- [x] 复用 `GET /api/traces/{trace_id}`。v2 按 `retrieval_id` 分开管线与 Agent 调用，再按 `stage_key`、查询身份与记录顺序展示。v1 仅展示顶层阶段。相同文档的不同版本不得凭标题合并。未知分数显示“未记录”，保留真实零分。
- [x] 在 `views/TraceView.vue` 接入调用选择、阶段路径、候选表、证据说明。候选保留名次、分数类型、分数、去向及原因。证据本身被裁剪时显示截断和省略数，区别于检索窗口淘汰。
- [x] 深链进入、切换请求和返回列表时校验对应请求身份。详情加载失败、越权、旧记录没有证据时不保留上个请求数据。未接诊断接口前仅显示观测事实。

### VIS-7B · 首次缺失定位与窗口模拟

基线 `backend/src/api/trace.py` 返回追踪证据，M3-02 的 `diagnose_retrieval_failure` 是后端纯函数。前端不得假定已有诊断 HTTP 响应，也不在浏览器复制后端归因算法。

- [ ] **后端依赖**。（后端接口已合并：PR #79 合入 main `a43e9e3`，`POST /api/traces/{trace_id}/diagnosis` 已可用，请求/响应与状态码约定见[诊断契约 §12](project-assistant-diagnostics.md#12-m3-03-只读诊断-http-契约接口已实现前端随-vis-7-接入)；本条保持未勾选，待前端接入消费后勾） 与 M3-03 约定只读诊断入口，建议 `POST /api/traces/{trace_id}/diagnosis`。输入调用身份、目标文档及版本、片段或人工标注事实。服务端按用户权限读取追踪与溯源，禁止客户端提交服务器文件路径。越权、目标无效和证据不足分开处理。契约合并前用脱敏固定响应开发，线上不启用模拟接口。
- [ ] **结果展示**。按[诊断输出](project-assistant-diagnostics.md)绑定 `conclusion`、`first_missing`、`reason`、`evidence_status`、`stage_observations`、`unobserved`。多次调用未选中时提示选择；没有阶段对照文本时禁止宣称事实已丢失。
- [ ] **窗口模拟**。仅在有对应融合排名、真实窗口且候选覆盖拟模拟范围时启用。保留原窗口和模拟值，移动边界线并重算入围资格。后续阶段标未重跑。返回原始记录恢复全部原值。测试监听网络，模拟不得写配置或启动实验。
- [ ] 用 T15–T18 做组件和 E2E 验收。没有诊断入口时 7A 可独立交付，7B 只能登记为夹具验证。

### VIS-7C · 单变量对照与回归

- [ ] 和 M3-03 确认数据来源、实际调用开关、题集及索引版本、模型、改写、变更变量、各轮分母和运行方式。先对齐题目 ID 与轮次，再比较候选、名次、耗时、答案与逐题得失。新生成、复用、跳过、错误分别统计。
- [ ] 无法确认仅改变一个变量时显示不可归因的具体原因。改写没有触发多查询时不推断子查询重排收益。支持从新增失败返回相应追踪。
- [ ] 用 T19、T20 验证。回归样本的脱敏、人工确认与导出和 M3-04 共用一处实现。实际导出未接入前隐藏相关动作。M3-04 用真实模型与知识库另行演示，不能用路由模拟代替。

### VIS-8 至 VIS-10 · 日常使用

| 任务 | 文件与操作 | 退出条件 |
|---|---|---|
| VIS-8 对话 | `ChatView.vue`、`chat/ChatMessageList.vue`、`chat/ChatInputArea.vue`、`chat/MessageSources.vue`（组件在 `components/` 下）。统一消息列与输入列，复用来源弹层，增加可返回的引用定位和活动状态 | 长答、代码块、流式中断恢复、切会话、复制、停止与引用返回均可用。上滚不被抢回底部，模型未提供来源时不显示虚构引用 |
| VIS-9 知识库 | `KnowledgeBaseView.vue`、`DocumentTable.vue`、`DocumentPreviewDialog.vue`。从获授权文档按版本读取 `GET /api/documents/{doc_id}/provenance?version=N`，关联位置、解析器和缺失字段 | 对照同文档两个版本、旧版无溯源、删除后返回、无权限、无页码。不能把最新版本的位置附给旧证据 |
| VIS-10 工作台 | 新建独立视图和路由，先提供交接、追踪、继续会话入口。只显示有来源、版本和时间的项目摘要。基于当前会话内已导入报告或已授权数据，未经同意不持久化文件 | 首次进入无数据有明确下一步，刷新后不能假装本地报告仍有效。清理身份后不残留跨用户数据。保留 `/` 对话及旧链接 |

## 4. 验收用例

| 编号 | 准备与操作 | 必须观察到 |
|---|---|---|
| U01 | 导入合成报告，声明 5、观察 3，展开证据 | 合成标记、两个来源、环境与版本可查，未直接断言线上取值 |
| U02 | 完整报告勾选并追问，响应前切到缺快照报告 | 旧问题、旧证据、会话和迟到回答全部清除，缺失不显示通过 |
| U03 | 导入 201 条测试记录，然后切换分页 | 关键失败可从首屏定位，引用能进入正确页，返回不丢选中项 |
| U04 | 旧追踪、证据裁剪、纯向量降级、两次 Agent 调用分别打开 | 缺失说明准确，未把缺分当作零分，两个调用独立。覆盖 T17 |
| U05 | T16 目标第 4、窗口 3，模拟 5 再还原 | 原始首次缺失可定位，模拟仅改变资格，后续未知，无配置写请求 |
| U06 | T15 解析缺失与 T18 回答遗漏，依次移除文本对照 | 有证据时定位对应阶段；证据不足时显示未知或仅到达上下文 |
| U07 | T19 旧报告缺开关；T20 改善一题、退化一题 | 显示不可比原因、实际分母和两道题的变化，均值不掩盖新增失败 |
| U08 | 两个账号切换、旧 trace 深链、无权限文档、恶意路径 | 不显示前一账号数据，不执行输入内容，无正文意外发送 |
| U09 | 仅键盘完成列表、证据、返回与弹窗关闭；再开启减少动态效果 | 焦点顺序合理并回到触发点，所有结论仍可见，无必须等待的动画 |
| U10 | 手机软键盘、200% 缩放、长中文标题、长哈希及多行代码 | 整页无水平溢出，局部数据可操作，输入、引用和主要动作不被遮挡 |

## 5. 测试、发布与回退

使用 Node 24、pnpm 10，与当前 CI 对齐。以下为从仓库根目录执行的 PowerShell 命令，依赖或浏览器已安装时可跳过对应安装行。首次运行应确认本地 5199 端口没有旧版开发服务。

~~~powershell
git status -sb
git rev-parse HEAD
python scripts/check_docs_claims.py
Set-Location frontend
node --version
pnpm --version
pnpm install --frozen-lockfile
pnpm exec playwright install chromium
pnpm exec vitest run src/views/__tests__/ProjectReviewView.spec.ts
pnpm exec playwright test e2e/project-review.spec.ts
pnpm lint
pnpm typecheck
pnpm run test:unit
pnpm build
pnpm run test:e2e
Set-Location ..
~~~

定向命令用于交接页，其他页面追加对应规格。每条命令分别核对退出码，保留失败原因和重测结果。现有 Playwright 通过路由模拟验证交互，真实授权、数据库与模型结果须另记。新增后端入口需另补接口归属、无权限、缺证据和多调用的测试。

### VIS-11A/B 共用检查

- [ ] **视觉**。320×740、390×844、768×1024、1024×768、1440×900，各浅深主题。重点测 U01、U05、U09、U10。记录操作系统、字体、浏览器、DPR。固定数据并等待字体就绪后截图，动效另录。先人工看差异，禁止批量接受未知变化。
- [ ] **可访问性目标（未测）**。普通文字对比 ≥4.5:1，大字和必要控件边界 ≥3:1；触屏主要操作目标 ≥44×44 CSS px。检查 Tab、Shift+Tab、Enter、Esc、读屏名称、焦点环和减少动画，颜色不能是唯一信号。
- [ ] **响应性目标（未测）**。同机同构建、同一份 201 条记录夹具，预热后测 20 次选择到详情可见时间，记录中位数和 P95，目标 P95 ≤200 ms（不含网络与非阻塞装饰过渡）。另记大文件导入时间、构建产物变化和长任务，恶化超过基线 20% 时先定位原因。没有基线不宣称改善。
- [ ] **使用价值目标（未测）**。用相同难度不同样本，比较旧版与新版完成配置复核、追踪定位、对照发现退化的耗时、操作数与误判。顺序交替，至少两项耗时下降且无关键误判。独立于产品路线的五题人工对照。
- [ ] **发布条件**。11A 验收 VIS-4 至 VIS-7，11B 加测 VIS-8 至 VIS-10 和首批回归。越权、错误归因、证据串用、模拟冒充实跑、核心流程不可达均阻止对应功能发布。未测项保留状态。可独立合并不依赖该功能的部分。
- [ ] **回退**。先保留原追踪列表和详情作为无证据时的基础视图。诊断失败时回到该视图并提示原因。主题或导航回归用独立回退 PR 恢复上个可用版本；不删除追踪数据、不回滚业务数据库。复跑受影响场景和全套前端检查。

### 视觉归档保护新规（2026-12-27 VIS-4B 复核整改后生效）

- **普通 E2E（默认）**：直接运行 `pnpm test:e2e` 或 `pnpm exec playwright test e2e/visual-baseline.spec.ts`。截图与 `metrics.json` 只写 Playwright 各测试独立的 `testInfo.outputPath(...)`（`frontend/test-results/...`）。传入旧 `UI_VISUAL_PHASE` 只改任务标签，不改输出位置；传入旧 `UI_VISUAL_OUT` / `UI_SYSTEM_OUT` 会直接报错。
- **正式归档（显式开启）**：`UI_VISUAL_ARCHIVE=1 pnpm exec playwright test e2e/visual-baseline.spec.ts`（Windows 命令行请先设置同名环境变量再执行）。产物在各测试全部断言通过后，排他复制到 `<仓库>/.local/project-assistant/ui/archives/<task>--<commit12>--<真实UTC>--<runId>/...`（可选绝对路径 `UI_VISUAL_ARCHIVE_ROOT` 指定归档根）。同一 runId/scope 重复或并发提交会以 `EEXIST` 失败，绝不覆盖已有文件。
- **历史目录保护**：`vis-4a-before`、`vis-4b-after`、`vis-4b-compare` 为只读历史证据，禁止作为归档根或目标路径；`metrics.json`/`metadata.json` 的 `capturedAt` 为真实采集时间，`fixtureTime` 单独记录页面固定时钟，并记录浏览器、Node、pnpm、视口、主题和 Git 提交。
- 下文 VIS-4A/VIS-4B 表中 `UI_VISUAL_PHASE=...` 命令为当时历史执行记录，保留供追溯，**不可再用旧方式覆盖那两个目录**；重拍请走上述新规。

### 启动前核对（2026-12-27）

- **代码落点**：`App.vue`、`AppSidebar.vue`、`ProjectReviewView.vue`、`TraceView.vue`、`ChatView.vue`、`KnowledgeBaseView.vue`、`utils/projectReport.ts`、`queries/projectQa.ts`、`queries/trace.ts`、`ProjectQaPanel.vue`、`components/ui/{AppButton,AppBadge,AppCard,AppDialog,AppStateView,AppSkeleton}`、`e2e/fixtures.ts` 与 `project-review.spec.ts` 均存在，无重名路由或组件冲突。
- **与 M3 路线衔接**：M3-01（含 a/b/c）与 M3-02 已在 `d162d50` 合并；M3-03 尚未实施。现有 `GET /api/traces` 列表已返回 `has_retrieval_evidence`，但前端 `queries/trace.ts` 的 `TraceSummary` 类型尚未声明（VIS-7A 补类型）；`GET /api/traces/{trace_id}` 已返回 `retrieval_evidence`（schema v2）。`POST /api/traces/{trace_id}/diagnosis` 仍是 VIS-7B 的拟议契约，后端尚未提供，须随 M3-03 后端准备单独实现；VIS-7 与 M3-03 共用同一前端实现，不重复开发。
- **范围一致**：保留 Vue 3、Tailwind CSS、Element Plus、Lucide 技术体系；暂不新增全局图表库、不启动 M4/M5、不扩大真实模型盲测集。

<a id="record"></a>

## 6. 实施记录

### VIS-4A · 页面基线（2026-12-27，PR #76）

| 项 | 结果 |
|---|---|
| 基线提交 | `62530c9`（合并 PR #75；前端样式/组件自 PR #73 `d162d50` 后未改动）；实施分支基线 `1b353b8` |
| 工作区与环境 | 本机 Windows，Node `v22.23.4`（仓库 engines 与 CI 为 Node 24；本机偏差已记录）、pnpm `11.9.0`（CI 为 pnpm 10）、Chromium `156.0.8078.4`（Playwright `1.64.1`）、DPR 1；未使用真实账号/模型/生产接口 |
| 场景与夹具 | `frontend/e2e/visual-fixtures.ts`：固定时钟、匿名 ID、脱敏合成；交接页完整/缺快照报告（共享 `e2e/project-reports.ts`）、追踪列表含旧记录与 T16 窗口截断证据（v2）、带来源对话、知识库三状态文档列表 |
| 截图与指标 | 本机 `.local/project-assistant/ui/vis-4a-before/`：浅/深 × 桌面 1440×900 / 手机 390×844 × 6 场景首屏 + 3 张长页关键区（证据/复核）共 36 张 PNG 与 4 份 `metrics.json`；截图不入库；默认动效开启，另测 `prefers-reduced-motion` 下计算样式 |
| 运行命令 | `UI_VISUAL_PHASE=vis-4a-before pnpm exec playwright test e2e/visual-baseline.spec.ts` → 6 passed；`pnpm lint` / `pnpm typecheck` / `pnpm test:unit`（31 文件 295 passed）/ 全量 `pnpm run test:e2e`（13 用例：既有 7 + 新增视觉/键盘 6）通过 |
| 首屏三问 | **能否看见核心结论**：桌面 `report-meta` 157–301px、检查汇总 `group-runtime` 435–708px 均在 900px 首屏内；手机 `group-runtime` 681–1066px 仅部分可见（首屏到 844px）。**结论到证据**：无页内锚点/检查项列表（`inPageSectionLinks=0`），需在内层滚动容器手动滚动约 1.1–2.3 屏，`section-evidence` 桌面 top 1218px、手机 1770px。**返回能否保留位置**：无检查项选中态与锚点；重新导入报告会重置滚动与状态（后续 VIS-6 处理）。 |
| 发现的基线缺陷（供 VIS-5–7 对照） | 1) 交接页结论/证据/复核纵向堆叠且无页内定位，长页返位无状态；2) 追踪详情为 55% 宽抽屉（手机仅 214.5px），阶段 detail 直接序列化 JSON 且被裁切，`retrieval_evidence` 完全未消费；3) 侧栏仍写「企业知识问答」，导航未按项目/知识分组；4) 移动端抽屉关闭时侧栏仅靠 `inert`/`-translate` 移出屏外（`overflowingElements` 报负坐标，非页面横向溢出）；5) 知识库表格 `min-w` 超出卡片，桌面/手机需卡片内横向滚动查看右侧列；6) 浅/深主题仍为中性 zinc 体系，尚无蓝/湖青品牌与对照色语义；7) 未知状态沿用原始英文码，缺统一中文/图标/色值映射 |
| 未测/限制 | 未做真人使用价值计时/操作数对照（计划 VIS-11）；未覆盖 320px、平板 768px、200% 缩放与软键盘；未跑真实 Milvus/模型；截图仅本机归档；Node/pnpm 版本与 CI 不同，以 CI 结果为准 |
| 退出条件 | 新增者可只安装前端依赖运行上述命令，在无模型、无后端的环境中重建同一组场景与指标；`playwright.config.ts` 显式绑定 `127.0.0.1` 并隔离端口，避免 Windows 上 IPv6 `localhost` 导致 webServer 等待超时 |

### VIS-4B · 主题与基础组件（2026-12-27，分支 `feat/vis-4b-design-system`）

| 项 | 结果 |
|---|---|
| 基线提交 | `b0c8ab0`（合并 VIS-4A PR #76；PR #75 `62530c9` 另修 CI 的 NLTK_DATA 指向 `backend/vendor/nltk_data`） |
| 实施范围 | `style.css`：蓝/湖青品牌、浅 `#F6F8FC`/深 `#10151E` 页面与实色表面、正文/次要文字、弱分组线 vs 高对比 `--color-line-control`、focus/link/湖青/对照色、状态实色（配白字）与文字/浅底（`*-content`/`*-soft`）、`--motion-fast/base/panel/compare/emphasis/ripple`（120/180/200/240/300/1600ms）与 `--ease-standard`；`.dark` 对应覆盖；EP 弹层/输入边界/选中项/焦点光晕同步；`.ripple-active` 涟漪动画与减少动态下 token 归零。基础组件：AppButton（移除自身 ring 避免与全局 outline 叠加、loading `aria-busy`、120ms 过渡）、AppBadge（语义 info/lake 去硬编码）、AppCard（hover 过渡走 token）、AppInput/AppSelect（交互边界 token + focus token）、AppStateView（loading 屏幕阅读器「加载中」+ `aria-busy`）、AppSkeleton（strong surface 色）。新增 `AppStatusBadge.vue` + `status.ts`（check/stage 两域中文、图标、色值；未知回落「未识别」并原样保留原码）。 |
| 对比度（实测口径） | `src/utils/__tests__/themeTokens.spec.ts` 读取 `style.css` 原始源码按 WCAG sRGB 相对亮度公式计算：每主题 24 组文字对全部 ≥4.5:1（最小浅色 **4.55:1**：`color-content-subtle`/`color-surface-subtle`；深色 **4.83:1**：`color-on-accent`/`color-danger`），5 组焦点/交互边界对 ≥3:1（最小浅色 **3.08:1**、深色 **3.18:1**，均为 `color-line-control`/`color-surface-subtle`） |
| 依赖与构建产物（实测口径） | `package.json`/`pnpm-lock.yaml` 零改动（0 新增依赖）。同机同命令 `pnpm build` 未压缩产物字节（Node `fs.stat`）：CSS 合计 `449,764 → 451,669` B（+1,905 B，+0.42%）；主入口 JS `887,446 → 887,421` B（-25 B）。未引入图表库或动效库 |
| 真实浏览器截图对照 | 本机 `.local/project-assistant/ui/vis-4b-after/`（56 张 PNG）与基线 `.local/project-assistant/ui/vis-4a-before/`（36 张）使用同一 `visual-baseline.spec.ts`（含有限动画自然收尾，避免抽屉滑入途中截屏）拍摄；并排对照页 `.local/project-assistant/ui/vis-4b-compare/comparison.html` 及 6 张对照图。主题检查覆盖 1440×900、390×844（基线对照）+ 768×1024、1024×768（`design-system.spec.ts`） |
| 交互与未退化验证 | `e2e/design-system.spec.ts` 7 项全过：浅/深 token 运行态取值、primary-soft 悬停变色、键盘焦点 outline 2px/焦点色且无 `box-shadow` 双框、正常（120ms）与 `prefers-reduced-motion`（0.01ms）两套截图；EP 日期浮层挂载 body 后主题一致、Esc 关闭且焦点不留在隐藏浮层；AppDialog 创建弹窗 Esc 关闭且焦点回到触发按钮、移动 390px 上传弹窗不溢出；登录页（无 token）390px 正常、设置页切换浅/深按钮实际更新 `html.dark` 且无横向溢出；768/1024 宽项目交接与对话无页面横向溢出。登录/设置/下拉截图人工抽查通过 |
| 命令与测试 | `pnpm lint`（0 error/0 warning）、`pnpm typecheck`、`pnpm test:unit`（**33 文件 311 passed**，较基线 +2 文件 +16 用例）、`pnpm build` 通过；`UI_VISUAL_PHASE=vis-4b-after pnpm exec playwright test`：**20 passed**（既有 7 + VIS-4A 基线 6 + 新增设计系统 7）；另按 `CI=true` 走生产 `vite preview` 复跑 **20 passed**（覆盖 CSS 压缩把 `120ms` 序列化为 `.12s` 的断言口径） |
| 未完成/遗留 | 页面级行内硬编码状态色（如聊天错误卡的红/琥珀色）与 `TraceView` 英文状态标签未全库替换，按分工随 VIS-5–9 逐页清理；`AppStatusBadge` 已入库但暂未替换交接/追踪旧行（留给 VIS-6/VIS-7，避免改变页面逻辑）；320px、200% 缩放、软键盘与真人耗时仍归 VIS-11；发现 EP 日期选择器仍为英文月份/星期（main.ts 未配 zh-cn locale，基线既有现象），另记低优先级后续项 |

### VIS-4B 复核整改 · 归档防覆盖、状态映射与三轮涟漪（2026-12-27，分支 `fix/vis-4b-review-remediation`）

依据 `.local/project-assistant/review-195004e.md` 三项整改：

| 项 | 整改与实测结果 |
|---|---|
| P1 归档防覆盖 | 新增 `frontend/e2e/visual-archive.ts` 统一输出/归档策略；`visual-baseline.spec.ts` 与 `design-system.spec.ts` 全部改写到 `testInfo.outputPath(...)`，仅当 `UI_VISUAL_ARCHIVE=1` 时排他归档到 `<task>--<commit12>--<compactUTC>--<runId>` 下的独立 scope；原子 `mkdirSync` 叶子占位 + `COPYFILE_EXCL` + `'wx'` 三重防覆盖；旧 `UI_VISUAL_OUT`/`UI_SYSTEM_OUT` 报错禁用；`vis-4a-before/after`、`vis-4b-compare` 拒绝作为目标。`capturedAt` 真实 UTC、`fixtureTime` 单列，元数据含浏览器、Node、pnpm、OS、视口、主题与 Git 提交。 |
| P1 重复/并发验证 | 新增 `e2e/visual-archive.spec.ts`（5 项：文件系统隔离与旧 env 拒绝、命名与禁指保护目录、元数据防伪造、连续两次重复 EEXIST 且哈希不变、8 组不同 runId 并发各存各的、12 路同 runId 竞争恰好 1 成功且胜者内容与元数据一致）。另用两个真实 Playwright CLI 进程并发归档（exit 0/0，生成 2 个不同 run 目录），再强制同 runId 第三次运行（exit 1，报 EEXIST，首次归档全部文件 SHA-256 不变，目录总数仍为 2）。整改前后对主仓 107 个受保护历史文件做 SHA-256 清单核对：**mismatches = 0**。 |
| P2 状态映射 | `presentStatus` 的域与键查找改为 `Map`（`MAPS.get(domain)?.get(key)`）；`constructor`、`__proto__`、`prototype`、`toString`、`valueOf`、`hasOwnProperty`、`__defineGetter__` 在 check/stage 两域及非法 domain 均回落 `label=未识别 / icon=help-circle / variant=neutral / unknown=true` 并原样保留 `code`，组件层测试验证原码展示。语义对齐方案 §3：check `issue` 为配置分歧「存在分歧」（warning + alert-triangle），stage `error` 为「执行失败」（danger + x-circle），证据不足/未核实走 `unknown`（help-circle）。 |
| P2 涟漪 | `.ripple-active` 改为 `animation: ... var(--motion-ripple) var(--ease-standard) 3`（不再 infinite）；新增 `useActivityRipple` / `createActivityRippleController`：最多 `1.6s×3=4.8s` 后自动转静态（`completed`），取消（`cancelled`）、失败（`failed`）、路由离开（`navigated`）、组件卸载（`disposed`）、减少动态开启（`reduced-motion`）均立即移除类并清理定时器；减少动态下控制器不启动，全局 CSS 同时压缩为 `0.01ms × 1`。真实浏览器验证正常 3 轮、减少动态 1 轮 0.01ms，移除类后该元素 `getAnimations()` 为 0。 |
| 开发环境 | 使用主仓 `.local/toolchains/node24`（Node `v24.22.3`）+ `.local/toolchains/pnpm10`（pnpm `10.34.10`）对齐 `.nvmrc`/CI（Node 24 / pnpm 10）；未改 `package.json`/`pnpm-lock.yaml`。默认 Node `26.15.1` 的 localStorage 问题不扩大兼容改造。 |
| 测试与构建 | Node `24.22.3` + pnpm `10.34.10`：`pnpm lint`（0 error / 0 warning）、`pnpm typecheck`、`pnpm test:unit`（**34 文件 318 passed**）、`pnpm build` 通过；普通模式全量 E2E（故意带 `UI_VISUAL_PHASE=vis-4a-before`）**26 passed**（既有 20 + 归档防覆盖 5 + 涟漪浏览器 1），另以生产 `vite preview` 模式跑基线场景通过；`check_docs_claims.py` 通过。 |
| 未完成/限制 | 本任务未改页面布局与 `AppStatusBadge` 页面接入（VIS-5/6/7 处理）；Playwright CI 串行 1 worker，但保护机制与 worker 数无关且已用多进程实测。 |

### VIS-5 · 导航与页面框架（2026-12-27，PR #80，代码提交 `7471256`）

| 项 | 结果 |
|---|---|
| 基线与代码提交 | 改造前基线 `56d584c`（合并 PR #78，即 VIS-4B 复核整改；PR #79 `a43e9e3` 为并行后端接口）；VIS-5 功能代码提交 `7471256`（截图与录屏均在此提交干净工作区采集） |
| 实施范围 | `AppSidebar.vue`：副标题「本地项目助手」；分组「项目」（项目交接、链路追踪）、「知识」（对话、历史对话、知识库管理）、「系统」（设置中心），无「工作台」空入口、默认路由 `/` 不变；选中态 `bg-info-soft` + 左侧 3px 条 + 字重 + `text-link` 图标；折叠态 `aria-label`/`title` 保留图标可访问名称、桌面 256↔64px 直接切宽、平移 200ms；子路由高亮父项；保留对话页会话列表/切换/新建与折叠态新对话按钮。`App.vue`：`ErrorBoundary` 外层真实容器承载布局 class（消除 fallthrough 警告）；移动顶栏（`<1024px`）含 `aria-controls`/`aria-expanded` 汉堡与当前页标题，桌面不重复顶栏；抽屉 `role=dialog`/`aria-modal`、打开聚焦关闭按钮（有界重试≤8 帧、token 失效控制）、Tab/Shift+Tab 闭环、`<main>` `inert`、body 滚动锁定；Esc/遮罩/关闭按钮/`route.path` 变化关闭并返回汉堡焦点（1023→1024 切桌面不聚焦隐藏按钮）；关闭态 `inert`+`invisible`。`main.ts` 配置 Element Plus `zhCn` locale。`style.css` 新增 `PageHeader` 布局约定类、`prefers-reduced-transparency` 实色回退与窄屏日期范围弹层规则。新增 `components/layout/PageHeader.vue`（供 VIS-6/7 消费，本批不批量替换其他页内部 header）。 |
| 过程中发现并修复的真实缺陷 | 1) 焦点陷阱只查内联 `style.display` 漏掉 Tailwind `display:none` 的折叠按钮，导致 `active===last` 误判、Tab 逃逸到 `BODY` → 改为 `getComputedStyle`；2) 监听 `route.fullPath` 会在对话页异步更新 `?session=` 查询串时把刚打开的抽屉误关掉（正常动效下因时序偶发掩盖，减少动态下复现） → 改监听 `route.path`，单测覆盖查询串变化保持打开；3) 打开时单次 `nextTick` 聚焦在减少动态下偶发未落焦 → 有界 rAF/setTimeout 重试，以 `activeElement` 实测为准；4) 移动 390px 日期范围弹层沿用 EP 固定 `646px` 双月并排，实测 `right=648` 越界 258px 而文档 `overflowX=0`（`overflowX=0` 无法发现弹层越界的实证） → ≤640px 单列纵向堆叠、宽 `calc(100vw - 24px)`、`body-wrapper` `max-height:52vh` 内部滚动。 |
| 非 overflowX 维度验证 | `e2e/navigation-shell.spec.ts` 16 项：视口内未保护出界控件为 0；320×720 抽屉宽 ≤85vw 且关闭按钮/链接左右均在视口内（等动画收尾后测）；Tab 不逃逸抽屉、Esc/遮罩关闭后 `document.activeElement === mobile-nav-open`；1023 打开抽屉切 1024 自动关闭、`bodyOverflow=''`、`mainInert=false`、移动顶栏隐藏、外层无纵向双滚动条；日期弹层桌面/390px 的 `left/right/top/bottom` 全部在视口内且 Esc 后焦点不在隐藏 popper；KB 表格内部横滚 `scrollLeft=scrollWidth` 后「预览文档」按钮完整落入滚动容器且文档 `overflowX=0`。 |
| EP 中文与日期弹层实测 | `zhCn` 生效：月份文本匹配 `2026 年12 月`（无英文月份词），前 7 个 `th` 精确为 `['日','一','二','三','四','五','六']`；手机弹层宽由 **648px（right=648）→ 368px（left=11、right=379、bottom=680）**，完整落在 390×844 视口内。 |
| 测试与构建 | 全程 Node `v24.22.3` + pnpm `10.34.10`（主仓 `.local/toolchains`）：`pnpm lint` 退出码 0（0 error/0 warning）、`pnpm typecheck` 0、`pnpm test:unit` **36 文件 326 passed**（退出码 0）、`pnpm build` 通过；E2E 开发模式与 `CI=true` 生产 preview 模式均 **42 passed**（既有 26 + VIS-5 16）；`navigation-shell.spec.ts` 生产 preview 连续 3 轮 `--repeat-each=3` **48 项全过且零重试**（`E2E_REPEAT_EXIT=0`）。 |
| 视觉复核包（本机，不入库） | 目录 `C:/MyCode/langchain_rag_demo/.local/project-assistant/ui/vis-5-review/vis5-7471256-051427Z/`：交互预览 `vis-5-review.html`（内嵌 8 组并排对照 + 指标表 + 3 个视频播放器）、并排 PNG 目录 `side-by-side/`（8 张）、`before/`（基线 `56d584c`，20 张）、`after/`（代码提交 `7471256`，20 张）、`videos/`（`vis5-mobile-drawer-normal.webm` 525KB、`vis5-mobile-drawer-reduced-motion.webm` 190KB、`vis5-desktop-collapse-theme.webm` 1.04MB）。所有图片均人工抽看核对。 |
| 未完成/遗留与复核门禁 | 按用户要求，VIS-5 视觉成果先供复核，**复核确认前不批量推广到 VIS-6/VIS-7 页面内部**；页面内部 header/状态标签统一在 VIS-6/7 接入 `PageHeader`/`AppStatusBadge` 时完成。移动顶栏显示当前位置标题、下方页面 h1 保留语义层级（非桌面双顶栏），可在复核时一并确认取舍。未做 200% 缩放/软键盘/真人计时（归 VIS-11）；未调用真实模型/后端。 |

### VIS-5a · 导航可访问性小范围整改（2026-12-27，分支 `fix/vis-5a-navigation-accessibility`）

依据 `.local/project-assistant/review-399603a.md` A 节（移动顶栏选 B、低高度/横屏抽屉不可达、热区不足）：

| 项 | 整改与实测结果 |
|---|---|
| P1 低高度/横屏抽屉 | `AppSidebar.vue`：`aside` 增加 `overflow-y-auto overscroll-contain lg:overflow-hidden`；品牌区 `sticky top-0 z-10` + 不透明表面，滚动时关闭入口始终可见；移动端（`max-lg:`）会话区/占位区 `flex-none` 不再被 `flex-1 min-h-0` 压成 0 高度；导航链接、会话项、退出、主题与「新对话」加 `scroll-mt-20`，Tab 聚焦滚入视口时不被吸顶品牌区遮挡。`App.vue` 打开抽屉先重置 `scrollTop=0`，关闭/旋转/断点逻辑保持不变。 |
| P2 操作热区 | 移动端（<1024）：菜单打开键 `w-11 h-11`、抽屉关闭键 `w-11 h-11`、主导航链接与会话项 `min-h-11`、退出登录 `min-w-11 min-h-11`、主题切换 `max-lg:h-11`（均 ≥44×44，图标尺寸未放大）。桌面折叠 64px：底部主题/展开按钮改 `flex-col` + 各自 `w-full h-9`（实测 40×36），纵向排列、热区不重叠且可命中；展开态保持并排 `flex-1 h-9`。 |
| P2 顶栏方案 B | `App.vue` 移动顶栏（<1024，含平板）统一为汉堡菜单（44×44）+ `BrandMark` + 「知澜」；删除原当前位置标题（`mobile-page-title`）与右侧「本地项目助手」副标题；副标题只留侧栏。页面内容区 h1 为唯一可见主标题（项目交接 / 链路追踪 / 历史对话 / 知识库当前名 / 设置页标题 / 对话页会话标题），登录页豁免与桌面端不变，默认路由 `/` 不变。 |
| 组件测试 | `appShellVis5.spec.ts` 新增 3 项：顶栏 B 仅含菜单键/品牌/知澜且侧栏保留副标题、登录页无顶栏侧栏；抽屉滚动类/吸顶头/关闭 44 热区/导航与底部 44 类；折叠态底部 `flex-col`+`w-full h-9` 且非 `flex-1`。全量 `pnpm test:unit`：**36 文件 329 passed**（基线 326 + 3）。 |
| E2E 回归 | `navigation-shell.spec.ts` 新增 4 项功能 + 2 项视觉归档：①顶栏 B 在 320/390/768/1023 四宽 × 四页面（含对话会话标题）仅菜单+品牌+知澜、内容区唯一可见 h1、1024 隐藏、未登录 `/login` 无顶栏侧栏；②844×390 / 667×375 / 320×568 ×（项目交接、对话）抽屉 `overflow-y` 可滚动、滚轮滚动不带动背景、账号/退出/主题可达且命中、主题点击生效、Tab 正向逐步焦点在抽屉内/视口内/不被吸顶遮挡/焦点环可见、Shift+Tab 与 Tab 首尾闭环、Esc/遮罩关闭并返回汉堡；③390×844↔844×390 开抽屉旋转仍可操作且焦点可见；④移动端 5 类主要操作 ≥44×44 命中、桌面折叠态主题/展开 ≥36×36 且纵向不重叠、命中与点击生效。全套 `navigation-shell.spec.ts` **22 passed**（既有 16 + 新增 6）。 |
| 测试与构建 | Node `24.22.3` + pnpm `10.34.10`（对齐 `.nvmrc`/CI；默认 Node 26 的 `localStorage` 问题按复核记录不扩大兼容改造）：`pnpm lint` 0 error/0 warning、`pnpm typecheck` 通过、`pnpm build` 通过、`pnpm test:unit` **36 文件 329 passed**；E2E `navigation-shell.spec.ts` **22 passed**、`visual-archive.spec.ts` **5 passed**。 |
| 视觉归档（本机，不入库） | `C:/MyCode/langchain_rag_demo/.local/project-assistant/ui/archives/vis-5a-remediation--fbce77a039b1--20261227T093007614Z--ee9d9ee0f481/`：`vis-5a-remediation/{light,dark}/` 各 4 张（横屏 844×390 抽屉顶/底、移动 390×844 顶栏 B、桌面 1440×900 折叠操作区）；同 run 下 `vis-5-navigation/{light,dark}/{desktop,tablet,mobile}/` 刷新 20 张与 `vis5-metrics.json`。未触碰 `vis-4a-before`/`vis-4b-after`/`vis-4b-compare` 历史基线。 |
| 未验证/限制 | 触屏滚动以 Chromium 滚轮 + `scrollIntoView` + 命中测试验证，未在真实触屏设备上手测；`visual-archive` 与导航全套为 Chromium 单浏览器；本轮不涉及 VIS-6/VIS-7 页面内部布局。 |

### VIS-6 · 项目交接信息布局、证据联动与追问隔离（2026-12-27，分支 `feat/vis-6-project-review`）

| 项 | 结果 |
|---|---|
| 实施范围 | `views/ProjectReviewView.vue` 重写为「首屏结论 + 检查项列表/详情 + 范围与全部证据 + 复核步骤 + 追问」；新增 `components/project-review/ReportCheckList.vue`、`ReportCheckDetail.vue`；`utils/projectReport.ts` 增加中文状态/原因/事实/证据类型映射、`meta.identity`、检查项 `key/groupKey/evidence/evidenceIds/comparison`、按 `issue→unknown→skipped→ok` 排序与 20 条证据裁剪（保留完整 ID 列表）；`components/ProjectQaPanel.vue` 增加定位事件、已选证据/发送范围独立提示、中文回答状态、会话/模型目录代次隔离与账号切换清理。页面接入 `PageHeader` 与 `AppStatusBadge`（check 域中文状态 + 图标），未修改 `App.vue`/`AppSidebar.vue`/`style.css`。 |
| 首屏与检查项联动 | 核心结论用中文计数（如「1 项存在分歧，2 项证据不足」）+ 首个待处理事项（状态、摘要、中文异常原因、下一步、查看证据/查看检查项）；选中项以 `报告身份(report_id::snapshot_id::run_id) + 检查标识(group:id)` 关联，切换报告自动重置为第一个待处理项；「全部 / 待核实」切换时若选中项不可见自动切到首个可见项，无可见项进入空态。检查项列表按严重度排序，保留 `group-config/runtime/handoff` 与「（未提供）」占位；详情展示当前结论、中文原因+原始码、下一步、测试记录分页（失败/CI/最新优先）、交接当前/历史记录与关联证据。 |
| 配置对照与中文语义 | `buildCheckComparison` 支持 runtime `facts.declared/observed/conflict/version` 与 config `snapshot.declared_value/value/historical`：同版本同环境两列展示「部署声明 5 / 运行观察 3」并说明「两值不一致，实际生效值待核实」；版本或环境不一致、缺少比较依据、快照未绑定当前版本时先展示「不可直接比较」及中文原因，再分别展示两端数值；配置事实从 `definition/template/docs/snapshot` 汇总为中文标签。`reasonLabel` 覆盖配置/运行/交接已知原因码，未知码原样保留；`factLabel/displayValue/evidenceKindLabel` 统一中文展示。 |
| 证据定位与返回 | 详情证据条目与「全部证据条目」支持定位高亮；结论「查看证据」与追问面板选项/引用「定位」可跳到对应检查项与证据（目标检查项被待核实筛选隐藏时自动切回全部）；返回上一位置恢复原筛选、原选中项、滚动位置与触发焦点；窄屏（主内容净宽 <880px，`ResizeObserver` 实测）列表进入详情，返回恢复筛选、滚动位置与选中项焦点。 |
| 追问隔离与响应式 | `ProjectQaPanel` 以会话代次丢弃报告/模型/账号/勾选变化后的迟到创建与回答响应，模型目录按账号代次隔离；报告切换清空旧问题、回答、勾选与错误；勾选与查看分离（定位按钮不改变勾选），独立显示已选条数与已选 ID；模型不可用仍可阅读/导出。桌面 ≥880px 为 260–320px 列表 + 剩余详情分栏，手机/平板单列列表→详情；390×844 与 768×1024 无页面横向溢出。 |
| 单测与 E2E | Node `24.22.3` + pnpm `10.34.10`：`pnpm lint` 0 error/0 warning、`pnpm typecheck`、`pnpm build` 通过；项目交接相关单测 3 文件 **86 passed**（`projectReport.spec.ts` 54、`ProjectQaPanel.spec.ts` 14、`ProjectReviewView.spec.ts` 18；新增对照/不可比较/筛选空态/迟到读取/迟到问答/账号切换/窄屏返回/定位返回等）；全量单测 **36 文件 346 passed**（基线 329 + 17）；全量 E2E（1 worker 开发模式）**58 passed**（含 `project-review.spec.ts` 6 项：完整报告联动、模型切换请求字段、201 条记录、引用定位返回、390px 窄屏返回与无溢出、迟到响应隔离与非法报告；`vis6-visual.spec.ts` 6 项：浅/深 × 桌面/平板/手机关键状态截图与指标；其余既有规格未退化）。 |
| 视觉归档（本机，不入库） | 代码提交 `95d8cce`；归档命令：`UI_VISUAL_ARCHIVE=1 UI_VISUAL_TASK=vis-6-project-review UI_VISUAL_ARCHIVE_ROOT="C:/MyCode/langchain_rag_demo/.local/project-assistant/ui/archives" pnpm exec playwright test e2e/vis6-visual.spec.ts`（1 worker，6 passed）；产物位于 `C:/MyCode/langchain_rag_demo/.local/project-assistant/ui/archives/vis-6-project-review--95d8ccee39b5--20261227T104432552Z--848c0fb6e583/vis-6-project-review/{light,dark}/{desktop,tablet,mobile}/`：桌面 4 张（首屏结论、配置对照、交接记录、追问区）、平板/手机各 3 张（首屏、列表工作区、详情），共 20 张 PNG + 6 份 `metrics.json` + 6 份 `metadata.json`（`capturedAt` 真实时间、`fixtureTime` 固定时钟、含 Git 提交/浏览器/Node/pnpm/视口）；排他归档，未触碰 `vis-4a-before`/`vis-4b-after`/`vis-4b-compare` 历史基线。 |
| 未验证/限制 | 未在真实触屏/软键盘/200% 缩放下手测（归 VIS-11）；未接真实模型/后端，追问响应为 route mock；「全部证据条目」仍按既有上限展示前 100 条并标注总数；`project-report` 201 条脱敏大报告仅在单测/E2E 夹具中复验。 |

### VIS-7A · 请求证据与阶段导航（2026-12-27，分支 `feat/vis-7a-trace-evidence`）

| 项 | 结果 |
|---|---|
| 基线与代码提交 | 基线 `9076d18`（合并 PR #82）；功能提交 `35de297`（类型/转换模块/页面/E2E/T16 夹具/后端 HTTP 契约测试）与布局收口 `b7c57cc`（候选表在桌面/平板完整可见，手机卡片内局部横滚）；下方视觉归档在 `b7c57cc` 干净工作区采集。 |
| 实施范围 | `queries/trace.ts`：`TraceSummary.has_retrieval_evidence`、`TraceDetail.retrieval_evidence`（v1/v2 原始结构类型，`STAGE_LABELS` 12 键集合不变；`useTraceDetail` 对 404/403 等确定性失败不自动重试，由页面显式重试）。新增 `utils/traceEvidence.ts` 纯转换（不抛异常、不归因）：`null/undefined` 为 `none`；非对象/缺 `stages`/类型错/未知或不支持版本为 `invalid` + `notice`/`issues`；v1 单一请求级分组（不虚构 `retrievals`，不显示调用选择）；v2 按 `retrieval_id` 分开管线与 Agent 调用，不在 `retrievals[]` 的调用与无 `retrieval_id` 阶段单列「未登记检索调用」且不丢阶段；组内按 `order`→`stage_key`→原始顺序稳定排序，同阶段名不同 `stage_key`（多查询）分别保留；候选逐行展示，身份字段（`candidate_id`、`document_id#chunk_index`、`vector_id`、`sha256` 前缀、`heading_path`、内容长度/结构）完整保留，不凭标题合并、不跨阶段去重；真实零分显示 `0`，`null/undefined`/非数值显示「未记录」，分数最多 6 位小数且非零小值不被舍入为 0；分数类型/阶段名/去向/原因/上下文状态/调用状态/权限校验中文映射，未知码原样保留并标未知；阶段 `truncated/omitted_count/truncated_reason` 与顶层 `trimmed/evidence_bytes` 生成独立「证据裁剪：省略 N 条」提示，与候选 `disposition`（如 `dropped_rerank_window` 重排窗口外淘汰）严格区分；`config` 关键键缺失列「未记录」，`answer_ref`、上下文 `candidate_keys`（超 12 条截断并标注总数）、`kb_scope`、`permission_check`、`error_type` 等均以观测值展示。`views/TraceView.vue`：接入 `PageHeader`（唯一主 h1「链路追踪」）与 `AppStatusBadge`（stage 域图标+中文）；以主内容容器实际宽度 `ResizeObserver` 判断 ≥1040px 时列表（320–380px）与详情分栏，窄屏列表 → 详情全主内容区并返回恢复筛选、滚动位置与焦点；保留会话过滤/日期范围/分页/空态与基础 `el-timeline`（detail 以可读 `key=value` 展示，不再裸出 JSON），新增「证据」列标识（`has_retrieval_evidence=true` 含请求证据、`false` 无证据）；支持 `/traces?trace_id=…` 深链与 `router.replace` 查询串同步（保留 `session_id`）；打开/切换校验 `detail.id === selectedTraceId`，加载中/404/403/身份不一致/旧记录无证据时清空上一请求详情与证据，切换清空已选调用/阶段；调用/阶段/列表行/返回均为真实按钮并带 `aria-pressed`/`aria-current`/可见焦点。 |
| 未接诊断边界 | 仅消费 `GET /api/traces/` 与 `GET /api/traces/{trace_id}`；**不调用** `POST /api/traces/{trace_id}/diagnosis`，不实现根因结论/首次缺失/窗口模拟/真实对照；`queries/diagnosis.ts` 未改；证据区常驻「仅展示请求观测事实，不做根因归因；未记录字段不推断」。 |
| T16 UUID 夹具与真实 HTTP 契约 | `e2e/visual-fixtures.ts` 的 `T16_RETRIEVAL_EVIDENCE` 目标候选改为与 `backend/tests/fixtures/t16_evidence_v2.json` 完全一致的 UUID `11111111-2222-4333-8444-555555555555`（`candidate_id=…#3`、`document_id`、`heading_path`、`content_sha256_prefix` 等一致）；`traceEvidence.spec.ts` 直接读取后端共享夹具逐字段比对前端夹具并校验转换结果目标候选；新增 `backend/tests/test_vis7a_t16_trace_http_contract.py` 走真实 HTTP（FastAPI `TestClient` + 内存只读 DB 替身）：`GET /api/traces/trace-t16` 返回 `retrieval_evidence` 与共享夹具一致且 `doc-t16` 不出现、`GET /api/traces/` 列表 `has_retrieval_evidence`（T16=true / 旧记录=false）、`POST /api/traces/trace-t16/diagnosis` 以 UUID 目标（`document_id+chunk_index` 或 `chunk_key=<uuid>#3`）返回 `first_missing=rerank_window_truncation`、`target_rank=4`、`rerank_window=3`、`doc-t16` 及非 UUID/跨文档 `chunk_key` 均 422、跨用户/不存在仍 404；写操作守卫确认只读、证据对象未被修改。现有 M3-03 断言未改。 |
| 测试与构建 | Node `v24.22.3` + pnpm `10.34.10`：`pnpm lint` 0 error/0 warning、`pnpm typecheck` 通过、`pnpm build` 通过；VIS-7A 分支全量单测 **37 文件 357 passed**（新增 `traceEvidence.spec.ts` 27 项，`trace.spec.ts` 5 项保持通过）；E2E 分支全量 **61 passed**：新增 `trace-evidence.spec.ts` 7（T16 列表标识/深链/调用选择/阶段候选联动/上下文配置/时间线；截断降级零分缺分未知码；v1/非法与不支持版本/旧记录清空；多调用与同标题不同版本不合并；390 窄屏返回恢复筛选/滚动/焦点与键盘；768 平板及整页零溢出；404/403/身份不一致/慢响应隔离）与 `vis7a-visual.spec.ts` 6，既有 `visual-baseline` 6（trace-list/trace-detail-t16 改断言新详情区）+ `design-system` 8 + `navigation-shell` 22 + `project-review` 2 + `chat` 1 + `kb` 2 + `sessions` 2 + `visual-archive` 5 全通过；合并 VIS-6（main `0a4e805`）后关键规格复验 **31 passed**（`project-review` 6 + `trace-evidence` 7 + `vis6-visual` 6 + `vis7a-visual` 6 + `visual-baseline` 6），lint/typecheck/关键单测 50 passed；后端 `IN_DOCKER=false pytest tests/test_vis7a_t16_trace_http_contract.py tests/test_m3_diagnosis_api.py tests/test_m3_diagnostics.py -q` → **37 passed**（新增 4 + 既有 33）；`python scripts/check_docs_claims.py` OK。 |
| 视觉归档（本机，不入库） | `C:/MyCode/langchain_rag_demo/.local/project-assistant/ui/archives/vis-7a-trace-evidence--b7c57cc1ce85--20261227T112641953Z--cef9462449f4/`：`vis-7a-trace-evidence/{light,dark}/{desktop,tablet,mobile}/` 各 9 张 PNG + `metrics.json`/`metadata.json`（共 54 张），覆盖追踪列表、T16 概览/证据区/阶段+候选表、旧 Trace 无证据、截断降级、不支持版本提示、多调用 r2；全部组合 `documentOverflowX=0`、`main h1` 唯一为「链路追踪」、`pageErrors=[]`，桌面 1440×900 / 平板 768×1024 / 手机 390×844 浅深各一套；已人工抽看桌面候选表、降级截断、手机候选表与深色证据区。提交 `35de297` 的早期归档 run 保留未覆盖；未触碰 `vis-4a-before`/`vis-4b-after`/`vis-4b-compare`。 |
| 未验证/限制 | 不接诊断/归因/模拟/对照（归 VIS-7B/7C）；390/768 以 Chromium 视口 + 键盘/滚轮/`scrollIntoView` 验证，未在真实触屏设备手测；E2E 为 route mock，真实数据链路由后端 T16 内存 HTTP 契约测试覆盖，未连接生产库/真实模型；与 VIS-6 并行分支合入时需按局部改动解决 `visual-fixtures.ts` 等相邻文件冲突。 |

### VIS-7A 可读性与视觉证据整改（2026-12-27，分支 `fix/vis-7a-readability-evidence`）

依据 `.local/project-assistant/review-da888ba.md` 可读性与证据质量条目：

| 项 | 整改与验收 |
|---|---|
| 手机/平板追踪列表 | `<1024px` 使用问题优先摘要卡片列表（`trace-mobile-list` / `trace-mobile-open-*`）：首行问题两行内折行，次行时间、模式、耗时、证据标识（含请求证据 / 无证据 / 证据未记录）、降级与查看详情；桌面 `≥1024px` 保留原表格（`hidden lg:block`），避免固定 170px 时间列 + 112px 操作列挤压问题文本。 |
| 候选列表默认与展开 | `traceEvidence.ts` 新增 `shortIdentity`（长文档 UUID 保留末 8 位 + 切片序号）；候选表默认仅展示名次、简短身份、分数类型、分数、去向与技术字段展开按钮；完整候选 ID、切片身份、向量 ID、内容摘要/字符数/结构、标题路径、分数类型原码/来源、去向原码与原因在 `candidate-details` 展开；真实零分 `data-score-state=zero` 与「未记录」`missing` 保留；切换调用/阶段/请求时收起展开状态。 |
| 桌面分栏滚动与返回 | 宽容器打开详情时列表列 `lg:sticky lg:top-0 lg:max-h-[calc(100vh-6rem)] lg:overflow-y-auto` 保持可见，消除滚动后左侧大片空白；详情头部 `sticky top-0 z-20 bg-surface` 固定「返回列表」，滚动详情时返回操作始终可见。 |
| 暗色平板抽屉 E2E 偶发失败 | 根因：截图场景在 `openBtn.click()` 后仅等待 `aside`/关闭按钮「可见」，未等待 `aria-expanded=true`、焦点进入抽屉、`translate-x` 过渡结束与最终几何稳定，固定时钟/并行负载下可能拍到抽屉仍在视口外的中间帧。修复：`vis5-scenarios.ts` 新增 `collectDrawerDiagnostics` / `waitForDrawerReady`，等待 `aria-expanded`、焦点位于抽屉内、关闭按钮与抽屉均在视口内、无运行中动画且连续两帧几何稳定；超时错误包含路由、活动元素、aria-expanded、抽屉/关闭按钮边界与视口；截图测试在 `shell-drawer-open` 截图前后各等待一次，失败时显式记录诊断；未删除断言、未增加重试。 |
| 视觉证据哈希核查 | 复核包 `vis-6/{light,dark}/{tablet,mobile}/*-list-workspace.png` 四张预览副本与正式归档（`95d8cce`）哈希不一致；核查确认正式归档 20 张未被改动，四张差异来自归档后临时重拍脚本覆盖复核包副本。新增 `archive-manifest.json`（VIS-6 归档 32 文件/20 PNG、VIS-7A b7c57 归档 66 文件/54 PNG 的逐文件 SHA-256 与大小，并记录早期 35de 归档为历史运行）与 `preview-hash-map.json`（74 张任务预览：70 匹配、4 张标记 `review-copy-replaced` 并附原因与正式归档原图路径；16 张基线副本与 `vis-4a-before` 16/16 匹配；受保护基线清单 107/107 一致），`build_preview.py`/`index.html` 增加「归档清单与预览哈希对应」区块及不一致提示；历史归档、基线、复核包现有图片均原样保留。 |
| 测试 | `traceEvidence.spec.ts` 新增 `shortIdentity` 断言；`trace-evidence.spec.ts` 更新候选展开断言并新增桌面分栏滚动后列表/返回按钮可见与手机摘要卡片宽度断言；`navigation-shell.spec.ts` 22 项与截图场景通过（抽屉时序等待改造）；`vis7a-visual.spec.ts` 6 项通过；`trace-evidence.spec.ts` 8 项通过；`project-review.spec.ts` 6 项通过；详见 PR 测试记录。 |

### VIS-7B 失败定位可视化（2026-12-27，分支 `feat/vis-7b-diagnosis-visualization`）

前置整改 #85（AUTH-01）、#86（M3-03a）、#87（VIS-6a）、#88（VIS-7A）全部合并通过后实施；只消费后端 `POST /api/traces/{trace_id}/diagnosis`，前端不复制归因逻辑。

| 项 | 实施与验收 |
|---|---|
| 首屏结论与元信息 | `TraceView` 详情顶部（概览之前）新增 `TraceDiagnosisPanel`：调用身份（自动/指定 retrieval_id/call_id/path）、检索目标（来自当前证据候选去重，或历史无证据时手动 document_id/chunk_index/chunk_key）、可选历史版本；响应后首屏展示后端 conclusion/first_missing/reason 结论条（`diagnosis-conclusion`，含 mode 真实 Trace/模拟标识），随后四卡展示检索目标、调用身份、文档版本（version_basis/provenance_status/available_versions/未绑定原因）、证据完整性（evidence_status/observed/unobserved/阶段观测/摄入溯源）。 |
| 阶段流程与证据联动 | `diagnosisView.ts` 将后端 `stage_observations` 转为流程卡片：阶段中文名/原码、目标排名、分数类型、排名变化（仅按相邻后端 rank 计算上升/下降/持平）、候选数、截断/目标是否出现、阶段原因；点击阶段发出 `focus-stage`，父级选中对应调用/阶段并滚动到请求级检索证据区（`trace-evidence-section`）。淘汰/首次缺失说明只引用后端 first_missing/reason/detail。 |
| T16 窗口模拟 | 仅当后端 `conclusion=first_missing`、`first_missing=rerank_window_truncation` 且 detail 含 `target_rank`/`rerank_window` 时展示假设模拟；输入假设窗口（默认实际 3，改 5 展示目标第 4 名获得进入重排资格），显著标注「假设模拟 · 不写回配置或 Trace」「不重跑重排/生成，不代表答案改善」；纯函数 `simulateRerankWindow` 不修改输入，不发起额外请求、不写任何配置/Trace。 |
| 异常与边界 | unknown（含 `ambiguous_retrieval_call`）展示后端原因与可用调用按钮（可点选调用后重试）；partial 展示证据不完整标签与未观测阶段；HTTP 409 展示冲突码/原因/请求版本/Trace 时间/版本运行时间/状态并声明「未执行历史归因」，不展示结论；历史无证据记录走手动目标并允许 unknown；迟到响应在切换 Trace 或身份作用域变化后丢弃；HTTP 500 仅展示错误态。 |
| 测试 | `diagnosisView.spec.ts` 6 项（结论/阶段排名/版本未绑定/完整性/T16 模拟不修改输入/模式）；`TraceDiagnosisPanel.spec.ts` 6 项（T16 成功+阶段点击+模拟、多调用歧义、partial+历史手动目标、409、迟到/身份切换、HTTP 500）；`e2e/trace-diagnosis.spec.ts` 6 项（首屏结论与阶段证据联动、T16 3→5 模拟无写请求、多调用歧义+partial、409、历史无证据、迟到响应）。本地：相关 Vitest 12 passed；E2E 6 passed。 |

### VIS-7C 单变量对照实验（2026-12-27，分支 `feat/vis-7c-single-variable-comparison`）

新增只读「单变量对照」入口（`/comparison`，侧栏「项目」分组），导入本地对照报告 JSON，复用 `ComparisonReportPanel`（与 M3-03 共用对照界面）；不执行模型、不修改配置/索引/Trace。

| 项 | 实施与验收 |
|---|---|
| 固定配置与单变量校验 | `comparisonReport.ts` 解析结构化报告 `fixed`（数据集、模型、索引版本、Embedding/重排模型、其他配置）与 `baseline/variant.effective_switches`；仅当固定配置完整一致、两侧均记录实际生效开关且恰好一个变量变化（含值变化展示 `baseline → variant`）时才 `comparable=true` / 允许因果归因；同时改变多个变量、无变化、未记录开关、固定配置缺失或不一致均给出机器可读原因并拒绝因果归因。 |
| 题目与轮次对齐 | 以 `question_id + round` 为对齐单元，支持 `questions × rounds` 计划网格；缺失的计划单元标记「未运行（结果缺失）」；重复结果保留首条并给出提示；同题多轮独立统计，乱序不影响对齐。 |
| 计数与分母 | 明确统计改善、退化、持平（区分均命中/均未命中）、未运行、复用结果、跳过、失败、不可比，以及计划单元数、实际有效分母、复用/跳过/失败/未运行/不可比各自数量与原因文本；复用/跳过/失败/未运行/不可比均不计入实际有效分母。 |
| T19 / T20 回归 | T19 旧报告（`legacy_reports_v1`）：`recorded_effective_switches=false`、分母只覆盖未跳过题 → 展示 v1 已答 4/10（跳过 6）、v2 已答 1/10（跳过 9）、观测差异 2.64pp（仅记录）、分母问题存在、拒绝因果归因与后续重采要求，不出现禁止的因果措辞。T20 配置调整摘要（`config_ab_v1`）：均分不变但逐题 Q-a 改善、Q-b 退化，展示改善 1 / 退化 1 / 持平 0 / 未运行 0、实际分母 2，并明确提示不得以均分不变宣称无变化。 |
| 导出边界 | 不显示回归样本导出按钮；提示人工确认、脱敏与导出将与 M3-04 共用实现，当前未接入。 |
| 测试 | `comparisonReport.spec.ts` 7 项（T20、T19、结构化单变量、多变量/无变化/未记录/固定配置冲突/缺失、分母与复用跳过失败不可比未运行、题目轮次对齐与重复、输入校验）；`e2e/comparison.spec.ts` 5 项（T20 导入、T19 拒绝归因、结构化计数分母、多变量拒绝、错误输入与 390px 无溢出及侧栏入口）。 |


## 7. 实施记录模板

建议本地证据放在 `.local/project-assistant/ui/<任务>/<提交>/`，只提交脱敏摘要。截图、录屏和日志不得包含真实密钥、用户原文或未授权项目路径。

~~~text
任务 / PR / 负责人 / 日期
基线提交 → 实施提交 / 工作区状态
环境、视口、主题、输入版本、模拟或实跑
用例编号 / 预期 / 实际 / 证据位置
测试命令 / 退出码 / 通过、跳过与失败
可访问性、耗时与操作数对照
未测项、限制、回退验证、下一项依赖
~~~

方案已确认，按第 2 节 VIS-4A 起步；各阶段完成后在此回填记录。
