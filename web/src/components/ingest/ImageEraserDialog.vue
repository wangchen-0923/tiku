<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { nextTick, ref, watch } from 'vue'

import * as I from '@/api/ingest'
import type { IngestItem } from '@/api/ingest'

const props = withDefaults(
  defineProps<{
    modelValue: boolean
    itemId?: number
    figureIndex?: number | null
    imageUrl: string
    canRevert?: boolean
    submitHandler?: (payload: {
      strokes: StrokeRec[]
      rects: RectRec[]
      auto_trim: boolean
    }) => Promise<unknown>
  }>(),
  { itemId: 0, figureIndex: null, canRevert: false, submitHandler: undefined },
)

const emit = defineEmits<{
  'update:modelValue': [v: boolean]
  applied: [item: IngestItem]
  done: [result: unknown]
}>()

type StrokeRec = { points: Array<[number, number]>; radius: number }
type RectRec = [number, number, number, number]

const toolMode = ref<'brush' | 'rect'>('brush')
const brushPx = ref(16)
const autoTrim = ref(false)
const saving = ref(false)
const canvasRef = ref<HTMLCanvasElement | null>(null)

const strokes = ref<StrokeRec[]>([])
const rects = ref<RectRec[]>([])
const historyOrder = ref<Array<'brush' | 'rect'>>([])

let baseImg: HTMLImageElement | null = null
let activeStroke: StrokeRec | null = null
let rectStart: [number, number] | null = null
let rectCurr: [number, number] | null = null

function resetLocal() {
  strokes.value = []
  rects.value = []
  historyOrder.value = []
  activeStroke = null
  rectStart = null
  rectCurr = null
}

function redraw() {
  const cvs = canvasRef.value
  if (!cvs || !baseImg) return
  const ctx = cvs.getContext('2d')
  if (!ctx) return

  const w = cvs.width
  const h = cvs.height
  ctx.clearRect(0, 0, w, h)
  ctx.drawImage(baseImg, 0, 0, w, h)

  const shortSide = Math.min(w, h)
  ctx.fillStyle = getComputedStyle(cvs).getPropertyValue('--zf-bg-surface').trim() || 'white'
  ctx.strokeStyle = ctx.fillStyle
  ctx.lineCap = 'round'
  ctx.lineJoin = 'round'

  const allStrokes = activeStroke ? [...strokes.value, activeStroke] : strokes.value
  for (const st of allStrokes) {
    const r = Math.max(2, st.radius * shortSide)
    ctx.lineWidth = r * 2
    if (st.points.length === 1) {
      ctx.beginPath()
      ctx.arc(st.points[0][0] * w, st.points[0][1] * h, r, 0, Math.PI * 2)
      ctx.fill()
    } else if (st.points.length > 1) {
      ctx.beginPath()
      ctx.moveTo(st.points[0][0] * w, st.points[0][1] * h)
      for (let i = 1; i < st.points.length; i++) {
        ctx.lineTo(st.points[i][0] * w, st.points[i][1] * h)
      }
      ctx.stroke()
    }
  }

  for (const r of rects.value) {
    ctx.fillRect(r[0] * w, r[1] * h, (r[2] - r[0]) * w, (r[3] - r[1]) * h)
  }

  if (rectStart && rectCurr) {
    const x0 = Math.min(rectStart[0], rectCurr[0]) * w
    const y0 = Math.min(rectStart[1], rectCurr[1]) * h
    const rw = Math.abs(rectCurr[0] - rectStart[0]) * w
    const rh = Math.abs(rectCurr[1] - rectStart[1]) * h
    ctx.save()
    ctx.strokeStyle = getComputedStyle(cvs).getPropertyValue('--zf-danger').trim() || 'red'
    ctx.lineWidth = 1.5
    ctx.setLineDash([4, 3])
    ctx.strokeRect(x0, y0, rw, rh)
    ctx.restore()
  }
}

function loadImageToCanvas() {
  if (!props.imageUrl) return
  const img = new Image()
  img.onload = () => {
    baseImg = img
    const maxW = 660
    const maxH = 400
    const scale = Math.min(1, maxW / img.naturalWidth, maxH / img.naturalHeight)
    const cvs = canvasRef.value
    if (!cvs) return
    cvs.width = Math.max(80, Math.round(img.naturalWidth * scale))
    cvs.height = Math.max(60, Math.round(img.naturalHeight * scale))
    redraw()
  }
  img.src = props.imageUrl
}

watch(
  () => [props.modelValue, props.imageUrl] as const,
  ([open]) => {
    if (open) {
      resetLocal()
      void nextTick(loadImageToCanvas)
    }
  },
)

function normPt(ev: PointerEvent): [number, number] {
  const cvs = canvasRef.value!
  const rect = cvs.getBoundingClientRect()
  const nx = Math.max(0, Math.min(1, (ev.clientX - rect.left) / rect.width))
  const ny = Math.max(0, Math.min(1, (ev.clientY - rect.top) / rect.height))
  return [nx, ny]
}

function onPointerDown(ev: PointerEvent) {
  const cvs = canvasRef.value
  if (!cvs) return
  cvs.setPointerCapture(ev.pointerId)
  const pt = normPt(ev)
  if (toolMode.value === 'brush') {
    const shortSide = Math.min(cvs.width, cvs.height) || 1
    activeStroke = { points: [pt], radius: brushPx.value / shortSide }
  } else {
    rectStart = pt
    rectCurr = pt
  }
  redraw()
}

function onPointerMove(ev: PointerEvent) {
  if (toolMode.value === 'brush' && activeStroke) {
    activeStroke.points.push(normPt(ev))
    redraw()
  } else if (toolMode.value === 'rect' && rectStart) {
    rectCurr = normPt(ev)
    redraw()
  }
}

function onPointerUp() {
  if (toolMode.value === 'brush' && activeStroke) {
    strokes.value.push(activeStroke)
    historyOrder.value.push('brush')
    activeStroke = null
    redraw()
  } else if (toolMode.value === 'rect' && rectStart && rectCurr) {
    const x0 = Math.min(rectStart[0], rectCurr[0])
    const y0 = Math.min(rectStart[1], rectCurr[1])
    const x1 = Math.max(rectStart[0], rectCurr[0])
    const y1 = Math.max(rectStart[1], rectCurr[1])
    if (x1 - x0 > 0.01 && y1 - y0 > 0.01) {
      rects.value.push([x0, y0, x1, y1])
      historyOrder.value.push('rect')
    }
    rectStart = null
    rectCurr = null
    redraw()
  }
}

function undoStep() {
  const last = historyOrder.value.pop()
  if (last === 'brush') strokes.value.pop()
  else if (last === 'rect') rects.value.pop()
  redraw()
}

function clearAll() {
  resetLocal()
  redraw()
}

async function saveErased() {
  if (!props.submitHandler && props.figureIndex === null) return
  if (!strokes.value.length && !rects.value.length) {
    ElMessage.warning('请先涂抹或框选要擦除的区域')
    return
  }
  saving.value = true
  try {
    if (props.submitHandler) {
      const result = await props.submitHandler({
        strokes: strokes.value,
        rects: rects.value,
        auto_trim: autoTrim.value,
      })
      emit('done', result)
    } else {
      const res = await I.eraseFigureRegions(props.itemId, props.figureIndex!, {
        strokes: strokes.value,
        rects: rects.value,
        auto_trim: autoTrim.value,
      })
      emit('applied', res.item)
    }
    ElMessage.success('已保存净化图')
    emit('update:modelValue', false)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '擦除保存失败')
  } finally {
    saving.value = false
  }
}

async function revertOriginal() {
  if (props.figureIndex === null) return
  saving.value = true
  try {
    const res = await I.eraseFigureRegions(props.itemId, props.figureIndex, { revert: true })
    emit('applied', res.item)
    ElMessage.success('已恢复上一版配图')
    emit('update:modelValue', false)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '恢复失败')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    title="魔术橡皮擦"
    width="760px"
    destroy-on-close
    @update:model-value="emit('update:modelValue', $event)"
  >
    <div class="ier-toolbar">
      <div class="ier-left">
        <button
          type="button"
          class="ier-btn"
          :class="{ 'is-on': toolMode === 'brush' }"
          @click="toolMode = 'brush'"
        >
          画笔涂抹
        </button>
        <button
          type="button"
          class="ier-btn"
          :class="{ 'is-on': toolMode === 'rect' }"
          @click="toolMode = 'rect'"
        >
          框选擦白
        </button>

        <div v-if="toolMode === 'brush'" class="ier-slider">
          <span>笔刷</span>
          <el-slider v-model="brushPx" :min="6" :max="44" size="small" style="width: 110px" />
        </div>

        <el-checkbox v-model="autoTrim" size="small">自动裁去白边</el-checkbox>
      </div>

      <div class="ier-right">
        <el-button size="small" :disabled="!historyOrder.length" @click="undoStep">撤销</el-button>
        <el-button size="small" :disabled="!historyOrder.length" @click="clearAll">清空</el-button>
        <el-button v-if="canRevert" size="small" type="warning" plain :loading="saving" @click="revertOriginal">
          恢复原图
        </el-button>
      </div>
    </div>

    <div class="ier-canvas-outer">
      <canvas
        ref="canvasRef"
        class="ier-canvas"
        @pointerdown="onPointerDown"
        @pointermove="onPointerMove"
        @pointerup="onPointerUp"
      />
    </div>

    <template #footer>
      <el-button @click="emit('update:modelValue', false)">取消</el-button>
      <el-button type="primary" :loading="saving" @click="saveErased">保存净化图</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.ier-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}
.ier-left,
.ier-right,
.ier-slider {
  display: flex;
  align-items: center;
  gap: 8px;
}
.ier-slider {
  font-size: 12px;
  color: var(--zf-text-secondary);
}
.ier-btn {
  border: 1px solid var(--zf-border);
  background: var(--zf-bg-surface);
  color: var(--zf-text-secondary);
  font-size: 12px;
  padding: 5px 12px;
  border-radius: var(--zf-radius-sm);
  cursor: pointer;
}
.ier-btn.is-on {
  background: var(--zf-brand-subtle);
  border-color: var(--zf-brand);
  color: var(--zf-brand);
  font-weight: 600;
}
.ier-canvas-outer {
  background: var(--zf-bg-subtle);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  padding: 16px;
  display: flex;
  justify-content: center;
  max-height: 460px;
  overflow: auto;
}
.ier-canvas {
  display: block;
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  cursor: crosshair;
  touch-action: none;
}
</style>
