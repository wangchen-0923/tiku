<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, nextTick, ref, watch } from 'vue'

import * as Q from '@/api/questionbank'
import type { SmartSplitApplyResult, SmartSplitPreviewResult } from '@/api/questionbank'

const props = withDefaults(
  defineProps<{
    modelValue: boolean
    assetId: number | null
    imageUrl: string
    questionId?: number | null
    sourceImageId?: number | null
    expectedOptions?: string[]
  }>(),
  {
    questionId: null,
    sourceImageId: null,
    expectedOptions: () => ['A', 'B', 'C', 'D'],
  },
)

const emit = defineEmits<{
  'update:modelValue': [v: boolean]
  applied: [result: SmartSplitApplyResult]
}>()

type BoxTuple = [number, number, number, number]

const loading = ref(false)
const saving = ref(false)
const imgWidth = ref(0)
const imgHeight = ref(0)
const detector = ref('')
const warnings = ref<string[]>([])
const stripLabels = ref(true)
const clearPlaceholderOptions = ref(true)

const stemBox = ref<BoxTuple | null>(null)
const optionBoxes = ref<Record<string, BoxTuple>>({})
const activeKey = ref<string>('STEM')
const previewUrls = ref<Record<string, string>>({})

const stageRef = ref<HTMLElement | null>(null)
const imgRef = ref<HTMLImageElement | null>(null)

const boxColors: Record<string, string> = {
  STEM: '#16a34a',
  A: '#2563eb',
  B: '#d97706',
  C: '#9333ea',
  D: '#dc2626',
  E: '#0891b2',
  F: '#4f46e5',
}

const allKeys = computed(() => {
  const keys: string[] = []
  if (stemBox.value) keys.push('STEM')
  for (const lbl of props.expectedOptions) {
    if (optionBoxes.value[lbl]) keys.push(lbl)
  }
  return keys
})

function boxStyle(key: string) {
  const box = key === 'STEM' ? stemBox.value : optionBoxes.value[key]
  if (!box || !imgWidth.value || !imgHeight.value) return {}
  const [x1, y1, x2, y2] = box
  const color = boxColors[key] || '#2563eb'
  return {
    left: `${(x1 / imgWidth.value) * 100}%`,
    top: `${(y1 / imgHeight.value) * 100}%`,
    width: `${((x2 - x1) / imgWidth.value) * 100}%`,
    height: `${((y2 - y1) / imgHeight.value) * 100}%`,
    borderColor: color,
    '--box-color': color,
  }
}

function rebuildPreviews() {
  const img = imgRef.value
  if (!img || !img.complete || !img.naturalWidth) return
  const out: Record<string, string> = {}
  const renderOne = (key: string, box: BoxTuple | null | undefined) => {
    if (!box) return
    const [x1, y1, x2, y2] = box
    const sw = Math.max(2, Math.round(x2 - x1))
    const sh = Math.max(2, Math.round(y2 - y1))
    const cvs = document.createElement('canvas')
    cvs.width = sw
    cvs.height = sh
    const ctx = cvs.getContext('2d')
    if (!ctx) return
    ctx.drawImage(img, x1, y1, sw, sh, 0, 0, sw, sh)
    out[key] = cvs.toDataURL('image/png')
  }
  renderOne('STEM', stemBox.value)
  for (const lbl of props.expectedOptions) {
    renderOne(lbl, optionBoxes.value[lbl])
  }
  previewUrls.value = out
}

async function runPreview() {
  if (!props.assetId) return
  loading.value = true
  warnings.value = []
  try {
    const res: SmartSplitPreviewResult = await Q.previewSmartSplitFigure({
      asset_id: props.assetId,
      question_id: props.questionId,
      expected_options: props.expectedOptions,
      strip_labels: stripLabels.value,
    })
    imgWidth.value = res.width
    imgHeight.value = res.height
    detector.value = res.detector
    warnings.value = res.warnings || []
    stemBox.value = res.stem_box ? ([...res.stem_box] as BoxTuple) : null
    const nextOpts: Record<string, BoxTuple> = {}
    for (const [k, v] of Object.entries(res.option_boxes || {})) {
      if (Array.isArray(v) && v.length === 4) {
        nextOpts[k] = [v[0], v[1], v[2], v[3]]
      }
    }
    optionBoxes.value = nextOpts
    activeKey.value = stemBox.value ? 'STEM' : props.expectedOptions[0] || 'A'
    await nextTick()
    rebuildPreviews()
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '智能识别失败')
  } finally {
    loading.value = false
  }
}

watch(
  () => [props.modelValue, props.assetId] as const,
  ([open, aid]) => {
    if (open && aid) {
      void runPreview()
    }
  },
)

function applyPreset(preset: 'stem_left_2x2' | 'only_1x4' | 'only_2x2') {
  const w = imgWidth.value || imgRef.value?.naturalWidth || 800
  const h = imgHeight.value || imgRef.value?.naturalHeight || 400
  imgWidth.value = w
  imgHeight.value = h
  const opts = props.expectedOptions
  if (preset === 'stem_left_2x2') {
    const sx = Math.round(w * 0.42)
    stemBox.value = [0, 0, sx, h]
    const mx = Math.round(sx + (w - sx) / 2)
    const my = Math.round(h / 2)
    const boxes: BoxTuple[] = [
      [sx, 0, mx, my],
      [mx, 0, w, my],
      [sx, my, mx, h],
      [mx, my, w, h],
    ]
    const next: Record<string, BoxTuple> = {}
    opts.forEach((lbl, idx) => {
      if (boxes[idx]) next[lbl] = boxes[idx]
    })
    optionBoxes.value = next
  } else if (preset === 'only_1x4') {
    stemBox.value = null
    const step = w / Math.max(1, opts.length)
    const next: Record<string, BoxTuple> = {}
    opts.forEach((lbl, idx) => {
      next[lbl] = [Math.round(idx * step), 0, Math.round((idx + 1) * step), h]
    })
    optionBoxes.value = next
  } else {
    stemBox.value = null
    const mx = Math.round(w / 2)
    const my = Math.round(h / 2)
    const boxes: BoxTuple[] = [
      [0, 0, mx, my],
      [mx, 0, w, my],
      [0, my, mx, h],
      [mx, my, w, h],
    ]
    const next: Record<string, BoxTuple> = {}
    opts.forEach((lbl, idx) => {
      if (boxes[idx]) next[lbl] = boxes[idx]
    })
    optionBoxes.value = next
  }
  rebuildPreviews()
}

function toggleStemBox() {
  if (stemBox.value) {
    stemBox.value = null
    if (activeKey.value === 'STEM') activeKey.value = props.expectedOptions[0] || 'A'
  } else {
    const w = imgWidth.value || 400
    const h = imgHeight.value || 300
    stemBox.value = [0, 0, Math.round(w * 0.4), h]
    activeKey.value = 'STEM'
  }
  rebuildPreviews()
}

type DragState = {
  key: string
  mode: 'move' | 'resize'
  startX: number
  startY: number
  orig: BoxTuple
}
let dragState: DragState | null = null

function startDrag(key: string, mode: 'move' | 'resize', ev: PointerEvent) {
  ev.stopPropagation()
  ev.preventDefault()
  activeKey.value = key
  const box = key === 'STEM' ? stemBox.value : optionBoxes.value[key]
  if (!box) return
  dragState = {
    key,
    mode,
    startX: ev.clientX,
    startY: ev.clientY,
    orig: [...box] as BoxTuple,
  }
  window.addEventListener('pointermove', onPointerMove)
  window.addEventListener('pointerup', onPointerUp)
}

function onPointerMove(ev: PointerEvent) {
  if (!dragState || !stageRef.value || !imgWidth.value || !imgHeight.value) return
  const rect = stageRef.value.getBoundingClientRect()
  const dx = ((ev.clientX - dragState.startX) / rect.width) * imgWidth.value
  const dy = ((ev.clientY - dragState.startY) / rect.height) * imgHeight.value
  const [ox1, oy1, ox2, oy2] = dragState.orig
  const w = imgWidth.value
  const h = imgHeight.value
  let next: BoxTuple
  if (dragState.mode === 'move') {
    const bw = ox2 - ox1
    const bh = oy2 - oy1
    const x1 = Math.max(0, Math.min(w - bw, Math.round(ox1 + dx)))
    const y1 = Math.max(0, Math.min(h - bh, Math.round(oy1 + dy)))
    next = [x1, y1, x1 + bw, y1 + bh]
  } else {
    const x2 = Math.max(ox1 + 16, Math.min(w, Math.round(ox2 + dx)))
    const y2 = Math.max(oy1 + 16, Math.min(h, Math.round(oy2 + dy)))
    next = [ox1, oy1, x2, y2]
  }
  if (dragState.key === 'STEM') {
    stemBox.value = next
  } else {
    optionBoxes.value = { ...optionBoxes.value, [dragState.key]: next }
  }
  rebuildPreviews()
}

function onPointerUp() {
  dragState = null
  window.removeEventListener('pointermove', onPointerMove)
  window.removeEventListener('pointerup', onPointerUp)
}

async function handleApply() {
  if (!props.assetId) return
  saving.value = true
  try {
    const res = await Q.applySmartSplitFigure({
      source_asset_id: props.assetId,
      stem_box: stemBox.value,
      option_boxes: optionBoxes.value,
      strip_labels: stripLabels.value,
      question_id: props.questionId ?? undefined,
      source_image_id: props.sourceImageId ?? undefined,
      clear_placeholder_options: clearPlaceholderOptions.value,
    })
    ElMessage.success('拆图已应用')
    emit('applied', res)
    emit('update:modelValue', false)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '应用拆图失败')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    title="智能拆图"
    width="980px"
    destroy-on-close
    @update:model-value="emit('update:modelValue', $event)"
  >
    <div class="sfs-toolbar">
      <div class="sfs-presets">
        <el-button size="small" @click="applyPreset('stem_left_2x2')">左题 + 右2×2</el-button>
        <el-button size="small" @click="applyPreset('only_1x4')">纯 1×4</el-button>
        <el-button size="small" @click="applyPreset('only_2x2')">纯 2×2</el-button>
        <el-button size="small" @click="toggleStemBox">
          {{ stemBox ? '移除题干框' : '+ 题干框' }}
        </el-button>
        <el-button size="small" :loading="loading" @click="runPreview">AI 重新识别</el-button>
      </div>
      <div class="sfs-opts">
        <el-checkbox v-model="stripLabels" size="small">去选项字母</el-checkbox>
        <el-checkbox v-if="questionId" v-model="clearPlaceholderOptions" size="small">
          清空占位文字
        </el-checkbox>
      </div>
    </div>

    <div v-if="warnings.length" class="sfs-warn">
      {{ warnings.join('；') }}
    </div>

    <div v-loading="loading" class="sfs-body">
      <div class="sfs-stage-wrap">
        <div ref="stageRef" class="sfs-stage">
          <img
            ref="imgRef"
            :src="imageUrl"
            class="sfs-img"
            draggable="false"
            @load="rebuildPreviews"
          />
          <div
            v-for="k in allKeys"
            :key="k"
            class="sfs-box"
            :class="{ 'is-active': activeKey === k }"
            :style="boxStyle(k)"
            @pointerdown="startDrag(k, 'move', $event)"
          >
            <span class="sfs-tag">{{ k === 'STEM' ? '题干图' : k }}</span>
            <span class="sfs-handle" @pointerdown="startDrag(k, 'resize', $event)" />
          </div>
        </div>
      </div>

      <div class="sfs-preview-col">
        <div v-for="k in allKeys" :key="k" class="sfs-preview-card" @click="activeKey = k">
          <div class="sfs-preview-head">
            <span class="sfs-dot" :style="{ background: boxColors[k] || '#2563eb' }" />
            <span>{{ k === 'STEM' ? '题干主图' : `选项 ${k}` }}</span>
          </div>
          <img v-if="previewUrls[k]" :src="previewUrls[k]" class="sfs-preview-img" />
        </div>
      </div>
    </div>

    <template #footer>
      <el-button @click="emit('update:modelValue', false)">取消</el-button>
      <el-button type="primary" :loading="saving" @click="handleApply">应用拆图</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.sfs-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 10px;
}
.sfs-presets,
.sfs-opts {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}
.sfs-warn {
  margin-bottom: 10px;
  padding: 6px 10px;
  border-radius: 6px;
  background: #fef3c7;
  color: #92400e;
  font-size: 12px;
}
.sfs-body {
  display: grid;
  grid-template-columns: 1fr 240px;
  gap: 14px;
  min-height: 360px;
  align-items: start;
}
.sfs-stage-wrap {
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 10px;
  display: flex;
  justify-content: center;
}
.sfs-stage {
  position: relative;
  display: inline-block;
  user-select: none;
  max-width: 100%;
}
.sfs-img {
  display: block;
  max-width: 100%;
  max-height: 460px;
  object-fit: contain;
}
.sfs-box {
  position: absolute;
  border: 2px solid var(--box-color);
  background: color-mix(in srgb, var(--box-color) 10%, transparent);
  cursor: move;
  box-sizing: border-box;
}
.sfs-box.is-active {
  border-width: 2.5px;
  box-shadow: 0 0 0 1px #fff inset;
}
.sfs-tag {
  position: absolute;
  left: -1px;
  top: -1px;
  background: var(--box-color);
  color: #fff;
  font-size: 11px;
  font-weight: 600;
  line-height: 16px;
  padding: 0 5px;
  border-bottom-right-radius: 4px;
}
.sfs-handle {
  position: absolute;
  right: -5px;
  bottom: -5px;
  width: 11px;
  height: 11px;
  background: var(--box-color);
  border: 1.5px solid #fff;
  border-radius: 2px;
  cursor: nwse-resize;
}
.sfs-preview-col {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 480px;
  overflow-y: auto;
}
.sfs-preview-card {
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  padding: 6px;
  background: #fff;
  cursor: pointer;
}
.sfs-preview-head {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  font-weight: 600;
  color: #334155;
  margin-bottom: 4px;
}
.sfs-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
}
.sfs-preview-img {
  display: block;
  max-width: 100%;
  max-height: 92px;
  object-fit: contain;
  margin: 0 auto;
}
</style>
