<template>
  <div ref="rootRef" class="flex-1 flex flex-col h-full bg-page overflow-hidden" data-testid="project-review-view">
    <PageHeader title="项目交接" :context="headerContext">
      <template #actions>
        <AppButton
          variant="primary-soft"
          size="sm"
          :loading="busy"
          data-testid="import-report"
          @click="openPicker"
        >
          {{ reportView ? '更换报告' : '导入报告' }}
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
      </template>
    </PageHeader>
    <input
      ref="fileInput"
      type="file"
      accept=".json,application/json"
      class="hidden"
      data-testid="report-file-input"
      @change="onFileChange"
    />

    <div
      ref="scrollContainerRef"
      class="flex-1 overflow-auto overscroll-contain p-3 sm:p-6"
      data-testid="review-scroll"
    >
      <div class="max-w-[1440px] mx-auto space-y-4">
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

          <!-- 一、结论 -->
          <section id="conclusion" data-testid="section-conclusion" class="space-y-3">
            <div class="flex items-center gap-2">
              <span
                class="w-6 h-6 rounded-full bg-primary-50 dark:bg-primary-900/30 text-primary-600 dark:text-primary-400 flex items-center justify-center text-xs font-semibold flex-shrink-0"
                >1</span
              >
              <h2 class="text-base font-semibold text-content">结论</h2>
            </div>

            <AppCard padding="md" data-testid="report-meta">
              <div class="flex flex-wrap items-start justify-between gap-3">
                <div class="min-w-0">
                  <p class="text-xs text-content-muted">项目</p>
                  <p class="text-base font-semibold text-content break-all">
                    {{ reportView.meta.projectId }}
                  </p>
                  <p class="text-xs text-content-muted mt-1 break-all">
                    报告 {{ reportView.meta.reportId }} · 快照 {{ reportView.meta.snapshotId }} ·
                    运行 {{ reportView.meta.runId }}
                  </p>
                </div>
                <div class="flex flex-col items-start sm:items-end gap-1">
                  <div class="flex flex-wrap items-center gap-1.5">
                    <AppBadge :variant="reportView.meta.statusTone">
                      退出码 {{ reportView.meta.exitCode }} · {{ reportView.meta.status }}
                    </AppBadge>
                    <AppBadge v-if="reportView.synthetic" variant="warning">合成快照</AppBadge>
                  </div>
                  <span class="text-xs text-content-muted">{{ reportView.meta.statusLabel }}</span>
                </div>
              </div>

              <div
                class="mt-3 rounded-control border border-line bg-surface-subtle/60 px-3 py-2.5"
                data-testid="core-conclusion"
              >
                <p class="text-sm font-semibold text-content" data-testid="core-conclusion-headline">
                  {{ coreConclusionHeadline }}
                </p>
                <p class="mt-0.5 text-xs text-content-muted break-words">
                  {{ coreConclusionDetail }}
                </p>
                <div class="mt-2 flex flex-wrap items-center gap-1.5" data-testid="check-totals">
                  <AppBadge variant="success">已核实 {{ reportView.checkTotals.ok }}</AppBadge>
                  <AppBadge :variant="reportView.checkTotals.issue ? 'warning' : 'neutral'">
                    存在分歧 {{ reportView.checkTotals.issue }}
                  </AppBadge>
                  <AppBadge :variant="reportView.checkTotals.unknown ? 'warning' : 'neutral'">
                    未知 {{ reportView.checkTotals.unknown }}
                  </AppBadge>
                  <AppBadge variant="neutral">已跳过 {{ reportView.checkTotals.skipped }}</AppBadge>
                </div>

                <div
                  v-if="firstPendingCheck"
                  class="mt-3 border-t border-line-subtle pt-2.5"
                  data-testid="first-pending"
                >
                  <div class="flex flex-wrap items-center gap-1.5">
                    <span class="text-xs text-content-muted">首个待处理事项</span>
                    <AppStatusBadge :status="firstPendingCheck.status" domain="check" />
                    <span class="text-xs font-medium text-content break-all">
                      {{ firstPendingCheck.group }} · {{ firstPendingCheck.id }}
                    </span>
                  </div>
                  <p class="mt-1 text-sm text-content-secondary break-words">
                    {{ firstPendingCheck.summary }}
                  </p>
                  <p
                    v-if="firstPendingCheck.reason"
                    class="mt-0.5 text-xs text-warning-content break-words"
                    data-testid="first-pending-reason"
                  >
                    异常原因：{{ firstPendingCheck.reasonLabel }}
                  </p>
                  <div class="mt-2 flex flex-wrap items-center gap-2">
                    <AppButton
                      variant="primary-soft"
                      size="sm"
                      data-testid="view-first-evidence"
                      @click="jumpToCheckEvidence(firstPendingCheck, undefined, 'view-first-evidence')"
                    >
                      查看证据
                    </AppButton>
                    <AppButton
                      variant="secondary"
                      size="sm"
                      data-testid="open-first-check"
                      @click="onSelectCheck(firstPendingCheck)"
                    >
                      查看检查项
                    </AppButton>
                  </div>
                </div>
                <p
                  v-else
                  class="mt-3 border-t border-line-subtle pt-2.5 text-sm text-content-muted"
                  data-testid="no-pending"
                >
                  未发现待处理事项，可导出报告归档。
                </p>
              </div>

              <dl class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 mt-4 text-xs">
                <div>
                  <dt class="text-content-muted">扫描时间</dt>
                  <dd class="text-content-secondary mt-0.5 break-all">
                    {{ reportView.meta.observedAt }}
                  </dd>
                </div>
                <div>
                  <dt class="text-content-muted">扫描文件数</dt>
                  <dd class="text-content-secondary mt-0.5">{{ reportView.scope.fileCount }}</dd>
                </div>
                <div>
                  <dt class="text-content-muted">Git 版本</dt>
                  <dd class="text-content-secondary font-mono mt-0.5 break-all">
                    {{ reportView.version.head || '（未知）' }}
                  </dd>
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
                    [{{ gap.kind }}] {{ gap.path || '（无路径）' }}：{{ reasonLabel(gap.reason) }}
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

            <div
              ref="workspaceRef"
              class="grid grid-cols-1 gap-4 items-start"
              :data-layout="isWide ? 'wide' : 'narrow'"
              :data-mobile-detail="mobileDetailOpen ? 'true' : 'false'"
              :style="workspaceStyle"
            >
              <div v-show="isWide || !mobileDetailOpen" class="min-w-0" data-testid="check-list-pane">
                <AppCard padding="md" data-testid="check-list">
                  <ReportCheckList
                    :groups="reportView.checks"
                    :filter="filter"
                    :selected-key="selectedCheck?.key ?? ''"
                    :totals="reportView.checkTotals"
                    :pending-count="pendingCount"
                    @select="onSelectCheck"
                    @update:filter="setFilter"
                  />
                </AppCard>
              </div>
              <div
                v-show="isWide || mobileDetailOpen"
                class="min-w-0"
                data-testid="check-detail-pane"
              >
                <ReportCheckDetail
                  :check="selectedCheck"
                  :empty-message="detailEmptyMessage"
                  :is-narrow="!isWide"
                  :located-evidence-id="highlightEvidenceId"
                  :can-return="Boolean(jumpReturn)"
                  :extra-page="extraPage"
                  :extra-page-count="extraPageCount"
                  :visible-extra-lines="visibleExtraLines"
                  :visible-evidence="visibleCheckEvidence"
                  :evidence-page="checkEvidencePage"
                  :evidence-page-count="checkEvidencePageCount"
                  @back="backToList"
                  @change-extra-page="changeExtraPage"
                  @change-evidence-page="changeCheckEvidencePage"
                  @locate="onLocateEvidence"
                  @return="returnFromJump"
                />
              </div>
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

            <AppCard padding="md" data-testid="all-evidence">
              <div class="flex flex-wrap items-center justify-between gap-2 mb-2">
                <p class="text-sm font-medium text-content">
                  全部证据条目（第 {{ allEvidencePage + 1 }} / {{ allEvidencePageCount }} 页，共
                  {{ reportView.evidenceTotal }} 条）
                </p>
                <div
                  v-if="allEvidencePageCount > 1"
                  class="flex flex-wrap items-center gap-2 text-xs text-content-muted"
                  data-testid="all-evidence-pager"
                >
                  <AppButton
                    variant="secondary"
                    size="sm"
                    :disabled="allEvidencePage <= 0"
                    data-testid="all-evidence-prev"
                    @click="changeAllEvidencePage(-1)"
                  >
                    上一页
                  </AppButton>
                  <AppButton
                    variant="secondary"
                    size="sm"
                    :disabled="allEvidencePage >= allEvidencePageCount - 1"
                    data-testid="all-evidence-next"
                    @click="changeAllEvidencePage(1)"
                  >
                    下一页
                  </AppButton>
                </div>
              </div>
              <ul v-if="visibleAllEvidence.length" class="space-y-2">
                <li
                  v-for="item in visibleAllEvidence"
                  :id="`all-evidence-${item.id}`"
                  :key="`${item.group}-${item.id}-${item.locator}`"
                  :data-testid="`all-evidence-item-${item.id}`"
                  :data-located="highlightEvidenceId === item.id ? 'true' : undefined"
                  class="rounded-control border px-3 py-2 text-xs transition-colors duration-[var(--motion-base)]"
                  :class="
                    highlightEvidenceId === item.id
                      ? 'evidence-located border-primary-500 bg-info-soft'
                      : 'border-line-subtle'
                  "
                >
                  <div class="flex flex-wrap items-center gap-1.5">
                    <AppBadge variant="info">{{ item.group }}</AppBadge>
                    <span class="font-medium text-content-secondary break-all">{{ item.id }}</span>
                    <span class="text-content-muted">{{ evidenceKindLabel(item.kind) }}</span>
                    <code class="text-[11px] text-content-muted bg-surface-subtle px-1 py-0.5 rounded break-all">{{
                      item.locator
                    }}</code>
                    <AppButton
                      variant="ghost"
                      size="xs"
                      class="ml-auto"
                      :data-testid="`locate-all-evidence-${item.id}`"
                      :aria-label="`定位证据 ${item.id}`"
                      @click="locateAllEvidence(item.id)"
                    >
                      定位
                    </AppButton>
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
                    <AppStatusBadge :status="step.status" :domain="step.domain" />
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

          <!-- 追问（M2-04）：模型不可用时仍保留上方完整报告；查看/选中检查项不改变勾选与发送范围 -->
          <ProjectQaPanel
            :project-id="reportView.meta.projectId"
            :snapshot-id="reportView.meta.snapshotId"
            :report-id="reportView.meta.reportId"
            :evidence-options="reportView.evidenceOptions"
            :evidence-options-total="reportView.evidenceOptionsTotal"
            :account-key="accountKey"
            @locate-evidence="onLocateFromQa"
          />
        </template>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 项目交接页（VIS-6）。
 *
 * - 首屏核心结论：状态计数、首个待处理事项、异常原因中文说明与下一步；
 * - 检查项列表与详情联动：以「报告身份 + 检查标识」关联选中项，支持「全部 / 待核实」范围；
 * - 配置声明与观察值两列对照；环境或版本不一致时先说明不可直接比较；
 * - 证据定位：从结论或追问引用跳转到对应证据并高亮，可返回上一位置并恢复选中/筛选/滚动/焦点；
 * - 窄屏（主内容净宽 < 880px）列表进入详情，返回时恢复筛选、滚动位置与焦点；
 * - 异步隔离：迟到的报告读取结果或旧报告请求不会覆盖当前报告与问答；
 * - 安全边界不变：报告本地解析、纯文本插值（无 v-html）、不执行脚本/不加载外链/不访问任意路径。
 */
import { computed, getCurrentInstance, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { Pinia } from 'pinia'
import { CircleAlert, ClipboardCheck, ShieldCheck, TriangleAlert } from '@lucide/vue'
import PageHeader from '@/components/layout/PageHeader.vue'
import { AppBadge, AppButton, AppCard, AppStatusBadge } from '@/components/ui'
import ProjectQaPanel from '@/components/ProjectQaPanel.vue'
import ReportCheckList from '@/components/project-review/ReportCheckList.vue'
import ReportCheckDetail from '@/components/project-review/ReportCheckDetail.vue'
import { useAppStore } from '@/stores/app'
import {
  EXTRA_PAGE_SIZE,
  MAX_CHECK_EVIDENCE,
  MAX_EVIDENCE_ITEMS,
  buildReportView,
  downloadProjectReport,
  evidenceKindLabel,
  parseProjectReportText,
  readProjectReportFile,
  reasonLabel,
  type ProjectReportView,
  type ReportCheckItem,
} from '@/utils/projectReport'

type ScopeFilter = 'all' | 'pending'

interface SelectedCheckRef {
  reportIdentity: string
  checkKey: string
}

interface JumpReturn {
  reportIdentity: string
  checkKey: string
  filter: ScopeFilter
  scrollTop: number
  mobileDetailOpen: boolean
  checkEvidencePage: number
  allEvidencePage: number
  focusKey?: string
}

// 仅在应用已安装 Pinia 时读取当前账号（单元测试可独立挂载本页，不注入 Pinia）
const instance = getCurrentInstance()
const installedPinia = (
  instance?.appContext.config.globalProperties as Record<string, unknown> | undefined
)?.$pinia as Pinia | undefined
const appStore = installedPinia ? useAppStore(installedPinia) : null
const accountKey = computed(() => appStore?.currentUser?.id ?? '')

const rootRef = ref<HTMLElement | null>(null)
const scrollContainerRef = ref<HTMLElement | null>(null)
const workspaceRef = ref<HTMLElement | null>(null)
const fileInput = ref<HTMLInputElement | null>(null)

const reportView = ref<ProjectReportView | null>(null)
const rawText = ref('')
const errorMessage = ref('')
const busy = ref(false)

const filter = ref<ScopeFilter>('all')
const selectedRef = ref<SelectedCheckRef | null>(null)
const mobileDetailOpen = ref(false)
const highlightEvidenceId = ref('')
const jumpReturn = ref<JumpReturn | null>(null)
const extraPages = ref<Record<string, number>>({})
const checkEvidencePages = ref<Record<string, number>>({})
const allEvidencePage = ref(0)

const workspaceWidth = ref(typeof window !== 'undefined' ? window.innerWidth : 1280)
const isWide = computed(() => workspaceWidth.value >= 880)
const workspaceStyle = computed(() =>
  isWide.value
    ? { gridTemplateColumns: 'minmax(260px, 320px) minmax(0, 1fr)' }
    : undefined
)

let importToken = 0
let listScrollTop = 0
let workspaceObserver: ResizeObserver | null = null

const headerContext = computed(() => {
  const view = reportView.value
  if (!view) return '在浏览器本地导入只读审计报告，不上传到服务器'
  const head = view.version.head ? view.version.head.slice(0, 7) : '版本未知'
  const parts = [view.meta.projectId, `报告版本 ${head}`, `采集 ${view.meta.observedAt}`]
  if (view.synthetic) parts.push('合成快照')
  return parts.join(' / ')
})

const allChecks = computed<ReportCheckItem[]>(() =>
  reportView.value ? reportView.value.checks.flatMap((group) => group.checks) : []
)

const pendingCount = computed(
  () => allChecks.value.filter((check) => check.status === 'issue' || check.status === 'unknown').length
)

const firstPendingCheck = computed<ReportCheckItem | null>(() => {
  const issue = allChecks.value.find((check) => check.status === 'issue')
  if (issue) return issue
  return allChecks.value.find((check) => check.status === 'unknown') ?? null
})

const visibleCheckList = computed(() =>
  filter.value === 'pending'
    ? allChecks.value.filter((check) => check.status === 'issue' || check.status === 'unknown')
    : allChecks.value
)

const selectedCheck = computed<ReportCheckItem | null>(() => {
  const view = reportView.value
  const selected = selectedRef.value
  if (!view || !selected || selected.reportIdentity !== view.meta.identity) return null
  for (const group of view.checks) {
    const found = group.checks.find((check) => check.key === selected.checkKey)
    if (found) return found
  }
  return null
})

const detailEmptyMessage = computed(() => {
  const view = reportView.value
  if (!view || !allChecks.value.length) return '报告未包含检查项'
  if (filter.value === 'pending' && !visibleCheckList.value.length) return '当前范围没有待核实项'
  return '请选择检查项查看结论与证据'
})

const coreConclusionHeadline = computed(() => {
  const view = reportView.value
  if (!view) return ''
  const { issue, unknown, ok, skipped } = view.checkTotals
  const parts: string[] = []
  // 报告整体错误与证据缺口优先于分组统计，避免只数检查项时误报「未发现待核实事项」
  if (view.toolErrors.length) parts.push(`工具错误 ${view.toolErrors.length} 项`)
  if (view.gaps.length) parts.push(`证据缺口 ${view.gaps.length} 项`)
  if (issue) parts.push(`${issue} 项检查未通过`)
  if (unknown) parts.push(`${unknown} 项证据不足`)
  if (!issue) {
    const checkIds = new Set(allChecks.value.map((check) => check.id))
    const standaloneFindings = view.findings.filter((finding) => !checkIds.has(finding.id)).length
    if (standaloneFindings) parts.push(`已证实问题 ${standaloneFindings} 项`)
  }
  if (parts.length) {
    return allChecks.value.length ? parts.join('，') : `${parts.join('，')}（报告未提供检查项）`
  }
  if (!allChecks.value.length) {
    if (view.meta.status === 'issues') return '报告存在已证实问题（未提供检查项）'
    if (view.meta.status === 'tool_error') return '报告工具执行失败（未提供检查项）'
    if (view.meta.status === 'missing_evidence') return '报告必要证据缺失（未提供检查项）'
    return '报告未提供检查项'
  }
  if (view.meta.status === 'issues') return '报告存在已证实问题'
  if (view.meta.status === 'tool_error') return '报告工具执行失败'
  if (view.meta.status === 'missing_evidence') return '报告必要证据缺失'
  if (skipped && !ok) return `未发现待核实事项（已跳过 ${skipped} 项）`
  if (ok && skipped) return `未发现待核实事项（已核实 ${ok} 项，已跳过 ${skipped} 项）`
  return `未发现待核实事项（已核实 ${ok} 项）`
})

const coreConclusionDetail = computed(() => {
  const view = reportView.value
  if (!view) return ''
  const providedGroups = view.checks.filter((group) => group.provided).length
  const parts = [
    `覆盖 ${providedGroups} / ${view.checks.length} 组检查 · 共 ${allChecks.value.length} 项`,
    `扫描 ${view.scope.fileCount} 个文件`,
  ]
  if (view.toolErrors.length) parts.push(`工具错误 ${view.toolErrors.length} 项`)
  if (view.gaps.length) parts.push(`证据缺口 ${view.gaps.length} 项`)
  if (view.synthetic) parts.push('合成快照，不代表真实运行')
  return parts.join(' · ')
})

const extraPageCount = computed(() => {
  const check = selectedCheck.value
  if (!check) return 1
  return Math.max(1, Math.ceil(check.extraTotal / EXTRA_PAGE_SIZE))
})

const extraPage = computed(() => {
  const check = selectedCheck.value
  const view = reportView.value
  if (!check || !view) return 0
  const stored = extraPages.value[`${view.meta.identity}::${check.key}`] ?? 0
  return Math.max(0, Math.min(stored, extraPageCount.value - 1))
})

const visibleExtraLines = computed(() => {
  const check = selectedCheck.value
  if (!check) return []
  const page = extraPage.value
  return check.extraLines.slice(page * EXTRA_PAGE_SIZE, (page + 1) * EXTRA_PAGE_SIZE)
})

function changeExtraPage(delta: number): void {
  const check = selectedCheck.value
  const view = reportView.value
  if (!check || !view) return
  const next = Math.max(0, Math.min(extraPageCount.value - 1, extraPage.value + delta))
  extraPages.value = {
    ...extraPages.value,
    [`${view.meta.identity}::${check.key}`]: next,
  }
}

function checkPageKey(check: ReportCheckItem): string {
  const view = reportView.value
  return view ? `${view.meta.identity}::${check.key}` : check.key
}

function setCheckEvidencePageFor(check: ReportCheckItem, page: number): void {
  checkEvidencePages.value = { ...checkEvidencePages.value, [checkPageKey(check)]: page }
}

const checkEvidencePageCount = computed(() => {
  const check = selectedCheck.value
  if (!check) return 1
  return Math.max(1, Math.ceil(check.evidenceTotal / MAX_CHECK_EVIDENCE))
})

const checkEvidencePage = computed(() => {
  const check = selectedCheck.value
  if (!check) return 0
  const stored = checkEvidencePages.value[checkPageKey(check)] ?? 0
  return Math.max(0, Math.min(stored, checkEvidencePageCount.value - 1))
})

const visibleCheckEvidence = computed(() => {
  const check = selectedCheck.value
  if (!check) return []
  const page = checkEvidencePage.value
  return check.evidence.slice(page * MAX_CHECK_EVIDENCE, (page + 1) * MAX_CHECK_EVIDENCE)
})

function changeCheckEvidencePage(delta: number): void {
  const check = selectedCheck.value
  if (!check) return
  const next = Math.max(0, Math.min(checkEvidencePageCount.value - 1, checkEvidencePage.value + delta))
  setCheckEvidencePageFor(check, next)
}

const allEvidencePageCount = computed(() => {
  const total = reportView.value?.evidence.length ?? 0
  return Math.max(1, Math.ceil(total / MAX_EVIDENCE_ITEMS))
})

const visibleAllEvidence = computed(() => {
  const list = reportView.value?.evidence ?? []
  const page = Math.max(0, Math.min(allEvidencePage.value, allEvidencePageCount.value - 1))
  return list.slice(page * MAX_EVIDENCE_ITEMS, (page + 1) * MAX_EVIDENCE_ITEMS)
})

function changeAllEvidencePage(delta: number): void {
  allEvidencePage.value = Math.max(
    0,
    Math.min(allEvidencePageCount.value - 1, allEvidencePage.value + delta)
  )
}

function setSelectedCheck(check: ReportCheckItem | null): void {
  const view = reportView.value
  if (!view || !check) {
    selectedRef.value = null
    return
  }
  selectedRef.value = { reportIdentity: view.meta.identity, checkKey: check.key }
}

function resetInteractionState(): void {
  filter.value = 'all'
  selectedRef.value = null
  mobileDetailOpen.value = false
  highlightEvidenceId.value = ''
  jumpReturn.value = null
  extraPages.value = {}
  checkEvidencePages.value = {}
  allEvidencePage.value = 0
  listScrollTop = 0
}

function applyReport(view: ProjectReportView, raw: string): void {
  reportView.value = view
  rawText.value = raw
  resetInteractionState()
  const checks = view.checks.flatMap((group) => group.checks)
  const initial =
    checks.find((check) => check.status === 'issue') ??
    checks.find((check) => check.status === 'unknown') ??
    checks[0] ??
    null
  setSelectedCheck(initial)
}

function clearReport(): void {
  importToken += 1
  busy.value = false
  reportView.value = null
  rawText.value = ''
  errorMessage.value = ''
  resetInteractionState()
}

function openPicker(): void {
  fileInput.value?.click()
}

async function importFile(file: File): Promise<void> {
  // 立即清空旧报告与错误；每次导入持有 token，迟到响应不得覆盖当前报告
  clearReport()
  const token = importToken
  busy.value = true
  try {
    const text = await readProjectReportFile(file)
    if (token !== importToken) return
    const parsed = parseProjectReportText(text)
    if (token !== importToken) return
    if (!parsed.ok) {
      errorMessage.value = parsed.error
      return
    }
    const view = buildReportView(parsed.report)
    if (token !== importToken) return
    applyReport(view, parsed.rawText)
  } catch (error) {
    if (token !== importToken) return
    errorMessage.value = error instanceof Error ? error.message : '读取报告文件失败'
  } finally {
    if (token === importToken) busy.value = false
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

function setFilter(next: ScopeFilter): void {
  if (filter.value === next) return
  filter.value = next
  const current = selectedCheck.value
  const visible = visibleCheckList.value
  if (!current || !visible.some((check) => check.key === current.key)) {
    const nextCheck = visible[0] ?? null
    setSelectedCheck(nextCheck)
    if (!nextCheck && !isWide.value) mobileDetailOpen.value = false
  }
  highlightEvidenceId.value = ''
  jumpReturn.value = null
}

function scrollToElement(el: HTMLElement | null): void {
  if (!el) return
  if (typeof el.scrollIntoView === 'function') {
    el.scrollIntoView({ block: 'center', inline: 'nearest' })
  }
}

function scrollToWorkspaceTop(): void {
  const container = scrollContainerRef.value
  const workspace = workspaceRef.value
  if (!container || !workspace) return
  if (
    typeof container.getBoundingClientRect !== 'function' ||
    typeof workspace.getBoundingClientRect !== 'function'
  ) {
    return
  }
  const containerRect = container.getBoundingClientRect()
  const workspaceRect = workspace.getBoundingClientRect()
  if (!containerRect.height && !workspaceRect.height) return
  container.scrollTop = Math.max(0, container.scrollTop + (workspaceRect.top - containerRect.top) - 8)
}

function onSelectCheck(check: ReportCheckItem): void {
  highlightEvidenceId.value = ''
  jumpReturn.value = null
  if (isWide.value) {
    setSelectedCheck(check)
    return
  }
  listScrollTop = scrollContainerRef.value?.scrollTop ?? 0
  setSelectedCheck(check)
  mobileDetailOpen.value = true
  void nextTick(() => {
    scrollToWorkspaceTop()
    const heading = rootRef.value?.querySelector<HTMLElement>('[data-testid="detail-heading"]')
    heading?.focus({ preventScroll: true })
  })
}

function backToList(): void {
  if (isWide.value) return
  highlightEvidenceId.value = ''
  jumpReturn.value = null
  mobileDetailOpen.value = false
  void nextTick(() => {
    const container = scrollContainerRef.value
    if (container) container.scrollTop = listScrollTop
    const check = selectedCheck.value
    const target = check
      ? rootRef.value?.querySelector<HTMLElement>(`[data-check-key="${check.key}"]`)
      : null
    target?.focus({ preventScroll: true })
  })
}

function captureJumpOrigin(focusKey?: string): JumpReturn | null {
  const view = reportView.value
  if (!view) return null
  return {
    reportIdentity: view.meta.identity,
    checkKey: selectedCheck.value?.key ?? '',
    filter: filter.value,
    scrollTop: scrollContainerRef.value?.scrollTop ?? 0,
    mobileDetailOpen: mobileDetailOpen.value,
    checkEvidencePage: checkEvidencePage.value,
    allEvidencePage: allEvidencePage.value,
    focusKey,
  }
}

function jumpToCheckEvidence(
  check: ReportCheckItem,
  evidenceId?: string,
  focusTestId?: string
): void {
  if (!reportView.value) return
  const active = document.activeElement as HTMLElement | null
  const focusKey = focusTestId ?? active?.getAttribute('data-testid') ?? undefined
  const existingOrigin =
    jumpReturn.value && jumpReturn.value.reportIdentity === reportView.value.meta.identity
      ? jumpReturn.value
      : null
  const origin = existingOrigin ?? captureJumpOrigin(focusKey)
  if (origin) jumpReturn.value = origin
  if (filter.value === 'pending' && check.status !== 'issue' && check.status !== 'unknown') {
    filter.value = 'all'
  }
  setSelectedCheck(check)
  if (!isWide.value) mobileDetailOpen.value = true
  let targetId = ''
  let targetIndex = -1
  if (evidenceId === undefined) {
    targetId = check.evidence[0]?.id ?? ''
    targetIndex = targetId ? 0 : -1
  } else {
    targetIndex = check.evidence.findIndex((item) => item.id === evidenceId)
    if (targetIndex >= 0) targetId = evidenceId
  }
  if (targetIndex >= 0) {
    setCheckEvidencePageFor(check, Math.floor(targetIndex / MAX_CHECK_EVIDENCE))
  }
  highlightEvidenceId.value = targetId
  void nextTick(() => {
    if (targetId) {
      scrollToElement(
        rootRef.value?.querySelector<HTMLElement>(`[data-testid="evidence-item-${targetId}"]`) ??
          null
      )
    } else {
      scrollToElement(rootRef.value?.querySelector<HTMLElement>('[data-testid="evidence-list"]') ?? null)
    }
  })
}

function onLocateEvidence(payload: { id: string }): void {
  const check = selectedCheck.value
  if (!check) return
  const index = check.evidence.findIndex((item) => item.id === payload.id)
  if (index < 0) {
    highlightEvidenceId.value = ''
    return
  }
  setCheckEvidencePageFor(check, Math.floor(index / MAX_CHECK_EVIDENCE))
  highlightEvidenceId.value = payload.id
  void nextTick(() => {
    scrollToElement(
      rootRef.value?.querySelector<HTMLElement>(`[data-testid="evidence-item-${payload.id}"]`) ??
        null
    )
  })
}

function locateAllEvidence(id: string): void {
  const list = reportView.value?.evidence ?? []
  const index = list.findIndex((item) => item.id === id)
  if (index < 0) {
    highlightEvidenceId.value = ''
    scrollToElement(rootRef.value?.querySelector<HTMLElement>('[data-testid="all-evidence"]') ?? null)
    return
  }
  allEvidencePage.value = Math.floor(index / MAX_EVIDENCE_ITEMS)
  highlightEvidenceId.value = id
  void nextTick(() => {
    scrollToElement(
      rootRef.value?.querySelector<HTMLElement>(`[data-testid="all-evidence-item-${id}"]`) ?? null
    )
  })
}

function onLocateFromQa(payload: { id: string; locator?: string }): void {
  if (!reportView.value) return
  const check = allChecks.value.find((item) => item.evidenceIds.includes(payload.id))
  if (check) {
    jumpToCheckEvidence(check, payload.id)
    return
  }
  const active = document.activeElement as HTMLElement | null
  const existingOrigin =
    jumpReturn.value && jumpReturn.value.reportIdentity === reportView.value.meta.identity
      ? jumpReturn.value
      : null
  const origin =
    existingOrigin ?? captureJumpOrigin(active?.getAttribute('data-testid') ?? undefined)
  if (origin) jumpReturn.value = origin
  const list = reportView.value.evidence
  const index = list.findIndex((item) => item.id === payload.id)
  if (index >= 0) {
    allEvidencePage.value = Math.floor(index / MAX_EVIDENCE_ITEMS)
    highlightEvidenceId.value = payload.id
  } else {
    highlightEvidenceId.value = ''
  }
  void nextTick(() => {
    const item =
      index >= 0
        ? rootRef.value?.querySelector<HTMLElement>(
            `[data-testid="all-evidence-item-${payload.id}"]`
          )
        : null
    if (item) scrollToElement(item)
    else scrollToElement(rootRef.value?.querySelector<HTMLElement>('[data-testid="all-evidence"]') ?? null)
  })
}

function returnFromJump(): void {
  const origin = jumpReturn.value
  const view = reportView.value
  if (!origin || !view || origin.reportIdentity !== view.meta.identity) {
    jumpReturn.value = null
    return
  }
  filter.value = origin.filter
  if (origin.checkKey) {
    selectedRef.value = { reportIdentity: view.meta.identity, checkKey: origin.checkKey }
    checkEvidencePages.value = {
      ...checkEvidencePages.value,
      [`${view.meta.identity}::${origin.checkKey}`]: origin.checkEvidencePage,
    }
  } else {
    selectedRef.value = null
  }
  allEvidencePage.value = origin.allEvidencePage
  if (!isWide.value) mobileDetailOpen.value = origin.mobileDetailOpen
  highlightEvidenceId.value = ''
  jumpReturn.value = null
  void nextTick(() => {
    const container = scrollContainerRef.value
    if (container) container.scrollTop = origin.scrollTop
    const focusTarget = origin.focusKey
      ? rootRef.value?.querySelector<HTMLElement>(`[data-testid="${origin.focusKey}"]`)
      : null
    if (focusTarget) {
      focusTarget.focus({ preventScroll: true })
    } else if (selectedCheck.value) {
      rootRef.value
        ?.querySelector<HTMLElement>(`[data-check-key="${selectedCheck.value.key}"]`)
        ?.focus({ preventScroll: true })
    }
  })
}

function measureWorkspaceWidth(): void {
  const el = workspaceRef.value
  const width =
    el && el.clientWidth > 0
      ? el.clientWidth
      : typeof window !== 'undefined'
        ? window.innerWidth
        : 1280
  workspaceWidth.value = width
}

function observeWorkspace(): void {
  workspaceObserver?.disconnect()
  workspaceObserver = null
  measureWorkspaceWidth()
  const el = workspaceRef.value
  if (el && typeof ResizeObserver !== 'undefined') {
    workspaceObserver = new ResizeObserver(() => measureWorkspaceWidth())
    workspaceObserver.observe(el)
  }
}

watch(isWide, () => {
  mobileDetailOpen.value = false
})

watch(reportView, async (view) => {
  if (view) {
    await nextTick()
    observeWorkspace()
  } else {
    workspaceObserver?.disconnect()
    workspaceObserver = null
  }
})

onMounted(() => {
  measureWorkspaceWidth()
  if (typeof window !== 'undefined') window.addEventListener('resize', measureWorkspaceWidth)
})

onBeforeUnmount(() => {
  importToken += 1
  workspaceObserver?.disconnect()
  workspaceObserver = null
  if (typeof window !== 'undefined') window.removeEventListener('resize', measureWorkspaceWidth)
})
</script>

<style scoped>
.evidence-located {
  box-shadow: 0 0 0 2px var(--color-focus);
}

@media (prefers-reduced-motion: reduce) {
  .evidence-located {
    transition: none;
  }
}
</style>
