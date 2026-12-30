<template>
  <div class="flex-1 flex flex-col min-h-0 bg-page overflow-hidden" data-testid="personal-notes-view">
    <!-- 页头：不保留原型说明/演示标记；新建入口常驻 -->
    <div class="shrink-0 border-b border-line-subtle bg-surface/70 px-3 sm:px-6 pt-3 pb-2">
      <div class="mx-auto max-w-[1440px]">
        <PageHeader title="随笔" context="写下来，按时间找回。只保存在你的个人空间。">
          <template #actions>
            <RouterLink
              to="/personal/creation"
              data-testid="note-go-creation"
              class="inline-flex min-h-11 items-center gap-1.5 rounded-xl border border-line px-3 text-sm font-medium text-content hover:bg-surface-hover"
            >
              智能创作
            </RouterLink>
            <button
              type="button"
              data-testid="note-new-button"
              class="inline-flex min-h-11 items-center gap-1.5 rounded-xl bg-primary-500 px-3.5 text-sm font-semibold text-white hover:opacity-95"
              @click="handleNewNote"
            >
              <Plus class="h-4 w-4" aria-hidden="true" />
              新建随笔
            </button>
          </template>
        </PageHeader>
        <!-- 移动端三视图切换（桌面端时间线与工作区并排） -->
        <div class="mt-2 flex gap-1.5 lg:hidden" role="tablist" aria-label="随笔视图">
          <button
            v-for="tab in mobileTabs"
            :key="tab.key"
            type="button"
            role="tab"
            :aria-selected="mobilePane === tab.key"
            :disabled="tab.disabled"
            :data-testid="`note-mobile-tab-${tab.key}`"
            class="min-h-10 flex-1 rounded-full border px-2 text-xs font-medium transition-colors disabled:opacity-40"
            :class="
              mobilePane === tab.key
                ? 'border-primary-500/40 bg-info-soft text-primary-600'
                : 'border-line bg-surface text-content-muted'
            "
            @click="mobilePane = tab.key"
          >
            {{ tab.label }}
          </button>
        </div>
      </div>
    </div>

    <!-- P1-03 选集素材预览/导出与七天试用本地自记（流式位于工作区上方，避免覆盖时间线；按账号 key 隔离切号重建） -->
    <div class="shrink-0 px-3 sm:px-5">
      <PersonalNoteMaterialPanel :key="`material-panel-${authScope || 'anon'}`" />
    </div>

    <div class="flex-1 min-h-0 overflow-hidden">
      <div class="mx-auto flex h-full max-w-[1440px] min-h-0 flex-col gap-3 p-3 sm:p-5 lg:flex-row lg:gap-4">
        <!-- 时间线 -->
        <section
          :class="[
            'min-h-0 min-w-0 flex-1 flex-col overflow-hidden rounded-2xl border border-line bg-surface shadow-sm lg:flex lg:w-[310px] lg:flex-none xl:w-[340px]',
            mobilePane === 'timeline' ? 'flex' : 'hidden'
          ]"
          data-testid="note-timeline-panel"
          aria-label="随笔时间线"
        >
          <div class="shrink-0 border-b border-line-subtle p-3">
            <form class="flex min-w-0 gap-2" role="search" @submit.prevent="applySearch">
              <input
                v-model="searchQueryInput"
                type="search"
                placeholder="搜索标题或正文"
                aria-label="搜索随笔"
                data-testid="note-search-input"
                class="min-h-10 min-w-0 flex-1 rounded-xl border border-line-control bg-surface px-3 text-sm text-content focus:outline-none focus:ring-2 focus:ring-focus/40"
              />
              <button
                type="submit"
                data-testid="note-search-submit"
                class="inline-flex min-h-10 shrink-0 items-center rounded-xl border border-line px-3 text-sm text-content-secondary hover:bg-surface-hover"
              >
                <Search class="h-4 w-4" aria-hidden="true" />
              </button>
            </form>
            <div class="mt-2 flex flex-wrap items-center gap-1.5 text-[11px] text-content-muted">
              <span class="inline-flex items-center gap-1"><Clock class="h-3.5 w-3.5" aria-hidden="true" />{{ displayTz }}</span>
              <button
                v-if="activeTag"
                type="button"
                data-testid="note-tag-clear"
                class="inline-flex items-center gap-1 rounded-full border border-primary-500/30 bg-info-soft px-2 py-0.5 text-primary-600"
                @click="clearTagFilter"
              >
                #{{ activeTag }} ×
              </button>
              <button
                type="button"
                data-testid="note-list-refresh"
                class="ml-auto min-h-8 rounded-lg px-2 text-content-secondary hover:bg-surface-hover"
                @click="reloadList"
              >
                刷新
              </button>
            </div>
          </div>
          <div class="min-h-0 flex-1 overflow-y-auto overscroll-contain p-2" data-testid="note-timeline-scroll">
            <p v-if="listLoading && !notes.length" class="p-4 text-sm text-content-muted" data-testid="note-list-loading">正在读取随笔…</p>
            <div v-else-if="listError" class="p-3 text-sm text-danger-content" role="alert" data-testid="note-list-error">
              {{ listError }}
              <button type="button" class="ml-2 underline" @click="reloadList">重试</button>
            </div>
            <div v-else-if="!groups.length" class="px-3 py-8 text-center text-sm leading-relaxed text-content-muted" data-testid="note-list-empty">
              还没有随笔。<br />从「速记」写下第一段话吧。
            </div>
            <template v-else>
              <div v-for="group in groups" :key="group.dateKey" class="mb-2">
                <div class="px-2 py-1.5 text-[11px] tracking-wide text-content-muted">{{ group.label }}</div>
                <div class="grid gap-1">
                  <button
                    v-for="item in group.items"
                    :key="item.id"
                    type="button"
                    :data-testid="`note-timeline-item-${item.id}`"
                    :data-delete-state="item.delete_state"
                    :aria-current="selectedId === item.id ? 'true' : undefined"
                    class="w-full min-w-0 rounded-xl border px-3 py-2.5 text-left transition-colors"
                    :class="
                      selectedId === item.id
                        ? 'border-primary-500/40 bg-info-soft'
                        : 'border-transparent hover:bg-surface-hover'
                    "
                    @click="openNoteForReading(item.id)"
                  >
                    <div class="flex min-w-0 items-center gap-2">
                      <span class="shrink-0 text-[11px] tabular-nums text-content-muted">
                        {{ formatItemTime(item) }}
                      </span>
                      <span class="min-w-0 flex-1 truncate text-sm font-medium text-content">
                        {{ item.delete_state === 'pending_cleanup' ? '删除待清理' : item.title || '未命名随笔' }}
                      </span>
                    </div>
                    <div class="mt-1 flex min-w-0 flex-wrap items-center gap-1">
                      <span
                        v-if="item.delete_state === 'pending_cleanup'"
                        class="rounded-full bg-warning-soft px-2 py-0.5 text-[10px] text-warning-content"
                      >待清理 · 无正文</span>
                      <button
                        v-for="tag in item.tags || []"
                        :key="tag"
                        type="button"
                        class="rounded-full border border-line-subtle bg-surface-soft px-2 py-0.5 text-[10px] text-content-muted hover:border-primary-500/30"
                        @click.stop="filterByTag(tag)"
                      >
                        #{{ tag }}
                      </button>
                    </div>
                  </button>
                </div>
              </div>
              <button
                v-if="nextCursor"
                type="button"
                data-testid="note-load-more"
                class="mt-2 min-h-10 w-full rounded-xl border border-line text-sm text-content-secondary hover:bg-surface-hover disabled:opacity-50"
                :disabled="loadingMore"
                @click="loadMore"
              >
                {{ loadingMore ? '加载中…' : '加载更早的随笔' }}
              </button>
            </template>
          </div>
        </section>

        <!-- 工作区：速记/编辑 与 阅读 -->
        <section class="flex min-h-0 min-w-0 flex-1 flex-col" aria-live="polite">
          <!-- 速记 / 编辑 -->
          <div
            v-show="isDesktop ? rightPane === 'write' : mobilePane === 'write'"
            class="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden rounded-2xl border border-line bg-paper shadow-sm"
            data-testid="note-editor-panel"
          >
            <div class="min-h-0 flex-1 overflow-y-auto overscroll-contain px-4 py-4 sm:px-6 sm:py-5">
              <div class="mx-auto grid w-full max-w-[720px] gap-3">
                <div class="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-content-muted">
                  <span data-testid="note-auto-time">
                    {{ editorTimeLabel }}
                  </span>
                  <span aria-hidden="true">·</span>
                  <span data-testid="note-draft-tz">{{ draftTimezone }}</span>
                  <button
                    type="button"
                    data-testid="note-time-open"
                    class="min-h-9 rounded-lg px-2 text-xs font-medium text-primary-600 hover:bg-info-soft"
                    @click="openTimeSheet"
                  >
                    调整时间 / 时区 / 标签
                  </button>
                </div>

                <!-- 标题渐进展开 -->
                <div v-if="showTitleInput || draftTitle">
                  <input
                    ref="titleInputRef"
                    v-model="draftTitle"
                    type="text"
                    maxlength="200"
                    placeholder="给这段记录一个标题（选填）"
                    aria-label="随笔标题（选填）"
                    data-testid="note-title-input"
                    class="min-h-11 w-full border-b border-line-subtle bg-transparent px-0 py-1.5 text-lg font-semibold text-content placeholder:text-content-muted/60 focus:border-primary-500 focus:outline-none"
                  />
                </div>
                <button
                  v-else
                  type="button"
                  data-testid="note-title-toggle"
                  class="min-h-9 w-fit rounded-lg text-left text-sm text-content-muted hover:text-primary-600"
                  @click="showTitleInput = true"
                >
                  ＋ 添加标题（选填）
                </button>

                <textarea
                  v-model="draftBody"
                  data-testid="note-body"
                  aria-label="随笔正文"
                  placeholder="此刻想记下什么？"
                  maxlength="100000"
                  rows="12"
                  class="min-h-[44vh] w-full resize-y rounded-xl border-0 bg-transparent p-0 font-serif text-[17px] leading-[1.95] text-content placeholder:text-content-muted/60 focus:outline-none sm:min-h-[46vh]"
                  @keydown.meta.s.prevent="handleSave"
                  @keydown.ctrl.s.prevent="handleSave"
                ></textarea>

                <div class="flex min-w-0 flex-wrap items-center gap-1.5" data-testid="note-draft-tags">
                  <span
                    v-for="tag in draftTags"
                    :key="tag"
                    class="inline-flex items-center gap-1 rounded-full border border-line-subtle bg-surface-soft px-2.5 py-1 text-xs text-content-secondary"
                  >
                    #{{ tag }}
                    <button
                      type="button"
                      class="ml-0.5 inline-flex h-5 w-5 items-center justify-center rounded-full hover:bg-surface-hover"
                      :aria-label="`移除标签 ${tag}`"
                      @click="removeDraftTag(tag)"
                    >
                      <X class="h-3 w-3" aria-hidden="true" />
                    </button>
                  </span>
                  <button
                    type="button"
                    data-testid="note-tags-add"
                    class="min-h-9 rounded-full border border-dashed border-line px-2.5 text-xs text-content-muted hover:border-primary-500/40 hover:text-primary-600"
                    @click="openTimeSheet"
                  >
                    ＋ 标签
                  </button>
                </div>

                <PersonalNoteAttachments
                  v-if="editingId"
                  :key="`note-attachments-edit-${authScope || 'anon'}-${authGeneration}-${editingId}`"
                  :note-id="editingId"
                  :demo-label="c2DemoLabel"
                />

                <!-- 错误/冲突提示：明确说明输入未丢失，且需要用户选择 -->
                <div
                  v-if="saveError"
                  role="alert"
                  data-testid="note-save-error"
                  class="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-danger/30 bg-danger-soft px-3 py-2 text-sm text-danger-content"
                >
                  <span>保存失败：{{ saveError.message }}（输入已保留）</span>
                  <button type="button" class="min-h-9 rounded-lg px-2 font-medium underline" @click="handleSave">重试保存</button>
                </div>
                <div
                  v-if="conflict"
                  role="alert"
                  data-testid="note-conflict-banner"
                  class="grid gap-2 rounded-xl border border-warning/40 bg-warning-soft px-3 py-2.5 text-sm text-warning-content"
                >
                  <p class="font-medium">
                    版本冲突：服务端已有版本 v{{ conflict.currentVersion }}，你的最新修改尚未保存，草稿已保留。
                  </p>
                  <div class="flex flex-wrap gap-2">
                    <button
                      type="button"
                      data-testid="note-conflict-reload"
                      class="min-h-10 rounded-xl border border-line bg-surface px-3 text-sm text-content-secondary"
                      @click="resolveConflictReload"
                    >
                      放弃草稿，载入服务端最新
                    </button>
                    <button
                      type="button"
                      data-testid="note-conflict-keep"
                      class="min-h-10 rounded-xl bg-primary-500 px-3 text-sm font-medium text-white"
                      @click="resolveConflictKeepDraft"
                    >
                      保留草稿，基于 v{{ conflict.currentVersion }} 继续保存
                    </button>
                  </div>
                </div>
              </div>
            </div>

            <!-- 保存栏始终可见（不与滚动内容一起滚走） -->
            <div
              class="shrink-0 border-t border-line-subtle bg-surface/95 px-4 py-2.5 backdrop-blur sm:px-6"
              data-testid="note-save-bar"
              :data-save-state="saveStatusKind"
            >
              <div class="mx-auto flex w-full max-w-[720px] flex-wrap items-center justify-between gap-2">
                <span
                  role="status"
                  aria-live="polite"
                  data-testid="note-save-status"
                  class="inline-flex min-w-0 items-center gap-2 text-xs text-content-muted"
                >
                  <span
                    class="inline-block h-2 w-2 shrink-0 rounded-full"
                    :class="{
                      'bg-success': saveStatusKind === 'saved',
                      'bg-warning': saveStatusKind === 'unsaved' || saveStatusKind === 'conflict',
                      'bg-primary-500 animate-pulse': saveStatusKind === 'saving',
                      'bg-danger': saveStatusKind === 'error',
                      'bg-line': saveStatusKind === 'idle'
                    }"
                    aria-hidden="true"
                  ></span>
                  <span class="min-w-0 break-words">{{ saveStatusText }}</span>
                </span>
                <div class="flex shrink-0 items-center gap-2">
                  <button
                    v-if="dirty || saveError"
                    type="button"
                    data-testid="note-discard"
                    class="inline-flex min-h-11 items-center rounded-xl px-3 text-sm text-content-muted hover:bg-surface-hover"
                    :disabled="saving"
                    @click="handleDiscard"
                  >
                    放弃
                  </button>
                  <button
                    type="button"
                    data-testid="note-save"
                    class="inline-flex min-h-11 items-center gap-1.5 rounded-xl px-4 text-sm font-semibold text-white transition-opacity disabled:opacity-50"
                    :class="dirty && !saving && !conflict ? 'bg-primary-500' : 'bg-primary-500/80'"
                    :disabled="saving || !!conflict || !draftBody.trim()"
                    @click="handleSave"
                  >
                    <Loader2 v-if="saving" class="h-4 w-4 animate-spin" aria-hidden="true" />
                    {{ saving ? '保存中…' : editingId ? '保存修改' : '保存' }}
                  </button>
                </div>
              </div>
            </div>
          </div>

          <!-- 阅读 -->
          <div
            v-show="isDesktop ? rightPane === 'read' : mobilePane === 'read'"
            class="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden rounded-2xl border border-line bg-paper shadow-sm"
            data-testid="note-reader-panel"
          >
            <div class="min-h-0 flex-1 overflow-y-auto overscroll-contain px-4 py-4 sm:px-6 sm:py-5">
              <div
                class="mx-auto grid w-full gap-4"
                :class="immersiveReading ? 'max-w-[640px]' : 'max-w-[760px]'"
                data-testid="note-reader"
                :data-immersive="String(immersiveReading)"
              >
                <div class="flex flex-wrap items-center justify-between gap-2">
                  <button
                    type="button"
                    class="min-h-9 rounded-lg px-2 text-xs text-content-muted hover:bg-surface-hover lg:hidden"
                    data-testid="note-reader-back"
                    @click="rightPane = 'write'; mobilePane = 'write'"
                  >
                    ← 返回速记
                  </button>
                  <div class="flex flex-wrap items-center gap-1.5">
                    <button
                      v-if="detail && !isPending"
                      type="button"
                      data-testid="note-immersive-toggle"
                      class="inline-flex min-h-10 items-center gap-1 rounded-xl border border-line bg-surface px-3 text-sm text-content-secondary hover:bg-surface-hover"
                      :aria-pressed="immersiveReading"
                      @click="immersiveReading = !immersiveReading"
                    >
                      {{ immersiveReading ? '退出沉浸' : '沉浸阅读' }}
                    </button>
                    <button
                      v-if="detail && !isPending"
                      type="button"
                      data-testid="note-reader-edit"
                      class="inline-flex min-h-10 items-center gap-1 rounded-xl border border-line bg-surface px-3 text-sm text-content-secondary hover:bg-surface-hover"
                      @click="editCurrentNote"
                    >
                      <PenLine class="h-4 w-4" aria-hidden="true" />编辑
                    </button>
                    <button
                      v-if="detail && !isPending"
                      type="button"
                      data-testid="note-reader-delete"
                      class="inline-flex min-h-10 items-center gap-1 rounded-xl border border-danger/30 bg-danger-soft px-3 text-sm text-danger-content hover:opacity-90"
                      @click="deleteModalOpen = true"
                    >
                      <Trash2 class="h-4 w-4" aria-hidden="true" />删除
                    </button>
                  </div>
                </div>

                <p v-if="detailLoading && !detail" class="py-8 text-center text-sm text-content-muted" data-testid="note-reader-loading">
                  正在打开随笔…
                </p>
                <div v-else-if="detailError" role="alert" class="rounded-xl border border-danger/30 bg-danger-soft px-4 py-3 text-sm text-danger-content" data-testid="note-reader-error">
                  {{ detailError }}
                  <button type="button" class="ml-2 underline" @click="reloadDetail">重试</button>
                </div>

                <!-- 待清理状态：不展示标题/标签/正文/修订 -->
                <div
                  v-else-if="isPending"
                  class="rounded-2xl border border-warning/40 bg-warning-soft px-4 py-6 text-center"
                  data-testid="note-pending-state"
                >
                  <p class="text-base font-semibold text-warning-content">删除待清理（无正文）</p>
                  <p class="mt-2 text-sm text-warning-content/90">
                    这条随笔已移入待清理。标题、标签、正文与修订不再展示，后台清理完成后将彻底移除。
                  </p>
                  <p class="mt-2 text-xs text-warning-content/80">
                    删除时间：{{ formatInstant(pendingDetail?.deleted_at, displayTz) }}
                  </p>
                  <button
                    type="button"
                    class="mt-3 min-h-10 rounded-xl border border-warning/40 bg-surface px-3 text-sm text-warning-content"
                    data-testid="note-pending-refresh"
                    @click="refreshPending"
                  >
                    刷新清理状态
                  </button>
                </div>

                <!-- 已彻底删除/不存在状态 -->
                <div
                  v-else-if="!detail && readerMissing"
                  class="rounded-2xl border border-line bg-surface px-4 py-6 text-center"
                  data-testid="note-missing-state"
                >
                  <p class="text-base font-semibold text-content">随笔不存在或已被彻底删除</p>
                  <p class="mt-2 text-sm text-content-muted">内容、标签与全部历史修订均已清除，无法恢复。</p>
                </div>

                <template v-else-if="detail && !isPending">
                  <header class="grid gap-1.5">
                    <p v-if="historicalVersion !== null" class="text-xs font-medium text-lake" data-testid="note-history-banner">
                      历史版本 v{{ historicalVersion }}（只读）· 当前最新 v{{ activeDetail?.note.current_version }}
                      <button type="button" class="ml-2 underline" data-testid="note-history-back" @click="backToLatest">回到最新</button>
                      <button type="button" class="ml-2 underline" data-testid="note-history-edit" @click="editHistoricalVersion">作为草稿编辑</button>
                    </p>
                    <h2 class="break-words font-serif text-2xl font-semibold leading-snug text-content" data-testid="note-reader-title">
                      {{ displayedRevision?.title || '未命名随笔' }}
                    </h2>
                    <div
                      v-if="!immersiveReading"
                      class="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-content-muted"
                    >
                      <span data-testid="note-reader-time">{{ readerEventTimeText }}</span>
                      <span aria-hidden="true">·</span>
                      <span>{{ displayedRevision?.timezone }}</span>
                      <span aria-hidden="true">·</span>
                      <span data-testid="note-reader-version">v{{ displayedRevision?.version }}</span>
                      <template v-for="tag in displayedRevision?.tags || []" :key="tag">
                        <button
                          type="button"
                          class="rounded-full border border-line-subtle bg-surface-soft px-2 py-0.5 text-[11px] text-content-secondary hover:border-primary-500/30"
                          :data-testid="`note-reader-tag-${tag}`"
                          @click="filterByTag(tag)"
                        >
                          #{{ tag }}
                        </button>
                      </template>
                    </div>
                  </header>

                  <p v-if="historicalLoading" class="text-sm text-content-muted">正在载入历史版本…</p>

                  <article
                    class="grid gap-4 font-serif text-content"
                    :class="immersiveReading ? 'mx-auto max-w-[38rem] text-[18px] leading-[2.15]' : 'text-[17px] leading-[2]'"
                    data-testid="note-reader-body"
                  >
                    <p
                      v-for="paragraph in displayedParagraphs"
                      :key="paragraph.index"
                      class="min-w-0 whitespace-pre-wrap break-words"
                      :data-testid="`note-paragraph-${paragraph.index}`"
                    >
                      {{ paragraph.text }}
                      <button
                        v-if="displayedRevision && !immersiveReading"
                        type="button"
                        class="source-chip ml-1 text-[11px] opacity-70 hover:opacity-100"
                        :data-testid="`note-source-chip-${paragraph.index}`"
                        :aria-label="`查看第 ${paragraph.index + 1} 段来源（v${displayedRevision.version}）`"
                        @click="selectSource(paragraph)"
                      >
                        来源
                      </button>
                    </p>
                  </article>

                  <PersonalNoteAttachments
                    v-if="activeDetail && !editingId"
                    :key="`note-attachments-read-${authScope || 'anon'}-${authGeneration}-${activeDetail.note.id}`"
                    :note-id="activeDetail.note.id"
                    :editable="false"
                    :demo-label="c2DemoLabel"
                  />

                  <div v-if="!immersiveReading" class="grid gap-3 lg:grid-cols-[minmax(0,1fr)_260px]">
                    <section class="grid min-w-0 gap-2">
                      <details class="disclosure" data-testid="note-version-history">
                        <summary>版本历史（{{ activeDetail?.revisions.length || 0 }}）</summary>
                        <div class="grid gap-1.5">
                          <button
                            v-for="rev in activeDetail?.revisions || []"
                            :key="rev.version"
                            type="button"
                            :data-testid="`note-revision-item-${rev.version}`"
                            class="flex min-w-0 flex-wrap items-center justify-between gap-2 rounded-xl border px-3 py-2 text-left text-xs"
                            :class="
                              displayedRevision?.version === rev.version
                                ? 'border-primary-500/40 bg-info-soft text-primary-600'
                                : 'border-line-subtle bg-surface text-content-secondary hover:bg-surface-hover'
                            "
                            @click="viewRevision(rev.version)"
                          >
                            <span class="font-medium">v{{ rev.version }} · {{ rev.title || '未命名' }}</span>
                            <span class="text-content-muted">{{ formatInstant(rev.event_time, rev.timezone) }} · {{ rev.content_chars }} 字</span>
                          </button>
                        </div>
                      </details>

                      <details class="disclosure" data-testid="note-tech-details">
                        <summary>来源与技术详情</summary>
                        <dl class="grid grid-cols-[88px_minmax(0,1fr)] gap-x-2 gap-y-1 text-xs text-content-muted">
                          <dt>笔记 ID</dt>
                          <dd class="break-all font-mono text-[11px] text-content-secondary">{{ activeDetail?.note.id }}</dd>
                          <dt>当前版本</dt>
                          <dd>v{{ activeDetail?.note.current_version }}</dd>
                          <dt>写入时间</dt>
                          <dd>{{ formatInstant(activeDetail?.note.created_at, displayTz) }}</dd>
                          <dt>最近更新</dt>
                          <dd>{{ formatInstant(activeDetail?.note.updated_at, displayTz) }}</dd>
                          <dt>来源修订</dt>
                          <dd>{{ activeDetail?.current_revision.id }}（{{ activeDetail?.current_revision.source }}）</dd>
                          <dt>字符数</dt>
                          <dd>{{ activeDetail?.current_revision.body.length }}</dd>
                        </dl>
                        <div class="mt-2 flex flex-wrap gap-2">
                          <button
                            type="button"
                            data-testid="note-export-json"
                            class="min-h-10 flex-1 rounded-xl border border-line bg-surface px-3 text-xs text-content-secondary hover:bg-surface-hover"
                            @click="exportNotes('json')"
                          >
                            导出整库 JSON
                          </button>
                          <button
                            type="button"
                            data-testid="note-export-markdown"
                            class="min-h-10 flex-1 rounded-xl border border-line bg-surface px-3 text-xs text-content-secondary hover:bg-surface-hover"
                            @click="exportNotes('markdown')"
                          >
                            导出整库 Markdown
                          </button>
                        </div>
                        <p class="mt-1.5 text-[11px] leading-relaxed text-content-muted">
                          整库备份含全部活动随笔与历史版本；只想导出部分素材用于写作请用下方「素材选集与导出」。
                        </p>
                        <p v-if="exportError" role="alert" class="mt-1 text-xs text-danger-content">{{ exportError }}</p>
                      </details>
                    </section>

                    <!-- 来源定位：按需展开，不静默替换 -->
                    <aside
                      v-if="activeSource || sourceUnavailable"
                      class="min-w-0 self-start rounded-2xl border border-line bg-surface p-3 lg:sticky lg:top-2"
                      data-testid="note-source-panel"
                    >
                      <template v-if="sourceUnavailable && !activeSourceAvailable">
                        <h3 class="text-sm font-semibold text-content">来源定位</h3>
                        <p class="mt-2 text-xs leading-relaxed text-content-muted" data-testid="note-source-unavailable">
                          来源版本不可用：这条随笔已删除或待清理，无法再定位到原始修订。
                        </p>
                      </template>
                      <template v-else-if="activeSource">
                        <div class="flex items-center justify-between gap-2">
                          <h3 class="text-sm font-semibold text-content">来源定位</h3>
                          <button type="button" class="text-xs text-content-muted underline" @click="activeSource = null">收起</button>
                        </div>
                        <dl class="mt-2 grid grid-cols-[64px_minmax(0,1fr)] gap-x-2 gap-y-1 text-xs text-content-muted">
                          <dt>来源</dt>
                          <dd class="break-all font-mono text-[11px] text-content-secondary">{{ activeSource.noteId }}@v{{ activeSource.version }}</dd>
                          <dt>段落</dt>
                          <dd>第 {{ activeSource.paragraphIndex + 1 }} 段</dd>
                          <dt>字符范围</dt>
                          <dd>{{ activeSource.start }}–{{ activeSource.end }}</dd>
                        </dl>
                        <blockquote class="mt-2 rounded-r-xl border-l-2 border-lake bg-surface-soft px-3 py-2 font-serif text-sm leading-relaxed text-content-secondary">
                          {{ activeSource.quote }}
                        </blockquote>
                        <p class="mt-2 text-[11px] leading-relaxed text-content-muted">
                          来源指向不可变修订；若原文被彻底删除，将显示来源不可用，不静默替换。
                        </p>
                      </template>
                    </aside>
                  </div>
                </template>

                <!-- 待清理/已删除时仍保留来源不可用提示 -->
                <aside
                  v-if="(isPending || (!detail && readerMissing)) && sourceUnavailable"
                  class="min-w-0 rounded-2xl border border-line bg-surface p-3"
                  data-testid="note-source-panel"
                >
                  <h3 class="text-sm font-semibold text-content">来源定位</h3>
                  <p class="mt-2 text-xs leading-relaxed text-content-muted" data-testid="note-source-unavailable">
                    来源版本不可用：这条随笔已删除或待清理，无法再定位到原始修订。
                  </p>
                </aside>
              </div>
            </div>
          </div>
        </section>
      </div>
    </div>

    <!-- 时间/时区/标签底部面板 -->
    <NoteTimeSheet
      :open="timeSheetOpen"
      :event-time-iso="draftEventIso"
      :timezone="draftTimezone"
      :tags="draftTags"
      @close="timeSheetOpen = false"
      @apply="applyTimeSheet"
    />

    <!-- 删除确认（待清理 vs 彻底删除） -->
    <Teleport to="body">
      <div
        v-if="deleteModalOpen"
        class="fixed inset-0 z-[65] flex items-center justify-center bg-black/40 p-4"
        data-testid="note-delete-modal-backdrop"
        @click.self="deleteModalOpen = false"
      >
        <section
          role="dialog"
          aria-modal="true"
          aria-labelledby="note-delete-title"
          data-testid="note-delete-modal"
          class="w-full max-w-[440px] rounded-2xl border border-line bg-surface p-4 shadow-2xl"
        >
          <div class="flex items-start justify-between gap-2">
            <h2 id="note-delete-title" class="text-base font-semibold text-content">删除这条随笔？</h2>
            <button
              type="button"
              class="inline-flex h-9 w-9 items-center justify-center rounded-lg text-content-muted hover:bg-surface-hover"
              aria-label="关闭删除确认"
              @click="deleteModalOpen = false"
            >
              <X class="h-4 w-4" aria-hidden="true" />
            </button>
          </div>
          <p class="mt-2 text-xs leading-relaxed text-content-muted">
            请选择删除方式。彻底删除后标题、正文、标签和全部历史修订都会立即清除，无法恢复。
          </p>
          <p v-if="deleteError" role="alert" class="mt-2 text-xs text-danger-content" data-testid="note-delete-error">{{ deleteError }}</p>
          <div class="mt-4 grid gap-2">
            <button
              type="button"
              data-testid="note-delete-soft"
              class="min-h-11 rounded-xl border border-line bg-surface px-3 text-left text-sm text-content-secondary hover:bg-surface-hover disabled:opacity-50"
              :disabled="deleting"
              @click="performDelete('soft')"
            >
              <span class="block font-medium text-content">移入待清理</span>
              <span class="block text-xs text-content-muted">立即隐藏正文，由后台清理任务彻底清除；清理期间旧请求无法重放正文。</span>
            </button>
            <button
              type="button"
              data-testid="note-delete-permanent"
              class="min-h-11 rounded-xl border border-danger/30 bg-danger-soft px-3 text-left text-sm text-danger-content hover:opacity-95 disabled:opacity-50"
              :disabled="deleting"
              @click="performDelete('permanent')"
            >
              <span class="block font-medium">彻底删除</span>
              <span class="block text-xs opacity-90">立即清除全部内容与历史修订，不可恢复。</span>
            </button>
            <button
              type="button"
              data-testid="note-delete-cancel"
              class="min-h-10 rounded-xl px-3 text-sm text-content-muted hover:bg-surface-hover"
              @click="deleteModalOpen = false"
            >
              取消
            </button>
          </div>
        </section>
      </div>
    </Teleport>

    <!-- 未保存离页/切换确认 -->
    <Teleport to="body">
      <div
        v-if="leaveConfirmOpen"
        class="fixed inset-0 z-[66] flex items-center justify-center bg-black/40 p-4"
        data-testid="note-leave-backdrop"
      >
        <section
          role="dialog"
          aria-modal="true"
          aria-labelledby="note-leave-title"
          data-testid="note-leave-confirm"
          class="w-full max-w-[400px] rounded-2xl border border-line bg-surface p-4 shadow-2xl"
        >
          <h2 id="note-leave-title" class="text-base font-semibold text-content">{{ leaveConfirmTitle }}</h2>
          <p class="mt-2 text-sm leading-relaxed text-content-muted">{{ leaveConfirmMessage }}</p>
          <div class="mt-4 flex flex-wrap justify-end gap-2">
            <button
              type="button"
              data-testid="note-leave-cancel"
              class="min-h-11 rounded-xl border border-line px-3 text-sm text-content-secondary hover:bg-surface-hover"
              @click="cancelLeaveConfirm"
            >
              继续编辑
            </button>
            <button
              v-if="canSaveBeforeSwitch"
              type="button"
              data-testid="note-leave-save"
              class="min-h-11 rounded-xl bg-primary-500 px-3 text-sm font-medium text-white"
              @click="confirmSaveThenSwitch"
            >
              {{ saving ? '等待保存并继续' : '先保存再继续' }}
            </button>
            <button
              type="button"
              data-testid="note-leave-confirm-button"
              class="min-h-11 rounded-xl bg-danger px-3 text-sm font-medium text-white"
              @click="confirmLeave"
            >
              放弃修改并继续
            </button>
          </div>
        </section>
      </div>
    </Teleport>
  </div>
</template>

<script setup lang="ts">
/**
 * P1-02 个人空间正式页面（「随笔」）。
 *
 * - 正文首屏核心；标题/标签/时间渐进展开；保存栏常驻底部；
 * - 保存期间继续编辑：冻结提交快照，响应落定后只以服务端修订更新「已保存基线」，
 *   当前草稿仍比基线新时保持未保存状态（不会误标为已保存）；
 * - 离页 beforeunload + 路由离开确认；身份换代/账号切换立即清空私有状态并丢弃迟到响应；
 * - 阅读默认舒适模式；来源定位指向不可变修订；版本历史与冲突处理均显式可选；
 * - 待清理/彻底删除后不展示正文，来源定位显示不可用；只调用正式个人随笔 API。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink, onBeforeRouteLeave } from 'vue-router'
import { useMediaQuery } from '@vueuse/core'
import { Clock, Loader2, PenLine, Plus, Search, Trash2, X } from '@lucide/vue'
import PageHeader from '@/components/layout/PageHeader.vue'
import NoteTimeSheet from '@/components/personal-notes/NoteTimeSheet.vue'
import PersonalNoteMaterialPanel from '@/components/personal-notes/PersonalNoteMaterialPanel.vue'
import PersonalNoteAttachments from '@/components/personal-notes/PersonalNoteAttachments.vue'
import {
  createPersonalNote,
  deletePersonalNote,
  downloadPersonalNotesExport,
  getPersonalNote,
  getPersonalNoteRevision,
  isPendingDetail,
  listPersonalNotes,
  normalizePersonalNotesError,
  updatePersonalNote,
  type CreatePersonalNotePayload,
  type PersonalNoteActiveDetail,
  type PersonalNotePendingDetail,
  type PersonalNoteRevisionFull,
  type PersonalNoteSummary,
  type UpdatePersonalNotePayload
} from '@/queries/personalNotes'
import { localDateKey, recordSaveTimingSafe } from '@/utils/trialJournal'
import {
  deviceTimezone,
  formatInstant,
  groupNotesByEventTime,
  snapshotsEqual,
  splitParagraphs,
  type DraftSnapshot,
  type ParagraphSlice
} from '@/utils/personalNotes'
import { authGeneration, authScope, captureAuthScope, isAuthScopeCurrent } from '@/utils/authScope'

import { generateId } from '@/utils/id'

const isDesktop = useMediaQuery('(min-width: 1024px)')
const c2DemoLabel = String(import.meta.env.VITE_P1_04_DEMO || '') === '1' ? '隔离合成演示数据' : ''

// ---------------- 列表 ----------------
const notes = ref<PersonalNoteSummary[]>([])
const listLoading = ref(false)
const loadingMore = ref(false)
const listError = ref('')
const nextCursor = ref<string | null>(null)
const searchQueryInput = ref('')
const appliedSearch = ref('')
const activeTag = ref('')
const displayTz = ref(deviceTimezone())
let listSeq = 0

const groups = computed(() => groupNotesByEventTime(notes.value, displayTz.value, true))

// ---------------- 分栏/移动端视图 ----------------
type MobilePane = 'write' | 'timeline' | 'read'
const mobilePane = ref<MobilePane>('write')
const rightPane = ref<'write' | 'read'>('write')
const mobileTabs = computed(() => [
  { key: 'write' as const, label: '速记', disabled: false },
  { key: 'timeline' as const, label: '时间线', disabled: false },
  { key: 'read' as const, label: '阅读', disabled: !selectedId.value && !detail.value }
])

// ---------------- 草稿/保存状态机 ----------------
const editingId = ref<string | null>(null)
const draftTitle = ref('')
const draftBody = ref('')
// 当前草稿会话开始时间（用于「打开至保存」耗时统计，与保存请求耗时区分）
let draftSessionOpenedAtMs = Date.now()
const draftEventIso = ref(new Date().toISOString())
const draftTimezone = ref(deviceTimezone())
const draftTags = ref<string[]>([])
const eventTimeTouched = ref(false)
const showTitleInput = ref(false)
const titleInputRef = ref<HTMLInputElement | null>(null)
const baseline = ref<DraftSnapshot | null>(null)
const baselineVersion = ref<number | null>(null)
const expectedVersionOverride = ref<number | null>(null)
const savedMeta = ref<{ version: number; updatedAt?: string; eventTime?: string; timezone?: string } | null>(null)
const saving = ref(false)
const saveError = ref<{ code: string; message: string } | null>(null)
const conflict = ref<{ currentVersion: number; updatedAt?: string } | null>(null)
interface SubmitAttempt {
  signature: string
  operation: 'create' | 'update'
  requestId: string
  payload: CreatePersonalNotePayload | UpdatePersonalNotePayload
  rawKey: string
}
// 冻结首次提交的完整载荷与请求身份：相同内容/目标重试复用同一 client_request_id 与 event_time
const submitAttempt = ref<SubmitAttempt | null>(null)
interface SaveOutcome {
  ok: boolean
  /** 本次请求成功落库后，当前草稿是否已与落库版本一致且没有未保存修改（只有 clean 才能自动切换目标）。 */
  clean: boolean
}
// 保存请求与“保存后是否离开”分离：调用方等待此 Promise，再按最新草稿状态决定是否切换
let activeSavePromise: Promise<SaveOutcome> | null = null
const timeSheetOpen = ref(false)
let saveSeq = 0
const immersiveReading = ref(false)

function currentSnapshot(): DraftSnapshot {
  return {
    title: draftTitle.value.trim() || null,
    body: draftBody.value,
    event_time: draftEventIso.value,
    timezone: draftTimezone.value,
    tags: [...draftTags.value]
  }
}

function snapshotFromRevision(rev: PersonalNoteRevisionFull): DraftSnapshot {
  return {
    title: rev.title || null,
    body: rev.body,
    event_time: rev.event_time,
    timezone: rev.timezone,
    tags: [...(rev.tags || [])]
  }
}

const dirty = computed(() => {
  if (editingId.value !== null) {
    if (!baseline.value) return true
    return !snapshotsEqual(currentSnapshot(), baseline.value)
  }
  return Boolean(draftTitle.value.trim() || draftBody.value.trim() || draftTags.value.length || eventTimeTouched.value)
})

const saveStatusKind = computed<'idle' | 'saved' | 'unsaved' | 'saving' | 'error' | 'conflict'>(() => {
  if (conflict.value) return 'conflict'
  if (saving.value) return 'saving'
  if (saveError.value) return 'error'
  if (dirty.value) return 'unsaved'
  if (editingId.value !== null && baseline.value) return 'saved'
  return 'idle'
})

const saveStatusText = computed(() => {
  if (conflict.value) return `版本冲突：服务端已有 v${conflict.value.currentVersion}，草稿已保留`
  if (saving.value) return dirty.value ? '保存中…（保存期间的新修改尚未保存）' : '保存中…'
  if (saveError.value) return `保存失败：${saveError.value.message}（输入已保留）`
  if (dirty.value) return '有未保存的修改'
  if (editingId.value !== null && savedMeta.value) {
    const stamp = formatInstant(savedMeta.value.updatedAt || savedMeta.value.eventTime, draftTimezone.value, {
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit'
    })
    return `已保存 · v${savedMeta.value.version} · ${stamp}`
  }
  return '尚未填写'
})

const editorTimeLabel = computed(() => {
  if (!eventTimeTouched.value && editingId.value === null) {
    return `现在 · 自动（${formatInstant(new Date().toISOString(), draftTimezone.value, { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })}）`
  }
  return `事件时间 · ${formatInstant(draftEventIso.value, draftTimezone.value)}`
})

function draftRawKey(): string {
  return JSON.stringify([draftTitle.value, draftBody.value, draftEventIso.value, draftTimezone.value, draftTags.value])
}

function resetDraftToBlank(): void {
  draftSessionOpenedAtMs = Date.now()
  editingId.value = null
  draftTitle.value = ''
  draftBody.value = ''
  draftEventIso.value = new Date().toISOString()
  draftTimezone.value = deviceTimezone()
  draftTags.value = []
  eventTimeTouched.value = false
  showTitleInput.value = false
  baseline.value = null
  baselineVersion.value = null
  expectedVersionOverride.value = null
  savedMeta.value = null
  saveError.value = null
  conflict.value = null
  submitAttempt.value = null
  timeSheetOpen.value = false
  saveSeq += 1
  // 使任何在途保存的迟到响应失效；同时结束“保存中”状态，避免页面残留禁用
  saving.value = false
}

function applyRevisionToDraft(rev: PersonalNoteRevisionFull): void {
  draftTitle.value = rev.title || ''
  draftBody.value = rev.body
  draftEventIso.value = new Date(rev.event_time).toISOString()
  draftTimezone.value = rev.timezone
  draftTags.value = [...(rev.tags || [])]
  eventTimeTouched.value = true
  showTitleInput.value = Boolean(rev.title)
}

function handleNewNote(): void {
  const go = () => {
    resetDraftToBlank()
    rightPane.value = 'write'
    mobilePane.value = 'write'
    selectedId.value = null
    detail.value = null
    detailError.value = ''
    readerMissing.value = false
    historicalRevision.value = null
    historicalVersion.value = null
    activeSource.value = null
    sourceUnavailable.value = false
    immersiveReading.value = false
  }
  withUnsavedGuard(
    '新建随笔会放弃当前未保存的修改',
    '当前草稿尚未保存。可先保存当前内容再新建，或放弃这些修改（无法恢复）。',
    go
  )
}

function handleSave(): Promise<SaveOutcome> {
  if (saving.value || conflict.value) return Promise.resolve({ ok: false, clean: false })
  if (!draftBody.value.trim()) {
    saveError.value = { code: 'empty_body', message: '正文不能为空' }
    return Promise.resolve({ ok: false, clean: false })
  }
  const promise = performSave()
  activeSavePromise = promise
  void promise.then(() => {
    if (activeSavePromise === promise) activeSavePromise = null
  })
  return promise
}

async function performSave(): Promise<SaveOutcome> {
  const wasEditing = editingId.value !== null
  const targetId = editingId.value
  const operation: 'create' | 'update' = wasEditing ? 'update' : 'create'
  const expected = wasEditing ? expectedVersionOverride.value ?? baselineVersion.value ?? 0 : 0
  const draftKey = draftRawKey()
  const signature = JSON.stringify({
    operation,
    id: editingId.value,
    expected,
    draftKey,
    eventTimeTouched: eventTimeTouched.value
  })
  let attempt = submitAttempt.value
  if (!attempt || attempt.signature !== signature) {
    const snap = currentSnapshot()
    if (!wasEditing && !eventTimeTouched.value) {
      snap.event_time = new Date().toISOString()
    }
    const requestId = `pn-${generateId()}`.slice(0, 64)
    const payload: CreatePersonalNotePayload | UpdatePersonalNotePayload = wasEditing
      ? {
          client_request_id: requestId,
          expected_version: expected,
          title: snap.title,
          body: snap.body,
          event_time: snap.event_time,
          timezone: snap.timezone,
          tags: snap.tags
        }
      : {
          client_request_id: requestId,
          title: snap.title,
          body: snap.body,
          event_time: snap.event_time,
          timezone: snap.timezone,
          tags: snap.tags,
          source: 'create'
        }
    attempt = { signature, operation, requestId, payload, rawKey: draftKey }
    submitAttempt.value = attempt
  }
  const frozenAttempt = attempt
  const rawKey = frozenAttempt.rawKey
  const authSnap = captureAuthScope()
  const seq = ++saveSeq
  saving.value = true
  saveError.value = null
  const trialSaveStart = typeof performance !== 'undefined' ? performance.now() : Date.now()
  // B1：在发起时固定归属身份、归属日期与打开至保存耗时，迟到响应绝不归入新账号或新日期
  const trialStartDateKey = localDateKey()
  const trialScopeAtStart = authSnap.scope
  const openToSaveMs = Math.max(0, Math.round(Date.now() - draftSessionOpenedAtMs))
  let trialSaveOutcome: 'success' | 'failed' | 'conflict' = 'failed' 
  try {
    const res =
      frozenAttempt.operation === 'update'
        ? await updatePersonalNote(
            targetId as string,
            frozenAttempt.payload as UpdatePersonalNotePayload
          )
        : await createPersonalNote(frozenAttempt.payload as CreatePersonalNotePayload)
    trialSaveOutcome = 'success' 
    if (seq !== saveSeq || !isAuthScopeCurrent(authSnap)) return { ok: false, clean: false }
    submitAttempt.value = null
    expectedVersionOverride.value = null
    baseline.value = snapshotFromRevision(res.revision)
    baselineVersion.value = res.note.current_version
    savedMeta.value = {
      version: res.revision.version,
      updatedAt: res.note.updated_at,
      eventTime: res.revision.event_time,
      timezone: res.revision.timezone
    }
    const unchangedDuringSave = draftRawKey() === rawKey
    if (!wasEditing) {
      editingId.value = res.note.id
    }
    if (unchangedDuringSave) {
      // 保存期间没有继续编辑：把草稿规范化成服务端返回的修订，避免空白/时间格式差异误判未保存
      applyRevisionToDraft(res.revision)
    }
    // 保存期间继续编辑：baseline 是刚保存的快照，当前草稿仍与 baseline 不同 → dirty 保持 true
    await refreshList()
    if (selectedId.value === res.note.id) {
      await loadDetail(res.note.id, { silent: true })
    }
    // 异步刷新后再核对账号、目标与最新编辑状态；只有本次请求对应同一目标且草稿干净才算可安全离开
    if (seq !== saveSeq || !isAuthScopeCurrent(authSnap)) return { ok: false, clean: false }
    const targetUnchanged = editingId.value === res.note.id
    const clean = targetUnchanged && !dirty.value && !conflict.value
    return { ok: true, clean }
  } catch (error) {
    if (seq !== saveSeq || !isAuthScopeCurrent(authSnap)) return { ok: false, clean: false }
    const err = normalizePersonalNotesError(error)
    if (err.status === 409 && err.code === 'version_conflict') {
      trialSaveOutcome = 'conflict'
      conflict.value = {
        currentVersion: Number(err.extra.current_version || 0),
        updatedAt: typeof err.extra.updated_at === 'string' ? err.extra.updated_at : undefined
      }
      submitAttempt.value = null
    } else {
      saveError.value = { code: err.code, message: err.message }
      // 4xx 业务拒绝不重放；网络中断/5xx 保留冻结快照与请求身份供原样重试
      if (err.status >= 400 && err.status < 500) submitAttempt.value = null
      if (err.status === 404) {
        baselineVersion.value = null
      }
    }
    return { ok: false, clean: false }
  } finally {
    const trialEnd = typeof performance !== 'undefined' ? performance.now() : Date.now()
    recordSaveTimingSafe(trialEnd - trialSaveStart, trialSaveOutcome, trialScopeAtStart, {
      openToSaveMs,
      dateStr: trialStartDateKey
    })
    if (seq === saveSeq) saving.value = false
  }
}

function handleDiscard(): void {
  saveError.value = null
  conflict.value = null
  expectedVersionOverride.value = null
  submitAttempt.value = null
  if (editingId.value === null) {
    resetDraftToBlank()
    return
  }
  if (baseline.value) {
    draftTitle.value = baseline.value.title || ''
    draftBody.value = baseline.value.body
    draftEventIso.value = baseline.value.event_time
    draftTimezone.value = baseline.value.timezone
    draftTags.value = [...baseline.value.tags]
    showTitleInput.value = Boolean(baseline.value.title)
    eventTimeTouched.value = true
  }
}

async function resolveConflictReload(): Promise<void> {
  if (!editingId.value) {
    conflict.value = null
    return
  }
  const id = editingId.value
  try {
    const latest = await getPersonalNote(id)
    if (isPendingDetail(latest)) {
      conflict.value = null
      saveError.value = { code: 'not_found', message: '随笔已不在活动状态，无法继续保存' }
      return
    }
    applyRevisionToDraft(latest.current_revision)
    baseline.value = snapshotFromRevision(latest.current_revision)
    baselineVersion.value = latest.note.current_version
    expectedVersionOverride.value = null
    savedMeta.value = { version: latest.current_revision.version, updatedAt: latest.note.updated_at }
    conflict.value = null
    saveError.value = null
    submitAttempt.value = null
    detail.value = latest
    if (selectedId.value === id) readingRevision.value = latest.current_revision
  } catch (error) {
    saveError.value = { code: 'reload_failed', message: normalizePersonalNotesError(error).message }
  }
}

function resolveConflictKeepDraft(): void {
  if (!conflict.value) return
  expectedVersionOverride.value = conflict.value.currentVersion
  conflict.value = null
  saveError.value = null
  submitAttempt.value = null
}

function openTimeSheet(): void {
  timeSheetOpen.value = true
}

function applyTimeSheet(value: { eventTimeIso: string; timezone: string; tags: string[] }): void {
  draftEventIso.value = value.eventTimeIso
  draftTimezone.value = value.timezone
  draftTags.value = value.tags
  eventTimeTouched.value = true
}

function removeDraftTag(tag: string): void {
  draftTags.value = draftTags.value.filter((item) => item !== tag)
}

// ---------------- 详情/阅读 ----------------
const selectedId = ref<string | null>(null)
const detail = ref<PersonalNoteActiveDetail | PersonalNotePendingDetail | null>(null)
const detailLoading = ref(false)
const detailError = ref('')
const readerMissing = ref(false)
const historicalRevision = ref<PersonalNoteRevisionFull | null>(null)
const historicalVersion = ref<number | null>(null)
const historicalLoading = ref(false)
const readingRevision = ref<PersonalNoteRevisionFull | null>(null)
let detailSeq = 0

const isPending = computed(() => isPendingDetail(detail.value))
const pendingDetail = computed(() => (isPendingDetail(detail.value) ? detail.value : null))
const activeDetail = computed(() =>
  detail.value && !isPendingDetail(detail.value) ? detail.value : null
)

const displayedRevision = computed<PersonalNoteRevisionFull | null>(() => {
  if (historicalRevision.value) return historicalRevision.value
  if (!activeDetail.value) return null
  return readingRevision.value || activeDetail.value.current_revision
})

const displayedParagraphs = computed(() => splitParagraphs(displayedRevision.value?.body || ''))

const readerEventTimeText = computed(() => {
  const rev = displayedRevision.value
  if (!rev) return ''
  // 时区在相邻字段单独展示一次，避免重复（P2 阅读页信息去重）
  return `事件时间 ${formatInstant(rev.event_time, rev.timezone)}`
})

function formatItemTime(item: PersonalNoteSummary): string {
  if (item.delete_state === 'pending_cleanup') {
    return formatInstant(item.deleted_at || item.updated_at, displayTz.value, { hour: '2-digit', minute: '2-digit' })
  }
  return formatInstant(item.event_time, displayTz.value, { hour: '2-digit', minute: '2-digit' })
}

async function reloadDetail(): Promise<void> {
  if (!selectedId.value) return
  await loadDetail(selectedId.value)
}

async function loadDetail(id: string, options: { silent?: boolean } = {}): Promise<void> {
  const authSnap = captureAuthScope()
  const seq = ++detailSeq
  if (!options.silent) {
    detailLoading.value = true
    detailError.value = ''
    readerMissing.value = false
  }
  try {
    const res = await getPersonalNote(id)
    if (seq !== detailSeq || !isAuthScopeCurrent(authSnap)) return
    detail.value = res
    detailError.value = ''
    readerMissing.value = false
    historicalRevision.value = null
    historicalVersion.value = null
    if (isPendingDetail(res)) {
      readingRevision.value = null
      ensurePendingPoll()
    } else {
      readingRevision.value = res.current_revision
      stopPendingPoll()
    }
    syncSourceAvailability()
  } catch (error) {
    if (seq !== detailSeq || !isAuthScopeCurrent(authSnap)) return
    const err = normalizePersonalNotesError(error)
    if (err.status === 404) {
      detail.value = null
      readerMissing.value = true
      detailError.value = ''
      readingRevision.value = null
      historicalRevision.value = null
      historicalVersion.value = null
      stopPendingPoll()
      // 从列表移除已彻底删除项（若仍有待清理墓碑则保留列表显示）
      notes.value = notes.value.filter((item) => item.id !== id || item.delete_state === 'pending_cleanup')
      if (selectedId.value === id && editingId.value === id) {
        // 正在编辑的随笔已被删除：不能继续保存
        saveError.value = { code: 'not_found', message: '随笔已被彻底删除，无法继续保存' }
        baselineVersion.value = null
      }
    } else {
      detailError.value = err.message
    }
    syncSourceAvailability()
  } finally {
    if (seq === detailSeq) detailLoading.value = false
  }
}

let pendingTimer: number | null = null
function stopPendingPoll(): void {
  if (pendingTimer !== null) {
    window.clearInterval(pendingTimer)
    pendingTimer = null
  }
}
function ensurePendingPoll(): void {
  if (pendingTimer !== null) return
  pendingTimer = window.setInterval(() => {
    if (!selectedId.value) {
      stopPendingPoll()
      return
    }
    void loadDetail(selectedId.value, { silent: true })
    void refreshList({ silent: true })
  }, 3000)
}
async function refreshPending(): Promise<void> {
  await loadDetail(selectedId.value || '')
  await refreshList({ silent: true })
}

function openNoteForReading(id: string): void {
  selectedId.value = id
  rightPane.value = 'read'
  mobilePane.value = 'read'
  activeSource.value = null
  sourceUnavailable.value = false
  void loadDetail(id)
}

function ensureEditorVisible(): void {
  rightPane.value = 'write'
  mobilePane.value = 'write'
}

function applyEditActive(): void {
  const active = activeDetail.value
  if (!active) return
  draftSessionOpenedAtMs = Date.now()
  editingId.value = active.note.id
  baseline.value = snapshotFromRevision(active.current_revision)
  baselineVersion.value = active.note.current_version
  expectedVersionOverride.value = null
  savedMeta.value = { version: active.current_revision.version, updatedAt: active.note.updated_at }
  applyRevisionToDraft(active.current_revision)
  saveError.value = null
  conflict.value = null
  submitAttempt.value = null
  ensureEditorVisible()
}

function editCurrentNote(): void {
  const active = activeDetail.value
  if (!active) return
  // 同一随笔已有草稿（含未保存修改）：只切回编辑区，绝不重置草稿
  if (editingId.value === active.note.id) {
    ensureEditorVisible()
    return
  }
  withUnsavedGuard(
    '切换到其他随笔的编辑会放弃当前草稿',
    '当前有未保存的修改。可先保存再切换，或放弃这些修改（无法恢复）。只读浏览不会丢失草稿。',
    applyEditActive
  )
}

function applyEditHistorical(rev: PersonalNoteRevisionFull, active: PersonalNoteActiveDetail): void {
  draftSessionOpenedAtMs = Date.now()
  historicalRevision.value = rev
  editingId.value = active.note.id
  baseline.value = snapshotFromRevision(active.current_revision)
  baselineVersion.value = active.note.current_version
  expectedVersionOverride.value = null
  savedMeta.value = { version: active.current_revision.version, updatedAt: active.note.updated_at }
  applyRevisionToDraft(rev)
  saveError.value = null
  conflict.value = null
  submitAttempt.value = null
  ensureEditorVisible()
}

function editHistoricalVersion(): void {
  const rev = historicalRevision.value
  const active = activeDetail.value
  if (!rev || !active) return
  withUnsavedGuard(
    '编辑历史版本会替换当前草稿',
    '当前有未保存的修改。可先保存当前草稿，再基于历史版本重新编辑；或放弃当前修改。',
    () => applyEditHistorical(rev, active)
  )
}

async function viewRevision(version: number): Promise<void> {
  const active = activeDetail.value
  if (!active) return
  if (version === active.note.current_version) {
    backToLatest()
    return
  }
  const authSnap = captureAuthScope()
  const seq = ++detailSeq
  historicalLoading.value = true
  try {
    const rev = await getPersonalNoteRevision(active.note.id, version)
    if (seq !== detailSeq || !isAuthScopeCurrent(authSnap)) return
    historicalRevision.value = rev
    historicalVersion.value = version
    activeSource.value = null
  } catch (error) {
    if (seq !== detailSeq) return
    detailError.value = normalizePersonalNotesError(error).message
  } finally {
    if (seq === detailSeq) historicalLoading.value = false
  }
}

function backToLatest(): void {
  historicalRevision.value = null
  historicalVersion.value = null
  activeSource.value = null
}

// ---------------- 来源定位 ----------------
interface ActiveSource {
  noteId: string
  version: number
  paragraphIndex: number
  start: number
  end: number
  quote: string
}
const activeSource = ref<ActiveSource | null>(null)
const sourceUnavailable = ref(false)
const activeSourceAvailable = computed(() => Boolean(activeDetail.value && displayedRevision.value))

function selectSource(paragraph: ParagraphSlice): void {
  const rev = displayedRevision.value
  const active = activeDetail.value
  if (!rev || !active) return
  activeSource.value = {
    noteId: active.note.id,
    version: rev.version,
    paragraphIndex: paragraph.index,
    start: paragraph.start,
    end: paragraph.end,
    quote: paragraph.text
  }
  sourceUnavailable.value = false
}

function syncSourceAvailability(): void {
  if (activeSource.value && !activeSourceAvailable.value) {
    sourceUnavailable.value = true
  }
}

// ---------------- 删除 ----------------
const deleteModalOpen = ref(false)
const deleting = ref(false)
const deleteError = ref('')

async function performDelete(mode: 'soft' | 'permanent'): Promise<void> {
  const active = activeDetail.value
  if (!active || deleting.value) return
  deleting.value = true
  deleteError.value = ''
  const authSnap = captureAuthScope()
  const requestId = `pn-del-${generateId()}`.slice(0, 64)
  try {
    const res = await deletePersonalNote(active.note.id, {
      client_request_id: requestId,
      expected_version: active.note.current_version,
      permanent: mode === 'permanent'
    })
    if (!isAuthScopeCurrent(authSnap)) return
    deleteModalOpen.value = false
    if (editingId.value === active.note.id) {
      resetDraftToBlank()
    }
    if (mode === 'permanent') {
      detail.value = null
      readerMissing.value = true
      readingRevision.value = null
      historicalRevision.value = null
      historicalVersion.value = null
      stopPendingPoll()
      sourceUnavailable.value = Boolean(activeSource.value)
      notes.value = notes.value.filter((item) => item.id !== active.note.id)
      await refreshList({ silent: true })
    } else {
      sourceUnavailable.value = Boolean(activeSource.value)
      await loadDetail(res.note_id, { silent: true })
      await refreshList({ silent: true })
    }
  } catch (error) {
    if (!isAuthScopeCurrent(authSnap)) return
    const err = normalizePersonalNotesError(error)
    if (err.status === 409) {
      deleteError.value = '版本已更新，请先重新打开最新版本后再删除'
    } else if (err.status === 404) {
      deleteError.value = '随笔已不存在或已被彻底删除'
      await loadDetail(active.note.id, { silent: true })
    } else {
      deleteError.value = err.message
    }
  } finally {
    deleting.value = false
  }
}

// ---------------- 列表加载与筛选 ----------------
async function loadList(options: { append?: boolean; silent?: boolean } = {}): Promise<void> {
  const authSnap = captureAuthScope()
  const seq = ++listSeq
  if (!options.silent) {
    if (options.append) loadingMore.value = true
    else listLoading.value = true
    listError.value = ''
  }
  try {
    const params: Parameters<typeof listPersonalNotes>[0] = {
      limit: 50,
      include_deleted: true,
      tz: displayTz.value
    }
    if (appliedSearch.value) params.q = appliedSearch.value
    if (activeTag.value) params.tag = activeTag.value
    if (options.append && nextCursor.value) params.cursor = nextCursor.value
    const res = await listPersonalNotes(params)
    if (seq !== listSeq || !isAuthScopeCurrent(authSnap)) return
    if (options.append) {
      const existing = new Set(notes.value.map((item) => item.id))
      notes.value = [...notes.value, ...res.items.filter((item) => !existing.has(item.id))]
    } else {
      notes.value = res.items
    }
    nextCursor.value = res.next_cursor || null
    listError.value = ''
  } catch (error) {
    if (seq !== listSeq || !isAuthScopeCurrent(authSnap)) return
    if (!options.silent) listError.value = normalizePersonalNotesError(error).message
  } finally {
    if (seq === listSeq) {
      listLoading.value = false
      loadingMore.value = false
    }
  }
}

async function reloadList(): Promise<void> {
  nextCursor.value = null
  await loadList()
}

async function refreshList(options: { silent?: boolean } = {}): Promise<void> {
  nextCursor.value = null
  await loadList({ silent: options.silent ?? true })
}

async function loadMore(): Promise<void> {
  if (!nextCursor.value || loadingMore.value) return
  await loadList({ append: true })
}

function applySearch(): void {
  appliedSearch.value = searchQueryInput.value.trim()
  void reloadList()
}

function filterByTag(tag: string): void {
  activeTag.value = activeTag.value === tag ? '' : tag
  void reloadList()
}

function clearTagFilter(): void {
  activeTag.value = ''
  void reloadList()
}

// ---------------- 导出 ----------------
const exportError = ref('')
let exportNotesSeq = 0
async function exportNotes(format: 'json' | 'markdown'): Promise<void> {
  exportError.value = ''
  const authSnap = captureAuthScope()
  const seq = ++exportNotesSeq
  try {
    const blob = await downloadPersonalNotesExport(format, 'library')
    if (seq !== exportNotesSeq || !isAuthScopeCurrent(authSnap)) return
    const url = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    const stamp = new Date().toISOString().slice(0, 10).replace(/-/g, '')
    anchor.href = url
    anchor.download = `zhilan-personal-notes-library-${stamp}.${format === 'json' ? 'json' : 'md'}`
    document.body.appendChild(anchor)
    anchor.click()
    anchor.remove()
    URL.revokeObjectURL(url)
  } catch (error) {
    if (seq !== exportNotesSeq || !isAuthScopeCurrent(authSnap)) return
    exportError.value = normalizePersonalNotesError(error).message
  }
}

// ---------------- 未保存草稿统一保护 / 离页 ----------------
const leaveConfirmOpen = ref(false)
const leaveConfirmTitle = ref('')
const leaveConfirmMessage = ref('')
let leaveConfirmAction: (() => void | Promise<void>) | null = null
let leaveRouteResolve: ((ok: boolean) => void) | null = null

function needsDraftGuard(): boolean {
  return dirty.value || saving.value
}

const canSaveBeforeSwitch = computed(() => Boolean(draftBody.value.trim()) && !conflict.value)

function withUnsavedGuard(
  title: string,
  message: string,
  action: () => void | Promise<void>
): void {
  if (!needsDraftGuard()) {
    void action()
    return
  }
  askLeaveConfirm(title, message, action)
}

function askLeaveConfirm(title: string, message: string, action: () => void | Promise<void>): void {
  leaveConfirmTitle.value = title
  leaveConfirmMessage.value = message
  leaveConfirmAction = action
  leaveConfirmOpen.value = true
}

function cancelLeaveConfirm(): void {
  leaveConfirmOpen.value = false
  leaveConfirmAction = null
  ensureEditorVisible()
  if (leaveRouteResolve) {
    const resolve = leaveRouteResolve
    leaveRouteResolve = null
    resolve(false)
  }
}

async function confirmSaveThenSwitch(): Promise<void> {
  const action = leaveConfirmAction
  const routeResolve = leaveRouteResolve
  leaveConfirmOpen.value = false
  leaveConfirmAction = null
  leaveRouteResolve = null
  // 保存期间点击“保存并继续”：等待同一在途保存结束；否则发起一次保存
  const outcome = saving.value
    ? await (activeSavePromise ?? Promise.resolve<SaveOutcome>({ ok: false, clean: false }))
    : await handleSave()
  if (!outcome.ok) {
    // 保存失败/冲突/响应失效：留在当前草稿，错误与冲突提示由保存流程展示
    if (routeResolve) routeResolve(false)
    ensureEditorVisible()
    return
  }
  if (!outcome.clean || needsDraftGuard()) {
    // 本次保存已成功，但保存期间又有新修改（或目标已变化）：不得自动丢弃，重新确认
    if (routeResolve) leaveRouteResolve = routeResolve
    askLeaveConfirm(
      '刚才的保存已完成，但当前仍有未保存的修改',
      '保存期间新增的修改尚未保存。可先保存当前内容再继续，或放弃这些修改（无法恢复）。',
      action ?? (() => {})
    )
    return
  }
  if (routeResolve) {
    routeResolve(true)
    return
  }
  if (action) await action()
}

function confirmLeave(): void {
  // 放弃修改并继续：使在途保存的迟到响应失效；服务端可能已落库的记录由刷新列表呈现
  leaveConfirmOpen.value = false
  const action = leaveConfirmAction
  leaveConfirmAction = null
  const routeResolve = leaveRouteResolve
  leaveRouteResolve = null
  saveSeq += 1
  saving.value = false
  submitAttempt.value = null
  if (routeResolve) {
    routeResolve(true)
    return
  }
  if (action) void action()
}

onBeforeRouteLeave(() => {
  if (!needsDraftGuard()) return true
  leaveConfirmTitle.value = '离开前还有未保存的修改'
  leaveConfirmMessage.value = '离开后这些修改将丢失；可先保存再离开，或放弃修改。'
  leaveConfirmOpen.value = true
  return new Promise<boolean>((resolve) => {
    leaveRouteResolve = resolve
  })
})

function onBeforeUnload(event: BeforeUnloadEvent): void {
  if (!needsDraftGuard()) return
  event.preventDefault()
  event.returnValue = ''
}

function resetPrivateState(): void {
  listSeq += 1
  detailSeq += 1
  saveSeq += 1
  stopPendingPoll()
  notes.value = []
  nextCursor.value = null
  listError.value = ''
  listLoading.value = false
  searchingReset()
  selectedId.value = null
  detail.value = null
  detailError.value = ''
  readerMissing.value = false
  historicalRevision.value = null
  historicalVersion.value = null
  readingRevision.value = null
  activeSource.value = null
  sourceUnavailable.value = false
  saveError.value = null
  conflict.value = null
  deleteError.value = ''
  deleteModalOpen.value = false
  leaveConfirmOpen.value = false
  leaveConfirmAction = null
  if (leaveRouteResolve) {
    const resolve = leaveRouteResolve
    leaveRouteResolve = null
    resolve(false)
  }
  immersiveReading.value = false
  resetDraftToBlank()
}

function searchingReset(): void {
  searchQueryInput.value = ''
  appliedSearch.value = ''
  activeTag.value = ''
}

watch([authScope, authGeneration], () => {
  resetPrivateState()
  if (authScope.value) void loadList()
})

onMounted(() => {
  window.addEventListener('beforeunload', onBeforeUnload)
  void loadList()
})

onBeforeUnmount(() => {
  exportNotesSeq += 1
  window.removeEventListener('beforeunload', onBeforeUnload)
  stopPendingPoll()
})
</script>
