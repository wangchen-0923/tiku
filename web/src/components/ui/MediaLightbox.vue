<script setup lang="ts">
/**
 * 机械制图 / 手写扫描答卷专用看图器（MediaLightbox）。
 *
 * 支持滚轮缩放（50%–400%）、鼠标拖拽平移、90° 旋转、
 * 淡痕高对比度增强（方便查看铅笔扫描图）、键盘 Esc 关闭。
 */
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'

const props = withDefaults(
  defineProps<{
    modelValue: boolean
    src: string
    title?: string
  }>(),
  { title: '' },
)

const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
}>()

const scale = ref(1)
const rotate = ref(0)
const highContrast = ref(false)
const tx = ref(0)
const ty = ref(0)
const dragging = ref(false)
let sx = 0
let sy = 0

function reset() {
  scale.value = 1
  rotate.value = 0
  highContrast.value = false
  tx.value = 0
  ty.value = 0
}

watch(
  () => props.modelValue,
  (open) => {
    if (open) reset()
  },
)

function zoom(delta: number) {
  scale.value = Math.min(4, Math.max(0.5, Number((scale.value + delta).toFixed(2))))
}

function onWheel(e: WheelEvent) {
  e.preventDefault()
  zoom(e.deltaY < 0 ? 0.2 : -0.2)
}

function onDown(e: MouseEvent) {
  dragging.value = true
  sx = e.clientX - tx.value
  sy = e.clientY - ty.value
}

function onMove(e: MouseEvent) {
  if (!dragging.value) return
  tx.value = e.clientX - sx
  ty.value = e.clientY - sy
}

function onUp() {
  dragging.value = false
}

function close() {
  emit('update:modelValue', false)
}

function onKey(e: KeyboardEvent) {
  if (!props.modelValue) return
  if (e.key === 'Escape') close()
  else if (e.key === '+' || e.key === '=') zoom(0.25)
  else if (e.key === '-') zoom(-0.25)
  else if (e.key.toLowerCase() === 'r') rotate.value = (rotate.value + 90) % 360
}

onMounted(() => {
  window.addEventListener('keydown', onKey)
  window.addEventListener('mousemove', onMove)
  window.addEventListener('mouseup', onUp)
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKey)
  window.removeEventListener('mousemove', onMove)
  window.removeEventListener('mouseup', onUp)
})
</script>

<template>
  <Teleport to="body">
    <div
      v-if="modelValue"
      class="mlb"
      role="dialog"
      aria-modal="true"
      aria-label="图片查看"
      @click.self="close"
      @wheel="onWheel"
    >
      <header class="mlb__bar">
        <span class="mlb__title">{{ title || '图片预览' }}</span>
        <div class="mlb__tools">
          <button type="button" class="mlb__btn" @click="zoom(-0.25)">−</button>
          <span class="mlb__pct zf-num">{{ Math.round(scale * 100) }}%</span>
          <button type="button" class="mlb__btn" @click="zoom(0.25)">+</button>
          <button type="button" class="mlb__btn" @click="rotate = (rotate + 90) % 360">旋转</button>
          <button
            type="button"
            class="mlb__btn"
            :class="{ 'is-on': highContrast }"
            @click="highContrast = !highContrast"
          >
            对比增强
          </button>
          <button type="button" class="mlb__btn" @click="reset">复位</button>
          <button type="button" class="mlb__btn mlb__btn--close" @click="close">关闭</button>
        </div>
      </header>

      <div class="mlb__stage" :class="{ 'is-dragging': dragging }" @mousedown.prevent="onDown">
        <img
          v-if="src"
          :src="src"
          alt=""
          class="mlb__img"
          :class="{ 'is-hc': highContrast }"
          :style="{
            transform: `translate(${tx}px, ${ty}px) scale(${scale}) rotate(${rotate}deg)`,
          }"
          draggable="false"
        />
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.mlb {
  position: fixed;
  inset: 0;
  z-index: var(--zf-z-dialog);
  display: flex;
  flex-direction: column;
  background: rgba(16, 20, 28, 0.86);
  backdrop-filter: blur(4px);
}

.mlb__bar {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-3);
  height: 48px;
  padding: 0 var(--zf-space-5);
  background: rgba(24, 28, 36, 0.92);
  border-bottom: 1px solid rgba(255, 255, 255, 0.12);
  color: var(--zf-text-inverse);
}

.mlb__title {
  font-size: var(--zf-text-sm);
  font-weight: var(--zf-weight-medium);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.mlb__tools {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
}

.mlb__pct {
  min-width: 44px;
  text-align: center;
  font-size: var(--zf-text-xs);
  color: rgba(255, 255, 255, 0.82);
}

.mlb__btn {
  height: 28px;
  padding: 0 var(--zf-space-3);
  border: 1px solid rgba(255, 255, 255, 0.2);
  border-radius: var(--zf-radius-sm);
  background: transparent;
  color: var(--zf-text-inverse);
  font: inherit;
  font-size: var(--zf-text-xs);
  cursor: pointer;
}

.mlb__btn:hover {
  background: rgba(255, 255, 255, 0.12);
}

.mlb__btn.is-on {
  background: var(--zf-brand);
  border-color: var(--zf-brand);
}

.mlb__btn--close {
  margin-left: var(--zf-space-2);
}

.mlb__stage {
  flex: 1;
  min-height: 0;
  display: grid;
  place-items: center;
  overflow: hidden;
  cursor: grab;
}

.mlb__stage.is-dragging {
  cursor: grabbing;
}

.mlb__img {
  max-width: 90vw;
  max-height: calc(100vh - 88px);
  object-fit: contain;
  background: var(--zf-bg-surface);
  border-radius: var(--zf-radius-sm);
  transition: filter var(--zf-duration-fast) var(--zf-ease-fast);
}

.mlb__img.is-hc {
  filter: contrast(1.45) brightness(1.04);
}
</style>
