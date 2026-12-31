<template>
  <div v-loading="loading" class="ep-canvas">
    <div
      v-if="paper"
      class="ep-sheet"
      :style="sheetStyle"
    >
      <!-- 左侧密封装订线 -->
      <div class="ep-bind" aria-hidden="true">
        <span class="ep-bind__text">密 封 线 内 不 要 答 题</span>
      </div>

      <!-- 标准仿真卷头 -->
      <header class="ep-header">
        <div v-if="metaLine" class="ep-header__meta">{{ metaLine }}</div>
        <h1 class="ep-header__title">{{ paper.title }}</h1>
        <div class="ep-header__sub">
          <span>课程：{{ paper.course_name }}</span>
          <span>共 {{ paper.recorded_count }} 题</span>
          <span v-if="paper.total_score">满分 {{ formatScore(paper.total_score) }} 分</span>
        </div>
        <div class="ep-header__student" aria-hidden="true">
          <span>姓名：<i class="ep-header__ul" /></span>
          <span>班级：<i class="ep-header__ul" /></span>
          <span>学号：<i class="ep-header__ul" /></span>
        </div>
        <div class="ep-header__rule" />
      </header>

      <!-- 试题主体 -->
      <div ref="bodyRef" class="ep-body">
        <div v-if="!items.length" class="ep-empty">
          {{
            onlyExemplars
              ? '该试卷暂无标杆题，悬停题目点击星标即可设为 AI 学习标杆'
              : '该试卷暂无题目'
          }}
        </div>

        <template v-else>
          <section
            v-for="(sec, sIdx) in sections"
            :key="`${sec.type}-${sIdx}`"
            class="ep-sec"
          >
            <h2 class="ep-sec__title">
              {{ cnNum(sIdx) }}、{{ sec.label }}（共 {{ sec.items.length }} 题{{ sec.scoreText }}）
            </h2>

            <article
              v-for="it in sec.items"
              :key="it.id"
              class="ep-q"
              :class="{ 'is-star': it.is_exemplar }"
            >
              <!-- 题干与右上角页边轻量操作 -->
              <div class="ep-q__top">
                <div class="ep-q__top-spacer" />

                <div class="ep-q__ops">
                  <FigureLayoutPicker
                    v-if="it.figures?.length"
                    :model-value="(it.figure_layout || '') as FigureLayoutSetting"
                    size="xs"
                    @update:model-value="(v) => emit('update-figure-layout', { item: it, layout: v })"
                  />
                  <button
                    type="button"
                    class="ep-op-btn"
                    :class="{ 'is-on': it.is_exemplar }"
                    @click="emit('toggle-exemplar', it)"
                  >
                    {{ it.is_exemplar ? '★ AI 标杆' : '☆ 设为标杆' }}
                  </button>
                  <button
                    type="button"
                    class="ep-op-btn"
                    @click="openNoteEditor(it.id)"
                  >
                    要点
                  </button>
                </div>
              </div>

              <!-- 题干与配图区（按 figure_layout 统一排版：below / right / grid2） -->
              <div
                class="ep-q__body"
                :class="{
                  'is-fig-right': effectiveFigLayout(it) === 'right' && Boolean(it.figures?.length),
                }"
              >
                <div class="ep-q__stem">
                  <span class="ep-q__seq">{{ it.seq }}.</span>
                  <span v-if="hasValidScore(it.score)" class="ep-q__score">
                    （{{ formatScore(it.score!) }}分）
                  </span>
                  <MathText mode="text" :source="it.stem_text || '（无题干）'" tag="span" />
                </div>

                <!-- 配图（认证 blob 加载，禁止裸 URL） -->
                <div
                  v-if="it.figures?.length"
                  class="ep-q__figs"
                  :class="{
                    'is-right': effectiveFigLayout(it) === 'right',
                    'is-grid2': effectiveFigLayout(it) === 'grid2',
                  }"
                >
                  <figure
                    v-for="fig in it.figures"
                    :key="fig.asset_id"
                    class="ep-fig"
                  >
                    <img
                      v-if="assetUrls[fig.asset_id]"
                      class="ep-fig__img"
                      :src="assetUrls[fig.asset_id]"
                      :alt="fig.caption || `第 ${it.seq} 题配图`"
                      loading="lazy"
                    />
                    <span v-else-if="failedAssets[fig.asset_id]" class="ep-fig__miss">
                      ［配图缺失］
                    </span>
                    <span v-else class="ep-fig__wait">配图载入中…</span>
                    <figcaption v-if="fig.caption" class="ep-fig__cap">
                      {{ fig.caption }}
                    </figcaption>
                  </figure>
                </div>
              </div>

              <!-- 选项（4 -> 2 -> 1 自动分列，非选择题不渲染） -->
              <div
                v-if="showOptions(it)"
                class="ep-q__opts"
                :style="{ gridTemplateColumns: `repeat(${optionCols(it)}, minmax(0, 1fr))` }"
              >
                <div v-for="o in it.options" :key="o.label" class="ep-opt">
                  <span class="ep-opt__label">{{ o.label }}.</span>
                  <MathText mode="text" :source="o.text || ''" tag="span" />
                </div>
              </div>

              <!-- AI 标杆出题要点批注条（按需展开） -->
              <div v-if="shouldShowNoteBar(it)" class="ep-note-bar">
                <span class="ep-note-bar__tag">要点</span>
                <input
                  :ref="(el) => setNoteInputRef(it.id, el as HTMLInputElement | null)"
                  type="text"
                  class="ep-note-bar__input"
                  :value="noteDrafts[it.id] ?? ''"
                  maxlength="300"
                  placeholder="填写出题要点（如：结合车间情境设问，选项区分度高）"
                  @input="onNoteInput(it.id, $event)"
                  @blur="onNoteSave(it)"
                  @keyup.enter="($event.target as HTMLInputElement)?.blur()"
                />
              </div>

              <!-- 答案与考点（教师讲评块，按开关展开） -->
              <div v-if="showAnswer" class="ep-ans-box">
                <div class="ep-ans-box__row">
                  <span class="ep-ans-box__lbl">【答案】</span>
                  <MathText mode="text" :source="it.answer_text || '—'" tag="span" />
                </div>
                <div v-if="it.analysis_text" class="ep-ans-box__row">
                  <span class="ep-ans-box__lbl">【解析】</span>
                  <MathText mode="text" :source="it.analysis_text" tag="span" />
                </div>
                <div v-if="hasMetaLine(it)" class="ep-ans-box__row ep-ans-box__meta">
                  <span class="ep-ans-box__lbl">【考点】</span>
                  <span>{{ formatItemMeta(it) }}</span>
                </div>
              </div>
            </article>
          </section>

          <footer class="ep-footer">— 共 {{ items.length }} 题 —</footer>
        </template>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { EXAM_QTYPE_LABELS, EXAM_TYPE_LABELS, type ExamItemRecord, type ExamPaper } from '@/api/exam'
import { fetchAssetBlob } from '@/api/ingest'
import MathText from '@/components/MathText.vue'
import FigureLayoutPicker from '@/components/ui/FigureLayoutPicker.vue'
import {
  resolveFigureLayout,
  type EffectiveFigureLayout,
  type FigureLayoutSetting,
} from '@/utils/figureLayout'

const props = withDefaults(
  defineProps<{
    paper: ExamPaper | null
    items: ExamItemRecord[]
    loading?: boolean
    onlyExemplars?: boolean
    scale?: number
    showAnswer?: boolean
    defaultFigureLayout?: EffectiveFigureLayout
    noteDrafts: Record<number, string>
  }>(),
  {
    loading: false,
    onlyExemplars: false,
    scale: 1,
    showAnswer: false,
    defaultFigureLayout: 'below',
  },
)

const emit = defineEmits<{
  (e: 'toggle-exemplar', item: ExamItemRecord): void
  (e: 'save-note', item: ExamItemRecord): void
  (e: 'update:note-draft', payload: { id: number; value: string }): void
  (e: 'update-figure-layout', payload: { item: ExamItemRecord; layout: FigureLayoutSetting }): void
}>()

function effectiveFigLayout(it: ExamItemRecord): EffectiveFigureLayout {
  return resolveFigureLayout(it.figure_layout, props.defaultFigureLayout)
}

const NO_OPTION_QTYPES = new Set([
  'TRUE_FALSE',
  'FILL_BLANK',
  'SHORT_ANSWER',
  'ANALYSIS',
  'CALCULATION',
  'DRAWING',
  'ESSAY',
])

const CN_NUMS = ['一', '二', '三', '四', '五', '六', '七', '八', '九', '十']

function cnNum(idx: number): string {
  return CN_NUMS[idx] ?? String(idx + 1)
}

function hasValidScore(score: string | null | undefined): boolean {
  if (score == null || score === '') return false
  return Number.isFinite(Number(score))
}

function formatScore(score: string | number): string {
  const n = Number(score)
  if (!Number.isFinite(n)) return String(score)
  return Number.isInteger(n) ? String(n) : String(Number(n.toFixed(2)))
}

const sheetStyle = computed(() => ({
  fontSize: `${14 * props.scale}px`,
  '--ep-scale': String(props.scale),
}))

const metaLine = computed(() => {
  if (!props.paper) return ''
  const parts = [
    props.paper.year ? `${props.paper.year}年` : '',
    props.paper.region || '',
    props.paper.exam_type_display || EXAM_TYPE_LABELS[props.paper.exam_type] || '',
  ].filter(Boolean)
  return parts.join(' · ')
})

interface SectionGroup {
  type: string
  label: string
  items: ExamItemRecord[]
  scoreText: string
}

const sections = computed<SectionGroup[]>(() => {
  const groups: Array<{ type: string; items: ExamItemRecord[] }> = []
  for (const it of props.items) {
    const t = it.question_type || 'OTHER'
    const last = groups[groups.length - 1]
    if (last && last.type === t) {
      last.items.push(it)
    } else {
      groups.push({ type: t, items: [it] })
    }
  }
  return groups.map((g) => {
    const first = g.items[0]
    const label = first.question_type_display || EXAM_QTYPE_LABELS[g.type] || g.type
    const allScored = g.items.length > 0 && g.items.every((x) => hasValidScore(x.score))
    const total = allScored
      ? g.items.reduce((acc, x) => acc + Number(x.score), 0)
      : 0
    const scoreText = allScored ? `，共 ${formatScore(total)} 分` : ''
    return {
      type: g.type,
      label,
      items: g.items,
      scoreText,
    }
  })
})

// ── 版心宽度测量与 4 -> 2 -> 1 选项自动分列 ──────────────────
const bodyRef = ref<HTMLElement | null>(null)
const bodyWidth = ref(680)
let ro: ResizeObserver | null = null

function measureBody(): void {
  if (!bodyRef.value) return
  bodyWidth.value = Math.max(bodyRef.value.clientWidth, 240)
}

onMounted(() => {
  measureBody()
  if (!bodyRef.value) return
  ro = new ResizeObserver(measureBody)
  ro.observe(bodyRef.value)
})

onBeforeUnmount(() => {
  ro?.disconnect()
  ro = null
  revokeAllAssets()
})

function textUnits(s: string): number {
  let u = 0
  for (const ch of s) {
    u += (ch.codePointAt(0) ?? 0) > 0x2e7f ? 1 : 0.5
  }
  return u
}

function showOptions(it: ExamItemRecord): boolean {
  if (NO_OPTION_QTYPES.has((it.question_type || '').toUpperCase())) return false
  return (it.options?.length ?? 0) > 0
}

function optionCols(it: ExamItemRecord): number {
  const opts = it.options || []
  if (opts.length <= 1) return 1
  const fontPx = 14 * props.scale
  const avail = bodyWidth.value - 1.6 * fontPx
  if (avail <= 0) return 2
  const unitsAvail = avail / fontPx
  const fulls = opts.map((o) => `${o.label}. ${(o.text || '').trim()}`)
  if (fulls.some((t) => t.includes('\n') || t.includes('```'))) {
    const maxLine = fulls.reduce((mx, t) => {
      const m = t.split(/\r?\n/).reduce((a, l) => Math.max(a, textUnits(l)), 0)
      return Math.max(mx, m)
    }, 0)
    return maxLine + 2 <= unitsAvail / 2 + 0.01 ? 2 : 1
  }
  const fits = (n: number) => fulls.every((t) => textUnits(t) <= unitsAvail / n + 0.01)
  if (fits(4)) return 4
  if (fits(2)) return 2
  return 1
}

// ── 认证配图加载与释放 ──────────────────────────────────────────
const assetUrls = ref<Record<number, string>>({})
const failedAssets = ref<Record<number, boolean>>({})
const loadingAssets = new Set<number>()

async function ensureAsset(assetId: number): Promise<void> {
  if (!assetId || assetUrls.value[assetId] || failedAssets.value[assetId] || loadingAssets.has(assetId)) {
    return
  }
  loadingAssets.add(assetId)
  try {
    assetUrls.value[assetId] = await fetchAssetBlob(assetId)
  } catch {
    failedAssets.value[assetId] = true
  } finally {
    loadingAssets.delete(assetId)
  }
}

function revokeAllAssets(): void {
  for (const url of Object.values(assetUrls.value)) {
    URL.revokeObjectURL(url)
  }
  assetUrls.value = {}
  failedAssets.value = {}
}

watch(
  () => props.items.flatMap((it) => (it.figures || []).map((f) => f.asset_id)).join(','),
  async () => {
    const needed = new Set<number>()
    for (const it of props.items) {
      for (const f of it.figures || []) {
        if (f.asset_id) needed.add(f.asset_id)
      }
    }
    for (const [idStr, url] of Object.entries(assetUrls.value)) {
      const id = Number(idStr)
      if (!needed.has(id)) {
        URL.revokeObjectURL(url)
        delete assetUrls.value[id]
      }
    }
    const queue = Array.from(needed).filter((id) => !assetUrls.value[id] && !failedAssets.value[id])
    if (!queue.length) return
    let cursor = 0
    const workers = Array.from({ length: Math.min(6, queue.length) }, async () => {
      while (cursor < queue.length) {
        const id = queue[cursor]
        cursor += 1
        await ensureAsset(id)
      }
    })
    await Promise.all(workers)
  },
  { immediate: true },
)

// ── AI 标杆出题要点批注条 ───────────────────────────────────────
const expandedNoteIds = ref<Set<number>>(new Set())
const noteInputRefs = new Map<number, HTMLInputElement>()

function setNoteInputRef(id: number, el: HTMLInputElement | null): void {
  if (el) noteInputRefs.set(id, el)
  else noteInputRefs.delete(id)
}

function shouldShowNoteBar(it: ExamItemRecord): boolean {
  const draft = (props.noteDrafts[it.id] ?? '').trim()
  return Boolean(it.is_exemplar || draft || expandedNoteIds.value.has(it.id))
}

async function openNoteEditor(itemId: number): Promise<void> {
  const next = new Set(expandedNoteIds.value)
  next.add(itemId)
  expandedNoteIds.value = next
  await nextTick()
  noteInputRefs.get(itemId)?.focus()
}

function onNoteInput(id: number, ev: Event): void {
  const val = (ev.target as HTMLInputElement).value
  emit('update:note-draft', { id, value: val })
}

function onNoteSave(it: ExamItemRecord): void {
  const val = (props.noteDrafts[it.id] ?? '').trim()
  if (!val && !it.is_exemplar) {
    const next = new Set(expandedNoteIds.value)
    next.delete(it.id)
    expandedNoteIds.value = next
  }
  emit('save-note', it)
}

// ── 答案与考点格式化 ───────────────────────────────────────────
function hasMetaLine(it: ExamItemRecord): boolean {
  return Boolean(
    it.nodes?.length
      || it.cognitive_level_display
      || it.difficulty_p
      || Object.keys(it.ai_applied || {}).length > 0,
  )
}

function formatItemMeta(it: ExamItemRecord): string {
  const parts: string[] = []
  if (it.nodes?.length) {
    parts.push(it.nodes.map((n) => n.name).join('、'))
  }
  if (it.cognitive_level_display) {
    parts.push(it.cognitive_level_display)
  }
  if (it.difficulty_p) {
    parts.push(`难度 ${it.difficulty_p}`)
  }
  if (Object.keys(it.ai_applied || {}).length > 0) {
    parts.push('含AI校对')
  }
  return parts.join(' · ')
}
</script>

<style scoped>
.ep-canvas {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  background: #eef0f3;
  padding: 20px 24px 36px;
}

.ep-sheet {
  position: relative;
  width: min(100%, 820px);
  min-height: 920px;
  margin: 0 auto;
  background: #fff;
  box-shadow: 0 2px 12px rgba(0, 0, 0, 0.12);
  padding: 36px 40px 44px 72px;
  box-sizing: border-box;
  color: #111827;
  font-family: "Songti SC", "SimSun", "Noto Serif CJK SC", serif;
  line-height: 1.75;
}

.ep-bind {
  position: absolute;
  left: 0;
  top: 24px;
  bottom: 24px;
  width: 42px;
  border-right: 1px dashed #64748b;
  display: flex;
  align-items: center;
  justify-content: center;
  pointer-events: none;
  user-select: none;
}

.ep-bind__text {
  transform: rotate(-90deg);
  font-family: var(--zf-font-sans);
  font-size: 11px;
  letter-spacing: 5px;
  color: #64748b;
  white-space: nowrap;
}

.ep-header {
  text-align: center;
}

.ep-header__meta {
  font-family: var(--zf-font-sans);
  font-size: 0.82em;
  color: #6b7280;
  margin-bottom: 4px;
}

.ep-header__title {
  margin: 0;
  font-size: 1.45em;
  font-weight: 700;
  line-height: 1.4;
  color: #111827;
}

.ep-header__sub {
  margin-top: 6px;
  display: flex;
  justify-content: center;
  flex-wrap: wrap;
  gap: 14px;
  font-family: var(--zf-font-sans);
  font-size: 0.85em;
  color: #4b5563;
}

.ep-header__student {
  margin-top: 12px;
  display: flex;
  justify-content: center;
  flex-wrap: wrap;
  gap: 18px;
  font-size: 0.9em;
  color: #374151;
}

.ep-header__ul {
  display: inline-block;
  width: 5.5em;
  border-bottom: 1px solid #374151;
  vertical-align: -2px;
}

.ep-header__rule {
  margin: 12px 0 18px;
  height: 3px;
  border-top: 2px solid #1f2937;
  border-bottom: 1px solid #1f2937;
}

.ep-sec + .ep-sec {
  margin-top: 18px;
}

.ep-sec__title {
  margin: 0 0 10px;
  font-size: 1.06em;
  font-weight: 700;
  color: #111827;
}

.ep-q {
  position: relative;
  padding: 6px 8px 6px 10px;
  border-radius: 4px;
  transition: background-color 0.15s ease;
}

.ep-q + .ep-q {
  margin-top: 8px;
}

.ep-q:hover {
  background: #f9fafb;
}

.ep-q.is-star {
  box-shadow: inset 3px 0 0 #d98200;
  background: #fffdf5;
}

.ep-q__top {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  min-height: 22px;
}

.ep-q__top-spacer {
  flex: 1;
}

.ep-q__body.is-fig-right {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(130px, 36%);
  column-gap: 16px;
  align-items: start;
}

.ep-q__figs.is-right {
  margin: 0;
}

.ep-q__figs.is-grid2 {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  justify-items: center;
  gap: 10px 14px;
}

.ep-q__stem {
  flex: 1;
  min-width: 0;
  white-space: pre-wrap;
}

.ep-q__seq {
  font-weight: 700;
  margin-right: 4px;
}

.ep-q__score {
  font-size: 0.92em;
  color: #374151;
  margin-right: 2px;
}

.ep-q__ops {
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-family: var(--zf-font-sans);
  opacity: 0.28;
  transition: opacity 0.15s ease;
}

.ep-q:hover .ep-q__ops,
.ep-q:focus-within .ep-q__ops,
.ep-q.is-star .ep-q__ops {
  opacity: 1;
}

.ep-op-btn {
  border: 1px solid #d1d5db;
  background: #fff;
  color: #4b5563;
  border-radius: 999px;
  padding: 1px 9px;
  font-size: 12px;
  line-height: 1.6;
  cursor: pointer;
}

.ep-op-btn:hover {
  border-color: #9ca3af;
  color: #111827;
}

.ep-op-btn.is-on {
  border-color: #d98200;
  background: #fef3c7;
  color: #92400e;
  font-weight: 600;
}

.ep-q__figs {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  margin: 8px 0 4px;
}

.ep-fig {
  margin: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  max-width: 100%;
}

.ep-fig__img {
  display: block;
  max-width: 100%;
  max-height: calc(280px * var(--ep-scale, 1));
  object-fit: contain;
  border-radius: 3px;
}

.ep-fig__cap {
  font-family: var(--zf-font-sans);
  font-size: 12px;
  color: #6b7280;
  text-align: center;
}

.ep-fig__miss,
.ep-fig__wait {
  font-family: var(--zf-font-sans);
  font-size: 12px;
  color: #6b7280;
  border: 1px dashed #cbd5e1;
  padding: 4px 10px;
  border-radius: 4px;
}

.ep-q__opts {
  display: grid;
  gap: 2px 18px;
  margin: 4px 0 2px 1.6em;
}

.ep-opt {
  min-width: 0;
  align-self: start;
}

.ep-opt__label {
  font-weight: 500;
  margin-right: 4px;
}

.ep-note-bar {
  margin: 6px 0 2px 1.6em;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 4px 8px;
  border-left: 2px solid #f59e0b;
  background: rgba(254, 243, 199, 0.35);
  border-radius: 0 4px 4px 0;
  font-family: var(--zf-font-sans);
}

.ep-note-bar__tag {
  font-size: 11px;
  font-weight: 600;
  color: #92400e;
  flex-shrink: 0;
}

.ep-note-bar__input {
  flex: 1;
  min-width: 0;
  border: none;
  background: transparent;
  outline: none;
  font-size: 12.5px;
  color: #374151;
}

.ep-note-bar__input::placeholder {
  color: #9ca3af;
}

.ep-ans-box {
  margin: 8px 0 2px 1.6em;
  padding: 8px 12px;
  border-top: 1px dashed #cbd5e1;
  background: #f8fafc;
  border-radius: 4px;
  font-family: var(--zf-font-sans);
  font-size: 12.5px;
  line-height: 1.6;
  color: #374151;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.ep-ans-box__lbl {
  font-weight: 600;
  color: #047857;
}

.ep-ans-box__meta {
  color: #6b7280;
}

.ep-ans-box__meta .ep-ans-box__lbl {
  color: #4b5563;
}

.ep-footer {
  margin-top: 28px;
  text-align: center;
  font-family: var(--zf-font-sans);
  font-size: 12px;
  color: #9ca3af;
}

.ep-empty {
  padding: 64px 16px;
  text-align: center;
  font-family: var(--zf-font-sans);
  font-size: 13.5px;
  color: #6b7280;
}

@media (max-width: 720px) {
  .ep-canvas {
    padding: 12px;
  }
  .ep-sheet {
    padding: 24px 18px 32px;
  }
  .ep-bind {
    display: none;
  }
}
</style>
