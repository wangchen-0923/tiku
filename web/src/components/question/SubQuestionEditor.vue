<script setup lang="ts">
/**
 * 整题的小问编辑区（新建题目 / 编辑题目用）。
 *
 * ★★ 为什么要有这个组件：一道分析题 = 1 条题干 + N 个小问，
 *   而小问**各自有题型**（同一道分析题里判断题、计算题混排是常态）。
 *   把 N 个答案塞进一个「答案」输入框，判分、学情、阅卷全都拿不到明细。
 *
 * ★ 与 `components/ingest/SubQuestionList.vue` 的分工：那个绑在
 *   `IngestItem` 上（要读 `item.figures` 做配图挂点），这里是**纯受控**的
 *   `v-model` 数组，题还没落库、没有 id，也没有配图。
 *
 * ★★ 序号 `no` 在这里**重排**（删掉一问就重排成 1..N）：
 *   后端要求连续，跳号直接 400；而这是「本地就能算对」的事，
 *   留给后端报错只会在老师点了保存之后才告诉他。
 *   注意与导入侧（`ingest/SubQuestionList`）不同 —— 那边序号由后端重排。
 *
 * ★ 答案形状（与后端 `_validate_sub_answer` 同口径）：
 *   · 选择：`{value: 'A' | ['A','C']}`
 *   · 判断：`{value: true}`（布尔，不是字符串）
 *   · 填空：`{blanks: [{accepted: [...]}]}`，界面上用 `|` 分空、`/` 分同义
 *   · 简答/计算/分析：`{text: '...'}`
 *   · 作图：可空（答案是图，图在配图里挂 `SUB_n`）
 */
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

import * as Q from '@/api/questionbank'
import type { SubQuestionInput } from '@/api/questionbank'
import MathInput from '@/components/MathInput.vue'
import { joinBlanks, splitAccepted, splitBlanks } from '@/utils/fillBlank'

const props = defineProps<{
  modelValue: SubQuestionInput[]
  /** 整题总分（后端要求各问之和等于它，这里只做提示） */
  totalScore?: number | null
  disabled?: boolean
}>()

const emit = defineEmits<{
  'update:modelValue': [v: SubQuestionInput[]]
}>()

/** ★ 折叠面板的展开项：默认展开**最新加的那一问**（老师刚点的就是这个） */
const active = ref<string[]>([])

const subs = computed(() => props.modelValue ?? [])

const CHOICE = new Set(['SINGLE_CHOICE', 'MULTIPLE_CHOICE'])

const sumScore = computed(() =>
  subs.value.reduce((s, x) => s + (Number(x.score) || 0), 0),
)

/** 各问之和与整题总分的差（`null` = 没填整题总分，不提示） */
const scoreGap = computed(() => {
  const t = props.totalScore
  if (t == null || !Number.isFinite(Number(t))) return null
  return Math.round((Number(t) - sumScore.value) * 100) / 100
})

function typeLabel(v: string): string {
  return Q.SUB_QUESTION_TYPES.find((t) => t.value === v)?.label ?? v
}

function isChoice(s: SubQuestionInput): boolean {
  return CHOICE.has(s.qtype)
}

// ══════════════════════════════════════════════════
//  增删
// ══════════════════════════════════════════════════

/** 新建一问的默认形状（题型给「判断」，答案给空壳，避免校验时 undefined）。 */
function newSub(no: number): SubQuestionInput {
  return {
    no,
    qtype: 'TRUE_FALSE',
    stem_text: '',
    score: 2,
    options: [
      { label: 'A', content_text: '正确' },
      { label: 'B', content_text: '错误' },
    ],
    answer: { value: true },
  }
}

function renumber(list: SubQuestionInput[]): SubQuestionInput[] {
  return list.map((s, i) => ({ ...s, no: i + 1 }))
}

function addSub(): void {
  if (subs.value.length >= Q.SUB_QUESTION_MAX) {
    ElMessage.warning(
      `最多 ${Q.SUB_QUESTION_MAX} 个小问（配图挂点只有 SUB_1…SUB_${Q.SUB_QUESTION_MAX}）`)
    return
  }
  const next = renumber([...subs.value, newSub(subs.value.length + 1)])
  emit('update:modelValue', next)
  // ★ 累加展开新问，**不收起已展开的问**：连填 3 问时，如果每加一问
  //   就把上一问收起来，刚填好的那问会突然从视野里消失 —— 看起来像白填了，
  //   老师还得再点开确认一遍。真嫌长他自己收就是了。
  active.value = [...new Set([...active.value, String(next[next.length - 1].no)])]
}

function removeSub(no: number): void {
  // ★ 重排：序号是配图挂点（`SUB_n`），留着空号会让第 3 问的图挂到第 2 问上
  const next = renumber(subs.value.filter((s) => s.no !== no))
  emit('update:modelValue', next)
  active.value = active.value.filter((k) => next.some((s) => String(s.no) === k))
}

/** 就地改一个字段（组件是受控的：改完必须 emit 新数组，不能只改局部）。 */
function patch(no: number, patchObj: Partial<SubQuestionInput>): void {
  emit('update:modelValue', subs.value.map(
    (s) => (s.no === no ? { ...s, ...patchObj } : s)))
}

// ══════════════════════════════════════════════════
//  题型切换：答案与选项的形状要跟着换
// ══════════════════════════════════════════════════

function setQtype(no: number, qtype: string): void {
  const cur = subs.value.find((s) => s.no === no)
  if (!cur) return
  const next: Partial<SubQuestionInput> = { qtype }
  if (CHOICE.has(qtype)) {
    next.options = ['A', 'B', 'C', 'D'].map((l) => ({
      label: l, content_text: cur.options?.find((o) => o.label === l)?.content_text ?? '',
    }))
    next.answer = { value: qtype === 'MULTIPLE_CHOICE' ? [] : '' }
  } else if (qtype === 'TRUE_FALSE') {
    next.options = [
      { label: 'A', content_text: '正确' },
      { label: 'B', content_text: '错误' },
    ]
    next.answer = { value: true }
  } else if (qtype === 'FILL_BLANK') {
    next.options = []
    next.answer = { blanks: [{ accepted: [] }] }
  } else {
    // 简答 / 计算 / 分析 / 作图：答案是文字（作图可空）
    next.options = []
    next.answer = { text: '' }
  }
  patch(no, next)
}

// ══════════════════════════════════════════════════
//  答案读写（四种形状各一对）
// ══════════════════════════════════════════════════

function answerOf(s: SubQuestionInput): Record<string, unknown> {
  return (s.answer ?? {}) as Record<string, unknown>
}

function boolOf(s: SubQuestionInput): boolean | null {
  const v = answerOf(s).value
  return typeof v === 'boolean' ? v : null
}

function setBool(no: number, v: boolean): void {
  patch(no, { answer: { value: v } })
}

function pickedOf(s: SubQuestionInput): string[] {
  const v = answerOf(s).value
  if (Array.isArray(v)) return v.map(String)
  return typeof v === 'string' && v ? [v] : []
}

function pickChoice(no: number, label: string): void {
  const s = subs.value.find((x) => x.no === no)
  if (!s) return
  if (s.qtype === 'MULTIPLE_CHOICE') {
    const cur = pickedOf(s)
    const next = cur.includes(label)
      ? cur.filter((x) => x !== label)
      : [...cur, label].sort()
    patch(no, { answer: { value: next } })
  } else {
    patch(no, { answer: { value: label } })
  }
}

function optionText(s: SubQuestionInput, label: string): string {
  return s.options?.find((o) => o.label === label)?.content_text ?? ''
}

function setOptionText(no: number, label: string, text: string): void {
  const s = subs.value.find((x) => x.no === no)
  if (!s) return
  const options = (s.options ?? []).map(
    (o) => (o.label === label ? { ...o, content_text: text } : o))
  patch(no, { options })
}

function textOf(s: SubQuestionInput): string {
  const v = answerOf(s).text
  return typeof v === 'string' ? v : ''
}

function setText(no: number, text: string): void {
  patch(no, { answer: { text } })
}

/** 填空：界面上「第 1 空 | 第 2 空」，每个空内 `/` 分同义答案。 */
function blankText(s: SubQuestionInput): string {
  const blanks = answerOf(s).blanks
  if (!Array.isArray(blanks) || !blanks.length) return ''
  return joinBlanks(blanks)
}

function setBlankText(no: number, text: string): void {
  const parts = splitBlanks(text)
  patch(no, {
    answer: {
      blanks: parts.map((p) => ({ accepted: splitAccepted(p) })),
    },
  })
}

/** 小问标题上的一句话摘要：`(1) 判断题 · 3 分` */
// eslint-disable-next-line no-unused-vars
function titleOf(s: SubQuestionInput): string {
  const head = s.stem_text.trim() || '（未填题干）'
  const short = head.length > 26 ? `${head.slice(0, 26)}…` : head
  return `(${s.no}) ${typeLabel(s.qtype)} · ${Number(s.score) || 0} 分 · ${short}`
}

/**
 * 这一问现在还缺什么（空数组 = 齐了）。
 *
 * ★ 只在界面上标红，**不阻断输入**：老师要能一边填一边看到还差哪，
 *   而不是点了保存才被一次性告知。真正拦截在父组件的提交校验里。
 */
function problemsOf(s: SubQuestionInput): string[] {
  const out: string[] = []
  if (!s.stem_text.trim()) out.push('题干')
  if (!(Number(s.score) > 0)) out.push('配分')
  if (isChoice(s)) {
    if ((s.options ?? []).some((o) => !o.content_text.trim())) out.push('选项内容')
    if (!pickedOf(s).length) out.push('正确答案')
  } else if (s.qtype === 'TRUE_FALSE') {
    if (boolOf(s) == null) out.push('判断题答案')
  } else if (s.qtype === 'FILL_BLANK') {
    const blanks = answerOf(s).blanks
    if (!Array.isArray(blanks) || !blanks.length
      || blanks.some((b) => !((b as { accepted?: string[] }).accepted ?? []).length)) {
      out.push('每空的答案')
    }
  } else if (s.qtype !== 'DRAWING') {
    // 作图题不用文字答案（答案是图）
    if (!textOf(s).trim()) out.push('参考答案')
  }
  return out
}

/** 给父组件用：暴露「缺什么」，提交前一次性报清楚。 */
function issues(): string[] {
  const out: string[] = []
  subs.value.forEach((s) => {
    const p = problemsOf(s)
    if (p.length) out.push(`第 ${s.no} 问缺${p.join('、')}`)
  })
  return out
}

defineExpose({ issues })

// ★ 首次挂载 / 外部整体替换时，展开第一问 —— 一进来就是可编辑的状态。
watch(
  () => subs.value.length,
  (n, old) => {
    if (n && !old) active.value = [String(subs.value[0].no)]
  },
  { immediate: true },
)
</script>

<template>
  <div class="sq">
    <div class="sq__head">
      <div>
        <b>小问</b>
        <span class="zf-dim sq__hint">
          共 {{ subs.length }} 问 · 配分合计
          <b>{{ sumScore }}</b>
          <template v-if="totalScore != null">
            / 整题 {{ totalScore }} 分
            <span v-if="scoreGap" class="sq__gap">
              （还差 {{ scoreGap }} 分）
            </span>
          </template>
        </span>
      </div>
      <el-button size="small" type="primary" plain :disabled="disabled" @click="addSub">
        添加小问
      </el-button>
    </div>

    <el-collapse v-model="active" class="sq__list">
      <el-collapse-item
        v-for="s in subs"
        :key="s.no"
        :name="String(s.no)"
      >
        <template #title>
          <span class="sq__title" :class="{ 'is-bad': problemsOf(s).length }">
            {{ titleOf(s) }}
            <span v-if="problemsOf(s).length" class="sq__bad">
              缺{{ problemsOf(s).join('、') }}
            </span>
          </span>
        </template>

        <div class="sq__body">
          <div class="sq__row">
            <span class="sq__lab">题型</span>
            <el-select
              :model-value="s.qtype"
              size="small"
              style="width: 132px"
              :disabled="disabled"
              @update:model-value="(v: string) => setQtype(s.no, v)"
            >
              <el-option
                v-for="t in Q.SUB_QUESTION_TYPES"
                :key="t.value"
                :label="t.label"
                :value="t.value"
              />
            </el-select>
            <span class="sq__lab">配分</span>
            <el-input-number
              :model-value="s.score"
              :min="0.5"
              :max="50"
              :step="0.5"
              :precision="1"
              size="small"
              controls-position="right"
              style="width: 110px"
              :disabled="disabled"
              @update:model-value="(v: number | undefined) => patch(s.no, { score: Number(v) || 0 })"
            />
            <el-button
              size="small"
              text
              type="danger"
              :disabled="disabled"
              @click="removeSub(s.no)"
            >
              删除这一问
            </el-button>
          </div>

          <div class="sq__field">
            <span class="sq__lab">题干</span>
            <MathInput
              :model-value="s.stem_text"
              :rows="2"
              :disabled="disabled"
              placeholder="这一问问什么（材料写在整题题干里，这里不重复）"
              @update:model-value="(v: string) => patch(s.no, { stem_text: v })"
            />
          </div>

          <!-- ── 选择题：4 个选项 + 勾选正确 ── -->
          <div v-if="isChoice(s)" class="sq__field">
            <span class="sq__lab">选项</span>
            <div
              v-for="o in s.options ?? []"
              :key="o.label"
              class="sq__opt"
              :class="{ 'is-ok': pickedOf(s).includes(o.label) }"
            >
              <span class="sq__label">{{ o.label }}</span>
              <MathInput
                :model-value="optionText(s, o.label)"
                :rows="1"
                compact
                :disabled="disabled"
                placeholder="选项内容"
                @update:model-value="(v: string) => setOptionText(s.no, o.label, v)"
              />
              <el-button
                size="small"
                text
                :type="pickedOf(s).includes(o.label) ? 'success' : 'default'"
                :disabled="disabled"
                @click="pickChoice(s.no, o.label)"
              >
                {{ pickedOf(s).includes(o.label) ? '已选' : '设为答案' }}
              </el-button>
            </div>
            <div class="zf-dim sq__mini">
              {{ s.qtype === 'MULTIPLE_CHOICE' ? '多选可点多行' : '单选只点一行' }}
            </div>
          </div>

          <!-- ── 判断题 ── -->
          <div v-else-if="s.qtype === 'TRUE_FALSE'" class="sq__row">
            <span class="sq__lab">答案</span>
            <el-radio-group
              :model-value="boolOf(s)"
              :disabled="disabled"
              @update:model-value="(v: string | number | boolean | undefined) => setBool(s.no, v === true || v === 'true')"
            >
              <el-radio :value="true">正确</el-radio>
              <el-radio :value="false">错误</el-radio>
            </el-radio-group>
          </div>

          <!-- ── 填空题 ── -->
          <div v-else-if="s.qtype === 'FILL_BLANK'" class="sq__field">
            <span class="sq__lab">答案</span>
            <el-input
              :model-value="blankText(s)"
              :disabled="disabled"
              placeholder="第 1 空 | 第 2 空（同一空多个可接受答案用 / 分隔）"
              @update:model-value="(v: string) => setBlankText(s.no, v)"
            />
            <div class="zf-dim sq__mini">
              用 <b>|</b> 分隔不同的空，用 <b>/</b> 分隔同一空的多个可接受答案
            </div>
          </div>

          <!-- ── 文字答案（简答/计算/分析/作图） ── -->
          <div v-else class="sq__field">
            <span class="sq__lab">答案</span>
            <MathInput
              :model-value="textOf(s)"
              :rows="2"
              :disabled="disabled"
              :placeholder="s.qtype === 'DRAWING'
                ? '作图题的答案是图，这里可留空（图在配图里挂 SUB_' + s.no + '）'
                : '参考答案'"
              @update:model-value="(v: string) => setText(s.no, v)"
            />
          </div>
        </div>
      </el-collapse-item>
    </el-collapse>
  </div>
</template>

<style scoped>
.sq {
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-md, 6px);
  padding: var(--zf-space-3);
}
.sq__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-3);
  flex-wrap: wrap;
}
.sq__hint {
  margin-left: var(--zf-space-2);
  font-size: var(--zf-text-xs);
}
.sq__gap {
  color: var(--zf-warning, #d98600);
}
.sq__list {
  margin-top: var(--zf-space-2);
  border-top: none;
}
.sq__title {
  font-size: var(--zf-text-sm);
  word-break: break-word;
}
.sq__title.is-bad {
  color: var(--zf-text-secondary);
}
.sq__bad {
  margin-left: var(--zf-space-2);
  font-size: var(--zf-text-xs);
  color: var(--zf-danger);
}
.sq__body {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
  padding-left: var(--zf-space-2);
}
.sq__row {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  flex-wrap: wrap;
}
.sq__field {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.sq__lab {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  flex: none;
}
.sq__opt {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  align-items: center;
  gap: var(--zf-space-2);
}
/* ★ 按钮宽度必须写死：`.sq__opt` 是**每行一个独立 grid**，第三列按内容
   自适应 —— 「已选」（2 字）比「设为答案」（4 字）窄 30px，于是每行选项
   输入框的右端对不齐，一屏 4 行扫下来像错位。 */
.sq__opt :deep(.el-button) {
  width: 82px;
}
.sq__opt.is-ok {
  /* 正确项淡淡标一下：只看「已选」两个字，一屏 4 行容易看串 */
  background: color-mix(in srgb, var(--zf-success) 8%, transparent);
  border-radius: var(--zf-radius-sm, 4px);
}
.sq__label {
  font-weight: 600;
  color: var(--zf-text-secondary);
}
.sq__mini {
  font-size: var(--zf-text-xs);
}
</style>
