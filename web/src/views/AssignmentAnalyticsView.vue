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
import StatusTag from '@/components/ui/StatusTag.vue'
import HeatCell from '@/components/viz/HeatCell.vue'
import LineChart from '@/components/viz/LineChart.vue'
import Sparkline from '@/components/viz/Sparkline.vue'
import { parseWatchTrendValues, type LinePointInput } from '@/components/viz/vizMath'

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
const dist = ref<A.Distribution | null>(null)
const allScores = ref<G.ScoreRow[]>([])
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
/** 只画**有成绩**的考试：没录分的那场没有点，不是 0 分 */
const ovExams = computed(() =>
  (ex.value?.exams ?? []).filter((e) => e.mean_rate !== null),
)

const ovChartData = computed<LinePointInput[]>(() =>
  (ex.value?.exams ?? []).map((e) => ({
    key: e.assignment_id,
    label: e.date.slice(5),
    value: e.mean_rate !== null ? Math.round(e.mean_rate * 100) : null,
    meta: e.title,
    active: e.is_current,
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
  if (measure.value?.full_score && measure.value.full_score > 0) {
    return measure.value.full_score
  }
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

function bandOf(
  nodeId: number,
  sid: number,
): 'unknown' | 'bad' | 'weak' | 'mid' | 'good' | 'none' {
  const c = cellMap.value.get(`${nodeId}@${sid}`)
  if (!c) return 'none'
  return A.masteryBand(
    c.mastery,
    c.confidence,
    heat.value?.min_confidence ?? 0.5,
  )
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
  try {
    pend.value = await ET.listCandidates(id.value, 1)
  } catch {
    pend.value = null
  }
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

async function loadQuestionErrors(): Promise<void> {
  try {
    errors.value = await A.getQuestionErrors({
      assignmentId: id.value,
      minAnswered: minAnswered.value,
    })
  } catch (e) {
    ElMessage.warning(e instanceof Error ? e.message : '加载高频错题失败')
  }
}

function nodeNameOf(nodeId: number | null): string {
  if (!nodeId) return '全卷'
  const found = heat.value?.nodes.find((n) => n.id === nodeId)
  return found ? (found.name || found.code) : `#${nodeId}`
}

async function pick(sid: number): Promise<void> {
  picked.value = sid
  await loadDetail(sid)
}
</script>

<template>
  <div v-loading="loading" class="zf-stack">
    <PageHeader>
      <template #title>
        学情分析<template v-if="store.detail"> · {{ store.detail.title }}</template>
      </template>
      <template #desc>
        <template v-if="store.detail">
          {{ [store.detail.classroom_name, store.detail.paper_title].filter(Boolean).join(' · ') }}
        </template>
      </template>
      <template #actions>
        <el-button :loading="loading" @click="loadAll">刷新</el-button>
      </template>
    </PageHeader>

    <el-alert
      v-if="error"
      type="error"
      :closable="false"
      show-icon
      :title="error"
    />

    <el-alert
      v-if="pend && pend.count > 0"
      type="warning"
      :closable="false"
      show-icon
      :title="`还有 ${pend.count} 条 AI 错因线索待核实，核实后将计入正式错因统计`"
    >
      <template #default>
        <el-button
          size="small"
          type="warning"
          plain
          class="aa-mt-xs"
          @click="router.push({ name: 'GradingErrorTags', params: { id } })"
        >
          去核实错因 ›
        </el-button>
      </template>
    </el-alert>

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
        <span class="excard__t">班级趋势</span>
        <span class="excard__m">{{ ex.exams.length }} 次</span>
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
        </div>
        <div v-if="ovExams.length < 2" class="zf-dim aa-xs">
          至少要有 2 次有成绩的考试才能看走势。这个班目前有 {{ ovExams.length }} 次。
        </div>
        <LineChart
          v-else
          :data="ovChartData"
          :width="1000"
          :height="156"
          :domain="[0, 100]"
          unit="%"
          @select="(item) => gotoExam(Number(item.key))"
        />
      </section>

      <section class="zf-card">
        <div class="zf-card__head">
          <h2 class="zf-card__title">
            需要关注
            <span v-if="ex && ex.watch.length" class="zf-dim aa-fw-normal">
              {{ ex.watch.length }} 人
            </span>
          </h2>
          <span class="zf-dim aa-xs">
            只看连续的趋势，单次波动不报
          </span>
        </div>
        <div v-if="!ex || !ex.watch.length" class="zf-dim aa-sm">
          {{ watchEmptyText }}
        </div>
        <div v-for="w in ex?.watch ?? []" :key="w.student_id + w.reason" class="wrow">
          <StatusTag :tone="w.reason === 'RISE' ? 'success' : 'danger'" variant="soft">
            {{ w.reason_label }}
          </StatusTag>
          <span class="wrow__who">{{ w.student_name }}</span>
          <Sparkline
            :values="parseWatchTrendValues(w.detail)"
            :tone="w.reason === 'RISE' ? 'success' : 'danger'"
          />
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
      <el-radio-button value="overview">整卷与班情</el-radio-button>
      <el-radio-button value="items">
        逐题分析<template v-if="itemAnalysis">（{{ itemAnalysis.items.length }}）</template>
      </el-radio-button>
    </el-radio-group>

    <div v-show="tab === 'overview'" class="zf-stack">
    <!-- ══════════ ★ 试卷分析（难度 / 信度 / 效度） ══════════ -->
    <section class="zf-card">
      <div class="zf-card__head">
        <h2 class="zf-card__title">试卷分析（难度 · 信度 · 效度）</h2>
        <span class="zf-dim aa-xs">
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
          class="aa-my-sm"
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
              <span v-else class="zf-dim aa-xs">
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
        <span class="zf-dim aa-xs">
          {{ dist?.count ?? 0 }} 人有成绩 ·
          平均 {{ (dist?.avg ?? 0).toFixed(1) }}
        </span>
      </div>
      <div class="zf-card__body">
        <div v-if="dist?.count" class="hist">
          <div v-for="b in bins" :key="b.label" class="hist__col">
            <div class="hist__wrap">
              <div
                v-if="b.count > 0"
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
                  :class="{ 'is-picked': picked === sid }"
                  :title="`${noOf(sid)} ${nameOf(sid)}`"
                  @click="pick(sid)"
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
                  :class="{ 'is-picked': picked === sid }"
                >
                  <HeatCell
                    class="heat__cell"
                    :band="bandOf(n.id, sid)"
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
          <span class="zf-dim aa-xs">
            {{ noOf(picked) }}
          </span>
        </h2>
        <!-- ★ 算法版本必须显示：换算法后新旧值不可比 -->
        <span
          v-if="mastery?.calc_version"
          class="zf-dim aa-xs"
        >
          掌握度算法版本 {{ mastery.calc_version }}
        </span>
      </div>
      <div v-loading="detailLoading" class="zf-card__body">
        <div v-if="weak?.items.length">
          <p class="zf-muted aa-weak-tip">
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
        </div>
        <EmptyState v-else text="该生暂无薄弱知识点（或还没有掌握度数据）" />
      </div>
    </section>

    <!-- ══════════ 高频错题 ══════════ -->
    <section class="zf-card">
      <div class="zf-card__head">
        <h2 class="zf-card__title">高频错题</h2>
        <div class="zf-row">
          <span class="zf-dim aa-xs">
            最少作答人数
          </span>
          <el-input-number
            v-model="minAnswered"
            :min="1"
            :max="200"
            size="small"
            controls-position="right"
            class="aa-num-w"
            @change="loadQuestionErrors"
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
          <el-button
            v-if="pend && pend.count > 0"
            size="small"
            type="warning"
            plain
            @click="router.push({ name: 'GradingErrorTags', params: { id } })"
          >
            还有 {{ pend.count }} 条 AI 线索待核实 ›
          </el-button>
          <el-button
            v-else
            size="small"
            @click="router.push({ name: 'GradingErrorTags', params: { id } })"
          >
            错因核实 ›
          </el-button>
        </div>
      </div>
      <div class="zf-card__body">
        <el-table v-if="tags.length" :data="tags" size="small" max-height="300">
          <el-table-column prop="error_tag" label="错因" width="130" />
          <el-table-column label="知识点" min-width="140" show-overflow-tooltip>
            <template #default="{ row }">
              <span class="zf-dim">
                {{ nodeNameOf(row.knowledge_node_id) }}
              </span>
            </template>
          </el-table-column>
          <el-table-column prop="count" label="次数" width="80" />
          <el-table-column label="占比" width="90">
            <template #default="{ row }">{{ G.pct(row.ratio, 1) }}</template>
          </el-table-column>
        </el-table>
        <EmptyState v-else text="还没有已确认的错因" />
      </div>
    </section>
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
          <div class="zf-row aa-reason-tags">
            <el-tag
              v-for="t in summary.error_reasons.totals"
              :key="t.reason"
              size="small"
              type="danger"
            >
              {{ t.reason }} × {{ t.count }}
            </el-tag>
          </div>
          <p class="zf-dim aa-mt-sm">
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

        <p class="zf-dim aa-mt-md">
          {{ summary?.disclaimer }}
        </p>
      </div>
    </section>

    <!-- ══════════ ★ 题目分析（逐题指标，21 文档任务四） ══════════ -->
    <section v-show="tab === 'items'" class="zf-card">
      <div class="zf-card__head">
        <h2 class="zf-card__title">题目分析</h2>
        <div class="zf-row">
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
          class="aa-mb-md"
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
                      <th class="subs__col-no">小问</th>
                      <th class="subs__col-type">题型</th>
                      <th>题干</th>
                      <th class="subs__col-no">配分</th>
                      <th class="subs__col-num">样本</th>
                      <th class="subs__col-avg">平均</th>
                      <th class="subs__col-num">得分率</th>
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
          <el-table-column label="题型" width="110">
            <template #default="{ row }">
              {{ G.questionTypeLabel(row.question_type) }}
            </template>
          </el-table-column>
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
                class="aa-warn-tag"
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
  font-size: var(--zf-text-2xs);
  color: var(--zf-text-secondary);
  height: 14px;
  line-height: 14px;
}
.hist__label {
  font-size: var(--zf-text-2xs);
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
.sw--bad { background: var(--zf-mastery-0); }
.sw--weak { background: var(--zf-mastery-1); }
.sw--mid { background: var(--zf-mastery-3); }
.sw--good { background: var(--zf-mastery-4); }
.sw--unknown { background: var(--zf-mastery-na); }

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
  font-family: var(--zf-font-mono);
  font-size: var(--zf-text-2xs);
  color: var(--zf-text-tertiary);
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
.heat thead th {
  position: sticky;
  top: 0;
  z-index: 2;
  background: var(--zf-bg-surface);
}
.heat__corner {
  z-index: 3 !important;
}
.heat__sh {
  writing-mode: vertical-rl;
  max-height: 92px;
  color: var(--zf-text-secondary);
  font-weight: var(--zf-weight-normal);
  white-space: nowrap;
  overflow: hidden;
  font-size: var(--zf-text-2xs);
  /* 让姓名在格子里居中，不贴着上边 */
  vertical-align: bottom;
  padding-bottom: 4px;
  cursor: pointer;
}
.heat__sh.is-picked {
  color: var(--zf-brand);
  font-weight: 600;
}
td.is-picked {
  background: color-mix(in srgb, var(--zf-brand) 10%, transparent);
}
.heat__avg {
  position: sticky;
  right: 0;
  z-index: 2;
  background: var(--zf-bg-surface);
  text-align: center;
  color: var(--zf-text-secondary);
  white-space: nowrap;
  padding: 0 4px;
  font-variant-numeric: tabular-nums;
}
.heat__sample {
  font-size: var(--zf-text-xs);
}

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
:deep(.row-bad) { background: var(--zf-danger-bg); }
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
.excard.on .excard__t { color: var(--zf-text-inverse); }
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
.excard.on .excard__m i.down { color: var(--zf-text-inverse); }
.excard.nodata {
  border-style: dashed;
  background: transparent;
}

/* ── 需要关注 ── */
.wrow {
  display: flex;
  align-items: center;
  gap: var(--zf-space-3);
  padding: var(--zf-space-2) 0;
  border-bottom: 1px solid var(--zf-bg-subtle);
}
.wrow:last-child { border-bottom: 0; }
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
.wrow__num.down { color: var(--zf-danger-text); }
.wrow__num.up { color: var(--zf-success-text); }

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
.aa-xs { font-size: var(--zf-text-xs); }
.aa-sm { font-size: var(--zf-text-sm); }
.aa-fw-normal { font-weight: var(--zf-weight-normal); }
.aa-mt-xs { margin-top: 6px; }
.aa-mt-sm { margin-top: 8px; }
.aa-mt-md { margin-top: 12px; }
.aa-mb-md { margin-bottom: 12px; }
.aa-my-sm { margin: 12px 0; }
.aa-weak-tip { margin: 0 0 10px; font-size: var(--zf-text-sm); }
.aa-num-w { width: 108px; }
.aa-reason-tags { flex-wrap: wrap; gap: 8px; }
.aa-warn-tag { margin: 0 4px 2px 0; }
.subs__col-no { width: 56px; }
.subs__col-type { width: 96px; }
.subs__col-avg { width: 64px; }
.subs__col-num { width: 76px; }
</style>
