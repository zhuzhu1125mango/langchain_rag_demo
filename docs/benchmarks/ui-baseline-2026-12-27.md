# 知澜 UI/UX 基线（VIS-4A，2026-12-27）

> 口径：route mock 下的确定性前端基线，不依赖真实后端、模型或生产数据。
> 复现命令见 [执行计划 §2](../design/zhilan-ui-ux-execution.md#start)；夹具为 `frontend/e2e/visual-fixtures.ts` 与 `frontend/e2e/project-reports.ts`（脱敏合成）。
> 截图与完整 `metrics.json` 只归档本机 `.local/project-assistant/ui/vis-4a-before/`，不入库。

## 1. 环境与范围

- 基线提交：`62530c9`（合并 PR #75；前端样式自 PR #73 `d162d50` 后未改）。
- 本机：Windows，Node `v22.23.4`、pnpm `11.9.0`、Chromium `156.0.8078.4`（Playwright `1.64.1`）、DPR 1；CI 使用 Node 24 / pnpm 10，本机版本偏差已记录。
- 视口与主题：1440×900、390×844 × 浅色/深色。
- 场景：交接页完整报告、交接页缺快照报告、追踪列表、追踪 T16 详情（融合第 4、窗口 3）、带来源对话、知识库文档列表。
- 截图：每组合 6 张首屏 + 长页关键区（交接页证据/复核），共 36 张；默认动效开启；另用计算样式验证 `prefers-reduced-motion` 下过渡/动画时长 ≤0.02ms。

## 2. 关键观测（light；dark 布局一致）

| 场景 | 首屏/布局事实（`metrics.json`） |
|---|---|
| 交接页完整报告 | 桌面首屏可见 `report-meta`（157–301px）与检查汇总 `group-runtime`（435–708px）；手机 `group-runtime` 681–1066px 仅部分在 844px 首屏内；`section-evidence` top 桌面 1218px / 手机 1770px；页内锚点数 0。页面无文档级横向溢出（`overflowX=0`），滚动发生在内层容器。 |
| 交接页缺快照 | 检查组显示「（未提供）」，无旧报告残留；同样无页内定位与选中态。 |
| 追踪列表 | 2 条记录（旧记录 `has_retrieval_evidence=false`、T16 为 `true`），桌面与手机 `overflowX=0`。 |
| 追踪 T16 详情 | 抽屉宽度桌面 792px（55%）、手机 214.5px；`.el-drawer` 内阶段 detail 以 `JSON.stringify` 展示且窄屏被裁切；`retrieval_evidence` 未展示。 |
| 带来源对话 | 390px 下消息列与输入区可见（textarea 723–767px），来源卡片正常；`overflowX=0`。 |
| 知识库列表 | 卡片内表格出现横向溢出（桌面 table 右边 1851.6px，卡片容器约 537px；手机容器 366px），右侧列需卡片内横滚；页面级 `overflowX=0`。 |

## 3. 首屏三问（基线结论）

1. **能否看见核心结论**：桌面可见检查汇总与 `RUNTIME-CONFIG`；手机首屏仅露出检查汇总开头，结论未完整呈现。
2. **从结论到证据需要几次操作**：无页内链接/检查项列表，`inPageSectionLinks=0`，只能手动滚动约 1.1–2.3 屏至证据区。
3. **返回能否保留位置**：没有检查项选中态与锚点；重新导入报告会重置滚动与内容，无法恢复上次位置。

## 4. 基线缺陷清单（供 VIS-5 至 VIS-7 对照）

| 编号 | 位置 | 现象 | 归属 |
|---|---|---|---|
| B1 | `ProjectReviewView.vue` | 结论/证据/复核纵向长页，无页内定位与选中态，长报告返位困难 | VIS-6 |
| B2 | `TraceView.vue` | 详情抽屉 55%（手机 214.5px），阶段 detail 序列化 JSON 且被裁切，未消费 `retrieval_evidence` | VIS-7A |
| B3 | `AppSidebar.vue` | 副标题仍为「企业知识问答」，导航未按项目/知识分组 | VIS-5 |
| B4 | 移动端侧栏 | 关闭态靠 `-translate` + `inert` 移出屏外，容器元素负坐标（非页面横向溢出） | VIS-5 核对 |
| B5 | `DocumentTable.vue` | 表格 `min-w` 超出卡片，桌面需卡片内横滚才见操作列 | VIS-9 |
| B6 | `style.css` | 仍为中性 zinc 色板，无蓝/湖青品牌对照色与统一动效时长语义 | VIS-4B |
| B7 | 状态展示 | 检查/诊断状态直接显示英文码，未知枚举缺统一「未识别+保留原码」映射 | VIS-4B |

## 5. 验证与遗留

- 历史执行（当时口径）：`UI_VISUAL_PHASE=vis-4a-before pnpm exec playwright test e2e/visual-baseline.spec.ts` → 6 passed。**复现新基线请用新规**：默认 `pnpm exec playwright test e2e/visual-baseline.spec.ts` 只写 `testInfo.outputPath`（不会覆盖本文件对应的 `vis-4a-before` 目录）；正式另存归档用 `UI_VISUAL_ARCHIVE=1 pnpm exec playwright test e2e/visual-baseline.spec.ts`，输出到 `.local/project-assistant/ui/archives/<task>--<commit>--<真实UTC>--<runId>/`。
- `pnpm run test:e2e`：13 passed（既有 7 + 基线 6）；`pnpm lint`、`pnpm typecheck`、`pnpm test:unit`（31 文件 295 passed）通过。
- 未测：320px/768px/200% 缩放/软键盘、焦点丢失全量审计、真人耗时与操作数、真实模型路径；Node/pnpm 本机与 CI 版本差异以 CI 为准。
