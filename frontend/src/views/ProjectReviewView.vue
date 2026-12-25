<template>
  <div class="flex-1 flex flex-col h-full bg-page overflow-hidden">
    <header class="bg-surface/95 backdrop-blur border-b border-line px-4 sm:px-6 py-3">
      <div class="flex flex-wrap items-center justify-between gap-3">
        <div class="min-w-0">
          <h1 class="text-base lg:text-lg font-semibold tracking-tight text-content">项目交接</h1>
          <p class="text-xs sm:text-sm text-content-muted mt-0.5">
            在浏览器本地导入只读审计报告，按「结论 → 证据 → 如何复核」查看项目状态
          </p>
        </div>
        <div class="flex items-center gap-2 flex-shrink-0">
          <input
            ref="fileInput"
            type="file"
            accept=".json,application/json"
            class="hidden"
            data-testid="report-file-input"
            @change="onFileChange"
          />
          <AppButton
            variant="primary-soft"
            size="sm"
            :loading="busy"
            data-testid="import-report"
            @click="openPicker"
          >
            导入报告
          </AppButton>
          <AppButton
            v-if="reportView"
            variant="secondary"
            size="sm"
            data-testid="export-report"
            @click="handleExport"
          >
            导出报告
          </AppButton>
        </div>
      </div>
    </header>

    <div class="flex-1 overflow-auto p-4 sm:p-6">
      <div class="max-w-5xl mx-auto space-y-4">
        <div
          v-if="errorMessage"
          role="alert"
          data-testid="import-error"
          class="rounded-card border border-danger-content/30 bg-danger-soft px-4 py-3 text-sm text-danger-content flex items-start gap-2"
        >
          <CircleAlert class="w-4 h-4 mt-0.5 flex-shrink-0" aria-hidden="true" />
          <span class="break-words">{{ errorMessage }}</span>
        </div>

        <AppCard v-if="!reportView" padding="lg" data-testid="empty-state">
          <div class="flex flex-col items-center text-center gap-3 py-6">
            <div
              class="w-12 h-12 rounded-full bg-primary-50 dark:bg-primary-900/30 flex items-center justify-center"
            >
              <ClipboardCheck
                class="w-6 h-6 text-primary-600 dark:text-primary-400"
                aria-hidden="true"
              />
            </div>
            <div>
              <p class="text-base font-semibold text-content">尚未导入报告</p>
              <p class="text-sm text-content-muted mt-1">
                选择由
                <code class="text-xs bg-surface-subtle px-1 py-0.5 rounded">project_audit</code>
                生成的 report.json（schema_version=1）
              </p>
            </div>
            <AppButton variant="primary" size="md" @click="openPicker">导入报告 JSON</AppButton>
            <ul
              class="text-left text-xs text-content-muted space-y-1.5 mt-2 max-w-xl"
              data-testid="security-notes"
            >
              <li class="flex gap-2">
                <ShieldCheck
                  class="w-4 h-4 text-success-content flex-shrink-0"
                  aria-hidden="true"
                />
                <span>报告只在浏览器本地解析与展示，不上传到服务器</span>
              </li>
              <li class="flex gap-2">
                <ShieldCheck
                  class="w-4 h-4 text-success-content flex-shrink-0"
                  aria-hidden="true"
                />
                <span>不执行报告内的任意脚本，所有字段按纯文本转义显示</span>
              </li>
              <li class="flex gap-2">
                <ShieldCheck
                  class="w-4 h-4 text-success-content flex-shrink-0"
                  aria-hidden="true"
                />
                <span>不自动加载报告内的外链或图片，不打开任意本地路径</span>
              </li>
            </ul>
          </div>
        </AppCard>

        <template v-else>
          <div
            v-if="reportView.synthetic"
            data-testid="synthetic-warning"
            class="rounded-card border border-warning-content/30 bg-warning-soft px-4 py-2.5 text-sm text-warning-content flex items-start gap-2"
          >
            <TriangleAlert class="w-4 h-4 mt-0.5 flex-shrink-0" aria-hidden="true" />
            <span>本报告包含合成夹具数据（仅用于离线回归，不代表真实运行或交接结论）。</span>
          </div>
          <div
            v-if="reportView.meta.unstable"
            data-testid="unstable-warning"
            class="rounded-card border border-warning-content/30 bg-warning-soft px-4 py-2.5 text-sm text-warning-content flex items-start gap-2"
          >
            <TriangleAlert class="w-4 h-4 mt-0.5 flex-shrink-0" aria-hidden="true" />
            <span>快照不稳定：扫描过程中源文件发生变化，建议重新扫描生成报告。</span>
          </div>

          <AppCard padding="md" data-testid="report-meta">
            <div class="flex flex-wrap items-start justify-between gap-3">
              <div class="min-w-0">
                <p class="text-xs text-content-muted">项目</p>
                <p class="text-base font-semibold text-content break-all">
                  {{ reportView.meta.projectId }}
                </p>
                <p class="text-xs text-content-muted mt-1 break-all">
                  报告 {{ reportView.meta.reportId }} · 快照 {{ reportView.meta.snapshotId }}
                </p>
              </div>
              <div class="flex flex-col items-start sm:items-end gap-1">
                <AppBadge :variant="reportView.meta.statusTone">
                  退出码 {{ reportView.meta.exitCode }} · {{ reportView.meta.status }}
                </AppBadge>
                <span class="text-xs text-content-muted">{{ reportView.meta.statusLabel }}</span>
              </div>
            </div>
            <dl class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 mt-4 text-xs">
              <div>
                <dt class="text-content-muted">扫描时间</dt>
                <dd class="text-content-secondary mt-0.5 break-all">
                  {{ reportView.meta.observedAt }}
                </dd>
              </div>
              <div>
                <dt class="text-content-muted">运行 ID</dt>
                <dd class="text-content-secondary mt-0.5 break-all">{{ reportView.meta.runId }}</dd>
              </div>
              <div>
                <dt class="text-content-muted">扫描文件数</dt>
                <dd class="text-content-secondary mt-0.5">{{ reportView.scope.fileCount }}</dd>
              </div>
              <div>
                <dt class="text-content-muted">工作区</dt>
                <dd class="text-content-secondary mt-0.5">
                  {{ reportView.workspace.dirty ? '有未提交改动' : '干净' }}（暂存
                  {{ reportView.workspace.stagedCount }} / 未暂存
                  {{ reportView.workspace.unstagedCount }} / 新增
                  {{ reportView.workspace.untrackedAllowedCount }}）
                </dd>
              </div>
            </dl>
          </AppCard>

          <!-- 一、结论 -->
          <section id="conclusion" data-testid="section-conclusion" class="space-y-3">
            <div class="flex items-center gap-2">
              <span
                class="w-6 h-6 rounded-full bg-primary-50 dark:bg-primary-900/30 text-primary-600 dark:text-primary-400 flex items-center justify-center text-xs font-semibold flex-shrink-0"
                >1</span
              >
              <h2 class="text-base font-semibold text-content">结论</h2>
            </div>

            <AppCard padding="md">
              <div class="flex flex-wrap items-center gap-2 mb-3">
                <span class="text-sm font-medium text-content">检查汇总</span>
                <AppBadge variant="success">ok {{ reportView.checkTotals.ok }}</AppBadge>
                <AppBadge variant="danger">issue {{ reportView.checkTotals.issue }}</AppBadge>
                <AppBadge variant="warning">unknown {{ reportView.checkTotals.unknown }}</AppBadge>
                <AppBadge variant="neutral">skipped {{ reportView.checkTotals.skipped }}</AppBadge>
              </div>
              <div
                v-for="group in reportView.checks"
                :key="group.key"
                class="py-2 border-t border-line-subtle first:border-t-0 first:pt-0"
                :data-testid="`group-${group.key}`"
              >
                <p class="text-xs font-medium text-content-secondary">
                  {{ group.label
                  }}<span v-if="!group.provided" class="text-content-muted">（未提供）</span>
                </p>
                <ul v-if="group.checks.length" class="mt-1.5 space-y-1.5">
                  <li
                    v-for="check in group.checks"
                    :key="`${group.key}-${check.id}`"
                    class="text-sm text-content-secondary"
                  >
                    <span class="inline-flex items-center gap-1.5 flex-wrap">
                      <AppBadge :variant="check.tone">{{ check.status }}</AppBadge>
                      <span class="font-medium text-content break-all">{{ check.id }}</span>
                      <span v-if="check.title" class="text-content-muted text-xs"
                        >「{{ check.title }}」</span
                      >
                    </span>
                    <span class="block text-xs text-content-muted mt-0.5 break-words">{{
                      check.summary
                    }}</span>
                    <ul
                      v-if="check.extraLines.length"
                      class="mt-1 space-y-0.5 pl-1"
                      data-testid="check-extra-lines"
                    >
                      <li
                        v-for="(line, lineIndex) in visibleExtraLines(group.key, check)"
                        :key="`${lineIndex}-${line}`"
                        class="text-xs text-content-muted break-words"
                      >
                        {{ line }}
                      </li>
                    </ul>
                    <div
                      v-if="check.extraTotal > EXTRA_PAGE_SIZE"
                      class="mt-1.5 flex flex-wrap items-center gap-2 text-xs text-content-muted"
                      data-testid="extra-pager"
                    >
                      <AppButton
                        variant="secondary"
                        size="sm"
                        :disabled="extraPage(group.key, check) <= 0"
                        data-testid="extra-prev"
                        @click="changeExtraPage(group.key, check, -1)"
                      >
                        上一页
                      </AppButton>
                      <span>
                        第 {{ extraPage(group.key, check) + 1 }} /
                        {{ extraPageCount(check) }} 页（共 {{ check.extraTotal }} 条）
                      </span>
                      <AppButton
                        variant="secondary"
                        size="sm"
                        :disabled="extraPage(group.key, check) >= extraPageCount(check) - 1"
                        data-testid="extra-next"
                        @click="changeExtraPage(group.key, check, 1)"
                      >
                        下一页
                      </AppButton>
                    </div>
                  </li>
                </ul>
                <p v-else-if="group.provided" class="text-xs text-content-muted mt-1">
                  （无检查项）
                </p>
              </div>
            </AppCard>

            <AppCard padding="md" data-testid="recommendations">
              <p class="text-sm font-medium text-content mb-2">前三项建议</p>
              <ol v-if="reportView.recommendations.length" class="space-y-2">
                <li
                  v-for="(item, index) in reportView.recommendations"
                  :key="`${index}-${item.label}-${item.text}`"
                  class="flex gap-2 text-sm"
                >
                  <span
                    class="w-5 h-5 rounded-full bg-primary-50 dark:bg-primary-900/30 text-primary-600 dark:text-primary-400 flex items-center justify-center text-xs font-medium flex-shrink-0"
                    >{{ index + 1 }}</span
                  >
                  <div class="min-w-0">
                    <p class="text-xs text-content-muted break-all">{{ item.label }}</p>
                    <p class="text-content-secondary break-words">{{ item.text }}</p>
                  </div>
                </li>
              </ol>
              <p v-else class="text-sm text-content-muted">报告未给出需要优先处理的建议。</p>
            </AppCard>

            <div class="grid grid-cols-1 lg:grid-cols-2 gap-3">
              <AppCard padding="md" data-testid="findings">
                <p class="text-sm font-medium text-content mb-2">
                  已证实问题（{{ reportView.findings.length }}）
                </p>
                <ul v-if="reportView.findings.length" class="space-y-1.5 text-sm">
                  <li
                    v-for="item in reportView.findings"
                    :key="`${item.id}-${item.summary}`"
                    class="text-content-secondary break-words"
                  >
                    <span class="font-medium text-content">{{ item.id }}</span>
                    <span class="text-xs text-content-muted">（{{ item.source }}）</span>
                    <span class="block text-xs">{{ item.summary }}</span>
                  </li>
                </ul>
                <p v-else class="text-sm text-content-muted">无已证实问题</p>
              </AppCard>

              <AppCard padding="md" data-testid="gaps">
                <p class="text-sm font-medium text-content mb-2">
                  缺失项（证据缺口 {{ reportView.gaps.length }} · 工具错误
                  {{ reportView.toolErrors.length }}）
                </p>
                <ul
                  v-if="reportView.toolErrors.length || reportView.gaps.length"
                  class="space-y-1.5 text-sm"
                >
                  <li
                    v-for="error in reportView.toolErrors"
                    :key="`${error.tool}-${error.reason}`"
                    class="text-content-secondary break-words"
                  >
                    工具错误（{{ error.tool || '工具' }}）：{{ error.reason }}
                  </li>
                  <li
                    v-for="gap in reportView.gaps"
                    :key="`${gap.kind}-${gap.path}-${gap.reason}`"
                    class="text-content-secondary break-words"
                  >
                    [{{ gap.kind }}] {{ gap.path || '（无路径）' }}：{{ gap.reason }}
                  </li>
                </ul>
                <p v-else class="text-sm text-content-muted">无证据缺口与工具错误</p>
                <p class="text-xs text-content-muted mt-2">
                  扫描跳过项共 {{ reportView.scope.skippedTotal }} 项（范围与跳过原因见证据区）
                </p>
              </AppCard>
            </div>
          </section>

          <!-- 二、证据 -->
          <section id="evidence" data-testid="section-evidence" class="space-y-3">
            <div class="flex items-center gap-2">
              <span
                class="w-6 h-6 rounded-full bg-primary-50 dark:bg-primary-900/30 text-primary-600 dark:text-primary-400 flex items-center justify-center text-xs font-semibold flex-shrink-0"
                >2</span
              >
              <h2 class="text-base font-semibold text-content">证据</h2>
            </div>

            <AppCard padding="md" data-testid="scope-card">
              <p class="text-sm font-medium text-content mb-2">扫描范围与版本身份</p>
              <dl class="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-2 text-xs">
                <div>
                  <dt class="text-content-muted">Git HEAD</dt>
                  <dd class="text-content-secondary font-mono break-all mt-0.5">
                    {{ reportView.version.head || '（未知）' }}
                  </dd>
                </div>
                <div>
                  <dt class="text-content-muted">比较基准</dt>
                  <dd class="text-content-secondary font-mono break-all mt-0.5">
                    {{ reportView.version.base || '（无）' }}
                    <span v-if="reportView.version.baseKind" class="font-sans text-content-muted"
                      >（{{ reportView.version.baseKind }}）</span
                    >
                  </dd>
                </div>
                <div class="sm:col-span-2">
                  <dt class="text-content-muted">HEAD 提交说明</dt>
                  <dd class="text-content-secondary break-words mt-0.5">
                    {{ reportView.version.headSubject || '（无）' }}
                  </dd>
                </div>
                <div v-if="reportView.version.error">
                  <dt class="text-content-muted">Git 错误</dt>
                  <dd class="text-danger-content break-words mt-0.5">
                    {{ reportView.version.error }}
                  </dd>
                </div>
                <div>
                  <dt class="text-content-muted">扫描根目录</dt>
                  <dd class="text-content-secondary break-all mt-0.5">
                    {{ reportView.scope.root }}
                  </dd>
                </div>
                <div>
                  <dt class="text-content-muted">文件范围</dt>
                  <dd class="text-content-secondary mt-0.5">
                    共 {{ reportView.scope.fileCount }} 个文件，允许展示的未跟踪新增
                    {{ reportView.scope.newFileCount }} 个
                  </dd>
                </div>
                <div>
                  <dt class="text-content-muted">结构索引</dt>
                  <dd class="text-content-secondary mt-0.5">
                    Markdown {{ reportView.scope.markdownFiles }} 个（标题
                    {{ reportView.scope.headingCount }}），Python
                    {{ reportView.scope.pythonModules }} 个（定义
                    {{ reportView.scope.definitionCount }} / 直接调用
                    {{ reportView.scope.directCallCount }} / 不确定
                    {{ reportView.scope.uncertainCallCount }}），解析失败
                    {{ reportView.scope.parseErrorCount }}
                  </dd>
                </div>
                <div>
                  <dt class="text-content-muted">工作区改动</dt>
                  <dd class="text-content-secondary mt-0.5">
                    {{ reportView.workspace.dirty ? '有未提交改动' : '干净' }}
                  </dd>
                </div>
              </dl>

              <div v-if="reportView.scope.excludedByDefault.length" class="mt-3">
                <p class="text-xs text-content-muted mb-1">默认排除范围</p>
                <div class="flex flex-wrap gap-1.5">
                  <AppBadge
                    v-for="item in reportView.scope.excludedByDefault"
                    :key="item"
                    variant="neutral"
                  >
                    {{ item }}
                  </AppBadge>
                </div>
              </div>

              <div v-if="reportView.configDefaults.length" class="mt-3">
                <p class="text-xs text-content-muted mb-1">配置默认值（源码静态解析）</p>
                <ul class="space-y-1 text-xs">
                  <li
                    v-for="item in reportView.configDefaults"
                    :key="`${item.key}-${item.locator}`"
                    class="text-content-secondary break-all"
                  >
                    <code class="bg-surface-subtle px-1 py-0.5 rounded">{{ item.key }}</code> =
                    <span class="font-medium">{{ item.value }}</span>
                    <span class="text-content-muted">（{{ item.locator }}）</span>
                  </li>
                </ul>
              </div>

              <div
                v-if="reportView.scope.skippedPreview.length"
                class="mt-3"
                data-testid="skipped-preview"
              >
                <p class="text-xs text-content-muted mb-1">
                  跳过项（展示前 {{ reportView.scope.skippedPreview.length }} / 共
                  {{ reportView.scope.skippedTotal }} 项）
                </p>
                <ul class="space-y-1 text-xs">
                  <li
                    v-for="item in reportView.scope.skippedPreview"
                    :key="`${item.path}-${item.reason}`"
                    class="text-content-secondary break-all"
                  >
                    <code class="bg-surface-subtle px-1 py-0.5 rounded">{{ item.path }}</code>
                    <span class="text-content-muted">：{{ item.reason }}</span>
                  </li>
                </ul>
              </div>
            </AppCard>

            <AppCard padding="md" data-testid="evidence-list">
              <p class="text-sm font-medium text-content mb-2">
                证据条目（展示 {{ reportView.evidence.length }} / 共
                {{ reportView.evidenceTotal }} 条）
              </p>
              <ul v-if="reportView.evidence.length" class="space-y-2">
                <li
                  v-for="item in reportView.evidence"
                  :key="`${item.group}-${item.id}-${item.locator}`"
                  class="text-xs border-t border-line-subtle first:border-t-0 first:pt-0 pt-2"
                >
                  <div class="flex flex-wrap items-center gap-1.5">
                    <AppBadge variant="info">{{ item.group }}</AppBadge>
                    <span class="font-medium text-content-secondary break-all">{{ item.id }}</span>
                    <span class="text-content-muted">{{ item.kind }}</span>
                    <code class="text-[11px] text-content-muted bg-surface-subtle px-1 py-0.5 rounded break-all">{{
                      item.locator
                    }}</code>
                  </div>
                  <p class="text-content-secondary mt-0.5 break-words">{{ item.detail }}</p>
                </li>
              </ul>
              <p v-else class="text-sm text-content-muted">报告未包含检查证据条目</p>
            </AppCard>
          </section>

          <!-- 三、如何复核 -->
          <section id="review" data-testid="section-review" class="space-y-3">
            <div class="flex items-center gap-2">
              <span
                class="w-6 h-6 rounded-full bg-primary-50 dark:bg-primary-900/30 text-primary-600 dark:text-primary-400 flex items-center justify-center text-xs font-semibold flex-shrink-0"
                >3</span
              >
              <h2 class="text-base font-semibold text-content">如何复核</h2>
            </div>

            <AppCard padding="md" data-testid="review-steps">
              <p class="text-sm font-medium text-content mb-2">复核步骤</p>
              <ol v-if="reportView.reviewSteps.length" class="space-y-2.5">
                <li
                  v-for="step in reportView.reviewSteps"
                  :key="`${step.id}-${step.reason}-${step.next}`"
                  class="border-t border-line-subtle first:border-t-0 first:pt-0 pt-2.5 text-sm"
                >
                  <div class="flex flex-wrap items-center gap-1.5">
                    <AppBadge :variant="step.tone">{{ step.status }}</AppBadge>
                    <span class="font-medium text-content break-all">{{ step.id }}</span>
                    <span v-if="step.label" class="text-xs text-content-muted">{{
                      step.label
                    }}</span>
                  </div>
                  <p class="text-xs text-content-muted mt-1 break-words">
                    原因：{{ step.reason || '（未提供）' }}
                  </p>
                  <p class="text-xs text-content-secondary mt-0.5 break-words">
                    下一步：{{ step.next }}
                  </p>
                  <p v-if="step.locator" class="text-xs text-content-muted mt-0.5 break-all">
                    证据定位（纯文本）：<code class="bg-surface-subtle px-1 py-0.5 rounded">{{
                      step.locator
                    }}</code>
                  </p>
                </li>
              </ol>
              <p v-else class="text-sm text-content-muted">
                未发现需要复核的项，可导出报告归档。
              </p>
              <div class="mt-4 pt-3 border-t border-line-subtle text-xs text-content-muted space-y-1">
                <p>
                  复核方式：按上面的证据定位（文件行号、快照字段或测试记录）人工核对；修改仓库或证据后重新运行审计命令生成新报告，再在本页导入。
                </p>
                <p class="break-all">
                  重新生成命令（仅说明，不会自动执行）：
                  <code class="bg-surface-subtle px-1 py-0.5 rounded"
                    >python -m scripts.project_audit --repo .. --out
                    ../.local/project-assistant</code
                  >
                </p>
              </div>
            </AppCard>
            <div class="flex justify-end">
              <AppButton
                variant="secondary"
                size="sm"
                data-testid="export-report-bottom"
                @click="handleExport"
              >
                导出报告 JSON
              </AppButton>
            </div>
          </section>

          <!-- 追问（M2-04）：模型不可用时仍保留上方完整报告 -->
          <ProjectQaPanel
            :project-id="reportView.meta.projectId"
            :snapshot-id="reportView.meta.snapshotId"
            :report-id="reportView.meta.reportId"
            :evidence-options="reportView.evidenceOptions"
            :evidence-options-total="reportView.evidenceOptionsTotal"
          />
        </template>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 项目交接页（M2-03）。
 *
 * 在浏览器本地导入 project_audit 生成的只读审计报告并校验格式/版本，
 * 按「结论 → 证据 → 如何复核」展开，展示扫描范围、缺失项、前三项建议，
 * 支持导出原始报告 JSON。
 *
 * 安全边界：报告内容全部按纯文本插值显示（不使用 v-html），不执行报告内
 * 脚本、不按报告字段加载任何外链/图片，也不按报告路径访问本地文件。
 */
import { ref } from 'vue'
import { CircleAlert, ClipboardCheck, ShieldCheck, TriangleAlert } from '@lucide/vue'
import { AppBadge, AppButton, AppCard } from '@/components/ui'
import ProjectQaPanel from '@/components/ProjectQaPanel.vue'
import {
  buildReportView,
  downloadProjectReport,
  parseProjectReportText,
  readProjectReportFile,
  type ProjectReportView,
  type ReportCheckItem,
} from '@/utils/projectReport'

const fileInput = ref<HTMLInputElement | null>(null)
const reportView = ref<ProjectReportView | null>(null)
const rawText = ref('')
const errorMessage = ref('')
const busy = ref(false)
const EXTRA_PAGE_SIZE = 10
const extraPages = ref<Record<string, number>>({})

function extraPageKey(groupKey: string, check: ReportCheckItem): string {
  return `${groupKey}:${check.id}`
}

function extraPageCount(check: ReportCheckItem): number {
  return Math.max(1, Math.ceil(check.extraTotal / EXTRA_PAGE_SIZE))
}

function extraPage(groupKey: string, check: ReportCheckItem): number {
  const stored = extraPages.value[extraPageKey(groupKey, check)] ?? 0
  return Math.max(0, Math.min(stored, extraPageCount(check) - 1))
}

function visibleExtraLines(groupKey: string, check: ReportCheckItem): string[] {
  const page = extraPage(groupKey, check)
  return check.extraLines.slice(page * EXTRA_PAGE_SIZE, (page + 1) * EXTRA_PAGE_SIZE)
}

function changeExtraPage(groupKey: string, check: ReportCheckItem, delta: number): void {
  const next = Math.max(0, Math.min(extraPageCount(check) - 1, extraPage(groupKey, check) + delta))
  extraPages.value = { ...extraPages.value, [extraPageKey(groupKey, check)]: next }
}

function openPicker(): void {
  fileInput.value?.click()
}

function clearReport(): void {
  reportView.value = null
  rawText.value = ''
  errorMessage.value = ''
  extraPages.value = {}
}

async function importFile(file: File): Promise<void> {
  // 先清空旧报告与错误，导入失败时不沿用上一次的状态
  clearReport()
  busy.value = true
  try {
    const text = await readProjectReportFile(file)
    const parsed = parseProjectReportText(text)
    if (!parsed.ok) {
      errorMessage.value = parsed.error
      return
    }
    reportView.value = buildReportView(parsed.report)
    rawText.value = parsed.rawText
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '读取报告文件失败'
  } finally {
    busy.value = false
  }
}

function onFileChange(event: Event): void {
  const target = event.target as HTMLInputElement | null
  const file = target?.files?.[0]
  if (target) target.value = ''
  if (!file) return
  void importFile(file)
}

function handleExport(): void {
  if (!reportView.value || !rawText.value) return
  try {
    downloadProjectReport(rawText.value, reportView.value.meta.reportId)
  } catch {
    errorMessage.value = '导出报告失败，请重试'
  }
}
</script>
