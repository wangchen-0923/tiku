<script setup lang="ts">
/**
 * 浮动的公式工具条（2026-11-10 · 需求 3）。
 *
 * ══════════════════════════════════════════════════════════
 *  为什么要从「粘性顶栏」改成「跟随式浮层」
 * ══════════════════════════════════════════════════════════
 *
 * 原做法是 `.imp__mathbar { position: sticky; top: 0 }`，放在主列最上面。
 * sticky 元素**自己占位**，滚动时却钉在滚动区顶部 —— 于是在编辑区滚动
 * 时，题干/选项/解析会从它**下面穿过去**，被它压住。真实使用里症状是：
 * 「打开 Σ 公式后，上面飘着一条，正编辑的输入框被挡住一截」。
 *
 * 本组件的判据只有一条：**任何时刻都不压住正在编辑的那个输入框及其实时预览区**。
 * 做法是按当前聚焦的 `<textarea>` 外层 `.zf-minput` 容器的 `getBoundingClientRect()` 定位：
 *
 *   · 优先贴在它的**上方**（上方放得下就上方）；
 *   · 上方放不下 → 贴到它的**下方**；
 *   · 横向与输入框**右对齐**，再夹进视口。
 *
 * 为什么不是「固定在右下角」：固定角是离输入框最近的一次妥协，但老师
 * 在长表单里滚到解析框时，固定角会离开输入区一屏远，等于又回到了
 * 「看得见、够不着」。跟随位置才是「方便操作」。
 *
 * ★ 不碰 `utils/mathInsert` 的注册表：按钮全部 `mousedown.prevent`，
 *   点按钮时文本框**不失焦**，所以 `document.activeElement` 一直是那个
 *   输入框 —— 定位与插入读的是同一个事实，不会出现「显示在 A 框旁边、
 *   实际插进 B 框」。
 * ★ 输入框失焦（点到别处）**不隐藏、不挪走**：注册表本来就不清目标，
 *   工具条也应该留在原地，否则手一抖点歪就整条消失，公式还没插完。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'

import MathToolbar from '@/components/MathToolbar.vue'
import { getActiveMathTarget, insertMath, useHasMathTarget } from '@/utils/mathInsert'

const MECH_SYMBOLS = ['Φ', 'R', '°', '±', '∠', '⊥', '∥', '△', 'Ra', 'μm', '≥', '≤']
const QUICK_TEMPLATES = [
  { label: '公差 ±', snippet: '^{+§}_{}' },
  { label: '分数 a/b', snippet: '\\frac{§}{}' },
  { label: '根号 √', snippet: '\\sqrt{§}' },
  { label: '上标 x²', snippet: '^{§}' },
  { label: '下标 x₁', snippet: '_{§}' },
]
const hasTarget = useHasMathTarget()

const emit = defineEmits<{ (e: 'close'): void }>()

const padRef = ref<HTMLElement | null>(null)
const padW = ref(520)
const padH = ref(120)

/** 上一次贴靠的整块输入容器矩形（含预览区）：失焦后仍按它定位 */
let lastRect: DOMRect | null = null
let activeAnchor: HTMLElement | null = null
let anchorRo: ResizeObserver | null = null

function resolveAnchor(field: HTMLTextAreaElement): HTMLElement {
  return (field.closest('.zf-minput') as HTMLElement) || field
}

function observeAnchor(el: HTMLElement | null): void {
  if (el === activeAnchor) return
  anchorRo?.disconnect()
  anchorRo = null
  activeAnchor = el
  if (el) {
    anchorRo = new ResizeObserver(() => place())
    anchorRo.observe(el)
  }
}

const pos = ref<{ top: number; left: number; above: boolean }>({
  top: 64, left: 24, above: true,
})

/** 当前工具条会作用到哪个字段（注册表里的 `label`，没有就说实话） */
const targetLabel = computed<string>(
  () => getActiveMathTarget()?.label || '未选中输入框',
)

/**
 * 找「正在编辑的输入框」。
 *
 * ★ 只认 `<textarea>`：分页里的公式框全是 `MathInput` → `el-input` →
 *   textarea。`<input>` 不是公式目标（题库里标题类字段没有公式），
 *   认进来会让工具条贴到搜索框、筛选框上。
 */
function activeField(): HTMLTextAreaElement | null {
  const el = document.activeElement
  if (el instanceof HTMLTextAreaElement && !el.disabled && !el.readOnly) {
    return el
  }
  return null
}

/** 重新算位置。**唯一**的定位实现：mount / 聚焦 / 滚动 / 改尺寸都走它。 */
function place(): void {
  const field = activeField()
  if (field) {
    const anchor = resolveAnchor(field)
    observeAnchor(anchor)
    lastRect = anchor.getBoundingClientRect()
  } else if (activeAnchor && activeAnchor.isConnected) {
    lastRect = activeAnchor.getBoundingClientRect()
  }
  const rect = lastRect
  const vw = window.innerWidth
  const vh = window.innerHeight

  if (!rect) {
    // 还没聚焦过任何输入框：贴右上角，不挡左侧列表
    pos.value = { top: 64, left: Math.max(8, vw - padW.value - 24), above: true }
    return
  }

  const gap = 8
  const left = Math.min(
    Math.max(8, rect.right - padW.value),
    Math.max(8, vw - padW.value - 8),
  )
  // 顶栏（页面头）大约 56px，贴在它上面会被裁掉，所以顶到 56 就换边
  const above = rect.top - padH.value - gap
  if (above >= 56) {
    pos.value = { top: above, left, above: true }
    return
  }
  const below = rect.bottom + gap
  pos.value = {
    top: Math.max(56, Math.min(below, Math.max(56, vh - padH.value - 8))),
    left,
    above: false,
  }
}

const style = computed(() => ({
  top: `${Math.round(pos.value.top)}px`,
  left: `${Math.round(pos.value.left)}px`,
  width: `${padW.value}px`,
}))

/* ── 尺寸测量 + 事件绑定 ───────────────────────────────────── */

let ro: ResizeObserver | null = null
let raf = 0

function onScroll(): void {
  // 滚动是高频事件：一帧算一次就够，逐次算会让滚动发涩
  if (raf) return
  raf = window.requestAnimationFrame(() => {
    raf = 0
    place()
  })
}

function onFocusIn(): void {
  // 等一帧：Element Plus 的 `el-input` 聚焦后会重算 autosize 高度，
  // 立刻量到的是「加高之前」的矩形，贴上去会有半行偏差
  void nextTick(place)
}

onMounted(() => {
  void nextTick(() => {
    const el = padRef.value
    if (el) {
      padW.value = el.offsetWidth || padW.value
      padH.value = el.offsetHeight || padH.value
      ro = new ResizeObserver(() => {
        const e = padRef.value
        if (!e) return
        padH.value = e.offsetHeight || padH.value
        place()
      })
      ro.observe(el)
    }
    place()
  })
  // ★ `capture: true`：滚动发生在 `.imp__detail-scroll` 这类内部容器里，
  //   冒泡到 window 的 scroll 不会有（scroll 不冒泡），用捕获才收得到。
  window.addEventListener('scroll', onScroll, true)
  window.addEventListener('resize', onScroll)
  document.addEventListener('focusin', onFocusIn)
})

onBeforeUnmount(() => {
  window.removeEventListener('scroll', onScroll, true)
  window.removeEventListener('resize', onScroll)
  document.removeEventListener('focusin', onFocusIn)
  if (raf) window.cancelAnimationFrame(raf)
  ro?.disconnect()
  ro = null
  anchorRo?.disconnect()
  anchorRo = null
  activeAnchor = null
})
</script>

<template>
  <!-- ★ 同时挂 `imp__mathbar`：那是 2026-11-09 起的「页内唯一公式工具条」
       选择器，验收探针（`probe_import_51.mjs` / `probe_import_subq_ai.mjs`）
       按它数「工具条在不在」。改成浮层只是换定位方式，不是换成另一个东西。 -->
  <div ref="padRef" class="zf-mathpad imp__mathbar" :style="style"
    role="region" aria-label="公式工具条">
    <div class="zf-mathpad__head">
      <span class="zf-mathpad__dot" aria-hidden="true" />
      <span class="zf-mathpad__where">插入到：{{ targetLabel }}</span>
      <span class="zf-mathpad__grow" />
      <button type="button" class="zf-mathpad__x" title="关闭公式工具条"
        @click="emit('close')">×</button>
    </div>
    <div class="zf-mathpad__quick">
      <button
        v-for="t in QUICK_TEMPLATES"
        :key="t.label"
        type="button"
        class="zf-mathpad__tpl"
        :disabled="!hasTarget"
        @mousedown.prevent
        @click="insertMath(t.snippet, 'inline')"
      >
        {{ t.label }}
      </button>
      <span class="zf-mathpad__sep" />
      <button
        v-for="sym in MECH_SYMBOLS"
        :key="sym"
        type="button"
        class="zf-mathpad__sym"
        :disabled="!hasTarget"
        @mousedown.prevent
        @click="insertMath(sym)"
      >
        {{ sym }}
      </button>
    </div>
    <MathToolbar compact />
  </div>
</template>

<style scoped>
.zf-mathpad {
  position: fixed;
  /* 层级走令牌：浮在页内粘性条之上、对话框之下 */
  z-index: var(--zf-z-overlay);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-surface);
  box-shadow: var(--zf-shadow-md);
  overflow: hidden;
}
.zf-mathpad__head {
  display: flex;
  align-items: center;
  gap: var(--zf-space-1);
  height: 26px;
  padding: 0 var(--zf-space-2) 0 var(--zf-space-3);
  border-bottom: 1px solid var(--zf-border);
  background: var(--zf-bg-subtle);
}
.zf-mathpad__dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--zf-brand);
}
.zf-mathpad__where {
  font-size: 12px;
  color: var(--zf-text-secondary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.zf-mathpad__grow { flex: 1; }
.zf-mathpad__x {
  border: 0;
  background: transparent;
  padding: 0 4px;
  font-size: 15px;
  line-height: 1;
  color: var(--zf-text-secondary);
  cursor: pointer;
}
.zf-mathpad__x:hover { color: var(--zf-text-primary); }
.zf-mathpad__quick {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
  padding: 6px var(--zf-space-2);
  border-bottom: 1px solid var(--zf-border-subtle);
  background: var(--zf-bg-surface);
}
.zf-mathpad__tpl,
.zf-mathpad__sym {
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-xs);
  background: var(--zf-bg-subtle);
  color: var(--zf-text-primary);
  font-size: 12px;
  padding: 2px 6px;
  cursor: pointer;
}
.zf-mathpad__tpl:hover:not(:disabled),
.zf-mathpad__sym:hover:not(:disabled) {
  border-color: var(--zf-brand-border);
  color: var(--zf-brand);
  background: var(--zf-brand-subtle);
}
.zf-mathpad__tpl:disabled,
.zf-mathpad__sym:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.zf-mathpad__sep {
  width: 1px;
  height: 14px;
  background: var(--zf-border);
  margin: 0 2px;
}
</style>
