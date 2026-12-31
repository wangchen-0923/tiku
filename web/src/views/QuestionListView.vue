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
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import QuestionDetailDrawer from '@/components/QuestionDetailDrawer.vue'
import AiGenerateDrawer from '@/components/AiGenerateDrawer.vue'
import MySharesPanel from '@/components/MySharesPanel.vue'
import FigureImage from '@/components/FigureImage.vue'
import MediaLightbox from '@/components/ui/MediaLightbox.vue'
import QuickPasteDrawer from '@/components/question/QuickPasteDrawer.vue'
import { layoutToCols, resolveOptionLayout } from '@/utils/optionLayout'
import { resolveFigureLayout } from '@/utils/figureLayout'
import QuestionStudioDrawer from '@/components/question/QuestionStudioDrawer.vue'
import CollectionSidebar from '@/components/question/CollectionSidebar.vue'
import SharedPacksPanel from '@/components/question/SharedPacksPanel.vue'
import QuestionExportDialog from '@/components/question/QuestionExportDialog.vue'
import { loadFigureImage } from '@/utils/figureImage'
import { ApiError } from '@/api/http'
import * as Q from '@/api/questionbank'
import MathText from '@/components/MathText.vue'
import type { QuestionBrief } from '@/api/questionbank'
// ★ 知识点下拉（`P1-25b`）要用到课程与知识点列表
import * as K from '@/api/knowledge'
import { flattenNodes, getCourseTree } from '@/api/knowledge'
import type { CourseTree, TreeNode } from '@/api/knowledge'
import { useAuthStore } from '@/stores/auth'
import EmptyState from '@/components/ui/EmptyState.vue'
import FilterBar from '@/components/ui/FilterBar.vue'
import PageHeader from '@/components/ui/PageHeader.vue'
import SelectionBar, { type BatchAction } from '@/components/ui/SelectionBar.vue'
import SkeletonBlock from '@/components/ui/SkeletonBlock.vue'
import StatTile from '@/components/ui/StatTile.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import KnowledgeSidebarTree from '@/components/question/KnowledgeSidebarTree.vue'
import PaperCartDock from '@/components/question/PaperCartDock.vue'
import { usePaperCartStore } from '@/stores/paperCart'
import { failureSummary, runBatch } from '@/utils/batch'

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
const bank = ref<'private' | 'packs' | 'public' | 'shared'>(
  route.query.bank === 'public'
    ? 'public'
    : route.query.bank === 'shared'
      ? 'shared'
      : route.query.bank === 'packs'
        ? 'packs'
        : 'private',
)
const isPublic = computed(() => bank.value === 'public')
const isPacks = computed(() => bank.value === 'packs')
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
  qualityIssue: '',
  /** ★ 只看「配图待确认」的题（首页待办卡带 `?figurePending=1` 跳进来） */
  figurePending: route.query.figurePending === '1',
  onlyUsable: true,
  /** ★ 只看没组过卷的题：题库 2000 道，人下意识会从眼熟那几道里挑 */
  unused: false,
})

/**
 * 课程筛选 + 「章 → 任务 → 知识点」级联筛选。
 *
 * 旧实现只取 `listCourses()` 第一门课的扁平知识点：多课程时零件测量的题
 * 根本选不到。现在课程单独选，级联树来自该课程 `getCourseTree()`，
 * 允许在任意层级停下（章=整章题，任务=整任务题，知识点=沿用 node_id）。
 * 三个 ID 至多一个非空，由级联最后一项决定。
 */
type SelectedKnowledge = { level: 'chapter' | 'task' | 'node'; id: number }

const numQuery = (key: string): number | undefined => {
  const n = Number(route.query[key])
  return Number.isFinite(n) && n > 0 ? n : undefined
}
const filterCourseId = ref<number | undefined>(numQuery('courseId'))
const chapterId = ref<number | undefined>(numQuery('chapterId'))
const taskId = ref<number | undefined>(numQuery('taskId'))
const nodeId = ref<number | undefined>(numQuery('nodeId'))
const knowledgePath = ref<string[]>([])
const courseOptions = ref<Array<{ id: number; name: string; code: string }>>([])
const courseTrees = ref<Record<number, CourseTree>>({})
const knowledgeLoading = ref(false)
const knowledgeError = ref('')
let restoringKnowledge = false

function findKnowledgePath(tree: CourseTree | undefined, target: SelectedKnowledge): string[] {
  if (!tree) return []
  for (const part of tree.parts) {
    for (const ch of part.chapters) {
      if (target.level === 'chapter' && ch.id === target.id) return [`chapter:${ch.id}`]
      for (const t of ch.children ?? []) {
        if (target.level === 'task' && t.id === target.id) return [`chapter:${ch.id}`, `task:${t.id}`]
        for (const n of t.children ?? []) {
          if (target.level === 'node' && n.id === target.id) return [`chapter:${ch.id}`, `task:${t.id}`, `node:${n.id}`]
        }
      }
    }
  }
  return []
}

function querySelectedKnowledge(): SelectedKnowledge | null {
  if (chapterId.value) return { level: 'chapter', id: chapterId.value }
  if (taskId.value) return { level: 'task', id: taskId.value }
  if (nodeId.value) return { level: 'node', id: nodeId.value }
  return null
}

const knowledgeLabel = computed(() => {
  const sel = querySelectedKnowledge()
  if (!sel) return ''
  const label = sel.level === 'chapter' ? '章节' : sel.level === 'task' ? '任务' : '知识点'
  for (const tree of Object.values(courseTrees.value)) {
    for (const part of tree.parts) for (const ch of part.chapters) {
      if (sel.level === 'chapter' && ch.id === sel.id) return `${label}：${ch.name}`
      for (const t of ch.children ?? []) {
        if (sel.level === 'task' && t.id === sel.id) return `${label}：${t.name}`
        for (const n of t.children ?? []) if (sel.level === 'node' && n.id === sel.id) return `${label}：${n.name}`
      }
    }
  }
  return `${label} #${sel.id}`
})

function restoreKnowledgePathFromQuery(): void {
  if (knowledgePath.value.length) return
  const sel = querySelectedKnowledge()
  if (!sel) return
  const candidates = filterCourseId.value
    ? [filterCourseId.value]
    : courseOptions.value.map((c) => c.id)
  for (const cid of candidates) {
    if (!filterCourseId.value) filterCourseId.value = cid
    const path = findKnowledgePath(courseTrees.value[cid], sel)
    if (path.length) { knowledgePath.value = path; return }
  }
}

async function loadKnowledgeOptions() {
  knowledgeLoading.value = true
  knowledgeError.value = ''
  try {
    const courses = await K.listCourses()
    courseOptions.value = (courses.items ?? []).map((c) => ({ id: c.id, name: c.name, code: c.code }))
    const pairs = await Promise.all(courseOptions.value.map(async (c) => {
      try {
        const tree = await K.getCourseTree(c.id)
        return [c.id, tree] as const
      } catch { return null }
    }))
    courseTrees.value = Object.fromEntries(pairs.filter((p): p is readonly [number, CourseTree] => p !== null))
    restoringKnowledge = true
    restoreKnowledgePathFromQuery()
    await nextTick()
    restoringKnowledge = false
  } catch (e) {
    courseOptions.value = []
    knowledgeError.value = e instanceof Error ? e.message : '课程目录加载失败'
  } finally {
    knowledgeLoading.value = false
  }
}

function clearKnowledgeSelection(): void {
  knowledgePath.value = []
  chapterId.value = undefined
  taskId.value = undefined
  nodeId.value = undefined
}

function syncKnowledgeQuery(): void {
  const q = { ...route.query }
  for (const k of ['courseId', 'chapterId', 'taskId', 'nodeId']) delete q[k]
  if (filterCourseId.value) q.courseId = String(filterCourseId.value)
  if (chapterId.value) q.chapterId = String(chapterId.value)
  if (taskId.value) q.taskId = String(taskId.value)
  if (nodeId.value) q.nodeId = String(nodeId.value)
  void router.replace({ query: q })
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
/** 新建抽屉（保留备用）与全新建编工作台 */
const QUALITY_ISSUE_OPTIONS = [
  { value: 'composite_figure', label: '疑似合成配图（题干+选项混图）' },
  { value: 'missing_fig_or_opt', label: '缺配图或空选项' },
  { value: 'dirty_text_formula', label: '公式/排版异常' },
  { value: 'template_explanation', label: '解析缺失或模板句' },
  { value: 'missing_meta', label: '缺少知识点或认知层次' },
]

const studioOpen = ref(false)
const studioQuestionId = ref<number | null>(null)
const quickPasteOpen = ref(false)

/** 题夹与标签状态 */
const sidebarTab = ref<'collection' | 'knowledge'>('collection')
const collections = ref<Q.QuestionCollection[]>([])
const myTags = ref<Q.MyTagStat[]>([])
const activeCollectionId = ref<number | null>(null)
const activeStarred = ref(false)
const activeTag = ref('')
const ordering = ref('newest')

/** 导出 Word 与灯箱 */
const exportOpen = ref(false)
const exportQuestionIds = ref<number[]>([])
const exportCollectionId = ref<number | null>(null)
const exportTitle = ref('知否精选习题')
const lightboxOpen = ref(false)
const lightboxSrc = ref('')
const lightboxTitle = ref('')

/** 批量加入题夹 & 批量改标签/难度弹窗 */
const batchColOpen = ref(false)
const batchTargetColId = ref<number | null>(null)
const batchMetaOpen = ref(false)
const batchAddTag = ref('')
const batchDifficulty = ref<number>(0)
const packsPanelRef = ref<InstanceType<typeof SharedPacksPanel> | null>(null)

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

/**
 * 当前筛选条件（不含分页）。
 *
 * ★ 抽出来是为了「选择全部 N 条」能复用**同一份**条件 ——
 *   在另一处再拼一遍，早晚会漏掉某个筛选，表现成「全选后数量比列表多」。
 */
function queryOf(): Omit<Q.ListQuestionParams, 'page' | 'pageSize'> {
  return {
    keyword: filters.search || undefined,
    type: filters.type || undefined,
    status: filters.status || undefined,
    difficultyBand: filters.difficultyBand || undefined,
    cognitiveLevel: filters.cognitiveLevel || undefined,
    hasFigure: filters.hasFigure === '' ? undefined : filters.hasFigure === 'true',
    qualityIssue: filters.qualityIssue || undefined,
    // ★ 公共 Tab 下这两个筛选没有意义（公共题不看配图待确认、也不能组卷），
    //   一并置空，避免把私有 Tab 的状态带到公共查询里
    figurePending: isPublic.value ? undefined : filters.figurePending,
    unused: isPublic.value ? undefined : filters.unused,
    onlyUsable: isPublic.value ? undefined : filters.onlyUsable,
    courseId: filterCourseId.value,
    chapterId: chapterId.value,
    taskId: taskId.value,
    nodeId: nodeId.value,
    // 「我的共享」不走这个接口（上面已 return），这里只可能是两种
    bank: isPublic.value ? 'public' : 'private',
    collectionId: isPublic.value ? undefined : (activeCollectionId.value ?? undefined),
    starred: isPublic.value ? undefined : (activeStarred.value || undefined),
    tag: isPublic.value ? undefined : (activeTag.value || undefined),
    ordering: ordering.value || undefined,
  }
}

async function load(): Promise<void> {
  // 「我的共享」「专题题包」走自己的接口，不查私库也不查公共库
  if (isShared.value || isPacks.value) return
  loading.value = true
  errorMsg.value = ''
  try {
    const data = await Q.listQuestions({
      ...queryOf(),
      page: page.value,
      pageSize: pageSize.value,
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
// 课程或任一知识层级变了：回第 1 页、同步 URL 并重新拉。
watch([filterCourseId, chapterId, taskId, nodeId], () => {
  page.value = 1
  syncKnowledgeQuery()
  void load()
})

watch(filterCourseId, () => {
  if (restoringKnowledge) return
  clearKnowledgeSelection()
})

// 级联路径最后一个选中项就是筛选边界（允许只选章或只选任务）。
watch(knowledgePath, (path) => {
  const last = Array.isArray(path) ? String(path[path.length - 1] || '') : ''
  const [level, rawId] = last.split(':')
  const id = Number(rawId) > 0 ? Number(rawId) : undefined
  chapterId.value = level === 'chapter' ? id : undefined
  taskId.value = level === 'task' ? id : undefined
  nodeId.value = level === 'node' ? id : undefined
})

onMounted(async () => {
  // ★ 知识点下拉与主列表**并行**加载 —— 它是独立请求，
  //   串行会让首屏白等一个不阻塞列表的往返
  void loadKnowledgeOptions()
  void loadCollectionsAndTags()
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

/** 清掉章/任务/知识点选择，但保留已选课程。 */
function clearKnowledgeFilter(): void {
  clearKnowledgeSelection()
  syncKnowledgeQuery()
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

/* ── 批量操作（2026-12-04 统一到 SelectionBar）────────────────
   ★ 与试卷/作业/答题卡同一套：勾选后出现在表格上方，右上角是动作。
     原来这里是固定在屏幕底部的胶囊浮条 —— 和另外三张表两套语言，
     而且浮条会盖住最后几行与分页。 */
const batchKey = ref('')

const batchActions = computed<BatchAction[]>(() => {
  const approvable = selected.value.filter(
    (q) => q.status === 'DRAFT' || q.status === 'PENDING_REVIEW',
  )
  const deletable = selected.value.filter((q) => q.status === 'DRAFT')
  const acts: BatchAction[] = []
  if (selected.value.length) {
    acts.push({ key: 'cart', label: `加入试题篮 (${selected.value.length})` })
    acts.push({ key: 'collection', label: '加入题夹' })
    acts.push({ key: 'meta', label: '批量标签/难度' })
    acts.push({ key: 'export', label: '导出 Word' })
  }
  if (approvable.length) {
    acts.push({ key: 'approve', label: `通过 ${approvable.length} 题` })
  }
  if (deletable.length) {
    acts.push({ key: 'delete', label: `删除 ${deletable.length} 题`, danger: true })
  }
  return acts
})

async function onBatch(key: string): Promise<void> {
  if (key === 'approve') await batchApprove()
  else if (key === 'delete') await batchDelete()
  else if (key === 'cart') {
    for (const q of selected.value) {
      if (!cart.has(q.id)) {
        cart.add({
          id: q.id,
          type: q.type,
          typeLabel: typeLabel(q.type),
          stemPreview: q.stem_preview || q.stem || '',
          courseId: filterCourseId.value,
        })
      }
    }
    ElMessage.success(`已将 ${selected.value.length} 题加入试题篮`)
  } else if (key === 'collection') {
    batchTargetColId.value = collections.value[0]?.id ?? null
    batchColOpen.value = true
  } else if (key === 'meta') {
    batchAddTag.value = ''
    batchDifficulty.value = 0
    batchMetaOpen.value = true
  } else if (key === 'export') {
    exportQuestionIds.value = selected.value.map((q) => q.id)
    exportCollectionId.value = null
    exportTitle.value = `精选习题（${selected.value.length} 题）`
    exportOpen.value = true
  }
}

async function loadCollectionsAndTags(): Promise<void> {
  try {
    const [cols, tags] = await Promise.all([
      Q.listCollections(),
      Q.listMyTags(),
    ])
    collections.value = cols
    myTags.value = tags
  } catch {
    /* ignore */
  }
}

async function toggleStar(q: QuestionBrief): Promise<void> {
  const next = !q.is_starred
  try {
    await Q.updateQuestion(q.id, { is_starred: next, in_place: true })
    q.is_starred = next
    ElMessage.success(next ? '已加入星标收藏' : '已取消星标')
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '操作失败')
  }
}

function openStudio(id: number | null = null): void {
  studioQuestionId.value = id
  studioOpen.value = true
}

function onDetailEdit(id: number): void {
  detailOpen.value = false
  openStudio(id)
}

async function openFigureLightbox(fig: Q.QuestionFigure): Promise<void> {
  const url = fig.content_url || `/api/v1/media/assets/${fig.asset_id}/content/`
  try {
    lightboxSrc.value = await loadFigureImage(url)
    lightboxTitle.value = fig.caption || `配图 #${fig.id}`
    lightboxOpen.value = true
  } catch {
    ElMessage.error('图片加载失败')
  }
}

function onSelectAllCollection(): void {
  activeCollectionId.value = null
  activeStarred.value = false
  activeTag.value = ''
  page.value = 1
  void load()
}

function onSelectStarred(): void {
  activeCollectionId.value = null
  activeStarred.value = true
  activeTag.value = ''
  page.value = 1
  void load()
}

function onSelectCollection(id: number): void {
  activeCollectionId.value = id
  activeStarred.value = false
  activeTag.value = ''
  filters.onlyUsable = false
  page.value = 1
  void load()
}

function onSelectTag(tag: string): void {
  activeTag.value = tag
  page.value = 1
  void load()
}

function onExportCollection(col: Q.QuestionCollection): void {
  exportQuestionIds.value = []
  exportCollectionId.value = col.id
  exportTitle.value = col.name
  exportOpen.value = true
}

async function confirmBatchAddToCollection(): Promise<void> {
  if (!batchTargetColId.value) {
    ElMessage.warning('请选择目标题夹')
    return
  }
  try {
    await Q.mutateCollectionItems(
      batchTargetColId.value,
      'add',
      selected.value.map((q) => q.id),
    )
    ElMessage.success('已加入题夹')
    batchColOpen.value = false
    void loadCollectionsAndTags()
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '加入题夹失败')
  }
}

async function confirmBatchMeta(): Promise<void> {
  const tags = batchAddTag.value
    .split(/[,，]/)
    .map((s) => s.trim())
    .filter(Boolean)
  if (!tags.length && batchDifficulty.value <= 0) {
    ElMessage.warning('请填写标签或难度')
    return
  }
  try {
    await Q.batchUpdateQuestions({
      question_ids: selected.value.map((q) => q.id),
      add_tags: tags.length ? tags : undefined,
      difficulty: batchDifficulty.value > 0 ? batchDifficulty.value : undefined,
    })
    ElMessage.success('批量更新成功')
    batchMetaOpen.value = false
    void Promise.all([load(), loadCollectionsAndTags()])
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '批量更新失败')
  }
}

function onPackCloned(colId: number): void {
  void loadCollectionsAndTags()
  bank.value = 'private'
  onSelectCollection(colId)
}

/** 批量审核通过 */
async function batchApprove(): Promise<void> {
  const targets = selected.value.filter(
    (q) => q.status === 'DRAFT' || q.status === 'PENDING_REVIEW',
  )
  if (!targets.length) return
  batchKey.value = 'approve'
  try {
    // ★ 审核入参是 `action`，不是 `approve`
    const r = await runBatch(targets.map((q) => q.id), (id) =>
      Q.approveQuestion(id, { action: 'APPROVE' }),
    )
    await Promise.all([load(), loadStats(), loadCounts()])
    if (r.failed.length) {
      ElMessage.warning(
        `${r.ok} 题已通过，${r.failed.length} 题失败：${failureSummary(r.failed)}`,
      )
    } else {
      ElMessage.success(`${r.ok} 题已通过`)
    }
    clearSelection()
  } finally {
    batchKey.value = ''
  }
}

/** 批量删除：只对草稿开放 —— 已通过的题可能已被组卷引用，删了会让卷子缺题 */
async function batchDelete(): Promise<void> {
  const targets = selected.value.filter((q) => q.status === 'DRAFT')
  if (!targets.length) return
  try {
    await ElMessageBox.confirm(
      `删除选中的 ${targets.length} 道草稿题？删除后不可恢复。`,
      '批量删除题目',
      { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  batchKey.value = 'delete'
  try {
    const r = await runBatch(targets.map((q) => q.id), (id) => Q.deleteQuestion(id))
    await Promise.all([load(), loadStats(), loadCounts()])
    if (r.failed.length) {
      ElMessage.warning(
        `已删除 ${r.ok} 题，${r.failed.length} 题未成功：${failureSummary(r.failed)}`,
      )
    } else {
      ElMessage.success(`已删除 ${r.ok} 题`)
    }
    clearSelection()
  } finally {
    batchKey.value = ''
  }
}

const studentStatus = (s: string): 'success' | 'info' | 'warning' | 'danger' =>
  Q.QUESTION_STATUS_TONE[s] ?? 'info'

// ══════════════════════════════════════════════════
//  视图形态 / 筛选收拢
// ══════════════════════════════════════════════════

const viewMode = ref<'list' | 'card'>(
  localStorage.getItem('zf.qb.viewMode') === 'list' ? 'list' : 'card',
)
const treeOpen = ref(localStorage.getItem('zf.qb.treeOpen') !== '0')
const tableRef = ref<TableInstance>()
const cart = usePaperCartStore()

function toggleTree(): void {
  treeOpen.value = !treeOpen.value
  localStorage.setItem('zf.qb.treeOpen', treeOpen.value ? '1' : '0')
}

function onTreeSelect(payload: {
  level: 'all' | 'chapter' | 'task' | 'node'
  id?: number
}): void {
  if (payload.level === 'all') {
    clearKnowledgeSelection()
    return
  }
  const tree = filterCourseId.value ? courseTrees.value[filterCourseId.value] : undefined
  if (payload.id) {
    knowledgePath.value = findKnowledgePath(tree, {
      level: payload.level,
      id: payload.id,
    })
  }
}

function toggleCart(row: QuestionBrief): void {
  const added = cart.toggle({
    id: row.id,
    type: row.type,
    typeLabel: typeLabel(row.type),
    stemPreview: row.stem_preview || row.stem || '',
    courseId: filterCourseId.value,
  })
  ElMessage.success(added ? `已加入试题篮（共 ${cart.count} 题）` : '已从试题篮移除')
}

/** 题型中文名（列表与卡片共用一处，避免两处各写一份 find） */
function typeLabel(v: string): string {
  return Q.QUESTION_TYPE_OPTIONS.find((o) => o.value === v)?.label ?? v
}

function statusLabel(v: string): string {
  return Q.QUESTION_STATUS_LABEL[v] ?? v
}

// ══════════════════════════════════════════════════════════
//  题卡（A1/A4/A5）
// ══════════════════════════════════════════════════════════

/**
 * 难度柱要亮几根（1–5）。
 *
 * ★ 参考项目用 3 根柱对应"易/中/难"，我们的 `difficulty_effective` 是
 *   1.00–5.00 的连续值 —— 3 根柱会把 3.20 和 4.80 显示成一样。
 *   四舍五入到整数档，5 根柱才装得下这份精度。
 */
function diffSteps(row: QuestionBrief): number {
  const v = Number(row.difficulty_effective)
  if (!Number.isFinite(v)) return 0
  return Math.min(5, Math.max(1, Math.round(v)))
}

/**
 * 选项列数：按**最长选项的字数**，不是按选项个数。
 *
 * ★ `A. 3` 和 `A. 圆锥的侧面展开图是一个扇形` 需要的宽度完全不同 ——
 *   按个数排会把 4 个短选项排成竖列（浪费半屏），
 *   把 4 个长选项挤成 4 列（每列 6 个字，读不成句）。
 */
function cardOptionCols(row: QuestionBrief): 1 | 2 | 4 {
  const layout = resolveOptionLayout(row.option_layout, row.options ?? [], {
    hasOptionFigures: cardHasOptionFigures(row),
  })
  return layoutToCols(layout)
}

function cardStemFigures(row: QuestionBrief): Q.QuestionFigure[] {
  return (row.figures ?? []).filter(
    (f) => !String(f.attach_point || '').toUpperCase().startsWith('OPTION_'),
  )
}

function cardOptionFigure(row: QuestionBrief, opt: Q.QuestionOption): Q.QuestionFigure | null {
  const target = `OPTION_${String(opt.label || '').trim().toUpperCase()}`
  const found = (row.figures ?? []).find(
    (f) => String(f.attach_point || '').toUpperCase() === target,
  )
  if (found) return found
  if (opt.image_asset_id) {
    return {
      id: 0,
      asset_id: opt.image_asset_id,
      content_url: `/api/v1/media/assets/${opt.image_asset_id}/content/`,
      attach_point: target,
      seq_in_question: 0,
      caption: '',
      figure_category: '',
      description: '',
      review_status: 'CONFIRMED',
      binding_confidence: null,
      binding_method: 'MANUAL',
      quality_score: null,
      quality_flags: [],
    }
  }
  return null
}

function cardHasOptionFigures(row: QuestionBrief): boolean {
  return (row.options ?? []).some((o) => Boolean(cardOptionFigure(row, o)))
}

/** 失分率的颜色：≥60% 红、≥30% 橙、其余灰。只看数字，整串不染色 */
function lostTone(rate: number): string {
  if (rate >= 0.6) return 'is-hot'
  if (rate >= 0.3) return 'is-warm'
  return ''
}

/** 使用记录的一行文案；空串 = 新题，不占位置 */
function usageText(row: QuestionBrief): string {
  const u = row.usage
  if (!u) return ''
  if (u.exam_count > 0) {
    return u.lost_rate === null
      ? `考过 ${u.exam_count} 次 · 样本不足`
      : `考过 ${u.exam_count} 次`
  }
  if (u.used_papers > 0) return `组过 ${u.used_papers} 次，还没考过`
  return ''
}

/** 失分率百分比文案（`lost_rate` 是 0–1 的小数） */
function lostPct(rate: number): string {
  return `${Math.round(rate * 100)}%`
}

/** 使用记录的 tooltip：把两个口径的差别说清，否则「组过」和「考过」会被读成同义词 */
function usageTitle(row: QuestionBrief): string {
  const u = row.usage
  if (!u) return ''
  const parts: string[] = []
  if (u.used_papers) parts.push(`组进过 ${u.used_papers} 份卷子`)
  if (u.exam_count) parts.push(`有 ${u.exam_count} 场考试的作答记录`)
  if (u.lost_rate === null && u.exam_count) {
    parts.push(`每场作答人数少于 ${u.rate_min_n} 人，失分率不稳定，不显示`)
  }
  return parts.join('；')
}

/**
 * 题库为空时的三个入口（A2）。
 *
 * ★ 顺序按**省力程度**排：粘贴导入 → AI 出题 → 手动新建。
 *   最省力的排第一，最费劲的排最后 —— 老师会点第一个。
 * ★ 每个入口都写「怎么用」而不是功能名：「粘贴导入」和「导入」的区别
 *   只有一句说明能讲清。
 */
const QB_WAYS = [
  { key: 'import', title: '粘贴导入', desc: '从 Word 或文本粘贴，自动拆成题' },
  { key: 'ai', title: 'AI 出题', desc: '说清知识点和题量，逐题确认' },
  { key: 'create', title: '手动新建', desc: '单题补录，题干选项答案一起填' },
] as const

function runWay(key: string): void {
  if (key === 'import') void router.push({ name: 'ImportPaper' })
  else if (key === 'ai') aiOpen.value = true
  else {
    studioQuestionId.value = null
    studioOpen.value = true
  }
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

/**
 * 老师**主动**加的筛选（不含「只看可组卷」）。
 *
 * ★★ 为什么不能直接用 `activeChips.length`：
 *   `onlyUsable` 默认就是 true，它也会生成一个 chip（「只看可组卷 ×」）。
 *   而那是**默认值**，不是老师的筛选意图。
 *
 *   实测踩到过：题库 0 条时，页面显示「没有符合条件的题目 + 清空筛选」——
 *   老师点「清空」还是 0 条（因为清的只是默认值），只能反复点。
 *   而「题库还是空的 + 三个入口」才是此刻该说的话。
 */
/**
 * 当前页有没有任何一道题标了认知层级。
 *
 * ★★ 全空时**不渲染「认知」列**（2026-12-03）：一列 82px 全是「—」，
 *   没有任何信息量，却把题干挤窄、让长题干多折一行。
 *   实测题库 6 行里 5 行是「—」——不是偶发，是这一维压根没在用。
 *   将来标了会自动出现（判据是当前页数据，不是配置开关）。
 */
const hasCognitive = computed(() =>
  rows.value.some((r) => !!r.cognitive_level),
)

const hasManualFilter = computed(
  () =>
    !!(
      filters.search ||
      filters.type ||
      filters.status ||
      filters.difficultyBand ||
      filters.cognitiveLevel ||
      filters.hasFigure ||
      filters.qualityIssue ||
      filters.figurePending ||
      filters.unused ||
      filterCourseId.value ||
      chapterId.value ||
      taskId.value ||
      nodeId.value ||
      activeCollectionId.value !== null ||
      activeStarred.value ||
      activeTag.value
    ),
)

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
  if (filters.qualityIssue) {
    out.push({
      key: 'qualityIssue',
      label: QUALITY_ISSUE_OPTIONS.find((x) => x.value === filters.qualityIssue)?.label ?? filters.qualityIssue,
      clear: () => (filters.qualityIssue = ''),
    })
  }
  if (filterCourseId.value) {
    const c = courseOptions.value.find((x) => x.id === filterCourseId.value)
    out.push({
      key: 'course',
      label: `课程：${c?.name ?? `#${filterCourseId.value}`}`,
      clear: () => { filterCourseId.value = undefined },
    })
  }
  if (querySelectedKnowledge()) {
    out.push({
      key: 'knowledge',
      label: knowledgeLabel.value,
      clear: clearKnowledgeFilter,
    })
  }
  if (filters.figurePending && !isPublic.value) {
    out.push({
      key: 'figPending',
      label: '只看配图待确认',
      clear: () => (filters.figurePending = false),
    })
  }
  if (filters.unused && !isPublic.value) {
    out.push({
      key: 'unused',
      label: '没组过卷',
      clear: () => (filters.unused = false),
    })
  }
  if (activeCollectionId.value !== null && !isPublic.value) {
    const col = collections.value.find((c) => c.id === activeCollectionId.value)
    out.push({
      key: 'collection',
      label: `题夹：${col?.name ?? `#${activeCollectionId.value}`}`,
      clear: () => { activeCollectionId.value = null },
    })
  }
  if (activeStarred.value && !isPublic.value) {
    out.push({
      key: 'starred',
      label: '★ 星标收藏',
      clear: () => { activeStarred.value = false },
    })
  }
  if (activeTag.value && !isPublic.value) {
    out.push({
      key: 'tag',
      label: `标签：#${activeTag.value}`,
      clear: () => { activeTag.value = '' },
    })
  }
  // ★ `onlyUsable` 不再出 chip：它已经变成筛选条里的 checkbox，
  //   状态一眼可见。再给一个 chip 只会让默认状态也占掉整行。
  return out
})

/** 「更多」里当前有几个非默认值 —— 折叠时也要能看出来 */
const moreActiveCount = computed(
  () =>
    (filters.status ? 1 : 0) +
    (querySelectedKnowledge() ? 1 : 0) +
    // ★ 公共库不应用这两个筛选，别把它们算进徽标
    (isPublic.value
      ? 0
      : (filters.figurePending ? 1 : 0) + (filters.unused ? 1 : 0)),
)

function clearAllFilters(): void {
  filters.search = ''
  filters.type = ''
  filters.status = ''
  filters.difficultyBand = ''
  filters.cognitiveLevel = ''
  filters.hasFigure = ''
  filters.qualityIssue = ''
  filters.figurePending = false
  filters.onlyUsable = true
  filterCourseId.value = undefined
  activeCollectionId.value = null
  activeStarred.value = false
  activeTag.value = ''
  clearKnowledgeSelection()
  syncKnowledgeQuery()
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
  localStorage.setItem('zf.qb.viewMode', v)
  clearSelection()
}

function onSelectionChange(rows: QuestionBrief[]): void {
  selected.value = rows
}

/* ── 跨页选择（2026-12-04）────────────────────────────────
 * ★★ 表格加了 `reserve-selection`：翻页/换页后勾选不丢（按 row-key 记）。
 *   但「全选」默认只作用于当前页 —— 20 题一页、一共 268 题时，
 *   老师以为全选了，实际只选了 20 题。这一步必须显式说清楚。
 *
 * ★ 「选择全部 N 条」需要每题的 status 才能算批量动作（通过只对草稿/待审），
 *   所以按 200 一页把匹配项取回来，而不是只拿 id。
 *   上限 600：再多就不该在界面上批量操作，应该用筛选把范围缩小。
 */
const SELECT_ALL_CAP = 600
const selectingAll = ref(false)

/** 本页是否已全选（决定要不要提示「选择全部」） */
const pageAllSelected = computed(
  () => rows.value.length > 0 && rows.value.every(
    (r) => selected.value.some((x) => x.id === r.id),
  ),
)
const canSelectAllMatching = computed(
  () =>
    !isPublic.value
    && pageAllSelected.value
    && total.value > rows.value.length
    // 已经选到上限（或已全选）就别再给一个点了没变化的链接
    && selected.value.length < Math.min(total.value, SELECT_ALL_CAP),
)
/** 选中里有多少不在当前页 */
const offPageCount = computed(() => {
  const ids = new Set(rows.value.map((r) => r.id))
  return selected.value.filter((x) => !ids.has(x.id)).length
})

async function selectAllMatching(): Promise<void> {
  if (selectingAll.value) return
  selectingAll.value = true
  try {
    const size = 200
    const collected: QuestionBrief[] = []
    for (let p = 1; collected.length < Math.min(total.value, SELECT_ALL_CAP); p += 1) {
      const d = await Q.listQuestions({ ...queryOf(), page: p, pageSize: size })
      collected.push(...d.items)
      if (d.items.length < size) break
    }
    const capped = collected.slice(0, SELECT_ALL_CAP)
    for (const r of capped) tableRef.value?.toggleRowSelection(r, true)
    selected.value = capped
    if (total.value > SELECT_ALL_CAP) {
      ElMessage.warning(
        `已选中前 ${SELECT_ALL_CAP} 条（共 ${total.value} 条）。范围太大，建议先用筛选缩小。`,
      )
    } else {
      ElMessage.success(`已选中全部 ${capped.length} 题`)
    }
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '全选失败')
  } finally {
    selectingAll.value = false
  }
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
  const on = i < 0
  // ★ 卡片视图不渲染表格，但选中集合是同一份 —— 表格存在时同步过去，
  //   否则切回列表视图时表格的勾选框与批量条对不上。
  tableRef.value?.toggleRowSelection(row, on)
  if (on) selected.value.push(row)
  else selected.value.splice(i, 1)
}

function clearSelection(): void {
  selected.value = []
  tableRef.value?.clearSelection()
}

// ══════════════════════════════════════════════════
//  双轨：Tab 切换 / 提交公共库 / 下载到本校
// ══════════════════════════════════════════════════

watch(ordering, () => {
  page.value = 1
  void load()
})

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

function onHeaderCommand(command: string): void {
  if (command === 'import') {
    void router.push({ name: 'ImportPaper' })
  } else if (command === 'difficulty') {
    void router.push({ name: 'QuestionMarkDifficulty' })
  } else if (command === 'figures') {
    void router.push({ name: 'FigureLibrary' })
  } else if (command === 'ai') {
    aiOpen.value = true
  }
}
</script>

<template>
  <div class="zf-stack">
    <PageHeader title="题库">
      <template v-if="!isPublic && !isShared" #actions>
        <el-dropdown
          trigger="click"
          @command="onHeaderCommand"
        >
          <el-button>
            更多
            <span class="qb-head__chev" aria-hidden="true">⌄</span>
          </el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="import">导入题目</el-dropdown-item>
              <el-dropdown-item command="difficulty">难度打标</el-dropdown-item>
              <el-dropdown-item command="figures">图库</el-dropdown-item>
              <el-dropdown-item
                v-if="auth.can('ai.generate')"
                command="ai"
              >
                AI 生题
              </el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
        <el-button @click="quickPasteOpen = true">
          极速快贴
        </el-button>
        <el-button type="primary" @click="openStudio(null)">
          新建题目
        </el-button>
      </template>
    </PageHeader>

    <el-tabs v-model="bank" class="bank-tabs">
      <el-tab-pane label="我的题库" name="private" />
      <el-tab-pane label="专题题包" name="packs" />
      <el-tab-pane label="公共题库" name="public" />
      <el-tab-pane label="我的共享" name="shared" />
    </el-tabs>

    <!-- ★ 「我的共享」与「专题题包」整块独立 -->
    <MySharesPanel v-if="isShared" />
    <SharedPacksPanel
      v-else-if="isPacks"
      ref="packsPanelRef"
      :course-id="filterCourseId"
      @cloned="onPackCloned"
    />

    <template v-else>

    <!-- ★ 概览卡：页头下原来那两条大段告警（难度分层 / 公共库说明）
         收敛成四个数字，每张卡自带一个直达入口 ——
         看到问题的地方，下一步就在这里。 -->
    <div v-if="!isPublic" class="qb-kpis">
      <StatTile
        density="sm"
        inline
        interactive
        label="可组卷"
        :value="fmtCount(stats?.usable_total ?? -1)"
        action-text="查看 →"
        @click="quickUsable"
      />
      <StatTile
        density="sm"
        inline
        interactive
        label="待审核"
        :value="fmtCount(draftTotal)"
        :alert="draftTotal > 0"
        :action-text="draftTotal > 0 ? '去审核 →' : ''"
        @click="quickDraft"
      />
      <StatTile
        density="sm"
        inline
        interactive
        label="配图待确认"
        :value="fmtCount(figurePendingTotal)"
        :alert="figurePendingTotal > 0"
        :action-text="figurePendingTotal > 0 ? '去确认 →' : ''"
        @click="quickFigurePending"
      />
      <StatTile
        density="sm"
        inline
        interactive
        label="难度未标注"
        :value="fmtCount(stats?.difficulty?.unrated ?? -1)"
        :alert="(stats?.difficulty?.unrated ?? 0) > 0"
        :action-text="(stats?.difficulty?.unrated ?? 0) > 0 ? '去打标 →' : ''"
        @click="goMarkDifficulty"
      />
    </div>

    <div class="qb-layout" :class="{ 'qb-layout--notree': !treeOpen || isPublic }">
      <div v-if="treeOpen && !isPublic" class="qb-tree qb-sidebar-shell">
        <div class="qb-sidebar-tabs">
          <button
            type="button"
            class="qb-stab"
            :class="{ 'is-active': sidebarTab === 'collection' }"
            @click="sidebarTab = 'collection'"
          >
            题夹
          </button>
          <button
            type="button"
            class="qb-stab"
            :class="{ 'is-active': sidebarTab === 'knowledge' }"
            @click="sidebarTab = 'knowledge'"
          >
            知识树
          </button>
        </div>

        <CollectionSidebar
          v-if="sidebarTab === 'collection'"
          :collections="collections"
          :my-tags="myTags"
          :active-collection-id="activeCollectionId"
          :active-starred="activeStarred"
          :active-tag="activeTag"
          @select-all="onSelectAllCollection"
          @select-starred="onSelectStarred"
          @select-collection="onSelectCollection"
          @select-tag="onSelectTag"
          @export-collection="onExportCollection"
          @refresh="loadCollectionsAndTags"
        />

        <KnowledgeSidebarTree
          v-else
          :courses="courseOptions"
          :course-id="filterCourseId"
          :tree="filterCourseId ? courseTrees[filterCourseId] : undefined"
          :chapter-id="chapterId"
          :task-id="taskId"
          :node-id="nodeId"
          :loading="knowledgeLoading"
          @update:course-id="filterCourseId = $event"
          @select="onTreeSelect"
          @collapse="toggleTree"
        />
      </div>

      <div class="qb-main">
        <FilterBar
          :more-count="moreActiveCount"
          :has-active="hasManualFilter"
          @reset="clearAllFilters"
        >
          <el-button
            v-if="!treeOpen && !isPublic"
            size="small"
            @click="toggleTree"
          >
            知识树 »
          </el-button>
          <el-input
            v-model="filters.search"
            placeholder="搜索题干、选项或 #题号"
            clearable
            class="filter-search"
          />
          <el-select v-model="filters.type" placeholder="全部题型" style="width: 120px">
            <el-option label="全部题型" value="" />
            <el-option
              v-for="t in Q.QUESTION_TYPE_OPTIONS"
              :key="t.value"
              :label="t.label"
              :value="t.value"
            />
          </el-select>
          <el-select v-model="ordering" style="width: 112px">
            <el-option label="最新创建" value="newest" />
            <el-option label="最早创建" value="oldest" />
            <el-option label="难度从高到低" value="hardest" />
            <el-option label="难度从低到高" value="easiest" />
            <el-option label="组卷最多" value="most_used" />
            <el-option label="失分最高" value="most_lost" />
          </el-select>
          <el-checkbox
            v-if="!isPublic"
            v-model="filters.onlyUsable"
            label="只看可组卷"
          />
          <span v-if="knowledgeError" class="zf-dim">
            知识树加载失败
            <el-button link size="small" @click="loadKnowledgeOptions">重试</el-button>
          </span>

          <template #more>
            <el-select
              v-model="filters.difficultyBand"
              placeholder="全部难度"
              size="small"
              style="width: 112px"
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
              size="small"
              style="width: 116px"
            >
              <el-option
                v-for="c in Q.COGNITIVE_LEVEL_FILTER_OPTIONS"
                :key="c.value"
                :label="c.label"
                :value="c.value"
              />
            </el-select>
            <el-select v-model="filters.hasFigure" placeholder="不限配图" size="small" style="width: 112px">
              <el-option label="不限配图" value="" />
              <el-option label="含配图" value="true" />
              <el-option label="不含配图" value="false" />
            </el-select>
            <el-select
              v-if="!isPublic"
              v-model="filters.qualityIssue"
              clearable
              placeholder="质检筛查"
              size="small"
              style="width: 148px"
            >
              <el-option
                v-for="qi in QUALITY_ISSUE_OPTIONS"
                :key="qi.value"
                :label="qi.label"
                :value="qi.value"
              />
            </el-select>
            <el-select v-model="filters.status" placeholder="全部状态" size="small" style="width: 116px">
              <el-option label="全部状态" value="" />
              <el-option
                v-for="(l, v) in Q.QUESTION_STATUS_LABEL"
                :key="v"
                :label="l"
                :value="v"
              />
            </el-select>
            <el-checkbox v-if="!isPublic" v-model="filters.figurePending">
              配图待确认
            </el-checkbox>
            <el-checkbox v-if="!isPublic" v-model="filters.unused">
              没组过卷
            </el-checkbox>
          </template>

          <template v-if="hasManualFilter" #chips>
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
          </template>
        </FilterBar>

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
            <span class="list-head__t">{{ isPublic ? '公共题库' : '题目' }}</span>
            <span class="zf-dim zf-num">共 {{ total }} 题</span>
            <div class="sp"></div>
            <div class="zf-segmented">
              <button
                type="button"
                class="zf-segmented__btn"
                :class="{ 'is-active': viewMode === 'card' }"
                @click="setView('card')"
              >
                卡片
              </button>
              <button
                type="button"
                class="zf-segmented__btn"
                :class="{ 'is-active': viewMode === 'list' }"
                @click="setView('list')"
              >
                列表
              </button>
            </div>
          </div>

      <SelectionBar
        v-if="!isPublic"
        :count="selected.length"
        :total="rows.length"
        :actions="batchActions"
        :busy-key="batchKey"
        empty-hint="所选题目都已通过审核，没有可批量执行的动作"
        @clear="clearSelection"
        @action="onBatch"
      >
        <template #hint>
          <button
            v-if="canSelectAllMatching"
            type="button"
            class="qb-selall"
            :disabled="selectingAll"
            @click="selectAllMatching"
          >
            {{
              selectingAll
                ? '正在选中…'
                : total > SELECT_ALL_CAP
                  ? `选择前 ${SELECT_ALL_CAP} 条（共 ${total}）`
                  : `选择全部 ${total} 条`
            }}
          </button>
          <span v-else-if="offPageCount" class="qb-selall-note">
            含其他页 {{ offPageCount }} 题
          </span>
        </template>
      </SelectionBar>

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
        <!-- ★ reserve-selection：翻页后保留勾选（需 row-key） -->
        <el-table-column
          v-if="!isPublic" type="selection" width="44"
          reserve-selection
        />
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
              <!-- ★ 题干提到图但一张配图都没有：这类题**进不了组卷池**（
                   usable_for_paper 的第三个条件），不给标记的话老师只会在
                   「组卷说题不够」时间接感受到它。 -->
              <span
                v-if="row.missing_figure"
                class="figmiss"
                title="题干提到图，但没有任何配图 —— 会阻断定稿，也进不了组卷池。去编辑里补一张"
              >
                缺图
              </span>
              <!-- ★ A1：用过几次 / 失分多少。没有记录就不占位置（新题不显示灰字） -->
              <span
                v-if="usageText(row)"
                class="quse"
                :title="usageTitle(row)"
              >
                <template v-if="row.usage && row.usage.exam_count > 0">
                  {{ usageText(row) }}
                  <template v-if="row.usage.lost_rate !== null">
                    <span class="quse__sep">·</span>
                    失分
                    <b :class="lostTone(row.usage.lost_rate)">
                      {{ lostPct(row.usage.lost_rate) }}
                    </b>
                  </template>
                </template>
                <template v-else>{{ usageText(row) }}</template>
              </span>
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
        <el-table-column v-if="hasCognitive" label="认知" width="82">
          <template #default="{ row }">
            <el-tag v-if="row.cognitive_level" size="small" type="info">
              {{ Q.COGNITIVE_LEVEL_LABEL[row.cognitive_level] ?? row.cognitive_level }}
            </el-tag>
            <span v-else class="zf-dim">—</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" :width="isPublic ? 128 : 230" fixed="right">
          <template #default="{ row }">
            <el-button
              v-if="!isPublic"
              size="small"
              :type="cart.has(row.id) ? 'primary' : 'default'"
              plain
              @click.stop="toggleCart(row)"
            >
              {{ cart.has(row.id) ? '已在篮中' : '+ 进卷' }}
            </el-button>
            <el-button
              v-if="!isPublic"
              size="small"
              text
              type="primary"
              @click.stop="openStudio(row.id)"
            >
              编辑
            </el-button>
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
          <EmptyState
            v-if="!loading"
            :tone="hasManualFilter || !total ? 'guide' : 'plain'"
            :text="hasManualFilter ? '没有符合条件的题目' : '题库还是空的'"
            :action-text="hasManualFilter ? '清空筛选' : ''"
            @action="clearAllFilters"
          >
            <template v-if="!hasManualFilter && !total" #actions>
              <button
                v-for="w in QB_WAYS"
                :key="w.key"
                type="button"
                class="qway"
                @click="runWay(w.key)"
              >
                <span class="qway__t">{{ w.title }}</span>
                <span class="qway__d">{{ w.desc }}</span>
              </button>
            </template>
          </EmptyState>
        </template>
      </el-table>

      <div v-else class="qcards-wrap">
        <SkeletonBlock v-if="loading && !rows.length" variant="cards" :rows="4" class="qcards-sk" />
        <div v-else v-loading="loading" class="qcards">
        <article
          v-for="row in rows"
          :key="row.id"
          class="qcard zf-card--selectable"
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
            <StatusTag tone="neutral" variant="outline">{{ typeLabel(row.type) }}</StatusTag>
            <!-- ★ 难度柱：5 根，比「3.00 中」快得多。
                 参考项目是 3 根（易/中/难），我们的 1–5 连续值需要更细的刻度 -->
            <span
              class="qdiff"
              :class="`d${diffSteps(row)}`"
              :title="`难度 ${Number(row.difficulty_effective || 0).toFixed(2)} · ${Q.DIFFICULTY_BAND_LABEL[row.difficulty_band] ?? ''}`"
            >
              <i v-for="n in 5" :key="n" />
            </span>
            <StatusTag
              v-for="k in (row.knowledge || []).slice(0, 2)"
              :key="k.name"
              tone="neutral"
              variant="soft"
              class="qkp-tag"
              :title="k.name"
            >
              {{ k.name }}
            </StatusTag>
            <StatusTag v-if="row.sub_count > 0" tone="neutral" variant="soft">
              整题 · {{ row.sub_count }} 问
            </StatusTag>
            <div class="sp"></div>
            <StatusTag v-if="row.source_drift" tone="warning" variant="soft">来源已更新</StatusTag>
            <StatusTag v-if="row.missing_figure" tone="danger" variant="soft">缺图</StatusTag>
            <StatusTag v-else-if="row.has_figure" tone="neutral" variant="soft">图 {{ row.figure_count }}</StatusTag>
            <button
              v-if="!isPublic"
              type="button"
              class="qcard__star"
              :class="{ 'is-starred': row.is_starred }"
              @click.stop="toggleStar(row)"
            >
              {{ row.is_starred ? '★' : '☆' }}
            </button>
          </div>

          <!-- ★ 完整题干，不截断。填空位由 `utils/math.ts` 渲染成横线 -->
          <div
            class="qcard__stem-wrap"
            :class="{
              'is-fig-right': resolveFigureLayout(row.figure_layout) === 'right' && cardStemFigures(row).length > 0,
            }"
          >
            <div class="qcard__stem">
              <MathText mode="text" :source="row.stem || row.stem_preview" />
            </div>

            <!-- ★ 卡片内题干配图：只展示题干/小问图（选项图归位到下方选项网格） -->
            <div
              v-if="cardStemFigures(row).length"
              class="qcard__figs"
              :class="{
                'is-right': resolveFigureLayout(row.figure_layout) === 'right',
                'is-grid2': resolveFigureLayout(row.figure_layout) === 'grid2',
              }"
              @click.stop
            >
              <button
                v-for="fig in cardStemFigures(row)"
                :key="fig.id || fig.asset_id"
                type="button"
                class="qcard__figbtn"
                @click="openFigureLightbox(fig)"
              >
                <FigureImage
                  :content-url="fig.content_url"
                  :asset-id="fig.asset_id"
                  natural
                  class="qcard__figimg"
                />
              </button>
            </div>
          </div>

          <div v-if="row.tags && row.tags.length" class="qcard__tags" @click.stop>
            <button
              v-for="t in row.tags.slice(0, 4)"
              :key="t"
              type="button"
              class="qcard__tag"
              @click="onSelectTag(t)"
            >
              #{{ t }}
            </button>
          </div>

          <!-- ★ 选项：统一走 resolveOptionLayout（支持人工锁定与自动公式/图文推断） -->
          <div
            v-if="row.options && row.options.length"
            class="qopts"
            :class="`c${cardOptionCols(row)}${cardHasOptionFigures(row) ? ' is-fig-opts' : ''}`"
          >
            <div v-for="o in row.options" :key="o.id" class="qopt-item">
              <b>{{ o.label }}.</b>
              <button
                v-if="cardOptionFigure(row, o)"
                type="button"
                class="qopt-figbtn"
                @click.stop="openFigureLightbox(cardOptionFigure(row, o)!)"
              >
                <FigureImage
                  :content-url="cardOptionFigure(row, o)!.content_url"
                  :asset-id="cardOptionFigure(row, o)!.asset_id"
                  natural
                  class="qopt-figimg"
                />
              </button>
              <MathText v-if="o.content_text" mode="text" :source="o.content_text" />
            </div>
          </div>

          <!-- ★ 答案默认折叠：组卷时不需要答案，印刷时才要。
               `@click.stop` 必须加在 details 上 —— 否则点「答案与解析」
               会冒泡到卡片，直接跳进详情。 -->
          <details v-if="row.answer" class="qans" @click.stop>
            <summary>答案与解析</summary>
            <div class="qans__body">
              <b>答案</b><span>{{ row.answer }}</span>
            </div>
          </details>

          <!-- ★ 底部一行：左「用过几次 / 失分多少」，右操作按钮。
               放底部而不是标签行 —— 标签行还要装题型、难度柱、两个知识点，
               再加这段会挤到换行，题干就被推远了。 -->
          <div class="qcard__acts">
            <span v-if="usageText(row)" class="qcard__use" :title="usageTitle(row)">
              {{ usageText(row) }}
              <template v-if="row.usage && row.usage.lost_rate !== null">
                <span class="quse__sep">·</span>
                失分
                <b :class="lostTone(row.usage.lost_rate)">
                  {{ lostPct(row.usage.lost_rate) }}
                </b>
              </template>
            </span>
            <div class="sp"></div>
            <el-button
              v-if="!isPublic"
              size="small"
              :type="cart.has(row.id) ? 'primary' : 'default'"
              plain
              @click.stop="toggleCart(row)"
            >
              {{ cart.has(row.id) ? '已在篮中' : '+ 进卷' }}
            </el-button>
            <el-button
              v-if="!isPublic"
              size="small"
              text
              type="primary"
              @click.stop="openStudio(row.id)"
            >
              编辑
            </el-button>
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

        <!-- ★ 空态：有筛选 → 清空筛选；题库真的空 → 三个入口（A2） -->
        <EmptyState
          v-if="!rows.length && !loading"
          class="qb-empty--card"
          :tone="hasManualFilter || !total ? 'guide' : 'plain'"
          :text="hasManualFilter ? '没有符合条件的题目' : '题库还是空的'"
          :action-text="hasManualFilter ? '清空筛选' : ''"
          @action="clearAllFilters"
        >
          <template v-if="!hasManualFilter && !total" #actions>
            <button
              v-for="w in QB_WAYS"
              :key="w.key"
              type="button"
              class="qway"
              @click="runWay(w.key)"
            >
              <span class="qway__t">{{ w.title }}</span>
              <span class="qway__d">{{ w.desc }}</span>
            </button>
          </template>
        </EmptyState>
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
      </div>
    </div>

    <PaperCartDock
      v-if="!isPublic"
      :courses="courseOptions"
      :default-course-id="filterCourseId"
    />

    </template>

    <QuestionDetailDrawer
      v-model="detailOpen"
      :question-id="detailId"
      :readonly="isPublic"
      delegate-edit
      @saved="onSaved"
      @deleted="onDeleted"
      @edit="onDetailEdit"
    />
    <QuestionStudioDrawer
      v-model="studioOpen"
      :question-id="studioQuestionId"
      :queue-ids="rows.map((r) => r.id)"
      :collections="collections"
      :default-course-id="filterCourseId"
      :default-collection-id="activeCollectionId"
      @navigate="studioQuestionId = $event"
      @saved="() => { load(); loadStats(); loadCounts(); loadCollectionsAndTags(); }"
    />
    <QuickPasteDrawer
      v-model="quickPasteOpen"
      :collections="collections"
      :default-course-id="filterCourseId"
      :default-collection-id="activeCollectionId"
      @committed="() => { load(); loadStats(); loadCounts(); loadCollectionsAndTags(); }"
    />
    <QuestionExportDialog
      v-model="exportOpen"
      :question-ids="exportQuestionIds"
      :collection-id="exportCollectionId"
      :default-title="exportTitle"
    />
    <MediaLightbox
      v-model="lightboxOpen"
      :src="lightboxSrc"
      :title="lightboxTitle"
    />

    <!-- 批量加入题夹 -->
    <el-dialog v-model="batchColOpen" title="加入题夹" width="400px">
      <el-select v-model="batchTargetColId" placeholder="选择目标题夹" style="width: 100%">
        <el-option
          v-for="col in collections"
          :key="col.id"
          :label="col.name"
          :value="col.id"
        />
      </el-select>
      <template #footer>
        <el-button @click="batchColOpen = false">取消</el-button>
        <el-button type="primary" @click="confirmBatchAddToCollection">确定</el-button>
      </template>
    </el-dialog>

    <!-- 批量标签与难度 -->
    <el-dialog v-model="batchMetaOpen" title="批量添加标签 / 设难度" width="420px">
      <div style="display: flex; flex-direction: column; gap: 12px">
        <el-input
          v-model="batchAddTag"
          placeholder="追加标签（逗号分隔，例如：期末, 易错）"
        />
        <div style="display: flex; align-items: center; gap: 10px">
          <span>统一难度：</span>
          <el-rate v-model="batchDifficulty" allow-half clearable />
        </div>
      </div>
      <template #footer>
        <el-button @click="batchMetaOpen = false">取消</el-button>
        <el-button type="primary" @click="confirmBatchMeta">应用</el-button>
      </template>
    </el-dialog>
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
.qb-head__chev {
  margin-left: var(--zf-space-1);
  color: var(--zf-text-tertiary);
}

/* ════ 紧凑概览条（单行低高度，把首屏空间还给试题） ════ */
.qb-kpis {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: var(--zf-space-2);
}

/* ════ 左树 + 右试题流 ════ */
.qb-layout {
  display: grid;
  grid-template-columns: 256px minmax(0, 1fr);
  gap: var(--zf-space-4);
  align-items: start;
}
.qb-layout--notree {
  grid-template-columns: minmax(0, 1fr);
}
.qb-tree {
  position: sticky;
  top: calc(var(--zf-layout-ctxbar) + var(--zf-space-4));
  max-height: calc(100vh - 120px);
}
.qb-main {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-3);
  min-width: 0;
}
.qcards-sk {
  padding: var(--zf-space-4) var(--zf-space-5);
}
@media (max-width: 1020px) {
  .qb-layout {
    grid-template-columns: minmax(0, 1fr);
  }
  .qb-tree {
    position: static;
    max-height: 320px;
  }
}
@media (max-width: 900px) {
  .qb-kpis {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

/* ════ 筛选 ════ */
.filter-search {
  width: 240px;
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
/* ★ 缺图：题干提到图但一张配图都没有。用警示色不是为了好看 ——
   这类题**进不了组卷池**，不标出来老师只会在「题不够」时莫名少题。 */
.figmiss {
  font-size: 11px;
  line-height: 18px;
  padding: 0 7px;
  border-radius: 4px;
  background: var(--zf-danger-bg, #fdecec);
  color: var(--zf-danger, #d9453d);
}
/* ★ 使用记录：12px 灰字，只有数字带色。整串染色会让一列看起来全是红的 */
.quse {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}
.quse b {
  font-weight: var(--zf-weight-medium, 500);
  font-variant-numeric: tabular-nums;
}
.quse b.is-hot { color: var(--zf-danger, #d9453d); }
.quse b.is-warm { color: var(--zf-warning, #e08700); }
.quse__sep {
  margin: 0 5px;
  color: var(--zf-border);
}
/* 难度柱：5 根 4×12px。前 3 根深灰，第 4–5 根转红（难题要跳出来） */
.qdiff {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  height: 18px;
  /* 与左右标签各留一点：柱子本身 5 根，贴住标签会读成标签的一部分 */
  margin: 0 2px;
}
.qdiff i {
  width: 5px;
  height: 13px;
  border-radius: 1.5px;
  background: var(--zf-border);
}
.qdiff.d1 i:nth-child(-n + 1),
.qdiff.d2 i:nth-child(-n + 2),
.qdiff.d3 i:nth-child(-n + 3),
.qdiff.d4 i:nth-child(-n + 3),
.qdiff.d5 i:nth-child(-n + 4) {
  background: var(--zf-text-secondary);
}
.qdiff.d4 i:nth-child(4),
.qdiff.d5 i:nth-child(5) {
  background: var(--zf-danger, #d9453d);
}
/* 知识点标签：★ 必须限宽 —— 我们的知识点名是「常用有弹性元件挠性联轴器」
   这种 12 字长名，不限宽会把整个标签行撑成两行 */
.qkp-tag {
  max-width: 150px;
  overflow: hidden;
  text-overflow: ellipsis;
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
  align-items: start;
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
/* ★★ 题干：14px / 行高 1.85，**不截断**。
   题干是要逐字读的内容，不是列表项。
   13px/1.6 + 两行截断的代价是「看到半句就得点进详情」——
   而那正是老师在题库里最频繁的动作。 */
.qcard__stem {
  font-size: var(--zf-text-base);
  color: var(--zf-text-primary);
  line-height: 1.85;
  word-break: break-word;
}
/* 选项：列数由 `optCols()` 决定，这里只给三种网格 */
.qopts {
  display: grid;
  gap: 2px 18px;
  margin-top: 2px;
  font-size: var(--zf-text-sm);
  line-height: 1.75;
  color: var(--zf-text-primary);
}
.qopts.c4 { grid-template-columns: repeat(4, minmax(0, 1fr)); }
.qopts.c2 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
.qopts.c1 { grid-template-columns: minmax(0, 1fr); }
.qopts.is-fig-opts {
  gap: 10px 18px;
  margin-top: 6px;
}
.qopts.c4.is-fig-opts {
  gap: 8px 10px;
}
.qopts.c4.is-fig-opts .qopt-figimg {
  max-width: 100%;
  max-height: 64px;
}
.qopt-item {
  display: flex;
  align-items: flex-start;
  gap: 4px;
  min-width: 0;
}
.qopt-figbtn {
  padding: 2px;
  border: 1px solid transparent;
  border-radius: var(--zf-radius-md);
  background: transparent;
  cursor: zoom-in;
  display: inline-flex;
  align-items: center;
}
.qopt-figbtn:hover {
  border-color: var(--zf-brand);
}
.qopt-figimg {
  max-width: 100%;
  max-height: 80px;
  display: block;
}
.qopts b {
  font-weight: 600;
  /* ★ 4px 不是 2px：2px 时「A.0.45%」会贴在一起，
     字母和选项内容分不开，读起来像「A.0」是一个数 */
  margin-right: 4px;
  color: var(--zf-text-secondary);
}
/* 答案：默认折叠。绿底块而不是一行黑字 —— 长题干里要能一眼定位 */
.qans {
  font-size: var(--zf-text-xs);
}
.qans summary {
  cursor: pointer;
  color: var(--zf-text-tertiary);
  width: max-content;
  list-style: none;
}
.qans summary::-webkit-details-marker { display: none; }
.qans summary::before {
  content: '▸ ';
  font-size: var(--zf-text-xs);
}
.qans[open] summary::before { content: '▾ '; }
.qans summary:hover { color: var(--zf-text-primary); }
.qans__body {
  display: flex;
  gap: var(--zf-space-2);
  margin-top: 6px;
  padding: 7px 10px;
  border-radius: var(--zf-radius-sm);
  background: var(--zf-success-bg);
  font-size: var(--zf-text-sm);
  line-height: 1.7;
}
.qans__body b {
  flex: none;
  color: var(--zf-success-text);
}
/* 卡片里的使用记录单独一行（顶部标签行已经够挤，挤在一起会换行错位） */
.qcard__use {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}
.qcard__use b {
  font-weight: var(--zf-weight-medium);
  font-variant-numeric: tabular-nums;
}
.qcard__use b.is-hot { color: var(--zf-danger-text); }
.qcard__use b.is-warm { color: var(--zf-warning-text); }
.qcard__meta {
  display: flex;
  align-items: center;
  gap: var(--zf-space-3);
  flex-wrap: wrap;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}
.qcard__acts {
  display: flex;
  align-items: center;
  gap: var(--zf-space-1);
  padding-top: 6px;
  border-top: 1px dashed var(--zf-border-subtle);
}
.drift {
  color: var(--zf-warning-text);
}

/* ════ 空态三入口（A2）════
   三张等高卡片：标题 + 一句怎么用。
   ★ min-height 必须给：三个入口的说明长短不一，不锁高会参差不齐。 */
.qway {
  display: flex;
  flex-direction: column;
  gap: 2px;
  /* ★ 定宽而不是 min/max：三个入口的说明长短不一，用 min-max 会得到
     200/220/244 三种宽度，并排看着参差。等宽更好读。 */
  width: 220px;
  min-height: 74px;
  padding: var(--zf-space-3) var(--zf-space-4);
  text-align: left;
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-surface, #fff);
  cursor: pointer;
  transition: border-color 0.15s, box-shadow 0.15s;
}
.qway:hover {
  border-color: var(--zf-brand);
  box-shadow: 0 2px 8px rgb(0 0 0 / 6%);
}
.qway__t {
  font-size: var(--zf-text-base);
  font-weight: var(--zf-weight-medium, 500);
  color: var(--zf-text-primary);
}
.qway__d {
  font-size: var(--zf-text-xs);
  line-height: 1.5;
  color: var(--zf-text-tertiary);
}

/* ════ 空态 ════ */
/* 只剩网格定位：空状态本身的排版归 EmptyState 组件 */
.qb-empty--card {
  grid-column: 1 / -1;
}

.pager {
  display: flex;
  justify-content: flex-end;
  padding: var(--zf-space-4) var(--zf-space-5);
  border-top: 1px solid var(--zf-border-subtle);
}

/* 跨页全选：与批量条同一行，做成链接而不是按钮 ——
   它是「把范围扩大」的次级动作，不该和批量动作抢重量 */
.qb-selall {
  padding: 0;
  border: 0;
  background: none;
  color: var(--zf-brand);
  font-size: var(--zf-text-xs);
  cursor: pointer;
}
.qb-selall:hover { text-decoration: underline; }
.qb-selall:disabled { color: var(--zf-text-tertiary); cursor: default; text-decoration: none; }
.qb-selall-note { color: var(--zf-text-tertiary); font-size: var(--zf-text-xs); }

/* ════ 双轨 ════ */
.bank-tabs {
  margin-bottom: var(--zf-space-1);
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

/* ════ 个人题夹侧栏与卡片增强 ════ */
.qb-sidebar-shell {
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-lg);
  padding: 10px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  align-self: start;
}
.qb-sidebar-tabs {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: var(--zf-space-1);
  padding: 3px;
  border-radius: var(--zf-radius-lg);
  background: var(--zf-bg-subtle);
}
.qb-stab {
  border: none;
  background: transparent;
  border-radius: var(--zf-radius-md);
  padding: 5px var(--zf-space-2);
  font-size: var(--zf-text-xs);
  font-weight: var(--zf-weight-medium);
  color: var(--zf-text-secondary);
  cursor: pointer;
}
.qb-stab.is-active {
  background: var(--zf-bg-surface);
  color: var(--zf-brand);
  font-weight: var(--zf-weight-semibold);
  box-shadow: var(--zf-shadow-xs);
}
.qcard__star {
  border: none;
  background: transparent;
  font-size: var(--zf-text-lg);
  line-height: 1;
  color: var(--zf-text-disabled);
  cursor: pointer;
  padding: 0 2px;
}
.qcard__star.is-starred {
  color: var(--zf-warning);
}
.qcard__stem-wrap.is-fig-right {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(110px, 34%);
  column-gap: var(--zf-space-3);
  align-items: start;
}
.qcard__figs {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: var(--zf-space-2);
  margin-top: var(--zf-space-1);
}
.qcard__figs.is-right {
  margin-top: 0;
  flex-direction: column;
  align-items: center;
}
.qcard__figs.is-grid2 {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  justify-items: center;
  gap: var(--zf-space-2) var(--zf-space-3);
}
.qcard__figbtn {
  padding: 2px;
  border: 1px solid transparent;
  border-radius: var(--zf-radius-md);
  background: transparent;
  cursor: zoom-in;
}
.qcard__figbtn:hover {
  border-color: var(--zf-brand);
}
.qcard__figimg {
  max-width: 100%;
  max-height: 200px;
  display: block;
}
.qcard__tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 2px;
}
.qcard__tag {
  border: none;
  background: var(--zf-brand-subtle);
  color: var(--zf-brand-deep);
  font-size: var(--zf-text-xs);
  padding: 2px 7px;
  border-radius: var(--zf-radius-pill);
  cursor: pointer;
}
</style>
