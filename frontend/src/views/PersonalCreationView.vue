<template>
  <div class="flex h-full min-h-0 flex-col overflow-hidden bg-page" data-testid="personal-creation-view">
    <div class="shrink-0 border-b border-line-subtle bg-surface/80 px-2 pb-1.5 pt-2 sm:px-6 sm:pb-2 sm:pt-3">
      <div class="mx-auto max-w-[1440px]">
        <PageHeader title="智能创作" context="素材 → 提纲 → 双版本 → 编辑导出（合成演示）">
          <template #actions>
            <div class="flex items-center gap-1.5 sm:gap-2">
              <RouterLink
                to="/personal/notes"
                class="inline-flex min-h-11 items-center rounded-xl border border-line px-2.5 text-xs text-content-secondary hover:bg-surface-hover sm:px-3 sm:text-sm"
              >
                返回随笔
              </RouterLink>
              <button
                type="button"
                data-testid="creation-reset"
                class="inline-flex min-h-11 items-center rounded-xl border border-line px-2.5 text-xs text-content-secondary hover:bg-surface-hover sm:px-3 sm:text-sm"
                @click="requestReset"
              >
                重置演示
              </button>
            </div>
          </template>
        </PageHeader>

        <div
          class="mt-1.5 flex flex-wrap items-center gap-2 rounded-xl border border-lake-content/20 bg-lake-soft px-2.5 py-1 text-xs text-lake-content sm:mt-2 sm:px-3 sm:py-1.5"
          data-testid="creation-demo-banner"
        >
          <span class="shrink-0 font-semibold">合成数据 · 本地模拟</span>
          <details class="min-w-0 flex-1" data-testid="creation-demo-details">
            <summary class="inline-flex min-h-8 cursor-pointer items-center text-xs text-lake-content">演示说明</summary>
            <p class="mt-1 text-[11px] leading-5 text-lake-content/90">
              不调用真实模型，不读写真实个人数据；当前状态均为本地内存模拟（未持久化）。
            </p>
          </details>
          <label class="inline-flex min-h-8 shrink-0 cursor-pointer items-center gap-1.5">
            <input v-model="simulateModelUnavailable" type="checkbox" data-testid="creation-simulate-unavailable" />
            演练模型不可用
          </label>
        </div>

        <details class="mt-1.5 sm:mt-2" data-testid="creation-steps-details">
          <summary
            class="flex min-h-9 cursor-pointer items-center gap-2 rounded-xl border border-line bg-surface px-3 text-xs text-content-secondary"
          >
            <span class="font-medium text-content">步骤 {{ currentStepIndex + 1 }}/{{ steps.length }} · {{ currentStepLabel }}</span>
            <span class="ml-auto text-content-muted">展开切换</span>
          </summary>
          <ol class="mt-1 flex items-center gap-1 overflow-x-auto pb-1" aria-label="创作步骤">
            <li v-for="(step, index) in steps" :key="step.key" class="flex shrink-0 items-center gap-1">
              <button
                type="button"
                :data-testid="`creation-step-${step.key}`"
                :aria-current="currentStep === step.key ? 'step' : undefined"
                class="inline-flex min-h-11 items-center gap-2 rounded-full border px-3 text-xs font-medium transition-colors"
                :class="[
                  currentStep === step.key
                    ? 'border-primary-500/40 bg-info-soft text-primary-600'
                    : 'border-line bg-surface text-content-muted hover:bg-surface-hover',
                  !isStepAvailable(step.key) ? 'cursor-not-allowed opacity-45' : ''
                ]"
                :disabled="!isStepAvailable(step.key)"
                @click="requestStep(step.key)"
              >
                <span
                  class="inline-flex h-5 w-5 items-center justify-center rounded-full text-[11px]"
                  :class="currentStep === step.key ? 'bg-primary-500 text-white' : 'bg-surface-subtle text-content-muted'"
                >{{ index + 1 }}</span>
                {{ step.label }}
              </button>
              <span v-if="index < steps.length - 1" class="h-px w-4 bg-line" aria-hidden="true" />
            </li>
          </ol>
        </details>
      </div>
    </div>

    <div class="flex-1 min-h-0 overflow-hidden">
      <!-- 步骤 1：素材选择与快照锁定 -->
      <section
        v-if="currentStep === 'materials'"
        class="mx-auto flex h-full max-w-[1180px] min-h-0 flex-col gap-2 p-2 sm:gap-3 sm:p-5"
        data-testid="creation-materials-step"
      >
        <div class="min-h-0 flex-1 overflow-y-auto rounded-2xl border border-line bg-surface p-3 sm:p-5">
          <div class="flex flex-wrap items-start justify-between gap-2">
            <div>
              <h2 class="text-base font-semibold text-content-strong">选择要用于创作的随笔</h2>
              <p class="mt-1 text-sm text-content-muted">
                默认不勾选任何素材；选择后先预览，再凭预览指纹锁定快照。未选择或空列表不会扩为整库。
              </p>
            </div>
            <span class="rounded-full border border-line bg-surface-muted px-2.5 py-1 text-xs text-content-muted">
              合成素材 {{ notes.length }} 条
            </span>
          </div>

          <div class="mt-4 grid gap-2" data-testid="creation-note-list">
            <label
              v-for="note in notes"
              :key="note.id"
              :data-testid="`creation-note-${note.id}`"
              class="flex cursor-pointer items-start gap-3 rounded-xl border p-3 transition-colors"
              :class="
                selectedIds.includes(note.id)
                  ? 'border-primary-500/40 bg-info-soft/50'
                  : 'border-line bg-paper hover:bg-surface-hover'
              "
            >
              <input
                type="checkbox"
                class="mt-1 h-5 w-5 shrink-0"
                :checked="selectedIds.includes(note.id)"
                :disabled="!!snapshot"
                :aria-label="`选择素材：${note.title}`"
                @change="toggleNote(note.id)"
              />
              <span class="min-w-0 flex-1">
                <span class="flex flex-wrap items-center gap-2">
                  <span class="font-medium text-content">{{ note.title }}</span>
                  <span class="text-xs text-content-muted">{{ formatShortDate(note.event_time) }} · v{{ note.version }}</span>
                  <span
                    v-for="tag in note.tags"
                    :key="tag"
                    class="rounded-full bg-surface-subtle px-2 py-0.5 text-[11px] text-content-muted"
                  >#{{ tag }}</span>
                </span>
                <span class="mt-1 block whitespace-pre-wrap text-sm leading-6 text-content-secondary">{{ note.body }}</span>
              </span>
            </label>
          </div>

          <div
            v-if="preview"
            class="mt-4 rounded-xl border border-line bg-surface-muted p-3 text-sm"
            data-testid="creation-preview-panel"
          >
            <div class="flex flex-wrap items-center gap-2">
              <span class="font-medium text-content">预览：{{ preview.item_count }} 条</span>
              <code class="max-w-full truncate rounded bg-surface px-2 py-0.5 text-xs text-content-muted" data-testid="creation-preview-sha">
                {{ preview.selection_sha256 }}
              </code>
              <span class="text-xs text-content-muted">锁定快照时必须携带该指纹</span>
            </div>
            <p v-if="preview.item_count === 0" class="mt-2 text-danger-content">空选择不能锁定快照，也不会扩为整库。</p>
          </div>

          <div
            v-if="errorMessage"
            class="mt-3 rounded-xl border border-danger/30 bg-danger-soft px-3 py-2 text-sm text-danger-content"
            role="alert"
            data-testid="creation-error"
          >{{ errorMessage }}</div>

          <div
            v-if="snapshot"
            class="mt-4 rounded-xl border border-success/30 bg-success-soft p-3 text-sm text-success-content"
            data-testid="creation-snapshot-locked"
          >
            <p class="font-semibold">快照已锁定（演示内存，未写入数据库）</p>
            <p class="mt-1 break-all text-xs">snapshot_sha256：{{ snapshot.snapshot_sha256 }}</p>
            <p class="mt-0.5 text-xs">条目 {{ snapshot.item_count }} · 已排除未勾选素材</p>
          </div>
        </div>

        <div class="shrink-0 rounded-2xl border border-line bg-surface p-3 sm:flex sm:items-center sm:gap-3">
          <p class="text-xs leading-5 text-content-muted">
            预览只读取当前合成素材；之后新增、修改、删除或排除变化都会使旧指纹失效并返回 409。
          </p>
          <div class="mt-2 flex gap-2 sm:ml-auto sm:mt-0">
            <button
              type="button"
              data-testid="creation-preview-button"
              class="inline-flex min-h-11 items-center rounded-xl border border-line px-4 text-sm font-medium text-content hover:bg-surface-hover disabled:opacity-40"
              :disabled="previewLoading || !!snapshot"
              @click="handlePreview"
            >
              {{ previewLoading ? '预览中…' : '预览选择' }}
            </button>
            <button
              type="button"
              data-testid="creation-lock-snapshot"
              class="inline-flex min-h-11 items-center rounded-xl bg-primary-500 px-4 text-sm font-semibold text-white hover:bg-primary-600 disabled:opacity-40"
              :disabled="!preview || !!snapshot || preview.item_count === 0 || lockLoading"
              @click="handleLockSnapshot"
            >
              {{ lockLoading ? '锁定中…' : '锁定素材快照' }}
            </button>
          </div>
        </div>
      </section>

      <!-- 步骤 2：事实提纲与确认 -->
      <section
        v-else-if="currentStep === 'outline' && outline && snapshot"
        class="mx-auto flex h-full max-w-[1180px] min-h-0 flex-col gap-3 p-3 sm:p-5"
        data-testid="creation-outline-step"
      >
        <div class="min-h-0 flex-1 overflow-y-auto rounded-2xl border border-line bg-paper p-4 sm:p-5">
          <div class="flex flex-wrap items-center gap-2">
            <h2 class="text-base font-semibold text-content-strong">事实提纲 · v{{ outline.version }}</h2>
            <span class="rounded-full bg-warning-soft px-2 py-0.5 text-xs text-warning-content">演示内存 · 未持久化</span>
            <span class="ml-auto break-all text-xs text-content-muted">快照 {{ snapshot.snapshot_sha256.slice(0, 12) }}…</span>
          </div>
          <p class="mt-1 text-sm text-content-muted">
            逐条核对后勾选。事实/意向必须保留来源；无来源内容只能标为“创作建议”，不能冒充证据。意向不能被改写成已决定。
          </p>

          <div class="mt-4 grid gap-3">
            <div
              v-for="(item, index) in outline.items"
              :key="item.id"
              :data-testid="`creation-outline-item-${item.id}`"
              class="rounded-xl border border-line bg-surface p-3"
            >
              <div class="flex flex-wrap items-center gap-2">
                <span class="text-xs font-semibold text-content-muted">提纲点 {{ index + 1 }}</span>
                <span
                  class="rounded-full px-2 py-0.5 text-[11px]"
                  :class="
                    item.kind === 'goal'
                      ? 'bg-warning-soft text-warning-content'
                      : item.kind === 'suggestion'
                        ? 'bg-lake-soft text-lake-content'
                        : 'bg-success-soft text-success-content'
                  "
                >
                  {{ item.kind === 'goal' ? '意向 · 尚未决定' : item.kind === 'suggestion' ? '创作建议 · 非事实' : '事实' }}
                </span>
                <button
                  v-if="item.relation === 'suggestion' || !item.source_ids.length"
                  type="button"
                  class="inline-flex min-h-11 items-center rounded-full border border-lake-content/30 bg-lake-soft px-3 text-xs text-lake-content lg:min-h-9"
                  :data-testid="`creation-outline-suggestion-${item.id}`"
                  @click="openSuggestion()"
                >
                  无来源建议 · 查看说明
                </button>
                <button
                  v-for="sid in item.source_ids"
                  :key="sid"
                  type="button"
                  class="inline-flex min-h-11 items-center gap-1 rounded-full border border-line bg-surface-muted px-3 text-xs text-content-secondary hover:bg-surface-hover lg:min-h-9"
                  :data-testid="`creation-outline-source-${item.id}-${sid}`"
                  :data-source-id="sid"
                  @click="openSource(sid, $event)"
                >
                  查看来源 · {{ sourceLabel(sid) }}
                </button>
                <label class="ml-auto inline-flex min-h-11 cursor-pointer items-center gap-1.5 text-xs text-content-secondary lg:min-h-9">
                  <input v-model="item.checked" type="checkbox" :data-testid="`creation-outline-check-${item.id}`" @change="onOutlineCheckChange" />
                  已核对
                </label>
              </div>
              <textarea
                v-model="item.text"
                rows="2"
                :data-testid="`creation-outline-text-${item.id}`"
                class="mt-2 min-h-16 w-full resize-y rounded-lg border border-line-control bg-surface px-3 py-2 text-sm leading-6 text-content focus:outline-none focus:ring-2 focus:ring-focus/40"
                :aria-label="`提纲点 ${index + 1} 文本`"
                @input="onOutlineTextInput"
              />
            </div>
          </div>

          <div
            v-if="sourcePanelKind === 'quote' && activeSource"
            class="mt-3 rounded-xl border border-lake-content/30 bg-lake-soft p-3 text-sm"
            data-testid="creation-outline-source-panel"
          >
            <div class="flex items-start justify-between gap-2">
              <div>
                <p class="text-xs font-semibold text-lake-content">来源定位</p>
                <h3 class="mt-0.5 font-semibold text-content">{{ activeSource.note_title }}</h3>
              </div>
              <button
                type="button"
                class="inline-flex min-h-11 min-w-11 items-center justify-center rounded-full text-content-muted hover:bg-surface-hover"
                aria-label="关闭来源面板"
                @click="closeSource(true)"
              >×</button>
            </div>
            <p class="mt-1 text-xs text-content-muted">
              {{ activeSource.note_id }} @ v{{ activeSource.note_version }} · [{{ activeSource.char_start }}, {{ activeSource.char_end }}) · {{ formatLongDate(activeSource.event_time) }}
            </p>
            <p v-if="!activeSource.available" class="mt-2 text-danger-content">来源已失效，不展示已删除原文。</p>
            <blockquote v-else class="mt-2 rounded-lg bg-surface p-2.5 leading-6 text-content">{{ activeSource.quote }}</blockquote>
          </div>
          <div
            v-if="sourcePanelKind === 'suggestion'"
            class="mt-3 rounded-xl border border-lake-content/30 bg-lake-soft p-3 text-sm"
            data-testid="creation-outline-suggestion-panel"
          >
            <div class="flex items-center justify-between gap-2">
              <strong class="text-lake-content">无来源建议</strong>
              <button
                type="button"
                class="inline-flex min-h-11 min-w-11 items-center justify-center rounded-full text-content-muted hover:bg-surface-hover"
                aria-label="关闭建议说明"
                @click="closeSource(true)"
              >×</button>
            </div>
            <p class="mt-1 leading-6 text-content-secondary">
              这是一条创作建议，没有原文证据，不能作为事实或来源引用展示，也不会在生成时冒充原文证据。
            </p>
          </div>

          <div
            v-if="confirmationMessage"
            class="mt-3 rounded-xl border border-warning/30 bg-warning-soft px-3 py-2 text-sm text-warning-content"
            data-testid="creation-outline-notice"
          >{{ confirmationMessage }}</div>
          <div
            v-if="errorMessage"
            class="mt-3 rounded-xl border border-danger/30 bg-danger-soft px-3 py-2 text-sm text-danger-content"
            role="alert"
            data-testid="creation-error"
          >{{ errorMessage }}</div>
          <div
            v-if="confirmation && isConfirmationCurrent(confirmation, outline, snapshot)"
            class="mt-3 rounded-xl border border-success/30 bg-success-soft px-3 py-2 text-sm text-success-content"
            data-testid="creation-outline-confirmed"
          >
            提纲已确认（演示内存）：v{{ confirmation.outline_version }} · 绑定快照 {{ confirmation.snapshot_sha256.slice(0, 12) }}… · 确认后再次编辑提纲会失效并要求重新确认。
          </div>
        </div>

        <div class="shrink-0 rounded-2xl border border-line bg-surface p-3 sm:flex sm:items-center sm:gap-3">
          <p class="text-xs leading-5 text-content-muted">
            模型不可用不影响提纲编辑；生成前必须确认当前提纲版本，修改后旧确认立即失效。
          </p>
          <div class="mt-2 flex flex-wrap gap-2 sm:ml-auto sm:mt-0">
            <button
              type="button"
              data-testid="creation-confirm-outline"
              class="inline-flex min-h-11 items-center rounded-xl border border-line px-4 text-sm font-medium text-content hover:bg-surface-hover disabled:opacity-40"
              :disabled="confirmLoading || !allOutlineChecked"
              @click="handleConfirmOutline"
            >
              {{ confirmLoading ? '确认中…' : '确认提纲' }}
            </button>
            <button
              type="button"
              data-testid="creation-generate"
              class="inline-flex min-h-11 items-center rounded-xl bg-primary-500 px-4 text-sm font-semibold text-white hover:bg-primary-600 disabled:opacity-40"
              :disabled="generateLoading || !confirmation || !isConfirmationCurrent(confirmation, outline, snapshot)"
              @click="handleGenerate"
            >
              {{ generateLoading ? '生成中…' : '生成两版草稿（模拟）' }}
            </button>
          </div>
        </div>
      </section>

      <!-- 步骤 3：双版本对照 + 来源面板 -->
      <section
        v-else-if="currentStep === 'compare' && versions.length >= 2"
        class="mx-auto flex h-full max-w-[1440px] min-h-0 flex-col gap-1.5 p-1.5 sm:gap-3 sm:p-4"
        data-testid="creation-compare-step"
      >
        <div
          class="shrink-0 flex flex-wrap items-center gap-1.5 rounded-2xl border border-line bg-surface px-2 py-1.5 sm:gap-2 sm:px-3 sm:py-2"
        >
          <div
            v-if="activeCompareSelection?.kind === 'batch'"
            class="flex rounded-full border border-line bg-surface-muted p-0.5"
            role="tablist"
            aria-label="阅读版本切换"
          >
            <button
              v-for="tab in readerTabs"
              :key="tab.key"
              type="button"
              role="tab"
              :aria-selected="readerTab === tab.key"
              :data-testid="`creation-reader-tab-${tab.key}`"
              class="inline-flex min-h-11 items-center rounded-full px-3 text-xs font-medium lg:min-h-9"
              :class="readerTab === tab.key ? 'bg-surface text-primary-600 shadow-sm' : 'text-content-muted'"
              @click="setReaderTab(tab.key)"
            >
              {{ tab.label }}
            </button>
          </div>
          <label
            class="inline-flex min-h-11 items-center gap-1.5 rounded-xl border border-line bg-surface px-2 text-xs text-content-secondary lg:min-h-9"
            data-testid="creation-compare-batch-wrap"
          >
            <span class="shrink-0">批次/版本</span>
            <select
              v-model="compareSelectionKey"
              data-testid="creation-compare-batch"
              class="min-h-9 max-w-[150px] rounded-lg border border-line-control bg-surface px-1.5 text-xs text-content sm:max-w-[220px]"
              @change="onCompareSelectionChange"
            >
              <optgroup label="生成批次">
                <option v-for="batch in compareBatches" :key="batch.batchId" :value="`batch:${batch.batchId}`">
                  第{{ batch.index }}批 · v{{ batch.versions.map((v) => v.version).join('/') }}
                </option>
              </optgroup>
              <optgroup v-if="manualVersions.length" label="人工版本">
                <option v-for="version in manualVersions" :key="version.version" :value="`version:${version.version}`">
                  人工 v{{ version.version }} · {{ version.title }}
                </option>
              </optgroup>
            </select>
          </label>
          <span class="rounded-full bg-warning-soft px-2 py-0.5 text-xs text-warning-content">合成草稿 · 演示内存</span>
          <span class="hidden text-xs text-content-muted sm:inline">两版事实锁定：时间、人物、数字、决定与不确定性一致；意向仍写作“想法/还没决定”。</span>
          <button
            type="button"
            data-testid="creation-go-edit"
            class="ml-auto inline-flex min-h-11 items-center rounded-xl bg-primary-500 px-3 text-sm font-semibold text-white hover:bg-primary-600 lg:min-h-9"
            @click="requestStep('edit')"
          >
            编辑与版本
          </button>
        </div>

        <div class="flex-1 min-h-0 overflow-hidden">
          <div class="grid h-full min-h-0 gap-2 lg:grid-cols-[minmax(0,1fr)_300px]">
            <div
              ref="readingScrollRef"
              class="min-h-0 overflow-y-auto rounded-2xl border border-line bg-paper p-2 sm:p-5"
              data-testid="creation-reading-pane"
            >
              <div
                v-if="readerTab !== 'compare'"
                class="grid gap-2 sm:gap-3"
                :data-testid="`creation-draft-${readerTab}`"
              >
                <article
                  v-for="version in visibleVersions"
                  :key="version.version"
                  class="rounded-xl border border-line bg-surface p-2.5 sm:p-4"
                >
                  <div class="flex flex-wrap items-center gap-2">
                    <span class="text-xs font-semibold uppercase tracking-wide text-content-muted">
                      {{ variantLabel(version.variant) }} · v{{ version.version }}
                    </span>
                    <span class="text-xs text-content-muted">{{ version.title }}</span>
                  </div>
                  <div class="mt-2 grid gap-3">
                    <div
                      v-for="paragraph in version.paragraphs"
                      :key="paragraph.id"
                      class="group rounded-lg px-2 py-1.5 transition-colors hover:bg-surface-muted"
                      :data-testid="`creation-para-${version.variant}-${paragraph.paragraph_index}`"
                    >
                      <p class="paper-prose text-[15px] leading-7 text-content sm:text-base sm:leading-8">{{ paragraph.text }}</p>
                      <div v-if="paragraph.source_ids.length" class="mt-1.5 flex flex-wrap gap-1.5">
                        <button
                          v-for="sid in paragraph.source_ids"
                          :key="sid"
                          type="button"
                          class="inline-flex min-h-11 items-center gap-1 rounded-full border px-3 text-xs transition-colors lg:min-h-9"
                          :class="
                            activeSourceId === sid
                              ? 'border-lake-content bg-lake-soft text-lake-content'
                              : 'border-line bg-surface text-content-muted hover:border-lake-content/50 hover:text-lake-content'
                          "
                          :data-testid="`creation-source-chip-${version.variant}-${paragraph.paragraph_index}-${sid}`"
                          :data-source-chip="`${version.variant}-${sid}`"
                          :data-source-id="sid"
                          :aria-label="`查看来源：${sourceLabel(sid)}`"
                          @click="openSource(sid, $event, `${version.variant}-${sid}`)"
                        >
                          <span class="font-medium">{{ sourceLabel(sid) }}</span>
                          <span class="opacity-70">第 {{ sourceParagraphIndex(sid) + 1 }} 段</span>
                        </button>
                      </div>
                    </div>
                  </div>
                </article>
              </div>

              <div v-else class="grid gap-4 lg:grid-cols-2" data-testid="creation-draft-compare">
                <article
                  v-for="version in compareGridVersions"
                  :key="version.version"
                  class="rounded-xl border border-line bg-surface p-3"
                >
                  <div class="flex items-center gap-2">
                    <span class="text-xs font-semibold text-content-muted">{{ variantLabel(version.variant) }} · v{{ version.version }}</span>
                    <span class="truncate text-xs text-content-muted">{{ version.title }}</span>
                  </div>
                  <div class="mt-2 grid gap-3">
                    <div
                      v-for="paragraph in version.paragraphs"
                      :key="paragraph.id"
                      class="rounded-lg px-2 py-1.5 hover:bg-surface-muted"
                      :data-testid="`creation-compare-${version.variant}-${paragraph.paragraph_index}`"
                    >
                      <p class="paper-prose text-[15px] leading-7 text-content">{{ paragraph.text }}</p>
                      <div v-if="paragraph.source_ids.length" class="mt-1.5 flex flex-wrap gap-1.5">
                        <button
                          v-for="sid in paragraph.source_ids"
                          :key="sid"
                          type="button"
                          class="inline-flex min-h-11 items-center gap-1 rounded-full border border-line bg-surface px-3 text-xs text-content-muted hover:border-lake-content/50 hover:text-lake-content lg:min-h-9"
                          :data-testid="`creation-compare-chip-${version.variant}-${paragraph.paragraph_index}-${sid}`"
                          :data-source-chip="`compare-${version.variant}-${sid}`"
                          :data-source-id="sid"
                          @click="openSource(sid, $event, `compare-${version.variant}-${sid}`)"
                        >
                          {{ sourceLabel(sid) }} · 第 {{ sourceParagraphIndex(sid) + 1 }} 段
                        </button>
                      </div>
                    </div>
                  </div>
                </article>
              </div>
            </div>

            <!-- 桌面来源面板：由当前稳定来源对象整体渲染，不沿用上一次标题/日期 -->
            <aside
              class="hidden min-h-0 overflow-y-auto rounded-2xl border border-line bg-surface p-4 lg:block"
              data-testid="creation-source-panel-desktop"
              aria-label="来源定位"
            >
              <div v-if="sourcePanelKind === 'quote' && activeSource" data-testid="creation-source-panel-content">
                <div class="flex items-start justify-between gap-2">
                  <div>
                    <p class="text-xs font-semibold text-lake-content">来源定位</p>
                    <h3 class="mt-1 text-base font-semibold text-content" data-testid="creation-source-title">{{ activeSource.note_title }}</h3>
                  </div>
                  <button
                    type="button"
                    class="inline-flex min-h-11 min-w-11 items-center justify-center rounded-full text-content-muted hover:bg-surface-hover"
                    aria-label="关闭来源面板"
                    data-testid="creation-source-close"
                    @click="closeSource(true)"
                  >×</button>
                </div>
                <div v-if="!activeSource.available" class="mt-3 rounded-xl border border-danger/30 bg-danger-soft p-3 text-sm text-danger-content">
                  来源已失效（{{ activeSource.reason || 'source_unavailable' }}），不展示已删除原文。
                </div>
                <template v-else>
                  <dl class="mt-3 grid gap-1.5 text-xs text-content-muted">
                    <div class="flex gap-2"><dt class="w-14 shrink-0">修订</dt><dd>{{ activeSource.note_id }} @ v{{ activeSource.note_version }}</dd></div>
                    <div class="flex gap-2"><dt class="w-14 shrink-0">时间</dt><dd>{{ formatLongDate(activeSource.event_time) }}</dd></div>
                    <div class="flex gap-2"><dt class="w-14 shrink-0">范围</dt><dd>[{{ activeSource.char_start }}, {{ activeSource.char_end }}) · Unicode 码点</dd></div>
                    <div class="flex gap-2"><dt class="w-14 shrink-0">哈希</dt><dd class="break-all">{{ activeSource.quote_hash.slice(0, 16) }}…</dd></div>
                  </dl>
                  <blockquote class="mt-3 rounded-xl border border-lake-content/20 bg-lake-soft p-3 text-sm leading-6 text-content">
                    {{ activeSource.quote }}
                  </blockquote>
                </template>
              </div>
              <div v-else-if="sourcePanelKind === 'suggestion'" data-testid="creation-source-panel-content">
                <p class="text-xs font-semibold text-lake-content">无来源建议</p>
                <p class="mt-2 text-sm leading-6 text-content-secondary">
                  这是一条创作建议，没有原文证据，不能作为事实或来源引用展示；正式生成链路不会把它当证据。
                </p>
                <button type="button" class="mt-3 min-h-11 rounded-xl border border-line px-3 text-sm" @click="closeSource(true)">关闭</button>
              </div>
              <div v-else class="grid h-full place-items-center px-2 text-center text-sm leading-6 text-content-muted" data-testid="creation-source-empty">
                点击正文段落后的来源标签，在这里核对标题、修订、时间、字符范围与原文摘录。
              </div>
            </aside>
          </div>
        </div>

        <!-- 手机来源底部面板 -->
        <div
          v-if="sourcePanelKind"
          class="fixed inset-x-0 bottom-0 z-30 max-h-[70vh] overflow-y-auto rounded-t-2xl border-t border-line bg-surface p-4 shadow-xl lg:hidden"
          data-testid="creation-source-panel-mobile"
          role="dialog"
          aria-label="来源定位"
        >
          <div class="flex items-center justify-between gap-2">
            <strong class="text-sm text-content">来源面板</strong>
            <button
              type="button"
              class="inline-flex min-h-11 min-w-11 items-center justify-center rounded-full border border-line text-content"
              data-testid="creation-source-close-mobile"
              @click="closeSource(true)"
            >关闭</button>
          </div>
          <div v-if="sourcePanelKind === 'quote' && activeSource" class="mt-3">
            <h3 class="text-base font-semibold text-content">{{ activeSource.note_title }}</h3>
            <p class="mt-1 text-xs text-content-muted">{{ activeSource.note_id }} @ v{{ activeSource.note_version }} · [{{ activeSource.char_start }}, {{ activeSource.char_end }})</p>
            <blockquote v-if="activeSource.available" class="mt-2 rounded-xl bg-lake-soft p-3 text-sm leading-6">{{ activeSource.quote }}</blockquote>
            <p v-else class="mt-2 rounded-xl bg-danger-soft p-3 text-sm text-danger-content">来源已失效，不展示原文。</p>
          </div>
          <p v-else class="mt-3 text-sm leading-6 text-content-secondary">无来源建议，不能作为原文证据。</p>
        </div>
      </section>

      <!-- 步骤 4：编辑、版本保存、导出 -->
      <section
        v-else-if="currentStep === 'edit' && versions.length"
        class="mx-auto flex h-full max-w-[1320px] min-h-0 flex-col gap-2 p-2 sm:gap-3 sm:p-5"
        data-testid="creation-edit-step"
      >
        <div class="min-h-0 flex-1 overflow-hidden">
          <div class="grid h-full min-h-0 gap-2 lg:grid-cols-[240px_minmax(0,1fr)]">
            <aside
              class="min-h-0 overflow-y-auto rounded-2xl border border-line bg-surface p-3"
              :class="showVersionHistory ? 'block' : 'hidden lg:block'"
              data-testid="creation-version-history"
            >
              <div class="flex items-center justify-between gap-2">
                <h2 class="text-sm font-semibold text-content">版本历史</h2>
                <button
                  type="button"
                  class="inline-flex min-h-11 items-center rounded-lg border border-line px-2 text-xs text-content-secondary lg:hidden"
                  data-testid="creation-version-history-close"
                  @click="showVersionHistory = false"
                >收起</button>
              </div>
              <p class="mt-1 text-xs text-content-muted">保存新版本不覆盖旧稿；当前演示仅存内存。</p>
              <div class="mt-3 grid gap-2">
                <button
                  v-for="v in versions"
                  :key="v.version"
                  type="button"
                  class="min-h-11 rounded-xl border px-3 py-2 text-left text-xs"
                  :class="editBaseVersion === v.version ? 'border-primary-500/40 bg-info-soft text-primary-600' : 'border-line text-content-secondary'"
                  :data-testid="`creation-version-${v.version}`"
                  @click="selectEditVersion(v.version)"
                >
                  <span class="font-semibold">v{{ v.version }} · {{ v.variant === 'original' ? '原声' : v.variant === 'prose' ? '散文' : '手改' }}</span>
                  <span class="mt-0.5 block text-content-muted">{{ formatShortDate(v.created_at) }}{{ v.parent_version ? ` · 父 v${v.parent_version}` : ' · 初始' }}</span>
                </button>
              </div>
            </aside>

            <div
              ref="editPaneRef"
              class="min-h-0 overflow-y-auto rounded-2xl border border-line bg-paper p-3 sm:p-5"
              data-testid="creation-edit-pane"
              @focusin="ensureEditControlVisible"
            >
              <div class="flex flex-wrap items-center gap-2">
                <h2 class="text-base font-semibold text-content-strong">编辑草稿</h2>
                <span class="rounded-full bg-warning-soft px-2 py-0.5 text-xs text-warning-content">合成演示 · 内存版本</span>
                <span v-if="editDirty" class="text-xs text-warning-content" data-testid="creation-edit-dirty">有未保存修改</span>
                <button
                  type="button"
                  class="ml-auto inline-flex min-h-11 items-center rounded-xl border border-line px-3 text-xs text-content-secondary lg:hidden"
                  data-testid="creation-toggle-versions"
                  @click="showVersionHistory = !showVersionHistory"
                >版本历史 ({{ versions.length }})</button>
              </div>
              <label class="mt-3 block text-xs text-content-muted">
                标题
                <input
                  v-model="editTitle"
                  class="mt-1 min-h-11 w-full rounded-xl border border-line-control bg-surface px-3 text-sm text-content"
                  data-testid="creation-edit-title"
                  @input="markDraftEdited"
                />
              </label>
              <div class="mt-3 grid gap-3">
                <label
                  v-for="(para, index) in editParagraphs"
                  :key="para.id"
                  class="block text-xs text-content-muted"
                >
                  第 {{ index + 1 }} 段（来源：{{ para.source_ids.length ? para.source_ids.map(sourceLabel).join('、') : '无来源' }}）
                  <textarea
                    v-model="para.text"
                    rows="3"
                    class="mt-1 w-full resize-y rounded-xl border border-line-control bg-surface px-3 py-2 text-sm leading-7 text-content"
                    :data-testid="`creation-edit-para-${index}`"
                    @input="markDraftEdited"
                  />
                </label>
              </div>
              <div
                v-if="editNotice"
                class="mt-3 rounded-xl border border-success/30 bg-success-soft px-3 py-2 text-sm text-success-content"
                data-testid="creation-edit-notice"
              >{{ editNotice }}</div>
              <div
                v-if="errorMessage"
                class="mt-3 rounded-xl border border-danger/30 bg-danger-soft px-3 py-2 text-sm text-danger-content"
                role="alert"
                data-testid="creation-error"
              >{{ errorMessage }}</div>
              <div class="mt-3 flex flex-wrap gap-2">
                <button
                  type="button"
                  data-testid="creation-save-version"
                  class="inline-flex min-h-11 items-center rounded-xl bg-primary-500 px-4 text-sm font-semibold text-white hover:bg-primary-600 disabled:opacity-40"
                  :disabled="saveLoading || !editDirty"
                  @click="handleSaveVersion"
                >
                  {{ saveLoading ? '保存中…' : '保存为新版本' }}
                </button>
                <button
                  type="button"
                  data-testid="creation-export-markdown"
                  class="inline-flex min-h-11 items-center rounded-xl border border-line px-3 text-sm text-content hover:bg-surface-hover"
                  @click="handleExport('markdown')"
                >导出 Markdown（演示）</button>
                <button
                  type="button"
                  data-testid="creation-export-json"
                  class="inline-flex min-h-11 items-center rounded-xl border border-line px-3 text-sm text-content hover:bg-surface-hover"
                  @click="handleExport('json')"
                >导出 JSON（演示）</button>
              </div>
              <div
                v-if="exportNotice"
                class="mt-2 text-xs text-content-muted"
                data-testid="creation-export-notice"
              >{{ exportNotice }}</div>
            </div>
          </div>
        </div>
      </section>

      <section
        v-else
        class="grid h-full place-items-center p-6 text-center text-sm text-content-muted"
        data-testid="creation-empty-state"
      >
        <div>
          <p>当前步骤缺少前置数据。</p>
          <button type="button" class="mt-3 min-h-11 rounded-xl border border-line px-4" @click="requestStep('materials')">回到素材选择</button>
        </div>
      </section>
    </div>

    <!-- 持久底部操作条：不随滚动消失，保证 1440/1280 首屏可见 -->
    <div class="shrink-0 border-t border-line bg-surface px-2 py-1.5 sm:px-6 sm:py-2" data-testid="creation-action-bar">
      <div class="mx-auto flex max-w-[1440px] flex-wrap items-center gap-2">
        <span class="hidden text-xs text-content-muted sm:inline">
          当前：{{ currentStepLabel }} · 所有数据为合成演示
        </span>
        <div class="ml-auto flex flex-wrap gap-2">
          <button
            type="button"
            data-testid="creation-bottom-primary"
            class="inline-flex min-h-11 items-center rounded-xl bg-primary-500 px-4 text-sm font-semibold text-white hover:bg-primary-600 disabled:opacity-40"
            :disabled="bottomPrimaryDisabled"
            @click="handleBottomPrimary"
          >
            {{ bottomPrimaryLabel }}
          </button>
        </div>
      </div>
    </div>

    <!-- 未保存离开保护 -->
    <div
      v-if="leaveGuardOpen"
      class="fixed inset-0 z-40 grid place-items-center bg-black/30 p-4"
      role="dialog"
      aria-modal="true"
      data-testid="creation-leave-guard"
    >
      <div class="w-full max-w-sm rounded-2xl border border-line bg-surface p-4 shadow-xl">
        <h3 class="text-base font-semibold text-content">有未保存修改</h3>
        <p class="mt-1 text-sm text-content-secondary">{{ leaveGuardMessage }}</p>
        <div class="mt-4 flex justify-end gap-2">
          <button type="button" class="min-h-11 rounded-xl border border-line px-3 text-sm" data-testid="creation-leave-cancel" @click="cancelLeaveGuard">继续编辑</button>
          <button type="button" class="min-h-11 rounded-xl bg-danger px-3 text-sm text-white" data-testid="creation-leave-confirm" @click="confirmLeaveGuard">放弃并离开</button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, getCurrentInstance, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink, onBeforeRouteLeave, type Router } from 'vue-router'
import PageHeader from '@/components/layout/PageHeader.vue'
import { authGeneration, authScope, captureAuthScope, isAuthScopeCurrent } from '@/utils/authScope'
import {
  MockCreationError,
  addExtraMatchingNoteForCounterexample,
  buildSyntheticOutline,
  confirmSyntheticOutline,
  exportSyntheticVersion,
  generateSyntheticVersions,
  getMockStateEpoch,
  getSyntheticNotes,
  isConfirmationCurrent,
  lockMaterialSnapshot,
  previewMaterials,
  refreshOutlineDraft,
  resetMockCreationState,
  resolveMockSource,
  saveSyntheticVersion,
  type CreationStep,
  type DraftParagraph,
  type MaterialPreview,
  type MaterialSnapshot,
  type OutlineConfirmation,
  type OutlineDraft,
  type SnapshotItem,
  type SourceInfo,
  type WritingVersion
} from '@/components/personal-creation/mockCreation'

const steps: Array<{ key: CreationStep; label: string }> = [
  { key: 'materials', label: '选择素材' },
  { key: 'outline', label: '事实提纲' },
  { key: 'compare', label: '双版本对照' },
  { key: 'edit', label: '编辑与导出' }
]

const readerTabs: Array<{ key: 'original' | 'prose' | 'compare'; label: string }> = [
  { key: 'original', label: '原声' },
  { key: 'prose', label: '散文' },
  { key: 'compare', label: '对照' }
]

const currentStep = ref<CreationStep>('materials')
const notes = ref(getSyntheticNotes())
const selectedIds = ref<string[]>([])
const preview = ref<MaterialPreview | null>(null)
const previewLoading = ref(false)
const lockLoading = ref(false)
const snapshot = ref<MaterialSnapshot | null>(null)
const snapshotItems = ref<SnapshotItem[]>([])
const outline = ref<OutlineDraft | null>(null)
const outlineDirty = ref(false)
const confirmation = ref<OutlineConfirmation | null>(null)
const confirmationMessage = ref('')
const confirmLoading = ref(false)
const generateLoading = ref(false)
const simulateModelUnavailable = ref(false)
const versions = ref<WritingVersion[]>([])
const readerTab = ref<'original' | 'prose' | 'compare'>('original')
const activeSource = ref<SourceInfo | null>(null)
const activeSourceId = ref<string | null>(null)
const sourcePanelKind = ref<'quote' | 'suggestion' | null>(null)
const readingScrollRef = ref<HTMLElement | null>(null)
const editPaneRef = ref<HTMLElement | null>(null)
const editBaseVersion = ref<number>(2)
const editTitle = ref('')
const editParagraphs = ref<DraftParagraph[]>([])
const editDirty = ref(false)
// B1b：editRevision 记录用户输入序号；editorLoadToken 在整体装载某个版本/重置时递增。
// 保存响应只在“同一装载会话且序号/内容与冻结快照一致”时清除未保存状态。
const editRevision = ref(0)
const editorLoadToken = ref(0)
const editNotice = ref('')
const saveLoading = ref(false)
// 比较页当前选择：batch:<batchId> 或 version:<version>。
const compareSelectionKey = ref('')
const exportNotice = ref('')
const errorMessage = ref('')
const showVersionHistory = ref(false)
const leaveGuardOpen = ref(false)
const leaveGuardMessage = ref('')
let pendingLeaveAction: (() => void) | null = null
let allowRouteLeaveOnce = false
let lastSourceChipKey: string | null = null
let savedReadingScroll = 0

const currentStepLabel = computed(() => steps.find((step) => step.key === currentStep.value)?.label || '')
const currentStepIndex = computed(() => Math.max(0, steps.findIndex((step) => step.key === currentStep.value)))
const isDirty = computed(() => editDirty.value || outlineDirty.value)
const allOutlineChecked = computed(() => !!outline.value && outline.value.items.every((item) => item.checked))
interface CompareBatchGroup {
  batchId: string
  index: number
  versions: WritingVersion[]
}

interface CompareSelection {
  kind: 'batch' | 'version'
  batch: CompareBatchGroup | null
  version: WritingVersion | null
  versions: WritingVersion[]
}

// 生成版本按 batch_id 分组（再次生成只追加新批次）；人工版本单独列出，始终可选可读。
const compareBatches = computed<CompareBatchGroup[]>(() => {
  const groups = new Map<string, WritingVersion[]>()
  for (const version of versions.value) {
    if (version.variant === 'manual') continue
    const batchId = version.batch_id || `legacy-${version.version}`
    const list = groups.get(batchId) ?? []
    list.push(version)
    groups.set(batchId, list)
  }
  return [...groups.entries()].map(([batchId, batchVersions], index) => ({
    batchId,
    index: index + 1,
    versions: batchVersions.sort((a, b) => a.version - b.version)
  }))
})

const manualVersions = computed<WritingVersion[]>(() =>
  versions.value.filter((v) => v.variant === 'manual').sort((a, b) => a.version - b.version)
)

const activeCompareSelection = computed<CompareSelection | null>(() => {
  const key = compareSelectionKey.value
  if (key.startsWith('version:')) {
    const versionNumber = Number(key.slice('version:'.length))
    const version = versions.value.find((v) => v.version === versionNumber) ?? null
    if (version) return { kind: 'version', batch: null, version, versions: [version] }
  }
  if (key.startsWith('batch:')) {
    const batchId = key.slice('batch:'.length)
    const batch = compareBatches.value.find((b) => b.batchId === batchId) ?? null
    if (batch) return { kind: 'batch', batch, version: null, versions: batch.versions }
  }
  // 选择失效（如重置/新批次追加后）时回退到最新批次，再退到最新人工版本。
  const latestBatch = compareBatches.value.at(-1) ?? null
  if (latestBatch) return { kind: 'batch', batch: latestBatch, version: null, versions: latestBatch.versions }
  const latestManual = manualVersions.value.at(-1) ?? null
  if (latestManual) return { kind: 'version', batch: null, version: latestManual, versions: [latestManual] }
  return null
})

const visibleVersions = computed(() => {
  const selection = activeCompareSelection.value
  if (!selection) return []
  if (selection.kind === 'version') return selection.versions
  if (readerTab.value === 'original') return selection.versions.filter((v) => v.variant === 'original')
  if (readerTab.value === 'prose') return selection.versions.filter((v) => v.variant === 'prose')
  return selection.versions
})

const compareGridVersions = computed(() => activeCompareSelection.value?.versions ?? [])

function variantLabel(variant: WritingVersion['variant']): string {
  if (variant === 'original') return '原声版'
  if (variant === 'prose') return '散文版'
  return '手改版'
}

function onCompareSelectionChange(): void {
  // 人工版本没有原声/散文分页，统一回到文章视图。
  if (compareSelectionKey.value.startsWith('version:')) readerTab.value = 'original'
}
const bottomPrimaryLabel = computed(() => {
  if (currentStep.value === 'materials') return '预览并继续'
  if (currentStep.value === 'outline') return '确认提纲'
  if (currentStep.value === 'compare') return '去编辑'
  return '保存为新版本'
})
const bottomPrimaryDisabled = computed(() => {
  if (currentStep.value === 'materials') return previewLoading.value || !!snapshot.value
  if (currentStep.value === 'outline') return confirmLoading.value || !allOutlineChecked.value
  if (currentStep.value === 'compare') return false
  if (currentStep.value === 'edit') return saveLoading.value || !editDirty.value
  return true
})

function resetAll(): void {
  currentStep.value = 'materials'
  notes.value = getSyntheticNotes()
  selectedIds.value = []
  preview.value = null
  previewLoading.value = false
  lockLoading.value = false
  snapshot.value = null
  snapshotItems.value = []
  outline.value = null
  outlineDirty.value = false
  confirmation.value = null
  confirmationMessage.value = ''
  confirmLoading.value = false
  generateLoading.value = false
  simulateModelUnavailable.value = false
  versions.value = []
  readerTab.value = 'original'
  activeSource.value = null
  activeSourceId.value = null
  sourcePanelKind.value = null
  editBaseVersion.value = 2
  editTitle.value = ''
  editParagraphs.value = []
  editDirty.value = false
  editRevision.value = 0
  editorLoadToken.value += 1
  editNotice.value = ''
  saveLoading.value = false
  compareSelectionKey.value = ''
  exportNotice.value = ''
  errorMessage.value = ''
  showVersionHistory.value = false
  leaveGuardOpen.value = false
  leaveGuardMessage.value = ''
  pendingLeaveAction = null
  allowRouteLeaveOnce = false
  resetMockCreationState()
}

function openLeaveGuard(message: string, action: () => void): void {
  leaveGuardMessage.value = message
  pendingLeaveAction = action
  leaveGuardOpen.value = true
}

function cancelLeaveGuard(): void {
  leaveGuardOpen.value = false
  leaveGuardMessage.value = ''
  pendingLeaveAction = null
}

function confirmLeaveGuard(): void {
  const action = pendingLeaveAction
  leaveGuardOpen.value = false
  leaveGuardMessage.value = ''
  pendingLeaveAction = null
  action?.()
}

function discardDirty(): void {
  editDirty.value = false
  outlineDirty.value = false
  // 放弃边界：使在途保存的冻结会话失效，迟到响应只追加版本历史，不再恢复未保存态。
  editorLoadToken.value += 1
  editRevision.value = 0
}

function requestReset(): void {
  if (!isDirty.value) {
    resetAll()
    return
  }
  openLeaveGuard('重置演示会清空当前全部提纲/草稿修改，是否继续？', () => {
    resetAll()
  })
}

function ensureEditControlVisible(event: FocusEvent): void {
  const target = event.target as HTMLElement | null
  if (!target) return
  void nextTick(() => {
    const pane = editPaneRef.value
    if (pane && target !== pane) {
      const paneRect = pane.getBoundingClientRect()
      const targetRect = target.getBoundingClientRect()
      if (targetRect.top < paneRect.top) {
        pane.scrollTop -= paneRect.top - targetRect.top + 12
      } else if (targetRect.bottom > paneRect.bottom) {
        pane.scrollTop += targetRect.bottom - paneRect.bottom + 12
      }
    }
    if (typeof target.scrollIntoView === 'function') {
      target.scrollIntoView({ block: 'nearest', inline: 'nearest' })
    }
  })
}

function formatShortDate(value: string): string {
  try {
    return new Intl.DateTimeFormat('zh-CN', { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }).format(new Date(value))
  } catch {
    return value
  }
}

function formatLongDate(value: string): string {
  try {
    return new Intl.DateTimeFormat('zh-CN', {
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      timeZone: 'Asia/Shanghai'
    }).format(new Date(value))
  } catch {
    return value
  }
}

function toggleNote(noteId: string): void {
  if (snapshot.value) return
  if (selectedIds.value.includes(noteId)) {
    selectedIds.value = selectedIds.value.filter((id) => id !== noteId)
  } else {
    selectedIds.value = [...selectedIds.value, noteId]
  }
  preview.value = null
  errorMessage.value = ''
}

function handleMockError(err: unknown): void {
  if (err instanceof MockCreationError) {
    errorMessage.value = err.message
    return
  }
  errorMessage.value = err instanceof Error ? err.message : '操作失败'
}

async function handlePreview(): Promise<void> {
  errorMessage.value = ''
  if (!selectedIds.value.length) {
    errorMessage.value = '至少选择一条素材，空选择不会静默扩为整库'
    return
  }
  const authSnap = captureAuthScope()
  const epoch = getMockStateEpoch()
  previewLoading.value = true
  try {
    const result = await previewMaterials([...selectedIds.value])
    if (!isAuthScopeCurrent(authSnap) || epoch !== getMockStateEpoch()) return
    preview.value = result
    snapshot.value = null
  } catch (err) {
    if (!isAuthScopeCurrent(authSnap) || epoch !== getMockStateEpoch()) return
    handleMockError(err)
  } finally {
    if (isAuthScopeCurrent(authSnap) && epoch === getMockStateEpoch()) previewLoading.value = false
  }
}

async function handleLockSnapshot(): Promise<void> {
  if (!preview.value) return
  errorMessage.value = ''
  const authSnap = captureAuthScope()
  const epoch = getMockStateEpoch()
  lockLoading.value = true
  try {
    const result = await lockMaterialSnapshot([...selectedIds.value], preview.value.selection_sha256)
    if (!isAuthScopeCurrent(authSnap) || epoch !== getMockStateEpoch()) return
    snapshot.value = result.snapshot
    snapshotItems.value = result.items
    outline.value = buildSyntheticOutline(result.snapshot, result.items)
    outlineDirty.value = false
    confirmation.value = null
    confirmationMessage.value = ''
    currentStep.value = 'outline'
  } catch (err) {
    if (!isAuthScopeCurrent(authSnap) || epoch !== getMockStateEpoch()) return
    if (err instanceof MockCreationError && err.code === 'selection_changed') {
      preview.value = null
      errorMessage.value = `${err.message}：请重新预览`
    } else {
      handleMockError(err)
    }
  } finally {
    if (isAuthScopeCurrent(authSnap) && epoch === getMockStateEpoch()) lockLoading.value = false
  }
}

function onOutlineTextInput(): void {
  if (!outline.value) return
  if (!outlineDirty.value) {
    outline.value = refreshOutlineDraft(outline.value.version + 1, outline.value.items)
    outlineDirty.value = true
  } else {
    outline.value = refreshOutlineDraft(outline.value.version, outline.value.items)
  }
  if (confirmation.value) {
    confirmation.value = null
    confirmationMessage.value = '提纲已修改，旧确认已失效，请重新确认。'
  } else {
    confirmationMessage.value = ''
  }
  errorMessage.value = ''
}

function onOutlineCheckChange(): void {
  if (!outline.value) return
  outlineDirty.value = true
  if (confirmation.value) {
    confirmation.value = null
    confirmationMessage.value = '提纲核对状态已变化，请重新确认。'
  }
  errorMessage.value = ''
}

async function handleConfirmOutline(): Promise<void> {
  if (!outline.value || !snapshot.value) return
  errorMessage.value = ''
  confirmationMessage.value = ''
  const authSnap = captureAuthScope()
  const epoch = getMockStateEpoch()
  confirmLoading.value = true
  try {
    const result = await confirmSyntheticOutline(outline.value, snapshot.value)
    if (!isAuthScopeCurrent(authSnap) || epoch !== getMockStateEpoch()) return
    confirmation.value = result
    outlineDirty.value = false
  } catch (err) {
    if (!isAuthScopeCurrent(authSnap) || epoch !== getMockStateEpoch()) return
    handleMockError(err)
  } finally {
    if (isAuthScopeCurrent(authSnap) && epoch === getMockStateEpoch()) confirmLoading.value = false
  }
}

async function handleGenerate(): Promise<void> {
  if (!outline.value || !snapshot.value) return
  errorMessage.value = ''
  const authSnap = captureAuthScope()
  const epoch = getMockStateEpoch()
  generateLoading.value = true
  try {
    const result = await generateSyntheticVersions(outline.value, snapshot.value, confirmation.value, {
      modelUnavailable: simulateModelUnavailable.value
    })
    if (!isAuthScopeCurrent(authSnap) || epoch !== getMockStateEpoch()) return
    // B1b：再次生成只追加新批次，保留全部历史版本（含人工版本）与父子关系。
    const knownVersions = new Set(versions.value.map((v) => v.version))
    versions.value = [...versions.value, ...result.versions.filter((v) => !knownVersions.has(v.version))]
    compareSelectionKey.value = `batch:${result.batch_id}`
    currentStep.value = 'compare'
    readerTab.value = 'original'
    activeSource.value = null
    activeSourceId.value = null
    sourcePanelKind.value = null
  } catch (err) {
    if (!isAuthScopeCurrent(authSnap) || epoch !== getMockStateEpoch()) return
    handleMockError(err)
  } finally {
    if (isAuthScopeCurrent(authSnap) && epoch === getMockStateEpoch()) generateLoading.value = false
  }
}

function sourceLookup(): Map<string, { item: SnapshotItem; index: number }> {
  const map = new Map<string, { item: SnapshotItem; index: number }>()
  for (const item of snapshotItems.value) {
    for (const paragraph of item.paragraphs) {
      map.set(paragraph.paragraph_id, { item, index: paragraph.paragraph_index })
    }
  }
  return map
}

function sourceLabel(paragraphId: string): string {
  const found = sourceLookup().get(paragraphId)
  return found ? found.item.title : '未知来源'
}

function sourceParagraphIndex(paragraphId: string): number {
  return sourceLookup().get(paragraphId)?.index ?? 0
}

function openSource(paragraphId: string, event: MouseEvent, chipKey?: string): void {
  const resolved = resolveMockSource(paragraphId)
  if (!resolved) return
  // 每次打开都按稳定 ID 重新解析整体对象，面板不使用旧标题/日期/范围
  if (!sourcePanelKind.value) {
    savedReadingScroll = readingScrollRef.value?.scrollTop ?? 0
  }
  activeSourceId.value = paragraphId
  activeSource.value = resolved
  sourcePanelKind.value = 'quote'
  lastSourceChipKey = chipKey || String((event.currentTarget as HTMLElement | null)?.getAttribute('data-source-chip') || '')
}

function openSuggestion(): void {
  if (!sourcePanelKind.value) {
    savedReadingScroll = readingScrollRef.value?.scrollTop ?? 0
  }
  activeSourceId.value = null
  activeSource.value = null
  sourcePanelKind.value = 'suggestion'
  lastSourceChipKey = null
}

async function closeSource(restoreFocus: boolean): Promise<void> {
  const chipKey = lastSourceChipKey
  sourcePanelKind.value = null
  activeSource.value = null
  activeSourceId.value = null
  if (readingScrollRef.value && savedReadingScroll >= 0) {
    await nextTick()
    readingScrollRef.value.scrollTop = savedReadingScroll
  }
  if (restoreFocus && chipKey) {
    await nextTick()
    const selector = `[data-source-chip="${chipKey.replace(/"/g, '\\"')}"]`
    const element = document.querySelector<HTMLElement>(selector)
    element?.focus()
  }
}

function setReaderTab(tab: 'original' | 'prose' | 'compare'): void {
  if (readerTab.value === tab) return
  readerTab.value = tab
  // 切换版本清空旧来源面板，避免跨版本错位
  void closeSource(false)
}

/** 整体装载某个已保存版本到编辑器：开启新的装载会话并清零编辑序号。 */
function loadEditorFromVersion(target: WritingVersion): void {
  editorLoadToken.value += 1
  editRevision.value = 0
  editBaseVersion.value = target.version
  editTitle.value = target.title
  editParagraphs.value = target.paragraphs.map((p) => ({ ...p, source_ids: [...p.source_ids] }))
  editDirty.value = false
  editNotice.value = ''
  errorMessage.value = ''
}

function applyEditVersion(versionNumber: number): void {
  const target = versions.value.find((v) => v.version === versionNumber)
  if (!target) return
  loadEditorFromVersion(target)
}

/** 用户输入（标题/段落）：递增编辑序号并标记未保存；保存请求在途时同样生效。 */
function markDraftEdited(): void {
  editRevision.value += 1
  editDirty.value = true
}

function draftsMatchFrozen(frozen: { title: string; paragraphs: DraftParagraph[] }): boolean {
  if (editTitle.value !== frozen.title) return false
  if (editParagraphs.value.length !== frozen.paragraphs.length) return false
  return editParagraphs.value.every((para, index) => {
    const source = frozen.paragraphs[index]
    if (!source || para.text !== source.text) return false
    const currentSources = [...para.source_ids].sort()
    const frozenSources = [...source.source_ids].sort()
    return currentSources.length === frozenSources.length && currentSources.every((id, i) => id === frozenSources[i])
  })
}

function selectEditVersion(versionNumber: number): void {
  if (versionNumber === editBaseVersion.value) return
  if (!versions.value.some((v) => v.version === versionNumber)) return
  if (editDirty.value) {
    openLeaveGuard('当前有未保存修改，切换版本会丢失这些内容，是否继续？', () => {
      applyEditVersion(versionNumber)
    })
    return
  }
  applyEditVersion(versionNumber)
}

watch(
  () => currentStep.value,
  (step, previous) => {
    if (previous === 'compare' || previous === 'outline') {
      sourcePanelKind.value = null
      activeSource.value = null
      activeSourceId.value = null
    }
    if (step === 'edit' && versions.value.length) {
      const base =
        versions.value.find((v) => v.version === editBaseVersion.value) ||
        versions.value[versions.value.length - 1]
      if (!base) return
      loadEditorFromVersion(base)
    }
  }
)

// 比较页选择器在批次/人工版本被追加或清空后保持有效，失效时回退最新批次。
watch(
  [compareBatches, manualVersions],
  () => {
    const key = compareSelectionKey.value
    const valid =
      compareBatches.value.some((b) => `batch:${b.batchId}` === key) ||
      manualVersions.value.some((v) => `version:${v.version}` === key)
    if (valid) return
    const latestBatch = compareBatches.value.at(-1)
    if (latestBatch) {
      compareSelectionKey.value = `batch:${latestBatch.batchId}`
    } else {
      const latestManual = manualVersions.value.at(-1)
      compareSelectionKey.value = latestManual ? `version:${latestManual.version}` : ''
    }
  },
  { immediate: true }
)

function isStepAvailable(step: CreationStep): boolean {
  if (step === 'materials') return true
  if (step === 'outline') return !!snapshot.value && !!outline.value
  if (step === 'compare') return versions.value.length >= 2
  if (step === 'edit') return versions.value.length > 0
  return false
}

function requestStep(step: CreationStep): void {
  if (step === currentStep.value || !isStepAvailable(step)) return
  if (isDirty.value) {
    openLeaveGuard('切换步骤会丢失当前未保存的修改，是否继续？', () => {
      discardDirty()
      currentStep.value = step
    })
    return
  }
  currentStep.value = step
}

function handleBottomPrimary(): void {
  if (currentStep.value === 'materials') {
    if (snapshot.value) currentStep.value = 'outline'
    else if (!preview.value) void handlePreview()
    else void handleLockSnapshot()
    return
  }
  if (currentStep.value === 'outline') {
    void handleConfirmOutline()
    return
  }
  if (currentStep.value === 'compare') {
    requestStep('edit')
    return
  }
  if (currentStep.value === 'edit') void handleSaveVersion()
}

async function handleSaveVersion(): Promise<void> {
  if (!versions.value.length || saveLoading.value) return
  errorMessage.value = ''
  editNotice.value = ''
  const authSnap = captureAuthScope()
  const epoch = getMockStateEpoch()
  // 点击瞬间冻结：标题、正文（含来源）、父版本、编辑序号与编辑器装载代次。
  const frozen = {
    revision: editRevision.value,
    loadToken: editorLoadToken.value,
    baseVersion: editBaseVersion.value,
    title: editTitle.value,
    paragraphs: editParagraphs.value.map((p) => ({ ...p, source_ids: [...p.source_ids] }))
  }
  saveLoading.value = true
  try {
    const currentMax = Math.max(...versions.value.map((v) => v.version))
    const saved = await saveSyntheticVersion(
      frozen.baseVersion,
      currentMax,
      frozen.title,
      frozen.paragraphs
    )
    // 账号切换/重置会推进 epoch 并清空状态：迟到响应直接丢弃，不应用到新账号/新会话。
    if (!isAuthScopeCurrent(authSnap) || epoch !== getMockStateEpoch()) return
    if (!versions.value.some((v) => v.version === saved.version)) {
      versions.value = [...versions.value, saved]
    }
    const sameLoadSession = editorLoadToken.value === frozen.loadToken
    const draftUnchanged =
      sameLoadSession && editRevision.value === frozen.revision && draftsMatchFrozen(frozen)
    if (draftUnchanged) {
      // 保存期间未再编辑：用服务端保存结果装载，清除未保存状态。
      loadEditorFromVersion(saved)
      editNotice.value = `已保存演示版本 v${saved.version}（仅内存，未写入数据库）；旧版本保留。`
    } else if (sameLoadSession) {
      // 保存期间继续输入：保留当前输入与未保存标记，保存按钮在 loading 结束后恢复可用；
      // 编辑基点推进到刚保存的版本，使再次保存形成稳定父子链（vN -> vN+1）。
      editBaseVersion.value = saved.version
      editDirty.value = true
      editNotice.value = `v${saved.version} 已按点击时的内容保存；保存期间的新修改仍未保存，可再次保存为新版本。`
    } else {
      // 保存期间切换了版本/重置装载：只把新版本追加进历史，不覆盖用户当前查看的草稿。
      editNotice.value = `v${saved.version} 已保存到版本历史；当前编辑内容已切换，可在左侧版本历史中查看。`
    }
  } catch (err) {
    if (!isAuthScopeCurrent(authSnap) || epoch !== getMockStateEpoch()) return
    handleMockError(err)
  } finally {
    if (isAuthScopeCurrent(authSnap) && epoch === getMockStateEpoch()) saveLoading.value = false
  }
}

function handleExport(format: 'markdown' | 'json'): void {
  const current = versions.value.find((v) => v.version === editBaseVersion.value) || versions.value[versions.value.length - 1]
  if (!current) return
  const content = exportSyntheticVersion(current, format)
  try {
    const blob = new Blob([content], { type: format === 'json' ? 'application/json' : 'text/markdown' })
    const url = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = `zhilan-writing-demo-v${current.version}.${format === 'json' ? 'json' : 'md'}`
    anchor.click()
    URL.revokeObjectURL(url)
    exportNotice.value = `已生成演示导出文件 v${current.version} · ${format.toUpperCase()}（合成数据，非持久化）`
  } catch {
    exportNotice.value = '导出为演示操作，当前环境不支持浏览器下载。'
  }
}

function handleBeforeUnload(event: BeforeUnloadEvent): void {
  if (isDirty.value) {
    event.preventDefault()
    event.returnValue = ''
  }
}

const currentInstance = getCurrentInstance()
const router = currentInstance?.appContext.config.globalProperties.$router as Router | undefined
const activeRoute = currentInstance?.appContext.config.globalProperties.$route
if (router && activeRoute) {
  onBeforeRouteLeave((to) => {
    if (allowRouteLeaveOnce) {
      allowRouteLeaveOnce = false
      return true
    }
    if (!isDirty.value) return true
    openLeaveGuard('离开创作页会丢失当前未保存的修改，是否继续？', () => {
      discardDirty()
      allowRouteLeaveOnce = true
      void router.push(to.fullPath).catch(() => {
        allowRouteLeaveOnce = false
      })
    })
    return false
  })
}

watch([authScope, authGeneration], () => {
  resetAll()
  notes.value = getSyntheticNotes()
})

onMounted(() => {
  window.addEventListener('beforeunload', handleBeforeUnload)
})

onBeforeUnmount(() => {
  window.removeEventListener('beforeunload', handleBeforeUnload)
})

// 供单测与反例注入（不渲染为产品入口）
defineExpose({ addExtraMatchingNoteForCounterexample })
</script>

<style scoped>
.paper-prose {
  font-family: 'Noto Serif SC', 'Songti SC', 'Source Han Serif SC', Georgia, serif;
}

@media (max-width: 639px) {
  :deep(.app-page-header) {
    align-items: center;
    flex-wrap: nowrap;
    gap: 6px;
    padding: 0;
    border-bottom: 0;
    background: transparent;
  }
  :deep(.app-page-header-main) {
    gap: 0;
  }
  :deep(.app-page-header-title) {
    font-size: 17px;
    line-height: 24px;
    white-space: nowrap;
  }
  :deep(.app-page-header-context) {
    display: none;
  }
  :deep(.app-page-header-actions) {
    flex-wrap: nowrap;
    gap: 4px;
    margin-left: auto;
  }
}
</style>