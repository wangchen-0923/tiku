<script setup lang="ts">
/**
 * 独立知识库 · 资料板块（P1 HTTP 闭环的前端落点）。
 *
 * ★★ 「资料 → 原文块 → 知识卡 → 题目引文」是独立知识库的主链。
 *   本页承载前四环：上传教材资料、看抽取切块结果、AI 拆解候选、
 *   老师逐条确认后入库；再往后的题目引文在题库详情抽屉里追溯。
 *   ★ P4：解析必须带知识点范围（node_hints），否则 AI 只在空集合里挑，
 *     候选必然没有建议——0 个知识点时本页先弹「挂知识点」，不白跑 AI。
 *
 * ★ 状态展示口径（R58/R59/P1-11）：不显示裸 PARSED，拆成
 *   「解析：已完成 / 提交进度：N 条已入库（M 次提交）」两行语义。
 *
 * ★ P3 补齐三处操作：标记切块错误（FLAGGED + KnowledgeBlockFlag）、
 *   整份重新切块（新 revision，旧块保留可追溯）、挂知识点节点。
 *   「挂节点」只是资料↔知识点的反向导航索引，不等于已入库出题依据。
 */
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

import {
  commitKnowledgeDocument, deleteKnowledgeDocument, getKnowledgeBlock,
  getKnowledgeDocument, listBlockQuestions, listKnowledgeDocuments,
  markSegmentError, parseKnowledgeDocumentAsync, getKnowledgeParseJob,
  autoMatchEntries, listUnmatchedEntries, matchEntry,
  reextractDocument, setDocumentCourse, setDocumentNodes, setDocumentVisibility,
  uploadKnowledgeDocument,
  type KnowledgeBlockFlagItem, type KnowledgeCandidate,
  type KnowledgeDocumentItem, type KnowledgeParseJob,
  type KnowledgeEntry, type KnowledgeParseResult, type KnowledgeSourceBlockItem,
  type KnowledgeVisibility, type Course,
} from '@/api/knowledge'
import { flattenNodes, getCourseTree, listCourses } from '@/api/knowledge'
import EmptyState from '@/components/ui/EmptyState.vue'
import PageHeader from '@/components/ui/PageHeader.vue'

const loading = ref(false)
const items = ref<KnowledgeDocumentItem[]>([])
const total = ref(0)
const selectedId = ref<number | null>(null)
const detail = ref<KnowledgeDocumentItem | null>(null)
const blocks = ref<KnowledgeSourceBlockItem[]>([])

// ── 课程隔离（2026-12-01）──
//
// ★★ 之前上传不写课程、列表不按课程过滤：全库资料 course_id 全为 null，
//   页面只能把机械基础/零件测量混在一起看，AI 拆解也只能靠「老师挂了哪个点」
//   反推课程。现在课程是资料的必填归属，页面也以课程为第一层筛选。
//
// ★ 刻意**不默认选第一门**：静默选中「机械基础」会让老师把零件测量的资料
//   传进机械基础，而且界面看起来一切正常。必须显式选。
const courses = ref<Course[]>([])
const courseId = ref<number | null>(null)
// ── 待匹配知识卡（2026-12-01）──
const unmatchedCount = ref(0)
const unmatchedVisible = ref(false)
const unmatchedLoading = ref(false)
const unmatchedRows = ref<KnowledgeEntry[]>([])
const autoMatching = ref(false)
const matchTarget = ref<KnowledgeEntry | null>(null)
const matchNodeIds = ref<number[]>([])
const matchVisible = ref(false)
/** 存量未归类资料的份数（>0 时才在下拉里出现「未归类」桶）。 */
const unassignedCount = ref(0)
const UNASSIGNED = -1

const uploadVisible = ref(false)
const uploading = ref(false)
const upFile = ref<File | null>(null)
const upTitle = ref('')
const upVisibility = ref<KnowledgeVisibility>('ORG')

// ── P3：资料↔知识点挂接 ──
const nodes = ref<Array<{ id: number; name: string; source: string }>>([])
const allNodes = ref<Array<{ id: number; name: string; code: string }>>([])
const nodeDialogVisible = ref(false)
const selectedNodeIds = ref<number[]>([])
const nodeLoading = ref(false)
const nodeKeyword = ref('')
const filteredNodes = computed(() => {
  const kw = nodeKeyword.value.trim().toLowerCase()
  if (!kw) return allNodes.value.slice(0, 200)
  return allNodes.value.filter(
    (n) => n.name.toLowerCase().includes(kw) || n.code.toLowerCase().includes(kw),
  ).slice(0, 200)
})

// ── P3：切块错误标记 / 整份重切 / 块详情 ──
const flagVisible = ref(false)
const flagBlock = ref<KnowledgeSourceBlockItem | null>(null)
const flagReason = ref('')
const blockDetailVisible = ref(false)
const blockDetail = ref<KnowledgeSourceBlockItem | null>(null)
const blockQuestions = ref<Array<{ id: number; stem_text: string; verify_state: string }>>([])
const reextractVisible = ref(false)
const reextractText = ref('')
const reextracting = ref(false)

// ── P4：AI 拆解候选（parse 不落库，老师确认后 commit）──
type NodeOption = { id: number; name: string; code: string }
type CandidateRow = KnowledgeCandidate & {
  selected: boolean
  /** 老师最终选择的知识点（提交时写回 suggested_node_ids）。 */
  node_ids: number[]
  /** 当前展开的候选项（只放 60 个，避免 700+ 节点 × N 条候选卡死）。 */
  nodeOptions: NodeOption[]
}
const parseVisible = ref(false)
const parsing = ref(false)
const committing = ref(false)
const parseResult = ref<KnowledgeParseResult | null>(null)
/** P4.5：后台拆解任务快照。有值且 parsing=true 时抽屉显示进度而不是空列表。 */
const parseJob = ref<KnowledgeParseJob | null>(null)
const parseFailed = ref('')
/** 本次候选是「上次拆解的缓存」还是新跑的结果。缓存命中有「重新拆解」入口。 */
const parseFromCache = ref(false)
let parseTimer: ReturnType<typeof setTimeout> | null = null
let parseDocId: number | null = null
const candidateRows = ref<CandidateRow[]>([])
const selectedCandidateCount = computed(
  () => candidateRows.value.filter((c) => c.selected).length,
)
const allCandidatesSelected = computed(
  () => candidateRows.value.length > 0
    && candidateRows.value.every((c) => c.selected),
)

// ── P4.7：按原文块分组 + 筛选（79 条平铺没法看，也拖慢抽屉）──
type CandidateGroup = {
  key: string
  sectionNo: number | null
  heading: string
  rows: CandidateRow[]
  needNode: number
}
const filterMode = ref<'ALL' | 'NEED_NODE' | 'HEADING' | 'LOW_CONF'>('ALL')
/** 展开的块（key = section_no）。默认只展开「有问题」的块和前两块。 */
const expandedGroups = ref<Set<string>>(new Set())
/** 未挂知识点的条数（「待补点」筛选与角标都看它）。 */
const needNodeCount = computed(
  () => candidateRows.value.filter((c) => !c.node_ids.length).length,
)
const headingCount = computed(
  () => candidateRows.value.filter((c) => c.node_match_source === 'HEADING').length,
)
const lowConfCount = computed(
  () => candidateRows.value.filter((c) => (c.confidence ?? 1) < 0.6).length,
)
/** 已勾选但还没挂知识点的条数：提交会被拦，提前在底部说清楚。 */
const selectedMissingNode = computed(
  () => candidateRows.value.filter((c) => c.selected && !c.node_ids.length).length,
)

/** 筛选按钮（数量实时算，0 的按钮置灰但可点——老师点一下就知道为什么是 0）。 */
const FILTERS = computed(() => [
  { value: 'ALL' as const, label: '全部', count: candidateRows.value.length },
  { value: 'NEED_NODE' as const, label: '待补点', count: needNodeCount.value },
  { value: 'HEADING' as const, label: '标题匹配', count: headingCount.value },
  { value: 'LOW_CONF' as const, label: '低置信', count: lowConfCount.value },
])

function groupKeyOf(c: CandidateRow): string {
  return String(c.section_no ?? 0)
}

/** 全部块（不筛选），用于「全部展开 / 收起」。 */
const allGroups = computed<CandidateGroup[]>(() => {
  const map = new Map<string, CandidateGroup>()
  for (const c of candidateRows.value) {
    const key = groupKeyOf(c)
    let g = map.get(key)
    if (!g) {
      g = {
        key, sectionNo: c.section_no, heading: c.heading_path || '',
        rows: [], needNode: 0,
      }
      map.set(key, g)
    }
    g.rows.push(c)
    if (!c.node_ids.length) g.needNode += 1
  }
  return [...map.values()].sort(
    (a, b) => (a.sectionNo ?? 0) - (b.sectionNo ?? 0),
  )
})

const filteredGroups = computed<CandidateGroup[]>(() => {
  const mode = filterMode.value
  if (mode === 'ALL') return allGroups.value
  return allGroups.value
    .map((g) => ({
      ...g,
      rows: g.rows.filter((c) => {
        if (mode === 'NEED_NODE') return !c.node_ids.length
        if (mode === 'HEADING') return c.node_match_source === 'HEADING'
        return (c.confidence ?? 1) < 0.6
      }),
    }))
    .filter((g) => g.rows.length > 0)
})

const visibleCandidateCount = computed(
  () => filteredGroups.value.reduce((n, g) => n + g.rows.length, 0),
)

function isGroupOpen(key: string): boolean {
  return expandedGroups.value.has(key)
}

function toggleGroup(key: string): void {
  const next = new Set(expandedGroups.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  expandedGroups.value = next
}

function expandAllGroups(): void {
  expandedGroups.value = new Set(allGroups.value.map((g) => g.key))
}

function collapseAllGroups(): void {
  expandedGroups.value = new Set()
}

/** 展开「有待补点的块」；没有待补点时只展开第一块。
 *
 *  ★ 不按「前 N 块」展开：一份 92 条的资料，前 6 块就是 50+ 张卡片，
 *    抽屉一打开就要渲染 50 个 textarea + select——这正是旧版卡顿的原因。
 *    老师第一眼要看的是「哪些块要补点」，其余按需展开。
 */
function initExpandedGroups(): void {
  const open = new Set<string>()
  for (const g of allGroups.value) if (g.needNode > 0) open.add(g.key)
  if (!open.size && allGroups.value.length) open.add(allGroups.value[0].key)
  expandedGroups.value = open
}

function isGroupAllSelected(g: CandidateGroup): boolean {
  return g.rows.length > 0 && g.rows.every((c) => c.selected)
}

function toggleGroupAll(g: CandidateGroup, value: boolean): void {
  for (const c of g.rows) c.selected = value
}

/** 批量设置知识点：一份没挂点的资料拆出几十条时，逐条选点不可用。 */
const bulkNodeIds = ref<number[]>([])
const bulkNodeOptions = ref<NodeOption[]>([])

function parseText(d: KnowledgeDocumentItem): string {
  if (d.is_complete) return '已完成'
  const map: Record<string, string> = {
    PENDING: '待抽取', EXTRACTING: '抽取中', EXTRACTED: '已抽取',
    PARSING: 'AI 解析中', PARSED: '已完成',
    EXTRACT_FAILED: '抽取失败', PARSE_FAILED: '解析失败',
    RETRYING: '重试中', CANCELED: '已取消',
  }
  return map[d.parse_status] ?? '未知状态'
}

/** P1-11：不显示裸 PARSED，语义拆成「解析 / 提交进度」。 */
function statusText(d: KnowledgeDocumentItem): string {
  if (d.is_complete || d.parse_status === 'PARSED') {
    return `解析：${parseText(d)} · 提交进度：${d.commit_entry_count} 条已入库（${d.commit_batch_count} 次提交）`
  }
  return `解析：${parseText(d)}`
}

function statusType(d: KnowledgeDocumentItem): string {
  if (d.is_complete) return 'success'
  if (d.parse_status.endsWith('FAILED')) return 'danger'
  if (['EXTRACTING', 'PARSING', 'RETRYING'].includes(d.parse_status)) return 'warning'
  return 'info'
}

onMounted(async () => {
  await loadCourses()
  await load()
})

// ★ 离开页面必须停轮询：否则定时器会一直在后台打接口，
//   而老师已经走了（vite 热更新时尤其明显，一个页面能挂十几个定时器）。
onBeforeUnmount(() => {
  stopParsePolling()
  parseDocId = null
})

async function loadCourses(): Promise<void> {
  try {
    const paged = await listCourses()
    courses.value = paged.items || []
    // ★ 未归类桶随时更新：归位一份就少一份，下拉里的数字要跟着变。
    const un = await listKnowledgeDocuments({ unassigned: 1, page_size: 1 })
    unassignedCount.value = un.total || 0
    // 当前选中的课程被删/归档后，回到「未选择」而不是硬留在空课程上。
    if (courseId.value && courseId.value !== UNASSIGNED
      && !courses.value.some((c) => c.id === courseId.value)) {
      courseId.value = null
    }
  } catch {
    courses.value = []
  }
}

async function load(): Promise<void> {
  // ★ 没选课程就不发请求：否则会把别的课的资料也拿回来，
  //   老师以为「知识库只有这些」。
  if (courseId.value === null) {
    items.value = []
    total.value = 0
    return
  }
  loading.value = true
  try {
    const paged = courseId.value === UNASSIGNED
      ? await listKnowledgeDocuments({ unassigned: 1, page_size: 50 })
      : await listKnowledgeDocuments({
        course_id: courseId.value, page_size: 50,
      })
    items.value = paged.items
    total.value = paged.total
    await refreshUnmatchedCount()
  } catch (e) {
    ElMessage.error((e as Error).message || '资料列表加载失败')
    items.value = []
  } finally {
    loading.value = false
  }
}

async function onPickCourse(v: number | null): Promise<void> {
  courseId.value = v
  selectedId.value = null
  detail.value = null
  blocks.value = []
  await load()
}

async function openDetail(id: number): Promise<void> {
  selectedId.value = id
  try {
    const d = await getKnowledgeDocument(id)
    detail.value = d
    blocks.value = d.blocks
    nodes.value = d.nodes || []
  } catch (e) {
    ElMessage.error((e as Error).message || '资料详情加载失败')
  }
}

async function onUpload(): Promise<void> {
  if (!upFile.value) {
    ElMessage.warning('请先选择文件')
    return
  }
  if (courseId.value === null || courseId.value === UNASSIGNED) {
    ElMessage.warning('请先在左侧选择课程：资料要归属到具体课程，不能传进「未归类」')
    return
  }
  uploading.value = true
  try {
    const created = await uploadKnowledgeDocument(
      upFile.value, upTitle.value, upVisibility.value, courseId.value,
    )
    ElMessage.success(
      `资料已上传，抽取 ${created.char_count} 字符，切成 ${created.extract?.block_count ?? 0} 块`,
    )
    uploadVisible.value = false
    upFile.value = null
    upTitle.value = ''
    await load()
    await openDetail(created.id)
  } catch (e) {
    ElMessage.error((e as Error).message || '上传失败')
  } finally {
    uploading.value = false
  }
}

async function refreshUnmatchedCount(): Promise<void> {
  if (courseId.value === null || courseId.value === UNASSIGNED) {
    unmatchedCount.value = 0
    return
  }
  try {
    const r = await listUnmatchedEntries({
      courseId: courseId.value, pageSize: 1,
    })
    unmatchedCount.value = r.total || 0
  } catch {
    unmatchedCount.value = 0
  }
}

async function openUnmatched(): Promise<void> {
  if (courseId.value === null || courseId.value === UNASSIGNED) {
    ElMessage.warning('先选择课程：待匹配卡按课程归堆')
    return
  }
  unmatchedVisible.value = true
  unmatchedLoading.value = true
  try {
    const r = await listUnmatchedEntries({
      courseId: courseId.value, pageSize: 50,
    })
    unmatchedRows.value = r.items
  } catch (e) {
    unmatchedRows.value = []
    ElMessage.error((e as Error).message || '待匹配列表加载失败')
  } finally {
    unmatchedLoading.value = false
  }
}

async function doAutoMatch(): Promise<void> {
  if (courseId.value === null || courseId.value === UNASSIGNED) return
  autoMatching.value = true
  try {
    const r = await autoMatchEntries({ courseId: courseId.value })
    if (r.matched_count) {
      ElMessage.success(
        `已自动挂接 ${r.matched_count} 条；剩 ${r.skipped_count} 条需要手动选点`,
      )
    } else {
      ElMessage.info(
        `没有可自动挂接的卡：${r.skipped_count} 条都缺明确匹配，请手动选知识点`,
      )
    }
    await openUnmatched()
    await refreshUnmatchedCount()
  } catch (e) {
    ElMessage.error((e as Error).message || '自动匹配失败')
  } finally {
    autoMatching.value = false
  }
}

async function openMatch(row: KnowledgeEntry): Promise<void> {
  matchTarget.value = row
  matchNodeIds.value = [...row.node_ids]
  matchVisible.value = true
  await loadAllNodes(row.course_id)
}

/** 待匹配列表里点「建议」直接挂：仍需确认，避免误点。 */
async function quickMatch(row: KnowledgeEntry, nodeId: number): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `把「${row.title || row.content.slice(0, 20)}」挂到这个知识点？`,
      '挂知识点',
      { type: 'info', confirmButtonText: '挂上', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await matchEntry(row.id, [nodeId])
    ElMessage.success('已挂上，待匹配解除')
    await openUnmatched()
    await refreshUnmatchedCount()
  } catch (e) {
    ElMessage.error((e as Error).message || '挂知识点失败')
  }
}

async function saveMatch(): Promise<void> {
  if (!matchTarget.value) return
  if (!matchNodeIds.value.length) {
    ElMessage.warning('至少选一个知识点')
    return
  }
  try {
    await matchEntry(matchTarget.value.id, matchNodeIds.value)
    ElMessage.success('已挂上知识点，这张卡解除待匹配')
    matchVisible.value = false
    matchTarget.value = null
    await openUnmatched()
    await refreshUnmatchedCount()
  } catch (e) {
    ElMessage.error((e as Error).message || '挂知识点失败')
  }
}

async function onChangeCourse(v: number): Promise<void> {
  if (!detail.value) return
  const target = courses.value.find((c) => c.id === v)
  try {
    await ElMessageBox.confirm(
      `把「${detail.value.title}」改到课程「${target?.name ?? v}」？\n\n`
      + '改完后它只会出现在这门课程的资料列表里；已挂的知识点必须都属于目标课程。',
      '改所属课程',
      { type: 'warning', confirmButtonText: '改课程', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await setDocumentCourse(detail.value.id, v)
    ElMessage.success('所属课程已更新')
    // 节点缓存按课程分，改课程后本课缓存仍可用，但当前文档的候选点要按新课程来
    await openDetail(detail.value.id)
    await load()
    await loadCourses()
  } catch (e) {
    ElMessage.error((e as Error).message || '改课程失败')
  }
}

async function onChangeVisibility(v: KnowledgeVisibility): Promise<void> {
  if (!detail.value) return
  try {
    const r = await setDocumentVisibility(detail.value.id, v)
    ElMessage.success(
      `共享范围已切换；级联重算 ${r.recomputed_entries} 张知识卡，变更 ${r.changed_entries} 张`,
    )
    await openDetail(detail.value.id)
    await load()
  } catch (e) {
    ElMessage.error((e as Error).message || '共享范围切换失败')
  }
}

// 每个课程的节点表只拉一次：课程隔离后，这里只放**本资料所属课程**的点，
// 不允许跨课程挂——跨课程挂点会让 AI 拆解的候选池与资料对不上。
const nodeCache = new Map<number | 'all', Array<{ id: number; name: string; code: string }>>()

async function loadAllNodes(course?: number | null): Promise<void> {
  const key = course ?? 'all'
  const cached = nodeCache.get(key)
  if (cached) {
    allNodes.value = cached
    return
  }
  nodeLoading.value = true
  try {
    // ★ 用现成 flattenNodes（parts→chapters→children→children，且只取 NODE），
    //   不要手写层级——字段名猜错会静默得到空列表（本项目反复踩的坑）。
    const ids = course ? [course] : (courses.value || []).map((c) => c.id)
    const trees = await Promise.all(ids.map((id) => getCourseTree(id)))
    const nodes = trees.flatMap((t) =>
      flattenNodes(t).map((n) => ({
        id: n.id, name: n.name, code: String(n.code || ''),
      })),
    )
    nodeCache.set(key, nodes)
    allNodes.value = nodes
  } catch (e) {
    ElMessage.error((e as Error).message || '知识点列表加载失败')
  } finally {
    nodeLoading.value = false
  }
}

async function openNodeDialog(): Promise<void> {
  const cid = detail.value?.course_id ?? null
  if (!cid) {
    ElMessage.warning(
      '这份资料还没有归属课程：先在详情里选「所属课程」，再挂知识点（避免挂到别的课）。',
    )
    return
  }
  await loadAllNodes(cid)
  selectedNodeIds.value = nodes.value.map((n) => n.id)
  nodeDialogVisible.value = true
}

async function onSaveNodes(): Promise<void> {
  if (!detail.value) return
  try {
    const r = await setDocumentNodes(detail.value.id, selectedNodeIds.value)
    ElMessage.success(`已挂 ${r.node_ids.length} 个知识点（导航索引，不自动产生出题依据）`)
    nodeDialogVisible.value = false
    await openDetail(detail.value.id)
    await load()
  } catch (e) {
    ElMessage.error((e as Error).message || '挂知识点失败')
  }
}

function buildNodeOptions(ids: number[]): NodeOption[] {
  const out: NodeOption[] = []
  const seen = new Set<number>()
  for (const id of ids) {
    const n = allNodes.value.find((x) => x.id === id)
    if (n && !seen.has(id)) {
      out.push(n)
      seen.add(id)
    }
  }
  // ★ 只放前 60 个：727 个知识点 × N 条候选同时渲染会显著拖慢抽屉。
  //   老师要别的点直接在 select 里输入关键字，remote-method 会重算这 60 个。
  for (const n of allNodes.value) {
    if (out.length >= 60) break
    if (!seen.has(n.id)) {
      out.push(n)
      seen.add(n.id)
    }
  }
  return out
}

function filterCandidateNodes(row: CandidateRow, query: string): void {
  const kw = (query || '').trim().toLowerCase()
  const base = kw
    ? allNodes.value.filter(
      (n) => n.name.toLowerCase().includes(kw) || n.code.toLowerCase().includes(kw),
    )
    : allNodes.value
  row.nodeOptions = base.slice(0, 60)
}

function filterBulkNodes(query: string): void {
  const kw = (query || '').trim().toLowerCase()
  const base = kw
    ? allNodes.value.filter(
      (n) => n.name.toLowerCase().includes(kw) || n.code.toLowerCase().includes(kw),
    )
    : allNodes.value
  bulkNodeOptions.value = base.slice(0, 60)
}

function applyBulkNodes(): void {
  if (!bulkNodeIds.value.length) {
    ElMessage.warning('先选择要批量应用的知识点')
    return
  }
  for (const c of candidateRows.value) {
    c.node_ids = [...bulkNodeIds.value]
    // 把批量点并进该行的候选项，保证已选值有 label 可显示。
    for (const id of bulkNodeIds.value) {
      const n = allNodes.value.find((x) => x.id === id)
      if (n && !c.nodeOptions.some((o) => o.id === id)) c.nodeOptions.unshift(n)
    }
  }
  ElMessage.success(
    `已把 ${bulkNodeIds.value.length} 个知识点应用到 ${candidateRows.value.length} 条候选`,
  )
}

function toggleAllCandidates(value: boolean): void {
  for (const c of candidateRows.value) c.selected = value
}

function stopParsePolling(): void {
  if (parseTimer) {
    clearTimeout(parseTimer)
    parseTimer = null
  }
}

/** 把一次解析结果灌进候选行（同步端点与轮询终态共用同一段映射）。 */
function applyParseResult(r: KnowledgeParseResult): void {
  parseResult.value = r
  candidateRows.value = (r.candidates || []).map((c) => ({
    ...c,
    selected: true,
    node_ids: [...(c.suggested_node_ids || [])],
    nodeOptions: buildNodeOptions(c.suggested_node_ids || []),
  }))
  // ★ 默认只展开「有待补点的块 + 前两块」：79 条全渲染会明显拖慢抽屉，
  //   而老师第一眼要看的是「哪些块需要我补点」。
  initExpandedGroups()
  if (!candidateRows.value.length) {
    ElMessage.warning('AI 没有拆出候选，先看错误明细再重试')
  }
}

/**
 * 轮询后台拆解任务。
 * ★ 用 `setTimeout` 链而不是 `setInterval`：一次请求慢于间隔时，
 *   interval 会叠加出并发请求，回来后乱序覆盖（进度倒退）。
 */
async function pollParseJob(docId: number): Promise<void> {
  if (parseDocId !== docId) return
  try {
    const job = await getKnowledgeParseJob(docId)
    parseJob.value = job
    if (job.status === 'SUCCESS' || job.status === 'PARTIAL') {
      parsing.value = false
      stopParsePolling()
      if (job.candidates) {
        applyParseResult(job.candidates)
        await openDetail(docId)
        await load()
      } else if (job.expired) {
        // ★ 缓存过期是明确状态，不是空结果；给老师「重跑」而不是「AI 没拆出」。
        parseFailed.value = '候选已过期（缓存保留 1 小时），请重新点击 AI 拆解'
        ElMessage.warning(parseFailed.value)
      }
      return
    }
    if (job.status === 'FAILED' || job.status === 'CANCELLED') {
      parsing.value = false
      stopParsePolling()
      parseFailed.value = job.error || 'AI 拆解失败'
      await openDetail(docId)
      await load()
      return
    }
    // PENDING / RUNNING：继续等
    parseTimer = setTimeout(() => void pollParseJob(docId), 2000)
  } catch (e) {
    parsing.value = false
    stopParsePolling()
    parseFailed.value = (e as Error).message || '查询拆解进度失败'
  }
}

async function openParseDialog(force = false): Promise<void> {
  if (!detail.value) return
  if (!(detail.value.block_count ?? blocks.value.length)) {
    ElMessage.warning('这份资料还没有原文块，请先完成抽取切块')
    return
  }
  if (!nodes.value.length) {
    // ★ AI 只会在 node_hints 里建议；0 个知识点时调用 44 次也只会拿回
    //   44 条「无建议」候选。先让老师选 1–3 个点，再花 AI 调用。
    ElMessage.warning(
      '这份资料还没挂知识点：AI 只会在你选的点里建议。请先选 1–3 个知识点，再回来拆解。',
    )
    await openNodeDialog()
    return
  }
  await loadAllNodes(detail.value.course_id)
  const docId = detail.value.id
  stopParsePolling()
  parseDocId = docId
  parseVisible.value = true
  parsing.value = true
  parseFailed.value = ''
  parseFromCache.value = false
  parseResult.value = null
  parseJob.value = null
  candidateRows.value = []
  filterMode.value = 'ALL'
  expandedGroups.value = new Set()
  bulkNodeIds.value = []
  bulkNodeOptions.value = buildNodeOptions([])
  try {
    // ★★ 先探一次「有没有正在跑的任务」：有就接着看，**不重复发起**。
    //   重复发起不仅白等，还会把同一批模型调用付第二遍钱。
    //   （后端也会拦 `PARSING`，但那时老师看到的是一句报错而不是进度条。）
    const existing = await getKnowledgeParseJob(docId).catch(() => null)
    if (existing && (existing.status === 'PENDING'
      || existing.status === 'RUNNING')) {
      parseJob.value = existing
      parseTimer = setTimeout(() => void pollParseJob(docId), 1200)
      return
    }
    // ★ 上次结果还在缓存（1 小时）且没要求重跑：直接载入，不再花钱。
    //   老师关掉抽屉又打开，最常见的意思是「再看一眼」，不是「再花 14 次调用」。
    if (!force && existing
      && (existing.status === 'SUCCESS' || existing.status === 'PARTIAL')
      && existing.candidates) {
      parsing.value = false
      parseFromCache.value = true
      applyParseResult(existing.candidates)
      return
    }
    // ★★ 上次跑成功但缓存过期（服务重启 / 超过 1 小时）：**不许静默重跑**。
    //   重跑 = 再花一次模型钱，必须老师自己点「重新拆解」。
    //   这里只把状态说清楚，不走下面的 submit。
    if (!force && existing && existing.expired) {
      parsing.value = false
      parseFailed.value = '上次拆解结果已过期（缓存 1 小时），要看结果需要重新拆解'
      return
    }
    const r = await parseKnowledgeDocumentAsync(docId)
    // ★ 受理成功就立刻开始轮询：44 块要跑几分钟，老师可以关掉抽屉去做别的，
    //   回来点「AI 拆解」会接上同一条任务（进度端点取的是最新一次 run）。
    parseJob.value = {
      run_id: r.run_id, status: 'PENDING', stage: 'AI_PARSE',
      stage_label: 'AI 拆解', done: 0, total: r.blocks_total || 0,
      percent: 0, stale: false, error: '', result: {},
      candidates: null, started_at: null, finished_at: null,
    }
    parseTimer = setTimeout(() => void pollParseJob(docId), 1200)
  } catch (e) {
    // ★ 受理阶段失败（无知识点 / 正在解析 / 状态不对）要立刻说清楚，
    //   不能留一个转圈的抽屉让老师等。
    parsing.value = false
    parseFailed.value = (e as Error).message || 'AI 拆解失败'
    ElMessage.error(parseFailed.value)
  }
}

async function submitCandidates(): Promise<void> {
  if (!detail.value || !parseResult.value) return
  const chosen = candidateRows.value.filter((c) => c.selected)
  if (!chosen.length) {
    ElMessage.warning('至少勾选一条候选再入库')
    return
  }
  if (chosen.some((c) => !c.content.trim())) {
    ElMessage.warning('勾选的候选里存在空正文，请补全或取消勾选')
    return
  }
  // ★ 2026-12-01：没有知识点的候选**不再拦死**。老师上传资料时课程树里
  //   可能还没有合适的点；先入库为「待匹配」，等知识点建好再自动/手动挂。
  const missing = chosen.filter((c) => !c.node_ids.length).length
  if (missing) {
    try {
      await ElMessageBox.confirm(
        `已选 ${missing} 条没有知识点。\n\n`
        + '它们会先入库为「待匹配」：正文与原文块都保留，只是暂不参与出题；'
        + '等知识点建好，可在「待匹配知识卡」里自动或手动挂上。',
        '有候选尚未挂知识点',
        { type: 'warning', confirmButtonText: '先存为待匹配', cancelButtonText: '回去补选' },
      )
    } catch {
      return
    }
  }
  committing.value = true
  try {
    const r = await commitKnowledgeDocument(detail.value.id, {
      candidates: chosen.map((c) => ({
        index: c.index,
        candidate_seq: c.candidate_seq,
        section_no: c.section_no,
        heading_path: c.heading_path,
        title: c.title,
        content: c.content,
        entry_type: c.entry_type,
        source_ref: c.source_ref,
        suggested_node_ids: c.node_ids,
        confidence: c.confidence,
        warnings: c.warnings,
        // ★ 校准说明随候选回传并落库留痕：老师确认时看到的「这条补过什么」，
        //   以后也能从 source_ref / 版本里对上。
        calibration_notes: c.calibration_notes || [],
      })),
      batch_ref: parseResult.value.batch_ref,
    })
    let message = `入库 ${r.created} 条，跳过 ${r.skipped} 条，失败 ${r.failed} 条；累计 ${r.commit_entry_count} 条已入库`
    if (r.pending_count) {
      message += `；其中 ${r.pending_count} 条待匹配知识点`
    }
    if (r.failed) ElMessage.warning(message)
    else ElMessage.success(message)
    parseVisible.value = false
    await openDetail(detail.value.id)
    await load()
    await refreshUnmatchedCount()
  } catch (e) {
    ElMessage.error((e as Error).message || '确认入库失败')
  } finally {
    committing.value = false
  }
}

async function onMarkFlag(block: KnowledgeSourceBlockItem): Promise<void> {
  flagBlock.value = block
  flagReason.value = ''
  flagVisible.value = true
}

async function submitFlag(): Promise<void> {
  if (!flagBlock.value) return
  const reason = flagReason.value.trim()
  if (!reason) {
    ElMessage.warning('请填写切块错误原因（会记入 KnowledgeBlockFlag）')
    return
  }
  try {
    const r = await markSegmentError(flagBlock.value.id, reason)
    // ★ 返回体已含完整块：直接就地替换，不等二次请求（P3-C）。
    const idx = blocks.value.findIndex((b) => b.id === r.block.id)
    if (idx >= 0) {
      blocks.value[idx] = { ...r.block, historical_flags: r.historical_flags || [] }
    }
    flagVisible.value = false
    ElMessage.success(`已标记，当前生命周期：${r.lifecycle}；原文未改动`)
  } catch (e) {
    ElMessage.error((e as Error).message || '标记失败')
  }
}

async function openBlockDetail(block: KnowledgeSourceBlockItem): Promise<void> {
  try {
    const [b, q] = await Promise.all([
      getKnowledgeBlock(block.id), listBlockQuestions(block.id),
    ])
    blockDetail.value = b
    blockQuestions.value = q.items || []
    blockDetailVisible.value = true
  } catch (e) {
    ElMessage.error((e as Error).message || '原文块详情加载失败')
  }
}

function flagText(flag: KnowledgeBlockFlagItem): string {
  return flag.historical
    ? `${flag.label || `历史标记来自 revision ${flag.from_revision}`}：${flag.reason}`
    : flag.reason
}

async function openReextract(): Promise<void> {
  if (!detail.value) return
  // reextract 需要整篇原文；资料详情接口不带 full_text，提示用户粘贴修正后的文本。
  reextractText.value = ''
  reextractVisible.value = true
}

async function submitReextract(): Promise<void> {
  if (!detail.value) return
  // ★ 留空 = 用资料当前全文重新切块（新切块算法上线后，存量资料靠这一步
  //   从「44 个碎片」降到「13 个完整小节」）；只有修正原文时才需要粘贴。
  reextracting.value = true
  try {
    const r = await reextractDocument(detail.value.id, reextractText.value)
    ElMessage.success(
      `已升到第 ${r.revision} 版，切成 ${r.block_count} 块；${r.rollback_hint}`,
    )
    reextractVisible.value = false
    await openDetail(detail.value.id)
    await load()
  } catch (e) {
    ElMessage.error((e as Error).message || '重新切块失败（旧块未被改动）')
  } finally {
    reextracting.value = false
  }
}

async function onDelete(id: number): Promise<void> {
  // ★ 检查修复：软删会连带资料下所有原文块，误点无撤销入口——先二次确认。
  try {
    await ElMessageBox.confirm(
      '软删后资料与原文块将不在界面可见（历史题目引用仍可追溯），确认删除？',
      '删除资料',
      { type: 'warning', confirmButtonText: '确认删除', cancelButtonText: '取消' },
    )
  } catch {
    return  // 用户取消
  }
  try {
    await deleteKnowledgeDocument(id)
    ElMessage.success('资料已软删，历史引用仍可追溯')
    if (selectedId.value === id) {
      selectedId.value = null
      detail.value = null
      blocks.value = []
    }
    await load()
  } catch (e) {
    ElMessage.error((e as Error).message || '删除失败')
  }
}
</script>

<template>
  <div class="kb-page">
    <PageHeader title="独立知识库">
      <template #actions>
        <el-button
          v-if="unmatchedCount"
          plain type="warning"
          @click="openUnmatched"
        >
          待匹配知识卡 {{ unmatchedCount }}
        </el-button>
        <el-button
          type="primary" :disabled="courseId === null || courseId === UNASSIGNED"
          @click="uploadVisible = true"
        >
          上传资料
        </el-button>
      </template>
    </PageHeader>

    <section
      v-if="courseId === null || courseId === UNASSIGNED"
      class="zf-card kb-guide"
    >
      <div class="kb-guide__copy">
        <span class="kb-guide__eyebrow">教材 → 原文 → 知识卡</span>
        <h2>先选择课程，再上传资料</h2>
        <p class="zf-muted">
          知识库按课程隔离。选课后上传教材，系统抽取原文块，再由 AI 提出可追溯的知识卡候选。
        </p>
        <ol class="kb-guide__steps">
          <li><i>1</i><span><b>选择课程</b><small>决定资料归属与可引用范围</small></span></li>
          <li><i>2</i><span><b>上传教材</b><small>支持 PDF、Word、TXT</small></span></li>
          <li><i>3</i><span><b>确认知识卡</b><small>逐条核对后再入库</small></span></li>
        </ol>
      </div>
      <div class="kb-guide__action">
        <el-select
          :model-value="courseId"
          placeholder="选择课程开始"
          style="width: 260px"
          @update:model-value="onPickCourse"
        >
          <el-option
            v-for="c in courses"
            :key="c.id"
            :label="c.name"
            :value="c.id"
          />
        </el-select>
        <small>课程由知识体系管理</small>
      </div>
    </section>

    <div v-else class="kb-layout">
      <!-- 左：资料列表 -->
      <section class="kb-panel kb-panel--list">
        <div class="kb-panel__title">
          <span>我的资料</span>
          <div class="kb-panel__filter">
            <!-- ★ 课程是第一层筛选：不默认选第一门，必须老师显式选 -->
            <el-select
              :model-value="courseId" placeholder="选择课程" size="small"
              style="width: 150px" @change="onPickCourse"
            >
              <el-option
                v-for="c in courses" :key="c.id"
                :label="c.name" :value="c.id"
              />
              <el-option
                v-if="unassignedCount"
                :label="`未归类（${unassignedCount}）`" :value="UNASSIGNED"
              />
            </el-select>
            <el-tag size="small" type="info">共 {{ total }} 份</el-tag>
          </div>
        </div>
        <el-table
          v-loading="loading" :data="items" height="440" size="small"
          highlight-current-row :current-row-key="selectedId" row-key="id"
          @row-click="(row: KnowledgeDocumentItem) => openDetail(row.id)"
        >
          <el-table-column prop="title" label="资料" min-width="140" show-overflow-tooltip />
          <el-table-column label="状态" width="170">
            <template #default="{ row }">
              <el-tag :type="statusType(row)" size="small">{{ statusText(row) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="共享" width="90">
            <template #default="{ row }">
              <el-tag :type="row.visibility === 'ORG' ? 'success' : 'warning'" size="small" effect="plain">
                {{ row.visibility === 'ORG' ? '机构' : '私有' }}
              </el-tag>
            </template>
          </el-table-column>
          <template #empty>
            <EmptyState
              v-if="courseId === null"
              tone="guide"
              text="先选择课程"
            />
            <EmptyState
              v-else
              tone="guide"
              text="这门课程还没有资料"
              action-text="上传资料"
              @action="uploadVisible = true"
            />
          </template>
        </el-table>
      </section>

      <!-- 右：资料详情 + 原文块 -->
      <section class="kb-panel kb-panel--detail">
        <template v-if="detail">
          <div class="kb-detail__head">
            <div>
              <h2>{{ detail.title }}</h2>
              <p class="kb-detail__meta">
                {{ detail.source_filename }} · {{ detail.char_count }} 字 ·
                {{ detail.page_count }} 页 · 第 {{ detail.current_revision }} 版
              </p>
              <div class="kb-detail__course">
                <span class="zf-dim">所属课程</span>
                <el-select
                  :model-value="detail.course_id ?? undefined" size="small"
                  placeholder="未归类" style="width: 160px"
                  @change="onChangeCourse"
                >
                  <el-option
                    v-for="c in courses" :key="c.id"
                    :label="c.name" :value="c.id"
                  />
                </el-select>
              </div>
            </div>
            <div class="kb-detail__actions">
              <el-select
                :model-value="detail.visibility" size="small" style="width: 110px"
                @change="onChangeVisibility"
              >
                <el-option label="机构可见" value="ORG" />
                <el-option label="仅自己" value="PERSONAL" />
              </el-select>
              <!-- ★ 必须写 `openParseDialog()`：Vue 的 `@click="fn"` 会把
                   MouseEvent 当第一个实参传进去，而第一个参数是 `force`，
                   事件对象恒为真 → 每次都当成「强制重跑」，缓存分支永远进不去。 -->
              <el-button
                size="small" type="primary" plain :loading="parsing"
                @click="openParseDialog()"
              >AI 拆解</el-button>
              <el-button size="small" @click="openNodeDialog">挂知识点</el-button>
              <el-button size="small" @click="openReextract">重新切块</el-button>
              <el-button size="small" type="danger" plain @click="onDelete(detail.id)">删除</el-button>
            </div>
          </div>

          <div class="kb-detail__stats">
            <el-statistic title="原文块" :value="detail.block_count ?? blocks.length" />
            <el-statistic title="关联知识点" :value="detail.node_count ?? 0" />
            <el-statistic title="入库条目" :value="detail.commit_entry_count" />
          </div>

          <h3 class="kb-section-title">原文块（引文校验与追溯的依据）</h3>
          <div class="kb-blocks">
            <article v-for="b in blocks" :key="b.id" class="kb-block">
              <div class="kb-block__head">
                <el-tag size="small" effect="plain">#{{ b.seq }}</el-tag>
                <span v-if="b.page_no" class="kb-block__page">第 {{ b.page_no }} 页</span>
                <span class="kb-block__path">{{ b.heading_path }}</span>
                <el-tag
                  v-if="b.lifecycle !== 'ACTIVE'" size="small" type="warning"
                  effect="dark"
                >{{ b.lifecycle === 'FLAGGED' ? '已标记切块错误' : '已废弃' }}</el-tag>
                <el-button link size="small" @click="openBlockDetail(b)">详情</el-button>
                <el-button
                  v-if="b.lifecycle === 'ACTIVE'" link size="small" type="danger"
                  @click="onMarkFlag(b)"
                >标记错误</el-button>
              </div>
              <p class="kb-block__text">{{ b.text }}</p>
              <p v-if="b.error_msg" class="kb-block__err">标记原因：{{ b.error_msg }}</p>
              <p
                v-for="f in (b.historical_flags || [])" :key="`h${f.id}`"
                class="kb-block__err"
              >{{ flagText(f) }}</p>
            </article>
            <EmptyState v-if="!blocks.length" text="暂无原文块" />
          </div>
        </template>
        <EmptyState v-else text="从左侧选一份资料，查看抽取结果与原文块" />
      </section>
    </div>

    <!-- 待匹配知识卡：先入库、后挂点 -->
    <el-drawer v-model="unmatchedVisible" title="待匹配知识卡" :size="880">
      <div class="kb-unmatched">
        <div class="kb-unmatched__head">
          <p class="kb-unmatched__hint">
            这些卡已入库、原文块已绑定；只是还没有知识点，所以不参与出题。
            挂上知识点后立即可用。
          </p>
          <el-button type="primary" :loading="autoMatching" @click="doAutoMatch">
            一键自动匹配
          </el-button>
        </div>
        <div v-loading="unmatchedLoading">
          <article v-for="e in unmatchedRows" :key="e.id" class="kb-unmatched__item">
            <div class="kb-unmatched__title">{{ e.title || '（无标题）' }}</div>
            <p class="kb-unmatched__text">{{ e.content }}</p>
            <div class="kb-unmatched__sug">
              <template v-if="(e.suggestions || []).length">
                <span class="zf-dim">建议</span>
                <el-button
                  v-for="s in e.suggestions" :key="s.node_id"
                  size="small" text type="primary"
                  @click="quickMatch(e, s.node_id)"
                >{{ s.name }}（{{ s.score }}）</el-button>
              </template>
              <span v-else class="zf-dim">没有明显匹配，请手动选知识点</span>
              <el-button size="small" @click="openMatch(e)">选知识点</el-button>
            </div>
          </article>
          <EmptyState v-if="!unmatchedRows.length && !unmatchedLoading" text="没有待匹配的卡" />
        </div>
      </div>
    </el-drawer>

    <!-- 手动挂点 -->
    <el-dialog v-model="matchVisible" title="给待匹配卡挂知识点" width="560px">
      <p class="kb-unmatched__hint">
        {{ matchTarget?.content?.slice(0, 80) }}
      </p>
      <el-select
        v-model="matchNodeIds" multiple filterable style="width: 100%"
        placeholder="选择本课程的知识点"
      >
        <el-option
          v-for="n in allNodes" :key="n.id"
          :label="`${n.name}（${n.code}）`" :value="n.id"
        />
      </el-select>
      <template #footer>
        <el-button @click="matchVisible = false">取消</el-button>
        <el-button type="primary" @click="saveMatch">挂上</el-button>
      </template>
    </el-dialog>

    <!-- 上传对话框 -->
    <el-dialog v-model="uploadVisible" title="上传教材资料" width="480px">
      <p class="kb-dialog__hint">支持 .docx / .pdf / .txt</p>
      <el-upload
        class="kb-dialog__upload"
        :auto-upload="false" :limit="1" accept=".docx,.pdf,.txt"
        :on-change="(f: any) => { upFile = f.raw }"
      >
        <el-button type="primary" plain>选择文件</el-button>
        <template #tip>
          <div class="kb-dialog__tip">{{ upFile ? upFile.name : '未选择文件' }}</div>
        </template>
      </el-upload>
      <div class="kb-dialog__row">
        <label>所属课程</label>
        <span class="kb-dialog__course">
          {{ courses.find((c) => c.id === courseId)?.name || '未选择' }}
        </span>
      </div>
      <div class="kb-dialog__row">
        <label>资料标题</label>
        <el-input v-model="upTitle" placeholder="留空则用文件名" clearable />
      </div>
      <div class="kb-dialog__row">
        <label>共享范围</label>
        <el-radio-group v-model="upVisibility">
          <el-radio-button value="ORG">机构可见</el-radio-button>
          <el-radio-button value="PERSONAL">仅自己</el-radio-button>
        </el-radio-group>
      </div>
      <template #footer>
        <el-button @click="uploadVisible = false">取消</el-button>
        <el-button type="primary" :loading="uploading" @click="onUpload">上传并抽取</el-button>
      </template>
    </el-dialog>

    <!-- 挂知识点（导航索引；不自动生成出题依据） -->
    <el-dialog v-model="nodeDialogVisible" title="关联知识点" width="560px">
      <p class="kb-dialog__hint">
        这里只建立「资料 ↔ 知识点」的反向导航索引。真正的出题依据来自
        「AI 拆解 → 确认入库」的知识卡，挂节点本身不会提升出题质量。
      </p>
      <el-input v-model="nodeKeyword" placeholder="按知识点名称或编码筛选" clearable style="margin-bottom: 10px" />
      <el-select
        v-model="selectedNodeIds" multiple filterable :filter-method="(v: string) => { nodeKeyword = v }"
        :loading="nodeLoading" style="width: 100%" placeholder="选择知识点"
      >
        <el-option
          v-for="n in filteredNodes" :key="n.id" :label="`${n.name}（${n.code}）`" :value="n.id"
        />
      </el-select>
      <template #footer>
        <el-button @click="nodeDialogVisible = false">取消</el-button>
        <el-button type="primary" @click="onSaveNodes">保存关联</el-button>
      </template>
    </el-dialog>

    <!-- 标记切块错误：只改生命周期与旗标，不动原文 -->
    <el-dialog v-model="flagVisible" title="标记切块错误" width="480px">
      <p class="kb-dialog__hint">
        块 #{{ flagBlock?.seq }}（{{ flagBlock?.page_no ? `第 ${flagBlock.page_no} 页` : '未知页' }}）
        将置为 FLAGGED，并在 KnowledgeBlockFlag 留下标记人与原因；原文不改动。
      </p>
      <el-input
        v-model="flagReason" type="textarea" :rows="3"
        placeholder="例如：标题与正文被切错边界，正文应归并到上一段"
      />
      <template #footer>
        <el-button @click="flagVisible = false">取消</el-button>
        <el-button type="primary" @click="submitFlag">确认标记</el-button>
      </template>
    </el-dialog>

    <!-- 原文块详情：前后上下文 + 当前/历史标记 + 反向题目 -->
    <el-dialog v-model="blockDetailVisible" title="原文块详情" width="680px">
      <template v-if="blockDetail">
        <p class="kb-dialog__hint">
          #{{ blockDetail.seq }} · {{ blockDetail.page_no ? `第 ${blockDetail.page_no} 页` : '未知页' }} ·
          {{ blockDetail.heading_path }} · 生命周期 {{ blockDetail.lifecycle }}
        </p>
        <div class="kb-detail-context"><b>上一段</b><p>{{ blockDetail.prev_text || '（无）' }}</p></div>
        <div class="kb-detail-context kb-detail-context--main"><b>本段原文</b><p>{{ blockDetail.text }}</p></div>
        <div class="kb-detail-context"><b>下一段</b><p>{{ blockDetail.next_text || '（无）' }}</p></div>
        <p v-for="f in (blockDetail.flags || [])" :key="`f${f.id}`" class="kb-block__err">{{ flagText(f) }}</p>
        <p v-for="f in (blockDetail.historical_flags || [])" :key="`hf${f.id}`" class="kb-block__err">{{ flagText(f) }}</p>
        <h4 class="kb-section-title">引用该块的题目（{{ blockQuestions.length }}）</h4>
        <p v-for="q in blockQuestions" :key="q.id" class="kb-detail-q">
          #{{ q.id }} · {{ q.verify_state }} · {{ q.stem_text }}
        </p>
        <EmptyState v-if="!blockQuestions.length" text="暂无题目引用此块" />
      </template>
      <template #footer>
        <el-button @click="blockDetailVisible = false">关闭</el-button>
      </template>
    </el-dialog>

    <!-- 整份重新切块：旧 revision 软删、新 revision 落块，历史引用仍可追溯 -->
    <el-dialog v-model="reextractVisible" title="整份重新切块" width="640px">
      <p class="kb-dialog__hint">
        重新切块会升版本并重建原文块；旧块转入历史但仍可被题目引用追溯。
        <b>留空则用资料当前全文重新切块</b>（推荐）；只有需要修正原文时才粘贴。
      </p>
      <el-input
        v-model="reextractText" type="textarea" :rows="10"
        placeholder="留空 = 用当前全文重新切块（推荐）；只有修正原文时才粘贴"
      />
      <template #footer>
        <el-button @click="reextractVisible = false">取消</el-button>
        <el-button type="primary" :loading="reextracting" @click="submitReextract">确认重新切块</el-button>
      </template>
    </el-dialog>

    <!-- P4：AI 拆解候选 → 老师逐条确认 → 入库并绑原文块 -->
    <el-drawer
      v-model="parseVisible" title="AI 拆解候选" :size="880"
      :close-on-click-modal="false" @closed="stopParsePolling"
    >
      <div class="kb-parse">
        <p class="kb-dialog__hint">
          AI 只产出候选，不会自动入库。逐条核对正文与知识点后提交；
          提交按候选序号幂等，重复提交不会重复建卡。
        </p>
        <!-- P4.5：后台拆解进度。关掉抽屉不影响任务，回来点「AI 拆解」可接上。 -->
        <div v-if="parsing" class="kb-parse__progress">
          <div class="kb-parse__progress-head">
            <span>{{ parseJob?.stage_label || 'AI 拆解' }}中</span>
            <span v-if="parseJob?.total">
              {{ parseJob.done }} / {{ parseJob.total }} 块
            </span>
            <span v-else>正在准备…</span>
          </div>
          <el-progress
            :percentage="Math.round(parseJob?.percent || 0)"
            :indeterminate="!parseJob?.percent"
            :stroke-width="10" :show-text="false"
          />
          <p class="kb-parse__progress-tip">
            可以关掉这个窗口去做别的：任务在后台跑，回来点「AI 拆解」接着看结果。
          </p>
        </div>
        <el-alert
          v-if="parseFailed" :title="parseFailed" type="error"
          :closable="false" show-icon class="kb-parse__alert"
        >
          <template #default>
            <el-button size="small" @click="openParseDialog(true)">重新拆解</el-button>
          </template>
        </el-alert>
        <template v-if="!parsing">
        <div v-if="parseFromCache" class="kb-parse__cache">
          <span>已载入上次拆解结果（缓存 1 小时）</span>
          <el-button link type="primary" size="small" @click="openParseDialog(true)">
            重新拆解
          </el-button>
        </div>
        <div v-if="parseResult" class="kb-parse__meta">
          <el-tag size="small" type="info">
            共 {{ parseResult.blocks_total }} 块 · {{ parseResult.batch_count || 1 }} 批
          </el-tag>
          <el-tag size="small" type="info">拆出 {{ candidateRows.length }} 条</el-tag>
          <el-tag
            v-if="parseResult.node_match?.candidates_filled_by_heading"
            size="small" type="warning"
          >
            {{ parseResult.node_match.candidates_filled_by_heading }} 条按标题补挂
          </el-tag>
          <el-tag v-if="parseResult.errors.length" size="small" type="danger">
            {{ parseResult.errors.length }} 块失败
          </el-tag>
          <span class="kb-parse__cost">
            本次调用 {{ parseResult.ai.calls.length }} 次 ·
            ¥{{ parseResult.ai.cost_yuan_total.toFixed(4) }}
          </span>
          <!-- ★ 2026-12-01 资料体检：AI 拆解时顺带指出原文的错误/缺失/矛盾。
               只提示，不自动改原文——原文是引文校验的依据。 -->
          <el-tag
            v-if="parseResult.audit_counts && parseResult.audit_counts.HIGH"
            size="small" type="danger"
          >{{ parseResult.audit_counts.HIGH }} 处必须改</el-tag>
          <el-tag
            v-if="parseResult.no_node_hints"
            size="small" type="warning"
          >未挂知识点：已按课程名称匹配</el-tag>
        </div>
        <el-alert
          v-for="e in (parseResult?.errors || [])" :key="`e${e.section_no}`"
          :title="`块 ${e.section_no}：${e.code} ${e.detail}`"
          type="warning" :closable="false" show-icon class="kb-parse__alert"
        />
        <div class="kb-parse__bulk">
          <span class="kb-parse__bulk-label">批量设置知识点</span>
          <el-select
            v-model="bulkNodeIds" multiple filterable remote reserve-keyword
            :remote-method="filterBulkNodes" :loading="nodeLoading"
            style="flex: 1" placeholder="选一次，应用到全部候选"
          >
            <el-option
              v-for="n in bulkNodeOptions" :key="n.id"
              :label="`${n.name}（${n.code}）`" :value="n.id"
            />
          </el-select>
          <el-button size="small" @click="applyBulkNodes">应用到全部</el-button>
        </div>
        <div class="kb-parse__toolbar">
          <el-checkbox
            :model-value="allCandidatesSelected"
            @change="(v: any) => toggleAllCandidates(Boolean(v))"
          >全选</el-checkbox>
          <span class="kb-parse__stat">
            已选 {{ selectedCandidateCount }} / {{ candidateRows.length }}
            <template v-if="filterMode !== 'ALL'">
              （当前筛选 {{ visibleCandidateCount }} 条）
            </template>
          </span>
          <span class="kb-parse__spacer" />
          <el-button
            v-for="f in FILTERS" :key="f.value" size="small" plain
            :type="filterMode === f.value ? 'primary' : 'default'"
            :disabled="f.count === 0 && filterMode !== f.value"
            @click="filterMode = f.value"
          >{{ f.label }} {{ f.count }}</el-button>
          <el-button link type="primary" size="small" @click="expandAllGroups">展开全部</el-button>
          <el-button link type="primary" size="small" @click="collapseAllGroups">收起</el-button>
        </div>
        <el-collapse
          v-if="(parseResult?.material_audit || []).length"
          class="kb-audit"
        >
          <el-collapse-item
            :title="`资料体检：${parseResult?.material_audit?.length} 处问题（原文不改，仅提示）`"
            name="audit"
          >
            <div
              v-for="(a, ai) in parseResult?.material_audit || []"
              :key="`a${ai}`" class="kb-audit__item"
            >
              <el-tag
                size="small" effect="plain"
                :type="a.severity === 'HIGH' ? 'danger'
                  : a.severity === 'MEDIUM' ? 'warning' : 'info'"
              >{{ a.severity === 'HIGH' ? '必改' : a.severity === 'MEDIUM' ? '建议改' : '可优化' }}</el-tag>
              <span class="kb-audit__kind">块 #{{ a.section_no }}</span>
              <div class="kb-audit__body">
                <p class="kb-audit__issue">{{ a.issue }}</p>
                <p v-if="a.quote" class="kb-audit__quote">原文：{{ a.quote }}</p>
                <p v-if="a.suggestion" class="kb-audit__fix">建议：{{ a.suggestion }}</p>
              </div>
            </div>
          </el-collapse-item>
        </el-collapse>
        <div class="kb-parse__groups">
          <section v-for="g in filteredGroups" :key="g.key" class="kb-group">
            <header class="kb-group__head" @click="toggleGroup(g.key)">
              <span class="kb-group__caret" :class="{ 'is-open': isGroupOpen(g.key) }">▸</span>
              <span class="kb-group__title">块 {{ g.sectionNo ?? '?' }}</span>
              <span class="kb-group__path" :title="g.heading">{{ g.heading || '未命名小节' }}</span>
              <el-tag size="small" type="info" effect="plain">{{ g.rows.length }} 条</el-tag>
              <el-tag v-if="g.needNode" size="small" type="warning" effect="plain">
                {{ g.needNode }} 条待补点
              </el-tag>
              <span class="kb-group__spacer" />
              <el-checkbox
                :model-value="isGroupAllSelected(g)"
                @click.stop
                @change="(v: any) => toggleGroupAll(g, Boolean(v))"
              >本组全选</el-checkbox>
            </header>
            <div v-show="isGroupOpen(g.key)" class="kb-group__body">
              <article
                v-for="c in g.rows" :key="c.candidate_seq"
                class="kb-candidate" :class="{ 'kb-candidate--off': !c.selected }"
              >
                <div class="kb-candidate__head">
                  <el-checkbox v-model="c.selected" />
                  <el-tag size="small" effect="plain">#{{ c.candidate_seq }}</el-tag>
                  <el-input
                    v-model="c.title" size="small" class="kb-candidate__title"
                    placeholder="条目标题"
                  />
                  <!-- 知识点是按标题推出来的（模型没给），要让老师一眼看出并重点核对 -->
                  <el-tag
                    v-if="c.node_match_source === 'HEADING'"
                    size="small" type="warning" effect="plain"
                  >标题匹配</el-tag>
                  <el-tag
                    v-if="c.confidence != null" size="small" type="success" effect="plain"
                  >{{ Math.round((c.confidence || 0) * 100) }}%</el-tag>
                </div>
                <el-input
                  v-model="c.content" type="textarea" :autosize="{ minRows: 2, maxRows: 8 }"
                  placeholder="知识卡正文（可直接改）"
                />
                <div class="kb-candidate__nodes">
                  <span class="kb-candidate__label">知识点</span>
                  <el-select
                    v-model="c.node_ids" multiple filterable remote reserve-keyword
                    :remote-method="(q: string) => filterCandidateNodes(c, q)"
                    :loading="nodeLoading" style="flex: 1"
                    :class="{ 'kb-candidate__select--empty': !c.node_ids.length }"
                    placeholder="这条卡还没有知识点，请选择"
                  >
                    <el-option
                      v-for="n in c.nodeOptions" :key="n.id"
                      :label="`${n.name}（${n.code}）`" :value="n.id"
                    />
                  </el-select>
                </div>
                <p
                  v-for="(w, wi) in (c.warnings || [])" :key="`w${wi}`"
                  class="kb-candidate__warn"
                >{{ w }}</p>
                <!-- ★ 模型对原文做了补全/改正时逐条写在卡上：老师要能看出
                     「这句不是原文原样」，而不是入库后才发现。 -->
                <p
                  v-for="(n, ni) in (c.calibration_notes || [])" :key="`n${ni}`"
                  class="kb-candidate__calib"
                >校准：{{ n }}</p>
              </article>
            </div>
          </section>
          <EmptyState v-if="!filteredGroups.length" text="当前筛选下没有候选，切回「全部」看看" />
        </div>
        <EmptyState v-if="!candidateRows.length && !parseFailed" text="没有候选：看上方错误明细，或关闭后重新拆解" />
        </template>
      </div>
      <template #footer>
        <span v-if="selectedMissingNode" class="kb-parse__foot-hint">
          已选中有 {{ selectedMissingNode }} 条缺知识点，提交后进入「待匹配」
        </span>
        <el-button @click="parseVisible = false">取消</el-button>
        <el-button
          type="primary" :loading="committing"
          :disabled="parsing || !candidateRows.length"
          @click="submitCandidates"
        >确认入库 {{ selectedCandidateCount }} 条</el-button>
      </template>
    </el-drawer>
  </div>
</template>

<style scoped>
.kb-page {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-4);
}
.kb-guide {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: center;
  gap: 32px;
  min-height: 220px;
  padding: 30px 34px;
  border-color: var(--zf-brand-border);
  background:
    radial-gradient(circle at 88% 12%, rgba(77, 107, 254, 0.08), transparent 28%),
    var(--zf-bg-surface);
}
.kb-guide__copy { min-width: 0; max-width: 700px; }
.kb-guide__eyebrow {
  display: inline-block;
  margin-bottom: 10px;
  color: var(--zf-brand);
  font-size: 11px;
  font-weight: var(--zf-weight-medium);
  letter-spacing: 0.06em;
}
.kb-guide h2 { margin: 0 0 7px; font-size: 20px; letter-spacing: -0.02em; }
.kb-guide p { margin: 0; font-size: 13px; line-height: 1.7; }
.kb-guide__steps {
  display: flex;
  gap: 0;
  margin: 22px 0 0;
  padding: 0;
  list-style: none;
}
.kb-guide__steps li {
  position: relative;
  display: flex;
  flex: 1;
  align-items: flex-start;
  gap: 9px;
  min-width: 0;
  padding: 0 16px 0 14px;
  border-left: 1px solid var(--zf-border);
}
.kb-guide__steps li:first-child { padding-left: 0; border-left: 0; }
.kb-guide__steps i {
  display: grid;
  flex: none;
  place-items: center;
  width: 18px;
  height: 18px;
  border: 1px solid var(--zf-border-strong);
  border-radius: 50%;
  color: var(--zf-text-secondary);
  font-size: 10px;
  font-style: normal;
  line-height: 1;
}
.kb-guide__steps span { display: grid; gap: 1px; min-width: 0; }
.kb-guide__steps b { color: var(--zf-text-primary); font-size: 12px; font-weight: var(--zf-weight-medium); }
.kb-guide__steps small { color: var(--zf-text-tertiary); font-size: 11px; }
.kb-guide__action { display: grid; justify-items: end; gap: 8px; }
.kb-guide__action small { color: var(--zf-text-tertiary); font-size: 11px; }
@media (max-width: 900px) {
  .kb-guide { grid-template-columns: 1fr; gap: 22px; }
  .kb-guide__action { justify-items: start; }
}
@media (max-width: 720px) {
  .kb-guide { padding: 20px; }
  .kb-guide__steps { flex-direction: column; gap: 10px; }
  .kb-guide__steps li { padding: 0 0 0 12px; border-left: 1px solid var(--zf-border); }
  .kb-guide__steps li:first-child { padding-left: 12px; border-left: 1px solid var(--zf-border); }
  .kb-guide .el-select { width: 100% !important; }
}
.kb-layout { display: grid; grid-template-columns: minmax(380px, 5fr) minmax(420px, 7fr); gap: 16px; }
.kb-panel { background: var(--el-bg-color); border: 1px solid var(--el-border-color-lighter); border-radius: 8px; padding: 14px; }
.kb-panel__title { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 12px; font-weight: 600; }
.kb-panel__filter { display: flex; align-items: center; gap: 8px; }
.kb-page__actions { display: flex; gap: 8px; align-items: center; }
.kb-audit { margin: 4px 0 10px; }
.kb-audit__item { display: flex; gap: 8px; padding: 8px 0; border-bottom: 1px dashed var(--el-border-color-lighter); }
.kb-audit__kind { font-size: 12px; color: var(--el-text-color-secondary); white-space: nowrap; }
.kb-audit__body { flex: 1; min-width: 0; }
.kb-audit__issue { margin: 0; font-size: 13px; line-height: 1.6; }
.kb-audit__quote { margin: 3px 0 0; font-size: 12px; color: var(--el-text-color-secondary); }
.kb-audit__fix { margin: 3px 0 0; font-size: 12px; color: var(--status-success, #15803d); }
.kb-candidate__calib { margin: 2px 0 0; font-size: 12px; color: var(--el-color-warning); }
.kb-unmatched__head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; margin-bottom: 12px; }
.kb-unmatched__hint { margin: 0; font-size: 12px; color: var(--el-text-color-secondary); line-height: 1.7; }
.kb-unmatched__item { border-bottom: 1px solid var(--el-border-color-lighter); padding: 10px 0; }
.kb-unmatched__title { font-size: 13px; font-weight: 500; }
.kb-unmatched__text { margin: 4px 0 6px; font-size: 12px; color: var(--el-text-color-secondary); line-height: 1.6; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.kb-unmatched__sug { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; font-size: 12px; }
.kb-detail__course { display: flex; align-items: center; gap: 8px; margin-top: 8px; font-size: 12px; }
.kb-dialog__course { font-size: 13px; color: var(--zf-text-primary); }
.kb-detail__head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; }
.kb-detail__head h2 { margin: 0; font-size: 17px; }
.kb-detail__meta { margin: 5px 0 0; color: var(--el-text-color-secondary); font-size: 12px; }
.kb-detail__actions { display: flex; gap: 8px; flex-shrink: 0; }
.kb-detail__stats { display: flex; gap: 32px; margin: 18px 0 8px; }
.kb-section-title { font-size: 14px; margin: 20px 0 10px; }
.kb-blocks { max-height: 400px; overflow-y: auto; }
.kb-block { border: 1px solid var(--el-border-color-lighter); border-radius: 6px; padding: 10px 12px; margin-bottom: 10px; }
.kb-block__head { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; }
.kb-block__page { font-size: 12px; color: var(--el-text-color-secondary); }
.kb-block__path { font-size: 12px; color: var(--el-text-color-regular); flex: 1; }
.kb-block__text { margin: 0; font-size: 13px; line-height: 1.7; }
.kb-block__err { margin: 6px 0 0; font-size: 12px; color: var(--el-color-danger); }
.kb-dialog__hint { margin: 0 0 12px; font-size: 13px; color: var(--el-text-color-secondary); line-height: 1.6; }
.kb-dialog__upload { margin-bottom: 12px; }
.kb-dialog__tip { font-size: 12px; color: var(--el-text-color-secondary); }
.kb-dialog__row { display: flex; align-items: center; gap: 12px; margin-bottom: 12px; }
.kb-dialog__row label { width: 70px; flex-shrink: 0; font-size: 13px; }
.kb-detail-context { border: 1px solid var(--el-border-color-lighter); border-radius: 6px; padding: 8px 10px; margin-bottom: 8px; font-size: 12px; }
.kb-detail-context b { color: var(--el-text-color-secondary); }
.kb-detail-context p { margin: 4px 0 0; line-height: 1.6; white-space: pre-wrap; }
.kb-detail-context--main { border-color: var(--el-color-primary-light-5); }
.kb-detail-q { margin: 4px 0; font-size: 12px; color: var(--el-text-color-regular); }
.kb-parse { min-height: 240px; }
.kb-parse__progress { padding: 14px 0 18px; }
.kb-parse__progress-head { display: flex; align-items: baseline; gap: 10px; margin-bottom: 10px; font-size: 13px; color: var(--el-text-color-regular); }
.kb-parse__progress-head span:last-child { color: var(--el-text-color-secondary); font-variant-numeric: tabular-nums; }
.kb-parse__progress-tip { margin: 10px 0 0; font-size: 12px; color: var(--el-text-color-secondary); }
.kb-parse__cache { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; font-size: 12px; color: var(--el-text-color-secondary); }
.kb-parse__meta { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 10px; }
.kb-parse__cost { margin-left: auto; font-size: 12px; color: var(--el-text-color-secondary); }
.kb-parse__alert { margin-bottom: 8px; }
.kb-parse__bulk { display: flex; align-items: center; gap: 10px; padding: 10px 12px; margin-bottom: 8px; background: var(--el-fill-color-lighter); border-radius: 6px; }
.kb-parse__bulk-label { flex-shrink: 0; font-size: 13px; color: var(--el-text-color-regular); }
.kb-parse__toolbar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin: 6px 0 10px; font-size: 13px; color: var(--el-text-color-secondary); }
.kb-parse__stat { font-variant-numeric: tabular-nums; }
.kb-parse__spacer { flex: 1; }
.kb-parse__groups { padding-bottom: 8px; }
.kb-group { border: 1px solid var(--el-border-color-lighter); border-radius: 8px; margin-bottom: 8px; overflow: hidden; }
.kb-group__head { display: flex; align-items: center; gap: 8px; padding: 9px 12px; background: var(--el-fill-color-lighter); cursor: pointer; user-select: none; }
.kb-group__head:hover { background: var(--el-fill-color); }
.kb-group__caret { display: inline-block; width: 12px; font-size: 12px; color: var(--el-text-color-secondary); transition: transform 0.15s; }
.kb-group__caret.is-open { transform: rotate(90deg); }
.kb-group__title { flex-shrink: 0; font-size: 13px; font-weight: 600; color: var(--el-text-color-primary); }
.kb-group__path { flex: 1; min-width: 0; font-size: 12px; color: var(--el-text-color-secondary); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.kb-group__spacer { flex-shrink: 0; }
.kb-group__body { padding: 10px 12px 2px; }
.kb-candidate { border: 1px solid var(--el-border-color-lighter); border-radius: 8px; padding: 12px; margin-bottom: 10px; }
.kb-candidate--off { opacity: 0.55; }
.kb-candidate__head { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; }
.kb-candidate__title { flex: 1; min-width: 0; }
.kb-candidate__nodes { display: flex; align-items: center; gap: 10px; margin-top: 8px; }
.kb-candidate__select--empty :deep(.el-select__wrapper) { box-shadow: 0 0 0 1px var(--el-color-warning) inset; }
.kb-candidate__label { width: 44px; flex-shrink: 0; font-size: 12px; color: var(--el-text-color-secondary); }
.kb-candidate__warn { margin: 6px 0 0; font-size: 12px; color: var(--el-color-warning); }
.kb-parse__foot-hint { margin-right: auto; font-size: 12px; color: var(--el-color-warning); }
@media (max-width: 1024px) { .kb-layout { grid-template-columns: 1fr; } }
</style>
