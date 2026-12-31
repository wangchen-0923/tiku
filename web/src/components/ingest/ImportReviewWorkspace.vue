<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'

import * as F from '@/api/figure'
import * as I from '@/api/ingest'
import { EXAM_TYPE_LABELS } from '@/api/exam'
import type { BatchHealth, IngestBatch, IngestItem, SubQuestion } from '@/api/ingest'
import { listCourses } from '@/api/knowledge'
import type { KnowledgeNodeRow } from '@/api/knowledge'
import * as KM from '@/api/knowledgeMark'
import MathInput from '@/components/MathInput.vue'
import MathText from '@/components/MathText.vue'
import AIReviewDiffDialog from '@/components/ingest/AIReviewDiffDialog.vue'
import FigureCollectDialog from '@/components/figure/FigureCollectDialog.vue'
import AISolverConfigDialog from '@/components/ingest/AISolverConfigDialog.vue'
import ImageEraserDialog from '@/components/ingest/ImageEraserDialog.vue'
import OptionDividerTunerDialog from '@/components/ingest/OptionDividerTunerDialog.vue'
import SmartFigureSplitDialog from '@/components/figure/SmartFigureSplitDialog.vue'
import { resolveOptionLayout } from '@/utils/optionLayout'
import type { FigureLayoutSetting } from '@/utils/figureLayout'
import FigureLayoutPicker from '@/components/ui/FigureLayoutPicker.vue'
import type { SmartSplitApplyResult } from '@/api/questionbank'
import SubQuestionList from '@/components/ingest/SubQuestionList.vue'
import { parseWarnings } from '@/constants/ingestWarnings'
import { figureAttachLabel } from '@/utils/figureLabel'

const props = defineProps<{
  batch: IngestBatch
  items: IngestItem[]
  health: BatchHealth | null
  activeId: number | null
  mathBarOn: boolean
  originOpen?: boolean
  subAiBusy?: string | null
}>()

const emit = defineEmits<{
  'update:activeId': [id: number]
  'update:mathBarOn': [v: boolean]
  refresh: []
  'open-paste-answers': []
  'open-figure-crop': [payload: { itemId: number; intent: 'add' | 'adjust'; replaceIndex: number | null }]
  'open-option-split': [payload: { itemId: number; index: number }]
  'open-share-figure': [payload: { itemId: number; index: number }]
  'open-ai-optimize': [payload: { itemId: number; subNo?: number | null }]
  'ai-batch-started': []
  applied: [res: I.IngestApplyResult & { collection?: { id: number; name: string } | null }]
}>()

const QTYPE_OPTIONS = [
  { value: 'SINGLE_CHOICE', label: '单选' },
  { value: 'MULTIPLE_CHOICE', label: '多选' },
  { value: 'TRUE_FALSE', label: '判断' },
  { value: 'FILL_BLANK', label: '填空' },
  { value: 'SHORT_ANSWER', label: '简答' },
  { value: 'CALCULATION', label: '计算' },
  { value: 'DRAWING', label: '作图' },
  { value: 'ANALYSIS', label: '分析' },
]

const CHOICE_TYPES = new Set(['SINGLE_CHOICE', 'MULTIPLE_CHOICE'])

const filterTab = ref<'all' | 'broken' | 'incomplete' | 'conflict'>('all')
const bulkMode = ref(false)
const checkedIds = ref<number[]>([])
const nodes = ref<KnowledgeNodeRow[]>([])
const courseGroups = ref<Array<{ courseId: number; courseName: string; items: KnowledgeNodeRow[] }>>([])
const extraNodeMap = ref<Record<number, KnowledgeNodeRow>>({})
const autofilling = ref(false)
const confirmingClean = ref(false)
const applying = ref(false)
const matchingProps = ref(false)
const solvingItem = ref(false)
const adoptingChoice = ref(false)
const solverConfigOpen = ref(false)
const diffDialogOpen = ref(false)
const answerMatchOpen = ref(false)
const showAllModelsDetail = ref(false)
const examDialogOpen = ref(false)
const savingExamMeta = ref(false)
const backingUpExam = ref(false)
const examForm = reactive({
  enabled: false,
  title: '',
  year: new Date().getFullYear() as number | null,
  exam_type: 'GAOKAO',
  region: '',
  mode: 'BOTH' as 'BOTH' | 'EXAM_ONLY',
})

watch(
  () => props.batch.exam_meta,
  (m) => {
    const meta = m || {}
    examForm.enabled = Boolean(meta.enabled)
    examForm.title = String(meta.title || '')
    examForm.year = meta.year ?? new Date().getFullYear()
    examForm.exam_type = String(meta.exam_type || 'GAOKAO')
    examForm.region = String(meta.region || '')
    examForm.mode = (meta.mode === 'EXAM_ONLY' ? 'EXAM_ONLY' : 'BOTH')
  },
  { immediate: true, deep: true },
)

const examBackedUpPaperId = computed(() => props.batch.exam_meta?.backed_up_paper_id || null)

function openExamDialog() {
  if (!examForm.enabled) {
    examForm.enabled = true
    examForm.mode = 'BOTH'
  }
  examDialogOpen.value = true
}

async function saveExamMeta() {
  savingExamMeta.value = true
  try {
    await I.updateBatchExamMeta(props.batch.id, {
      enabled: examForm.enabled,
      title: examForm.title.trim(),
      year: examForm.year ?? null,
      exam_type: examForm.exam_type,
      region: examForm.region.trim(),
      mode: examForm.mode,
    })
    examDialogOpen.value = false
    emit('refresh')
    ElMessage.success(examForm.enabled ? '已标记为真题批次' : '已取消真题标记')
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '保存真题标记失败')
  } finally {
    savingExamMeta.value = false
  }
}

async function handleBackupExamNow() {
  backingUpExam.value = true
  try {
    const res = await I.backupBatchToExam(props.batch.id, {
      enabled: true,
      title: examForm.title.trim(),
      year: examForm.year ?? null,
      exam_type: examForm.exam_type,
      region: examForm.region.trim(),
      mode: 'BOTH',
    })
    emit('refresh')
    ElMessage.success(`已备份到真题库《${res.title}》（${res.item_count} 题）`)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '备份真题库失败')
  } finally {
    backingUpExam.value = false
  }
}
const saveState = ref<'idle' | 'saving' | 'saved'>('idle')
const figUrls = ref<Record<string, string>>({})
const dirty = ref(false)
const hydrating = ref(false)
const explOpen = ref(false)
const collapsedGroups = ref<Record<string, boolean>>({})
const dragOverTarget = ref<string | null>(null)
const treeRef = ref<HTMLElement | null>(null)
const stageRef = ref<HTMLElement | null>(null)
const filePickRef = ref<HTMLInputElement | null>(null)
const filePickTarget = ref<string>('STEM')

const dividerState = reactive<{
  open: boolean
  itemId: number
  sourceIndex: number | null
  sourceUrl: string
  layout: '1x4' | '2x2'
}>({
  open: false,
  itemId: 0,
  sourceIndex: null,
  sourceUrl: '',
  layout: '1x4',
})

const eraserState = reactive<{
  open: boolean
  itemId: number
  figureIndex: number | null
  imageUrl: string
  canRevert: boolean
}>({
  open: false,
  itemId: 0,
  figureIndex: null,
  imageUrl: '',
  canRevert: false,
})

let saveTimer: number | null = null

const form = reactive({
  qtype: 'SINGLE_CHOICE',
  stem_text: '',
  shared_material_text: '',
  options: [] as Array<{ label: string; content_text: string }>,
  answer_raw: '',
  explanation: '',
  node_id: null as number | null,
  difficulty: 3,
  option_layout: '' as '' | '1x4' | '2x2' | '1x1',
  figure_layout: '' as FigureLayoutSetting,
})
const sharedMaterialOpen = ref(true)

function isBrokenItem(it: IngestItem): boolean {
  if (it.kind === 'group' || it.status === 'DISCARDED') return false
  if (it.health?.severity) return it.health.severity === 'broken'
  return Boolean(it.health && !it.health.is_clean && (it.health.broken_reasons?.length ?? 0) > 0)
}

function isIncompleteItem(it: IngestItem): boolean {
  if (it.kind === 'group' || it.status === 'DISCARDED') return false
  if (it.health?.severity) return it.health.severity === 'incomplete'
  return Boolean(it.health && !it.health.is_clean && !isBrokenItem(it))
}

function isConflictItem(it: IngestItem): boolean {
  if (it.kind === 'group' || it.status === 'DISCARDED') return false
  const st = it.ai_review?.status
  return st === 'CONFLICT' || st === 'EXISTING_CONFLICT'
}

function slotRoleLabel(slot: string): string {
  if (slot === 'primary') return '主解模型'
  const m = slot.match(/^reviewer_(\d+)$/)
  return m ? `复核模型 ${m[1]}` : slot
}

const conflictItems = computed(() => props.items.filter(isConflictItem))
const conflictCount = computed(() => conflictItems.value.length)

const brokenCount = computed(
  () => props.health?.broken_count ?? props.items.filter(isBrokenItem).length,
)
const incompleteCount = computed(
  () => props.health?.incomplete_count ?? props.items.filter(isIncompleteItem).length,
)
const readyToApplyCount = computed(
  () => (props.health?.confirmed_count ?? 0) + (props.health?.clean_pending_count ?? 0),
)

const filteredItems = computed(() => {
  if (filterTab.value === 'broken') {
    return props.items.filter(isBrokenItem)
  }
  if (filterTab.value === 'incomplete') {
    return props.items.filter(isIncompleteItem)
  }
  if (filterTab.value === 'conflict') {
    return conflictItems.value
  }
  return props.items
})

const sectionGroups = computed(() => {
  const groups: Array<{ key: string; title: string; items: IngestItem[] }> = []
  const byKey = new Map<string, { key: string; title: string; items: IngestItem[] }>()
  for (const it of filteredItems.value) {
    const title = (it.group_title || '').trim() || '未分组'
    let g = byKey.get(title)
    if (!g) {
      g = { key: title, title, items: [] }
      byKey.set(title, g)
      groups.push(g)
    }
    g.items.push(it)
  }
  return groups
})

const activeItem = computed(
  () => props.items.find((it) => it.id === props.activeId) ?? filteredItems.value[0] ?? null,
)

const isGroupHead = computed(() => activeItem.value?.kind === 'group')
const isChoice = computed(() => CHOICE_TYPES.has(form.qtype) && !isGroupHead.value)
const isTrueFalse = computed(() => form.qtype === 'TRUE_FALSE' && !isGroupHead.value)

/** 当前题按位置分类的配图 */
const stemFigures = computed(() => {
  const it = activeItem.value
  if (!it) return []
  return (it.figures || [])
    .map((f, idx) => ({ ...f, _idx: idx }))
    .filter((f) => {
      const pt = String(f.attach_point || 'STEM').toUpperCase()
      return pt !== 'OPTIONS' && pt !== 'ANSWER_SKETCH' && !f.is_ai_sketch && !pt.startsWith('OPTION_') && !f.montage_candidate
    })
})

const answerSketchFigures = computed(() => {
  const it = activeItem.value
  if (!it) return []
  return (it.figures || [])
    .map((f, idx) => ({ ...f, _idx: idx }))
    .filter((f) => {
      const pt = String(f.attach_point || '').toUpperCase()
      return pt === 'ANSWER_SKETCH' || Boolean(f.is_ai_sketch)
    })
})

const montageFigures = computed(() => {
  const it = activeItem.value
  if (!it) return []
  return (it.figures || [])
    .map((f, idx) => ({ ...f, _idx: idx }))
    .filter((f) => {
      const pt = String(f.attach_point || '').toUpperCase()
      return pt === 'OPTIONS' || Boolean(f.montage_candidate)
    })
})

const optionFigureMap = computed(() => {
  const map: Record<string, (IngestItem['figures'][number] & { _idx: number }) | undefined> = {}
  const it = activeItem.value
  if (!it) return map
  for (let idx = 0; idx < (it.figures || []).length; idx++) {
    const f = it.figures[idx]
    const pt = String(f.attach_point || '').toUpperCase()
    if (pt.startsWith('OPTION_')) {
      const lbl = pt.replace('OPTION_', '')
      map[lbl] = { ...f, _idx: idx }
    }
  }
  return map
})

/** 选项布局：1x4 横排、2x2 网格或 1x1 单列（优先读人工设置，其次按选项图坐标或代码行宽推断） */
const effectiveOptLayout = computed<'1x4' | '2x2' | '1x1'>(() => {
  const figs = Object.values(optionFigureMap.value).filter(Boolean)
  return resolveOptionLayout(form.option_layout, displayOptions.value, {
    hasOptionFigures: figs.length >= 2,
    figureBboxes: figs.map((f) => f?.bbox_px),
  })
})

function setOptionLayout(layout: '1x4' | '2x2' | '1x1') {
  form.option_layout = layout
}

const displayOptions = computed(() => {
  const existing = new Map(form.options.map((o) => [o.label.toUpperCase(), o]))
  const labels = new Set<string>(['A', 'B', 'C', 'D'])
  for (const o of form.options) labels.add(o.label.toUpperCase())
  for (const lbl of Object.keys(optionFigureMap.value)) labels.add(lbl)
  const ordered = Array.from(labels).sort()
  return ordered.map((lbl) => existing.get(lbl) ?? { label: lbl, content_text: '' })
})

const sharedRefSource = computed(() => {
  const sf = activeItem.value?.group_shared_figure
  if (!sf) return null
  const srcItem = props.items.find((x) => x.seq === sf.source_seq)
  if (!srcItem) return null
  const srcIdx = (srcItem.figures || []).findIndex((f) => f.asset_id === sf.asset_id)
  if (srcIdx < 0) return null
  return { itemId: srcItem.id, idx: srcIdx, assetId: sf.asset_id }
})

const sharedRefUrl = computed(() => {
  const src = sharedRefSource.value
  if (!src) return ''
  return figUrls.value[`${src.itemId}:${src.idx}:${src.assetId}`] || ''
})

const _INFO_WARN_PREFIXES = [
  'AI_SUGGESTED_DIFFICULTY',
  'AI_SUGGESTED_NODE',
  'AI_NODE_NO_MATCH',
  'TYPE_INFERRED',
  'FORMULA_TEXT_FIXED',
]

const humanWarnings = computed(() => {
  const list = (activeItem.value?.warnings || []).filter(
    (w) => !_INFO_WARN_PREFIXES.some((p) => String(w || '').startsWith(p)),
  )
  return parseWarnings(list)
})

function cancelPendingSave(): void {
  if (saveTimer !== null) {
    window.clearTimeout(saveTimer)
    saveTimer = null
  }
  dirty.value = false
}

async function flushSave(): Promise<void> {
  if (saveTimer !== null) {
    window.clearTimeout(saveTimer)
    saveTimer = null
  }
  if (!dirty.value || !activeItem.value) return
  await saveCurrentItem(false)
}

defineExpose({ cancelPendingSave, flushSave })

function treeStemPreview(text: string | null | undefined): string {
  const clean = String(text ?? '')
    .replace(/\[\.([^\[\]\n]{1,20})\.\]/g, '$1')
    .replace(/```[a-zA-Z0-9_+-]*\s*/g, '')
    .replace(/`/g, '')
    .replace(/\s+/g, ' ')
    .trim()
  return clean.slice(0, 14) || '（无文字）'
}

function hydrateForm(it: IngestItem | null) {
  cancelPendingSave()
  if (!it) return
  hydrating.value = true
  form.qtype = it.qtype || 'SINGLE_CHOICE'
  form.stem_text = it.stem_text || ''
  form.shared_material_text = (it.shared_material?.text || it.shared_material?.prompt || '').trim()
  form.options = (it.options || []).map((o) => ({
    label: o.label,
    content_text: o.content_text,
  }))
  form.answer_raw = it.answer_raw || ''
  form.explanation = it.explanation || ''
  explOpen.value = Boolean((it.explanation || '').trim())
  form.node_id = it.node_id ?? null
  form.difficulty = it.difficulty ? Number(it.difficulty) : 3
  form.option_layout = (it.option_layout as '' | '1x4' | '2x2' | '1x1') || ''
  form.figure_layout = (it.figure_layout as FigureLayoutSetting) || ''
  saveState.value = 'idle'
  void Promise.resolve().then(() => {
    hydrating.value = false
  })
  void syncActiveFigures()
}

async function syncActiveFigures() {
  const it = activeItem.value
  if (!it) return
  for (let i = 0; i < (it.figures || []).length; i++) {
    const f = it.figures[i]
    const key = `${it.id}:${i}:${f.asset_id}`
    if (!figUrls.value[key]) {
      void I.fetchFigureBlob(it.id, i)
        .then((u) => {
          figUrls.value[key] = u
        })
        .catch(() => {})
    }
  }
  const src = sharedRefSource.value
  if (src) {
    const skey = `${src.itemId}:${src.idx}:${src.assetId}`
    if (!figUrls.value[skey]) {
      void I.fetchFigureBlob(src.itemId, src.idx)
        .then((u) => {
          figUrls.value[skey] = u
        })
        .catch(() => {})
    }
  }
  const sm = it.shared_material
  const smIds = (sm?.asset_ids?.length ? sm.asset_ids : (sm?.asset_id ? [sm.asset_id] : []))
  for (const aid of smIds) {
    const akey = `asset:${aid}`
    if (!figUrls.value[akey]) {
      void I.fetchAssetBlob(aid)
        .then((u) => {
          figUrls.value[akey] = u
        })
        .catch(() => {})
    }
  }
}

const sharedMaterialAssetIds = computed(() => {
  const it = activeItem.value
  const sm = it?.shared_material
  if (!sm) return []
  const ids = sm.asset_ids?.length ? sm.asset_ids : (sm.asset_id ? [sm.asset_id] : [])
  const ownSet = new Set((it?.figures || []).map((f) => f.asset_id))
  return ids.filter((aid) => !ownSet.has(aid))
})

watch(
  () => activeItem.value?.id,
  (newId, oldId) => {
    if (oldId && newId && oldId !== newId && dirty.value) {
      void saveSpecificItem(oldId, false)
    }
    hydrateForm(activeItem.value)
    stageRef.value?.scrollTo({ top: 0 })
    void nextTick(() => {
      const activeBtn = treeRef.value?.querySelector<HTMLElement>('.irw-tree-item.is-active')
      activeBtn?.scrollIntoView({ block: 'nearest' })
      if (activeBtn && treeRef.value?.contains(document.activeElement)) {
        activeBtn.focus({ preventScroll: true })
      }
    })
  },
  { immediate: true },
)

watch(
  () => {
    const it = activeItem.value
    if (!it) return ''
    return [
      it.id,
      it.qtype,
      it.stem_text,
      it.answer_raw,
      it.explanation,
      it.node_id ?? '',
      it.difficulty ?? '',
      JSON.stringify(it.options || []),
    ].join('|')
  },
  (sig, oldSig) => {
    if (!sig || !oldSig || sig === oldSig) return
    if (!dirty.value && activeItem.value) {
      hydrateForm(activeItem.value)
    }
  },
)

watch(
  () => (activeItem.value?.figures || []).map((f, idx) => `${activeItem.value?.id}:${idx}:${f.asset_id}`).join('|'),
  () => {
    void syncActiveFigures()
  },
)

watch(
  () => [
    form.qtype,
    form.stem_text,
    form.shared_material_text,
    JSON.stringify(form.options),
    form.answer_raw,
    form.explanation,
    form.node_id,
    form.difficulty,
    form.option_layout,
    form.figure_layout,
  ],
  () => {
    if (hydrating.value || !activeItem.value) return
    dirty.value = true
    saveState.value = 'idle'
    if (saveTimer !== null) window.clearTimeout(saveTimer)
    saveTimer = window.setTimeout(() => {
      void saveCurrentItem(false)
    }, 600)
  },
)

async function loadNodes() {
  try {
    const cs = await listCourses()
    const allCourses = cs.items || []
    const scopeIds = props.batch.course_ids?.length ? props.batch.course_ids : []
    const targetCourses = scopeIds.length
      ? allCourses.filter((c) => scopeIds.includes(c.id))
      : allCourses

    const allLists = await Promise.all(
      allCourses.map(async (c) => ({
        courseId: c.id,
        courseName: c.name,
        items: await KM.listKpNodes(c.id).catch(() => [] as KnowledgeNodeRow[]),
      })),
    )

    const map: Record<number, KnowledgeNodeRow> = {}
    for (const g of allLists) {
      for (const n of g.items) map[n.id] = n
    }
    extraNodeMap.value = map

    const targetIds = new Set(targetCourses.map((c) => c.id))
    const visibleGroups = allLists.filter((g) => targetIds.has(g.courseId) && g.items.length > 0)
    courseGroups.value = visibleGroups
    nodes.value = visibleGroups.flatMap((g) => g.items)
  } catch {
    nodes.value = []
    courseGroups.value = []
  }
}

watch(
  () => `${props.batch.id}:${JSON.stringify(props.batch.course_ids || [])}`,
  () => void loadNodes(),
  { immediate: true },
)

function buildPatchBody(confirm: boolean) {
  const cleanOpts = form.options
    .map((o) => ({ label: o.label.toUpperCase(), content_text: o.content_text.trim() }))
    .filter((o) => o.content_text || optionFigureMap.value[o.label])
  return {
    qtype: form.qtype,
    stem_text: form.stem_text,
    shared_material_text: activeItem.value?.shared_material ? form.shared_material_text : undefined,
    options: isChoice.value ? cleanOpts : undefined,
    answer_raw: form.answer_raw,
    explanation: form.explanation,
    node_id: form.node_id,
    difficulty: form.difficulty,
    option_layout: form.option_layout,
    figure_layout: form.figure_layout,
    status: confirm ? ('CONFIRMED' as const) : undefined,
  }
}

async function saveSpecificItem(itemId: number, confirm: boolean): Promise<boolean> {
  saveState.value = 'saving'
  try {
    await I.patchItem(itemId, buildPatchBody(confirm))
    dirty.value = false
    saveState.value = 'saved'
    return true
  } catch (e) {
    saveState.value = 'idle'
    ElMessage.error(e instanceof Error ? e.message : '保存失败')
    return false
  }
}

async function saveCurrentItem(confirm: boolean): Promise<void> {
  if (!activeItem.value) return
  if (saveTimer !== null) {
    window.clearTimeout(saveTimer)
    saveTimer = null
  }
  const ok = await saveSpecificItem(activeItem.value.id, confirm)
  if (!ok) return
  if (confirm) {
    ElMessage.success('已确认并跳至下一题')
    const curId = activeItem.value.id
    emit('refresh')
    jumpNextPending(curId)
  } else {
    emit('refresh')
  }
}

function jumpNextPending(fromId: number): void {
  const list = props.items.filter((it) => it.kind !== 'group' && it.status !== 'DISCARDED')
  const idx = list.findIndex((it) => it.id === fromId)
  const after = list.slice(idx + 1).find((it) => it.status === 'PENDING' || (it.health && !it.health.is_clean))
  const before = list.slice(0, Math.max(0, idx)).find((it) => it.status === 'PENDING' || (it.health && !it.health.is_clean))
  const next = after || before || list[idx + 1]
  if (next && next.id !== fromId) {
    emit('update:activeId', next.id)
  }
}

function selectRelative(delta: number): void {
  if (!filteredItems.value.length || !activeItem.value) return
  const idx = filteredItems.value.findIndex((it) => it.id === activeItem.value!.id)
  const next = filteredItems.value[idx + delta]
  if (next) emit('update:activeId', next.id)
}

function isOptionPicked(lbl: string): boolean {
  const cur = (form.answer_raw || '').toUpperCase().trim()
  if (form.qtype === 'MULTIPLE_CHOICE') {
    return cur.includes(lbl.toUpperCase())
  }
  return cur === lbl.toUpperCase()
}

function toggleOptionAnswer(lbl: string): void {
  const u = lbl.toUpperCase()
  if (form.qtype === 'MULTIPLE_CHOICE') {
    const set = new Set((form.answer_raw || '').toUpperCase().replace(/[^A-H]/g, '').split(''))
    if (set.has(u)) set.delete(u)
    else set.add(u)
    form.answer_raw = Array.from(set).sort().join('')
  } else {
    form.answer_raw = u
  }
}

function updateOptionText(lbl: string, val: string): void {
  const u = lbl.toUpperCase()
  const idx = form.options.findIndex((o) => o.label.toUpperCase() === u)
  if (idx >= 0) {
    form.options[idx].content_text = val
  } else {
    form.options.push({ label: u, content_text: val })
  }
}

function removeOption(lbl: string): void {
  const u = lbl.toUpperCase()
  form.options = form.options.filter((o) => o.label.toUpperCase() !== u)
  if (form.answer_raw.toUpperCase().includes(u)) {
    form.answer_raw = form.answer_raw.toUpperCase().replace(u, '')
  }
}

async function onPasteOrDropFigure(attachPoint: string, file: File): Promise<void> {
  if (!activeItem.value) return
  if (!file.type.startsWith('image/')) {
    ElMessage.warning('请粘贴或拖入图片文件')
    return
  }
  try {
    const targetPt = isGroupHead.value ? 'MATERIAL' : attachPoint
    const replaceByPoint = targetPt.startsWith('OPTION_')
    await I.uploadItemFigure(activeItem.value.id, {
      attach_point: targetPt,
      file,
      replace_by_attach_point: replaceByPoint,
    })
    ElMessage.success(`已贴图到「${figureAttachLabel(targetPt)}」`)
    emit('refresh')
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '图片上传挂载失败')
  }
}

function triggerFileUpload(attachPoint: string): void {
  filePickTarget.value = attachPoint
  if (filePickRef.value) {
    filePickRef.value.value = ''
    filePickRef.value.click()
  }
}

function onFilePicked(e: Event): void {
  const input = e.target as HTMLInputElement | null
  const f = input?.files?.[0]
  if (f) void onPasteOrDropFigure(filePickTarget.value, f)
}

function openDividerTuner(figIdx: number, layoutHint: '1x4' | '2x2' = '1x4'): void {
  if (!activeItem.value) return
  const fig = activeItem.value.figures?.[figIdx]
  if (!fig) return
  const url = figUrls.value[`${activeItem.value.id}:${figIdx}:${fig.asset_id}`] || ''
  dividerState.itemId = activeItem.value.id
  dividerState.sourceIndex = figIdx
  dividerState.sourceUrl = url
  dividerState.layout = layoutHint
  dividerState.open = true
}

function openEraser(figIdx: number): void {
  if (!activeItem.value) return
  const fig = activeItem.value.figures?.[figIdx]
  if (!fig) return
  const url = figUrls.value[`${activeItem.value.id}:${figIdx}:${fig.asset_id}`] || ''
  eraserState.itemId = activeItem.value.id
  eraserState.figureIndex = figIdx
  eraserState.imageUrl = url
  eraserState.canRevert = Boolean(fig.prev_asset_id)
  eraserState.open = true
}

const smartSplitState = reactive<{
  open: boolean
  assetId: number | null
  imageUrl: string
  figIdx: number
}>({ open: false, assetId: null, imageUrl: '', figIdx: -1 })

function openSmartSplit(figIdx: number): void {
  if (!activeItem.value) return
  const fig = activeItem.value.figures?.[figIdx]
  if (!fig?.asset_id) return
  const url = figUrls.value[`${activeItem.value.id}:${figIdx}:${fig.asset_id}`] || `/api/v1/media/assets/${fig.asset_id}/file`
  smartSplitState.assetId = fig.asset_id
  smartSplitState.imageUrl = url
  smartSplitState.figIdx = figIdx
  smartSplitState.open = true
}

async function onSmartSplitApplied(res: SmartSplitApplyResult): Promise<void> {
  if (!activeItem.value) return
  const curFigs = [...(activeItem.value.figures || [])]
  const srcPage = curFigs[smartSplitState.figIdx]?.page ?? 1
  const attached: Array<{ asset_id: number; attach_point: string; page?: number }> = []
  if (res.stem_asset) {
    attached.push({
      asset_id: res.stem_asset.asset_id,
      attach_point: 'STEM',
      page: srcPage,
    })
  }
  for (const [lbl, oa] of Object.entries(res.option_assets || {})) {
    attached.push({
      asset_id: oa.asset_id,
      attach_point: `OPTION_${lbl}`,
      page: srcPage,
    })
  }
  if (!attached.length) return
  const ret = await I.attachItemFigures(activeItem.value.id, {
    figures: attached,
    replace_by_attach_point: true,
  })
  onToolApplied(ret.item)
}

function onToolApplied(updatedItem: IngestItem): void {
  // 清理当前题旧图缓存并重拉，确保擦除/分割后画面立刻更新
  for (const k of Object.keys(figUrls.value)) {
    if (k.startsWith(`${updatedItem.id}:`)) {
      delete figUrls.value[k]
    }
  }
  for (let i = 0; i < (updatedItem.figures || []).length; i++) {
    const f = updatedItem.figures[i]
    const key = `${updatedItem.id}:${i}:${f.asset_id}`
    void I.fetchFigureBlob(updatedItem.id, i)
      .then((u) => {
        figUrls.value[key] = u
      })
      .catch(() => {})
  }
  emit('refresh')
}

function onFigureDragStart(figIdx: number, e: DragEvent): void {
  if (!e.dataTransfer) return
  e.dataTransfer.effectAllowed = 'move'
  e.dataTransfer.setData('text/x-ingest-fig-idx', String(figIdx))
}

function onDragOverTarget(target: string): void {
  dragOverTarget.value = target
}

function onDragLeaveTarget(target: string): void {
  if (dragOverTarget.value === target) {
    dragOverTarget.value = null
  }
}

function onDropOnTarget(attachPoint: string, e: DragEvent): void {
  dragOverTarget.value = null
  const idxRaw = e.dataTransfer?.getData('text/x-ingest-fig-idx')
  if (idxRaw !== undefined && idxRaw !== '') {
    const idx = Number(idxRaw)
    if (!Number.isNaN(idx)) {
      e.preventDefault()
      void handleMoveFigure(idx, attachPoint)
      return
    }
  }
  const f = e.dataTransfer?.files?.[0]
  if (f && f.type.startsWith('image/')) {
    e.preventDefault()
    void onPasteOrDropFigure(attachPoint, f)
  }
}

function itemDotClass(it: IngestItem): string {
  if (it.status === 'DISCARDED') return 'is-discard'
  if (it.status === 'CONFIRMED' || it.status === 'EDITED') return 'is-done'
  if (isBrokenItem(it)) return 'is-broken'
  if (isIncompleteItem(it)) return 'is-incomplete'
  return 'is-clean'
}

function onTopMenuCommand(cmd: string): void {
  if (cmd === 'autofill') void handleAutofill()
  else if (cmd === 'solve-fill') void handleBatchSolve('fill_missing')
  else if (cmd === 'solve-review') void handleBatchSolve('review_existing')
  else if (cmd === 'solve-all') void handleBatchSolve('all')
  else if (cmd === 'solver-config') solverConfigOpen.value = true
  else if (cmd === 'paste-answers') emit('open-paste-answers')
  else if (cmd === 'confirm-clean') void handleConfirmClean()
  else if (cmd === 'bulk') {
    bulkMode.value = !bulkMode.value
    if (!bulkMode.value) checkedIds.value = []
  } else if (cmd === 'math') {
    emit('update:mathBarOn', !props.mathBarOn)
  }
}

async function handleSolveCurrentItem(): Promise<void> {
  if (!activeItem.value || solvingItem.value) return
  cancelPendingSave()
  solvingItem.value = true
  try {
    const res = await I.solveItem(activeItem.value.id, { mode: 'all' })
    hydrateForm(res.item)
    const status = res.review?.status
    if (status === 'CONFLICT' || status === 'EXISTING_CONFLICT') {
      ElMessage.warning('多 AI 复核结果存在分歧，请核对下方对比卡片')
    } else if (status === 'AGREED' || status === 'VERIFIED') {
      ElMessage.success('已完成答案与解析生成（AI 复核一致）')
    } else {
      ElMessage.success('已完成答案与解析生成')
    }
    emit('refresh')
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : 'AI 生成答案与解析失败')
  } finally {
    solvingItem.value = false
  }
}

async function handleAdoptReviewChoice(
  action: 'use_model' | 'keep_existing',
  modelIndex?: number,
): Promise<void> {
  if (!activeItem.value || adoptingChoice.value) return
  cancelPendingSave()
  adoptingChoice.value = true
  try {
    const res = await I.adoptSolveChoice(activeItem.value.id, {
      action,
      model_index: modelIndex,
    })
    hydrateForm(res.item)
    ElMessage.success(action === 'keep_existing' ? '已确认保留原答案' : '已采纳所选模型答案与解析')
    emit('refresh')
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '操作失败')
  } finally {
    adoptingChoice.value = false
  }
}

async function handleBatchSolve(mode: 'fill_missing' | 'review_existing' | 'all'): Promise<void> {
  try {
    const res = await I.startBatchSolve(props.batch.id, mode)
    if (res.submitted) {
      ElMessage.success('已启动批量 AI 答案与解析任务，可在顶部查看实时进度')
      emit('ai-batch-started')
    } else {
      ElMessage.warning(res.error || '未能启动批量任务')
    }
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '启动批量答案解析失败')
  }
}

function onItemMenuCommand(cmd: string): void {
  if (!activeItem.value) return
  if (cmd === 'match-props') void handleMatchProps()
  else if (cmd === 'ai-opt') emit('open-ai-optimize', { itemId: activeItem.value.id, subNo: null })
  else if (cmd === 'merge-prev') void handleMergePrev()
  else if (cmd === 'split') void handleSplit()
  else if (cmd === 'discard') void handleDiscard()
}

const collectedFigIds = ref<Record<string, number>>({})
const collectOpen = ref(false)
const collectTarget = ref<{ assetId: number; contentUrl?: string } | null>(null)

const collectCourseId = computed(() => props.batch.course_ids?.[0] ?? null)

watch(
  () => activeItem.value?.id,
  async () => {
    const figs = activeItem.value?.figures ?? []
    const ids = figs.map((f) => Number(f.asset_id)).filter((n) => Number.isFinite(n) && n > 0)
    if (!ids.length) {
      collectedFigIds.value = {}
      return
    }
    try {
      const res = await F.getCollectedFigureMap(ids)
      collectedFigIds.value = res.collected
    } catch {
      collectedFigIds.value = {}
    }
  },
  { immediate: true },
)

function openCollectFigure(assetId: number | undefined, url?: string): void {
  if (!assetId) return
  collectTarget.value = { assetId, contentUrl: url }
  collectOpen.value = true
}

function onCollectedFigure(fig: F.FigureAsset): void {
  collectedFigIds.value = {
    ...collectedFigIds.value,
    [String(fig.asset_id)]: fig.id,
  }
}

async function handleConfirmFigure(figIdx: number): Promise<void> {
  if (!activeItem.value) return
  try {
    await I.confirmFigure(activeItem.value.id, figIdx)
    ElMessage.success('配图已确认')
    emit('refresh')
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '确认配图失败')
  }
}

async function handleMoveFigure(figIdx: number, targetPoint: string): Promise<void> {
  if (!activeItem.value) return
  try {
    await I.moveFigure(activeItem.value.id, figIdx, { attach_point: targetPoint })
    ElMessage.success('挂载位置已调整')
    emit('refresh')
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '调整位置失败')
  }
}

async function handleDeleteFigure(figIdx: number): Promise<void> {
  if (!activeItem.value) return
  try {
    await I.deleteFigure(activeItem.value.id, figIdx)
    ElMessage.success('已删除配图')
    emit('refresh')
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '删除配图失败')
  }
}

async function handleMatchProps(): Promise<void> {
  if (!activeItem.value) return
  matchingProps.value = true
  try {
    await I.bulkAI(props.batch.id, {
      itemIds: [activeItem.value.id],
      actions: ['node', 'difficulty'],
    })
    ElMessage.success('已重新匹配知识点与难度')
    emit('refresh')
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : 'AI 匹配失败')
  } finally {
    matchingProps.value = false
  }
}

async function handleSubQuestionsChange(subs: SubQuestion[]): Promise<void> {
  if (!activeItem.value) return
  try {
    await I.patchItem(activeItem.value.id, { sub_questions: subs })
    emit('refresh')
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '更新小问失败')
  }
}

async function handleMergePrev() {
  if (!activeItem.value) return
  try {
    const res = await I.mergeItemWithPrev(activeItem.value.id)
    ElMessage.success('已合并到上一题')
    emit('update:activeId', res.merged_into_id)
    emit('refresh')
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '合并失败')
  }
}

async function handleSplit() {
  if (!activeItem.value) return
  const text = form.stem_text || ''
  const idx = Math.floor(text.length / 2)
  if (idx < 4) {
    ElMessage.warning('题干过短，无法拆分')
    return
  }
  try {
    await I.splitItem(activeItem.value.id, { split_at: idx })
    ElMessage.success('已拆分为两题')
    emit('refresh')
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '拆分失败')
  }
}

async function handleDiscard() {
  if (!activeItem.value) return
  try {
    await I.patchItem(activeItem.value.id, { status: 'DISCARDED' })
    ElMessage.info('已丢弃该题')
    emit('refresh')
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '丢弃失败')
  }
}

async function handleAutofill() {
  autofilling.value = true
  try {
    const res = await I.aiAutofillBatch(props.batch.id)
    ElMessage.success(`已补全 ${res.filled_nodes} 题知识点、${res.filled_difficulty} 题难度`)
    emit('refresh')
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : 'AI 补全失败')
  } finally {
    autofilling.value = false
  }
}

async function handleConfirmClean() {
  confirmingClean.value = true
  try {
    const res = await I.confirmCleanItems(props.batch.id)
    ElMessage.success(
      `已一键确认 ${res.confirmed_count} 道无异常题` +
        (res.blocked_count ? `，尚有 ${res.blocked_count} 道异常待处理` : ''),
    )
    emit('refresh')
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '一键确认失败')
  } finally {
    confirmingClean.value = false
  }
}

async function handleBatchNode(nodeId: number) {
  if (!checkedIds.value.length) return
  try {
    await I.batchPatchItems(props.batch.id, { item_ids: checkedIds.value, node_id: nodeId })
    ElMessage.success(`已批量设置 ${checkedIds.value.length} 题知识点`)
    checkedIds.value = []
    emit('refresh')
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '批量设置失败')
  }
}

async function handleBatchQtype(qtype: string) {
  if (!checkedIds.value.length) return
  try {
    await I.batchPatchItems(props.batch.id, { item_ids: checkedIds.value, qtype })
    ElMessage.success(`已批量调整 ${checkedIds.value.length} 题题型`)
    checkedIds.value = []
    emit('refresh')
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '批量修改失败')
  }
}

async function handleBatchDiscard() {
  if (!checkedIds.value.length) return
  try {
    await ElMessageBox.confirm(`确认丢弃所选 ${checkedIds.value.length} 道题？丢弃后不会入库。`, '批量丢弃', {
      type: 'warning',
    })
    await I.batchPatchItems(props.batch.id, { item_ids: checkedIds.value, status: 'DISCARDED' })
    ElMessage.info(`已丢弃 ${checkedIds.value.length} 题`)
    checkedIds.value = []
    emit('refresh')
  } catch {
    // 取消
  }
}

async function handleApply(partial = false) {
  await flushSave()
  applying.value = true
  try {
    const res = await I.applyBatch(props.batch.id, {
      target_collection_id: props.batch.target_collection_id ?? null,
      default_tags: props.batch.default_tags ?? [],
      auto_approve: props.batch.auto_approve ?? true,
      partial,
      ...(props.batch.exam_meta?.enabled ? { exam_meta: props.batch.exam_meta } : {}),
    })
    if (res.exam_backup) {
      ElMessage.success(
        res.mode === 'EXAM_ONLY'
          ? `已仅备份到真题库《${res.exam_backup.title}》（${res.exam_backup.item_count} 题）`
          : `已同步备份真题库《${res.exam_backup.title}》（${res.exam_backup.item_count} 题）`,
      )
    } else if (res.exam_backup_error) {
      ElMessage.warning(`真题同步备份未完成：${res.exam_backup_error}`)
    }
    emit('applied', res)
    emit('refresh')
  } catch (e) {
    const msg = e instanceof Error ? e.message : '入库失败'
    if (!partial && (msg.includes('未确认') || msg.includes('逐题确认') || msg.includes('PENDING'))) {
      try {
        await ElMessageBox.confirm(
          '当前仍有未确认题目。可先将已确认的无异常题入库，未确认题保留在本批继续处理。',
          '分批入库',
          { confirmButtonText: '先入库已确认题', cancelButtonText: '返回处理' },
        )
        await handleApply(true)
        return
      } catch {
        // 取消
      }
    } else {
      ElMessage.error(msg)
    }
  } finally {
    applying.value = false
  }
}

function onKeydown(e: KeyboardEvent) {
  if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
    e.preventDefault()
    void saveCurrentItem(true)
    return
  }
  if (e.altKey && e.key === 'ArrowLeft') {
    e.preventDefault()
    selectRelative(-1)
    return
  }
  if (e.altKey && e.key === 'ArrowRight') {
    e.preventDefault()
    selectRelative(1)
    return
  }
  if (!e.ctrlKey && !e.metaKey && !e.altKey && !e.shiftKey && (e.key === 'ArrowUp' || e.key === 'ArrowDown')) {
    const activeEl = document.activeElement as HTMLElement | null
    const tag = activeEl?.tagName
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || activeEl?.isContentEditable) {
      return
    }
    if (activeEl?.closest('.el-select')) return
    const hasOpenOverlay = Array.from(
      document.querySelectorAll<HTMLElement>('.el-select-dropdown, .el-overlay-dialog'),
    ).some((el) => {
      const st = window.getComputedStyle(el)
      return st.display !== 'none' && st.visibility !== 'hidden' && el.offsetParent !== null
    })
    if (hasOpenOverlay) {
      return
    }
    e.preventDefault()
    selectRelative(e.key === 'ArrowUp' ? -1 : 1)
  }
}

onMounted(() => window.addEventListener('keydown', onKeydown))
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown)
  if (saveTimer !== null) window.clearTimeout(saveTimer)
})
</script>

<template>
  <section class="irw-root">
    <!-- 顶部 40px 状态与动作条 -->
    <header class="irw-topbar">
      <div class="irw-tabs">
        <button
          type="button"
          class="irw-pill"
          :class="{ 'is-active': filterTab === 'all' }"
          @click="filterTab = 'all'"
        >
          全部 ({{ health?.total ?? items.filter((x) => x.kind !== 'group').length }})
        </button>
        <button
          type="button"
          class="irw-pill is-broken"
          :class="{ 'is-active': filterTab === 'broken' }"
          @click="filterTab = 'broken'"
        >
          破损 ({{ brokenCount }})
        </button>
        <button
          type="button"
          class="irw-pill is-incomplete"
          :class="{ 'is-active': filterTab === 'incomplete' }"
          @click="filterTab = 'incomplete'"
        >
          待补 ({{ incompleteCount }})
        </button>
        <button
          v-if="conflictCount > 0 || filterTab === 'conflict'"
          type="button"
          class="irw-pill is-conflict"
          :class="{ 'is-active': filterTab === 'conflict' }"
          @click="filterTab = 'conflict'"
        >
          AI 分歧 ({{ conflictCount }})
        </button>
        <el-button
          v-if="conflictCount > 0"
          size="small"
          type="warning"
          plain
          @click="diffDialogOpen = true"
        >
          核对分歧
        </el-button>
        <button
          v-if="batch.answer_match"
          type="button"
          class="irw-pill"
          :class="batch.answer_match.error ? 'is-broken' : ''"
          @click="answerMatchOpen = true"
        >
          <template v-if="batch.answer_match.error">答案匹配异常</template>
          <template v-else>
            答案已匹配 {{ batch.answer_match.matched ?? 0 }}/{{ batch.answer_match.items_total ?? 0 }}
            <template v-if="(batch.answer_match.conflict_count ?? 0) > 0">
              · {{ batch.answer_match.conflict_count }} 冲突
            </template>
          </template>
        </button>
      </div>

      <div v-if="originOpen && activeItem" class="irw-stepper">
        <button type="button" class="irw-step-btn" @click="selectRelative(-1)">‹</button>
        <span class="irw-step-txt">第 {{ activeItem.seq }} 题</span>
        <button type="button" class="irw-step-btn" @click="selectRelative(1)">›</button>
      </div>

      <div class="irw-actions">
        <el-dropdown trigger="click" @command="onTopMenuCommand">
          <el-button size="small" type="primary" plain :loading="autofilling">
            AI 助手 ▾
          </el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="solve-fill">批量补全缺失答案与解析</el-dropdown-item>
              <el-dropdown-item command="solve-review">批量复核已有答案</el-dropdown-item>
              <el-dropdown-item command="solve-all">全量补全并交叉复核</el-dropdown-item>
              <el-dropdown-item command="autofill" divided>AI 补全知识点与难度</el-dropdown-item>
              <el-dropdown-item command="solver-config" divided>AI 复核模型配置…</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>

        <el-dropdown trigger="click" @command="onTopMenuCommand">
          <el-button size="small" :loading="confirmingClean">
            批量校对 ▾
          </el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="confirm-clean">一键确认无异常</el-dropdown-item>
              <el-dropdown-item command="paste-answers">快贴答案串</el-dropdown-item>
              <el-dropdown-item command="bulk" divided>
                {{ bulkMode ? '退出批量模式' : '批量多选操作' }}
              </el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>

        <el-button
          size="small"
          :type="props.batch.exam_meta?.enabled ? 'warning' : 'default'"
          :plain="Boolean(props.batch.exam_meta?.enabled)"
          @click="openExamDialog"
        >
          <template v-if="examBackedUpPaperId">已备份真题</template>
          <template v-else-if="props.batch.exam_meta?.enabled">
            真题{{ props.batch.exam_meta.year ? `·${props.batch.exam_meta.year}` : '' }}·{{ props.batch.exam_meta.mode === 'EXAM_ONLY' ? '仅真题' : '双库同步' }}
          </template>
          <template v-else>真题标记</template>
        </el-button>

        <el-button
          v-if="props.batch.status === 'COMPLETED' && !examBackedUpPaperId"
          size="small"
          type="warning"
          plain
          :loading="backingUpExam"
          @click="handleBackupExamNow"
        >
          补录真题库
        </el-button>

        <el-button
          size="small"
          :type="mathBarOn ? 'primary' : 'default'"
          :plain="mathBarOn"
          @click="emit('update:mathBarOn', !props.mathBarOn)"
        >
          Σ 公式
        </el-button>

        <el-button
          v-if="readyToApplyCount > 0"
          size="small"
          type="primary"
          :loading="applying"
          @click="handleApply(false)"
        >
          入库 ({{ readyToApplyCount }})
        </el-button>
        <el-button
          v-else-if="activeItem && !isGroupHead"
          size="small"
          type="primary"
          @click="saveCurrentItem(true)"
        >
          确认并下一题
        </el-button>
      </div>
    </header>

    <!-- 批量快捷条（开启批量模式时显示） -->
    <div v-if="bulkMode" class="irw-bulkbar">
      <span class="irw-bulk-cnt">已选 {{ checkedIds.length }} 题</span>
      <el-button
        size="small"
        link
        @click="checkedIds = filteredItems.filter((x) => x.kind !== 'group').map((x) => x.id)"
      >
        全选
      </el-button>
      <el-select
        size="small"
        filterable
        placeholder="批量知识点"
        style="width: 180px"
        :disabled="!checkedIds.length"
        @change="handleBatchNode"
      >
        <el-option v-for="n in nodes" :key="n.id" :label="n.name" :value="n.id" />
      </el-select>
      <el-select
        size="small"
        placeholder="批量题型"
        style="width: 110px"
        :disabled="!checkedIds.length"
        @change="handleBatchQtype"
      >
        <el-option v-for="q in QTYPE_OPTIONS" :key="q.value" :label="q.label" :value="q.value" />
      </el-select>
      <el-button
        size="small"
        type="danger"
        plain
        :disabled="!checkedIds.length"
        @click="handleBatchDiscard"
      >
        丢弃
      </el-button>
      <el-button link size="small" @click="bulkMode = false; checkedIds = []">完成</el-button>
    </div>

    <!-- 主体：左 240px 章节树 + 右纸面编辑区（展开原卷时自动收起章节树） -->
    <div class="irw-body" :class="{ 'no-tree': originOpen }">
      <aside v-if="!originOpen" ref="treeRef" class="irw-tree" aria-label="试卷题型目录">
        <div v-for="grp in sectionGroups" :key="grp.key" class="irw-sec">
          <button
            type="button"
            class="irw-sec-head"
            @click="collapsedGroups[grp.key] = !collapsedGroups[grp.key]"
          >
            <span class="irw-sec-caret">{{ collapsedGroups[grp.key] ? '▸' : '▾' }}</span>
            <span class="irw-sec-title">{{ grp.title }}</span>
            <span class="irw-sec-cnt">{{ grp.items.length }}</span>
          </button>

          <div v-if="!collapsedGroups[grp.key]" class="irw-sec-list">
            <button
              v-for="it in grp.items"
              :key="it.id"
              type="button"
              class="irw-tree-item"
              :class="{
                'is-active': activeItem?.id === it.id,
                'is-checked': bulkMode && checkedIds.includes(it.id),
                'is-discard': it.status === 'DISCARDED',
              }"
              @click="
                bulkMode && it.kind !== 'group'
                  ? checkedIds.includes(it.id)
                    ? (checkedIds = checkedIds.filter((x) => x !== it.id))
                    : checkedIds.push(it.id)
                  : emit('update:activeId', it.id)
              "
            >
              <span class="irw-tree-seq">
                {{ it.kind === 'group' ? `材料${it.seq}` : `${it.seq}.` }}
              </span>
              <span class="irw-tree-stem">
                {{ treeStemPreview(it.stem_text) }}
              </span>
              <span v-if="isConflictItem(it)" class="irw-tree-conflict">分歧</span>
              <span class="irw-dot" :class="itemDotClass(it)" />
            </button>
          </div>
        </div>
      </aside>

      <main v-if="activeItem" ref="stageRef" class="irw-stage">
        <article class="irw-paper">
          <!-- 纸面元数据轻行 -->
          <div class="irw-meta">
            <div class="irw-meta-left">
              <span class="irw-seq-title">
                {{ isGroupHead ? `材料 #${activeItem.seq}` : `${activeItem.seq}.` }}
              </span>
              <el-select v-if="!isGroupHead" v-model="form.qtype" size="small" style="width: 86px">
                <el-option v-for="q in QTYPE_OPTIONS" :key="q.value" :label="q.label" :value="q.value" />
              </el-select>
              <el-select
                v-if="!isGroupHead"
                v-model="form.node_id"
                size="small"
                filterable
                clearable
                placeholder="知识点"
                style="width: 210px"
              >
                <el-option
                  v-if="form.node_id && !nodes.some((n) => n.id === form.node_id) && extraNodeMap[form.node_id]"
                  :key="`extra-${form.node_id}`"
                  :label="extraNodeMap[form.node_id].name"
                  :value="form.node_id"
                />
                <el-option-group
                  v-for="cg in courseGroups"
                  :key="cg.courseId"
                  :label="cg.courseName"
                >
                  <el-option v-for="n in cg.items" :key="n.id" :label="n.name" :value="n.id" />
                </el-option-group>
              </el-select>
              <el-rate v-if="!isGroupHead" v-model="form.difficulty" :max="5" />
            </div>

            <div class="irw-meta-right">
              <span class="irw-save-state">
                {{ saveState === 'saving' ? '保存中…' : saveState === 'saved' ? '已保存' : '' }}
              </span>
              <el-button
                v-if="!isGroupHead"
                size="small"
                type="primary"
                plain
                :loading="solvingItem"
                @click="handleSolveCurrentItem"
              >
                AI 答案解析
              </el-button>
              <el-dropdown trigger="click" @command="onItemMenuCommand">
                <el-button size="small" text>•••</el-button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item v-if="!isGroupHead" command="match-props">AI 匹配知识点</el-dropdown-item>
                    <el-dropdown-item v-if="!isGroupHead" command="ai-opt">AI 综合优化</el-dropdown-item>
                    <el-dropdown-item command="merge-prev" divided>合并到上一题</el-dropdown-item>
                    <el-dropdown-item v-if="!isGroupHead" command="split">拆分本题</el-dropdown-item>
                    <el-dropdown-item command="discard" divided>丢弃此题</el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </div>
          </div>

          <!-- 仅在破损或有可操作告警时展示 1 条紧凑异常条 -->
          <div
            v-if="(activeItem.health?.broken_reasons?.length || 0) > 0 || humanWarnings.length > 0"
            class="irw-alert-line"
          >
            <span v-for="r in activeItem.health?.broken_reasons || []" :key="r.code" class="irw-alert-txt">
              {{ r.label }}
            </span>
            <span v-for="w in humanWarnings" :key="w.code" class="irw-alert-txt">
              {{ w.text }}
            </span>
          </div>

          <!-- 同组共用业务资料（仅当存在共用文字材料或共用图表时渲染） -->
          <div v-if="activeItem.shared_material && (form.shared_material_text || activeItem.shared_material.text || activeItem.shared_material.prompt || sharedMaterialAssetIds.length)" class="irw-shared-mat">
            <div class="irw-shared-mat__hd" @click="sharedMaterialOpen = !sharedMaterialOpen">
              <span>
                共用资料（第 {{ activeItem.shared_material.start }}–{{ activeItem.shared_material.end }} 题）
              </span>
              <button type="button" class="irw-ghost-link">
                {{ sharedMaterialOpen ? '收起' : '展开' }}
              </button>
            </div>
            <div v-show="sharedMaterialOpen" class="irw-shared-mat__body">
              <MathInput
                v-model="form.shared_material_text"
                label="共用资料"
                :autosize="{ minRows: 2, maxRows: 12 }"
                paper-mode
              />
              <div v-if="sharedMaterialAssetIds.length" class="irw-shared-mat__figs">
                <el-image
                  v-for="aid in sharedMaterialAssetIds"
                  :key="aid"
                  class="irw-shared-mat__img"
                  :src="figUrls[`asset:${aid}`]"
                  :preview-src-list="sharedMaterialAssetIds.map((id) => figUrls[`asset:${id}`]).filter(Boolean)"
                  fit="contain"
                  preview-teleported
                />
              </div>
            </div>
          </div>

          <!-- 题干纸面区（支持拖放图片回到题干） -->
          <div
            class="irw-stem-wrap"
            :class="{ 'is-drop-over': dragOverTarget === 'STEM' }"
            @dragover.prevent="onDragOverTarget(isGroupHead ? 'MATERIAL' : 'STEM')"
            @dragleave="onDragLeaveTarget(isGroupHead ? 'MATERIAL' : 'STEM')"
            @drop="onDropOnTarget(isGroupHead ? 'MATERIAL' : 'STEM', $event)"
          >
            <MathInput
              v-model="form.stem_text"
              :label="isGroupHead ? '材料' : '题干'"
              :autosize="{ minRows: 2, maxRows: 10 }"
              paper-mode
              placeholder="点击输入题干内容（支持 Ctrl+V 粘贴截图）…"
              @paste-image="onPasteOrDropFigure(isGroupHead ? 'MATERIAL' : 'STEM', $event)"
            />

            <div class="irw-stem-tools">
              <button
                type="button"
                class="irw-ghost-link"
                @click="triggerFileUpload(isGroupHead ? 'MATERIAL' : 'STEM')"
              >
                + 贴图
              </button>
              <button
                type="button"
                class="irw-ghost-link"
                @click="emit('open-figure-crop', { itemId: activeItem.id, intent: 'add', replaceIndex: null })"
              >
                + 原卷框图
              </button>
            </div>

            <!-- 读图/零件图大题共享参考图（仅同组无图小题显示） -->
            <div
              v-if="activeItem.group_shared_figure && stemFigures.length === 0"
              class="irw-shared-ref"
            >
              <el-image
                v-if="sharedRefUrl"
                :src="sharedRefUrl"
                :preview-src-list="[sharedRefUrl]"
                preview-teleported
                hide-on-click-modal
                fit="contain"
                class="irw-shared-thumb"
              />
              <div class="irw-shared-info">
                <span class="irw-shared-title">
                  共用参考图（来自第 {{ activeItem.group_shared_figure.source_seq }} 题）
                </span>
              </div>
            </div>

            <!-- 题干图 / 材料图（支持拖拽到下方 A/B/C/D 选项） -->
            <div v-if="stemFigures.length" class="irw-fig-layout-bar">
              <span class="irw-fig-layout-lbl">题干配图排列</span>
              <FigureLayoutPicker v-model="form.figure_layout" size="xs" />
            </div>
            <div v-if="stemFigures.length" class="irw-fig-strip">
              <div
                v-for="f in stemFigures"
                :key="`${activeItem.id}-${f._idx}`"
                class="irw-fig-card"
                draggable="true"
                @dragstart="onFigureDragStart(f._idx, $event)"
              >
                <el-image
                  v-if="figUrls[`${activeItem.id}:${f._idx}:${f.asset_id}`]"
                  :src="figUrls[`${activeItem.id}:${f._idx}:${f.asset_id}`]"
                  :preview-src-list="[figUrls[`${activeItem.id}:${f._idx}:${f.asset_id}`]]"
                  preview-teleported
                  hide-on-click-modal
                  fit="contain"
                  class="irw-fig-img"
                />
                <div class="irw-fig-foot">
                  <span class="irw-fig-lbl">
                    {{ isGroupHead ? '材料图' : figureAttachLabel(f.attach_point || 'STEM') }}
                  </span>
                  <div class="irw-fig-btns">
                    <el-button
                      v-if="f.needs_review"
                      size="small"
                      type="primary"
                      link
                      @click="handleConfirmFigure(f._idx)"
                    >
                      确认
                    </el-button>
                    <el-button
                      size="small"
                      link
                      @click="emit('open-figure-crop', { itemId: activeItem.id, intent: 'adjust', replaceIndex: f._idx })"
                    >
                      重裁
                    </el-button>
                    <el-button
                      v-if="isChoice && f.asset_id"
                      size="small"
                      type="primary"
                      link
                      @click="openSmartSplit(f._idx)"
                    >
                      智能拆图
                    </el-button>
                    <el-button
                      v-if="isChoice"
                      size="small"
                      link
                      @click="openDividerTuner(f._idx, '1x4')"
                    >
                      分割线
                    </el-button>
                    <el-button size="small" link @click="openEraser(f._idx)">擦除</el-button>
                    <el-button
                      v-if="f.asset_id && collectCourseId"
                      size="small"
                      link
                      :disabled="Boolean(collectedFigIds[String(f.asset_id)])"
                      @click="openCollectFigure(f.asset_id, figUrls[`${activeItem.id}:${f._idx}:${f.asset_id}`])"
                    >
                      {{ collectedFigIds[String(f.asset_id)] ? '已在图库' : '收入图库' }}
                    </el-button>
                    <el-button size="small" type="danger" link @click="handleDeleteFigure(f._idx)">
                      删
                    </el-button>
                  </div>
                </div>
              </div>
            </div>
          </div>

          <!-- 选择题区（拼图一键拆 + A/B/C/D 纸面选项 + 拖放目标，无重复答案框） -->
          <div v-if="isChoice" class="irw-opts-section">
            <div v-for="mf in montageFigures" :key="`montage-${mf._idx}`" class="irw-montage-bar">
              <el-image
                v-if="figUrls[`${activeItem.id}:${mf._idx}:${mf.asset_id}`]"
                :src="figUrls[`${activeItem.id}:${mf._idx}:${mf.asset_id}`]"
                fit="contain"
                class="irw-montage-img"
              />
              <div class="irw-montage-acts">
                <el-button
                  size="small"
                  type="primary"
                  @click="openDividerTuner(mf._idx, '1x4')"
                >
                  调分割线
                </el-button>
                <el-button
                  size="small"
                  @click="emit('open-option-split', { itemId: activeItem.id, index: mf._idx })"
                >
                  自由框拆
                </el-button>
                <el-button size="small" type="danger" link @click="handleDeleteFigure(mf._idx)">
                  删除
                </el-button>
              </div>
            </div>

            <div v-if="displayOptions.length >= 2" class="irw-opts-bar">
              <div class="irw-layout-seg">
                <button
                  type="button"
                  class="irw-layout-btn"
                  :class="{ 'is-on': effectiveOptLayout === '1x1' }"
                  @click="setOptionLayout('1x1')"
                >
                  1列
                </button>
                <button
                  type="button"
                  class="irw-layout-btn"
                  :class="{ 'is-on': effectiveOptLayout === '2x2' }"
                  @click="setOptionLayout('2x2')"
                >
                  2×2
                </button>
                <button
                  type="button"
                  class="irw-layout-btn"
                  :class="{ 'is-on': effectiveOptLayout === '1x4' }"
                  @click="setOptionLayout('1x4')"
                >
                  1×4
                </button>
              </div>
            </div>

            <div
              class="irw-opts"
              :class="{
                'is-grid-4': effectiveOptLayout === '1x4',
                'is-grid-2': effectiveOptLayout === '2x2',
              }"
            >
              <div
                v-for="opt in displayOptions"
                :key="opt.label"
                class="irw-opt-card"
                :class="{
                  'is-picked': isOptionPicked(opt.label),
                  'is-drop-over': dragOverTarget === `OPTION_${opt.label}`,
                }"
                @dragover.prevent="onDragOverTarget(`OPTION_${opt.label}`)"
                @dragleave="onDragLeaveTarget(`OPTION_${opt.label}`)"
                @drop="onDropOnTarget(`OPTION_${opt.label}`, $event)"
              >
                <div class="irw-opt-top">
                  <button
                    type="button"
                    class="irw-opt-pick"
                    :class="{ 'is-picked': isOptionPicked(opt.label) }"
                    title="点击设为答案"
                    @click="toggleOptionAnswer(opt.label)"
                  >
                    {{ opt.label }}
                  </button>

                  <MathInput
                    v-if="!(optionFigureMap[opt.label] && !(opt.content_text || '').trim() && effectiveOptLayout === '1x4')"
                    :model-value="opt.content_text"
                    :label="`选项 ${opt.label}`"
                    compact
                    paper-mode
                    :autosize="{ minRows: 1, maxRows: 4 }"
                    :placeholder="optionFigureMap[opt.label] ? '' : `选项 ${opt.label}`"
                    @update:model-value="(v: string) => updateOptionText(opt.label, v)"
                    @paste-image="onPasteOrDropFigure(`OPTION_${opt.label}`, $event)"
                  />

                  <button
                    type="button"
                    class="irw-opt-del"
                    @click.stop="triggerFileUpload(`OPTION_${opt.label}`)"
                  >
                    图
                  </button>
                  <button
                    type="button"
                    class="irw-opt-del"
                    @click.stop="removeOption(opt.label)"
                  >
                    ×
                  </button>
                </div>

                <!-- 选项图（支持拖到其他选项或拖回题干） -->
                <div
                  v-if="optionFigureMap[opt.label]"
                  class="irw-opt-fig"
                  draggable="true"
                  @dragstart="onFigureDragStart(optionFigureMap[opt.label]!._idx, $event)"
                >
                  <el-image
                    v-if="figUrls[`${activeItem.id}:${optionFigureMap[opt.label]!._idx}:${optionFigureMap[opt.label]!.asset_id}`]"
                    :src="figUrls[`${activeItem.id}:${optionFigureMap[opt.label]!._idx}:${optionFigureMap[opt.label]!.asset_id}`]"
                    :preview-src-list="[figUrls[`${activeItem.id}:${optionFigureMap[opt.label]!._idx}:${optionFigureMap[opt.label]!.asset_id}`]]"
                    preview-teleported
                    hide-on-click-modal
                    fit="contain"
                    class="irw-opt-img"
                  />
                  <div class="irw-opt-fig-acts">
                    <el-button
                      size="small"
                      link
                      @click="
                        emit('open-figure-crop', {
                          itemId: activeItem.id,
                          intent: 'adjust',
                          replaceIndex: optionFigureMap[opt.label]!._idx,
                        })
                      "
                    >
                      重裁
                    </el-button>
                    <el-button
                      size="small"
                      link
                      @click="openEraser(optionFigureMap[opt.label]!._idx)"
                    >
                      擦除
                    </el-button>
                    <el-button
                      size="small"
                      type="danger"
                      link
                      @click="handleDeleteFigure(optionFigureMap[opt.label]!._idx)"
                    >
                      删图
                    </el-button>
                  </div>
                </div>
              </div>
            </div>
          </div>

          <!-- 判断题直接点选正确/错误（无独立输入框） -->
          <div v-else-if="isTrueFalse" class="irw-tf-row">
            <button
              type="button"
              class="irw-tf-btn"
              :class="{ 'is-picked': ['正确', '对', 'A', 'T', 'TRUE', '√'].includes((form.answer_raw || '').trim().toUpperCase()) }"
              @click="form.answer_raw = '正确'"
            >
              ✓ 正确
            </button>
            <button
              type="button"
              class="irw-tf-btn"
              :class="{ 'is-picked': ['错误', '错', 'B', 'F', 'FALSE', '×'].includes((form.answer_raw || '').trim().toUpperCase()) }"
              @click="form.answer_raw = '错误'"
            >
              ✕ 错误
            </button>
          </div>

          <!-- 题组多小问（kind === 'multi'） -->
          <SubQuestionList
            v-if="activeItem.kind === 'multi'"
            :item="activeItem"
            :ai-busy="subAiBusy"
            @change="handleSubQuestionsChange"
            @ai="(subNo: number) => emit('open-ai-optimize', { itemId: activeItem!.id, subNo })"
          />

          <!-- 非选择/非判断独立题的答案编辑 -->
          <div v-if="!isGroupHead && activeItem.kind !== 'multi' && !isChoice && !isTrueFalse" class="irw-subj-ans">
            <div v-if="activeItem.answer_file?.conflict" class="irw-conflict">
              <span>答案冲突：</span>
              <el-button size="small" plain @click="form.answer_raw = activeItem.answer_file!.conflict!.paper">
                卷面：{{ activeItem.answer_file.conflict.paper }}
              </el-button>
              <el-button size="small" type="primary" plain @click="form.answer_raw = activeItem.answer_file!.conflict!.file">
                答案册：{{ activeItem.answer_file.conflict.file }}
              </el-button>
            </div>
            <MathInput
              v-model="form.answer_raw"
              label="参考答案"
              paper-mode
              :autosize="{ minRows: 1, maxRows: 12 }"
              placeholder="输入参考答案"
            />
          </div>

          <!-- 多 AI 交叉复核结果与分歧选用卡 -->
          <div
            v-if="activeItem.ai_review && (activeItem.ai_review.status !== 'SINGLE' || activeItem.ai_review.models?.some((m) => !m.ok))"
            class="irw-ai-review"
            :class="{
              'is-conflict': activeItem.ai_review.status === 'CONFLICT' || activeItem.ai_review.status === 'EXISTING_CONFLICT' || activeItem.ai_review.models?.some((m) => !m.ok),
              'is-ok': (activeItem.ai_review.status === 'AGREED' || activeItem.ai_review.status === 'VERIFIED' || activeItem.ai_review.status === 'RESOLVED') && !activeItem.ai_review.models?.some((m) => !m.ok),
            }"
          >
            <div class="irw-ai-review-head">
              <span class="irw-ai-review-title">
                <template v-if="activeItem.ai_review.status === 'CONFLICT'">
                  多 AI 答案不一致 · 请核对选用
                </template>
                <template v-else-if="activeItem.ai_review.status === 'EXISTING_CONFLICT'">
                  AI 复核与原参考答案不一致 · 请核对
                </template>
                <template v-else-if="activeItem.ai_review.status === 'RESOLVED'">
                  AI 复核分歧已人工确认
                </template>
                <template v-else-if="activeItem.ai_review.models?.some((m) => !m.ok)">
                  部分复核模型调用失败，请检查模型配置
                </template>
                <template v-else>
                  {{ activeItem.ai_review.multi_ai ? '多 AI 交叉复核一致' : 'AI 复核一致' }}
                </template>
              </span>
              <div class="irw-ai-review-acts">
                <el-button
                  v-if="activeItem.ai_review.status === 'CONFLICT' || activeItem.ai_review.status === 'EXISTING_CONFLICT'"
                  size="small"
                  type="warning"
                  plain
                  @click="diffDialogOpen = true"
                >
                  放大并排核对
                </el-button>
                <el-button
                  v-else-if="activeItem.ai_review.models?.length"
                  size="small"
                  link
                  type="primary"
                  @click="showAllModelsDetail = !showAllModelsDetail"
                >
                  {{ showAllModelsDetail ? '收起模型详情' : '查看各模型详情' }}
                </el-button>
                <el-button
                  v-if="(activeItem.ai_review.status === 'CONFLICT' || activeItem.ai_review.status === 'EXISTING_CONFLICT') && activeItem.ai_review.existing_answer"
                  size="small"
                  plain
                  :loading="adoptingChoice"
                  @click="handleAdoptReviewChoice('keep_existing')"
                >
                  保留原答案（{{ activeItem.ai_review.existing_answer }}）
                </el-button>
              </div>
            </div>
            <div
              v-if="activeItem.ai_review.models?.some((m) => !m.ok) && activeItem.ai_review.status !== 'CONFLICT' && activeItem.ai_review.status !== 'EXISTING_CONFLICT' && !showAllModelsDetail"
              class="irw-ai-models"
            >
              <div
                v-for="(m, idx) in activeItem.ai_review.models.filter((x) => !x.ok)"
                :key="`err-${m.slot}-${idx}`"
                class="irw-ai-model-row"
              >
                <div class="irw-ai-model-info">
                  <span class="irw-ai-model-name">{{ slotRoleLabel(m.slot) }} · {{ m.model }}</span>
                  <span class="irw-ai-model-err">失败：{{ m.error }}</span>
                </div>
              </div>
            </div>
            <div
              v-if="activeItem.ai_review.status === 'CONFLICT' || activeItem.ai_review.status === 'EXISTING_CONFLICT' || showAllModelsDetail"
              class="irw-ai-diff-grid"
              :style="{
                gridTemplateColumns:
                  activeItem.ai_review.models.length > 1 ? 'repeat(2, minmax(0, 1fr))' : '1fr',
              }"
            >
              <div
                v-for="(m, idx) in activeItem.ai_review.models"
                :key="`${m.slot}-${idx}`"
                class="irw-ai-model-card"
                :class="{ 'is-failed': !m.ok }"
              >
                <div class="irw-ai-model-card-head">
                  <div class="irw-ai-model-info">
                    <span class="irw-ai-slot-tag">{{ slotRoleLabel(m.slot) }}</span>
                    <span class="irw-ai-model-name">{{ m.model }}</span>
                    <span v-if="m.ok" class="irw-ai-model-conf">{{ Math.round((m.confidence || 0) * 100) }}%</span>
                  </div>
                  <el-button
                    v-if="m.ok && m.answer"
                    size="small"
                    type="primary"
                    plain
                    :loading="adoptingChoice"
                    @click="handleAdoptReviewChoice('use_model', idx)"
                  >
                    采用此答案与解析
                  </el-button>
                </div>
                <div v-if="m.ok" class="irw-ai-model-ans-row">
                  <span>给出答案：</span>
                  <strong class="irw-ai-model-ans">{{ m.answer || '空' }}</strong>
                  <span v-if="m.self_inconsistent && m.claimed_answer" class="irw-ai-inconsistent">
                    解析结论为 {{ m.claimed_answer }}
                  </span>
                </div>
                <div v-else class="irw-ai-model-err">失败：{{ m.error }}</div>
                <div v-if="m.ok && m.explanation" class="irw-ai-model-exp">
                  <MathText :source="m.explanation" />
                </div>
              </div>
            </div>
          </div>

          <!-- 幽灵解析区（空时折叠成 + 添加解析） -->
          <div v-if="!isGroupHead && activeItem.kind !== 'multi'" class="irw-expl-wrap">
            <div v-if="form.qtype === 'DRAWING' || answerSketchFigures.length" class="irw-sketch-box">
              <div class="irw-sketch-head">
                <span class="irw-sketch-title">参考答案图 / AI 参考草图</span>
                <div class="irw-sketch-acts">
                  <el-button size="small" link type="primary" @click="triggerFileUpload('ANSWER_SKETCH')">
                    上传答案图
                  </el-button>
                </div>
              </div>
              <div v-if="answerSketchFigures.length" class="irw-fig-strip">
                <div
                  v-for="sf in answerSketchFigures"
                  :key="`sketch-${activeItem.id}-${sf._idx}`"
                  class="irw-fig-card"
                >
                  <el-image
                    v-if="figUrls[`${activeItem.id}:${sf._idx}:${sf.asset_id}`]"
                    :src="figUrls[`${activeItem.id}:${sf._idx}:${sf.asset_id}`]"
                    :preview-src-list="[figUrls[`${activeItem.id}:${sf._idx}:${sf.asset_id}`]]"
                    preview-teleported
                    hide-on-click-modal
                    fit="contain"
                    class="irw-fig-img"
                  />
                  <div class="irw-fig-foot">
                    <span class="irw-fig-lbl">{{ sf.is_ai_sketch ? 'AI 参考草图' : '答案图' }}</span>
                    <el-button size="small" type="danger" link @click="handleDeleteFigure(sf._idx)">删</el-button>
                  </div>
                </div>
              </div>
            </div>
            <button
              v-if="!explOpen"
              type="button"
              class="irw-ghost-link"
              @click="explOpen = true"
            >
              + 添加解析
            </button>
            <MathInput
              v-else
              v-model="form.explanation"
              label="解析"
              paper-mode
              :autosize="{ minRows: 2, maxRows: 8 }"
              placeholder="输入解析内容…"
            />
          </div>

          <!-- 纸面底部轻推进栏 -->
          <footer class="irw-paper-foot">
            <el-button size="small" @click="selectRelative(-1)">上一题</el-button>
            <el-button size="small" @click="selectRelative(1)">下一题</el-button>
            <el-button
              v-if="!isGroupHead"
              size="small"
              type="primary"
              @click="saveCurrentItem(true)"
            >
              确认并下一题 (Ctrl+Enter)
            </el-button>
          </footer>
        </article>
      </main>

      <div v-else class="irw-empty">当前筛选下暂无题目</div>
    </div>

    <input
      ref="filePickRef"
      type="file"
      accept="image/*"
      style="display: none"
      @change="onFilePicked"
    />

    <OptionDividerTunerDialog
      v-model="dividerState.open"
      :item-id="dividerState.itemId"
      :source-index="dividerState.sourceIndex"
      :source-url="dividerState.sourceUrl"
      :initial-layout="dividerState.layout"
      @applied="onToolApplied"
    />

    <ImageEraserDialog
      v-model="eraserState.open"
      :item-id="eraserState.itemId"
      :figure-index="eraserState.figureIndex"
      :image-url="eraserState.imageUrl"
      :can-revert="eraserState.canRevert"
      @applied="onToolApplied"
    />

    <SmartFigureSplitDialog
      v-model="smartSplitState.open"
      :asset-id="smartSplitState.assetId"
      :image-url="smartSplitState.imageUrl"
      @applied="onSmartSplitApplied"
    />

    <AISolverConfigDialog v-model="solverConfigOpen" />

    <el-dialog
      v-model="examDialogOpen"
      title="真题备份标记"
      width="460px"
      append-to-body
    >
      <el-form label-width="92px" size="default">
        <el-form-item label="设为真题">
          <el-switch v-model="examForm.enabled" />
        </el-form-item>
        <template v-if="examForm.enabled">
          <el-form-item label="同步方式">
            <el-radio-group v-model="examForm.mode">
              <el-radio value="BOTH">入题库 + 同步备份真题库</el-radio>
              <el-radio value="EXAM_ONLY">仅备份真题库</el-radio>
            </el-radio-group>
          </el-form-item>
          <el-form-item label="试卷名称">
            <el-input v-model="examForm.title" placeholder="留空默认使用上传文件名" maxlength="200" />
          </el-form-item>
          <el-form-item label="考试年份">
            <el-input-number v-model="examForm.year" :min="1990" :max="2100" controls-position="right" />
          </el-form-item>
          <el-form-item label="考试类型">
            <el-select v-model="examForm.exam_type" style="width: 100%">
              <el-option v-for="(label, key) in EXAM_TYPE_LABELS" :key="key" :label="label" :value="key" />
            </el-select>
          </el-form-item>
          <el-form-item label="地区">
            <el-input v-model="examForm.region" placeholder="可选，如：浙江 / 全国卷" maxlength="64" />
          </el-form-item>
        </template>
      </el-form>
      <template #footer>
        <el-button @click="examDialogOpen = false">取消</el-button>
        <el-button type="primary" :loading="savingExamMeta" @click="saveExamMeta">保存</el-button>
      </template>
    </el-dialog>

    <AIReviewDiffDialog
      v-model="diffDialogOpen"
      :conflict-items="conflictItems"
      :active-item-id="activeItem?.id ?? null"
      :fig-urls="figUrls"
      @update:active-item-id="(id) => emit('update:activeId', id)"
      @resolved="
        (it) => {
          hydrateForm(it)
          emit('refresh')
        }
      "
    />

    <el-dialog
      v-model="answerMatchOpen"
      title="答案匹配报告"
      width="520px"
      append-to-body
    >
      <div v-if="batch.answer_match" class="irw-ans-report">
        <div class="irw-ar-row">
          <span>答案来源：</span>
          <b>
            <template v-if="batch.answer_match.file?.embedded">
              原卷第 {{ (batch.answer_match.file?.source_pages || []).join('、') }} 页（{{ batch.answer_match.file?.filename }}）
            </template>
            <template v-else>
              {{ batch.answer_match.file?.filename || '参考答案文件' }}
            </template>
          </b>
        </div>
        <div v-if="batch.answer_match.error" class="irw-ar-err">
          {{ batch.answer_match.error.detail }}
        </div>
        <template v-else>
          <div class="irw-ar-stats">
            <span>匹配：<b>{{ batch.answer_match.matched ?? 0 }}</b>/{{ batch.answer_match.items_total ?? 0 }}</span>
            <span>一致：<b>{{ batch.answer_match.agree ?? 0 }}</b></span>
            <span>冲突：<b>{{ batch.answer_match.conflict_count ?? 0 }}</b></span>
          </div>
          <div v-if="(batch.answer_match.missing || []).length" class="irw-ar-row">
            <span>未配到答案题号：</span>
            <span>{{ batch.answer_match.missing!.join('、') }}</span>
          </div>
          <div v-if="(batch.answer_match.unmatched || []).length" class="irw-ar-row">
            <span>答案多余条目：</span>
            <span>
              {{ batch.answer_match.unmatched!.map((u) => `${u.orig_no}(${u.text})`).join('、') }}
            </span>
          </div>
        </template>
      </div>
    </el-dialog>
    <FigureCollectDialog
      v-model="collectOpen"
      :asset-id="collectTarget?.assetId ?? null"
      :content-url="collectTarget?.contentUrl"
      :course-id="collectCourseId"
      :node-ids="activeItem?.node_id ? [Number(activeItem.node_id)] : []"
      :default-title="activeItem?.stem_text?.slice(0, 24)"
      @collected="onCollectedFigure"
    />
  </section>
</template>

<style scoped>
.irw-root {
  display: flex;
  flex-direction: column;
  gap: 8px;
  height: 100%;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
}
.irw-topbar {
  min-height: 40px;
  height: auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 6px 10px;
  padding: 6px 12px;
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-lg);
}
.irw-tabs,
.irw-actions,
.irw-stepper {
  display: flex;
  align-items: center;
  gap: 6px;
}
.irw-pill {
  border: 1px solid transparent;
  background: transparent;
  color: var(--zf-text-secondary);
  font-size: 12px;
  padding: 4px 10px;
  border-radius: var(--zf-radius-pill);
  cursor: pointer;
}
.irw-pill:hover {
  background: var(--zf-bg-subtle);
}
.irw-pill.is-broken {
  color: var(--zf-danger);
}
.irw-pill.is-incomplete {
  color: var(--zf-warning);
}
.irw-pill.is-active {
  background: var(--zf-accent-ink);
  color: var(--zf-text-inverse);
}
.irw-step-btn {
  width: 24px;
  height: 24px;
  padding: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  line-height: 1;
  border: 1px solid var(--zf-border);
  background: var(--zf-bg-surface);
  border-radius: var(--zf-radius-sm);
  cursor: pointer;
}
.irw-step-txt {
  font-size: 12px;
  font-weight: 600;
  color: var(--zf-text-primary);
}
.irw-bulkbar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 12px;
  background: var(--zf-brand-subtle);
  border: 1px solid var(--zf-brand-border);
  border-radius: var(--zf-radius-md);
  font-size: 12px;
}
.irw-bulk-cnt {
  font-weight: 600;
  color: var(--zf-brand-deep);
}
.irw-body {
  flex: 1;
  min-height: 0;
  overflow: hidden;
  display: grid;
  grid-template-columns: 272px minmax(0, 1fr);
  gap: 8px;
}
.irw-body.no-tree {
  grid-template-columns: minmax(0, 1fr);
}
.irw-tree {
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-lg);
  padding: 8px;
  min-height: 0;
  height: 100%;
  overflow-y: auto;
  overscroll-behavior: contain;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.irw-sec-head {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 5px 6px;
  border: 0;
  background: transparent;
  color: var(--zf-text-secondary);
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  text-align: left;
}
.irw-sec-title {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.irw-sec-cnt {
  font-weight: 400;
  color: var(--zf-text-tertiary);
}
.irw-sec-list {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding-left: 6px;
}
.irw-tree-item {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 8px;
  border: 0;
  border-radius: var(--zf-radius-sm);
  background: transparent;
  color: var(--zf-text-primary);
  font-size: 12px;
  cursor: pointer;
  text-align: left;
}
.irw-tree-item:hover {
  background: var(--zf-bg-subtle);
}
.irw-tree-item:focus {
  outline: none;
}
.irw-tree-item:focus-visible {
  outline: 2px solid var(--zf-brand);
  outline-offset: -2px;
}
.irw-tree-item.is-active {
  background: var(--zf-brand-subtle);
  color: var(--zf-brand-deep);
  font-weight: 600;
}
.irw-tree-item.is-checked {
  background: var(--zf-brand);
  color: var(--zf-text-inverse);
}
.irw-tree-item.is-discard {
  opacity: 0.45;
  text-decoration: line-through;
}
.irw-tree-seq {
  flex: none;
  color: var(--zf-text-tertiary);
  font-variant-numeric: tabular-nums;
}
.irw-tree-item.is-checked .irw-tree-seq {
  color: var(--zf-text-inverse);
}
.irw-tree-stem {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.irw-dot {
  flex: none;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--zf-border-strong);
}
.irw-dot.is-broken {
  background: var(--zf-danger);
}
.irw-dot.is-incomplete {
  background: var(--zf-warning);
}
.irw-dot.is-done,
.irw-dot.is-clean {
  background: var(--zf-success);
}
.irw-stage {
  min-width: 0;
  min-height: 0;
  height: 100%;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 0 4px 20px 0;
}
.irw-paper {
  width: 100%;
  max-width: none;
  box-sizing: border-box;
  margin: 0;
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-lg);
  padding: 20px 28px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.irw-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--zf-border-subtle);
  flex-wrap: wrap;
}
.irw-meta-left,
.irw-meta-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.irw-seq-title {
  font-size: 16px;
  font-weight: 700;
  color: var(--zf-text-primary);
}
.irw-save-state {
  font-size: 12px;
  color: var(--zf-text-tertiary);
}
.irw-alert-line {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  padding: 6px 10px;
  border-radius: var(--zf-radius-sm);
  background: var(--zf-danger-bg);
  color: var(--zf-danger);
  font-size: 12px;
}
.irw-stem-wrap {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 4px;
  border-radius: var(--zf-radius-md);
  border: 1.5px dashed transparent;
  transition: border-color 0.15s, background-color 0.15s;
}
.irw-stem-wrap.is-drop-over,
.irw-opt-card.is-drop-over {
  border-color: var(--zf-brand);
  background: var(--zf-brand-subtle);
}
.irw-stem-tools {
  display: flex;
  justify-content: flex-end;
}
.irw-ghost-link {
  border: 0;
  background: transparent;
  color: var(--zf-text-tertiary);
  font-size: var(--zf-text-xs);
  padding: 2px 6px;
  cursor: pointer;
}
.irw-ghost-link:hover {
  color: var(--zf-brand);
}
.irw-shared-mat {
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-subtle);
  padding: 8px 12px;
}
.irw-shared-mat__hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: var(--zf-text-xs);
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-text-secondary);
  cursor: pointer;
}
.irw-shared-mat__body {
  margin-top: 6px;
}
.irw-shared-mat__figs {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 8px;
}
.irw-shared-mat__img {
  max-width: 100%;
  max-height: 220px;
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-xs);
  cursor: zoom-in;
  background: var(--zf-bg-surface);
}
.irw-shared-ref {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 10px;
  border: 1px dashed var(--zf-border-strong);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-subtle);
}
.irw-shared-thumb {
  width: 68px;
  height: 52px;
  object-fit: contain;
  background: var(--zf-bg-surface);
  border-radius: var(--zf-radius-xs);
}
.irw-shared-title {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}
.irw-fig-layout-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-top: 8px;
}
.irw-fig-layout-lbl {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}
.irw-fig-strip {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 10px;
}
.irw-fig-card {
  width: 248px;
  max-width: 100%;
  padding: 8px;
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-surface);
  cursor: grab;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.irw-fig-img {
  width: 100%;
  height: 92px;
  background: var(--zf-bg-surface);
  border-radius: var(--zf-radius-xs);
}
.irw-fig-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 4px 6px;
}
.irw-fig-lbl {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  white-space: nowrap;
  flex-shrink: 0;
}
.irw-fig-btns {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.irw-fig-btns :deep(.el-button + .el-button) {
  margin-left: 0;
}
.irw-montage-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 12px;
  border: 1px solid var(--zf-warning);
  background: var(--zf-warning-bg);
  border-radius: var(--zf-radius-md);
  margin-bottom: 10px;
}
.irw-montage-img {
  max-height: 76px;
  max-width: 360px;
  background: var(--zf-bg-surface);
}
.irw-montage-acts {
  display: flex;
  align-items: center;
  gap: 8px;
}
.irw-opts-bar {
  display: flex;
  justify-content: flex-end;
  margin-bottom: 6px;
}
.irw-layout-seg {
  display: inline-flex;
  padding: 2px;
  border-radius: var(--zf-radius-sm);
  background: var(--zf-bg-subtle);
  border: 1px solid var(--zf-border);
}
.irw-layout-btn {
  border: 0;
  background: transparent;
  color: var(--zf-text-secondary);
  font-size: var(--zf-text-2xs);
  padding: 2px 8px;
  border-radius: var(--zf-radius-xs);
  cursor: pointer;
}
.irw-layout-btn.is-on {
  background: var(--zf-brand);
  color: var(--zf-text-inverse);
}
.irw-opts {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.irw-opts.is-grid-2 {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}
.irw-opts.is-grid-4 {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
}
.irw-opts.is-grid-4 .irw-opt-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.irw-opt-card {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
  padding: 6px 10px;
  border: 1px solid transparent;
  border-radius: var(--zf-radius-md);
  background: transparent;
  transition: border-color 0.15s, background-color 0.15s;
}
.irw-opt-card:hover {
  border-color: var(--zf-border-subtle);
  background: var(--zf-bg-subtle);
}
.irw-opt-card.is-picked {
  border-color: var(--zf-brand-border);
  background: var(--zf-brand-subtle);
}
.irw-opt-top {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  min-width: 0;
}
.irw-opt-top > .zf-minput {
  flex: 1 1 auto;
  min-width: 0;
}
.irw-opt-pick {
  flex: none;
  width: 26px;
  height: 26px;
  padding: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  line-height: 1;
  border-radius: 50%;
  border: 1px solid var(--zf-border-strong);
  background: var(--zf-bg-surface);
  color: var(--zf-text-primary);
  font-size: var(--zf-text-xs);
  font-weight: var(--zf-weight-semibold);
  cursor: pointer;
}
.irw-opt-pick.is-picked {
  background: var(--zf-brand);
  border-color: var(--zf-brand);
  color: var(--zf-text-inverse);
}
.irw-opt-del {
  border: 0;
  background: transparent;
  color: var(--zf-text-tertiary);
  font-size: var(--zf-text-base);
  line-height: 1;
  padding: 4px;
  cursor: pointer;
  opacity: 0;
}
.irw-opt-card:hover .irw-opt-del {
  opacity: 1;
}
.irw-opt-fig {
  display: flex;
  flex-direction: column;
  gap: 4px;
  cursor: grab;
}
.irw-opt-img {
  width: 100%;
  height: 112px;
  background: var(--zf-bg-subtle);
  border-radius: var(--zf-radius-xs);
}
.irw-opt-fig-acts {
  display: flex;
  justify-content: flex-end;
  gap: 6px;
}
.irw-tf-row {
  display: flex;
  gap: 12px;
}
.irw-tf-btn {
  padding: 6px 18px;
  border-radius: var(--zf-radius-pill);
  border: 1px solid var(--zf-border);
  background: var(--zf-bg-surface);
  color: var(--zf-text-primary);
  font-size: var(--zf-text-sm);
  cursor: pointer;
}
.irw-tf-btn.is-picked {
  background: var(--zf-brand);
  border-color: var(--zf-brand);
  color: var(--zf-text-inverse);
}
.irw-subj-ans,
.irw-expl-wrap {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.irw-conflict {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: var(--zf-text-xs);
  color: var(--zf-warning);
}
.irw-paper-foot {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  padding-top: 12px;
  border-top: 1px solid var(--zf-border-subtle);
}
.irw-empty {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-lg);
  color: var(--zf-text-tertiary);
}
.irw-ai-review {
  margin-top: 8px;
  padding: 8px 12px;
  border-radius: var(--zf-radius-md);
  border: 1px solid var(--zf-border);
  background: var(--zf-bg-subtle);
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.irw-ai-review.is-ok {
  border-color: var(--zf-success);
  background: var(--zf-success-bg);
}
.irw-ai-review.is-conflict {
  border-color: var(--zf-warning);
  background: var(--zf-warning-bg);
}
.irw-ai-review-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}
.irw-ai-review-acts {
  display: flex;
  align-items: center;
  gap: 8px;
}
.irw-pill.is-conflict {
  color: var(--zf-danger);
  border-color: var(--zf-danger-border);
}
.irw-pill.is-conflict.is-active {
  background: var(--zf-danger);
  border-color: var(--zf-danger);
  color: var(--zf-text-inverse);
}
.irw-tree-conflict {
  flex-shrink: 0;
  padding: 0 5px;
  border-radius: var(--zf-radius-xs);
  background: var(--zf-danger-bg);
  color: var(--zf-danger);
  font-size: var(--zf-text-2xs);
  font-weight: var(--zf-weight-semibold);
}
.irw-ai-diff-grid {
  display: grid;
  gap: 10px;
}
.irw-ai-model-card {
  padding: 8px 10px;
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-sm);
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.irw-ai-model-card.is-failed {
  border-color: var(--zf-danger-border);
}
.irw-ai-model-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.irw-ai-slot-tag {
  padding: 1px 6px;
  border-radius: var(--zf-radius-xs);
  background: var(--zf-brand-bg);
  color: var(--zf-brand);
  font-size: var(--zf-text-2xs);
  font-weight: var(--zf-weight-semibold);
  white-space: nowrap;
}
.irw-ai-model-conf {
  font-size: var(--zf-text-2xs);
  color: var(--zf-text-tertiary);
}
.irw-ai-model-ans-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: var(--zf-text-sm);
}
.irw-ai-inconsistent {
  padding: 1px 6px;
  border-radius: var(--zf-radius-xs);
  background: var(--zf-danger-bg);
  color: var(--zf-danger);
  font-size: var(--zf-text-2xs);
}
.irw-ai-model-exp {
  max-height: 180px;
  overflow-y: auto;
  padding: 6px 8px;
  border-radius: var(--zf-radius-sm);
  background: var(--zf-bg-subtle);
  font-size: var(--zf-text-sm);
  line-height: 1.6;
  color: var(--zf-text-primary);
}
.irw-ai-review-title {
  font-size: var(--zf-text-sm);
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-text-primary);
}
.irw-ai-models {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.irw-ai-model-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 6px 8px;
  background: var(--zf-bg-surface);
  border-radius: var(--zf-radius-sm);
  border: 1px solid var(--zf-border-subtle);
}
.irw-ai-model-info {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  font-size: var(--zf-text-xs);
}
.irw-ai-model-name {
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-text-secondary);
}
.irw-ai-model-ans {
  color: var(--zf-text-primary);
  font-weight: var(--zf-weight-semibold);
}
.irw-ai-model-err {
  color: var(--zf-danger);
}
.irw-sketch-box {
  margin-bottom: 10px;
  padding: 8px 10px;
  border: 1px dashed var(--zf-border);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-subtle);
}
.irw-sketch-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 6px;
}
.irw-sketch-title {
  font-size: var(--zf-text-xs);
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-text-secondary);
}
.irw-ans-report {
  display: flex;
  flex-direction: column;
  gap: 12px;
  font-size: var(--zf-text-sm);
  color: var(--zf-text-primary);
}
.irw-ar-row {
  line-height: 1.6;
}
.irw-ar-stats {
  display: flex;
  gap: 20px;
  padding: 10px 12px;
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-subtle);
}
.irw-ar-err {
  padding: 8px 10px;
  border-radius: var(--zf-radius-sm);
  background: var(--zf-danger-bg);
  color: var(--zf-danger);
}
@media (max-width: 960px) {
  .irw-body {
    grid-template-columns: 1fr;
  }
  .irw-opts.is-grid {
    grid-template-columns: 1fr;
  }
}
</style>
