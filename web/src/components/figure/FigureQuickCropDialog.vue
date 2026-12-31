<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, ref, watch } from 'vue'

import * as Q from '@/api/questionbank'

const props = defineProps<{
  modelValue: boolean
  assetId: number | null
  imageUrl: string
}>()

const emit = defineEmits<{
  'update:modelValue': [v: boolean]
  applied: [result: { asset_id: number; url: string; width: number; height: number }]
}>()

type NormBox = [number, number, number, number]

const stageRef = ref<HTMLElement | null>(null)
const box = ref<NormBox>([0.08, 0.08, 0.92, 0.92])
const saving = ref(false)

watch(
  () => props.modelValue,
  (open) => {
    if (open) {
      box.value = [0.08, 0.08, 0.92, 0.92]
    }
  },
)

const boxStyle = computed(() => {
  const [x1, y1, x2, y2] = box.value
  return {
    left: `${x1 * 100}%`,
    top: `${y1 * 100}%`,
    width: `${(x2 - x1) * 100}%`,
    height: `${(y2 - y1) * 100}%`,
  }
})

let dragMode: 'new' | 'move' | 'resize' | null = null
let startPt: [number, number] = [0, 0]
let origBox: NormBox = [0, 0, 1, 1]

function normPt(ev: PointerEvent): [number, number] {
  const el = stageRef.value!
  const r = el.getBoundingClientRect()
  return [
    Math.max(0, Math.min(1, (ev.clientX - r.left) / r.width)),
    Math.max(0, Math.min(1, (ev.clientY - r.top) / r.height)),
  ]
}

function onStageDown(ev: PointerEvent) {
  if (!stageRef.value) return
  ev.preventDefault()
  dragMode = 'new'
  startPt = normPt(ev)
  box.value = [startPt[0], startPt[1], Math.min(1, startPt[0] + 0.02), Math.min(1, startPt[1] + 0.02)]
  window.addEventListener('pointermove', onMove)
  window.addEventListener('pointerup', onUp)
}

function onBoxDown(mode: 'move' | 'resize', ev: PointerEvent) {
  ev.stopPropagation()
  ev.preventDefault()
  dragMode = mode
  startPt = normPt(ev)
  origBox = [...box.value] as NormBox
  window.addEventListener('pointermove', onMove)
  window.addEventListener('pointerup', onUp)
}

function onMove(ev: PointerEvent) {
  if (!dragMode || !stageRef.value) return
  const pt = normPt(ev)
  if (dragMode === 'new') {
    const x1 = Math.min(startPt[0], pt[0])
    const y1 = Math.min(startPt[1], pt[1])
    const x2 = Math.max(startPt[0], pt[0])
    const y2 = Math.max(startPt[1], pt[1])
    box.value = [x1, y1, Math.max(x1 + 0.02, x2), Math.max(y1 + 0.02, y2)]
  } else if (dragMode === 'move') {
    const dx = pt[0] - startPt[0]
    const dy = pt[1] - startPt[1]
    const bw = origBox[2] - origBox[0]
    const bh = origBox[3] - origBox[1]
    const x1 = Math.max(0, Math.min(1 - bw, origBox[0] + dx))
    const y1 = Math.max(0, Math.min(1 - bh, origBox[1] + dy))
    box.value = [x1, y1, x1 + bw, y1 + bh]
  } else {
    const x2 = Math.max(origBox[0] + 0.03, Math.min(1, pt[0]))
    const y2 = Math.max(origBox[1] + 0.03, Math.min(1, pt[1]))
    box.value = [origBox[0], origBox[1], x2, y2]
  }
}

function onUp() {
  dragMode = null
  window.removeEventListener('pointermove', onMove)
  window.removeEventListener('pointerup', onUp)
}

async function handleCrop() {
  if (!props.assetId) return
  saving.value = true
  try {
    const res = await Q.cropFigure({
      asset_id: props.assetId,
      box: box.value,
      normalized: true,
    })
    ElMessage.success('裁剪已保存')
    emit('applied', res)
    emit('update:modelValue', false)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '裁剪失败')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    title="裁剪图片"
    width="720px"
    destroy-on-close
    @update:model-value="emit('update:modelValue', $event)"
  >
    <div class="fqc-wrap">
      <div ref="stageRef" class="fqc-stage" @pointerdown="onStageDown">
        <img :src="imageUrl" class="fqc-img" draggable="false" />
        <div class="fqc-box" :style="boxStyle" @pointerdown="onBoxDown('move', $event)">
          <span class="fqc-handle" @pointerdown="onBoxDown('resize', $event)" />
        </div>
      </div>
    </div>

    <template #footer>
      <el-button @click="box = [0, 0, 1, 1]">全选</el-button>
      <el-button @click="emit('update:modelValue', false)">取消</el-button>
      <el-button type="primary" :loading="saving" @click="handleCrop">确认裁剪</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.fqc-wrap {
  display: flex;
  justify-content: center;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 12px;
}
.fqc-stage {
  position: relative;
  display: inline-block;
  user-select: none;
  cursor: crosshair;
}
.fqc-img {
  display: block;
  max-width: 100%;
  max-height: 440px;
  object-fit: contain;
}
.fqc-box {
  position: absolute;
  border: 2px solid #2563eb;
  background: rgba(37, 99, 235, 0.12);
  cursor: move;
  box-sizing: border-box;
}
.fqc-handle {
  position: absolute;
  right: -5px;
  bottom: -5px;
  width: 11px;
  height: 11px;
  background: #2563eb;
  border: 1.5px solid #fff;
  border-radius: 2px;
  cursor: nwse-resize;
}
</style>
