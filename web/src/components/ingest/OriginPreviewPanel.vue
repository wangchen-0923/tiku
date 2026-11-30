<template>
  <div v-if="open" ref="rootRef" class="opv"
    :class="{ 'is-collapsed': collapsed }" :style="panelStyle"
    role="region" :aria-label="`第 ${item.seq} 题原题预览`">
    <!-- 标题条：整条可拖，点一下（没拖动）= 折叠/展开 -->
    <div class="opv__bar"
      @pointerdown="onBarDown" @pointermove="onBarMove"
      @pointerup="onBarUp" @pointercancel="onBarUp">
      <span class="opv__chev" aria-hidden="true">{{ collapsed ? '▸' : '▾' }}</span>
      <span class="opv__title">原题预览 · 第 {{ item.seq }} 题</span>
      <!-- 角标放标题条，不压在图上：压上去会盖住选项那一行文字 -->
      <span v-if="cropUrl && !collapsed" class="opv__cap">
        第 {{ item.page }} 页 · 原题区域{{ clamped ? '（已按页图边界裁）' : '' }}
      </span>
      <span class="opv__grow" />
      <el-button text size="small" class="opv__x" title="关闭"
        @click.stop="close">×</el-button>
    </div>

    <div v-if="!collapsed" class="opv__body">
      <!-- 原题区域：canvas 裁好后这里只挂一个 <el-image>，折叠时不裁不重绘 -->
      <div class="opv__stage">
        <!-- 点图放大：默认按整题区域缩到浮窗宽（完整但不一定够大），
             看不清时点一下就是全屏查看器（可缩放、可拖动）——
             全站图片都用这一个出口，不自建放大层。 -->
        <el-image v-if="cropUrl" :src="cropUrl"
          :preview-src-list="[cropUrl]"
          preview-teleported hide-on-click-modal
          fit="contain" class="opv__img" />
        <div v-else class="opv__empty">
          {{ stageText }}
          <el-button v-if="imgError" size="small" text type="primary"
            :disabled="loading" @click="loadCrop()">重试</el-button>
        </div>
      </div>
      <div class="opv__actions">
        <!-- 「增强识别」= 把框内**原图**交给多模态模型，让它看图重写公式，
             不是把 OCR 行表再润色一遍。按钮文案必须说清这一点：
             老师以为是「再 OCR 一次」时，不会对公式变准有任何期待。
             ★ 识别区域 = **上面显示的整块**（题干 + 选项 + 图），与
               `shownRect` 同一个矩形；原图没裁好时按钮不可点（见该 ref）。 -->
        <el-tooltip placement="top"
          content="把上面显示的这一整块原图交给大模型看图识别（含选项、配图），公式按图像重写">
          <el-button size="small" :loading="aiBusy"
            :disabled="!canRunAi" @click="runAi">AI 增强识别</el-button>
        </el-tooltip>
        <span v-if="aiErr" class="opv__err">{{ aiErr }}</span>
        <span v-else-if="canPreview && !canRunAi" class="opv__note">
          原图裁好后才能识别
        </span>
      </div>

      <!-- 对比卡：当前 ↔ 新识别，逐项采纳（不写库，采纳走父级唯一写入口） -->
      <div v-if="aiRes" class="opv__cmp">
        <div class="opv__cmphead">
          <el-tag size="small" effect="plain"
            :type="aiRes.source === 'ai' ? 'primary' : 'info'">
            {{ aiRes.source === 'ai' ? 'AI 判定' : '按行切分' }}
          </el-tag>
          <el-tag v-if="aiChannel" size="small" effect="plain"
            :type="aiChannel.type">{{ aiChannel.text }}</el-tag>
          <span class="opv__cmptitle">当前 ↔ 新识别</span>
          <span class="opv__grow" />
          <el-button text size="small" @click="discardAi">取消</el-button>
        </div>

        <el-alert v-if="aiFailText" :title="aiFailText" type="warning"
          :closable="false" show-icon class="opv__warn" />
        <el-alert v-if="aiNoteText" :title="aiNoteText" type="info"
          :closable="false" show-icon class="opv__warn" />
        <el-alert v-for="w in aiWarnings" :key="w.code" :title="w.text"
          :type="w.tone === 'danger' ? 'error' : 'warning'"
          :closable="false" show-icon class="opv__warn" />

        <ul class="opv__rows">
          <li v-for="r in cmpRows" :key="r.key" class="opv__row">
            <div class="opv__rowhead">
              <span class="opv__rowlabel">{{ r.label }}</span>
              <el-tag size="small" effect="plain"
                :type="r.same ? 'info' : 'warning'">
                {{ r.same ? '相同' : '不同' }}
              </el-tag>
              <span class="opv__grow" />
              <el-button v-if="!r.same" size="small" text type="primary"
                :disabled="adopted.has(r.key)" @click="adoptField(r)">
                {{ adopted.has(r.key) ? '已采纳' : '采纳这一项' }}
              </el-button>
            </div>
            <div class="opv__compare">
              <div class="opv__col">
                <span class="opv__colh">当前</span>
                <div class="opv__text">
                  <span v-for="(s, i) in r.oldSegs" :key="i"
                    :class="{ 'is-del': s.k === 'del' }">{{ s.t }}</span>
                </div>
              </div>
              <div class="opv__col is-new">
                <span class="opv__colh">新识别</span>
                <div class="opv__text">
                  <span v-for="(s, i) in r.newSegs" :key="i"
                    :class="{ 'is-add': s.k === 'add' }">{{ s.t }}</span>
                </div>
              </div>
            </div>
          </li>
        </ul>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 原题预览浮窗（2026-11-09 · 5.2）。
 *
 * ★ 为什么不用 `el-dialog`：它的遮罩会把编辑区挡死，而本功能的全部意义
 *   就是「一边看原图一边改字」。`draggable` 也解决不了遮罩。所以自绘
 *   fixed 浮层：无遮罩、可拖。
 *
 * ★★ 2026-11-10：**取消「点浮窗外空白自动折叠」**。
 *   原做法是「点空白折叠、点控件不折叠」，但老师改字时总有些点击落在
 *   空白处（行尾、卡片间隙、侧栏留白），浮窗就自己收起来，对照被打断 ——
 *   而判断「刚才那下算不算空白」的责任其实没法交给用户。
 *   现在折叠**只有一个入口**：点标题条（没拖动时）。要收起就点它，
 *   不点就一直开着。想还原历史行为的话，先读这段再说。
 *
 * ★ 折叠 ≠ 关闭：折叠保留位置与对比卡（对照到一半的现场），
 *   × 才真关闭并复位。这条容易在重构时被「顺手统一」，别改。
 *
 * ★ 裁剪不做任何坐标换算：`item.bbox_px` 与页图同为 **200dpi 图 px**
 *   （后端 `_fig_bbox_px` / `ensure_page_asset` 同一口径），所以直接按
 *   图像自然尺寸裁。此处**不许**引入 px↔pt 或显示 px 的换算 ——
 *   多一处换算就多一个不报错的错位点。
 *
 * ★ AI 结果**不写库**：本组件只 emit，写由父级 `applyAdopt()` 走既有
 *   `PATCH /ingest/items/{id}/`。识别即写库会让「框错一次」直接变成
 *   「库里错一条」。
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import * as I from '@/api/ingest'
import { parseWarnings } from '@/constants/ingestWarnings'

const props = defineProps<{
  open: boolean
  item: I.IngestItem
  batchId: number
  /** 同批次题目，只用来把「首行」补成「整道题区域」（见 `extentOf`） */
  siblings?: I.IngestItem[]
  /**
   * 批次科目名，作为模型上下文（`{{course_name}}`）。
   *
   * ★ 与「重新切题」弹窗用**同一个来源**（父级按 `batch.course_ids` 取），
   *   两个入口的 prompt 输入必须是同一套 —— 一处传一处不传，模型看到的
   *   上下文就不同，效果差异会被误当成「这个按钮不好用」。
   */
  courseName?: string
}>()

const emit = defineEmits<{
  (e: 'update:open', v: boolean): void
  /** 老师采纳了一项。**未写库** —— 父级转成 patch 并保存 */
  (e: 'adopt', res: I.ResegmentAdopt): void
}>()

/** 浮窗宽度。560 是为了让常见题块的裁剪图接近原尺寸显示（不放大） */
const PANEL_W = 560
/** 页图缓存上限：一屏够用，又不至于把整份卷子的 PNG 全留在内存里 */
const PAGE_CACHE_MAX = 6

const rootRef = ref<HTMLElement | null>(null)
const pos = ref<{ x: number; y: number } | null>(null)
const collapsed = ref(false)

const cropUrl = ref('')
const clamped = ref(false)
const imgError = ref('')
const loading = ref(false)
let loadToken = 0

const aiBusy = ref(false)
const aiErr = ref('')
const aiRes = ref<I.ResegmentResult | null>(null)
const adopted = ref<Set<string>>(new Set())

/**
 * 面板里**正在显示的那一块**（页图 px，绝对对角坐标）。
 *
 * ★★ 它不是「显示用的临时量」，而是 AI 增强识别的输入 —— 两者必须是同一个
 *   矩形。改前这里传的是 `item.bbox_px`，那是这道题**首行**的 bbox
 *   （实测高 33px），而面板显示的是 `extentOf()` 扩出来的整块
 *   （选择题实测 1405×366）。同一道题，模型只收到一条 34px 高的横条：
 *   选项一个都看不见、题干在第二行就断掉，而界面上看着明明是整道题
 *   —— 这就是「原题预览里的增强识别不如重新切题里的 AI 辅助」的全部原因
 *   （重新切题那边是老师手画的整题框）。
 *
 * ★ 所以顺序是「先裁出来 → 记住这块 → AI 用这块」：没裁好就不许点，
 *   宁可不给按钮，也不发给模型一块和屏幕上不一样的东西。
 */
const shownRect = ref<[number, number, number, number] | null>(null)

const canPreview = computed<boolean>(() => {
  const b = props.item?.bbox_px
  return !!(props.item?.page && Array.isArray(b) && b.length === 4)
})

/** 能不能点「AI 增强识别」：既要有位置，也要已经算好那一块 */
const canRunAi = computed<boolean>(() => canPreview.value && !!shownRect.value)

const panelStyle = computed(() => ({
  left: `${pos.value?.x ?? 0}px`,
  top: `${pos.value?.y ?? 0}px`,
  width: `${PANEL_W}px`,
  // ★ 最大高度跟着 y 走：固定 `100vh - 120px` 时，浮窗拖到下半屏
  //   底部就会钻出视口，「AI 增强识别」和对比卡点不到（探针实测）。
  maxHeight: `calc(100vh - ${pos.value?.y ?? 0}px - 8px)`,
}))

const stageText = computed<string>(() => {
  if (!canPreview.value) {
    return '这一题没有原图位置（题组头或老批次），无法预览'
  }
  return imgError.value || '原图加载中…'
})

/* ── 页图缓存（按页，切题同一页共用一次拉取）──────────────────── */

const pageUrls = new Map<number, string>()
const pagePending = new Map<number, Promise<string>>()

async function pageUrl(no: number): Promise<string> {
  const hit = pageUrls.get(no)
  if (hit) {
    // LRU：命中就挪到队尾
    pageUrls.delete(no)
    pageUrls.set(no, hit)
    return hit
  }
  const pend = pagePending.get(no)
  if (pend) return pend

  const p = (async () => {
    const url = await I.fetchPageImage(props.batchId, no)
    pageUrls.set(no, url)
    while (pageUrls.size > PAGE_CACHE_MAX) {
      const oldest = pageUrls.keys().next().value as number | undefined
      if (oldest === undefined) break
      const dead = pageUrls.get(oldest)
      pageUrls.delete(oldest)
      if (dead) URL.revokeObjectURL(dead)
    }
    return url
  })()
  pagePending.set(no, p)
  try {
    return await p
  } finally {
    pagePending.delete(no)
  }
}

function revokeAllPages(): void {
  for (const u of pageUrls.values()) URL.revokeObjectURL(u)
  pageUrls.clear()
  pagePending.clear()
}

function revokeCrop(): void {
  if (cropUrl.value) URL.revokeObjectURL(cropUrl.value)
  cropUrl.value = ''
}

/* ── 裁剪 ─────────────────────────────────────────────────── */

interface Clipped {
  rect: [number, number, number, number]
  /** 原框被页图边界切掉过（老批次坐标可能来自另一套渲染） */
  clamped: boolean
}

/**
 * 把题块 bbox 补成「整道题」的区域（**显示与 AI 识别共用这一块**）。
 *
 * ★★ 为什么要补：`raw.bbox` 落的是这道题**首行**的 bbox（实测批次 8243
 *   高 25pt、8391 高 37px，都是一行），只裁这一条线看不出选项认没认对 ——
 *   而选项恰恰是 OCR 最常错的部位。
 *
 * ★ 补法只有一条几何规则，不做猜测式拼装：
 *   下边界 = 同页、**同列**（x 区间有重叠）的下一道题的首行上沿；
 *   没有下一道题时以页高的 45% 为上限（再往下就会吃到页脚/邻栏）。
 *   多出来的部分只是「上下文」，不会让老师把别人的题当成这道题的。
 *
 * ★★ 「只用于显示」这个限定在 2026-11-16 被去掉：显示与 AI 必须同一块。
 *   分开的后果见 `shownRect` 的注释 —— 面板上看得见选项，模型只收到一行。
 *
 * ★ 这不是坐标换算（px→pt 之类），也不参与任何写库判据：
 *   页图、`bbox_px` 本身就是同一个 200dpi 像素坐标系。
 */
function extentOf(it: I.IngestItem, pageW: number, pageH: number): number[] {
  const box = it.bbox_px as number[]
  const [bx0, y0, bx1, y1] = box
  const others = (props.siblings ?? []).filter((s) => (
    s.id !== it.id
    && s.page === it.page
    && Array.isArray(s.bbox_px)
    && (s.bbox_px as number[]).length === 4
  ))
  const sameColumn = others.filter((s) => {
    const b = s.bbox_px as number[]
    return Math.min(b[2], bx1) - Math.max(b[0], bx0) > 0
  })
  const nextTops = sameColumn
    .map((s) => (s.bbox_px as number[])[1])
    .filter((v) => v > y1 + 1)
  const nextTop = nextTops.length ? Math.min(...nextTops) : Infinity
  const cap = y0 + pageH * 0.45
  let bottom = Math.max(y1, Math.min(nextTop - 2, cap))

  // ★ 配图也算进区域：题块 bbox 只有题干那一行，而机械制图卷的图
  //   常常画在题干右侧（实测 8243 第 2 题的选项图一直到 x≈1235，
  //   题干行只到 776）—— 不并进来就会把图裁掉一半。
  //   图是**已经绑给这道题**的，并进来不是猜；垂直方向仍以本题目区间为准。
  let x0 = bx0
  let x1 = bx1
  let figBottom = bottom
  for (const f of it.figures ?? []) {
    if (f.page !== it.page) continue
    const b = f.bbox_px
    if (!Array.isArray(b) || b.length !== 4) continue
    if (Math.min(b[3], bottom) - Math.max(b[1], y0) <= 0) continue
    x0 = Math.min(x0, b[0])
    x1 = Math.max(x1, b[2])
    if (b[1] >= y0 - 4) figBottom = Math.max(figBottom, b[3])
  }
  // ★ 再放到**本栏**的右边界：选项文字往往比题干行宽（8243 第 1 题
  //   的 B 选项就超出了配图右沿），按题块宽裁会把选项拦腰切断。
  //   右边界取「同页、位于本栏右侧的最近一道题的 x0」，没有就取页宽；
  //   这样不会把隔壁栏的内容并进来。
  const nextColumn = others
    .map((s) => (s.bbox_px as number[])[0])
    .filter((v) => v > x1 + 4)
  // 有下一栏 → 收到它左边；没有（单栏卷）→ 收到页宽，宁可多留白也不切断文字
  x1 = nextColumn.length
    ? Math.min(Math.max(x1, Math.min(...nextColumn) - 6), pageW)
    : pageW
  // 图比「下一题」还高时以图为界，但最多放到页高的 70%
  bottom = Math.max(bottom, Math.min(figBottom, y0 + pageH * 0.7))
  return [x0, y0, x1, bottom]
}

function clipRect(raw: number[], w: number, h: number): Clipped | null {
  const lx = Math.min(raw[0], raw[2])
  const ly = Math.min(raw[1], raw[3])
  const rx = Math.max(raw[0], raw[2])
  const ry = Math.max(raw[1], raw[3])
  const x0 = Math.max(0, lx)
  const y0 = Math.max(0, ly)
  const x1 = Math.min(w, rx)
  const y1 = Math.min(h, ry)
  if (x1 - x0 < 2 || y1 - y0 < 2) return null
  const clamped = x0 > lx + 0.5 || y0 > ly + 0.5
    || x1 < rx - 0.5 || y1 < ry - 0.5
  return { rect: [x0, y0, x1, y1], clamped }
}

async function loadCrop(): Promise<void> {
  const it = props.item
  if (!canPreview.value) {
    revokeCrop()
    imgError.value = ''
    return
  }
  const my = ++loadToken
  loading.value = true
  imgError.value = ''
  // ★ 先清掉上一题的这块：重算失败时必须让「AI 增强识别」一起不可点，
  //   否则会拿上一道题的区域去识别这一道（不报错、结果全错）。
  shownRect.value = null
  try {
    const url = await pageUrl(it.page as number)
    const img = new Image()
    img.src = url
    await img.decode()
    if (my !== loadToken) return

    const clip = clipRect(extentOf(it, img.naturalWidth, img.naturalHeight),
      img.naturalWidth, img.naturalHeight)
    if (!clip) {
      revokeCrop()
      imgError.value = '这道题的位置超出页图范围，无法裁剪'
      return
    }
    const [x, y, right, bottom] = clip.rect
    // ★ `clip.rect` 是**绝对对角坐标**；canvas 要的是宽高。
    //   把 x1/y1 当宽高用不会报错，只会裁出一块「从左上角往右下角多走出去」
    //   的图 —— 实测第一版就这么错了，探针里裁剪尺寸正好等于 x1/y1 才露出来。
    const w = right - x
    const h = bottom - y
    const canvas = document.createElement('canvas')
    canvas.width = Math.max(1, Math.round(w))
    canvas.height = Math.max(1, Math.round(h))
    const ctx = canvas.getContext('2d')
    if (!ctx) {
      revokeCrop()
      imgError.value = '浏览器不支持画布，无法裁剪'
      return
    }
    ctx.drawImage(img, x, y, w, h, 0, 0, canvas.width, canvas.height)
    const blob = await new Promise<Blob | null>((done) => {
      canvas.toBlob((b) => done(b), 'image/png')
    })
    if (my !== loadToken) return
    if (!blob) {
      revokeCrop()
      imgError.value = '裁剪结果为空，请重试'
      return
    }
    revokeCrop()
    cropUrl.value = URL.createObjectURL(blob)
    clamped.value = clip.clamped
    // ★ 这一块就是面板上显示的那一块，也是 AI 要识别的那一块（见 shownRect）
    shownRect.value = [x, y, right, bottom]
  } catch (e) {
    if (my !== loadToken) return
    revokeCrop()
    // 页图渲染失败的原因很具体（没有留档源文件 / 源文件已清理 / 页不存在），
    // 后端已给中文原因，这里原样透出，不换成「加载失败」。
    imgError.value = `原图加载失败：${(e as Error).message}`
  } finally {
    if (my === loadToken) loading.value = false
  }
}

/* ── 位置 / 拖动 / 折叠 ───────────────────────────────────── */

function defaultPos(): { x: number; y: number } {
  const w = window.innerWidth
  return { x: Math.max(8, w - PANEL_W - 24), y: 88 }
}

function clampPos(p: { x: number; y: number }): { x: number; y: number } {
  const maxX = Math.max(8, window.innerWidth - PANEL_W - 8)
  const maxY = Math.max(8, window.innerHeight - 48)
  return {
    x: Math.min(Math.max(8, p.x), maxX),
    y: Math.min(Math.max(8, p.y), maxY),
  }
}

function moveTo(x: number, y: number): void {
  pos.value = clampPos({ x, y })
}

let drag: {
  sx: number; sy: number; ox: number; oy: number; moved: boolean
} | null = null

function onBarDown(e: PointerEvent): void {
  if ((e.target as Element).closest('button')) return
  if (e.button !== 0 || !pos.value) return
  drag = {
    sx: e.clientX, sy: e.clientY,
    ox: pos.value.x, oy: pos.value.y, moved: false,
  }
  ;(e.currentTarget as HTMLElement).setPointerCapture(e.pointerId)
}

function onBarMove(e: PointerEvent): void {
  if (!drag) return
  const dx = e.clientX - drag.sx
  const dy = e.clientY - drag.sy
  if (!drag.moved && Math.abs(dx) <= 3 && Math.abs(dy) <= 3) return
  drag.moved = true
  moveTo(drag.ox + dx, drag.oy + dy)
}

function onBarUp(e: PointerEvent): void {
  const d = drag
  drag = null
  const el = e.currentTarget as HTMLElement
  // 指针捕获正常结束时不需要手动释放；这里只是避免「没捕获就 release」抛错
  try {
    if (el.hasPointerCapture(e.pointerId)) el.releasePointerCapture(e.pointerId)
  } catch { /* 捕获已结束 */ }
  // 没拖动 = 点了一下标题条 → 折叠/展开
  if (d && !d.moved) collapsed.value = !collapsed.value
}

/**
 * ★★ 2026-11-10：「点空白折叠」整段删除，这里只剩窗口尺寸变化的重排。
 *   删掉的有：`INTERACTIVE_SEL`（判「这一下算不算空白」的选择器表）、
 *   `onDocDown()`、以及 `document.addEventListener('pointerdown', …)`。
 *   折叠入口现在**只有**标题条那一下（见 `onBarUp`），
 *   所以也不用再靠 `[data-opv-keep]` 标记「这里是工作区」——
 *   `ImportView` 列表行上的那个属性一并撤掉了。
 */
function onResize(): void {
  if (pos.value) pos.value = clampPos(pos.value)
}

function bindGlobal(on: boolean): void {
  if (on) {
    window.addEventListener('resize', onResize)
  } else {
    window.removeEventListener('resize', onResize)
  }
}

function reset(): void {
  collapsed.value = false
  pos.value = null
  discardAi()
  aiErr.value = ''
  revokeCrop()
  revokeAllPages()
  imgError.value = ''
  clamped.value = false
}

function close(): void {
  emit('update:open', false)
}

/* ── AI 增强识别 ──────────────────────────────────────────── */

const aiFailText = computed<string>(() => {
  const r = aiRes.value
  if (!r) return ''
  if (!r.ai.attempted) return ''
  if (r.ai.ok) return ''
  return r.ai.reason || 'AI 这次没成，下面是按行切的结果'
})

/**
 * 这次走的是哪条通道。
 *
 * ★ 必须显式告诉老师「有没有看图」：按钮写着「增强识别」而结果其实是
 *   文本重切时，不提示等于让他以为公式已经被图像校对过一遍。
 *   文案与后端 `ai.mode` 一一对应（`vision` / `text` / `none`）。
 */
const aiChannel = computed<{ text: string; type: 'success' | 'warning' } | null>(() => {
  const r = aiRes.value
  if (!r || !r.ai.ok) return null
  if (r.ai.mode === 'vision') return { text: '图像增强', type: 'success' }
  if (r.ai.mode === 'text') return { text: '仅文字重切', type: 'warning' }
  return null
})

/** 降级原因：只在**成功但没走视觉**时显示（失败走 `aiFailText`）。 */
const aiNoteText = computed<string>(() => {
  const r = aiRes.value
  if (!r || !r.ai.ok) return ''
  if (r.ai.mode === 'vision') return ''
  const why = r.ai.note ? `：${r.ai.note}` : ''
  return `这次只按 OCR 文字重切，公式未按图像校对${why}`
})

const aiWarnings = computed(() => parseWarnings(aiRes.value?.warnings ?? []))

async function runAi(): Promise<void> {
  const it = props.item
  if (!canRunAi.value || !shownRect.value) return
  aiBusy.value = true
  aiErr.value = ''
  aiRes.value = null
  adopted.value = new Set()
  try {
    aiRes.value = await I.resegmentItem(it.id, {
      page: it.page as number,
      // ★★ 必须是面板上显示的那一块（`shownRect`），不是 `it.bbox_px`：
      //   后者只是这道题的**首行**（高 33px），发给模型等于让它看一条横线 ——
      //   实测同一道选择题：首行框只认出题干、0 个选项；面板框能出 A~D。
      rect: [...shownRect.value],
      useAi: true,
      courseName: props.courseName || '',
    })
  } catch (e) {
    aiErr.value = (e as Error).message || 'AI 增强识别失败'
  } finally {
    aiBusy.value = false
  }
}

function discardAi(): void {
  aiRes.value = null
  adopted.value = new Set()
  aiErr.value = ''
}

/* ── 对比卡 ───────────────────────────────────────────────── */

interface Seg { t: string; k: 'same' | 'add' | 'del' }

/**
 * 字符级 LCS。超过 600 字直接整段标「不同」——
 * 那时逐字高亮已经没人能读，且 O(n·m) 会开始拖慢浮窗。
 */
function diffSegs(a: string, b: string): { oldSegs: Seg[]; newSegs: Seg[] } {
  if (a === b) {
    return { oldSegs: [{ t: a, k: 'same' }], newSegs: [{ t: b, k: 'same' }] }
  }
  if (a.length > 600 || b.length > 600) {
    return { oldSegs: [{ t: a, k: 'del' }], newSegs: [{ t: b, k: 'add' }] }
  }
  const n = a.length
  const m = b.length
  const dp: number[][] = Array.from({ length: n + 1 }, () => new Array<number>(m + 1).fill(0))
  for (let i = n - 1; i >= 0; i -= 1) {
    for (let j = m - 1; j >= 0; j -= 1) {
      dp[i][j] = a[i] === b[j]
        ? dp[i + 1][j + 1] + 1
        : Math.max(dp[i + 1][j], dp[i][j + 1])
    }
  }
  const oldSegs: Seg[] = []
  const newSegs: Seg[] = []
  const put = (arr: Seg[], t: string, k: Seg['k']): void => {
    if (!t) return
    const last = arr[arr.length - 1]
    if (last && last.k === k) last.t += t
    else arr.push({ t, k })
  }
  let i = 0
  let j = 0
  while (i < n && j < m) {
    if (a[i] === b[j]) {
      put(oldSegs, a[i], 'same')
      put(newSegs, b[j], 'same')
      i += 1
      j += 1
    } else if (dp[i + 1][j] >= dp[i][j + 1]) {
      put(oldSegs, a[i], 'del')
      i += 1
    } else {
      put(newSegs, b[j], 'add')
      j += 1
    }
  }
  while (i < n) { put(oldSegs, a[i], 'del'); i += 1 }
  while (j < m) { put(newSegs, b[j], 'add'); j += 1 }
  return { oldSegs, newSegs }
}

interface CmpRow {
  key: string
  label: string
  same: boolean
  oldSegs: Seg[]
  newSegs: Seg[]
  patch: I.ResegmentAdopt
}

function optionsText(opts: Array<{ label: string; text: string }>): string {
  return opts.map((o) => `${o.label}. ${o.text}`).join('\n')
}

function currentOptionsText(it: I.IngestItem): string {
  return optionsText((it.options ?? []).map((o) => ({
    label: o.label, text: o.content_text ?? '',
  })))
}

/**
 * 对比卡只列**有内容差异**的字段，顺序固定题干→选项→答案→解析。
 *
 * ★ 选项也列：AI 重判常改选项断行，不提老师就不知道新识别里有这回事。
 * ★ 每行的 `patch` 只带**这一个字段**：逐项采纳绝不能顺手改题型或别的字段
 *   （`qtype` 是有意不采纳的，见 5.2 口径「只动文本字段」）。
 */
const cmpRows = computed<CmpRow[]>(() => {
  const r = aiRes.value
  if (!r) return []
  const it = props.item
  const rows: CmpRow[] = []

  const push = (
    key: string, label: string, cur: string, neu: string,
    patch: (v: string) => I.ResegmentAdopt,
  ): void => {
    const a = cur ?? ''
    const b = neu ?? ''
    if (!b.trim()) return
    const same = a.trim() === b.trim()
    const d = diffSegs(a, b)
    rows.push({
      key, label, same, oldSegs: d.oldSegs, newSegs: d.newSegs,
      patch: same ? { figures: [] } : patch(b),
    })
  }

  push('stem', '题干', it.stem_text, r.value,
    (v) => ({ value: v, figures: [] }))
  if (r.options?.length) {
    // ★ 选项**不走文本回解析**：识别结果本来就是 `{label, text}`，
    //   从拼出来的「A. xxx」再正则拆回去等于把结构化数据降级成文本再猜一遍
    //   （多行选项、选项内有「A.」字样都会拆错且不报错）。
    push('options', '选项', currentOptionsText(it), optionsText(r.options),
      () => ({
        options: r.options.map((o) => ({ label: o.label, text: o.text })),
        figures: [],
      }))
  }
  push('answer', '答案', it.answer_raw, r.answer_text,
    (v) => ({ answer_text: v, figures: [] }))
  push('explanation', '解析', it.explanation, r.analysis_text,
    (v) => ({ analysis_text: v, figures: [] }))
  return rows
})

function adoptField(r: CmpRow): void {
  emit('adopt', r.patch)
  const next = new Set(adopted.value)
  next.add(r.key)
  adopted.value = next
}

/* ── 生命周期 ─────────────────────────────────────────────── */

watch(() => props.open, (v) => {
  bindGlobal(v)
  if (v) {
    if (!pos.value) pos.value = defaultPos()
    void loadCrop()
  } else {
    reset()
  }
}, { immediate: true })

// 切题：浮窗不重建，只按新题的位置重载（位置/折叠状态保留）
watch(() => props.item?.id, () => {
  if (!props.open) return
  discardAi()
  revokeCrop()
  void loadCrop()
})

onBeforeUnmount(() => {
  bindGlobal(false)
  revokeCrop()
  revokeAllPages()
})
</script>

<style scoped>
.opv {
  position: fixed;
  z-index: var(--zf-z-overlay);
  display: flex;
  flex-direction: column;
  /* max-height 由 `panelStyle` 按当前 y 现算（见那里的注释） */
  max-height: calc(100vh - 120px);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-surface);
  box-shadow: var(--zf-shadow-md);
  overflow: hidden;
}
.opv__bar {
  flex: none;
  display: flex;
  align-items: center;
  gap: var(--zf-space-1);
  height: 34px;
  padding: 0 var(--zf-space-2) 0 var(--zf-space-3);
  border-bottom: 1px solid var(--zf-border);
  background: var(--zf-bg-subtle);
  cursor: move;
  user-select: none;
  touch-action: none;
}
.opv.is-collapsed .opv__bar { border-bottom: none; }
.opv__chev {
  font-size: 12px;
  color: var(--zf-text-secondary);
}
.opv__title {
  font-size: 13px;
  font-weight: 600;
  color: var(--zf-text-primary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.opv__grow { flex: 1; }
.opv__x { padding: 2px 6px; font-size: 15px; line-height: 1; }

.opv__body {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
  padding: var(--zf-space-2);
  min-height: 0;
  overflow: auto;
}
.opv__stage {
  /* ★ 不许被压缩：body 是有高度上限的 flex 列，默认 `flex-shrink:1` 会把
     图片那一块压到 72px，图溢出到下面的按钮上面 —— 按钮就点不动了
     （探针实测：图盖住了「AI 增强识别」）。 */
  flex: none;
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 72px;
  padding: 6px;
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-sm);
  background: var(--zf-bg-subtle);
}
.opv__img {
  display: block;
  width: 100%;
  cursor: zoom-in;
}
.opv__img :deep(img) {
  display: block;
  width: 100%;
  height: auto;
}
.opv__empty {
  display: flex;
  align-items: center;
  gap: var(--zf-space-1);
  padding: var(--zf-space-3) 0;
  font-size: 12px;
  color: var(--zf-text-secondary);
}
.opv__cap {
  font-size: 11px;
  line-height: 16px;
  color: var(--zf-text-secondary);
  white-space: nowrap;
}
.opv__actions {
  flex: none;
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
}
.opv__err {
  font-size: 12px;
  color: var(--zf-danger);
}
/* 「原图裁好后才能识别」这种**等待态**说明：不能和错误同一个颜色，
   它不是失败，只是还没准备好 */
.opv__note {
  font-size: 12px;
  color: var(--zf-text-secondary);
}
.opv__cmp {
  flex: none;
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
  padding-top: var(--zf-space-2);
  border-top: 1px solid var(--zf-border);
}
.opv__cmphead {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
}
.opv__cmptitle {
  font-size: 12px;
  font-weight: 600;
  color: var(--zf-text-secondary);
}
.opv__warn { padding: 4px 8px; }
.opv__rows {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
  margin: 0;
  padding: 0;
  list-style: none;
}
.opv__row {
  padding: var(--zf-space-2);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-sm);
}
.opv__rowhead {
  display: flex;
  align-items: center;
  gap: var(--zf-space-1);
  margin-bottom: 4px;
}
.opv__rowlabel {
  font-size: 12px;
  font-weight: 600;
  color: var(--zf-text-primary);
}
.opv__compare {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: var(--zf-space-2);
}
.opv__col {
  min-width: 0;
  padding: 4px 6px;
  border-radius: var(--zf-radius-sm);
  background: var(--zf-bg-subtle);
}
.opv__col.is-new { background: var(--zf-success-bg); }
.opv__colh {
  display: block;
  margin-bottom: 2px;
  font-size: 11px;
  color: var(--zf-text-secondary);
}
.opv__text {
  font-size: 12px;
  line-height: 1.55;
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 128px;
  overflow: auto;
}
.opv__text .is-add {
  background: var(--zf-success-bg);
  box-shadow: inset 0 -1px 0 var(--zf-success);
}
.opv__text .is-del {
  text-decoration: line-through;
  color: var(--zf-text-secondary);
}
</style>
