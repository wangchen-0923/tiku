<script setup lang="ts">
/**
 * 新建题目抽屉。
 *
 * ★★ 与「编辑」的关键区别，也是这个组件存在的理由：
 *
 *     新建时**题型可改**（编辑时不可改）
 *     新建时必须选**课程**（编辑时课程不变）
 *     新建时知识点要从**整棵树**里选（编辑时只能动已有那几个）
 *     新建默认落 `DRAFT`，且默认开**三层去重**
 *
 *   所以不是「编辑表单加一个 id 判断」能覆盖的 —— 硬合在一起
 *   会长出一个到处是 `if (isNew)` 的组件。
 *
 * ★★ `check_duplicate` 默认 **true**：后端命中重复时返回
 *   **业务分支**（HTTP 200 + 非 OK 码）而不是 4xx，所以要用
 *   `BusinessBranch` 接住，让老师决定「仍然新建」还是「算了」。
 */
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'

import { getCourseTree, flattenNodes, listCourses } from '@/api/knowledge'
import type { Course, TreeNode } from '@/api/knowledge'
import { BusinessBranch } from '@/api/http'
import { uploadFigure } from '@/api/media'
import * as F from '@/api/figure'
import FigureFamilyPicker from '@/components/figure/FigureFamilyPicker.vue'
import FigurePickerDialog from '@/components/figure/FigurePickerDialog.vue'
import FigureImage from '@/components/FigureImage.vue'
import * as Q from '@/api/questionbank'
import type { OptionInput } from '@/api/questionbank'
import MathInput from './MathInput.vue'
import MathToolbar from './MathToolbar.vue'
import SubQuestionEditor from './question/SubQuestionEditor.vue'
import { splitAccepted } from '@/utils/fillBlank'

const props = defineProps<{ modelValue: boolean }>()
const emit = defineEmits<{
  'update:modelValue': [v: boolean]
  created: [id: number]
}>()

function hasDraftContent(): boolean {
  return form.stem_text.trim().length > 0
}

async function requestClose(): Promise<void> {
  if (hasDraftContent()) {
    try {
      await ElMessageBox.confirm(
        '题干已经填写，关闭后会丢失。确定放弃？',
        '未保存的题目',
        { confirmButtonText: '放弃并关闭', cancelButtonText: '继续编辑' },
      )
    } catch {
      return
    }
  }
  visible.value = false
}

function beforeClose(done: () => void): void {
  void requestClose().then(() => {
    // requestClose 已通过 v-model 关闭时不再调用 done，避免重复触发
    if (visible.value) done()
  })
}

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

const courses = ref<Course[]>([])
const nodes = ref<TreeNode[]>([])
const saving = ref(false)
const error = ref('')

const form = reactive({
  course_id: undefined as number | undefined,
  task_id: undefined as number | undefined,
  question_type: 'SINGLE_CHOICE',
  stem_text: '',
  explanation: '',
  /**
   * 主观题的**参考答案**（`answer.text`）。
   *
   * ★★ 以前这里没有独立字段：那个「参考答案」输入框绑的是
   *   `form.explanation`，而下面的「解析」框绑的也是它 ——
   *   同一个 model 两个框，后填的那个覆盖前一个；
   *   同时 `buildAnswer()` 对主观题走的是选择题分支，落库的
   *   `answer` 是 `{value: []}`，`answer_text` 于是恒为空串。
   *   表现是「简答题建好了，详情页参考答案空白、导出试卷也没有答案」，
   *   而且全程不报错。
   */
  answer_text: '',
  difficulty: null as number | null,
  /** ★ `''` = 未标注（后端存 NULL），不是默认档 */
  cognitive_level: '',
  node_ids: [] as number[],
  check_duplicate: true,
  options: [] as Array<OptionInput & { is_correct: boolean; uid: number }>,
  tfAnswer: '' as '' | 'A' | 'B',
  blanks: [''],
  /** 整题的小问（仅分析/计算/识图题用；非空时父题答案不再手填） */
  sub_questions: [] as Q.SubQuestionInput[],
})

const isChoice = computed(
  () =>
    form.question_type === 'SINGLE_CHOICE' ||
    form.question_type === 'MULTIPLE_CHOICE',
)
const isTrueFalse = computed(() => form.question_type === 'TRUE_FALSE')
const isFillBlank = computed(() => form.question_type === 'FILL_BLANK')
const isMulti = computed(() => form.question_type === 'MULTIPLE_CHOICE')
const needsAnswerStruct = computed(
  () => isChoice.value || isTrueFalse.value || isFillBlank.value,
)
/**
 * 这道题能不能按「整题」（一题多问）录入。
 *
 * ★ 只放行分析/计算/识图三型（与后端 `SUB_QUESTION_HOST_TYPES` 一致）：
 *   论述题在卷面上没有「一题多问」的形态，允许它只会让切题层乱切。
 */
const canHostSubs = computed(() => Q.canHostSubQuestions(form.question_type))
/** 已经有小问 → 父题答案由小问派生，界面不再给「参考答案」输入框。 */
const hasSubs = computed(() => form.sub_questions.length > 0)
/** 题型按「能否自动批改」分行显示，判据用 `Q.isAutoGradable()`（唯一来源）。 */
const autoGradedTypes = computed(() =>
  Q.QUESTION_TYPE_OPTIONS.filter((t) => Q.isAutoGradable(t.value)),
)
const manualGradedTypes = computed(() =>
  Q.QUESTION_TYPE_OPTIONS.filter((t) => !Q.isAutoGradable(t.value)),
)

/**
 * 选项稳定标识。
 *
 * ★ 为 `uid` 而不是直接用 `label` 作 `v-for` 的 key 与缩略图索引：
 *   删掉中间一个选项后 label 会重排（删 B 后 C→B、D→C），
 *   用 label 当 key 会让 Vue **复用错位的 DOM**（输入框内容串行），
 *   缩略图也会显示到别的选项上。`uid` 一生不变，跟着选项走。
 */
let uidSeq = 0
function newOption(label: string): OptionInput & { is_correct: boolean; uid: number } {
  return { uid: ++uidSeq, label, content_text: '', image_asset_id: null, is_correct: false }
}

/** 题型 → 重置答案区（切换题型时不能让上一个题型的答案残留） */
function resetAnswerArea(): void {
  Object.keys(thumbs).forEach((k) => revokeThumb(Number(k)))
  form.options = []
  form.tfAnswer = ''
  form.blanks = ['']
  form.answer_text = ''
  if (isChoice.value) {
    form.options = 'ABCD'.split('').map((l) => newOption(l))
  } else if (isTrueFalse.value) {
    form.options = Q.TRUE_FALSE_OPTIONS.map((o) => ({
      ...newOption(o.label),
      content_text: o.content_text,
    }))
  } else if (isFillBlank.value) {
    // 数题面里的空位，自动给出对应数量的输入框
    form.blanks = new Array(Q.countBlanks(form.stem_text)).fill('')
  }
}

watch(() => form.question_type, (next) => {
  // ★ 只有切到「不能承载小问」的题型才丢掉小问。
  //   分析题 ↔ 计算题 之间互切时保留：两者的小问形状完全一样，
  //   切一下题型就清空 6 个小问等于白填。
  //   不丢的后果更糟：选择题带着小问提交，后端拒的理由是
  //   「SINGLE_CHOICE 不该带小问」，而界面上根本看不到那 3 个小问。
  if (!Q.canHostSubQuestions(next)) form.sub_questions = []
  resetAnswerArea()
})
watch(
  () => form.stem_text,
  (s) => {
    // 填空题：题面空位数变了，跟随调整输入框数量
    if (!isFillBlank.value) return
    const n = Q.countBlanks(s)
    if (n > form.blanks.length) {
      while (form.blanks.length < n) form.blanks.push('')
    }
  },
)

// ── 选项配图 ──────────────────────────────────────────
//
// ★ 一位一图：A~D 每个选项最多一张，挂载点是 `OPTION_A~D`。
//   后端 `question_image` 是**唯一事实源**，不写 `QuestionOption.image_asset`
//   （编辑题目会 delete 后重建选项、option.id 全变，外键绑定必丢）。
const thumbs = reactive<Record<number, string>>({})
const uploadingImage = reactive<Record<number, boolean>>({})
const fileInput = ref<HTMLInputElement | null>(null)
const pickingUid = ref(0)

function beginPick(uid: number): void {
  pickingUid.value = uid
  fileInput.value?.click()
}

function revokeThumb(uid: number): void {
  const url = thumbs[uid]
  if (url) {
    URL.revokeObjectURL(url)
    delete thumbs[uid]
  }
}

async function onFilePicked(e: Event): Promise<void> {
  const input = e.target as HTMLInputElement
  const file = input.files?.[0]
  const uid = pickingUid.value
  // ★ 必须清空：同一个文件连续选两次时，`change` 不会再次触发
  input.value = ''
  pickingUid.value = 0
  if (!file || !uid) return

  uploadingImage[uid] = true
  try {
    const asset = await uploadFigure(file)
    const opt = form.options.find((o) => o.uid === uid)
    if (opt) opt.image_asset_id = asset.id
    revokeThumb(uid)
    thumbs[uid] = URL.createObjectURL(file)
  } catch (err) {
    // 后端拒绝时的文案本身可读（如「文件内容与后缀 .png 不符」），
    // 这里不再包一层「上传失败：」—— 叠起来反而看不出真正原因
    ElMessage.error(err instanceof Error ? err.message : '图片上传失败')
  } finally {
    uploadingImage[uid] = false
  }
}

function clearOptionImage(uid: number): void {
  const opt = form.options.find((o) => o.uid === uid)
  if (opt) opt.image_asset_id = null
  revokeThumb(uid)
  pendingOptionSet.value = null
}

// ── 题干配图（挂在题干下方，与选项图共用同一套「一位一图」口径） ──
//
// ★ 新建接口不收配图：`CreateQuestionBody` 没有图字段，题干图只能在
//   创建成功后用 `attachFigure(..., attachPoint: 'STEM')` 补挂。
//   新挂的图是 PENDING（与导入题一致），入库后仍需在详情里确认。
const stemAssetId = ref<number | null>(null)
const stemThumb = ref('')
const stemUploading = ref(false)
const stemInput = ref<HTMLInputElement | null>(null)

function clearStemImage(): void {
  if (stemThumb.value) URL.revokeObjectURL(stemThumb.value)
  stemThumb.value = ''
  stemAssetId.value = null
}

async function onStemPicked(e: Event): Promise<void> {
  const input = e.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  stemUploading.value = true
  try {
    const asset = await uploadFigure(file)
    clearStemImage()
    stemAssetId.value = asset.id
    stemThumb.value = URL.createObjectURL(file)
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '图片上传失败')
  } finally {
    stemUploading.value = false
  }
}

onBeforeUnmount(() => {
  Object.keys(thumbs).forEach((k) => revokeThumb(Number(k)))
  if (stemThumb.value) URL.revokeObjectURL(stemThumb.value)
})

function reset(): void {
  form.course_id = courses.value[0]?.id
  form.task_id = undefined
  form.question_type = 'SINGLE_CHOICE'
  form.stem_text = ''
  form.explanation = ''
  form.answer_text = ''
  form.sub_questions = []
  form.difficulty = null
  form.cognitive_level = ''
  form.node_ids = []
  form.check_duplicate = true
  error.value = ''
  clearStemImage()
  pendingOptionSet.value = null
  resetAnswerArea()
}

async function ensureLoaded(): Promise<void> {
  if (courses.value.length) return
  try {
    // ★ `listCourses()` 返回的是**分页信封**（`{items,total,...}`），
    //   不是裸数组 —— 直接当数组用会拿到 `undefined` 而不报错。
    const paged = await listCourses()
    courses.value = paged.items ?? []
    if (!form.course_id) form.course_id = courses.value[0]?.id
    if (form.course_id) {
      const tree = await getCourseTree(form.course_id)
      nodes.value = flattenNodes(tree)
    }
  } catch {
    /* 下拉拿不到不阻塞表单，保存时后端会报缺失 */
  }
}

onMounted(ensureLoaded)
watch(
  () => props.modelValue,
  async (open) => {
    if (open) {
      await ensureLoaded()
      reset()
    }
  },
)

/** 课程变了要换知识点树 */
async function onCourseChange(id: number): Promise<void> {
  form.node_ids = []
  form.task_id = undefined
  try {
    const tree = await getCourseTree(id)
    nodes.value = flattenNodes(tree)
  } catch {
    nodes.value = []
  }
}

function toggleCorrect(label: string): void {
  const o = form.options.find((x) => x.label === label)
  if (!o) return
  if (isMulti.value) o.is_correct = !o.is_correct
  else form.options.forEach((x) => (x.is_correct = x.label === label))
}

function addOption(): void {
  form.options.push(newOption(String.fromCharCode(65 + form.options.length)))
}

/* ══════════════════════════════════════════════════════════════
   F3：从图族整族生成四个图片选项
   ══════════════════════════════════════════════════════════════

   ★★ 为什么走「填 `image_asset_id`」而不是「建完题再挂选项组」：
     后端 `create_question()` 已经把 `image_asset_id` 落成
     `QuestionImage(attach_point=OPTION_X)`，那是**唯一真源**（组卷门禁只查
     这张表）。再走一条「先建题、再补图」的路径，就有两处在写同一件事，
     而「只写了其中一处」的表现是「明明有图却说我没图」。

   ★ 排列由**后端**定（`buildOptionSet` 返回 A~D 与正解位置）：
     前端自己排会在「排列策略从 FIXED 改成 SHUFFLE」时与后端分叉，
     而分叉不报错 —— 只是每次出题的正确答案位置不一样。
   ══════════════════════════════════════════════════════════════ */

const familyPickOpen = ref(false)
const pendingOptionSet = ref<{
  familyId: number
  arrangement: 'FIXED' | 'SHUFFLE'
  slots: F.OptionSlot[]
} | null>(null)

const figPickOpen = ref(false)
const figPickTarget = ref<'STEM' | number>('STEM')

function openFigurePicker(target: 'STEM' | number): void {
  figPickTarget.value = target
  figPickOpen.value = true
}

function onFigurePicked(assets: F.FigureAsset[]): void {
  const picked = assets[0]
  if (!picked) return
  if (figPickTarget.value === 'STEM') {
    clearStemImage()
    stemAssetId.value = picked.asset_id
    return
  }
  const opt = form.options.find((o) => o.uid === figPickTarget.value)
  if (opt) {
    revokeThumb(opt.uid)
    opt.image_asset_id = picked.asset_id
    pendingOptionSet.value = null
  }
}

async function useFamily(payload: {
  familyId: number
  arrangement: 'FIXED' | 'SHUFFLE'
}): Promise<void> {
  try {
    const preview = await F.previewOptionSet({
      family_id: payload.familyId,
      arrangement: payload.arrangement,
    })

    // ★ 先把旧缩略图全部回收：旧图是本地 File 的 blob，留着就泄漏
    Object.keys(thumbs).forEach((k) => revokeThumb(Number(k)))

    form.options = preview.slots.map((s) => {
      const opt = newOption(s.label)
      opt.image_asset_id = s.asset_id
      opt.is_correct = s.is_correct
      return opt
    })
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

function removeOption(label: string): void {
  const gone = form.options.find((o) => o.label === label)
  if (gone) revokeThumb(gone.uid)
  form.options = form.options.filter((o) => o.label !== label)
  // ★ label 重排（删 B 后 C→B、D→C），但 `uid` 不变：
  //   缩略图与 `image_asset_id` 都挂在选项对象上，跟着对象走才是对的语义。
  form.options.forEach((o, i) => (o.label = String.fromCharCode(65 + i)))
}

function buildAnswer(): Record<string, unknown> {
  // ★ 判断题的 value 是**布尔值**（不是 "A"/"B"）
  if (isTrueFalse.value) return { value: Q.tfLabelToValue(form.tfAnswer) }
  if (isFillBlank.value) {
    // ★ 一个空可以有多条可接受答案，用 `/` 分隔（口径见 `utils/fillBlank`）。
    //   以前这里是 `[t.trim()]` —— 只存一条，老师在这一格写
    //   「定位/定位基准」会变成一条**含斜杠的**答案，学生写哪个都判错。
    return {
      blanks: form.blanks.map((t, i) => ({
        index: i + 1,
        accepted: splitAccepted(t),
      })),
    }
  }
  if (isChoice.value) {
    // ★ 单选与多选**共用 `value` 键**（多选是数组）
    const correct = form.options.filter((o) => o.is_correct).map((o) => o.label)
    return Q.choiceAnswer(correct, isMulti.value)
  }
  // ★★ 主观题（简答/分析/计算/作图/论述）：`{"text": …}`。
  //   以前这里落到最后一行走了**选择题分支**，`form.options` 是空的，
  //   于是主观题的 `answer` 被写成 `{value: []}` —— `answer_text_of()`
  //   对主观题只读 `text`，所以参考答案恒为空串，而且不报错。
  return { text: form.answer_text.trim() }
}

function validate(): string {
  if (!form.course_id) return '请选择课程'
  if (!form.stem_text.trim()) return '题干不能为空'
  if (isTrueFalse.value && !form.tfAnswer) return '请选择判断题的标准答案'
  if (isChoice.value) {
    // ★ 判据是「文字或图**至少有一个**」，不能只看文字：
    //   F3 题型（四个选项各是一张图）的 content_text 本来就必须留空，
    //   原来这条 `!content_text.trim()` 会把纯图选项直接拦在提交之前 ——
    //   界面上怎么传图都建不出题。
    if (form.options.some((o) => !o.content_text.trim() && !o.image_asset_id)) {
      return '每个选项要有文字或一张图'
    }
    if (!form.options.some((o) => o.is_correct)) return '请勾选正确答案'
  }
  if (isFillBlank.value && !form.blanks.some((b) => b.trim())) {
    return '至少填一个空的答案'
  }
  // ★ 整题：小问必须逐问填齐（缺哪一问要说清楚，不能只说「有小问没填完」）
  if (hasSubs.value) {
    const bad = subEditor.value?.issues?.() ?? []
    if (bad.length) return `小问没填完：${bad.join('；')}`
  } else if (canHostSubs.value && !form.answer_text.trim()) {
    // 没有小问的分析题仍然合法（单问），但必须有参考答案 ——
    // 留空的话学生端/阅卷页/导出全都看不到答案。
    return '请填参考答案，或改成按小问录入'
  }
  return ''
}

/**
 * 小问编辑器的句柄。
 *
 * ★ 通过它问「还缺什么」，而不是把校验规则在这里再抄一遍：
 *   小问的答案形状按题型有四种，「齐不齐」的判据只该有一份。
 */
const subEditor = ref<{ issues: () => string[] } | null>(null)

async function submit(forceNoDupCheck = false): Promise<void> {
  const bad = validate()
  if (bad) {
    error.value = bad
    ElMessage.warning(bad)
    return
  }
  const body: Q.CreateQuestionBody = {
    course_id: form.course_id as number,
    question_type: form.question_type,
    stem_text: form.stem_text.trim(),
    explanation: form.explanation,
    difficulty: form.difficulty,
    cognitive_level: form.cognitive_level || null,
    task_id: form.task_id ?? null,
    node_ids: form.node_ids,
    source_type: 'MANUAL',
    check_duplicate: forceNoDupCheck ? false : form.check_duplicate,
  }
  if (hasSubs.value) {
    // ★★ 整题：**只传小问，不传 answer**。父题答案由后端从各小问派生；
    //   两样都传且不一致会被后端拒（不许两处答案分叉）。
    body.sub_questions = form.sub_questions.map((s) => ({
      no: s.no,
      qtype: s.qtype,
      stem_text: s.stem_text.trim(),
      score: s.score,
      options: s.options ?? [],
      answer: s.answer ?? {},
    }))
  } else {
    body.answer = buildAnswer()
  }
  if (isChoice.value) {
    // ★ `image_asset_id` 必须显式带上：后端 `create_question()` 靠它
    //   把选项图落成 `QuestionImage(attach_point=OPTION_X)`。
    //   这里漏掉这个键，就等于「图上去了、也没进库」—— 而且接口返 200。
    body.options = form.options.map((o) => ({
      label: o.label,
      content_text: o.content_text,
      image_asset_id: o.image_asset_id ?? null,
      is_correct: o.is_correct,
    }))
  } else if (isTrueFalse.value) {
    body.options = Q.TRUE_FALSE_OPTIONS
  }

  saving.value = true
  error.value = ''
  try {
    const d = await Q.createQuestion(body)
    if (pendingOptionSet.value) {
      try {
        await F.buildOptionSet({
          family_id: pendingOptionSet.value.familyId,
          question_id: d.id,
          arrangement: pendingOptionSet.value.arrangement,
          slots: pendingOptionSet.value.slots,
        })
      } catch {
        /* 选项图已随 QuestionOption.image_asset_id 落为 QuestionImage，绑定记录失败不阻断建题 */
      }
    }
    // ★ 题干图在创建后补挂：失败必须**单独说出来**，
    //   不能让它混进「已创建」的成功提示里（老师会以为图也进去了）。
    if (stemAssetId.value) {
      try {
        await Q.attachFigure(d.id, {
          assetId: stemAssetId.value,
          attachPoint: 'STEM',
        })
      } catch (err) {
        ElMessage.warning({
          message: `题已创建（草稿）#${d.id}，但题干配图没挂上：${
            err instanceof Error ? err.message : '未知原因'
          }`,
          duration: 8000,
        })
      }
    }
    // ★ 干扰项质量提示（D5）：**不阻断**，只用一条消息告诉老师「有可改进处」。
    //   逐条弹会挡住界面，逐条读又是长篇 —— 详情里能看到具体是哪几条。
    if (d.quality_warnings?.length) {
      ElMessage.warning(
        `已创建（草稿）#${d.id}，但这题有 ${d.quality_warnings.length} 处干扰项提示，详情里可查看`,
      )
    } else {
      ElMessage.success(`已创建（草稿）#${d.id}`)
    }
    visible.value = false
    emit('created', d.id)
  } catch (e) {
    // ★★ 命中重复是**业务分支**（HTTP 200 + 非 OK 码），不是 4xx。
    //   所以要用 Branch 接住，并让老师决定「仍然新建」。
    if (e instanceof BusinessBranch) {
      saving.value = false
      const hits = (e.data as { similar?: unknown[] } | undefined)?.similar
      const extra = Array.isArray(hits) && hits.length
        ? `\n系统找到 ${hits.length} 道相似题。`
        : ''
      try {
        await ElMessageBox.confirm(
          `疑似重复：${e.message}${extra}\n\n仍然新建吗？`,
          '三层去重提示',
          { confirmButtonText: '仍然新建', cancelButtonText: '算了' },
        )
      } catch {
        return
      }
      await submit(true)
      return
    }
    error.value = e instanceof Error ? e.message : '创建失败'
    ElMessage.error(error.value)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <el-drawer
    v-model="visible"
    :size="720"
    title="新建题目"
    destroy-on-close
    :before-close="beforeClose"
  >
    <div class="qc">
      <el-alert
        v-if="error"
        type="error"
        :closable="false"
        show-icon
        :title="error"
        style="margin-bottom: 12px"
      />

      <!-- ★ 公式工具条只放这一条，作用于「光标所在的输入框」 -->
      <div class="qc__toolbar">
        <MathToolbar />
      </div>

      <!-- ★★ 2026-11-07：只有表单这一段滚动，工具条与「创建/取消」是
           抽屉里的**固定区**。原来两块都用 `position:sticky` 贴在滚动容器
           上下两端（工具条 113px + 按钮 47px 永久占住可视区），内容从它们
           下面穿过 —— 老师说「浮在页面上方、滚动时遮挡」就是它。
           sticky 只保证「看得见」，不保证「不压住内容」。 -->
      <div class="qc__body">
        <el-form label-width="88px" label-position="left">
        <el-form-item label="课程" required>
          <el-select
            v-model="form.course_id"
            placeholder="选择课程"
            style="width: 240px"
            @change="onCourseChange"
          >
            <el-option
              v-for="c in courses"
              :key="c.id"
              :label="c.name"
              :value="c.id"
            />
          </el-select>
        </el-form-item>

        <el-form-item label="题型" required>
          <!-- ★ 句型说明改成**布局分组**：8 个题型里只有 4 个能自动批改，
               原来靠一句「★ 只有…能自动批改」解释，等于让老师自己比对。
               现在分两行、各带 4 字标注，扫一眼就知道选哪行。 -->
          <el-radio-group v-model="form.question_type">
            <div class="qc__types">
              <div class="qc__typerow">
                <el-radio
                  v-for="t in autoGradedTypes"
                  :key="t.value"
                  :value="t.value"
                >
                  {{ t.label }}
                </el-radio>
                <span class="qc__typemark">自动批改</span>
              </div>
              <div class="qc__typerow">
                <el-radio
                  v-for="t in manualGradedTypes"
                  :key="t.value"
                  :value="t.value"
                >
                  {{ t.label }}
                </el-radio>
                <span class="qc__typemark">人工判分</span>
              </div>
            </div>
          </el-radio-group>
        </el-form-item>

        <el-form-item label="题干" required>
          <!-- ★ 公式用 `$…$` 定界，直接写在题干里；支持选中后包成公式 -->
          <MathInput
            v-model="form.stem_text"
            label="题干"
            :rows="5"
            placeholder="题干。公式用 $…$ 包起来（如 $\frac{1}{2}$）；填空题的空位用 8 个下划线 ________ 标记"
          />
        </el-form-item>

        <!-- ★ 题干配图紧跟在题干文本框下方：录入顺序就是「先写题、紧接配图」。
             新建接口不收图，这里只是先把 asset 传好，创建成功后补挂 STEM。 -->
        <el-form-item label="题干配图">
          <div class="qc__stemfig">
            <template v-if="stemThumb || stemAssetId">
              <img
                v-if="stemThumb"
                :src="stemThumb"
                alt="题干配图"
                class="qc__stemimg"
              />
              <div v-else-if="stemAssetId" class="qc__stemfigbox">
                <FigureImage
                  :asset-id="stemAssetId"
                  alt="题干配图"
                  fit="contain"
                />
              </div>
              <div class="qc__stemfigacts">
                <el-button size="small" :loading="stemUploading" @click="stemInput?.click()">
                  换图
                </el-button>
                <el-button size="small" @click="openFigurePicker('STEM')">
                  从图库选
                </el-button>
                <el-button size="small" text @click="clearStemImage">移除</el-button>
              </div>
            </template>
            <div v-else class="qc__stemfigacts">
              <el-button
                size="small"
                :loading="stemUploading"
                @click="stemInput?.click()"
              >
                ＋ 上传图片
              </el-button>
              <el-button size="small" @click="openFigurePicker('STEM')">
                从图库选
              </el-button>
            </div>
          </div>
          <input
            ref="stemInput"
            type="file"
            accept="image/png,image/jpeg,image/webp,image/gif,image/bmp"
            class="qc__fileinput"
            @change="onStemPicked"
          />
        </el-form-item>

        <!-- ── 整题：小问（仅分析/计算/识图） ──
             ★ 紧跟在题干之后：老师是「先写材料，再拆小问」。
               放到后面会让人先看到「参考答案」再回头拆题，
               而拆开之后那块又变成一句说明，等于白看一眼。 -->
        <el-form-item v-if="canHostSubs" label="小问">
          <SubQuestionEditor
            ref="subEditor"
            v-model="form.sub_questions"
            class="qc__subs"
          />
        </el-form-item>

        <!-- 选择题：选项卡片（双列）—— 有图的选项需要大图，行式编辑器挤不下 -->
        <el-form-item v-if="isChoice" label="选项">
          <div class="qc__optwrap">
            <div class="qc__opthead">
              <el-button size="small" @click="familyPickOpen = true">
                从图族生成
              </el-button>
            </div>
            <div class="qc__optgrid">
              <div
                v-for="o in form.options"
                :key="o.uid"
                class="optcard"
                :class="{ 'is-correct': o.is_correct }"
              >
                <div class="optcard__top">
                  <el-checkbox
                    :model-value="o.is_correct"
                    @change="toggleCorrect(o.label)"
                  >
                    {{ o.label }}
                  </el-checkbox>
                  <span v-if="o.is_correct" class="optcard__mark">正确</span>
                  <div class="sp"></div>
                  <el-button
                    v-if="form.options.length > 2"
                    size="small"
                    text
                    type="danger"
                    @click="removeOption(o.label)"
                  >
                    删
                  </el-button>
                </div>
                <MathInput
                  v-model="o.content_text"
                  :label="`选项 ${o.label}`"
                  compact
                  :rows="1"
                  placeholder="选项内容（纯图选项可留空）"
                />
                <div class="optcard__fig">
                  <template v-if="thumbs[o.uid] || o.image_asset_id">
                    <img
                      v-if="thumbs[o.uid]"
                      :src="thumbs[o.uid]"
                      :alt="`选项 ${o.label} 的图`"
                      class="optcard__img"
                    />
                    <FigureImage
                      v-else-if="o.image_asset_id"
                      :asset-id="o.image_asset_id"
                      :alt="`选项 ${o.label} 的图`"
                      class="optcard__figimg"
                    />
                    <div class="optcard__figacts">
                      <el-button
                        text
                        size="small"
                        :loading="uploadingImage[o.uid]"
                        @click="beginPick(o.uid)"
                      >
                        换图
                      </el-button>
                      <el-button text size="small" @click="openFigurePicker(o.uid)">
                        图库
                      </el-button>
                      <el-button text size="small" @click="clearOptionImage(o.uid)">
                        移除
                      </el-button>
                    </div>
                  </template>
                  <div v-else class="optcard__slotwrap">
                    <button
                      type="button"
                      class="optcard__slot"
                      :disabled="uploadingImage[o.uid]"
                      @click="beginPick(o.uid)"
                    >
                      {{ uploadingImage[o.uid] ? '上传中…' : '＋ 配图' }}
                    </button>
                    <el-button text size="small" @click="openFigurePicker(o.uid)">
                      从图库选
                    </el-button>
                  </div>
                </div>
              </div>
            </div>
            <el-button
              v-if="form.options.length < 6"
              size="small"
              @click="addOption"
            >
              ＋ 添加选项
            </el-button>
          </div>
        </el-form-item>

        <!-- 判断题：A/B 固定，只读展示（答案由下面的「标准答案」决定） -->
        <el-form-item v-else-if="isTrueFalse" label="选项">
          <div class="qc__rows">
            <div v-for="o in form.options" :key="o.uid" class="qc__row">
              <span class="qc__tflabel">{{ o.label }}</span>
              <span>{{ o.content_text }}</span>
            </div>
          </div>
        </el-form-item>

        <input
          ref="fileInput"
          type="file"
          accept="image/png,image/jpeg,image/webp,image/gif,image/bmp"
          class="qc__fileinput"
          @change="onFilePicked"
        />

        <!-- ── 参考答案（主观题；整题时由小问派生，不给输入框） ── -->
        <el-form-item
          v-if="!needsAnswerStruct && !hasSubs"
          label="参考答案"
        >
          <MathInput
            v-model="form.answer_text"
            label="参考答案"
            :rows="3"
            :placeholder="canHostSubs
              ? '单问答案。若要一题多问，请在上面「小问」里拆（拆开后这里会隐藏）'
              : '主观题（简答/计算/作图/论述）不自动批改，此内容供教师线下对照'"
          />
        </el-form-item>
        <el-form-item v-else-if="hasSubs" label="参考答案">
          <span class="zf-dim qc__subsnote">
            由 {{ form.sub_questions.length }} 个小问的答案派生（保存后在详情页按
            (1)(2)… 分行显示），这里不用再填。
          </span>
        </el-form-item>

        <el-form-item v-if="isTrueFalse" label="标准答案" required>
          <el-radio-group
            :model-value="form.tfAnswer"
            @update:model-value="(v: string | number | boolean | undefined) => {
              form.tfAnswer = String(v) as 'A' | 'B'
              form.options.forEach((o) => (o.is_correct = o.label === String(v)))
            }"
          >
            <el-radio value="A">正确（A）</el-radio>
            <el-radio value="B">错误（B）</el-radio>
          </el-radio-group>
        </el-form-item>

        <el-form-item v-if="isFillBlank" label="标准答案" required>
          <div class="qc__rows">
            <div v-for="(_, i) in form.blanks" :key="i" class="qc__row">
              <span class="zf-dim" style="width: 54px">第 {{ i + 1 }} 空</span>
              <!-- ★ 这里**故意**不做公式输入：填空答案要跟学生手打的字符串
                   比对，写 `$30^\circ$` 会让学生打「30°」永远判错。
                   需要带公式的答案请放题干或解析里。 -->
              <!-- ★ 一个空可以有**多个可接受答案**，用 `/` 分隔：
                   「定位/定位基准」表示学生写任一个都算对。
                   学生写「定位基准」被判错，绝大多数是这里只填了「定位」。 -->
              <el-input
                v-model="form.blanks[i]"
                size="small"
                placeholder="该空的答案；多个可接受写法用 / 分隔（如 定位/定位基准）"
                style="flex: 1"
              />
            </div>
          </div>
        </el-form-item>

        <el-form-item label="解析">
          <MathInput v-model="form.explanation" label="解析" :rows="3" />
        </el-form-item>

        <el-form-item label="难度">
          <div class="qc__inline">
            <!-- ★ 人工难度是 IntegerField，只能整数 1–5（0.5 会被静默取整） -->
            <el-select
              v-model="form.difficulty"
              clearable
              placeholder="未标注"
              style="width: 128px"
            >
              <el-option
                v-for="c in Q.DIFFICULTY_CHOICES"
                :key="c.value"
                :label="c.label"
                :value="c.value"
              />
            </el-select>
            <!-- ★ 认知层级与难度是两个维度，但都是「录题时顺手标一下」的
                   同一批动作，所以放在同一行；不另起一行解释区别。 -->
            <el-select
              v-model="form.cognitive_level"
              placeholder="认知层级"
              style="width: 136px"
            >
              <el-option
                v-for="c in Q.COGNITIVE_LEVEL_OPTIONS"
                :key="c.value"
                :label="c.label"
                :value="c.value"
              />
            </el-select>
          </div>
        </el-form-item>

        <el-form-item label="知识点">
          <el-select
            v-model="form.node_ids"
            multiple
            filterable
            placeholder="选择知识点"
            style="width: 100%"
          >
            <el-option
              v-for="n in nodes"
              :key="n.id"
              :label="`${n.code ?? ''} ${n.name}`"
              :value="n.id"
            />
          </el-select>
        </el-form-item>

        <el-form-item label="去重检查">
          <el-switch v-model="form.check_duplicate" />
          <span class="zf-dim qc__hint" style="margin-left: 8px">
            命中相似题会先问一次
          </span>
        </el-form-item>
        </el-form>
      </div>

      <div class="qc__actions">
        <el-button @click="requestClose">取消</el-button>
        <el-button type="primary" :loading="saving" @click="submit()">
          创建（草稿）
        </el-button>
      </div>
    </div>

    <FigureFamilyPicker
      v-model="familyPickOpen"
      :course-id="form.course_id"
      @picked="useFamily"
    />

    <FigurePickerDialog
      v-model="figPickOpen"
      :course-id="form.course_id"
      mode="single"
      @picked="onFigurePicked"
    />
  </el-drawer>
</template>

<style scoped>
.qc {
  /* 三段式：工具条 / 表单 / 操作区。高度吃满 el-drawer__body 的内容盒，
     这样外层 body 不会再产生第二条滚动条。 */
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  overflow: hidden;
}
/* ★ 不再 sticky：作为 flex 固定项，始终在抽屉内部顶端，不参与滚动。
   原来的 `position:sticky; top:0; z-index:3` 会让它盖住滚上来的表单，
   而且下拉框、公式预览这类浮层会和它抢层。 */
.qc__toolbar {
  flex: none;
  padding-bottom: 10px;
  margin-bottom: 10px;
  background: var(--zf-bg-surface);
  border-bottom: 1px solid var(--zf-border-subtle);
}
/* 唯一滚动区。`min-height:0` 必须写：flex 子项默认 min-height:auto，
   内容一多就会把整个 .qc 撑高，外层又变回「整页滚」。 */
.qc__body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding-right: 4px;
}
.qc__hint {
  font-size: var(--zf-text-xs);
  line-height: var(--zf-leading-loose);
}
.qc__rows {
  width: 100%;
}
/* 同一行并排两个下拉（难度 / 认知层级） */
.qc__inline {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
}
.qc__row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
  flex-wrap: wrap;
}
/* 选项卡片：双列，有图的选项占满卡宽（行式编辑器挤不下大图） */
.sp {
  flex: 1;
}
.qc__optwrap {
  width: 100%;
}
.qc__optgrid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
  margin-bottom: 8px;
}
.optcard {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px 10px;
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-md, 10px);
  background: var(--zf-bg-surface, #fff);
}
.optcard.is-correct {
  border-color: var(--zf-brand);
  background: var(--zf-brand-subtle);
}
.optcard__top {
  display: flex;
  align-items: center;
  gap: 6px;
}
.optcard__mark {
  font-size: 11px;
  color: var(--zf-brand);
}
.optcard__slotwrap {
  display: flex;
  flex-direction: column;
  gap: 4px;
  align-items: stretch;
}
.optcard__slot {
  width: 100%;
  height: 96px;
  border: 1px dashed var(--zf-border);
  border-radius: var(--zf-radius-sm);
  background: var(--zf-bg-subtle);
  color: var(--zf-text-tertiary);
  font-size: var(--zf-text-xs);
  cursor: pointer;
}
.optcard__slot:hover {
  border-color: var(--zf-brand);
  color: var(--zf-brand);
}
.optcard__img {
  width: 100%;
  height: 120px;
  object-fit: contain;
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-sm);
  background: var(--zf-bg-subtle);
}
/* FigureImage 自带 width:100% + aspect-ratio，这里压成固定高度 */
.optcard__fig :deep(.fig.fig) {
  width: 100%;
  height: 120px;
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-sm);
}
.optcard__figacts {
  display: flex;
  justify-content: flex-end;
  gap: 4px;
  margin-top: 2px;
}
/* 题干配图：题干文本框正下方，单张预览 */
.qc__stemfig {
  display: flex;
  align-items: flex-end;
  gap: 8px;
  flex-wrap: wrap;
  width: 100%;
}
.qc__stemimg {
  max-width: 100%;
  max-height: 140px;
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-sm);
}
.qc__stemfigbox {
  width: 180px;
  height: 120px;
  overflow: hidden;
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-sm);
}
.qc__stemfigbox :deep(.fig) {
  height: 100%;
  aspect-ratio: auto;
}
.qc__stemfigacts {
  display: flex;
  gap: 4px;
}
/* 判断题固定 A/B 的只读展示 */
.qc__tflabel {
  width: 20px;
  font-weight: var(--zf-weight-semibold);
}
/* 「从图族生成」那一行 */
.qc__opthead {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
}
.qc__opthint {
  font-size: var(--zf-text-xs);
}
/* 隐藏的原生文件选择器：由「配图 / 换图」按钮代理点击 */
.qc__fileinput {
  display: none;
}
/* 题型两行分组：行尾 4 字标注该行是否自动批改 */
.qc__types {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.qc__typerow {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
}
.qc__typemark {
  margin-left: 10px;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}
.qc__actions {
  position: sticky;
  bottom: 0;
  z-index: 2;
  flex: none;
  display: flex;
  justify-content: flex-end;
  gap: var(--zf-space-2);
  padding: var(--zf-space-3) 0 var(--zf-space-2);
  border-top: 1px solid var(--zf-border-subtle);
  background: var(--zf-bg-surface);
}
/* 小问编辑区：占满表单项宽度（`el-form-item__content` 默认 flex:1） */
.qc__subs {
  width: 100%;
}
.qc__subsnote {
  font-size: var(--zf-text-xs);
  line-height: 1.6;
}
</style>
