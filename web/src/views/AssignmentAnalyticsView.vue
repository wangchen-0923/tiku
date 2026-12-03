<script setup lang="ts">
/**
 * 学情分析（`/assignments/:id/analytics`）。
 *
 * ★★ 这个页面最重要的设计约束（直接来自设计文档 11.2）：
 *
 *     **`mastery` 低不代表没掌握——可能只是样本不足。**
 *
 *   所以热力图不按「掌握度」上色，而是按 **(掌握度, 置信度)** 二元组：
 *
 *     置信度够  →  按掌握度分档上色（这是结论）
 *     置信度不足 →  灰格「数据不足」（这不是结论）
 *
 *   只按掌握度上色会让「只考过 1 次答错」的格子显示成深红，
 *   老师会以为全班这个知识点都很差。
 *
 *   `weak-nodes` 端点已经把这个判断做成了 `verdict`，
 *   所以薄弱点清单必须显示「要补练」/「要再测」而不是只显示掌握度。
 *
 * ★★ 第二个约束：**`calc_version` 必须显示**。
 *   换掌握度算法后新旧值不可比；不显示版本号，
 *   老师会拿两个口径的数据做对比。
 */
import { ElMessage } from 'element-plus'
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import * as A from '@/api/analytics'
import * as ET from '@/api/errorTags'
import * as G from '@/api/grading'
import { downloadBlob } from '@/api/sheet'
import { useAssignmentStore } from '@/stores/assignment'
import EmptyState from '@/components/ui/EmptyState.vue'
import PageHeader from '@/components/ui/PageHeader.vue'

const route = useRoute()
const router = useRouter()
const store = useAssignmentStore()

const id = computed(() => Number(route.params.id))

const heat = ref<A.HeatmapResult | null>(null)
const errors = ref<A.QuestionError[]>([])
const tags = ref<A.ErrorTagRow[]>([])
/**
 * 待核实线索（AI 判了、没人确认）。
 *
 * ★★ 与上面的 `tags` 是**两张表、两个来源、两种语义**：
 *
 *     `tags`  正式统计：老师确认过的 + 空白未答  → 可以写进报告
 *     `pend`  待办清单：AI 判的，**零人确认**    → 只作线索
 *
 *   所以页面上分成两张表，**绝不相加**。加起来的那一刻，
 *   「AI 准确率」就变成了既成事实，而没有人核对过它。
 */
const pend = ref<ET.ErrorTagCandidates | null>(null)
const pendLoading = ref(false)
/** 批量判定的 loading（一次最多 60 条，可能几十秒）。 */
const judging = ref(false)
/** 正在提交确认的那条（禁用它的按钮，避免连点两次确认两个不同结论）。 */
const busyId = ref<number | null>(null)
/** 改判对话框。`null` = 关着。 */
const fix = ref<{
  row: ET.ErrorTagCandidate
  tags: string[]
  /** 老师的备注。★ 别与 `row.note`（AI 的依据）混用 —— 同名不同义。 */
  remark: string
} | null>(null)
const dist = ref<A.Distribution | null>(null)
/**
 * 评分明细（只用来算卷面满分，不在界面上展示）。
 *
 * ★ 学情页不需要展示逐题评分——那是批改工作台的职责。
 *   但直方图的档宽需要卷面满分，而 `max_score` 只在评分记录里。
 */
const allScores = ref<G.ScoreRow[]>([])
/** ★ 试卷测量指标（难度 / 区分度 / 信度 / 内容效度） */
const measure = ref<A.MeasurementReport | null>(null)
const loading = ref(false)
const error = ref('')

/**
 * 班级历次作业（考试条 + 需要关注）。
 *
 * ★ 独立请求、独立 loading：考试条挂了**不能**拖垮主报告 ——
 *   老师真正要看的是这场考试的分数分布与能力矩阵。
 */
const ex = ref<A.ClassroomExams | null>(null)
const exLoading = ref(false)

/**
 * 总览态（跨考试视角）。
 *
 * ★ 用 query 而不是单独路由：切回单次视图**不丢上下文**，
 *   而且「总览」本来就属于这个页面，不是另一个页面。
 */
const isOverview = computed(() => route.query.view === 'overview')

async function loadExams(): Promise<void> {
  const cid = store.detail?.classroom_id
  if (!cid) return
  exLoading.value = true
  try {
    ex.value = await A.classroomExams(cid, id.value)
  } catch (e) {
    ElMessage.warning(e instanceof Error ? e.message : '考试条加载失败')
  } finally {
    exLoading.value = false
  }
  // ★ 当前那一场可能在横向滚动区的右侧看不见，必须主动滚到中间。
  //   打开学情页却看不出「我现在在看哪一场」，比没有考试条更糟。
  await nextTick()
  const strip = document.querySelector('.exstrip') as HTMLElement | null
  const on = strip?.querySelector('.excard.on') as HTMLElement | null
  if (strip && on) {
    strip.scrollLeft = on.offsetLeft - strip.clientWidth / 2 + on.clientWidth / 2
  }
}

/**
 * 考试卡按**最近在前**渲染。
 *
 * ★ 接口给的是正序（走势折线要时间轴），这里反转给的是「老师找哪一场」的心智：
 *   绝大多数时候他要点的是最近那次，正序意味着每次都要往右滚到底。
 */
const examCards = computed(() => [...(ex.value?.exams ?? [])].reverse())

/** 点考试卡：当前这场 → 回到单次视图；其他 → 跳到那场 */
function gotoExam(aid: number): void {
  if (aid === id.value) {
    void router.replace({ query: {} })
    return
  }
  void router.push({ name: 'AssignmentAnalytics', params: { id: aid } })
}

function gotoOverview(): void {
  void router.replace({ query: { view: 'overview' } })
}

/** 得分率差 → 「↑3.2」/「↓1.4」（百分点，不是百分比） */
function deltaText(d: number): string {
  return `${d >= 0 ? '↑' : '↓'}${Math.abs(d * 100).toFixed(1)}`
}

// ── 走势折线（总览态）──
// ★ 手写 SVG 而不是引图表库：只有一个折线，为它引一套图表依赖不值得；
//   而且这里要严格按 `--zf-*` 变量上色，图表库反而要覆盖一堆默认样式。
/**
 * 折线视口。
 *
 * ★ 宽度取 1400 而不是 1000：容器实际约 1390px，`viewBox` 宽度接近它时
 *   缩放比接近 1，SVG 里的 `text` 几乎不被拉伸。
 *   之前用 1000 宽 + `preserveAspectRatio="none"`，文字被横向拉宽 1.4 倍，
 *   「67%」这种数字明显变形 —— 而变形在缩略图上很难发现。
 */
const ovW = 1400
const ovH = 130
const ovPadL = 44
const ovPadR = 20
const ovPadT = 16

/** 只画**有成绩**的考试：没录分的那场没有点，不是 0 分 */
const ovExams = computed(() =>
  (ex.value?.exams ?? []).filter((e) => e.mean_rate !== null),
)

const ovPoints = computed(() => {
  const list = ovExams.value
  if (!list.length) return []
  const step = list.length > 1
    ? (ovW - ovPadL - ovPadR) / (list.length - 1)
    : 0
  return list.map((e, i) => ({
    x: ovPadL + step * i,
    y: ovPadT + (ovH - ovPadT) * (1 - (e.mean_rate as number)),
    label: `${Math.round((e.mean_rate as number) * 100)}%`,
    date: e.date.slice(5),
    current: e.is_current,
  }))
})

const ovLine = computed(() =>
  ovPoints.value.map((p) => `${p.x},${p.y}`).join(' '),
)

const ovGrid = computed(() =>
  [0, 50, 100].map((v) => ({
    v,
    y: ovPadT + (ovH - ovPadT) * (1 - v / 100),
  })),
)

/**
 * 「需要关注」为空时的文案。
 *
 * ★★ 三种情况是**三种不同的事实**，不能合并成「暂无数据」：
 *   考 1 次  → 样本不够，看不出来
 *   考 2 次  → 能看进步与不及格，连续退步还看不出
 *   考 ≥3 次 → 真的没有需要关注的人
 *   合并成一句「暂无」，老师就不会再回来看。
 */
const watchEmptyText = computed(() => {
  const n = ovExams.value.length
  if (n < 2) return `至少要考两次才能看出来。这个班目前有 ${n} 次有成绩的考试。`
  if (n < 3) {
    return '考两次能看出「进步」与「连续不及格」；连续退步要至少考三次才看得出来。'
  }
  return '没有需要关注的学生 —— 没有连续退步、也没有反复不及格的人。'
})
const minAnswered = ref(2)

/** 选中的学生（默认第一个），用于「个人学情」面板 */
const picked = ref<number | undefined>(undefined)
const mastery = ref<A.MasteryResult | null>(null)
const weak = ref<A.WeakNodesResult | null>(null)
const detailLoading = ref(false)

/**
 * 直方图的满分基准。
 *
 * ★ 用**卷面满分**定档宽，不用 `max(scores)`：
 *   后者会把「全班最高 12 分（满分 100）」放大成满格，
 *   看起来像考得不错。
 *
 * ★ 卷面满分 = **每题满分之和**（每题对所有人相同）。
 *   不读 `paper.total_score`——试卷快照与卷面题在小改后可能不同步，
 *   而这里的数据就来自真实的评分记录，自洽。
 */
const fullScore = computed(() => {
  const seen = new Map<number, number>()
  for (const r of allScores.value) {
    seen.set(r.paper_item_id, Number(r.max_score || 0))
  }
  let sum = 0
  for (const v of seen.values()) sum += v
  return sum > 0 ? sum : 100
})

const bins = computed(() =>
  A.histogram(dist.value?.scores ?? [], fullScore.value, 10),
)
const maxBin = computed(() =>
  Math.max(1, ...bins.value.map((b) => b.count)),
)

/**
 * 学生 id → 姓名 / 学号。
 *
 * ★★ 2026-10-17 修：优先用**接口返回的 `student_list`**。
 *   原来只查 `store.students`（= **本次任务**的名单），而热力图是按
 *   **班级** 查的（全班 45 人）——两者集合不同，名单外的学生
 *   一律显示成 `#123`。现在名字由接口给，不再依赖别处的名单。
 */
const studentIndex = computed(() => {
  const m = new Map<number, A.HeatmapStudent>()
  for (const s of heat.value?.student_list ?? []) m.set(s.student_id, s)
  return m
})

const nameOf = (sid: number): string =>
  studentIndex.value.get(sid)?.student_name
  || store.students.find((s) => s.student_id === sid)?.student_name
  || `#${sid}`

const noOf = (sid: number): string =>
  studentIndex.value.get(sid)?.student_no
  || store.students.find((s) => s.student_id === sid)?.student_no
  || ''

/** 热力图单元格查表：`${node}@${student}` */
const cellMap = computed(() => {
  const m = new Map<string, A.HeatmapCell>()
  for (const c of heat.value?.cells ?? []) {
    m.set(`${c.node_id}@${c.student_id}`, c)
  }
  return m
})

function bandClass(
  nodeId: number,
  sid: number,
): string {
  const c = cellMap.value.get(`${nodeId}@${sid}`)
  if (!c) return 'cell cell--none'
  const b = A.masteryBand(
    c.mastery,
    c.confidence,
    heat.value?.min_confidence ?? 0.5,
  )
  return `cell cell--${b}`
}

const heatCursor = ref({ row: 0, col: 0 })

function heatTabIndex(row: number, col: number): number {
  return heatCursor.value.row === row && heatCursor.value.col === col ? 0 : -1
}

function focusHeatCell(row: number, col: number): void {
  const rows = heat.value?.nodes.length ?? 0
  const cols = heat.value?.students.length ?? 0
  if (!rows || !cols) return
  const next = {
    row: Math.min(rows - 1, Math.max(0, row)),
    col: Math.min(cols - 1, Math.max(0, col)),
  }
  heatCursor.value = next
  void nextTick(() => {
    const el = document.querySelector<HTMLButtonElement>(
      `.heat__cell[data-row="${next.row}"][data-col="${next.col}"]`,
    )
    el?.focus()
  })
}

function onHeatKey(e: KeyboardEvent, row: number, col: number): void {
  const delta: Record<string, [number, number]> = {
    ArrowUp: [-1, 0],
    ArrowDown: [1, 0],
    ArrowLeft: [0, -1],
    ArrowRight: [0, 1],
    Home: [0, -9999],
    End: [0, 9999],
  }
  const d = delta[e.key]
  if (!d) return
  e.preventDefault()
  if (e.key === 'Home') {
    focusHeatCell(row, 0)
  } else if (e.key === 'End') {
    focusHeatCell(row, (heat.value?.students.length ?? 1) - 1)
  } else {
    focusHeatCell(row + d[0], col + d[1])
  }
}

function cellTitle(nodeId: number, sid: number): string {
  const c = cellMap.value.get(`${nodeId}@${sid}`)
  if (!c) return `${nameOf(sid)}：没有数据`
  const b = A.masteryBand(
    c.mastery,
    c.confidence,
    heat.value?.min_confidence ?? 0.5,
  )
  return (
    `${nameOf(sid)} · ${A.BAND_LABEL[b]}\n` +
    `掌握度 ${(c.mastery * 100).toFixed(0)}%  ` +
    `置信度 ${(c.confidence * 100).toFixed(0)}%  ` +
    `作答 ${c.answered_count} 次`
  )
}

async function loadDetail(sid: number): Promise<void> {
  detailLoading.value = true
  try {
    const [m, w] = await Promise.all([
      A.getStudentMastery(sid),
      A.getWeakNodes(sid),
    ])
    mastery.value = m
    weak.value = w
  } catch {
    mastery.value = null
    weak.value = null
  } finally {
    detailLoading.value = false
  }
}

// ══════════════════════════════════════════════════
//  ★ 题目分析（21 文档任务四）
// ══════════════════════════════════════════════════

const tab = ref<'overview' | 'items'>('overview')
const itemAnalysis = ref<A.ItemAnalysisResult | null>(null)
const itemLoading = ref(false)

// ★ 学情摘要（3 条结论 + 3 条建议 + 干扰项错因）：
//   只做展示，不参与判分；每条结论都带依据，教师可核对。
const summary = ref<A.StudySummary | null>(null)

async function loadSummary(): Promise<void> {
  try {
    summary.value = await A.getStudySummary(id.value)
  } catch {
    // 摘要失败不影响主报告（成绩可能还没出来）
    summary.value = null
  }
}

/**
 * 逐题指标。
 *
 * @param refresh `true` = 现算并落库（老师点了「重新计算」）；
 *   `false` = 读上一次的快照。
 */
async function loadItems(refresh: boolean): Promise<void> {
  itemLoading.value = true
  try {
    itemAnalysis.value = await A.getItemAnalysis(id.value, refresh)
  } catch (e) {
    // ★ 不覆盖整页的 `error`：题目分析算不出来（比如还没成绩）
    //   不该让「热力图/分布」整页报错。
    ElMessage.warning(e instanceof Error ? e.message : '题目分析加载失败')
    itemAnalysis.value = null
  } finally {
    itemLoading.value = false
  }
}

async function downloadItems(): Promise<void> {
  try {
    const blob = await A.exportItemAnalysis(id.value)
    downloadBlob(blob, `题目分析-${id.value}.csv`)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '导出失败')
  }
}

/** 区分度差的行淡红：一眼看出「白占卷面」的题。 */
function itemRowClass({ row }: { row: A.ItemStatRow }): string {
  if (!row.sample_sufficient) return 'row-muted'
  if (row.d !== null && row.d < 0.2) return 'row-bad'
  return ''
}

/**
 * 这道整题的小问里，有没有「缺明细」的份。
 *
 * ★ 只给整题总分的那部分学生在小问上没有记录，各问样本会比整题少。
 *   界面必须把这件事说出来：否则老师看到「样本 8」会以为只有 8 人
 *   做这道题，实际是另外 37 人只给了一个总分。
 */
function subHasMissing(row: A.ItemStatRow): boolean {
  return (row.sub_items || []).some((s) => s.missing > 0)
}

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const [h, e, t, d, sc, ms] = await Promise.all([
      A.getHeatmap({ classroomId: store.detail?.classroom_id }),
      A.getQuestionErrors({
        assignmentId: id.value,
        minAnswered: minAnswered.value,
      }),
      A.getErrorTags({ assignmentId: id.value }),
      A.getDistribution(id.value),
      G.listScores({ assignmentId: id.value, limit: 1000 }),
      // ★ 试卷测量指标（难度/区分度/信度/内容效度，2026-10-17 新增）
      A.getMeasurement(id.value),
    ])
    heat.value = h
    errors.value = e
    tags.value = t
    dist.value = d
    allScores.value = sc
    measure.value = ms
    const first = picked.value ?? h.students[0]
    if (first) {
      picked.value = first
      await loadDetail(first)
    }
  } catch (e) {
    error.value = e instanceof Error ? e.message : '加载失败'
  } finally {
    loading.value = false
  }
}

async function loadPending(): Promise<void> {
  pendLoading.value = true
  try {
    pend.value = await ET.listCandidates(id.value)
  } catch {
    // ★ 清单失败**不污染整页**：正式统计是主体，线索是附加信息。
    //   把 `error` 覆盖成「加载失败」会让老师以为连成绩都没了。
    pend.value = null
  } finally {
    pendLoading.value = false
  }
}

/** 只重取错因分布（确认后调用，不重跑整页）。 */
async function refreshTags(): Promise<void> {
  try {
    tags.value = await A.getErrorTags({ assignmentId: id.value })
  } catch {
    // 静默：确认本身已成功，统计刷新失败下次进页面会自愈。
  }
}

/**
 * 让模型判一批。
 *
 * ★ `queued=true` 时**不能**显示「已判定 N 条」—— 后端那时根本没跑完，
 *   它刻意不返回假汇总。假汇总的表现是「已判定 0 条」，老师会以为
 *   全部失败而重跑一次（又花一遍钱）。
 */
async function runJudge(): Promise<void> {
  judging.value = true
  try {
    const r = await ET.judgeBatch(id.value, { limit: 30 })
    if (r.queued) {
      ElMessage.success(
        `已提交 ${r.candidates} 条错因判定，可以关闭页面；` +
        '稍后在任务进度里查看结果',
      )
    } else if (r.summary) {
      const s = r.summary
      ElMessage.success(
        `判出 ${s.judged} 条线索 · ${s.skipped} 条无需判定 · ` +
        `${s.no_tag} 条信息不足。这些都还没进统计，请核对`,
      )
    } else {
      ElMessage.info('没有需要判定的题（可能都已确认，或没有答错的题）')
    }
    await loadPending()
  } catch (e) {
    ElMessage.warning(e instanceof Error ? e.message : '判定失败')
  } finally {
    judging.value = false
  }
}

/**
 * 老师确认 —— 唯一的入统计入口。
 *
 * ★ `tagsArr=[]` 是合法输入（「我看过了，不属于这六类」），
 *   与「还没人看」必须区分：前者清掉 AI 线索，后者留着。
 */
async function confirmOne(
  row: ET.ErrorTagCandidate,
  tagsArr: string[],
  note = '',
): Promise<boolean> {
  busyId.value = row.score_result_id
  try {
    const r = await ET.confirmTags(row.score_result_id, tagsArr, note)
    ElMessage.success(
      r.confirmed_tags.length
        ? `已确认 ${r.confirmed_tags.length} 个错因，已计入统计`
        : '已确认不属于六类错因，未计入统计',
    )
    // ★ 确认后**两张表都要刷**：正式统计多一行、线索少一行。
    //   只刷一张，老师会看到「线索消失了但统计没变」而以为丢数据。
    await Promise.all([loadPending(), refreshTags()])
    return true
  } catch (e) {
    ElMessage.warning(e instanceof Error ? e.message : '确认失败')
    return false
  } finally {
    busyId.value = null
  }
}

/** 打开改判对话框。默认勾上 AI 的原判，改哪个就取消哪个。 */
function openFix(row: ET.ErrorTagCandidate): void {
  fix.value = { row, tags: [row.tag], remark: '' }
}

function closeFix(): void {
  fix.value = null
}

async function submitFix(): Promise<void> {
  if (!fix.value) return
  const f = fix.value
  const ok = await confirmOne(f.row, f.tags, f.remark)
  // 失败就留着对话框，别让老师重填一遍
  if (ok) fix.value = null
}

/**
 * 加载整页。
 *
 * ★★ 抽成函数是因为**路由参数会变**：考试条上点另一场，
 *   `gotoExam` 走的是 `router.push({ name: 'AssignmentAnalytics', params: { id } })`
 *   —— 同一个路由名，Vue 复用组件实例，`onMounted` 不会再执行。
 *
 *   症状：地址变成另一场作业，标题、分数分布、能力矩阵全是上一场的。
 *   而「换一场看」正是考试条唯一的存在理由 —— 换不动等于这条功能是假的。
 *
 *   ★ 这是「新功能暴露既有缺陷」的又一例：以前只能从作业列表点进来，
 *     永远是新的挂载，所以从来没暴露过。
 */
async function loadAll(): Promise<void> {
  if (!id.value) return
  store.reset()
  await store.load(id.value)
  await store.loadStudents()
  await load()
  // ★ 待核实清单**不阻塞**主报告：正式统计先出来，线索后到。
  void loadPending()
  // ★ 题目分析默认**读快照**（不传 refresh）：每次打开学情页重算
  //   25 题 × 45 人要等十几秒。首次访问后端会自动算一次。
  void loadItems(false)
  void loadSummary()
  // ★ 考试条也不阻塞：主报告先出来
  void loadExams()
}

onMounted(() => void loadAll())

// ★ 同一组件、不同 id：必须重新加载。删了这行「换一场看」就只是换了个网址。
watch(id, (nid) => {
  if (nid) void loadAll()
})

async function pick(sid: number): Promise<void> {
  picked.value = sid
  await loadDetail(sid)
}

function onHeaderCommand(command: string): void {
  if (command === 'back') {
    void router.push({ name: 'AssignmentDetail', params: { id: id.value } })
  } else if (command === 'refresh') {
    load()
  }
}
</script>

<template>
  <div v-loading="loading" class="zf-stack">
    <PageHeader>
      <template #title>学情 · {{ store.detail?.title ?? '' }}</template>
      <template #desc>
        {{ store.detail?.classroom_name }} · {{ store.detail?.paper_title }}
      </template>
      <template #actions>
        <el-dropdown trigger="click" @command="onHeaderCommand">
          <el-button>更多</el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="back">返回作业详情</el-dropdown-item>
              <el-dropdown-item command="refresh">刷新</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
        <el-button
          @click="router.push({ name: 'GradingWorkbench', params: { id } })"
        >
          去批改
        </el-button>
        <el-button
          type="primary"
          @click="router.push({ name: 'AssignmentPractice', params: { id } })"
        >
          去生成练习
        </el-button>
      </template>
    </PageHeader>

    <el-alert
      v-if="error"
      type="error"
      :closable="false"
      show-icon
      :title="error"
    />

    <!-- ══════════ ★ 页签：总览 / 题目分析（21 文档任务四） ══════════
         分成两页签而不是再加一块卡片：「总览」是**这张卷怎么样**，
         「题目分析」是**第 11 题哪里有问题**——查问题的动线不一样，
         混在一页会让老师在 6 个卡片里找那道题。 -->
    <!-- ══════════ ★ 考试条（C1）：这个班历次作业 ══════════
         「换一次看」原来要退回作业列表、找到那一份、再点学情 —— 四步。
         选中态用黑底白字而不是蓝色：强调色只表示「当前」，不表示「重要」。 -->
    <div v-if="ex && ex.exams.length" class="exbar">
      <!-- ★「总览」是**模式切换**，不是某一场考试 —— 它固定在左侧，
           不跟着考试卡一起滚。否则滚到第 8 场就再也找不到「总览」了。 -->
      <button
        type="button"
        class="excard excard--mode"
        :class="{ on: isOverview }"
        @click="gotoOverview"
      >
        <span class="excard__t">总览</span>
        <span class="excard__m">{{ ex.exams.length }} 次 · 放在一起看</span>
      </button>
      <div class="exstrip">
        <button
          v-for="e in examCards"
          :key="e.assignment_id"
          type="button"
          class="excard"
          :class="{ on: e.is_current && !isOverview, nodata: e.mean_rate === null }"
          :title="e.title"
          @click="gotoExam(e.assignment_id)"
        >
          <span class="excard__t">{{ e.title }}</span>
          <span class="excard__m">
            <template v-if="e.mean_rate !== null">
              {{ e.date }} · 得分率 {{ (e.mean_rate * 100).toFixed(0) }}%
              <i v-if="e.delta_rate !== null" :class="e.delta_rate >= 0 ? 'up' : 'down'">
                {{ deltaText(e.delta_rate) }}
              </i>
            </template>
            <template v-else>{{ e.date }} · 未录成绩</template>
          </span>
        </button>
      </div>
    </div>

    <!-- ══════════ ★ 总览态：跨考试 ══════════ -->
    <div v-if="isOverview" class="zf-stack">
      <section class="zf-card">
        <div class="zf-card__head">
          <h2 class="zf-card__title">班级走势</h2>
          <span class="zf-dim" :style="{ fontSize: 'var(--zf-text-xs)' }">
            不同卷子满分不同，用得分率比较；与上一次有成绩的考试比
          </span>
        </div>
        <div v-if="ovPoints.length < 2" class="zf-dim" :style="{ fontSize: 'var(--zf-text-xs)' }">
          至少要有 2 次有成绩的考试才能看走势。这个班目前有 {{ ovPoints.length }} 次。
        </div>
        <svg
          v-else
          class="trend"
          :viewBox="`0 0 ${ovW} ${ovH + 22}`"
        >
          <g>
            <line
              v-for="g in ovGrid"
              :key="g.v"
              :x1="ovPadL"
              :x2="ovW - ovPadR"
              :y1="g.y"
              :y2="g.y"
              class="trend__grid"
            />
            <text
              v-for="g in ovGrid"
              :key="'t' + g.v"
              :x="ovPadL - 6"
              :y="g.y + 3.5"
              text-anchor="end"
              class="trend__axis"
            >
              {{ g.v }}
            </text>
          </g>
          <polyline :points="ovLine" class="trend__line" />
          <circle
            v-for="(pt, i) in ovPoints"
            :key="i"
            :cx="pt.x"
            :cy="pt.y"
            :r="pt.current ? 4.5 : 3"
            :class="pt.current ? 'trend__dot is-cur' : 'trend__dot'"
          />
          <text
            v-for="(pt, i) in ovPoints"
            :key="'v' + i"
            :x="pt.x"
            :y="pt.y - 9"
            text-anchor="middle"
            :class="pt.current ? 'trend__val is-cur' : 'trend__val'"
          >
            {{ pt.label }}
          </text>
          <text
            v-for="(pt, i) in ovPoints"
            :key="'d' + i"
            :x="pt.x"
            :y="ovH + 14"
            text-anchor="middle"
            class="trend__axis"
          >
            {{ pt.date }}
          </text>
        </svg>
      </section>

      <section class="zf-card">
        <div class="zf-card__head">
          <h2 class="zf-card__title">
            需要关注
            <span v-if="ex && ex.watch.length" class="zf-dim" :style="{ fontWeight: 400 }">
              {{ ex.watch.length }} 人
            </span>
          </h2>
          <span class="zf-dim" :style="{ fontSize: 'var(--zf-text-xs)' }">
            只看连续的趋势，单次波动不报
          </span>
        </div>
        <div v-if="!ex || !ex.watch.length" class="zf-dim" :style="{ fontSize: 'var(--zf-text-sm)' }">
          {{ watchEmptyText }}
        </div>
        <div v-for="w in ex?.watch ?? []" :key="w.student_id + w.reason" class="wrow">
          <span class="wrow__why">{{ w.reason_label }}</span>
          <span class="wrow__who">{{ w.student_name }}</span>
          <span
            class="wrow__num"
            :class="w.reason === 'RISE' ? 'up' : 'down'"
          >
            {{ w.detail }}
          </span>
        </div>
      </section>
    </div>

    <template v-if="!isOverview">
    <el-radio-group v-model="tab" size="small" class="tabbar">
      <el-radio-button value="overview">总览</el-radio-button>
      <el-radio-button value="items">
        题目分析（{{ itemAnalysis?.items.length ?? 0 }}）
      </el-radio-button>
    </el-radio-group>

    <div v-show="tab === 'overview'" class="zf-stack">
    <!-- ══════════ ★ 试卷分析（难度 / 信度 / 效度） ══════════ -->
    <section class="zf-card">
      <div class="zf-card__head">
        <h2 class="zf-card__title">试卷分析（难度 · 信度 · 效度）</h2>
        <span class="zf-dim" style="font-size: var(--zf-text-xs)">
          依据 {{ measure?.student_count ?? 0 }} 名有成绩的学生 ·
          {{ measure?.item_count ?? 0 }} 道计分题
        </span>
      </div>
      <div class="zf-card__body">
        <div class="measure">
          <div class="measure__card">
            <div class="measure__label">全卷难度（得分率）</div>
            <div class="measure__value">
              {{ measure?.difficulty.value !== null && measure?.difficulty.value !== undefined
                ? (measure.difficulty.value * 100).toFixed(0) + '%'
                : '—' }}
            </div>
            <el-tag v-if="measure?.difficulty.label" size="small" type="info">
              {{ measure.difficulty.label }}
            </el-tag>
            <div class="measure__note">
              {{ measure?.difficulty.note || '越大越容易；50% 左右为中等难度' }}
            </div>
          </div>

          <div class="measure__card">
            <div class="measure__label">信度（Cronbach's α）</div>
            <div class="measure__value">
              {{ measure?.reliability.value !== null && measure?.reliability.value !== undefined
                ? measure.reliability.value.toFixed(3)
                : '样本不足' }}
            </div>
            <el-tag
              v-if="measure?.reliability.label"
              size="small"
              :type="measure.reliability.value !== null
                && (measure.reliability.value ?? 0) >= 0.7 ? 'success' : 'warning'"
            >
              {{ measure.reliability.label }}
            </el-tag>
            <div class="measure__note">
              {{ measure?.reliability.reason
                || measure?.reliability.note
                || '≥0.9 优 / 0.8–0.9 好 / 0.7–0.8 可接受 / <0.7 偏低' }}
            </div>
          </div>

          <div class="measure__card">
            <div class="measure__label">内容效度（考点覆盖）</div>
            <div class="measure__value">
              {{ measure?.validity.coverage !== null && measure?.validity.coverage !== undefined
                ? (measure.validity.coverage * 100).toFixed(0) + '%'
                : '—' }}
            </div>
            <div class="measure__note">
              覆盖 {{ measure?.validity.covered_node_count ?? 0 }} /
              {{ measure?.validity.total_node_count ?? 0 }} 个知识点；
              逐题挂点率
              {{ measure?.validity.item_binding_rate !== null && measure?.validity.item_binding_rate !== undefined
                ? (measure.validity.item_binding_rate * 100).toFixed(0) + '%'
                : '—' }}
            </div>
            <div class="measure__note zf-dim">
              {{ measure?.validity.note }}
            </div>
          </div>
        </div>

        <!-- ★ 区分度汇总：这类题「白占卷面」，老师最需要看到 -->
        <el-alert
          v-if="(measure?.discrimination_summary.poor_count ?? 0) > 0"
          type="warning"
          :closable="false"
          show-icon
          :title="`有 ${measure?.discrimination_summary.poor_count} 道题区分度低于 0.20 —— 好学生与差学生在这道题上表现差不多，建议复核题目或答案`"
          style="margin: 12px 0"
        />

        <el-table :data="measure?.items ?? []" size="small" max-height="360">
          <el-table-column prop="seq" label="题号" width="60" />
          <el-table-column label="题型" width="110">
            <template #default="{ row }">
              {{ G.questionTypeLabel(row.question_type) }}
            </template>
          </el-table-column>
          <el-table-column prop="max_score" label="满分" width="70" />
          <el-table-column label="难度（得分率）" width="170">
            <template #default="{ row }">
              <span v-if="row.difficulty !== null">
                {{ (row.difficulty * 100).toFixed(0) }}%
                <el-tag size="small" type="info">{{ row.difficulty_label }}</el-tag>
              </span>
              <span v-else class="zf-dim">—</span>
            </template>
          </el-table-column>
          <el-table-column label="区分度" width="180">
            <template #default="{ row }">
              <span v-if="row.discrimination !== null">
                {{ row.discrimination.toFixed(2) }}
                <el-tag
                  size="small"
                  :type="row.discrimination >= 0.3 ? 'success'
                    : row.discrimination >= 0.2 ? 'warning' : 'danger'"
                >
                  {{ row.discrimination_label }}
                </el-tag>
              </span>
              <span v-else class="zf-dim" :title="row.discrimination_reason">—</span>
            </template>
          </el-table-column>
          <el-table-column label="高/低分组得分率" min-width="150">
            <template #default="{ row }">
              <span v-if="row.discrimination_high !== null" class="zf-dim">
                {{ (row.discrimination_high * 100).toFixed(0) }}% /
                {{ (row.discrimination_low * 100).toFixed(0) }}%
              </span>
              <span v-else class="zf-dim" style="font-size: var(--zf-text-xs)">
                {{ row.discrimination_reason || '—' }}
              </span>
            </template>
          </el-table-column>
        </el-table>
      </div>
    </section>

    <!-- ══════════ 分数分布 ══════════ -->
    <section class="zf-card">
      <div class="zf-card__head">
        <h2 class="zf-card__title">分数分布</h2>
        <span class="zf-dim" style="font-size: var(--zf-text-xs)">
          {{ dist?.count ?? 0 }} 人有成绩 ·
          平均 {{ (dist?.avg ?? 0).toFixed(1) }}
        </span>
      </div>
      <div class="zf-card__body">
        <div v-if="dist?.count" class="hist">
          <div v-for="b in bins" :key="b.label" class="hist__col">
            <div class="hist__wrap">
              <div
                class="hist__bar"
                :style="{ height: `${(b.count / maxBin) * 100}%` }"
                :title="`${b.label} 分：${b.count} 人`"
              />
            </div>
            <div class="hist__n">{{ b.count || '' }}</div>
            <div class="hist__label">{{ b.label }}</div>
          </div>
        </div>
        <EmptyState v-else text="还没有成绩。先去批改页执行自动批改。" />
      </div>
    </section>

    <!-- ══════════ 班级热力图 ══════════ -->
    <section class="zf-card">
      <div class="zf-card__head">
        <h2 class="zf-card__title">班级热力图（知识点 × 学生）</h2>
        <!-- ★ 图例必须解释「灰色」的含义，否则老师会以为灰色=掌握度 0 -->
        <div class="legend">
          <span class="legend__item"><i class="sw sw--bad" />较差</span>
          <span class="legend__item"><i class="sw sw--weak" />偏弱</span>
          <span class="legend__item"><i class="sw sw--mid" />一般</span>
          <span class="legend__item"><i class="sw sw--good" />较好</span>
          <span class="legend__item">
            <i class="sw sw--unknown" />数据不足（置信度低于
            {{ ((heat?.min_confidence ?? 0.5) * 100).toFixed(0) }}%）
          </span>
        </div>
      </div>
      <div class="zf-card__body">
        <div v-if="heat?.cells.length" class="heatwrap">
          <table class="heat">
            <thead>
              <tr>
                <th class="heat__corner">知识点</th>
                <th
                  v-for="sid in heat.students"
                  :key="sid"
                  class="heat__sh"
                  :title="`${noOf(sid)} ${nameOf(sid)}`"
                >
                  <span>{{ nameOf(sid) }}</span>
                </th>
                <th class="heat__avg">班均</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(n, rowIdx) in heat.nodes" :key="n.id">
                <th class="heat__row" :title="`${n.name}（${n.code}）`">
                  <!-- ★ 显示知识点**名称**（原来只显示编码，老师看不懂） -->
                  <span class="heat__name">{{ n.name || n.code }}</span>
                  <span class="heat__code">{{ n.code }}</span>
                </th>
                <td
                  v-for="(sid, colIdx) in heat.students"
                  :key="sid"
                >
                  <button
                    type="button"
                    class="heat__cell"
                    :class="bandClass(n.id, sid)"
                    :title="cellTitle(n.id, sid)"
                    :aria-label="cellTitle(n.id, sid)"
                    :tabindex="heatTabIndex(rowIdx, colIdx)"
                    :data-row="rowIdx"
                    :data-col="colIdx"
                    @click="pick(sid)"
                    @focus="heatCursor = { row: rowIdx, col: colIdx }"
                    @keydown="onHeatKey($event, rowIdx, colIdx)"
                  />
                </td>
                <td class="heat__avg">
                  <template
                    v-for="s in heat.node_summary.filter((x) => x.node_id === n.id)"
                    :key="s.node_id"
                  >
                    <span v-if="s.avg_mastery !== null">
                      {{ (s.avg_mastery * 100).toFixed(0) }}%
                      <span class="zf-dim heat__sample">
                        ({{ s.sample_students }})
                      </span>
                    </span>
                    <span v-else class="zf-dim">—</span>
                  </template>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <EmptyState v-else tone="guide" text="还没有掌握度数据">
          <template #action>
            <el-button size="small" @click="load">刷新</el-button>
          </template>
        </EmptyState>
      </div>
    </section>

    <!-- ══════════ 个人学情 ══════════ -->
    <section v-if="picked" class="zf-card">
      <div class="zf-card__head">
        <h2 class="zf-card__title">
          个人学情 · {{ nameOf(picked) }}
          <span class="zf-dim" style="font-size: var(--zf-text-xs)">
            {{ noOf(picked) }}
          </span>
        </h2>
        <!-- ★ 算法版本必须显示：换算法后新旧值不可比 -->
        <span
          v-if="mastery?.calc_version"
          class="zf-dim"
          style="font-size: var(--zf-text-xs)"
        >
          掌握度算法版本 {{ mastery.calc_version }}
        </span>
      </div>
      <div v-loading="detailLoading" class="zf-card__body">
        <div v-if="weak?.items.length">
          <p class="zf-muted" style="margin: 0 0 10px; font-size: var(--zf-text-sm)">
            薄弱知识点：<b>{{ weak.critical }}</b> 个要补练 ·
            <b>{{ weak.suspected }}</b> 个要再测
          </p>
          <el-table :data="weak.items" size="small" max-height="360">
            <el-table-column prop="node_code" label="编号" width="122" />
            <el-table-column prop="node_name" label="知识点" min-width="180" />
            <el-table-column label="掌握度" width="92">
              <template #default="{ row }">
                {{ (row.mastery * 100).toFixed(0) }}%
              </template>
            </el-table-column>
            <el-table-column label="置信度" width="92">
              <template #default="{ row }">
                {{ (row.confidence * 100).toFixed(0) }}%
              </template>
            </el-table-column>
            <el-table-column label="作答次数" width="92" prop="answered_count" />
            <el-table-column label="判定" width="106">
              <template #default="{ row }">
                <el-tag size="small" :type="A.VERDICT_TONE[row.verdict]">
                  {{ A.VERDICT_LABEL[row.verdict] }}
                </el-tag>
              </template>
            </el-table-column>
          </el-table>
          <p class="zf-dim" style="margin: 10px 0 0; font-size: var(--zf-text-xs)">
            「要补练」＝ 置信度足够且掌握度低；
            「要再测」＝ 掌握度低但<b>样本不足</b>，还不能下结论。
            两者处置方式不同，不要混。
          </p>
        </div>
        <EmptyState v-else text="该生暂无薄弱知识点（或还没有掌握度数据）" />
      </div>
    </section>

    <!-- ══════════ 高频错题 ══════════ -->
    <section class="zf-card">
      <div class="zf-card__head">
        <h2 class="zf-card__title">高频错题</h2>
        <div class="zf-row">
          <span class="zf-dim" style="font-size: var(--zf-text-xs)">
            最少作答人数
          </span>
          <el-input-number
            v-model="minAnswered"
            :min="1"
            :max="200"
            size="small"
            controls-position="right"
            style="width: 108px"
            @change="load"
          />
        </div>
      </div>
      <div class="zf-card__body">
        <el-table v-if="errors.length" :data="errors" size="small" max-height="420">
          <el-table-column prop="question_id" label="题目 ID" width="94" />
          <el-table-column label="作答" width="74" prop="answered_count" />
          <el-table-column label="答错" width="74" prop="wrong_count" />
          <el-table-column label="未答" width="74" prop="blank_count" />
          <el-table-column label="正确率" width="92">
            <template #default="{ row }">
              {{ G.pct(row.correct_rate) }}
            </template>
          </el-table-column>
          <el-table-column label="平均分" width="92">
            <template #default="{ row }">
              {{ row.avg_score.toFixed(1) }}
            </template>
          </el-table-column>
          <el-table-column label="最强干扰项" min-width="170">
            <template #default="{ row }">
              <template
                v-for="d in [A.topDistractor(row.option_distribution)]"
                :key="d?.label ?? 'none'"
              >
                <span v-if="d">
                  选项 <b>{{ d.label }}</b> 被选 {{ d.count }} 次
                </span>
                <span v-else class="zf-dim">—</span>
              </template>
            </template>
          </el-table-column>
          <template #empty>
            <EmptyState text="没有达到「最少作答人数」的题目" />
          </template>
        </el-table>
        <EmptyState v-else text="还没有错题统计。它随批改自动重算；若刚批改完，点「刷新」。" />
        <p class="zf-dim" style="margin: 10px 0 0; font-size: var(--zf-text-xs)">
          干扰项比正确率有用：「80% 的人选了 B」说明这是<b>普遍误解</b>，
          而不是随机猜错。
        </p>
      </div>
    </section>

    <!-- ══════════ 错因分布（★ 正式统计，只含老师确认的 + 空白未答） ══════════ -->
    <!-- ★ 类名 `et-official` / `et-candidates` 是给自动化定位用的：
         两张卡的文案里都会出现「待核实线索」四个字（正文互相引用），
         按文本找卡会命中错的那一张 —— 表现是「3 行只数出 2 行」，
         而 2 行其实来自另一张表。V-52 同族。 -->
    <section class="zf-card et-official">
      <div class="zf-card__head">
        <h2 class="zf-card__title">错因分布</h2>
        <div class="zf-row">
          <span class="zf-dim" style="font-size: var(--zf-text-xs)">
            正式统计 · {{ tags.length }} 项
          </span>
          <el-button size="small" :loading="judging" @click="runJudge">
            让 AI 判一批
          </el-button>
        </div>
      </div>
      <div class="zf-card__body">
        <el-table v-if="tags.length" :data="tags" size="small" max-height="300">
          <el-table-column prop="error_tag" label="错因" width="130" />
          <el-table-column label="知识点" width="110">
            <template #default="{ row }">
              <span v-if="row.knowledge_node_id" class="zf-dim">
                #{{ row.knowledge_node_id }}
              </span>
              <span v-else class="zf-dim">全卷</span>
            </template>
          </el-table-column>
          <el-table-column prop="count" label="次数" width="80" />
          <el-table-column label="占比" width="90">
            <template #default="{ row }">{{ G.pct(row.ratio, 1) }}</template>
          </el-table-column>
        </el-table>
        <EmptyState v-else text="还没有已确认的错因" />
        <!-- ★ 口径必须写在表上。这句话半年前是「只统计空白未答」，
             现在后端已经能算六类 —— 留着旧说明，老师会以为
             系统能力只有那么大。 -->
        <p class="zf-dim" style="margin: 10px 0 0; font-size: var(--zf-text-xs)">
          本表只含「空白未答」（客观可判定，由系统直接算）与
          <b>老师确认过</b>的错因。AI 判的线索不计入 ——
          请到下方「待核实线索」逐条核对，确认后才会出现在这里。
        </p>
      </div>
    </section>

    <!-- ══════════ 待核实线索（★ AI 判的，未计入任何统计） ══════════ -->
    <section class="zf-card et-candidates">
      <div class="zf-card__head">
        <h2 class="zf-card__title">待核实线索</h2>
        <div class="zf-row">
          <el-tag type="warning" size="small" effect="plain">
            未计入统计
          </el-tag>
          <span class="zf-dim" style="font-size: var(--zf-text-xs)">
            {{ pend?.count ?? 0 }} 条
          </span>
        </div>
      </div>
      <div v-loading="pendLoading" class="zf-card__body">
        <el-table
          v-if="pend?.items.length"
          :data="pend.items"
          size="small"
          max-height="420"
        >
          <el-table-column label="题号" width="62">
            <template #default="{ row }">{{ row.seq ?? '—' }}</template>
          </el-table-column>
          <el-table-column prop="student_name" label="学生" width="88" />
          <el-table-column label="题干" min-width="210">
            <template #default="{ row }">
              <span :title="row.stem">{{ row.stem }}</span>
            </template>
          </el-table-column>
          <el-table-column label="学生答案" width="110">
            <template #default="{ row }">
              <b>{{ row.student_answer || '—' }}</b>
            </template>
          </el-table-column>
          <el-table-column label="AI 判断" width="108">
            <template #default="{ row }">
              <el-tag size="small" effect="plain">{{ row.tag }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="置信度" width="76">
            <template #default="{ row }">
              <span class="zf-dim">
                {{ row.confidence === null ? '—' : G.pct(row.confidence) }}
              </span>
            </template>
          </el-table-column>
          <el-table-column label="AI 依据" min-width="170">
            <template #default="{ row }">
              <span class="zf-dim">{{ row.note || '—' }}</span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="186" fixed="right">
            <template #default="{ row }">
              <div class="zf-row">
                <el-button
                  size="small"
                  type="primary"
                  link
                  :loading="busyId === row.score_result_id"
                  @click="confirmOne(row, [row.tag])"
                >
                  确认
                </el-button>
                <el-button size="small" link @click="openFix(row)">
                  改判
                </el-button>
                <el-button
                  size="small"
                  link
                  type="info"
                  @click="confirmOne(row, [])"
                >
                  不是错因
                </el-button>
              </div>
            </template>
          </el-table-column>
        </el-table>
        <EmptyState v-else>
          没有待核实的线索。
          <span v-if="judging">AI 正在判定…</span>
        </EmptyState>
        <p class="zf-dim" style="margin: 10px 0 0; font-size: var(--zf-text-xs)">
          这些是系统判断的<b>线索</b>，没有计入任何正式统计。
          点「确认」才进上表；「改判」会记下 AI 原判（用来算 AI 准确率）；
          「不是错因」等于「看过了，不属于这六类」，也不会进统计。
        </p>
      </div>
    </section>

    <!-- 改判对话框 -->
    <el-dialog
      :model-value="fix !== null"
      title="核对错因"
      width="580px"
      @close="closeFix"
    >
      <div v-if="fix" class="zf-stack">
        <div>
          <span class="zf-dim">题干：</span>{{ fix.row.stem }}
        </div>
        <div>
          <span class="zf-dim">学生答案：</span>
          <b>{{ fix.row.student_answer || '（未作答）' }}</b>
        </div>
        <div>
          <span class="zf-dim">AI 判断：</span>
          {{ fix.row.tag }}（置信度
          {{ fix.row.confidence === null ? '—' : G.pct(fix.row.confidence) }}）
        </div>
        <div v-if="fix.row.note">
          <span class="zf-dim">AI 依据：</span>{{ fix.row.note }}
        </div>
        <div>
          <div class="zf-dim" style="font-size: var(--zf-text-xs); margin-bottom: 4px">
            真实错因（可多选；都留空 = 不属于这六类）
          </div>
          <el-select
            v-model="fix.tags"
            multiple
            placeholder="选择真实错因"
            style="width: 100%"
          >
            <el-option
              v-for="o in pend?.options ?? []"
              :key="o.value"
              :label="o.label"
              :value="o.value"
            />
          </el-select>
        </div>
        <el-input
          v-model="fix.remark"
          type="textarea"
          :rows="2"
          maxlength="200"
          show-word-limit
          placeholder="备注（可选，会记在审计里）"
        />
      </div>
      <template #footer>
        <el-button @click="closeFix">取消</el-button>
        <el-button type="primary" :loading="busyId !== null" @click="submitFix">
          确认并计入统计
        </el-button>
      </template>
    </el-dialog>
    </div>

    <!-- ══════════ ★ 学情摘要（只展示，不参与判分） ══════════ -->
    <section v-show="tab === 'overview' && summary" class="zf-card">
      <div class="zf-card__head">
        <h2 class="zf-card__title">学情摘要</h2>
        <div class="zf-row">
          <el-tag v-if="summary?.source === 'STATS'" size="small" type="info">
            统计汇总
          </el-tag>
          <el-tag v-else size="small" type="success">AI 生成</el-tag>
          <el-tag
            v-if="summary?.ai_status === 'DISABLED'"
            size="small"
            type="warning"
          >
            AI 未启用
          </el-tag>
        </div>
      </div>
      <div class="zf-card__body">
        <el-row :gutter="16">
          <el-col :span="12">
            <h3 class="hr-sub">结论</h3>
            <ul v-if="summary?.conclusions.length" class="hr-list">
              <li v-for="(c, i) in summary.conclusions" :key="'c' + i">
                <span>{{ c.text }}</span>
                <em class="hr-basis">依据：{{ c.basis }}</em>
              </li>
            </ul>
            <p v-else class="zf-dim">数据不足，暂无可核对结论。</p>
          </el-col>
          <el-col :span="12">
            <h3 class="hr-sub">建议</h3>
            <ul v-if="summary?.suggestions.length" class="hr-list">
              <li v-for="(s, i) in summary.suggestions" :key="'s' + i">
                <span>{{ s.text }}</span>
                <em class="hr-basis">依据：{{ s.basis }}</em>
              </li>
            </ul>
            <p v-else class="zf-dim">暂无可给建议。</p>
          </el-col>
        </el-row>

        <el-divider content-position="left">干扰项错因</el-divider>
        <template v-if="summary?.error_reasons.status === 'OK'">
          <div class="zf-row" style="flex-wrap: wrap; gap: 8px">
            <el-tag
              v-for="t in summary.error_reasons.totals"
              :key="t.reason"
              size="small"
              type="danger"
            >
              {{ t.reason }} × {{ t.count }}
            </el-tag>
          </div>
          <p class="zf-dim" style="margin-top: 8px">
            依据已标注 {{ summary.error_reasons.annotated_labels }} /
            {{ summary.error_reasons.wrong_labels }} 个错选项
          </p>
        </template>
        <el-alert
          v-else
          type="info"
          :closable="false"
          show-icon
          :title="summary?.error_reasons.message"
        />

        <p class="zf-dim" style="margin-top: 12px">
          {{ summary?.disclaimer }}
        </p>
      </div>
    </section>

    <!-- ══════════ ★ 题目分析（逐题指标，21 文档任务四） ══════════ -->
    <section v-show="tab === 'items'" class="zf-card">
      <div class="zf-card__head">
        <h2 class="zf-card__title">题目分析</h2>
        <div class="zf-row">
          <span class="zf-dim" style="font-size: var(--zf-text-xs)">
            难度 p（得分率，越大越易）· 区分度 D（前 27% − 后 27%）
            · 点二列相关
          </span>
          <el-button
            size="small"
            :loading="itemLoading"
            @click="loadItems(true)"
          >
            重新计算
          </el-button>
          <el-button
            size="small"
            :disabled="!itemAnalysis"
            @click="downloadItems"
          >
            导出 CSV
          </el-button>
        </div>
      </div>
      <div v-loading="itemLoading" class="zf-card__body">
        <!-- ★ 样本不足必须显式说：3 个人算出来的 D 是噪声，
             标红会让教研去改一道本来没问题的题。 -->
        <el-alert
          v-if="itemAnalysis?.summary.warning"
          type="warning"
          :closable="false"
          show-icon
          :title="itemAnalysis.summary.warning"
          style="margin-bottom: 12px"
        />
        <el-table
          v-if="itemAnalysis?.items.length"
          :data="itemAnalysis.items"
          size="small"
          max-height="560"
          :row-class-name="itemRowClass"
        >
          <el-table-column prop="seq" label="题号" width="64" />
          <!-- ★ 整题的小问明细收在展开行里：小问可能有 12 个，摊在列里
               会把整张表挤成横向滚动；而老师是「先看这道题有问题、
               再问是哪一问」的动线，展开正好对上。 -->
          <el-table-column type="expand" width="44">
            <template #default="{ row }">
              <div v-if="row.sub_items?.length" class="subs">
                <div class="subs__head">
                  第 {{ row.seq }} 题 · 小问得分率（{{ row.sub_items.length }} 问）
                  <span
                    v-if="subHasMissing(row)"
                    class="zf-dim"
                  >
                    · 有人只给了整题总分，那些份没有小问明细，故各问样本偏少
                  </span>
                </div>
                <table class="subs__table">
                  <thead>
                    <tr>
                      <th style="width: 56px">小问</th>
                      <th style="width: 96px">题型</th>
                      <th>题干</th>
                      <th style="width: 56px">配分</th>
                      <th style="width: 76px">样本</th>
                      <th style="width: 64px">平均</th>
                      <th style="width: 76px">得分率</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="s in row.sub_items" :key="s.no">
                      <td>({{ s.no }})</td>
                      <td>{{ s.type_label || s.qtype }}</td>
                      <td class="subs__stem">{{ s.stem_text }}</td>
                      <td>{{ s.max_score }}</td>
                      <td>
                        {{ s.n }}
                        <span v-if="s.missing > 0" class="zf-dim">
                          （缺 {{ s.missing }}）
                        </span>
                      </td>
                      <td>{{ s.mean }}</td>
                      <td>
                        <span v-if="s.p === null" class="zf-dim">—</span>
                        <span v-else>{{ (s.p * 100).toFixed(0) }}%</span>
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>
              <div v-else class="zf-dim subs__none">
                这是一道独立题，没有小问。
              </div>
            </template>
          </el-table-column>
          <el-table-column prop="question_type" label="题型" width="110" />
          <el-table-column label="分值" width="70">
            <template #default="{ row }">{{ row.max_score }}</template>
          </el-table-column>
          <el-table-column label="样本" width="70">
            <template #default="{ row }">{{ row.n }}</template>
          </el-table-column>
          <el-table-column label="平均分" width="80">
            <template #default="{ row }">{{ row.mean }}</template>
          </el-table-column>
          <el-table-column label="平均用时" width="90">
            <template #default="{ row }">
              <span v-if="row.avg_elapsed_ms" class="zf-dim">
                {{ (row.avg_elapsed_ms / 1000).toFixed(1) }}s
              </span>
              <span v-else class="zf-dim">—</span>
            </template>
          </el-table-column>
          <el-table-column label="难度 p" width="120">
            <template #default="{ row }">
              <span v-if="row.p === null" class="zf-dim">—</span>
              <span v-else>
                {{ (row.p * 100).toFixed(0) }}%
                <span class="zf-dim">{{ row.p_label }}</span>
              </span>
            </template>
          </el-table-column>
          <el-table-column label="区分度 D" width="120">
            <template #default="{ row }">
              <span v-if="row.d === null" class="zf-dim">—</span>
              <span v-else :class="{ 'bad': row.d < 0.2 }">
                {{ row.d.toFixed(2) }}
                <span class="zf-dim">{{ row.d_label }}</span>
              </span>
            </template>
          </el-table-column>
          <el-table-column label="点二列" width="90">
            <template #default="{ row }">
              <span v-if="row.point_biserial === null" class="zf-dim">—</span>
              <span v-else>{{ row.point_biserial.toFixed(2) }}</span>
            </template>
          </el-table-column>
          <el-table-column label="选项分布" min-width="200">
            <template #default="{ row }">
              <span v-if="!Object.keys(row.option_counts).length" class="zf-dim">
                主观题
              </span>
              <span v-else class="dist">
                <span
                  v-for="(cnt, key) in row.option_counts"
                  :key="key"
                  class="dist__item"
                  :class="{ 'dist__item--zero': !cnt }"
                >
                  {{ key }}:{{ cnt }}
                </span>
              </span>
            </template>
          </el-table-column>
          <el-table-column label="提示" min-width="220">
            <template #default="{ row }">
              <el-tag
                v-for="w in row.warnings"
                :key="w"
                size="small"
                type="warning"
                style="margin: 0 4px 2px 0"
              >
                {{ w }}
              </el-tag>
              <span v-if="!row.warnings.length" class="zf-dim">—</span>
            </template>
          </el-table-column>
        </el-table>
        <EmptyState v-else-if="!itemLoading" text="还没有逐题数据（先批改出成绩）" />
      </div>
    </section>
    </template>
  </div>
</template>

<style scoped>
/* ── 直方图 ── */
.hist {
  display: flex;
  align-items: flex-end;
  gap: 4px;
  height: 168px;
}
.hist__col {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  height: 100%;
}
.hist__wrap {
  flex: 1;
  width: 100%;
  display: flex;
  align-items: flex-end;
}
/* ★ `display: block` 不能省：`.hist__bar` 是 div 默认 block，
   但设了 height 百分比后若父级不是 flex 布局会塌成 0。 */
.hist__bar {
  display: block;
  width: 100%;
  min-height: 2px;
  background: var(--zf-brand);
  border-radius: 2px 2px 0 0;
}
.hist__n {
  font-size: 10px;
  color: var(--zf-text-secondary);
  height: 14px;
  line-height: 14px;
}
.hist__label {
  font-size: 10px;
  color: var(--zf-text-secondary);
  white-space: nowrap;
  transform: scale(0.9);
}

/* ── 图例 ── */
.legend {
  display: flex;
  gap: var(--zf-space-3);
  flex-wrap: wrap;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  align-items: center;
}
.legend__item {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.sw {
  display: inline-block;
  width: 12px;
  height: 12px;
  border-radius: 3px;
  border: 1px solid var(--zf-border);
}
.sw--bad { background: #c0392b; }
.sw--weak { background: #e67e22; }
.sw--mid { background: #f1c40f; }
.sw--good { background: #27ae60; }
.sw--unknown { background: var(--zf-bg-hover); }

/* ── 热力图 ── */
.heatwrap {
  overflow: auto;
  max-height: 520px;
}
.heat {
  border-collapse: separate;
  border-spacing: 2px;
  font-size: var(--zf-text-xs);
}
.heat th,
.heat td {
  padding: 0;
}
.heat__corner,
.heat__row {
  position: sticky;
  left: 0;
  z-index: 2;
  background: var(--zf-bg-surface);
  text-align: left;
  font-weight: var(--zf-weight-normal);
  color: var(--zf-text-secondary);
  max-width: 96px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
/* 知识点列要放得下名称（编码仍在下行小字） */
.heat__row {
  max-width: 150px;
}
.heat__row {
  padding-right: 6px;
}
/* ★ 名称是主体、编码是辅助（原来只有编码，老师看不懂） */
.heat__name {
  display: block;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-primary);
  max-width: 140px;
  overflow: hidden;
  text-overflow: ellipsis;
}
.heat__code {
  display: block;
  font-family: var(--zf-font-mono, monospace);
  font-size: 10px;
  color: var(--zf-text-tertiary, #909399);
}

/* ★ 试卷分析的三张卡（难度 / 信度 / 效度） */
.measure {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: var(--zf-space-4);
  margin-bottom: var(--zf-space-4);
}
.measure__card {
  padding: var(--zf-space-3) var(--zf-space-4);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-surface);
}
.measure__label {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}
.measure__value {
  margin: 4px 0;
  font-size: var(--zf-text-2xl);
  font-weight: var(--zf-weight-semibold);
  font-variant-numeric: tabular-nums;
}
.measure__note {
  margin-top: 6px;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  line-height: 1.5;
}
/* ★★ 表头姓名竖排：`vertical-rl` 让中文**从上往下**读（厉→子→昂）——
   这是中文竖排的正常形态。
   ★ 绝不能加 `transform: rotate(180deg)`：竖排后再整体翻转，
     中文名就会显示成「昂子厉」（2026-10-17 实测的缺陷）。
     `rotate(180deg)` 只对拉丁字母（自下而上）有意义，中文必须去掉。 */
.heat__sh {
  writing-mode: vertical-rl;
  max-height: 92px;
  color: var(--zf-text-secondary);
  font-weight: var(--zf-weight-normal);
  white-space: nowrap;
  overflow: hidden;
  font-size: 10px;
  /* 让姓名在格子里居中，不贴着上边 */
  vertical-align: bottom;
  padding-bottom: 4px;
}
.heat__avg {
  text-align: center;
  color: var(--zf-text-secondary);
  white-space: nowrap;
  padding: 0 4px;
  font-variant-numeric: tabular-nums;
}
.heat__cell {
  display: block;
  padding: 0;
  border: 0;
  font: inherit;
}
.heat__cell:focus-visible {
  outline: 2px solid var(--zf-brand);
  outline-offset: 1px;
}
.cell {
  width: 22px;
  height: 22px;
  min-width: 22px;
  border-radius: 3px;
  cursor: pointer;
}
.heat__sample {
  font-size: var(--zf-text-xs);
}
.cell--none { background: var(--zf-bg-hover); }
.cell--unknown { background: var(--zf-bg-hover); }
.cell--bad { background: #c0392b; }
.cell--weak { background: #e67e22; }
.cell--mid { background: #f1c40f; }
.cell--good { background: #27ae60; }

/* ── 题目分析 ── */
.tabbar { align-self: flex-start; }
.dist {
  display: inline-flex;
  gap: 8px;
  flex-wrap: wrap;
  font-variant-numeric: tabular-nums;
  font-size: var(--zf-text-xs);
}
/* ★ 零选择的选项标灰：它有位置却没人选，说明这个干扰项是废的 */
.dist__item--zero {
  color: var(--zf-text-tertiary);
  text-decoration: line-through;
}
.bad { color: var(--zf-danger, #d93025); }

/* ── 展开行：逐小问得分率 ──
   ★ 用原生 table 而不是嵌套 el-table：小问最多 12 行，
     嵌套表格要背 header 对齐与滚动条两套问题，收益不抵成本。 */
.subs {
  padding: var(--zf-space-2) var(--zf-space-4);
}
.subs__head {
  font-size: var(--zf-text-sm);
  font-weight: 600;
  margin-bottom: var(--zf-space-1);
}
.subs__table {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--zf-text-xs);
  font-variant-numeric: tabular-nums;
}
.subs__table th,
.subs__table td {
  padding: 4px 8px;
  text-align: left;
  border-bottom: 1px solid var(--zf-border);
  vertical-align: top;
}
.subs__table th {
  color: var(--zf-text-secondary);
  font-weight: 500;
}
.subs__stem {
  word-break: break-word;
  line-height: 1.5;
}
.subs__none {
  padding: var(--zf-space-2) var(--zf-space-4);
  font-size: var(--zf-text-xs);
}
/* ★ 区分度差的行整行淡红底：一眼扫出「白占卷面」的题。
   样本不足的行不标红 —— 那是数据不够，不是题目有问题。 */
:deep(.row-bad) { background: rgba(217, 48, 37, 0.06); }
:deep(.row-muted) { color: var(--zf-text-tertiary); }

/* ── 考试条（C1） ──
   ★ 选中态黑底白字而不是蓝色：强调色只表示「当前」，不表示「重要」。
   ★ 未录成绩的卡用虚线框 + 透明底，但**仍可点**（点进去就是录分入口）。 */
.exbar {
  display: flex;
  gap: var(--zf-space-2);
  align-items: stretch;
  min-width: 0;
}
/* 考试卡横滚；「总览」在它外面，不参与滚动。
   ★ Windows 上 `overflow-x: auto` 会占一条 15px 高的原生滚动条，
     压在卡片下沿很难看 —— 收成 6px 细条，并给它留出位置。 */
.exstrip {
  display: flex;
  gap: var(--zf-space-2);
  overflow-x: auto;
  padding: 2px 0 4px;
  flex: 1;
  min-width: 0;
  scrollbar-width: thin;
}
.exstrip::-webkit-scrollbar {
  height: 6px;
}
.exstrip::-webkit-scrollbar-thumb {
  background: var(--zf-border);
  border-radius: 3px;
}
.exstrip::-webkit-scrollbar-thumb:hover {
  background: var(--zf-text-tertiary);
}
/* 模式按钮与考试卡视觉上分开一档：它是「切换视图」，不是「一场考试」 */
.excard--mode {
  align-self: flex-start;
  margin: 2px 0 6px;
  border-right-width: 1px;
  box-shadow: 2px 0 0 -1px var(--zf-border);
}
.excard {
  flex: 0 0 auto;
  min-width: 164px;
  max-width: 208px;
  padding: 7px 11px;
  text-align: left;
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-surface, #fff);
  cursor: pointer;
  transition: border-color 0.15s;
}
.excard:hover {
  border-color: var(--zf-brand);
}
.excard.on {
  background: var(--zf-text-primary);
  border-color: var(--zf-text-primary);
}
.excard.on .excard__t { color: #fff; }
.excard.on .excard__m { color: rgb(255 255 255 / 72%); }
.excard__t {
  display: block;
  font-size: var(--zf-text-sm);
  color: var(--zf-text-primary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.excard__m {
  display: block;
  margin-top: 3px;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
  white-space: nowrap;
}
.excard__m i {
  font-style: normal;
  margin-left: 2px;
}
.excard__m i.up { color: var(--zf-success); }
.excard__m i.down { color: var(--zf-danger); }
.excard.on .excard__m i.up,
.excard.on .excard__m i.down { color: #fff; }
.excard.nodata {
  border-style: dashed;
  background: transparent;
}

/* ── 走势折线 ──
   ★ 手写 SVG 而不是引图表库：只有一条折线，为它加一套依赖不值得。 */
.trend {
  display: block;
  width: 100%;
  height: 150px;
}
.trend__grid { stroke: var(--zf-border); stroke-width: 1; }
.trend__axis {
  font-size: 10px;
  fill: var(--zf-text-tertiary);
  font-variant-numeric: tabular-nums;
}
.trend__line {
  fill: none;
  stroke: var(--zf-text-primary);
  stroke-width: 1.8;
  stroke-linejoin: round;
  stroke-linecap: round;
}
.trend__dot {
  fill: #fff;
  stroke: var(--zf-text-primary);
  stroke-width: 1.6;
}
.trend__dot.is-cur { fill: var(--zf-text-primary); }
.trend__val {
  font-size: 11px;
  fill: var(--zf-text-secondary);
  font-variant-numeric: tabular-nums;
}
.trend__val.is-cur { fill: var(--zf-text-primary); }

/* ── 需要关注 ── */
.wrow {
  display: flex;
  align-items: baseline;
  gap: var(--zf-space-2);
  padding: var(--zf-space-2) 0;
  border-bottom: 1px solid var(--zf-bg-subtle);
}
.wrow:last-child { border-bottom: 0; }
.wrow__why {
  flex: none;
  width: 190px;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}
.wrow__who {
  flex: none;
  width: 76px;
  font-size: var(--zf-text-sm);
  color: var(--zf-text-primary);
}
.wrow__num {
  font-size: var(--zf-text-sm);
  font-variant-numeric: tabular-nums;
}
.wrow__num.down { color: var(--zf-danger); }
.wrow__num.up { color: var(--zf-success); }

/* ── 学情摘要 ── */
.hr-sub {
  font-size: var(--zf-text-sm);
  font-weight: 600;
  margin: 0 0 6px;
}
.hr-list {
  margin: 0;
  padding-left: 18px;
  font-size: var(--zf-text-sm);
  line-height: 1.7;
}
.hr-basis {
  display: block;
  color: var(--zf-text-tertiary);
  font-size: var(--zf-text-xs);
  font-style: normal;
}
</style>
