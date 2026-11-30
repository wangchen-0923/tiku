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
 *
 * ── B3（2026-11-03）缩放：为什么必须拆成「视口 + 舞台」两层 ──
 *
 *   加缩放前 img 恒 `width:100%`，所以「容器宽 == 图显示宽」，
 *   百分比框相对 `.zf-canvas` 定位恰好正确。一旦图可以比容器宽，
 *   百分比的参照物就**不再等于容器**：框会整体偏移，而且
 *   100% 下完全正常、150% 才暴露 —— 这是最难查的一类。
 *
 *   修法是给图加一层 `.zf-canvas__stage`：
 *     · stage 的宽度 = **图的显示宽**（随档位变），`position: relative`；
 *     · 框的定位父级从 `.zf-canvas` 换成 stage；
 *     · 外层 `.zf-canvas` 退化成**视口**（`overflow: auto`，可滚动）。
 *
 *   ★★ `toImagePoint()` **一行都不用改**：它读的是 `img.getBoundingClientRect()`
 *      —— 图片元素**自己**的矩形。浏览器在 `getBoundingClientRect` 里已经
 *      算进了 CSS 宽度与滚动偏移，所以 `scale = 显示宽 / 图宽`
 *      会跟着档位自动变。反倒是谁把它改成读容器 rect、
 *      或引入一个 `zoom` 变量去乘，才会造出上面那个「150% 才偏」的 bug。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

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
  /**
   * `boxes` 是否可拖动/缩放（默认否：回显用）。
   *
   * ★ 2026-11-05：「调整素材」进来时框是预填的，但以前只能看着它，
   *   想挪一点就得整张重画 —— 于是 `focusRect` 把视口对得再准也没用。
   *   提示文案里那句「可拖动微调」在本次之前是**空头承诺**。
   * ★ 开成画布级而不是「只允许某一个框」：自动拆块会给出一页四框，
   *   只让第一个能拖，另外三个仍然拖不动，等于没修。
   */
  editable?: boolean
}>(), {
  boxes: () => [],
  busy: false,
  editable: false,
})

const emit = defineEmits<{
  (e: 'select', rect: number[]): void
  /** 可编辑框被拖动/缩放后的新矩形（页图 px，已 clamp 在图内） */
  (e: 'update:box', index: number, rect: number[]): void
}>()

const imgRef = ref<HTMLImageElement | null>(null)
const viewRef = ref<HTMLDivElement | null>(null)
const draft = ref<{ x0: number; y0: number; x1: number; y1: number } | null>(null)
const dragging = ref(false)

// ── A5.3 · 空格平移 ──
//
// ★ 为什么平移要占「空格 + 左键」而不是中键/右键：中键在触控板与
//   低端鼠标上常常没有，右键已被既有逻辑（取消当前框）占用。
//   空格是 PS / CAD 一类看图工具里同一件事的通用键位。
//
// ★★ 两个必须做的副作用处理，漏了会被当成「框选坏了」：
//   1. `preventDefault` 空格的默认滚动 —— 否则一按空格页面就往下跳；
//   2. 空格按下期间**不产生新选框** —— 否则拖动会同时平移与拉框，
//      松手时提交一个随平移变形的框。
const spaceDown = ref(false)
const panning = ref(false)
let panStart = { x: 0, y: 0, sl: 0, st: 0 }

// ── B3 / A5 · 缩放 ──
//
// ★★ A5（2026-11-04）把档位从「适应宽度 + 100/150/200」改成四档：
//   `窗口`（同时装进宽高，`null`）/ `原图`（100%）/ `放大` / `缩小`。
//
// ★★ 为什么必须去掉「适应宽度」：它的 `fitScale` 用 `viewW / safeW`，
//   而 `viewW` 取自滚动容器的 `clientWidth`。图放大后高度超容器 → 出垂直
//   滚动条 → `clientWidth` 少约 15px → 图变窄 → 滚动条消失 → `clientWidth`
//   回升 → ResizeObserver 再量一次 —— 自激循环。这就是「点适应宽度图在抖」
//   的完整因果链，只调 CSS 压不住。
//
//   对症的三件事（缺一条都会复发）：
//     1. 容器 `scrollbar-gutter: stable` —— 有没有滚动条都不改变 clientWidth；
//     2. 容器高度**固定**（`height: 62vh` 而不是 `max-height`）——
//        否则内容一矮 `clientHeight` 跟着矮，`窗口` 档会把图越算越小；
//     3. `measure()` 只在变化 > 1px 时写入 —— 亚像素抖动不再触发重算。
//
// ★ `窗口` 档取 `min(fitW, fitH)`，天然不产生滚动条；`原图/放大/缩小`
//   都是固定倍率，**不再跟随容器**（`zoom !== null` 时 `scale` 与 viewW 无关）。

/** 档位。`null` = 「窗口」（同时适应宽高，跟随容器）；number = 固定倍率。 */
const zoom = ref<number | null>(null)

/** ★ 按钮与 Ctrl+滚轮**共用同一个步长**：两套步长（1.25 与 1.1）会让
 *  「点两下放大」和「滚两下」得到不同倍率，而老师以为它们是同一件事。 */
const ZOOM_FACTOR = 1.25
const MIN_ZOOM = 0.25
const MAX_ZOOM = 4

/** 容器可视宽高（CSS px）。`0` 表示还没量到 —— 此时不许算 fit。 */
const viewW = ref(0)
const viewH = ref(0)
let _ro: ResizeObserver | null = null

/** ★ 变化 ≤ 1px 不写入：滚动条出现/消失、亚像素取整都会造成 1px 级抖动 */
function measure(): void {
  const el = viewRef.value
  if (!el) return
  const w = el.clientWidth || 0
  const h = el.clientHeight || 0
  if (Math.abs(w - viewW.value) > 1) viewW.value = w
  if (Math.abs(h - viewH.value) > 1) viewH.value = h
}

/** 「窗口」档的倍率：**同时**装进宽与高。量不到容器时退回 1。 */
const fitScale = computed(() => {
  if (viewW.value <= 0 || safeW.value <= 0) return 1
  const byW = viewW.value / safeW.value
  const byH = viewH.value > 0 ? viewH.value / safeH.value : byW
  return Math.min(byW, byH)
})

/** 实际倍率 */
const scale = computed(() => zoom.value ?? fitScale.value)

/** 图的显示宽（CSS px）。舞台就按它来，框的百分比才有正确参照。 */
const displayW = computed(() => Math.max(1, Math.round(safeW.value * scale.value)))

function clampZoom(z: number): number {
  return Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, z))
}

function setZoom(z: number | null): void {
  measure()
  zoom.value = z === null ? null : clampZoom(z)
}

/** 窗口档 */
function zoomFit(): void { setZoom(null) }
/** 原图档（1:1） */
function zoomActual(): void { setZoom(1) }
/** 在当前倍率上按固定步长放/缩 —— 从「窗口」档点一下也先落到当前实际倍率上 */
function zoomStep(factor: number): void { setZoom(scale.value * factor) }

/** Ctrl + 滚轮缩放。★ 必须 `preventDefault`：否则页面跟着滚，
 *  老师以为「缩放没生效」，实际是缩了又被滚走了。
 *  ★ 步长与按钮共用 `ZOOM_FACTOR`（A5 裁决 3）。 */
function onWheel(ev: WheelEvent): void {
  if (!ev.ctrlKey && !ev.metaKey) return   // 不劫持普通滚轮（要能翻页看图）
  ev.preventDefault()
  const cur = scale.value
  setZoom(ev.deltaY < 0 ? cur * ZOOM_FACTOR : cur / ZOOM_FACTOR)
}

/**
 * 把某个区域（页图 px）居中显示，并挑一个「能看清它」的档位。
 *
 * ★ 为什么不能永远「适应宽度」：一张 160px 高的选项图印在 A4 页图上，
 *   适应宽度时它只有屏幕高度的 8% —— 老师要在整页里找它，
 *   而这正是「点裁剪跳到整卷预览」抱怨的另一半。
 * ★ 倍率按**区域高度占视口 60%** 反推，夹在 [1, 2]：
 *   小于 1 等于缩小（更看不清），大于 2 会把上下文全推出视野，
 *   老师反而不知道这张图在卷面的哪个位置。
 */
async function focusRect(rect: number[]): Promise<void> {
  if (!Array.isArray(rect) || rect.length !== 4) return
  measure()
  // ★★ 2026-11-05：弹窗刚打开时容器还没布局，`viewH === 0`。
  //   此时按 0 算出来的倍率是 1、滚动量是 0 —— 表现为「框没居中」，
  //   而且在外部看起来像"预填坐标错了"。等一帧再量一次。
  if (viewH.value === 0) {
    await nextTick()
    measure()
  }
  const h = Math.max(1, rect[3] - rect[1])
  const w = Math.max(1, rect[2] - rect[0])
  // ★★ 缩放让框占视口 60%（高）/ 80%（宽），两者取**更小**的那个：
  //   宽扁的图按高算会溢出横向，反之亦然。
  //   ★ 修前是 `Math.max(1, want)` —— 1 倍是硬下限，
  //   200dpi 页图上 1400px 高的图在 600px 视口里永远放不下，
  //   于是"居中"变成"居中显示一小块"，老师以为框错了。
  //   下限改用 `MIN_ZOOM`（0.25），让"窗口装得下"成为可能。
  const wantH = viewH.value > 0 ? (viewH.value * 0.6) / h : 1.5
  const wantW = viewW.value > 0 ? (viewW.value * 0.8) / w : 1.5
  setZoom(Math.min(2, Math.min(wantH, wantW)))
  await nextTick()
  const el = viewRef.value
  if (!el) return
  const cy = ((rect[1] + rect[3]) / 2) * scale.value
  const cx = ((rect[0] + rect[2]) / 2) * scale.value
  el.scrollTop = Math.max(0, cy - el.clientHeight / 2)
  el.scrollLeft = Math.max(0, cx - el.clientWidth / 2)
}

/**
 * 图片**自己**报的自然尺寸（`naturalWidth/naturalHeight`）。
 *
 * ★★ 为什么不直接相信 `props.width`（2026-11-02 · P4）：
 *   调用方传的是 `detail?.width || 0` —— `detail` 是异步拿的页图元数据。
 *   在它到位之前图片可能**已经显示**（`pageImage` 先有值），
 *   此时 `props.width === 0`，`safeW` 退化成 1，`scale = 显示宽 / 1`
 *   = 三五百倍 —— 拖出来的框坐标被除到几乎为 0，
 *   界面上就是「框总是缩在左上角一小点」，而且不报错。
 *   `naturalWidth` 是浏览器已经知道的事实，永远不会「还没到」。
 */
const naturalW = ref(0)
const naturalH = ref(0)

function onImgLoad(): void {
  const el = imgRef.value
  if (!el) return
  naturalW.value = el.naturalWidth || 0
  naturalH.value = el.naturalHeight || 0
}

/** 拖出小于这个尺寸（图 px）就当作误触，不提交 */
const MIN_EDGE_PX = 8

/**
 * 图宽（图 px）。**natural 优先，prop 兜底**。
 *
 * ★ 顺序不能反：`scale` 的定义是「显示宽 / 图宽」，这里的「图宽」
 *   必须是**浏览器正在渲染的那张图的宽度**。prop 是后端口径的副本，
 *   某个环节换算错（例如把 PDF 点当成了图 px）时，只有 natural 是对的。
 */
const safeW = computed(() => {
  if (naturalW.value > 0) return naturalW.value
  return props.width > 0 ? props.width : 1
})
const safeH = computed(() => {
  if (naturalH.value > 0) return naturalH.value
  return props.height > 0 ? props.height : 1
})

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
  // ★ A5.3：空格按下 → 只平移，不建框。平移走视口的 scrollLeft/Top，
  //   框用百分比定位在舞台上，因此**自动跟着图一起移动**，不用重算坐标。
  if (spaceDown.value) {
    const el = viewRef.value
    if (!el) return
    panning.value = true
    panStart = {
      x: ev.clientX, y: ev.clientY,
      sl: el.scrollLeft, st: el.scrollTop,
    }
    ;(ev.target as Element).setPointerCapture?.(ev.pointerId)
    ev.preventDefault()
    return
  }
  // ★ 图尺寸未知时**不接框**：此时算出来的坐标一定是错的，
  //   与其画一个错框让老师以为是识别问题，不如什么都不做。
  //   （正常情况图片已经 onload，走不到这里；这是防「图裂了」的分支。）
  if (!(naturalW.value > 0) && !(props.width > 0)) return
  const p = clampPoint(toImagePoint(ev))
  draft.value = { x0: p.x, y0: p.y, x1: p.x, y1: p.y }
  dragging.value = true
  ;(ev.target as Element).setPointerCapture?.(ev.pointerId)
  ev.preventDefault()
}

function onPointerMove(ev: PointerEvent): void {
  if (edit.value) {
    editRect.value = _applyEdit(toImagePoint(ev))
    return
  }
  if (panning.value) {
    const el = viewRef.value
    if (!el) return
    el.scrollLeft = panStart.sl - (ev.clientX - panStart.x)
    el.scrollTop = panStart.st - (ev.clientY - panStart.y)
    return
  }
  if (!dragging.value || !draft.value) return
  const p = clampPoint(toImagePoint(ev))
  draft.value = { ...draft.value, x1: p.x, y1: p.y }
}

function onPointerUp(ev: PointerEvent): void {
  if (edit.value) {
    const e = edit.value
    const rect = editRect.value
    edit.value = null
    editRect.value = null
    ;(ev.currentTarget as Element).releasePointerCapture?.(ev.pointerId)
    // ★ 没动过就不发事件：一次点击不应产生一条 update
    if (rect && rect.some((v, i) => Math.abs(v - e.rect0[i]) > 0.5)) {
      emit('update:box', e.index, rect)
    }
    return
  }
  if (panning.value) {
    panning.value = false
    ;(ev.target as Element).releasePointerCapture?.(ev.pointerId)
    return
  }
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
  panning.value = false
  draft.value = null
  edit.value = null
  editRect.value = null
}

// ── 可编辑框：整体拖动 + 八向缩放（2026-11-05）──
//
// ★ 只对 `editable` 打开时的框生效。拖动/缩放**不在框内写坐标**：
//   统一走 `toImagePoint()`（与画新框同一个入口），否则"拖出来的位置"
//   与"框出来的位置"会有第二套换算，缩放档位一变就对不上。
//
// ★ 最小边长用**页图 px** 而不是 CSS px：图放大到 200% 时，
//   同样 8 个 CSS px 只等于 4 个图 px，判据会随缩放漂移。

type EditDir = 'move' | 'n' | 's' | 'e' | 'w' | 'ne' | 'nw' | 'se' | 'sw'

/** 八个缩放手柄（顺序即渲染顺序，CSS 用 `is-<dir>` 定位） */
const HANDLES: EditDir[] = ['nw', 'n', 'ne', 'e', 'se', 's', 'sw', 'w']

/** 框的最小边长（**页图 px**） */
const MIN_EDGE = 8

const edit = ref<{
  dir: EditDir
  index: number
  start: { x: number; y: number }
  rect0: number[]
} | null>(null)

/** 拖动过程中的实时矩形（只用于渲染，松手才 emit） */
const editRect = ref<number[] | null>(null)

function _beginEdit(ev: PointerEvent, index: number, dir: EditDir): void {
  if (props.busy) return
  const b = props.boxes[index]
  if (!b) return
  ev.stopPropagation()
  ev.preventDefault()
  edit.value = { dir, index, start: toImagePoint(ev), rect0: [...b.rect] }
  editRect.value = [...b.rect]
  ;(ev.currentTarget as Element).setPointerCapture?.(ev.pointerId)
}

function onBoxPointerDown(ev: PointerEvent, index: number): void {
  if (!props.editable) return
  _beginEdit(ev, index, 'move')
}

function onHandlePointerDown(ev: PointerEvent, index: number, dir: EditDir): void {
  if (!props.editable) return
  _beginEdit(ev, index, dir)
}

function _applyEdit(p: { x: number; y: number }): number[] {
  const e = edit.value
  if (!e) return [0, 0, 0, 0]
  const [x0, y0, x1, y1] = e.rect0
  const dx = p.x - e.start.x
  const dy = p.y - e.start.y
  let l = x0
  let t = y0
  let r = x1
  let b = y1
  if (e.dir === 'move') {
    // ★ 整体拖动保持尺寸不变：先算左上角，再推右下角。
    //   分开各夹一次会在大图上"拖到边上就变小"。
    const w = x1 - x0
    const h = y1 - y0
    l = Math.min(Math.max(x0 + dx, 0), Math.max(0, safeW.value - w))
    t = Math.min(Math.max(y0 + dy, 0), Math.max(0, safeH.value - h))
    r = l + w
    b = t + h
  } else {
    if (e.dir.includes('w')) l = Math.min(Math.max(x0 + dx, 0), r - MIN_EDGE)
    if (e.dir.includes('e')) r = Math.max(Math.min(x1 + dx, safeW.value), l + MIN_EDGE)
    if (e.dir.includes('n')) t = Math.min(Math.max(y0 + dy, 0), b - MIN_EDGE)
    if (e.dir.includes('s')) b = Math.max(Math.min(y1 + dy, safeH.value), t + MIN_EDGE)
  }
  return [l, t, r, b].map((v) => Math.round(v * 100) / 100)
}

/** 可编辑框当前该显示的矩形：拖动中跟手，否则用原值 */
function boxRectAt(i: number, fallback: number[]): number[] {
  return edit.value?.index === i ? (editRect.value ?? fallback) : fallback
}

// ── A5.3 · 空格键监听（window 级）──
//
// ★ 挂 window 而不是画布：老师按空格时焦点常常在页面别处（刚点过按钮），
//   挂画布会收不到 keydown，表现是「空格平移时灵时不灵」。
// ★ 输入框里按空格**不能**被劫持 —— 那是打空格字符，不是平移。
function _isTypingTarget(t: EventTarget | null): boolean {
  const el = t as HTMLElement | null
  if (!el || !el.tagName) return false
  const tag = el.tagName.toUpperCase()
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT'
    || el.isContentEditable === true
}

function onKeyDown(ev: KeyboardEvent): void {
  if (ev.code !== 'Space' && ev.key !== ' ') return
  if (_isTypingTarget(ev.target)) return
  ev.preventDefault()          // ★ 不拦的话页面会往下滚一屏
  if (!spaceDown.value) spaceDown.value = true
}

function onKeyUp(ev: KeyboardEvent): void {
  if (ev.code !== 'Space' && ev.key !== ' ') return
  spaceDown.value = false
  panning.value = false
}

/** 切走窗口时按键不会收到 keyup —— 复位，否则回来还是「空格按住」状态 */
function onWindowBlur(): void {
  spaceDown.value = false
  panning.value = false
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

defineExpose({ cancelDraft, focusRect, setZoom, zoomFit, zoomActual })

onMounted(() => {
  measure()
  if (typeof ResizeObserver !== 'undefined' && viewRef.value) {
    _ro = new ResizeObserver(() => measure())
    _ro.observe(viewRef.value)
  }
  // ★ A5.3：空格平移的按键监听在 window 上（理由见 `_isTypingTarget` 上方）
  window.addEventListener('keydown', onKeyDown)
  window.addEventListener('keyup', onKeyUp)
  window.addEventListener('blur', onWindowBlur)
})

// ★ 换页时必须把旧图的尺寸清掉（2026-11-02）：`@load` 只在新图**加载成功**
//   时触发；新图加载失败时旧尺寸还留着，拖框会按上一页的尺寸换算 ——
//   两页页宽一致时看不出来，不一致时框就偏，而且不报错。
watch(() => props.src, () => {
  naturalW.value = 0
  naturalH.value = 0
  draft.value = null
  dragging.value = false
})

onBeforeUnmount(() => {
  draft.value = null
  _ro?.disconnect()
  _ro = null
  window.removeEventListener('keydown', onKeyDown)
  window.removeEventListener('keyup', onKeyUp)
  window.removeEventListener('blur', onWindowBlur)
})
</script>

<template>
  <div class="zf-canvas"
    :class="{ 'is-busy': busy, 'is-pan': spaceDown && !panning, 'is-panning': panning }">
    <!-- ★ A5.1 四档：窗口 / 原图 / 缩小 / 放大。
         「窗口」= 同时装进宽高（不产生滚动条），「原图」= 100%。
         当前倍率一直显示 —— 不显示的话「框偏了」和「档位不对」
         会被当成同一件事。 -->
    <div class="zf-canvas__zoom">
      <el-button-group size="small">
        <el-button :type="zoom === null ? 'primary' : 'default'"
          @click="zoomFit">窗口</el-button>
        <el-button :type="zoom === 1 ? 'primary' : 'default'"
          @click="zoomActual">原图</el-button>
        <el-button :disabled="scale <= MIN_ZOOM"
          @click="zoomStep(1 / ZOOM_FACTOR)">缩小</el-button>
        <el-button :disabled="scale >= MAX_ZOOM"
          @click="zoomStep(ZOOM_FACTOR)">放大</el-button>
      </el-button-group>
      <span class="zf-canvas__zoomval">{{ Math.round(scale * 100) }}%</span>
    </div>

    <!-- 视口：只负责滚动，不再当定位父级 -->
    <div ref="viewRef" class="zf-canvas__view" @wheel="onWheel">
      <!-- 舞台：宽度 = 图的实际显示宽，是框的定位父级 -->
      <div class="zf-canvas__stage" :style="{ width: `${displayW}px` }">
        <img
          ref="imgRef"
          class="zf-canvas__img"
          :src="src"
          :alt="`页图 ${width}×${height}`"
          draggable="false"
          @load="onImgLoad"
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
          :class="[`is-${b.tone || 'draft'}`,
                   { 'is-editable': props.editable }]"
          :style="boxStyle(boxRectAt(i, b.rect))"
          @pointerdown="onBoxPointerDown($event, i)"
          @pointermove="onPointerMove"
          @pointerup="onPointerUp"
          @pointercancel="onPointerCancel"
        >
          <span v-if="b.label" class="zf-canvas__tag">{{ b.label }}</span>
          <!-- ★ 只有可编辑框出手柄：这是"能拖"的可见证据，
               不然老师只能靠"试着拖一下"才发现框能动 -->
          <template v-if="props.editable">
            <span v-for="d in HANDLES" :key="d"
              class="zf-canvas__handle" :class="`is-${d}`"
              @pointerdown="onHandlePointerDown($event, i, d)" />
          </template>
        </div>

        <!-- 正在拖的框 -->
        <div v-if="draftStyle" class="zf-canvas__box is-dragging"
          :style="draftStyle" />
      </div>
    </div>

    <div v-if="busy" class="zf-canvas__veil">识别中…</div>
  </div>
</template>

<style scoped>
.zf-canvas {
  position: relative;
  display: block;
  user-select: none;
  -webkit-user-select: none;
  background: #f5f6f8;
  border-radius: 6px;
  line-height: 0;
}

/* ★★ 视口：可滚动。原来是 `overflow: hidden` —— 加了缩放以后
      图比容器宽就会被**裁掉**，连滚都滚不了，老师只能适应宽度看。

   ★★ A5.2：高度必须**固定**，不能是 `max-height`。
      用 `max-height` 时内容一矮 `clientHeight` 就跟着矮，而「窗口」档
      正是用 `clientHeight` 算 fitH —— 会变成「图越算越小 → 容器更矮 →
      图更小」的反向循环。62vh 与原上限一致，视觉上不变；
      父容器可用 `--zf-canvas-h` 覆盖。

   ★★ A5.2：`scrollbar-gutter: stable` 让滚动条**始终占位**，
      有没有垂直滚动条都不改变 `clientWidth` —— 这是断掉
      「滚动条 ↔ clientWidth ↔ fitScale」反馈环的第一刀。 */
.zf-canvas__view {
  overflow: auto;
  height: var(--zf-canvas-h, 62vh);
  max-height: 780px;
  scrollbar-gutter: stable;
  border-radius: 6px;
}

/* ★★ 舞台：宽度 = 图的显示宽（由 JS 给），`position: relative`
      让框的百分比以**图**为参照而不是以视口为参照。

   ★★ 2026-11-05：原来是 `inline-block`，于是图**永远贴视口左上角**。
      无坐标的存量素材会 `zoomFit()` 到只占视口一半宽，
      看起来就是「窗口显示有误，图没居中」。
      改 `display: block` + `margin: 0 auto`：图比视口窄时居中；
      图比视口宽时 `margin: auto` 自动失效，滚动照旧从左边缘开始。
      ★ 宽度仍由 JS 的 `displayW` 定，不在 CSS 里写 `width: 100%`
        —— 两套宽度会让百分比框对不上图。 */
.zf-canvas__stage {
  position: relative;
  display: block;
  margin: 0 auto;
  line-height: 0;
}

.zf-canvas__img {
  /* ★ 不再写 `width: 100%`：显示宽由舞台决定，
     否则「img 撑满视口」与「stage 宽度 = 显示宽」两套值会打架。 */
  width: 100%;
  height: auto;
  display: block;
  cursor: crosshair;
  touch-action: none;
}

/* ★ A5.3：空格按住 = 可平移；拖动中 = 正在平移。
   指针形状是唯一能告诉老师「现在左键不会再拉框」的信号。 */
.zf-canvas.is-pan .zf-canvas__img { cursor: grab; }
.zf-canvas.is-panning .zf-canvas__img { cursor: grabbing; }

.zf-canvas__zoom {
  position: absolute;
  top: 8px;
  right: 8px;
  z-index: 3;
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 4px 6px;
  border-radius: 6px;
  background: rgba(255, 255, 255, 0.92);
  box-shadow: 0 1px 6px rgba(0, 0, 0, 0.12);
}

.zf-canvas__zoomval {
  font-size: 12px;
  line-height: 18px;
  color: #606266;
  min-width: 42px;
  text-align: right;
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

/* ★★ 可编辑框（2026-11-05）：「调整素材」进来要能挪、能改大小。
   其余框保持 `pointer-events: none` —— 它们只是回显，吃掉鼠标会让
   "在已有框上重新框选"变成拖这个框。 */
.zf-canvas__box.is-editable {
  pointer-events: auto;
  cursor: move;
  box-shadow: 0 0 0 2px rgba(47, 111, 237, 0.35);
}

.zf-canvas__handle {
  position: absolute;
  width: 10px;
  height: 10px;
  margin: -5px 0 0 -5px;
  background: #fff;
  border: 2px solid #2f6fed;
  border-radius: 2px;
  pointer-events: auto;
}

.zf-canvas__handle.is-nw { left: 0; top: 0; cursor: nwse-resize; }
.zf-canvas__handle.is-n  { left: 50%; top: 0; cursor: ns-resize; }
.zf-canvas__handle.is-ne { left: 100%; top: 0; cursor: nesw-resize; }
.zf-canvas__handle.is-e  { left: 100%; top: 50%; cursor: ew-resize; }
.zf-canvas__handle.is-se { left: 100%; top: 100%; cursor: nwse-resize; }
.zf-canvas__handle.is-s  { left: 50%; top: 100%; cursor: ns-resize; }
.zf-canvas__handle.is-sw { left: 0; top: 100%; cursor: nesw-resize; }
.zf-canvas__handle.is-w  { left: 0; top: 50%; cursor: ew-resize; }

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
