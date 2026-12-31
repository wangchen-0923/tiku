<template>
  <div class="spec-page">
    <!-- 顶部精简控制条 -->
    <header class="spec-topbar">
      <div class="spec-topbar__left">
        <el-select
          v-model="courseId"
          placeholder="选择课程"
          style="width: 220px"
          @change="loadAll"
        >
          <el-option v-for="c in courses" :key="c.id" :label="c.name" :value="c.id" />
        </el-select>

        <span v-if="courseId && !loading" class="spec-source" :class="`is-${sourceStatus.tone}`">
          {{ sourceStatus.text }}
        </span>

        <span v-if="isDirty" class="spec-dirty">
          <i class="spec-dirty__dot" />
          未保存修改
        </span>
      </div>

      <div class="spec-topbar__ops">
        <el-button :loading="resetting" :disabled="!courseId || loading" @click="handleReset">
          恢复默认
        </el-button>
        <el-button
          type="primary"
          :loading="saving"
          :disabled="!courseId || loading || !isDirty"
          @click="handleSave"
        >
          保存规范
        </el-button>
      </div>
    </header>

    <div v-if="loading" class="spec-empty">加载中…</div>
    <div v-else-if="!courseId" class="spec-empty">请先选择课程</div>
    <div v-else class="spec-layout">
      <!-- 左侧 70%：结构化规范清单 -->
      <main class="spec-main">
        <!-- 1. 题干与语言约束 -->
        <section class="spec-section">
          <h2 class="spec-section__title">题干与语言约束</h2>

          <div class="spec-row">
            <label class="spec-row__label">题干字数上限</label>
            <div class="spec-row__ctrl">
              <div class="seg-group">
                <button
                  v-for="preset in STEM_MAX_PRESETS"
                  :key="preset"
                  type="button"
                  class="seg-btn"
                  :class="{ 'is-on': form.maxChars === preset }"
                  @click="form.maxChars = preset"
                >
                  {{ preset }} 字
                </button>
              </div>
              <div class="num-unit">
                <el-input-number
                  v-model="form.maxChars"
                  :min="40"
                  :max="500"
                  :step="10"
                  size="small"
                  controls-position="right"
                  style="width: 100px"
                />
                <span class="num-unit__suffix">字</span>
              </div>
            </div>
          </div>

          <div class="spec-row spec-row--top">
            <label class="spec-row__label">出题情境风格</label>
            <div class="spec-row__ctrl spec-row__col">
              <el-input
                v-model="form.contextStyle"
                placeholder="如：车间/设备/工件情境"
              />
              <div class="chip-row">
                <button
                  v-for="chip in CONTEXT_CHIPS"
                  :key="chip.label"
                  type="button"
                  class="preset-chip"
                  @click="form.contextStyle = chip.value"
                >
                  {{ chip.label }}
                </button>
              </div>
            </div>
          </div>

          <div class="spec-row spec-row--top">
            <label class="spec-row__label">禁用模糊词</label>
            <div class="spec-row__ctrl spec-row__col">
              <div class="tag-editor">
                <el-tag
                  v-for="(word, idx) in form.forbidden"
                  :key="`${word}-${idx}`"
                  closable
                  effect="plain"
                  @close="removeForbidden(idx)"
                >
                  {{ word }}
                </el-tag>

                <el-input
                  v-if="addingForbidden"
                  ref="forbiddenInputRef"
                  v-model="newForbiddenWord"
                  size="small"
                  style="width: 120px"
                  placeholder="回车确认"
                  @keyup.enter="confirmAddForbidden"
                  @blur="confirmAddForbidden"
                />
                <button
                  v-else
                  type="button"
                  class="tag-add-btn"
                  @click="startAddForbidden"
                >
                  + 添加禁用词
                </button>
              </div>
            </div>
          </div>
        </section>

        <!-- 2. 选择题与干扰项红线 -->
        <section class="spec-section">
          <h2 class="spec-section__title">选择题与干扰项红线</h2>

          <div class="spec-row">
            <label class="spec-row__label">标准选项数</label>
            <div class="spec-row__ctrl">
              <div class="seg-group">
                <button
                  v-for="cnt in OPTION_COUNT_CHOICES"
                  :key="cnt"
                  type="button"
                  class="seg-btn"
                  :class="{ 'is-on': form.optionCount === cnt }"
                  @click="form.optionCount = cnt"
                >
                  {{ cnt }} 项
                </button>
              </div>
            </div>
          </div>

          <div class="spec-row spec-row--top">
            <label class="spec-row__label">干扰项设计规则</label>
            <div class="spec-row__ctrl spec-row__col">
              <div class="rule-list">
                <div
                  v-for="(_, idx) in form.distractorRules"
                  :key="idx"
                  class="rule-item"
                >
                  <span class="rule-item__no">{{ String(idx + 1).padStart(2, '0') }}</span>
                  <el-input
                    v-model="form.distractorRules[idx]"
                    placeholder="输入一条干扰项红线规则"
                  />
                  <button
                    type="button"
                    class="rule-item__del"
                    aria-label="删除规则"
                    @click="removeRule(idx)"
                  >
                    ×
                  </button>
                </div>
              </div>
              <button type="button" class="rule-add-btn" @click="addRule">
                + 新增一条规则
              </button>
            </div>
          </div>
        </section>

        <!-- 3. 题型底线与认知深度 -->
        <section class="spec-section">
          <h2 class="spec-section__title">题型底线与认知深度</h2>

          <div class="spec-row">
            <label class="spec-row__label">默认认知层级</label>
            <div class="spec-row__ctrl">
              <div class="seg-group">
                <button
                  v-for="(label, key) in COGNITIVE_LEVEL_LABELS"
                  :key="key"
                  type="button"
                  class="seg-btn"
                  :class="{ 'is-on': form.cognitiveDefault === key }"
                  @click="form.cognitiveDefault = key"
                >
                  {{ label }}
                </button>
              </div>
            </div>
          </div>

          <div class="spec-row">
            <label class="spec-row__label">判断题规范</label>
            <div class="spec-row__ctrl spec-row__switch">
              <span>必须为完整陈述命题</span>
              <el-switch v-model="form.judgeFullProp" />
            </div>
          </div>

          <div class="spec-row">
            <label class="spec-row__label">计算题规范</label>
            <div class="spec-row__ctrl spec-row__switch">
              <span>必须提供可核验数值</span>
              <el-switch v-model="form.calcVerifiable" />
            </div>
          </div>

          <div class="spec-row">
            <label class="spec-row__label">防重复窗口</label>
            <div class="spec-row__ctrl">
              <span class="inline-text">参考最近</span>
              <el-input-number
                v-model="form.avoidRepeatWindow"
                :min="5"
                :max="100"
                :step="5"
                size="small"
                controls-position="right"
                style="width: 96px"
              />
              <span class="inline-text">道已有题避免雷同</span>
            </div>
          </div>
        </section>
      </main>

      <!-- 右侧 30%：真题反推 Diff 与 AI 生效摘要 -->
      <aside class="spec-aside">
        <!-- 卡片一：已校真题特征与反推对比 -->
        <section class="aside-card">
          <div class="aside-card__head">
            <h3>已校真题特征对比</h3>
            <el-button link size="small" :loading="deriving" @click="loadDeriveStats">
              刷新统计
            </el-button>
          </div>

          <div v-if="deriving && !deriveResult" class="aside-empty">统计真题样本中…</div>
          <div v-else-if="!deriveResult || deriveResult.stats.item_count === 0" class="aside-empty">
            <p>该课程暂无已校对真题</p>
            <el-button size="small" type="primary" plain @click="router.push({ name: 'ExamLibrary' })">
              去真题库校对
            </el-button>
          </div>
          <template v-else>
            <div class="es-kpis">
              <StatTile
                density="sm"
                kind="text"
                label="已校样本"
                :value="`${deriveResult.stats.paper_count} 卷 / ${deriveResult.stats.item_count} 题`"
              />
              <StatTile
                density="sm"
                label="题干 P90"
                :value="deriveResult.stats.p90_stem_chars"
                unit="字"
              />
              <StatTile
                density="sm"
                label="常考选项"
                :value="deriveResult.stats.option_count_mode"
                unit="项"
              />
              <StatTile
                density="sm"
                label="配图占比"
                :value="`${Math.round((deriveResult.stats.figure_ratio || 0) * 100)}%`"
              />
              <StatTile
                density="sm"
                kind="text"
                label="主流层级"
                :value="COGNITIVE_LEVEL_LABELS[deriveResult.stats.top_cognitive_level] || deriveResult.stats.top_cognitive_level"
              />
              <StatTile
                v-if="deriveResult.stats.exemplar_count > 0"
                density="sm"
                label="AI 标杆"
                :value="deriveResult.stats.exemplar_count"
                unit="题"
              />
            </div>

            <div v-if="diffItems.length" class="diff-box">
              <div class="diff-box__head">
                <span>与真题特征差异（{{ diffItems.length }} 项）</span>
                <div class="diff-box__actions">
                  <el-button link type="primary" size="small" @click="applyAllDiffs">
                    全部采用
                  </el-button>
                  <el-button
                    type="primary"
                    size="small"
                    :loading="deriving"
                    @click="applyAndSaveDerive"
                  >
                    采用并保存
                  </el-button>
                </div>
              </div>
              <div v-for="d in diffItems" :key="d.key" class="diff-row">
                <div class="diff-row__info">
                  <span class="diff-row__lbl">{{ d.label }}</span>
                  <span class="diff-row__vals">
                    <em>{{ d.currentLabel }}</em> → <b>{{ d.suggestedLabel }}</b>
                  </span>
                </div>
                <el-button size="small" plain @click="d.apply()">采用</el-button>
              </div>
            </div>
            <div v-else class="diff-match">当前规范已与真题特征一致</div>
          </template>
        </section>

        <!-- 卡片二：AI 生题生效摘要 -->
        <section class="aside-card">
          <div class="aside-card__head">
            <h3>AI 生题生效摘要</h3>
          </div>
          <ul class="summary-list">
            <li v-for="(line, i) in aiSummaryLines" :key="i">{{ line }}</li>
          </ul>
        </section>
      </aside>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref } from 'vue'
import StatTile from '@/components/ui/StatTile.vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { listCourses, type Course } from '@/api/knowledge'
import {
  COGNITIVE_LEVEL_LABELS,
  deriveExamSpec,
  getExamSpec,
  resetExamSpec,
  saveExamSpec,
  type ExamSpecDeriveResult,
} from '@/api/exam'

const router = useRouter()

const STEM_MAX_PRESETS = [80, 120, 160, 200]
const OPTION_COUNT_CHOICES = [3, 4, 5]
const CONTEXT_CHIPS = [
  { label: '车间加工', value: '车间/设备/工件情境，如「某车间一台带式输送机…」' },
  { label: '设备检修', value: '设备运行与故障检修情境，如「某数控车床主轴箱检修时…」' },
  { label: '质检测量', value: '生产检验与公差配合情境，如「质检员测量一批孔轴配合件…」' },
]

interface SpecFormState {
  optionCount: number
  distractorRules: string[]
  maxChars: number
  contextStyle: string
  forbidden: string[]
  judgeFullProp: boolean
  calcVerifiable: boolean
  cognitiveDefault: string
  avoidRepeatWindow: number
}

function emptyForm(): SpecFormState {
  return {
    optionCount: 4,
    distractorRules: [],
    maxChars: 120,
    contextStyle: '',
    forbidden: [],
    judgeFullProp: true,
    calcVerifiable: true,
    cognitiveDefault: 'APPLY',
    avoidRepeatWindow: 20,
  }
}

const courses = ref<Course[]>([])
const courseId = ref<number | undefined>(undefined)
const loading = ref(false)
const saving = ref(false)
const resetting = ref(false)
const deriving = ref(false)
const deriveResult = ref<ExamSpecDeriveResult | null>(null)

const specMeta = reactive<{
  is_default: boolean
  derived_from: Record<string, unknown>
  updated_at: string | null
  updated_by: string
}>({
  is_default: true,
  derived_from: {},
  updated_at: null,
  updated_by: '',
})

const form = reactive<SpecFormState>(emptyForm())
const savedSnapshot = ref('')

const addingForbidden = ref(false)
const newForbiddenWord = ref('')
const forbiddenInputRef = ref<{ focus: () => void } | null>(null)

function normalizeRules(rules: Record<string, unknown>): SpecFormState {
  const sc = (rules.single_choice || rules.choice || {}) as Record<string, unknown>
  const stem = (rules.stem || {}) as Record<string, unknown>
  const judge = (rules.judge || {}) as Record<string, unknown>
  const calc = (rules.calc || {}) as Record<string, unknown>

  return {
    optionCount: Number(sc.option_count ?? 4),
    distractorRules: Array.isArray(sc.distractor_rules)
      ? sc.distractor_rules.map((s) => String(s))
      : [],
    maxChars: Number(stem.max_chars ?? 120),
    contextStyle: String(stem.context_style ?? ''),
    forbidden: Array.isArray(stem.forbidden)
      ? stem.forbidden.map((s) => String(s).trim()).filter(Boolean)
      : [],
    judgeFullProp: Boolean(judge.must_be_full_proposition ?? true),
    calcVerifiable: Boolean(calc.must_have_verifiable_data ?? true),
    cognitiveDefault: String(rules.cognitive_default ?? 'APPLY'),
    avoidRepeatWindow: Number(rules.avoid_repeat_window ?? 20),
  }
}

function applyState(state: SpecFormState) {
  form.optionCount = state.optionCount
  form.distractorRules = [...state.distractorRules]
  form.maxChars = state.maxChars
  form.contextStyle = state.contextStyle
  form.forbidden = [...state.forbidden]
  form.judgeFullProp = state.judgeFullProp
  form.calcVerifiable = state.calcVerifiable
  form.cognitiveDefault = state.cognitiveDefault
  form.avoidRepeatWindow = state.avoidRepeatWindow
}

function buildRulesFromForm(): Record<string, unknown> {
  return {
    single_choice: {
      option_count: form.optionCount,
      distractor_rules: form.distractorRules.map((s) => s.trim()).filter(Boolean),
    },
    stem: {
      max_chars: form.maxChars,
      context_style: form.contextStyle.trim(),
      forbidden: form.forbidden.map((s) => s.trim()).filter(Boolean),
    },
    judge: { must_be_full_proposition: form.judgeFullProp },
    calc: { must_have_verifiable_data: form.calcVerifiable },
    cognitive_default: form.cognitiveDefault,
    avoid_repeat_window: form.avoidRepeatWindow,
  }
}

const isDirty = computed(() => {
  if (!savedSnapshot.value) return false
  return JSON.stringify(buildRulesFromForm()) !== savedSnapshot.value
})

const sourceStatus = computed(() => {
  if (specMeta.is_default) {
    return { text: '系统默认', tone: 'default' }
  }
  const hasDerived = specMeta.derived_from && Object.keys(specMeta.derived_from).length > 0
  if (hasDerived) {
    const date = specMeta.updated_at ? ` · ${specMeta.updated_at.slice(0, 10)}` : ''
    return { text: `真题反推${date}`, tone: 'derived' }
  }
  const who = specMeta.updated_by || '教研组'
  const date = specMeta.updated_at ? ` ${specMeta.updated_at.slice(0, 10)}` : ''
  return { text: `已自定义 · ${who}${date}`, tone: 'custom' }
})

// ── 禁用词 Tag Editor ──
async function startAddForbidden() {
  addingForbidden.value = true
  newForbiddenWord.value = ''
  await nextTick()
  forbiddenInputRef.value?.focus()
}

function confirmAddForbidden() {
  const val = newForbiddenWord.value.trim()
  if (val && !form.forbidden.includes(val)) {
    form.forbidden.push(val)
  }
  addingForbidden.value = false
  newForbiddenWord.value = ''
}

function removeForbidden(idx: number) {
  form.forbidden.splice(idx, 1)
}

// ── 干扰项规则清单 ──
function addRule() {
  form.distractorRules.push('')
}

function removeRule(idx: number) {
  form.distractorRules.splice(idx, 1)
}

// ── 右侧真题反推 Diff ──
interface DiffItem {
  key: string
  label: string
  currentLabel: string
  suggestedLabel: string
  apply: () => void
}

const diffItems = computed<DiffItem[]>(() => {
  const dr = deriveResult.value
  if (!dr || dr.stats.item_count === 0) return []
  const sug = normalizeRules(dr.suggested_rules || {})
  const list: DiffItem[] = []

  if (form.maxChars !== sug.maxChars) {
    list.push({
      key: 'maxChars',
      label: '题干字数上限',
      currentLabel: `${form.maxChars} 字`,
      suggestedLabel: `${sug.maxChars} 字`,
      apply: () => { form.maxChars = sug.maxChars },
    })
  }
  if (form.optionCount !== sug.optionCount) {
    list.push({
      key: 'optionCount',
      label: '标准选项数',
      currentLabel: `${form.optionCount} 项`,
      suggestedLabel: `${sug.optionCount} 项`,
      apply: () => { form.optionCount = sug.optionCount },
    })
  }
  if (form.cognitiveDefault !== sug.cognitiveDefault) {
    list.push({
      key: 'cognitiveDefault',
      label: '默认认知层级',
      currentLabel: COGNITIVE_LEVEL_LABELS[form.cognitiveDefault] || form.cognitiveDefault,
      suggestedLabel: COGNITIVE_LEVEL_LABELS[sug.cognitiveDefault] || sug.cognitiveDefault,
      apply: () => { form.cognitiveDefault = sug.cognitiveDefault },
    })
  }
  return list
})

function applyAllDiffs() {
  for (const d of diffItems.value) d.apply()
  ElMessage.success('已将真题建议写入左侧编辑区，确认后点击保存')
}

async function applyAndSaveDerive() {
  if (!courseId.value) return
  deriving.value = true
  try {
    const res = await deriveExamSpec(courseId.value, true)
    deriveResult.value = res
    const state = normalizeRules(res.suggested_rules || {})
    applyState(state)
    savedSnapshot.value = JSON.stringify(buildRulesFromForm())
    specMeta.is_default = res.spec.is_default
    specMeta.derived_from = res.spec.derived_from || {}
    specMeta.updated_at = res.spec.updated_at
    specMeta.updated_by = res.spec.updated_by
    ElMessage.success('已采用真题特征并保存规范')
  } catch (e: unknown) {
    ElMessage.error(e instanceof Error ? e.message : '应用失败')
  } finally {
    deriving.value = false
  }
}

const aiSummaryLines = computed<string[]>(() => {
  const cogLabel = COGNITIVE_LEVEL_LABELS[form.cognitiveDefault] || form.cognitiveDefault
  const ruleCount = form.distractorRules.filter((s) => s.trim()).length
  const forbidPreview = form.forbidden.length ? form.forbidden.join('、') : '无'
  return [
    `题干不超过 ${form.maxChars} 字，禁用模糊词：${forbidPreview}`,
    `情境风格：${form.contextStyle.trim() || '未限定'}`,
    `单选题固定 ${form.optionCount} 个选项，执行 ${ruleCount} 条干扰项红线`,
    `默认认知层级：${cogLabel}；防重复参考最近 ${form.avoidRepeatWindow} 道已有题`,
    `题型校验：${form.judgeFullProp ? '判断题须完整命题' : '判断题不限'} · ${form.calcVerifiable ? '计算题须数值可核验' : '计算题不限'}`,
  ]
})

async function loadSpec() {
  if (!courseId.value) return
  const res = await getExamSpec(courseId.value)
  specMeta.is_default = res.is_default
  specMeta.derived_from = res.derived_from || {}
  specMeta.updated_at = res.updated_at
  specMeta.updated_by = res.updated_by
  applyState(normalizeRules(res.rules || {}))
  savedSnapshot.value = JSON.stringify(buildRulesFromForm())
}

async function loadDeriveStats() {
  if (!courseId.value) return
  deriving.value = true
  try {
    deriveResult.value = await deriveExamSpec(courseId.value, false)
  } catch {
    deriveResult.value = null
  } finally {
    deriving.value = false
  }
}

async function loadAll() {
  if (!courseId.value) return
  loading.value = true
  deriveResult.value = null
  try {
    await loadSpec()
  } catch (e: unknown) {
    ElMessage.error(e instanceof Error ? e.message : '加载命题规范失败')
  } finally {
    loading.value = false
  }
  void loadDeriveStats()
}

async function handleSave() {
  if (!courseId.value) return
  saving.value = true
  try {
    const res = await saveExamSpec(courseId.value, buildRulesFromForm())
    specMeta.is_default = res.is_default
    specMeta.derived_from = res.derived_from || {}
    specMeta.updated_at = res.updated_at
    specMeta.updated_by = res.updated_by
    applyState(normalizeRules(res.rules || {}))
    savedSnapshot.value = JSON.stringify(buildRulesFromForm())
    ElMessage.success('命题规范已保存')
  } catch (e: unknown) {
    ElMessage.error(e instanceof Error ? e.message : '保存失败')
  } finally {
    saving.value = false
  }
}

async function handleReset() {
  if (!courseId.value) return
  try {
    await ElMessageBox.confirm(
      '恢复默认将清除当前课程的全部自定义命题规范（选项数、禁用词、干扰项红线等），是否继续？',
      '恢复默认规范',
      { type: 'warning', confirmButtonText: '确认恢复', cancelButtonText: '取消' },
    )
  } catch {
    return
  }

  resetting.value = true
  try {
    const res = await resetExamSpec(courseId.value)
    specMeta.is_default = res.is_default
    specMeta.derived_from = res.derived_from || {}
    specMeta.updated_at = res.updated_at
    specMeta.updated_by = res.updated_by
    applyState(normalizeRules(res.rules || {}))
    savedSnapshot.value = JSON.stringify(buildRulesFromForm())
    ElMessage.success('已恢复默认规范')
  } catch (e: unknown) {
    ElMessage.error(e instanceof Error ? e.message : '恢复失败')
  } finally {
    resetting.value = false
  }
}

onMounted(async () => {
  try {
    const res = await listCourses()
    courses.value = res.items || []
    if (courses.value.length) {
      courseId.value = courses.value[0].id
      await loadAll()
    }
  } catch {
    courses.value = []
  }
})
</script>

<style scoped>
.spec-page {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-4);
}

.spec-topbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-3);
  flex-wrap: wrap;
}

.spec-topbar__left,
.spec-topbar__ops {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  flex-wrap: wrap;
}

.spec-source {
  padding: 3px 10px;
  border-radius: var(--zf-radius-pill);
  font-size: var(--zf-text-xs);
  background: var(--zf-bg-subtle);
  border: 1px solid var(--zf-border);
  color: var(--zf-text-secondary);
}

.spec-source.is-derived {
  background: var(--zf-brand-subtle);
  border-color: var(--zf-brand-border);
  color: var(--zf-brand-deep);
}

.spec-source.is-custom {
  background: var(--zf-success-bg);
  border-color: var(--zf-success);
  color: var(--zf-success-text);
}

.spec-dirty {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: var(--zf-text-xs);
  color: var(--zf-warning-text);
  font-weight: var(--zf-weight-medium);
}

.spec-dirty__dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--zf-warning);
}

.spec-layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 340px;
  gap: var(--zf-space-4);
  align-items: start;
}

.spec-main {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-4);
}

.spec-section {
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-lg);
  padding: 18px var(--zf-space-5);
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-4);
}

.spec-section__title {
  margin: 0;
  font-size: var(--zf-text-md);
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-text-primary);
  padding-bottom: 10px;
  border-bottom: 1px solid var(--zf-border-subtle);
}

.spec-row {
  display: grid;
  grid-template-columns: 128px minmax(0, 1fr);
  gap: 14px;
  align-items: center;
}

.spec-row--top {
  align-items: start;
}

.spec-row__label {
  font-size: var(--zf-text-sm);
  font-weight: var(--zf-weight-medium);
  color: var(--zf-text-secondary);
  padding-top: 2px;
}

.spec-row__ctrl {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.spec-row__col {
  flex-direction: column;
  align-items: stretch;
  gap: var(--zf-space-2);
}

.spec-row__switch {
  justify-content: space-between;
  font-size: var(--zf-text-base);
  color: var(--zf-text-primary);
}

.seg-group {
  display: inline-flex;
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-sm);
  overflow: hidden;
}

.seg-btn {
  border: none;
  border-right: 1px solid var(--zf-border);
  background: var(--zf-bg-surface);
  color: var(--zf-text-secondary);
  font-size: var(--zf-text-sm);
  padding: 5px var(--zf-space-3);
  cursor: pointer;
  transition:
    background-color var(--zf-duration-fast) var(--zf-ease-fast),
    color var(--zf-duration-fast) var(--zf-ease-fast);
}

.seg-btn:last-child {
  border-right: none;
}

.seg-btn:hover {
  background: var(--zf-bg-hover);
  color: var(--zf-text-primary);
}

.seg-btn.is-on {
  background: var(--zf-accent-ink);
  color: var(--zf-text-inverse);
  font-weight: var(--zf-weight-semibold);
}

.num-unit {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.num-unit__suffix,
.inline-text {
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
}

.chip-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.preset-chip {
  border: 1px solid var(--zf-border);
  background: var(--zf-bg-subtle);
  color: var(--zf-text-secondary);
  border-radius: var(--zf-radius-pill);
  padding: 2px 10px;
  font-size: var(--zf-text-xs);
  cursor: pointer;
}

.preset-chip:hover {
  border-color: var(--zf-brand-border);
  color: var(--zf-brand);
  background: var(--zf-brand-subtle);
}

.tag-editor {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--zf-space-2);
}

.tag-add-btn {
  border: 1px dashed var(--zf-border-strong);
  background: transparent;
  color: var(--zf-text-secondary);
  border-radius: var(--zf-radius-sm);
  padding: 3px 10px;
  font-size: var(--zf-text-xs);
  cursor: pointer;
}

.tag-add-btn:hover {
  border-color: var(--zf-brand);
  color: var(--zf-brand);
}

.rule-list {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
}

.rule-item {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
}

.rule-item__no {
  width: var(--zf-space-6);
  font-size: var(--zf-text-xs);
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-text-tertiary);
  font-variant-numeric: tabular-nums;
  flex-shrink: 0;
}

.rule-item__del {
  border: 1px solid transparent;
  background: transparent;
  color: var(--zf-text-tertiary);
  border-radius: var(--zf-radius-sm);
  width: 26px;
  height: 26px;
  font-size: var(--zf-text-lg);
  line-height: 1;
  cursor: pointer;
  flex-shrink: 0;
}

.rule-item__del:hover {
  color: var(--zf-danger-text);
  background: var(--zf-danger-bg);
}

.rule-add-btn {
  align-self: flex-start;
  border: 1px dashed var(--zf-border-strong);
  background: transparent;
  color: var(--zf-text-secondary);
  border-radius: var(--zf-radius-sm);
  padding: var(--zf-space-1) var(--zf-space-3);
  font-size: var(--zf-text-sm);
  cursor: pointer;
}

.rule-add-btn:hover {
  border-color: var(--zf-brand);
  color: var(--zf-brand);
}

.spec-aside {
  display: flex;
  flex-direction: column;
  gap: 14px;
  position: sticky;
  top: var(--zf-space-3);
}

.aside-card {
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-lg);
  padding: var(--zf-space-4);
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-3);
}

.aside-card__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-2);
}

.aside-card__head h3 {
  margin: 0;
  font-size: var(--zf-text-base);
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-text-primary);
}

.es-kpis {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--zf-space-2);
}

.diff-box {
  border: 1px solid var(--zf-brand-border);
  background: var(--zf-brand-subtle);
  border-radius: var(--zf-radius-md);
  padding: 10px var(--zf-space-3);
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
}

.diff-box__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-2);
  font-size: var(--zf-text-sm);
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-brand-deep);
  flex-wrap: wrap;
}

.diff-box__actions {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.diff-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-2);
  background: var(--zf-bg-surface);
  border-radius: var(--zf-radius-sm);
  padding: 6px var(--zf-space-2);
}

.diff-row__info {
  display: flex;
  flex-direction: column;
  gap: 1px;
  font-size: var(--zf-text-xs);
}

.diff-row__lbl {
  color: var(--zf-text-secondary);
}

.diff-row__vals em {
  font-style: normal;
  color: var(--zf-text-tertiary);
  text-decoration: line-through;
}

.diff-row__vals b {
  color: var(--zf-brand-deep);
}

.diff-match {
  font-size: var(--zf-text-sm);
  color: var(--zf-success-text);
  background: var(--zf-success-bg);
  border-radius: var(--zf-radius-sm);
  padding: 7px 10px;
}

.summary-list {
  margin: 0;
  padding-left: var(--zf-space-4);
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: var(--zf-text-sm);
  line-height: var(--zf-leading-normal);
  color: var(--zf-text-secondary);
}

.aside-empty {
  padding: var(--zf-space-4) var(--zf-space-2);
  text-align: center;
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--zf-space-2);
}

.aside-empty p {
  margin: 0;
}

.spec-empty {
  padding: var(--zf-space-12);
  text-align: center;
  color: var(--zf-text-secondary);
}

@media (max-width: 1080px) {
  .spec-layout {
    grid-template-columns: 1fr;
  }
  .spec-aside {
    position: static;
  }
}

@media (max-width: 640px) {
  .spec-row {
    grid-template-columns: 1fr;
    gap: 6px;
  }
}
</style>
