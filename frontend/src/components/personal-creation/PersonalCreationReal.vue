<template>
  <div class="flex h-full min-h-0 flex-col overflow-hidden bg-page" data-testid="creation-real-view">
    <div
      class="creation-real-header shrink-0 border-b border-line-subtle bg-surface/80 px-2 pb-1 pt-1.5 sm:px-6 sm:pb-2 sm:pt-3"
      data-testid="creation-real-header"
      data-mobile-compact="true"
    >
      <div class="mx-auto max-w-[1440px]">
        <PageHeader
          class="creation-real-page-header"
          title="智能创作 · 正式创作"
          context="我的作品 → 选材快照 → 提纲持久化 → 版本恢复/定稿 → 来源与导出"
        >
          <template #actions>
            <RouterLink
              to="/personal/creation"
              class="inline-flex min-h-9 items-center rounded-xl border border-line px-2.5 text-xs text-content-secondary hover:bg-surface-hover sm:min-h-11 sm:px-3 sm:text-sm"
              data-testid="creation-real-back-demo"
            >
              <span class="sm:hidden">返回演示</span>
              <span class="hidden sm:inline">返回合成演示</span>
            </RouterLink>
            <button
              v-if="envApproved"
              type="button"
              data-testid="creation-real-reset"
              class="inline-flex min-h-9 items-center rounded-xl border border-line px-2.5 text-xs text-content-secondary hover:bg-surface-hover sm:min-h-11 sm:px-3 sm:text-sm"
              @click="requestResetWriting"
            >
              <span class="sm:hidden">新建</span>
              <span class="hidden sm:inline">新建写作</span>
            </button>
          </template>
        </PageHeader>

        <div
          class="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 rounded-xl border border-line bg-surface-muted px-2 py-1 text-xs text-content-secondary sm:mt-2 sm:px-3 sm:py-1.5"
          data-testid="creation-real-banner"
        >
          <span class="shrink-0 rounded-full bg-info-soft px-2 py-0.5 font-semibold text-primary-600" data-testid="creation-real-mode-label">
            正式创作
          </span>
          <span v-if="detail" class="min-w-0 max-w-[44vw] truncate font-medium text-content sm:max-w-none sm:shrink-0 sm:break-all" data-testid="creation-real-writing-id" :title="`当前作品：${detail.writing.title || detail.writing.id.slice(0, 8)} · v${detail.current_version}`">
            当前作品：{{ detail.writing.title || detail.writing.id.slice(0, 8) }} · v{{ detail.current_version }}
          </span>
          <span class="hidden min-w-0 flex-1 truncate text-content-muted sm:block">{{ envNoticeText }}</span>
          <details class="relative shrink-0" data-testid="creation-real-tech-details">
            <summary class="cursor-pointer select-none rounded-lg border border-line bg-surface px-2 py-1 text-content-secondary hover:bg-surface-hover">
              详情 / 技术信息
            </summary>
            <div class="absolute right-0 z-30 mt-1 w-[min(580px,92vw)] rounded-xl border border-line bg-surface p-3 text-xs leading-5 text-content-secondary shadow-xl">
              <p data-testid="creation-real-env-notice">{{ envNoticeText }}</p>
              <p v-if="envInfo" class="mt-1 break-all" data-testid="creation-real-env-label">
                服务端环境：{{ envLabelText }}
                <template v-if="envInfo.databaseIsolation"> · 隔离模式 {{ envInfo.databaseIsolation }}（服务端声明）</template>
              </p>
              <p class="mt-1 text-content-muted">
                入口模式：?mode=real（真实 API）；保存请求使用 expected_version 乐观锁与 parent_version_id 编辑底稿 ID。
              </p>
              <p v-if="envInfo?.serverTime" class="mt-1 break-all text-content-muted">服务端时间：{{ envInfo.serverTime }}</p>
            </div>
          </details>
        </div>

        <div
          v-if="detail?.writing.warning"
          class="mt-1.5 rounded-xl border border-warning/30 bg-warning-soft px-3 py-1.5 text-xs text-warning-content"
          data-testid="creation-real-warning"
        >
          {{ detail.writing.warning }}
        </div>

        <!-- R19：切号/退出后的中性作废提示（不含任何旧账号作品正文） -->
        <div
          v-if="scopeTransitionNotice"
          class="mt-1.5 flex items-start gap-2 rounded-xl border border-warning/30 bg-warning-soft px-3 py-1.5 text-xs text-warning-content"
          role="alert"
          data-testid="creation-real-scope-notice"
        >
          <span class="min-w-0 flex-1">{{ scopeTransitionNotice }}</span>
          <button
            type="button"
            class="shrink-0 rounded-lg border border-warning/40 px-2 py-0.5 font-semibold"
            data-testid="creation-real-scope-notice-dismiss"
            @click="scopeTransitionNotice = ''"
          >
            知道了
          </button>
        </div>

        <!-- R19：采纳竞态作废/刷新失败的可重试提示；文案不含旧稿正文，所有步骤可见 -->
        <div
          v-if="adoptionNotice"
          class="mt-1.5 rounded-xl border border-warning/30 bg-warning-soft px-3 py-1.5 text-xs text-warning-content"
          role="alert"
          data-testid="creation-real-gen-adopt-notice"
          :data-retryable="adoptionRetryable ? 'true' : 'false'"
        >
          {{ adoptionNotice }}
        </div>

        <div
          v-if="envApproved"
          class="creation-real-steps mt-1.5 flex flex-nowrap items-center gap-1.5 sm:mt-2 sm:flex-wrap"
          data-testid="creation-real-steps"
          data-mobile-steps="compact"
        >
          <button
            v-for="step in steps"
            :key="step.key"
            type="button"
            :data-testid="`creation-real-step-${step.key}`"
            :disabled="!isStepAvailable(step.key)"
            class="inline-flex min-h-9 shrink-0 items-center whitespace-nowrap rounded-full border px-2.5 text-xs font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-45 sm:min-h-10 sm:px-3"
            :class="currentStep === step.key ? 'border-primary-500/40 bg-info-soft text-primary-600' : 'border-line bg-surface text-content-muted hover:bg-surface-hover'"
            @click="requestStep(step.key)"
          >
            <span class="sm:hidden">{{ step.shortLabel }}</span>
            <span class="hidden sm:inline">{{ step.label }}</span>
          </button>
        </div>
      </div>
    </div>

    <div class="flex-1 min-h-0 overflow-hidden">
      <!-- 环境未核准：禁用真实创作测试入口 -->
      <section
        v-if="!envLoading && !envApproved"
        class="mx-auto flex h-full max-w-[720px] flex-col items-center justify-center gap-3 p-6 text-center"
        data-testid="creation-real-env-blocked"
      >
        <h2 class="text-lg font-semibold text-content-strong">真实创作测试入口未在当前服务环境核准</h2>
        <p class="text-sm leading-6 text-content-secondary">
          服务端未返回明确的真实创作准入配置，或当前为生产 / 未知环境。为避免误写真实数据，本入口已禁用；可返回合成演示继续体验内存版本。
        </p>
        <p class="rounded-xl border border-line bg-surface-muted px-3 py-2 text-xs text-content-muted" data-testid="creation-real-env-detail">
          当前环境标识：{{ envLabelText }}
        </p>
        <RouterLink
          to="/personal/creation"
          class="inline-flex min-h-11 items-center rounded-xl bg-primary-500 px-4 text-sm font-semibold text-white hover:bg-primary-600"
        >
          返回合成演示
        </RouterLink>
      </section>

      <!-- 环境配置加载中 -->
      <section
        v-else-if="envLoading"
        class="grid h-full place-items-center p-6 text-sm text-content-muted"
        data-testid="creation-real-env-loading"
      >
        正在确认当前服务环境…
      </section>

      <!-- 步骤 0：我的作品（首屏列表，不预载笔记详情） -->
      <section
        v-else-if="envApproved && currentStep === 'works'"
        class="mx-auto flex h-full max-w-[1180px] min-h-0 flex-col gap-3 p-2 sm:p-5"
        data-testid="creation-real-works-step"
      >
        <div class="flex flex-wrap items-center gap-2">
          <h2 class="text-base font-semibold text-content-strong">我的作品</h2>
          <span class="text-xs text-content-muted">按当前账号从服务端分页读取，可继续编辑草稿与定稿</span>
          <button
            type="button"
            data-testid="creation-real-new-writing"
            class="ml-auto inline-flex min-h-11 items-center rounded-xl bg-primary-500 px-4 text-sm font-semibold text-white hover:bg-primary-600"
            @click="requestResetWriting"
          >
            新建写作
          </button>
        </div>

        <div class="flex flex-wrap items-center gap-2">
          <input
            v-model="writingsQuery"
            type="search"
            placeholder="按标题搜索我的作品"
            class="min-h-11 min-w-[220px] flex-1 rounded-xl border border-line-control bg-surface px-3 text-sm text-content"
            data-testid="creation-real-writing-search"
            @input="scheduleWritingSearch"
            @keyup.enter="loadWritings(true)"
          />
          <select
            v-model="writingsStatus"
            class="min-h-11 rounded-xl border border-line-control bg-surface px-3 text-sm text-content"
            data-testid="creation-real-writing-status-filter"
            @change="loadWritings(true)"
          >
            <option value="">全部状态</option>
            <option value="draft">草稿</option>
            <option value="ready">定稿</option>
            <option value="archived">归档</option>
          </select>
          <select
            v-model="writingsHasFinal"
            class="min-h-11 rounded-xl border border-line-control bg-surface px-3 text-sm text-content"
            data-testid="creation-real-writing-final-filter"
            @change="loadWritings(true)"
          >
            <option value="">全部定稿情况</option>
            <option value="true">仅已定稿</option>
            <option value="false">仅草稿</option>
          </select>
          <select
            v-model="writingsSort"
            class="min-h-11 rounded-xl border border-line-control bg-surface px-3 text-sm text-content"
            data-testid="creation-real-writing-sort"
            @change="loadWritings(true)"
          >
            <option value="updated_desc">最近编辑</option>
            <option value="created_desc">最近创建</option>
            <option value="title_asc">标题 A→Z</option>
          </select>
        </div>

        <div v-if="writingsError" class="rounded-xl border border-danger/30 bg-danger-soft px-3 py-2 text-sm text-danger-content" role="alert" data-testid="creation-real-writings-error">
          {{ writingsError }}
        </div>
        <div v-if="writingsLoading" class="text-sm text-content-muted" data-testid="creation-real-writings-loading">作品列表加载中…</div>

        <div v-else class="min-h-0 flex-1 overflow-y-auto rounded-2xl border border-line bg-surface p-3 sm:p-5">
          <ul v-if="visibleWritings.length" class="grid gap-2" data-testid="creation-real-writing-list">
            <li
              v-for="writing in visibleWritings"
              :key="writing.id"
              :data-testid="`creation-real-writing-item-${writing.id}`"
              class="flex flex-wrap items-center gap-3 rounded-xl border border-line bg-paper p-3"
            >
              <div class="min-w-0 flex-1">
                <p class="truncate font-medium text-content">{{ writing.title || '未命名写作' }}</p>
                <p class="mt-0.5 text-xs text-content-muted">
                  <span data-testid="creation-real-writing-status">{{ writingStatusLabel(writing.status) }}</span>
                  · v{{ writing.current_version }}
                  <span v-if="writing.has_final && writing.latest_final_version != null" data-testid="creation-real-writing-final-badge">
                    · 定稿 v{{ writing.latest_final_version }}
                  </span>
                  <span v-else data-testid="creation-real-writing-draft-badge"> · 无定稿</span>
                  <span v-if="writing.latest_outline_version != null"> · 提纲 v{{ writing.latest_outline_version }}</span>
                  <span v-if="writing.has_confirmation"> · 提纲已确认</span>
                  <span v-if="writing.derived_cleanup_status === 'pending_decision'" class="text-warning-content"> · 来源待决定</span>
                  · {{ formatDate(writing.updated_at) }}
                </p>
              </div>
              <button
                type="button"
                :data-testid="`creation-real-writing-open-${writing.id}`"
                class="inline-flex min-h-11 items-center rounded-xl border border-line px-4 text-sm font-medium text-content hover:bg-surface-hover"
                @click="openWriting(writing.id)"
              >
                继续编辑
              </button>
            </li>
          </ul>
          <div v-else class="py-10 text-center text-sm text-content-muted" data-testid="creation-real-writings-empty">
            还没有作品。可先选择随笔素材创建第一篇写作。
            <button type="button" class="mt-3 block min-h-11 mx-auto rounded-xl border border-line px-4" @click="requestResetWriting">新建写作</button>
          </div>

          <div v-if="writingsHasMore" class="mt-3 text-center">
            <button
              type="button"
              data-testid="creation-real-writing-load-more"
              class="inline-flex min-h-11 items-center rounded-xl border border-line px-4 text-sm text-content hover:bg-surface-hover disabled:opacity-40"
              :disabled="writingsLoadingMore"
              @click="loadWritings(false)"
            >
              {{ writingsLoadingMore ? '加载中…' : '加载更多作品' }}
            </button>
          </div>
        </div>
      </section>

      <!-- 步骤 1：选材 + 预览 + 快照 + 创建写作（按需加载随笔摘要分页） -->
      <section
        v-else-if="envApproved && currentStep === 'materials'"
        class="mx-auto flex h-full max-w-[1180px] min-h-0 flex-col gap-2 p-2 sm:gap-3 sm:p-5"
        data-testid="creation-real-materials-step"
      >
        <div class="min-h-0 flex-1 overflow-y-auto rounded-2xl border border-line bg-surface p-3 sm:p-5">
          <div class="flex flex-wrap items-start justify-between gap-2">
            <div>
              <h2 class="text-base font-semibold text-content-strong">选择随笔并锁定素材快照</h2>
              <p class="mt-1 text-sm text-content-muted">
                随笔按摘要分页加载，勾选后可按需预览正文；先预览取得 selection_sha256，再凭指纹创建快照与写作。
              </p>
            </div>
            <span class="rounded-full border border-line bg-surface-muted px-2.5 py-1 text-xs text-content-muted" data-testid="creation-real-note-count">
              随笔 {{ notes.length }} 条
            </span>
          </div>

          <div v-if="notesLoading" class="mt-4 text-sm text-content-muted" data-testid="creation-real-notes-loading">加载随笔摘要中…</div>
          <div v-else class="mt-4 grid gap-2" data-testid="creation-real-note-list">
            <label
              v-for="note in notes"
              :key="note.id"
              :data-testid="`creation-real-note-${note.id}`"
              class="flex cursor-pointer items-start gap-3 rounded-xl border p-3 transition-colors"
              :class="selectedIds.includes(note.id) ? 'border-primary-500/40 bg-info-soft/50' : 'border-line bg-paper hover:bg-surface-hover'"
            >
              <input
                type="checkbox"
                class="mt-1 h-5 w-5 shrink-0"
                :checked="selectedIds.includes(note.id)"
                :disabled="!!snapshot"
                @change="toggleNote(note.id)"
              />
              <span class="min-w-0 flex-1">
                <span class="flex flex-wrap items-center gap-2">
                  <span class="font-medium text-content">{{ note.title || '未命名随笔' }}</span>
                  <span class="text-xs text-content-muted">v{{ note.current_version ?? note.version ?? 1 }}</span>
                  <button
                    type="button"
                    class="ml-auto inline-flex min-h-9 items-center rounded-lg border border-line px-2 text-xs text-content-secondary hover:bg-surface-hover"
                    :data-testid="`creation-real-note-preview-${note.id}`"
                    :disabled="!!notePreviewLoading[note.id]"
                    @click.prevent="previewNoteBody(note.id)"
                  >
                    {{ notePreviewLoading[note.id] ? '加载正文…' : noteBodies[note.id] != null ? '收起正文' : '预览正文' }}
                  </button>
                </span>
                <span
                  v-if="noteBodies[note.id] != null"
                  class="mt-1 block whitespace-pre-wrap rounded-lg bg-surface-muted p-2 text-sm leading-6 text-content-secondary"
                  :data-testid="`creation-real-note-body-${note.id}`"
                >{{ noteBodies[note.id] }}</span>
                <span v-else class="mt-1 block text-xs text-content-muted">摘要不含正文，可按需预览；选择不依赖正文预载。</span>
              </span>
            </label>
          </div>

          <div v-if="notesHasMore" class="mt-3 text-center">
            <button
              type="button"
              data-testid="creation-real-notes-load-more"
              class="inline-flex min-h-11 items-center rounded-xl border border-line px-4 text-sm text-content hover:bg-surface-hover disabled:opacity-40"
              :disabled="notesLoadingMore"
              @click="loadNotes(false)"
            >
              {{ notesLoadingMore ? '加载中…' : '加载更多随笔（含第 51 篇及更早）' }}
            </button>
          </div>

          <div v-if="preview" class="mt-4 rounded-xl border border-line bg-surface-muted p-3 text-sm" data-testid="creation-real-preview">
            <div class="flex flex-wrap items-center gap-2">
              <span class="font-medium text-content">预览：{{ preview.item_count }} 条</span>
              <code class="max-w-full truncate rounded bg-surface px-2 py-0.5 text-xs" data-testid="creation-real-preview-sha">{{ preview.selection_sha256 }}</code>
            </div>
          </div>

          <div v-if="snapshot" class="mt-4 rounded-xl border border-success/30 bg-success-soft p-3 text-sm text-success-content" data-testid="creation-real-snapshot-locked">
            <p class="font-semibold">快照已锁定并持久化</p>
            <details class="mt-1 text-xs text-content-muted" data-testid="creation-real-snapshot-tech">
              <summary class="cursor-pointer select-none">技术详情（snapshot_id / 哈希）</summary>
              <p class="mt-1 break-all">snapshot_id：{{ snapshot.id }}</p>
              <p class="break-all">snapshot_sha256：{{ snapshot.snapshot_sha256 }}</p>
            </details>
          </div>

          <div v-if="errorMessage" class="mt-3 rounded-xl border border-danger/30 bg-danger-soft px-3 py-2 text-sm text-danger-content" role="alert" data-testid="creation-real-error">
            {{ errorMessage }}
          </div>
        </div>

        <div class="shrink-0 rounded-2xl border border-line bg-surface p-3 sm:flex sm:items-center sm:gap-3">
          <p class="text-xs leading-5 text-content-muted">预览指纹变化会被服务端拒绝（409 selection_changed）。</p>
          <div class="mt-2 flex gap-2 sm:ml-auto sm:mt-0">
            <button type="button" data-testid="creation-real-preview-button" class="inline-flex min-h-11 items-center rounded-xl border border-line px-4 text-sm font-medium text-content hover:bg-surface-hover disabled:opacity-40" :disabled="busy || !selectedIds.length" @click="handlePreview">
              {{ previewLoading ? '预览中…' : '预览选择' }}
            </button>
            <button type="button" data-testid="creation-real-lock-button" class="inline-flex min-h-11 items-center rounded-xl bg-primary-500 px-4 text-sm font-semibold text-white hover:bg-primary-600 disabled:opacity-40" :disabled="busy || !preview || preview.item_count === 0" @click="handleLockAndCreate">
              {{ lockLoading ? '锁定并创建…' : '锁定快照并创建写作' }}
            </button>
          </div>
        </div>
      </section>

      <!-- 步骤 2：提纲编辑 / 保存 / 确认（最新提纲与最新定稿分开载入） -->
      <section
        v-else-if="envApproved && currentStep === 'outline' && detail"
        class="mx-auto flex h-full max-w-[1180px] min-h-0 flex-col gap-3 overflow-y-auto overflow-x-hidden p-3 sm:p-5"
        data-testid="creation-real-outline-step"
        data-responsive-layout="single-column-stack"
      >
        <div class="min-w-0 flex-none overflow-visible rounded-2xl border border-line bg-paper p-4 sm:p-5">
          <div class="flex flex-wrap items-center gap-2">
            <h2 class="text-base font-semibold text-content-strong">事实提纲 · {{ outlineVersionNo == null ? '暂无' : `v${outlineVersionNo}` }}</h2>
            <span class="rounded-full bg-success-soft px-2 py-0.5 text-xs text-success-content">已持久化到服务端</span>
            <span v-if="outlineDirty" class="text-xs text-warning-content" data-testid="creation-real-outline-dirty">有未保存修改</span>
            <span
              class="rounded-full px-2 py-0.5 text-xs"
              :class="outlineSaveStatus.tone"
              data-testid="creation-real-outline-save-status"
            >{{ outlineSaveStatus.label }}</span>
            <span
              v-if="sourceAvailabilityText"
              class="rounded-full bg-surface-subtle px-2 py-0.5 text-xs text-content-secondary"
              data-testid="creation-real-outline-source-availability"
            >来源：{{ sourceAvailabilityText }}</span>
          </div>
          <p class="mt-1 text-sm text-content-muted">修改后保存为不可变新版本；确认绑定当前提纲版本，来源失效时确认与重放会被封存。</p>

          <div v-if="outlineLoaded && outlineParagraphs.length === 0" class="mt-4 rounded-xl border border-dashed border-line px-4 py-8 text-center text-sm text-content-muted" data-testid="creation-real-outline-empty">
            服务端暂无提纲版本（最新版本可能是人工定稿）。可在“编辑与导出”中基于定稿继续，或先创建提纲。
          </div>

          <div v-else class="mt-4 grid gap-3" data-testid="creation-real-outline-list">
            <div
              v-for="(para, index) in outlineParagraphs"
              :key="para.paragraph_id || index"
              class="rounded-xl border border-line bg-surface p-3 text-xs text-content-muted"
            >
              <div class="flex flex-wrap items-center gap-x-2 gap-y-1">
                <span
                  class="font-medium text-content-secondary"
                  :data-testid="`creation-real-outline-role-chip-${index}`"
                >第 {{ index + 1 }} 段 · {{ paragraphRoleLabel(para.role) }}</span>
                <span v-if="para.provenance" class="rounded-full bg-surface-subtle px-2 py-0.5">{{ provenanceLabel(para.provenance) }}</span>
                <span v-if="para.review?.status === 'pending_review' || para.review?.status === 'rewritten_pending_review'" class="rounded-full bg-warning-soft px-2 py-0.5 text-warning-content">由原文改写，待核对</span>
                <details
                  class="ml-auto min-w-0"
                  :data-testid="`creation-real-outline-para-tech-${index}`"
                >
                  <summary class="cursor-pointer select-none rounded-lg border border-line bg-surface px-2 py-0.5 text-content-secondary hover:bg-surface-hover">技术详情</summary>
                  <div class="mt-1 grid gap-0.5 rounded-lg bg-surface-muted p-2 leading-5">
                    <p>角色（role）：<code class="break-all">{{ para.role || 'paragraph' }}</code></p>
                    <p v-if="para.provenance">来源标记（provenance）：<code class="break-all">{{ para.provenance }}</code></p>
                    <p v-if="para.review?.status">核对状态（review.status）：<code class="break-all">{{ para.review.status }}</code></p>
                    <p v-if="para.paragraph_id" class="break-all">段落 ID：<code>{{ para.paragraph_id }}</code></p>
                  </div>
                </details>
              </div>
              <textarea
                v-model="para.text"
                rows="2"
                class="mt-2 min-h-16 w-full min-w-0 max-w-full resize-y rounded-lg border border-line-control bg-surface px-3 py-2 text-sm leading-6 text-content focus:outline-none focus:ring-2 focus:ring-focus/40 [overflow-wrap:anywhere]"
                :data-testid="`creation-real-outline-text-${index}`"
                :aria-label="`提纲第 ${index + 1} 段正文`"
                @input="onOutlineInput"
              />
            </div>
          </div>

          <div v-if="confirmationMessage" class="mt-3 rounded-xl border border-success/30 bg-success-soft px-3 py-2 text-sm text-success-content" data-testid="creation-real-confirm-notice">{{ confirmationMessage }}</div>
          <div v-if="outlineNotice" class="mt-3 rounded-xl border border-warning/30 bg-warning-soft px-3 py-2 text-sm text-warning-content" data-testid="creation-real-outline-notice">{{ outlineNotice }}</div>
          <div v-if="errorMessage" class="mt-3 rounded-xl border border-danger/30 bg-danger-soft px-3 py-2 text-sm text-danger-content" role="alert" data-testid="creation-real-error">{{ errorMessage }}</div>
        </div>

        <!-- B2b-04 已确认记忆显式选择与使用范围预览（默认不使用任何记忆） -->
        <div
          class="min-w-0 flex-none overflow-visible"
          data-testid="creation-real-memory-host"
          data-responsive-layout="mobile-stack"
        >
          <ConfirmedMemoryPicker
            :key="`memory-${authScope ?? 'anon'}-${currentWritingId ?? 'none'}`"
            :account-key="authScope ?? ''"
            :writing-id="currentWritingId"
            :enabled="memorySelectionEnabled"
            @selection-change="handleMemorySelectionChange"
          />
        </div>

        <!-- B2b-03 模拟生成 + 双版本对照/逐段采纳（默认关闭，仅本服务接口，不调真实模型） -->
        <div
          class="min-w-0 flex-none overflow-visible"
          data-testid="creation-real-gen-host"
          data-responsive-layout="mobile-stack"
        >
          <WritingGenerationPanel
            :writing-id="currentWritingId"
            :snapshot-id="detail?.writing.source_snapshot_id ?? detail?.confirmation?.snapshot_id ?? null"
            :outline-version-id="outlineVersionId ?? detail?.confirmation?.outline_version_id ?? null"
            :outline-sha256="detail?.confirmation?.outline_sha256 ?? null"
            :outline-confirmed="generationOutlineReady"
            :outline-blocked-hint="generationBlockedHint"
            :outline-context-key="generationOutlineContextKey"
            :account-key="authScope ?? ''"
            :generation-enabled="generationEnabled"
            @adopt-paragraphs="handleGenAdopt"
            @edit-draft="handleGenEditDraft"
            @terminal="handleGenTerminal"
            @source-invalidated="handleGenInvalidated"
          />
        </div>

        <div class="shrink-0 rounded-2xl border border-line bg-surface p-3 sm:flex sm:items-center sm:gap-3">
          <details class="min-w-0 text-xs text-content-muted" data-testid="creation-real-outline-tech">
            <summary class="cursor-pointer select-none">技术信息（乐观锁 / 父版本）</summary>
            <p class="mt-1 max-w-[560px] break-words">保存使用 expected_version 乐观锁，并携带编辑底稿 parent_version_id；刷新页面后可从服务端读回。</p>
          </details>
          <div class="mt-2 grid grid-cols-1 gap-2 sm:ml-auto sm:mt-0 sm:flex sm:flex-wrap">
            <button type="button" data-testid="creation-real-discard-outline" class="inline-flex min-h-11 w-full items-center justify-center rounded-xl border border-line px-4 text-sm text-content hover:bg-surface-hover disabled:opacity-40 sm:w-auto" :disabled="!outlineDirty || outlineSaving" @click="requestDiscardOutline">
              放弃修改
            </button>
            <button type="button" data-testid="creation-real-save-outline" class="inline-flex min-h-11 w-full items-center justify-center rounded-xl border border-line px-4 text-sm font-medium text-content hover:bg-surface-hover disabled:opacity-40 sm:w-auto" :disabled="busy || !outlineDirty" @click="handleSaveOutline">
              {{ outlineSaving ? '保存中…' : '保存提纲新版本' }}
            </button>
            <button type="button" data-testid="creation-real-confirm-outline" class="inline-flex min-h-11 w-full items-center justify-center rounded-xl bg-primary-500 px-4 text-sm font-semibold text-white hover:bg-primary-600 disabled:opacity-40 sm:w-auto" :disabled="busy || outlineDirty || outlineVersionNo == null" @click="handleConfirmOutline">
              {{ confirming ? '确认中…' : `确认提纲 v${outlineVersionNo ?? ''}` }}
            </button>
            <button type="button" data-testid="creation-real-go-edit" class="inline-flex min-h-11 w-full items-center justify-center rounded-xl border border-line px-4 text-sm text-content hover:bg-surface-hover sm:w-auto" @click="requestStep('edit')">
              编辑与导出
            </button>
          </div>
        </div>
      </section>

      <!-- 步骤 3：版本历史 / 手动定稿 / 来源 / 导出 -->
      <section
        v-else-if="envApproved && currentStep === 'edit' && detail"
        class="mx-auto flex h-full max-w-[1320px] min-h-0 flex-col gap-2 p-2 sm:gap-3 sm:p-5"
        data-testid="creation-real-edit-step"
      >
        <div class="min-h-0 flex-1 overflow-hidden">
          <div class="grid h-full min-h-0 gap-2 lg:grid-cols-[240px_minmax(0,1fr)]">
            <aside class="min-h-0 overflow-y-auto rounded-2xl border border-line bg-surface p-3" data-testid="creation-real-version-history">
              <h2 class="text-sm font-semibold text-content">版本历史（不可变）</h2>
              <p class="mt-1 text-xs text-content-muted">点击版本装载到编辑器；保存只追加新版本，父版本取当前编辑底稿。</p>
              <div class="mt-3 grid gap-2">
                <div
                  v-for="summary in detail.versions_summary"
                  :key="summary.id"
                  class="rounded-xl border"
                  :class="editVersionNo === summary.version ? 'border-primary-500/40 bg-info-soft/60' : 'border-line bg-surface'"
                >
                  <button
                    type="button"
                    :data-testid="`creation-real-version-${summary.version}`"
                    class="min-h-11 w-full rounded-xl px-3 py-2 text-left text-xs"
                    :class="editVersionNo === summary.version ? 'text-primary-600' : 'text-content-secondary'"
                    @click="loadVersionForEdit(summary.version)"
                  >
                    <span class="font-semibold">v{{ summary.version }} · {{ versionKindLabel(summary.kind) }} / {{ versionVariantLabel(summary.variant) }}</span>
                    <span class="mt-0.5 block text-content-muted">{{ summary.paragraph_count }} 段 · 父 {{ summary.parent_version_id ? '已记录' : '—' }} · {{ formatDate(summary.created_at) }}</span>
                  </button>
                  <details
                    class="px-3 pb-2 text-[11px] text-content-muted"
                    :data-testid="`creation-real-version-tech-${summary.version}`"
                  >
                    <summary class="cursor-pointer select-none">技术详情（版本类型 / 变体 / ID）</summary>
                    <div class="mt-1 grid gap-0.5 break-all rounded-lg bg-surface-muted p-2 leading-5">
                      <p>kind：<code>{{ summary.kind }}</code> · variant：<code>{{ summary.variant || '—' }}</code></p>
                      <p>version_id：<code>{{ summary.id }}</code></p>
                      <p v-if="summary.parent_version_id">parent_version_id：<code>{{ summary.parent_version_id }}</code></p>
                    </div>
                  </details>
                </div>
              </div>
            </aside>

            <div class="min-h-0 overflow-y-auto rounded-2xl border border-line bg-paper p-3 sm:p-5" data-testid="creation-real-edit-pane">
              <div class="flex flex-wrap items-center gap-2">
                <h2 class="text-base font-semibold text-content-strong">编辑定稿 · v{{ editVersionNo ?? '—' }}</h2>
                <span v-if="editDirty" class="text-xs text-warning-content" data-testid="creation-real-edit-dirty">有未保存修改</span>
                <span
                  class="rounded-full px-2 py-0.5 text-xs"
                  :class="editSaveStatus.tone"
                  data-testid="creation-real-save-status"
                >{{ editSaveStatus.label }}</span>
                <span
                  v-if="sourceAvailabilityText"
                  class="rounded-full bg-surface-subtle px-2 py-0.5 text-xs text-content-secondary"
                  data-testid="creation-real-source-availability"
                >来源可用性：{{ sourceAvailabilityText }}</span>
                <details class="ml-auto text-xs text-content-muted" data-testid="creation-real-edit-tech">
                  <summary class="cursor-pointer select-none">详情 / 技术信息</summary>
                  <p class="mt-1" data-testid="creation-real-edit-base">
                    乐观锁最新 v{{ expectedVersion ?? detail.current_version }} · 父底稿 {{ editBaseVersionNo != null ? `v${editBaseVersionNo}` : '默认最新' }}
                    <template v-if="editBaseVersionId"> · parent_version_id {{ editBaseVersionId }}</template>
                  </p>
                </details>
              </div>
              <label class="mt-3 block text-xs text-content-muted">
                标题
                <input v-model="editTitle" class="mt-1 min-h-11 w-full rounded-xl border border-line-control bg-surface px-3 text-sm text-content" data-testid="creation-real-edit-title" @input="onEditInput" />
              </label>
              <div class="mt-3 grid gap-3">
                <div v-for="(para, index) in editParagraphs" :key="para.paragraph_id || index" class="block text-xs text-content-muted">
                  <div class="flex flex-wrap items-center gap-x-2 gap-y-1">
                    <span
                      class="font-medium text-content-secondary"
                      :data-testid="`creation-real-edit-role-chip-${index}`"
                    >第 {{ index + 1 }} 段（{{ paragraphRoleLabel(para.role) }}）</span>
                    <span
                      v-if="para.review?.status || para.provenance"
                      class="ml-0 rounded-full bg-surface-subtle px-2 py-0.5"
                      data-testid="creation-real-paragraph-status"
                    >{{ reviewStatusLabel(para.review?.status ?? para.provenance) }}</span>
                    <details
                      class="ml-auto min-w-0"
                      :data-testid="`creation-real-edit-para-tech-${index}`"
                    >
                      <summary class="cursor-pointer select-none rounded-lg border border-line bg-surface px-2 py-0.5 text-content-secondary hover:bg-surface-hover">技术详情</summary>
                      <div class="mt-1 grid gap-0.5 rounded-lg bg-surface-muted p-2 leading-5">
                        <p>角色（role）：<code class="break-all">{{ para.role || 'paragraph' }}</code></p>
                        <p v-if="para.provenance">来源标记（provenance）：<code class="break-all">{{ para.provenance }}</code></p>
                        <p v-if="para.review?.status">核对状态（review.status）：<code class="break-all">{{ para.review.status }}</code></p>
                        <p v-if="para.paragraph_id" class="break-all">段落 ID：<code>{{ para.paragraph_id }}</code></p>
                      </div>
                    </details>
                  </div>
                  <textarea
                    v-model="para.text"
                    rows="3"
                    class="mt-1 w-full resize-y rounded-xl border border-line-control bg-surface px-3 py-2 text-sm leading-7 text-content"
                    :data-testid="`creation-real-edit-para-${index}`"
                    :aria-label="`编辑第 ${index + 1} 段正文`"
                    @input="onEditInput"
                  />
                </div>
              </div>

              <div v-if="editNotice" class="mt-3 rounded-xl border border-success/30 bg-success-soft px-3 py-2 text-sm text-success-content" data-testid="creation-real-edit-notice">{{ editNotice }}</div>
              <div v-if="errorMessage" class="mt-3 rounded-xl border border-danger/30 bg-danger-soft px-3 py-2 text-sm text-danger-content" role="alert" data-testid="creation-real-error">{{ errorMessage }}</div>

              <!-- R5 正式来源面板 -->
              <div class="mt-4 rounded-2xl border border-line bg-surface p-3" data-testid="creation-real-source-panel">
                <div class="flex flex-wrap items-center gap-2">
                  <h3 class="text-sm font-semibold text-content">来源与引用</h3>
                  <button
                    type="button"
                    class="ml-auto inline-flex min-h-9 items-center rounded-lg border border-line px-2 text-xs text-content-secondary hover:bg-surface-hover"
                    data-testid="creation-real-source-refresh"
                    :disabled="sourceLoading"
                    @click="loadSourceMap(editVersionNo ?? undefined)"
                  >{{ sourceLoading ? '加载中…' : '刷新来源' }}</button>
                </div>
                <p v-if="sourceLoading" class="mt-2 text-xs text-content-muted">来源映射加载中…</p>
                <p v-else-if="!sourceMap?.items?.length" class="mt-2 text-xs text-content-muted">暂无来源映射（可能为纯人工稿）。</p>
                <div v-else class="mt-2 grid gap-2">
                  <div
                    v-for="item in sourceMap.items"
                    :key="`${item.paragraph_index ?? 'x'}-${item.paragraph_id ?? ''}`"
                    :data-testid="`creation-real-source-item-${item.paragraph_index ?? 0}`"
                    class="rounded-xl border border-line-subtle bg-paper p-2 text-xs"
                  >
                    <p class="flex flex-wrap items-center gap-2 font-medium text-content-secondary">
                      第 {{ (item.paragraph_index ?? 0) + 1 }} 段
                      <span
                        v-if="itemLineageNeedsReview(item)"
                        class="rounded-full bg-warning-soft px-2 py-0.5 text-warning-content"
                        data-testid="creation-real-source-lineage-review-item"
                      >谱系待核对</span>
                    </p>
                    <p v-if="!item.source_links?.length" class="mt-1 text-content-muted">无来源链接</p>
                    <div v-for="link in item.source_links" :key="link.id ?? `${item.paragraph_id}-${link.note_id}`" class="mt-1 rounded-lg bg-surface-muted p-2">
                      <p class="flex flex-wrap items-center gap-2">
                        <span class="font-medium text-content">{{ link.note_title || link.note_id || '未知随笔' }}</span>
                        <span
                          v-if="link.available === false"
                          class="rounded-full bg-danger-soft px-2 py-0.5 text-danger-content"
                          data-testid="creation-real-source-invalid"
                        >已失效{{ link.invalid_reason ? `：${link.invalid_reason}` : '' }}</span>
                        <span v-else-if="!linkLineageNeedsReview(link, item)" class="rounded-full bg-success-soft px-2 py-0.5 text-success-content">可用</span>
                        <span
                          v-if="linkLineageNeedsReview(link, item)"
                          class="rounded-full bg-warning-soft px-2 py-0.5 text-warning-content"
                          data-testid="creation-real-source-lineage-review"
                        >待核对：来源谱系不唯一，请勿据此断言首篇来源</span>
                      </p>
                      <p v-if="link.quote" class="mt-1 line-clamp-2 text-content-muted">“{{ link.quote }}”</p>
                      <details class="mt-1">
                        <summary class="cursor-pointer text-content-muted">技术详情（哈希 / 内部 ID）</summary>
                        <p class="mt-1 break-all text-[11px] text-content-muted">note_id：{{ link.note_id ?? '—' }} · note_version：{{ link.note_version ?? '—' }} · quote_hash：{{ link.quote_hash ?? '—' }}</p>
                      </details>
                    </div>
                  </div>
                </div>
              </div>

              <!-- R5 派生清理决策与重试 -->
              <div
                v-if="showCleanupPanel"
                class="mt-4 rounded-2xl border border-warning/30 bg-warning-soft/40 p-3"
                data-testid="creation-real-cleanup-panel"
              >
                <h3 class="text-sm font-semibold text-warning-content">来源失效后的派生内容处理</h3>
                <p class="mt-1 text-xs text-content-secondary">
                  当前状态：<span data-testid="creation-real-cleanup-status">{{ cleanupStatusLabel(cleanupStatus) }}</span>
                  <template v-if="cleanupImpact"> · 影响预览：{{ cleanupImpact }}</template>
                </p>
                <div
                  v-if="cleanupPreview"
                  class="mt-2 grid grid-cols-2 gap-1 rounded-xl border border-line bg-surface px-3 py-2 text-[11px] text-content-secondary sm:grid-cols-4"
                  data-testid="creation-real-cleanup-preview"
                >
                  <span>版本数：{{ cleanupPreview.counts?.versions ?? '—' }}</span>
                  <span>自动段落：{{ cleanupPreview.counts?.auto_paragraphs ?? '—' }}</span>
                  <span>手写段落：{{ cleanupPreview.counts?.handwritten_paragraphs ?? '—' }}</span>
                  <span>来源链接：{{ cleanupPreview.counts?.source_links ?? '—' }}</span>
                </div>
                <p
                  v-if="cleanupPreview?.preserved_with_risk_warning && cleanupPreview.warning"
                  class="mt-1 rounded-lg border border-warning/30 bg-warning-soft px-2 py-1 text-[11px] text-warning-content"
                  data-testid="creation-real-cleanup-keep-warning"
                >
                  {{ cleanupPreview.warning }}
                </p>
                <p v-if="cleanupError" class="mt-1 text-xs text-danger-content" data-testid="creation-real-cleanup-error">{{ cleanupError }}</p>

                <div v-if="cleanupConfirm" class="mt-2 rounded-xl border border-line bg-surface p-3 text-xs">
                  <p class="font-medium text-content">
                    确认执行「{{ cleanupConfirm === 'purge_auto' ? '清除派生自动摘录' : '独立保留为人工稿' }}」？
                  </p>
                  <p class="mt-1 text-content-muted">
                    {{ cleanupConfirm === 'purge_auto'
                      ? '将清除仍与自动摘录一致的派生内容；真正手写内容不会被静默销毁。'
                      : '将保留当前正文作为独立稿，并解除来源链接；该决定在服务端锁定。' }}
                  </p>
                  <div class="mt-2 flex gap-2">
                    <button type="button" data-testid="creation-real-cleanup-confirm" class="inline-flex min-h-10 items-center rounded-xl bg-primary-500 px-3 text-xs font-semibold text-white disabled:opacity-40" :disabled="cleanupBusy" @click="confirmCleanup">
                      {{ cleanupBusy ? '提交中…' : '确认执行' }}
                    </button>
                    <button type="button" data-testid="creation-real-cleanup-cancel" class="inline-flex min-h-10 items-center rounded-xl border border-line px-3 text-xs" :disabled="cleanupBusy" @click="cleanupConfirm = null">取消</button>
                  </div>
                </div>
                <div v-else class="mt-2 flex flex-wrap gap-2">
                  <button type="button" data-testid="creation-real-cleanup-purge" class="inline-flex min-h-11 items-center rounded-xl border border-line px-3 text-xs font-medium text-content hover:bg-surface-hover disabled:opacity-40" :disabled="cleanupBusy" @click="cleanupConfirm = 'purge_auto'">清除派生自动内容</button>
                  <button type="button" data-testid="creation-real-cleanup-keep" class="inline-flex min-h-11 items-center rounded-xl border border-line px-3 text-xs font-medium text-content hover:bg-surface-hover disabled:opacity-40" :disabled="cleanupBusy" @click="cleanupConfirm = 'keep_independent'">独立保留</button>
                  <button
                    v-if="cleanupStatus === 'failed' || cleanupStatus === 'pending'"
                    type="button"
                    data-testid="creation-real-cleanup-retry"
                    class="inline-flex min-h-11 items-center rounded-xl border border-line px-3 text-xs font-medium text-content hover:bg-surface-hover disabled:opacity-40"
                    :disabled="cleanupBusy"
                    @click="retryCleanup"
                  >重试清理</button>
                </div>
                <details class="mt-2">
                  <summary class="cursor-pointer text-[11px] text-content-muted">技术详情（内部字段与错误）</summary>
                  <pre class="mt-1 max-h-32 overflow-auto whitespace-pre-wrap break-all text-[11px] text-content-muted">{{ cleanupTechnicalDetail }}</pre>
                </details>
              </div>

              <div
                v-if="versionConflict"
                class="mt-3 rounded-xl border border-danger/40 bg-danger-soft px-3 py-2 text-xs text-danger-content"
                role="alert"
                data-testid="creation-real-version-conflict"
              >
                <p>{{ versionConflictMessage || '保存冲突：作品已被其他标签页或会话更新。你在编辑区的输入已完整保留，不会被覆盖。' }}</p>
                <button
                  type="button"
                  class="mt-2 inline-flex min-h-9 items-center rounded-xl border border-danger/50 px-3 text-xs font-medium text-danger-content hover:bg-surface-hover"
                  data-testid="creation-real-version-conflict-reload"
                  :disabled="versionSaving"
                  @click="reloadLockAfterConflict"
                >
                  刷新最新版本号（保留当前编辑）
                </button>
              </div>

              <div class="mt-3 flex flex-wrap gap-2">
                <button type="button" data-testid="creation-real-save-version" class="inline-flex min-h-11 items-center rounded-xl bg-primary-500 px-4 text-sm font-semibold text-white hover:bg-primary-600 disabled:opacity-40" :disabled="busy || !editDirty" @click="handleSaveVersion">
                  {{ versionSaving ? '保存中…' : '手动定稿 / 保存新版本' }}
                </button>
                <button type="button" data-testid="creation-real-discard-edit" class="inline-flex min-h-11 items-center rounded-xl border border-line px-4 text-sm text-content hover:bg-surface-hover disabled:opacity-40" :disabled="!editDirty || versionSaving" @click="requestDiscardEdit">
                  放弃修改并恢复
                </button>
                <button type="button" data-testid="creation-real-edit-open-generation" class="inline-flex min-h-11 items-center rounded-xl border border-line px-4 text-sm text-content hover:bg-surface-hover" @click="requestStep('outline')">
                  提纲生成双版本
                </button>
                <button type="button" data-testid="creation-real-export-md" class="inline-flex min-h-11 items-center rounded-xl border border-line px-3 text-sm text-content hover:bg-surface-hover" @click="handleExport('markdown')">导出 Markdown</button>
                <button type="button" data-testid="creation-real-export-json" class="inline-flex min-h-11 items-center rounded-xl border border-line px-3 text-sm text-content hover:bg-surface-hover" @click="handleExport('json')">导出 JSON</button>
              </div>
              <div v-if="exportNotice" class="mt-2 text-xs text-content-muted" data-testid="creation-real-export-notice">{{ exportNotice }}</div>
            </div>
          </div>
        </div>
      </section>

      <section v-else-if="envApproved" class="grid h-full place-items-center p-6 text-center text-sm text-content-muted" data-testid="creation-real-empty">
        <div>
          <p>当前没有可编辑的写作，请先从我的作品打开或选材创建。</p>
          <button type="button" class="mt-3 min-h-11 rounded-xl border border-line px-4" @click="currentStep = 'works'">回到我的作品</button>
        </div>
      </section>
    </div>

    <div v-if="leaveGuardOpen" class="fixed inset-0 z-40 grid place-items-center bg-black/30 p-4" role="dialog" aria-modal="true" data-testid="creation-real-leave-guard">
      <div class="w-full max-w-sm rounded-2xl border border-line bg-surface p-4 shadow-xl">
        <h3 class="text-base font-semibold text-content">有未保存修改</h3>
        <p class="mt-1 text-sm text-content-secondary">{{ guardMessage }}</p>
        <div class="mt-4 flex justify-end gap-2">
          <button type="button" class="min-h-11 rounded-xl border border-line px-3 text-sm" data-testid="creation-real-leave-cancel" @click="cancelLeave">继续编辑</button>
          <button type="button" class="min-h-11 rounded-xl bg-danger px-3 text-sm text-white" data-testid="creation-real-leave-confirm" @click="confirmLeave">放弃并离开</button>
        </div>
      </div>
    </div>

    <!-- R7：409 source_invalidated 决策面板（不自动重拼旧来源正文，保留用户输入） -->
    <div
      v-if="sourceLock && !sourceLockDismissed"
      class="fixed inset-0 z-40 grid place-items-center bg-black/30 p-4"
      role="dialog"
      aria-modal="true"
      data-testid="creation-real-source-lock-dialog"
    >
      <div class="flex max-h-[90vh] w-full max-w-2xl flex-col gap-3 overflow-y-auto rounded-2xl border border-warning/40 bg-surface p-4 shadow-xl">
        <h3 class="text-base font-semibold text-warning-content">来源已失效，无法写入旧稿</h3>
        <p class="text-sm text-content-secondary" data-testid="creation-real-source-lock-message">
          {{ sourceLock.message || '服务端检测到来源已删除或快照失效，旧编辑器中的来源正文不能自动重新写回。' }}
        </p>
        <p class="text-xs text-content-muted" data-testid="creation-real-source-lock-status">
          清理状态：{{ cleanupStatusLabel(sourceLock.status || cleanupStatus) }}
          <template v-if="sourceLock.snapshotValid === false"> · 快照已失效</template>
          <template v-if="sourceLock.recoveryRequired"> · 需要恢复决策</template>
        </p>

        <div class="rounded-xl border border-line bg-paper p-2">
          <p class="px-1 text-xs font-medium text-content-secondary">你当前的输入已保留，可复制查看（不会被旧来源正文覆盖）：</p>
          <textarea
            readonly
            class="mt-1 h-36 w-full resize-y rounded-lg border border-line-control bg-surface p-2 text-xs leading-5 text-content"
            data-testid="creation-real-source-lock-draft"
            :value="sourceLockDraftText"
          ></textarea>
        </div>

        <p v-if="sourceLockError" class="text-xs text-danger-content" data-testid="creation-real-source-lock-error">{{ sourceLockError }}</p>

        <!-- 独立保留：风险警示 + 显式确认（acknowledge_risk） -->
        <div v-if="lockKeepConfirm" class="rounded-xl border border-warning/40 bg-warning-soft p-3 text-xs text-warning-content" data-testid="creation-real-source-lock-keep-confirm-box">
          <p class="font-semibold">确认将当前手写内容保留为独立手稿？</p>
          <p class="mt-1">独立保留将解除与已失效来源的链接，原来源正文不会带入；该决定在服务端锁定，风险自担。</p>
          <p v-if="cleanupPreview?.warning" class="mt-1">{{ cleanupPreview.warning }}</p>
          <div class="mt-2 flex gap-2">
            <button type="button" class="min-h-10 rounded-xl bg-primary-500 px-3 font-semibold text-white disabled:opacity-40" data-testid="creation-real-source-lock-keep-confirm" :disabled="lockBusy" @click="submitLockKeep">
              {{ lockBusy ? '提交中…' : '我已了解风险，确认独立保留' }}
            </button>
            <button type="button" class="min-h-10 rounded-xl border border-line px-3" :disabled="lockBusy" @click="lockKeepConfirm = false">取消</button>
          </div>
        </div>

        <!-- 重新载入脱敏版本：明确放弃本地草稿 -->
        <div v-if="lockReloadConfirm" class="rounded-xl border border-danger/40 bg-danger-soft p-3 text-xs text-danger-content" data-testid="creation-real-source-lock-reload-confirm-box">
          <p class="font-semibold">确认放弃当前本地输入，并读取服务端已清理/脱敏的版本？此操作不可撤销。</p>
          <div class="mt-2 flex gap-2">
            <button type="button" class="min-h-10 rounded-xl bg-danger px-3 font-semibold text-white disabled:opacity-40" data-testid="creation-real-source-lock-reload-confirm" :disabled="lockBusy" @click="reloadSanitizedDraft">
              {{ lockBusy ? '载入中…' : '确认放弃并重新载入' }}
            </button>
            <button type="button" class="min-h-10 rounded-xl border border-line px-3" :disabled="lockBusy" @click="lockReloadConfirm = false">取消</button>
          </div>
        </div>

        <div v-else-if="!lockKeepConfirm" class="flex flex-wrap gap-2">
          <button
            v-if="sourceLockHasAction('keep_independent')"
            type="button"
            class="inline-flex min-h-11 items-center rounded-xl border border-line px-3 text-xs font-medium text-content hover:bg-surface-hover disabled:opacity-40"
            data-testid="creation-real-source-lock-keep"
            :disabled="lockBusy"
            @click="beginLockKeep"
          >独立保留为手稿</button>
          <button
            v-if="sourceLockHasAction('purge_auto')"
            type="button"
            class="inline-flex min-h-11 items-center rounded-xl border border-line px-3 text-xs font-medium text-content hover:bg-surface-hover disabled:opacity-40"
            data-testid="creation-real-source-lock-purge"
            :disabled="lockBusy"
            @click="goLockPurge"
          >清理自动摘录（预览/确认）</button>
          <button
            v-if="sourceLockHasAction('retry_cleanup')"
            type="button"
            class="inline-flex min-h-11 items-center rounded-xl border border-line px-3 text-xs font-medium text-content hover:bg-surface-hover disabled:opacity-40"
            data-testid="creation-real-source-lock-retry"
            :disabled="lockBusy"
            @click="retryLockCleanup"
          >重试清理</button>
          <button
            v-if="sourceLockHasAction('recover_manual_only')"
            type="button"
            class="inline-flex min-h-11 items-center rounded-xl bg-primary-500 px-3 text-xs font-semibold text-white hover:bg-primary-600 disabled:opacity-40"
            data-testid="creation-real-source-lock-recover"
            :disabled="lockBusy"
            @click="lockReloadConfirm = false; lockRecoverConfirm = true"
          >仅以手写内容创建独立手稿</button>
          <button
            type="button"
            class="inline-flex min-h-11 items-center rounded-xl border border-line px-3 text-xs font-medium text-content hover:bg-surface-hover disabled:opacity-40"
            data-testid="creation-real-source-lock-reload"
            :disabled="lockBusy"
            @click="lockReloadConfirm = true"
          >重新载入已清理版本</button>
        </div>

        <!-- recover-manual 二次确认 -->
        <div v-if="lockRecoverConfirm" class="rounded-xl border border-primary-500/40 bg-info-soft p-3 text-xs text-primary-700" data-testid="creation-real-source-lock-recover-confirm-box">
          <p class="font-semibold">将仅使用你当前的手写内容创建一篇新的独立手稿，原来源正文不会带入。确认继续？</p>
          <div class="mt-2 flex gap-2">
            <button type="button" class="min-h-10 rounded-xl bg-primary-500 px-3 font-semibold text-white disabled:opacity-40" data-testid="creation-real-source-lock-recover-confirm" :disabled="lockBusy" @click="submitRecoverManual">
              {{ lockBusy ? '创建中…' : '确认创建独立手稿' }}
            </button>
            <button type="button" class="min-h-10 rounded-xl border border-line px-3" :disabled="lockBusy" @click="lockRecoverConfirm = false">取消</button>
          </div>
        </div>

        <div class="flex justify-end">
          <button type="button" class="min-h-10 rounded-xl px-3 text-xs text-content-muted hover:bg-surface-hover" data-testid="creation-real-source-lock-dismiss" :disabled="lockBusy" @click="dismissSourceLock">
            保留输入并关闭
          </button>
        </div>
      </div>
    </div>

    <!-- 独立保留成功后的显式继续编辑条 -->
    <div
      v-if="independentKeepReady"
      class="fixed bottom-4 left-1/2 z-30 flex w-[min(680px,92vw)] -translate-x-1/2 flex-wrap items-center gap-2 rounded-2xl border border-success/40 bg-success-soft px-4 py-3 text-xs text-success-content shadow-xl"
      data-testid="creation-real-independent-banner"
    >
      <span class="flex-1">已按你的选择独立保留为手稿（来源链接已解除）。可继续在独立保留稿上编辑，然后点击“保存新版本”。</span>
      <button type="button" class="min-h-10 rounded-xl bg-primary-500 px-3 font-semibold text-white" data-testid="creation-real-continue-independent" @click="independentKeepReady = false">继续在独立保留稿上编辑</button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink, onBeforeRouteLeave, onBeforeRouteUpdate, useRouter, type RouteLocationNormalized } from 'vue-router'
import PageHeader from '@/components/layout/PageHeader.vue'
import { captureAuthScope, isAuthScopeCurrent, authScope, type AuthScopeSnapshot } from '@/utils/authScope'
import { getToken } from '@/utils/auth'
import {
  getPersonalNote,
  listPersonalNotes,
  previewPersonalNoteMaterials,
  type PersonalNoteSummary,
  type MaterialPreviewResponse
} from '@/queries/personalNotes'
import {
  confirmWritingOutline,
  createMaterialSnapshot,
  createWriting,
  decideDerivedCleanup,
  exportWriting,
  getDerivedCleanupPreview,
  getWritingDetail,
  getWritingSourceMap,
  getWritingVersion,
  listWritings,
  newClientRequestId,
  normalizeWritingError,
  pickVersionId,
  recoverManualCleanup,
  retryDerivedCleanup,
  saveWritingOutline,
  saveWritingVersion,
  type DerivedCleanupDecision,
  type DerivedCleanupPreview,
  type GenerateBatch,
  type MaterialSnapshot,
  type WritingDetail,
  type WritingListItem,
  type WritingListSort,
  type WritingParagraph,
  type WritingSourceLink,
  type WritingSourceMapItem,
  type WritingSourceMapResponse,
  type WritingVersion,
  type WritingVersionSummary
} from '@/queries/personalWritings'
import {
  environmentLabel,
  getCreationEnvironment,
  isRealCreationApproved,
  type CreationEnvironmentInfo
} from '@/queries/creationEnvironment'
import ConfirmedMemoryPicker from './ConfirmedMemoryPicker.vue'
import type { MemoryItem } from '@/queries/personalMemory'
import WritingGenerationPanel from './WritingGenerationPanel.vue'

type RealNoteSummary = PersonalNoteSummary & { body?: string }

// ---------------------------------------------------------------------------
// 可选的按账号隔离存储：仅作“最近打开”提示；禁用 storage 时功能仍可用。
// ---------------------------------------------------------------------------
const STORAGE_KEY_LEGACY = 'p3a-real-writing-id'
function storageKeyFor(scope: string | null): string {
  return `p3a-real-writing-id:${scope ?? 'anon'}`
}
function safeSessionStorage(): Storage | null {
  try {
    return window.sessionStorage
  } catch {
    return null
  }
}
function readStoredWritingId(scope: string | null): string | null {
  const storage = safeSessionStorage()
  if (!storage) return null
  try {
    return storage.getItem(storageKeyFor(scope)) ?? storage.getItem(STORAGE_KEY_LEGACY)
  } catch {
    return null
  }
}
function writeStoredWritingId(scope: string | null, id: string): void {
  const storage = safeSessionStorage()
  if (!storage) return
  try {
    storage.setItem(storageKeyFor(scope), id)
    storage.removeItem(STORAGE_KEY_LEGACY)
  } catch {
    // 存储不可用时静默降级：作品列表仍可发现并打开。
  }
}
function clearStoredWritingId(scope: string | null): void {
  const storage = safeSessionStorage()
  if (!storage) return
  try {
    storage.removeItem(storageKeyFor(scope))
    storage.removeItem(STORAGE_KEY_LEGACY)
  } catch {
    // ignore
  }
}

type StepKey = 'works' | 'materials' | 'outline' | 'edit'
const steps: Array<{ key: StepKey; label: string; shortLabel: string }> = [
  { key: 'works', label: '我的作品', shortLabel: '作品' },
  { key: 'materials', label: '1 选材快照', shortLabel: '选材' },
  { key: 'outline', label: '2 提纲保存/确认', shortLabel: '提纲' },
  { key: 'edit', label: '3 版本定稿/导出', shortLabel: '定稿' }
]

const router = useRouter()
const currentStep = ref<StepKey>('works')

// ---------------------------------------------------------------------------
// 环境准入（受信任服务端配置；缺失/未知显示中性文案并禁用测试入口）
// ---------------------------------------------------------------------------
const envInfo = ref<CreationEnvironmentInfo | null>(null)
const envLoading = ref(true)
let envSeq = 0
const envApproved = computed(() => isRealCreationApproved(envInfo.value))
const envLabelText = computed(() => environmentLabel(envInfo.value))
const envNoticeText = computed(() => {
  // 优先原样展示服务端受信说明；前端不自行声称数据库已隔离。
  return (
    envInfo.value?.isolationNotice ||
    '数据通过当前登录账号访问服务端个人写作接口；环境与隔离状态以服务端配置为准，前端不做数据库隔离断言。合成演示数据与本模式严格分开。'
  )
})

/**
 * B2b-04：已确认记忆选择开关只来自服务端 /config/info（容错多种字段名）。
 * 显式 false 时面板展示未开放；字段缺失为 null（未知，接口可用时正常展示）。
 */
const memorySelectionEnabled = computed<boolean | null>(() => {
  const raw = envInfo.value?.raw
  if (!raw || typeof raw !== 'object') return null
  const root = raw as Record<string, unknown>
  const envObject =
    root.environment && typeof root.environment === 'object'
      ? (root.environment as Record<string, unknown>)
      : {}
  const keys = [
    'personal_memory_selection_enabled',
    'memory_selection_enabled',
    'personal_memory_enabled',
    'memory_enabled'
  ]
  for (const source of [root, envObject]) {
    for (const key of keys) {
      const value = source[key]
      if (typeof value === 'boolean') return value
      if (value === 'true') return true
      if (value === 'false') return false
    }
  }
  return null
})

/**
 * B2b-03：生成开关只来自服务端 /config/info（environment 或顶层，容错多种字段名）。
 * 显式 false 时面板展示“未开放”；字段缺失为 null（未知），提交后以 503 为准。
 * 前端不自行推断模型可用性，也不声称数据库隔离。
 */
const generationEnabled = computed<boolean | null>(() => {
  const raw = envInfo.value?.raw
  if (!raw || typeof raw !== 'object') return null
  const root = raw as Record<string, unknown>
  const envObject =
    root.environment && typeof root.environment === 'object'
      ? (root.environment as Record<string, unknown>)
      : {}
  const keys = [
    'personal_writing_generation_enabled',
    'writing_generation_enabled',
    'generation_enabled',
    'writing_generation_switch'
  ]
  for (const source of [root, envObject]) {
    for (const key of keys) {
      const value = source[key]
      if (typeof value === 'boolean') return value
      if (value === 'true') return true
      if (value === 'false') return false
    }
  }
  return null
})

/** B2b-04：本次显式勾选的记忆（默认空）；当前仅用于范围预览，不传入生成请求。 */
const selectedMemoryItems = ref<MemoryItem[]>([])

function handleMemorySelectionChange(items: MemoryItem[]): void {
  selectedMemoryItems.value = items
}

/**
 * 生成前置（R15）：提纲无未保存修改、不在保存/确认中，且最新提纲已确认并绑定当前版本。
 * 任何 dirty/进行中状态都禁用生成，避免基于未确认提纲产出草稿。
 */
const generationOutlineReady = computed(() => {
  if (outlineDirty.value || outlineSaving.value || confirming.value) return false
  const confirmation = detail.value?.confirmation
  if (!confirmation || detail.value?.confirmation_status?.current !== true) return false
  if (outlineVersionId.value && confirmation.outline_version_id) {
    return outlineVersionId.value === confirmation.outline_version_id
  }
  return true
})

/** R15：生成按钮禁用原因（面板内展示），区分未保存/保存中/确认中/未确认。 */
const generationBlockedHint = computed<string | null>(() => {
  if (outlineDirty.value) {
    return '提纲有未保存修改：请先“保存提纲新版本”并重新确认，再发起生成；修改后的提纲不能沿用旧批次结果。'
  }
  if (outlineSaving.value) return '提纲正在保存，请等待保存完成后再生成。'
  if (confirming.value) return '提纲正在确认，请等待确认完成后再生成。'
  const confirmation = detail.value?.confirmation
  if (!confirmation || detail.value?.confirmation_status?.current !== true) {
    return '提纲尚未确认：请先保存并确认最新提纲，再发起生成。'
  }
  if (
    outlineVersionId.value &&
    confirmation.outline_version_id &&
    outlineVersionId.value !== confirmation.outline_version_id
  ) {
    return '当前提纲版本与已确认版本不一致，请重新确认最新提纲后再生成。'
  }
  return null
})

/** R15：传给生成面板的提纲上下文指纹；生成后该值变化会令旧批次视图过期。 */
const generationOutlineContextKey = computed(() =>
  JSON.stringify([
    outlineVersionId.value,
    detail.value?.confirmation?.outline_sha256 ?? null,
    outlineDirty.value,
    outlineSaving.value,
    confirming.value
  ])
)

/** R15：生成批次产出的最新草稿版本号（服务端详情刷新前的乐观兜底，禁止盲目 +2）。 */
const genLatestVersionNo = ref<number | null>(null)
/** R15：逐段采纳来源台账（仅本地展示/溯源，不随保存载荷发送未知字段）。 */
const adoptedOrigins = ref<
  Array<{
    paragraphId: string | null
    variant: string
    versionNo: number | null
    sourceVersionId: string | null
    at: number
    actionId: number
  }>
>([])
/** R15：保存遇独立并发修改（409 version_conflict）时保留输入并提示刷新乐观锁。 */
const versionConflict = ref(false)
const versionConflictMessage = ref('')

/**
 * R19：采纳动作竞态保护。
 * 每次采纳开始绑定账号代次/作品/提纲/批次/底稿/编辑会话与编辑代次，
 * 迟到的详情刷新结果在任何编辑器写入、台账追加或保存载荷构造前复核；
 * 切作品、切号、离开后重进、卸载、底稿/批次身份变化或等待期间用户编辑均作废丢弃。
 */
const adoptionNotice = ref('')
const adoptionRetryable = ref(false)
/** 切号/退出等账号代次变化由 watcher 同步给出的中性提示（不含任何旧作品正文）。 */
const scopeTransitionNotice = ref('')
let adoptionActionSeq = 0
let mountGeneration = 0
const currentMountGeneration = ++mountGeneration
/** 最近一个到达成功终态的生成批次 id，用于采纳上下文绑定与批次变化失效。 */
const latestGenBatchId = ref<string | null>(null)

async function loadEnvironment(): Promise<void> {
  const seq = ++envSeq
  try {
    const info = await getCreationEnvironment()
    if (seq === envSeq) envInfo.value = info
  } catch {
    if (seq === envSeq) envInfo.value = null
  } finally {
    if (seq === envSeq) envLoading.value = false
  }
}

// ---------------------------------------------------------------------------
// R4 我的作品列表（分页 / 状态过滤 / 搜索 / 继续编辑）
// ---------------------------------------------------------------------------
const writings = ref<WritingListItem[]>([])
const writingsLoading = ref(false)
const writingsLoadingMore = ref(false)
const writingsCursor = ref<string | null>(null)
const writingsHasMore = ref(false)
const writingsStatus = ref('')
const writingsQuery = ref('')
const writingsHasFinal = ref('')
const writingsSort = ref<WritingListSort>('updated_desc')
const writingsError = ref('')
let writingsSeq = 0
let searchTimer: ReturnType<typeof setTimeout> | null = null

const visibleWritings = computed(() => {
  const q = writingsQuery.value.trim().toLowerCase()
  if (!q) return writings.value
  // 后端若暂不支持 q 参数，对已加载页做兜底过滤；服务端支持时参数同样透传。
  return writings.value.filter((w) => (w.title ?? '').toLowerCase().includes(q))
})

function scheduleWritingSearch(): void {
  if (searchTimer) clearTimeout(searchTimer)
  searchTimer = setTimeout(() => void loadWritings(true), 350)
}

async function loadWritings(reset = true): Promise<void> {
  const seq = ++writingsSeq
  const authSnap = captureAuthScope()
  const tokenBefore = getToken()
  if (reset) {
    writingsLoading.value = true
    writingsError.value = ''
  } else {
    writingsLoadingMore.value = true
  }
  try {
    const res = await listWritings({
      limit: 20,
      status: writingsStatus.value || undefined,
      q: writingsQuery.value.trim() || undefined,
      sort: writingsSort.value,
      has_final: writingsHasFinal.value === '' ? undefined : writingsHasFinal.value === 'true',
      cursor: reset ? undefined : writingsCursor.value ?? undefined
    })
    if (!isAuthScopeCurrent(authSnap) || getToken() !== tokenBefore || seq !== writingsSeq) return
    const items = res.items ?? []
    writings.value = reset ? items : mergeById(writings.value, items)
    writingsCursor.value = res.next_cursor ?? null
    writingsHasMore.value = !!res.next_cursor
  } catch (err) {
    if (isAuthScopeCurrent(authSnap) && getToken() === tokenBefore && seq === writingsSeq) {
      writingsError.value = normalizeWritingError(err).message
    }
  } finally {
    if (seq === writingsSeq) {
      writingsLoading.value = false
      writingsLoadingMore.value = false
    }
  }
}

function mergeById<T extends { id: string }>(current: T[], incoming: T[]): T[] {
  const map = new Map(current.map((item) => [item.id, item]))
  for (const item of incoming) map.set(item.id, item)
  return Array.from(map.values())
}

function writingStatusLabel(status: string): string {
  const labels: Record<string, string> = { draft: '草稿', ready: '定稿', archived: '归档' }
  return labels[status] ?? status
}

// ---------------------------------------------------------------------------
// R5 素材摘要分页 + 按需正文预览（不再进入页面即拉 50 篇详情）
// ---------------------------------------------------------------------------
const notes = ref<RealNoteSummary[]>([])
const notesLoading = ref(false)
const notesLoadingMore = ref(false)
const notesCursor = ref<string | null>(null)
const notesHasMore = ref(false)
const noteBodies = ref<Record<string, string>>({})
const notePreviewLoading = ref<Record<string, boolean>>({})
let notesSeq = 0

const selectedIds = ref<string[]>([])
const preview = ref<MaterialPreviewResponse | null>(null)
const previewLoading = ref(false)
const lockLoading = ref(false)
const snapshot = ref<MaterialSnapshot | null>(null)
let previewSeq = 0

async function loadNotes(reset = true): Promise<void> {
  const seq = ++notesSeq
  const authSnap = captureAuthScope()
  const tokenBefore = getToken()
  if (reset) notesLoading.value = true
  else notesLoadingMore.value = true
  try {
    const res = await listPersonalNotes({ limit: 20, cursor: reset ? undefined : notesCursor.value ?? undefined })
    if (!isAuthScopeCurrent(authSnap) || getToken() !== tokenBefore || seq !== notesSeq) return
    const items = (res.items ?? []) as RealNoteSummary[]
    notes.value = reset ? items : mergeById(notes.value, items)
    notesCursor.value = res.next_cursor ?? null
    notesHasMore.value = !!res.next_cursor
  } catch (err) {
    if (isAuthScopeCurrent(authSnap) && getToken() === tokenBefore && seq === notesSeq) showError(err)
  } finally {
    if (seq === notesSeq) {
      notesLoading.value = false
      notesLoadingMore.value = false
    }
  }
}

async function previewNoteBody(noteId: string): Promise<void> {
  if (noteBodies.value[noteId] != null) {
    const next = { ...noteBodies.value }
    delete next[noteId]
    noteBodies.value = next
    return
  }
  const authSnap = captureAuthScope()
  const tokenBefore = getToken()
  notePreviewLoading.value = { ...notePreviewLoading.value, [noteId]: true }
  try {
    const detail = await getPersonalNote(noteId)
    if (!isAuthScopeCurrent(authSnap) || getToken() !== tokenBefore) return
    if ('current_revision' in detail) {
      noteBodies.value = { ...noteBodies.value, [noteId]: detail.current_revision.body }
    }
  } catch (err) {
    if (isAuthScopeCurrent(authSnap) && getToken() === tokenBefore) showError(err)
  } finally {
    if (isAuthScopeCurrent(authSnap) && getToken() === tokenBefore) {
      const next = { ...notePreviewLoading.value }
      delete next[noteId]
      notePreviewLoading.value = next
    }
  }
}

function toggleNote(id: string): void {
  if (snapshot.value) return
  if (selectedIds.value.includes(id)) selectedIds.value = selectedIds.value.filter((x) => x !== id)
  else selectedIds.value = [...selectedIds.value, id]
  preview.value = null
  errorMessage.value = ''
}

async function handlePreview(): Promise<void> {
  if (!selectedIds.value.length) {
    errorMessage.value = '至少选择一条素材，空选择不会扩为整库'
    return
  }
  errorMessage.value = ''
  const seq = ++previewSeq
  const tokenBefore = getToken()
  const authSnap = captureAuthScope()
  previewLoading.value = true
  try {
    const res = await previewPersonalNoteMaterials({ include_note_ids: [...selectedIds.value], order: 'asc' })
    if (!identityStillCurrent(tokenBefore, authSnap) || seq !== previewSeq) return
    preview.value = res
  } catch (err) {
    if (identityStillCurrent(tokenBefore, authSnap) && seq === previewSeq) showError(err)
  } finally {
    if (identityStillCurrent(tokenBefore, authSnap) && seq === previewSeq) previewLoading.value = false
  }
}

async function handleLockAndCreate(): Promise<void> {
  if (!preview.value) return
  errorMessage.value = ''
  const tokenBefore = getToken()
  const authSnap = captureAuthScope()
  lockLoading.value = true
  try {
    const snapRes = await createMaterialSnapshot({
      client_request_id: newClientRequestId('snap'),
      purpose: 'writing',
      selection_mode: 'include_ids',
      selection: { include_note_ids: [...selectedIds.value] },
      expected_selection_sha256: preview.value.selection_sha256
    })
    if (!identityStillCurrent(tokenBefore, authSnap)) return
    snapshot.value = snapRes.snapshot

    const created = await createWriting({
      client_request_id: newClientRequestId('write'),
      snapshot_id: snapRes.snapshot.id,
      title: `真实创作 ${new Date().toLocaleString('zh-CN', { hour12: false })}`
    })
    if (!identityStillCurrent(tokenBefore, authSnap)) return
    currentWritingId.value = created.writing.id
    writeStoredWritingId(authScope.value, created.writing.id)
    await loadDetail(created.writing.id)
    currentStep.value = 'outline'
  } catch (err) {
    if (identityStillCurrent(tokenBefore, authSnap)) showError(err)
  } finally {
    if (identityStillCurrent(tokenBefore, authSnap)) lockLoading.value = false
  }
}

// ---------------------------------------------------------------------------
// 作品详情与版本状态
// ---------------------------------------------------------------------------
const detail = ref<WritingDetail | null>(null)
const currentWritingId = ref<string | null>(null)
const expectedVersion = ref<number | null>(null)
let detailSeq = 0

const outlineVersionNo = ref<number | null>(null)
const outlineVersionId = ref<string | null>(null)
const outlineParagraphs = ref<WritingParagraph[]>([])
const outlineLoaded = ref(false)
const outlineDirty = ref(false)
const outlineSaving = ref(false)
const outlineSaveFailed = ref(false)
const confirming = ref(false)
const confirmationMessage = ref('')
const outlineNotice = ref('')
const outlineRevision = ref(0)
const outlineLoadToken = ref(0)
let outlineReqSeq = 0
/** R10-3：提纲保存失败后，同一冻结意图重试复用 client_request_id。 */
let failedOutlineIntent: SaveIntent | null = null

const editVersionNo = ref<number | null>(null)
const editBaseVersionId = ref<string | null>(null)
const editBaseVersionNo = ref<number | null>(null)
const editTitle = ref('')
const editParagraphs = ref<WritingParagraph[]>([])
const editDirty = ref(false)
const versionSaving = ref(false)
const editSaveFailed = ref(false)
const editNotice = ref('')
const exportNotice = ref('')
const editRevision = ref(0)
const editLoadToken = ref(0)
let versionReqSeq = 0
/** R10-3：定稿保存失败后，同一冻结意图（载荷未变）重试复用请求身份。 */
let failedVersionIntent: SaveIntent | null = null

const sourceMap = ref<WritingSourceMapResponse | null>(null)
const sourceLoading = ref(false)
let sourceSeq = 0

const cleanupBusy = ref(false)
const cleanupConfirm = ref<DerivedCleanupDecision | null>(null)
const cleanupError = ref('')
const cleanupPreview = ref<DerivedCleanupPreview | null>(null)
const cleanupPreviewLoading = ref(false)
let cleanupPreviewSeq = 0

// R7：409 source_invalidated 决策面板状态（保留草稿，不自动重拼旧来源）。
interface SourceLockState {
  writingId: string
  code: string
  message: string
  status: string
  snapshotValid: boolean | null
  recoveryRequired: boolean
  availableActions: string[]
  draftTitle: string
  draftParagraphs: string[]
}
const sourceLock = ref<SourceLockState | null>(null)
const sourceLockDismissed = ref(false)
const sourceLockError = ref('')
const lockBusy = ref(false)
const lockKeepConfirm = ref(false)
const lockReloadConfirm = ref(false)
const lockRecoverConfirm = ref(false)
const independentKeepReady = ref(false)

const errorMessage = ref('')
const busy = computed(
  () => previewLoading.value || lockLoading.value || outlineSaving.value || confirming.value || versionSaving.value || cleanupBusy.value
)
const isDirty = computed(() => outlineDirty.value || editDirty.value)

const showCleanupPanel = computed(() => {
  const status = detail.value?.writing.derived_cleanup_status ?? 'none'
  return (
    ['pending_decision', 'failed', 'pending'].includes(status) ||
    !!detail.value?.writing.preservation_decision ||
    status === 'cleaned'
  )
})
const cleanupStatus = computed(() => detail.value?.writing.derived_cleanup_status ?? 'none')
const cleanupImpact = computed(() => {
  const unavailable = (sourceMap.value?.items ?? []).reduce(
    (sum, item) => sum + (item.source_links ?? []).filter((link) => link.available === false).length,
    0
  )
  const pendingReview = editParagraphs.value.filter((p) =>
    ['pending_review', 'rewritten_pending_review'].includes(String(p.review?.status ?? ''))
  ).length
  const parts: string[] = []
  if (unavailable) parts.push(`${unavailable} 条来源链接已失效`)
  if (pendingReview) parts.push(`${pendingReview} 段改写待核对`)
  return parts.join('；')
})
const cleanupTechnicalDetail = computed(() => {
  const writing = detail.value?.writing
  if (!writing) return ''
  return JSON.stringify(
    {
      status: writing.derived_cleanup_status,
      attempts: writing.derived_cleanup_attempts,
      last_error: writing.derived_cleanup_last_error,
      decision: writing.preservation_decision,
      detail: writing.derived_cleanup_detail
    },
    null,
    2
  )
})

// ---------------------------------------------------------------------------
// VIS-P3：面向普通视图的保存/来源状态（技术字段收进折叠详情）
// ---------------------------------------------------------------------------
const STATUS_TONE = {
  saved: 'bg-success-soft text-success-content',
  dirty: 'bg-warning-soft text-warning-content',
  saving: 'bg-info-soft text-primary-600',
  failed: 'bg-danger-soft text-danger-content',
  idle: 'bg-surface-subtle text-content-secondary'
} as const

const editSaveStatus = computed<{ label: string; tone: string }>(() => {
  if (sourceLock.value && !sourceLockDismissed.value) return { label: '来源失效，无法写入', tone: STATUS_TONE.failed }
  if (versionSaving.value) return { label: '保存中…', tone: STATUS_TONE.saving }
  if (editSaveFailed.value) return { label: '保存失败，可重试', tone: STATUS_TONE.failed }
  if (editDirty.value) return { label: '未保存', tone: STATUS_TONE.dirty }
  if (detail.value) return { label: '已保存', tone: STATUS_TONE.saved }
  return { label: '未载入', tone: STATUS_TONE.idle }
})

const outlineSaveStatus = computed<{ label: string; tone: string }>(() => {
  if (sourceLock.value && !sourceLockDismissed.value) return { label: '来源失效，无法写入', tone: STATUS_TONE.failed }
  if (confirming.value) return { label: '确认中…', tone: STATUS_TONE.saving }
  if (outlineSaving.value) return { label: '保存中…', tone: STATUS_TONE.saving }
  if (outlineSaveFailed.value) return { label: '保存失败，可重试', tone: STATUS_TONE.failed }
  if (outlineDirty.value) return { label: '未保存', tone: STATUS_TONE.dirty }
  if (outlineLoaded.value) return { label: '已保存', tone: STATUS_TONE.saved }
  return { label: '未载入', tone: STATUS_TONE.idle }
})

function lineageStatusOf(value: unknown): string {
  if (!value || typeof value !== 'object') return ''
  const record = value as Record<string, unknown>
  const direct = record.lineage_status ?? record.lineageState ?? record.lineage_state
  if (typeof direct === 'string' && direct) return direct
  const nested = record.lineage as unknown
  if (nested && typeof nested === 'object') {
    const nestedRecord = nested as Record<string, unknown>
    const nestedStatus = nestedRecord.status ?? nestedRecord.lineage_status
    if (typeof nestedStatus === 'string' && nestedStatus) return nestedStatus
  }
  return ''
}

function linkLineageNeedsReview(link: WritingSourceLink, item?: WritingSourceMapItem): boolean {
  return lineageStatusOf(link) === 'needs_review' || (!!item && lineageStatusOf(item) === 'needs_review')
}

function itemLineageNeedsReview(item: WritingSourceMapItem): boolean {
  return lineageStatusOf(item) === 'needs_review'
}

const sourceAvailability = computed(() => {
  const links = (sourceMap.value?.items ?? []).flatMap((item) => item.source_links ?? [])
  let available = 0
  let invalid = 0
  let review = 0
  for (const link of links) {
    if (linkLineageNeedsReview(link)) review += 1
    else if (link.available === false) invalid += 1
    else available += 1
  }
  const independent =
    detail.value?.writing.preservation_decision === 'keep_independent' ||
    cleanupStatus.value === 'preserved' ||
    cleanupStatus.value === 'kept_independent'
  return { available, invalid, review, independent, total: links.length }
})

const sourceAvailabilityText = computed(() => {
  const summary = sourceAvailability.value
  const parts: string[] = []
  if (summary.available) parts.push(`可用 ${summary.available}`)
  if (summary.invalid) parts.push(`已失效 ${summary.invalid}`)
  if (summary.review) parts.push(`待核对 ${summary.review}`)
  if (summary.independent) parts.push('独立保留')
  if (!parts.length) return ''
  return parts.join(' · ')
})

// R7 决策弹窗：动作与草稿摘要。
function sourceLockHasAction(action: string): boolean {
  return !!sourceLock.value?.availableActions.includes(action)
}

const sourceLockDraftText = computed(() => {
  const lock = sourceLock.value
  if (!lock) return ''
  return [lock.draftTitle ? `标题：${lock.draftTitle}` : '标题：（空）', '', ...lock.draftParagraphs].join('\n')
})

/** R10-3：一次保存意图的冻结载荷与请求身份；载荷不变的重试复用同一 client_request_id。 */
interface SaveIntent {
  requestId: string
  writingId: string
  expectedVersion: number
  baseVersionId: string | null
  title: string | null
  paragraphs: WritingParagraph[]
  fingerprint: string
}

function fingerprintSaveIntent(input: {
  writingId: string
  expectedVersion: number
  baseVersionId: string | null
  title: string | null
  paragraphs: WritingParagraph[]
}): string {
  return JSON.stringify({
    w: input.writingId,
    e: input.expectedVersion,
    b: input.baseVersionId,
    t: input.title,
    p: serializeParagraphs(input.paragraphs)
  })
}

function formatDate(value?: string): string {
  if (!value) return ''
  try {
    return new Intl.DateTimeFormat('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }).format(new Date(value))
  } catch {
    return value
  }
}

/**
 * 过期保护（R10-4）：只以账号代次（authScope/generation）判定旧响应。
 * 同账号 token 轮换（刷新续期，getToken 值变化但账号未变）不应使在途保存
 * 永久锁死；真正换号/退出时 isAuthScopeCurrent 为 false，旧响应不得落入新账号。
 * tokenBefore 参数保留以兼容既有调用点，不再参与判定。
 */
function identityStillCurrent(_tokenBefore: string | null, authSnap: AuthScopeSnapshot): boolean {
  return isAuthScopeCurrent(authSnap)
}

function showError(err: unknown): void {
  const normalized = normalizeWritingError(err)
  errorMessage.value = `[${normalized.code}] ${normalized.message}`
}

function cloneParagraphs(paragraphs: WritingParagraph[] | null | undefined): WritingParagraph[] {
  return JSON.parse(JSON.stringify(paragraphs ?? [])) as WritingParagraph[]
}

function paragraphSignature(paragraphs: WritingParagraph[]): string {
  return JSON.stringify(paragraphs.map((p) => [p.paragraph_id ?? null, p.role, p.text]))
}

function serializeParagraphs(paragraphs: WritingParagraph[]) {
  // R20：逐段采纳的权威来源定位 source_version_id 随保存载荷发送；
  // 不发送 source_version_no/客户端 quote/citation 作为权威（后端自行核验）。
  return paragraphs.map((p) => {
    const serialized: {
      paragraph_id?: string
      role: WritingParagraph['role']
      text: string
      source_version_id?: string
    } = { paragraph_id: p.paragraph_id, role: p.role, text: p.text }
    if (p.source_version_id) serialized.source_version_id = p.source_version_id
    return serialized
  })
}

function provenanceLabel(value?: string): string {
  const labels: Record<string, string> = {
    auto_heading: '自动标题',
    auto_excerpt: '自动摘录',
    rewritten_pending_review: '改写待核对',
    user: '用户撰写',
    user_stated: '用户自述'
  }
  if (!value) return ''
  // P3C：未知枚举不在普通视图直接外露，原始值保留在段落技术详情中。
  return labels[value] ?? '来源标记'
}

function reviewStatusLabel(value?: string | null): string {
  const labels: Record<string, string> = {
    pending_decision: '待决定',
    pending_review: '待核对',
    auto_heading: '自动标题',
    auto_excerpt: '自动摘录',
    user_edit: '用户改写',
    user: '用户撰写',
    user_stated: '用户自述',
    rewritten_pending_review: '改写待核对'
  }
  if (!value) return ''
  // P3C：未知状态/来源统一中文兜底，原始枚举可在技术详情查看。
  return labels[value] ?? '待核对'
}

/** P3C：段落角色普通视图中文化；未知角色统一显示“段落”，原始枚举只进技术详情。 */
function paragraphRoleLabel(value?: string | null): string {
  const labels: Record<string, string> = {
    heading: '标题',
    title: '标题',
    subtitle: '副标题',
    paragraph: '正文',
    quote: '引用',
    list_item: '列表项'
  }
  if (!value) return '正文'
  return labels[value] ?? '段落'
}

/** P3C：版本类型普通视图中文化（原始 kind 保留在版本技术详情）。 */
function versionKindLabel(value?: string | null): string {
  const labels: Record<string, string> = {
    outline: '提纲版本',
    final: '定稿',
    draft: '生成草稿',
    manual: '手动版本'
  }
  if (!value) return '版本'
  return labels[value] ?? '版本'
}

/** P3C：版本变体普通视图中文化（原始 variant 保留在版本技术详情）。 */
function versionVariantLabel(value?: string | null): string {
  const labels: Record<string, string> = {
    none: '无变体',
    manual: '手动定稿',
    original_voice: '原创原声',
    literary_prose: '文艺散文'
  }
  if (!value) return '默认变体'
  return labels[value] ?? '默认变体'
}

function cleanupStatusLabel(status: string): string {
  const labels: Record<string, string> = {
    none: '无待处理',
    pending: '清理中',
    pending_decision: '待决定',
    cleaned: '已清理',
    failed: '清理失败',
    preserved: '已独立保留'
  }
  return labels[status] ?? status
}

// ---------------------------------------------------------------------------
// 打开作品：先详情，再分别载入最新提纲与最新定稿（空态处理）
// ---------------------------------------------------------------------------
async function openWriting(writingId: string): Promise<void> {
  currentWritingId.value = writingId
  writeStoredWritingId(authScope.value, writingId)
  try {
    await loadDetail(writingId)
    const outlineExists = outlineVersionNo.value != null
    currentStep.value = outlineExists ? 'outline' : 'edit'
  } catch (err) {
    clearStoredWritingId(authScope.value)
    if (identityStillCurrent(getToken(), captureAuthScope())) showError(err)
  }
}

async function loadDetail(writingId: string): Promise<WritingDetail | null> {
  const seq = ++detailSeq
  const authSnap = captureAuthScope()
  const tokenBefore = getToken()
  const detailRes = await getWritingDetail(writingId)
  if (!identityStillCurrent(tokenBefore, authSnap) || seq !== detailSeq || currentWritingId.value !== writingId) {
    return null
  }
  detail.value = detailRes
  expectedVersion.value = detailRes.current_version
  // 切换/重新打开作品：清理上一作品的生成版本台账与冲突提示（面板自身也按 writingId 重置）。
  genLatestVersionNo.value = null
  latestGenBatchId.value = null
  adoptedOrigins.value = []
  versionConflict.value = false
  adoptionNotice.value = ''
  adoptionRetryable.value = false
  void loadCleanupPreview()
  await Promise.all([
    loadLatestOutline(detailRes, seq, authSnap, tokenBefore),
    loadEditBase(detailRes, seq, authSnap, tokenBefore)
  ])
  return detailRes
}

/** 保存成功后的后台刷新：只更新详情/版本摘要/乐观锁，不覆盖编辑器（调用方负责对账）。 */
async function refreshDetailQuiet(writingId: string, authSnap: AuthScopeSnapshot, tokenBefore: string | null): Promise<void> {
  const seq = ++detailSeq
  try {
    const res = await getWritingDetail(writingId)
    if (!identityStillCurrent(tokenBefore, authSnap) || seq !== detailSeq || currentWritingId.value !== writingId) return
    detail.value = res
    expectedVersion.value = res.current_version
  } catch {
    // 后台摘要刷新失败不影响已成功的保存结果。
  }
}

async function loadLatestOutline(
  detailRes: WritingDetail,
  parentSeq: number,
  authSnap: AuthScopeSnapshot,
  tokenBefore: string | null
): Promise<void> {
  const summaries = (detailRes.versions_summary ?? [])
    .filter((v) => v.kind === 'outline')
    .sort((a, b) => b.version - a.version)
  const latest = summaries[0]
  outlineLoaded.value = true
  if (!latest) {
    outlineVersionNo.value = null
    outlineVersionId.value = null
    outlineParagraphs.value = []
    outlineDirty.value = false
    outlineRevision.value = 0
    outlineLoadToken.value += 1
    return
  }
  const seq = ++outlineReqSeq
  try {
    const res = await getWritingVersion(detailRes.writing.id, latest.version)
    if (!identityStillCurrent(tokenBefore, authSnap) || seq !== outlineReqSeq || parentSeq !== detailSeq) return
    const version = res.version
    outlineVersionNo.value = version.version
    outlineVersionId.value = pickVersionId(version) ?? latest.id
    outlineParagraphs.value = cloneParagraphs(version.paragraphs)
    outlineDirty.value = false
    outlineRevision.value = 0
    outlineLoadToken.value += 1
  } catch (err) {
    if (identityStillCurrent(tokenBefore, authSnap) && seq === outlineReqSeq) showError(err)
  }
}

async function loadEditBase(
  detailRes: WritingDetail,
  parentSeq: number,
  authSnap: AuthScopeSnapshot,
  tokenBefore: string | null
): Promise<void> {
  const current = detailRes.current_version_detail
  if (current && current.kind === 'final') {
    if (parentSeq === detailSeq) applyEditVersion(current, detailRes)
    return
  }
  const latestFinal = (detailRes.versions_summary ?? [])
    .filter((v) => v.kind === 'final')
    .sort((a, b) => b.version - a.version)[0]
  if (latestFinal) {
    const seq = ++versionReqSeq
    try {
      const res = await getWritingVersion(detailRes.writing.id, latestFinal.version)
      if (!identityStillCurrent(tokenBefore, authSnap) || seq !== versionReqSeq || parentSeq !== detailSeq) return
      applyEditVersion(res.version, detailRes)
    } catch (err) {
      if (identityStillCurrent(tokenBefore, authSnap) && seq === versionReqSeq) showError(err)
    }
    return
  }
  if (current && parentSeq === detailSeq) {
    applyEditVersion(current, detailRes)
    return
  }
  editVersionNo.value = null
  editBaseVersionId.value = null
  editBaseVersionNo.value = null
  editTitle.value = ''
  editParagraphs.value = []
  editDirty.value = false
  editRevision.value = 0
  editLoadToken.value += 1
}

function applyEditVersion(version: WritingVersion, detailRes?: WritingDetail): void {
  editVersionNo.value = version.version
  editBaseVersionId.value = pickVersionId(version)
  editBaseVersionNo.value = version.version
  editTitle.value = version.title ?? detailRes?.writing.title ?? ''
  editParagraphs.value = cloneParagraphs(version.paragraphs)
  editDirty.value = false
  editRevision.value = 0
  editLoadToken.value += 1
  void loadSourceMap(version.version)
}

// ---------------------------------------------------------------------------
// B2b-03 模拟生成双版本：采纳段落 / 整版装载 / 来源失效联动 R7
// ---------------------------------------------------------------------------
/**
 * R15：生成批次成功终态。批次产生 v4/v5 等新版本后，立即刷新作品详情与乐观锁最新版本号，
 * 避免随后保存仍发旧 expected_version=3 触发 409；刷新失败时用批次摘要最大版本号兜底。
 */
async function handleGenTerminal(payload: {
  batch: GenerateBatch
  versions_summary?: WritingVersionSummary[]
}): Promise<void> {
  const writingId = currentWritingId.value
  if (!writingId) return
  const authSnap = captureAuthScope()
  const tokenBefore = getToken()
  const drafts = (payload.versions_summary ?? []).filter((item) => item.kind === 'draft')
  const maxDraftNo = drafts.reduce((max, item) => Math.max(max, Number(item.version) || 0), 0)
  // R19：先刷新详情；等待期间切作品/切号/卸载则丢弃批次版本号，不写当前页面。
  await refreshDetailQuiet(writingId, authSnap, tokenBefore)
  if (
    disposed ||
    !isAuthScopeCurrent(authSnap) ||
    currentWritingId.value !== writingId
  ) {
    return
  }
  latestGenBatchId.value = payload.batch?.id ?? null
  if (maxDraftNo > 0) {
    genLatestVersionNo.value = Math.max(genLatestVersionNo.value ?? 0, maxDraftNo)
    expectedVersion.value = Math.max(expectedVersion.value ?? 0, maxDraftNo)
  }
}

// ---------------------------------------------------------------------------
// R19：采纳动作上下文绑定（账号代次/作品/提纲/批次/底稿/编辑会话）与迟到结果作废
// ---------------------------------------------------------------------------
interface AdoptionContext {
  actionId: number
  mountGeneration: number
  authSnap: AuthScopeSnapshot
  writingId: string
  outlineVersionId: string | null
  outlineSha: string | null
  outlineRevision: number
  batchId: string | null
  baseVersionId: string | null
  editorSession: number
  editRevision: number
}

type AdoptionInvalidReason =
  | 'disposed'
  | 'auth'
  | 'writing'
  | 'session'
  | 'base'
  | 'outline'
  | 'outline_binding'
  | 'batch'
  | 'edited'
  | 'source_invalid'
  | 'source_cleaned'
  | 'cleanup_failed'
  | 'cleanup_pending'

type AdoptionValidity = { ok: true } | { ok: false; reason: AdoptionInvalidReason }

function captureAdoptionContext(batchId: string | null): AdoptionContext {
  return {
    actionId: ++adoptionActionSeq,
    mountGeneration: currentMountGeneration,
    authSnap: captureAuthScope(),
    writingId: currentWritingId.value ?? '',
    outlineVersionId: outlineVersionId.value,
    outlineSha: detail.value?.confirmation?.outline_sha256 ?? null,
    outlineRevision: outlineRevision.value,
    batchId,
    baseVersionId: editBaseVersionId.value,
    editorSession: editLoadToken.value,
    editRevision: editRevision.value
  }
}

/**
 * 每个 await 之后、任何编辑器写入/台账追加/保存载荷构造前调用。
 * 仅同账号、同作品、同编辑会话（含离开后重进）、同底稿/提纲/批次且等待期间无新编辑才放行。
 */
function evaluateAdoptionContext(ctx: AdoptionContext): AdoptionValidity {
  if (disposed || ctx.mountGeneration !== currentMountGeneration) return { ok: false, reason: 'disposed' }
  if (!isAuthScopeCurrent(ctx.authSnap)) return { ok: false, reason: 'auth' }
  if (currentWritingId.value !== ctx.writingId) return { ok: false, reason: 'writing' }
  if (editLoadToken.value !== ctx.editorSession) return { ok: false, reason: 'session' }
  if (editBaseVersionId.value !== ctx.baseVersionId) return { ok: false, reason: 'base' }
  if (
    outlineVersionId.value !== ctx.outlineVersionId ||
    outlineRevision.value !== ctx.outlineRevision
  ) {
    return { ok: false, reason: 'outline' }
  }
  // 手工/旧测试 emit 可能不带 batchId（null），此时跳过批次身份比对；真实面板始终携带。
  if (ctx.batchId && latestGenBatchId.value !== ctx.batchId) return { ok: false, reason: 'batch' }
  if (editRevision.value !== ctx.editRevision) return { ok: false, reason: 'edited' }
  return { ok: true }
}

/**
 * R19 追加：详情响应本身的来源授权/清理/提纲绑定安全检查。
 * 本地身份一致不代表来源仍有效（标签页 B 删除笔记/撤回授权/清理完成）。
 * 仅检查服务端返回的受控字段，提示文案不回显旧稿正文或 provider 原文。
 */
function evaluateDetailSourceSafety(res: WritingDetail, ctx: AdoptionContext): AdoptionValidity {
  const responseWritingId = res.writing?.id
  if (responseWritingId && responseWritingId !== ctx.writingId) {
    return { ok: false, reason: 'writing' }
  }
  const validity = res.snapshot_validity
  if (validity && validity.valid === false) {
    return { ok: false, reason: 'source_invalid' }
  }
  const cleanupStatus = res.writing?.derived_cleanup_status
  const preservationDecision = res.writing?.preservation_decision
  if (cleanupStatus === 'cleaned') return { ok: false, reason: 'source_cleaned' }
  if (cleanupStatus === 'failed') return { ok: false, reason: 'cleanup_failed' }
  // 清理进行中/待决策默认阻断；仅当作品已有明确 keep_independent 独立保留授权时放行（仍受上面快照有效性约束）。
  if (
    (cleanupStatus === 'pending' || cleanupStatus === 'pending_decision') &&
    preservationDecision !== 'keep_independent'
  ) {
    return { ok: false, reason: 'cleanup_pending' }
  }
  // 提纲确认绑定：仅在采纳开始时存在 confirmation 绑定（sha）时强校验，兼容无 confirmation 对象的旧夹具。
  if (ctx.outlineSha) {
    const confirmation = res.confirmation
    if (
      !confirmation ||
      confirmation.outline_version_id !== ctx.outlineVersionId ||
      (confirmation.outline_sha256 && confirmation.outline_sha256 !== ctx.outlineSha)
    ) {
      return { ok: false, reason: 'outline_binding' }
    }
  }
  return { ok: true }
}

function adoptionStaleMessage(reason: AdoptionInvalidReason): string {
  switch (reason) {
    case 'session':
    case 'base':
      return '采纳等待期间编辑底稿已重新载入（或离开作品后重新进入），为避免旧稿写入新编辑器，本次采纳已作废；请重新选择草稿后采纳。'
    case 'outline':
      return '采纳等待期间提纲或确认版本发生变化，旧批次结果已过期，本次采纳已作废；请按最新提纲重新生成后采纳。'
    case 'outline_binding':
      return '服务端返回的提纲确认版本与当前提纲不一致，旧批次结果不能装入；请按最新提纲重新生成并确认后再采纳。'
    case 'batch':
      return '采纳等待期间生成批次已更新，旧批次草稿已失效，本次采纳已作废；请以最新批次结果重新采纳。'
    case 'edited':
      return '采纳刷新期间检测到你正在编辑，为避免覆盖输入，本次采纳已取消；你的内容已完整保留，请稍后重试采纳。'
    case 'source_invalid':
      return '素材来源已失效（快照校验未通过，或笔记/授权已被删除、撤回），本次采纳已作废；当前手工编辑已保留，旧生成稿不会装入。请重新确认素材与授权后再试。'
    case 'source_cleaned':
      return '相关来源已被清理完成，撤回前的缓存草稿不能装入编辑器；你的手工输入已保留，可在来源恢复后重新生成并采纳。'
    case 'cleanup_failed':
      return '来源清理失败，为避免装入失效内容，本次采纳已作废；请先处理清理问题或稍后重试。'
    case 'cleanup_pending':
      return '来源清理或决策仍在进行中，本次采纳暂不可用；请完成清理决策，或在确认独立保留授权后重试。'
    default:
      return '采纳上下文已变化，本次采纳已作废，旧草稿不会写入当前编辑器；请重新操作。'
  }
}

/** 失效收尾：切号/卸载不写当前账号状态（账号切换提示由 watcher 统一给出）；其余在当前页给中性可重试提示。 */
function reportAdoptionStale(ctx: AdoptionContext, reason: AdoptionInvalidReason): void {
  if (disposed || reason === 'disposed' || reason === 'auth') return
  if (reason === 'writing') {
    // 同账号切到其他作品：提示不含旧稿正文/段落 id，避免旧内容进入新页面文案。
    adoptionRetryable.value = true
    adoptionNotice.value =
      '采纳刷新完成前你已切换到其他作品：旧作品的生成草稿未写入当前作品，也不会进入保存载荷。请回到原作品重新采纳，或在当前作品重新生成。'
    return
  }
  if (!isAuthScopeCurrent(ctx.authSnap) || currentWritingId.value !== ctx.writingId) return
  adoptionRetryable.value = true
  adoptionNotice.value = adoptionStaleMessage(reason)
}

function reportAdoptionFailed(ctx: AdoptionContext): void {
  if (disposed || !isAuthScopeCurrent(ctx.authSnap) || currentWritingId.value !== ctx.writingId) return
  adoptionRetryable.value = true
  adoptionNotice.value =
    '采纳前刷新作品版本失败，当前编辑内容已原样保留，未套用任何旧草稿；请检查网络后重新点击采纳。'
}

type SyncGenerationResult =
  | { status: 'ok'; detail: WritingDetail }
  | { status: 'stale'; reason: AdoptionInvalidReason | 'no-writing' }
  | { status: 'failed'; error: unknown }

/** R15/R19：采纳前权威详情刷新；返回明确结果，调用方必须按结果决定是否写入，禁止刷新失败仍套用旧稿。 */
async function syncGenerationVersions(ctx: AdoptionContext): Promise<SyncGenerationResult> {
  const writingId = ctx.writingId
  if (!writingId) return { status: 'stale', reason: 'no-writing' }
  try {
    const res = await getWritingDetail(writingId)
    const validity = evaluateAdoptionContext(ctx)
    if (!validity.ok) return { status: 'stale', reason: validity.reason }
    // R19 追加：本地身份一致后仍需核验服务端来源授权/清理/提纲绑定，失效详情不得写入。
    const safety = evaluateDetailSourceSafety(res, ctx)
    if (!safety.ok) return { status: 'stale', reason: safety.reason }
    detail.value = res
    expectedVersion.value = res.current_version
    const maxNo = (res.versions_summary ?? []).reduce(
      (max, item) => Math.max(max, Number(item.version) || 0),
      0
    )
    if (maxNo > 0) genLatestVersionNo.value = Math.max(genLatestVersionNo.value ?? 0, maxNo)
    return { status: 'ok', detail: res }
  } catch (error) {
    const validity = evaluateAdoptionContext(ctx)
    if (!validity.ok) return { status: 'stale', reason: validity.reason }
    return { status: 'failed', error }
  }
}

function handleGenAdopt(payload: {
  paragraphs: WritingParagraph[]
  variant: string
  batchId?: string | null
  sourceVersionId?: string | null
  sourceVersionNo?: number | null
}): void {
  const ctx = captureAdoptionContext(payload.batchId ?? null)
  adoptionNotice.value = ''
  adoptionRetryable.value = false
  void (async () => {
    const sync = await syncGenerationVersions(ctx)
    if (sync.status === 'stale') {
      reportAdoptionStale(ctx, sync.reason === 'no-writing' ? 'writing' : sync.reason)
      return
    }
    if (sync.status === 'failed') {
      reportAdoptionFailed(ctx)
      return
    }
    // await 后、构造任何写入前再次复核。
    const afterSync = evaluateAdoptionContext(ctx)
    if (!afterSync.ok) {
      reportAdoptionStale(ctx, afterSync.reason)
      return
    }
    // 非破坏式追加到当前编辑底稿；未采纳段落不会写入，保存仍走既有 R7/R10 保护。
    // R15：逐段追加保留原编辑底稿身份（editBaseVersionId 不变），不把父版本指向未纳入的服务器草稿；
    // 同 paragraph_id 去重，避免两变体同 ID 或重复采纳造成重复段落/ID 冲突。
    const existingIds = new Set(
      editParagraphs.value.map((paragraph) => paragraph.paragraph_id).filter(Boolean) as string[]
    )
    const fresh: WritingParagraph[] = []
    let skippedDuplicate = 0
    for (const paragraph of payload.paragraphs) {
      const pid = paragraph.paragraph_id
      if (pid && existingIds.has(pid)) {
        skippedDuplicate += 1
        continue
      }
      if (pid) existingIds.add(pid)
      const clonedParagraph = cloneParagraphs([paragraph])[0]
      if (clonedParagraph) {
        // R20：逐段来源定位以面板实际点选草稿版本为准；手工 emit 缺省时回退段落自带字段，禁止用最大版本号猜。
        const sourceVersionId =
          payload.sourceVersionId ??
          (typeof paragraph.source_version_id === 'string' ? paragraph.source_version_id : null)
        const sourceVersionNo =
          payload.sourceVersionNo ??
          (typeof paragraph.source_version_no === 'number' ? paragraph.source_version_no : null)
        if (sourceVersionId) clonedParagraph.source_version_id = sourceVersionId
        if (sourceVersionNo != null) clonedParagraph.source_version_no = sourceVersionNo
        fresh.push(clonedParagraph)
        adoptedOrigins.value.push({
          paragraphId: pid ?? null,
          variant: payload.variant,
          versionNo: sourceVersionNo ?? genLatestVersionNo.value,
          sourceVersionId,
          at: Date.now(),
          actionId: ctx.actionId
        })
      }
    }
    // 写入/台账提交前最后一次复核：旧异步完成回调不得写任何当前状态。
    const beforeCommit = evaluateAdoptionContext(ctx)
    if (!beforeCommit.ok) {
      // 已追加的台账条目属于本次作废动作，整体回滚，避免旧采纳记录残留。
      adoptedOrigins.value = adoptedOrigins.value.filter(
        (item) => item.actionId !== ctx.actionId
      )
      reportAdoptionStale(ctx, beforeCommit.reason)
      return
    }
    if (!fresh.length) {
      editNotice.value = '所选段落已存在于编辑底稿（按 paragraph_id 去重），未重复追加；请直接检查现有内容。'
      currentStep.value = 'edit'
      return
    }
    editParagraphs.value = [...editParagraphs.value, ...fresh]
    editDirty.value = true
    editSaveFailed.value = false
    versionConflict.value = false
    const variantLabel = payload.variant === 'literary_prose' ? '文艺散文' : '原创原声'
    editNotice.value =
      `已从${variantLabel}版本采纳 ${fresh.length} 段到编辑底稿（未采纳段落未写入，来源引用随段落保留）；` +
      `当前底稿父版本仍为 v${editBaseVersionNo.value ?? '默认最新'}，保存时乐观锁使用最新版本号 v${expectedVersion.value ?? '?'}。` +
      (skippedDuplicate ? ` 另有 ${skippedDuplicate} 段因 paragraph_id 已存在被跳过，未重复写入。` : '')
    currentStep.value = 'edit'
  })()
}

function handleGenEditDraft(
  version: WritingVersion,
  batchId?: string | null,
  sourceVersion?: { id: string | null; versionNo: number | null }
): void {
  const apply = (): void => {
    // 上下文在用户确认装载后、异步开始时绑定（守卫弹窗等待期间不占用动作身份）。
    const ctx = captureAdoptionContext(batchId ?? null)
    adoptionNotice.value = ''
    adoptionRetryable.value = false
    void (async () => {
      const sync = await syncGenerationVersions(ctx)
      if (sync.status === 'stale') {
        reportAdoptionStale(ctx, sync.reason === 'no-writing' ? 'writing' : sync.reason)
        return
      }
      if (sync.status === 'failed') {
        reportAdoptionFailed(ctx)
        return
      }
      // 整版装载会替换编辑器：等待期间用户有任何新输入（editRevision 变化）都不得覆盖。
      const validity = evaluateAdoptionContext(ctx)
      if (!validity.ok) {
        reportAdoptionStale(ctx, validity.reason)
        return
      }
      // 整版采纳：以对应服务器草稿版本作为编辑底稿（parent_version_id 指向该草稿），
      // 但乐观锁 expected_version 仍取服务端最新 current_version，二者职责不同，禁止盲目 +2。
      // R20：整版段落同样补实际草稿版本定位（面板已带则不覆盖），供保存载荷逐段溯源。
      const resolvedSourceId = sourceVersion?.id ?? version.id ?? null
      if (resolvedSourceId) {
        for (const paragraph of version.paragraphs ?? []) {
          if (!paragraph.source_version_id) paragraph.source_version_id = resolvedSourceId
        }
      }
      applyEditVersion(version)
      // 装载草稿相对于原编辑底稿属于新内容：标记 dirty，允许用户直接保存为定稿新版本。
      editDirty.value = true
      editRevision.value += 1
      if (genLatestVersionNo.value != null) {
        expectedVersion.value = Math.max(expectedVersion.value ?? 0, genLatestVersionNo.value)
      }
      versionConflict.value = false
      editNotice.value = `已将服务器草稿 v${version.version} 装载为编辑底稿（父版本指向该草稿）；保存时乐观锁使用最新版本号 v${expectedVersion.value ?? '?'}。`
      currentStep.value = 'edit'
    })()
  }
  if (editDirty.value) {
    openGuard('装载生成草稿会替换当前未保存的编辑内容，是否继续？', apply)
  } else {
    apply()
  }
}

/** R15：409 version_conflict 后只刷新乐观锁版本号，不覆盖用户编辑区。 */
async function reloadLockAfterConflict(): Promise<void> {
  const writingId = currentWritingId.value
  if (!writingId) return
  await refreshDetailQuiet(writingId, captureAuthScope(), getToken())
  versionConflict.value = false
  editNotice.value = '已刷新最新版本号；你的编辑内容与底稿父版本保持不变，可直接再次保存。若服务端仍拒绝父版本链，请先放弃修改并从最新版本恢复。'
}

function handleGenInvalidated(error: unknown): void {
  if (!currentWritingId.value) return
  const lock = buildSourceLock(error, currentWritingId.value, {
    title: editTitle.value,
    paragraphs: editParagraphs.value
  })
  if (lock) {
    openSourceLock(lock)
  } else {
    showError(error)
  }
}

function onEditInput(): void {
  editRevision.value += 1
  editDirty.value = true
  editSaveFailed.value = false
  // 用户继续输入后冲突提示可收起；保存时若仍冲突会再次提示。
  versionConflict.value = false
}

function onOutlineInput(): void {
  outlineRevision.value += 1
  outlineDirty.value = true
  outlineSaveFailed.value = false
}

// ---------------------------------------------------------------------------
// 提纲保存（冻结快照 + 晚到响应对账）
// ---------------------------------------------------------------------------
/** R10-3：同一冻结意图（载荷指纹未变）重试复用 requestId 与冻结载荷；内容变更才换新号。 */
function resolveSaveIntent(
  failed: SaveIntent | null,
  input: {
    writingId: string
    expectedVersion: number
    baseVersionId: string | null
    title: string | null
    paragraphs: WritingParagraph[]
  },
  prefix: string
): SaveIntent {
  const fingerprint = fingerprintSaveIntent(input)
  if (failed && failed.writingId === input.writingId && failed.fingerprint === fingerprint) {
    return failed
  }
  return { requestId: newClientRequestId(prefix), ...input, fingerprint }
}

/** R7：从 409 错误中提取 source_invalidated 决策载荷；非该错误返回 null。 */
function buildSourceLock(
  err: unknown,
  writingId: string,
  draft: { title: string; paragraphs: WritingParagraph[] }
): SourceLockState | null {
  const normalized = normalizeWritingError(err)
  const detailObject =
    normalized.rawDetail && typeof normalized.rawDetail === 'object'
      ? (normalized.rawDetail as Record<string, unknown>)
      : {}
  const code = normalized.code || String(detailObject.code ?? '')
  const isSourceLock =
    normalized.status === 409 &&
    (code === 'source_invalidated' ||
      detailObject.code === 'source_invalidated' ||
      detailObject.recovery_required === true ||
      (detailObject.snapshot_valid === false && Array.isArray(detailObject.available_actions)))
  if (!isSourceLock) return null
  const actions = Array.isArray(detailObject.available_actions)
    ? detailObject.available_actions.filter((action): action is string => typeof action === 'string')
    : []
  const rawStatus = detailObject.derived_cleanup_status
  return {
    writingId,
    code: code || 'source_invalidated',
    message: normalized.message || '来源已失效，无法写入旧稿。',
    status: typeof rawStatus === 'string' ? rawStatus : rawStatus ? String(rawStatus) : 'unknown',
    snapshotValid: typeof detailObject.snapshot_valid === 'boolean' ? detailObject.snapshot_valid : null,
    recoveryRequired: detailObject.recovery_required === true,
    availableActions: actions,
    draftTitle: draft.title,
    draftParagraphs: draft.paragraphs.map((paragraph) => paragraph.text ?? '')
  }
}

function openSourceLock(lock: SourceLockState): void {
  sourceLock.value = lock
  sourceLockDismissed.value = false
  sourceLockError.value = ''
  lockKeepConfirm.value = false
  lockReloadConfirm.value = false
  lockRecoverConfirm.value = false
  if (detail.value && lock.status && lock.status !== 'unknown') {
    detail.value = {
      ...detail.value,
      writing: { ...detail.value.writing, derived_cleanup_status: lock.status }
    }
  }
  void loadCleanupPreview()
}

async function handleSaveOutline(): Promise<void> {
  if (!detail.value || !outlineDirty.value || outlineSaving.value) return
  const writingId = detail.value.writing.id
  const intent = resolveSaveIntent(
    failedOutlineIntent,
    {
      writingId,
      expectedVersion: expectedVersion.value ?? detail.value.current_version,
      baseVersionId: outlineVersionId.value,
      title: detail.value.writing.title ?? null,
      paragraphs: cloneParagraphs(outlineParagraphs.value)
    },
    'outline'
  )
  const freeze = {
    ...intent,
    revision: outlineRevision.value,
    loadToken: outlineLoadToken.value,
    authSnap: captureAuthScope(),
    tokenBefore: getToken()
  }
  outlineSaving.value = true
  outlineSaveFailed.value = false
  try {
    const saved = await saveWritingOutline(writingId, {
      client_request_id: freeze.requestId,
      expected_version: freeze.expectedVersion,
      parent_version_id: freeze.baseVersionId ?? undefined,
      title: freeze.title ?? undefined,
      paragraphs: serializeParagraphs(freeze.paragraphs)
    })
    if (!identityStillCurrent(freeze.tokenBefore, freeze.authSnap)) return
    failedOutlineIntent = null
    outlineSaveFailed.value = false
    await refreshDetailQuiet(writingId, freeze.authSnap, freeze.tokenBefore)
    if (currentWritingId.value !== writingId || outlineLoadToken.value !== freeze.loadToken) return
    const unchanged =
      outlineRevision.value === freeze.revision &&
      paragraphSignature(outlineParagraphs.value) === paragraphSignature(freeze.paragraphs)
    if (unchanged) {
      const version = saved.version
      outlineVersionNo.value = version.version
      outlineVersionId.value = pickVersionId(version)
      outlineParagraphs.value = cloneParagraphs(version.paragraphs)
      outlineDirty.value = false
      outlineRevision.value = 0
      outlineLoadToken.value += 1
      confirmationMessage.value = `提纲 v${version.version} 已保存并持久化；修改后需重新确认。`
      outlineNotice.value = ''
    } else {
      outlineVersionNo.value = saved.version.version
      outlineVersionId.value = pickVersionId(saved.version)
      outlineDirty.value = true
      outlineNotice.value = `保存 v${saved.version.version} 期间的新修改已保留，可再次保存；当前未保存状态未被清除。`
    }
  } catch (err) {
    if (!identityStillCurrent(freeze.tokenBefore, freeze.authSnap)) return
    const lock = buildSourceLock(err, writingId, {
      title: detail.value?.writing.title ?? '',
      paragraphs: outlineParagraphs.value
    })
    if (lock) {
      openSourceLock(lock)
    } else {
      showError(err)
      outlineSaveFailed.value = true
    }
    // R10-3：失败保留冻结意图，同内容重试复用 request_id。
    failedOutlineIntent = intent
  } finally {
    if (identityStillCurrent(freeze.tokenBefore, freeze.authSnap)) outlineSaving.value = false
  }
}

async function handleConfirmOutline(): Promise<void> {
  if (!detail.value || confirming.value || outlineDirty.value || outlineVersionNo.value == null) return
  const writingId = detail.value.writing.id
  const versionNo = outlineVersionNo.value
  const loadToken = outlineLoadToken.value
  // R10-2：确认请求绑定点击时的内容摘要与编辑序号，响应回来后据此判断用户是否继续输入。
  const revisionAtClick = outlineRevision.value
  const signatureAtClick = paragraphSignature(outlineParagraphs.value)
  const authSnap = captureAuthScope()
  const tokenBefore = getToken()
  confirming.value = true
  try {
    await confirmWritingOutline(writingId, versionNo, newClientRequestId('conf'))
    if (!identityStillCurrent(tokenBefore, authSnap)) return
    await refreshDetailQuiet(writingId, authSnap, tokenBefore)
    if (currentWritingId.value !== writingId || outlineLoadToken.value !== loadToken || !detail.value) return
    const changedDuringConfirm =
      outlineRevision.value !== revisionAtClick ||
      paragraphSignature(outlineParagraphs.value) !== signatureAtClick
    if (changedDuringConfirm) {
      // 确认只属于点击时的旧提纲版本：保留 AFTER_CLICK 新输入与 dirty，绝不用旧 text 覆盖。
      outlineDirty.value = true
      confirmationMessage.value = ''
      outlineNotice.value = `提纲 v${versionNo} 的确认已完成，但确认期间的新修改仍保留在编辑器中；请保存后重新确认。`
      return
    }
    await loadLatestOutline(detail.value, detailSeq, authSnap, tokenBefore)
    confirmationMessage.value = `提纲 v${versionNo} 已确认（服务端幂等记录）。`
  } catch (err) {
    if (!identityStillCurrent(tokenBefore, authSnap)) return
    const lock = buildSourceLock(err, writingId, {
      title: detail.value?.writing.title ?? '',
      paragraphs: outlineParagraphs.value
    })
    if (lock) openSourceLock(lock)
    else showError(err)
  } finally {
    if (identityStillCurrent(tokenBefore, authSnap)) confirming.value = false
  }
}

function requestDiscardOutline(): void {
  if (!outlineDirty.value) return
  openGuard('放弃提纲当前未保存修改，并恢复为服务端已保存版本？', () => void reloadOutline())
}

async function reloadOutline(): Promise<void> {
  if (!detail.value) return
  await loadLatestOutline(detail.value, detailSeq, captureAuthScope(), getToken())
}

// ---------------------------------------------------------------------------
// 版本切换 / 定稿保存（R1 父版本 ID 与乐观锁分离；R3 冻结对账）
// ---------------------------------------------------------------------------
async function loadVersionForEdit(versionNo: number): Promise<void> {
  if (!detail.value) return
  // 同版本重复点击不重新请求、不重载、不丢弃当前编辑。
  if (versionNo === editVersionNo.value) return
  if (editDirty.value) {
    openGuard('切换版本会丢弃当前未保存修改，是否继续？', () => void applyVersion(versionNo))
    return
  }
  await applyVersion(versionNo)
}

async function applyVersion(versionNo: number): Promise<void> {
  const writingId = currentWritingId.value
  if (!writingId) return
  const seq = ++versionReqSeq
  const authSnap = captureAuthScope()
  const tokenBefore = getToken()
  try {
    const res = await getWritingVersion(writingId, versionNo)
    if (!identityStillCurrent(tokenBefore, authSnap) || seq !== versionReqSeq || currentWritingId.value !== writingId) return
    applyEditVersion(res.version)
    editNotice.value = `已装载 v${versionNo}（只读历史可作为恢复底稿，保存将以该版本为 parent 追加新版本）。`
  } catch (err) {
    if (identityStillCurrent(tokenBefore, authSnap) && seq === versionReqSeq) showError(err)
  }
}

function requestDiscardEdit(): void {
  if (!editDirty.value) return
  openGuard('放弃当前未保存修改，并恢复为当前装载的已保存版本？', () => void reloadCurrentEdit())
}

async function reloadCurrentEdit(): Promise<void> {
  if (editVersionNo.value != null) await applyVersion(editVersionNo.value)
}

async function handleSaveVersion(): Promise<void> {
  if (!detail.value || !editDirty.value || versionSaving.value) return
  const writingId = detail.value.writing.id
  // R19：保存载荷构造前再次确认仍在同一作品/编辑会话，禁止把迟到旧稿随当前作品保存。
  if (currentWritingId.value !== writingId || disposed) return
  const intent = resolveSaveIntent(
    failedVersionIntent,
    {
      writingId,
      expectedVersion: expectedVersion.value ?? detail.value.current_version,
      baseVersionId: editBaseVersionId.value,
      title: editTitle.value,
      paragraphs: cloneParagraphs(editParagraphs.value)
    },
    'final'
  )
  const freeze = {
    ...intent,
    revision: editRevision.value,
    loadToken: editLoadToken.value,
    baseVersionNo: editBaseVersionNo.value,
    authSnap: captureAuthScope(),
    tokenBefore: getToken()
  }
  versionSaving.value = true
  editSaveFailed.value = false
  try {
    const saved = await saveWritingVersion(writingId, {
      client_request_id: freeze.requestId,
      // 乐观锁：最新版本号，始终来自 detail.current_version。
      expected_version: freeze.expectedVersion,
      // 父版本：实际选中的编辑底稿 ID（恢复旧版 v1 后即为 v1 的 id，而非最新版本号）。
      parent_version_id: freeze.baseVersionId ?? undefined,
      title: freeze.title ?? undefined,
      paragraphs: serializeParagraphs(freeze.paragraphs)
    })
    if (!identityStillCurrent(freeze.tokenBefore, freeze.authSnap)) return
    failedVersionIntent = null
    editSaveFailed.value = false
    versionConflict.value = false
    await refreshDetailQuiet(writingId, freeze.authSnap, freeze.tokenBefore)
    // 保存期间发生版本切换 / 重置 / 换作品 / 放弃：迟到响应不得覆盖当前编辑器。
    if (currentWritingId.value !== writingId || editLoadToken.value !== freeze.loadToken) return

    const unchanged =
      editRevision.value === freeze.revision &&
      editTitle.value === freeze.title &&
      paragraphSignature(editParagraphs.value) === paragraphSignature(freeze.paragraphs)

    if (unchanged) {
      applyEditVersion(saved.version)
      editNotice.value = `已手动定稿并追加 v${saved.version.version}；历史版本保持不可变。`
    } else {
      // 保存期间继续输入：保留 SECOND 等新输入与 dirty，按钮在 loading 结束后恢复可用；
      // 编辑基点推进到刚保存的版本，下一次保存形成 vN -> vN+1 父子链。
      editBaseVersionId.value = pickVersionId(saved.version)
      editBaseVersionNo.value = saved.version.version
      expectedVersion.value = saved.version.version
      editDirty.value = true
      editNotice.value = `v${saved.version.version} 已保存；保存期间的新修改仍保留在编辑器中，可再次保存（父版本 v${saved.version.version}）。`
    }
  } catch (err) {
    if (!identityStillCurrent(freeze.tokenBefore, freeze.authSnap)) return
    const normalized = normalizeWritingError(err)
    // R15：独立并发修改（跨标签页/会话）：不覆盖编辑器，提示冲突并后台刷新最新乐观锁版本号。
    if (normalized.status === 409 && normalized.code === 'version_conflict') {
      versionConflict.value = true
      versionConflictMessage.value =
        normalized.message ||
        '保存冲突：作品已被其他标签页或会话更新（expected_version 不匹配）。你的编辑已完整保留，请刷新最新版本号后重试，或先放弃修改从最新版本恢复。'
      editSaveFailed.value = true
      void refreshDetailQuiet(writingId, freeze.authSnap, freeze.tokenBefore)
    } else {
      const lock = buildSourceLock(err, writingId, {
        title: editTitle.value,
        paragraphs: editParagraphs.value
      })
      if (lock) {
        openSourceLock(lock)
      } else {
        showError(err)
        editSaveFailed.value = true
      }
    }
    // R10-3：响应丢失/失败后保留冻结意图，同内容重试复用同一 client_request_id。
    failedVersionIntent = intent
  } finally {
    // R10-4：同账号 token 轮换也必须结束在途状态、恢复按钮；仅真正换号时跳过（新账号状态由 reset 管理）。
    if (identityStillCurrent(freeze.tokenBefore, freeze.authSnap)) versionSaving.value = false
  }
}

// ---------------------------------------------------------------------------
// R5 来源面板与派生清理
// ---------------------------------------------------------------------------
async function loadSourceMap(versionNo?: number): Promise<void> {
  const writingId = currentWritingId.value
  if (!writingId) return
  const seq = ++sourceSeq
  const authSnap = captureAuthScope()
  const tokenBefore = getToken()
  sourceLoading.value = true
  try {
    const res = await getWritingSourceMap(writingId, versionNo)
    if (!identityStillCurrent(tokenBefore, authSnap) || seq !== sourceSeq || currentWritingId.value !== writingId) return
    sourceMap.value = res
  } catch {
    if (identityStillCurrent(tokenBefore, authSnap) && seq === sourceSeq) sourceMap.value = null
  } finally {
    if (identityStillCurrent(tokenBefore, authSnap) && seq === sourceSeq) sourceLoading.value = false
  }
}

function confirmCleanup(): void {
  if (cleanupConfirm.value) void submitCleanup(cleanupConfirm.value)
}

async function submitCleanup(decision: DerivedCleanupDecision): Promise<void> {
  if (!detail.value || cleanupBusy.value) return
  const writingId = detail.value.writing.id
  const authSnap = captureAuthScope()
  const tokenBefore = getToken()
  cleanupBusy.value = true
  cleanupError.value = ''
  try {
    const res = await decideDerivedCleanup(writingId, {
      decision,
      client_request_id: newClientRequestId('cleanup'),
      // R7：keep_independent 必须显式携带风险确认；purge_auto 不需要。
      acknowledge_risk: decision === 'keep_independent' ? true : undefined
    })
    if (!identityStillCurrent(tokenBefore, authSnap)) return
    if (res.writing && detail.value) {
      detail.value = { ...detail.value, writing: { ...detail.value.writing, ...res.writing } }
    }
    cleanupConfirm.value = null
    if (sourceLock.value?.writingId === writingId) sourceLock.value = null
    if (decision === 'keep_independent') independentKeepReady.value = true
    await refreshDetailQuiet(writingId, authSnap, tokenBefore)
    await loadCleanupPreview()
    await loadSourceMap(editVersionNo.value ?? undefined)
  } catch (err) {
    if (identityStillCurrent(tokenBefore, authSnap)) cleanupError.value = normalizeWritingError(err).message
  } finally {
    if (identityStillCurrent(tokenBefore, authSnap)) cleanupBusy.value = false
  }
}

async function retryCleanup(): Promise<void> {
  if (!detail.value || cleanupBusy.value) return
  const writingId = detail.value.writing.id
  const authSnap = captureAuthScope()
  const tokenBefore = getToken()
  cleanupBusy.value = true
  cleanupError.value = ''
  try {
    const res = await retryDerivedCleanup(writingId)
    if (!identityStillCurrent(tokenBefore, authSnap)) return
    if (res.writing && detail.value) {
      detail.value = { ...detail.value, writing: { ...detail.value.writing, ...res.writing } }
    }
    await refreshDetailQuiet(writingId, authSnap, tokenBefore)
    await loadCleanupPreview()
    await loadSourceMap(editVersionNo.value ?? undefined)
  } catch (err) {
    if (identityStillCurrent(tokenBefore, authSnap)) cleanupError.value = normalizeWritingError(err).message
  } finally {
    if (identityStillCurrent(tokenBefore, authSnap)) cleanupBusy.value = false
  }
}

// ---------------------------------------------------------------------------
// R7：source_invalidated 决策面板动作（不自动重试循环、不自动拼回旧来源正文）
// ---------------------------------------------------------------------------
function dismissSourceLock(): void {
  sourceLockDismissed.value = true
  lockKeepConfirm.value = false
  lockReloadConfirm.value = false
  lockRecoverConfirm.value = false
}

function beginLockKeep(): void {
  lockKeepConfirm.value = true
  lockReloadConfirm.value = false
  lockRecoverConfirm.value = false
  void loadCleanupPreview()
}

async function submitLockKeep(): Promise<void> {
  const lock = sourceLock.value
  if (!lock || lockBusy.value) return
  const writingId = lock.writingId
  const authSnap = captureAuthScope()
  const tokenBefore = getToken()
  lockBusy.value = true
  sourceLockError.value = ''
  try {
    const res = await decideDerivedCleanup(writingId, {
      decision: 'keep_independent',
      client_request_id: newClientRequestId('cleanup'),
      acknowledge_risk: true
    })
    if (!identityStillCurrent(tokenBefore, authSnap)) return
    if (res.writing && detail.value) {
      detail.value = { ...detail.value, writing: { ...detail.value.writing, ...res.writing } }
    }
    sourceLock.value = null
    lockKeepConfirm.value = false
    independentKeepReady.value = true
    await refreshDetailQuiet(writingId, authSnap, tokenBefore)
    await loadCleanupPreview()
    await loadSourceMap(editVersionNo.value ?? undefined)
  } catch (err) {
    if (identityStillCurrent(tokenBefore, authSnap)) {
      sourceLockError.value = normalizeWritingError(err).message
    }
  } finally {
    if (identityStillCurrent(tokenBefore, authSnap)) lockBusy.value = false
  }
}

function goLockPurge(): void {
  const lock = sourceLock.value
  if (!lock) return
  // 复用既有清理预览/确认面板（仅编辑步骤挂载了清理面板）。
  sourceLock.value = null
  sourceLockDismissed.value = true
  currentStep.value = 'edit'
  cleanupConfirm.value = 'purge_auto'
  void loadCleanupPreview()
}

async function retryLockCleanup(): Promise<void> {
  const lock = sourceLock.value
  if (!lock || lockBusy.value) return
  const writingId = lock.writingId
  const authSnap = captureAuthScope()
  const tokenBefore = getToken()
  lockBusy.value = true
  sourceLockError.value = ''
  try {
    const res = await retryDerivedCleanup(writingId)
    if (!identityStillCurrent(tokenBefore, authSnap)) return
    if (res.writing && detail.value) {
      detail.value = { ...detail.value, writing: { ...detail.value.writing, ...res.writing } }
    }
    sourceLock.value = null
    await refreshDetailQuiet(writingId, authSnap, tokenBefore)
    await loadCleanupPreview()
    await loadSourceMap(editVersionNo.value ?? undefined)
  } catch (err) {
    if (identityStillCurrent(tokenBefore, authSnap)) {
      sourceLockError.value = normalizeWritingError(err).message
    }
  } finally {
    if (identityStillCurrent(tokenBefore, authSnap)) lockBusy.value = false
  }
}

/** 放弃本地草稿，重新读取服务端已清理/脱敏版本（需弹窗内二次确认）。 */
async function reloadSanitizedDraft(): Promise<void> {
  const lock = sourceLock.value
  if (!lock || lockBusy.value) return
  const writingId = lock.writingId
  const authSnap = captureAuthScope()
  const tokenBefore = getToken()
  lockBusy.value = true
  sourceLockError.value = ''
  try {
    if (!identityStillCurrent(tokenBefore, authSnap)) return
    // 显式放弃：清掉本地草稿与失败意图，再走标准详情+底稿加载。
    outlineDirty.value = false
    editDirty.value = false
    failedOutlineIntent = null
    failedVersionIntent = null
    sourceLock.value = null
    lockReloadConfirm.value = false
    await loadDetail(writingId)
    if (!identityStillCurrent(tokenBefore, authSnap)) return
    editNotice.value = '已放弃本地草稿并载入服务端脱敏后的版本。'
  } catch (err) {
    if (identityStillCurrent(tokenBefore, authSnap)) {
      sourceLockError.value = normalizeWritingError(err).message
    }
  } finally {
    if (identityStillCurrent(tokenBefore, authSnap)) lockBusy.value = false
  }
}

/** R7 recover-manual：切换到服务端返回的新独立手稿，停止旧请求代次并清空旧草稿缓存。 */
async function submitRecoverManual(): Promise<void> {
  const lock = sourceLock.value
  if (!lock || lockBusy.value) return
  const oldWritingId = lock.writingId
  const authSnap = captureAuthScope()
  const tokenBefore = getToken()
  lockBusy.value = true
  sourceLockError.value = ''
  try {
    const res = await recoverManualCleanup(oldWritingId, {
      client_request_id: newClientRequestId('recover-manual'),
      confirm: true
    })
    if (!identityStillCurrent(tokenBefore, authSnap)) return
    const newWritingId =
      res.writing?.id || res.writing_id || (res as { writing?: { writing?: { id?: string } } }).writing?.writing?.id
    if (!newWritingId) {
      sourceLockError.value = '服务端未返回新独立手稿 ID，请稍后在作品列表中查看。'
      return
    }
    // 停止旧作品所有在途响应（序号递增 + 作品 ID 比对），释放旧导出 URL。
    detailSeq += 1
    outlineReqSeq += 1
    versionReqSeq += 1
    sourceSeq += 1
    exportSeq += 1
    cleanupPreviewSeq += 1
    if (activeObjectUrl) {
      URL.revokeObjectURL(activeObjectUrl)
      activeObjectUrl = null
    }
    failedOutlineIntent = null
    failedVersionIntent = null
    sourceLock.value = null
    sourceLockDismissed.value = false
    lockKeepConfirm.value = false
    lockReloadConfirm.value = false
    lockRecoverConfirm.value = false
    independentKeepReady.value = false
    // 清空旧草稿缓存与编辑器状态。
    detail.value = null
    currentWritingId.value = newWritingId
    expectedVersion.value = null
    snapshot.value = null
    preview.value = null
    selectedIds.value = []
    outlineParagraphs.value = []
    editParagraphs.value = []
    outlineVersionNo.value = null
    outlineVersionId.value = null
    outlineLoaded.value = false
    editVersionNo.value = null
    editBaseVersionId.value = null
    editBaseVersionNo.value = null
    outlineDirty.value = false
    editDirty.value = false
    outlineSaving.value = false
    versionSaving.value = false
    confirming.value = false
    outlineSaveFailed.value = false
    editSaveFailed.value = false
    outlineRevision.value = 0
    editRevision.value = 0
    outlineLoadToken.value += 1
    editLoadToken.value += 1
    sourceMap.value = null
    cleanupConfirm.value = null
    cleanupError.value = ''
    cleanupPreview.value = null
    cleanupPreviewLoading.value = false
    confirmationMessage.value = ''
    outlineNotice.value = ''
    editNotice.value = '已仅以你的手写内容创建独立手稿，原来源正文未带入。'
    exportNotice.value = ''
    errorMessage.value = ''
    writeStoredWritingId(authScope.value, newWritingId)
    currentStep.value = 'edit'
    await loadDetail(newWritingId)
  } catch (err) {
    if (identityStillCurrent(tokenBefore, authSnap)) {
      sourceLockError.value = normalizeWritingError(err).message
    }
  } finally {
    if (identityStillCurrent(tokenBefore, authSnap)) lockBusy.value = false
  }
}

/** #154：只读影响预览；切号/重置/换作品的迟到响应一律丢弃。 */
async function loadCleanupPreview(): Promise<void> {
  const writingId = currentWritingId.value
  if (!writingId) return
  const seq = ++cleanupPreviewSeq
  const authSnap = captureAuthScope()
  const tokenBefore = getToken()
  cleanupPreviewLoading.value = true
  try {
    const res = await getDerivedCleanupPreview(writingId)
    if (
      !identityStillCurrent(tokenBefore, authSnap) ||
      seq !== cleanupPreviewSeq ||
      currentWritingId.value !== writingId
    ) {
      return
    }
    cleanupPreview.value = res
  } catch {
    if (
      identityStillCurrent(tokenBefore, authSnap) &&
      seq === cleanupPreviewSeq &&
      currentWritingId.value === writingId
    ) {
      // 预览失败不阻塞清理决策面板，技术详情仍可展示状态字段。
      cleanupPreview.value = null
    }
  } finally {
    if (
      identityStillCurrent(tokenBefore, authSnap) &&
      seq === cleanupPreviewSeq &&
      currentWritingId.value === writingId
    ) {
      cleanupPreviewLoading.value = false
    }
  }
}

// ---------------------------------------------------------------------------
// 导出：过期保护 + Blob/URL 生命周期；切号/重置/卸载不得迟到下载
// ---------------------------------------------------------------------------
let exportSeq = 0
let activeObjectUrl: string | null = null
let disposed = false

async function handleExport(format: 'markdown' | 'json'): Promise<void> {
  const writingId = currentWritingId.value
  if (!writingId) return
  const versionNo = editVersionNo.value ?? undefined
  const seq = ++exportSeq
  const authSnap = captureAuthScope()
  const tokenBefore = getToken()
  exportNotice.value = ''
  try {
    const blob = await exportWriting(writingId, format, versionNo)
    if (
      disposed ||
      seq !== exportSeq ||
      !identityStillCurrent(tokenBefore, authSnap) ||
      currentWritingId.value !== writingId
    ) {
      // 迟到响应：不创建 URL、不触发下载，Blob 随 GC 回收。
      return
    }
    const url = URL.createObjectURL(blob)
    activeObjectUrl = url
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = `zhilan-writing-real-v${versionNo ?? 'latest'}.${format === 'json' ? 'json' : 'md'}`
    document.body.appendChild(anchor)
    anchor.click()
    anchor.remove()
    exportNotice.value = `已从服务端导出 v${versionNo ?? '最新'} 的 ${format.toUpperCase()}（含失效脱敏语义）。`
    window.setTimeout(() => {
      URL.revokeObjectURL(url)
      if (activeObjectUrl === url) activeObjectUrl = null
    }, 4000)
  } catch (err) {
    if (seq === exportSeq && identityStillCurrent(tokenBefore, authSnap)) showError(err)
  }
}

// ---------------------------------------------------------------------------
// 步骤切换 / 离开保护（路由更新与路由离开分别拦截，保存原目标）
// ---------------------------------------------------------------------------
const leaveGuardOpen = ref(false)
const guardMessage = ref('离开本页会丢失当前未保存的提纲/定稿修改，是否继续？')
const pendingRoute = ref<RouteLocationNormalized | null>(null)
let pendingAction: (() => void) | null = null
let allowNavigationOnce = false

function openGuard(message: string, action?: () => void, to?: RouteLocationNormalized): void {
  guardMessage.value = message
  leaveGuardOpen.value = true
  pendingAction = action ?? null
  pendingRoute.value = to ?? null
}

function guardNavigation(to: RouteLocationNormalized): boolean {
  if (allowNavigationOnce) {
    allowNavigationOnce = false
    return true
  }
  if (!isDirty.value) return true
  pendingRoute.value = to
  pendingAction = null
  guardMessage.value = '离开创作页会丢失当前未保存修改，是否继续？'
  leaveGuardOpen.value = true
  return false
}

onBeforeRouteLeave((to) => guardNavigation(to))
onBeforeRouteUpdate((to) => guardNavigation(to))

function confirmLeave(): void {
  const route = pendingRoute.value
  const action = pendingAction
  leaveGuardOpen.value = false
  pendingRoute.value = null
  pendingAction = null
  if (route) {
    // 路由离开：页面即将销毁，直接清 dirty 并放行导航。
    outlineDirty.value = false
    editDirty.value = false
    allowNavigationOnce = true
    void router.push(route.fullPath).catch(() => {
      allowNavigationOnce = false
    })
  } else {
    // 步骤切换 / 版本切换 / 新建等组件内动作：由动作自身执行“恢复已保存底稿”，
    // 不能在此提前清 dirty，否则恢复逻辑会被跳过、DISCARDED 残留在编辑器。
    void action?.()
  }
}

function cancelLeave(): void {
  leaveGuardOpen.value = false
  pendingRoute.value = null
  pendingAction = null
}

function isStepAvailable(step: StepKey): boolean {
  if (step === 'works' || step === 'materials') return true
  return !!detail.value
}

/**
 * R10-1：跨步骤“明确放弃”与单独放弃（requestDiscardOutline/Edit）走同一恢复逻辑：
 * 重新从服务端读取当前底稿版本，标题/段落/dirty 回到已保存值。
 * 取消时不调用本函数，输入原样保留。
 */
async function restoreDraftsAfterDiscard(): Promise<void> {
  const tasks: Array<Promise<void>> = []
  if (editDirty.value && editVersionNo.value != null) tasks.push(reloadCurrentEdit())
  if (outlineDirty.value && outlineVersionNo.value != null) tasks.push(reloadOutline())
  await Promise.all(tasks)
  // 无已装载版本可恢复时（如新建未保存），仅清 dirty，避免残留“未保存”状态。
  if (editDirty.value && editVersionNo.value == null) editDirty.value = false
  if (outlineDirty.value && outlineVersionNo.value == null) outlineDirty.value = false
}

function requestStep(step: StepKey): void {
  if (step === currentStep.value || !isStepAvailable(step)) return
  const enterStep = (): void => {
    currentStep.value = step
    if (step === 'materials' && !notes.value.length) void loadNotes(true)
  }
  if (isDirty.value) {
    openGuard('切换步骤将放弃当前未保存修改，并恢复到服务端已保存版本，是否继续？', async () => {
      await restoreDraftsAfterDiscard()
      enterStep()
    })
    return
  }
  enterStep()
}

function requestResetWriting(): void {
  const reset = () => {
    clearStoredWritingId(authScope.value)
    detail.value = null
    currentWritingId.value = null
    snapshot.value = null
    preview.value = null
    selectedIds.value = []
    outlineParagraphs.value = []
    editParagraphs.value = []
    outlineVersionNo.value = null
    outlineVersionId.value = null
    outlineLoaded.value = false
    editVersionNo.value = null
    editBaseVersionId.value = null
    editBaseVersionNo.value = null
    outlineDirty.value = false
    editDirty.value = false
    outlineSaveFailed.value = false
    editSaveFailed.value = false
    outlineRevision.value = 0
    editRevision.value = 0
    outlineLoadToken.value += 1
    editLoadToken.value += 1
    failedOutlineIntent = null
    failedVersionIntent = null
    confirmationMessage.value = ''
    outlineNotice.value = ''
    editNotice.value = ''
    exportNotice.value = ''
    adoptionNotice.value = ''
    adoptionRetryable.value = false
    latestGenBatchId.value = null
    errorMessage.value = ''
    sourceMap.value = null
    cleanupConfirm.value = null
    cleanupError.value = ''
    sourceLock.value = null
    sourceLockDismissed.value = false
    sourceLockError.value = ''
    lockKeepConfirm.value = false
    lockReloadConfirm.value = false
    lockRecoverConfirm.value = false
    independentKeepReady.value = false
    currentStep.value = 'materials'
    void loadNotes(true)
  }
  if (isDirty.value) openGuard('新建写作会清空当前未保存修改，是否继续？', reset)
  else reset()
}

function handleBeforeUnload(event: BeforeUnloadEvent): void {
  if (isDirty.value) {
    event.preventDefault()
    event.returnValue = ''
  }
}

// ---------------------------------------------------------------------------
// 账号切换 / 退出：清空状态并使所有在途请求失效
// ---------------------------------------------------------------------------
function resetAllState(previousScope?: string | null): void {
  detailSeq += 1
  outlineReqSeq += 1
  versionReqSeq += 1
  sourceSeq += 1
  exportSeq += 1
  notesSeq += 1
  writingsSeq += 1
  previewSeq += 1
  cleanupPreviewSeq += 1
  if (activeObjectUrl) {
    URL.revokeObjectURL(activeObjectUrl)
    activeObjectUrl = null
  }
  clearStoredWritingId(previousScope ?? authScope.value)
  detail.value = null
  currentWritingId.value = null
  expectedVersion.value = null
  writings.value = []
  writingsCursor.value = null
  writingsHasMore.value = false
  writingsError.value = ''
  notes.value = []
  notesCursor.value = null
  notesHasMore.value = false
  noteBodies.value = {}
  selectedIds.value = []
  preview.value = null
  snapshot.value = null
  outlineParagraphs.value = []
  editParagraphs.value = []
  outlineVersionNo.value = null
  outlineVersionId.value = null
  outlineLoaded.value = false
  editVersionNo.value = null
  editBaseVersionId.value = null
  editBaseVersionNo.value = null
  outlineDirty.value = false
  editDirty.value = false
  outlineSaving.value = false
  versionSaving.value = false
  outlineSaveFailed.value = false
  editSaveFailed.value = false
  confirming.value = false
  cleanupBusy.value = false
  lockBusy.value = false
  outlineRevision.value = 0
  editRevision.value = 0
  outlineLoadToken.value += 1
  editLoadToken.value += 1
  failedOutlineIntent = null
  failedVersionIntent = null
  sourceMap.value = null
  cleanupConfirm.value = null
  cleanupError.value = ''
  cleanupPreview.value = null
  cleanupPreviewLoading.value = false
  sourceLock.value = null
  sourceLockDismissed.value = false
  sourceLockError.value = ''
  lockKeepConfirm.value = false
  lockReloadConfirm.value = false
  lockRecoverConfirm.value = false
  independentKeepReady.value = false
  selectedMemoryItems.value = []
  genLatestVersionNo.value = null
  latestGenBatchId.value = null
  adoptedOrigins.value = []
  versionConflict.value = false
  versionConflictMessage.value = ''
  adoptionNotice.value = ''
  adoptionRetryable.value = false
  // R19：账号代次变化（登录/换号/退出）统一给出中性作废提示；迟到采纳回调因 auth 失效不会再写状态。
  scopeTransitionNotice.value = authScope.value
    ? '账号已切换：上一账号未完成的采纳与编辑结果已作废，不会写入当前账号；请在当前作品重新操作。'
    : '已退出登录：未完成的采纳与编辑结果已作废。'
  confirmationMessage.value = ''
  outlineNotice.value = ''
  editNotice.value = ''
  exportNotice.value = ''
  errorMessage.value = ''
  leaveGuardOpen.value = false
  pendingRoute.value = null
  pendingAction = null
  currentStep.value = 'works'
  void loadWritings(true)
}

watch(authScope, (next, prev) => {
  if (next !== prev) resetAllState(prev)
})

onMounted(async () => {
  window.addEventListener('beforeunload', handleBeforeUnload)
  await loadEnvironment()
  // 未核准环境：只展示禁用面板，不发起作品/笔记等个人数据请求。
  if (!envApproved.value) return
  // R4：首屏先拉本人作品列表，不预载笔记详情。
  await loadWritings(true)
  const storedId = readStoredWritingId(authScope.value)
  if (storedId) {
    try {
      await openWriting(storedId)
    } catch {
      clearStoredWritingId(authScope.value)
    }
  }
})

onBeforeUnmount(() => {
  disposed = true
  window.removeEventListener('beforeunload', handleBeforeUnload)
  if (activeObjectUrl) URL.revokeObjectURL(activeObjectUrl)
  if (searchTimer) clearTimeout(searchTimer)
})
</script>

<style scoped>
/* P3C：手机视口压缩创作台固定头部占用；桌面（≥640px）保持原有间距与页头样式。 */
@media (max-width: 639.98px) {
  .creation-real-header {
    padding-top: 6px;
    padding-bottom: 4px;
  }

  .creation-real-page-header.app-page-header {
    gap: 4px 8px;
    padding: 2px 0 6px;
    background: transparent;
    border-bottom: 0;
  }

  .creation-real-page-header :deep(.app-page-header-title) {
    font-size: 17px;
    line-height: 23px;
  }

  /* 长面包屑在手机端收起（完整路径仍在桌面端展示，技术信息中保留入口说明），减少首屏占用。 */
  .creation-real-page-header :deep(.app-page-header-context) {
    display: none;
  }

  .creation-real-page-header :deep(.app-page-header-actions) {
    gap: 6px;
  }
}
</style>
