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
 * ★ 为什么不做「AI 优化」按钮：那是 P1，且已定「默认关」。
 *   这一版先把「框 → 出题」跑通；AI 纠错接上时只加按钮，不动这条主链。
 */
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import {
  COGNITIVE_LEVEL_LABELS,
  EXAM_QTYPE_LABELS,
  EXAM_TYPE_LABELS,
  createItem,
  createPaper,
  listItems,
  listPapers,
  patchItem,
  patchPaper,
} from '@/api/exam'
import type { ExamItemRecord, ExamPaper } from '@/api/exam'
import { getPage, listPages, recognize, uploadPaper } from '@/api/ingest'
import type { PageDetail, RecognizeField, RecognizeResult } from '@/api/ingest'
import { cropFigure, fetchAssetBlob, fetchPageImage } from '@/api/ingest'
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

function removeFigure(i: number): void {
  const f = figures.value[i]
  if (f) URL.revokeObjectURL(f.preview)
  figures.value.splice(i, 1)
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

async function saveItem(): Promise<void> {
  if (!paper.value) {
    ElMessage.warning('先选一套真题卷')
    return
  }
  if (!form.stem.trim()) {
    ElMessage.warning('题干不能为空（框选一次题干，或手填）')
    return
  }
  const payload = {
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
  ElMessage.info(`正在修改第 ${it.seq} 题`)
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
            <button
              class="zf-pick"
              :class="{ 'is-on': mode === 'FIGURE' }"
              type="button"
              @click="setMode('FIGURE')"
            >
              框选
            </button>
          </div>
          <div v-if="figures.length" class="zf-figs">
            <div v-for="(f, i) in figures" :key="f.asset_id" class="zf-figs__item">
              <img :src="f.preview" :alt="`配图 ${i + 1}`">
              <button class="zf-figs__del" type="button" @click="removeFigure(i)">×</button>
            </div>
          </div>
          <div class="zf-field__tip">
            框选模式切到「配图」再框一次，后端按 300dpi 从原卷裁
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
  color: var(--zf-text-link);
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
  background: var(--zf-bg-muted);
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
  border-radius: 4px;
  overflow: hidden;
  background: var(--zf-bg-muted);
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
  font-size: 13px;
  cursor: pointer;
  color: #fff;
  background: rgba(0, 0, 0, 0.45);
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
  background: var(--zf-bg-muted);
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
