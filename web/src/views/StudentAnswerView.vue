<script setup lang="ts">
/**
 * 学生答题 H5（`/s/{publish_token}`）。
 *
 * ★★ 这个页面的用户是**中职学生，用手机**，所以三条硬约束：
 *
 *   1. **一屏一题**，不是整卷滚动。
 *      45 道题滚动到第 30 题时，学生会忘记自己哪些没答；
 *      一屏一题配合底部答题卡，随时能看到进度。
 *
 *   2. **选项按钮要够大**（≥ 48px 高）。
 *      手指点选，不是鼠标。小按钮会造成误选，
 *      而误选在考试里是直接丢分。
 *
 *   3. **不显示任何「答案对不对」的反馈**。
 *      作答期间不告诉学生对错（`answer_visibility` 由老师控制），
 *      否则先答的人可以把答案传出去。
 *
 * ★★ 三种状态要分清楚，不能混：
 *
 *     入口信息加载失败 / 令牌无效  → 死路，只给「重新扫码」
 *     未绑定                      → 显示绑定表单
 *     已绑定                      → 显示卷面
 *
 *   ★ 「已交卷」是第四种：学生绑定后进来会看到 `has_submitted=true`，
 *     这时要显示交卷成功页而不是卷面——否则他会重复作答，
 *     而后端会拒（`ASSIGNMENT_ALREADY_SUBMITTED`），体验很糟。
 */
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'

import { BusinessBranch } from '@/api/http'
import * as S from '@/api/student'
import type { AnswerPayload, StudentPaper, StudentQuestion } from '@/api/student'
import MathText from '@/components/MathText.vue'

const route = useRoute()
const token = computed(() => String(route.params.token ?? ''))

type Phase = 'loading' | 'error' | 'bind' | 'answering' | 'done'
const phase = ref<Phase>('loading')
const errorMsg = ref('')
const entry = ref<S.StudentEntry | null>(null)
const paper = ref<StudentPaper | null>(null)

// ── 绑定表单 ──
const bindForm = reactive({ student_no: '', name: '' })
const bindError = ref('')
const binding = ref(false)

// ── 作答 ──
/**
 * 一个小问的作答槽。
 *
 * ★ `value` 三态：`''` 未作答 / `'A'`·`'AC'` 选择题 / `true`·`false` 判断题。
 *   判断题不能用 `false` 表示「未答」—— `false` 是**有效答案**（判为错）。
 */
interface SubSlot {
  value: string | boolean
  blanks: string[]
  text: string
}

interface AnswerSlot {
  /** 选项题存卷面字母数组 */
  labels: string[]
  /** 填空题存逐空文本 */
  blanks: string[]
  /** 独立主观题原文 */
  text: string
  /** ★ 整题（材料 + N 个小问）逐问作答，键是小问序号 */
  subs: Record<number, SubSlot>
  /** ★ 本题累计作答用时（毫秒），不含切后台时间 */
  elapsedMs: number
}

const answers = reactive<Record<number, AnswerSlot>>({})
const index = ref(0)
const submitting = ref(false)
const savedTip = ref('')
const studentName = ref('')

// ── 配图缓存与放大预览 ──
const figureUrls = reactive<Record<number, string>>({})
const zoomImageUrl = ref('')
const cardOpen = ref(false)

// ── 交卷结果（按可见性策略返回） ──
const submitResult = ref<S.StudentResult | null>(null)
const resultLoading = ref(false)
const resultError = ref('')

// ── 倒计时 ──
const now = ref(Date.now())
let timer: number | undefined

// ── 每题计时 ──
/** 当前正在作答的卷面题号与进入时刻；切换题目时把停留时间结算到该题。 */
let activeSeq: number | null = null
let activeSince = 0
/** 页面隐藏时暂停计时（切后台不算作答时间）。 */
let hiddenAt = 0

function startTiming(seq: number): void {
  // 先结算上一题
  settleTiming()
  activeSeq = seq
  activeSince = Date.now()
}

function settleTiming(): void {
  if (activeSeq === null || activeSince <= 0) return
  const slot = answers[activeSeq]
  if (slot) {
    const hiddenMs = hiddenAt > 0 ? Date.now() - hiddenAt : 0
    slot.elapsedMs += Math.max(0, Date.now() - activeSince - hiddenMs)
  }
  activeSeq = null
  activeSince = 0
  hiddenAt = 0
}

const questions = computed<StudentQuestion[]>(() => paper.value?.items ?? [])
const current = computed<StudentQuestion | null>(
  () => questions.value[index.value] ?? null,
)
const total = computed(() => questions.value.length)
function isQuestionAnswered(q: StudentQuestion): boolean {
  const a = answers[q.sheet_seq]
  if (!a) return false
  // ★ 整题：任一小问有内容就算「答了」——不要求每问都答，
  //   学生可能确实只会第一问；未答的小问由判分按 0 分计并在明细里写明。
  const subs = q.sub_questions || []
  if (subs.length) {
    return subs.some((sq) => subHasAnswer(sq, a.subs[sq.no]))
  }
  if (S.isOptionType(q.type)) return a.labels.length > 0
  if (S.isFillBlankType(q.type)) return a.blanks.some((x) => x.trim() !== '')
  return a.text.trim() !== ''
}

const answeredCount = computed(
  () => questions.value.filter(isQuestionAnswered).length,
)

/** 一个小问是否已有作答内容。 */
function subHasAnswer(sq: S.StudentSubQuestion, slot?: SubSlot): boolean {
  if (!slot) return false
  if (sq.type === 'TRUE_FALSE') return typeof slot.value === 'boolean'
  if (S.isOptionType(sq.type)) return String(slot.value || '') !== ''
  if (sq.type === 'FILL_BLANK') return slot.blanks.some((x) => x.trim() !== '')
  return slot.text.trim() !== ''
}
const remain = computed(() => S.remainMs(paper.value?.end_at ?? '', now.value))
const timeText = computed(() => S.formatDuration(remain.value))
const overtime = computed(() => Boolean(paper.value) && remain.value <= 0)

/** 初始化每个空的作答槽位（避免模板里做可选链） */
function ensureSlots(): void {
  for (const q of questions.value) {
    if (!answers[q.sheet_seq]) {
      answers[q.sheet_seq] = {
        labels: [],
        blanks: S.isFillBlankType(q.type)
          ? new Array(S.countBlanks(q.stem_text || q.stem_html || '')).fill('')
          : [],
        text: '',
        subs: {},
        elapsedMs: 0,
      }
    }
    // ★ 整题：每个小问一个槽。按小问题型决定槽的形状 ——
    //   不给填空题建满空的 `blanks` 数组的话，学生看不到「第几空」，
    //   而判分是按空对位的。
    const slot = answers[q.sheet_seq]
    for (const sq of q.sub_questions || []) {
      if (slot.subs[sq.no]) continue
      slot.subs[sq.no] = {
        value: '',
        blanks: sq.type === 'FILL_BLANK'
          ? new Array(
            S.countBlanks(sq.stem_text || sq.stem_html || ''),
          ).fill('')
          : [],
        text: '',
      }
    }
  }
}

/** 断点续答：把后端回填的草稿写回本地作答槽。 */
function applyDrafts(): void {
  for (const q of questions.value) {
    const d = q.draft
    if (!d) continue
    const slot = answers[q.sheet_seq]
    if (!slot) continue
    if (Array.isArray(d.labels)) slot.labels = [...d.labels]
    if (Array.isArray(d.blanks)) {
      // 按空位对位回填，长度与本地槽一致（避免增删空导致错位）
      d.blanks.forEach((v, i) => {
        if (i < slot.blanks.length) slot.blanks[i] = v
      })
    }
    if (typeof d.text === 'string') {
      slot.text = d.text
    }
    if (d.subs) {
      for (const [noStr, sub] of Object.entries(d.subs)) {
        const no = Number(noStr)
        const target = slot.subs[no]
        if (!target || !sub) continue
        if (sub.value !== undefined) target.value = sub.value
        if (Array.isArray(sub.blanks)) target.blanks = [...sub.blanks]
        if (sub.text !== undefined) target.text = sub.text
      }
    }
    slot.elapsedMs = Number(d.elapsed_ms ?? 0)
  }
}

// ══════════════════════════════════════════════════
//  加载
// ══════════════════════════════════════════════════

async function load(): Promise<void> {
  phase.value = 'loading'
  errorMsg.value = ''
  try {
    entry.value = await S.getEntry(token.value)
  } catch (e) {
    phase.value = 'error'
    errorMsg.value =
      e instanceof Error ? e.message : '扫码链接无效或已失效'
    return
  }

  // 已有会话 → 直接取卷（刷新页面不该让学生重新绑定）
  if (S.studentSession.get(token.value)) {
    const ok = await loadPaper()
    if (ok) return
  }
  phase.value = 'bind'
}

async function loadPaper(): Promise<boolean> {
  try {
    paper.value = await S.getPaper(token.value)
    ensureSlots()
    applyDrafts()
    // ★ 后端会在绑定返回里带 `has_submitted`；这里再判一次，
    //   覆盖「绑定后离开、再回来」的情况。
    const st = paper.value.status
    if (st === 'SUBMITTED' || st === 'SCANNED' || st === 'GRADED') {
      phase.value = 'done'
      void loadResult()
      return true
    }
    if (st === 'NOT_STARTED' || st === 'IN_PROGRESS') {
      phase.value = 'answering'
      // 首题开始计时
      if (questions.value.length) startTiming(questions.value[0].sheet_seq)
      return true
    }
    phase.value = 'error'
    errorMsg.value = `任务当前状态为 ${st}，不能作答`
    return false
  } catch (e) {
    // 会话失效（换设备 / 服务端清了）→ 退回绑定
    S.studentSession.clear(token.value)
    if (e instanceof Error && e.message.includes('绑定')) {
      phase.value = 'bind'
      return false
    }
    phase.value = 'error'
    errorMsg.value = e instanceof Error ? e.message : '取卷面失败'
    return false
  }
}

/** 自动保存定时器（每 30 秒一次，静默保存）。 */
let autoSaveTimer: number | undefined

onMounted(async () => {
  await load()
  timer = window.setInterval(() => {
    now.value = Date.now()
  }, 1000)
  // ★ 定时自动保存草稿（30 秒），断网/切后台/强刷都不丢答案
  autoSaveTimer = window.setInterval(() => {
    if (phase.value === 'answering') void saveProgress(true)
  }, 30_000)
  document.addEventListener('visibilitychange', onVisibilityChange)
})

async function loadResult(): Promise<void> {
  resultLoading.value = true
  resultError.value = ''
  try {
    submitResult.value = await S.getResult(token.value)
  } catch (e) {
    submitResult.value = null
    resultError.value = e instanceof Error ? e.message : '获取成绩与解析失败'
  } finally {
    resultLoading.value = false
  }
}

watch(index, () => {
  window.scrollTo({ top: 0 })
})

function stemFigures(q: StudentQuestion): number[] {
  const ids: number[] = []
  for (const fig of q.figures || []) {
    const ap = String(fig.attach_point || '').toUpperCase()
    if (ap.startsWith('OPTION')) continue
    const aid = Number(fig.asset_id)
    if (Number.isFinite(aid) && aid > 0) ids.push(aid)
  }
  return ids
}

async function ensureQuestionFigures(q: StudentQuestion | null): Promise<void> {
  if (!q) return
  const ids = new Set<number>(stemFigures(q))
  for (const o of q.options || []) {
    if (o.image_asset_id) ids.add(o.image_asset_id)
  }
  for (const sq of q.sub_questions || []) {
    for (const o of sq.options || []) {
      if (o.image_asset_id) ids.add(o.image_asset_id)
    }
  }
  for (const aid of ids) {
    if (figureUrls[aid]) continue
    try {
      const blob = await S.getFigureBlob(token.value, aid)
      figureUrls[aid] = URL.createObjectURL(blob)
    } catch {
      /* 单张配图拉取失败不阻塞作答 */
    }
  }
}

// 切题时结算上一题用时、开始新题计时（覆盖所有切题入口）并懒加载本题配图
watch(
  [current, phase],
  () => {
    const q = current.value
    if (q && phase.value === 'answering') {
      startTiming(q.sheet_seq)
      void ensureQuestionFigures(q)
    }
  },
)

// 页面隐藏时暂停计时、回来继续（切后台不算作答时间）
function onVisibilityChange(): void {
  if (document.hidden) {
    hiddenAt = Date.now()
    // 切后台时静默保存一次草稿，防止学生直接关页丢失
    if (phase.value === 'answering') void saveProgress(true)
  } else {
    if (hiddenAt > 0 && activeSeq !== null) {
      // 把隐藏期间的时间从本题计时里剔除
      activeSince += Date.now() - hiddenAt
      hiddenAt = 0
    }
  }
}

onBeforeUnmount(() => {
  if (timer) window.clearInterval(timer)
  if (autoSaveTimer) window.clearInterval(autoSaveTimer)
  settleTiming()
  document.removeEventListener('visibilitychange', onVisibilityChange)
  for (const url of Object.values(figureUrls)) URL.revokeObjectURL(url)
})

// ══════════════════════════════════════════════════
//  绑定
// ══════════════════════════════════════════════════

async function handleBind(): Promise<void> {
  bindError.value = ''
  if (!bindForm.student_no.trim()) {
    bindError.value = '请输入学号'
    return
  }
  if (!bindForm.name.trim()) {
    bindError.value = '请输入姓名'
    return
  }
  binding.value = true
  try {
    const r = await S.bind(token.value, {
      student_no: bindForm.student_no.trim(),
      name: bindForm.name.trim(),
    })
    studentName.value = bindForm.name.trim()
    if (r.has_submitted) {
      phase.value = 'done'
      void loadResult()
      return
    }
    await loadPaper()
  } catch (e) {
    // ★ 学号不在名册是**业务分支**（HTTP 200 + code），
    //   用后端给的 message（那是一句能照着做的提示），
    //   不要自己编一句「绑定失败」。
    if (e instanceof BusinessBranch) {
      bindError.value = e.message
    } else {
      bindError.value = e instanceof Error ? e.message : '绑定失败'
    }
  } finally {
    binding.value = false
  }
}

// ══════════════════════════════════════════════════
//  作答
// ══════════════════════════════════════════════════

function pickOption(q: StudentQuestion, label: string): void {
  const a = answers[q.sheet_seq]
  if (!a) return
  if (S.isMultiSelect(q.type)) {
    const i = a.labels.indexOf(label)
    if (i >= 0) a.labels.splice(i, 1)
    else a.labels.push(label)
  } else {
    // 单选/判断：再点一次取消（学生会想「我点错了要取消」）
    a.labels = a.labels[0] === label ? [] : [label]
  }
}

function isPicked(q: StudentQuestion, label: string): boolean {
  return (answers[q.sheet_seq]?.labels ?? []).includes(label)
}

// ── 整题：逐问交互 ──

/** 当前这道题的小问（独立题为空数组）。 */
const currentSubs = computed<S.StudentSubQuestion[]>(
  () => current.value?.sub_questions || [],
)

/** 取某个小问的作答槽（没有就现建，避免模板里可选链满天飞）。 */
function subSlot(sq: S.StudentSubQuestion): SubSlot {
  const seq = current.value?.sheet_seq
  const a = seq ? answers[seq] : undefined
  if (!a) return { value: '', blanks: [], text: '' }
  if (!a.subs[sq.no]) {
    a.subs[sq.no] = { value: '', blanks: [], text: '' }
  }
  return a.subs[sq.no]
}

/** 点选小问的选项（多选可多选，单选/判断再点一次取消）。 */
function pickSubOption(
  sq: S.StudentSubQuestion, slot: SubSlot, label: string,
): void {
  if (S.isMultiSelect(sq.type)) {
    const set = new Set(String(slot.value || '').split('').filter(Boolean))
    if (set.has(label)) set.delete(label)
    else set.add(label)
    // ★ 字母序拼串：后端与判分侧都按字母序比对
    slot.value = [...set].sort().join('')
    return
  }
  slot.value = slot.value === label ? '' : label
}

function isSubPicked(slot: SubSlot, label: string): boolean {
  return String(slot.value || '').split('').includes(label)
}

/** 判断题小问：两个按钮。★ 再点一次取消（与选项题同手感）。 */
function pickSubTrueFalse(slot: SubSlot, v: boolean): void {
  slot.value = slot.value === v ? '' : v
}

function buildPayload(): AnswerPayload[] {
  const out: AnswerPayload[] = []
  for (const q of questions.value) {
    const a = answers[q.sheet_seq]
    if (!a) continue

    // ★★ 整题：把**已作答的小问**逐问提交。
    //   键是小问序号（不是界面顺序）—— 后端按序号对位判分，
    //   重排过的序号会把答案写到别的问上，而且不报错。
    const subs = q.sub_questions || []
    if (subs.length) {
      const payload: Record<string, S.SubAnswer> = {}
      for (const sq of subs) {
        const slot = a.subs[sq.no]
        if (!slot || !subHasAnswer(sq, slot)) continue
        if (sq.type === 'TRUE_FALSE') {
          payload[String(sq.no)] = { value: slot.value as boolean }
        } else if (S.isOptionType(sq.type)) {
          payload[String(sq.no)] = { value: String(slot.value) }
        } else if (sq.type === 'FILL_BLANK') {
          // ★ 空也照传：后端按「第 i 空」对位，中间留空不能把后面的空往前挤
          payload[String(sq.no)] = { blanks: slot.blanks.map((x) => x.trim()) }
        } else {
          payload[String(sq.no)] = { text: slot.text }
        }
      }
      // 一个小问都没答 → 不提交：提交空 subs 会让这道题看起来「已作答」
      if (Object.keys(payload).length) {
        out.push({ sheet_seq: q.sheet_seq, subs: payload })
      }
      continue
    }

    if (S.isOptionType(q.type)) {
      if (a.labels.length) {
        out.push({ sheet_seq: q.sheet_seq, labels: [...a.labels] })
      }
    } else if (S.isFillBlankType(q.type)) {
      if (a.blanks.some((x) => x.trim() !== '')) {
        out.push({
          sheet_seq: q.sheet_seq,
          // ★ 空也照传：后端按「第 i 空」对位，
          //   中间留空不能把后面的空往前挤。
          blanks: a.blanks.map((x) => x.trim()),
        })
      }
    } else {
      if (a.text.trim() !== '') {
        out.push({ sheet_seq: q.sheet_seq, text: a.text.trim() })
      }
    }
  }
  // ★ 统一附加每题累计用时（毫秒）
  for (const p of out) {
    p.elapsed_ms = answers[p.sheet_seq]?.elapsedMs ?? 0
  }
  return out
}

/** 保存进度（不交卷）。★ 断网/切后台时学生不会丢答案。
 *  @param silent true=自动保存（不弹提示、不显示 loading）
 */
async function saveProgress(silent = false): Promise<void> {
  if (submitting.value) return
  const payload = buildPayload()
  if (!payload.length) {
    if (!silent) ElMessage.info('还没有可保存的作答内容')
    return
  }
  if (!silent) submitting.value = true
  try {
    const r = await S.submit(token.value, payload, false)
    savedTip.value = r.draft_saved_at
      ? `草稿已保存于 ${new Date(r.draft_saved_at).toLocaleTimeString('zh-CN', { hour12: false })}`
      : `已保存 ${r.saved} 道题`
    if (r.failed && !silent) {
      ElMessage.warning(`${r.failed} 道题未能保存，请检查后重试`)
    }
  } catch (e) {
    if (!silent) ElMessage.error(e instanceof Error ? e.message : '保存失败')
  } finally {
    if (!silent) submitting.value = false
  }
}

async function handleSubmit(): Promise<void> {
  const unanswered = total.value - answeredCount.value
  try {
    await ElMessageBox.confirm(
      unanswered > 0
        ? `还有 ${unanswered} 道题未作答，确定交卷吗？\n交卷后不能修改。`
        : '确定交卷吗？交卷后不能修改。',
      '确认交卷',
      { confirmButtonText: '交卷', cancelButtonText: '再检查一下' },
    )
  } catch {
    return
  }
  submitting.value = true
  try {
    settleTiming()  // 把当前题的停留时间结算进去
    const r = await S.submit(token.value, buildPayload(), true)
    if (r.failed) {
      // ★★ 部分失败**不能**说「交卷成功」——学生会以为全交上了。
      await ElMessageBox.alert(
        `有 ${r.failed} 道题未能保存，请联系老师：\n` +
          r.errors.map((e) => `第 ${e.sheet_seq} 题：${e.error}`).join('\n'),
        '部分作答未保存',
        { confirmButtonText: '我知道了' },
      )
    }
    phase.value = 'done'
    void loadResult()
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '交卷失败')
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <div class="sa">
    <!-- ── 加载中 ── -->
    <div v-if="phase === 'loading'" class="sa__center">
      <p class="zf-muted">正在加载…</p>
    </div>

    <!-- ── 死路（令牌无效 / 状态不对）── -->
    <div v-else-if="phase === 'error'" class="sa__center">
      <div class="sa__err">!</div>
      <h2 class="sa__title">无法进入答题</h2>
      <p class="zf-muted sa__msg">{{ errorMsg }}</p>
      <p class="zf-dim sa__hint">请确认扫描的是老师最新发的二维码，或联系老师。</p>
    </div>

    <!-- ── 绑定身份 ── -->
    <div v-else-if="phase === 'bind'" class="sa__bind">
      <h1 class="sa__title">{{ entry?.title || '答题' }}</h1>

      <template v-if="entry && !entry.is_open && !entry.allow_late">
        <div class="sa__closed sa__closed--final">
          <b>本次作业已关闭</b>
          <div>
            答题时间：{{ new Date(entry.start_at).toLocaleString() }} –
            {{ new Date(entry.end_at).toLocaleString() }}
          </div>
          <div>现在无需填写学号姓名。如需补交，请联系老师重新开放。</div>
        </div>
      </template>

      <template v-else>
      <p class="zf-muted sa__msg">请输入学号与姓名，确认你的身份</p>

      <div v-if="entry && !entry.is_open" class="sa__closed">
        已过常规答题时间；老师允许迟交，仍可进入。
      </div>

      <div class="sa__form">
        <label class="sa__label">学号</label>
        <input
          v-model="bindForm.student_no"
          class="sa__input"
          autocomplete="off"
          placeholder="如 2026001"
        />
        <label class="sa__label">姓名</label>
        <input
          v-model="bindForm.name"
          class="sa__input"
          autocomplete="off"
          placeholder="如 张三"
        />
        <div v-if="bindError" class="sa__binderr">{{ bindError }}</div>
        <button
          class="sa__btn sa__btn--primary"
          :disabled="binding"
          @click="handleBind"
        >
          {{ binding ? '正在进入…' : '进入答题' }}
        </button>
      </div>
      </template>
    </div>

    <!-- ── 交卷完成 ── -->
    <div v-else-if="phase === 'done'" class="sa__done">
      <div class="sa__done-head">
        <div class="sa__ok">✓</div>
        <h2 class="sa__title">已交卷</h2>
        <p class="zf-muted sa__msg">
          {{ studentName ? studentName + '，' : '' }}你的作答已提交。
        </p>
      </div>

      <div v-if="resultLoading" class="sa__result-card">
        <p class="zf-dim" style="margin: 0">正在获取成绩与结果…</p>
      </div>

      <div v-else-if="resultError" class="sa__result-card">
        <p class="sa__binderr" style="margin: 0 0 10px">{{ resultError }}</p>
        <button class="sa__btn sa__btn--sm" @click="loadResult">重试</button>
      </div>

      <template v-else-if="submitResult">
        <div v-if="submitResult.show_score && submitResult.summary" class="sa__result-card">
          <template v-if="submitResult.summary.pending_grade || submitResult.summary.total_score === null">
            <b>等待批改出分</b>
            <p class="zf-dim" style="margin: 6px 0 0; font-size: var(--zf-text-xs)">
              满分 {{ submitResult.summary.max_score }} 分，待老师批改后即可查看成绩。
            </p>
          </template>
          <template v-else>
            <div class="sa__score-row">
              <span class="sa__score-big">{{ submitResult.summary.total_score }}</span>
              <span class="zf-dim">/ {{ submitResult.summary.max_score }} 分</span>
              <el-tag
                v-if="submitResult.summary.passed !== null"
                size="small"
                :type="submitResult.summary.passed ? 'success' : 'warning'"
              >
                {{ submitResult.summary.passed ? '已及格' : '待提高' }}
              </el-tag>
            </div>
            <p class="zf-dim" style="margin: 8px 0 0; font-size: var(--zf-text-xs)">
              对 {{ submitResult.summary.correct_count }} ·
              错 {{ submitResult.summary.wrong_count }} ·
              空 {{ submitResult.summary.blank_count }}
            </p>
          </template>
        </div>

        <p
          v-if="!submitResult.show_score && !submitResult.show_answer"
          class="zf-dim sa__hint"
          style="text-align: center"
        >
          成绩由老师批改后公布，可以关闭页面了。
        </p>

        <div
          v-if="(submitResult.show_score_detail || submitResult.show_answer) && submitResult.items.length"
          class="sa__review-list"
        >
          <div v-for="it in submitResult.items" :key="it.sheet_seq" class="sa__review-item">
            <div class="sa__review-top">
              <b>
                第 {{ it.sheet_seq }} 题 · {{ S.typeLabel(it.type) }}
                <el-tag
                  v-if="it.is_correct === true"
                  size="small"
                  type="success"
                  style="margin-left: 6px"
                >正确</el-tag>
                <el-tag
                  v-else-if="it.is_correct === false"
                  size="small"
                  type="danger"
                  style="margin-left: 6px"
                >错误</el-tag>
              </b>
              <span v-if="submitResult.show_score_detail" class="sa__review-score">
                {{ it.score ?? '—' }} / {{ it.max_score }} 分
              </span>
            </div>
            <MathText tag="div" class="sa__review-stem" :source="it.stem_text" />
            <p v-if="submitResult.show_answer && it.answer_text" class="sa__review-ans">
              参考答案：{{ it.answer_text }}
            </p>
            <p v-if="submitResult.show_answer && it.explanation_text" class="zf-dim sa__review-exp">
              解析：{{ it.explanation_text }}
            </p>
          </div>
        </div>
      </template>

      <p v-else class="zf-dim sa__hint" style="text-align: center">
        成绩由老师批改后公布，可以关闭页面了。
      </p>
    </div>

    <!-- ── 答题 ── -->
    <template v-else-if="phase === 'answering' && current">
      <header class="sa__bar">
        <button type="button" class="sa__barleft sa__bartrigger" @click="cardOpen = true">
          <span class="sa__prog">{{ index + 1 }} / {{ total }}</span>
          <span class="zf-dim">已答 {{ answeredCount }} ▾</span>
        </button>
        <div class="sa__barright" :class="{ 'sa__barright--urgent': remain < 300000 }">
          <span class="zf-dim">剩余</span> {{ timeText }}
        </div>
      </header>

      <div v-if="overtime" class="sa__overtime">
        已到截止时间，请立即交卷（老师可设置是否接受迟交）。
      </div>

      <main class="sa__q">
        <div class="sa__qmeta">
          <span class="sa__badge">{{ S.typeLabel(current.type) }}</span>
          <span class="zf-dim">{{ Number(current.score).toFixed(0) }} 分</span>
          <span v-if="S.isMultiSelect(current.type)" class="sa__multi">
            多选
          </span>
        </div>

        <MathText tag="div" class="sa__stem" :source="current.stem_html" />

        <!-- 题干配图 -->
        <div v-if="stemFigures(current).length" class="sa__figs">
          <img
            v-for="aid in stemFigures(current)"
            :key="aid"
            :src="figureUrls[aid]"
            alt="题目配图"
            class="sa__figimg"
            @click="figureUrls[aid] && (zoomImageUrl = figureUrls[aid])"
          />
        </div>

        <!-- ═════════ 整题（材料 + N 个小问）：逐问作答 ═════════
             ★★ 一整道题在卷面上只有一个答题区，但学生要**分问写**。
               原来这里只有一个大文本框（甚至没有输入框），学生交上去的
               作答里没有 `subs`，判分侧就只能整题交人工。 -->
        <div v-if="currentSubs.length" class="sa__subs">
          <div v-for="sq in currentSubs" :key="sq.no" class="sa__sub">
            <div class="sa__submeta">
              <span class="sa__subno">({{ sq.no }})</span>
              <span class="sa__badge">{{ S.typeLabel(sq.type) }}</span>
              <span class="zf-dim">{{ Number(sq.score).toFixed(0) }} 分</span>
            </div>
            <MathText
              tag="div"
              class="sa__substem"
              :source="sq.stem_html || sq.stem_text"
            />

            <!-- 判断题小问：两个按钮（A 正确 / B 错误） -->
            <div v-if="sq.type === 'TRUE_FALSE'" class="sa__opts">
              <button
                class="sa__opt"
                :class="{ 'sa__opt--on': subSlot(sq).value === true }"
                @click="pickSubTrueFalse(subSlot(sq), true)"
              >
                <span class="sa__optlabel">A</span>
                <span class="sa__opttext">正确</span>
              </button>
              <button
                class="sa__opt"
                :class="{ 'sa__opt--on': subSlot(sq).value === false }"
                @click="pickSubTrueFalse(subSlot(sq), false)"
              >
                <span class="sa__optlabel">B</span>
                <span class="sa__opttext">错误</span>
              </button>
            </div>

            <!-- 选择小问 -->
            <div v-else-if="S.isOptionType(sq.type)" class="sa__opts">
              <button
                v-for="o in sq.options"
                :key="o.position_label"
                class="sa__opt"
                :class="{ 'sa__opt--on': isSubPicked(subSlot(sq), o.position_label) }"
                @click="pickSubOption(sq, subSlot(sq), o.position_label)"
              >
                <span class="sa__optlabel">{{ o.sheet_label }}</span>
                <div class="sa__optbody">
                  <MathText
                    v-if="o.content_html || o.content_text"
                    class="sa__opttext"
                    :source="o.content_html || o.content_text"
                  />
                  <div v-if="o.image_asset_id && figureUrls[o.image_asset_id]" class="sa__optimg-wrap">
                    <img
                      :src="figureUrls[o.image_asset_id]"
                      alt="选项配图"
                      class="sa__optimg"
                    />
                    <span
                      role="button"
                      tabindex="0"
                      class="sa__optzoom"
                      @click.stop="zoomImageUrl = figureUrls[o.image_asset_id]"
                    >放大</span>
                  </div>
                </div>
              </button>
              <p v-if="!sq.options.length" class="sa__noopt">
                第 ({{ sq.no }}) 问没有选项数据，请联系老师
              </p>
            </div>

            <!-- 填空小问 -->
            <div v-else-if="sq.type === 'FILL_BLANK'" class="sa__blanks">
              <div
                v-for="(_, i) in subSlot(sq).blanks"
                :key="i"
                class="sa__blank"
              >
                <span class="sa__blankno">第 {{ i + 1 }} 空</span>
                <input
                  v-model="subSlot(sq).blanks[i]"
                  class="sa__input"
                  autocomplete="off"
                  :placeholder="`请输入第 ${i + 1} 空的答案`"
                />
              </div>
            </div>

            <!-- 主观小问（简答/计算/作图/分析） -->
            <div v-else class="sa__blanks">
              <textarea
                v-model="subSlot(sq).text"
                class="sa__textarea"
                rows="4"
                :placeholder="`请作答第 (${sq.no}) 问`"
              />
            </div>
          </div>
        </div>

        <!-- ═════════ 独立题：选项 / 填空 / 主观 ═════════ -->
        <template v-else>
          <!-- 选项题 -->
          <div v-if="S.isOptionType(current.type)" class="sa__opts">
            <button
              v-for="o in current.options"
              :key="o.position_label"
              class="sa__opt"
              :class="{ 'sa__opt--on': isPicked(current, o.position_label) }"
              @click="pickOption(current, o.position_label)"
            >
              <!-- ★ 显示 `sheet_label`（判断题印 T/F），提交 `position_label`（A/B 位置） -->
              <span class="sa__optlabel">{{ o.sheet_label }}</span>
              <div class="sa__optbody">
                <MathText
                  v-if="o.content_html || o.content_text"
                  class="sa__opttext"
                  :source="o.content_html || o.content_text"
                />
                <div v-if="o.image_asset_id && figureUrls[o.image_asset_id]" class="sa__optimg-wrap">
                  <img
                    :src="figureUrls[o.image_asset_id]"
                    alt="选项配图"
                    class="sa__optimg"
                  />
                  <span
                    role="button"
                    tabindex="0"
                    class="sa__optzoom"
                    @click.stop="zoomImageUrl = figureUrls[o.image_asset_id]"
                  >放大</span>
                </div>
              </div>
            </button>
            <p v-if="!current.options.length" class="sa__noopt">
              这道题没有选项数据，请联系老师（题号 {{ current.sheet_seq }}）
            </p>
          </div>

          <!-- 填空题 -->
          <div v-else-if="S.isFillBlankType(current.type)" class="sa__blanks">
            <div
              v-for="(_, i) in answers[current.sheet_seq]?.blanks ?? []"
              :key="i"
              class="sa__blank"
            >
              <span class="sa__blankno">第 {{ i + 1 }} 空</span>
              <input
                v-model="answers[current.sheet_seq].blanks[i]"
                class="sa__input"
                autocomplete="off"
                :placeholder="`请输入第 ${i + 1} 空的答案`"
              />
            </div>
          </div>

          <!-- 独立主观题（简答 / 计算 / 作图 / 论述 / 分析） -->
          <div v-else class="sa__blanks">
            <textarea
              v-model="answers[current.sheet_seq].text"
              class="sa__textarea"
              rows="5"
              placeholder="请输入你的解答过程或结论"
            />
          </div>
        </template>
      </main>

      <footer class="sa__foot">
        <button
          class="sa__btn"
          :disabled="index === 0"
          @click="index = Math.max(0, index - 1)"
        >
          上一题
        </button>
        <button
          class="sa__btn"
          @click="cardOpen = true"
        >
          答题卡 ({{ answeredCount }}/{{ total }})
        </button>
        <button
          v-if="index < total - 1"
          class="sa__btn sa__btn--primary"
          @click="index = Math.min(total - 1, index + 1)"
        >
          下一题
        </button>
        <button
          class="sa__btn"
          :class="{ 'sa__btn--primary': index === total - 1 }"
          :disabled="submitting"
          @click="handleSubmit"
        >
          交卷
        </button>
      </footer>

      <!-- ★ 答题卡弹层：随点随开，不沉在页面底部 -->
      <div v-if="cardOpen" class="sa__sheetmask" @click.self="cardOpen = false">
        <div class="sa__card sa__sheet">
          <div class="sa__cardhead">
            <span>答题卡</span>
            <span class="zf-dim">{{ answeredCount }}/{{ total }}</span>
            <button type="button" class="sa__closex" @click="cardOpen = false">关闭</button>
          </div>
          <div class="sa__grid">
            <button
              v-for="(q, i) in questions"
              :key="q.sheet_seq"
              class="sa__cell"
              :class="{
                'sa__cell--on': i === index,
                'sa__cell--done': isQuestionAnswered(q),
              }"
              @click="index = i; cardOpen = false"
            >
              {{ i + 1 }}
            </button>
          </div>
          <div class="sa__cardfoot">
            <span v-if="savedTip" class="zf-dim">{{ savedTip }}</span>
            <div style="display: flex; gap: 8px; margin-left: auto">
              <button
                class="sa__btn sa__btn--sm"
                :disabled="submitting"
                @click="saveProgress()"
              >
                保存进度
              </button>
              <button
                class="sa__btn sa__btn--sm sa__btn--primary"
                :disabled="submitting"
                @click="cardOpen = false; handleSubmit()"
              >
                交卷
              </button>
            </div>
          </div>
        </div>
      </div>
    </template>

    <!-- 配图全屏预览 -->
    <div v-if="zoomImageUrl" class="sa__zoom" @click.self="zoomImageUrl = ''">
      <button type="button" class="sa__zoom-close" @click="zoomImageUrl = ''">关闭</button>
      <img :src="zoomImageUrl" alt="放大预览" />
    </div>
  </div>
</template>

<style scoped>
/* ★ 学生端是**手机优先**：所有尺寸按手指操作定，
   触控目标不小于 48px。 */
.sa {
  min-height: 100vh;
  background: var(--zf-bg-page);
  padding-bottom: 84px; /* 给底部固定栏留位置 */
}
.sa__bartrigger {
  background: none;
  border: 0;
  padding: 0;
  font: inherit;
  color: inherit;
  display: inline-flex;
  align-items: center;
  gap: 8px;
  cursor: pointer;
}

.sa__center,
.sa__bind {
  max-width: 420px;
  margin: 0 auto;
  padding: 48px var(--zf-space-5);
  text-align: center;
}
.sa__bind {
  text-align: left;
}

.sa__title {
  margin: var(--zf-space-3) 0 var(--zf-space-1);
  font-size: var(--zf-text-xl);
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-text-primary);
}
.sa__msg {
  margin: 0;
  font-size: var(--zf-text-sm);
  line-height: var(--zf-leading-loose);
}
.sa__hint {
  margin-top: var(--zf-space-3);
  font-size: var(--zf-text-xs);
  line-height: var(--zf-leading-loose);
}

.sa__err,
.sa__ok {
  width: 56px;
  height: 56px;
  margin: 0 auto;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 26px;
  font-weight: var(--zf-weight-semibold);
}
.sa__err {
  background: var(--zf-danger-bg);
  color: var(--zf-danger);
}
.sa__ok {
  background: var(--zf-success-bg);
  color: var(--zf-success);
}

.sa__closed {
  margin: var(--zf-space-4) 0;
  padding: var(--zf-space-3);
  border-radius: var(--zf-radius-md);
  background: var(--zf-warning-bg);
  color: var(--zf-warning);
  font-size: var(--zf-text-xs);
  line-height: var(--zf-leading-loose);
}
.sa__closed--final {
  display: grid;
  gap: 6px;
  margin: 20px 0;
  padding: 20px;
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-xl);
  background: var(--zf-bg-surface);
  color: var(--zf-text-primary);
  font-size: var(--zf-text-sm);
  line-height: 1.7;
}
.sa__closed--final b { font-size: 18px; }

.sa__form {
  margin-top: var(--zf-space-5);
}
.sa__label {
  display: block;
  margin: var(--zf-space-4) 0 var(--zf-space-1);
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
}
/* ★ 输入框 52px：手指点得准 */
.sa__input {
  width: 100%;
  height: 52px;
  padding: 0 var(--zf-space-4);
  font-size: 16px; /* ★ ≥16px 否则 iOS 聚焦时会自动放大页面 */
  border: 1px solid var(--zf-border-strong);
  border-radius: var(--zf-radius-sm);
  background: var(--zf-bg-surface);
  color: var(--zf-text-primary);
  outline: none;
  box-sizing: border-box;
}
.sa__input:focus {
  border-color: var(--zf-brand);
  box-shadow: 0 0 0 3px var(--zf-brand-subtle);
}
.sa__binderr {
  margin-top: var(--zf-space-3);
  padding: var(--zf-space-2) var(--zf-space-3);
  border-radius: var(--zf-radius-sm);
  background: var(--zf-danger-bg);
  color: var(--zf-danger);
  font-size: var(--zf-text-xs);
  line-height: var(--zf-leading-normal);
}

.sa__btn {
  min-height: 52px;
  padding: 0 var(--zf-space-5);
  border: 1px solid var(--zf-border-strong);
  border-radius: var(--zf-radius-sm);
  background: var(--zf-bg-surface);
  color: var(--zf-text-primary);
  font-size: 16px;
  cursor: pointer;
}
.sa__btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
.sa__btn--primary {
  background: var(--zf-brand);
  border-color: var(--zf-brand);
  color: var(--zf-text-inverse);
}
.sa__btn--sm {
  min-height: 40px;
  font-size: var(--zf-text-sm);
  padding: 0 var(--zf-space-4);
}
.sa__form .sa__btn {
  width: 100%;
  margin-top: var(--zf-space-5);
}

/* ── 顶部信息条 ── */
.sa__bar {
  position: sticky;
  top: 0;
  z-index: 5;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: var(--zf-space-3) var(--zf-space-4);
  background: color-mix(in srgb, var(--zf-bg-surface) 94%, transparent);
  backdrop-filter: blur(8px);
  border-bottom: 1px solid var(--zf-border);
}
.sa__barleft,
.sa__barright {
  display: flex;
  align-items: baseline;
  gap: var(--zf-space-2);
  font-size: var(--zf-text-sm);
}
.sa__prog {
  font-weight: var(--zf-weight-semibold);
  font-size: var(--zf-text-md);
}
.sa__barright {
  font-variant-numeric: tabular-nums;
}
.sa__barright--urgent {
  color: var(--zf-danger);
  font-weight: var(--zf-weight-semibold);
}
.sa__overtime {
  padding: var(--zf-space-3) var(--zf-space-4);
  background: var(--zf-danger-bg);
  color: var(--zf-danger);
  font-size: var(--zf-text-sm);
}

/* ── 题目区（手机满宽、平板/桌面限宽居中卡片） ── */
.sa__q {
  max-width: 680px;
  margin: var(--zf-space-4) auto;
  padding: var(--zf-space-5) var(--zf-space-5);
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-xl);
  box-shadow: var(--zf-shadow-xs);
}
@media (max-width: 680px) {
  .sa__q {
    margin: 0;
    border: 0;
    border-radius: 0;
    box-shadow: none;
    padding: var(--zf-space-5) var(--zf-space-4);
  }
}
.sa__qmeta {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  margin-bottom: var(--zf-space-3);
  font-size: var(--zf-text-xs);
}
.sa__badge {
  padding: 2px var(--zf-space-2);
  border-radius: var(--zf-radius-xs);
  background: var(--zf-brand-subtle);
  color: var(--zf-brand);
}
.sa__multi {
  padding: 2px var(--zf-space-2);
  border-radius: var(--zf-radius-xs);
  background: var(--zf-warning-bg);
  color: var(--zf-warning);
}
.sa__stem {
  font-size: 17px;
  line-height: 1.75;
  color: var(--zf-text-primary);
  word-break: break-word;
}
/* 题干里的选项文本（题库把 A.xxx B.xxx 混在题干里）*/
.sa__stem :deep(p) {
  margin: 0 0 var(--zf-space-3);
}

.sa__opts {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-3);
  margin-top: var(--zf-space-5);
}
/* ★ 选项按钮：高 ≥ 56px，整行可点 */
.sa__opt {
  display: flex;
  align-items: flex-start;
  gap: var(--zf-space-3);
  width: 100%;
  min-height: 56px;
  padding: var(--zf-space-3) var(--zf-space-4);
  text-align: left;
  border: 1.5px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-surface);
  font-size: 16px;
  line-height: 1.6;
  cursor: pointer;
  transition: border-color 0.12s, background 0.12s;
}
.sa__opt--on {
  border-color: var(--zf-brand);
  background: var(--zf-brand-subtle);
}
.sa__optlabel {
  flex: none;
  width: 26px;
  height: 26px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--zf-bg-hover);
  font-weight: var(--zf-weight-semibold);
  font-size: var(--zf-text-sm);
}
.sa__opt--on .sa__optlabel {
  background: var(--zf-brand);
  color: var(--zf-text-inverse);
}
.sa__opttext {
  flex: 1;
  word-break: break-word;
}
/* 选项数据缺失时的兜底提示（不该出现；出现说明题目数据有问题） */
.sa__noopt {
  color: var(--zf-text-tertiary, #909399);
  font-size: var(--zf-text-sm, 13px);
}

.sa__blanks {
  margin-top: var(--zf-space-5);
}

/* ── 整题：逐小问作答 ── */
.sa__subs {
  margin-top: var(--zf-space-4);
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-5);
}
.sa__sub {
  padding: var(--zf-space-3);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
}
.sa__submeta {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  margin-bottom: var(--zf-space-2);
  font-size: var(--zf-text-xs);
}
.sa__subno {
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-text-primary);
}
.sa__substem {
  font-size: 16px;
  line-height: 1.7;
  word-break: break-word;
}
/* 主观小问的作答框：手机上要够大，否则学生写不了几步 */
.sa__textarea {
  width: 100%;
  box-sizing: border-box;
  padding: var(--zf-space-2);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-sm);
  background: var(--zf-bg-surface);
  color: var(--zf-text-primary);
  font-size: 16px;
  line-height: 1.6;
  resize: vertical;
}
.sa__textarea:focus {
  outline: none;
  border-color: var(--zf-brand);
}
.sa__blank {
  margin-bottom: var(--zf-space-4);
}
.sa__blankno {
  display: block;
  margin-bottom: var(--zf-space-1);
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}

/* ── 底部按钮（固定）── */
.sa__foot {
  position: fixed;
  left: 0;
  right: 0;
  bottom: 0;
  z-index: 6;
  display: flex;
  gap: var(--zf-space-2);
  padding: var(--zf-space-3) var(--zf-space-4) calc(var(--zf-space-3) + env(safe-area-inset-bottom));
  background: var(--zf-bg-surface);
  border-top: 1px solid var(--zf-border);
}
.sa__foot .sa__btn {
  flex: 1;
}

/* ── 答题卡 ── */
.sa__card {
  margin: var(--zf-space-5) var(--zf-space-4);
  padding: var(--zf-space-4);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-surface);
}
.sa__cardhead,
.sa__cardfoot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: var(--zf-text-sm);
}
.sa__cardfoot {
  margin-top: var(--zf-space-3);
}
.sa__grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(44px, 1fr));
  gap: var(--zf-space-2);
  margin-top: var(--zf-space-3);
}
.sa__cell {
  height: 44px;
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-sm);
  background: var(--zf-bg-surface);
  font-size: var(--zf-text-sm);
  font-variant-numeric: tabular-nums;
  cursor: pointer;
}
.sa__cell--done {
  background: var(--zf-success-bg);
  border-color: var(--zf-success);
  color: var(--zf-success);
}
.sa__cell--on {
  outline: 2px solid var(--zf-brand);
  outline-offset: 1px;
  font-weight: var(--zf-weight-semibold);
}

.sa__figs {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
  margin-top: var(--zf-space-3);
}
.sa__figimg {
  max-width: 100%;
  max-height: 280px;
  object-fit: contain;
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-sm);
  background: #fff;
  cursor: zoom-in;
}
.sa__optbody {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.sa__optimg-wrap {
  position: relative;
  display: inline-block;
  align-self: flex-start;
}
.sa__optimg {
  max-width: 100%;
  max-height: 160px;
  object-fit: contain;
  display: block;
  border-radius: var(--zf-radius-xs);
}
.sa__optzoom {
  position: absolute;
  right: 4px;
  bottom: 4px;
  padding: 2px 6px;
  border-radius: var(--zf-radius-xs);
  background: rgba(15, 23, 42, 0.72);
  color: #fff;
  font-size: 11px;
  line-height: 1.4;
}
.sa__sheetmask {
  position: fixed;
  inset: 0;
  z-index: 50;
  background: rgba(15, 23, 42, 0.45);
  display: flex;
  align-items: flex-end;
  justify-content: center;
}
.sa__sheet {
  width: 100%;
  max-width: 680px;
  margin: 0;
  border-radius: var(--zf-radius-xl) var(--zf-radius-xl) 0 0;
  max-height: 76vh;
  overflow-y: auto;
  padding-bottom: calc(var(--zf-space-4) + env(safe-area-inset-bottom));
}
.sa__closex {
  border: 0;
  background: none;
  color: var(--zf-brand);
  font-size: var(--zf-text-sm);
  cursor: pointer;
}
.sa__zoom {
  position: fixed;
  inset: 0;
  z-index: 99;
  background: rgba(0, 0, 0, 0.85);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 16px;
}
.sa__zoom-close {
  position: fixed;
  top: 16px;
  right: 16px;
  z-index: 100;
  padding: 6px 14px;
  border: 1px solid rgba(255, 255, 255, 0.35);
  border-radius: var(--zf-radius-pill);
  background: rgba(15, 23, 42, 0.75);
  color: #fff;
  font-size: var(--zf-text-sm);
  cursor: pointer;
}
.sa__zoom img {
  max-width: 100%;
  max-height: 100%;
  object-fit: contain;
}

.sa__done {
  max-width: 560px;
  margin: 0 auto;
  padding: 36px var(--zf-space-4);
}
.sa__done-head {
  text-align: center;
  margin-bottom: var(--zf-space-5);
}
.sa__result-card {
  padding: var(--zf-space-4);
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-lg);
  margin-bottom: var(--zf-space-4);
}
.sa__score-row {
  display: flex;
  align-items: baseline;
  gap: var(--zf-space-2);
}
.sa__score-big {
  font-size: 32px;
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-brand);
  font-variant-numeric: tabular-nums;
}
.sa__review-list {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-3);
}
.sa__review-item {
  padding: var(--zf-space-3) var(--zf-space-4);
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
}
.sa__review-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: var(--zf-text-sm);
  margin-bottom: 6px;
}
.sa__review-score {
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-brand);
}
.sa__review-stem {
  margin: 0 0 6px;
  font-size: var(--zf-text-sm);
  line-height: 1.6;
}
.sa__review-ans {
  margin: 0 0 4px;
  font-size: var(--zf-text-sm);
  color: var(--zf-success);
}
.sa__review-exp {
  margin: 0;
  font-size: var(--zf-text-xs);
  line-height: 1.5;
}
</style>
