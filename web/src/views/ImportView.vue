<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import * as I from '@/api/ingest'
import type {
  AIOptimizeResult,
  AIOptimizeSegment,
  BatchHealth,
  IngestAIProgress,
  IngestApplyResult,
  IngestBatch,
  IngestItem,
  IngestParseProgress,
} from '@/api/ingest'
import { listCourses } from '@/api/knowledge'
import type { Course } from '@/api/knowledge'
import ImportOriginalViewer from '@/components/ingest/ImportOriginalViewer.vue'
import ImportQuickAnswerDialog from '@/components/ingest/ImportQuickAnswerDialog.vue'
import ImportResultModal from '@/components/ingest/ImportResultModal.vue'
import ImportReviewWorkspace from '@/components/ingest/ImportReviewWorkspace.vue'
import ImportUploadZone from '@/components/ingest/ImportUploadZone.vue'
import ManualCropDialog from '@/components/ingest/ManualCropDialog.vue'
import MathPad from '@/components/ingest/MathPad.vue'
import OptionSplitDialog from '@/components/ingest/OptionSplitDialog.vue'
import PaperSheetPreview from '@/components/ingest/PaperSheetPreview.vue'
import ShareFigureDialog from '@/components/ingest/ShareFigureDialog.vue'
import SymbolDictCard from '@/components/ingest/SymbolDictCard.vue'

const route = useRoute()
const router = useRouter()

const batch = ref<IngestBatch | null>(null)
const items = ref<IngestItem[]>([])
const health = ref<BatchHealth | null>(null)
const activeId = ref<number | null>(null)
const loading = ref(false)

// 布局与模式状态
const originOpen = ref(false)
const originWidthPct = ref(44)
const viewMode = ref<'review' | 'sheet'>('review')
const mathBarOn = ref(false)

// 异步进度
const parseProg = ref<IngestParseProgress | null>(null)
const aiProg = ref<IngestAIProgress | null>(null)
let parseTimer: number | null = null
let aiTimer: number | null = null

// 科目范围动态修改
const allCourses = ref<Course[]>([])
const scopeDraft = ref<number[]>([])
const scopeSaving = ref(false)

// 弹窗状态
const manualCropOpen = ref(false)
const optionSplitOpen = ref(false)
const optionSplitState = ref<{ itemId: number; index: number }>({ itemId: 0, index: 0 })
const shareFigureOpen = ref(false)
const shareFigureState = ref<{ itemId: number; index: number }>({ itemId: 0, index: 0 })
const quickAnsOpen = ref(false)
const resultOpen = ref(false)
const applyResult = ref<(IngestApplyResult & { collection?: { id: number; name: string } | null }) | null>(null)

// AI 四段优化弹窗
const aiOptOpen = ref(false)
const aiOptLoading = ref(false)
const aiOptApplying = ref(false)
const aiOptItemId = ref<number | null>(null)
const aiOptSubNo = ref<number | null>(null)
const aiOptResult = ref<AIOptimizeResult | null>(null)

// 卷面放大弹窗
const sheetZoomOpen = ref(false)

const workspaceRef = ref<InstanceType<typeof ImportReviewWorkspace> | null>(null)
const originalViewerRef = ref<InstanceType<typeof ImportOriginalViewer> | null>(null)

const activeItem = computed(
  () => items.value.find((it) => it.id === activeId.value) ?? items.value[0] ?? null,
)
const splitItem = computed(
  () => items.value.find((it) => it.id === optionSplitState.value.itemId) ?? activeItem.value,
)
const shareItem = computed(
  () => items.value.find((it) => it.id === shareFigureState.value.itemId) ?? activeItem.value,
)

const scopeLocked = computed(
  () =>
    !batch.value ||
    batch.value.status === 'UPLOADED' ||
    batch.value.status === 'PARSING' ||
    batch.value.status === 'COMPLETED',
)

const subAiBusy = computed(() =>
  aiOptLoading.value && aiOptItemId.value && aiOptSubNo.value
    ? `${aiOptItemId.value}:${aiOptSubNo.value}`
    : null,
)

function stopTimers() {
  if (parseTimer !== null) {
    window.clearTimeout(parseTimer)
    parseTimer = null
  }
  if (aiTimer !== null) {
    window.clearTimeout(aiTimer)
    aiTimer = null
  }
}

async function pollParseProgress(id: number) {
  try {
    const p = await I.getParseProgress(id)
    parseProg.value = p
    if (p.status === 'PENDING' || p.status === 'RUNNING') {
      parseTimer = window.setTimeout(() => void pollParseProgress(id), 1000)
      return
    }
    if (p.status === 'FAILED') {
      ElMessage.error(p.error || '切题解析失败，请检查文件或切换本地/视觉引擎重试')
      return
    }
    await openBatch(id)
  } catch {
    // 忽略瞬时轮询错误
  }
}

async function pollAiProgress(id: number) {
  try {
    const p = await I.getAIProgress(id)
    aiProg.value = p
    if (p.status === 'PENDING' || p.status === 'RUNNING') {
      aiTimer = window.setTimeout(() => void pollAiProgress(id), 2000)
    } else if (p.status === 'SUCCESS' || p.status === 'PARTIAL') {
      await refreshBatchQuiet(id)
    }
  } catch {
    // 忽略
  }
}

async function refreshBatchQuiet(id: number) {
  try {
    const [b, h] = await Promise.all([I.getBatch(id), I.getBatchHealth(id).catch(() => null)])
    if (batch.value?.id !== id) return
    batch.value = b
    items.value = b.items ?? []
    health.value = h
  } catch {
    // 忽略
  }
}

async function openBatch(id: number): Promise<void> {
  stopTimers()
  loading.value = true
  try {
    const [b, h] = await Promise.all([I.getBatch(id), I.getBatchHealth(id).catch(() => null)])
    batch.value = b
    items.value = b.items ?? []
    health.value = h
    scopeDraft.value = [...(b.course_ids || [])]
    if (!activeId.value || !items.value.some((it) => it.id === activeId.value)) {
      activeId.value = items.value[0]?.id ?? null
    }
    if (route.query.batch !== String(id)) {
      void router.replace({ query: { ...route.query, batch: String(id) } })
    }
    if (b.status === 'UPLOADED' || b.status === 'PARSING') {
      void pollParseProgress(id)
    } else {
      parseProg.value = null
      void pollAiProgress(id)
    }
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '加载导入批次失败')
  } finally {
    loading.value = false
  }
}

function backToUpload(): void {
  stopTimers()
  batch.value = null
  items.value = []
  health.value = null
  activeId.value = null
  parseProg.value = null
  aiProg.value = null
  originOpen.value = false
  viewMode.value = 'review'
  const q = { ...route.query }
  delete q.batch
  void router.replace({ query: q })
}

async function onScopeChange(nextIds: number[]) {
  if (!batch.value) return
  const prev = [...(batch.value.course_ids || [])]
  scopeSaving.value = true
  try {
    const res = await I.updateBatchScope(batch.value.id, nextIds, false)
    batch.value.course_ids = res.course_ids
    scopeDraft.value = [...res.course_ids]
    ElMessage.success('已更新科目范围')
    await refreshBatchQuiet(batch.value.id)
  } catch (e) {
    const err = e as { extra?: { out_of_scope?: Array<{ seq: number }> }; message?: string }
    const oos = err?.extra?.out_of_scope
    if (Array.isArray(oos) && oos.length) {
      try {
        await ElMessageBox.confirm(
          `第 ${oos.map((x) => x.seq).join('、')} 题已标知识点不在新科目范围内，确认清空这些越界知识点并应用新范围吗？`,
          '越界知识点确认',
          { type: 'warning' },
        )
        const res2 = await I.updateBatchScope(batch.value.id, nextIds, true)
        batch.value.course_ids = res2.course_ids
        scopeDraft.value = [...res2.course_ids]
        ElMessage.success(`已更新科目范围并清空 ${res2.cleared_count} 题越界知识点`)
        await refreshBatchQuiet(batch.value.id)
        return
      } catch {
        // 用户取消
      }
    } else {
      ElMessage.error(err?.message || '修改科目范围失败')
    }
    scopeDraft.value = prev
  } finally {
    scopeSaving.value = false
  }
}

async function handleAdoptResegment(payload: {
  itemId: number
  patch: Partial<Pick<IngestItem, 'stem_text' | 'options' | 'answer_raw' | 'qtype'>>
}) {
  workspaceRef.value?.cancelPendingSave()
  try {
    await I.patchItem(payload.itemId, payload.patch)
    await refreshBatchQuiet(batch.value!.id)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '回填失败')
  }
}

const FIELD_LABELS: Record<I.AIOptimizeField, string> = {
  stem: '题干',
  options: '选项',
  answer: '答案',
  explanation: '解析',
}

async function openAiOptimize(payload: { itemId: number; subNo?: number | null }) {
  aiOptItemId.value = payload.itemId
  aiOptSubNo.value = payload.subNo ?? null
  aiOptOpen.value = true
  aiOptLoading.value = true
  aiOptResult.value = null
  try {
    aiOptResult.value = await I.optimizeItem(payload.itemId, {
      subNo: payload.subNo ?? undefined,
    })
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : 'AI 优化失败')
  } finally {
    aiOptLoading.value = false
  }
}

async function adoptOneSegment(seg: AIOptimizeSegment) {
  if (!aiOptItemId.value || seg.status !== 'SUGGESTED') return
  workspaceRef.value?.cancelPendingSave()
  aiOptApplying.value = true
  try {
    await I.applyAISuggestion(aiOptItemId.value, {
      kind: seg.field,
      text: seg.after,
      options: seg.after_options ?? undefined,
      subNo: aiOptSubNo.value ?? undefined,
    })
    ElMessage.success(`已采纳「${FIELD_LABELS[seg.field]}」`)
    await refreshBatchQuiet(batch.value!.id)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '采纳失败')
  } finally {
    aiOptApplying.value = false
  }
}

async function adoptAllSegments() {
  if (!aiOptItemId.value || !aiOptResult.value) return
  const segs = aiOptResult.value.segments.filter((s) => s.status === 'SUGGESTED')
  if (!segs.length) return
  workspaceRef.value?.cancelPendingSave()
  aiOptApplying.value = true
  try {
    await I.applyAISuggestions(aiOptItemId.value, {
      segments: segs.map((s) => ({
        kind: s.field,
        text: s.after,
        options: s.after_options ?? undefined,
      })),
      subNo: aiOptSubNo.value ?? undefined,
    })
    ElMessage.success(`已全部采纳 ${segs.length} 段优化结果`)
    aiOptOpen.value = false
    await refreshBatchQuiet(batch.value!.id)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '全部采纳失败')
  } finally {
    aiOptApplying.value = false
  }
}

async function onOpenFigureCrop(payload: {
  itemId: number
  intent: 'add' | 'adjust'
  replaceIndex: number | null
}) {
  const target = items.value.find((it) => it.id === payload.itemId) ?? activeItem.value
  if (!target) return
  activeId.value = target.id
  viewMode.value = 'review'
  originOpen.value = true
  await nextTick()
  const fig =
    payload.replaceIndex !== null && payload.replaceIndex !== undefined
      ? target.figures?.[payload.replaceIndex]
      : null
  const pt = String(fig?.attach_point || 'STEM').toUpperCase()
  const kind = (
    pt === 'OPTIONS'
      ? 'OPTION_GROUP'
      : pt.startsWith('OPTION_') || pt === 'STEM'
        ? pt
        : 'STEM'
  ) as 'STEM' | 'OPTION_A' | 'OPTION_B' | 'OPTION_C' | 'OPTION_D' | 'OPTION_GROUP'
  await originalViewerRef.value?.startCropFor({
    page: fig?.page || target.page || 1,
    kind,
    replaceIndex: payload.intent === 'adjust' ? payload.replaceIndex : null,
    initialRect: fig?.bbox_px || null,
  })
}

function onOpenOptionSplit(payload: { itemId: number; index: number }) {
  optionSplitState.value = payload
  optionSplitOpen.value = true
}

function onOpenShareFigure(payload: { itemId: number; index: number }) {
  shareFigureState.value = payload
  shareFigureOpen.value = true
}

function onApplied(res: I.IngestApplyResult & { collection?: { id: number; name: string } | null }) {
  applyResult.value = res
  resultOpen.value = true
}

function onJumpSeq(seq: number) {
  resultOpen.value = false
  const hit = items.value.find((it) => it.seq === seq)
  if (hit) activeId.value = hit.id
}

function startResizeSplit(e: MouseEvent) {
  const startX = e.clientX
  const startPct = originWidthPct.value
  const onMove = (ev: MouseEvent) => {
    const dx = ev.clientX - startX
    const vw = Math.max(600, window.innerWidth - 260)
    originWidthPct.value = Math.min(62, Math.max(28, +(startPct + (dx / vw) * 100).toFixed(1)))
  }
  const onUp = () => {
    window.removeEventListener('mousemove', onMove)
    window.removeEventListener('mouseup', onUp)
  }
  window.addEventListener('mousemove', onMove)
  window.addEventListener('mouseup', onUp)
}

function onGlobalKeydown(e: KeyboardEvent) {
  const tag = (document.activeElement as HTMLElement | null)?.tagName
  if (tag === 'INPUT' || tag === 'TEXTAREA' || (document.activeElement as HTMLElement | null)?.isContentEditable) {
    return
  }
  if ((e.key === 'v' || e.key === 'V') && batch.value && !e.ctrlKey && !e.metaKey && !e.altKey) {
    e.preventDefault()
    originOpen.value = !originOpen.value
  }
}

onMounted(async () => {
  window.addEventListener('keydown', onGlobalKeydown)
  listCourses()
    .then((cs) => {
      allCourses.value = cs.items
    })
    .catch(() => {})
  const bid = Number(route.query.batch)
  if (Number.isFinite(bid) && bid > 0) {
    void openBatch(bid)
  }
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onGlobalKeydown)
  stopTimers()
})

watch(
  () => route.query.batch,
  (val) => {
    const bid = Number(val)
    if (!val && batch.value) backToUpload()
    else if (Number.isFinite(bid) && bid > 0 && batch.value?.id !== bid) {
      void openBatch(bid)
    }
  },
)
</script>

<template>
  <div class="imp-shell">
    <ImportUploadZone v-if="!batch" @open-batch="openBatch">
      <template #training>
        <div class="imp__hometraining">
          <button
            type="button"
            class="imp-train-card"
            @click="router.push({ name: 'IngestTraining' })"
          >
            <span class="imp-train-title">切题训练</span>
            <span class="imp-train-count">查看样本 →</span>
          </button>
        </div>
      </template>
    </ImportUploadZone>

    <section v-else v-loading="loading" class="imp-wb">
      <header class="imp-top">
        <div class="imp-top-left">
          <button type="button" class="imp-back-btn" @click="backToUpload">
            ← 返回
          </button>
          <span class="imp-batch-title">批次 #{{ batch.id }}</span>
          <div class="imp-seg">
            <button
              type="button"
              class="imp-seg-btn"
              :class="{ 'is-on': viewMode === 'review' }"
              @click="viewMode = 'review'"
            >
              逐题
            </button>
            <button
              type="button"
              class="imp-seg-btn"
              :class="{ 'is-on': viewMode === 'sheet' }"
              @click="viewMode = 'sheet'"
            >
              卷面
            </button>
          </div>
        </div>

        <div class="imp-top-right">
          <el-select
            v-model="scopeDraft"
            multiple
            collapse-tags
            collapse-tags-tooltip
            size="small"
            placeholder="全部科目"
            :disabled="scopeLocked || scopeSaving"
            style="width: 176px"
            @change="onScopeChange"
          >
            <el-option v-for="c in allCourses" :key="c.id" :label="c.name" :value="c.id" />
          </el-select>

          <el-button
            size="small"
            :type="originOpen ? 'primary' : 'default'"
            :plain="originOpen"
            @click="originOpen = !originOpen"
          >
            {{ originOpen ? '收起原卷 (V)' : '原卷 (V)' }}
          </el-button>
        </div>
      </header>

      <!-- 异步切题进度条 -->
      <div
        v-if="parseProg && (parseProg.status === 'PENDING' || parseProg.status === 'RUNNING')"
        class="imp-async-bar"
      >
        <span>正在切题识别（{{ parseProg.stage_label || parseProg.stage || '处理中' }}）：已处理 {{ parseProg.done }} {{ parseProg.total ? `/ ${parseProg.total}` : '页' }}</span>
        <el-progress
          v-if="parseProg.total > 0"
          :percentage="Math.min(100, Math.round((parseProg.done / parseProg.total) * 100))"
          :stroke-width="6"
          style="width: 180px"
        />
      </div>

      <!-- AI 后台细带进度 -->
      <div
        v-else-if="aiProg && (aiProg.status === 'PENDING' || aiProg.status === 'RUNNING' || aiProg.status === 'FAILED')"
        class="imp-async-bar"
        :class="{ 'is-err': aiProg.status === 'FAILED' }"
      >
        <span v-if="aiProg.status === 'FAILED'">AI 后台处理中断：{{ aiProg.error || '请点击重试' }}</span>
        <span v-else>
          {{ aiProg.total ? `AI 后台处理中 ${aiProg.done}/${aiProg.total}` : 'AI 正在读取题目…' }}
        </span>
      </div>

      <!-- 条件显现：符号字典（仅当批次存在未标注行内位图符号时渲染） -->
      <SymbolDictCard :batch-id="batch.id" @applied="openBatch(batch.id)" />

      <!-- 逐题精校双屏区（默认全宽；按需展开左侧原卷并支持拖拽调宽） -->
      <div
        v-if="viewMode === 'review'"
        class="imp-dual"
        :class="{ 'has-origin': originOpen }"
        :style="
          originOpen
            ? { gridTemplateColumns: `${originWidthPct}% 6px minmax(0, 1fr)` }
            : { gridTemplateColumns: 'minmax(0, 1fr)' }
        "
      >
        <ImportOriginalViewer
          v-if="originOpen"
          ref="originalViewerRef"
          :batch-id="batch.id"
          :items="items"
          :active-item="activeItem"
          @select-item="(id: number) => (activeId = id)"
          @open-manual-crop="manualCropOpen = true"
          @item-updated="() => refreshBatchQuiet(batch!.id)"
          @adopt-resegment="handleAdoptResegment"
        />

        <div
          v-if="originOpen"
          class="imp-resizer"
          title="拖拽调整左右宽度"
          @mousedown="startResizeSplit"
        />

        <ImportReviewWorkspace
          ref="workspaceRef"
          v-model:active-id="activeId"
          v-model:math-bar-on="mathBarOn"
          :batch="batch"
          :items="items"
          :health="health"
          :origin-open="originOpen"
          :sub-ai-busy="subAiBusy"
          @refresh="refreshBatchQuiet(batch.id)"
          @open-paste-answers="quickAnsOpen = true"
          @open-figure-crop="onOpenFigureCrop"
          @open-option-split="onOpenOptionSplit"
          @open-share-figure="onOpenShareFigure"
          @open-ai-optimize="openAiOptimize"
          @ai-batch-started="() => pollAiProgress(batch!.id)"
          @applied="onApplied"
        />
      </div>

      <!-- 卷面总览模式（A4 居中仿真卷面） -->
      <div v-else class="imp-sheet-wrap">
        <PaperSheetPreview
          :items="items"
          :active-id="activeId"
          sheet
          @pick="(it: IngestItem) => { activeId = it.id; viewMode = 'review' }"
          @zoom="(it: IngestItem) => { activeId = it.id; sheetZoomOpen = true }"
        />
      </div>
    </section>

    <MathPad v-if="batch && mathBarOn" @close="mathBarOn = false" />

    <ManualCropDialog
      v-if="batch"
      v-model="manualCropOpen"
      :batch-id="batch.id"
      @created="(it: IngestItem) => { openBatch(batch!.id); activeId = it.id }"
    />
    <OptionSplitDialog
      v-if="batch && splitItem"
      v-model="optionSplitOpen"
      :batch-id="batch.id"
      :item="splitItem"
      :index="optionSplitState.index"
      @done="() => refreshBatchQuiet(batch!.id)"
    />
    <ShareFigureDialog
      v-if="batch && shareItem"
      v-model="shareFigureOpen"
      :item="shareItem"
      :items="items"
      :index="shareFigureState.index"
      @shared="() => refreshBatchQuiet(batch!.id)"
    />
    <ImportQuickAnswerDialog
      v-if="batch"
      v-model="quickAnsOpen"
      :batch-id="batch.id"
      @applied="refreshBatchQuiet(batch.id)"
    />
    <ImportResultModal
      v-if="batch"
      v-model="resultOpen"
      :batch-id="batch.id"
      :result="applyResult"
      @jump-seq="onJumpSeq"
    />

    <!-- AI 四段优化弹窗 -->
    <el-dialog v-model="aiOptOpen" title="AI 综合优化（逐段或全部采纳）" width="680px">
      <div v-loading="aiOptLoading" class="imp-aiopt">
        <template v-if="aiOptResult">
          <div v-for="seg in aiOptResult.segments" :key="seg.field" class="imp-aiopt-seg">
            <div class="imp-aiopt-head">
              <span class="imp-aiopt-lbl">{{ FIELD_LABELS[seg.field] }}</span>
              <span v-if="seg.status === 'SKIPPED' || seg.status === 'SAME'" class="imp-aiopt-skip">
                {{ seg.skip_reason || (seg.status === 'SAME' ? '与当前一致' : '已跳过') }}
              </span>
              <el-button
                v-else-if="seg.status === 'SUGGESTED'"
                size="small"
                type="primary"
                link
                :loading="aiOptApplying"
                @click="adoptOneSegment(seg)"
              >
                采纳这一段
              </el-button>
              <span v-else class="imp-aiopt-err">{{ seg.skip_reason || seg.detail || '生成失败' }}</span>
            </div>
            <div v-if="seg.after && seg.status !== 'SKIPPED'" class="imp-aiopt-body">
              {{ seg.after }}
            </div>
          </div>
        </template>
      </div>
      <template #footer>
        <el-button @click="aiOptOpen = false">关闭</el-button>
        <el-button
          type="primary"
          :disabled="!aiOptResult?.segments.some((s) => s.status === 'SUGGESTED')"
          :loading="aiOptApplying"
          @click="adoptAllSegments"
        >
          全部采纳
        </el-button>
      </template>
    </el-dialog>

    <!-- 卷面放大弹窗 -->
    <el-dialog v-model="sheetZoomOpen" title="卷面放大预览" width="900px">
      <PaperSheetPreview
        v-if="batch"
        :items="items"
        :active-id="activeId"
        :scale="1.2"
        sheet
        @pick="(it: IngestItem) => { activeId = it.id; sheetZoomOpen = false; viewMode = 'review' }"
      />
    </el-dialog>
  </div>
</template>

<style scoped>
.imp-shell {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-3);
}
.imp-wb {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.imp-top {
  height: 48px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 0 12px;
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-lg);
}
.imp-top-left,
.imp-top-right {
  display: flex;
  align-items: center;
  gap: 10px;
}
.imp-back-btn {
  border: 0;
  background: transparent;
  color: var(--zf-text-secondary);
  font-size: 13px;
  padding: 4px 8px;
  border-radius: var(--zf-radius-sm);
  cursor: pointer;
}
.imp-back-btn:hover {
  background: var(--zf-bg-subtle);
  color: var(--zf-text-primary);
}
.imp-batch-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--zf-text-primary);
}
.imp-seg {
  display: inline-flex;
  padding: 2px;
  border-radius: var(--zf-radius-sm);
  background: var(--zf-bg-subtle);
  border: 1px solid var(--zf-border);
}
.imp-seg-btn {
  border: 0;
  background: transparent;
  color: var(--zf-text-secondary);
  font-size: 12px;
  padding: 3px 10px;
  border-radius: var(--zf-radius-xs);
  cursor: pointer;
}
.imp-seg-btn.is-on {
  background: var(--zf-accent-ink);
  color: var(--zf-text-inverse);
}
.imp-async-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-3);
  padding: var(--zf-space-2) var(--zf-space-3);
  background: var(--zf-info-bg);
  border: 1px solid var(--zf-brand-border);
  border-radius: var(--zf-radius-md);
  color: var(--zf-brand-deep);
  font-size: 13px;
}
.imp-async-bar.is-err {
  background: var(--zf-danger-bg);
  border-color: var(--zf-danger);
  color: var(--zf-danger);
}
.imp-dual {
  display: grid;
  grid-template-rows: minmax(0, 1fr);
  gap: var(--zf-space-2);
  height: calc(100vh - 116px);
  min-height: 520px;
  overflow: hidden;
}
.imp-sheet-wrap {
  height: calc(100vh - 116px);
  min-height: 520px;
  overflow-y: auto;
  padding: 16px 12px 32px;
  background: var(--zf-bg-page);
}
.imp-resizer {
  width: 6px;
  cursor: col-resize;
  border-radius: var(--zf-radius-xs);
  background: var(--zf-border-subtle);
  transition: background-color 0.15s;
}
.imp-resizer:hover {
  background: var(--zf-brand);
}
.imp-train-card {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: var(--zf-space-3) var(--zf-space-4);
  border-radius: var(--zf-radius-lg);
  border: 1px solid var(--zf-border);
  background: var(--zf-bg-surface);
  cursor: pointer;
}
.imp-train-card:hover {
  border-color: var(--zf-brand);
}
.imp-train-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--zf-text-primary);
}
.imp-train-count {
  font-size: 12px;
  color: var(--zf-brand);
}
.imp-aiopt {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
  min-height: 120px;
}
.imp-aiopt-seg {
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  padding: var(--zf-space-2) var(--zf-space-3);
  background: var(--zf-bg-subtle);
}
.imp-aiopt-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 4px;
}
.imp-aiopt-lbl {
  font-weight: 600;
  font-size: 13px;
  color: var(--zf-text-primary);
}
.imp-aiopt-skip {
  font-size: 12px;
  color: var(--zf-text-tertiary);
}
.imp-aiopt-err {
  font-size: 12px;
  color: var(--zf-danger);
}
.imp-aiopt-body {
  font-size: 13px;
  color: var(--zf-text-primary);
  white-space: pre-wrap;
}
</style>
