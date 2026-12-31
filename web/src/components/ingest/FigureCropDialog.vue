<script setup lang="ts">
/**
 * 裁剪配图对话框（V-100）—— 把一张合成图里的几个小图拆出来，分别挂到题干 / A~D。
 *
 * ★★ 为什么需要它：
 *   四选项图（一张图里并排四个小图）被识别成**一张**之后，老师没有任何
 *   手段拆开 —— 后端只有「按一个框裁一张」和「搬已有的图」两个能力，
 *   刚裁出来的图既没有归属、也没法追加。于是这道四选一只能挂一张图。
 *
 * ★★ 交互为什么分两步（裁 → 看 → 挂）：
 *   裁得对不对，只有看了才知道。裁完直接绑等于让老师闭着眼睛提交，
 *   而挂错的图在题目详情里和挂对的长得一样。
 *
 * ★★ 几何一律交给后端：这里只把 `SelectionCanvas` 给的**页图 px**
 *   原样传上去。前端再做一次裁剪或换算，就会出现两套坐标口径。
 */
import { computed, nextTick, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

import * as I from '@/api/ingest'
import type { CroppedFigure, IngestItem } from '@/api/ingest'
import SelectionCanvas from '@/components/ingest/SelectionCanvas.vue'
import type { CanvasBox } from '@/components/ingest/SelectionCanvas.vue'
import { figureAttachLabel } from '@/utils/figureLabel'

const props = defineProps<{
  modelValue: boolean
  batchId: number
  item: IngestItem
  /** 本题的正确答案字母（A/B/C/D），用来默认正解；空表示还没填答案 */
  answerLabel?: string
  /**
   * 入口意图（A3 / A4 · 2026-11-04）。核对页侧栏有两个独立入口：
   * · `add`    = 面板头「添加」：**整页框选**，不预填，产出**新**素材；
   * · `adjust` = 某张图上的「调整」：跳到该图所在页、预填它的框，
   *              默认**不保留原图**（勾「保留原图」才变成追加）。
   * ★ 不给时退回旧行为（有图 → item，无图 → page），兼容别处调用。
   * ★ 两个入口的语义不同，**不许**再合并成一个复合按钮。
   */
  intent?: 'add' | 'adjust'
  /** `adjust` 要调整的那一张下标（0 起）。越界按 `page` 处理并提示。 */
  replaceIndex?: number | null
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'updated', item: IngestItem): void
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

/** 图形类型 / 视图种类 —— 与后端 `FigureType` / `ViewKind` 一一对应 */
const VIEW_KINDS = [
  { value: 'FRONT', label: '主视图' },
  { value: 'TOP', label: '俯视图' },
  { value: 'LEFT', label: '左视图' },
  { value: 'SECTION', label: '剖视图' },
  { value: 'AXONO', label: '轴测图' },
]
const FIGURE_TYPES = [
  { value: 'THREE_VIEW', label: '三视图' },
  { value: 'PART', label: '零件图' },
  { value: 'ASSEMBLY', label: '装配图' },
  { value: 'KINEMATIC', label: '机构简图' },
  { value: 'SECTION', label: '剖视图' },
  { value: 'TOLERANCE', label: '公差标注' },
  { value: 'PROCESS', label: '工艺流程图' },
]
/** 基础挂载点。★ 小问位（`SUB_n`）在 `mountPoints` 里按本题小问数动态追加。 */
const BASE_MOUNT_POINTS = [
  { value: 'STEM', label: '题干图' },
  { value: 'MATERIAL', label: '材料图' },
  { value: 'OPTION_A', label: '选项 A' },
  { value: 'OPTION_B', label: '选项 B' },
  { value: 'OPTION_C', label: '选项 C' },
  { value: 'OPTION_D', label: '选项 D' },
]

/**
 * 裁完可以挂到哪儿 —— 整题要能指定**第几问**（2026-11-16）。
 *
 * ★ 只列本题真实存在的小问：`SUB_7` 给一道只有 2 问的题，后端会 400。
 * ★ 与 `ImportView.vue` 的 `mountOptions()` 同一口径（两边都按
 *   `sub_questions` 生成、都用「第 N 问」文案）。两处各写一套的话，
 *   会出现「侧栏能选第 3 问、裁剪弹窗里没有」。
 */
const mountPoints = computed(() => {
  const subs = props.item?.kind === 'multi' ? (props.item.sub_questions ?? []) : []
  const subPoints = subs.map((s, i) => {
    const no = Number(s.no) || i + 1
    return { value: `SUB_${no}`, label: `第 ${no} 问` }
  })
  return [...BASE_MOUNT_POINTS, ...subPoints]
})

// ── 页图 ──
const pages = ref<number[]>([])
const pageNo = ref(1)
const pageImage = ref('')
const pageW = ref(0)
const pageH = ref(0)
const loading = ref(false)
const busy = ref(false)

// ── 打开模式（P4 · 2026-11-02）──
//
// ★★ 一个入口、两种模式，按「本题有没有已识别的图」自动决定：
//   · 有图 → `item`：跳到**这张图所在页**，用它的 bbox 预填选区，
//     并自动跑一次拼图切分建议（老师只需微调）；
//   · 无图 → `page`：不预填，停在题目所在页让老师手动框。
//
// ★ 为什么不是两个按钮：
//   「裁剪这张图」和「整页框选」对老师是同一件事 —— 都是「给这题配张图」。
//   分成两个按钮，老师得先判断自己该点哪个；而两个都点开的样子又几乎一样。
//   现在只有一个入口，模式由数据决定，顶部一条说明写清「为什么是这个模式」。
const mode = ref<'item' | 'page'>('page')
/** 多图时正在看第几张（0 起） */
const focusIdx = ref(0)

/**
 * 「这张素材没有页内坐标」——常驻提示的开关（2026-11-05）。
 *
 * ★ 与 `mode === 'page'` 不是一回事：`page` 也可能是老师**主动**切过去
 *   整页框选的。只有「本来该预填、但数据里没有坐标」才是问题，
 *   这时才需要一直挂一条说明，否则空白整页看起来就像界面坏了。
 */
const noCoord = ref(false)

/** 是不是「调整」入口（A4）。`add` 与未指定都按「加图」处理。 */
const isAdjustIntent = computed(() => props.intent === 'adjust')
/** 「调整」默认**不保留原图**（裁出来的是新图，原图从本题移除）；
 *  勾上「保留原图」才变成追加 */
const keepOriginal = ref(false)

/**
 * 「分割选项」的来源图 asset_id（第九轮）。
 *
 * ★★ 有它 = 这次提交是**一换多**：一个框切成 N 张挂到 OPTION_*，
 *   原拼图要从本题摘掉。与「替换一张」是两条路径，不能混：
 *   `attach_figures(replace_index=...)` 明令只允许 `figures` 长度为 1，
 *   拿它提交 4 张会被后端 400 顶回来（文案还是「一次只允许替换一张」，
 *   老师根本不知道是按钮走错了路）。
 *   所以这里走「先追加、挂成功后按 asset_id 删原图」——
 *   与 `OptionSplitDialog.commit()` 同一条顺序，理由也一样：
 *   反过来一旦挂失败就是「原图没了、新图没挂上」。
 *
 * ★ 为 null = 老师框的是**页上一块自由区域**（没有「来源图」可删），
 *   或还没分割过。此时退回原来的替换/追加语义。
 */
const splitFromAsset = ref<number | null>(null)

/** 真正走替换：adjust 入口 + 下标合法 + 没勾保留原图 + 不是一换多 */
const isReplace = computed(() => (
  isAdjustIntent.value
  && props.replaceIndex != null
  && props.replaceIndex >= 0
  && !keepOriginal.value
  && splitFromAsset.value == null
))

const figures = computed(() => props.item.figures ?? [])
const currentFigure = computed(() => figures.value[focusIdx.value] ?? null)

const sourceText = computed(() => {
  const f = currentFigure.value
  if (mode.value === 'item' && f) {
    const head = isAdjustIntent.value
      ? `正在调整第 ${(props.replaceIndex ?? 0) + 1} 张`
      : '这张图'
    return `${head} · 来自第 ${f.page} 页 · 原判为${figureAttachLabel(f.attach_point)}`
  }
  return isAdjustIntent.value
    ? '本题已经没有可调整的图 · 请在整页上框选'
    : '本题没有识别到配图 · 请在整页上框选'
})

// ── 框与裁好的图 ──
const boxes = ref<CanvasBox[]>([])
const pendingRects = ref<number[][]>([])
/** 每块的建议字母（C4）。`null` = 附近没找到字母，由老师手动指定。 */
const pendingLabels = ref<Array<string | null>>([])
/** 有几块没配到字母（`null` = 找不到证据，**不许**按顺序猜）。 */
const missingLabelCount = computed(
  () => pendingLabels.value.filter((x) => !x).length)
/** 裁出来的图。★ `page` 必须跟着走：挂上去之后「调整」要按
 *  页图 px 的 `rect` 预填框，缺 page 就只能给出一个孤立的框坐标。 */
const cropped = ref<Array<CroppedFigure & { url: string; attach_point: string
  page: number }>>([])

// ── 存进图库（可选）──
const toFamily = ref(false)
const family = ref({
  view_kind: 'FRONT',
  figure_type: 'THREE_VIEW',
  subject_shape: '',
  correct_label: '',
})

const submitting = ref(false)
/** 「分割选项」自己一个 loading：它与「裁剪」是两个后端动作，
 *  共用一个 busy 会让两个按钮同时转圈，老师分不清是哪一个在跑 */
const splitBusy = ref(false)

function revoke(url: string): void {
  if (url.startsWith('blob:')) URL.revokeObjectURL(url)
}

function resetLocal(): void {
  boxes.value = []
  pendingRects.value = []
  pendingLabels.value = []
  // ★ 裁出来的图清空时，「一换多」的来源也必须一起清：
  //   留着它会让下一次提交去删一张与本次无关的原图（删错了还不报错）。
  splitFromAsset.value = null
  cropped.value.forEach((c) => revoke(c.url))
  cropped.value = []
  boxes.value = []
}

/** 该从哪一页开始。有图 → 图所在页；无图 → 题目所在页。 */
function pickTargetPage(): number {
  const first = pages.value[0] ?? 1
  const want = mode.value === 'item'
    ? (currentFigure.value?.page ?? props.item.page ?? first)
    : (props.item.page ?? first)
  return pages.value.includes(want) ? want : first
}

async function loadPages(): Promise<void> {
  try {
    const res = await I.listPages(props.batchId)
    if (!res.rebuildable || !res.pages.length) {
      ElMessage.warning('这套卷没有页表（旧版本导入的），请重新上传原卷后再裁图')
      pages.value = []
      return
    }
    pages.value = res.pages.map((p) => p.page_no).filter((n) => n > 0)
    // ★★ P4：原来这里写死 `pages.value[0]`，于是「点裁剪」永远从第 1 页
    //   开始 —— 不管这张图其实在第 3 页。老师看到的是「跳到整卷预览」，
    //   而根因不在按钮，在这个初始视口。
    pageNo.value = pickTargetPage()
    await loadPage()
    if (mode.value === 'item') await prefillFromFigure()
  } catch (e) {
    ElMessage.error(`页列表加载失败：${(e as Error).message}`)
  }
}

const canvasRef = ref<InstanceType<typeof SelectionCanvas> | null>(null)

/**
 * B3 · 打开时把视口落到「这道题所在的位置」（不是永远第 1 页的顶端）。
 *
 * ★★ 位置从哪儿来，按优先级：
 *   1. 当前这张图的 `bbox_px`（最准 —— 它就是这张图在页上的框）；
 *   2. 题块自己的 `bbox_px`（本题没识别到图时，至少停在题所在处）；
 *   3. 都没有 → **显式降级**：停在第 1 页 + 适应宽度，
 *      并在 `console.warn` 里记一条「无位置信息」。
 *      ★ 不许假装定位过了 —— 「停在第 1 页」与「定位到本题」
 *      在界面上长得一模一样，只有日志能区分，
 *      而老师会以为是「定位功能坏了」。
 */
async function focusOnTarget(rect: number[] | null | undefined): Promise<void> {
  const want = rect ?? props.item.bbox_px ?? null
  if (!want || want.length !== 4) {
    console.warn(
      '[ingest] 配图页无位置信息，已降级到第 1 页 + 窗口档',
      { item: props.item.id, seq: props.item.seq, page: props.item.page },
    )
    canvasRef.value?.zoomFit()
    return
  }
  await canvasRef.value?.focusRect(want)
}

async function loadPage(): Promise<void> {
  loading.value = true
  try {
    const url = await I.fetchPageImage(props.batchId, pageNo.value)
    revoke(pageImage.value)
    pageImage.value = url
    const d = await I.getPage(props.batchId, pageNo.value)
    pageW.value = d.width
    pageH.value = d.height
    resetLocal()
    // ★ 换页后视口回到这张图/这道题所在处（B3）
    await nextTick()
    await focusOnTarget(currentFigure.value?.bbox_px ?? null)
  } catch (e) {
    ElMessage.error(`第 ${pageNo.value} 页加载失败：${(e as Error).message}`)
  } finally {
    loading.value = false
  }
}

/**
 * 用当前图的坐标预填画布（P4）。
 *
 * ★★ 这是「点裁剪跳到整卷预览」的第二半修法：修了初始页码之后，
 *   画布上还得**已经有那个框**，否则老师仍要在整页里自己找这张 415pt 宽的图。
 *
 * ★ 坐标用后端给的 `bbox_px`（200dpi 页图 px），不拿 `bbox`（PDF 点）
 *   自己乘 2.778 —— 前端换算 = 第二套坐标口径，迟早对不上。
 */
async function prefillFromFigure(): Promise<void> {
  const f = currentFigure.value
  if (!f) return
  const rect = Array.isArray(f.bbox_px) && f.bbox_px.length === 4
    ? f.bbox_px
    : null
  if (!rect) {
    // 老批次没有 px 坐标（`bbox_px` 是 2026-11-02 才补的）→ 退回整页框选。
    // ★ 不许拿 `bbox` 顶上：单位差 2.778 倍，框会落在页面 1/3 高处，
    //   老师以为「预填错了」，实际是「用错了单位」。
    //
    // ★★ 2026-11-05：以前只弹一条 toast（3 秒就没），然后整页框选。
    //   4392 第 5 题这种**连 pt 坐标都没有**的存量图（早期只有
    //   asset_id + attach_point），老师看到的就是「一张没有框的整页图」，
    //   会以为什么都没发生。改成常驻提示：这条一直显示，直到框出东西。
    noCoord.value = true
    ElMessage.warning('这张图没有可用坐标，已切到整页框选：请手动框住它')
    mode.value = 'page'
    return
  }
  noCoord.value = false
  pendingRects.value = [rect]
  pendingLabels.value = [null]
  boxes.value = [{ rect, label: '这张图', tone: 'figure' }]
  // ★ B3：视口落到这张图上（换页之后 loadPage 已经调过一次，
  //   但那时 `currentFigure` 可能还没切到这一张）。
  await focusOnTarget(rect)
  // 自动给切分建议：四图并排的拼图会立刻变成 4 个框，老师只需微调。
  // ★★ 但**已经切开的那一块**不再拆：它是从母图里切出来的单图
  //   （`auto_split` / `split_rect` 是切过的凭据，或者挂点本来就是
  //   `OPTION_A~H`）。对一张单图再跑一次「找空白带」，
  //   轻则给一堆无意义的框，重则把老师要调的**那一个框**换成三个 ——
  //   而这一步是打开弹窗时自动跑的，他连「为什么变成三个框」都看不到。
  const splitBefore = Boolean(
    f.auto_split || f.split_rect || /^OPTION_[A-H]$/.test(String(f.attach_point || '')))
  if (!splitBefore) await autoSplit(true)
}

/** 手动切到整页框选（保留当前页，清掉预填） */
function switchToPage(): void {
  mode.value = 'page'
  // 老师主动选的整页框选 → 这不再算「缺坐标」
  noCoord.value = false
  resetLocal()
}

/** 切回图片模式 / 换一张图 */
async function switchToItem(idx?: number): Promise<void> {
  if (!figures.value.length) return
  mode.value = 'item'
  const n = figures.value.length
  focusIdx.value = Math.min(Math.max(idx ?? focusIdx.value, 0), n - 1)
  const want = currentFigure.value?.page
  if (want && want !== pageNo.value && pages.value.includes(want)) {
    pageNo.value = want
    await loadPage()
  } else {
    resetLocal()
  }
  await prefillFromFigure()
}

/**
 * 弹窗**展开后**再对一次位（2026-11-05）。
 *
 * ★ 第一次 `focusOnTarget` 发生在 `loadPage()` 里，那时弹窗还在打开动画中，
 *   滚动容器 `clientHeight` 可能是 0 → `scrollTop` 落在 0，框跑到视口外，
 *   看起来就是「没有居中显示框选图片」。`opened` 之后尺寸才是定的。
 */
async function onDialogOpened(): Promise<void> {
  const rect = pendingRects.value[0]
  if (rect) await canvasRef.value?.focusRect(rect)
}

/**
 * 画布上拖动/缩放已有框后回填（2026-11-05）。
 *
 * ★ 只改**本地待提交**的矩形，不立刻打接口：老师可能连续挪几次，
 *   每一次都提交会生成一堆中间版本，而"调整"的语义是一次替换。
 *   真正落库仍在「裁剪并保存」那一下。
 * ★ `boxes` 与 `pendingRects` 必须同时改：前者是画面，后者是提交源，
 *   只改一个就会"看着对了、存下去还是旧的"。
 */
function onBoxUpdated(index: number, rect: number[]): void {
  const b = boxes.value[index]
  if (b) b.rect = [...rect]
  if (index < pendingRects.value.length) pendingRects.value[index] = [...rect]
}

function onSelect(rect: number[]): void {
  // 已经框出来了 → 「没有坐标，请手动框住它」这条不必再挂着
  noCoord.value = false
  pendingRects.value.push(rect)
  pendingLabels.value.push(null)
  boxes.value.push({
    rect,
    label: `框${pendingRects.value.length}`,
    tone: 'figure',
  })
}

function removePending(i: number): void {
  pendingRects.value.splice(i, 1)
  pendingLabels.value.splice(i, 1)
  boxes.value.splice(i, 1)
  boxes.value = boxes.value.map((b, k) => ({ ...b, label: `框${k + 1}` }))
}

/**
 * 自动识别拼图并拆块（C4）。
 *
 * ★★ 为什么不让老师一个个拖：四图并排的拼图，块与块之间只差几十像素，
 *   手拖必然有宽有窄，裁出来的四张图大小不一 —— 而「选项图大小不一」
 *   在版面里看起来就像印刷错误。
 *
 * ★ 识别结果是**建议**：填进画布后老师仍可删块、重拖。
 *   字母为空的块不会按顺序猜（缺 B 的拼图按顺序排会整排错位）。
 */
async function autoSplit(silent = false): Promise<void> {
  // ★★ 多框时**拒绝**，不再"整页重切"（第九轮）。
  //   原实现是 `length === 1 ? 框 : null` —— 框有两个时悄悄退回整页识别，
  //   成功分支还会 `boxes = []` 把老师刚拖/刚调的框全部冲掉。
  //   表现是「点了一下识别，我的框全没了」，而日志里一切正常。
  if (pendingRects.value.length > 1) {
    ElMessage.warning(
      `现在是 ${pendingRects.value.length} 个框：识别只对一个框用，`
      + '请先删到只剩一个，否则会按整页重切、把已调好的框冲掉')
    return
  }
  busy.value = true
  try {
    // 已经拖了一个框 → 只在这个框里找；没拖 → 整页找
    const rect = pendingRects.value.length === 1
      ? pendingRects.value[0] : null
    const res = await I.suggestMontage(props.batchId, {
      page: pageNo.value, rect,
    })
    if (!res.is_montage || !res.blocks.length) {
      // ★ `silent`：打开对话框时自动跑的那一次。此时「不像拼图」是正常结果
      //   （这张图本来就是一张完整示意图），弹个警告只会让人以为出错了。
      if (!silent) ElMessage.warning(res.reason || '这张图不像拼图，请手动拖框')
      return
    }
    boxes.value = []
    pendingRects.value = []
    pendingLabels.value = []
    for (const [i, b] of res.blocks.entries()) {
      pendingRects.value.push(b.rect)
      pendingLabels.value.push(b.label)
      boxes.value.push({
        rect: b.rect,
        label: b.label ? `${b.label}` : `框${i + 1}`,
        tone: 'figure',
      })
    }
    const missing = pendingLabels.value.filter((x) => !x).length
    if (!silent) {
      // ★★ 「有 N 块没找到字母」**不做成 toast**（2026-11-02 真机验收）：
      //   toast 3 秒就没了，而「裁完要手动指定归属」是一个**持续状态**——
      //   老师裁完图、点确认时那句提示早消失了，于是一路点下去，
      //   四张图全挂成默认位置。状态归面板（见模板里的 missingLabelCount），
      //   toast 只说这次**做了什么动作**，两处不重复说同一句话。
      if (missing) ElMessage.warning(`切成 ${res.blocks.length} 块`)
      else ElMessage.success(res.reason)
    }
  } catch (e) {
    ElMessage.error(`识别失败：${(e as Error).message}`)
  } finally {
    busy.value = false
  }
}

/** 裁：只是把框变成图，还不挂 */
async function doCrop(): Promise<void> {
  if (!pendingRects.value.length) {
    ElMessage.warning('先在左边拖出至少一个框')
    return
  }
  busy.value = true
  try {
    const res = await I.cropFiguresBatch(props.batchId, {
      page: pageNo.value,
      rects: pendingRects.value,
    })
    const startAt = cropped.value.length
    for (const [i, c] of res.items.entries()) {
      const url = await I.fetchAssetBlob(c.asset_id)
      // ★ 优先用自动识别出的字母；识别不到才按顺序落到 A/B/C/D。
      //   「识别不到」和「按顺序猜」必须分开：缺 B 的拼图按顺序排
      //   会把 C 的图挂到 B 上，而且入库不报错。
      const suggested = pendingLabels.value[i] || null
      cropped.value.push({
        ...c,
        url,
        page: pageNo.value,
        attach_point: suggested
          ? `OPTION_${suggested}`
          : `OPTION_${'ABCD'[(startAt + i) % 4]}`,
      })
    }
    pendingRects.value = []
    pendingLabels.value = []
    boxes.value = []
    ElMessage.success(`裁出 ${res.items.length} 张，确认后点「挂上」`)
  } catch (e) {
    ElMessage.error(`裁剪失败：${(e as Error).message}`)
  } finally {
    busy.value = false
  }
}

/**
 * 分割选项（第九轮）：把**这一个框**里的内容按选项图组切开，一步到「裁出来的图」。
 *
 * ★★ 与「自动识别拼图并拆块」不是一件事，两个都要留：
 *   · 那个给的是**框**（框 → 多个框），老师还能拖、还能删，再点「裁剪」；
 *   · 这个给的是**图**（框 → 多张 + 待挂列表），框住整张拼图就一步到位。
 *   老师的话是「我框住这一整张，你帮我切成四个」—— 中间不该再要一次点击。
 *
 * ★ 只对一个框用。多个框说明已经切好了（或老师想各裁各的），这时再
 *   「按选项图组分割」只能在几个框的**外接框**里重切，等于把刚调好的边界
 *   全部作废，而且不报错。所以明确拒绝，不做"取第一个框"这种静默降级。
 *
 * ★ 字母归属沿用 `suggest_montage` 的结论：有字母用字母（唯一能证明
 *   「这块是 C」的证据），没字母按**还空着的选项位**顺次填并如实标出依据。
 *   这里不复制后端第八轮那套「满格网格 + 面积比」推断 —— 前端只填初始值，
 *   老师看得见每张预览、改得动下拉框，而推断规则多一份就多一处会走偏的口径。
 */
async function doSplitOptions(): Promise<void> {
  if (pendingRects.value.length !== 1) {
    ElMessage.warning(
      pendingRects.value.length
        ? `现在是 ${pendingRects.value.length} 个框：分割选项只对一个框用，`
          + '请先删到只剩一个框住整张选项图组'
        : '先在图上框住整张选项图组（一张只框一次）')
    return
  }
  const rect = pendingRects.value[0]
  splitBusy.value = true
  try {
    const s = await I.suggestMontage(props.batchId, {
      page: pageNo.value, rect,
    })
    if (!s.is_montage || s.blocks.length < 2) {
      ElMessage.warning(s.reason || '这个框里没找到可切的分界，请手动框选每张图')
      return
    }
    const res = await I.cropFiguresBatch(props.batchId, {
      page: pageNo.value,
      rects: s.blocks.map((b) => b.rect),
    })
    // ★ 占位要算上「本题已挂的图」+「这个对话框里已经裁好的」，
    //   否则会产出两份 OPTION_A —— 入库后同一挂载点两个 seq，
    //   组卷挑哪张是随机的，而界面上一排图都「挂对了」。
    const used = new Set<string>([
      ...(props.item.figures ?? []).map((f) => String(f.attach_point || '')),
      ...cropped.value.map((c) => c.attach_point),
    ])
    // ★ 空位**每次现算**，不要事先生成一个 `free` 数组再 shift：
    //   前面按字母挂掉的 A/B 也会进 `used`，预先算出来的数组不会跟着变，
    //   于是第 3 块会再发一个 A（两份 OPTION_A = 入库后同一挂载点两个 seq）。
    const nextFreePoint = (): string => {
      const slot = 'ABCDEFGH'.split('').find((c) => !used.has(`OPTION_${c}`))
      return slot ? `OPTION_${slot}` : ''
    }
    const next: Array<CroppedFigure & { url: string; attach_point: string
      page: number }> = []
    const noPoint: number[] = []
    for (let i = 0; i < res.items.length; i += 1) {
      const it = res.items[i]
      const url = await I.fetchAssetBlob(it.asset_id)
      const letter = s.blocks[i]?.label ?? null
      // ★★ 两条分支都必须产出 `OPTION_X` 这种**枚举值**。
      //   第一版这里把 `free.shift()` 的裸字母 `'C'` 直接当了挂载点：
      //   下拉框里印出一个孤零零的「C」而不是「选项 C」（枚举里没这个值，
      //   Element Plus 就把原值显示出来），提交时后端收到一个不存在的挂载点。
      //   而 `canSubmit` 只看「非空」，所以按钮是亮的 —— 全程不报错。
      //   这类问题只有真机点一次才看得见：只断言「按钮存在」「enabled」都发现不了。
      let point = ''
      if (letter && !used.has(`OPTION_${letter}`)) {
        point = `OPTION_${letter}`
      } else {
        point = nextFreePoint()
      }
      if (!point) noPoint.push(i + 1)
      used.add(point)
      next.push({ ...it, url, page: pageNo.value, attach_point: point })
    }
    cropped.value.push(...next)
    // 这个框已经用掉了：留在画布上，老师会以为还要再点一次「裁剪」，
    // 而那一下就又裁出 N 张（重复）。
    pendingRects.value = []
    pendingLabels.value = []
    boxes.value = []
    // ★ 只有「对着某张已挂的图调整」才有原图可删。
    //   整页框选时 `currentFigure` 也可能非空（第 1 张），拿它当来源
    //   会删掉一张与本次分割无关的图 —— 按要求必须切到 page 才读它。
    splitFromAsset.value = mode.value === 'item'
      ? (currentFigure.value?.asset_id ?? null)
      : null
    if (noPoint.length) {
      ElMessage.warning(
        `切成 ${res.items.length} 张，第 ${noPoint.join('/')} 张没有空位了：`
        + '请在右侧指定挂到哪')
    } else {
      ElMessage.success(
        `切成 ${res.items.length} 张，确认位置后点「挂上」`
        + (splitFromAsset.value != null ? '（原拼图会移除）' : ''))
    }
  } catch (e) {
    ElMessage.error(`分割失败：${(e as Error).message}`)
  } finally {
    splitBusy.value = false
  }
}

function removeCropped(i: number): void {
  revoke(cropped.value[i].url)
  cropped.value.splice(i, 1)
}

const canSubmit = computed(() => {
  if (!cropped.value.length) return false
  if (!cropped.value.every((c) => Boolean(c.attach_point))) return false
  // ★★ A4：替换语义只对**一张**成立。老师在调整时又补框了几张，
  //   若允许提交就变成「用 3 张替换 1 张」= 悄悄少 2 张，而且不报错。
  //   要加图请用顶部「添加」，或勾「保留原图」。
  if (isReplace.value && cropped.value.length !== 1) return false
  if (toFamily.value && !isAdjustIntent.value) {
    if (cropped.value.length !== 4) return false
    if (!family.value.subject_shape.trim() || !family.value.correct_label) return false
  }
  return true
})

async function submit(): Promise<void> {
  if (!canSubmit.value) return
  submitting.value = true
  try {
    const res = await I.attachItemFigures(props.item.id, {
      figures: cropped.value.map((c) => ({
        asset_id: c.asset_id,
        attach_point: c.attach_point,
        // ★★ 第十轮：把「这张图从页面的哪个框裁出来的」一起交上去。
        //   不带 `rect` 时后端只能存 asset_id，于是这张图**没有任何页内坐标**，
        //   下次点「调整」就是那句「这张图没有可用坐标，已切到整页框选」——
        //   老师刚框好的范围反而丢了。`rect` 是 200dpi 页图 px，与画布同口径。
        page: c.page,
        rect: c.rect,
      })),
      // ★ 调整是「改这一张」，建族需要 A~D 齐四张，两者语义冲突 —— 调整时不建族
      family: (!isAdjustIntent.value && toFamily.value)
        ? {
            view_kind: family.value.view_kind,
            figure_type: family.value.figure_type,
            subject_shape: family.value.subject_shape.trim(),
            correct_label: family.value.correct_label,
          }
        : null,
      replace_index: isReplace.value ? props.replaceIndex : null,
    })
    // ★★ 一换多（分割选项）：新图**已经挂上了**，再摘掉原来那张拼图。
    //   顺序不能反，理由与 `OptionSplitDialog` 相同：先删后挂，一旦挂失败
    //   就是「原图没了、新图没挂上」，这道题的选项图全丢。
    //   删这一步单独 try：它失败时新图是好的，不该整条提交都算失败，
    //   更不该让 `emit` 不执行 —— 那会让界面停在一个已经不存在的状态。
    let latest = res.item
    let removedOriginal = false
    let removeError = ''
    if (splitFromAsset.value != null && !keepOriginal.value) {
      const pos = (latest.figures ?? []).findIndex(
        (f) => Number(f.asset_id) === splitFromAsset.value)
      if (pos >= 0) {
        try {
          latest = (await I.deleteFigure(props.item.id, pos)).item
          removedOriginal = true
        } catch (e) {
          removeError = (e as Error).message
        }
      }
    }
    emit('updated', latest)
    if (splitFromAsset.value != null) {
      if (removedOriginal) {
        ElMessage.success(`已拆成 ${res.attached} 张，原拼图已从本题移除`)
      } else if (!keepOriginal.value) {
        // 找不到 / 删不掉都不许说成删掉了：界面上下次还会看到那张拼图，
        // 而老师以为已经处理完。
        ElMessage.warning(
          `已拆成 ${res.attached} 张，但原拼图没删掉`
          + (removeError ? `（${removeError}）` : '（本题里已经找不到它）')
          + '，请手动删除')
      } else {
        ElMessage.success(`已拆成 ${res.attached} 张，原拼图保留`)
      }
    } else if (res.replaced) {
      ElMessage.success('已替换这张素材')
    } else if (res.family) {
      ElMessage.success(
        res.family.is_complete
          ? `已挂上 ${res.attached} 张，并存入图库（族 #${res.family.id}）`
          : `已挂上，但族还不完整：${res.family.missing.join('；')}`,
      )
    } else {
      ElMessage.success(`已挂上 ${res.attached} 张`)
    }
    cropped.value.forEach((c) => revoke(c.url))
    cropped.value = []
    visible.value = false
  } catch (e) {
    ElMessage.error(`挂图失败：${(e as Error).message}`)
  } finally {
    submitting.value = false
  }
}

// ★★ P4（2026-11-02 · 真机验收才发现）：必须 `immediate`。
//
//   父组件是 `v-if="cropItem && batch"` + `v-model="cropOpen"`，而
//   `openCrop()` 在**同一个 tick** 里设 `cropItemId` 与 `cropOpen = true`。
//   Vue 批处理之后，本组件**首次挂载时 `props.modelValue` 已经是 `true`** ——
//   不带 `immediate` 的 watch 只监听「之后的变化」，于是第一次点
//   「配图 / 拆分」时 `loadPages()` 一次都没跑：
//     · 页列表是空的 → 页码停在「第 1 页」、没有「/ 共 N 页」；
//     · `pageImage` 为空 → 画布显示「没有可裁的页图」；
//     · 老师只能关掉再点一次（第二次 `modelValue` 由 false→true，才触发）。
//   而「关掉再点一次就好了」正是最难排查的那类缺陷：不报错、不复现于第二次。
watch(() => props.modelValue, (open) => {
  if (!open) {
    resetLocal()
    revoke(pageImage.value)
    pageImage.value = ''
    return
  }
  toFamily.value = false
  family.value = {
    view_kind: 'FRONT',
    figure_type: 'THREE_VIEW',
    subject_shape: '',
    correct_label: props.answerLabel || '',
  }
  // ★★ P4（模式由数据决定）/ A3·A4（模式由**入口**决定）
  //   旧行为是「有图 → item，无图 → page」，于是「添加」在已有图的题上
  //   永远先预填第 1 张的框 —— 老师以为要拆这张，实际想加一张新的。
  //   现在入口显式表态：add → page（整页框选），adjust → item（预填指定张）。
  keepOriginal.value = false
  const figs = props.item.figures ?? []
  if (props.intent === 'add') {
    focusIdx.value = 0
    mode.value = 'page'
  } else if (props.intent === 'adjust') {
    const want = props.replaceIndex
    if (want != null && want >= 0 && want < figs.length) {
      focusIdx.value = want
      mode.value = 'item'
    } else {
      // ★ 越界不静默降级成整页框选：老师说「调整第 3 张」，打开却是第 1 页，
      //   会以为点错了。先说清楚，再给退路。
      focusIdx.value = 0
      mode.value = 'page'
      ElMessage.warning('要调整的素材已经不在了，已切到整页框选')
    }
  } else {
    focusIdx.value = 0
    mode.value = figs.length ? 'item' : 'page'
  }
  void loadPages()
}, { immediate: true })
</script>

<template>
  <el-dialog v-model="visible"
    :title="isAdjustIntent ? '调整素材 · 重新框选' : '添加素材 · 框选裁剪'"
    width="1100px" append-to-body destroy-on-close @opened="onDialogOpened">
    <div class="fcd">
      <section class="fcd__viewer">
        <!-- 来源条：为什么是这个模式、这张图原来是干什么用的 -->
        <div class="fcd__source" :class="{ 'fcd__source--warn': mode === 'page' }">
          <span>{{ sourceText }}</span>
          <template v-if="mode === 'item' && figures.length > 1">
            <el-button size="small" link :disabled="busy || focusIdx === 0"
              @click="switchToItem(focusIdx - 1)">上一张</el-button>
            <span class="fcd__hint">{{ focusIdx + 1 }} / {{ figures.length }}</span>
            <el-button size="small" link :disabled="busy || focusIdx >= figures.length - 1"
              @click="switchToItem(focusIdx + 1)">下一张</el-button>
          </template>
          <el-button v-if="mode === 'item'" size="small" link :disabled="busy"
            @click="switchToPage">切到整页框选</el-button>
          <el-button v-else-if="figures.length" size="small" link :disabled="busy"
            @click="switchToItem()">回到这张图</el-button>
        </div>
        <div class="fcd__pager">
          <el-button size="small" :disabled="pageNo <= (pages[0] ?? 1) || loading"
            @click="pageNo = Math.max(pages[0] ?? 1, pageNo - 1); loadPage()">
            上一页
          </el-button>
          <span class="fcd__hint">
            第 {{ pageNo }} 页
            <template v-if="pages.length"> / 共 {{ pages.length }} 页</template>
          </span>
          <el-button size="small"
            :disabled="pageNo >= (pages[pages.length - 1] ?? 1) || loading"
            @click="pageNo = Math.min(pages[pages.length - 1] ?? 1, pageNo + 1); loadPage()">
            下一页
          </el-button>
        </div>
        <div v-if="loading" class="fcd__empty">加载页图…</div>
        <SelectionCanvas v-else-if="pageImage" ref="canvasRef" :src="pageImage"
          :width="pageW" :height="pageH" :boxes="boxes" :busy="busy || splitBusy"
          editable @select="onSelect" @update:box="onBoxUpdated" />
        <div v-else class="fcd__empty">没有可裁的页图</div>
        <p class="fcd__hint">
          <span v-if="noCoord" class="fcd__noCoord">
            这张素材没有页内坐标（早期导入的图只存了文件，没存位置），
            没法自动框出来 —— 请在整页上框住它，保存后会写回坐标，下次「调整」就能直接预填。
          </span>
          <template v-else>
            {{ mode === 'item'
              ? '已框住这张图；蓝框是拆分建议，可拖动微调或删块重拖。'
              : '在图上拖出框；一框一图，四个选项就拖四个框。' }}
          </template>
          Ctrl + 滚轮可缩放
        </p>
        <el-button size="small" :loading="busy" @click="autoSplit(false)">
          自动识别拼图并拆块
        </el-button>
      </section>

      <section class="fcd__panel">
        <div class="fcd__block">
          <h4>待裁的框（{{ pendingRects.length }}）</h4>
          <ul v-if="pendingRects.length" class="fcd__rects">
            <li v-for="(r, i) in pendingRects" :key="i">
              <span>框 {{ i + 1 }}</span>
              <span class="fcd__hint">
                {{ Math.round(r[2] - r[0]) }}×{{ Math.round(r[3] - r[1]) }} px
              </span>
              <el-button link type="danger" @click="removePending(i)">删</el-button>
            </li>
          </ul>
          <p v-else class="fcd__hint">还没有框</p>
          <!-- ★ 缺字母是**状态**，不是一次性通知：裁完要点「裁剪这 N 个框」，
               再逐张指定归属。这句话必须一直在，直到老师真的指定完。 -->
          <p v-if="missingLabelCount" class="fcd__warn">
            有 {{ missingLabelCount }} 块没找到字母：裁完请逐张指定归属，
            不按顺序猜
          </p>
          <!-- ★ 第九轮：分割选项紧挨「裁剪」。
               老师框住整张拼图时，要的是「一步切成四张」，
               而不是「先让系统给我四个框、再逐个点裁剪」。 -->
          <div class="fcd__cropacts">
            <el-button type="primary" :disabled="!pendingRects.length"
              :loading="busy" @click="doCrop">
              裁剪这 {{ pendingRects.length }} 个框
            </el-button>
            <el-button :disabled="pendingRects.length !== 1"
              :loading="splitBusy" @click="doSplitOptions">
              分割选项
            </el-button>
          </div>
          <p class="fcd__hint">
            <template v-if="pendingRects.length === 1">
              分割选项：把框里这一整张选项图组切成 A/B/C/D，切完直接进右边待挂列表。
            </template>
            <template v-else-if="pendingRects.length">
              分割选项只对一个框用（现在是 {{ pendingRects.length }} 个）——
              已经拆好的框直接点「裁剪」。
            </template>
            <template v-else>
              分割选项要先框住整张选项图组：一个框换四张图。
            </template>
          </p>
        </div>

        <div v-if="cropped.length" class="fcd__block">
          <h4>裁出来的图（{{ cropped.length }}）—— 确认后分配位置</h4>
          <div class="fcd__grid">
            <div v-for="(c, i) in cropped" :key="c.asset_id" class="fcd__card">
              <img :src="c.url" alt="" class="fcd__thumb" />
              <el-select v-model="c.attach_point" size="small"
                style="width: 100%">
                <el-option v-for="m in mountPoints" :key="m.value"
                  :label="m.label" :value="m.value" />
              </el-select>
              <el-button link type="danger" @click="removeCropped(i)">删</el-button>
            </div>
          </div>
        </div>

        <div v-if="isAdjustIntent" class="fcd__block">
          <el-checkbox v-model="keepOriginal">保留原图</el-checkbox>
          <p class="fcd__hint">
            默认不保留：裁出来的是一张新图，原图不再挂在这道题上。
            勾上则原图留着，另外再加一张。
          </p>
          <p v-if="splitFromAsset == null && !keepOriginal && cropped.length > 1"
            class="fcd__warn">
            调整一次只能替换一张（当前裁了 {{ cropped.length }} 张）。
            要都加进去请勾「保留原图」。
          </p>
          <!-- ★ 分割是一换多（原拼图摘掉、N 张挂到选项），不是「替换一张」。
               上面那句原来在分割后照样弹出来，老师会以为白切了。 -->
          <p v-if="splitFromAsset != null" class="fcd__hint">
            分割出 {{ cropped.length }} 张：挂上后原拼图会从本题移除
            （勾「保留原图」则留着，变成追加）。
          </p>
        </div>

        <div v-if="!isAdjustIntent" class="fcd__block">
          <el-checkbox v-model="toFamily">
            顺便存进图库，做成「1 正 3 干扰」的题图族
          </el-checkbox>
          <p class="fcd__hint">
            存进图库后，同类题可以直接整族拖进来，不用再裁一次。
          </p>
          <template v-if="toFamily">
            <div class="fcd__field">
              <label>视图种类</label>
              <el-select v-model="family.view_kind" size="small">
                <el-option v-for="v in VIEW_KINDS" :key="v.value"
                  :label="v.label" :value="v.value" />
              </el-select>
            </div>
            <div class="fcd__field">
              <label>图形类型</label>
              <el-select v-model="family.figure_type" size="small">
                <el-option v-for="v in FIGURE_TYPES" :key="v.value"
                  :label="v.label" :value="v.value" />
              </el-select>
            </div>
            <div class="fcd__field">
              <label>共同形体</label>
              <el-input v-model="family.subject_shape" size="small"
                placeholder="这四张图画的是什么，如：简单支架" />
            </div>
            <div class="fcd__field">
              <label>正确选项</label>
              <el-select v-model="family.correct_label" size="small"
                placeholder="哪张是对的">
                <el-option v-for="l in ['A', 'B', 'C', 'D']" :key="l"
                  :label="`选项 ${l}`" :value="l" />
              </el-select>
            </div>
            <p v-if="cropped.length && cropped.length !== 4" class="fcd__warn">
              要做成题图族必须正好 4 张（当前 {{ cropped.length }} 张）。
              单选是 1 张正确 + 3 张干扰，少了那个族出不了题。
            </p>
          </template>
        </div>
      </section>
    </div>

    <template #footer>
      <el-button @click="visible = false">取消</el-button>
      <el-button type="primary" :disabled="!canSubmit" :loading="submitting"
        @click="submit">
        {{ isReplace ? '替换这张' : `挂上（${cropped.length} 张）` }}
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.fcd {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 360px;
  gap: var(--zf-space-3);
}
.fcd__pager {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  margin-bottom: var(--zf-space-2);
}
.fcd__source {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--zf-space-2);
  font-size: 12px;
  padding: 4px 8px;
  margin-bottom: var(--zf-space-2);
  border-left: 3px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-sm);
  background: var(--zf-bg-subtle);
}
.fcd__source--warn {
  border-left-color: var(--zf-warning, #e6a23c);
}
.fcd__empty {
  padding: 48px 0;
  text-align: center;
  color: var(--zf-text-tertiary);
  border: 1px dashed var(--zf-border-subtle);
  border-radius: var(--zf-radius-md);
}
.fcd__hint {
  color: var(--zf-text-tertiary);
  font-size: 12px;
  margin: var(--zf-space-1) 0 0;
}
/* 「没有页内坐标」是**要老师动手**的说明，不是普通灰字：
   给底色 + 左侧色条，保证它不会被当成一行可有可无的注释略过。
   不用 toast 顶替 —— toast 3 秒就走，老师回头再看这片空白整页
   只会觉得「界面坏了」。 */
.fcd__noCoord {
  display: block;
  padding: 6px 10px;
  margin-bottom: 4px;
  border-left: 3px solid var(--zf-warning, #e6a23c);
  background: var(--zf-warning-bg, #fdf6ec);
  border-radius: 4px;
  color: var(--zf-text-primary, #303133);
  line-height: 1.6;
}
.fcd__block {
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-md);
  padding: var(--zf-space-2);
  margin-bottom: var(--zf-space-2);
}
.fcd__block h4 { margin: 0 0 var(--zf-space-1); font-size: 13px; }
/* 「裁剪」与「分割选项」并排：它们是同一个框的两种处理方式，
   并排才看得出「二选一」，上下堆会像是两个步骤 */
.fcd__cropacts {
  display: flex;
  flex-wrap: wrap;
  gap: var(--zf-space-1);
}
.fcd__rects { list-style: none; margin: 0 0 var(--zf-space-1); padding: 0; }
.fcd__rects li {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  font-size: 12px;
}
.fcd__grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--zf-space-2);
}
.fcd__card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-sm);
  padding: 6px;
}
.fcd__thumb {
  width: 100%;
  height: 96px;
  object-fit: contain;
  background: var(--zf-bg-subtle);
}
.fcd__field {
  display: grid;
  grid-template-columns: 72px minmax(0, 1fr);
  align-items: center;
  gap: var(--zf-space-1);
  margin-top: 6px;
  font-size: 12px;
}
.fcd__warn {
  color: var(--zf-danger);
  font-size: 12px;
  margin: var(--zf-space-1) 0 0;
}
@media (max-width: 900px) {
  .fcd { grid-template-columns: minmax(0, 1fr); }
}
</style>
