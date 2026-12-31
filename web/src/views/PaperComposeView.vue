<script setup lang="ts">
/**
 * 组卷工作台。
 *
 * ★★ 布局是**左配置 / 右卷面**两栏，因为它们的关系是「因」与「果」：
 *
 *     左：抽题规则（题量、配分、难度区间、知识点范围）
 *     右：当前卷面（已抽到的题，可手删、可手动补）
 *
 *   把两者并排，老师改完左边的参数能立刻看到右边没跟着变——
 *   这个「没跟着变」**必须可见**，否则就会以为自己改完了。
 *   所以有一个显式的「配置已改、卷面尚未重新生成」提示。
 *
 * ★ 自动组卷的三种结果分开呈现，不做成一个 toast：
 *     成功         绿色摘要（题量/总分/难度均值）
 *     有降级       黄色警告（**哪一级放宽了、知识点没放宽**）
 *     候选不足     橙色 + 缺口清单（「少要几道还是换知识点」）
 */
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import * as api from '@/api/paper'
import { approveQuestion } from '@/api/questionbank'
import {
  flattenNodes, getCourseTree,
  listSelectableTags, type SelectableTagGroups,
} from '@/api/knowledge'
import type { CourseTree, KnowledgeTag, TreeNode } from '@/api/knowledge'
import AiGenerateDrawer from '@/components/AiGenerateDrawer.vue'
import KnowledgeNodeTreePicker from '@/components/KnowledgeNodeTreePicker.vue'
import MathInput from '@/components/MathInput.vue'
import MathText from '@/components/MathText.vue'
import QuestionDetailDrawer from '@/components/QuestionDetailDrawer.vue'
import { usePaperStore } from '@/stores/paper'
import EmptyState from '@/components/ui/EmptyState.vue'
import InlineReason from '@/components/ui/InlineReason.vue'
import PageHeader from '@/components/ui/PageHeader.vue'

const route = useRoute()
const router = useRouter()
const store = usePaperStore()

const paperId = computed(() => Number(route.params.id))
const courseTree = ref<CourseTree | null>(null)
const nodeOptions = ref<Array<TreeNode & { taskName: string }>>([])
const showNodePicker = ref(false)
/**
 * 我的个性标签（批次 C）。
 *
 * ★ 只取**自己的**标签 —— 后端按 `created_by` 收窄，这里不需要再过滤。
 * ★ 一个都没有时下拉里是空的，而不是「加载中」：老师没建过标签，
 *   界面上要能解释「去哪儿建」。
 */
const tagOptions = ref<KnowledgeTag[]>([])
/**
 * 章节选项（知识体系升级）：直接从 CourseTree.parts[].chapters[] 取。
 * ★ `flattenNodes()` 只返回 NODE 级节点，不能从 nodeOptions 里筛 CHAPTER。
 *   组卷传 `chapter_id`，后端经 Task.chapter_id 派生任务再筛题。
 */
const chapterOptions = ref<Array<{ id: number; name: string }>>([])
/** 标签分三组：预置考纲 / 我的副本 / 个人标签（口径不同，不能混在一起） */
const tagGroups = ref<SelectableTagGroups>({ presets: [], copies: [], personal: [] })

/** 难度档位选择（对应后端 difficulty_range 的 1–5） */
const DIFF_STEPS = [1, 2, 3, 4, 5]

const candidatesInPaper = computed(() => store.selectedIdSet)

/**
 * 加载整页（卷 + 候选池 + 定稿检查 + 体检 + 课程树 + 标签）。
 *
 * ★★ 抽成函数是因为**路由参数会变**（2026-12-03 实测踩到）：
 *
 *   在已定稿卷上点「复制为草稿」，`router.push` 到 `/papers/{新 id}`。
 *   Vue 复用同一个组件实例，`onMounted` **不会**再执行 ——
 *   于是页面地址是新卷、显示的还是旧卷：「已定稿」标签、
 *   锁定说明、没有「按规则组卷」按钮。而库里新卷明明是 DRAFT。
 *
 *   老师看到的是「复制完了，但新卷还是定稿的、还是不能改」，
 *   第一反应是复制没生效，再点一次 → 复制出第二份。
 */
async function loadTree(cid: number): Promise<void> {
  try {
    const tree = await getCourseTree(cid)
    courseTree.value = tree
    nodeOptions.value = flattenNodes(tree)
    chapterOptions.value = tree.parts.flatMap((p) =>
      p.chapters.map((ch) => ({ id: ch.id, name: ch.name })))
  } catch {
    courseTree.value = null
    nodeOptions.value = []
    chapterOptions.value = []
  }
}

async function loadTags(): Promise<void> {
  try {
    const groups = await listSelectableTags()
    tagGroups.value = groups
    tagOptions.value = [
      ...groups.presets, ...groups.copies, ...groups.personal,
    ]
  } catch {
    tagOptions.value = []
  }
}

async function loadAll(): Promise<void> {
  if (!paperId.value) return
  store.reset()
  await store.load(paperId.value)
  if (!store.paper) return
  const cid = store.paper.course_id
  if (store.canEdit) {
    await Promise.allSettled([
      store.loadCandidates(),
      store.loadCandidateSummary(),
      store.refreshFinalizeCheck(),
      loadCoverage(),
      loadTree(cid),
      loadTags(),
    ])
  } else {
    // 已定稿/只读卷跳过候选池、定稿检查与个人标签请求
    await Promise.allSettled([
      loadCoverage(),
      loadTree(cid),
    ])
  }
}

async function syncAfterChange(): Promise<void> {
  await Promise.allSettled([
    store.refreshFinalizeCheck(),
    loadCoverage(),
    store.loadCandidates(),
    store.loadCandidateSummary(),
  ])
}

onMounted(() => void loadAll())

// ★ 同一组件、不同 id：必须重新加载。没有这一行，复制/派生之后
//   页面会停在上一份卷的状态上（见 `loadAll` 的说明）。
watch(paperId, (id) => {
  if (id) void loadAll()
})

// ══════════════════════════════════════════════════
//  ★ 发布前覆盖体检（21 文档任务六）
// ══════════════════════════════════════════════════
//
//  ★★ 与「定稿检查」是**两套门**，界面上也要分开摆：
//
//      定稿检查  这张卷**本身完整吗**：配图确认、答案、配分、重复题
//      体检      这张卷**考点结构对不对**：覆盖、超纲、难度偏斜
//
//  ★ 阻断项可以填理由**强制发布**，理由入审计 —— 系统不替教研
//    背「这张卷能不能考」的责任，但必须把「为什么被拦」写清楚。

const coverage = ref<api.CoverageReport | null>(null)
const coverageLoading = ref(false)

async function loadCoverage(): Promise<void> {
  if (!paperId.value) return
  coverageLoading.value = true
  try {
    coverage.value = await api.getPaperCoverage(paperId.value)
    void loadBlueprintTable()
  } catch (e) {
    coverage.value = null
    ElMessage.warning(e instanceof Error ? e.message : '体检数据加载失败')
  } finally {
    coverageLoading.value = false
  }
}

// ── Phase 3–4：AI 蓝图、等值 B 卷、AI 变式对比、语义审卷、双向细目表 ──
const aiBlueprintIntent = ref('')
const aiBlueprintLoading = ref(false)

async function handleAiBlueprint(): Promise<void> {
  if (!store.paper?.course_id) return
  const intent = aiBlueprintIntent.value.trim()
  if (!intent) {
    ElMessage.warning('请先输入组卷教学意图')
    return
  }
  aiBlueprintLoading.value = true
  try {
    const plan = await api.planPaperBlueprint({
      course_id: store.paper.course_id,
      intent,
      purpose: store.paper.purpose,
      node_ids: store.selectedNodeIds.length ? [...store.selectedNodeIds] : undefined,
    })
    if (plan.sections?.length) {
      store.config.sections = plan.sections.map((s) => ({
        type: s.type,
        title: s.title,
        count: s.count,
        score_each: s.score_each,
        difficulty_range: s.difficulty_range,
      }))
    }
    if (plan.exclude_recent_days >= 0) {
      store.config.exclude_recent_days = plan.exclude_recent_days
    }
    if (plan.focus_node_ids?.length) {
      store.selectedNodeIds = plan.focus_node_ids
    }
    store.markDirty()
    void store.loadCandidateSummary()
    const scopeTxt = plan.matched_scope_summary ? `（${plan.matched_scope_summary}）` : ''
    ElMessage.success(
      `已回填 AI 蓝图：${plan.total_questions} 题 / ${plan.estimated_total_score} 分${scopeTxt}`,
    )
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : 'AI 规划蓝图失败')
  } finally {
    aiBlueprintLoading.value = false
  }
}

async function handleGenerateVariantPaper(): Promise<void> {
  if (!store.paper) return
  try {
    const res = await api.generateVariantPaper(store.paper.id, { variant_label: 'B' })
    ElMessage.success(
      `已生成等值 ${res.variant_label} 卷（替换 ${res.replaced_count}/${res.total_items} 题）`,
    )
    await router.push({ name: 'PaperCompose', params: { id: res.paper_id } })
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '生成 B 卷失败')
  }
}

const variantDialog = ref(false)
const variantLoading = ref(false)
const variantTargetItem = ref<api.PaperItem | null>(null)
const variantData = ref<api.AIVariantQuestionResult | null>(null)

async function openVariantModal(row: api.PaperItem): Promise<void> {
  if (!store.paper) return
  variantTargetItem.value = row
  variantData.value = null
  variantDialog.value = true
  variantLoading.value = true
  try {
    variantData.value = await api.generateItemVariant(store.paper.id, row.id)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '生成变式题失败')
    variantDialog.value = false
  } finally {
    variantLoading.value = false
  }
}

async function approveAndReplaceVariant(): Promise<void> {
  if (!variantTargetItem.value || !variantData.value) return
  variantLoading.value = true
  try {
    await approveQuestion(variantData.value.new_question_id, { action: 'APPROVE' })
    const res = await store.replaceQuestion(variantTargetItem.value.id, {
      target_question_id: variantData.value.new_question_id,
      reason: 'AI 变式替换',
    })
    if (res.ok) {
      ElMessage.success(`第 ${variantTargetItem.value.seq} 题已审定并替换为 AI 变式题`)
      variantDialog.value = false
      void syncAfterChange()
    } else {
      ElMessage.error(store.error || '替换失败')
    }
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '审定或替换失败')
  } finally {
    variantLoading.value = false
  }
}

const semanticAuditLoading = ref(false)
const semanticAuditResult = ref<api.AISemanticAuditResult | null>(null)

async function handleSemanticAudit(): Promise<void> {
  if (!store.paper) return
  semanticAuditLoading.value = true
  try {
    semanticAuditResult.value = await api.auditPaperSemantics(store.paper.id)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : 'AI 语义审卷失败')
  } finally {
    semanticAuditLoading.value = false
  }
}

const blueprintLoading = ref(false)
const blueprintTable = ref<api.BlueprintTableResult | null>(null)
const designSummaryLoading = ref(false)

async function loadBlueprintTable(): Promise<void> {
  if (!paperId.value) return
  blueprintLoading.value = true
  try {
    blueprintTable.value = await api.getPaperBlueprintTable(paperId.value)
  } catch {
    blueprintTable.value = null
  } finally {
    blueprintLoading.value = false
  }
}

async function handleExplainDesign(): Promise<void> {
  if (!store.paper) return
  designSummaryLoading.value = true
  try {
    const summary = await api.explainPaperDesign(store.paper.id)
    if (blueprintTable.value) {
      blueprintTable.value = { ...blueprintTable.value, ai_design_summary: summary }
    }
    ElMessage.success('已生成试卷命题说明')
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '生成命题说明失败')
  } finally {
    designSummaryLoading.value = false
  }
}

/** 缺口考点 → 直接勾成组卷范围（下一步「重新组卷」就只从这些考点抽）。 */
function fillMissingNodes(): void {
  const missing = coverage.value?.knowledge.missing_required ?? []
  if (!missing.length) return
  store.selectedNodeIds = [...new Set([...store.selectedNodeIds, ...missing])]
  store.markDirty()
  ElMessage.success(`已把 ${missing.length} 个缺口考点勾选为组卷范围`)
}

/** 难度分布柱宽（按最大题数归一，避免「全班 3 题」的柱占满屏）。 */
const diffMax = computed(() =>
  Math.max(1, ...(coverage.value?.difficulty.buckets ?? []).map((b) => b.count)),
)

const DIFF_LABEL: Record<string, string> = {
  EASY: '易',
  MEDIUM: '中',
  HARD: '难',
}

watch(
  () => store.candidatePage,
  () => void store.loadCandidates(),
)
watch(
  () => [
    store.candidateFilters.types,
    store.candidateFilters.difficultyBands,
    store.candidateFilters.chapterIds,
    store.candidateFilters.nodeIds,
    store.candidateFilters.tagIds,
  ],
  () => {
    store.candidatePage = 1
    void store.loadCandidates()
  },
  { deep: true },
)

let kwTimer: ReturnType<typeof setTimeout> | null = null
watch(
  () => store.candidateFilters.keyword,
  () => {
    if (kwTimer) clearTimeout(kwTimer)
    kwTimer = setTimeout(() => {
      store.candidatePage = 1
      void store.loadCandidates()
    }, 300)
  },
)

// ══════════════════════════════════════════════════
//  操作
// ══════════════════════════════════════════════════

/**
 * 已定稿（不能改卷面结构）。
 *
 * ★ 后端的 `_assert_paper_draft_writable` 会拦住四条改结构的路径
 *   （重跑组卷 / 加题 / 删题 / 改配分），界面必须**在点之前**就说清，
 *   而不是让老师改完配置、点「按规则组卷」才拿到 400。
 *   「控件是灰的」本身不是说明：不告诉原因，老师会以为是 bug。
 */
const isFinalized = computed(() => store.paper?.status === 'FINALIZED')

/**
 * 已定稿卷的抽题规则**一行摘要**。
 *
 * ★ 已定稿不能改规则，那一栏 681px 的三组灰色输入框就只是在说
 *   「当初按什么抽的」。信息要留，但不必占半屏 —— 折成一行，
 *   右侧卷面和下方体检就能上移一整屏。
 *
 * ★ 不折叠而是换写法：折叠需要点一下才能看到，而「这份卷按什么规则来的」
 *   是老师核对卷子时的常见问题，藏起来反而多一次交互。
 */
const ruleSummary = computed(() => {
  const secs = store.config.sections
  if (!secs.length) return '未设置抽题规则'
  const parts = secs.map((sec) => {
    const name = api.QUESTION_TYPE_LABEL[sec.type] ?? sec.type
    const lo = sec.difficulty_range?.[0] ?? 1
    const hi = sec.difficulty_range?.[1] ?? 5
    // 1–5 是全区间，等于没限制，不写出来
    const rng = lo === 1 && hi === 5 ? '' : `，难度 ${lo}–${hi}`
    return `${name} ${sec.count} 道 × ${sec.score_each} 分${rng}`
  })
  const kp = store.selectedNodeIds.length
    ? `指定 ${store.selectedNodeIds.length} 个知识点`
    : '知识点不限'
  return `${parts.join('；')}；${kp}`
})

/** 定稿日期（`MM-DD`）。用于副标题「定稿于 11-19」 */
const finalizedOn = computed(() => {
  const t = store.paper?.finalized_at
  return t ? t.slice(5, 10) : ''
})

/**
 * 复制成草稿。
 *
 * ★ 这是已定稿卷**唯一**的修改出路（系统里没有「撤回定稿」，
 *   PATCH 也改不了 status）。所以按钮必须出现在这个页面上：
 *   文案说「要改请复制」，而复制按钮在另一个页面，等于指了个半截路。
 */
async function handleDuplicate(): Promise<void> {
  if (!store.paper) return
  try {
    const np = await api.duplicatePaper(store.paper.id, {
      title: `${store.paper.title}（草稿）`,
    })
    ElMessage.success('已复制为新卷（草稿），可以在新卷上改')
    void router.push({ name: 'PaperCompose', params: { id: np.id } })
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '复制失败')
  }
}

async function handleSaveConfig(): Promise<void> {
  const ok = await store.saveConfig()
  ElMessage[ok ? 'success' : 'error'](ok ? '配置已保存' : store.error)
}

async function handleCompose(allowPartial = false): Promise<void> {
  const r = await store.compose(allowPartial)
  if (r === 'ok') {
    ElMessage.success(
      `组卷完成：${store.lastResult?.item_count} 题 / ` +
        `${store.lastResult?.total_score} 分`,
    )
    void syncAfterChange()
  } else if (r === 'gaps') {
    // ★ 业务分支，不是失败。不弹红色错误。
    ElMessage.warning('题量不足，请看下方缺口清单')
    void syncAfterChange()
  } else {
    ElMessage.error(store.error || '组卷失败')
  }
}

async function handleAdd(qid: number): Promise<void> {
  // 手动加题时按哪个大题？取配置里同题型的第一个大题
  const cand = store.candidates.find((c) => c.id === qid)
  const sec =
    store.config.sections.find((s) => s.type === cand?.type) ??
    store.config.sections[0]
  const ok = await store.addQuestions(
    [qid],
    sec?.title || api.typeLabel(sec?.type ?? ''),
    Number(sec?.score_each ?? 4),
  )
  ElMessage[ok ? 'success' : 'error'](ok ? '已加入卷面' : store.error)
  if (ok) void syncAfterChange()
}

// ── 候选池批量加题 ──
const selectedCandidateRows = ref<api.CandidateItem[]>([])
const candidateTableRef = ref<{ clearSelection: () => void } | null>(null)

async function handleBatchAdd(): Promise<void> {
  const rows = selectedCandidateRows.value.filter(
    (r) => !candidatesInPaper.value.has(r.id),
  )
  if (!rows.length || !store.paper) return
  const ok = await store.addQuestions(
    rows.map((r) => r.id),
    store.config.sections[0]?.title || '',
    Number(store.config.sections[0]?.score_each ?? 4),
  )
  if (ok) {
    ElMessage.success(`已批量加入 ${rows.length} 道题`)
    selectedCandidateRows.value = []
    candidateTableRef.value?.clearSelection()
    void syncAfterChange()
  } else {
    ElMessage.error(store.error || '批量加入失败')
  }
}

async function handleRemove(itemId: number): Promise<void> {
  const ok = await store.removeQuestion(itemId)
  ElMessage[ok ? 'success' : 'error'](ok ? '已移出卷面' : store.error)
  if (ok) void syncAfterChange()
}

// ── 卷面微调（行内改分 / 上下移 / 一键换题）──
async function handleScoreEdit(itemId: number, val: number | undefined): Promise<void> {
  const items = store.paper?.items ?? []
  const newScore = Number(val)
  if (!items.length || !(newScore > 0)) return
  const cur = items.find((i) => i.id === itemId)
  if (!cur || Number(cur.score) === newScore) return
  const ok = await store.reorderItems(
    items.map((it) => ({
      item_id: it.id,
      score: it.id === itemId ? newScore : Number(it.score),
      section_title: it.section_title,
    })),
  )
  if (ok) {
    ElMessage.success('已更新分值')
    void syncAfterChange()
  } else {
    ElMessage.error(store.error || '改分失败')
  }
}

async function handleMoveItem(idx: number, delta: -1 | 1): Promise<void> {
  const items = [...(store.paper?.items ?? [])]
  const targetIdx = idx + delta
  if (targetIdx < 0 || targetIdx >= items.length) return
  const [moved] = items.splice(idx, 1)
  items.splice(targetIdx, 0, moved)
  const ok = await store.reorderItems(
    items.map((it) => ({
      item_id: it.id,
      score: Number(it.score),
      section_title: it.section_title,
    })),
  )
  if (ok) {
    void syncAfterChange()
  } else {
    ElMessage.error(store.error || '调序失败')
  }
}

async function handleReplaceItem(row: api.PaperItem): Promise<void> {
  const res = await store.replaceQuestion(row.id)
  if (res.ok) {
    ElMessage.success(`已替换第 ${row.seq} 题（${res.reason}）`)
    void syncAfterChange()
  } else if (res.needAi) {
    ElMessage.warning(res.reason || '暂无可换题目，可直接用 AI 补题')
    openAiGapFill({
      questionType: row.question_type,
      count: 1,
      nodeIds: store.selectedNodeIds,
    })
  } else {
    ElMessage.error(store.error || '换题失败')
  }
}

// ── 配分建议弹窗 ──
const allocDialog = ref(false)
const allocLoading = ref(false)
const allocTarget = ref<number>(100)
const allocPlan = ref<api.AllocationPlan | null>(null)

async function openAllocDialog(): Promise<void> {
  if (!store.paper) return
  allocTarget.value = Number(store.paper.target_total_score || 100)
  allocDialog.value = true
  await loadAllocPlan()
}

async function loadAllocPlan(): Promise<void> {
  if (!store.paper) return
  allocLoading.value = true
  try {
    allocPlan.value = await api.getScoreAllocation(store.paper.id, allocTarget.value)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '计算配分失败')
  } finally {
    allocLoading.value = false
  }
}

async function applyAlloc(): Promise<void> {
  if (!store.paper || !allocPlan.value) return
  allocLoading.value = true
  try {
    await api.setTargetTotal(store.paper.id, allocTarget.value)
    await api.applyAllocationFromPlan(store.paper.id, allocPlan.value)
    await store.load(store.paper.id)
    allocDialog.value = false
    ElMessage.success('已按建议写入卷面配分')
    void syncAfterChange()
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '写入配分失败')
  } finally {
    allocLoading.value = false
  }
}

// ── 缺口联动 AI 补题 ──
const aiDrawerOpen = ref(false)
const aiPresetType = ref<string>('SINGLE_CHOICE')
const aiPresetCount = ref<number>(3)
const aiPresetNodes = ref<number[]>([])
const detailDrawerOpen = ref(false)
const detailQuestionId = ref<number | null>(null)

function openAiGapFill(opts: {
  questionType?: string
  count?: number
  nodeIds?: number[]
} = {}): void {
  aiPresetType.value = opts.questionType || store.config.sections[0]?.type || 'SINGLE_CHOICE'
  aiPresetCount.value = Math.min(10, Math.max(1, Number(opts.count || 3)))
  aiPresetNodes.value = opts.nodeIds?.length ? [...opts.nodeIds] : [...store.selectedNodeIds]
  aiDrawerOpen.value = true
}

async function onAiAdoptToPaper(payload: { questionId: number; questionType: string }): Promise<void> {
  const sec =
    store.config.sections.find((s) => s.type === payload.questionType) ??
    store.config.sections[0]
  const ok = await store.addQuestions(
    [payload.questionId],
    sec?.title || api.typeLabel(payload.questionType),
    Number(sec?.score_each ?? 4),
  )
  if (ok) {
    ElMessage.success(`题 #${payload.questionId} 已审核通过并加入卷面`)
    void syncAfterChange()
  } else {
    ElMessage.error(store.error || '加入卷面失败')
  }
}

function openQuestionDetail(qid: number): void {
  detailQuestionId.value = qid
  detailDrawerOpen.value = true
}

async function handleFinalize(): Promise<void> {
  await store.refreshFinalizeCheck()
  await loadCoverage()
  const info = store.finalizeInfo
  if (!info) return

  const cov = coverage.value
  const checkBlocked = !info.can_finalize
  const covBlocked = !!cov && !cov.can_publish

  // ★★ 两套门都拦人时，**一次**跟老师把账算清：
  //   分别弹两次「不能定稿」等于让他改一次、再撞一次。
  if (checkBlocked || covBlocked) {
    const parts: string[] = []
    if (checkBlocked) {
      parts.push('卷面检查：' + info.blocking.map((i) => i.detail).join('；'))
    }
    if (covBlocked && cov) {
      parts.push('考点体检：' + cov.blocking.map((b) => b.message).join('；'))
    }
    try {
      const r = await ElMessageBox.prompt(
        `${parts.join('\n\n')}\n\n`
        + '可以填理由**强制发布**（会记入审计，事后能查到是哪几条被跳过）。\n'
        + '理由请写清楚为什么这次必须先发，如「期中考试缺 2 题，考后补进 B 卷」。',
        '有阻断项，不能直接定稿',
        {
          inputPlaceholder: '强制发布理由（必填）',
          confirmButtonText: '强制发布',
          cancelButtonText: '回去改',
          inputValidator: (v: string) =>
            (v || '').trim() ? true : '必须填写理由',
        },
      )
      const ok = await store.finalize(true, (r.value || '').trim())
      ElMessage[ok ? 'success' : 'error'](ok ? '已强制发布' : store.error)
      if (ok) void loadCoverage()
    } catch {
      /* 用户取消 */
    }
    return
  }

  try {
    let reason = ''
    if (info.warnings.length || (cov?.warnings.length ?? 0) > 0) {
      // ★ 有告警要老师确认，并留下理由（写审计）
      const warnText = [
        ...info.warnings.map((i) => i.detail),
        ...(cov?.warnings.map((w) => w.message) ?? []),
      ].slice(0, 6).join('；')
      const r = await ElMessageBox.prompt(
        `${info.summary}\n\n告警：${warnText}\n\n`
        + '定稿后不能再改题，且题目快照会固化。\n请填写定稿理由（将记入审计）：',
        '确认定稿',
        { inputPlaceholder: '如：期中考试 A 卷', confirmButtonText: '定稿',
          cancelButtonText: '再想想' },
      )
      reason = r.value ?? ''
    } else {
      await ElMessageBox.confirm(
        `${info.summary}\n\n定稿后不能再改题。`,
        '确认定稿',
        { confirmButtonText: '定稿', cancelButtonText: '再想想' },
      )
    }
    const ok = await store.finalize(false, reason)
    ElMessage[ok ? 'success' : 'error'](ok ? '已定稿' : store.error)
    if (ok) void loadCoverage()
  } catch {
    /* 用户取消 */
  }
}

/** 题型选项（含后端可能返回但前端没登记的） */
const typeOptions = computed(() =>
  Object.entries(api.QUESTION_TYPE_LABEL).map(([v, l]) => ({
    value: v,
    label: l,
  })),
)

function onHeaderCommand(command: string): void {
  if (command === 'save') {
    void handleSaveConfig()
  } else if (command === 'finalize') {
    void handleFinalize()
  } else if (command === 'variant') {
    void handleGenerateVariantPaper()
  } else if (command === 'back') {
    void router.push({ name: 'PaperList' })
  }
}
</script>

<template>
  <div v-loading="store.loading" class="zf-stack">
    <PageHeader>
      <template #title>
        <el-button
          size="small"
          plain
          class="pc-back-btn"
          @click="router.push({ name: 'PaperList' })"
        >
          ← 试卷列表
        </el-button>
        {{ store.paper?.title ?? '组卷' }}
        <el-tag
          v-if="store.paper"
          size="small"
          :type="api.PAPER_STATUS_TONE[store.paper.status]"
        >
          {{ api.PAPER_STATUS_LABEL[store.paper.status] }}
        </el-tag>
      </template>
      <template #desc>
        {{ store.paper?.course_name || '—' }}
        <span class="zf-dim">
          · {{ store.paper ? (api.COMPOSE_MODE_LABEL[store.paper.compose_mode] ?? store.paper.compose_mode) : '—' }}
        </span>
        <span v-if="isFinalized && finalizedOn" class="zf-dim">
          · 定稿于 {{ finalizedOn }}
        </span>
      </template>
      <template #actions>
        <el-button
          v-if="isFinalized"
          type="primary"
          :loading="store.saving"
          @click="handleDuplicate"
        >
          复制为草稿
        </el-button>
        <el-button
          v-else
          type="primary"
          :loading="store.saving"
          @click="handleCompose(false)"
        >
          按规则组卷
        </el-button>
        <el-dropdown trigger="click" @command="onHeaderCommand">
          <el-button>更多</el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item
                v-if="store.canEdit"
                command="save"
              >
                保存配置
              </el-dropdown-item>
              <el-dropdown-item
                v-if="store.canEdit"
                command="finalize"
                :disabled="!store.paper?.items.length"
              >
                定稿
              </el-dropdown-item>
              <el-dropdown-item
                command="variant"
                :disabled="!store.paper?.items.length"
              >
                生成等值 B 卷
              </el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
        <el-button
          :disabled="!store.paper?.items.length"
          @click="router.push({ name: 'PaperExport', params: { id: paperId } })"
        >
          预览与导出
        </el-button>
      </template>
    </PageHeader>

    <InlineReason v-if="isFinalized" tone="info">
      已定稿，卷面题与配分锁定。
    </InlineReason>

    <el-alert
      v-if="store.error"
      type="error"
      :closable="false"
      show-icon
      :title="store.error"
    />

    <!-- ★ 定稿后配置与卷面的差异不再可执行，不能继续提示「去组卷」。 -->
    <el-alert
      v-if="!isFinalized && (store.configDirty || store.countMismatch)"
      type="warning"
      :closable="false"
      show-icon
      title="配置与卷面不一致"
    >
      <template #default>
        <div class="mismatch">
          <span>
            配置要求 <b>{{ store.expectedCount }}</b> 题 /
            <b>{{ store.expectedScore }}</b> 分；当前卷面
            <b>{{ store.actualCount }}</b> 题 /
            <b>{{ store.actualScore }}</b> 分
          </span>
          <el-button
            size="small"
            type="primary"
            plain
            :loading="store.saving"
            @click="handleCompose(false)"
          >
            按此配置组卷
          </el-button>
        </div>
      </template>
    </el-alert>

    <!-- ── 组卷结果 / 缺口清单 ── -->
    <el-card v-if="store.lastResult || store.lastGaps.length" shadow="never">
      <template #header>
        <span>{{ store.lastResult ? '上次组卷结果' : '组卷缺口提示' }}</span>
        <el-tag
          v-if="!store.lastGaps.length"
          size="small"
          type="success"
          class="pc-ml-2"
        >
          成功
        </el-tag>
        <el-tag v-else size="small" type="warning" class="pc-ml-2">
          有缺口
        </el-tag>
      </template>
      <template v-if="store.lastResult">
        <div class="result-grid">
          <div><div class="num">{{ store.lastResult.item_count }}</div><div class="lbl">题量</div></div>
          <div><div class="num">{{ store.lastResult.total_score }}</div><div class="lbl">总分</div></div>
          <div><div class="num">{{ store.lastResult.difficulty_mean.toFixed(2) }}</div><div class="lbl">平均难度</div></div>
          <div><div class="num">{{ store.lastResult.seed }}</div><div class="lbl">seed</div></div>
        </div>

        <el-table :data="store.lastResult.sections" size="small" class="pc-mt-3">
          <el-table-column prop="title" label="大题" min-width="140" />
          <el-table-column label="题量" width="90">
            <template #default="{ row }">{{ row.got }}/{{ row.need }}</template>
          </el-table-column>
          <el-table-column label="每道分" width="90" prop="score_each" />
          <el-table-column label="难度区间" width="130">
            <template #default="{ row }">
              {{ row.effective_difficulty_range[0] }}–{{ row.effective_difficulty_range[1] }}
            </template>
          </el-table-column>
          <el-table-column label="降级" width="110">
            <template #default="{ row }">
              <el-tag v-if="row.degrade_level === 0" size="small" type="success">
                未降级
              </el-tag>
              <el-tag v-else size="small" type="warning">
                第 {{ row.degrade_level }} 级
              </el-tag>
            </template>
          </el-table-column>
        </el-table>

        <!-- ★ 知识点分布：`kp_max` 生效后到底分散成什么样。 -->
        <p v-if="store.lastResult.node_spread" class="spread-line">
          知识点覆盖 <b>{{ store.lastResult.node_spread.nodes }}</b> 个，
          最集中的出了 <b>{{ store.lastResult.node_spread.max_count }}</b> 道
          <template v-if="store.lastResult.node_spread.over_limit > 0">
            —— 有 {{ store.lastResult.node_spread.over_limit }} 个超过
            {{ store.lastResult.node_spread.limit }} 道上限（候选不足时自动放宽）
          </template>
        </p>

        <!-- ★ 降级警告：说清「放宽了什么、没放宽什么」 -->
        <el-alert
          v-for="(w, i) in store.lastResult.warnings"
          :key="i"
          type="warning"
          :closable="false"
          show-icon
          class="pc-mt-2"
          :title="w.message"
        />
      </template>

      <!-- ★ 缺口：不弹错误，给决策依据 -->
      <div v-if="store.lastGaps.length" class="gaps">
        <div class="gaps-title">缺口清单（候选不足）</div>
        <el-table :data="store.lastGaps" size="small">
          <el-table-column label="大题" min-width="140">
            <template #default="{ row }">
              {{ row.section_title || api.typeLabel(row.type) }}
            </template>
          </el-table-column>
          <el-table-column prop="need" label="需要" width="80" />
          <el-table-column prop="got" label="凑到" width="80" />
          <el-table-column prop="short" label="缺" width="80" />
          <el-table-column v-if="store.canEdit" label="" width="110">
            <template #default="{ row }">
              <el-button
                size="small"
                type="primary"
                link
                @click="openAiGapFill({ questionType: row.type, count: row.short })"
              >
                AI 补题
              </el-button>
            </template>
          </el-table-column>
        </el-table>
        <p class="zf-muted pc-gap-hint">
          可以：① 调小题量；② 放宽难度区间；③ 增加知识点范围；④ 点下面的
          「允许不足额组卷」先把能组的组出来。
        </p>
        <el-button
          v-if="store.canEdit"
          size="small"
          class="pc-mt-2"
          :loading="store.saving"
          @click="handleCompose(true)"
        >
          允许不足额组卷
        </el-button>
      </div>
    </el-card>

    <!-- ★ 已定稿：规则折成一行（不能改，681px 的灰控件只剩「当初怎么抽的」） -->
    <div v-if="isFinalized" class="rule-brief">
      <span class="rule-brief__l">抽题规则</span>
      <span>{{ ruleSummary }}</span>
    </div>

    <div class="cols">
      <!-- ══════════ 左：抽题规则 ══════════ -->
      <section v-if="store.canEdit" class="zf-card">
        <div class="zf-card__head">
          <h2 class="zf-card__title">抽题规则</h2>
          <el-button
            v-if="store.canEdit"
            size="small"
            @click="store.addSection()"
          >
            加大题
          </el-button>
        </div>
        <div class="zf-card__body">
          <div
            v-for="(s, idx) in store.config.sections"
            :key="idx"
            class="sec"
          >
            <div class="sec-head">
              <!-- ★ 大题标题也支持公式（「三、计算题（$F=ma$ 应用）」这类）。
                   这一页没有共享工具条，所以让输入框自带一个弹出工具条。 -->
              <MathInput
                v-model="s.title"
                :label="`大题标题 ${idx + 1}`"
                compact
                :rows="1"
                toolbar="popover"
                placeholder="大题标题（如：一、选择题）"
                :disabled="!store.canEdit"
                class="pc-flex-1"
                @blur="store.markDirty()"
              />
              <el-button
                v-if="store.canEdit && store.config.sections.length > 1"
                size="small"
                type="danger"
                text
                @click="store.removeSection(idx)"
              >
                删除
              </el-button>
            </div>
            <div class="sec-body">
              <el-select
                v-model="s.type"
                size="small"
                :disabled="!store.canEdit"
                class="pc-w-130"
                @change="(v: string) => {
                  if (v === 'FILL_BLANK' && !(Number(s.target_score) > 0)) {
                    s.target_score = Math.max(s.score_each || 1, (s.count || 1) * (s.score_each || 1))
                  }
                  store.markDirty()
                }"
              >
                <el-option
                  v-for="o in typeOptions"
                  :key="o.value"
                  :label="o.label"
                  :value="o.value"
                />
              </el-select>
              <el-input-number
                v-model="s.count"
                size="small"
                :min="1"
                :max="200"
                :disabled="!store.canEdit"
                controls-position="right"
                class="pc-w-100"
                @change="store.markDirty()"
              />
              <span class="zf-dim">题 ×</span>
              <el-input-number
                v-model="s.score_each"
                size="small"
                :min="0.5"
                :max="100"
                :step="0.5"
                :disabled="!store.canEdit"
                controls-position="right"
                class="pc-w-100"
                @change="store.markDirty()"
              />
              <span class="zf-dim">{{ s.type === 'FILL_BLANK' ? '分/空' : '分' }}</span>
              <template v-if="s.type === 'FILL_BLANK'">
                <span class="zf-dim">· 大题总分</span>
                <el-input-number
                  :model-value="Number(s.target_score) > 0 ? Number(s.target_score) : (Number(s.count) || 1) * (Number(s.score_each) || 1)"
                  size="small"
                  :min="Number(s.score_each) || 0.5"
                  :max="500"
                  :step="Number(s.score_each) || 0.5"
                  :disabled="!store.canEdit"
                  controls-position="right"
                  class="pc-w-100"
                  @update:model-value="(v: number | undefined) => { s.target_score = v ?? null; store.markDirty() }"
                />
                <span class="zf-dim">
                  分（{{ Math.round((Number(s.target_score) > 0 ? Number(s.target_score) : (Number(s.count) || 1) * (Number(s.score_each) || 1)) / (Number(s.score_each) || 1)) }} 空）
                </span>
              </template>
              <span
                v-if="store.candidateSummary"
                class="avail-badge"
                :class="{
                  'avail-badge--short':
                    (store.candidateSummary.by_type[s.type]?.total ?? 0) < s.count,
                }"
              >
                可用 {{ store.candidateSummary.by_type[s.type]?.total ?? 0 }} 题
              </span>
            </div>
            <div class="sec-body">
              <span class="zf-dim">难度</span>
              <el-select
                v-model="s.difficulty_range[0]"
                size="small"
                :disabled="!store.canEdit"
                class="pc-w-74"
                @change="store.markDirty()"
              >
                <el-option v-for="n in DIFF_STEPS" :key="n" :label="n" :value="n" />
              </el-select>
              <span class="zf-dim">–</span>
              <el-select
                v-model="s.difficulty_range[1]"
                size="small"
                :disabled="!store.canEdit"
                class="pc-w-74"
                @change="store.markDirty()"
              >
                <el-option v-for="n in DIFF_STEPS" :key="n" :label="n" :value="n" />
              </el-select>
            </div>
          </div>

          <!-- 知识点分布 -->
          <div class="sec">
            <div class="sec-head">
              <span class="lbl">知识点分布</span>
              <span class="zf-dim pc-xs">
                同一知识点最多
              </span>
              <el-input-number
                v-model="store.config.kp_max"
                size="small"
                :min="0"
                :max="10"
                :disabled="!store.canEdit"
                controls-position="right"
                class="pc-w-92"
                @change="store.markDirty()"
              />
              <span class="zf-dim pc-xs">道</span>
              <span class="zf-dim pc-xs">
                （0 = 不限制）
              </span>
            </div>
          </div>

          <!-- 近期去重 -->
          <div class="sec">
            <div class="sec-head">
              <span class="lbl">近期去重</span>
              <span class="zf-dim pc-xs">
                避开近
              </span>
              <el-input-number
                v-model="store.config.exclude_recent_days"
                size="small"
                :min="0"
                :max="365"
                :disabled="!store.canEdit"
                controls-position="right"
                class="pc-w-92"
                @change="store.markDirty()"
              />
              <span class="zf-dim pc-xs">
                天用过的题（0 = 不限制）
              </span>
            </div>
          </div>

          <!-- AI 蓝图规划 -->
          <div v-if="store.canEdit" class="sec">
            <div class="sec-head">
              <span class="lbl">AI 蓝图</span>
            </div>
            <div class="zf-row">
              <el-input
                v-model="aiBlueprintIntent"
                size="small"
                placeholder="教学意图（如：期中摸底，20题100分）"
                class="pc-flex-1"
                @keyup.enter="handleAiBlueprint"
              />
              <el-button
                size="small"
                type="primary"
                plain
                :loading="aiBlueprintLoading"
                @click="handleAiBlueprint"
              >
                规划
              </el-button>
            </div>
          </div>

          <!-- 知识点范围 -->
          <div class="sec">
            <div class="sec-head">
              <span class="lbl">知识点范围</span>
              <el-button
                v-if="store.canEdit"
                size="small"
                text
                @click="showNodePicker = true"
              >
                选择
              </el-button>
            </div>
            <div class="zf-dim pc-xs">
              <template v-if="store.selectedNodeIds.length">
                已选 {{ store.selectedNodeIds.length }} 个知识点
                <span class="zf-dim">（组卷时不会放宽知识点范围）</span>
              </template>
              <template v-else>不限（全部知识点）</template>
            </div>
          </div>

          <div class="sum">
            合计 <b>{{ store.expectedCount }}</b> 题 /
            <b>{{ store.expectedScore }}</b> 分
            <span v-if="store.hasFillBlank" class="zf-dim pc-xs">
              （填空按每空计）
            </span>
          </div>
        </div>
      </section>

      <!-- ══════════ 右：卷面 ══════════ -->
      <section class="zf-card paper-card">
        <div class="zf-card__head">
          <h2 class="zf-card__title">当前卷面</h2>
          <div class="zf-row">
            <span class="zf-dim pc-xs">
              {{ store.actualCount }} 题 / {{ store.actualScore }} 分
            </span>
            <el-button
              v-if="store.canEdit && store.paper?.items.length"
              size="small"
              @click="openAllocDialog"
            >
              智能配分
            </el-button>
          </div>
        </div>
        <div class="zf-card__body paper-card__body">
          <div class="paper-table-wrap">
            <el-table
              :data="store.paper?.items ?? []"
              size="small"
              height="100%"
              class="pc-w-full"
            >
              <el-table-column prop="seq" label="#" width="36" />
              <el-table-column label="题型" width="76">
                <template #default="{ row }">
                  <el-tag size="small" type="info">
                    {{ api.typeLabel(row.question_type) }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column label="题干" min-width="110" show-overflow-tooltip>
                <template #default="{ row }">
                  <span
                    class="stem-link"
                    role="button"
                    tabindex="0"
                    @click="openQuestionDetail(row.question_id)"
                    @keydown.enter="openQuestionDetail(row.question_id)"
                  >
                    <MathText mode="text" :source="row.stem_preview" />
                  </span>
                </template>
              </el-table-column>
              <el-table-column label="难度" width="44">
                <template #default="{ row }">
                  {{ row.difficulty ?? '—' }}
                </template>
              </el-table-column>
              <el-table-column label="分" width="84">
                <template #default="{ row }">
                  <div class="score-cell">
                    <el-input-number
                      v-if="store.canEdit"
                      :model-value="Number(row.score)"
                      :min="0.5"
                      :max="100"
                      :step="0.5"
                      size="small"
                      :controls="false"
                      class="pc-w-52"
                      @change="(v: number | undefined) => handleScoreEdit(row.id, v)"
                    />
                    <span v-else>{{ row.score }}</span>
                    <span
                      v-if="row.question_type === 'FILL_BLANK' && (row.blank_count ?? 1) > 1"
                      class="zf-dim pc-blank-badge"
                    >
                      {{ row.blank_count }}空
                    </span>
                  </div>
                </template>
              </el-table-column>
            <el-table-column v-if="store.canEdit" label="操作" width="172">
              <template #default="{ row, $index }">
                <div class="row-acts">
                  <el-button
                    size="small"
                    text
                    :disabled="$index === 0"
                    title="上移"
                    @click="handleMoveItem($index, -1)"
                  >
                    ↑
                  </el-button>
                  <el-button
                    size="small"
                    text
                    :disabled="$index === (store.paper?.items.length ?? 0) - 1"
                    title="下移"
                    @click="handleMoveItem($index, 1)"
                  >
                    ↓
                  </el-button>
                  <el-button
                    size="small"
                    type="primary"
                    text
                    @click="handleReplaceItem(row)"
                  >
                    换题
                  </el-button>
                  <el-button
                    size="small"
                    text
                    @click="openVariantModal(row)"
                  >
                    AI变式
                  </el-button>
                  <el-button
                    size="small"
                    type="danger"
                    text
                    @click="handleRemove(row.id)"
                  >
                    移出
                  </el-button>
                </div>
              </template>
            </el-table-column>
            <template #empty>
              <EmptyState text="卷面还没有题。点上面的「按规则组卷」自动抽， 或从下方候选池手动加入。" />
            </template>
          </el-table>
          </div>
        </div>
      </section>
    </div>

    <!-- ══════════ 候选池 ══════════
         ★ 已定稿不渲染：卷面结构锁死了，候选池一列都不能加。
           留着它 = 550px 的「1929 道可用题」摆在那里，却一道也加不进去。 -->
    <section v-if="store.canEdit" class="zf-card">
      <div class="zf-card__head">
        <div class="zf-row">
          <h2 class="zf-card__title">候选池</h2>
          <span class="zf-dim pc-xs">
            共 {{ store.candidateTotal }} 道可用题
          </span>
          <span
            v-if="store.candidateSummary?.blocked_summary && (
              (store.candidateSummary.blocked_summary.draft_count ?? 0)
              + (store.candidateSummary.blocked_summary.missing_figure_count ?? 0)
              + (store.candidateSummary.blocked_summary.unconfirmed_figure_count ?? 0)
              + (store.candidateSummary.blocked_summary.unmarked_difficulty_count ?? 0)
            ) > 0"
            class="zf-dim pc-xs"
          >
            （未入池：草稿 {{ store.candidateSummary.blocked_summary.draft_count ?? 0 }} ·
            缺图 {{ store.candidateSummary.blocked_summary.missing_figure_count ?? 0 }} ·
            待审图 {{ store.candidateSummary.blocked_summary.unconfirmed_figure_count ?? 0 }} ·
            未标难度 {{ store.candidateSummary.blocked_summary.unmarked_difficulty_count ?? 0 }}）
          </span>
        </div>
        <el-button
          v-if="selectedCandidateRows.length"
          size="small"
          type="primary"
          :loading="store.saving"
          @click="handleBatchAdd"
        >
          批量加入已选 {{ selectedCandidateRows.length }} 题
        </el-button>
      </div>
      <div class="zf-card__body">
        <div class="zf-row pc-mb-3">
          <el-input
            v-model="store.candidateFilters.keyword"
            clearable
            size="small"
            placeholder="搜索题干关键词"
            class="pc-w-190"
            @keyup.enter="store.loadCandidates()"
            @clear="store.loadCandidates()"
          />
          <el-select
            v-model="store.candidateFilters.types"
            multiple
            collapse-tags
            clearable
            size="small"
            placeholder="题型"
            class="pc-w-240"
          >
            <el-option
              v-for="o in typeOptions"
              :key="o.value"
              :label="o.label"
              :value="o.value"
            />
          </el-select>
          <el-select
            v-model="store.candidateFilters.difficultyBands"
            multiple
            collapse-tags
            clearable
            size="small"
            placeholder="难度档"
            class="pc-w-200"
          >
            <el-option
              v-for="(l, v) in api.DIFFICULTY_BAND_LABEL"
              :key="v"
              :label="l"
              :value="v"
            />
          </el-select>
          <!-- ★ 章节筛选（知识体系升级）：与知识点/标签交叉取交集。
               后端经 Task.chapter_id 派生任务，章节体系是标准稳定的那套坐标系。 -->
          <el-select
            v-model="store.candidateFilters.chapterIds"
            multiple
            collapse-tags
            collapse-tags-tooltip
            clearable
            size="small"
            placeholder="章节"
            class="pc-w-200"
          >
            <el-option
              v-for="c in chapterOptions"
              :key="c.id"
              :label="c.name"
              :value="c.id"
            />
          </el-select>
          <!-- ★ 知识点筛选（按反馈新增）。
               后端 `PaperCandidatesView` 早已支持 `node_id`（逗号分隔），
               缺的只是这个控件 —— 组卷时「想从某个知识点里挑题」
               是很常见的动作，之前只能靠任务名去猜。 -->
          <el-select
            v-model="store.candidateFilters.nodeIds"
            multiple
            filterable
            collapse-tags
            collapse-tags-tooltip
            clearable
            size="small"
            placeholder="知识点"
            class="pc-w-260"
          >
            <!-- ★ 只列 **NODE 级** 知识点：`nodeOptions` 是整棵课程树
                 （章 / 任务 / 知识点都在里面），不过滤的话下拉里会出现
                 「第一章」「分析轴的力学性能」这类非知识点条目，
                 而后端 `node_id` 只认知识点 id。 -->
            <el-option
              v-for="n in nodeOptions.filter((x) => x.level === 'NODE')"
              :key="n.id"
              :label="`${n.code} ${n.name}`"
              :value="n.id"
            />
          </el-select>
          <!-- ★ 个性标签筛选（批次 C）。
               ★ 边界必须写在界面上：标签只挂在自己的知识点上，
                 公共题库的题挂在来源机构的树上，**标签对它无效**。
                 不写清楚的话，老师按「重点」取题发现只有自己的几道，
                 会以为题库缺题。 -->
          <el-tooltip
            placement="bottom"
            content="按标签筛题：只出这些标签覆盖的知识点下的题。考纲标签由考纲设置页配置，公共题库的题不参与此筛选。"
          >
            <el-select
              v-model="store.candidateFilters.tagIds"
              multiple
              collapse-tags
              collapse-tags-tooltip
              clearable
              filterable
              size="small"
              placeholder="标签 / 考纲"
              class="pc-w-220"
            >
              <!-- ★ 三组分层：选「高考」时要能分清是平台预置还是自己的副本，
                   两者成员清单可能不同，组卷口径也不同。 -->
              <el-option-group v-if="tagGroups.presets.length" label="预置考纲">
                <el-option
                  v-for="t in tagGroups.presets"
                  :key="t.id"
                  :label="`${t.name}（${t.node_count ?? 0}）`"
                  :value="t.id"
                />
              </el-option-group>
              <el-option-group v-if="tagGroups.copies.length" label="我的考纲副本">
                <el-option
                  v-for="t in tagGroups.copies"
                  :key="t.id"
                  :label="`${t.name}（${t.node_count ?? 0}）`"
                  :value="t.id"
                />
              </el-option-group>
              <el-option-group v-if="tagGroups.personal.length" label="个人标签">
                <el-option
                  v-for="t in tagGroups.personal"
                  :key="t.id"
                  :label="`${t.name}${t.node_count === 0 ? '（空）' : ''}`"
                  :value="t.id"
                />
              </el-option-group>
            </el-select>
          </el-tooltip>
          <el-button size="small" @click="store.loadCandidates()">刷新</el-button>
        </div>

        <el-table
          ref="candidateTableRef"
          v-loading="store.candidateLoading"
          :data="store.candidates"
          row-key="id"
          size="small"
          max-height="380"
          @selection-change="(rows: api.CandidateItem[]) => (selectedCandidateRows = rows)"
        >
          <el-table-column
            type="selection"
            width="42"
            :selectable="(row: api.CandidateItem) => !candidatesInPaper.has(row.id)"
          />
          <el-table-column type="expand" width="32">
            <template #default="{ row }">
              <div class="cand-expand">
                <MathText mode="text" :source="row.stem || row.stem_preview" />
              </div>
            </template>
          </el-table-column>
          <el-table-column prop="id" label="ID" width="70" />
          <el-table-column label="题型" width="86">
            <template #default="{ row }">
              <el-tag size="small" type="info">{{ api.typeLabel(row.type) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="题干" min-width="260" show-overflow-tooltip>
            <template #default="{ row }">
              <MathText mode="text" :source="row.stem_preview" />
            </template>
          </el-table-column>
          <el-table-column label="任务" width="130" show-overflow-tooltip prop="task_name" />
          <el-table-column label="难度" width="96">
            <template #default="{ row }">
              {{ Number(row.difficulty_effective).toFixed(1) }}
              <span class="zf-dim">{{ api.DIFFICULTY_BAND_LABEL[row.difficulty_band] }}</span>
            </template>
          </el-table-column>
          <el-table-column label="配图" width="60">
            <template #default="{ row }">
              <span v-if="row.has_figure">{{ row.figure_count }}</span>
              <span v-else class="zf-dim">—</span>
            </template>
          </el-table-column>
          <el-table-column v-if="store.canEdit" label="" width="84">
            <template #default="{ row }">
              <el-tag v-if="candidatesInPaper.has(row.id)" size="small" type="success">
                已在卷
              </el-tag>
              <el-button v-else size="small" text type="primary" @click="handleAdd(row.id)">
                加入
              </el-button>
            </template>
          </el-table-column>
          <template #empty>
            <EmptyState
              v-if="!store.candidateLoading"
              text="没有符合条件的候选题"
            />
          </template>
        </el-table>

        <div class="pager">
          <el-pagination
            v-model:current-page="store.candidatePage"
            v-model:page-size="store.candidatePageSize"
            :total="store.candidateTotal"
            :page-sizes="[20, 50, 100]"
            layout="total, sizes, prev, pager, next"
            background
            small
          />
        </div>
      </div>
    </section>

    <!-- ══════════ 定稿检查 ══════════
         ★ 已定稿不渲染：这块说的是「能不能定稿」，而它已经定稿了。
           保留会得到「可定稿 · 20 题 / 100.0 分」这种过去时的自相矛盾，
           还和下面的「发布前体检」说同一件事。 -->
    <section v-if="store.finalizeInfo && store.canEdit" class="zf-card">
      <div class="zf-card__head">
        <h2 class="zf-card__title">定稿检查</h2>
        <el-tag
          size="small"
          :type="store.finalizeInfo.can_finalize ? 'success' : 'danger'"
        >
          {{ store.finalizeInfo.can_finalize ? '可定稿' : '有阻断项' }}
        </el-tag>
      </div>
      <div class="zf-card__body">
        <p class="zf-muted pc-mb-2">
          {{ store.finalizeInfo.summary }}
        </p>
        <div v-if="store.finalizeInfo.blocking.length">
          <div class="lbl pc-lbl-danger">阻断项（必须解决）</div>
          <el-table :data="store.finalizeInfo.blocking" size="small">
            <el-table-column label="码" width="70" prop="code" />
            <el-table-column label="说明" min-width="200">
              <template #default="{ row }">
                {{ api.finalizeCodeLabel(row.code) }}
              </template>
            </el-table-column>
            <el-table-column label="详情" min-width="240" prop="detail" />
          </el-table>
        </div>
        <div v-if="store.finalizeInfo.warnings.length" class="pc-mt-25">
          <div class="lbl pc-lbl-warning">告警（可忽略）</div>
          <el-table :data="store.finalizeInfo.warnings" size="small">
            <el-table-column label="码" width="70" prop="code" />
            <el-table-column label="说明" min-width="200">
              <template #default="{ row }">
                {{ api.finalizeCodeLabel(row.code) }}
              </template>
            </el-table-column>
            <el-table-column label="详情" min-width="240" prop="detail" />
          </el-table>
        </div>
      </div>
    </section>

    <!-- ══════════ ★ 发布前体检（21 文档任务六） ══════════
         ★ 0 题不渲染：体检的全部结论就是「没有题目」，
           而定稿检查已经说了 B-01「试卷必须有至少一道题」。
           两处各占 400px 说同一件事，等于让老师读两遍同一句话。
           组卷之后它会自己出现。 -->
    <section
      v-if="store.paper?.items.length"
      v-loading="coverageLoading"
      class="zf-card"
    >
      <div class="zf-card__head">
        <h2 class="zf-card__title">发布前体检</h2>
        <div class="zf-row">
          <el-tag
            v-if="coverage"
            size="small"
            :type="coverage.can_publish ? 'success' : 'danger'"
          >
            {{ coverage.can_publish ? '可发布' : `阻断 ${coverage.blocking.length}` }}
          </el-tag>
          <el-tag
            v-if="coverage?.warnings.length"
            size="small"
            type="warning"
          >
            告警 {{ coverage.warnings.length }}
          </el-tag>
          <el-button size="small" @click="loadCoverage">重新体检</el-button>
        </div>
      </div>
      <div class="zf-card__body">
        <template v-if="coverage">
          <p class="zf-muted pc-mb-25">
            {{ coverage.summary }}
            <span class="zf-dim">
              （知识点只统计<b>已人工确认</b>的标注，AI 待确认不计入）
            </span>
          </p>

          <!-- 顶部：总分与题量对照 -->
          <div class="zf-counts pc-mb-35">
            <div class="zf-count">
              <div class="zf-count__n">{{ coverage.item_count }}</div>
              <div class="zf-count__l">题量</div>
            </div>
            <div class="zf-count">
              <div class="zf-count__n">{{ coverage.total_score }}</div>
              <div class="zf-count__l">
                卷面总分
                <span v-if="coverage.target_total_score !== null">
                  / 期望 {{ coverage.target_total_score }}
                </span>
              </div>
            </div>
            <div class="zf-count">
              <div class="zf-count__n">{{ coverage.knowledge.node_count }}</div>
              <div class="zf-count__l">覆盖考点</div>
            </div>
            <div class="zf-count">
              <div
                class="zf-count__n"
                :class="{ 'zf-count__n--zero': !coverage.knowledge.untagged_count }"
              >
                {{ coverage.knowledge.untagged_count }}
              </div>
              <div class="zf-count__l">未挂考点的题</div>
            </div>
          </div>

          <!-- 阻断 / 告警 -->
          <div v-if="coverage.blocking.length" class="pc-mb-3">
            <div class="lbl pc-lbl-danger">阻断项（必须解决）</div>
            <el-table :data="coverage.blocking" size="small">
              <el-table-column label="码" width="110" prop="code" />
              <el-table-column label="说明" min-width="320" prop="message" />
            </el-table>
          </div>
          <div v-if="coverage.warnings.length" class="pc-mb-3">
            <div class="lbl pc-lbl-warning">告警（可忽略）</div>
            <el-table :data="coverage.warnings" size="small">
              <el-table-column label="码" width="110" prop="code" />
              <el-table-column label="说明" min-width="320" prop="message" />
            </el-table>
          </div>

          <!-- 缺口清单 -->
          <div
            v-if="coverage.knowledge.missing_required.length"
            class="pc-mb-3"
          >
            <div class="lbl pc-lbl-warning">
              范围内未覆盖的考点（告警，不阻断）
            </div>
            <div class="zf-row">
              <el-tag
                v-for="(id, idx) in coverage.knowledge.missing_required"
                :key="typeof id === 'object' && id ? (id as any).node_id : id ?? idx"
                size="small"
                type="warning"
              >
                {{ typeof id === 'object' && id ? ((id as any).name || `节点 #${(id as any).node_id}`) : `节点 #${id}` }}
              </el-tag>
              <el-button size="small" type="primary" plain @click="fillMissingNodes">
                去补题（勾选为组卷范围）
              </el-button>
              <el-button
                v-if="store.canEdit"
                size="small"
                type="primary"
                @click="openAiGapFill({ nodeIds: coverage.knowledge.missing_required.map((n: any) => typeof n === 'number' ? n : n.node_id), count: 3 })"
              >
                AI 补出缺口题
              </el-button>
            </div>
          </div>

          <div class="grid2">
            <!-- 知识点覆盖 -->
            <div>
              <div class="lbl">知识点覆盖</div>
              <el-table
                v-if="coverage.knowledge.nodes.length"
                :data="coverage.knowledge.nodes"
                size="small"
                max-height="260"
              >
                <el-table-column label="考点" min-width="160">
                  <template #default="{ row }">
                    {{ row.node_name || row.name }}
                    <el-tag
                      v-if="row.required"
                      size="small"
                      type="info"
                      class="pc-ml-1"
                    >
                      必需
                    </el-tag>
                  </template>
                </el-table-column>
                <el-table-column label="题数" width="70" prop="count" />
                <el-table-column label="分值" width="70" prop="score" />
                <el-table-column label="占比" width="80">
                  <template #default="{ row }">
                    {{ (row.share * 100).toFixed(0) }}%
                  </template>
                </el-table-column>
              </el-table>
              <EmptyState v-else text="还没有挂知识点的题" />
            </div>

            <!-- 难度分布 -->
            <div>
              <div class="lbl">
                难度分布
                <span class="zf-dim pc-fw-normal">
                  （目标 易 30% / 中 30% / 难 40%，
                  容差 ±{{ (coverage.difficulty.tolerance * 100).toFixed(0) }}%）
                </span>
              </div>
              <div
                v-for="b in coverage.difficulty.buckets"
                :key="b.band"
                class="zf-bar"
              >
                <span class="zf-bar__label">
                  {{ DIFF_LABEL[b.band] ?? b.band }}
                  <span class="zf-dim">
                    （目标 {{ (b.target_ratio * 100).toFixed(0) }}%）
                  </span>
                </span>
                <span class="zf-bar__track">
                  <span
                    class="zf-bar__fill"
                    :class="{ 'bar--skew': Math.abs(b.drift) > coverage.difficulty.tolerance }"
                    :style="{ width: (b.count / diffMax) * 100 + '%' }"
                  />
                </span>
                <span class="zf-bar__num">
                  {{ b.count }} 题 / {{ (b.ratio * 100).toFixed(0) }}%
                </span>
              </div>
              <p v-if="coverage.difficulty.skewed" class="zf-dim hint">
                难度偏斜：最大偏差 {{ (coverage.difficulty.max_drift * 100).toFixed(0) }}%
                超过容差。偏斜是<b>告警</b>不是阻断——老师可能就是要一张全是基础题的卷。
              </p>
            </div>
          </div>

          <!-- 重复题 -->
          <div v-if="coverage.duplicates.length" class="pc-mt-3">
            <div class="lbl">重复题</div>
            <el-table :data="coverage.duplicates" size="small">
              <el-table-column label="类型" width="90">
                <template #default="{ row }">
                  <el-tag
                    size="small"
                    :type="row.kind === 'EXACT' ? 'danger' : 'warning'"
                  >
                    {{ row.kind === 'EXACT' ? '完全重复' : '高度相似' }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column label="题号" width="140">
                <template #default="{ row }">
                  第 {{ row.seqs.join(' / ') }} 题
                </template>
              </el-table-column>
              <el-table-column label="相似度" width="100">
                <template #default="{ row }">
                  {{ (row.similarity * 100).toFixed(0) }}%
                </template>
              </el-table-column>
            </el-table>
          </div>
        </template>
        <EmptyState v-else-if="!coverageLoading" text="还没有体检数据（先给卷面加题）" />
      </div>
    </section>

    <!-- ══════════ AI 语义审卷（非阻断） ══════════ -->
    <section class="zf-card">
      <div class="zf-card__head">
        <div class="zf-row">
          <h2 class="zf-card__title">AI 语义审卷</h2>
          <el-tag
            v-if="semanticAuditResult"
            size="small"
            :type="semanticAuditResult.findings.length ? 'warning' : 'success'"
          >
            参考评分 {{ semanticAuditResult.overall_score }}
          </el-tag>
        </div>
        <el-button
          size="small"
          type="primary"
          plain
          :loading="semanticAuditLoading"
          :disabled="!store.paper?.items.length"
          @click="handleSemanticAudit"
        >
          开始语义审卷
        </el-button>
      </div>
      <div class="zf-card__body">
        <template v-if="semanticAuditResult">
          <p class="pc-mb-25">{{ semanticAuditResult.summary }}</p>
          <el-table
            v-if="semanticAuditResult.findings.length"
            :data="semanticAuditResult.findings"
            size="small"
          >
            <el-table-column prop="severity" label="级别" width="84">
              <template #default="{ row }">
                <el-tag
                  size="small"
                  :type="row.severity === 'HIGH' ? 'danger' : row.severity === 'MEDIUM' ? 'warning' : 'info'"
                >
                  {{ row.severity }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column label="题号" width="110">
              <template #default="{ row }">
                {{ row.item_orders.length ? `第 ${row.item_orders.join('、')} 题` : '整卷' }}
              </template>
            </el-table-column>
            <el-table-column prop="message" label="问题描述" min-width="220" />
            <el-table-column prop="suggestion" label="调整建议" min-width="200" />
          </el-table>
          <p v-else class="zf-dim pc-m0">未发现语义撞题或前后泄密风险。</p>
        </template>
        <EmptyState v-else text="点击「开始语义审卷」检查撞题、泄密与设问歧义（不阻断定稿）。" />
      </div>
    </section>

    <!-- ══════════ 双向细目表与命题说明 ══════════ -->
    <section v-loading="blueprintLoading" class="zf-card">
      <div class="zf-card__head">
        <h2 class="zf-card__title">双向细目表与命题说明</h2>
        <div class="zf-row">
          <el-button size="small" @click="loadBlueprintTable">刷新细目表</el-button>
          <el-button
            size="small"
            type="primary"
            plain
            :loading="designSummaryLoading"
            :disabled="!blueprintTable?.total_items"
            @click="handleExplainDesign"
          >
            生成 AI 命题说明
          </el-button>
        </div>
      </div>
      <div class="zf-card__body">
        <template v-if="blueprintTable && blueprintTable.total_items">
          <el-table :data="blueprintTable.rows" size="small">
            <el-table-column prop="node_name" label="知识点" min-width="180" />
            <el-table-column
              v-for="tt in blueprintTable.type_totals"
              :key="tt.type"
              :label="tt.label"
              width="115"
            >
              <template #default="{ row }">
                <span v-if="row.by_type[tt.type]">
                  {{ row.by_type[tt.type].count }} 题 / {{ row.by_type[tt.type].score }} 分
                </span>
                <span v-else class="zf-dim">—</span>
              </template>
            </el-table-column>
            <el-table-column prop="total_count" label="合计题数" width="88" />
            <el-table-column prop="total_score" label="合计分值" width="88" />
          </el-table>
          <div
            v-if="blueprintTable.ai_design_summary"
            class="pc-design-box"
          >
            <div class="pc-box-title">命题说明</div>
            <p class="pc-mb-2">{{ blueprintTable.ai_design_summary.design_summary }}</p>
            <ul
              v-if="blueprintTable.ai_design_summary.teaching_suggestions?.length"
              class="pc-box-list"
            >
              <li
                v-for="(sg, idx) in blueprintTable.ai_design_summary.teaching_suggestions"
                :key="idx"
              >
                {{ sg }}
              </li>
            </ul>
          </div>
        </template>
        <EmptyState v-else text="卷面暂无题目，加题后自动生成双向细目表。" />
      </div>
    </section>

    <!-- AI 变式题对比弹窗 -->
    <el-dialog v-model="variantDialog" title="AI 变式题对比审核" width="760px">
      <div v-loading="variantLoading" class="zf-stack">
        <template v-if="variantData">
          <div class="pc-variant-grid">
            <div class="pc-variant-card">
              <div class="pc-box-title">原题（#{{ variantData.orig_question.id }}）</div>
              <p class="pc-mb-2">{{ variantData.orig_question.stem }}</p>
              <div
                v-for="o in variantData.orig_question.options"
                :key="o.label"
                class="zf-dim pc-xs"
              >
                {{ o.label }}. {{ o.content_text }}
              </div>
            </div>
            <div class="pc-variant-card pc-variant-card--new">
              <div class="pc-box-title">
                AI 变式（#{{ variantData.new_question_id }} · {{ variantData.status }}）
              </div>
              <p class="pc-mb-2">{{ variantData.stem }}</p>
              <div
                v-for="o in variantData.options"
                :key="o.label"
                class="zf-dim pc-xs"
              >
                {{ o.label }}. {{ o.content_text }}
              </div>
              <p v-if="variantData.figure_spec" class="zf-dim pc-xs pc-mt-15">
                配图规范：{{ variantData.figure_spec }}
              </p>
              <p class="zf-dim pc-xs pc-mt-15">
                解析：{{ variantData.analysis }}
              </p>
            </div>
          </div>
        </template>
      </div>
      <template #footer>
        <el-button @click="variantDialog = false">取消</el-button>
        <el-button
          type="primary"
          :loading="variantLoading"
          :disabled="!variantData"
          @click="approveAndReplaceVariant"
        >
          审定并替换入卷
        </el-button>
      </template>
    </el-dialog>

    <!-- 知识点选择器 -->
    <el-dialog v-model="showNodePicker" title="选择知识点范围" width="680px">
      <KnowledgeNodeTreePicker
        v-model="store.selectedNodeIds"
        :tree="courseTree"
        max-height="420px"
      />
      <template #footer>
        <el-button @click="showNodePicker = false">关闭</el-button>
        <el-button
          type="primary"
          @click="store.markDirty(); showNodePicker = false; void store.loadCandidateSummary()"
        >
          确定
        </el-button>
      </template>
    </el-dialog>

    <!-- 智能配分弹窗 -->
    <el-dialog v-model="allocDialog" title="目标总分与一键配分" width="560px">
      <div v-loading="allocLoading" class="zf-stack">
        <div class="zf-row">
          <span class="zf-dim">期望总分</span>
          <el-input-number
            v-model="allocTarget"
            :min="1"
            :max="1000"
            :step="5"
            size="small"
            class="pc-w-140"
          />
          <el-button size="small" @click="loadAllocPlan">重新计算</el-button>
        </div>
        <template v-if="allocPlan && !allocPlan.needs_target">
          <el-table :data="allocPlan.allocations ?? []" size="small">
            <el-table-column label="题型" min-width="110">
              <template #default="{ row }">{{ api.typeLabel(row.type) }}</template>
            </el-table-column>
            <el-table-column label="数量" width="80">
              <template #default="{ row }">{{ row.count }}{{ row.unit || '题' }}</template>
            </el-table-column>
            <el-table-column prop="current_score" label="现单分" width="84" />
            <el-table-column prop="suggested_score" label="建议单分" width="84" />
            <el-table-column prop="subtotal" label="小计" width="84" />
          </el-table>
          <p v-if="allocPlan.messages?.length" class="zf-muted pc-xs pc-m0">
            {{ allocPlan.messages.join('；') }}
          </p>
        </template>
      </div>
      <template #footer>
        <el-button @click="allocDialog = false">取消</el-button>
        <el-button
          type="primary"
          :loading="allocLoading"
          :disabled="!allocPlan || !Object.keys(allocPlan.expanded ?? {}).length"
          @click="applyAlloc"
        >
          一键写入卷面
        </el-button>
      </template>
    </el-dialog>

    <!-- 缺口联动 AI 补题 -->
    <AiGenerateDrawer
      v-model="aiDrawerOpen"
      :preset-course-id="store.paper?.course_id"
      :preset-node-ids="aiPresetNodes"
      :preset-question-type="aiPresetType"
      :preset-count="aiPresetCount"
      :target-paper-id="store.paper?.id"
      @generated="syncAfterChange"
      @adopt-to-paper="onAiAdoptToPaper"
      @open-question="openQuestionDetail"
    />

    <QuestionDetailDrawer
      v-model="detailDrawerOpen"
      :question-id="detailQuestionId"
      :course-id="store.paper?.course_id"
      @saved="syncAfterChange"
    />
  </div>
</template>

<style scoped>
.mismatch {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-3);
  flex-wrap: wrap;
}
/* 知识点分布一行：比数字卡轻，但比没有强 —— 它回答「分散有没有生效」 */
.spread-line {
  margin: var(--zf-space-3) 0 0;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}
.spread-line b {
  font-weight: var(--zf-weight-medium, 500);
  font-variant-numeric: tabular-nums;
  color: var(--zf-text-secondary);
}

/* 已定稿卷的规则摘要：一行灰字，替代 681px 的灰色控件 */
.rule-brief {
  display: flex;
  gap: var(--zf-space-3);
  align-items: baseline;
  padding: var(--zf-space-2) var(--zf-space-3);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-sm);
  background: var(--zf-bg-surface);
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
}
.rule-brief__l {
  flex: none;
  color: var(--zf-text-tertiary);
  font-size: var(--zf-text-xs);
}

/* ★ 两栏：左配置、右卷面。窄屏自动堆叠。 */
.cols {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(420px, 1fr));
  gap: var(--zf-space-4);
  align-items: stretch;
}
.paper-card {
  display: flex;
  flex-direction: column;
  min-height: 0;
}
.paper-card__body {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
}
.paper-table-wrap {
  flex: 1;
  min-height: 460px;
  position: relative;
}
.paper-table-wrap :deep(.el-table) {
  position: absolute;
  inset: 0;
}
@media (max-width: 960px) {
  .paper-table-wrap {
    height: 520px;
  }
}
.score-cell {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.sec {
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-md);
  padding: var(--zf-space-3);
  margin-bottom: var(--zf-space-3);
  background: var(--zf-bg-subtle);
}
.sec-head {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  margin-bottom: var(--zf-space-2);
}
.sec-body {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  flex-wrap: wrap;
  margin-top: var(--zf-space-2);
}
.lbl {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  font-weight: var(--zf-weight-medium);
}
.sum {
  padding-top: var(--zf-space-3);
  border-top: 1px solid var(--zf-border-subtle);
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
}
.result-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(90px, 1fr));
  gap: var(--zf-space-3);
}
.result-grid .num {
  font-size: var(--zf-text-xl);
  font-weight: var(--zf-weight-semibold);
  font-variant-numeric: tabular-nums;
}
.result-grid .lbl {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}
.gaps {
  margin-top: var(--zf-space-4);
  padding-top: var(--zf-space-3);
  border-top: 1px dashed var(--zf-border-strong);
}
.gaps-title {
  font-size: var(--zf-text-sm);
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-warning);
  margin-bottom: var(--zf-space-2);
}
.pager {
  display: flex;
  justify-content: flex-end;
  margin-top: var(--zf-space-3);
}
.nodes {
  max-height: 46vh;
  overflow-y: auto;
}

/* ── 发布前体检 ── */
.grid2 {
  display: grid;
  grid-template-columns: minmax(0, 1.2fr) minmax(0, 1fr);
  gap: var(--zf-space-4);
}
.hint {
  margin: 6px 0 0;
  font-size: var(--zf-text-xs);
}
/* ★ 偏斜的柱用告警色：光看百分比看不出「偏了多少」 */
.bar--skew { background: var(--zf-warning); }

@media (max-width: 1100px) {
  .grid2 { grid-template-columns: 1fr; }
}
.avail-badge {
  margin-left: auto;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
  font-variant-numeric: tabular-nums;
}
.avail-badge--short {
  color: var(--zf-danger);
  font-weight: var(--zf-weight-medium);
}
.cand-expand {
  padding: 6px 16px;
  font-size: var(--zf-text-sm);
  line-height: 1.7;
  color: var(--zf-text-primary);
  background: var(--zf-bg-subtle);
}
.row-acts {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  white-space: nowrap;
}
.row-acts :deep(.el-button) {
  padding: 4px 5px;
}
.row-acts :deep(.el-button + .el-button) {
  margin-left: 0;
}
.stem-link {
  cursor: pointer;
  transition: color 0.15s;
}
.stem-link:hover {
  color: var(--zf-primary);
  text-decoration: underline;
}
.pc-back-btn { margin-right: 8px; vertical-align: middle; }
.pc-xs { font-size: var(--zf-text-xs); }
.pc-m0 { margin: 0; }
.pc-ml-1 { margin-left: 4px; }
.pc-ml-2 { margin-left: 8px; }
.pc-mt-15 { margin-top: 6px; }
.pc-mt-2 { margin-top: 8px; }
.pc-mt-25 { margin-top: 10px; }
.pc-mt-3 { margin-top: 12px; }
.pc-mb-2 { margin: 0 0 8px; }
.pc-mb-25 { margin: 0 0 10px; }
.pc-mb-3 { margin-bottom: 12px; }
.pc-mb-35 { margin-bottom: 14px; }
.pc-flex-1 { flex: 1; }
.pc-fw-normal { font-weight: var(--zf-weight-normal); }
.pc-w-full { width: 100%; }
.pc-w-52 { width: 52px; }
.pc-w-74 { width: 74px; }
.pc-w-92 { width: 92px; }
.pc-w-100 { width: 100px; }
.pc-w-130 { width: 130px; }
.pc-w-140 { width: 140px; }
.pc-w-190 { width: 190px; }
.pc-w-200 { width: 200px; }
.pc-w-220 { width: 220px; }
.pc-w-240 { width: 240px; }
.pc-w-260 { width: 260px; }
.pc-gap-hint { margin: 8px 0 0; font-size: var(--zf-text-xs); }
.pc-blank-badge { font-size: var(--zf-text-2xs); white-space: nowrap; }
.pc-lbl-danger { color: var(--zf-danger); }
.pc-lbl-warning { color: var(--zf-warning); }
.pc-design-box { margin-top: 12px; padding: 12px; border: 1px solid var(--zf-border); border-radius: var(--zf-radius-md); }
.pc-box-title { font-weight: var(--zf-weight-semibold); margin-bottom: 6px; }
.pc-box-list { margin: 0; padding-left: 18px; }
.pc-variant-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
.pc-variant-card { padding: 12px; border: 1px solid var(--zf-border); border-radius: var(--zf-radius-md); }
.pc-variant-card--new { border-color: var(--zf-brand); }
</style>
