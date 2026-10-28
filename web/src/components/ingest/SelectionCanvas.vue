<script setup lang="ts">
/**
 * 框选画布（P0-5）—— 左半屏的「取景器」。
 *
 * ★★ 这个组件只做三件事：显示页图、拖出一个框、把框换算成**页图 px** 抛出去。
 *   识别、吸附、判重全在后端 —— 组件里再算一遍就会有两套判据。
 *
 * ★★ 坐标只有一个口径：**页图 px（200dpi）**。鼠标坐标是 CSS px，
 *   所以要除以 `scale = 显示宽 / 图宽`。这个除法**只在本文件出现**，
 *   别处再乘除一次的结果是「框总是偏一点」，而它不会报错。
 *
 * ★ 已画的框与正在拖的框都用**百分比**定位（`bbox / 图宽 * 100%`）：
 *   百分比随容器自适应，不用监听 resize，也就不会出现
 *   「窗口一变宽，框就和字错位」这种只在某些屏幕上复现的问题。
 */
import { computed, onBeforeUnmount, ref } from 'vue'

export interface CanvasBox {
  /** 页图 px 的 `[x0, y0, x1, y1]` */
  rect: number[]
  /** 显示用的短标签（如题号、字段名） */
  label?: string
  /** `done` 已录好 / `draft` 刚识别 / `figure` 配图框 */
  tone?: 'done' | 'draft' | 'figure'
}

const props = withDefaults(defineProps<{
  /** 页图 object URL（调用方负责 revoke） */
  src: string
  /** 图自然宽（页图 px） */
  width: number
  /** 图自然高（页图 px） */
  height: number
  boxes?: CanvasBox[]
  /** 识别中 / 上传中 —— 期间不许再拖 */
  busy?: boolean
}>(), {
  boxes: () => [],
  busy: false,
})

const emit = defineEmits<{
  (e: 'select', rect: number[]): void
}>()

const imgRef = ref<HTMLImageElement | null>(null)
const draft = ref<{ x0: number; y0: number; x1: number; y1: number } | null>(null)
const dragging = ref(false)

/** 拖出小于这个尺寸（图 px）就当作误触，不提交 */
const MIN_EDGE_PX = 8

/** 图自然尺寸缺失时用 1 兜底，避免除零得到 Infinity 的框 */
const safeW = computed(() => (props.width > 0 ? props.width : 1))
const safeH = computed(() => (props.height > 0 ? props.height : 1))

/** 显示宽 / 图宽。每次取实时值，不缓存 —— 窗口缩放后缓存值就是错的 */
function toImagePoint(ev: PointerEvent): { x: number; y: number } {
  const el = imgRef.value
  if (!el) return { x: 0, y: 0 }
  const r = el.getBoundingClientRect()
  const scale = r.width > 0 ? r.width / safeW.value : 1
  return {
    x: (ev.clientX - r.left) / scale,
    y: (ev.clientY - r.top) / scale,
  }
}

function clampPoint(p: { x: number; y: number }): { x: number; y: number } {
  return {
    x: Math.min(Math.max(p.x, 0), safeW.value),
    y: Math.min(Math.max(p.y, 0), safeH.value),
  }
}

function onPointerDown(ev: PointerEvent): void {
  if (props.busy) return
  // 只接左键：右键留给「取消当前框」
  if (ev.button !== 0) return
  const p = clampPoint(toImagePoint(ev))
  draft.value = { x0: p.x, y0: p.y, x1: p.x, y1: p.y }
  dragging.value = true
  ;(ev.target as Element).setPointerCapture?.(ev.pointerId)
  ev.preventDefault()
}

function onPointerMove(ev: PointerEvent): void {
  if (!dragging.value || !draft.value) return
  const p = clampPoint(toImagePoint(ev))
  draft.value = { ...draft.value, x1: p.x, y1: p.y }
}

function onPointerUp(ev: PointerEvent): void {
  if (!dragging.value || !draft.value) return
  dragging.value = false
  const d = draft.value
  draft.value = null
  ;(ev.target as Element).releasePointerCapture?.(ev.pointerId)

  const rect = normalize(d)
  if (rect[2] - rect[0] < MIN_EDGE_PX || rect[3] - rect[1] < MIN_EDGE_PX) {
    // 误触（点一下就抬手）：不提交，也不报错 —— 报错反而像操作失败
    return
  }
  emit('select', rect)
}

function onPointerCancel(): void {
  dragging.value = false
  draft.value = null
}

/** 左上/右下归一化：从右下往左上拖也要得到正矩形 */
function normalize(d: { x0: number; y0: number; x1: number; y1: number }): number[] {
  return [
    Math.min(d.x0, d.x1), Math.min(d.y0, d.y1),
    Math.max(d.x0, d.x1), Math.max(d.y0, d.y1),
  ].map((v) => Math.round(v * 100) / 100)
}

/** 百分比定位（相对图宽/图高） */
function boxStyle(rect: number[]): Record<string, string> {
  const [x0, y0, x1, y1] = rect
  return {
    left: `${(x0 / safeW.value) * 100}%`,
    top: `${(y0 / safeH.value) * 100}%`,
    width: `${((x1 - x0) / safeW.value) * 100}%`,
    height: `${((y1 - y0) / safeH.value) * 100}%`,
  }
}

const draftStyle = computed(() => {
  const d = draft.value
  if (!d) return null
  return boxStyle(normalize(d))
})

/** ★ 撤销栈在页面里（要能撤「字段被覆盖」而不只是撤框），
 *  这里只负责把「正在拖的框」清掉。 */
function cancelDraft(): void {
  dragging.value = false
  draft.value = null
}

defineExpose({ cancelDraft })

onBeforeUnmount(() => {
  draft.value = null
})
</script>

<template>
  <div class="zf-canvas" :class="{ 'is-busy': busy }">
    <img
      ref="imgRef"
      class="zf-canvas__img"
      :src="src"
      :alt="`页图 ${width}×${height}`"
      draggable="false"
      @pointerdown="onPointerDown"
      @pointermove="onPointerMove"
      @pointerup="onPointerUp"
      @pointercancel="onPointerCancel"
    />

    <!-- 已确认的框 -->
    <div
      v-for="(b, i) in boxes"
      :key="`b${i}`"
      class="zf-canvas__box"
      :class="`is-${b.tone || 'draft'}`"
      :style="boxStyle(b.rect)"
    >
      <span v-if="b.label" class="zf-canvas__tag">{{ b.label }}</span>
    </div>

    <!-- 正在拖的框 -->
    <div v-if="draftStyle" class="zf-canvas__box is-dragging" :style="draftStyle" />

    <div v-if="busy" class="zf-canvas__veil">识别中…</div>
  </div>
</template>

<style scoped>
.zf-canvas {
  position: relative;
  /* ★ 容器不给图设固定尺寸：图是 width:100%，容器多宽图就多宽，
     框用百分比跟着走，窗口一变不用重算。 */
  display: block;
  user-select: none;
  -webkit-user-select: none;
  background: #f5f6f8;
  border-radius: 6px;
  overflow: hidden;
  line-height: 0;
}

.zf-canvas__img {
  width: 100%;
  height: auto;
  display: block;
  cursor: crosshair;
  touch-action: none; /* 触屏/触控板不许把拖框当成滚动 */
}

.zf-canvas.is-busy .zf-canvas__img {
  cursor: progress;
}

.zf-canvas__box {
  position: absolute;
  border: 2px solid #2f6fed;
  background: rgba(47, 111, 237, 0.08);
  pointer-events: none; /* ★ 框不许吃掉鼠标事件，否则第二次框选拖不动 */
  box-sizing: border-box;
  border-radius: 2px;
}

.zf-canvas__box.is-draft {
  border-color: #2f6fed;
}

.zf-canvas__box.is-done {
  border-color: #1f9d55;
  background: rgba(31, 157, 85, 0.08);
}

.zf-canvas__box.is-figure {
  border-color: #b7791f;
  background: rgba(183, 121, 31, 0.08);
  border-style: dashed;
}

.zf-canvas__box.is-dragging {
  border-color: #2f6fed;
  border-style: dashed;
  background: rgba(47, 111, 237, 0.06);
}

.zf-canvas__tag {
  position: absolute;
  top: -20px;
  left: -2px;
  font-size: 11px;
  line-height: 18px;
  padding: 0 6px;
  border-radius: 3px;
  color: #fff;
  background: #1f9d55;
  white-space: nowrap;
}

.zf-canvas__box.is-figure .zf-canvas__tag {
  background: #b7791f;
}

.zf-canvas__veil {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 13px;
  color: #333;
  background: rgba(255, 255, 255, 0.55);
  backdrop-filter: blur(1px);
}
</style>
