<script setup lang="ts">
/**
 * 整题的小问编辑区（`kind === 'multi'`）。
 *
 * ★★ 为什么小问要有自己的组件，而不是继续塞进 `ImportView.vue`：
 *   那一页已经 5600 行，再加「逐问的题干/题型/答案/分值/配图」会到看不懂的
 *   程度；而小问的编辑形态（按题型切换答案区）与独立题完全不同 ——
 *   独立题的答案只有一个，整题有 N 个。
 *
 * ★ 序号 `no` **不由这里重排**：删掉第 2 问后仍然原样提交，
 *   由后端 `_renumber_sub_questions()` 统一编号。前端自己编号的后果是
 *   「界面显示 (1)(3)(4)」，而保存成功、入库时才报「序号不连续」。
 *
 * ★ 答案的三种形状（与 `_validate_sub_questions` 同口径）：
 *   · 选择：`{value: 'A' | ['A','C']}`
 *   · 判断：`{value: true}`（布尔，不是字符串）
 *   · 填空：`{blanks: [{accepted: [...]}]}`，界面上用 `|` 分隔多个可接受答案
 *   · 简答/计算/分析/作图：`{text: '...'}`（作图可空，答案是图）
 */
import { computed } from 'vue'
import { ElMessage } from 'element-plus'
import MathInput from '@/components/MathInput.vue'
import type { IngestItem, SubQuestion } from '@/api/ingest'

/** 与题级「AI 优化」同一个入口：一次拿三段建议，只多带一个「第几问」。
 *  ★ 5.3 起不再有 `kind` —— 三个按钮（改写/生成答案/生成解析）已合并。 */
const props = defineProps<{
  item: IngestItem
  /** 正在跑 AI 建议的是第几问（字符串形式，与父组件 `subAiBusy` 同口径）；
   *  非空时所有小问的 AI 按钮禁用 */
  aiBusy?: string | null
}>()
const emit = defineEmits<{
  (e: 'change', subs: SubQuestion[]): void
  (e: 'ai', subNo: number): void
}>()

/** 小问题型（不含论述：卷面上没有「一题多问的论述题」这种形态） */
const QTYPES: Array<{ value: string; label: string }> = [
  { value: 'FILL_BLANK', label: '填空' },
  { value: 'SHORT_ANSWER', label: '简答' },
  { value: 'TRUE_FALSE', label: '判断' },
  { value: 'SINGLE_CHOICE', label: '单选' },
  { value: 'MULTIPLE_CHOICE', label: '多选' },
  { value: 'CALCULATION', label: '计算' },
  { value: 'DRAWING', label: '作图' },
  { value: 'ANALYSIS', label: '分析' },
]

const subs = computed<SubQuestion[]>(() => props.item.sub_questions ?? [])

const CHOICE = new Set(['SINGLE_CHOICE', 'MULTIPLE_CHOICE'])

function isChoice(s: SubQuestion): boolean {
  return CHOICE.has(s.qtype)
}

/** 这一问挂着的配图（`attach_point === SUB_n`） */
function subFigs(s: SubQuestion) {
  const point = `SUB_${s.no}`
  return (props.item.figures ?? []).filter((f) => f.attach_point === point)
}

function blankText(s: SubQuestion): string {
  const blanks = (s.answer as { blanks?: Array<{ accepted?: string[] }> })
    .blanks
  if (!Array.isArray(blanks) || !blanks.length) return ''
  return blanks.map((b) => (b.accepted ?? []).join('/')).join(' | ')
}

function setBlankText(s: SubQuestion, text: string): void {
  const parts = text.split('|').map((x) => x.trim()).filter(Boolean)
  s.answer = {
    blanks: parts.map((p) => ({
      accepted: p.split('/').map((x) => x.trim()).filter(Boolean),
    })),
  }
}

function textOf(s: SubQuestion): string {
  return String((s.answer as { text?: unknown }).text ?? '')
}

function setText(s: SubQuestion, v: string): void {
  s.answer = { ...(s.answer ?? {}), text: v }
}

/** 逐问解析。★ 键名必须是 `explanation_text`：入库白名单只认它，
 *  写成 `explanation` 会在入库时静默消失（保存成功、下次打开是空的）。 */
function explanationOf(s: SubQuestion): string {
  return String(s.explanation_text ?? '')
}

function setExplanation(s: SubQuestion, v: string): void {
  s.explanation_text = v
  touch()
}

function boolOf(s: SubQuestion): boolean | null {
  const v = (s.answer as { value?: unknown }).value
  return typeof v === 'boolean' ? v : null
}

function setBool(s: SubQuestion, v: boolean): void {
  s.answer = { value: v }
}

function pickedOf(s: SubQuestion): string[] {
  const v = (s.answer as { value?: unknown }).value
  if (Array.isArray(v)) return v.map(String)
  return typeof v === 'string' && v ? [v] : []
}

function isPicked(s: SubQuestion, label: string): boolean {
  return pickedOf(s).includes(label)
}

function pickChoice(s: SubQuestion, label: string): void {
  if (s.qtype === 'MULTIPLE_CHOICE') {
    const cur = pickedOf(s)
    const next = cur.includes(label)
      ? cur.filter((x) => x !== label)
      : [...cur, label].sort()
    s.answer = { value: next }
  } else {
    s.answer = { value: label }
  }
  touch()
}

/** 判断题在没有选项时补上规范的两条（A 正确 / B 错误） */
function ensureBoolOptions(s: SubQuestion): void {
  if (s.qtype !== 'TRUE_FALSE') return
  if (s.options?.length === 2) return
  s.options = [
    { label: 'A', content_text: '正确' },
    { label: 'B', content_text: '错误' },
  ]
}

function setQtype(s: SubQuestion, v: string): void {
  s.qtype = v
  // 换题型后旧答案的形状必然不合新口径：清掉并留空，不猜
  if (v === 'TRUE_FALSE') {
    ensureBoolOptions(s)
    s.answer = {}
  } else if (CHOICE.has(v)) {
    if (!s.options?.length) {
      s.options = ['A', 'B', 'C', 'D'].map((l) => ({
        label: l, content_text: '',
      }))
    }
    s.answer = {}
  } else {
    s.options = []
    s.answer = {}
  }
  touch()
}

/**
 * 通知父组件重新取引用：直接改数组元素不会让它的 `computed` 失效，
 * 所以这里把整份小问**深拷一层**发出去（`{...x}` 只拷一层，够用 ——
 * 小问的 `options/answer` 在编辑时都是整体替换，不做原地深改）。
 */
function touch(): void {
  emit('change', subs.value.map((x) => ({ ...x })))
}

function addSub(): void {
  const next: SubQuestion = {
    no: subs.value.length + 1,
    stem_text: '',
    qtype: 'SHORT_ANSWER',
    options: [],
    answer: {},
    score: 0,
  }
  emit('change', [...subs.value.map((x) => ({ ...x })), next])
}

function removeSub(idx: number): void {
  const target = subs.value[idx]
  // ★ 这一问挂着配图时**不让删**：图的挂点是 `SUB_n`（按序号记），
  //   删了这一问、后面各问序号前移，那张图就会静默挂到别的问下面 ——
  //   而界面不会有任何异常提示（图还在，只是解释不了它为什么在那儿）。
  //   先让老师把图挪走/删掉，再删小问，是唯一不会错挂的顺序。
  const figs = target ? subFigs(target) : []
  if (figs.length) {
    ElMessage.warning(
      `第 ${target.no} 问上挂着 ${figs.length} 张配图，先把图移到别处或删除，再删这一问`)
    return
  }
  emit('change', subs.value.filter((_, i) => i !== idx).map((x) => ({ ...x })))
}

function moveSub(idx: number, delta: number): void {
  const arr = subs.value.map((x) => ({ ...x }))
  const j = idx + delta
  if (j < 0 || j >= arr.length) return
  const [row] = arr.splice(idx, 1)
  arr.splice(j, 0, row)
  emit('change', arr)
}

function onStem(s: SubQuestion, v: string): void {
  s.stem_text = v
  touch()
}

function onScore(s: SubQuestion, v: number | undefined): void {
  s.score = Number(v ?? 0)
  touch()
}
</script>

<template>
  <section class="subq">
    <div class="subq__head">
      <h3 class="subq__title">小问</h3>
      <span class="subq__count">{{ subs.length }} 问</span>
      <el-button size="small" text type="primary" @click="addSub">
        添加小问
      </el-button>
    </div>

    <p v-if="!subs.length" class="subq__empty">
      这道题没有识别到小问。先「添加小问」补上，或回到左侧重新切题。
    </p>

    <article v-for="(s, i) in subs" :key="i" class="subq__card">
      <header class="subq__card-head">
        <span class="subq__no">({{ i + 1 }})</span>
        <el-select :model-value="s.qtype" size="small" class="subq__qtype"
          @update:model-value="(v: string) => setQtype(s, v)">
          <el-option v-for="q in QTYPES" :key="q.value"
            :label="q.label" :value="q.value" />
        </el-select>
        <el-input-number :model-value="s.score" :min="0" :max="50"
          size="small" controls-position="right" class="subq__score"
          @update:model-value="(v: number | undefined) => onScore(s, v)" />
        <span class="subq__score-unit">分</span>
        <span class="subq__spacer" />
        <!-- ★ 5.3（2026-11-10）：原来这里有三个 AI 按钮（题干「AI 改写」/
             答案「AI 生成答案」/ 解析「AI 生成解析」），一个字段一个。
             合并成这一个 —— 与题级详情头的「AI 优化」同一套语义：
             一次拿三段建议，弹窗里逐段采纳。
             ★ 放在小问头部而不是某个字段旁边：它作用于整问的三个字段，
               挂在「题干」那一行会让人以为只改题干。 -->
        <el-button size="small" type="primary"
          :loading="aiBusy === String(s.no)" :disabled="!!aiBusy"
          @click="emit('ai', s.no)">
          AI 优化
        </el-button>
        <el-button size="small" text :disabled="i === 0"
          @click="moveSub(i, -1)">上移</el-button>
        <el-button size="small" text :disabled="i === subs.length - 1"
          @click="moveSub(i, 1)">下移</el-button>
        <el-button size="small" text type="danger"
          @click="removeSub(i)">删除</el-button>
      </header>

      <div class="subq__field">
        <div class="subq__field-head">
          <span class="subq__lab">题干</span>
        </div>
        <MathInput :model-value="s.stem_text" :rows="2" compact
          label="小问题干" placeholder="第几问的问题（如：计算该机构的自由度）"
          @update:model-value="(v: string) => onStem(s, v)" />
      </div>

      <!-- 答案区：按题型切换。AI 入口在小问头部（一个，不是三个） -->
      <div class="subq__field-head">
        <span class="subq__lab">答案</span>
      </div>
      <div v-if="s.qtype === 'TRUE_FALSE'" class="subq__answer">
        <el-radio-group :model-value="boolOf(s)"
          @update:model-value="(v: string | number | boolean | undefined) => {
            setBool(s, v === true); touch() }">
          <el-radio :value="true">正确</el-radio>
          <el-radio :value="false">错误</el-radio>
        </el-radio-group>
      </div>

      <div v-else-if="isChoice(s)" class="subq__answer">
        <div v-for="(o, oi) in s.options" :key="oi" class="subq__opt">
          <el-checkbox v-if="s.qtype === 'MULTIPLE_CHOICE'"
            :model-value="isPicked(s, o.label)"
            @change="pickChoice(s, o.label)" />
          <el-radio v-else :model-value="pickedOf(s)[0] ?? ''" :value="o.label"
            @change="pickChoice(s, o.label)">
            {{ o.label }}
          </el-radio>
          <el-input :model-value="o.content_text" size="small"
            :placeholder="`选项 ${o.label}`"
            @update:model-value="(v: string) => { o.content_text = v; touch() }" />
        </div>
      </div>

      <div v-else-if="s.qtype === 'FILL_BLANK'" class="subq__answer">
        <el-input :model-value="blankText(s)" size="small"
          placeholder="多个空用 | 分隔，同一空的可接受写法用 / 分隔"
          @update:model-value="(v: string) => { setBlankText(s, v); touch() }" />
      </div>

      <div v-else class="subq__answer">
        <MathInput :model-value="textOf(s)" :rows="2" compact
          label="小问参考答案"
          :placeholder="s.qtype === 'DRAWING'
            ? '作图题的答案是图，文字可留空' : '参考答案'"
          @update:model-value="(v: string) => { setText(s, v); touch() }" />
      </div>

      <div class="subq__field">
        <div class="subq__field-head">
          <span class="subq__lab">解析</span>
        </div>
        <MathInput :model-value="explanationOf(s)" :rows="2" compact
          label="小问解析" placeholder="这一问的解题思路（可选）"
          @update:model-value="(v: string) => setExplanation(s, v)" />
      </div>

      <!-- 这一问的配图：只读展示，挂载点在配图面板里改 -->
      <div v-if="subFigs(s).length" class="subq__figs">
        <span class="subq__figs-label">配图</span>
        <span v-for="(f, fi) in subFigs(s)" :key="fi" class="subq__fig-chip">
          第 {{ f.page }} 页 · {{ f.width ?? '?' }}×{{ f.height ?? '?' }}
        </span>
      </div>
    </article>
  </section>
</template>

<style scoped>
.subq {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.subq__head {
  display: flex;
  align-items: center;
  gap: 10px;
}

.subq__title {
  margin: 0;
  font-size: 14px;
  font-weight: 500;
}

.subq__count {
  font-size: 12px;
  color: var(--zf-text-tertiary, #8a8f99);
}

.subq__empty {
  margin: 0;
  font-size: 13px;
  color: var(--zf-text-tertiary, #8a8f99);
}

.subq__card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid var(--zf-border, #e4e7ec);
  border-radius: 8px;
}

.subq__card-head {
  display: flex;
  align-items: center;
  gap: 8px;
}

.subq__no {
  font-size: 13px;
  font-weight: 500;
  min-width: 30px;
}

.subq__qtype {
  width: 96px;
}

.subq__score {
  width: 92px;
}

.subq__score-unit {
  font-size: 12px;
  color: var(--zf-text-tertiary, #8a8f99);
}

.subq__spacer {
  flex: 1;
}

.subq__answer {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

/* 「题干 / 答案 / 解析」三个字段一套样式：标签行 + 右侧 AI 按钮，
   与 ImportView 单题的 `.imp__field-head` 同构 */
.subq__field {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.subq__field-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  min-height: 22px;
}

.subq__lab {
  font-size: 12px;
  color: var(--zf-text-tertiary, #8a8f99);
}

.subq__opt {
  display: flex;
  align-items: center;
  gap: 8px;
}

.subq__figs {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.subq__figs-label {
  font-size: 12px;
  color: var(--zf-text-tertiary, #8a8f99);
}

.subq__fig-chip {
  font-size: 12px;
  padding: 1px 8px;
  border-radius: 10px;
  background: var(--zf-bg-subtle, #f2f4f7);
}
</style>
