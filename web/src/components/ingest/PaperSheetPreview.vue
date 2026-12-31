<script setup lang="ts">
/**
 * 卷面预览（2026-11-10 · 需求 6）。
 *
 * ★★ 它画的是**打印卷面的排版规则**，不是 `PaperPreviewCanvas` 那套
 *   「按排版 JSON 的毫米坐标画」。两者不能互换：
 *   后者要一份后端 `Paper` 的 layout 结果，而这些题还在校对阶段、
 *   根本没进 `question` 表，更没有 `Paper` 行 —— 为了预览去造一张
 *   假试卷会把草稿题写进组卷池（`exam_item` 一旦有行就会被组卷看见）。
 *   所以这里按**试卷的观感**渲染：题号 + 题干 + `A. 内容` + 小问缩进，
 *   排版细则照抄 `PaperPreviewCanvas` 头部写明的约定：
 *     · 题干独占全宽；选项只有 `A. 内容`，没有方框
 *     · 判断题没有选项块（卷面上就是「（  ）」，选项靠老师脑补）
 *     · 填空题的序号与题干同段
 *     · 没有逐题分值、没有作答区
 *   ★ 与导出**不是像素级一致**：字号、分页、断行都由浏览器算。
 *     本组件只用于「一眼看这批题印出来像不像样」，不能当校样。
 *
 * ★ 数学公式一律走 `MathText`（全站唯一富文本出口），不在这里 v-html。
 * ★ `kind === 'group'` 是「共用材料说明」，卷面上是**不带题号**的材料段，
 *   不是一道题 —— 所以单独一个分支，不跟着编号。
 *
 * ★ 交互（2026-11-10 · 需求 1）：**单击** = 右侧校对切到这道题（emit `pick`），
 *   **双击** = 放大窗（emit `zoom`）。不把「点一下就弹窗」当默认 ——
 *   校对时老师的动作是「看一眼卷面 → 改右边」，每点一次都弹窗会把这个
 *   来回打断两次（弹、关）。弹窗前**先**切换校对，所以放大窗里看的
 *   就是右侧正在改的那道题。
 *
 * ★★ 配图位置**不是**这里定的，是照抄导出排版的规矩
 *   （`server/apps/paper/layout.py:1309` 起）：
 *     · `attach_point` 以 `OPTION` 开头 → 选项图；
 *       以 `SUB_` 开头 → **第 n 问的图，印在那一问下面**（2026-11-16 · V-163）；
 *       其余（`STEM` / `MATERIAL` / 空）→ 题干图。
 *       判据就这两条，别按「图在页上的坐标」自己再猜一遍 —— 那是
 *       `figures.py` 的活，猜第二次的结果是「预览一套、导出另一套」。
 *     · 题干图排在**题干之后、选项之前**，版心居中。
 *     · **选项图是选项的一部分，跟着选项走**（2026-11-10 用户口径）：
 *       `OPTION_A` 的图落在 A 那一格里、`OPTION_B` 落 B 格…… 所以
 *       「4 个选项一行」时图就是**一排四个**，「2 列」时就是**两排两列**。
 *       ★ 没有字母后缀的 `OPTION`、或字母对不上任何选项（数据脏）的图
 *         不丢，退回「选项块之后」逐张放 —— 静默消失＝老师以为没这图。
 *     · 判断题/填空题没有选项块，`OPTION_*` 图按题干后处理（`layout.py:1385`）。
 *     · 取不到图 → 印「［配图缺失］」占位，**不许当没这张图**。
 *   ★ `SUB_n` 必须拆到各小问下面：这一条原来写的是「导出也不拆，预览不许
 *     比导出更聪明」—— 2026-11-16 起**导出拆了**，预览不跟就成了
 *     「预览里图在材料下面、打印出来在第 2 问下面」。前提变了，注释和代码
 *     要一起改；只改一边，下一个人会照着旧注释把它改回去。
 *
 * ★★ 选项**字母的来源是两个字段的并集**（2026-11-10 真机缺陷）：
 *   `options[].label` ∪ `figures[].attach_point` 的 `OPTION_x`。
 *   纯图片选项题的 `options` 是**空的** —— 切题时识别不到选项文字，
 *   字母只活在挂载点上（同一题还会带 `OPTIONS_MISSING` 告警）。
 *   只看 `options.length` 就会走进「没有选项块」那一支：四张图退回题干后
 *   一列堆着，没有字母、每张占满整行 —— 与真卷子完全不像。
 *
 * ★★ 选项**列数不是写死的**，两个口径**取小的那个**：
 *   · 纯文字 → 按导出 `layout.py:_auto_option_cols` 同一算法（`4 → 2 → 1`）；
 *   · 带图 → 还要过一遍**原题排了几列**（`bbox_px` 中心聚类）。`textUnits('A.')`
 *     恒为 1.5，只看文字口径会把「两排两列」的原题判成一排四个缩略图 ——
 *     图的大小是印出来的大小，跟文字宽度没关系。读不出 bbox 的老数据
 *     按 2 列（A4 上四张选项图最常见的排法，用户 2026-11-10 口径）。
 *   ★ 窄栏里不给图片单独降列数（4 列每格 ~70px 看着小，那就是印出来
 *     一排四个的样子）；要看清楚是**双击**进放大窗的事。
 *
 * ★ 图注（`caption`）**不印**：导出读的是入库后的 `QuestionImage.caption`，
 *   校对阶段这个字段还没生成（`pipeline.py` 里的 `captions` 只用于绑定判定、
 *   不入库）。在预览里印 PDF 图注，会让老师以为入库后也印这行字。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { fetchAssetBlob, fetchFigureBlob } from '@/api/ingest'
import type { IngestItem } from '@/api/ingest'
import MathText from '@/components/MathText.vue'
import { hasRichFormatting } from '@/utils/math'
import { resolveFigureLayout } from '@/utils/figureLayout'

const props = withDefaults(defineProps<{
  items: IngestItem[]
  /** 字号倍率：左侧窄栏 ≈ 0.82，放大窗 ≈ 1.25 */
  scale?: number
  /** 是否显示卷面纸张质感（放大窗用；窄栏里只当普通列表） */
  sheet?: boolean
  /**
   * 当前校对中的题。点卷面切过来之后要高亮 ——
   * 卷面里一次能看见七八道题，没有选中标记就分不清「我改的是哪一道」。
   */
  activeId?: number | null
}>(), { scale: 1, sheet: false, activeId: null })

const emit = defineEmits<{
  (e: 'pick', it: IngestItem): void
  (e: 'zoom', it: IngestItem): void
}>()

/** 无选项题型：答案是一段文字（与 `ImportView` 的 `SUBJECTIVE_QTYPES` 同一口径） */
const NO_OPTION_QTYPES = new Set([
  'ANALYSIS', 'CALCULATION', 'SHORT_ANSWER', 'DRAWING', 'ESSAY',
])

function stemHasMath(t: string): boolean {
  return hasRichFormatting(t)
}

/** 选项拼成 `A. 内容`；内容为空时只留字母，不印 `A. `（空选项在卷面上是缺陷，不是空白） */
function optText(label: string, body: string): string {
  const t = (body || '').trim()
  return t ? `${label}. ${t}` : `${label}.`
}

/** 某个选项的文字。`options` 里没有这一行 → 空串（卷面上只剩字母） */
function optBody(it: IngestItem, label: string): string {
  const lb = label.toUpperCase()
  const hit = (it.options ?? []).find(
    (o) => String(o.label || '').toUpperCase() === lb)
  return hit?.content_text || ''
}

/**
 * 这道题在卷面上有哪几个选项格。
 *
 * ★★ 判据**不是** `options.length`：纯图片选项题的 `raw.options` 是空的
 *   （切题识别不到选项文字，字母只挂在 `figures[].attach_point` 上）。
 *   按 `options.length` 判会走进「没有选项块」那一支 —— 四张图退回题干后
 *   一列堆着、没有字母、每张占满整行（2026-11-10 真机缺陷）。
 *   所以字母 = `options` 的 label ∪ `OPTION_x` 图的字母，用**同一个**
 *   解析函数（`optFigLabel`）取字母，别在两处各解析一遍。
 */
function optionLabels(it: IngestItem): string[] {
  // 判断题：卷面上不印选项块（「（  ）」之后直接是下一题）
  if (it.qtype === 'TRUE_FALSE') return []
  if (NO_OPTION_QTYPES.has(it.qtype) || it.qtype === 'FILL_BLANK') return []
  const set = new Set<string>()
  for (const o of it.options ?? []) {
    const lb = String(o.label || '').toUpperCase()
    if (lb) set.add(lb)
  }
  for (const f of it.figures ?? []) {
    const lb = optFigLabel(f)
    if (lb) set.add(lb)
  }
  return [...set].sort()
}

/** 有选项块吗（判断题/填空题/主观题没有） */
function showOptions(it: IngestItem): boolean {
  return optionLabels(it).length > 0
}


// ══════════════════════════════════════════════════════════════
//  选项列数：照抄导出的 4 → 2 → 1 判定
// ══════════════════════════════════════════════════════════════
/** 根容器内容宽（px，已扣 padding）—— 列数判定要用 */
const contentW = ref(0)
const rootRef = ref<HTMLElement | null>(null)
let ro: ResizeObserver | null = null

function measure(): void {
  const el = rootRef.value
  if (!el) return
  const cs = getComputedStyle(el)
  const pad = (parseFloat(cs.paddingLeft) || 0) + (parseFloat(cs.paddingRight) || 0)
  // `clientWidth` 含 padding，减掉才是能排字的那段宽
  contentW.value = Math.max(el.clientWidth - pad, 0)
}

onMounted(() => {
  measure()
  if (!rootRef.value) return
  ro = new ResizeObserver(measure)
  ro.observe(rootRef.value)
})
onBeforeUnmount(() => {
  ro?.disconnect()
  ro = null
})

/** 正文字号（px）—— 与 `rootStyle.fontSize` 同一个值 */
const fontPx = computed(() => 13 * props.scale)

/**
 * 文本宽度，单位是**一个中文字宽** —— 与 `layout.py:text_width_mm`
 * 同一口径（`ord > 0x2E7F` 算 1 个字宽，其余 0.5）。
 * 换算成「字宽」而不是 mm，是因为浏览器里没有可信的 mm，
 * 而 `宽度 / 字号` 正是同一个无量纲量。
 */
function textUnits(s: string): number {
  let u = 0
  for (const ch of s) {
    u += (ch.codePointAt(0) ?? 0) > 0x2e7f ? 1 : 0.5
  }
  return u
}

/**
 * 纯文字选项的列数：4 → 2 → 1，取「每个选项都还放得下」的最大列数。
 * 与 `layout.py:_auto_option_cols` 逐句同义（那里返回 `(cols, wrapped)`，
 * `wrapped` 只影响行高，预览里由 CSS 自己换行，不需要）。
 */
function maxLineUnits(body: string): number {
  const lines = String(body || '')
    .split(/\r?\n/)
    .filter((l) => !l.trim().startsWith('```'))
  if (!lines.length) return 0
  return lines.reduce((mx, l) => Math.max(mx, textUnits(l)), 0)
}

function textCols(it: IngestItem, labels: string[]): number {
  if (labels.length <= 1) return 1
  const bodies = labels.map((lb) => optBody(it, lb))
  // `.sheet__opts` 有 `margin-left: 1.6em`，可用宽要扣掉
  const avail = contentW.value - 1.6 * fontPx.value
  // 首帧还没测到宽度：先按 2 列渲染，`measure()` 一回来就重算
  if (avail <= 0) return 2
  const U = avail / fontPx.value
  if (bodies.some((b) => b.includes('```') || b.includes('\n'))) {
    // 多行/代码选项：按最长单行宽度判断是否放得下 2 列（给「A.」与代码框边距留 4.5 字宽）
    const fits2 = bodies.every((b) => maxLineUnits(b) + 4.5 <= U / 2 + 0.01)
    return fits2 ? 2 : 1
  }
  const fulls = labels.map((lb) => optText(lb, optBody(it, lb)))
  const fits = (n: number): boolean => fulls.every((t) => textUnits(t) <= U / n + 0.01)
  if (fits(4)) return 4
  if (fits(2)) return 2
  return 1
}

/**
 * 原题排了几列：把选项图的 `bbox_px` 中心按 x 聚类。
 * 200dpi 页图上同一列的框中心只差几像素，相邻两列至少差半个图宽。
 * 返回 0 = 读不出来（老数据没有 `bbox_px`），由调用方兜底。
 */
function originalCols(it: IngestItem, labels: string[]): number {
  const g = figsOf(it.id)
  const xs: number[] = []
  for (const lb of labels) {
    for (const r of g.byLabel[lb] ?? []) {
      const b = r.f.bbox_px
      if (!Array.isArray(b) || b.length < 4) continue
      const x1 = Number(b[0])
      const x2 = Number(b[2])
      if (!Number.isFinite(x1) || !Number.isFinite(x2)) continue
      xs.push((x1 + x2) / 2)
    }
  }
  if (xs.length < 2) return 0
  xs.sort((a, b) => a - b)
  let cols = 1
  for (let i = 1; i < xs.length; i += 1) {
    if (xs[i] - xs[i - 1] > 40) cols += 1
  }
  return cols
}

/**
 * 选项列数（模板唯一入口）。
 *
 * ★ 纯文字 → `textCols`（与导出同算法）。
 * ★ 带图 → 还要过一遍 `originalCols`（原题排了几列），两者**取小的**：
 *   文字要放得下，图也要按原题那样排。图的大小是**印出来的大小**，
 *   跟选项文字宽度没关系 —— `textUnits('A.')` 恒为 1.5，只看文字口径
 *   会把两排两列的原题排成一排四个缩略图（2026-11-10 真机缺陷）。
 * ★ 读不出原题布局（老数据没有 `bbox_px`）→ 2 列：A4 上四张选项图
 *   最常见的就是两排两列。
 * ★ **不给窄栏单独降列数**：窄栏里 4 列每格只有 ~70px，看着小，但那正是
 *   「印在 A4 上一排四个」的样子；要看清楚是双击进放大窗的事。
 *   为了让窄栏好看而在预览里改列数，就等于把「印出来像不像样」这个
 *   唯一用途改掉了。
 */
function optionCols(it: IngestItem): number {
  if (it.option_layout === '1x4') return 4
  if (it.option_layout === '2x2') return 2
  if (it.option_layout === '1x1') return 1
  const labels = optionLabels(it)
  const n = labels.length
  if (n <= 1) return 1
  const g = figsOf(it.id)
  const withFig = labels.filter((lb) => (g.byLabel[lb] ?? []).length > 0)
  const byText = textCols(it, labels)
  if (!withFig.length) return byText
  const orig = originalCols(it, labels)
  if (orig >= 4 && withFig.length === 4) return 4
  return orig > 0 ? Math.min(byText, orig) : Math.min(byText, 2)
}


// ══════════════════════════════════════════════════════════════
//  配图：分组口径 + 取图
// ══════════════════════════════════════════════════════════════
type FigRow = IngestItem['figures'][number]
interface FigRef { f: FigRow; idx: number }

/** 选项图判据（与 `layout.py:1313` 同一句话，别改成白名单） */
function isOptionFig(f: FigRow): boolean {
  return String(f.attach_point || 'STEM').toUpperCase().startsWith('OPTION')
}

/**
 * 选项图的分组：按 `attach_point` 的末尾字母落到对应选项。
 * `OPTION_A` → `A`；`OPTION`（没字母）→ 归不了的，退回选项块之后。
 * 字母在本题选项里不存在（数据脏）也算归不了 —— 不许悄悄丢。
 */
function optFigLabel(f: FigRow): string {
  const pt = String(f.attach_point || '').toUpperCase()
  const m = /^OPTION_?([A-Z])$/.exec(pt)
  return m ? m[1] : ''
}

interface FigGroup {
  stem: FigRef[]
  opt: FigRef[]
  byLabel: Record<string, FigRef[]>
  /** 整题的小问图：`SUB_n` → 第 n 问下面（2026-11-16 · V-163） */
  bySub: Record<number, FigRef[]>
  loose: FigRef[]
}

const EMPTY_FIGS: FigGroup = {
  stem: [], opt: [], byLabel: {}, bySub: {}, loose: [],
}

/** 小问图判据（与后端 `attach_point.startswith("SUB_")` 同一句话） */
function isSubFig(f: FigRow): boolean {
  return String(f.attach_point || '').toUpperCase().startsWith('SUB_')
}

/** `SUB_3` → 3；认不出序号返回 0（调用方按「归不了位」处理，不丢图）。 */
function subFigNo(f: FigRow): number {
  const pt = String(f.attach_point || '').toUpperCase()
  const m = /^SUB_(\d+)$/.exec(pt)
  return m ? Number(m[1]) : 0
}

/** 按题分组。用 computed 缓存：模板里每题要两次（题干图 / 选项图） */
const figGroups = computed(() => {
  const m = new Map<number, FigGroup>()
  for (const it of props.items) {
    const g: FigGroup = {
      stem: [], opt: [], byLabel: {}, bySub: {}, loose: [],
    }
    // ★★ 用 `optionLabels()` 而不是 `it.options`：纯图片选项题的 `options`
    //   是空的，字母只在挂载点上。按 `options` 判 → 四个字母全「不存在」→
    //   四张图全退到兜底块（一列堆着，且格子里没有图）。
    const labels = new Set(optionLabels(it))
    // ★ 没有选项块（判断题/填空题）时**不能**按字母归格：格子根本不存在，
    //   归进去就是图静默消失。全走兜底块（落在题干后，与 `layout.py:1385` 同）。
    const hasOptBlock = showOptions(it)
    // ★ 小问图要落到第 n 问下面；号比小问数大（历史脏数据）时挂到最后
    //   一问之后 —— 与后端 `PAPER.SUB_FIGURE_NO_MATCH` 的处置一致（不丢图）。
    const subs = it.sub_questions ?? []
    const subsMax = subs.reduce((mx, s) => {
      const no = Number(s.no) || 0
      return no > mx ? no : mx
    }, 0)
    ;(it.figures ?? []).forEach((f, idx) => {
      if (isOptionFig(f)) {
        g.opt.push({ f, idx })
        const lb = optFigLabel(f)
        if (!hasOptBlock || !lb || !labels.has(lb)) {
          g.loose.push({ f, idx })
          return
        }
        const arr = g.byLabel[lb] ?? (g.byLabel[lb] = [])
        arr.push({ f, idx })
        return
      }
      // ★ 小问图**不再并进题干图**：并进去的表现是「导出的卷子上图在第 2 问
      //   下面、预览里却在材料下面」—— 预览比导出少拆一层，老师会按预览判
      //   「排得对」，打印出来才发现不对。
      if (isSubFig(f) && subsMax > 0) {
        const no = subFigNo(f)
        const key = no && no <= subsMax ? no : subsMax
        const arr = g.bySub[key] ?? (g.bySub[key] = [])
        arr.push({ f, idx })
        return
      }
      g.stem.push({ f, idx })
    })
    m.set(it.id, g)
  }
  return m
})
function figsOf(id: number): FigGroup {
  return figGroups.value.get(id) ?? EMPTY_FIGS
}
/** 某个选项自己的图 */
function optFigsOf(it: IngestItem, label: string): FigRef[] {
  return figsOf(it.id).byLabel[label.toUpperCase()] ?? []
}
/** 某个小问自己的图（`SUB_n`） */
function subFigsOf(it: IngestItem, no: number | string): FigRef[] {
  return figsOf(it.id).bySub[Number(no) || 0] ?? []
}
/**
 * 材料段能渲染的图：题干图 + 兜底图。
 * ★ 材料段没有选项块，挂在它上面的 `OPTION_*` 图会走兜底 —— 这里不渲染
 *   就是静默丢图（别的题分支里有兜底块，只有材料段没有）。
 */
function materialFigs(it: IngestItem): FigRef[] {
  const g = figsOf(it.id)
  return g.stem.concat(g.loose)
}

/**
 * 配图在卷面上的大小（2026-11-10 需求 1）。
 *
 * ★ 语义与导出**同一个**：`display_scale` 相对原尺寸，1.0 = 100%。
 *   `layout.figure_geometry` 算的是 `min(版心宽, 原尺寸 × scale)`，
 *   所以这里用 `zoom` 缩放渲染尺寸，同时把 `max-width` 反比放大 ——
 *   否则 150% 的图会被 `max-width:100%` 直接夹回去，「调大」看起来没反应。
 * ★ 选项图（`.is-opt`）**不套**：它的大小由选项格决定，再叠一层缩放会让
 *   同一排四个选项图大小不一 —— 而老师调大小的诉求只在题干图/材料图上。
 */
function figSize(f: IngestItem['figures'][number]): Record<string, string> {
  const s = Number(f?.display_scale ?? 1)
  if (!Number.isFinite(s) || s <= 0 || Math.abs(s - 1) < 1e-6) return {}
  return { zoom: String(s), maxWidth: `${(100 / s).toFixed(2)}%` }
}

/** blob URL 池，键 = `${itemId}:${figures 下标}`（下标就是取图端点的 index） */
const urls = ref<Record<string, string>>({})
/** 取图失败（含 404）：要显式印「配图缺失」，不能留白 */
const failed = ref<Record<string, boolean>>({})
const loading = new Set<string>()

function figKey(it: IngestItem, idx: number): string {
  return `${it.id}:${idx}`
}

/**
 * 取图。`fetchFigureBlob(itemId, index)` 是校对页既有出口，
 * 走 `/ingest/items/{id}/figures/{index}/` —— **不要**改成拼
 * `/media/assets/{asset_id}/content/`：那个端点只认机构内的裸 id，
 * 跨机构读图有专门的 `/media/public-figures/…`，出图路径只能由后端给。
 */
async function ensureFigure(it: IngestItem, idx: number): Promise<void> {
  const k = figKey(it, idx)
  if (urls.value[k] || failed.value[k] || loading.has(k)) return
  loading.add(k)
  try {
    urls.value[k] = await fetchFigureBlob(it.id, idx)
  } catch {
    failed.value[k] = true
  } finally {
    loading.delete(k)
  }
}

async function ensureSharedAsset(aid: number): Promise<void> {
  const k = `asset:${aid}`
  if (urls.value[k] || failed.value[k] || loading.has(k)) return
  loading.add(k)
  try {
    urls.value[k] = await fetchAssetBlob(aid)
  } catch {
    failed.value[k] = true
  } finally {
    loading.delete(k)
  }
}

/** 并发上限 6：一屏几十道题时逐个排队会把列表拖成长空白 */
const CONCURRENCY = 6

async function loadMissing(): Promise<void> {
  const tasks: Array<() => Promise<void>> = []
  const seenAssets = new Set<number>()
  for (const it of props.items) {
    ;(it.figures ?? []).forEach((_, idx) => {
      tasks.push(() => ensureFigure(it, idx))
    })
    const sm = it.shared_material
    const smIds = sm?.asset_ids?.length ? sm.asset_ids : (sm?.asset_id ? [sm.asset_id] : [])
    for (const aid of smIds) {
      if (!seenAssets.has(aid)) {
        seenAssets.add(aid)
        tasks.push(() => ensureSharedAsset(aid))
      }
    }
  }
  let cursor = 0
  const workers = Array.from(
    { length: Math.min(CONCURRENCY, tasks.length) },
    async () => {
      while (cursor < tasks.length) {
        const job = tasks[cursor]
        cursor += 1
        await job()
      }
    },
  )
  await Promise.all(workers)
}

function revokeAll(): void {
  for (const u of Object.values(urls.value)) URL.revokeObjectURL(u)
  urls.value = {}
  failed.value = {}
}

/**
 * 监听 `items` 的**内容签名**而不是引用：
 * 换筛选、切模式都会换数组引用，但改配图归属只会改 `figures` 数组内容
 * —— 后者也必须重取，否则「刚确认完的图」在卷面上还是旧的那张。
 * 签名里带 `asset_id` 也顺带处理了「拆分/合并后下标漂移」。
 */
watch(
  () => props.items
    .map((it) => `${it.id}:${(it.figures ?? [])
      .map((f) => f.asset_id).join(',')}`)
    .join('|'),
  () => {
    // ★ 先撤销再重取：不撤销就是每切一次模式泄漏一批 blob，
    //   一节课下来能攒到几十 MB，而现象只有「越用越卡」。
    revokeAll()
    void loadMissing()
  },
  { immediate: true },
)

onBeforeUnmount(revokeAll)

/** 图的悬浮说明：只给 `title`，不印在纸面上（纸面只该有图本身） */
function figTitle(it: IngestItem, r: FigRef): string {
  const pt = String(r.f.attach_point || 'STEM').toUpperCase()
  // ★ 小问图要说出「第几问」：只说「题干配图」会让老师以为它挂错了
  //   （尤其在小问下面看到一张图、悬浮提示却说题干）。
  const where = pt.startsWith('OPTION')
    ? `选项 ${pt.slice(-1)} 配图`
    : pt.startsWith('SUB_')
      ? `第 ${pt.slice(4)} 问配图`
      : '题干配图'
  // ★ 归属是猜的（`needs_review` 且没人工确认）要能看出来：
  //   卷面上它的位置可能就是错的，而照片本身看不出这件事。
  const flag = r.f.needs_review && !r.f.confirmed_at ? ' · 归属待确认' : ''
  return `第 ${it.seq} 题${where}${flag}`
}

const sheetScale = ref<number>(props.scale || 1)
const showAnswers = ref(false)

function groupHeaderFor(idx: number): string {
  const it = props.items[idx]
  if (!it || it.kind === 'group') return ''
  const gt = String(it.group_title || '').trim()
  if (!gt) return ''
  for (let i = idx - 1; i >= 0; i--) {
    const prev = props.items[i]
    if (prev.kind === 'group') continue
    return String(prev.group_title || '').trim() === gt ? '' : gt
  }
  return gt
}

function sharedMaterialTextFor(idx: number): string {
  const it = props.items[idx]
  if (!it || it.kind === 'group') return ''
  const mat = String(it.shared_material?.text || it.shared_material?.prompt || '').trim()
  if (!mat) return ''
  for (let i = idx - 1; i >= 0; i--) {
    const prev = props.items[i]
    if (prev.kind === 'group') continue
    const prevMat = String(prev.shared_material?.text || prev.shared_material?.prompt || '').trim()
    return prevMat === mat ? '' : mat
  }
  return mat
}

function sharedMaterialAssetsFor(idx: number): number[] {
  const it = props.items[idx]
  if (!it || it.kind === 'group') return []
  const sm = it.shared_material
  if (!sm) return []
  const ids = sm.asset_ids?.length ? sm.asset_ids : (sm.asset_id ? [sm.asset_id] : [])
  if (!ids.length) return []
  const key = ids.join(',')
  for (let i = idx - 1; i >= 0; i--) {
    const prev = props.items[i]
    if (prev.kind === 'group') continue
    const psm = prev.shared_material
    const pids = psm?.asset_ids?.length ? psm.asset_ids : (psm?.asset_id ? [psm.asset_id] : [])
    return pids.join(',') === key ? [] : ids
  }
  return ids
}
function isAccountingOption(body: string): boolean {
  return body.includes('\n') && /借\s*[:：]/.test(body) && /贷\s*[:：]/.test(body)
}

function isCodeBlockOption(body: string): boolean {
  return (body.includes('```') || body.includes('\n')) && !isAccountingOption(body)
}

const rootStyle = computed(() => ({
  fontSize: `${13 * sheetScale.value}px`,
  // 图高上限跟着字号倍率走：窄栏里 300px 的图会把半屏吃掉
  '--fig-max': `${Math.round(300 * sheetScale.value)}px`,
}))
</script>

<template>
  <div ref="rootRef" class="sheet" :class="{ 'is-sheet': sheet }" :style="rootStyle">
    <div v-if="sheet" class="sheet__bar">
      <div class="sheet__bar-left">
        <button
          v-for="s in [0.85, 1, 1.15]"
          :key="s"
          type="button"
          class="sheet__sbtn"
          :class="{ 'is-on': Math.abs(sheetScale - s) < 0.02 }"
          @click="sheetScale = s"
        >
          {{ Math.round(s * 100) }}%
        </button>
      </div>
      <label class="sheet__ans-toggle">
        <input v-model="showAnswers" type="checkbox" />
        <span>显示答案与解析</span>
      </label>
    </div>

    <div v-for="(it, itIdx) in items" :key="it.id" class="sheet__q"
      :class="{ 'is-material': it.kind === 'group',
                'is-active': activeId != null && activeId === it.id }"
      :aria-current="activeId === it.id ? 'true' : undefined"
      @click="emit('pick', it)"
      @dblclick="emit('zoom', it)">
      <!-- 材料段：不带题号，整段左对齐（卷面上是「阅读下列材料」那种附录块） -->
      <template v-if="it.kind === 'group'">
        <div class="sheet__material">
          <MathText v-if="stemHasMath(it.stem_text)" :source="it.stem_text"
            mode="text" tag="span" />
          <template v-else>{{ it.stem_text }}</template>
        </div>
        <!-- 材料图跟着材料走（`MATERIAL` 不以 OPTION 开头 → 题干图那一支）；
             材料段上的 `OPTION_*` 图也在这一块（见 `materialFigs`）。 -->
        <div v-if="materialFigs(it).length" class="sheet__figs">
          <template v-for="r in materialFigs(it)" :key="r.idx">
            <img v-if="urls[figKey(it, r.idx)]" class="sheet__figimg"
              :style="figSize(r.f)"
              :src="urls[figKey(it, r.idx)]" :title="figTitle(it, r)"
              :alt="`第 ${it.seq} 段材料配图`" loading="lazy" />
            <span v-else-if="failed[figKey(it, r.idx)]"
              class="sheet__figmiss">［配图缺失］</span>
            <span v-else class="sheet__figwait">配图载入中…</span>
          </template>
        </div>
      </template>

      <template v-else>
        <h3 v-if="groupHeaderFor(itIdx)" class="sheet__gtitle">{{ groupHeaderFor(itIdx) }}</h3>
        <div
          v-if="sharedMaterialTextFor(itIdx) || sharedMaterialAssetsFor(itIdx).length"
          class="sheet__material"
        >
          <MathText
            v-if="sharedMaterialTextFor(itIdx) && stemHasMath(sharedMaterialTextFor(itIdx))"
            :source="sharedMaterialTextFor(itIdx)"
            mode="text"
            tag="span"
          />
          <template v-else-if="sharedMaterialTextFor(itIdx)">{{ sharedMaterialTextFor(itIdx) }}</template>
          <div v-if="sharedMaterialAssetsFor(itIdx).length" class="sheet__figs">
            <template v-for="aid in sharedMaterialAssetsFor(itIdx)" :key="aid">
              <img v-if="urls[`asset:${aid}`]" class="sheet__figimg"
                :src="urls[`asset:${aid}`]" alt="共用资料配图" loading="lazy" />
            </template>
          </div>
        </div>
        <div
          class="sheet__stem-wrap"
          :class="{ 'is-fig-right': resolveFigureLayout(it.figure_layout) === 'right' && figsOf(it.id).stem.length > 0 }"
        >
          <div class="sheet__stem">
            <span class="sheet__no">{{ it.seq }}.</span>
            <MathText v-if="stemHasMath(it.stem_text)" :source="it.stem_text"
              mode="text" tag="span" class="sheet__text" />
            <span v-else class="sheet__text">{{ it.stem_text || '（无题干）' }}</span>
          </div>

          <!-- 题干图：题干之后、选项之前，版心居中（`layout.py:1311` 的 stem_figs） -->
          <div
            v-if="figsOf(it.id).stem.length"
            class="sheet__figs"
            :class="{
              'is-right': resolveFigureLayout(it.figure_layout) === 'right',
              'is-grid2': resolveFigureLayout(it.figure_layout) === 'grid2',
            }"
          >
            <template v-for="r in figsOf(it.id).stem" :key="r.idx">
              <img v-if="urls[figKey(it, r.idx)]" class="sheet__figimg"
                :style="figSize(r.f)"
                :src="urls[figKey(it, r.idx)]" :title="figTitle(it, r)"
                :alt="`第 ${it.seq} 题配图`" loading="lazy" />
              <span v-else-if="failed[figKey(it, r.idx)]"
                class="sheet__figmiss">［配图缺失］</span>
              <span v-else class="sheet__figwait">配图载入中…</span>
            </template>
          </div>
        </div>

        <div v-if="showOptions(it)" class="sheet__opts"
          :style="{ gridTemplateColumns: `repeat(${optionCols(it)}, minmax(0, 1fr))` }">
          <div v-for="lb in optionLabels(it)" :key="lb" class="sheet__opt"
            :class="{ 'is-fig': optFigsOf(it, lb).length > 0 && !optBody(it, lb) }">
            <div class="sheet__optline">
              <template v-if="isAccountingOption(optBody(it, lb))">
                <div class="sheet__optacct">
                  <span class="sheet__optlbl">{{ lb }}.</span>
                  <MathText :source="optBody(it, lb)" mode="text" tag="div" class="sheet__optacct-body" />
                </div>
              </template>
              <template v-else-if="isCodeBlockOption(optBody(it, lb))">
                <div class="sheet__optcode">
                  <span class="sheet__optlbl">{{ lb }}.</span>
                  <MathText :source="optBody(it, lb)" mode="text" tag="div" class="sheet__optcode-body" />
                </div>
              </template>
              <MathText v-else-if="hasRichFormatting(optBody(it, lb))"
                :source="optText(lb, optBody(it, lb))" mode="text" tag="span" />
              <span v-else>{{ optText(lb, optBody(it, lb)) }}</span>
            </div>
            <!-- 选项图是**这一格的一部分**：`OPTION_A` 的图就在 A 格里。
                 `minmax(0,1fr)` 的网格会让 2 列 = 两排两列、4 列 = 一排四个，
                 列数由 `optionCols()` 按原题布局（或文字宽）定。
                 ★ 带图的格子用横向 flex：字母在图的左边，与原卷 `A. ▣` 同形。 -->
            <div v-if="optFigsOf(it, lb).length" class="sheet__optfigs">
              <template v-for="r in optFigsOf(it, lb)" :key="r.idx">
                <img v-if="urls[figKey(it, r.idx)]" class="sheet__figimg is-opt"
                  :src="urls[figKey(it, r.idx)]" :title="figTitle(it, r)"
                  :alt="`第 ${it.seq} 题选项 ${lb} 配图`" loading="lazy" />
                <span v-else-if="failed[figKey(it, r.idx)]"
                  class="sheet__figmiss">［配图缺失］</span>
                <span v-else class="sheet__figwait">配图载入中…</span>
              </template>
            </div>
          </div>
        </div>

        <!-- 归不了位的选项图：没有字母后缀、或字母在本选项里不存在。
             **不丢**，退回选项块之后逐张放（判断题/填空题也走这里）。 -->
        <div v-if="figsOf(it.id).loose.length" class="sheet__figs">
          <template v-for="r in figsOf(it.id).loose" :key="r.idx">
            <img v-if="urls[figKey(it, r.idx)]" class="sheet__figimg"
              :style="figSize(r.f)"
              :src="urls[figKey(it, r.idx)]" :title="figTitle(it, r)"
              :alt="`第 ${it.seq} 题选项配图`" loading="lazy" />
            <span v-else-if="failed[figKey(it, r.idx)]"
              class="sheet__figmiss">［配图缺失］</span>
            <span v-else class="sheet__figwait">配图载入中…</span>
          </template>
        </div>

        <!-- 整题的小问：卷面上是 `（1）` 起、挂在材料题干下面。
             ★ 每问的图（`SUB_n`）就印在**这一问**下面（2026-11-16 · V-163）：
               与 `layout.py` 的「材料 → 材料图 →（问 → 图）× N」逐块对齐。 -->
        <div v-if="it.sub_questions?.length" class="sheet__subs">
          <div v-for="s in it.sub_questions" :key="s.no" class="sheet__sub">
            <span class="sheet__subno">（{{ s.no }}）</span>
            <MathText v-if="hasRichFormatting(s.stem_text)"
              :source="s.stem_text" mode="text" tag="span" />
            <span v-else>{{ s.stem_text || '（无题干）' }}</span>
            <!-- 小问**没有文字**也照样印它的图（看图作答的制图题常态） -->
            <div v-if="subFigsOf(it, s.no).length" class="sheet__figs is-sub">
              <template v-for="r in subFigsOf(it, s.no)" :key="r.idx">
                <img v-if="urls[figKey(it, r.idx)]" class="sheet__figimg"
                  :style="figSize(r.f)"
                  :src="urls[figKey(it, r.idx)]" :title="figTitle(it, r)"
                  :alt="`第 ${it.seq} 题第 ${s.no} 问配图`" loading="lazy" />
                <span v-else-if="failed[figKey(it, r.idx)]"
                  class="sheet__figmiss">［配图缺失］</span>
                <span v-else class="sheet__figwait">配图载入中…</span>
              </template>
            </div>
          </div>
        </div>
        <div v-if="showAnswers && (it.answer_raw || it.explanation)" class="sheet__ans-box">
          <span v-if="it.answer_raw"><b>答案：</b>{{ it.answer_raw }}</span>
          <span v-if="it.explanation"><b>解析：</b>{{ it.explanation }}</span>
        </div>
      </template>
    </div>

    <p v-if="!items.length" class="sheet__empty">没有可预览的题目</p>
  </div>
</template>

<style scoped>
/* 卷面观感：衬线字体 + 舒展行距。★ 用 `Songti`/`SimSun` 而不是全站默认的
   无衬线 —— 老师判断「印出来像不像样」看的就是字形，换掉就不像卷子了。 */
.sheet {
  font-family: "Songti SC", "SimSun", "Noto Serif CJK SC", serif;
  line-height: 1.75;
  color: var(--zf-text-primary);
}
.sheet.is-sheet {
  /* 放大窗里给一层纸：白色底 + 轻描边，边界就是「一页纸」的暗示 */
  max-width: 840px;
  margin: 0 auto;
  background: var(--zf-bg-surface);
  padding: 28px 36px;
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  box-shadow: 0 1px 3px rgb(0 0 0 / 6%);
}
.sheet__bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-bottom: 12px;
  margin-bottom: 14px;
  border-bottom: 1px solid var(--zf-border-subtle);
  font-family: var(--zf-font-sans);
  font-size: 12px;
}
.sheet__bar-left {
  display: flex;
  gap: 6px;
}
.sheet__sbtn {
  border: 1px solid var(--zf-border);
  background: var(--zf-bg-surface);
  color: var(--zf-text-secondary);
  border-radius: var(--zf-radius-xs);
  padding: 2px 8px;
  cursor: pointer;
}
.sheet__sbtn.is-on {
  background: var(--zf-brand);
  border-color: var(--zf-brand);
  color: var(--zf-text-inverse);
}
.sheet__ans-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--zf-text-secondary);
  cursor: pointer;
}
.sheet__gtitle {
  margin: 14px 0 6px;
  font-size: 1.08em;
  font-weight: 700;
  color: var(--zf-text-primary);
}
.sheet__ans-box {
  margin: 4px 0 4px 1.6em;
  padding: 6px 10px;
  background: var(--zf-bg-subtle);
  border-radius: var(--zf-radius-xs);
  font-family: var(--zf-font-sans);
  font-size: 0.9em;
  color: var(--zf-text-secondary);
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.sheet__q {
  padding: 4px 0;
  cursor: pointer;
  border-radius: var(--zf-radius-sm, 4px);
}
.sheet__q + .sheet__q { margin-top: 6px; }
.sheet__q:hover { background: var(--zf-bg-hover); }
/* 当前校对的那道题：左侧一道品牌色竖条 + 淡底。
   ★ 不用外框：卷面上加方框会让人以为「这道题被框选了」，
     而这里表达的只是「右侧正在改它」。 */
.sheet__q.is-active {
  background: var(--zf-brand-subtle);
  box-shadow: inset 3px 0 0 var(--zf-brand);
}
.sheet__stem { display: block; }
.sheet__no {
  font-weight: 700;
  margin-right: 4px;
}
.sheet__text { white-space: pre-wrap; }
.sheet__material {
  padding: 6px 8px;
  border-left: 2px solid var(--zf-border);
  color: var(--zf-text-secondary);
  white-space: pre-wrap;
}
/* 配图：与题干/选项同处一栏，**版心居中**（`layout.py` 的 x_mm 就是居中算的）。
   ★ 不给左缩进 `1.6em`：导出时图是在整个版心宽度里居中的，不是缩进后的宽度，
     给了缩进会往右偏半个题号宽 —— 单看预览察觉不到，对着导出一比就看得见。 */
.sheet__figs {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  margin: 6px 0 4px;
}
/* 小问自己的图（`SUB_n`）：贴在**该小问文字下面**，仍按版心居中。
   ★ 与题干图的唯一差别是不带上面那条 6px 外边距 —— 小问行距本来就紧，
     再加一段空白会让「图属于上一问还是下一问」看不出边界。 */
.sheet__stem-wrap.is-fig-right {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(120px, 34%);
  column-gap: 14px;
  align-items: start;
}
.sheet__figs.is-right {
  margin: 0;
}
.sheet__figs.is-grid2 {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  justify-items: center;
  gap: 8px 12px;
}
.sheet__figs.is-sub { margin: 3px 0 2px; }
.sheet__figimg {
  /* `max-height` 跟着 `scale` 走（`--fig-max` 由 rootStyle 给）：
     窄栏里 300px 的竖长图会把半屏吃掉，老师就看不到上下文了 */
  display: block;
  max-width: 100%;
  max-height: var(--fig-max, 300px);
  /* `contain` 而不是 `cover`：裁掉的是卷面上会印出来的内容，
     预览里裁图等于骗人 */
  object-fit: contain;
  border-radius: var(--zf-radius-sm, 4px);
}
/* 取不到图 ≠ 没这张图。导出会印「［配图缺失］」，这里印同一句话。 */
.sheet__figmiss,
.sheet__figwait {
  display: block;
  padding: 6px 10px;
  font-size: .9em;
  color: var(--zf-text-tertiary);
  border: 1px dashed var(--zf-border);
  border-radius: var(--zf-radius-sm, 4px);
}
/* 选项：`A. 内容` 多列网格（列数由 `optionCols()` 定：纯文字照抄导出 4→2→1，
   带图则与原题 `bbox_px` 的列数取小）。
   `min-width: 0` 防止长选项把列撑破。 */
.sheet__opts {
  display: grid;
  gap: 2px 18px;
  margin: 2px 0 2px 1.6em;
}
/* ★ `align-items: start`：带图的格子会被右邻的图撑高，选项文字不该跟着
   沉到底部 —— 那会让「A 在哪」重新变得可疑。 */
.sheet__opt {
  min-width: 0;
  align-self: start;
}
.sheet__optline { min-width: 0; }
.sheet__optacct {
  display: flex;
  align-items: flex-start;
  gap: 6px;
}
.sheet__optlbl {
  flex-shrink: 0;
  line-height: 1.65;
}
.sheet__optacct-body {
  flex: 1 1 auto;
  min-width: 0;
}
.sheet__optcode {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  min-width: 0;
  width: 100%;
}
.sheet__optcode-body {
  flex: 1 1 auto;
  min-width: 0;
}
.sheet__optcode-body :deep(.zf-code-block) {
  margin: 0;
  padding: 6px 9px;
  font-size: 12px;
  line-height: 1.45;
}
/* 选项图：***跟着它自己那一格***，不占别的格子的位置。
   列宽由网格决定，所以 4 列时四张图自然排成一排四个、2 列时两排两列。 */
.sheet__optfigs {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  align-items: flex-start;
  gap: 3px;
  margin-top: 3px;
}
/* ★ 纯图片选项（选项文字为空）：字母与图**同一行**，与原卷 `A. ▣` 同形。
   字母占一整行会把两排两列排成四段，行距虚高。
   ★ 有文字的选项**不套这个**：那时图属于「这个选项的内容」，
     排在文字下面、格内居中 —— 挤到文字右边会把文字列挤窄。
   ★★ 用 grid 而不是「flex + `flex:1 1 auto`」：`<img>` 的 `max-width:100%`
     是相对**父盒**算的，父盒若是 auto 宽度的 flex item，百分比就成了
     不确定值 → 浏览器按 0 算，四张图全变成 0 宽（图在、但看不见）。
     `minmax(0, 1fr)` 给出**确定**的列宽，百分比才有地方落。 */
.sheet__opt.is-fig {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  column-gap: 4px;
  align-items: start;
}
.sheet__opt.is-fig .sheet__optline { grid-column: 1; }
.sheet__opt.is-fig .sheet__optfigs {
  grid-column: 2;
  min-width: 0;
  margin-top: 0;
  /* 图紧跟着字母往右排，不居中 —— 居中会让字母与图之间出现一道
     随列宽变化的空隙，看着像「字母配错了图」 */
  justify-content: flex-start;
}
/* 选项格里的图比题干图矮一档：题干图是「题的主角」，
   选项图只要看得出是什么就行；不压高一格会把选项行拉得比题干还高。 */
.sheet__figimg.is-opt {
  max-height: calc(var(--fig-max, 300px) * .6);
}
.sheet__subs { margin: 4px 0 0 1.6em; }
.sheet__sub { margin-top: 2px; }
.sheet__subno { margin-right: 2px; }
.sheet__empty {
  margin: 0;
  font-family: var(--zf-font-sans);
  font-size: var(--zf-text-sm);
  color: var(--zf-text-tertiary);
}
</style>
