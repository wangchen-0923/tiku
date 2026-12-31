<script setup lang="ts">
/**
 * 真题录入 · 框选切题（`/exams/entry`）。
 *
 * ★★ 这一页只做一件事：**老师看着原卷，框一下，题就进库里**。
 *   不是「导入校对页」的变体——那条动线是「机器先切好，人逐题核对」，
 *   而真题多是扫描件，机器切不准，边界的决定权应该交回老师。
 *
 * ★★ 三个口径在这一页上必须成立：
 *   ① **框选只决定边界**，识别与解析全走后端 `ingest/manual.py`——
 *      前端再解析一遍就是第二套判据，早晚不一致。
 *   ② **坐标只有一个空间**：页图 px（200dpi）。换算在画布组件里做一次。
 *   ③ **手改过的字段不许被静默覆盖**：`EDITED` 状态重框必须先确认，
 *      否则老师改了三遍的字被一次误框抹掉，且没有回退点。
 *
 * ★ AI 校对（P1-1/P1-2）：**默认不调**，只有点字段旁的「AI」才发请求。
 *   产出是「候选 + 字级差异」，老师逐条采纳；采纳才写库，并留原文与审计。
 *   ★ 字形级（形近字/断行粘连）可一键全采纳，内容级永远逐条 ——
 *     「AI 说这里错了」本身可能就是错的。
 *   失败不阻塞录入：`UNAVAILABLE` 只弹一条提示，题照常存。
 */
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import {
  COGNITIVE_LEVEL_LABELS,
  EXAM_QTYPE_LABELS,
  EXAM_TYPE_LABELS,
  adoptSuggestion,
  applyAiText,
  createItem,
  createPaper,
  ignoreSuggestion,
  listItems,
  listPaperSuggestions,
  listPapers,
  patchItem,
  patchPaper,
  proofreadItem,
  proofreadPaper,
} from '@/api/exam'
import type {
  ExamItemRecord,
  ExamPaper,
  ProofreadResult,
  SuggestionBucket,
  SuggestionRecord,
} from '@/api/exam'
import { getPage, listPages, recognize, uploadPaper } from '@/api/ingest'
import type { PageDetail, RecognizeField, RecognizeResult } from '@/api/ingest'
import { cropFigure, fetchAssetBlob, fetchPageImage } from '@/api/ingest'
import { cropFiguresBatch, suggestMontage } from '@/api/ingest'
import { listCourses } from '@/api/knowledge'
import type { Course } from '@/api/knowledge'
import SelectionCanvas from '@/components/ingest/SelectionCanvas.vue'
import type { CanvasBox } from '@/components/ingest/SelectionCanvas.vue'

// ══════════════════════════════════════════════════════════════
//  一、状态
// ══════════════════════════════════════════════════════════════

/** 可被框选填充的字段（题号/题型/认知层级不在其中：它们不由 OCR 决定） */
type FieldKey = 'stem' | 'options' | 'answer' | 'analysis' | 'score' | 'figures'

/** 字段四态。★ `EDITED` 是唯一需要保护的态 */
type FieldState = 'EMPTY' | 'RECOGNIZING' | 'FILLED' | 'EDITED'

/** 框选模式。前六个是「框一次填一格」，`ITEM` 是整题，`FIGURE` 走裁图 */
type Mode = RecognizeField | 'FIGURE'

interface OptionSlot {
  label: string
  text: string
}

interface FigureSlot {
  asset_id: number
  /** object URL，卸载时 revoke */
  preview: string
  width: number
  height: number
  /**
   * 这张图是从**哪一页的哪一块**裁出来的（页图 px）。
   *
   * ★★ 必须记（2026-11-02 · P4）：没有它，「裁剪」按钮无从下手 ——
   *   拼图拆分（`suggestMontage`）要的是「原图在哪」，而资产只存了像素，
   *   不知道自己在页面上的位置。界面上的表现会是「裁剪按钮点了没反应」。
   */
  page: number
  rect: number[]
}

const courses = ref<Course[]>([])
const courseId = ref<number | undefined>(undefined)
const papers = ref<ExamPaper[]>([])
const paper = ref<ExamPaper | null>(null)

const batchId = ref<number | null>(null)
const pages = ref<Array<{ page_no: number }>>([])
const pageNo = ref(1)
const detail = ref<PageDetail | null>(null)
const pageImage = ref<string>('')

const mode = ref<Mode>('ITEM')
const busy = ref(false)
const uploading = ref(false)
const saving = ref(false)

const items = ref<ExamItemRecord[]>([])
const editingId = ref<number | null>(null)

const form = reactive({
  seq: 1,
  qtype: 'SINGLE_CHOICE',
  stem: '',
  options: [] as OptionSlot[],
  answer: '',
  analysis: '',
  score: '' as string,
  difficultyP: '' as string,
  cognitive: '',
})

const state = reactive<Record<FieldKey, FieldState>>({
  stem: 'EMPTY',
  options: 'EMPTY',
  answer: 'EMPTY',
  analysis: 'EMPTY',
  score: 'EMPTY',
  figures: 'EMPTY',
})

/** 配图（裁剪出来的 asset，按框顺序 append） */
const figures = ref<FigureSlot[]>([])
/** 本页已画出的框（视觉反馈；不入库，真正的来源是 items[].bbox） */
const boxes = ref<CanvasBox[]>([])
/** 上一次识别吸附后的框（老师能看到系统究竟认了哪一块） */
const lastSnap = ref<number[] | null>(null)

const canvasRef = ref<InstanceType<typeof SelectionCanvas> | null>(null)

// ── AI 校对（P1-1/P1-2）────────────────────────────────────

/**
 * 校对面板的状态。
 *
 * ★ `result.text` 是后端返回的**原文**（可能截断到 2000 字），
 *   `spans` 的偏移指向它 —— 前端只负责切字符串画差异，不自己算坐标。
 */
const ai = reactive<{
  open: boolean
  loading: boolean
  applying: boolean
  field: string
  label: string
  result: ProofreadResult | null
  /** 勾选中的建议下标（对应 `result.spans`） */
  checked: number[]
}>({
  open: false,
  loading: false,
  applying: false,
  field: '',
  label: '',
  result: null,
  checked: [],
})

/**
 * 「这个字段被 AI 改过」的标记：字段名 → 录入时的原文。
 *
 * ★ 必须显示出来。AI 改的正是形近字，肉眼几乎看不出；
 *   不标的话老师看的是 AI 写的字，却以为那是卷面原文。
 */
const aiMark = ref<Record<string, string>>({})

/**
 * 整卷批量校对（P1-3）。
 *
 * ★★ 与单字段校对（上面那个 `ai`）**不是同一套状态**，理由不是「代码分开好维护」：
 *
 *   - 单字段的偏移是相对**当前这道题的当前字段**算的，换题就失效；
 *     整卷的建议是**落库**的（`exam_proofread_suggestion`），跨页面、跨会话都在。
 *   - 单字段采纳是「勾了几条一起写」；整卷采纳是**一条一条**点
 *     （后端也是一条一条记审计），因为批量采纳没有复查机会。
 *
 * ★ `hint` 是唯一给老师看的结果说明。三种情况必须说清不同的话：
 *   投递成功（还没跑完）/ 同步跑完 / 有字段没校成。
 *   含糊成一句「校对完成」是这一族里最贵的错 —— 他会据此标「已校」。
 */
const bulk = reactive<{
  loading: boolean
  running: boolean
  /** 正在采纳/忽略的建议 id（逐条转圈，不锁整个面板） */
  busyId: number
  hint: string
  runId: number
  total: number
  pending: number
  glyph: number
  content: number
  stale: number
  /**
   * 上一次运行里「没校成」的字段数（失败 + 不可用 + 中止后没跑）。
   *
   * ★ 只在**本次运行后**有值（来自任务摘要）。刷新页面后它归 0 ——
   *   那时界面就退回中性表述「这批没有待处理建议」，
   *   而不是硬说「没有发现问题」。**不知道的事不要替它下结论。**
   */
  missed: number
  buckets: SuggestionBucket[]
}>({
  loading: false,
  running: false,
  busyId: 0,
  hint: '',
  runId: 0,
  total: 0,
  pending: 0,
  glyph: 0,
  content: 0,
  stale: 0,
  missed: 0,
  buckets: [],
})

// ══════════════════════════════════════════════════════════════
//  二、推导
// ══════════════════════════════════════════════════════════════

const qtypeOptions = Object.entries(EXAM_QTYPE_LABELS).map(([value, label]) => ({
  value, label,
}))
const cognitiveOptions = Object.entries(COGNITIVE_LEVEL_LABELS).map(
  ([value, label]) => ({ value, label }))
const examTypeOptions = Object.entries(EXAM_TYPE_LABELS).map(
  ([value, label]) => ({ value, label }))

/** 当前模式会写到哪些字段（用于「EDITED 覆盖保护」） */
function targetsOf(m: Mode): FieldKey[] {
  switch (m) {
    case 'ITEM':
      return ['stem', 'options', 'answer', 'analysis', 'score']
    case 'STEM':
      return ['stem']
    case 'OPTIONS':
    case 'OPTION_A':
    case 'OPTION_B':
    case 'OPTION_C':
    case 'OPTION_D':
    case 'OPTION_E':
    case 'OPTION_F':
    case 'OPTION_G':
    case 'OPTION_H':
      return ['options']
    case 'ANSWER':
      return ['answer']
    case 'ANALYSIS':
      return ['analysis']
    case 'SCORE':
      return ['score']
    default:
      return ['figures']
  }
}

const FIELD_LABELS: Record<FieldKey, string> = {
  stem: '题干', options: '选项', answer: '答案',
  analysis: '解析', score: '分值', figures: '配图',
}

const totalPages = computed(() => pages.value.length)
const recordedCount = computed(() => items.value.length)
/** 卷面题数 vs 已录题数：两者不等说明没录完（这也是「标已校」的前置条件） */
const progressText = computed(() => {
  const want = paper.value?.item_count
  return want ? `${recordedCount.value} / ${want}` : `${recordedCount.value}`
})

/** 题型决定右侧出现哪些格子 */
const showOptions = computed(() =>
  ['SINGLE_CHOICE', 'MULTIPLE_CHOICE', 'TRUE_FALSE'].includes(form.qtype))

const modeOptions = computed(() => {
  const base: Array<{ value: Mode; label: string }> = [
    { value: 'ITEM', label: '整题' },
    { value: 'STEM', label: '题干' },
  ]
  if (showOptions.value) base.push({ value: 'OPTIONS', label: '选项（整块）' })
  base.push(
    { value: 'ANSWER', label: '答案' },
    { value: 'ANALYSIS', label: '解析' },
    { value: 'SCORE', label: '分值' },
    { value: 'FIGURE', label: '配图' },
  )
  return base
})

// ══════════════════════════════════════════════════════════════
//  三、加载
// ══════════════════════════════════════════════════════════════

onMounted(async () => {
  window.addEventListener('keydown', onKeydown)
  try {
    const res = await listCourses()
    courses.value = res.items
    if (res.items.length) courseId.value = res.items[0].id
  } catch (e) {
    ElMessage.error(msgOf(e, '课程列表加载失败'))
  }
})

watch(courseId, () => void loadPapers())

async function loadPapers(): Promise<void> {
  if (!courseId.value) return
  try {
    const res = await listPapers(courseId.value)
    papers.value = res.items
    if (res.items.length) {
      await selectPaper(res.items[0])
    } else {
      paper.value = null
      items.value = []
      batchId.value = null
      pages.value = []
      detail.value = null
      resetBulk()
      revokePageImage()
    }
  } catch (e) {
    ElMessage.error(msgOf(e, '真题卷列表加载失败'))
  }
}

async function selectPaper(p: ExamPaper): Promise<void> {
  paper.value = p
  items.value = []
  editingId.value = null
  resetForm()
  // ★ 换卷必须清掉上一套卷的校对建议：建议是**按卷**落库的，
  //   留着上一卷的面板，老师会以为这一卷已经校过了。
  resetBulk()
  // ★ 恢复录到一半的批次：录一套 25 题的卷常常跨天，
  //   没有这个锚点就得把整卷重新 OCR 一遍。
  batchId.value = p.source_batch_id ?? null
  if (batchId.value) {
    await loadPages()
  } else {
    pages.value = []
    detail.value = null
    revokePageImage()
  }
  await loadItems()
  // ★ 建议要在题目之后加载：面板里每条建议都带题号，
  //   而题号来自 `items`（建议本身只存 item_id）。
  await loadSuggestions()
}

async function loadItems(): Promise<void> {
  if (!paper.value) return
  try {
    const res = await listItems(paper.value.id)
    items.value = res.items
    // 下一个题号 = 卷内最大题号 + 1（不猜「已录数 + 1」，删过题就会撞号）
    const maxSeq = res.items.reduce((m, it) => Math.max(m, it.seq), 0)
    if (editingId.value === null) form.seq = maxSeq + 1
    refreshBoxes()
  } catch (e) {
    ElMessage.error(msgOf(e, '已录题目加载失败'))
  }
}

async function loadPages(): Promise<void> {
  if (!batchId.value) return
  try {
    const res = await listPages(batchId.value)
    if (!res.rebuildable || !res.pages.length) {
      // ★ 老批次（P0-1 之前导入的）没有页表。这里必须说清「要重新导入」，
      //   否则空白画布会被理解成「页面加载失败」，老师会一直刷新。
      ElMessage.warning('这套卷的原卷没有页表（旧版本导入的），请重新上传原卷')
      pages.value = []
      detail.value = null
      revokePageImage()
      return
    }
    pages.value = res.pages
    await gotoPage(res.pages[0].page_no)
  } catch (e) {
    ElMessage.error(msgOf(e, '页列表加载失败'))
  }
}

async function gotoPage(no: number): Promise<void> {
  if (!batchId.value) return
  pageNo.value = no
  busy.value = true
  try {
    // ★ 先要图再要行表：页图是**懒渲染**的，渲染时才会回填
    //   `width/height` 到页表；反过来取会拿到 0，画布的百分比框就全乱了。
    const url = await fetchPageImage(batchId.value, no)
    revokePageImage()
    pageImage.value = url
    detail.value = await getPage(batchId.value, no)
    lastSnap.value = null
    refreshBoxes()
  } catch (e) {
    ElMessage.error(msgOf(e, '这一页加载失败'))
  } finally {
    busy.value = false
  }
}

function revokePageImage(): void {
  if (pageImage.value) {
    URL.revokeObjectURL(pageImage.value)
    pageImage.value = ''
  }
}

/** 把已录题目里属于本页的框画出来（老师一眼看到哪几题录过了） */
function refreshBoxes(): void {
  const list: CanvasBox[] = []
  for (const it of items.value) {
    const ref = it.source_ref || {}
    const raw = ref.bbox
    // ★ 只画**本页**的框：别的页的框画在这一页上就是错位，
    //   而错位的框比没有框更糟（老师会以为录错页了）。
    if (Array.isArray(raw) && raw.length === 4
        && (ref.page ?? pageNo.value) === pageNo.value) {
      list.push({ rect: raw, label: `${it.seq}`, tone: 'done' })
    }
  }
  if (lastSnap.value) {
    list.push({ rect: lastSnap.value, tone: 'draft' })
  }
  boxes.value = list
}

// ══════════════════════════════════════════════════════════════
//  四、上传原卷 / 建卷
// ══════════════════════════════════════════════════════════════

const fileInput = ref<HTMLInputElement | null>(null)

function pickFile(): void {
  if (!paper.value) {
    ElMessage.warning('先选一套真题卷（或新建一套），再上传原卷')
    return
  }
  fileInput.value?.click()
}

async function onFilePicked(ev: Event): Promise<void> {
  const input = ev.target as HTMLInputElement
  const f = input.files?.[0]
  input.value = ''            // 允许连选同一个文件
  if (!f || !paper.value) return
  uploading.value = true
  try {
    // ★ `ai_scope=[]`：框选录入不需要切题层的 AI 兜底（本来就不切题），
    //   传空可以省掉一次模型调用；`purpose=MANUAL` 让后端跳过切题。
    const res = await uploadPaper(f, [], 'MANUAL')
    batchId.value = res.batch_id
    // 批次挂到卷上：换台机器也能接着录
    await patchPaper(paper.value.id, { source_batch_id: res.batch_id })
    paper.value.source_batch_id = res.batch_id
    await loadPages()
    ElMessage.success(`已准备好 ${res.pages ?? 1} 页，可以开始框选`)
  } catch (e) {
    ElMessage.error(msgOf(e, '原卷上传失败'))
  } finally {
    uploading.value = false
  }
}

const showPaperDialog = ref(false)
const newPaper = reactive({
  title: '',
  year: '' as string,
  exam_type: 'SCHOOL',
  item_count: '' as string,
})

function openPaperDialog(): void {
  newPaper.title = ''
  newPaper.year = String(new Date().getFullYear())
  newPaper.exam_type = 'SCHOOL'
  newPaper.item_count = ''
  showPaperDialog.value = true
}

async function submitPaper(): Promise<void> {
  if (!courseId.value) return
  if (!newPaper.title.trim()) {
    ElMessage.warning('卷名不能为空')
    return
  }
  try {
    const p = await createPaper({
      course_id: courseId.value,
      title: newPaper.title.trim(),
      exam_type: newPaper.exam_type,
      year: newPaper.year ? Number(newPaper.year) : null,
      item_count: newPaper.item_count ? Number(newPaper.item_count) : null,
    })
    showPaperDialog.value = false
    await loadPapers()
    const hit = papers.value.find((x) => x.id === p.id)
    if (hit) await selectPaper(hit)
    ElMessage.success('卷已建立，接着上传原卷')
  } catch (e) {
    ElMessage.error(msgOf(e, '新建卷失败'))
  }
}

// ══════════════════════════════════════════════════════════════
//  五、框选 → 识别
// ══════════════════════════════════════════════════════════════

/** 撤销栈：只记「字段被谁改成什么之前是什么」 */
interface UndoEntry {
  field: FieldKey
  before: string | OptionSlot[]
}
const undoStack = ref<UndoEntry[]>([])
const UNDO_LIMIT = 50

/** 取某字段的当前值快照（深拷选项，否则撤销时拿到的是同一个数组） */
function snapshotOf(field: FieldKey): string | OptionSlot[] {
  return field === 'options'
    ? form.options.map((o) => ({ ...o }))
    : String(form[field as 'stem' | 'answer' | 'analysis' | 'score'])
}

function pushUndo(field: FieldKey): void {
  undoStack.value.push({ field, before: snapshotOf(field) })
  if (undoStack.value.length > UNDO_LIMIT) undoStack.value.shift()
}

function undo(): void {
  const last = undoStack.value.pop()
  if (!last) {
    ElMessage.info('没有可撤销的操作')
    return
  }
  // ★★ `record: false` 是关键：回填时若再压栈，撤销就变成「在最近两版之间
  //   来回摆」——老师连按十次 Ctrl+Z 也回不到更早的版本，而界面毫无提示。
  applyValue(last.field, last.before, /* markEdited */ true, /* record */ false)
}

async function onSelect(rect: number[]): Promise<void> {
  if (!batchId.value) return

  // ★★ EDITED 覆盖保护：先问，再动。放在请求之前 ——
  //   先改后问的话，老师点「不覆盖」时字段已经被改掉了。
  const dirty = targetsOf(mode.value).filter((f) => state[f] === 'EDITED')
  if (dirty.length) {
    try {
      await ElMessageBox.confirm(
        `「${dirty.map((f) => FIELD_LABELS[f]).join('、')}」你已经手动改过，`
        + '重新框选会覆盖掉，继续吗？',
        '确认覆盖',
        { type: 'warning', confirmButtonText: '覆盖', cancelButtonText: '不覆盖' },
      )
    } catch {
      canvasRef.value?.cancelDraft()
      return
    }
  }

  busy.value = true
  try {
    if (mode.value === 'FIGURE') {
      await doCrop(rect)
      return
    }
    const res = await recognize(batchId.value, {
      page: pageNo.value,
      rect,
      field: mode.value as RecognizeField,
      qtype: form.qtype,
    })
    applyRecognize(res)
  } catch (e) {
    ElMessage.error(msgOf(e, '识别失败'))
  } finally {
    busy.value = false
  }
}

async function doCrop(rect: number[]): Promise<void> {
  if (!batchId.value) return
  try {
    const res = await cropFigure(batchId.value, { page: pageNo.value, rect })
    const preview = await fetchAssetBlob(res.asset_id)
    figures.value.push({
      asset_id: res.asset_id,
      preview,
      width: res.width,
      height: res.height,
      page: pageNo.value,
      rect,
    })
    state.figures = 'FILLED'
    // 配图的框**不吸附**（图不是文字行），画的是老师框的那一块
    boxes.value = [...boxes.value, { rect, label: `图${figures.value.length}`, tone: 'figure' }]
    ElMessage.success(`配图已裁出（${res.width}×${res.height}，${res.dpi}dpi）`)
  } catch (e) {
    ElMessage.error(msgOf(e, '配图裁剪失败'))
  }
}

function applyRecognize(r: RecognizeResult): void {
  // ★ 用**吸附后**的 bbox 画框，不用鼠标拖出来的那个：
  //   两者不一致时，老师会以为「识别漏了上面的字」。
  if (Array.isArray(r.bbox) && r.bbox.length === 4) {
    lastSnap.value = r.bbox
    refreshBoxes()
  }
  if (r.warnings?.length) {
    // 只弹第一条：多条会一次性糊满屏，而第二条通常是第一条的下游
    ElMessage.warning(r.warnings[0])
  }
  if (!r.line_count) {
    // 空框：不动任何字段（动了就是把老师的答案清空）
    ElMessage.info('框内没有文字')
    return
  }

  const f = r.field
  if (f === 'ITEM') {
    if (r.value) applyValue('stem', r.value)
    if (r.options?.length) applyValue('options', normalizeOptions(r.options))
    if (r.answer_text) applyValue('answer', r.answer_text)
    if (r.analysis_text) applyValue('analysis', r.analysis_text)
    if (r.score) applyValue('score', r.score)
    if (r.printed_seq) form.seq = r.printed_seq
    return
  }
  if (f === 'STEM') {
    if (r.value) applyValue('stem', r.value)
    if (r.printed_seq) form.seq = r.printed_seq
    return
  }
  if (f.startsWith('OPTION_') && f !== 'OPTIONS') {
    // 逐项框：只覆盖那一格，不能把其他三项清掉
    const label = f.slice('OPTION_'.length)
    mergeOption(label, r.value || (r.options?.[0]?.text ?? ''))
    return
  }
  if (f === 'OPTIONS') {
    if (r.options?.length) applyValue('options', normalizeOptions(r.options))
    return
  }
  if (f === 'ANSWER') {
    if (r.value) applyValue('answer', r.value)
    return
  }
  if (f === 'ANALYSIS') {
    if (r.value) applyValue('analysis', r.value)
    return
  }
  if (f === 'SCORE') {
    if (r.value) applyValue('score', r.value)
  }
}

/** 后端返回的选项已是 `{label, text}`；这里只做去空与标号兜底 */
function normalizeOptions(raw: Array<{ label: string; text: string }>): OptionSlot[] {
  return raw
    .filter((o) => (o.text || '').trim() || (o.label || '').trim())
    .map((o, i) => ({ label: o.label || String.fromCharCode(65 + i), text: o.text ?? '' }))
}

function mergeOption(label: string, text: string): void {
  const idx = form.options.findIndex((o) => o.label === label)
  pushUndo('options')
  if (idx >= 0) {
    form.options[idx] = { label, text }
  } else {
    form.options.push({ label, text })
    form.options.sort((a, b) => a.label.localeCompare(b.label))
  }
  state.options = 'FILLED'
}

/**
 * 把识别值写进字段。
 *
 * `markEdited=false` 表示「机器给的」，`true` 表示「人给的」（撤销回填也算人给的）。
 * ★ 注意：这里不做覆盖确认 —— 确认统一在 `onSelect` 请求**之前**做完了。
 */
function applyValue(
  field: FieldKey, value: string | OptionSlot[], markEdited = false,
  record = true,
): void {
  if (record) pushUndo(field)
  if (field === 'options') {
    form.options = (value as OptionSlot[]).map((o) => ({ ...o }))
  } else {
    const key = field as 'stem' | 'answer' | 'analysis' | 'score'
    form[key] = String(value ?? '')
  }
  state[field] = markEdited ? 'EDITED' : 'FILLED'
}

// ══════════════════════════════════════════════════════════════
//  六、表单交互
// ══════════════════════════════════════════════════════════════

/**
 * 手改任何字段 → 进 EDITED（这是「不许静默覆盖」的判据来源）。
 *
 * ★ 手改也要能撤销：老师手打一段发现不如原文，按撤销应该回去。
 *   但逐键压栈会瞬间塞满 50 格，所以按「聚焦 → 失焦」算**一次编辑**：
 *   聚焦时记快照，本段编辑的第一次输入才压栈。
 */
let editSnapshot: { field: FieldKey; value: string | OptionSlot[] } | null = null
let snapshotUsed = false

function onFieldFocus(field: FieldKey): void {
  editSnapshot = { field, value: snapshotOf(field) }
  snapshotUsed = false
}

function onFieldInput(field: FieldKey): void {
  if (!snapshotUsed && editSnapshot?.field === field) {
    undoStack.value.push({ field, before: editSnapshot.value })
    if (undoStack.value.length > UNDO_LIMIT) undoStack.value.shift()
    snapshotUsed = true
  }
  state[field] = 'EDITED'
}

/** 题型变了：调整选项槽位，但**不清空已填文本** */
watch(() => form.qtype, (q) => {
  if (['SINGLE_CHOICE', 'MULTIPLE_CHOICE'].includes(q)) {
    const want = 4
    while (form.options.length < want) {
      form.options.push({
        label: String.fromCharCode(65 + form.options.length),
        text: '',
      })
    }
  } else if (q === 'TRUE_FALSE') {
    // ★ 判断题只有两个选项，且文案是固定的「正确 / 错误」——
    //   这不是猜，是卷面本来就这两行（后端 `canonical_true_false_options` 同一口径）
    const keep = form.options.filter((o) => o.label === 'A' || o.label === 'B')
    form.options = [
      { label: 'A', text: keep[0]?.text || '正确' },
      { label: 'B', text: keep[1]?.text || '错误' },
    ]
  }
})

/**
 * 切到某个字段的框选模式。
 *
 * ★ 为什么字段旁要放这个按钮，而不是只靠顶部那个下拉：
 *   老师的动作顺序是「看着这一格 → 去左边框」，不是「先背字段名再选下拉」。
 *   一行一个按钮，把「选哪一格」和「框哪一块」变成一次连续动作。
 */
function setMode(m: Mode): void {
  mode.value = m
}

function addOption(): void {
  const next = String.fromCharCode(65 + form.options.length)
  form.options.push({ label: next, text: '' })
  state.options = 'EDITED'
}

function removeOption(i: number): void {
  form.options.splice(i, 1)
  state.options = 'EDITED'
}

/**
 * 配图区的「裁剪」按钮为什么不能点（空串 = 可以点）。
 *
 * ★★ 禁用必须**说出原因**（2026-11-02 · P4）：
 *   只给一个灰按钮，老师只会以为「界面坏了」或者「我哪里没做对」。
 *   这条文案直接画在按钮的 title 上，也在下方提示行显示。
 */
const cropDisabledReason = computed(() => {
  if (!batchId.value) return '这套卷还没有原卷，无法裁剪'
  if (!figures.value.length) return '这道题还没有配图，先用「框选配图」框一张'
  return ''
})

/**
 * 对**已有配图**做拆分（P4）。
 *
 * ★ 与「框选配图」是两件事，必须分开：
 *   · 框选配图 = 从原卷**新裁**一块，加到配图列表；
 *   · 裁剪     = 把**已裁出的那张**再切细（四格拼图 → 四个选项图）。
 *   合成一个按钮时，老师点了「配图」却在改已有的图，越改越乱。
 * ★ 拆分建议由后端算（`suggest_montage`：空白投影 + 字母一对一），
 *   前端只负责把块填进列表 —— 几何判据不能有第二份实现。
 */
async function splitFigure(i: number): Promise<void> {
  const f = figures.value[i]
  if (!f || !batchId.value) return
  if (cropDisabledReason.value) {
    ElMessage.warning(cropDisabledReason.value)
    return
  }
  try {
    const res = await suggestMontage(batchId.value, { page: f.page, rect: f.rect })
    if (!res.is_montage || res.blocks.length < 2) {
      ElMessage.warning(res.reason || '这张图没有可切分的分区')
      return
    }
    try {
      await ElMessageBox.confirm(
        `第 ${i + 1} 张配图可以切成 ${res.blocks.length} 块（${res.reason}）。`
        + '切完这张会被替换成切出来的几张，可再逐张删除。',
        '拆分配图',
        { type: 'info', confirmButtonText: '切', cancelButtonText: '算了' },
      )
    } catch {
      return
    }
    const out = await cropFiguresBatch(batchId.value, {
      page: f.page,
      rects: res.blocks.map((b) => b.rect),
    })
    const made: FigureSlot[] = []
    for (const c of out.items) {
      made.push({
        asset_id: c.asset_id,
        preview: await fetchAssetBlob(c.asset_id),
        width: c.width,
        height: c.height,
        page: f.page,
        rect: c.rect,
      })
    }
    if (!made.length) {
      ElMessage.warning('没有裁出任何一块，原图保留')
      return
    }
    // ★ 原子替换：先备份旧图，成功后再 revoke 它的 object URL。
    //   先 revoke 再 push 的话，中途抛异常会让这张图变成裂图。
    const old = figures.value[i]
    figures.value.splice(i, 1, ...made)
    if (old) URL.revokeObjectURL(old.preview)
    // 重画配图框：一块一个框，标签按新顺序
    boxes.value = boxes.value.filter((b) => b.tone !== 'figure')
    for (const m of made) {
      boxes.value = [...boxes.value, {
        rect: m.rect,
        label: `图${figures.value.findIndex((x) => x.asset_id === m.asset_id) + 1}`,
        tone: 'figure',
      }]
    }
    state.figures = 'EDITED'
    ElMessage.success(`已切成 ${made.length} 张`)
  } catch (e) {
    ElMessage.error(msgOf(e, '拆分配图失败'))
  }
}

async function removeFigure(i: number): Promise<void> {
  const f = figures.value[i]
  if (!f) return
  // ★★ 二次确认（2026-11-02 · P4）：配图是从原卷**重新裁**才能回来的，
  //   误删一次就得重新框一遍 —— 而 × 按钮就贴在图角上，误触概率很高。
  try {
    await ElMessageBox.confirm(
      `删除第 ${i + 1} 张配图？（删了要重新框选才能拿回来）`,
      '删除配图',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  URL.revokeObjectURL(f.preview)
  figures.value.splice(i, 1)
  // 配图框跟着重画：不重画的话，被删那张的框还留在画布上
  boxes.value = boxes.value.filter((b) => b.tone !== 'figure')
  figures.value.forEach((x, k) => {
    boxes.value = [...boxes.value, { rect: x.rect, label: `图${k + 1}`, tone: 'figure' }]
  })
  state.figures = 'EDITED'
}

function resetForm(): void {
  form.qtype = 'SINGLE_CHOICE'
  form.stem = ''
  form.options = [
    { label: 'A', text: '' }, { label: 'B', text: '' },
    { label: 'C', text: '' }, { label: 'D', text: '' },
  ]
  form.answer = ''
  form.analysis = ''
  form.score = ''
  form.difficultyP = ''
  form.cognitive = ''
  for (const k of Object.keys(state) as FieldKey[]) state[k] = 'EMPTY'
  for (const f of figures.value) URL.revokeObjectURL(f.preview)
  figures.value = []
  undoStack.value = []
  lastSnap.value = null
  editingId.value = null
  ai.open = false
  ai.result = null
  ai.checked = []
  aiMark.value = {}
  refreshBoxes()
}

function clearAll(): void {
  const seq = form.seq
  resetForm()
  form.seq = seq
}

// ══════════════════════════════════════════════════════════════
//  七、保存
// ══════════════════════════════════════════════════════════════

/** 把表单拼成写入体。
 *
 * ★ 抽成函数而不是在 `saveItem` 里就地拼：AI 校对需要「先落库再校对」，
 *   两处各拼一份的话，第二次改动只改一处，症状是「保存的题和校对过的题不是同一道」。
 */
function buildPayload() {
  return {
    seq: form.seq,
    question_type: form.qtype,
    stem_text: form.stem.trim(),
    options: form.options
      .filter((o) => o.text.trim())
      .map((o) => ({ label: o.label, text: o.text.trim() })),
    answer_text: form.answer.trim(),
    analysis_text: form.analysis.trim(),
    cognitive_level: form.cognitive,
    // ★ 空串要变 null：`Number('')` 是 0，会把「没填」存成「难度 0」
    difficulty_p: form.difficultyP === '' ? null : Number(form.difficultyP),
    score: form.score === '' ? null : Number(form.score),
    figure_asset_ids: figures.value.map((f) => f.asset_id),
    // ★ 只有「这次真的框过」才写来源位置：改成手填的题不该继承上一次的框，
    //   否则画布上会画出一个指向别处的框，老师会以为这题的来源是那一块。
    ...(lastSnap.value
      ? { source_ref: { page: pageNo.value, bbox: lastSnap.value } }
      : {}),
  }
}

async function saveItem(): Promise<void> {
  if (!paper.value) {
    ElMessage.warning('先选一套真题卷')
    return
  }
  if (!form.stem.trim()) {
    ElMessage.warning('题干不能为空（框选一次题干，或手填）')
    return
  }
  const payload = buildPayload()
  saving.value = true
  try {
    if (editingId.value) {
      await patchItem(editingId.value, payload)
      ElMessage.success(`第 ${form.seq} 题已更新`)
    } else {
      await createItem(paper.value.id, payload)
      ElMessage.success(`第 ${form.seq} 题已录入`)
    }
    const keepSeq = editingId.value ? form.seq : form.seq + 1
    clearAll()
    form.seq = keepSeq
    await loadItems()
  } catch (e) {
    ElMessage.error(msgOf(e, '保存失败'))
  } finally {
    saving.value = false
  }
}

// ══════════════════════════════════════════════════════════════
//  七·B、AI 校对（P1-1 / P1-2）
// ══════════════════════════════════════════════════════════════

/** 字段名 → 四态里的哪一个 */
function fieldKeyOf(field: string): FieldKey {
  if (field.startsWith('option:')) return 'options'
  if (field === 'stem' || field === 'answer' || field === 'analysis') return field
  return 'stem'
}

/**
 * 校对前必须先有库里的题（建议的偏移对着**库里的原文**算）。
 *
 * ★ 录入中的题还没 id，所以这里先存一次并切到「修改」模式，
 *   **不清空表单** —— 不清空是刻意的：老师框完就想看校对的意见，
 *   存完清空等于逼他再去列表里点一次「改」。
 */
async function ensureSavedForAI(): Promise<number | null> {
  if (editingId.value) return editingId.value
  if (!paper.value) {
    ElMessage.warning('先选一套真题卷')
    return null
  }
  if (!form.stem.trim()) {
    ElMessage.warning('题干为空，先框选或手填题干')
    return null
  }
  const rec = await createItem(paper.value.id, buildPayload())
  editingId.value = rec.id
  await loadItems()
  ElMessage.info('已先保存这道题，校对结果可以直接采纳')
  return rec.id
}

async function runProofread(field: string): Promise<void> {
  ai.loading = true
  ai.open = true
  ai.result = null
  ai.checked = []
  ai.field = field
  try {
    const itemId = await ensureSavedForAI()
    if (!itemId) {
      ai.open = false
      return
    }
    const r = await proofreadItem(itemId, field)
    ai.result = r
    ai.label = r.field_label

    if (r.status !== 'OK') {
      ElMessage.warning(r.warnings[0] || '本次校对不可用，题照常可存')
      return
    }
    if (r.truncated) {
      ElMessage.warning(`这段文字超过 ${2000} 字，只校对并返回了前 2000 字`)
    }
    if (!r.spans.length) {
      // ★ 「没发现问题」和「发现了但都被安全阀拦了」是两件事，
      //   后者后端会带 `ALL_DROPPED` 警告，这里要如实转达。
      const dropped = Object.values(r.dropped).some((v) => v > 0)
      ElMessage.info(
        dropped
          ? `没有可采纳的建议（${r.warnings.join('；') || '部分建议被安全阀拦下'}）`
          : '没有发现需要改的字',
      )
      return
    }
    // 默认勾选：字形级全勾（可批量），内容级一个都不勾（永远逐条）
    ai.checked = r.spans
      .map((s, i) => (s.kind === 'GLYPH' ? i : -1))
      .filter((i) => i >= 0)
  } catch (e) {
    ElMessage.error(msgOf(e, '校对失败'))
    ai.open = false
  } finally {
    ai.loading = false
  }
}

function toggleCheck(i: number): void {
  const at = ai.checked.indexOf(i)
  if (at >= 0) ai.checked.splice(at, 1)
  else ai.checked.push(i)
}

function checkAllGlyph(): void {
  if (!ai.result) return
  const glyph = ai.result.spans
    .map((s, i) => (s.kind === 'GLYPH' ? i : -1))
    .filter((i) => i >= 0)
  ai.checked = [...new Set([...ai.checked, ...glyph])]
}

function checkNone(): void {
  ai.checked = []
}

function checkAll(): void {
  if (!ai.result) return
  ai.checked = ai.result.spans.map((_s, i) => i)
}

/** 采纳勾选的建议（一次调用 = 一条审计）。 */
async function applyChecked(): Promise<void> {
  if (!ai.result || !ai.checked.length) {
    ElMessage.warning('先勾选要采纳的建议')
    return
  }
  const itemId = editingId.value
  if (!itemId) {
    ElMessage.warning('这道题还没保存，无法采纳')
    return
  }
  const spans = ai.checked
    .slice()
    .sort((a, b) => a - b)
    .map((i) => ai.result!.spans[i])

  ai.applying = true
  try {
    const rec = await applyAiText(itemId, ai.field, spans)
    syncFromRecord(rec, ai.field)
    ElMessage.success(`已采纳 ${spans.length} 条`)
    ai.open = false
    ai.result = null
    ai.checked = []
    await loadItems()
  } catch (e) {
    ElMessage.error(msgOf(e, '采纳失败'))
  } finally {
    ai.applying = false
  }
}

/** 采纳后把库里的最新值写回表单，并标成 `EDITED`。 */
function syncFromRecord(rec: ExamItemRecord, field: string): void {
  if (field === 'stem') form.stem = rec.stem_text
  else if (field === 'answer') form.answer = rec.answer_text
  else if (field === 'analysis') form.analysis = rec.analysis_text
  else if (field.startsWith('option:')) {
    form.options = (rec.options || []).map((o) => ({ label: o.label, text: o.text }))
  }
  // ★ 标 `EDITED`：AI 改过的字段**同样**不许被重新框选静默覆盖。
  //   否则「框一次 → 采纳 → 再框一次」会把采纳结果丢掉，而且没有任何提示。
  state[fieldKeyOf(field)] = 'EDITED'
  mergeAiMark(rec)
}

function mergeAiMark(rec: ExamItemRecord): void {
  const next: Record<string, string> = {}
  for (const [k, v] of Object.entries(rec.ai_applied || {})) {
    if (v && typeof v.before === 'string') next[k] = v.before
  }
  aiMark.value = next
}

/** 字段旁的徽标文案：有留痕才显示。 */
function aiMarkOf(field: string): string {
  return aiMark.value[field] || ''
}

async function editItem(it: ExamItemRecord): Promise<void> {
  editingId.value = it.id
  form.seq = it.seq
  form.qtype = it.question_type
  form.stem = it.stem_text
  form.options = (it.options || []).map((o) => ({ label: o.label, text: o.text }))
  form.answer = it.answer_text || ''
  form.analysis = it.analysis_text || ''
  form.score = it.score != null ? String(Number(it.score)) : ''
  form.difficultyP = it.difficulty_p != null ? String(Number(it.difficulty_p)) : ''
  form.cognitive = it.cognitive_level || ''
  for (const k of Object.keys(state) as FieldKey[]) state[k] = 'FILLED'
  undoStack.value = []
  // ★ 换了一道题，上一次的校对结果必须清掉：偏移是相对**上一道题的原文**算的，
  //   留着它就像拿别人的尺子量自己的布 —— 看起来有结果，位置全错。
  ai.open = false
  ai.result = null
  ai.checked = []
  mergeAiMark(it)
  ElMessage.info(`正在修改第 ${it.seq} 题`)
}

// ══════════════════════════════════════════════════════════════
//  七之二、整卷批量校对（P1-3）
// ══════════════════════════════════════════════════════════════

/** 清空整卷校对状态（换卷/换课程时调） */
function resetBulk(): void {
  bulk.loading = false
  bulk.running = false
  bulk.busyId = 0
  bulk.hint = ''
  bulk.runId = 0
  bulk.total = 0
  bulk.pending = 0
  bulk.glyph = 0
  bulk.content = 0
  bulk.stale = 0
  bulk.missed = 0
  bulk.buckets = []
}

async function loadSuggestions(): Promise<void> {
  if (!paper.value) return
  bulk.loading = true
  try {
    const res = await listPaperSuggestions(paper.value.id)
    bulk.runId = res.run_id
    bulk.total = res.total
    bulk.pending = res.pending
    bulk.glyph = res.glyph
    bulk.content = res.content
    bulk.stale = res.stale
    bulk.buckets = res.items
  } catch (e) {
    ElMessage.error(msgOf(e, '校对建议加载失败'))
  } finally {
    bulk.loading = false
  }
}

/**
 * 投递整卷校对。
 *
 * ★ 先确认再发：一次整卷校对 = 「题 × 字段」次模型调用（一套 25 题的卷子
 *   在一百次上下），而它**不扣积分** —— 没有任何页面会告诉他这次花了多少。
 *   确认框里给出题数，是老师在点下去之前唯一能看到的量级。
 */
async function runPaperProofread(): Promise<void> {
  if (!paper.value) return
  if (!items.value.length) {
    ElMessage.warning('这套卷还没有录入的题，先录题再校对')
    return
  }
  try {
    await ElMessageBox.confirm(
      `将按「题 × 字段」逐个调用模型校对这套卷的 ${items.value.length} 道题。`
      + '校对**不改原文**，只产出建议，采纳与否由你逐条决定。',
      '整卷校对',
      { confirmButtonText: '开始校对', cancelButtonText: '取消' },
    )
  } catch {
    return
  }

  bulk.running = true
  bulk.hint = ''
  try {
    const res = await proofreadPaper(paper.value.id)
    if (res.queued) {
      // ★ 任务还没跑，这里**不能**报「发现 0 处」
      bulk.hint = `已投递（任务 #${res.run_id}）。跑完后点「刷新」看建议`
        + '；进度可在任务中心查看。'
      return
    }
    const s = res.summary
    if (!s) {
      bulk.hint = '校对返回了空结果，请点「刷新」重看'
      return
    }
    const miss = s.fields_failed + s.fields_unavailable + s.fields_skipped
    bulk.missed = miss
    bulk.hint = `扫了 ${s.fields_done} / ${s.fields_total} 个字段，`
      + `发现 ${s.suggestion_count} 处`
      + (s.glyph ? `（字形 ${s.glyph}` : '')
      + (s.glyph && s.content ? ` / 内容 ${s.content}）` : (s.glyph ? '）' : ''))
      + (s.aborted
        // ★ 中止（余额不足）必须单独说：说成「N 个字段没校成」会让人以为是模型坏了
        ? `；已中止：${s.aborted_reason || '积分余额不足'}`
        : (miss ? `；有 ${miss} 个字段没校成，见任务详情` : ''))
      + (s.fields_truncated ? `；${s.fields_truncated} 个字段超长只校了前 2000 字` : '')
    await loadSuggestions()
  } catch (e) {
    // ★ 上限拒绝（400）会把真实字段数写在 message 里，必须原样透出来：
    //   换成「校对失败」四个字，老师只能猜为什么。
    ElMessage.error(msgOf(e, '整卷校对失败'))
  } finally {
    bulk.running = false
  }
}

/**
 * 采纳一条。
 *
 * ★ 采纳成功后**只更新这一条 + 该字段的「改过」标记**，不整页刷新。
 *   整页刷会让老师正在编辑的表单被覆盖（`syncFromRecord` 会重写 form），
 *   而他可能刚在这道题上手打了个字。
 */
async function adoptOne(row: SuggestionRecord): Promise<void> {
  if (bulk.busyId) return
  bulk.busyId = row.id
  try {
    const res = await adoptSuggestion(row.id)
    if (res.already) {
      ElMessage.info('这条之前已经采纳过了')
    } else {
      ElMessage.success(`已采纳：${row.before} → ${row.after}`)
    }
    row.status = res.status

    await loadItems()
    const rec = items.value.find((i) => i.id === row.item_id)
    if (rec) {
      // 「AI 改过」徽标：不标的话老师看的是 AI 写的字，却以为那是卷面原文
      mergeAiMark(rec)
      if (editingId.value === row.item_id) {
        // ★ 表单里那个字段必须跟着变。不跟着变，老师会以为采纳没生效，
        //   然后再点一次「保存」把 AI 的改动覆盖回旧文本 —— 而这一来
        //   审计里就有了一条「改了但文本没变」的记录。
        syncFromRecord(rec, row.field)
        state[fieldKeyOf(row.field)] = 'EDITED'
      }
    }

    // ★★ 重新拉一次列表，**不自己算哪些建议过期了**。
    //   理由：这一条改动会让同字段后面那些建议的偏移整体平移
    //   （`after` 与 `before` 长度不等时），而「平移多少」取决于改动长度 ——
    //   前端猜错的表现是「点了采纳却改在另一个位置」，而那正是形近字，
    //   肉眼完全看不出。`is_stale` 由后端拿原文逐字算，前端只负责显示。
    await loadSuggestions()
  } catch (e) {
    ElMessage.error(msgOf(e, '采纳失败'))
    // 过期（409）后必须重取一次：`is_stale` 是后端现算的，
    // 不重取得等老师自己点「刷新」才发现这条已经不能用了。
    await loadSuggestions()
  } finally {
    bulk.busyId = 0
  }
}

async function ignoreOne(row: SuggestionRecord): Promise<void> {
  if (bulk.busyId) return
  bulk.busyId = row.id
  try {
    const res = await ignoreSuggestion(row.id)
    row.status = res.status
    bulk.pending = bulk.buckets
      .flatMap((b) => b.suggestions)
      .filter((s) => s.status === 'PENDING').length
    ElMessage.info('已忽略（原文未改）')
  } catch (e) {
    ElMessage.error(msgOf(e, '忽略失败'))
  } finally {
    bulk.busyId = 0
  }
}

/** 点建议里的题号 → 切到那道题（面板不关，方便接着看下一条） */
async function jumpToItem(itemId: number): Promise<void> {
  const rec = items.value.find((i) => i.id === itemId)
  if (!rec) return
  await editItem(rec)
}

// ══════════════════════════════════════════════════════════════
//  八、杂项
// ══════════════════════════════════════════════════════════════

function onKeydown(ev: KeyboardEvent): void {
  const mod = ev.ctrlKey || ev.metaKey
  if (mod && ev.key.toLowerCase() === 'z') {
    const el = document.activeElement
    // ★ 在输入框里按 Ctrl+Z 要交给浏览器（撤自己刚打的字），
    //   抢过来撤字段会让老师觉得「撤销坏掉了」。
    if (el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement) return
    ev.preventDefault()
    undo()
  }
  if (ev.key === 'Escape') {
    canvasRef.value?.cancelDraft()
  }
}

function msgOf(e: unknown, fallback: string): string {
  return e instanceof Error && e.message ? e.message : fallback
}

function statePill(field: FieldKey): string {
  const s = state[field]
  return {
    EMPTY: '待框选', RECOGNIZING: '识别中', FILLED: '已识别', EDITED: '已手改',
  }[s]
}

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown)
  revokePageImage()
  for (const f of figures.value) URL.revokeObjectURL(f.preview)
})
</script>

<template>
  <div class="zf-entry">
    <!-- ══ 顶部：课程 / 卷 / 上传 ══ -->
    <div class="zf-entry__bar">
      <div class="zf-entry__bar-left">
        <el-select
          v-model="courseId"
          placeholder="选择课程"
          size="small"
          style="width: 160px"
        >
          <el-option
            v-for="c in courses"
            :key="c.id"
            :label="c.name"
            :value="c.id"
          />
        </el-select>

        <el-select
          v-model="paper"
          value-key="id"
          placeholder="选择真题卷"
          size="small"
          style="width: 260px"
        >
          <el-option
            v-for="p in papers"
            :key="p.id"
            :label="`${p.year || '—'} ${p.title}（${p.recorded_count}/${p.item_count || '?'}）`"
            :value="p"
            @click="selectPaper(p)"
          />
        </el-select>

        <el-button size="small" @click="openPaperDialog">新建卷</el-button>
      </div>

      <div class="zf-entry__bar-right">
        <span class="zf-entry__progress">已录 {{ progressText }} 题</span>
        <el-button
          size="small"
          type="primary"
          :loading="uploading"
          :disabled="!paper"
          @click="pickFile"
        >
          {{ batchId ? '重新上传原卷' : '上传原卷' }}
        </el-button>
        <input
          ref="fileInput"
          type="file"
          accept=".pdf,.png,.jpg,.jpeg,.webp"
          hidden
          @change="onFilePicked"
        >
        <RouterLink class="zf-entry__back" :to="{ name: 'ExamProfile' }">
          返回真题
        </RouterLink>
      </div>
    </div>

    <!-- ══ 主体：左画布 / 右表单 ══ -->
    <div class="zf-entry__body">
      <!-- ── 左：取景器 ── -->
      <div class="zf-entry__left">
        <div class="zf-entry__toolbar">
          <div class="zf-entry__pager">
            <el-button
              size="small"
              text
              :disabled="pageNo <= 1 || busy"
              @click="gotoPage(pageNo - 1)"
            >
              ‹
            </el-button>
            <span>第 {{ pageNo }} / {{ totalPages || '—' }} 页</span>
            <el-button
              size="small"
              text
              :disabled="pageNo >= totalPages || busy"
              @click="gotoPage(pageNo + 1)"
            >
              ›
            </el-button>
          </div>
          <div class="zf-entry__hint">
            在左侧拖出一个框 → 自动填入右侧
          </div>
        </div>

        <div v-if="!paper" class="zf-entry__empty">
          先选一套真题卷（没有就新建一套），再上传原卷
        </div>
        <div v-else-if="!batchId" class="zf-entry__empty">
          这套卷还没有原卷。点右上「上传原卷」开始录入
        </div>
        <div v-else-if="pageImage" class="zf-entry__canvas-wrap">
          <SelectionCanvas
            ref="canvasRef"
            :src="pageImage"
            :width="detail?.width || 0"
            :height="detail?.height || 0"
            :boxes="boxes"
            :busy="busy"
            @select="onSelect"
          />
        </div>
        <div v-else class="zf-entry__empty">页面加载中…</div>
      </div>

      <!-- ── 右：指挥台 ── -->
      <div class="zf-entry__right">
        <div class="zf-entry__panel-head">
          <span class="zf-entry__panel-title">
            {{ editingId ? `修改第 ${form.seq} 题` : '录入一道题' }}
          </span>
          <el-button size="small" text @click="clearAll">清空</el-button>
        </div>

        <!-- ── AI 校对结果（P1-1/P1-2）：默认不出现，点了「AI」才有 ── -->
        <div v-if="ai.open" class="zf-ai">
          <div class="zf-ai__head">
            <span class="zf-ai__title">AI 校对 · {{ ai.label }}</span>
            <span
              v-if="ai.result && ai.result.status === 'OK'"
              class="zf-ai__count"
            >
              字形 {{ ai.result.counts.glyph }} · 内容 {{ ai.result.counts.content }}
            </span>
            <el-button size="small" text @click="ai.open = false">收起</el-button>
          </div>

          <div v-if="ai.loading" class="zf-ai__tip">正在校对…</div>

          <div
            v-else-if="!ai.result || ai.result.status !== 'OK'"
            class="zf-ai__tip"
          >
            {{ ai.result?.error || '本次校对不可用' }}（不影响保存）
          </div>

          <div v-else-if="!ai.result.spans.length" class="zf-ai__tip">
            没有发现需要改的字。
          </div>

          <template v-else>
            <div class="zf-ai__bar">
              <el-button size="small" @click="checkAllGlyph">勾字形级</el-button>
              <el-button size="small" @click="checkAll">全勾</el-button>
              <el-button size="small" text @click="checkNone">全不勾</el-button>
            </div>
            <ul class="zf-ai__list">
              <li v-for="(s, i) in ai.result.spans" :key="i" class="zf-ai__row">
                <el-checkbox
                  :model-value="ai.checked.includes(i)"
                  @change="toggleCheck(i)"
                />
                <div class="zf-ai__body">
                  <div class="zf-ai__diff">
                    <span class="zf-ai__hit">{{ s.before }}</span>
                    <span class="zf-ai__arrow">→</span>
                    <span class="zf-ai__new">{{ s.after }}</span>
                    <span
                      class="zf-ai__kind"
                      :class="`is-${s.kind.toLowerCase()}`"
                    >
                      {{ s.kind === 'GLYPH' ? '字形' : '内容' }}
                    </span>
                  </div>
                  <div v-if="s.reason" class="zf-ai__reason">{{ s.reason }}</div>
                </div>
              </li>
            </ul>
            <div class="zf-ai__foot">
              <el-button size="small" text @click="ai.open = false">稍后</el-button>
              <el-button
                size="small"
                type="primary"
                :loading="ai.applying"
                :disabled="!ai.checked.length"
                @click="applyChecked"
              >
                采纳所选（{{ ai.checked.length }}）
              </el-button>
            </div>
            <div class="zf-ai__tip">
              采纳会记一条审计，并保留这段文字<strong>录入时的原文</strong>。
              数字、单位、运算符被改动的建议不会出现在这里。
            </div>
          </template>
        </div>

        <!-- 框选模式 -->
        <div class="zf-field">
          <label class="zf-field__label">框选模式</label>
          <el-radio-group v-model="mode" size="small">
            <el-radio-button
              v-for="m in modeOptions"
              :key="m.value"
              :value="m.value"
            >
              {{ m.label }}
            </el-radio-button>
          </el-radio-group>
          <div class="zf-field__tip">
            整题：框一次填全套；逐项：先选字段再框，只填那一格
          </div>
        </div>

        <!-- 题型 + 题号 -->
        <div class="zf-field zf-field--row">
          <div class="zf-field__col">
            <label class="zf-field__label">题型</label>
            <el-select v-model="form.qtype" size="small">
              <el-option
                v-for="q in qtypeOptions"
                :key="q.value"
                :label="q.label"
                :value="q.value"
              />
            </el-select>
          </div>
          <div class="zf-field__col zf-field__col--narrow">
            <label class="zf-field__label">题号</label>
            <el-input v-model.number="form.seq" size="small" type="number" min="1" />
          </div>
        </div>

        <!-- 题干 -->
        <div class="zf-field">
          <div class="zf-field__head">
            <label class="zf-field__label">题干</label>
            <span class="zf-pill" :class="`is-${state.stem.toLowerCase()}`">
              {{ statePill('stem') }}
            </span>
            <button
              class="zf-pick"
              :class="{ 'is-on': mode === 'STEM' }"
              type="button"
              @click="setMode('STEM')"
            >
              框选
            </button>
            <button
              class="zf-pick zf-pick--ai"
              type="button"
              :disabled="ai.loading"
              title="AI 校对：只找形近字/断行粘连，不改写原文"
              @click="runProofread('stem')"
            >
              AI
            </button>
            <span
              v-if="aiMarkOf('stem')"
              class="zf-ai-mark"
              :title="`录入时的原文：${aiMarkOf('stem')}`"
            >AI 改过</span>
          </div>
          <el-input
            v-model="form.stem"
            type="textarea"
            :rows="5"
            placeholder="框选题干，或直接粘贴/手打"
            @focus="onFieldFocus('stem')"
            @input="onFieldInput('stem')"
          />
        </div>

        <!-- 选项 -->
        <div v-if="showOptions" class="zf-field">
          <div class="zf-field__head">
            <label class="zf-field__label">选项</label>
            <span class="zf-pill" :class="`is-${state.options.toLowerCase()}`">
              {{ statePill('options') }}
            </span>
            <button
              class="zf-pick"
              :class="{ 'is-on': mode === 'OPTIONS' }"
              type="button"
              @click="setMode('OPTIONS')"
            >
              整块框
            </button>
          </div>
          <div v-for="(o, i) in form.options" :key="i" class="zf-option-row">
            <span class="zf-option-row__label">{{ o.label }}</span>
            <!-- ★ 逐项框选：双栏卷面整块框会把 A/B 和 C/D 拼成两行错位，
                 这时唯一可行的就是一项一项框。 -->
            <button
              class="zf-pick"
              :class="{ 'is-on': mode === ('OPTION_' + o.label) }"
              type="button"
              @click="setMode(('OPTION_' + o.label) as Mode)"
            >
              框
            </button>
            <!-- ★ 逐项校对：整块校对会把 A/B 的错算到 C/D 上，
                 而选项正文短，逐项调用的成本并不高。 -->
            <button
              class="zf-pick zf-pick--ai"
              type="button"
              :disabled="ai.loading"
              title="AI 校对这一项"
              @click="runProofread(`option:${o.label}`)"
            >
              AI
            </button>
            <el-input
              v-model="o.text"
              size="small"
              placeholder="选项内容"
              @focus="onFieldFocus('options')"
              @input="onFieldInput('options')"
            />
            <el-button size="small" text @click="removeOption(i)">删</el-button>
          </div>
          <el-button size="small" text @click="addOption">+ 加一项</el-button>
        </div>

        <!-- 答案 / 分值 -->
        <div class="zf-field zf-field--row">
          <div class="zf-field__col">
            <div class="zf-field__head">
              <label class="zf-field__label">答案</label>
              <span class="zf-pill" :class="`is-${state.answer.toLowerCase()}`">
                {{ statePill('answer') }}
              </span>
              <button
                class="zf-pick"
                :class="{ 'is-on': mode === 'ANSWER' }"
                type="button"
                @click="setMode('ANSWER')"
              >
                框选
              </button>
              <button
                class="zf-pick zf-pick--ai"
                type="button"
                :disabled="ai.loading"
                title="AI 校对答案原文"
                @click="runProofread('answer')"
              >
                AI
              </button>
              <span
                v-if="aiMarkOf('answer')"
                class="zf-ai-mark"
                :title="`录入时的原文：${aiMarkOf('answer')}`"
              >AI 改过</span>
            </div>
            <el-input
              v-model="form.answer"
              size="small"
              placeholder="卷面原文，如 A / 正确 / 3.5"
              @focus="onFieldFocus('answer')"
              @input="onFieldInput('answer')"
            />
          </div>
          <div class="zf-field__col zf-field__col--narrow">
            <div class="zf-field__head">
              <label class="zf-field__label">分值</label>
              <span class="zf-pill" :class="`is-${state.score.toLowerCase()}`">
                {{ statePill('score') }}
              </span>
            </div>
            <el-input
              v-model="form.score"
              size="small"
              placeholder="如 2"
              @focus="onFieldFocus('score')"
              @input="onFieldInput('score')"
            />
          </div>
        </div>

        <!-- 解析 -->
        <div class="zf-field">
          <div class="zf-field__head">
            <label class="zf-field__label">解析</label>
            <span class="zf-pill" :class="`is-${state.analysis.toLowerCase()}`">
              {{ statePill('analysis') }}
            </span>
            <button
              class="zf-pick"
              :class="{ 'is-on': mode === 'ANALYSIS' }"
              type="button"
              @click="setMode('ANALYSIS')"
            >
              框选
            </button>
            <button
              class="zf-pick zf-pick--ai"
              type="button"
              :disabled="ai.loading"
              title="AI 校对解析原文"
              @click="runProofread('analysis')"
            >
              AI
            </button>
            <span
              v-if="aiMarkOf('analysis')"
              class="zf-ai-mark"
              :title="`录入时的原文：${aiMarkOf('analysis')}`"
            >AI 改过</span>
          </div>
          <el-input
            v-model="form.analysis"
            type="textarea"
            :rows="3"
            placeholder="可空。真题常常没有解析"
            @focus="onFieldFocus('analysis')"
            @input="onFieldInput('analysis')"
          />
        </div>

        <!-- 认知层级 / 难度系数 -->
        <div class="zf-field zf-field--row">
          <div class="zf-field__col">
            <label class="zf-field__label">认知层级</label>
            <el-select v-model="form.cognitive" size="small" clearable placeholder="未标">
              <el-option
                v-for="c in cognitiveOptions"
                :key="c.value"
                :label="c.label"
                :value="c.value"
              />
            </el-select>
            <div class="zf-field__tip">不给 AI 猜：猜错会让画像整体偏移</div>
          </div>
          <div class="zf-field__col zf-field__col--narrow">
            <label class="zf-field__label">难度系数</label>
            <el-input
              v-model="form.difficultyP"
              size="small"
              placeholder="0~1，可空"
            />
            <div class="zf-field__tip">卷面印的那个，不是我判的难度</div>
          </div>
        </div>

        <!-- 配图 -->
        <div class="zf-field">
          <div class="zf-field__head">
            <label class="zf-field__label">配图</label>
            <span class="zf-pill" :class="`is-${state.figures.toLowerCase()}`">
              {{ statePill('figures') }}
            </span>
            <!-- ★ 两个按钮各管一件事（P4）：
                 「框选配图」新增一张；「裁剪」把已有那张再切细。
                 合成一个按钮时，老师点了"配图"却在改已有的图。 -->
            <button
              class="zf-pick"
              :class="{ 'is-on': mode === 'FIGURE' }"
              type="button"
              title="从原卷框一块，新裁一张配图"
              @click="setMode('FIGURE')"
            >
              + 框选配图
            </button>
            <button
              class="zf-pick"
              type="button"
              :disabled="!!cropDisabledReason"
              :title="cropDisabledReason || '把这张配图再切细（如四格拼图）'"
              @click="splitFigure(0)"
            >
              裁剪
            </button>
          </div>
          <div v-if="figures.length" class="zf-figs">
            <div v-for="(f, i) in figures" :key="f.asset_id" class="zf-figs__item">
              <img :src="f.preview" :alt="`配图 ${i + 1}`">
              <button
                class="zf-figs__del"
                type="button"
                :title="`删除第 ${i + 1} 张配图`"
                @click="removeFigure(i)"
              >×</button>
              <button
                class="zf-figs__split"
                type="button"
                :title="`把第 ${i + 1} 张再切细`"
                @click="splitFigure(i)"
              >切</button>
            </div>
          </div>
          <!-- ★ 禁用原因写出来，不只靠灰按钮（P4） -->
          <div v-if="cropDisabledReason" class="zf-field__tip is-warn">
            {{ cropDisabledReason }}
          </div>
          <div v-else class="zf-field__tip">
            「框选配图」新裁一张；「裁剪/切」把已裁出的那张再切细（例如四格拼图拆成四个选项图）
          </div>
        </div>

        <!-- 操作 -->
        <div class="zf-entry__actions">
          <el-button
            type="primary"
            :loading="saving"
            @click="saveItem"
          >
            {{ editingId ? '保存修改' : '确认本题' }}
          </el-button>
          <el-button :disabled="!undoStack.length" @click="undo">撤销 (Ctrl+Z)</el-button>
        </div>

        <!-- 整卷批量校对（P1-3） -->
        <section v-if="paper" class="zf-bulk">
          <header class="zf-bulk__head">
            <span class="zf-bulk__title">整卷校对</span>
            <span v-if="bulk.total" class="zf-bulk__stat">
              待处理 <b>{{ bulk.pending }}</b>
              <template v-if="bulk.glyph"> · 字形 {{ bulk.glyph }}</template>
              <template v-if="bulk.content"> · 内容 {{ bulk.content }}</template>
              <template v-if="bulk.stale"> · <em>{{ bulk.stale }} 条已过期</em></template>
            </span>
            <span v-else class="zf-dim zf-bulk__stat">这套卷还没批量校过</span>
            <div class="zf-bulk__acts">
              <el-button
                size="small"
                :loading="bulk.running"
                :disabled="!recordedCount"
                @click="runPaperProofread"
              >
                整卷校对
              </el-button>
              <el-button size="small" :loading="bulk.loading" @click="loadSuggestions">
                刷新
              </el-button>
            </div>
          </header>

          <p v-if="bulk.hint" class="zf-bulk__hint">{{ bulk.hint }}</p>

          <div v-if="bulk.buckets.length" v-loading="bulk.loading" class="zf-bulk__list">
            <div v-for="b in bulk.buckets" :key="b.item_id" class="zf-bulk__group">
              <button class="zf-bulk__seq" type="button" @click="jumpToItem(b.item_id)">
                第 {{ b.seq }} 题
                <span class="zf-dim">{{ b.stem }}</span>
              </button>
              <div
                v-for="s in b.suggestions"
                :key="s.id"
                class="zf-bulk__row"
                :class="{
                  'is-stale': s.is_stale,
                  'is-done': s.status !== 'PENDING',
                }"
              >
                <span class="zf-bulk__tag" :class="`is-${s.kind.toLowerCase()}`">
                  {{ s.kind === 'GLYPH' ? '字形' : '内容' }}
                </span>
                <span class="zf-bulk__field">{{ s.field_label }}</span>
                <span class="zf-bulk__diff">
                  <del>{{ s.before }}</del>
                  <span class="zf-bulk__arrow">→</span>
                  <ins>{{ s.after }}</ins>
                </span>
                <span class="zf-dim zf-bulk__reason">{{ s.reason }}</span>
                <span v-if="s.is_stale" class="zf-bulk__state">原文已改，需重新校对</span>
                <span v-else-if="s.status === 'ADOPTED'" class="zf-bulk__state">已采纳</span>
                <span v-else-if="s.status === 'IGNORED'" class="zf-bulk__state">已忽略</span>
                <template v-else>
                  <button
                    class="zf-bulk__btn is-primary"
                    type="button"
                    :disabled="bulk.busyId === s.id"
                    @click="adoptOne(s)"
                  >
                    采纳
                  </button>
                  <button
                    class="zf-bulk__btn"
                    type="button"
                    :disabled="bulk.busyId === s.id"
                    @click="ignoreOne(s)"
                  >
                    忽略
                  </button>
                </template>
              </div>
            </div>
          </div>
          <p v-else-if="!bulk.loading && bulk.runId" class="zf-bulk__empty">
            <!-- ★ 只说「没有待处理建议」（列表里就是 0 条，是事实），
                 不说「没有发现问题」（那是结论 —— 有字段没校成时它就是假话） -->
            <template v-if="bulk.missed">
              这批没有待处理建议，但有 {{ bulk.missed }} 个字段没校成，见上方说明
            </template>
            <template v-else>这批没有待处理建议</template>
          </p>
        </section>

        <!-- 已录题目 -->
        <el-collapse class="zf-entry__list">
          <el-collapse-item :title="`已录 ${recordedCount} 题`" name="items">
            <div
              v-for="it in items"
              :key="it.id"
              class="zf-item-row"
              :class="{ 'is-active': editingId === it.id }"
              @click="editItem(it)"
            >
              <span class="zf-item-row__seq">{{ it.seq }}</span>
              <span class="zf-item-row__type">{{ it.question_type_display }}</span>
              <span class="zf-item-row__stem">{{ it.stem_text.slice(0, 28) }}</span>
            </div>
            <div v-if="!items.length" class="zf-entry__empty-inline">
              这套卷还没有录入的题
            </div>
          </el-collapse-item>
        </el-collapse>
      </div>
    </div>

    <!-- 新建卷 -->
    <el-dialog v-model="showPaperDialog" title="新建真题卷" width="420px">
      <div class="zf-field">
        <label class="zf-field__label">卷名</label>
        <el-input v-model="newPaper.title" placeholder="如 2020 年浙江省机械类专业真题" />
      </div>
      <div class="zf-field zf-field--row">
        <div class="zf-field__col zf-field__col--narrow">
          <label class="zf-field__label">年份</label>
          <el-input v-model="newPaper.year" type="number" />
        </div>
        <div class="zf-field__col">
          <label class="zf-field__label">考试类型</label>
          <el-select v-model="newPaper.exam_type">
            <el-option
              v-for="t in examTypeOptions"
              :key="t.value"
              :label="t.label"
              :value="t.value"
            />
          </el-select>
        </div>
      </div>
      <div class="zf-field">
        <label class="zf-field__label">卷面题数（可空）</label>
        <el-input v-model="newPaper.item_count" type="number" placeholder="如 25" />
        <div class="zf-field__tip">
          填了才能标「已校」：题数对不上说明没录完，残缺真题会算错「考了几次」
        </div>
      </div>
      <template #footer>
        <el-button @click="showPaperDialog = false">取消</el-button>
        <el-button type="primary" @click="submitPaper">建立</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.zf-entry {
  display: flex;
  flex-direction: column;
  /* ★ 顶栏 56px 是全局常量；用 calc 钉死高度，左右两栏才能各自滚动。
     不钉的话整页跟着右栏一起滚，画布会滚出视野 —— 而框选要一直看着画布。 */
  height: calc(100vh - 56px);
  background: var(--zf-bg-page);
}

.zf-entry__bar {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-4);
  padding: var(--zf-space-3) var(--zf-space-5);
  background: var(--zf-bg-surface);
  border-bottom: 1px solid var(--zf-border);
  flex-wrap: wrap;
}

.zf-entry__bar-left,
.zf-entry__bar-right {
  display: flex;
  align-items: center;
  gap: var(--zf-space-3);
}

.zf-entry__progress {
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
}

.zf-entry__back {
  font-size: var(--zf-text-sm);
  color: var(--zf-brand);
  text-decoration: none;
}

.zf-entry__body {
  flex: 1;
  min-height: 0;
  display: grid;
  grid-template-columns: minmax(0, 1fr) 420px;
  gap: 0;
}

.zf-entry__left {
  min-width: 0;
  display: flex;
  flex-direction: column;
  border-right: 1px solid var(--zf-border);
  overflow: hidden;
}

.zf-entry__toolbar {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: var(--zf-space-2) var(--zf-space-4);
  background: var(--zf-bg-surface);
  border-bottom: 1px solid var(--zf-border-subtle);
}

.zf-entry__pager {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
}

.zf-entry__hint {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}

.zf-entry__canvas-wrap {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: var(--zf-space-4);
}

.zf-entry__empty {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: var(--zf-text-sm);
  color: var(--zf-text-tertiary);
}

.zf-entry__empty-inline {
  font-size: var(--zf-text-sm);
  color: var(--zf-text-tertiary);
  padding: var(--zf-space-2) 0;
}

.zf-entry__right {
  min-width: 0;
  overflow-y: auto;
  padding: var(--zf-space-4) var(--zf-space-5) var(--zf-space-8);
  background: var(--zf-bg-surface);
}

.zf-entry__panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: var(--zf-space-3);
}

.zf-entry__panel-title {
  font-size: var(--zf-text-md);
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-text-primary);
}

.zf-field {
  margin-bottom: var(--zf-space-3);
}

.zf-field--row {
  display: flex;
  gap: var(--zf-space-3);
}

.zf-field__col {
  flex: 1;
  min-width: 0;
}

.zf-field__col--narrow {
  flex: 0 0 96px;
}

.zf-field__head {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
}

.zf-field__label {
  display: block;
  font-size: var(--zf-text-sm);
  font-weight: var(--zf-weight-medium);
  color: var(--zf-text-secondary);
  margin-bottom: var(--zf-space-1);
}

.zf-field__tip {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
  line-height: 1.5;
  margin-top: 2px;
}

.zf-pill {
  font-size: 11px;
  line-height: 16px;
  padding: 0 6px;
  border-radius: 8px;
  margin-bottom: var(--zf-space-1);
}

.zf-pill.is-empty {
  color: var(--zf-text-tertiary);
  background: var(--zf-bg-subtle);
}

.zf-pill.is-filled {
  color: #1f9d55;
  background: rgba(31, 157, 85, 0.1);
}

.zf-pill.is-edited {
  color: #b7791f;
  background: rgba(183, 121, 31, 0.12);
}

.zf-pill.is-recognizing {
  color: #2f6fed;
  background: rgba(47, 111, 237, 0.1);
}

.zf-pick {
  margin-left: auto;
  font-size: 11px;
  line-height: 16px;
  padding: 0 6px;
  margin-bottom: var(--zf-space-1);
  border: 1px solid var(--zf-border);
  border-radius: 8px;
  background: var(--zf-bg-surface);
  color: var(--zf-text-secondary);
  cursor: pointer;
  white-space: nowrap;
}

.zf-pick.is-on {
  border-color: #2f6fed;
  color: #2f6fed;
  background: rgba(47, 111, 237, 0.08);
}

.zf-option-row .zf-pick {
  margin-left: 0;
  margin-bottom: 0;
}

/* ── AI 校对（P1-1/P1-2）────────────────────────────────── */

/* ★ 用紫色而不是主题蓝：「AI」和「框选」挨在一起，同色会让老师点错，
   而两者的后果完全不同（一个发请求花钱，一个只是换个框选目标）。 */
.zf-pick--ai {
  margin-left: 0;
  border-color: rgba(124, 58, 237, 0.35);
  color: #7c3aed;
}

.zf-pick--ai:hover:not(:disabled) {
  background: rgba(124, 58, 237, 0.08);
}

.zf-pick--ai:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.zf-ai-mark {
  font-size: 11px;
  line-height: 16px;
  padding: 0 6px;
  margin-bottom: var(--zf-space-1);
  border-radius: 8px;
  color: #7c3aed;
  background: rgba(124, 58, 237, 0.1);
  cursor: help;
  white-space: nowrap;
}

.zf-ai {
  margin-bottom: var(--zf-space-3);
  padding: var(--zf-space-3);
  border: 1px solid rgba(124, 58, 237, 0.28);
  border-radius: var(--zf-radius-md, 10px);
  background: rgba(124, 58, 237, 0.04);
}

.zf-ai__head {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  margin-bottom: var(--zf-space-2);
}

.zf-ai__title {
  font-size: 13px;
  font-weight: 600;
  color: var(--zf-text-primary);
}

.zf-ai__count {
  margin-left: auto;
  font-size: 11px;
  color: var(--zf-text-secondary);
}

.zf-ai__bar {
  display: flex;
  gap: var(--zf-space-2);
  margin-bottom: var(--zf-space-2);
}

.zf-ai__list {
  margin: 0;
  padding: 0;
  list-style: none;
  max-height: 260px;
  overflow-y: auto;
}

.zf-ai__row {
  display: flex;
  gap: var(--zf-space-2);
  padding: 6px 0;
  border-top: 1px solid var(--zf-border-subtle);
}

.zf-ai__body {
  min-width: 0;
}

.zf-ai__diff {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: var(--zf-text-sm);
}

/* ★ 改前划掉、改后加重：只靠颜色区分在投影/打印场景下会看不见。 */
.zf-ai__hit {
  text-decoration: line-through;
  color: var(--zf-danger-text);
  font-family: var(--zf-font-mono);
}

.zf-ai__arrow {
  color: var(--zf-text-secondary);
}

.zf-ai__new {
  color: var(--zf-brand);
  font-weight: var(--zf-weight-semibold);
  font-family: var(--zf-font-mono);
}

.zf-ai__kind {
  font-size: var(--zf-text-xs);
  padding: 0 5px;
  border-radius: var(--zf-radius-md);
  line-height: 15px;
}

.zf-ai__kind.is-glyph {
  color: var(--zf-brand);
  background: var(--zf-brand-subtle);
}

.zf-ai__kind.is-content {
  color: var(--zf-danger-text);
  background: var(--zf-danger-bg);
}

.zf-ai__reason {
  margin-top: 2px;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}

.zf-ai__foot {
  display: flex;
  justify-content: flex-end;
  gap: var(--zf-space-2);
  margin-top: var(--zf-space-2);
}

.zf-ai__tip {
  margin-top: 6px;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  line-height: var(--zf-leading-normal);
}

/* ══════════════════════════════════════════════════════════
   整卷批量校对（P1-3）
   ★ 与单字段面板同紫色系（两者都是「AI 的建议」），
     但布局不同：单字段是「一条建议 + 大段差异」，
     整卷是「很多条 + 一行一条」，所以用行式列表而不是卡片。
   ══════════════════════════════════════════════════════════ */
.zf-bulk {
  margin-bottom: var(--zf-space-3);
  padding: var(--zf-space-3);
  border: 1px solid rgba(124, 58, 237, 0.28);
  border-radius: var(--zf-radius-md);
  background: rgba(124, 58, 237, 0.04);
}

.zf-bulk__head {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  flex-wrap: wrap;
}

.zf-bulk__title {
  font-size: var(--zf-text-sm);
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-text-primary);
}

.zf-bulk__stat {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}

/* ★ 过期条数用醒目的颜色：它是「这批建议有一部分已经不能用了」的信号，
   混在普通灰字里等于没提示。 */
.zf-bulk__stat em {
  font-style: normal;
  color: var(--zf-danger);
}

.zf-bulk__acts {
  margin-left: auto;
  display: flex;
  gap: var(--zf-space-2);
}

.zf-bulk__hint {
  margin: 6px 0 0;
  font-size: var(--zf-text-xs);
  line-height: var(--zf-leading-normal);
  color: var(--zf-text-secondary);
}

.zf-bulk__list {
  margin-top: var(--zf-space-2);
  max-height: 300px;
  overflow-y: auto;
}

.zf-bulk__group + .zf-bulk__group {
  margin-top: var(--zf-space-2);
}

/* ★ 题号做成按钮：列表里看到「第 3 题有个错字」的第一反应是
   「让我看看那道题」，不该逼老师滚到上面的折叠区再找一遍。 */
.zf-bulk__seq {
  display: flex;
  align-items: baseline;
  gap: 6px;
  width: 100%;
  padding: 2px 0;
  border: 0;
  background: none;
  cursor: pointer;
  text-align: left;
  font-size: var(--zf-text-xs);
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-text-primary);
}

.zf-bulk__seq:hover {
  color: var(--zf-brand);
}

.zf-bulk__seq .zf-dim {
  font-weight: 400;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.zf-bulk__row {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 5px 0 5px var(--zf-space-3);
  border-top: 1px solid var(--zf-border-subtle);
  font-size: var(--zf-text-xs);
}

/* ★ 过期与已处理都要「看起来不一样」，但方式不同：
   过期是「这条不用看了」（整体变淡），
   已处理是「这条办完了」（保留可读性、只把按钮换文字）。 */
.zf-bulk__row.is-stale {
  opacity: 0.55;
}

.zf-bulk__row.is-done {
  color: var(--zf-text-secondary);
}

.zf-bulk__tag {
  flex: none;
  font-size: var(--zf-text-xs);
  padding: 0 5px;
  border-radius: var(--zf-radius-md);
  line-height: 15px;
}

.zf-bulk__tag.is-glyph {
  color: var(--zf-brand);
  background: var(--zf-brand-subtle);
}

.zf-bulk__tag.is-content {
  color: var(--zf-danger-text);
  background: var(--zf-danger-bg);
}

.zf-bulk__field {
  flex: none;
  color: var(--zf-text-secondary);
}

.zf-bulk__diff {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: var(--zf-font-mono);
}

.zf-bulk__diff del {
  color: var(--zf-danger-text);
}

.zf-bulk__diff ins {
  color: var(--zf-brand);
  font-weight: var(--zf-weight-semibold);
  text-decoration: none;
}

.zf-bulk__arrow {
  color: var(--zf-text-secondary);
  margin: 0 var(--zf-space-1);
}

.zf-bulk__reason {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: var(--zf-text-xs);
}

.zf-bulk__state {
  flex: none;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}

.zf-bulk__btn {
  flex: none;
  padding: 0 var(--zf-space-2);
  font-size: var(--zf-text-xs);
  line-height: 20px;
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-surface);
  color: var(--zf-text-primary);
  cursor: pointer;
}

.zf-bulk__btn.is-primary {
  border-color: var(--zf-brand);
  color: var(--zf-brand);
}

.zf-bulk__btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.zf-bulk__empty {
  margin: 6px 0 0;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}

.zf-option-row {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  margin-bottom: var(--zf-space-1);
}

.zf-option-row__label {
  flex: none;
  width: 16px;
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
}

.zf-figs {
  display: flex;
  flex-wrap: wrap;
  gap: var(--zf-space-2);
}

.zf-figs__item {
  position: relative;
  width: 92px;
  height: 68px;
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-sm);
  overflow: hidden;
  background: var(--zf-bg-subtle);
}

.zf-figs__item img {
  width: 100%;
  height: 100%;
  object-fit: contain;
}

.zf-figs__del {
  position: absolute;
  top: 0;
  right: 0;
  width: 18px;
  height: 18px;
  border: 0;
  padding: 0;
  line-height: 18px;
  font-size: var(--zf-text-sm);
  cursor: pointer;
  color: var(--zf-text-inverse);
  background: rgba(0, 0, 0, 0.45);
}

/* 「切」按钮压在左下角，与右上角的 × 分开：两个动作贴在一起最容易点错 */
.zf-figs__split {
  position: absolute;
  left: 0;
  bottom: 0;
  height: 18px;
  padding: 0 5px;
  border: 0;
  line-height: 18px;
  font-size: var(--zf-text-xs);
  cursor: pointer;
  color: var(--zf-text-inverse);
  background: var(--zf-warning-solid);
}

/* 禁用原因用告警色，不用默认灰 —— 灰字看起来像「说明」，不像「不能点」 */
.zf-field__tip.is-warn {
  color: var(--zf-warning-text);
}

.zf-entry__actions {
  display: flex;
  gap: var(--zf-space-2);
  margin: var(--zf-space-4) 0;
}

.zf-entry__list {
  margin-top: var(--zf-space-2);
}

.zf-item-row {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  padding: var(--zf-space-2) var(--zf-space-1);
  border-bottom: 1px dashed var(--zf-border-subtle);
  cursor: pointer;
  font-size: var(--zf-text-sm);
}

.zf-item-row:hover {
  background: var(--zf-bg-subtle);
}

.zf-item-row.is-active {
  background: rgba(47, 111, 237, 0.08);
}

.zf-item-row__seq {
  flex: none;
  width: 24px;
  color: var(--zf-text-secondary);
}

.zf-item-row__type {
  flex: none;
  width: 52px;
  color: var(--zf-text-tertiary);
}

.zf-item-row__stem {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--zf-text-primary);
}
</style>
