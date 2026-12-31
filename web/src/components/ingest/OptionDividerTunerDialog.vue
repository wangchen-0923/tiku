<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, ref, watch } from 'vue'

import * as I from '@/api/ingest'
import type { IngestItem } from '@/api/ingest'

const props = withDefaults(
  defineProps<{
    modelValue: boolean
    itemId?: number
    sourceIndex?: number | null
    sourceUrl: string
    initialLayout?: '1x4' | '2x2'
    submitHandler?: (payload: {
      layout: '1x4' | '2x2'
      x_splits: number[]
      y_split: number | null
      strip_labels: boolean
    }) => Promise<unknown>
  }>(),
  { itemId: 0, sourceIndex: null, initialLayout: '1x4', submitHandler: undefined },
)

const emit = defineEmits<{
  'update:modelValue': [v: boolean]
  applied: [item: IngestItem]
  done: [result: unknown]
}>()

const layout = ref<'1x4' | '2x2'>('1x4')
const xSplits = ref<number[]>([0.25, 0.5, 0.75])
const ySplit = ref<number>(0.5)
const stripLabels = ref(true)
const saving = ref(false)
const stageRef = ref<HTMLElement | null>(null)
const dragTarget = ref<{ type: 'x'; idx: number } | { type: 'y' } | null>(null)

function resetSplits(mode: '1x4' | '2x2' = layout.value) {
  layout.value = mode
  if (mode === '1x4') {
    xSplits.value = [0.25, 0.5, 0.75]
  } else {
    xSplits.value = [0.5]
    ySplit.value = 0.5
  }
}

watch(
  () => [props.modelValue, props.initialLayout] as const,
  ([open, init]) => {
    if (open) resetSplits(init || '1x4')
  },
)

const quadrantBadges = computed(() => {
  if (layout.value === '1x4') {
    const xs = [0, ...xSplits.value, 1]
    return ['A', 'B', 'C', 'D'].map((lbl, i) => ({
      label: lbl,
      left: `${xs[i] * 100}%`,
      top: '0%',
      width: `${(xs[i + 1] - xs[i]) * 100}%`,
      height: '100%',
    }))
  }
  const vx = xSplits.value[0] ?? 0.5
  const hy = ySplit.value
  return [
    { label: 'A', left: '0%', top: '0%', width: `${vx * 100}%`, height: `${hy * 100}%` },
    { label: 'B', left: `${vx * 100}%`, top: '0%', width: `${(1 - vx) * 100}%`, height: `${hy * 100}%` },
    { label: 'C', left: '0%', top: `${hy * 100}%`, width: `${vx * 100}%`, height: `${(1 - hy) * 100}%` },
    { label: 'D', left: `${vx * 100}%`, top: `${hy * 100}%`, width: `${(1 - vx) * 100}%`, height: `${(1 - hy) * 100}%` },
  ]
})

function startDrag(target: { type: 'x'; idx: number } | { type: 'y' }, ev: PointerEvent) {
  ev.preventDefault()
  dragTarget.value = target
  window.addEventListener('pointermove', onPointerMove)
  window.addEventListener('pointerup', onPointerUp)
}

function onPointerMove(ev: PointerEvent) {
  if (!dragTarget.value || !stageRef.value) return
  const rect = stageRef.value.getBoundingClientRect()
  if (rect.width <= 0 || rect.height <= 0) return

  if (dragTarget.value.type === 'x') {
    const idx = dragTarget.value.idx
    const nx = (ev.clientX - rect.left) / rect.width
    const minX = idx === 0 ? 0.06 : xSplits.value[idx - 1] + 0.06
    const maxX = idx === xSplits.value.length - 1 ? 0.94 : xSplits.value[idx + 1] - 0.06
    const next = [...xSplits.value]
    next[idx] = Math.max(minX, Math.min(maxX, nx))
    xSplits.value = next
  } else {
    const ny = (ev.clientY - rect.top) / rect.height
    ySplit.value = Math.max(0.08, Math.min(0.92, ny))
  }
}

function onPointerUp() {
  dragTarget.value = null
  window.removeEventListener('pointermove', onPointerMove)
  window.removeEventListener('pointerup', onPointerUp)
}

async function applySplit() {
  if (!props.submitHandler && props.sourceIndex === null) return
  saving.value = true
  try {
    const body = {
      layout: layout.value,
      x_splits: xSplits.value,
      y_split: layout.value === '2x2' ? ySplit.value : null,
      strip_labels: stripLabels.value,
    }
    if (props.submitHandler) {
      const result = await props.submitHandler(body)
      emit('done', result)
    } else {
      const res = await I.splitFigureByDividers(props.itemId, {
        source_index: props.sourceIndex!,
        ...body,
        attach: true,
      })
      if (res.item) emit('applied', res.item)
    }
    ElMessage.success('选项图已按分割线切分')
    emit('update:modelValue', false)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '切分失败')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    title="选项分割线微调"
    width="760px"
    destroy-on-close
    @update:model-value="emit('update:modelValue', $event)"
  >
    <div class="odt-toolbar">
      <div class="odt-modes">
        <button
          type="button"
          class="odt-mode-btn"
          :class="{ 'is-on': layout === '1x4' }"
          @click="resetSplits('1x4')"
        >
          1×4 横排
        </button>
        <button
          type="button"
          class="odt-mode-btn"
          :class="{ 'is-on': layout === '2x2' }"
          @click="resetSplits('2x2')"
        >
          2×2 网格
        </button>
        <el-button size="small" @click="resetSplits(layout)">重置均分</el-button>
      </div>

      <el-checkbox v-model="stripLabels" size="small">自动清理底部字母</el-checkbox>
    </div>

    <div class="odt-canvas-outer">
      <div ref="stageRef" class="odt-stage">
        <img v-if="sourceUrl" :src="sourceUrl" class="odt-img" draggable="false" />

        <div
          v-for="q in quadrantBadges"
          :key="q.label"
          class="odt-quad"
          :style="{ left: q.left, top: q.top, width: q.width, height: q.height }"
        >
          <span class="odt-badge">{{ q.label }}</span>
        </div>

        <div
          v-for="(vx, i) in xSplits"
          :key="`vx-${i}`"
          class="odt-line-v"
          :style="{ left: `${vx * 100}%` }"
          @pointerdown="startDrag({ type: 'x', idx: i }, $event)"
        >
          <span class="odt-handle">⋮</span>
        </div>

        <div
          v-if="layout === '2x2'"
          class="odt-line-h"
          :style="{ top: `${ySplit * 100}%` }"
          @pointerdown="startDrag({ type: 'y' }, $event)"
        >
          <span class="odt-handle">⋯</span>
        </div>
      </div>
    </div>

    <template #footer>
      <el-button @click="emit('update:modelValue', false)">取消</el-button>
      <el-button type="primary" :loading="saving" @click="applySplit">应用切分</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.odt-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
}
.odt-modes {
  display: flex;
  align-items: center;
  gap: 6px;
}
.odt-mode-btn {
  border: 1px solid var(--zf-border);
  background: var(--zf-bg-surface);
  color: var(--zf-text-secondary);
  font-size: 12px;
  padding: 5px 12px;
  border-radius: var(--zf-radius-sm);
  cursor: pointer;
}
.odt-mode-btn.is-on {
  background: var(--zf-brand-subtle);
  border-color: var(--zf-brand);
  color: var(--zf-brand);
  font-weight: 600;
}
.odt-canvas-outer {
  background: var(--zf-bg-subtle);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  padding: 16px;
  display: flex;
  justify-content: center;
  max-height: 480px;
  overflow: auto;
}
.odt-stage {
  position: relative;
  display: inline-block;
  user-select: none;
  background: var(--zf-bg-surface);
}
.odt-img {
  display: block;
  max-width: 680px;
  max-height: 420px;
  object-fit: contain;
}
.odt-quad {
  position: absolute;
  pointer-events: none;
  box-sizing: border-box;
  border: 1px solid var(--zf-border);
}
.odt-badge {
  display: inline-block;
  margin: 4px;
  padding: 1px 6px;
  font-size: 12px;
  font-weight: 700;
  border-radius: var(--zf-radius-sm);
  background: var(--zf-brand-subtle);
  color: var(--zf-brand);
}
.odt-line-v {
  position: absolute;
  top: 0;
  bottom: 0;
  width: 14px;
  margin-left: -7px;
  cursor: ew-resize;
  display: flex;
  align-items: center;
  justify-content: center;
}
.odt-line-v::before {
  content: '';
  position: absolute;
  top: 0;
  bottom: 0;
  left: 50%;
  border-left: 2px dashed var(--zf-danger);
}
.odt-line-h {
  position: absolute;
  left: 0;
  right: 0;
  height: 14px;
  margin-top: -7px;
  cursor: ns-resize;
  display: flex;
  align-items: center;
  justify-content: center;
}
.odt-line-h::before {
  content: '';
  position: absolute;
  left: 0;
  right: 0;
  top: 50%;
  border-top: 2px dashed var(--zf-danger);
}
.odt-handle {
  position: relative;
  z-index: 1;
  background: var(--zf-danger);
  color: var(--zf-text-inverse);
  font-size: 11px;
  line-height: 14px;
  padding: 1px 4px;
  border-radius: var(--zf-radius-sm);
}
</style>
