<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, reactive, ref, watch } from 'vue'

import { listCourses } from '@/api/knowledge'
import type { Course } from '@/api/knowledge'
import * as F from '@/api/figure'
import { uploadFigure } from '@/api/media'
import * as Q from '@/api/questionbank'
import type {
  DraftAIMetaResult,
  DraftAIOptimizeSegment,
  DraftAISolveResult,
  QuestionCollection,
  QuestionDetail,
  QuestionFigure,
  SmartSplitApplyResult,
  SubQuestionInput,
} from '@/api/questionbank'
import FigureFamilyPicker from '@/components/figure/FigureFamilyPicker.vue'
import FigurePickerDialog from '@/components/figure/FigurePickerDialog.vue'
import FigureQuickCropDialog from '@/components/figure/FigureQuickCropDialog.vue'
import SmartFigureSplitDialog from '@/components/figure/SmartFigureSplitDialog.vue'
import FigureImage from '@/components/FigureImage.vue'
import AISolverConfigDialog from '@/components/ingest/AISolverConfigDialog.vue'
import ImageEraserDialog from '@/components/ingest/ImageEraserDialog.vue'
import MathPad from '@/components/ingest/MathPad.vue'
import OptionDividerTunerDialog from '@/components/ingest/OptionDividerTunerDialog.vue'
import MathInput from '@/components/MathInput.vue'
import MathText from '@/components/MathText.vue'
import SubQuestionEditor from '@/components/question/SubQuestionEditor.vue'
import { loadFigureImage } from '@/utils/figureImage'
import {
  inferOptionLayout,
  LAYOUT_LABEL,
  resolveOptionLayout,
  type OptionLayoutSetting,
} from '@/utils/optionLayout'
import type { FigureLayoutSetting } from '@/utils/figureLayout'
import FigureLayoutPicker from '@/components/ui/FigureLayoutPicker.vue'

const props = withDefaults(
  defineProps<{
    modelValue: boolean
    /** 传 null 表示新建，传数字表示编辑 */
    questionId: number | null
    collections?: QuestionCollection[]
    defaultCourseId?: number | null
    defaultCollectionId?: number | null
    /** 批量精修队列：传入当前列表题 ID 数组可启用「保存并下一题」 */
    queueIds?: number[]
  }>(),
  {
    collections: () => [],
    defaultCourseId: null,
    defaultCollectionId: null,
    queueIds: () => [],
  },
)

const emit = defineEmits<{
  'update:modelValue': [v: boolean]
  saved: [id: number]
  navigate: [id: number]
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

const activeQuestionId = ref<number | null>(props.questionId)
watch(
  () => props.questionId,
  (v) => {
    activeQuestionId.value = v
  },
)

const isEdit = computed(() => activeQuestionId.value !== null)

const TYPE_OPTIONS = [
  { value: 'SINGLE_CHOICE', label: '单选题' },
  { value: 'MULTIPLE_CHOICE', label: '多选题' },
  { value: 'TRUE_FALSE', label: '判断题' },
  { value: 'FILL_BLANK', label: '填空题' },
  { value: 'SHORT_ANSWER', label: '简答题' },
  { value: 'CALCULATION', label: '计算题' },
  { value: 'DRAWING', label: '作图题' },
  { value: 'ANALYSIS', label: '分析题' },
  { value: 'COMPREHENSIVE', label: '综合题' },
]

const courses = ref<Course[]>([])
const loading = ref(false)
const saving = ref(false)
const uploadingFigure = ref(false)
const tagInput = ref('')
const existingFigures = ref<QuestionFigure[]>([])
const pendingAssets = ref<Array<{ id: number; previewUrl: string }>>([])
const detailStatus = ref('')
const subQuestions = ref<SubQuestionInput[]>([])
const nodeOptions = ref<Q.QuestionNodeOptions | null>(null)
const nodesTouched = ref(false)

const showMathPad = ref(false)
const explainExpanded = ref(false)
const editingOptText = ref<Record<string, boolean>>({})

const figPickOpen = ref(false)
const familyPickOpen = ref(false)
const pendingOptionSet = ref<{
  familyId: number
  arrangement: 'FIXED' | 'SHUFFLE'
  slots: F.OptionSlot[]
} | null>(null)

// ── 配图工具弹窗状态 ──
const splitDialogOpen = ref(false)
const splitTarget = ref<{ assetId: number | null; imageUrl: string; sourceImageId: number | null }>({
  assetId: null,
  imageUrl: '',
  sourceImageId: null,
})

const dividerDialogOpen = ref(false)
const dividerSourceUrl = ref('')
const dividerSourceAssetId = ref<number | null>(null)

const cropDialogOpen = ref(false)
const cropTarget = ref<{
  scope: 'stem_existing' | 'stem_pending' | 'option'
  assetId: number | null
  imageUrl: string
  figureId?: number
  optionIndex?: number
}>({ scope: 'stem_existing', assetId: null, imageUrl: '' })

const eraserDialogOpen = ref(false)
const eraserTarget = ref<{
  scope: 'stem_existing' | 'stem_pending' | 'option'
  assetId: number | null
  imageUrl: string
  figureId?: number
  optionIndex?: number
}>({ scope: 'stem_existing', assetId: null, imageUrl: '' })

// ── AI 助手状态 ──
const aiBusy = ref(false)
const solverConfigOpen = ref(false)
const aiSolveResult = ref<DraftAISolveResult | null>(null)
const aiOptimizeSegments = ref<Record<string, DraftAIOptimizeSegment> | null>(null)
const aiMetaResult = ref<DraftAIMetaResult | null>(null)

const form = reactive({
  courseId: undefined as number | undefined,
  questionType: 'SINGLE_CHOICE',
  stemText: '',
  options: [
    { label: 'A', content_text: '', image_asset_id: null as number | null },
    { label: 'B', content_text: '', image_asset_id: null as number | null },
    { label: 'C', content_text: '', image_asset_id: null as number | null },
    { label: 'D', content_text: '', image_asset_id: null as number | null },
  ],
  singleAnswer: 'A',
  multiAnswer: ['A'] as string[],
  tfAnswer: true,
  blanksText: '',
  textAnswer: '',
  explanation: '',
  difficulty: 3,
  cognitiveLevel: '' as string,
  tags: [] as string[],
  isStarred: false,
  optionLayout: '' as OptionLayoutSetting,
  figureLayout: '' as FigureLayoutSetting,
  autoApprove: true,
  collectionId: null as number | null,
  nodeIds: [] as number[],
  primaryNodeId: null as number | null,
})

const stemFigures = computed(() =>
  existingFigures.value.filter((f) => !String(f.attach_point || '').toUpperCase().startsWith('OPTION_')),
)

const isChoice = computed(
  () => form.questionType === 'SINGLE_CHOICE' || form.questionType === 'MULTIPLE_CHOICE',
)

const autoOptLayout = computed(() => inferOptionLayout(form.options))
const effectiveOptLayout = computed(() =>
  resolveOptionLayout(form.optionLayout, form.options),
)

const hasSubQuestions = computed(() => subQuestions.value.length > 0)
const showSubQuestionSection = computed(
  () =>
    hasSubQuestions.value ||
    form.questionType === 'ANALYSIS' ||
    form.questionType === 'COMPREHENSIVE',
)

const queueIndex = computed(() => {
  if (!activeQuestionId.value || !props.queueIds.length) return -1
  return props.queueIds.indexOf(activeQuestionId.value)
})
const nextQueueId = computed(() => {
  if (queueIndex.value < 0 || queueIndex.value + 1 >= props.queueIds.length) return null
  return props.queueIds[queueIndex.value + 1]
})

function isOptionPicked(label: string): boolean {
  const lbl = String(label || '').trim().toUpperCase()
  if (form.questionType === 'MULTIPLE_CHOICE') return form.multiAnswer.includes(lbl)
  return form.singleAnswer === lbl
}

function toggleOptionAnswer(label: string) {
  const lbl = String(label || '').trim().toUpperCase()
  if (form.questionType === 'MULTIPLE_CHOICE') {
    if (form.multiAnswer.includes(lbl)) {
      form.multiAnswer = form.multiAnswer.filter((x) => x !== lbl)
    } else {
      form.multiAnswer = [...form.multiAnswer, lbl].sort()
    }
  } else {
    form.singleAnswer = lbl
  }
}

function resetForm() {
  form.questionType = 'SINGLE_CHOICE'
  form.stemText = ''
  form.options = [
    { label: 'A', content_text: '', image_asset_id: null },
    { label: 'B', content_text: '', image_asset_id: null },
    { label: 'C', content_text: '', image_asset_id: null },
    { label: 'D', content_text: '', image_asset_id: null },
  ]
  pendingOptionSet.value = null
  form.singleAnswer = 'A'
  form.multiAnswer = ['A']
  form.tfAnswer = true
  form.blanksText = ''
  form.textAnswer = ''
  form.explanation = ''
  explainExpanded.value = false
  form.difficulty = 3
  form.cognitiveLevel = ''
  form.tags = []
  form.isStarred = false
  form.optionLayout = ''
  form.figureLayout = ''
  form.autoApprove = true
  form.collectionId = props.defaultCollectionId ?? null
  existingFigures.value = []
  pendingAssets.value = []
  detailStatus.value = ''
  subQuestions.value = []
  nodeOptions.value = null
  nodesTouched.value = false
  form.nodeIds = []
  form.primaryNodeId = null
  aiSolveResult.value = null
  aiOptimizeSegments.value = null
  aiMetaResult.value = null
  form.optionLayout = ''
  editingOptText.value = {}
}

function hydrateFromDetail(d: QuestionDetail) {
  detailStatus.value = d.status
  subQuestions.value = (d.sub_questions ?? []).map((sq, idx) => ({
    no: sq.no ?? idx + 1,
    qtype: sq.qtype,
    stem_text: sq.stem_text,
    score: sq.score ?? 1,
    options: sq.options ?? [],
    answer: sq.answer ?? {},
    explanation_text: sq.explanation_text ?? '',
  }))
  nodesTouched.value = false
  form.courseId = d.course_id ?? undefined
  form.questionType = d.type
  form.stemText = d.stem_text
  form.explanation = d.explanation_text ?? ''
  explainExpanded.value = Boolean((d.explanation_text || '').trim())
  form.difficulty = d.difficulty_manual
    ? Number(d.difficulty_manual)
    : Number(d.difficulty_effective || 3)
  form.cognitiveLevel = d.cognitive_level ?? ''
  form.tags = [...(d.tags ?? [])]
  form.isStarred = Boolean(d.is_starred)
  form.optionLayout = (d.option_layout as OptionLayoutSetting) || ''
  form.figureLayout = (d.figure_layout as FigureLayoutSetting) || ''
  existingFigures.value = d.figures ?? []

  if (d.options?.length) {
    const optFigMap = new Map<string, number>()
    for (const f of d.figures ?? []) {
      if (f.attach_point?.startsWith('OPTION_')) {
        optFigMap.set(f.attach_point.replace('OPTION_', ''), f.asset_id)
      }
    }
    form.options = d.options.map((o) => ({
      label: o.label,
      content_text: o.content_text,
      image_asset_id: o.image_asset_id ?? optFigMap.get(o.label) ?? null,
    }))
  }

  const ans = (d.answer || {}) as Record<string, unknown>
  if (d.type === 'SINGLE_CHOICE') {
    form.singleAnswer = String(ans.value ?? 'A')
  } else if (d.type === 'MULTIPLE_CHOICE') {
    const rawV = ans.value ?? ans.values
    form.multiAnswer = Array.isArray(rawV)
      ? rawV.map(String)
      : typeof rawV === 'string' && rawV.trim()
        ? rawV.trim().split('')
        : []
  } else if (d.type === 'TRUE_FALSE') {
    form.tfAnswer = Boolean(ans.value ?? true)
  } else if (d.type === 'FILL_BLANK') {
    const blanks = Array.isArray(ans.blanks) ? ans.blanks : []
    form.blanksText = blanks
      .map((b: { accepted?: string[] }) => (b.accepted ?? []).join('|'))
      .join('；')
  } else {
    form.textAnswer = String(ans.text ?? ans.value ?? '')
  }
}

async function loadQuestionById(qid: number) {
  loading.value = true
  aiSolveResult.value = null
  aiOptimizeSegments.value = null
  aiMetaResult.value = null
  editingOptText.value = {}
  try {
    const [d, nOpts] = await Promise.all([
      Q.getQuestion(qid),
      Q.getQuestionNodeOptions(qid).catch(() => null),
    ])
    hydrateFromDetail(d)
    nodeOptions.value = nOpts
    if (nOpts) {
      form.nodeIds = nOpts.current.map((c) => c.node_id)
      form.primaryNodeId =
        nOpts.current.find((c) => c.is_primary)?.node_id ??
        form.nodeIds[0] ??
        null
    }
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '加载题目失败')
  } finally {
    loading.value = false
  }
}

watch(
  () => [props.modelValue, activeQuestionId.value] as const,
  async ([open, qid]) => {
    if (!open) return
    if (courses.value.length === 0) {
      try {
        const res = await listCourses()
        courses.value = res.items ?? []
      } catch {
        /* ignore */
      }
    }
    if (qid !== null) {
      await loadQuestionById(qid)
    } else {
      resetForm()
      if (props.defaultCourseId) form.courseId = props.defaultCourseId
      else if (courses.value.length > 0) form.courseId = courses.value[0].id
    }
  },
)

function assetContentUrl(assetId: number, fallbackUrl?: string) {
  return fallbackUrl || `/api/v1/media/assets/${assetId}/content/`
}

async function resolveProtectedImgUrl(assetId: number, fallbackUrl?: string): Promise<string> {
  if (fallbackUrl && (fallbackUrl.startsWith('blob:') || fallbackUrl.startsWith('data:'))) {
    return fallbackUrl
  }
  try {
    return await loadFigureImage(fallbackUrl || assetId)
  } catch {
    return assetContentUrl(assetId, fallbackUrl)
  }
}

function addOption() {
  const code = String.fromCharCode(65 + form.options.length)
  form.options.push({ label: code, content_text: '', image_asset_id: null })
}

function removeOption(idx: number) {
  if (form.options.length <= 2) return
  form.options.splice(idx, 1)
  form.options.forEach((op, i) => {
    op.label = String.fromCharCode(65 + i)
  })
}

function addTag() {
  const v = tagInput.value.trim()
  if (v && !form.tags.includes(v)) form.tags.push(v)
  tagInput.value = ''
}

function removeTag(tag: string) {
  form.tags = form.tags.filter((t) => t !== tag)
}

async function handleImageFile(file: File, targetOptIndex?: number) {
  uploadingFigure.value = true
  try {
    const asset = await uploadFigure(file)
    if (targetOptIndex !== undefined && form.options[targetOptIndex]) {
      form.options[targetOptIndex].image_asset_id = asset.id
      ElMessage.success(`选项 ${form.options[targetOptIndex].label} 配图已上传`)
      return
    }
    if (activeQuestionId.value !== null) {
      const fig = await Q.attachFigure(activeQuestionId.value, { assetId: asset.id })
      await Q.confirmFigure(fig.id, 'CONFIRM').catch(() => null)
      existingFigures.value.push({
        id: fig.id,
        asset_id: asset.id,
        content_url: assetContentUrl(asset.id),
        attach_point: fig.attach_point,
        seq_in_question: existingFigures.value.length + 1,
        caption: '',
        figure_category: '',
        description: '',
        review_status: 'CONFIRMED',
        binding_confidence: null,
        binding_method: 'MANUAL',
        quality_score: null,
        quality_flags: [],
      })
      ElMessage.success('配图已上传并挂载')
    } else {
      pendingAssets.value.push({
        id: asset.id,
        previewUrl: URL.createObjectURL(file),
      })
      ElMessage.success('配图已暂存')
    }
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '配图上传失败')
  } finally {
    uploadingFigure.value = false
  }
}

function onPaste(e: ClipboardEvent, targetOptIndex?: number) {
  const items = e.clipboardData?.items
  if (!items) return
  for (const item of items) {
    if (item.type.startsWith('image/')) {
      const file = item.getAsFile()
      if (file) {
        e.preventDefault()
        e.stopPropagation()
        void handleImageFile(file, targetOptIndex)
        return
      }
    }
  }
}

function onFileChange(e: Event, targetOptIndex?: number) {
  const input = e.target as HTMLInputElement
  const file = input.files?.[0]
  if (file) void handleImageFile(file, targetOptIndex)
  input.value = ''
}

async function onFigurePicked(assets: F.FigureAsset[]) {
  const picked = assets[0]
  if (!picked) return
  if (activeQuestionId.value !== null) {
    try {
      const fig = await Q.attachFigure(activeQuestionId.value, { assetId: picked.asset_id })
      await Q.confirmFigure(fig.id, 'CONFIRM').catch(() => null)
      existingFigures.value.push({
        id: fig.id,
        asset_id: picked.asset_id,
        content_url: assetContentUrl(picked.asset_id),
        attach_point: fig.attach_point,
        seq_in_question: existingFigures.value.length + 1,
        caption: '',
        figure_category: '',
        description: '',
        review_status: 'CONFIRMED',
        binding_confidence: null,
        binding_method: 'MANUAL',
        quality_score: null,
        quality_flags: [],
      })
      ElMessage.success('已从图库挂图')
    } catch (e) {
      ElMessage.error(e instanceof Error ? e.message : '挂图失败')
    }
  } else {
    pendingAssets.value.push({ id: picked.asset_id, previewUrl: '' })
  }
}

async function onFamilyPicked(payload: {
  familyId: number
  arrangement: 'FIXED' | 'SHUFFLE'
}) {
  try {
    const preview = await F.previewOptionSet({
      family_id: payload.familyId,
      arrangement: payload.arrangement,
    })
    form.options = preview.slots.map((s) => ({
      label: s.label,
      content_text: '',
      image_asset_id: s.asset_id,
    }))
    const correctSlot = preview.slots.find((s) => s.is_correct)
    if (correctSlot) {
      form.singleAnswer = correctSlot.label
      form.multiAnswer = [correctSlot.label]
    }
    pendingOptionSet.value = {
      familyId: preview.family_id,
      arrangement: preview.arrangement,
      slots: preview.slots.map((s) => ({ label: s.label, figure_id: s.figure_id })),
    }
    ElMessage.success(`已按「${preview.family_name}」生成 4 个图片选项`)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '生成失败')
  }
}

async function removeExistingFigure(figId: number) {
  try {
    await Q.detachFigure(figId, '工作台移除配图')
    existingFigures.value = existingFigures.value.filter((f) => f.id !== figId)
    ElMessage.success('配图已移除')
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '移除失败')
  }
}

// ── 配图工具操作入口 ──
async function openSmartSplit(assetId: number, imageUrl: string, sourceImageId: number | null) {
  const blobUrl = await resolveProtectedImgUrl(assetId, imageUrl)
  splitTarget.value = { assetId, imageUrl: blobUrl, sourceImageId }
  splitDialogOpen.value = true
}

async function onSmartSplitApplied(res: SmartSplitApplyResult) {
  if (activeQuestionId.value !== null) {
    await loadQuestionById(activeQuestionId.value)
    emit('saved', activeQuestionId.value)
    return
  }
  if (res.stem_asset) {
    pendingAssets.value = [
      { id: res.stem_asset.asset_id, previewUrl: assetContentUrl(res.stem_asset.asset_id, res.stem_asset.url) },
    ]
  } else {
    pendingAssets.value = []
  }
  for (const op of form.options) {
    const oa = res.option_assets[op.label]
    if (oa) {
      op.image_asset_id = oa.asset_id
      op.content_text = ''
    }
  }
}

async function openDividerTuner(assetId: number, imageUrl: string) {
  dividerSourceAssetId.value = assetId
  dividerSourceUrl.value = await resolveProtectedImgUrl(assetId, imageUrl)
  dividerDialogOpen.value = true
}

async function handleDividerSubmit(payload: {
  layout: '1x4' | '2x2'
  x_splits: number[]
  y_split: number | null
  strip_labels: boolean
}) {
  if (!dividerSourceAssetId.value) return
  const res = await Q.sliceFigureByDividers({
    asset_id: dividerSourceAssetId.value,
    layout: payload.layout,
    x_splits: payload.x_splits,
    y_split: payload.y_split,
    strip_labels: payload.strip_labels,
  })
  for (const op of form.options) {
    const part = res.options[op.label]
    if (part) op.image_asset_id = part.asset_id
  }
  form.optionLayout = payload.layout
  return res
}

async function openQuickCrop(
  scope: 'stem_existing' | 'stem_pending' | 'option',
  assetId: number,
  imageUrl: string,
  extra: { figureId?: number; optionIndex?: number } = {},
) {
  const blobUrl = await resolveProtectedImgUrl(assetId, imageUrl)
  cropTarget.value = {
    scope,
    assetId,
    imageUrl: blobUrl,
    ...extra,
  }
  cropDialogOpen.value = true
}

async function replaceFigureAsset(
  scope: 'stem_existing' | 'stem_pending' | 'option',
  newAssetId: number,
  newUrl: string,
  extra: { figureId?: number; optionIndex?: number },
) {
  if (scope === 'option' && extra.optionIndex !== undefined) {
    const op = form.options[extra.optionIndex]
    if (op) op.image_asset_id = newAssetId
    return
  }
  if (scope === 'stem_pending') {
    const idx = pendingAssets.value.findIndex((p) => p.id === cropTarget.value.assetId || p.id === eraserTarget.value.assetId)
    if (idx >= 0) pendingAssets.value[idx] = { id: newAssetId, previewUrl: newUrl }
    return
  }
  if (scope === 'stem_existing' && activeQuestionId.value !== null && extra.figureId) {
    await Q.detachFigure(extra.figureId, '工作台裁剪/擦除替换')
    const fig = await Q.attachFigure(activeQuestionId.value, { assetId: newAssetId })
    await Q.confirmFigure(fig.id, 'CONFIRM').catch(() => null)
    await loadQuestionById(activeQuestionId.value)
  }
}

async function onCropApplied(res: { asset_id: number; url: string }) {
  await replaceFigureAsset(cropTarget.value.scope, res.asset_id, res.url, {
    figureId: cropTarget.value.figureId,
    optionIndex: cropTarget.value.optionIndex,
  })
}

async function openEraser(
  scope: 'stem_existing' | 'stem_pending' | 'option',
  assetId: number,
  imageUrl: string,
  extra: { figureId?: number; optionIndex?: number } = {},
) {
  const blobUrl = await resolveProtectedImgUrl(assetId, imageUrl)
  eraserTarget.value = {
    scope,
    assetId,
    imageUrl: blobUrl,
    ...extra,
  }
  eraserDialogOpen.value = true
}

async function handleEraserSubmit(payload: {
  strokes: Array<{ points: Array<[number, number]>; radius: number }>
  rects: Array<[number, number, number, number]>
  auto_trim: boolean
}) {
  if (!eraserTarget.value.assetId) return
  const res = await Q.eraseFigure({
    asset_id: eraserTarget.value.assetId,
    strokes: payload.strokes,
    rects: payload.rects,
    auto_trim: payload.auto_trim,
  })
  await replaceFigureAsset(eraserTarget.value.scope, res.asset_id, res.url, {
    figureId: eraserTarget.value.figureId,
    optionIndex: eraserTarget.value.optionIndex,
  })
  return res
}

// ── AI 助手动作 ──
function buildDraftPayloadForAI() {
  const figs: Array<{ asset_id: number; attach_point: string; url?: string }> = [
    ...stemFigures.value.map((f) => ({
      asset_id: f.asset_id,
      attach_point: f.attach_point || 'STEM',
      url: f.content_url,
    })),
    ...pendingAssets.value.map((p) => ({
      asset_id: p.id,
      attach_point: 'STEM',
    })),
  ]
  return {
    question_id: activeQuestionId.value,
    course_id: form.courseId ?? null,
    type: form.questionType,
    stem_text: form.stemText,
    options: isChoice.value
      ? form.options.map((o) => ({
          label: o.label,
          content_text: o.content_text,
          image_asset_id: o.image_asset_id,
        }))
      : [],
    figures: figs,
    answer: buildAnswerPayload(),
    explanation: form.explanation,
    sub_questions: subQuestions.value,
  }
}

async function handleAICommand(cmd: string) {
  if (cmd === 'config') {
    solverConfigOpen.value = true
    return
  }
  if (!form.stemText.trim()) {
    ElMessage.warning('请先填写题干')
    return
  }
  aiBusy.value = true
  try {
    if (cmd === 'solve') {
      aiOptimizeSegments.value = null
      aiMetaResult.value = null
      aiSolveResult.value = await Q.aiSolveQuestionDraft({
        ...buildDraftPayloadForAI(),
        mode: 'all',
        force_explanation: true,
      })
    } else if (cmd === 'optimize') {
      aiSolveResult.value = null
      aiMetaResult.value = null
      const res = await Q.aiOptimizeQuestionDraft(buildDraftPayloadForAI())
      aiOptimizeSegments.value = res.segments
    } else if (cmd === 'meta') {
      if (!form.courseId) {
        ElMessage.warning('请先选择课程')
        return
      }
      aiSolveResult.value = null
      aiOptimizeSegments.value = null
      aiMetaResult.value = await Q.aiSuggestQuestionMeta({
        question_id: activeQuestionId.value,
        course_id: form.courseId,
        type: form.questionType,
        stem_text: form.stemText,
        options: form.options,
        explanation: form.explanation,
      })
    }
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : 'AI 调用失败')
  } finally {
    aiBusy.value = false
  }
}

function adoptAISolve(modelAns?: string, modelExp?: string) {
  const ans = modelAns ?? aiSolveResult.value?.answer_raw ?? ''
  const exp = modelExp ?? aiSolveResult.value?.explanation ?? ''
  if (ans) {
    if (form.questionType === 'SINGLE_CHOICE') form.singleAnswer = ans.trim().toUpperCase().slice(0, 1)
    else if (form.questionType === 'MULTIPLE_CHOICE') {
      form.multiAnswer = ans.toUpperCase().replace(/[^A-H]/g, '').split('')
    } else if (form.questionType === 'TRUE_FALSE') {
      form.tfAnswer = ['对', '正确', 'TRUE', 'T', '√'].includes(ans.trim().toUpperCase())
    } else if (form.questionType === 'FILL_BLANK') {
      form.blanksText = ans
    } else {
      form.textAnswer = ans
    }
  }
  if (exp) {
    form.explanation = exp
    explainExpanded.value = true
  }
  ElMessage.success('已采纳到当前草稿')
}

function adoptOptimizeSegment(field: string, seg: DraftAIOptimizeSegment) {
  if (!seg.after) return
  if (field === 'stem_text') form.stemText = seg.after
  else if (field === 'explanation') {
    form.explanation = seg.after
    explainExpanded.value = true
  } else if (field === 'answer') adoptAISolve(seg.after, '')
  ElMessage.success('已采纳建议')
}

function adoptAIMeta() {
  if (!aiMetaResult.value) return
  form.difficulty = aiMetaResult.value.difficulty
  form.cognitiveLevel = aiMetaResult.value.cognitive_level
  if (aiMetaResult.value.node_ids.length) {
    form.nodeIds = [...aiMetaResult.value.node_ids]
    form.primaryNodeId = aiMetaResult.value.node_ids[0]
    nodesTouched.value = true
  }
  ElMessage.success('已回填知识点与难度属性')
  aiMetaResult.value = null
}

function buildAnswerPayload(): Record<string, unknown> {
  if (form.questionType === 'SINGLE_CHOICE') return { value: form.singleAnswer }
  if (form.questionType === 'MULTIPLE_CHOICE') return { value: form.multiAnswer }
  if (form.questionType === 'TRUE_FALSE') return { value: form.tfAnswer }
  if (form.questionType === 'FILL_BLANK') {
    const blanks = form.blanksText
      .split(/[；;]/)
      .map((s) => s.trim())
      .filter(Boolean)
      .map((part) => ({
        accepted: part.split('|').map((a) => a.trim()).filter(Boolean),
      }))
    return { blanks: blanks.length ? blanks : [{ accepted: [''] }] }
  }
  return { text: form.textAnswer }
}

const mergedNodeChoices = computed(() => {
  if (!nodeOptions.value) return []
  const map = new Map<number, Q.QuestionNodeOption>()
  for (const o of nodeOptions.value.primary_options) map.set(o.id, o)
  for (const o of nodeOptions.value.secondary_options) {
    if (!map.has(o.id)) map.set(o.id, o)
  }
  for (const c of nodeOptions.value.current) {
    if (!map.has(c.node_id)) {
      map.set(c.node_id, {
        id: c.node_id,
        code: c.code,
        name: c.name,
        task_id: null,
        task_name: '',
        in_question_task: false,
      })
    }
  }
  return [...map.values()]
})

function onNodesChange(vals: number[]) {
  nodesTouched.value = true
  if (form.primaryNodeId && !vals.includes(form.primaryNodeId)) {
    form.primaryNodeId = vals[0] ?? null
  } else if (!form.primaryNodeId && vals.length) {
    form.primaryNodeId = vals[0]
  }
}

async function handleSave(goNext = false) {
  if (!form.stemText.trim()) {
    ElMessage.warning('请填写题干内容')
    return
  }
  saving.value = true
  try {
    const answer = buildAnswerPayload()
    const optionsPayload = isChoice.value
      ? form.options.map((o) => ({
          label: o.label,
          content_text: o.content_text,
          image_asset_id: o.image_asset_id ?? null,
        }))
      : undefined

    if (activeQuestionId.value !== null) {
      await Q.updateQuestion(activeQuestionId.value, {
        stem_text: form.stemText,
        options: optionsPayload,
        ...(hasSubQuestions.value ? {} : { answer }),
        ...(showSubQuestionSection.value ? { sub_questions: subQuestions.value } : {}),
        explanation: form.explanation,
        difficulty: form.difficulty > 0 ? form.difficulty : null,
        cognitive_level: form.cognitiveLevel,
        tags: form.tags,
        is_starred: form.isStarred,
        option_layout: form.optionLayout,
        figure_layout: form.figureLayout,
        ...(nodesTouched.value
          ? { node_ids: form.nodeIds, primary_node_id: form.primaryNodeId }
          : {}),
        in_place: true,
      })
      ElMessage.success('题目已原地保存')
      emit('saved', activeQuestionId.value)
      if (goNext && nextQueueId.value !== null) {
        activeQuestionId.value = nextQueueId.value
        emit('navigate', nextQueueId.value)
        return
      }
    } else {
      if (!form.courseId) {
        ElMessage.warning('请选择课程')
        return
      }
      const created = await Q.createQuestion({
        course_id: form.courseId,
        question_type: form.questionType,
        stem_text: form.stemText,
        options: optionsPayload,
        ...(hasSubQuestions.value ? {} : { answer }),
        ...(subQuestions.value.length ? { sub_questions: subQuestions.value } : {}),
        explanation: form.explanation,
        difficulty: form.difficulty > 0 ? form.difficulty : null,
        cognitive_level: form.cognitiveLevel || undefined,
        tags: form.tags,
        is_starred: form.isStarred,
        option_layout: form.optionLayout,
        figure_layout: form.figureLayout,
        auto_approve: form.autoApprove,
        collection_id: form.collectionId,
        check_duplicate: false,
      })
      for (const asset of pendingAssets.value) {
        const fig = await Q.attachFigure(created.id, { assetId: asset.id })
        await Q.confirmFigure(fig.id, 'CONFIRM').catch(() => null)
      }
      if (pendingOptionSet.value) {
        try {
          await F.buildOptionSet({
            family_id: pendingOptionSet.value.familyId,
            question_id: created.id,
            arrangement: pendingOptionSet.value.arrangement,
            slots: pendingOptionSet.value.slots,
          })
        } catch {
          /* 选项图已随 QuestionOption.image_asset_id 落库 */
        }
      }
      ElMessage.success(form.autoApprove ? '题目已创建并上架可用' : '题目已保存为草稿')
      emit('saved', created.id)
    }
    visible.value = false
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '保存失败')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <el-drawer
    v-model="visible"
    size="860px"
    destroy-on-close
  >
    <template #header>
      <div class="qs-drawer-head">
        <span class="qs-drawer-title">
          {{ isEdit ? `编辑题目 #${activeQuestionId}` : '新建题目' }}
        </span>
        <span v-if="queueIndex >= 0" class="qs-queue-badge">
          {{ queueIndex + 1 }} / {{ queueIds.length }}
        </span>
        <div class="qs-head-actions">
          <el-button
            size="small"
            :type="showMathPad ? 'primary' : 'default'"
            @click="showMathPad = !showMathPad"
          >
            Σ 公式
          </el-button>
          <el-dropdown trigger="click" @command="handleAICommand">
            <el-button size="small" type="primary" plain :loading="aiBusy">
              AI 助手
            </el-button>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item command="solve">生成/复核答案与解析</el-dropdown-item>
                <el-dropdown-item command="optimize">综合优化润色</el-dropdown-item>
                <el-dropdown-item command="meta">推荐知识点与难度</el-dropdown-item>
                <el-dropdown-item divided command="config">AI 复核模型配置…</el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </div>
      </div>
    </template>

    <MathPad v-if="showMathPad" />

    <div v-loading="loading" class="qs-canvas" @paste="onPaste($event)">
      <div class="qs-paper">
        <!-- 单行紧凑元信息头（对标导题校对单题卡头） -->
        <div class="qs-card-head">
          <el-select
            v-model="form.courseId"
            :disabled="isEdit"
            size="small"
            placeholder="课程"
            style="width: 132px"
          >
            <el-option v-for="c in courses" :key="c.id" :label="c.name" :value="c.id" />
          </el-select>
          <el-select
            v-model="form.questionType"
            :disabled="isEdit"
            size="small"
            style="width: 96px"
          >
            <el-option
              v-for="opt in TYPE_OPTIONS"
              :key="opt.value"
              :label="opt.label"
              :value="opt.value"
            />
          </el-select>
          <el-select
            v-if="isEdit && mergedNodeChoices.length"
            v-model="form.nodeIds"
            multiple
            filterable
            collapse-tags
            size="small"
            placeholder="知识点"
            style="min-width: 168px; flex: 1"
            @change="onNodesChange"
          >
            <el-option
              v-for="n in mergedNodeChoices"
              :key="n.id"
              :label="`${n.name} (${n.code})`"
              :value="n.id"
            />
          </el-select>
          <el-select
            v-model="form.cognitiveLevel"
            clearable
            size="small"
            placeholder="认知"
            style="width: 84px"
          >
            <el-option
              v-for="c in Q.COGNITIVE_LEVEL_OPTIONS.filter((x) => x.value)"
              :key="c.value"
              :label="c.label"
              :value="c.value"
            />
          </el-select>
          <el-rate v-model="form.difficulty" allow-half size="small" />
        </div>

        <!-- AI 结果采纳面板 -->
        <div v-if="aiSolveResult" class="qs-ai-panel">
          <div class="qs-ai-head">
            <strong>AI 求解结果（{{ aiSolveResult.review?.status || 'SINGLE' }}）</strong>
            <div>
              <el-button size="small" type="primary" @click="adoptAISolve()">一键采纳</el-button>
              <el-button size="small" text @click="aiSolveResult = null">关闭</el-button>
            </div>
          </div>
          <div v-for="(m, i) in aiSolveResult.review?.models || []" :key="i" class="qs-ai-model">
            <div class="qs-ai-model-top">
              <span>{{ m.model }}：答案 <strong>{{ m.answer || '—' }}</strong></span>
              <el-button link type="primary" size="small" @click="adoptAISolve(m.answer, m.explanation)">
                采纳此模型
              </el-button>
            </div>
            <div v-if="m.explanation" class="qs-ai-exp">
              <MathText :source="m.explanation" />
            </div>
          </div>
        </div>

        <div v-if="aiOptimizeSegments" class="qs-ai-panel">
          <div class="qs-ai-head">
            <strong>综合优化建议</strong>
            <el-button size="small" text @click="aiOptimizeSegments = null">关闭</el-button>
          </div>
          <div v-for="(seg, key) in aiOptimizeSegments" :key="key" class="qs-ai-seg">
            <template v-if="seg.after && seg.after !== seg.before">
              <div class="qs-ai-model-top">
                <span>{{ key }}</span>
                <el-button link type="primary" size="small" @click="adoptOptimizeSegment(String(key), seg)">
                  采纳
                </el-button>
              </div>
              <div class="qs-ai-exp"><MathText :source="seg.after" /></div>
            </template>
          </div>
        </div>

        <div v-if="aiMetaResult" class="qs-ai-panel">
          <div class="qs-ai-head">
            <strong>推荐属性（难度 {{ aiMetaResult.difficulty }} / {{ aiMetaResult.cognitive_level }}）</strong>
            <div>
              <el-button size="small" type="primary" @click="adoptAIMeta">一键回填</el-button>
              <el-button size="small" text @click="aiMetaResult = null">关闭</el-button>
            </div>
          </div>
          <div class="qs-ai-exp">{{ aiMetaResult.reason }}</div>
        </div>

        <!-- 题干纸面区 -->
        <div class="qs-stem-wrap">
          <MathInput
            v-model="form.stemText"
            label="题干"
            :autosize="{ minRows: 2, maxRows: 8 }"
            paper-mode
            compact
            placeholder="点击输入题干内容（支持 $公式$ 与 Ctrl+V 贴图）…"
          />
          <div class="qs-stem-tools">
            <label class="qs-ghost-link">
              <input type="file" accept="image/*" hidden @change="onFileChange($event)" />
              {{ uploadingFigure ? '上传中…' : '+ 贴图' }}
            </label>
            <button type="button" class="qs-ghost-link" @click="figPickOpen = true">
              + 图库选图
            </button>
          </div>

          <!-- 题干配图卡片（独立于选项图，自然尺寸居中呈现） -->
          <div
            v-if="stemFigures.length || pendingAssets.length"
            class="qs-fig-layout-row"
          >
            <span class="qs-fig-layout-lbl">题干配图排列</span>
            <FigureLayoutPicker v-model="form.figureLayout" size="xs" />
          </div>
          <div
            v-if="stemFigures.length || pendingAssets.length"
            class="qs-fig-strip"
            :class="{ 'is-multi': stemFigures.length + pendingAssets.length > 1 }"
          >
            <div v-for="fig in stemFigures" :key="fig.id" class="qs-fig-card">
              <FigureImage
                :content-url="fig.content_url"
                :asset-id="fig.asset_id"
                natural
                class="qs-fig-img"
              />
              <div class="qs-fig-foot">
                <el-button
                  v-if="isChoice"
                  size="small"
                  type="primary"
                  link
                  @click="openSmartSplit(fig.asset_id, fig.content_url, fig.id)"
                >
                  智能拆图
                </el-button>
                <el-button
                  v-if="isChoice"
                  size="small"
                  link
                  @click="openDividerTuner(fig.asset_id, fig.content_url)"
                >
                  分割线
                </el-button>
                <el-button
                  size="small"
                  link
                  @click="openQuickCrop('stem_existing', fig.asset_id, fig.content_url, { figureId: fig.id })"
                >
                  裁剪
                </el-button>
                <el-button
                  size="small"
                  link
                  @click="openEraser('stem_existing', fig.asset_id, fig.content_url, { figureId: fig.id })"
                >
                  擦除
                </el-button>
                <el-button size="small" type="danger" link @click="removeExistingFigure(fig.id)">
                  删
                </el-button>
              </div>
            </div>

            <div v-for="(pa, i) in pendingAssets" :key="pa.id" class="qs-fig-card">
              <img v-if="pa.previewUrl" :src="pa.previewUrl" class="qs-fig-img" alt="" />
              <FigureImage v-else :asset-id="pa.id" natural class="qs-fig-img" />
              <div class="qs-fig-foot">
                <el-button
                  v-if="isChoice"
                  size="small"
                  type="primary"
                  link
                  @click="openSmartSplit(pa.id, pa.previewUrl, null)"
                >
                  智能拆图
                </el-button>
                <el-button
                  size="small"
                  link
                  @click="openQuickCrop('stem_pending', pa.id, pa.previewUrl)"
                >
                  裁剪
                </el-button>
                <el-button
                  size="small"
                  link
                  @click="openEraser('stem_pending', pa.id, pa.previewUrl)"
                >
                  擦除
                </el-button>
                <el-button size="small" type="danger" link @click="pendingAssets.splice(i, 1)">
                  删
                </el-button>
              </div>
            </div>
          </div>
        </div>

        <!-- 选择题纸面选项区（圆圈直点设为答案 + 1列/2×2/1×4 布局，无冗余答案表单块） -->
        <div v-if="isChoice" class="qs-opts-section">
          <div class="qs-opts-bar">
            <div class="qs-layout-seg">
              <button
                type="button"
                class="qs-layout-btn"
                :class="{ 'is-on': form.optionLayout === '' }"
                @click="form.optionLayout = ''"
              >
                自动({{ LAYOUT_LABEL[autoOptLayout] }})
              </button>
              <button
                type="button"
                class="qs-layout-btn"
                :class="{ 'is-on': form.optionLayout === '1x1' }"
                @click="form.optionLayout = '1x1'"
              >
                1列
              </button>
              <button
                type="button"
                class="qs-layout-btn"
                :class="{ 'is-on': form.optionLayout === '2x2' }"
                @click="form.optionLayout = '2x2'"
              >
                2×2
              </button>
              <button
                type="button"
                class="qs-layout-btn"
                :class="{ 'is-on': form.optionLayout === '1x4' }"
                @click="form.optionLayout = '1x4'"
              >
                1×4
              </button>
            </div>
            <div class="qs-opts-links">
              <el-button link type="primary" size="small" @click="familyPickOpen = true">
                从图族生成
              </el-button>
              <el-button link type="primary" size="small" @click="addOption">
                + 加选项
              </el-button>
            </div>
          </div>

          <div
            class="qs-opts"
            :class="{
              'is-grid-2': effectiveOptLayout === '2x2',
              'is-grid-4': effectiveOptLayout === '1x4',
            }"
          >
            <div
              v-for="(op, idx) in form.options"
              :key="op.label"
              class="qs-opt-card"
              :class="{ 'is-picked': isOptionPicked(op.label) }"
              @paste="onPaste($event, idx)"
            >
              <div class="qs-opt-top">
                <button
                  type="button"
                  class="qs-opt-pick"
                  :class="{ 'is-picked': isOptionPicked(op.label) }"
                  title="点击设为答案"
                  @click="toggleOptionAnswer(op.label)"
                >
                  {{ op.label }}
                </button>

                <MathInput
                  v-if="!(op.image_asset_id && !(op.content_text || '').trim() && effectiveOptLayout !== '1x1' && !editingOptText[op.label])"
                  v-model="op.content_text"
                  :label="`选项 ${op.label}`"
                  compact
                  paper-mode
                  :autosize="{ minRows: 1, maxRows: 4 }"
                  :placeholder="op.image_asset_id ? '' : `选项 ${op.label}`"
                />

                <button
                  v-if="op.image_asset_id && !(op.content_text || '').trim() && effectiveOptLayout !== '1x1' && !editingOptText[op.label]"
                  type="button"
                  class="qs-opt-del"
                  title="补充文字"
                  @click="editingOptText[op.label] = true"
                >
                  字
                </button>
                <label class="qs-opt-del" title="上传/贴图">
                  <input type="file" accept="image/*" hidden @change="onFileChange($event, idx)" />
                  图
                </label>
                <button
                  v-if="form.options.length > 2"
                  type="button"
                  class="qs-opt-del"
                  @click="removeOption(idx)"
                >
                  ×
                </button>
              </div>

              <div v-if="op.image_asset_id" class="qs-opt-fig">
                <FigureImage :asset-id="op.image_asset_id" natural class="qs-opt-img" />
                <div class="qs-opt-fig-acts">
                  <el-button
                    size="small"
                    link
                    @click="openQuickCrop('option', op.image_asset_id, '', { optionIndex: idx })"
                  >
                    裁剪
                  </el-button>
                  <el-button
                    size="small"
                    link
                    @click="openEraser('option', op.image_asset_id, '', { optionIndex: idx })"
                  >
                    擦除
                  </el-button>
                  <el-button
                    size="small"
                    type="danger"
                    link
                    @click="op.image_asset_id = null; pendingOptionSet = null"
                  >
                    删图
                  </el-button>
                </div>
              </div>
            </div>
          </div>
        </div>

        <!-- 判断题药丸按钮 -->
        <div v-else-if="form.questionType === 'TRUE_FALSE'" class="qs-tf-row">
          <button
            type="button"
            class="qs-tf-btn"
            :class="{ 'is-picked': form.tfAnswer === true }"
            @click="form.tfAnswer = true"
          >
            ✓ 正确
          </button>
          <button
            type="button"
            class="qs-tf-btn"
            :class="{ 'is-picked': form.tfAnswer === false }"
            @click="form.tfAnswer = false"
          >
            ✕ 错误
          </button>
        </div>

        <!-- 小问编辑 -->
        <div v-if="showSubQuestionSection" class="qs-subs-wrap">
          <SubQuestionEditor v-model="subQuestions" />
        </div>

        <!-- 非选/非判断的答案编辑 -->
        <div v-if="!isChoice && form.questionType !== 'TRUE_FALSE' && !hasSubQuestions" class="qs-ans-wrap">
          <el-input
            v-if="form.questionType === 'FILL_BLANK'"
            v-model="form.blanksText"
            placeholder="参考答案（多空用中文分号；隔开，同义答案用 | 隔开）"
          />
          <MathInput
            v-else
            v-model="form.textAnswer"
            label="参考答案"
            :autosize="{ minRows: 2, maxRows: 6 }"
            compact
            paper-mode
            placeholder="输入参考答案"
          />
        </div>

        <!-- 解析纸面区（按需展开） -->
        <div class="qs-exp-wrap">
          <button
            v-if="!explainExpanded && !(form.explanation || '').trim()"
            type="button"
            class="qs-ghost-link"
            @click="explainExpanded = true"
          >
            + 添加解析
          </button>
          <MathInput
            v-else
            v-model="form.explanation"
            label="解析"
            :autosize="{ minRows: 2, maxRows: 8 }"
            compact
            paper-mode
            placeholder="输入题目解析…"
          />
        </div>

        <!-- 底部轻量标签与新建属性 -->
        <div class="qs-meta-foot">
          <div class="qs-tags">
            <el-tag
              v-for="t in form.tags"
              :key="t"
              closable
              size="small"
              @close="removeTag(t)"
            >
              #{{ t }}
            </el-tag>
            <el-input
              v-model="tagInput"
              size="small"
              placeholder="+ 标签（回车）"
              style="width: 112px"
              @keyup.enter="addTag"
            />
          </div>
          <div v-if="!isEdit" class="qs-create-opts">
            <el-select
              v-model="form.collectionId"
              clearable
              size="small"
              placeholder="放入题夹"
              style="width: 148px"
            >
              <el-option
                v-for="col in collections"
                :key="col.id"
                :label="col.name"
                :value="col.id"
              />
            </el-select>
            <el-switch
              v-model="form.autoApprove"
              size="small"
              active-text="直接可用"
              inactive-text="存草稿"
            />
          </div>
        </div>
      </div>
    </div>

    <template #footer>
      <div class="qs-footer">
        <el-checkbox v-model="form.isStarred">加入星标收藏</el-checkbox>
        <div class="qs-footer-btns">
          <el-button @click="visible = false">取消</el-button>
          <el-button type="primary" :loading="saving" @click="handleSave(false)">
            {{ isEdit ? '原地保存' : '保存题目' }}
          </el-button>
          <el-button
            v-if="isEdit && nextQueueId !== null"
            type="success"
            :loading="saving"
            @click="handleSave(true)"
          >
            保存并下一题
          </el-button>
        </div>
      </div>
    </template>

    <FigurePickerDialog
      v-model="figPickOpen"
      :course-id="form.courseId"
      mode="single"
      @picked="onFigurePicked"
    />
    <FigureFamilyPicker
      v-model="familyPickOpen"
      :course-id="form.courseId"
      @picked="onFamilyPicked"
    />
    <SmartFigureSplitDialog
      v-model="splitDialogOpen"
      :asset-id="splitTarget.assetId"
      :image-url="splitTarget.imageUrl"
      :question-id="activeQuestionId"
      :source-image-id="splitTarget.sourceImageId"
      :expected-options="form.options.map((o) => o.label)"
      @applied="onSmartSplitApplied"
    />
    <OptionDividerTunerDialog
      v-model="dividerDialogOpen"
      :source-url="dividerSourceUrl"
      :submit-handler="handleDividerSubmit"
    />
    <FigureQuickCropDialog
      v-model="cropDialogOpen"
      :asset-id="cropTarget.assetId"
      :image-url="cropTarget.imageUrl"
      @applied="onCropApplied"
    />
    <ImageEraserDialog
      v-model="eraserDialogOpen"
      :image-url="eraserTarget.imageUrl"
      :submit-handler="handleEraserSubmit"
    />
    <AISolverConfigDialog v-model="solverConfigOpen" />
  </el-drawer>
</template>

<style scoped>
.qs-drawer-head {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding-right: var(--zf-space-3);
}
.qs-drawer-title {
  font-size: var(--zf-text-lg);
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-text-primary);
}
.qs-queue-badge {
  font-size: var(--zf-text-xs);
  padding: 2px var(--zf-space-2);
  border-radius: var(--zf-radius-pill);
  background: var(--zf-brand-subtle);
  color: var(--zf-brand);
  font-weight: var(--zf-weight-semibold);
}
.qs-head-actions {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
}
.qs-canvas {
  background: var(--zf-bg-page);
  padding: var(--zf-space-4) var(--zf-space-5);
  min-height: calc(100vh - 150px);
}
.qs-paper {
  max-width: 780px;
  margin: 0 auto;
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-xl);
  padding: 18px 22px;
  display: flex;
  flex-direction: column;
  gap: 14px;
  box-shadow: var(--zf-shadow-xs);
}
.qs-card-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--zf-space-2);
  padding-bottom: 10px;
  border-bottom: 1px solid var(--zf-border-subtle);
}
.qs-ai-panel {
  border: 1px solid var(--zf-brand-border);
  background: var(--zf-brand-subtle);
  border-radius: var(--zf-radius-lg);
  padding: 10px var(--zf-space-3);
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: var(--zf-text-sm);
}
.qs-ai-head,
.qs-ai-model-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-2);
}
.qs-ai-model,
.qs-ai-seg {
  background: var(--zf-bg-surface);
  border-radius: var(--zf-radius-md);
  padding: var(--zf-space-2);
  border: 1px solid var(--zf-brand-border);
}
.qs-ai-exp {
  margin-top: var(--zf-space-1);
  color: var(--zf-text-secondary);
  line-height: var(--zf-leading-normal);
}
.qs-stem-wrap {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
}
.qs-stem-tools {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
}
.qs-ghost-link {
  border: 0;
  background: transparent;
  color: var(--zf-text-tertiary);
  font-size: var(--zf-text-xs);
  padding: 2px 6px;
  cursor: pointer;
}
.qs-ghost-link:hover {
  color: var(--zf-brand);
}
.qs-fig-layout-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-2);
  margin-top: var(--zf-space-2);
}
.qs-fig-layout-lbl {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}
.qs-fig-strip {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: var(--zf-space-3);
}
.qs-fig-card {
  width: auto;
  max-width: 100%;
  padding: 6px var(--zf-space-2);
  border: 1px solid transparent;
  border-radius: var(--zf-radius-lg);
  background: transparent;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  transition:
    border-color var(--zf-duration-fast) var(--zf-ease-fast),
    background-color var(--zf-duration-fast) var(--zf-ease-fast);
}
.qs-fig-card:hover {
  border-color: var(--zf-border);
  background: var(--zf-bg-subtle);
}
.qs-fig-strip.is-multi .qs-fig-card {
  max-width: 48%;
}
.qs-fig-img {
  max-width: 100%;
  max-height: 260px;
}
.qs-fig-strip.is-multi .qs-fig-img {
  max-height: 200px;
}
.qs-fig-foot {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  justify-content: center;
  gap: 6px;
  opacity: 0.28;
  transition: opacity var(--zf-duration-fast) var(--zf-ease-fast);
}
.qs-fig-card:hover .qs-fig-foot {
  opacity: 1;
}
.qs-fig-foot :deep(.el-button + .el-button) {
  margin-left: 0;
}
.qs-opts-section {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
}
.qs-opts-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.qs-opts-links {
  display: flex;
  align-items: center;
  gap: 10px;
}
.qs-layout-seg {
  display: inline-flex;
  padding: 2px;
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-hover);
  border: 1px solid var(--zf-border);
}
.qs-layout-btn {
  border: 0;
  background: transparent;
  color: var(--zf-text-secondary);
  font-size: var(--zf-text-xs);
  padding: 2px var(--zf-space-2);
  border-radius: var(--zf-radius-sm);
  cursor: pointer;
}
.qs-layout-btn.is-on {
  background: var(--zf-brand);
  color: var(--zf-text-inverse);
}
.qs-opts {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
}
.qs-opts.is-grid-2 {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}
.qs-opts.is-grid-4 {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: var(--zf-space-2);
}
.qs-opt-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
  padding: var(--zf-space-2) 10px;
  border: 1px solid transparent;
  border-radius: var(--zf-radius-lg);
  background: transparent;
  transition:
    border-color var(--zf-duration-fast) var(--zf-ease-fast),
    background-color var(--zf-duration-fast) var(--zf-ease-fast);
}
.qs-opt-card:hover {
  border-color: var(--zf-border);
  background: var(--zf-bg-subtle);
}
.qs-opt-card.is-picked {
  border-color: var(--zf-brand-border);
  background: var(--zf-brand-subtle);
}
.qs-opt-top {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  min-width: 0;
}
.qs-opt-top > :deep(.zf-minput) {
  flex: 1 1 auto;
  min-width: 0;
}
.qs-opt-top .qs-opt-del:first-of-type {
  margin-left: auto;
}
.qs-opt-pick {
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
.qs-opt-pick.is-picked {
  background: var(--zf-brand);
  border-color: var(--zf-brand);
  color: var(--zf-text-inverse);
}
.qs-opt-del {
  border: 0;
  background: transparent;
  color: var(--zf-text-tertiary);
  font-size: var(--zf-text-sm);
  line-height: 1;
  padding: var(--zf-space-1);
  cursor: pointer;
  opacity: 0;
}
.qs-opt-card:hover .qs-opt-del {
  opacity: 1;
}
.qs-opt-fig {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--zf-space-1);
}
.qs-opts:not(.is-grid-2):not(.is-grid-4) .qs-opt-fig {
  align-items: flex-start;
  padding-left: 34px;
}
.qs-opt-img {
  max-width: 100%;
  max-height: 128px;
  background: transparent;
}
.qs-opts.is-grid-2 .qs-opt-img {
  max-height: 88px;
}
.qs-opts.is-grid-4 .qs-opt-img {
  max-height: 72px;
}
.qs-opt-fig-acts {
  display: flex;
  gap: var(--zf-space-2);
  opacity: 0;
  transition: opacity var(--zf-duration-fast) var(--zf-ease-fast);
}
.qs-opt-card:hover .qs-opt-fig-acts {
  opacity: 1;
}
.qs-tf-row {
  display: flex;
  gap: var(--zf-space-3);
}
.qs-tf-btn {
  padding: 6px 18px;
  border-radius: var(--zf-radius-pill);
  border: 1px solid var(--zf-border-strong);
  background: var(--zf-bg-surface);
  color: var(--zf-text-secondary);
  font-size: var(--zf-text-sm);
  font-weight: var(--zf-weight-medium);
  cursor: pointer;
}
.qs-tf-btn.is-picked {
  border-color: var(--zf-brand);
  background: var(--zf-brand-subtle);
  color: var(--zf-brand);
  font-weight: var(--zf-weight-semibold);
}
.qs-exp-wrap {
  padding-top: var(--zf-space-1);
  border-top: 1px dashed var(--zf-border);
}
.qs-meta-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  padding-top: 6px;
}
.qs-tags,
.qs-create-opts {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}
.qs-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;
}
.qs-footer-btns {
  display: flex;
  gap: 10px;
}
</style>
