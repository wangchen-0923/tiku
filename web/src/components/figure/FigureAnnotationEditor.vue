<script setup lang="ts">
/**
 * 图库 · 标注方案编辑器（在底图上放标注点）。
 *
 * ★★ 坐标**必须归一化到 0~1**，这是整套设计的前提：
 *   同一张底图要能用在不同版式（试卷 A4、屏幕预览、导出 PDF）里。
 *   存像素坐标的话，换一个渲染宽度，所有标注点就整体偏出去 ——
 *   而且**看起来只是「位置有点怪」**，不会报错，最难发现。
 *   所以这里统一用 `offset / rect.width`，后端 `clean()` 也会拒像素值。
 *
 * ★★ 一次标注 = **一种问法**。同一张图可以存多套（「指出螺纹要素」
 *   「标出基准面」），各自点数不同。所以方案名是必填的，同名视为更新。
 *
 * ★ 为什么支持拖动而不是「删掉重点」：技术图的标注点要落在图线上，
 *   手点一次基本都对不准。没有拖动的话老师要反复删/点十几次才能落准。
 */
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

import * as F from '@/api/figure'
import type { FigureAnnotation } from '@/api/figure'
import { ApiError } from '@/api/http'
import FigureImage from '@/components/FigureImage.vue'

interface Pt {
  label: string
  x: number
  y: number
}

const props = defineProps<{
  modelValue: boolean
  figureId: number
  assetId: number
  width: number | null
  height: number | null
  /** 传进来表示编辑已有方案，否则新建 */
  annotation?: FigureAnnotation | null
}>()
const emit = defineEmits<{
  'update:modelValue': [v: boolean]
  saved: []
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

const name = ref('')
const points = ref<Pt[]>([])
const saving = ref(false)
const error = ref('')

const canvas = ref<HTMLElement | null>(null)
/** 正在拖动的点下标；-1 表示没有 */
const dragging = ref(-1)

watch(
  () => props.modelValue,
  (open) => {
    if (!open) return
    error.value = ''
    const a = props.annotation
    name.value = a?.name ?? ''
    points.value = (a?.points ?? []).map((p) => ({
      label: String(p.label ?? ''),
      x: Number(p.x),
      y: Number(p.y),
    }))
  },
  { immediate: true },
)

function errMsg(e: unknown): string {
  if (e instanceof ApiError) return e.message
  return e instanceof Error ? e.message : '请求失败'
}

/** 视口坐标 → 归一化坐标（并夹到 0~1，避免拖出边界后存负数） */
function toNorm(clientX: number, clientY: number): { x: number; y: number } {
  const el = canvas.value
  if (!el) return { x: 0, y: 0 }
  const r = el.getBoundingClientRect()
  const clamp = (v: number) => Math.min(1, Math.max(0, v))
  return {
    x: Number(clamp((clientX - r.left) / r.width).toFixed(4)),
    y: Number(clamp((clientY - r.top) / r.height).toFixed(4)),
  }
}

function addPoint(ev: MouseEvent): void {
  // ★ 点到已有的点上时不要新增（拖动由 pointerdown 处理）
  if ((ev.target as HTMLElement).classList.contains('ae__dot')) return
  const { x, y } = toNorm(ev.clientX, ev.clientY)
  points.value.push({ label: `标注${points.value.length + 1}`, x, y })
}

function startDrag(idx: number, ev: PointerEvent): void {
  ev.stopPropagation()
  dragging.value = idx
  ;(ev.target as HTMLElement).setPointerCapture?.(ev.pointerId)
}

function onMove(ev: PointerEvent): void {
  if (dragging.value < 0) return
  const { x, y } = toNorm(ev.clientX, ev.clientY)
  const p = points.value[dragging.value]
  if (p) {
    p.x = x
    p.y = y
  }
}

function endDrag(): void {
  dragging.value = -1
}

function removePoint(idx: number): void {
  points.value.splice(idx, 1)
}

async function save(): Promise<void> {
  if (!name.value.trim()) {
    ElMessage.warning('给这套标注起个名字（同一张图可能有多套问法）')
    return
  }
  if (!points.value.length) {
    ElMessage.warning('还没有标注点：在图上点一下就能加')
    return
  }
  if (points.value.some((p) => !p.label.trim())) {
    ElMessage.warning('每个标注点都要写名称')
    return
  }
  saving.value = true
  error.value = ''
  try {
    await F.upsertAnnotation(props.figureId, {
      name: name.value.trim(),
      points: points.value.map((p) => ({
        label: p.label.trim(),
        x: p.x,
        y: p.y,
      })),
    })
    ElMessage.success('标注已保存')
    emit('saved')
    visible.value = false
  } catch (e) {
    error.value = errMsg(e)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <el-dialog
    v-model="visible"
    :title="annotation ? '编辑标注' : '新建标注'"
    width="640px"
    destroy-on-close
  >
    <div class="ae">
      <el-alert
        v-if="error"
        type="error"
        :closable="false"
        show-icon
        :title="error"
      />

      <div class="ae__row">
        <span class="ae__label">方案名</span>
        <el-input
          v-model="name"
          maxlength="100"
          placeholder="这套标注问的是什么，如：指出螺纹要素"
        />
      </div>

      <p class="ae__tip">
        在图上点一下添加标注点，按住可拖动微调。
      </p>

      <div
        ref="canvas"
        class="ae__canvas"
        @click="addPoint"
        @pointermove="onMove"
        @pointerup="endDrag"
        @pointerleave="endDrag"
      >
        <FigureImage
          :asset-id="assetId"
          :width="width"
          :height="height"
          fit="contain"
        />
        <span
          v-for="(p, i) in points"
          :key="i"
          class="ae__dot"
          :class="{ 'is-drag': dragging === i }"
          :style="{ left: `${p.x * 100}%`, top: `${p.y * 100}%` }"
          :title="p.label"
          @pointerdown="startDrag(i, $event)"
        >
          {{ i + 1 }}
        </span>
      </div>

      <div v-if="points.length" class="ae__list">
        <div v-for="(p, i) in points" :key="i" class="ae__item">
          <span class="ae__no">{{ i + 1 }}</span>
          <el-input v-model="p.label" maxlength="50" placeholder="这个点是什么" />
          <span class="ae__pos zf-num">
            {{ p.x.toFixed(3) }}, {{ p.y.toFixed(3) }}
          </span>
          <el-button text type="danger" @click="removePoint(i)">删除</el-button>
        </div>
      </div>

      <p v-else class="ae__tip">还没有标注点。</p>
    </div>

    <template #footer>
      <el-button @click="visible = false">取消</el-button>
      <el-button type="primary" :loading="saving" @click="save">保存</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.ae {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-3);
}

.ae__row {
  display: flex;
  gap: var(--zf-space-2);
  align-items: center;
}

.ae__label {
  flex: none;
  font-size: 13px;
  color: var(--zf-text-secondary);
}

.ae__tip {
  margin: 0;
  font-size: 12px;
  color: var(--zf-text-tertiary);
}

.ae__canvas {
  position: relative;
  overflow: hidden;
  cursor: crosshair;
  background: var(--zf-bg-subtle);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  user-select: none;
}

.ae__dot {
  position: absolute;
  display: flex;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  margin: -10px 0 0 -10px;
  font-size: 11px;
  font-weight: 600;
  color: var(--zf-text-inverse);
  cursor: grab;
  background: var(--zf-brand);
  border: 2px solid var(--zf-bg-surface);
  border-radius: 50%;
  box-shadow: var(--zf-shadow-sm);
}

.ae__dot.is-drag {
  cursor: grabbing;
  background: var(--zf-brand-active);
}

.ae__list {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-1);
  max-height: 200px;
  overflow-y: auto;
}

.ae__item {
  display: flex;
  gap: var(--zf-space-2);
  align-items: center;
}

.ae__no {
  flex: none;
  width: 18px;
  font-size: 12px;
  color: var(--zf-text-tertiary);
  text-align: right;
}

.ae__pos {
  flex: none;
  width: 96px;
  font-size: 11px;
  color: var(--zf-text-tertiary);
}
</style>
