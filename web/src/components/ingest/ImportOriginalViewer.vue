<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'

import * as I from '@/api/ingest'
import type { IngestItem, PageListResult } from '@/api/ingest'
import SelectionCanvas from '@/components/ingest/SelectionCanvas.vue'
import type { CanvasBox } from '@/components/ingest/SelectionCanvas.vue'
import { figureAttachLabel } from '@/utils/figureLabel'

const props = defineProps<{
  batchId: number
  items: IngestItem[]
  activeItem: IngestItem | null
}>()

const emit = defineEmits<{
  'select-item': [id: number]
  'open-manual-crop': []
  'item-updated': [item: IngestItem]
  'adopt-resegment': [
    payload: {
      itemId: number
      patch: Partial<Pick<IngestItem, 'stem_text' | 'options' | 'answer_raw' | 'qtype'>>
    },
  ]
}>()

type ViewerMode = 'page' | 'closeup'
type RegionKind =
  | 'STEM_TEXT'
  | 'STEM'
  | 'OPTION_A'
  | 'OPTION_B'
  | 'OPTION_C'
  | 'OPTION_D'
  | 'OPTION_GROUP'
  | 'FULL_ITEM'

const REGION_KINDS: Array<{ key: RegionKind; label: string; isFigure: boolean }> = [
  { key: 'STEM_TEXT', label: '题干文字', isFigure: false },
  { key: 'STEM', label: '题干图', isFigure: true },
  { key: 'OPTION_A', label: '选项 A 图', isFigure: true },
  { key: 'OPTION_B', label: '选项 B 图', isFigure: true },
  { key: 'OPTION_C', label: '选项 C 图', isFigure: true },
  { key: 'OPTION_D', label: '选项 D 图', isFigure: true },
  { key: 'OPTION_GROUP', label: '选项图组', isFigure: true },
  { key: 'FULL_ITEM', label: '整题重识', isFigure: false },
]

const pagesMeta = ref<PageListResult['pages']>([])
const currentPage = ref(1)
const zoom = ref(1)
const loading = ref(false)
const pageUrl = ref('')
const loadError = ref('')
const naturalSize = ref({ w: 0, h: 0 })

const viewMode = ref<ViewerMode>('page')
const cropOverrideOn = ref(false)
const activeKind = ref<RegionKind>('STEM')
const replaceIndexState = ref<number | null>(null)
const overrideRect = ref<number[] | null>(null)
const overrideUseAi = ref(true)
const applyingOverride = ref(false)

// 连框 4 连拍（依次框选 A -> B -> C -> D 选项图）
const BATCH_LABELS = ['A', 'B', 'C', 'D'] as const
const batchCropOn = ref(false)
const batchBoxes = ref<Array<{ label: 'A' | 'B' | 'C' | 'D'; rect: [number, number, number, number] }>>([])
const applyingBatch = ref(false)

const nextBatchLabel = computed<'A' | 'B' | 'C' | 'D' | null>(
  () => BATCH_LABELS[batchBoxes.value.length] ?? null,
)

const closeupUrl = ref('')
const aiBusy = ref(false)
const aiResult = ref<I.ResegmentResult | null>(null)

const canvasWrapRef = ref<HTMLElement | null>(null)
const activeBoxRef = ref<HTMLElement | null>(null)

let currentObjUrl = ''

function revokeUrl() {
  if (currentObjUrl) {
    URL.revokeObjectURL(currentObjUrl)
    currentObjUrl = ''
  }
}

const totalPages = computed(() => pagesMeta.value.length)

const currentPageSize = computed(() => {
  const m = pagesMeta.value.find((p) => p.page_no === currentPage.value)
  const w = (m?.width || 0) > 0 ? m!.width : naturalSize.value.w
  const h = (m?.height || 0) > 0 ? m!.height : naturalSize.value.h
  return { w, h }
})

/** 把任意题目转为百分比位置（统一支持 stem_bbox 0..1000 与 bbox_px 像素） */
function toPercentStyle(
  stemBbox?: number[] | null,
  bboxPx?: number[] | null,
): Record<string, string> | null {
  if (stemBbox && stemBbox.length === 4 && stemBbox[2] > stemBbox[0] && stemBbox[3] > stemBbox[1]) {
    const [x1, y1, x2, y2] = stemBbox
    return {
      left: `${x1 / 10}%`,
      top: `${y1 / 10}%`,
      width: `${Math.max(2, (x2 - x1) / 10)}%`,
      height: `${Math.max(2, (y2 - y1) / 10)}%`,
    }
  }
  const { w, h } = currentPageSize.value
  if (bboxPx && bboxPx.length === 4 && w > 0 && h > 0 && bboxPx[2] > bboxPx[0] && bboxPx[3] > bboxPx[1]) {
    const [x1, y1, x2, y2] = bboxPx
    return {
      left: `${(x1 / w) * 100}%`,
      top: `${(y1 / h) * 100}%`,
      width: `${Math.max(2, ((x2 - x1) / w) * 100)}%`,
      height: `${Math.max(2, ((y2 - y1) / h) * 100)}%`,
    }
  }
  return null
}

/** 转为当前页像素矩形 [x1, y1, x2, y2]，供特写裁剪与 AI 重识使用 */
function toPixelRect(
  stemBbox?: number[] | null,
  bboxPx?: number[] | null,
): number[] | null {
  const { w, h } = currentPageSize.value
  if (bboxPx && bboxPx.length === 4 && bboxPx[2] > bboxPx[0] && bboxPx[3] > bboxPx[1]) {
    return [...bboxPx]
  }
  if (stemBbox && stemBbox.length === 4 && w > 0 && h > 0) {
    return [
      Math.round((stemBbox[0] / 1000) * w),
      Math.round((stemBbox[1] / 1000) * h),
      Math.round((stemBbox[2] / 1000) * w),
      Math.round((stemBbox[3] / 1000) * h),
    ]
  }
  return null
}

const activeHighlightStyle = computed(() => {
  const it = props.activeItem
  if (!it || (it.page || 1) !== currentPage.value) return null
  return toPercentStyle(it.stem_bbox, it.bbox_px)
})

const activeFigureBoxes = computed(() => {
  const it = props.activeItem
  if (!it || !it.figures?.length) return []
  return it.figures
    .map((f, idx) => {
      if ((f.page || it.page || 1) !== currentPage.value) return null
      const st = toPercentStyle(null, f.bbox_px)
      if (!st) return null
      const pt = String(f.attach_point || 'STEM').toUpperCase()
      return {
        key: `${it.id}-fig-${idx}`,
        label: figureAttachLabel(pt),
        isOption: pt.startsWith('OPTION_'),
        style: st,
      }
    })
    .filter((x): x is NonNullable<typeof x> => x !== null)
})

const siblingBoxes = computed(() => {
  const activeId = props.activeItem?.id
  return props.items
    .filter((it) => it.id !== activeId && (it.page || 1) === currentPage.value)
    .map((it) => {
      const st = toPercentStyle(it.stem_bbox, it.bbox_px)
      if (!st) return null
      return { id: it.id, seq: it.seq, style: st }
    })
    .filter((x): x is NonNullable<typeof x> => x !== null)
})

const overrideCanvasBoxes = computed<CanvasBox[]>(() => {
  if (batchCropOn.value) {
    return batchBoxes.value.map((b) => ({
      rect: b.rect,
      label: `选项 ${b.label}`,
      color: 'var(--zf-success)',
    }))
  }
  if (!overrideRect.value) return []
  const kindObj = REGION_KINDS.find((k) => k.key === activeKind.value)
  return [
    {
      rect: overrideRect.value as [number, number, number, number],
      label: kindObj?.label || '选区',
      color: 'var(--zf-brand)',
    },
  ]
})

async function loadPage(no: number) {
  if (!props.batchId || no < 1) return
  loading.value = true
  loadError.value = ''
  try {
    const objUrl = await I.fetchPageImage(props.batchId, no)
    revokeUrl()
    currentObjUrl = objUrl
    pageUrl.value = objUrl
    await rebuildCloseup()
    await scrollActiveIntoView()
  } catch (e) {
    loadError.value = e instanceof Error ? e.message : '页图加载失败'
    pageUrl.value = ''
  } finally {
    loading.value = false
  }
}

async function initPages() {
  try {
    const res = await I.listPages(props.batchId)
    pagesMeta.value = res.pages ?? []
    if (totalPages.value > 0) {
      const target = props.activeItem?.page || 1
      currentPage.value = Math.min(totalPages.value, Math.max(1, target))
      await loadPage(currentPage.value)
    }
  } catch {
    pagesMeta.value = []
  }
}

function onImgLoad(e: Event) {
  const img = e.target as HTMLImageElement | null
  if (img && img.naturalWidth > 0) {
    naturalSize.value = { w: img.naturalWidth, h: img.naturalHeight }
    void rebuildCloseup()
    void scrollActiveIntoView()
  }
}

async function scrollActiveIntoView() {
  await nextTick()
  const wrap = canvasWrapRef.value
  const box = activeBoxRef.value
  if (!wrap || !box) return
  box.scrollIntoView({ behavior: 'smooth', block: 'center' })
}

async function rebuildCloseup() {
  closeupUrl.value = ''
  const it = props.activeItem
  if (!it || !pageUrl.value) return
  const rect = toPixelRect(it.stem_bbox, it.bbox_px)
  if (!rect) return

  const img = new Image()
  img.src = pageUrl.value
  await new Promise<void>((resolve) => {
    img.onload = () => resolve()
    img.onerror = () => resolve()
  })
  if (!img.naturalWidth) return

  const pad = 14
  const x0 = Math.max(0, rect[0] - pad)
  const y0 = Math.max(0, rect[1] - pad)
  const x1 = Math.min(img.naturalWidth, rect[2] + pad)
  const y1 = Math.min(img.naturalHeight, rect[3] + pad)
  const cw = Math.max(20, x1 - x0)
  const ch = Math.max(20, y1 - y0)

  const cvs = document.createElement('canvas')
  cvs.width = cw
  cvs.height = ch
  const ctx = cvs.getContext('2d')
  if (!ctx) return
  ctx.drawImage(img, x0, y0, cw, ch, 0, 0, cw, ch)
  closeupUrl.value = cvs.toDataURL('image/png')
}

async function runCloseupAi() {
  const it = props.activeItem
  if (!it) return
  const rect = toPixelRect(it.stem_bbox, it.bbox_px)
  if (!rect) {
    ElMessage.warning('当前题没有可用框坐标，请切换「整页高亮」并开启「框选覆盖」')
    return
  }
  aiBusy.value = true
  aiResult.value = null
  try {
    aiResult.value = await I.resegmentItem(it.id, {
      page: it.page || currentPage.value,
      rect: rect as [number, number, number, number],
      useAi: true,
    })
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '看图增强识别失败')
  } finally {
    aiBusy.value = false
  }
}

function adoptCloseupField(field: 'stem_text' | 'options' | 'answer_raw' | 'qtype') {
  if (!props.activeItem || !aiResult.value) return
  const patch: Partial<Pick<IngestItem, 'stem_text' | 'options' | 'answer_raw' | 'qtype'>> = {}
  if (field === 'stem_text') patch.stem_text = aiResult.value.value
  if (field === 'options') {
    patch.options = (aiResult.value.options || []).map((o) => ({
      label: o.label,
      content_text: o.text,
    }))
  }
  if (field === 'answer_raw') patch.answer_raw = aiResult.value.answer_text || ''
  if (field === 'qtype') patch.qtype = aiResult.value.qtype
  emit('adopt-resegment', { itemId: props.activeItem.id, patch })
  ElMessage.success('已采纳到右侧编辑区')
}

function onSelectOverrideBox(rect: number[]) {
  if (batchCropOn.value) {
    const lbl = nextBatchLabel.value
    if (!lbl) return
    batchBoxes.value = [
      ...batchBoxes.value,
      { label: lbl, rect: rect as [number, number, number, number] },
    ]
    if (batchBoxes.value.length >= 4) {
      void submitBatchCrop()
    }
    return
  }
  overrideRect.value = rect
}

function toggleBatchCrop() {
  if (batchCropOn.value) {
    batchCropOn.value = false
    batchBoxes.value = []
    return
  }
  cropOverrideOn.value = false
  overrideRect.value = null
  batchBoxes.value = []
  batchCropOn.value = true
}

function undoBatchBox() {
  batchBoxes.value = batchBoxes.value.slice(0, -1)
}

async function submitBatchCrop() {
  const it = props.activeItem
  if (!it || !batchBoxes.value.length) return
  applyingBatch.value = true
  try {
    const rects = batchBoxes.value.map((b) => b.rect)
    const cropped = await I.cropFiguresBatch(props.batchId, {
      page: currentPage.value,
      rects,
    })
    const croppedList = cropped.items || []
    if (croppedList.length !== batchBoxes.value.length) {
      throw new Error('裁图数量不匹配')
    }
    const figures = croppedList.map((fig, idx) => ({
      asset_id: fig.asset_id,
      attach_point: `OPTION_${batchBoxes.value[idx].label}`,
      page: currentPage.value,
      rect: batchBoxes.value[idx].rect,
    }))
    const res = await I.attachItemFigures(it.id, {
      figures,
      replace_by_attach_point: true,
    })
    emit('item-updated', res.item)
    ElMessage.success(`已挂载 ${figures.length} 个选项图（${batchBoxes.value.map((b) => b.label).join('/')}）`)
    batchCropOn.value = false
    batchBoxes.value = []
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '连框裁图失败')
  } finally {
    applyingBatch.value = false
  }
}

async function applyRegionOverride(mode: 'append' | 'replace' = 'replace') {
  const it = props.activeItem
  if (!it || !overrideRect.value) return
  const rect = overrideRect.value as [number, number, number, number]
  const kindMeta = REGION_KINDS.find((k) => k.key === activeKind.value)
  applyingOverride.value = true
  try {
    if (kindMeta?.isFigure) {
      const cropped = await I.cropFiguresBatch(props.batchId, {
        page: currentPage.value,
        rects: [rect],
      })
      const fig = cropped.items?.[0]
      if (!fig) throw new Error('裁图失败')

      const targetAttach = activeKind.value === 'OPTION_GROUP' ? 'OPTIONS' : activeKind.value
      const isAppend = mode === 'append'
      const res = await I.attachItemFigures(it.id, {
        figures: [
          {
            asset_id: fig.asset_id,
            attach_point: targetAttach,
            page: currentPage.value,
            rect,
          },
        ],
        replace_by_attach_point: isAppend ? false : replaceIndexState.value === null,
        replace_index: isAppend ? null : replaceIndexState.value,
      })
      emit('item-updated', res.item)
      ElMessage.success(
        isAppend
          ? `已新增「${kindMeta.label}」`
          : `已${replaceIndexState.value !== null ? '替换' : '覆盖'}「${kindMeta.label}」`,
      )
    } else {
      const res = await I.resegmentItem(it.id, {
        page: currentPage.value,
        rect,
        useAi: overrideUseAi.value,
      })
      if (activeKind.value === 'STEM_TEXT') {
        emit('adopt-resegment', { itemId: it.id, patch: { stem_text: res.value } })
        ElMessage.success('已覆盖题干文字')
      } else {
        emit('adopt-resegment', {
          itemId: it.id,
          patch: {
            qtype: res.qtype,
            stem_text: res.value,
            options: (res.options || []).map((o) => ({ label: o.label, content_text: o.text })),
            answer_raw: res.answer_text || '',
          },
        })
        ElMessage.success('已按框重识并覆盖整题文字')
      }
    }
    overrideRect.value = null
    cropOverrideOn.value = false
    replaceIndexState.value = null
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '覆盖失败')
  } finally {
    applyingOverride.value = false
  }
}

watch(
  () => props.batchId,
  () => void initPages(),
  { immediate: true },
)

watch(
  () => props.activeItem?.id,
  () => {
    aiResult.value = null
    overrideRect.value = null
    batchBoxes.value = []
    batchCropOn.value = false
    const p = props.activeItem?.page || 1
    if (p && p !== currentPage.value && p <= totalPages.value) {
      currentPage.value = p
      void loadPage(p)
    } else {
      void rebuildCloseup()
      void scrollActiveIntoView()
    }
  },
)

function goPage(delta: number) {
  const next = Math.min(totalPages.value, Math.max(1, currentPage.value + delta))
  if (next !== currentPage.value) {
    currentPage.value = next
    void loadPage(next)
  }
}

async function startCropFor(opts: {
  page?: number | null
  kind: RegionKind
  replaceIndex?: number | null
  initialRect?: number[] | null
}) {
  viewMode.value = 'page'
  batchCropOn.value = false
  batchBoxes.value = []
  activeKind.value = opts.kind
  replaceIndexState.value = opts.replaceIndex ?? null
  overrideRect.value = opts.initialRect && opts.initialRect.length === 4 ? [...opts.initialRect] : null
  cropOverrideOn.value = true
  const targetPage = opts.page && opts.page >= 1 ? opts.page : props.activeItem?.page || 1
  if (targetPage !== currentPage.value && (!totalPages.value || targetPage <= totalPages.value)) {
    currentPage.value = targetPage
    await loadPage(targetPage)
  } else {
    await scrollActiveIntoView()
  }
}

defineExpose({ startCropFor })

onBeforeUnmount(() => revokeUrl())
</script>

<template>
  <section class="iov-root">
    <header class="iov-bar">
      <div class="iov-seg">
        <button
          type="button"
          class="iov-seg-btn"
          :class="{ 'is-on': viewMode === 'page' }"
          @click="viewMode = 'page'"
        >
          整页高亮
        </button>
        <button
          type="button"
          class="iov-seg-btn"
          :class="{ 'is-on': viewMode === 'closeup' }"
          @click="viewMode = 'closeup'; cropOverrideOn = false; batchCropOn = false"
        >
          本题特写
        </button>
      </div>

      <div v-if="viewMode === 'page'" class="iov-pager">
        <el-button size="small" :disabled="currentPage <= 1" @click="goPage(-1)">
          上一页
        </el-button>
        <span class="iov-pnum">
          {{ totalPages ? `${currentPage}/${totalPages}` : '无页图' }}
        </span>
        <el-button
          size="small"
          :disabled="currentPage >= totalPages"
          @click="goPage(1)"
        >
          下一页
        </el-button>
      </div>

      <div class="iov-tools">
        <template v-if="viewMode === 'page'">
          <el-button size="small" @click="zoom = Math.max(0.6, +(zoom - 0.15).toFixed(2))">
            -
          </el-button>
          <span class="iov-zoom">{{ Math.round(zoom * 100) }}%</span>
          <el-button size="small" @click="zoom = Math.min(2.2, +(zoom + 0.15).toFixed(2))">
            +
          </el-button>
          <el-button
            size="small"
            :type="cropOverrideOn ? 'primary' : 'default'"
            :plain="!cropOverrideOn"
            :disabled="!activeItem || !pageUrl"
            @click="cropOverrideOn = !cropOverrideOn; overrideRect = null; batchCropOn = false; batchBoxes = []"
          >
            {{ cropOverrideOn ? '退出框选' : '原卷框图' }}
          </el-button>
          <el-button
            size="small"
            :type="batchCropOn ? 'success' : 'default'"
            :plain="!batchCropOn"
            :disabled="!activeItem || !pageUrl"
            @click="toggleBatchCrop"
          >
            {{ batchCropOn ? '退出连拍' : '连框 4 连拍' }}
          </el-button>
        </template>
        <el-button size="small" plain @click="emit('open-manual-crop')">
          框选补题
        </el-button>
      </div>
    </header>

    <!-- 连框 4 连拍引导条 -->
    <div v-if="viewMode === 'page' && batchCropOn" class="iov-override-bar">
      <div class="iov-kind-list">
        <span
          v-for="lbl in BATCH_LABELS"
          :key="lbl"
          class="iov-kind-chip"
          :class="{
            'is-on': nextBatchLabel === lbl,
            'is-done': batchBoxes.some((b) => b.label === lbl),
          }"
        >
          {{ batchBoxes.some((b) => b.label === lbl) ? `✓ ${lbl}` : nextBatchLabel === lbl ? `框选 ${lbl}` : lbl }}
        </span>
      </div>
      <div class="iov-override-acts">
        <el-button size="small" :disabled="!batchBoxes.length" @click="undoBatchBox">
          撤销
        </el-button>
        <el-button
          size="small"
          type="primary"
          :disabled="!batchBoxes.length"
          :loading="applyingBatch"
          @click="submitBatchCrop"
        >
          提交 ({{ batchBoxes.length }})
        </el-button>
      </div>
    </div>

    <!-- 按类别框选指定覆盖条 -->
    <div v-if="viewMode === 'page' && cropOverrideOn" class="iov-override-bar">
      <div class="iov-kind-list">
        <button
          v-for="k in REGION_KINDS"
          :key="k.key"
          type="button"
          class="iov-kind-chip"
          :class="{ 'is-on': activeKind === k.key }"
          @click="activeKind = k.key"
        >
          {{ k.label }}
        </button>
      </div>
      <div class="iov-override-acts">
        <template v-if="REGION_KINDS.find((x) => x.key === activeKind)?.isFigure">
          <el-button
            size="small"
            :type="replaceIndexState === null ? 'primary' : 'default'"
            :disabled="!overrideRect"
            :loading="applyingOverride"
            @click="applyRegionOverride('append')"
          >
            新增配图
          </el-button>
          <el-button
            size="small"
            :type="replaceIndexState !== null ? 'primary' : 'default'"
            :disabled="!overrideRect"
            :loading="applyingOverride"
            @click="applyRegionOverride('replace')"
          >
            覆盖原图
          </el-button>
        </template>
        <template v-else>
          <el-switch
            v-model="overrideUseAi"
            size="small"
            active-text="AI"
          />
          <el-button
            size="small"
            type="primary"
            :disabled="!overrideRect"
            :loading="applyingOverride"
            @click="applyRegionOverride('replace')"
          >
            识别并覆盖
          </el-button>
        </template>
      </div>
    </div>

    <!-- 整页高亮画布 -->
    <div v-if="viewMode === 'page'" ref="canvasWrapRef" v-loading="loading" class="iov-canvas">
      <div v-if="loadError" class="iov-empty">{{ loadError }}</div>
      <div v-else-if="!pageUrl" class="iov-empty">当前批次无原卷页图</div>
      <SelectionCanvas
        v-else-if="(cropOverrideOn || batchCropOn) && currentPageSize.w > 0"
        :src="pageUrl"
        :width="currentPageSize.w"
        :height="currentPageSize.h"
        :boxes="overrideCanvasBoxes"
        :busy="applyingOverride || applyingBatch"
        @select="onSelectOverrideBox"
      />
      <div
        v-else
        class="iov-stage"
        :style="{ transform: `scale(${zoom})`, transformOrigin: 'top center' }"
      >
        <img :src="pageUrl" class="iov-img" alt="原卷页图" @load="onImgLoad" />

        <!-- 同页他题淡框（可点击切题） -->
        <button
          v-for="sb in siblingBoxes"
          :key="sb.id"
          type="button"
          class="iov-sibling"
          :style="sb.style"
          :title="`切换到第 ${sb.seq} 题`"
          @click="emit('select-item', sb.id)"
        >
          <span class="iov-sib-tag">#{{ sb.seq }}</span>
        </button>

        <!-- 当前选中题高亮框 -->
        <div
          v-if="activeHighlightStyle"
          ref="activeBoxRef"
          class="iov-bbox"
          :style="activeHighlightStyle"
        >
          <span class="iov-bbox-tag">#{{ activeItem?.seq }}</span>
        </div>

        <!-- 当前题已切配图分层框 -->
        <div
          v-for="fb in activeFigureBoxes"
          :key="fb.key"
          class="iov-figbox"
          :class="{ 'is-opt': fb.isOption }"
          :style="fb.style"
        >
          <span class="iov-fig-tag">{{ fb.label }}</span>
        </div>
      </div>
    </div>

    <!-- 本题特写 + AI 看图增强识别 -->
    <div v-else class="iov-closeup">
      <div class="iov-closeup-stage">
        <el-image
          v-if="closeupUrl"
          :src="closeupUrl"
          :preview-src-list="[closeupUrl]"
          preview-teleported
          hide-on-click-modal
          fit="contain"
          class="iov-closeup-img"
        />
        <div v-else class="iov-empty">当前题暂无局部框坐标，请使用「整页高亮 → 原卷框图」</div>
      </div>

      <div class="iov-closeup-acts">
        <el-button
          size="small"
          type="primary"
          :loading="aiBusy"
          :disabled="!activeItem"
          @click="runCloseupAi"
        >
          AI 看图增强识别
        </el-button>
      </div>

      <div v-if="aiResult" class="iov-ai-cmp">
        <div class="iov-cmp-row">
          <div class="iov-cmp-head">
            <span>题干</span>
            <el-button link type="primary" size="small" @click="adoptCloseupField('stem_text')">
              采纳覆盖
            </el-button>
          </div>
          <div class="iov-cmp-val">{{ aiResult.value }}</div>
        </div>
        <div v-if="aiResult.options?.length" class="iov-cmp-row">
          <div class="iov-cmp-head">
            <span>选项（{{ aiResult.options.length }}项）</span>
            <el-button link type="primary" size="small" @click="adoptCloseupField('options')">
              采纳覆盖
            </el-button>
          </div>
          <div class="iov-cmp-val">
            <div v-for="o in aiResult.options" :key="o.label">{{ o.label }}. {{ o.text }}</div>
          </div>
        </div>
        <div v-if="aiResult.answer_text" class="iov-cmp-row">
          <div class="iov-cmp-head">
            <span>答案</span>
            <el-button link type="primary" size="small" @click="adoptCloseupField('answer_raw')">
              采纳覆盖
            </el-button>
          </div>
          <div class="iov-cmp-val">{{ aiResult.answer_text }}</div>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.iov-root {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-width: 0;
  background: var(--zf-bg-page);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-lg);
  overflow: hidden;
}
.iov-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-2);
  padding: var(--zf-space-2) var(--zf-space-3);
  background: var(--zf-bg-surface);
  border-bottom: 1px solid var(--zf-border);
  flex-wrap: wrap;
}
.iov-seg {
  display: inline-flex;
  padding: 2px;
  border-radius: var(--zf-radius-sm);
  background: var(--zf-bg-subtle);
  border: 1px solid var(--zf-border);
}
.iov-seg-btn {
  border: 0;
  background: transparent;
  color: var(--zf-text-secondary);
  font-size: 12px;
  padding: 3px 8px;
  border-radius: var(--zf-radius-xs);
  cursor: pointer;
}
.iov-seg-btn.is-on {
  background: var(--zf-accent-ink);
  color: var(--zf-text-inverse);
}
.iov-pager,
.iov-tools {
  display: flex;
  align-items: center;
  gap: 6px;
}
.iov-pnum,
.iov-zoom {
  font-size: 12px;
  color: var(--zf-text-secondary);
  min-width: 40px;
  text-align: center;
}
.iov-override-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-2);
  padding: var(--zf-space-2) var(--zf-space-3);
  background: var(--zf-brand-subtle);
  border-bottom: 1px solid var(--zf-brand-border);
  flex-wrap: wrap;
}
.iov-kind-list {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.iov-kind-chip {
  border: 1px solid var(--zf-border);
  background: var(--zf-bg-surface);
  color: var(--zf-text-secondary);
  font-size: 12px;
  padding: 2px 8px;
  border-radius: var(--zf-radius-sm);
  cursor: pointer;
}
.iov-kind-chip.is-on {
  border-color: var(--zf-brand);
  background: var(--zf-brand);
  color: var(--zf-text-inverse);
}
.iov-kind-chip.is-done {
  background: var(--zf-success-bg, #e6f7f1);
  color: var(--zf-success);
  border-color: var(--zf-success);
}
.iov-override-acts {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
}
.iov-canvas {
  flex: 1;
  overflow: auto;
  padding: var(--zf-space-3);
  display: flex;
  justify-content: center;
  align-items: flex-start;
}
.iov-stage {
  position: relative;
  display: inline-block;
  transition: transform 0.12s;
}
.iov-img {
  max-width: 100%;
  display: block;
  border-radius: var(--zf-radius-sm);
  box-shadow: var(--zf-shadow-sm);
}
.iov-sibling {
  position: absolute;
  border: 1px dashed var(--zf-border-strong);
  background: transparent;
  padding: 0;
  cursor: pointer;
  border-radius: var(--zf-radius-xs);
}
.iov-sibling:hover {
  border-color: var(--zf-brand);
  background: rgba(47, 91, 234, 0.06);
}
.iov-sib-tag {
  position: absolute;
  top: 0;
  left: 0;
  font-size: 10px;
  color: var(--zf-text-tertiary);
  background: var(--zf-bg-surface);
  padding: 0 3px;
  border-radius: 0 0 var(--zf-radius-xs) 0;
}
.iov-bbox {
  position: absolute;
  border: 2px solid var(--zf-brand);
  background: rgba(47, 91, 234, 0.1);
  border-radius: var(--zf-radius-sm);
  pointer-events: none;
}
.iov-bbox-tag {
  position: absolute;
  top: -19px;
  left: 0;
  font-size: 11px;
  font-weight: 600;
  background: var(--zf-brand);
  color: var(--zf-text-inverse);
  padding: 1px 6px;
  border-radius: var(--zf-radius-xs);
}
.iov-figbox {
  position: absolute;
  border: 1.5px dashed var(--zf-warning);
  background: rgba(217, 130, 0, 0.08);
  border-radius: var(--zf-radius-xs);
  pointer-events: none;
}
.iov-figbox.is-opt {
  border-color: var(--zf-success);
  background: rgba(21, 153, 106, 0.08);
}
.iov-fig-tag {
  position: absolute;
  bottom: -17px;
  right: 0;
  font-size: 10px;
  font-weight: 600;
  background: var(--zf-accent-ink);
  color: var(--zf-text-inverse);
  padding: 1px 5px;
  border-radius: var(--zf-radius-xs);
}
.iov-empty {
  padding: 48px var(--zf-space-4);
  color: var(--zf-text-tertiary);
  font-size: 13px;
  text-align: center;
}
.iov-closeup {
  flex: 1;
  overflow: auto;
  padding: var(--zf-space-3);
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-3);
}
.iov-closeup-stage {
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  padding: var(--zf-space-2);
  display: flex;
  justify-content: center;
}
.iov-closeup-img {
  max-height: 360px;
  width: 100%;
}
.iov-closeup-acts {
  display: flex;
  justify-content: flex-end;
}
.iov-ai-cmp {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
}
.iov-cmp-row {
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  padding: var(--zf-space-2) var(--zf-space-3);
}
.iov-cmp-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 12px;
  color: var(--zf-text-secondary);
  margin-bottom: 4px;
}
.iov-cmp-val {
  font-size: 13px;
  color: var(--zf-text-primary);
  white-space: pre-wrap;
}
</style>
