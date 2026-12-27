<template>
  <div ref="pageRef" class="flex-1 flex flex-col min-h-0 bg-page overflow-hidden">
    <PageHeader
      title="链路追踪"
      context="只读请求证据与观测事实 · 失败定位结论仅来自后端只读诊断，前端不本地归因"
    />

    <div
      ref="scrollRef"
      class="flex-1 min-h-0 overflow-y-auto overflow-x-hidden p-4 sm:p-6"
      data-testid="trace-scroll-region"
    >
      <div class="mx-auto w-full max-w-[1440px]">
        <div
          class="grid gap-4"
          :class="wideLayout && selectedTraceId ? 'grid-cols-[minmax(320px,380px)_minmax(0,1fr)] items-start' : 'grid-cols-1'"
        >
          <!-- 列表列（宽容器分栏；窄屏进入详情时整块隐藏，返回后恢复） -->
          <section
            v-show="wideLayout || !selectedTraceId"
            ref="listPanelRef"
            data-testid="trace-list-panel"
            :data-list-mode="compactList ? 'compact' : 'table'"
            class="min-w-0 rounded-card border border-line bg-surface"
            :class="wideLayout && selectedTraceId ? 'lg:sticky lg:top-0 lg:max-h-[calc(100vh-6rem)] lg:overflow-y-auto' : ''"
          >
            <div class="border-b border-line p-3 sm:p-4 flex flex-wrap items-center gap-2">
              <el-input
                v-model="sessionIdFilter"
                placeholder="按会话 ID 过滤（可选）"
                clearable
                class="w-72 max-w-full"
                size="default"
              />
              <el-date-picker
                v-model="dateRange"
                type="daterange"
                range-separator="至"
                start-placeholder="开始日期"
                end-placeholder="结束日期"
                value-format="YYYY-MM-DDT00:00:00"
                class="w-72 max-w-full"
              />
              <el-button type="primary" :icon="Search" @click="applyFilters">查询</el-button>
              <el-button :icon="RotateCcw" @click="resetFilters">重置</el-button>
            </div>

            <div class="p-3 sm:p-4 space-y-3">
              <div
                v-if="listError"
                role="alert"
                data-testid="trace-list-error"
                class="rounded-control border border-danger-content/30 bg-danger-soft px-3 py-2 text-xs text-danger-content flex flex-wrap items-center gap-2"
              >
                <TriangleAlert class="w-4 h-4 flex-shrink-0" aria-hidden="true" />
                <span>链路列表加载失败，请重试或稍后再试。</span>
                <AppButton variant="secondary" size="xs" @click="refetchList()">重试</AppButton>
              </div>

              <!-- 列表容器较窄（手机/平板/桌面分栏左侧）：问题优先的摘要式列表，避免多列挤压问题文本 -->
              <div v-show="compactList" class="space-y-2" data-testid="trace-mobile-list">
                <button
                  v-for="row in traceItems"
                  :key="row.id"
                  type="button"
                  class="w-full min-w-0 text-left rounded-control border border-line bg-surface px-3 py-2.5 hover:bg-surface-hover transition-colors duration-[var(--motion-fast)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary-500"
                  :aria-label="`查看链路详情：${row.question || row.id}`"
                  :data-testid="compactList ? `trace-open-${row.id}` : undefined"
                  :data-trace-id="row.id"
                  @click="openDetail(row)"
                >
                  <span class="block text-sm font-medium text-content break-words line-clamp-2" data-testid="trace-mobile-question">
                    {{ row.question || '（空）' }}
                  </span>
                  <span class="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] text-content-muted">
                    <span class="font-mono">{{ formatDate(row.created_at) || '未记录' }}</span>
                    <AppBadge v-if="row.primary_mode" size="sm" variant="neutral">{{ row.primary_mode }}</AppBadge>
                    <span class="font-mono">{{ formatLatency(row.total_latency_ms) }}</span>
                    <AppBadge v-if="row.has_retrieval_evidence === true" size="sm" variant="info" data-testid="trace-evidence-badge">
                      含请求证据
                    </AppBadge>
                    <span v-else-if="row.has_retrieval_evidence === false">无证据</span>
                    <span v-else>证据未记录</span>
                    <AppBadge v-if="row.fallback_triggered" size="sm" variant="danger">已降级</AppBadge>
                    <span class="ml-auto font-medium text-link">查看详情</span>
                  </span>
                </button>
              </div>

              <div v-show="!compactList" class="min-w-0 overflow-hidden" data-testid="trace-desktop-list">
                <el-table :data="traceItems" v-loading="listLoading" stripe>
                  <el-table-column label="时间" width="170">
                    <template #default="{ row }">{{ formatDate(row.created_at) || '未记录' }}</template>
                  </el-table-column>
                  <el-table-column label="问题" min-width="260" show-overflow-tooltip>
                    <template #default="{ row }">{{ row.question || '（空）' }}</template>
                  </el-table-column>
                  <el-table-column label="模式" width="110">
                    <template #default="{ row }">
                      <AppBadge v-if="row.primary_mode" size="sm" variant="neutral">{{ row.primary_mode }}</AppBadge>
                      <span v-else class="text-content-subtle">-</span>
                    </template>
                  </el-table-column>
                  <el-table-column label="阶段数" width="80" prop="stage_count" />
                  <el-table-column label="总耗时" width="100">
                    <template #default="{ row }">{{ formatLatency(row.total_latency_ms) }}</template>
                  </el-table-column>
                  <el-table-column label="Token" width="150">
                    <template #default="{ row }">
                      <span v-if="row.token_usage" class="text-xs font-mono">
                        {{ row.token_usage.prompt_tokens ?? '?' }} + {{ row.token_usage.completion_tokens ?? '?' }}
                        <AppBadge v-if="row.token_usage.estimated" size="sm" variant="warning" class="ml-1">字符估算</AppBadge>
                      </span>
                      <span v-else class="text-content-subtle">-</span>
                    </template>
                  </el-table-column>
                  <el-table-column label="降级" width="80">
                    <template #default="{ row }">
                      <AppBadge v-if="row.fallback_triggered" size="sm" variant="danger">是</AppBadge>
                      <span v-else class="text-content-subtle">否</span>
                    </template>
                  </el-table-column>
                  <el-table-column label="证据" width="130">
                    <template #default="{ row }">
                      <AppBadge
                        v-if="row.has_retrieval_evidence === true"
                        size="sm"
                        variant="info"
                        data-testid="trace-evidence-badge"
                      >
                        含请求证据
                      </AppBadge>
                      <span v-else-if="row.has_retrieval_evidence === false" class="text-xs text-content-subtle">无证据</span>
                      <span v-else class="text-xs text-content-subtle">—</span>
                    </template>
                  </el-table-column>
                  <el-table-column label="操作" width="112" fixed="right">
                    <template #default="{ row }">
                      <button
                        type="button"
                        class="inline-flex items-center rounded-control px-2 py-1 text-xs font-medium text-link hover:bg-info-soft transition-colors duration-[var(--motion-fast)]"
                        :aria-label="`查看链路详情：${row.question || row.id}`"
                        :data-testid="compactList ? undefined : `trace-open-${row.id}`"
                        :data-trace-id="row.id"
                        @click="openDetail(row)"
                      >
                        查看详情
                      </button>
                    </template>
                  </el-table-column>
                </el-table>
              </div>

              <div class="flex justify-end overflow-x-auto">
                <el-pagination
                  v-model:current-page="currentPage"
                  :page-size="pageSize"
                  :total="tracesData?.total || 0"
                  :pager-count="5"
                  layout="total, prev, pager, next"
                  background
                />
              </div>

              <AppStateView
                v-if="!listLoading && !listError && !traceItems.length"
                state="empty"
                title="暂无链路记录"
                description="进行一次对话后即可查看请求链路"
                :icon="Activity"
                padding="lg"
              />
            </div>
          </section>

          <!-- 详情列：宽容器与列表分栏；窄屏占满主内容区并提供返回列表 -->
          <section
            v-if="selectedTraceId"
            ref="detailPanelRef"
            tabindex="-1"
            data-testid="trace-detail"
            class="min-w-0 rounded-card border border-line bg-surface"
          >
            <div class="sticky top-0 z-20 flex flex-wrap items-start justify-between gap-2 rounded-t-card border-b border-line bg-surface px-4 py-3">
              <div class="min-w-0">
                <h2 class="text-base font-semibold text-content">链路详情</h2>
                <p class="text-xs text-content-muted break-all">
                  链路 ID：<code class="font-mono">{{ selectedTraceId }}</code>
                </p>
              </div>
              <button
                type="button"
                class="inline-flex items-center gap-1.5 rounded-control border border-line-control bg-surface px-2.5 py-1.5 text-xs font-medium text-content-secondary hover:bg-surface-hover transition-colors duration-[var(--motion-fast)]"
                data-testid="trace-back-button"
                @click="closeDetail"
              >
                <ArrowLeft class="w-3.5 h-3.5" aria-hidden="true" />
                返回列表
              </button>
            </div>

            <div class="p-3 sm:p-4 space-y-4">
              <!-- 加载中：不保留上一个请求的详情/证据 -->
              <div v-if="detailState === 'loading'" data-testid="trace-detail-loading">
                <AppStateView
                  state="loading"
                  title="正在加载链路详情"
                  :skeleton-rows="4"
                  padding="md"
                />
              </div>

              <!-- 请求身份不一致：停止渲染错配数据 -->
              <div v-else-if="detailState === 'mismatch'" role="alert" data-testid="trace-detail-error">
                <AppStateView
                  state="error"
                  title="请求身份不一致"
                  description="服务端返回的链路 ID 与当前请求不一致，已停止渲染以避免展示错配数据。"
                  :icon="TriangleAlert"
                  :retryable="false"
                  padding="md"
                >
                  <template #action>
                    <div class="flex flex-wrap justify-center gap-2">
                      <AppButton variant="secondary" size="sm" data-testid="trace-detail-retry" @click="retryDetail">重试</AppButton>
                      <AppButton variant="secondary" size="sm" data-testid="trace-detail-back" @click="closeDetail">返回列表</AppButton>
                    </div>
                  </template>
                </AppStateView>
              </div>

              <!-- 加载失败/越权/不存在：清空上一请求数据 -->
              <div v-else-if="detailState === 'error'" role="alert" data-testid="trace-detail-error">
                <AppStateView
                  state="error"
                  :title="detailErrorInfo.title"
                  :description="detailErrorInfo.description"
                  :retryable="false"
                  padding="md"
                >
                  <template #action>
                    <div class="flex flex-wrap justify-center gap-2">
                      <AppButton variant="secondary" size="sm" data-testid="trace-detail-retry" @click="retryDetail">重试</AppButton>
                      <AppButton variant="secondary" size="sm" data-testid="trace-detail-back" @click="closeDetail">返回列表</AppButton>
                    </div>
                  </template>
                </AppStateView>
              </div>

              <template v-else-if="detailState === 'ready' && activeDetail">
                <!-- VIS-7B：后端只读失败定位（首屏结论优先） -->
                <TraceDiagnosisPanel
                  :trace-id="activeDetail.id"
                  :calls="diagnosisCalls"
                  :active-call-key="effectiveCallKey"
                  :has-evidence="diagnosisHasEvidence"
                  @focus-stage="focusDiagnosisStage"
                />

                <!-- 概览 -->
                <section data-testid="trace-overview" class="space-y-3">
                  <div class="grid grid-cols-2 lg:grid-cols-4 gap-3">
                    <div class="rounded-control bg-surface-muted p-3">
                      <p class="text-xs text-content-muted mb-1">总耗时</p>
                      <p class="text-lg font-semibold font-mono text-content">{{ formatLatency(activeDetail.total_latency_ms) }}</p>
                    </div>
                    <div class="rounded-control bg-surface-muted p-3">
                      <p class="text-xs text-content-muted mb-1">Token 用量</p>
                      <p class="text-sm font-semibold font-mono text-content flex flex-wrap items-center gap-1">
                        <span v-if="activeDetail.token_usage">
                          {{ activeDetail.token_usage.prompt_tokens ?? '-' }} + {{ activeDetail.token_usage.completion_tokens ?? '-' }}
                        </span>
                        <span v-else>未记录</span>
                        <AppBadge v-if="activeDetail.token_usage?.estimated" size="sm" variant="warning">字符估算</AppBadge>
                      </p>
                    </div>
                    <div class="rounded-control bg-surface-muted p-3">
                      <p class="text-xs text-content-muted mb-1">模式</p>
                      <p class="text-sm text-content">
                        <AppBadge v-if="activeDetail.primary_mode" size="sm" variant="neutral">{{ activeDetail.primary_mode }}</AppBadge>
                        <span v-else class="text-content-subtle">未记录</span>
                      </p>
                    </div>
                    <div class="rounded-control bg-surface-muted p-3">
                      <p class="text-xs text-content-muted mb-1">降级 / 创建时间</p>
                      <p class="text-sm text-content flex flex-wrap items-center gap-1">
                        <AppBadge v-if="activeDetail.fallback_triggered" size="sm" variant="danger">已降级</AppBadge>
                        <span v-else>未降级</span>
                        <span v-if="activeDetail.fallback_reason" class="text-xs text-content-muted break-all">（{{ activeDetail.fallback_reason }}）</span>
                      </p>
                      <p class="text-xs text-content-muted mt-1">{{ formatDate(activeDetail.created_at) || '未记录' }}</p>
                    </div>
                  </div>

                  <div>
                    <p class="text-xs text-content-muted mb-1">用户问题</p>
                    <p class="text-sm text-content break-words" data-testid="trace-question">{{ activeDetail.question || '（空）' }}</p>
                  </div>
                  <div v-if="activeDetail.resolved_question && activeDetail.resolved_question !== activeDetail.question">
                    <p class="text-xs text-content-muted mb-1">改写后问题</p>
                    <p class="text-sm text-content break-words">{{ activeDetail.resolved_question }}</p>
                  </div>

                  <details v-if="activeDetail.final_answer" data-testid="final-answer" class="rounded-control border border-line bg-surface-muted/60 px-3 py-2">
                    <summary class="cursor-pointer text-sm font-medium text-content">
                      最终回答（{{ activeDetail.final_answer.length }} 字）
                    </summary>
                    <p class="mt-2 text-sm text-content-secondary-strong whitespace-pre-wrap break-words">{{ activeDetail.final_answer }}</p>
                  </details>
                </section>

                <!-- 基础耗时时间线（保留既有能力，detail 以可读 key=value 展示） -->
                <section
                  data-testid="trace-base-timeline"
                  class="rounded-card border border-line bg-surface p-4 space-y-3"
                >
                  <div class="flex flex-wrap items-center gap-2">
                    <h2 class="text-base font-semibold text-content">基础执行时间线</h2>
                    <span class="text-xs text-content-muted">（耗时与阶段名来自基础追踪，不含检索证据推断）</span>
                  </div>
                  <el-timeline v-if="baseTimeline.length">
                    <el-timeline-item
                      v-for="stage in baseTimeline"
                      :key="stage.key"
                      :type="stage.status === 'error' ? 'danger' : 'primary'"
                      :timestamp="stage.latencyText"
                    >
                      <div class="flex flex-wrap items-center gap-2">
                        <p class="text-sm text-content">{{ stage.label }}</p>
                        <code v-if="stage.label !== stage.name" class="text-[11px] font-mono text-content-muted">{{ stage.name }}</code>
                        <AppStatusBadge :status="stage.status" />
                      </div>
                      <dl
                        v-if="stage.detailEntries.length"
                        class="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-xs text-content-muted"
                      >
                        <div v-for="entry in stage.detailEntries" :key="entry.key" class="inline-flex gap-1 break-all">
                          <dt class="font-mono">{{ entry.key }}</dt>
                          <dd class="font-mono">={{ entry.value }}</dd>
                        </div>
                      </dl>
                    </el-timeline-item>
                  </el-timeline>
                  <p v-else class="text-sm text-content-muted">该记录未保存阶段耗时明细。</p>
                </section>

                <!-- 请求级检索证据（VIS-7A：只展示观测事实） -->
                <section
                  data-testid="trace-evidence-section"
                  aria-labelledby="trace-evidence-heading"
                  class="rounded-card border border-line bg-surface p-4 space-y-3 min-w-0"
                >
                  <div class="flex flex-wrap items-center gap-2">
                    <h2 id="trace-evidence-heading" class="text-base font-semibold text-content">请求级检索证据</h2>
                    <AppBadge v-if="evidenceView.kind === 'v1' || evidenceView.kind === 'v2'" size="sm" variant="info">
                      证据 schema {{ evidenceView.schemaLabel }}
                    </AppBadge>
                    <AppBadge v-else-if="evidenceView.kind === 'invalid'" size="sm" variant="warning">证据格式不可用</AppBadge>
                  </div>

                  <!-- 无证据 / 历史记录 -->
                  <div
                    v-if="evidenceView.kind === 'none'"
                    data-testid="trace-empty-evidence"
                    class="rounded-control border border-line bg-surface-muted px-3 py-3 text-sm text-content-secondary flex items-start gap-2"
                  >
                    <Info class="w-4 h-4 mt-0.5 flex-shrink-0 text-content-muted" aria-hidden="true" />
                    <div class="space-y-1 min-w-0">
                      <p class="font-medium text-content">无请求级检索证据（历史记录）</p>
                      <p class="text-xs text-content-muted">该记录未保存 retrieval_evidence，仅展示基础追踪与耗时时间线。</p>
                    </div>
                  </div>

                  <!-- 非法 / 不支持版本 -->
                  <div
                    v-else-if="evidenceView.kind === 'invalid'"
                    data-testid="trace-evidence-invalid"
                    role="alert"
                    class="rounded-control border border-warning-content/30 bg-warning-soft px-3 py-3 text-sm text-warning-content flex items-start gap-2"
                  >
                    <TriangleAlert class="w-4 h-4 mt-0.5 flex-shrink-0" aria-hidden="true" />
                    <div class="space-y-1 min-w-0">
                      <p class="font-medium break-words">{{ evidenceView.notice }}</p>
                      <p class="text-xs">基础追踪与耗时时间线仍完整可用；不对缺失字段做推断。</p>
                      <ul v-if="evidenceView.issues.length" class="text-xs list-disc pl-4 space-y-0.5">
                        <li v-for="(issue, idx) in evidenceView.issues" :key="`${issue.code}-${idx}`" class="break-words">
                          <code class="font-mono">{{ issue.code }}</code>：{{ issue.message }}
                        </li>
                      </ul>
                    </div>
                  </div>

                  <!-- v1 / v2 证据 -->
                  <template v-else>
                    <div
                      data-testid="evidence-disclaimer"
                      class="rounded-control border border-line bg-surface-muted px-3 py-2 text-xs text-content-secondary flex flex-wrap items-center gap-x-2 gap-y-1"
                    >
                      <ShieldCheck class="w-4 h-4 flex-shrink-0 text-success-content" aria-hidden="true" />
                      <span class="font-medium text-content">{{ OBSERVATION_DISCLAIMER }}</span>
                      <span class="text-content-muted">
                        证据字节：{{ evidenceView.evidenceBytesText }}；{{ evidenceView.trimmed ? '证据已被总大小裁剪' : '证据未被总大小裁剪' }}
                      </span>
                    </div>

                    <div
                      v-if="evidenceView.trimmedNotice"
                      data-testid="evidence-trim-notice"
                      class="rounded-control border border-warning-content/30 bg-warning-soft px-3 py-2 text-xs text-warning-content flex items-start gap-2"
                    >
                      <TriangleAlert class="w-4 h-4 mt-0.5 flex-shrink-0" aria-hidden="true" />
                      <span class="break-words">{{ evidenceView.trimmedNotice }}</span>
                    </div>

                    <!-- 调用选择（v2 按 retrieval_id 独立展示；v1 不显示） -->
                    <div
                      v-if="evidenceView.showCallSelector && evidenceView.calls.length"
                      data-testid="evidence-call-selector"
                      role="group"
                      aria-label="检索调用选择"
                      class="space-y-2"
                    >
                      <p class="text-xs text-content-muted">
                        检索调用（共 {{ evidenceView.calls.length }} 次；按 retrieval_id 独立展示，不合并）
                      </p>
                      <div class="grid gap-2">
                        <button
                          v-for="call in evidenceView.calls"
                          :key="call.key"
                          type="button"
                          class="w-full min-w-0 text-left rounded-control border px-3 py-2 text-xs transition-colors duration-[var(--motion-fast)]"
                          :class="
                            call.key === effectiveCallKey
                              ? 'border-primary-500 bg-info-soft text-content'
                              : 'border-line-control bg-surface text-content-secondary hover:bg-surface-hover'
                          "
                          :aria-pressed="call.key === effectiveCallKey"
                          data-testid="evidence-call-option"
                          :data-retrieval-id="call.retrievalId"
                          :data-call-key="call.key"
                          :data-path="call.pathCode"
                          @click="selectCall(call)"
                        >
                          <span class="flex flex-wrap items-center gap-x-2 gap-y-1">
                            <span class="font-semibold text-content" data-testid="call-retrieval-id">{{ call.retrievalIdText }}</span>
                            <span data-testid="call-path">{{ call.pathLabel }}</span>
                            <AppStatusBadge :status="call.statusCode" />
                            <span class="font-mono">{{ call.latencyText }}</span>
                            <span>{{ call.stageCountText }} 个阶段</span>
                          </span>
                          <span class="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-content-muted">
                            <span v-if="call.callId">调用 ID：<code class="font-mono break-all">{{ call.callId }}</code></span>
                            <span v-if="call.round !== null">第 {{ call.roundText }} 轮</span>
                            <span v-if="call.toolName">工具：<code class="font-mono">{{ call.toolName }}</code></span>
                          </span>
                          <span class="mt-1 block text-content-secondary break-words">查询：{{ call.queryPreview || '未记录' }}</span>
                          <span v-if="call.context" class="mt-1 block text-content-muted">
                            上下文：{{ call.context.statusLabel }} · {{ call.context.countText }} 条
                          </span>
                          <span v-if="call.reason" class="mt-1 block text-warning-content">
                            原因：{{ call.reason.label }}
                            <code v-if="call.reason.code !== call.reason.label" class="font-mono">{{ call.reason.code }}</code>
                          </span>
                        </button>
                      </div>
                    </div>

                    <div
                      v-else-if="evidenceView.kind === 'v1'"
                      data-testid="evidence-request-level"
                      class="rounded-control border border-line bg-surface-muted px-3 py-2 text-xs text-content-secondary flex items-start gap-2"
                    >
                      <Info class="w-4 h-4 mt-0.5 flex-shrink-0 text-content-muted" aria-hidden="true" />
                      <span>请求级阶段（v1 证据不包含 retrievals/调用身份，仅展示顶层阶段与上下文）。</span>
                    </div>
                    <div
                      v-else-if="evidenceView.kind === 'v2' && !evidenceView.calls.length"
                      data-testid="evidence-no-calls"
                      class="rounded-control border border-line bg-surface-muted px-3 py-2 text-xs text-content-muted"
                    >
                      该证据未记录任何检索调用或阶段。
                    </div>

                    <!-- 所选调用元信息 -->
                    <dl
                      v-if="activeCall && !activeCall.requestLevel"
                      data-testid="evidence-call-meta"
                      class="rounded-control border border-line bg-surface-muted px-3 py-2 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-x-4 gap-y-1 text-xs"
                    >
                      <div class="break-all">
                        <dt class="text-content-muted">检索路径</dt>
                        <dd class="text-content">{{ activeCall.pathLabel }} <code class="font-mono">{{ activeCall.pathCode }}</code></dd>
                      </div>
                      <div class="break-all">
                        <dt class="text-content-muted">调用 ID / 轮次 / 工具</dt>
                        <dd class="text-content">
                          <code class="font-mono">{{ activeCall.callId || NOT_RECORDED }}</code> ·
                          {{ activeCall.round !== null ? `第 ${activeCall.roundText} 轮` : NOT_RECORDED }} ·
                          <code class="font-mono">{{ activeCall.toolName || NOT_RECORDED }}</code>
                        </dd>
                      </div>
                      <div class="break-all">
                        <dt class="text-content-muted">权限校验</dt>
                        <dd class="text-content">
                          <template v-if="activeCall.permissionCheck">
                            {{ activeCall.permissionCheck.label }}
                            <code class="font-mono">{{ activeCall.permissionCheck.code }}</code>
                          </template>
                          <template v-else>{{ NOT_RECORDED }}</template>
                        </dd>
                      </div>
                      <div class="break-all">
                        <dt class="text-content-muted">知识库范围</dt>
                        <dd class="text-content">
                          <template v-if="activeCall.kbScope">
                            知识库 {{ activeCall.kbScope.kbCountText }} 个（{{ activeCall.kbScope.kbIdsText }}）；
                            {{ activeCall.kbScope.ownerScopedText }}
                          </template>
                          <template v-else>{{ NOT_RECORDED }}</template>
                        </dd>
                      </div>
                      <div class="break-all">
                        <dt class="text-content-muted">耗时 / 阶段数</dt>
                        <dd class="text-content font-mono">{{ activeCall.latencyText }} · {{ activeCall.stageCountText }} 个阶段</dd>
                      </div>
                      <div class="break-all">
                        <dt class="text-content-muted">原因 / 错误类型</dt>
                        <dd class="text-content">
                          <template v-if="activeCall.reason || activeCall.errorType">
                            <span v-if="activeCall.reason">
                              {{ activeCall.reason.label }}
                              <code v-if="activeCall.reason.code !== activeCall.reason.label" class="font-mono">{{ activeCall.reason.code }}</code>
                            </span>
                            <span v-if="activeCall.errorType"> <code class="font-mono">{{ activeCall.errorType }}</code></span>
                          </template>
                          <template v-else>{{ NOT_RECORDED }}</template>
                        </dd>
                      </div>
                    </dl>

                    <!-- 阶段流程 -->
                    <div
                      v-if="activeCall && activeCall.stages.length"
                      data-testid="evidence-stage-flow"
                      role="group"
                      aria-label="检索阶段流程"
                      class="space-y-2"
                    >
                      <p class="text-xs text-content-muted">
                        阶段流程（按 order、stage_key、记录顺序排序；点击阶段查看候选明细）
                      </p>
                      <div class="flex flex-wrap gap-2">
                        <button
                          v-for="stage in activeCall.stages"
                          :key="stage.key"
                          type="button"
                          class="min-w-0 max-w-full text-left rounded-control border px-2.5 py-2 text-xs transition-colors duration-[var(--motion-fast)]"
                          :class="
                            stage.key === effectiveStageKey
                              ? 'border-primary-500 bg-info-soft text-content'
                              : 'border-line-control bg-surface text-content-secondary hover:bg-surface-hover'
                          "
                          :aria-pressed="stage.key === effectiveStageKey"
                          :aria-current="stage.key === effectiveStageKey ? 'step' : undefined"
                          data-testid="evidence-stage-option"
                          :data-stage-key="stage.stageKey"
                          :data-stage-name="stage.nameCode"
                          :data-stage-unique="stage.key"
                          @click="selectStage(stage)"
                        >
                          <span class="flex flex-wrap items-center gap-x-1.5 gap-y-1">
                            <span class="font-semibold text-content">{{ stage.nameLabel }}</span>
                            <code v-if="stage.nameKnown && stage.nameCode !== stage.nameLabel" class="font-mono text-[11px] text-content-muted">{{ stage.nameCode }}</code>
                            <code v-if="stage.stageKey && stage.stageKey !== stage.nameCode" class="font-mono text-[11px] text-content-muted">{{ stage.stageKey }}</code>
                            <AppStatusBadge :status="stage.status" />
                            <span class="font-mono">{{ stage.latencyText }}</span>
                          </span>
                          <span class="mt-0.5 block text-content-muted">{{ stage.countsSummary }}</span>
                          <span v-if="stage.trimNotice" class="mt-0.5 block text-warning-content">证据裁剪：省略 {{ stage.omittedCountText }} 条</span>
                          <span v-if="stage.reason" class="mt-0.5 block text-content-muted">原因：{{ stage.reason.label }}</span>
                        </button>
                      </div>
                    </div>
                    <p
                      v-else-if="activeCall"
                      data-testid="evidence-no-stages"
                      class="rounded-control border border-line bg-surface-muted px-3 py-2 text-xs text-content-muted"
                    >
                      该调用未记录检索阶段。
                    </p>

                    <!-- 选中阶段：计数、裁剪提示、detail 与候选表 -->
                    <div v-if="activeStage" data-testid="evidence-stage-panel" class="space-y-2 min-w-0">
                      <div class="flex flex-wrap items-center gap-x-2 gap-y-1">
                        <h3 class="text-sm font-semibold text-content">{{ activeStage.nameLabel }}</h3>
                        <code class="font-mono text-xs text-content-muted">{{ activeStage.nameCode }}</code>
                        <code v-if="activeStage.stageKey !== activeStage.nameCode" class="font-mono text-xs text-content-muted">{{ activeStage.stageKey }}</code>
                        <AppStatusBadge :status="activeStage.status" />
                        <span class="text-xs text-content-muted font-mono">耗时 {{ activeStage.latencyText }}</span>
                        <span v-if="activeStage.reason" class="text-xs text-content-muted">
                          原因：{{ activeStage.reason.label }}
                          <code v-if="activeStage.reason.code !== activeStage.reason.label" class="font-mono">{{ activeStage.reason.code }}</code>
                        </span>
                      </div>
                      <p class="text-xs text-content-secondary" data-testid="stage-counts">
                        候选数 {{ activeStage.candidateCountText }} · 返回数 {{ activeStage.returnedCountText }} · 省略数 {{ activeStage.omittedCountText }}
                      </p>
                      <div
                        v-if="activeStage.trimNotice"
                        data-testid="stage-trim-notice"
                        class="rounded-control border border-warning-content/30 bg-warning-soft px-3 py-2 text-xs text-warning-content flex items-start gap-2"
                      >
                        <TriangleAlert class="w-4 h-4 mt-0.5 flex-shrink-0" aria-hidden="true" />
                        <span class="break-words">{{ activeStage.trimNotice }}</span>
                      </div>
                      <dl
                        v-if="activeStage.detail.length"
                        data-testid="stage-detail"
                        class="rounded-control border border-line bg-surface-muted px-3 py-2 flex flex-wrap gap-x-4 gap-y-1 text-xs"
                      >
                        <div v-for="entry in activeStage.detail" :key="entry.key" class="inline-flex gap-1 break-all">
                          <dt class="font-mono text-content-muted">{{ entry.key }}</dt>
                          <dd class="font-mono text-content">={{ entry.value }}</dd>
                        </div>
                      </dl>

                      <div
                        v-if="activeStage.candidates.length"
                        class="rounded-control border border-line overflow-hidden min-w-0"
                      >
                        <p class="px-3 py-2 text-[11px] text-content-muted border-b border-line">
                          去向列为检索阶段候选去向（如「重排窗口外淘汰」），与证据裁剪无关；按阶段记录的 rank 逐行展示，不跨分数类型混合排序，相同文档不同版本/切片不合并。
                        </p>
                        <div class="overflow-x-auto" data-testid="evidence-candidate-scroll">
                          <table
                            class="min-w-[560px] w-full text-left text-xs"
                            data-testid="evidence-candidate-table"
                            :data-stage-name="activeStage.nameCode"
                          >
                            <thead class="bg-surface-muted text-content-muted">
                              <tr>
                                <th scope="col" class="px-2 py-2 font-medium whitespace-nowrap">名次</th>
                                <th scope="col" class="px-2 py-2 font-medium">候选身份（简短）</th>
                                <th scope="col" class="px-2 py-2 font-medium">分数类型</th>
                                <th scope="col" class="px-2 py-2 font-medium whitespace-nowrap">分数</th>
                                <th scope="col" class="px-2 py-2 font-medium">去向</th>
                                <th scope="col" class="px-2 py-2 font-medium whitespace-nowrap">技术字段</th>
                              </tr>
                            </thead>
                            <tbody>
                              <template v-for="candidate in activeStage.candidates" :key="candidate.key">
                                <tr
                                  class="border-t border-line align-top"
                                  data-testid="evidence-candidate-row"
                                  :data-candidate-id="candidate.candidateId"
                                  :data-rank="candidate.rank"
                                >
                                  <td class="px-2 py-2 font-mono align-top whitespace-nowrap" data-testid="candidate-rank">{{ candidate.rank }}</td>
                                  <td class="px-2 py-2 align-top min-w-[120px] max-w-[200px]">
                                    <p class="font-mono break-all text-content" data-testid="candidate-short-identity">{{ candidate.shortIdentity }}</p>
                                  </td>
                                  <td class="px-2 py-2 align-top" data-testid="candidate-score-type">
                                    <span :class="candidate.scoreType.known ? 'whitespace-nowrap' : 'break-all'">{{ candidate.scoreType.label }}</span>
                                  </td>
                                  <td
                                    class="px-2 py-2 font-mono align-top whitespace-nowrap"
                                    data-testid="candidate-score"
                                    :data-score-state="candidate.scoreKind"
                                  >
                                    {{ candidate.scoreText }}
                                  </td>
                                  <td class="px-2 py-2 align-top" data-testid="candidate-disposition">
                                    <template v-if="candidate.disposition">
                                      <span>{{ candidate.disposition.label }}</span>
                                      <span v-if="!candidate.disposition.known" class="block text-[11px] text-content-muted">未知去向（保留原码）</span>
                                    </template>
                                    <span v-else class="text-content-muted">{{ NOT_RECORDED }}</span>
                                  </td>
                                  <td class="px-2 py-2 align-top whitespace-nowrap">
                                    <button
                                      type="button"
                                      class="inline-flex items-center rounded-control border border-line-control bg-surface px-2 py-1 text-[11px] font-medium text-content-secondary hover:bg-surface-hover transition-colors duration-[var(--motion-fast)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary-500"
                                      data-testid="candidate-toggle"
                                      :aria-expanded="isCandidateExpanded(candidate.key)"
                                      :aria-label="`${isCandidateExpanded(candidate.key) ? '收起' : '展开'}候选技术字段：${candidate.shortIdentity}`"
                                      @click="toggleCandidateDetails(candidate.key)"
                                    >
                                      {{ isCandidateExpanded(candidate.key) ? '收起' : '展开' }}
                                    </button>
                                  </td>
                                </tr>
                                <tr
                                  v-if="isCandidateExpanded(candidate.key)"
                                  class="border-t border-line-subtle bg-surface-muted/60"
                                  data-testid="candidate-details"
                                  :data-candidate-key="candidate.key"
                                >
                                  <td colspan="6" class="px-3 py-2">
                                    <dl class="grid grid-cols-1 sm:grid-cols-2 gap-x-4 gap-y-1 text-[11px]">
                                      <div class="break-all">
                                        <dt class="text-content-muted">完整候选 ID</dt>
                                        <dd class="font-mono text-content" data-testid="candidate-full-id">{{ candidate.candidateId }}</dd>
                                      </div>
                                      <div class="break-all">
                                        <dt class="text-content-muted">切片身份</dt>
                                        <dd class="font-mono text-content" data-testid="candidate-chunk-identity">{{ candidate.chunkIdentity }}</dd>
                                      </div>
                                      <div class="break-all">
                                        <dt class="text-content-muted">向量 ID</dt>
                                        <dd class="font-mono text-content" data-testid="candidate-vector-id">{{ candidate.vectorId }}</dd>
                                      </div>
                                      <div class="break-all">
                                        <dt class="text-content-muted">内容摘要 / 字符数 / 结构</dt>
                                        <dd class="font-mono text-content" data-testid="candidate-content-sha">
                                          {{ candidate.contentSha256Prefix }} · {{ candidate.contentChars }} 字符 · {{ candidate.structureKind }}
                                        </dd>
                                      </div>
                                      <div class="break-all">
                                        <dt class="text-content-muted">标题路径</dt>
                                        <dd class="text-content" data-testid="candidate-heading">{{ candidate.headingPath }}</dd>
                                      </div>
                                      <div class="break-all">
                                        <dt class="text-content-muted">分数类型 / 来源</dt>
                                        <dd class="text-content" data-testid="candidate-score-source">
                                          <code class="font-mono">{{ candidate.scoreType.code || NOT_RECORDED }}</code> · 来源：{{ candidate.scoreSource }}
                                        </dd>
                                      </div>
                                      <div class="break-all">
                                        <dt class="text-content-muted">去向原码</dt>
                                        <dd class="text-content" data-testid="candidate-disposition-code">
                                          <template v-if="candidate.disposition">
                                            {{ candidate.disposition.label }} · <code class="font-mono">{{ candidate.disposition.code }}</code>
                                          </template>
                                          <template v-else>{{ NOT_RECORDED }}</template>
                                        </dd>
                                      </div>
                                      <div class="break-all" data-testid="candidate-reason">
                                        <dt class="text-content-muted">原因</dt>
                                        <dd class="text-content">
                                          <template v-if="candidate.reason">
                                            <span>{{ candidate.reason.label }}</span>
                                            <code
                                              v-if="candidate.reason.code !== candidate.reason.label"
                                              class="block font-mono text-content-muted break-all"
                                            >
                                              {{ candidate.reason.code }}
                                            </code>
                                            <span v-if="!candidate.reason.known" class="block text-content-muted">未识别原因码（保留原码）</span>
                                          </template>
                                          <span v-else class="text-content-muted">{{ NOT_RECORDED }}</span>
                                        </dd>
                                      </div>
                                    </dl>
                                  </td>
                                </tr>
                              </template>
                            </tbody>
                          </table>
                        </div>
                      </div>
                      <p v-else class="text-xs text-content-muted" data-testid="evidence-no-candidates">
                        该阶段没有可展示的候选明细{{ activeStage.trimNotice ? '（证据裁剪见上方提示）' : '' }}。
                      </p>
                    </div>

                    <!-- 上下文与配置 -->
                    <div class="grid grid-cols-1 xl:grid-cols-2 gap-3 min-w-0">
                      <div
                        data-testid="evidence-context"
                        class="rounded-card border border-line bg-surface p-3 space-y-2 min-w-0"
                      >
                        <h3 class="text-sm font-semibold text-content">上下文</h3>
                        <template v-if="displayContexts.length">
                          <div v-for="item in displayContexts" :key="item.key" class="space-y-1 text-xs" :data-context-scope="item.key">
                            <p class="font-medium text-content-secondary">{{ item.title }}</p>
                            <div class="flex flex-wrap gap-x-3 gap-y-1 text-content-muted">
                              <span>
                                状态：<span class="text-content">{{ item.context.statusLabel }}</span>
                                <code class="font-mono">{{ item.context.statusCode }}</code>
                              </span>
                              <span>数量：<span class="text-content font-mono">{{ item.context.countText }}</span></span>
                              <span v-if="item.context.reason">
                                原因：<span class="text-content">{{ item.context.reason.label }}</span>
                                <code v-if="item.context.reason.code !== item.context.reason.label" class="font-mono">{{ item.context.reason.code }}</code>
                              </span>
                            </div>
                            <div class="text-content-muted space-y-1">
                              <p>
                                候选键：共 {{ item.context.candidateKeyTotal }} 个
                                <span v-if="item.context.candidateKeysTruncated">（仅展示前 {{ item.context.candidateKeys.length }} 个）</span>
                              </p>
                              <div v-if="item.context.candidateKeys.length" class="flex flex-wrap gap-1">
                                <code
                                  v-for="key in item.context.candidateKeys"
                                  :key="key"
                                  class="rounded bg-surface-subtle px-1.5 py-0.5 font-mono text-[11px] break-all"
                                >
                                  {{ key }}
                                </code>
                              </div>
                              <p v-else>未记录候选键</p>
                            </div>
                          </div>
                        </template>
                        <p v-else class="text-xs text-content-muted">未记录上下文信息。</p>
                      </div>

                      <details data-testid="evidence-config" class="rounded-card border border-line bg-surface p-3 min-w-0">
                        <summary class="cursor-pointer text-sm font-semibold text-content">
                          配置快照（{{ evidenceView.config.length }} 项，缺失标「未记录」）
                        </summary>
                        <dl class="mt-2 grid grid-cols-1 sm:grid-cols-2 gap-x-4 gap-y-1 text-xs">
                          <div v-for="entry in evidenceView.config" :key="entry.key" class="flex flex-wrap gap-x-2 break-all">
                            <dt class="font-mono text-content-muted">{{ entry.key }}</dt>
                            <dd class="font-mono" :class="entry.missing ? 'text-content-subtle' : 'text-content'">{{ entry.value }}</dd>
                          </div>
                        </dl>
                      </details>
                    </div>

                    <div
                      data-testid="evidence-answer-ref"
                      class="rounded-control border border-line bg-surface-muted px-3 py-2 text-xs text-content-secondary space-y-1"
                    >
                      <h3 class="text-sm font-semibold text-content">回答引用（answer_ref）</h3>
                      <template v-if="evidenceView.answerRef?.present">
                        <div class="flex flex-wrap gap-x-3 gap-y-1 text-content-muted">
                          <span>字段：<code class="font-mono text-content">{{ evidenceView.answerRef.field }}</code></span>
                          <span>字符数：<span class="font-mono text-content">{{ evidenceView.answerRef.charsText }}</span></span>
                          <span>摘要前缀：<code class="font-mono text-content break-all">{{ evidenceView.answerRef.sha256Prefix }}</code></span>
                          <span>完成状态：<span class="text-content">{{ evidenceView.answerRef.completed }}</span></span>
                          <span v-if="evidenceView.answerRef.reason">
                            原因：<span class="text-content">{{ evidenceView.answerRef.reason.label }}</span>
                            <code v-if="evidenceView.answerRef.reason.code !== evidenceView.answerRef.reason.label" class="font-mono">{{ evidenceView.answerRef.reason.code }}</code>
                          </span>
                        </div>
                      </template>
                      <p v-else class="text-content-muted">未记录回答引用（answer_ref）。</p>
                    </div>

                    <ul
                      v-if="evidenceView.issues.length"
                      data-testid="evidence-issues"
                      class="rounded-control border border-line bg-surface-muted px-3 py-2 text-xs text-content-muted list-disc pl-6 space-y-0.5"
                    >
                      <li v-for="(issue, idx) in evidenceView.issues" :key="`${issue.code}-${idx}`" class="break-words">
                        <code class="font-mono">{{ issue.code }}</code>：{{ issue.message }}
                      </li>
                    </ul>
                  </template>
                </section>

                <!-- 基础检索命中与工具调用（保留既有基础信息，仅展示摘要，不含正文） -->
                <section
                  v-if="activeDetail.kb_results?.length || activeDetail.tool_calls?.length"
                  data-testid="trace-basic-summary"
                  class="rounded-card border border-line bg-surface p-4 space-y-3"
                >
                  <div v-if="activeDetail.kb_results?.length">
                    <h2 class="text-sm font-semibold text-content mb-2">
                      知识库检索命中（{{ activeDetail.kb_results.length }} 条）
                    </h2>
                    <div class="space-y-1.5">
                      <div
                        v-for="(hit, idx) in activeDetail.kb_results.slice(0, 5)"
                        :key="idx"
                        class="text-xs text-content-tertiary bg-surface-muted rounded-control p-2 line-clamp-2 break-words"
                      >
                        {{ hit.page_content || hit.content || '（无正文预览）' }}
                      </div>
                    </div>
                  </div>
                  <div v-if="activeDetail.tool_calls?.length">
                    <h2 class="text-sm font-semibold text-content mb-2">
                      工具调用（{{ activeDetail.tool_calls.length }} 次）
                    </h2>
                    <div class="space-y-1.5">
                      <div
                        v-for="(tool, idx) in activeDetail.tool_calls"
                        :key="idx"
                        class="text-xs text-content-tertiary bg-surface-muted rounded-control p-2 break-words"
                      >
                        {{ tool.tool_name || tool.name || '未命名工具' }}
                      </div>
                    </div>
                  </div>
                </section>
              </template>

              <div v-else data-testid="trace-detail-loading">
                <AppStateView state="loading" title="正在加载链路详情" :skeleton-rows="4" padding="md" />
              </div>
            </div>
          </section>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 链路追踪页面（VIS-7A：请求证据与阶段导航）。
 *
 * - 列表保留会话/日期过滤、分页、降级/证据标识；桌面宽容器（≥1040px）列表与详情分栏，
 *   窄屏（手机/平板）列表 → 详情全主内容区并支持返回恢复筛选、滚动与焦点；
 * - 详情仅消费 GET /api/traces/{trace_id}：基础追踪/耗时时间线始终可用，请求级检索证据按
 *   v1（请求级）与 v2（按 retrieval_id 分开调用）展示观测事实；不调用诊断接口、不做根因归因；
 * - 深链 /traces?trace_id=... 直达；切换请求校验 detail.id 与所选 id 一致，加载中/失败/越权/
 *   身份不一致时不保留上一个请求的详情或证据数据；切换时清空已选调用/阶段。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Activity, ArrowLeft, Info, RotateCcw, Search, ShieldCheck, TriangleAlert } from '@lucide/vue'
import PageHeader from '@/components/layout/PageHeader.vue'
import TraceDiagnosisPanel from '@/components/diagnosis/TraceDiagnosisPanel.vue'
import { AppBadge, AppButton, AppStateView, AppStatusBadge } from '@/components/ui'
import { STAGE_LABELS, useTraceDetail, useTraces, type TraceDetail, type TraceSummary } from '@/queries/trace'
import { formatDate } from '@/utils/format'
import {
  NOT_RECORDED,
  OBSERVATION_DISCLAIMER,
  convertRetrievalEvidence,
  formatDetailEntries,
  type EvidenceCallView,
  type EvidenceContextView,
  type EvidenceStageView
} from '@/utils/traceEvidence'

/** 以主内容容器实际宽度判断是否分栏（约 1040px）。 */
const SPLIT_MIN_WIDTH = 1040
/** 列表容器实际宽度低于该值时使用摘要行，避免分栏左侧 320–380px 被多列表格挤压。 */
const LIST_TABLE_MIN_WIDTH = 900

const route = useRoute()
const router = useRouter()

const pageRef = ref<HTMLElement | null>(null)
const scrollRef = ref<HTMLElement | null>(null)
const listPanelRef = ref<HTMLElement | null>(null)
const detailPanelRef = ref<HTMLElement | null>(null)

const contentWidth = ref(0)
const listPanelWidth = ref(0)
let resizeObserver: ResizeObserver | null = null

function measureContentWidth(): void {
  const width = pageRef.value?.getBoundingClientRect().width ?? 0
  contentWidth.value = width
  listPanelWidth.value = listPanelRef.value?.getBoundingClientRect().width ?? width
}

const wideLayout = computed(() => contentWidth.value >= SPLIT_MIN_WIDTH)
/** 列表按自身容器宽度而非视口断点切换摘要/表格（桌面分栏左侧、平板/手机均用摘要行）。 */
const compactList = computed(() => listPanelWidth.value < LIST_TABLE_MIN_WIDTH)

// ---------------- 列表与过滤 ----------------
const sessionIdFilter = ref(typeof route.query.session_id === 'string' ? route.query.session_id : '')
const dateRange = ref<[string, string] | null>(null)
const appliedSessionId = ref(sessionIdFilter.value)
const appliedDateRange = ref<[string, string] | null>(null)
const currentPage = ref(1)
const pageSize = 20

const listParams = computed(() => ({
  session_id: appliedSessionId.value || undefined,
  start: appliedDateRange.value?.[0],
  end: appliedDateRange.value?.[1],
  limit: pageSize,
  offset: (currentPage.value - 1) * pageSize
}))

const {
  data: tracesData,
  isLoading: listLoading,
  isError: listError,
  refetch: refetchList
} = useTraces(listParams)

const traceItems = computed<TraceSummary[]>(() => tracesData.value?.items ?? [])

function applyFilters(): void {
  appliedSessionId.value = sessionIdFilter.value.trim()
  appliedDateRange.value = dateRange.value
  currentPage.value = 1
}

function resetFilters(): void {
  sessionIdFilter.value = ''
  dateRange.value = null
  applyFilters()
}

// ---------------- 详情与深链 ----------------
function readTraceIdFromQuery(): string | null {
  const raw = route.query.trace_id
  if (typeof raw !== 'string') return null
  const trimmed = raw.trim()
  return trimmed || null
}

const selectedTraceId = ref<string | null>(readTraceIdFromQuery())

const {
  data: detailData,
  isFetching: detailFetching,
  error: detailError,
  refetch: refetchDetail
} = useTraceDetail(selectedTraceId)

const activeDetail = computed<TraceDetail | null>(() => {
  const data = detailData.value
  const id = selectedTraceId.value
  if (!data || !id) return null
  return data.id === id ? data : null
})

const identityMismatch = computed(() => {
  const data = detailData.value
  const id = selectedTraceId.value
  return Boolean(data && id && data.id !== id && !detailFetching.value && !detailError.value)
})

type DetailState = 'idle' | 'loading' | 'error' | 'mismatch' | 'ready'
const detailState = computed<DetailState>(() => {
  if (!selectedTraceId.value) return 'idle'
  if (detailError.value) return 'error'
  if (activeDetail.value) return 'ready'
  if (identityMismatch.value) return 'mismatch'
  return 'loading'
})

function readErrorStatus(error: unknown): number | null {
  if (!error || typeof error !== 'object') return null
  const response = (error as { response?: { status?: unknown } }).response
  if (response && typeof response.status === 'number') return response.status
  const status = (error as { status?: unknown }).status
  return typeof status === 'number' ? status : null
}

const detailErrorInfo = computed(() => {
  const status = readErrorStatus(detailError.value)
  if (status === 403) {
    return {
      status,
      title: '无权限查看该链路',
      description: '当前账号无权访问该链路记录；已清空该请求的详情与证据数据，请返回列表选择其他记录。'
    }
  }
  if (status === 404) {
    return {
      status,
      title: '链路记录不存在',
      description: '该链路记录不存在、已被清理或无权访问；已清空该请求的详情与证据数据，请返回列表重试。'
    }
  }
  return {
    status,
    title: '链路详情加载失败',
    description: status ? `请求失败（HTTP ${status}），请重试或返回列表。` : '网络或服务异常，请重试或返回列表。'
  }
})

function retryDetail(): void {
  void refetchDetail()
}

// ---------------- 证据视图模型与选择状态 ----------------
const selectedCallKey = ref<string | null>(null)
const selectedStageKey = ref<string | null>(null)
const expandedCandidateKeys = ref<string[]>([])

function isCandidateExpanded(key: string): boolean {
  return expandedCandidateKeys.value.includes(key)
}

function toggleCandidateDetails(key: string): void {
  expandedCandidateKeys.value = isCandidateExpanded(key)
    ? expandedCandidateKeys.value.filter((item) => item !== key)
    : [...expandedCandidateKeys.value, key]
}

const evidenceView = computed(() => convertRetrievalEvidence(activeDetail.value?.retrieval_evidence))

const effectiveCallKey = computed<string | null>(() => {
  const calls = evidenceView.value.calls
  if (!calls.length) return null
  const selected = selectedCallKey.value
  if (selected && calls.some((call) => call.key === selected)) return selected
  return calls[0]?.key ?? null
})

const activeCall = computed<EvidenceCallView | null>(() => {
  const key = effectiveCallKey.value
  return evidenceView.value.calls.find((call) => call.key === key) ?? null
})

const defaultStageKey = computed<string | null>(() => {
  const stages = activeCall.value?.stages ?? []
  if (!stages.length) return null
  const withCandidates = stages.find((stage) => stage.candidates.length > 0)
  return (withCandidates ?? stages[0])?.key ?? null
})

const effectiveStageKey = computed<string | null>(() => {
  const stages = activeCall.value?.stages ?? []
  if (!stages.length) return null
  const selected = selectedStageKey.value
  if (selected && stages.some((stage) => stage.key === selected)) return selected
  return defaultStageKey.value
})

const activeStage = computed<EvidenceStageView | null>(() => {
  const key = effectiveStageKey.value
  return activeCall.value?.stages.find((stage) => stage.key === key) ?? null
})

function selectCall(call: EvidenceCallView): void {
  if (effectiveCallKey.value === call.key) return
  selectedCallKey.value = call.key
  // 切换调用时重置阶段选择（回到新调用默认阶段）与技术字段展开状态
  selectedStageKey.value = null
  expandedCandidateKeys.value = []
}

function selectStage(stage: EvidenceStageView): void {
  selectedStageKey.value = stage.key
  expandedCandidateKeys.value = []
}

const diagnosisCalls = computed<EvidenceCallView[]>(() => {
  const view = evidenceView.value
  return view.kind === 'v1' || view.kind === 'v2' ? view.calls : []
})

const diagnosisHasEvidence = computed<boolean>(() => {
  const kind = evidenceView.value.kind
  return kind === 'v1' || kind === 'v2'
})

/** 点击诊断阶段卡片：选中对应调用/阶段并滚动到检索证据区（不改变诊断结论）。 */
function focusDiagnosisStage(payload: {
  retrievalId?: string | null
  callId?: string | null
  stageKey: string
}): void {
  const view = evidenceView.value
  if (view.kind !== 'v1' && view.kind !== 'v2') return
  const calls = view.calls
  let call =
    calls.find(
      (item) =>
        (payload.retrievalId && item.retrievalId === payload.retrievalId) ||
        (payload.callId && item.callId === payload.callId)
    ) ??
    activeCall.value ??
    null
  if (!call || !call.stages.some((stage) => stage.stageKey === payload.stageKey)) {
    call = calls.find((item) => item.stages.some((stage) => stage.stageKey === payload.stageKey)) ?? call
  }
  if (!call) return
  if (effectiveCallKey.value !== call.key) selectCall(call)
  const stage = call.stages.find((item) => item.stageKey === payload.stageKey)
  if (stage) selectStage(stage)
  void nextTick(() => {
    const section = scrollRef.value?.querySelector<HTMLElement>('[data-testid="trace-evidence-section"]')
    section?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  })
}

watch(
  () => [effectiveCallKey.value, effectiveStageKey.value],
  () => {
    expandedCandidateKeys.value = []
  }
)

function sameContext(a: EvidenceContextView, b: EvidenceContextView): boolean {
  return (
    a.statusCode === b.statusCode &&
    a.countText === b.countText &&
    (a.reason?.code ?? '') === (b.reason?.code ?? '') &&
    a.candidateKeyTotal === b.candidateKeyTotal &&
    a.candidateKeys.join('|') === b.candidateKeys.join('|')
  )
}

const displayContexts = computed<Array<{ key: string; title: string; context: EvidenceContextView }>>(() => {
  const view = evidenceView.value
  if (view.kind === 'v1') {
    const context = view.context ?? activeCall.value?.context
    return context ? [{ key: 'request', title: '请求级上下文', context }] : []
  }
  const items: Array<{ key: string; title: string; context: EvidenceContextView }> = []
  const callContext = activeCall.value?.context ?? null
  const topContext = view.context
  if (callContext && topContext && sameContext(callContext, topContext)) {
    items.push({ key: 'call', title: '所选调用上下文（与顶层 context 一致）', context: callContext })
    return items
  }
  if (callContext) items.push({ key: 'call', title: '所选调用上下文', context: callContext })
  if (topContext) items.push({ key: 'top', title: '顶层上下文（兼容旧消费方）', context: topContext })
  return items
})

// 基础耗时时间线（detail 转可读 key=value，不裸出 JSON）
const baseTimeline = computed(() =>
  (activeDetail.value?.stages ?? []).map((stage, index) => ({
    key: `${stage.name}-${index}`,
    name: stage.name,
    label: STAGE_LABELS[stage.name] || stage.name,
    status: stage.status,
    latencyText: formatLatency(stage.latency_ms),
    detailEntries: formatDetailEntries(stage.detail)
  }))
)

function formatLatency(ms?: number | null): string {
  if (ms == null) return '未记录'
  return ms >= 1000 ? `${(ms / 1000).toFixed(2)}s` : `${ms}ms`
}

// ---------------- 深链同步、返回与焦点恢复 ----------------
const lastListScrollTop = ref(0)
const lastOpenedTraceId = ref<string | null>(null)

function syncTraceQuery(traceId: string | null): void {
  if (readTraceIdFromQuery() === traceId) return
  const query: Record<string, string> = {}
  for (const [key, value] of Object.entries(route.query)) {
    if (key === 'trace_id' || typeof value !== 'string') continue
    query[key] = value
  }
  if (traceId) query.trace_id = traceId
  void router.replace({ path: '/traces', query })
}

function focusDetailPanel(): void {
  detailPanelRef.value?.focus({ preventScroll: true })
}

function visibleListButton(selector: string): HTMLButtonElement | null {
  const panel = listPanelRef.value
  if (!panel) return null
  const candidates = Array.from(panel.querySelectorAll<HTMLButtonElement>(selector))
  return candidates.find((el) => el.getClientRects().length > 0) ?? candidates[0] ?? null
}

function focusListRow(traceId: string): void {
  const escaped = typeof CSS !== 'undefined' && typeof CSS.escape === 'function' ? CSS.escape(traceId) : traceId
  visibleListButton(`button[data-trace-id="${escaped}"]`)?.focus({ preventScroll: true })
}

function focusFirstListRow(): void {
  visibleListButton('button[data-trace-id]')?.focus({ preventScroll: true })
}

function openDetail(row: TraceSummary): void {
  openTraceById(row.id, true)
}

function openTraceById(traceId: string, fromList: boolean): void {
  const trimmed = traceId.trim()
  if (!trimmed) return
  if (selectedTraceId.value === trimmed) return
  lastListScrollTop.value = scrollRef.value?.scrollTop ?? 0
  lastOpenedTraceId.value = trimmed
  selectedTraceId.value = trimmed
  selectedCallKey.value = null
  selectedStageKey.value = null
  syncTraceQuery(trimmed)
  void nextTick().then(() => {
    if (!wideLayout.value) {
      if (scrollRef.value) scrollRef.value.scrollTop = 0
      focusDetailPanel()
    } else if (fromList && scrollRef.value) {
      // 宽容器分栏：回到顶部让详情列起始内容可见
      scrollRef.value.scrollTop = 0
    }
  })
}

function closeDetail(): void {
  const triggerId = lastOpenedTraceId.value
  selectedTraceId.value = null
  selectedCallKey.value = null
  selectedStageKey.value = null
  syncTraceQuery(null)
  void nextTick()
    .then(() => nextTick())
    .then(() => {
      if (scrollRef.value) scrollRef.value.scrollTop = lastListScrollTop.value
      if (triggerId) focusListRow(triggerId)
      else focusFirstListRow()
    })
}

// 切换请求时清空已选调用/阶段、高亮与技术字段展开
watch(selectedTraceId, () => {
  selectedCallKey.value = null
  selectedStageKey.value = null
  expandedCandidateKeys.value = []
})

// 详情数据换 id（含缓存命中/重试成功）时同样重置选择
watch(
  () => activeDetail.value?.id,
  () => {
    selectedCallKey.value = null
    selectedStageKey.value = null
    expandedCandidateKeys.value = []
  }
)

// 外部路由变化（同页 query 变更）同步详情；自身 replace 值相同则忽略
watch(
  () => route.query.trace_id,
  (value) => {
    const next = typeof value === 'string' && value.trim() ? value.trim() : null
    if (next === selectedTraceId.value) return
    selectedTraceId.value = next
    selectedCallKey.value = null
    selectedStageKey.value = null
    expandedCandidateKeys.value = []
    if (next) {
      lastOpenedTraceId.value = next
      if (!wideLayout.value) {
        void nextTick().then(() => {
          if (scrollRef.value) scrollRef.value.scrollTop = 0
          focusDetailPanel()
        })
      }
    }
  }
)

onMounted(() => {
  measureContentWidth()
  if (typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver(() => measureContentWidth())
    if (pageRef.value) resizeObserver.observe(pageRef.value)
    if (listPanelRef.value) resizeObserver.observe(listPanelRef.value)
  }
  window.addEventListener('resize', measureContentWidth)
})

onBeforeUnmount(() => {
  resizeObserver?.disconnect()
  resizeObserver = null
  window.removeEventListener('resize', measureContentWidth)
})
</script>
