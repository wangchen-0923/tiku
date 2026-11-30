<script setup lang="ts">
/**
 * 题库列表。
 *
 * ★★ 一个刻意的默认值：**`onlyUsable` 默认勾选**。
 *
 *   后端有两条查询路径：普通列表（含草稿题）与 `only_usable=true`
 *   （只给能组卷的题）。老师打开题库最常做的事是「挑题组卷」，
 *   而草稿题选了也组不进卷—— 默认给草稿题只会让人白费功夫。
 *   需要审草稿时**主动取消勾选**，这个动作比反过来更符合直觉。
 *
 * ★ 分页用后端返回的 `total`，不是 `items.length` ——
 *   后者只是当前页的条数。
 *
 * ★★ 搜索参数名是 **`keyword`**（后端读这个）。
 *   曾写 `search`，被后端静默忽略 → **搜索框一直返回全部 1944 题**，
 *   而且不报错。这类错只有「真发请求比对 total」才能发现。
 */
import { ElMessage, ElMessageBox } from 'element-plus'
import type { TableInstance } from 'element-plus'
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import QuestionCreateDrawer from '@/components/QuestionCreateDrawer.vue'
import QuestionDetailDrawer from '@/components/QuestionDetailDrawer.vue'
import AiGenerateDrawer from '@/components/AiGenerateDrawer.vue'
import MySharesPanel from '@/components/MySharesPanel.vue'
import { ApiError } from '@/api/http'
import * as Q from '@/api/questionbank'
import MathText from '@/components/MathText.vue'
import type { QuestionBrief } from '@/api/questionbank'
// ★ 知识点下拉（`P1-25b`）要用到课程与知识点列表
import * as K from '@/api/knowledge'
import { flattenNodes, getCourseTree } from '@/api/knowledge'
import type { TreeNode } from '@/api/knowledge'
import { useAuthStore } from '@/stores/auth'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

/**
 * ★★ 题库双轨（v2.0）：`mine` = 本校私有题，`public` = 平台公共库。
 *
 *   - 私有 Tab：原有全部行为（新建 / 编辑 / 审核 / 批量通过）。
 *   - 公共 Tab：**只读**，唯一的动作是「下载到本校」。
 *     公共题不能在这里改、也不能直接组卷（决策 3：先下载成副本）。
 *
 * ★ 初始值从 URL 读（`?bank=public`），切换时写回 URL：
 *   这样「分享一个链接说『这道公共题不错』」是可用的，
 *   刷新也不会跳回私有 Tab。
 */
const bank = ref<'private' | 'public' | 'shared'>(
  route.query.bank === 'public'
    ? 'public'
    : route.query.bank === 'shared'
      ? 'shared'
      : 'private',
)
const isPublic = computed(() => bank.value === 'public')
/**
 * 「我的共享」（批次 E）。
 *
 * ★ 它和 `public` 不是同一件事：
 *   `public` 是**别人的**已审题（能下载），`shared` 是**自己交出去的**
 *   副本（看审核状态与驳回理由）。两个列表的接口、权限、动作全不同，
 *   所以是第三个 Tab，不是公共库里的一个筛选。
 */
const isShared = computed(() => bank.value === 'shared')

const filters = reactive({
  search: '',
  type: '',
  status: '',
  difficultyBand: '',
  /** ★ `''` 不限；`__UNSET__` 只看没标注的（见 api/questionbank.ts） */
  cognitiveLevel: '',
  hasFigure: '' as '' | 'true' | 'false',
  /** ★ 只看「配图待确认」的题（首页待办卡带 `?figurePending=1` 跳进来） */
  figurePending: route.query.figurePending === '1',
  onlyUsable: true,
})

/**
 * 按知识点筛选（来自 URL `?nodeId=`）。
 *
 * ★ 知识体系页的「看该知识点的题」按钮会带这个参数跳过来。
 *   放在 URL 而不是组件状态：这样**刷新与分享都还筛着同一个知识点**，
 *   而老师从知识体系跳过来时最不想丢的就是「我在看哪个点」。
 */
const nodeId = ref<number | undefined>(
  Number(route.query.nodeId) > 0 ? Number(route.query.nodeId) : undefined,
)

/**
 * 知识点下拉的选项（`P1-25b`）。
 *
 * ★★ 为什么要在这里加载：题库页的知识点筛选原来**只能靠从知识体系页
 *   带 `?nodeId=` 跳进来** —— 想换一个知识点就得回知识体系重新找。
 *   后端一直支持 `node_id`，缺的只是这个选择器。
 *
 * ★ 数据源是 `listCourseNodes(courseId)`（该接口按课程给知识点，
 *   带 `question_count` 等指标）。本页不关心指标，只取 `id/name/code`。
 *
 * ★ 取**列表里的第一门课**，而不是写死 `course=1`（V-173 的教训）：
 *   `listCourses()` 现在按归属收窄，教师拿到的第一门就是他自己的课。
 *   写死 id 时，课程 1 会变成平台账户的公共课程 —— 整页读别人的树，
 *   而且接口 200、页面完整，看不出错。
 *   多课程时应换成「先选课程、再选知识点」两级，而不是假装支持。
 */
const nodeOptions = ref<Array<{ id: number; name: string; code: string }>>([])

async function loadNodeOptions() {
  try {
    const courses = await K.listCourses()
    const first = (courses.items ?? [])[0]
    if (!first) return
    // ★ `listCourseNodes` 返回**裸数组**（不是 `Paged`）—— 别写成 `.items`
    const nodes = await K.listCourseNodes(first.id)
    nodeOptions.value = (nodes ?? []).map((n) => ({
      id: n.id, name: n.name, code: n.code,
    }))
  } catch {
    // ★ 拉不到知识点不该让题库页整体报错 —— 下拉空着即可，
    //   老师仍可用 URL 带 `?nodeId=` 进来（那条路不依赖这个请求）
    nodeOptions.value = []
  }
}

const rows = ref<QuestionBrief[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
const loading = ref(false)
const errorMsg = ref('')
const stats = ref<Q.QuestionStats | null>(null)
const selected = ref<QuestionBrief[]>([])

/** 详情抽屉 */
const detailOpen = ref(false)
const detailId = ref<number | null>(null)
/** 新建抽屉 */
const createOpen = ref(false)

/**
 * AI 生题抽屉。
 *
 * ★★ 为什么入口放在题库页，而不是单独开一个「AI 出题」菜单页：
 *
 *   老师做生题这件事的**上下文是题库** —— 他要先知道现在库里有什么、
 *   什么题型缺、哪些知识点还没题。跳到一个独立的页面去做，
 *   等于要求他先记住这些再过去。
 *
 *   ★ 生成结束后的下一步也在这里：「在题库里看这些草稿」、
 *     点开某道题审阅（详情抽屉就在同页）。
 *
 * ★ 只在本校私有库 Tab 出现：公共题是别校提交、平台审核过的，
 *   在这里「生成一批」既落不到公共库（生题恒落本机构 DRAFT），
 *   也会让人以为生成了公共题。
 */
const aiOpen = ref(false)

const DIFFICULTY_BANDS = [
  { value: '', label: '全部难度' },
  { value: 'EASY', label: '易' },
  { value: 'MEDIUM', label: '中' },
  { value: 'HARD', label: '难' },
]

async function load(): Promise<void> {
  // 「我的共享」走自己的接口（见 MySharesPanel），不查私库也不查公共库
  if (isShared.value) return
  loading.value = true
  errorMsg.value = ''
  try {
    const data = await Q.listQuestions({
      page: page.value,
      pageSize: pageSize.value,
      keyword: filters.search || undefined,
      type: filters.type || undefined,
      status: filters.status || undefined,
      difficultyBand: filters.difficultyBand || undefined,
      cognitiveLevel: filters.cognitiveLevel || undefined,
      hasFigure: filters.hasFigure === '' ? undefined : filters.hasFigure === 'true',
      // ★ 公共 Tab 下这两个筛选没有意义（公共题不看配图待确认、也不能组卷），
      //   一并置空，避免把私有 Tab 的状态带到公共查询里
      figurePending: isPublic.value ? undefined : filters.figurePending,
      onlyUsable: isPublic.value ? undefined : filters.onlyUsable,
      nodeId: nodeId.value,
      // 「我的共享」不走这个接口（上面已 return），这里只可能是两种
      bank: isPublic.value ? 'public' : 'private',
    })
    rows.value = data.items
    total.value = data.total
  } catch (e) {
    errorMsg.value = String((e as Error)?.message ?? e)
    rows.value = []
    total.value = 0
  } finally {
    loading.value = false
  }
}

async function loadStats(): Promise<void> {
  try {
    stats.value = await Q.getQuestionStats()
  } catch {
    stats.value = null
  }
}

// ══════════════════════════════════════════════════
//  概览卡计数（待审核 / 配图待确认）
// ══════════════════════════════════════════════════

/**
 * ★ 这两个数不在 `/stats/` 里，用列表接口 `page_size=1` 取 `total`。
 *
 *   `countQuestions` 走的就是 `listQuestions`，与列表口径同源 ——
 *   不另写一条统计 SQL，才能保证「卡片说 3 道、点进去也是 3 道」。
 *
 * ★ 取数失败时置 **-1**（界面显示「—」），不是 0。
 *   显示 0 是「确实没有」的意思，会让老师以为不用处理；
 *   「—」才说得清「这个数没拿到」。
 */
const draftTotal = ref(0)
const figurePendingTotal = ref(0)

async function loadCounts(): Promise<void> {
  if (isPublic.value || isShared.value) {
    draftTotal.value = 0
    figurePendingTotal.value = 0
    return
  }
  try {
    const [d, f] = await Promise.all([
      Q.countQuestions({ status: 'DRAFT', bank: 'private' }),
      Q.countQuestions({ figurePending: true, bank: 'private' }),
    ])
    draftTotal.value = d
    figurePendingTotal.value = f
  } catch {
    draftTotal.value = -1
    figurePendingTotal.value = -1
  }
}

function fmtCount(v: number): string {
  return v < 0 ? '—' : String(v)
}

/** 改筛选条件要回到第 1 页 —— 否则会停在一个不存在的页码上 */
watch(filters, () => {
  page.value = 1
  void load()
})
watch([page, pageSize], () => void load())
// 知识点筛选变了也要回第 1 页并重新拉
watch(nodeId, () => {
  page.value = 1
  void load()
})

onMounted(async () => {
  // ★ 知识点下拉与主列表**并行**加载 —— 它是独立请求，
  //   串行会让首屏白等一个不阻塞列表的往返
  void loadNodeOptions()
  await Promise.all([load(), loadStats(), loadCounts()])
  // ★ 深链：`/questions?open=<id>` 直接打开某题的详情抽屉。
  //   好处有两个：① 从别处（学情、批改）可以链到具体题目；
  //   ② 截图 / 手工验证时可以给一个确定的 URL，
  //   不必靠脚本去点按钮（那种做法依赖渲染时序，很脆）。
  const openId = Number(route.query.open)
  if (Number.isFinite(openId) && openId > 0) {
    detailId.value = openId
    detailOpen.value = true
  }
})

/** 清掉知识点筛选（并同步 URL） */
function clearNodeFilter(): void {
  nodeId.value = undefined
  const q = { ...route.query }
  delete q.nodeId
  void router.replace({ query: q })
}

/** 打开详情时把 id 写回 URL，刷新/分享都还能定位到同一题。 */
watch(detailOpen, (open) => {
  const q = { ...route.query }
  if (open && detailId.value) q.open = String(detailId.value)
  else delete q.open
  void router.replace({ query: q })
})

/** ★ 点击一行 → 打开详情（这是「查看题目详情」的入口） */
function openDetail(row: QuestionBrief): void {
  detailId.value = row.id
  detailOpen.value = true
}

function onSaved(): void {
  void load()
  void loadStats()
  void loadCounts()
}

function onCreated(id: number): void {
  void load()
  void loadStats()
  void loadCounts()
  // ★ 建完直接打开看 —— 老师下一步通常是核对或补知识点
  detailId.value = id
  detailOpen.value = true
}

function onDeleted(): void {
  void load()
  void loadStats()
  void loadCounts()
}

/**
 * AI 生题结束（有新题落库，或部分成功）。
 *
 * ★ 只刷新，**不擅自改筛选条件**。
 *
 *   生成的题恒为 `DRAFT`，而本页默认勾着「只显示可用于组卷的题」
 *   —— 所以刷新后**看不到**刚生成的那几道。这是对的（草稿确实不能组卷），
 *   但老师会以为「生成完题目不见了」。
 *
 *   解决办法不是偷偷把筛选改掉（那会打乱正在看别的列表的人），
 *   而是在抽屉的结果区给一个明确的「在题库里看这些草稿」按钮 ——
 *   **由老师决定什么时候切**。
 */
function onAiGenerated(): void {
  void load()
  void loadStats()
  void loadCounts()
}

/** 抽屉里点了某道生成出来的题 → 用同页的详情抽屉打开它。 */
function onAiOpenQuestion(id: number): void {
  detailId.value = id
  detailOpen.value = true
}

/**
 * 「在题库里看这些草稿」—— 把筛选切到「草稿 + 不看可组卷限制」。
 *
 * ★ 两个字段必须**一起**改：
 *   只取消 `onlyUsable` 的话，列表里会混着已通过的题，刚生成的那几道
 *   散在中间不好找；只把 `status` 设成 DRAFT 而留着 `onlyUsable`，
 *   则一道都不显示（`only_usable` 与 `DRAFT` 在语义上互斥）。
 */
function showAiDrafts(): void {
  filters.onlyUsable = false
  filters.status = 'DRAFT'
  aiOpen.value = false
  ElMessage.success('已切到「草稿」视图；审阅通过后才会进入可组卷的题')
}

/** 批量审核通过 */
async function batchApprove(): Promise<void> {
  if (!selected.value.length) {
    ElMessage.warning('请先勾选题目')
    return
  }
  const ids = selected.value.map((q) => q.id)
  let ok = 0
  const failed: string[] = []
  for (const id of ids) {
    try {
      // ★ 审核入参是 `action`，不是 `approve`
      await Q.approveQuestion(id, { action: 'APPROVE' })
      ok += 1
    } catch (e) {
      failed.push(`#${id}（${e instanceof Error ? e.message : '失败'}）`)
    }
  }
  await load()
  await loadStats()
  await loadCounts()
  if (failed.length) {
    ElMessage.warning(`${ok} 题已通过，${failed.length} 题失败：${failed.slice(0, 3).join('；')}`)
  } else {
    ElMessage.success(`${ok} 题已通过`)
  }
  clearSelection()
}

const studentStatus = (s: string): 'success' | 'info' | 'warning' | 'danger' =>
  Q.QUESTION_STATUS_TONE[s] ?? 'info'

// ══════════════════════════════════════════════════
//  视图形态 / 筛选收拢
// ══════════════════════════════════════════════════

const viewMode = ref<'list' | 'card'>('list')
const moreOpen = ref(false)
const tableRef = ref<TableInstance>()

/** 题型中文名（列表与卡片共用一处，避免两处各写一份 find） */
function typeLabel(v: string): string {
  return Q.QUESTION_TYPE_OPTIONS.find((o) => o.value === v)?.label ?? v
}

function statusLabel(v: string): string {
  return Q.QUESTION_STATUS_LABEL[v] ?? v
}

/**
 * 已选筛选条件（chips）。
 *
 * ★ 「当前筛了什么」原来只能靠逐个下拉去认 —— 6 个控件里有一个
 *   设了值，与全空长得几乎一样。chips 是同一份状态的**只读投影**，
 *   点 × 直接清掉对应字段，不另存一份状态。
 */
interface FilterChip {
  key: string
  label: string
  clear: () => void
}

const activeChips = computed<FilterChip[]>(() => {
  const out: FilterChip[] = []
  if (filters.search) {
    out.push({
      key: 'search',
      label: `搜索：${filters.search}`,
      clear: () => (filters.search = ''),
    })
  }
  if (filters.type) {
    out.push({
      key: 'type',
      label: typeLabel(filters.type),
      clear: () => (filters.type = ''),
    })
  }
  if (filters.status) {
    out.push({
      key: 'status',
      label: statusLabel(filters.status),
      clear: () => (filters.status = ''),
    })
  }
  if (filters.difficultyBand) {
    out.push({
      key: 'difficulty',
      label:
        DIFFICULTY_BANDS.find((b) => b.value === filters.difficultyBand)?.label ??
        filters.difficultyBand,
      clear: () => (filters.difficultyBand = ''),
    })
  }
  if (filters.cognitiveLevel) {
    out.push({
      key: 'cognitive',
      label:
        Q.COGNITIVE_LEVEL_FILTER_OPTIONS.find(
          (c) => c.value === filters.cognitiveLevel,
        )?.label ?? filters.cognitiveLevel,
      clear: () => (filters.cognitiveLevel = ''),
    })
  }
  if (filters.hasFigure) {
    out.push({
      key: 'figure',
      label: filters.hasFigure === 'true' ? '含配图' : '不含配图',
      clear: () => (filters.hasFigure = ''),
    })
  }
  if (nodeId.value) {
    const n = nodeOptions.value.find((x) => x.id === nodeId.value)
    out.push({
      key: 'node',
      label: n ? `${n.code} ${n.name}` : `知识点 #${nodeId.value}`,
      clear: clearNodeFilter,
    })
  }
  if (filters.figurePending && !isPublic.value) {
    out.push({
      key: 'figPending',
      label: '只看配图待确认',
      clear: () => (filters.figurePending = false),
    })
  }
  // ★ 公共库不应用这两个筛选（load() 里已置空），chip 也不能显示 ——
  //   否则会出现「chip 说只看可组卷、列表其实没按它筛」的假状态
  if (filters.onlyUsable && !isPublic.value) {
    out.push({
      key: 'onlyUsable',
      label: '只看可组卷',
      clear: () => (filters.onlyUsable = false),
    })
  }
  return out
})

/** 「更多」里当前有几个非默认值 —— 折叠时也要能看出来 */
const moreActiveCount = computed(
  () =>
    (filters.status ? 1 : 0) +
    (nodeId.value ? 1 : 0) +
    // ★ 公共库不应用这两个筛选，别把它们算进徽标
    (isPublic.value
      ? 0
      : (filters.figurePending ? 1 : 0) + (filters.onlyUsable ? 0 : 1)),
)

function clearAllFilters(): void {
  filters.search = ''
  filters.type = ''
  filters.status = ''
  filters.difficultyBand = ''
  filters.cognitiveLevel = ''
  filters.hasFigure = ''
  filters.figurePending = false
  filters.onlyUsable = true
  if (nodeId.value) clearNodeFilter()
}

/** 概览卡直达：可组卷（回到默认口径） */
function quickUsable(): void {
  clearAllFilters()
}

/** 概览卡直达：待审核（草稿全部） */
function quickDraft(): void {
  filters.onlyUsable = false
  filters.figurePending = false
  filters.status = 'DRAFT'
}

/** 概览卡直达：配图待确认（含草稿，否则待确认的题被 only_usable 挡掉） */
function quickFigurePending(): void {
  filters.onlyUsable = false
  filters.status = ''
  filters.figurePending = true
}

/** 概览卡直达：难度未标注（列表没有「未标注」这道筛，落到打标页） */
function goMarkDifficulty(): void {
  void router.push({ name: 'QuestionMarkDifficulty' })
}

function setView(v: 'list' | 'card'): void {
  if (viewMode.value === v) return
  viewMode.value = v
  clearSelection()
}

function onSelectionChange(rows: QuestionBrief[]): void {
  selected.value = rows
}

/** 行点击：勾选框那一列不触发详情（否则「勾选」会连带打开抽屉） */
function onRowClick(row: QuestionBrief, column: { type?: string }): void {
  if (column?.type === 'selection') return
  openDetail(row)
}

function isSelected(row: QuestionBrief): boolean {
  return selected.value.some((x) => x.id === row.id)
}

function toggleCard(row: QuestionBrief): void {
  const i = selected.value.findIndex((x) => x.id === row.id)
  if (i >= 0) selected.value.splice(i, 1)
  else selected.value.push(row)
}

function clearSelection(): void {
  selected.value = []
  tableRef.value?.clearSelection()
}

// ══════════════════════════════════════════════════
//  双轨：Tab 切换 / 提交公共库 / 下载到本校
// ══════════════════════════════════════════════════

/** 切换 Tab：写回 URL 并回到第 1 页（不清空的话会停在不存在的页码上）。 */
watch(bank, (v) => {
  page.value = 1
  clearSelection()
  const q = { ...route.query }
  if (v === 'private') delete q.bank
  else q.bank = v
  void router.replace({ query: q })
  void load()
  void loadCounts()
})

/**
 * 提交一道私有题到公共库。
 *
 * ★ 配图默认**一起带过去**（B4·方案三）：后端把每张图的字节复制成
 *   平台机构自己的一份 asset。所以这里不再有「提交就掉图」这条路径。
 *
 * ★★ 后端可能回两条不同的 409，处理方式必须分开：
 *   · 「有 N 张图还没确认」→ 先劝老师去确认配图，**丢图是下策**
 *     （`unconfirmed_count` 只在真有未确认图时才非 0）
 *   · 其它 → 原样显示后端的话
 *
 *   ★ 绝不默认传 `dropFigures: true` —— 那等于替老师决定丢图。
 */
async function submitRow(row: QuestionBrief): Promise<void> {
  const doSubmit = async (dropFigures: boolean): Promise<void> => {
    try {
      const r = await Q.submitToPublic(row.id, { dropFigures })
      let msg = `已提交到公共库（公共题 #${r.public_question_id}），等待平台审核`
      if (r.shared_figures) msg += `；${r.shared_figures} 张配图已一同提交`
      if (r.dropped_figures) msg += `，${r.dropped_figures} 张配图按你的选择未带`
      ElMessage.success({ message: msg, duration: 6000 })
    } catch (e) {
      const unconfirmed = e instanceof ApiError
        ? e.extra<number>('unconfirmed_count')
        : undefined
      if (unconfirmed) {
        try {
          await ElMessageBox.confirm(
            `这道题有 ${unconfirmed} 张配图还没确认。`
            + '公共库只收已确认的配图——建议先回题目里把图确认掉；'
            + '确实不方便共享，也可以现在就不带图提交。',
            '配图还没确认',
            {
              confirmButtonText: '不带配图提交',
              cancelButtonText: '我去确认配图',
              type: 'warning',
            },
          )
        } catch {
          return
        }
        await doSubmit(true)
        return
      }
      ElMessage.error(e instanceof Error ? e.message : '提交失败')
    }
  }
  await doSubmit(false)
}

const downloadOpen = ref(false)
const downloadRow = ref<QuestionBrief | null>(null)
const downloadCourseId = ref<number | undefined>(undefined)
const courseOptions = ref<Array<{ id: number; name: string; code: string }>>([])
const downloading = ref(false)

/**
 * 下载弹窗第二步：把原题的知识点映射到**自己的**树上（D6 定稿）。
 *
 * ★★ 为什么必须手选，不能按 code 自动匹配：
 *   一人一棵树之后，`JXJC-C01-01` 在每个教师的树里各有一份（编码重编过）。
 *   按 code 匹配的结果是「挂到别人的树」或「挂空」，而且不报错 ——
 *   题看起来下载成功了，组卷时永远抽不到。
 *
 * ★ 允许「暂不绑定」：不为难老师。但必须说清后果（不进组卷池），
 *   并在首页「待绑定知识点」卡片里留一个入口，否则他会忘了。
 */
const downloadSources = ref<Q.PublicQuestionNode[]>([])
const downloadSourceNote = ref('')
const downloadMap = ref<Record<string, number | undefined>>({})
const downloadTree = ref<Array<TreeNode & { taskName: string; chapterName: string }>>([])
const loadingSources = ref(false)
const loadingTree = ref(false)

/** 我的课程树（扁平），给「选我的节点」下拉用 */
async function loadDownloadTree(courseId: number): Promise<void> {
  loadingTree.value = true
  downloadTree.value = []
  downloadMap.value = {}
  try {
    const tree = await getCourseTree(courseId)
    downloadTree.value = flattenNodes(tree)
  } catch {
    // ★ 拉不到树 → 下拉空着，老师仍可「暂不绑定」下载（兜底路径必须可用）
    downloadTree.value = []
  } finally {
    loadingTree.value = false
  }
}

watch(downloadCourseId, (v) => {
  if (v && downloadOpen.value) void loadDownloadTree(v)
})

/**
 * 打开发下载弹窗。
 *
 * ★ 必须让老师**选接收课程**：公共题的课程属于来源机构，
 *   照抄会挂到别人的课程上（后端 `/download/` 因此要求传本机构课程）。
 */
async function openDownload(row: QuestionBrief): Promise<void> {
  downloadRow.value = row
  if (!courseOptions.value.length) {
    try {
      const c = await K.listCourses()
      courseOptions.value = (c.items ?? []).map((x) => ({
        id: x.id, name: x.name, code: x.code,
      }))
    } catch {
      courseOptions.value = []
    }
  }
  downloadCourseId.value = courseOptions.value[0]?.id
  downloadOpen.value = true

  // 原题挂了哪些考点（只给名字，不给题干）
  downloadSources.value = []
  downloadSourceNote.value = ''
  downloadMap.value = {}
  loadingSources.value = true
  try {
    const r = await Q.getPublicQuestionKnowledge(row.id)
    downloadSources.value = r.source_nodes
    downloadSourceNote.value = r.note
  } catch {
    // ★ 拿不到不阻塞下载：最坏情况是「暂不绑定」，题照样进题库
    downloadSources.value = []
  } finally {
    loadingSources.value = false
  }
  if (downloadCourseId.value) await loadDownloadTree(downloadCourseId.value)
}

async function confirmDownload(): Promise<void> {
  if (!downloadRow.value) return
  if (!downloadCourseId.value) {
    ElMessage.warning('请选择接收课程')
    return
  }
  downloading.value = true
  try {
    // ★ 去重：两个来源考点可能被老师选到同一个节点（同一考点不同说法），
    //   后端会按顺序建关联，重复 id 会撞唯一约束。
    const nodeIds = [...new Set(
      Object.values(downloadMap.value).filter((v): v is number => !!v),
    )]
    const r = await Q.downloadPublicQuestion(downloadRow.value.id, {
      courseId: downloadCourseId.value,
      nodeIds,
    })
    downloadOpen.value = false
    let msg = `已下载为草稿（题目 #${r.question_id}），审核通过后即可组卷`
    if (r.copied_figures) msg += `；${r.copied_figures} 张配图已一并复制`
    if (r.needs_knowledge_binding) {
      // ★ 不是「失败」，是「少一步」——用 warning 而不是 success，
      //   但要说清去哪补，否则老师只会觉得题「下坏了」。
      msg += '；还没绑定知识点，绑定前不进组卷池（题库页可筛「待绑定」）'
    }
    if (r.lost_figures) {
      msg += `；原题 ${r.lost_figures} 张配图提交时就没带`
    }
    // ★ 拷失败的图单独说、用 warning 而不是 success：
    //   题能用了，但有几张图得他自己补 —— 混在成功提示里等于没说。
    const missing = r.missing_figures?.length ?? 0
    if (missing) {
      msg += `；${missing} 张配图复制失败，请手动补上`
      ElMessage.warning({ message: msg, duration: 8000 })
    } else {
      ElMessage.success({ message: msg, duration: 6000 })
    }
    void load()
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '下载失败')
  } finally {
    downloading.value = false
  }
}
</script>

<template>
  <div class="zf-stack">
    <div class="zf-row qb-head">
      <h1 class="page-title">题库</h1>
      <div v-if="!isPublic && !isShared" class="zf-row qb-head__acts">
        <el-button @click="router.push({ name: 'ImportPaper' })">
          导入题目
        </el-button>
        <el-button @click="router.push({ name: 'QuestionMarkDifficulty' })">
          难度打标
        </el-button>
        <el-button @click="router.push({ name: 'FigureLibrary' })">
          图库
        </el-button>
        <el-button
          v-if="auth.can('ai.generate')"
          type="success"
          plain
          @click="aiOpen = true"
        >
          AI 生题
        </el-button>
        <el-button type="primary" @click="createOpen = true">
          新建题目
        </el-button>
      </div>
    </div>

    <!-- ★★ 题库双轨（v2.0）。两个 Tab 的**权限与动作完全不同**：
         「我的题库」可增删改审；「公共题库」只读，唯一动作是下载。
         所以不是把两批数据混在一张表里加个来源列 ——
         那样「全选 → 批量通过」会误操作到别的机构提交的题。 -->
    <el-tabs v-model="bank" class="bank-tabs">
      <el-tab-pane label="我的题库" name="private" />
      <el-tab-pane label="公共题库" name="public" />
      <el-tab-pane label="我的共享" name="shared" />
    </el-tabs>

    <!-- ★ 「我的共享」整块独立：它没有概览卡、没有批量操作、
         也不共用那张表的列（那三样都是「改自己的题」用的）。 -->
    <MySharesPanel v-if="isShared" />

    <template v-else>

    <!-- ★ 概览卡：页头下原来那两条大段告警（难度分层 / 公共库说明）
         收敛成四个数字，每张卡自带一个直达入口 ——
         看到问题的地方，下一步就在这里。 -->
    <div v-if="!isPublic" class="metric-grid">
      <button type="button" class="metric" @click="quickUsable">
        <span class="metric__n">{{ fmtCount(stats?.usable_total ?? -1) }}</span>
        <span class="metric__l">可组卷</span>
        <span class="metric__go">查看 →</span>
      </button>
      <button
        type="button"
        class="metric"
        :class="{ 'is-alert': draftTotal > 0 }"
        @click="quickDraft"
      >
        <span class="metric__n">{{ fmtCount(draftTotal) }}</span>
        <span class="metric__l">待审核</span>
        <span class="metric__go">去审核 →</span>
      </button>
      <button
        type="button"
        class="metric"
        :class="{ 'is-alert': figurePendingTotal > 0 }"
        @click="quickFigurePending"
      >
        <span class="metric__n">{{ fmtCount(figurePendingTotal) }}</span>
        <span class="metric__l">配图待确认</span>
        <span class="metric__go">去确认 →</span>
      </button>
      <button
        type="button"
        class="metric"
        :class="{ 'is-alert': (stats?.difficulty?.unrated ?? 0) > 0 }"
        @click="goMarkDifficulty"
      >
        <span class="metric__n">
          {{ fmtCount(stats?.difficulty?.unrated ?? -1) }}
        </span>
        <span class="metric__l">难度未标注</span>
        <span class="metric__go">去打标 →</span>
      </button>
    </div>

    <section class="zf-card filter-card">
      <div class="zf-card__body filter-bar">
        <el-input
          v-model="filters.search"
          placeholder="搜索题干"
          clearable
          class="filter-search"
        />
        <el-select v-model="filters.type" placeholder="全部题型" style="width: 132px">
          <el-option label="全部题型" value="" />
          <el-option
            v-for="t in Q.QUESTION_TYPE_OPTIONS"
            :key="t.value"
            :label="t.label"
            :value="t.value"
          />
        </el-select>
        <el-select
          v-model="filters.difficultyBand"
          placeholder="全部难度"
          style="width: 116px"
        >
          <el-option
            v-for="b in DIFFICULTY_BANDS"
            :key="b.value"
            :label="b.label"
            :value="b.value"
          />
        </el-select>
        <el-select
          v-model="filters.cognitiveLevel"
          placeholder="不限认知"
          style="width: 124px"
        >
          <el-option
            v-for="c in Q.COGNITIVE_LEVEL_FILTER_OPTIONS"
            :key="c.value"
            :label="c.label"
            :value="c.value"
          />
        </el-select>
        <el-select v-model="filters.hasFigure" placeholder="不限配图" style="width: 118px">
          <el-option label="不限配图" value="" />
          <el-option label="含配图" value="true" />
          <el-option label="不含配图" value="false" />
        </el-select>
        <!-- ★ 知识点筛选（`P1-25b`）：原来只能靠知识体系页带 `?nodeId=` 进来 -->
        <el-select
          v-model="nodeId"
          filterable
          clearable
          placeholder="全部知识点"
          style="width: 200px"
        >
          <el-option label="全部知识点" :value="undefined" />
          <el-option
            v-for="n in nodeOptions"
            :key="n.id"
            :label="`${n.code} ${n.name}`"
            :value="n.id"
          />
        </el-select>
        <el-button
          :type="moreOpen ? 'primary' : ''"
          :plain="!moreOpen"
          @click="moreOpen = !moreOpen"
        >
          更多筛选
          <span v-if="moreActiveCount" class="more-badge">{{ moreActiveCount }}</span>
        </el-button>
        <span v-if="isPublic" class="zf-dim pub-tip">
          公共题不能直接组卷，请先下载到本校
        </span>
      </div>
      <div v-if="moreOpen" class="zf-card__body more-bar">
        <el-select v-model="filters.status" placeholder="全部状态" style="width: 124px">
          <el-option label="全部状态" value="" />
          <el-option
            v-for="(l, v) in Q.QUESTION_STATUS_LABEL"
            :key="v"
            :label="l"
            :value="v"
          />
        </el-select>
        <el-checkbox v-if="!isPublic" v-model="filters.figurePending">
          只看配图待确认
        </el-checkbox>
        <el-checkbox v-if="!isPublic" v-model="filters.onlyUsable">
          只显示可用于组卷的题
        </el-checkbox>
      </div>
      <div v-if="activeChips.length" class="zf-card__body chips-bar">
        <span class="chips-label">已选</span>
        <el-tag
          v-for="c in activeChips"
          :key="c.key"
          size="small"
          closable
          @close="c.clear()"
        >
          {{ c.label }}
        </el-tag>
        <el-button text size="small" @click="clearAllFilters">清空</el-button>
      </div>
    </section>

    <el-alert
      v-if="errorMsg"
      type="error"
      :closable="false"
      show-icon
      title="加载失败"
      :description="errorMsg"
    />

    <section class="zf-card">
      <div class="list-head">
        <span class="list-head__t">{{ isPublic ? '公共题库' : '题目列表' }}</span>
        <span class="zf-dim">共 {{ total }} 题</span>
        <div class="sp"></div>
        <div class="viewseg">
          <button
            type="button"
            :class="{ on: viewMode === 'list' }"
            @click="setView('list')"
          >
            列表
          </button>
          <button
            type="button"
            :class="{ on: viewMode === 'card' }"
            @click="setView('card')"
          >
            卡片
          </button>
        </div>
      </div>

      <el-table
        v-if="viewMode === 'list'"
        ref="tableRef"
        v-loading="loading"
        :data="rows"
        style="width: 100%"
        row-key="id"
        size="default"
        class="qb-table"
        @selection-change="onSelectionChange"
        @row-click="onRowClick"
      >
        <!-- ★ 公共 Tab 不提供勾选：这里的题都不是本校的，
             批量操作一个都不该有 -->
        <el-table-column v-if="!isPublic" type="selection" width="44" />
        <el-table-column label="题号" width="76">
          <template #default="{ row }">
            <span class="qid">#{{ row.id }}</span>
          </template>
        </el-table-column>
        <el-table-column label="题型" width="120">
          <template #default="{ row }">
            <el-tag size="small" effect="plain">{{ typeLabel(row.type) }}</el-tag>
            <!-- ★ 整题化之后，「分析题」有两种形态：一题多问与单问。
                 没有这个角标，列表上它们长得完全一样。 -->
            <el-tag
              v-if="row.sub_count > 0"
              size="small"
              type="info"
              effect="plain"
              class="qz-subtag"
            >
              整题 · {{ row.sub_count }} 问
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="题干" min-width="360">
          <template #default="{ row }">
            <!-- ★ 点题干进详情；整行也可点 -->
            <a href="javascript:void(0)" class="stem-link" @click.stop="openDetail(row)">
              <MathText mode="text" :source="row.stem_preview" />
            </a>
            <div class="stem-meta">
              <span v-if="row.has_figure" class="figchip">图 {{ row.figure_count }}</span>
              <el-tag
                v-if="row.source_drift"
                size="small"
                type="warning"
                effect="plain"
              >
                来源已更新
              </el-tag>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="96">
          <template #default="{ row }">
            <el-tag size="small" :type="studentStatus(row.status)">
              {{ statusLabel(row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="难度" width="120">
          <template #default="{ row }">
            <!-- ★ 后端给的是字符串（Decimal 序列化成 "3.00"），
                 不能直接 .toFixed() -->
            <span v-if="row.difficulty_effective" class="diff">
              <span class="zf-num">
                {{ Number(row.difficulty_effective).toFixed(2) }}
              </span>
              <span class="diff__band">
                {{ Q.DIFFICULTY_BAND_LABEL[row.difficulty_band] ?? row.difficulty_band }}
              </span>
            </span>
            <span v-else class="zf-dim">—</span>
          </template>
        </el-table-column>
        <el-table-column label="认知" width="82">
          <template #default="{ row }">
            <el-tag v-if="row.cognitive_level" size="small" type="info">
              {{ Q.COGNITIVE_LEVEL_LABEL[row.cognitive_level] ?? row.cognitive_level }}
            </el-tag>
            <span v-else class="zf-dim">—</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" :width="isPublic ? 128 : 168" fixed="right">
          <template #default="{ row }">
            <el-button size="small" text type="primary" @click.stop="openDetail(row)">
              详情
            </el-button>
            <!-- ★ 公共 Tab 只有「下载」一个动作 -->
            <el-button
              v-if="isPublic"
              size="small"
              text
              type="success"
              @click.stop="openDownload(row)"
            >
              下载到本校
            </el-button>
            <!-- ★ 私有 Tab：「提交到公共库」（U13 的入口）。
                 状态是否允许**不做前端预判**——判据只维护一份（后端）。 -->
            <el-button
              v-else-if="auth.can('question.public.submit')"
              size="small"
              text
              type="info"
              @click.stop="submitRow(row)"
            >
              提交公共库
            </el-button>
          </template>
        </el-table-column>
        <template #empty>
          <div class="qb-empty">
            <span>{{ loading ? '读取中…' : '没有符合条件的题目' }}</span>
            <el-button
              v-if="!loading && activeChips.length"
              size="small"
              @click="clearAllFilters"
            >
              清空筛选
            </el-button>
          </div>
        </template>
      </el-table>

      <!-- ★ 卡片视图：题干两行直读、配图与难度进卡片底部 —— 适合浏览找题 -->
      <div v-else v-loading="loading" class="qcards">
        <article
          v-for="row in rows"
          :key="row.id"
          class="qcard"
          :class="{ 'is-selected': isSelected(row) }"
          @click="openDetail(row)"
        >
          <div class="qcard__top">
            <el-checkbox
              v-if="!isPublic"
              :model-value="isSelected(row)"
              @click.stop
              @change="toggleCard(row)"
            />
            <el-tag size="small" effect="plain">{{ typeLabel(row.type) }}</el-tag>
            <el-tag size="small" :type="studentStatus(row.status)">
              {{ statusLabel(row.status) }}
            </el-tag>
            <el-tag v-if="row.sub_count > 0" size="small" type="info" effect="plain">
              整题 · {{ row.sub_count }} 问
            </el-tag>
            <div class="sp"></div>
            <span v-if="row.has_figure" class="figchip">图 {{ row.figure_count }}</span>
          </div>
          <div class="qcard__stem">
            <MathText mode="text" :source="row.stem_preview" />
          </div>
          <div class="qcard__meta">
            <span v-if="row.difficulty_effective" class="diff">
              <span class="zf-num">
                {{ Number(row.difficulty_effective).toFixed(2) }}
              </span>
              <span class="diff__band">
                {{ Q.DIFFICULTY_BAND_LABEL[row.difficulty_band] ?? row.difficulty_band }}
              </span>
            </span>
            <span v-if="row.cognitive_level">
              认知
              {{ Q.COGNITIVE_LEVEL_LABEL[row.cognitive_level] ?? row.cognitive_level }}
            </span>
            <span v-if="row.source_drift" class="drift">来源已更新</span>
          </div>
          <div class="qcard__acts">
            <el-button size="small" text type="primary" @click.stop="openDetail(row)">
              详情
            </el-button>
            <el-button
              v-if="isPublic"
              size="small"
              text
              type="success"
              @click.stop="openDownload(row)"
            >
              下载到本校
            </el-button>
            <el-button
              v-else-if="auth.can('question.public.submit')"
              size="small"
              text
              type="info"
              @click.stop="submitRow(row)"
            >
              提交公共库
            </el-button>
          </div>
        </article>
        <div v-if="!rows.length && !loading" class="qb-empty qb-empty--card">
          <span>没有符合条件的题目</span>
          <el-button
            v-if="activeChips.length"
            size="small"
            @click="clearAllFilters"
          >
            清空筛选
          </el-button>
        </div>
      </div>

      <div class="pager">
        <el-pagination
          v-model:current-page="page"
          v-model:page-size="pageSize"
          :total="total"
          :page-sizes="[20, 50, 100]"
          layout="total, sizes, prev, pager, next"
          background
        />
      </div>
    </section>

    <!-- ★ 批量浮条：勾选后出现，取消勾选即消失 —— 不再占着筛选条里的位置 -->
    <transition name="batchup">
      <div v-if="!isPublic && selected.length" class="batchbar">
        <span>已选 <b>{{ selected.length }}</b> 题</span>
        <div class="sp"></div>
        <el-button size="small" @click="clearSelection">取消选择</el-button>
        <el-button size="small" type="primary" @click="batchApprove">
          批量通过
        </el-button>
      </div>
    </transition>
    </template>

    <QuestionDetailDrawer
      v-model="detailOpen"
      :question-id="detailId"
      :readonly="isPublic"
      @saved="onSaved"
      @deleted="onDeleted"
    />
    <QuestionCreateDrawer v-model="createOpen" @created="onCreated" />
    <!-- ★ AI 生题：生成完的题可以在抽屉里直接点开审阅（复用本页的详情抽屉），
         避免老师「生成 → 关抽屉 → 自己在题库里翻」来回找。 -->
    <AiGenerateDrawer
      v-model="aiOpen"
      @generated="onAiGenerated"
      @open-question="onAiOpenQuestion"
      @show-drafts="showAiDrafts"
    />

    <!-- 下载到本校：两步 —— 先选接收课程，再把原题考点映射到**自己的**树上（D6） -->
    <el-dialog v-model="downloadOpen" title="下载到本校私有库" width="600px">
      <p class="zf-muted dl-tip">
        下载得到的是<b>草稿</b>副本，需本校审核通过后才能组卷。
      </p>
      <el-form label-width="88px">
        <el-form-item label="接收课程">
          <el-select
            v-model="downloadCourseId"
            placeholder="选择我自己的课程"
            style="width: 100%"
          >
            <el-option
              v-for="c in courseOptions"
              :key="c.id"
              :label="`${c.name}（${c.code}）`"
              :value="c.id"
            />
          </el-select>
          <!-- ★ 一门课都没有时不能只留一个空下拉（D6：教师账号一开始是干净的，
               必须引导他先去挂载/新建，否则「下载」这个按钮永远点不动）。 -->
          <p v-if="!courseOptions.length" class="dl-warn">
            你还没有自己的课程。请先到「知识体系管理」新建一门课，
            或从公共课程库挂载一门，再回来下载。
          </p>
        </el-form-item>
      </el-form>

      <div v-if="downloadCourseId" class="dl-bind">
        <div class="dl-bind__head">
          <span class="dl-bind__t">原题的考点 → 你的知识点</span>
          <span class="zf-dim">不选也能下载，但没绑定的题不进组卷池</span>
        </div>
        <p v-if="loadingSources" class="zf-dim dl-tip dl-tip--tight">
          正在读取原题考点…
        </p>
        <p v-else-if="!downloadSources.length" class="zf-dim dl-tip dl-tip--tight">
          {{ downloadSourceNote || '这道题没有关联知识点，可以直接下载' }}
        </p>
        <template v-else>
          <div
            v-for="src in downloadSources"
            :key="src.code"
            class="dl-bind__row"
          >
            <div class="dl-bind__name">
              <el-tag
                v-if="src.is_primary"
                size="small"
                type="primary"
                effect="plain"
              >主考点</el-tag>
              <span class="dl-bind__label">{{ src.name }}</span>
              <span
                v-if="src.chapter_name || src.task_name"
                class="zf-dim dl-bind__path"
              >{{ [src.chapter_name, src.task_name].filter(Boolean).join(' / ') }}</span>
            </div>
            <el-select
              v-model="downloadMap[src.code]"
              clearable
              filterable
              :loading="loadingTree"
              placeholder="暂不绑定"
              size="small"
              style="width: 100%"
            >
              <el-option
                v-for="n in downloadTree"
                :key="n.id"
                :label="`${n.chapterName} / ${n.taskName} / ${n.name}`"
                :value="n.id"
              />
            </el-select>
          </div>
        </template>
      </div>

      <template #footer>
        <el-button @click="downloadOpen = false">取消</el-button>
        <el-button type="primary" :loading="downloading" @click="confirmDownload">
          下载
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.page-title {
  margin: 0;
  font-size: var(--zf-text-2xl);
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-text-primary);
}
.dl-tip--tight {
  margin: 4px 0 8px;
}
.dl-warn {
  margin: 6px 0 0;
  font-size: var(--zf-text-xs);
  color: var(--zf-danger, #e5484d);
  line-height: 1.5;
}
.dl-bind {
  margin-top: var(--zf-space-3);
  padding-top: var(--zf-space-3);
  border-top: 1px dashed var(--zf-border-subtle);
}
.dl-bind__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--zf-space-2);
  margin-bottom: 6px;
  flex-wrap: wrap;
  font-size: var(--zf-text-xs);
}
.dl-bind__t {
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-text-primary);
}
.dl-bind__row {
  margin-bottom: 10px;
}
.dl-bind__name {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 4px;
  font-size: var(--zf-text-sm);
  color: var(--zf-text-primary);
  flex-wrap: wrap;
}
.dl-bind__label {
  font-weight: var(--zf-weight-medium);
}
.dl-bind__path {
  font-size: var(--zf-text-xs);
}
.qb-head {
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--zf-space-3);
}
.qb-head__acts {
  flex-wrap: wrap;
}

/* ════ 概览卡 ════ */
.metric-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: var(--zf-space-3);
}
.metric {
  display: flex;
  flex-direction: column;
  gap: 2px;
  text-align: left;
  padding: 14px 16px;
  background: var(--zf-bg-surface, #fff);
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-lg, 12px);
  cursor: pointer;
  font: inherit;
  transition: border-color 120ms, box-shadow 120ms;
}
.metric:hover {
  border-color: var(--zf-brand-border, #b5d4f4);
  box-shadow: 0 1px 6px rgba(24, 95, 165, 0.08);
}
.metric__n {
  font-size: 26px;
  font-weight: var(--zf-weight-semibold);
  line-height: 1.2;
  color: var(--zf-text-primary);
  font-variant-numeric: tabular-nums;
}
.metric.is-alert .metric__n {
  color: var(--zf-danger, #e5484d);
}
.metric__l {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}
.metric__go {
  margin-top: 6px;
  font-size: var(--zf-text-xs);
  color: var(--zf-brand);
}
.metric:hover .metric__go {
  text-decoration: underline;
}
@media (max-width: 900px) {
  .metric-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

/* ════ 筛选 ════ */
.filter-bar {
  display: flex;
  align-items: center;
  gap: var(--zf-space-3);
  flex-wrap: wrap;
}
.filter-search {
  width: 240px;
}
.more-bar {
  display: flex;
  align-items: center;
  gap: var(--zf-space-3);
  flex-wrap: wrap;
  border-top: 1px dashed var(--zf-border-subtle);
}
.more-badge {
  display: inline-block;
  margin-left: 4px;
  padding: 0 5px;
  border-radius: 999px;
  background: var(--zf-brand);
  color: #fff;
  font-size: 11px;
  line-height: 15px;
}
.el-button--primary .more-badge {
  background: #fff;
  color: var(--zf-brand);
}
.chips-bar {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  border-top: 1px solid var(--zf-border-subtle);
}
.chips-label {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}

/* ════ 列表头 + 视图切换 ════ */
.list-head {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  padding: 10px var(--zf-space-5);
  border-bottom: 1px solid var(--zf-border-subtle);
}
.list-head__t {
  font-size: var(--zf-text-sm);
  font-weight: var(--zf-weight-semibold);
}
.sp {
  flex: 1;
}
.viewseg {
  display: flex;
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-sm);
  overflow: hidden;
}
.viewseg button {
  padding: 3px 12px;
  font-size: var(--zf-text-xs);
  background: transparent;
  border: none;
  cursor: pointer;
  color: var(--zf-text-secondary);
}
.viewseg button.on {
  background: var(--zf-brand-subtle);
  color: var(--zf-brand);
  font-weight: var(--zf-weight-semibold);
}
.viewseg button + button {
  border-left: 1px solid var(--zf-border-subtle);
}

/* ════ 表格行内直读 ════ */
.qid {
  font-family: var(--zf-font-mono);
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}
.stem-link {
  color: var(--zf-text-primary);
  text-decoration: none;
}
.stem-link:hover {
  color: var(--zf-brand);
  text-decoration: underline;
}
.stem-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 3px;
  min-height: 16px;
}
.figchip {
  font-size: 11px;
  line-height: 18px;
  padding: 0 7px;
  border-radius: 4px;
  background: var(--zf-brand-subtle);
  color: var(--zf-brand);
}
.qb-table :deep(.el-table__row) {
  cursor: pointer;
}

/* ★ 难度：数值与档位必须**显式**留出间距。
   靠模板里的换行/空格不可靠 —— Vue 会折叠空白，
   结果渲染成「3.00MEDIUM」这种贴在一起的文本。 */
.diff {
  display: inline-flex;
  align-items: baseline;
  gap: 6px;
}
.diff__band {
  color: var(--zf-text-secondary);
  font-size: var(--zf-text-xs);
}

/* ════ 卡片视图 ════ */
.qcards {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--zf-space-3);
  padding: var(--zf-space-4) var(--zf-space-5);
}
@media (max-width: 1100px) {
  .qcards {
    grid-template-columns: 1fr;
  }
}
.qcard {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 14px;
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-md, 10px);
  background: var(--zf-bg-surface, #fff);
  cursor: pointer;
}
.qcard:hover {
  border-color: var(--zf-brand-border, #b5d4f4);
}
.qcard.is-selected {
  border-color: var(--zf-brand);
  background: var(--zf-brand-subtle);
}
.qcard__top {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.qcard__stem {
  font-size: var(--zf-text-sm);
  color: var(--zf-text-primary);
  line-height: 1.6;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.qcard__meta {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}
.qcard__acts {
  display: flex;
  justify-content: flex-end;
  gap: 4px;
  padding-top: 6px;
  border-top: 1px dashed var(--zf-border-subtle);
}
.drift {
  color: var(--zf-warning, #b8860b);
}

/* ════ 空态 ════ */
.qb-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--zf-space-2);
  padding: 40px 0;
  font-size: var(--zf-text-sm);
  color: var(--zf-text-tertiary);
}
.qb-empty--card {
  grid-column: 1 / -1;
  padding: 60px 0;
}

.pager {
  display: flex;
  justify-content: flex-end;
  padding: var(--zf-space-4) var(--zf-space-5);
  border-top: 1px solid var(--zf-border-subtle);
}

/* ════ 批量浮条 ════ */
.batchbar {
  position: fixed;
  left: 50%;
  bottom: 24px;
  transform: translateX(-50%);
  z-index: 30;
  display: flex;
  align-items: center;
  gap: var(--zf-space-3);
  min-width: 380px;
  padding: 10px 18px;
  background: var(--zf-bg-surface, #fff);
  border: 1px solid var(--zf-border-subtle);
  border-radius: 999px;
  box-shadow: 0 8px 24px rgba(28, 28, 26, 0.14);
  font-size: var(--zf-text-sm);
}
.batchup-enter-active,
.batchup-leave-active {
  transition: opacity 160ms ease, transform 160ms ease;
}
.batchup-enter-from,
.batchup-leave-to {
  opacity: 0;
  transform: translate(-50%, 10px);
}

/* ════ 双轨 ════ */
.bank-tabs {
  margin-bottom: var(--zf-space-1);
}
.pub-tip {
  font-size: var(--zf-text-xs);
}
.dl-tip {
  margin: 0 0 var(--zf-space-3);
  font-size: var(--zf-text-xs);
  line-height: var(--zf-leading-loose);
}
/* 题型列里的「整题 · N 问」角标：换行显示，不把题型名挤掉 */
.qz-subtag {
  margin-top: 2px;
  display: inline-block;
}
</style>
