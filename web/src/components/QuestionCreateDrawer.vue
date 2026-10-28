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
import FigureImage from '@/components/FigureImage.vue'
import * as Q from '@/api/questionbank'
import type { OptionInput } from '@/api/questionbank'
import MathInput from './MathInput.vue'
import MathToolbar from './MathToolbar.vue'

const props = defineProps<{ modelValue: boolean }>()
const emit = defineEmits<{
  'update:modelValue': [v: boolean]
  created: [id: number]
}>()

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
  difficulty: null as number | null,
  /** ★ `''` = 未标注（后端存 NULL），不是默认档 */
  cognitive_level: '',
  node_ids: [] as number[],
  check_duplicate: true,
  options: [] as Array<OptionInput & { is_correct: boolean; uid: number }>,
  tfAnswer: '' as '' | 'A' | 'B',
  blanks: [''],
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

watch(() => form.question_type, () => resetAnswerArea())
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
}

onBeforeUnmount(() => {
  Object.keys(thumbs).forEach((k) => revokeThumb(Number(k)))
})

function reset(): void {
  form.course_id = courses.value[0]?.id
  form.task_id = undefined
  form.question_type = 'SINGLE_CHOICE'
  form.stem_text = ''
  form.explanation = ''
  form.difficulty = null
  form.cognitive_level = ''
  form.node_ids = []
  form.check_duplicate = true
  error.value = ''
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

async function useFamily(familyId: number): Promise<void> {
  try {
    const [detail, set] = await Promise.all([
      F.getFamily(familyId),
      F.buildOptionSet({ family_id: familyId, arrangement: 'FIXED' }),
    ])
    const byId = new Map(detail.members.map((m) => [m.id, m]))
    const correctId = detail.members.find((m) => m.family_role === 'CORRECT')?.id ?? null

    // ★ 先把旧缩略图全部回收：旧图是本地 File 的 blob，留着就泄漏
    Object.keys(thumbs).forEach((k) => revokeThumb(Number(k)))

    form.options = set.slots.map((s) => {
      const m = byId.get(s.figure_id)
      const opt = newOption(s.label)
      opt.image_asset_id = m?.asset_id ?? null
      opt.is_correct = s.figure_id === correctId
      return opt
    })
    ElMessage.success(`已按「${detail.name}」生成 4 个图片选项`)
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
    return {
      blanks: form.blanks.map((t, i) => ({
        index: i + 1,
        accepted: [t.trim()].filter(Boolean),
      })),
    }
  }
  // ★ 单选与多选**共用 `value` 键**（多选是数组）
  const correct = form.options.filter((o) => o.is_correct).map((o) => o.label)
  return Q.choiceAnswer(correct, isMulti.value)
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
  return ''
}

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
    answer: buildAnswer(),
    explanation: form.explanation,
    difficulty: form.difficulty,
    cognitive_level: form.cognitive_level || null,
    task_id: form.task_id ?? null,
    node_ids: form.node_ids,
    source_type: 'MANUAL',
    check_duplicate: forceNoDupCheck ? false : form.check_duplicate,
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
  <el-drawer v-model="visible" :size="720" title="新建题目" destroy-on-close>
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

        <!-- 选择题 / 判断题的选项 -->
        <el-form-item v-if="isChoice || isTrueFalse" label="选项">
          <div class="qc__rows">
            <!-- ★ 「四个选项都是图」时整族选入：逐张配图是 4 次上传 + 4 次打标，
                 而族里已经把这 4 张凑好、连正确那张都标过了。 -->
            <div v-if="isChoice" class="qc__opthead">
              <el-button size="small" @click="familyPickOpen = true">
                从图族生成
              </el-button>
              <span class="zf-dim qc__opthint">
                四个选项都是图时用这个：直接取「1 正 3 错」的整族
              </span>
            </div>
            <div v-for="o in form.options" :key="o.uid" class="qc__row">
              <el-checkbox
                :model-value="o.is_correct"
                @change="toggleCorrect(o.label)"
              >
                {{ o.label }}
              </el-checkbox>
              <MathInput
                v-model="o.content_text"
                :label="`选项 ${o.label}`"
                compact
                :rows="1"
                :disabled="isTrueFalse"
                placeholder="选项内容"
                style="flex: 1"
              />
              <el-button
                v-if="isChoice"
                size="small"
                text
                :loading="uploadingImage[o.uid]"
                @click="beginPick(o.uid)"
              >
                {{ o.image_asset_id ? '换图' : '配图' }}
              </el-button>
              <el-button
                v-if="isChoice"
                size="small"
                text
                type="danger"
                :disabled="form.options.length <= 2"
                @click="removeOption(o.label)"
              >
                删
              </el-button>

              <!-- 选项图：一位一图，缩略图本身就是「这张图属于这个选项」的说明。
                   ★ 两种来源都要显示：本地上传（`thumbs`，还没提交的文件）
                     与图库选入（只有 `image_asset_id`）。只看 `thumbs` 的话，
                     从图族生成完 4 个选项后老师看不到任何图，会以为没生效。 -->
              <div v-if="thumbs[o.uid] || o.image_asset_id" class="qc__thumb">
                <img
                  v-if="thumbs[o.uid]"
                  :src="thumbs[o.uid]"
                  :alt="`选项 ${o.label} 的图`"
                />
                <FigureImage
                  v-else-if="o.image_asset_id"
                  :asset-id="o.image_asset_id"
                  :alt="`选项 ${o.label} 的图`"
                />
                <el-button text size="small" @click="clearOptionImage(o.uid)">
                  移除
                </el-button>
              </div>
            </div>
            <el-button v-if="isChoice" size="small" @click="addOption">
              加一个选项
            </el-button>
          </div>
        </el-form-item>

        <input
          ref="fileInput"
          type="file"
          accept="image/png,image/jpeg,image/webp,image/gif,image/bmp"
          class="qc__fileinput"
          @change="onFilePicked"
        />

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
              <el-input
                v-model="form.blanks[i]"
                size="small"
                placeholder="该空的正确答案（纯文本，不要写公式）"
                style="flex: 1"
              />
            </div>
          </div>
        </el-form-item>

        <el-form-item v-if="!needsAnswerStruct" label="参考答案">
          <MathInput
            v-model="form.explanation"
            label="参考答案"
            :rows="3"
            placeholder="主观题（简答/计算/作图/论述）不自动批改，此内容供教师线下对照"
          />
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

      <div class="qc__actions">
        <el-button type="primary" :loading="saving" @click="submit()">
          创建（草稿）
        </el-button>
        <el-button @click="visible = false">取消</el-button>
      </div>
    </div>

    <FigureFamilyPicker
      v-model="familyPickOpen"
      :course-id="form.course_id"
      @picked="useFamily"
    />
  </el-drawer>
</template>

<style scoped>
.qc {
  padding-bottom: 24px;
}
/* ★ 工具条吸顶：题干在抽屉顶部，选项/解析要往下滚，
   不吸顶的话老师写到解析时得滚回去才能插公式 */
.qc__toolbar {
  position: sticky;
  top: 0;
  z-index: 3;
  padding-bottom: 10px;
  margin-bottom: 10px;
  background: var(--zf-bg-surface);
  border-bottom: 1px solid var(--zf-border-subtle);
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
/* 选项图：缩略图占满整行、贴在选项下方，一眼看出图属于哪个选项 */
.qc__thumb {
  flex-basis: 100%;
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 2px 0 4px 28px;
}
.qc__thumb img {
  height: 48px;
  width: auto;
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-sm, 4px);
}
/* 图库选入的图走 `FigureImage`（由 `asset_id` 拉 blob），
   它自带 `width:100%` + `aspect-ratio`；这里压成 48px 高的缩略图。
   ★ `width:auto` 必须写：不写就按 100% 撑满整行。
   ★ 选择器写成 `.fig.fig` 是**刻意的**：`FigureImage` 内部的 `.fig` 带
     `data-v` 属性，特异性与 `.qc__thumb .fig` 相同，谁胜出取决于样式注入
     顺序（不确定）。加倍类名把特异性抬到 0,3,0 以上，才能真正覆盖。 */
.qc__thumb :deep(.fig.fig) {
  flex: none;
  width: auto;
  height: 48px;
  border: 1px solid var(--zf-border-subtle);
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
  display: flex;
  gap: 8px;
  padding-top: 14px;
  border-top: 1px solid var(--zf-border-subtle);
  position: sticky;
  bottom: 0;
  background: var(--zf-bg-surface);
}
</style>
