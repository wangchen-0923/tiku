<script setup lang="ts">
/**
 * 批改工作台（`/assignments/:id/grading`）。
 *
 * ★★ 这个页面的核心是**「机器不确定的」必须逐条看**：
 *
 *     AUTO_GRADED    机器判好了（客观题识别率接近 100%，无需教师再确认）
 *     NEEDS_REVIEW   机器**不确定**，必须逐条看
 *
 *   ★ 2026-11-22 删掉「批量确认」入口（用户明确要求）：
 *     `confirm-class` 只把 `AUTO_GRADED` 改成 `TEACHER_CONFIRMED`，
 *     **不动分数、不触发学情重算、不影响统计** —— 因为
 *     `SCORE_FINAL_STATES` 本来就包含 `AUTO_GRADED`。它是纯审计动作，
 *     副作用却是「已自动批改 N 题」那个计数被清成 0（N 的口径是
 *     「还没被确认的机器分」）。后端接口保留给判据脚本用。
 *
 * ★★ 自动批改是**整批一次**提交（2026-11-22 改）：
 *   后端 `run_auto_grade_batch` 本来就逐生独立循环、单个学生失败不影响
 *   其余，前端逐生发请求纯属多绕 45 次 HTTP 往返（45 人 ≈ 25 秒白等）。
 *   现在一次 `student_ids` 全传过去，失败的学生从返回的
 *   `failed[].student_id` 反查学号后单独列出来。
 */
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import * as G from '@/api/grading'
import * as O from '@/api/omr'
import { getAssetBlob } from '@/api/paper'
import ScanImageViewer from '@/components/ScanImageViewer.vue'
import { useAssignmentStore } from '@/stores/assignment'
import EmptyState from '@/components/ui/EmptyState.vue'
import PageHeader from '@/components/ui/PageHeader.vue'
import RowActions from '@/components/ui/RowActions.vue'
import type { RowAction } from '@/components/ui/RowActions.vue'

const route = useRoute()
const router = useRouter()
const store = useAssignmentStore()

const id = computed(() => Number(route.params.id))

const progress = ref<G.GradingProgress | null>(null)
const scores = ref<G.ScoreRow[]>([])
const queue = ref<G.ReviewQueue | null>(null)
const loading = ref(false)
const grading = ref(false)
const error = ref('')
const failMsg = ref('')

// ★ 学生名单（交卷情况 + 批改进度）——工作台的主视图
const roster = ref<G.GradingRoster | null>(null)
const rosterLoading = ref(false)
const gradingOne = ref<number | null>(null)
const detailRow = ref<G.GradingRosterRow | null>(null)
const detailVisible = ref(false)
const detailItems = ref<G.GradingStudentItem[]>([])
const detailLoading = ref(false)
const detailImages = ref<Record<string, string>>({})
const activeScanIndex = ref(0)
const scanMode = ref<'annotated' | 'display' | 'raw'>('annotated')

// ══════════════════════════════════════════════════
//  ★★ 整题的逐问给分（2026-11-07）
//
//  工作台是「按人批」：一次看一份整卷。整题只给一个总分的话，
//  学情就聚合不到小问（分析题里「判断题全对、作图题全错」会被
//  抹平成一个数），所以这里必须能一问一问给。
//
//  ★ 与阅卷页（按题批）同一套口径：只提交 `sub_scores`，
//    总分由后端求和 —— 前端自己加出来的总分与后端不一致时不会报错。
// ══════════════════════════════════════════════════
const subDialogVisible = ref(false)
const subDialogItem = ref<G.GradingStudentItem | null>(null)
const subDialogSaving = ref(false)
const subInputs = ref<Record<number, number | undefined>>({})

/** 当前对话框里的小问（空数组 = 独立题，不该走这个对话框）。 */
const subList = computed(() => subDialogItem.value?.sub_questions ?? [])

const subSum = computed(() =>
  subList.value.reduce(
    (s, q) => s + (Number(subInputs.value[q.no]) || 0), 0),
)

/**
 * 还没给分的小问序号。
 *
 * ★ 必须拦：后端对「没提交的小问」按 0 分计并记 `subs_missing`。
 *   老师漏填第 (3) 问 = 学生静默丢分，而界面总分一算就对
 *   （0 也是加数）。要逼老师显式填 0，那才表示「这问确实零分」。
 */
const subMissing = computed(() =>
  subList.value
    .filter((q) => {
      const v = subInputs.value[q.no]
      return v === undefined || v === null || !Number.isFinite(Number(v))
    })
    .map((q) => q.no),
)

/** 保留 1 位小数（0.5 分制；避免 2+3.5 显示成 5.5000001）。 */
function round1(v: number): number {
  return Math.round((v + Number.EPSILON) * 10) / 10
}

/** 各问批量填分：`full` 按配分填满，`zero` 全填 0。 */
function fillSubs(mode: 'full' | 'zero'): void {
  const next: Record<number, number | undefined> = {}
  for (const q of subList.value) {
    next[q.no] = mode === 'full' ? Number(q.score) : 0
  }
  subInputs.value = next
}

function openSubDialog(item: G.GradingStudentItem): void {
  subDialogItem.value = item
  // ★ 只回填**已录的小问分**。只给过总分的整题 `sub_scores` 是空对象，
  //   把那个总分拆到各问上就是凭空编明细，学情会当真。
  const next: Record<number, number | undefined> = {}
  for (const q of item.sub_questions || []) {
    const v = item.sub_scores?.[String(q.no)]
    next[q.no] = v != null && v !== '' ? Number(v) : undefined
  }
  subInputs.value = next
  subDialogVisible.value = true
}

async function saveSubScores(): Promise<void> {
  const item = subDialogItem.value
  const row = detailRow.value
  if (!item || !row?.student_id || subDialogSaving.value) return
  if (subMissing.value.length) {
    ElMessage.warning(
      `第 ${subMissing.value.join('、')} 问还没给分`
      + '（确实 0 分请填 0 —— 漏填会被当成 0 分，学生就白丢了）')
    return
  }
  subDialogSaving.value = true
  try {
    await G.manualScore(id.value, {
      student_id: row.student_id,
      paper_item_id: item.paper_item_id,
      sub_scores: Object.fromEntries(
        subList.value.map((q) => [String(q.no), Number(subInputs.value[q.no])]),
      ),
      reason: '主观题逐问给分',
    })
    subDialogVisible.value = false
    await Promise.all([loadRoster(), refresh()])
    detailItems.value = await G.getStudentItems(id.value, row.student_id)
    ElMessage.success('已保存逐问得分（学情已重算）')
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '保存失败')
  } finally {
    subDialogSaving.value = false
  }
}

// 名单分页 / 筛选
const rosterPage = ref(1)
const rosterPageSize = ref(20)
const rosterStateFilter = ref('')

// 筛选
const filterState = ref('')
const filterStudent = ref<number | undefined>(undefined)

const shown = computed(() =>
  scores.value.filter((s) => {
    if (filterState.value && s.state !== filterState.value) return false
    if (filterStudent.value && s.student_id !== filterStudent.value) return false
    return true
  }),
)

/**
 * 机器已经落分的题数（`method` 属于 `auto_graded()` 那几种）。
 *
 * ★★ 为什么不再用 `by_state.AUTO_GRADED`（2026-11-22）：
 *   那个口径是「**还没被确认的**机器分」。老师点过一次批量确认后
 *   它们全变成 `TEACHER_CONFIRMED`，数字从 783 掉到 0，界面就写着
 *   「已自动批改 0 题」——**和事实正好相反**。改成累计口径（按 `method`
 *   统计，与状态无关），确认与否都不影响这个数。
 */
const machineJudged = computed(() => progress.value?.machine ?? 0)
/**
 * 已交卷但客观题还没批完的学生数。
 * ★ 为 0 时不渲染「批改全班」：目标集合为空，点下去只会弹
 *   「没有需要自动批改的学生」，白让老师怀疑自己点错了。
 */
const pendingAuto = computed(() => progress.value?.pending_auto ?? 0)
const progressPct = computed(() =>
  Math.round((progress.value?.progress ?? 0) * 100),
)

async function refresh(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const [p, sc, q] = await Promise.all([
      G.getProgress(id.value),
      G.listScores({ assignmentId: id.value, all: true, limit: 1000 }),
      G.getReviewQueue(id.value),
    ])
    progress.value = p
    scores.value = sc
    queue.value = q
  } catch (e) {
    error.value = e instanceof Error ? e.message : '加载失败'
  } finally {
    loading.value = false
  }
}

// ══════════════════════════════════════════════════
//  ★ 学生名单（老师的心智：谁交了、谁批了）
// ══════════════════════════════════════════════════

const rosterRows = computed(() => roster.value?.items ?? [])
const filteredRosterRows = computed(() => {
  if (!rosterStateFilter.value) return rosterRows.value
  return rosterRows.value.filter(
    (r) => r.grading_state === rosterStateFilter.value,
  )
})
const pagedRosterRows = computed(() => {
  const start = (rosterPage.value - 1) * rosterPageSize.value
  return filteredRosterRows.value.slice(start, start + rosterPageSize.value)
})
const rosterFilterText = computed(() => {
  if (!rosterStateFilter.value) return ''
  return G.gradingStateLabel(rosterStateFilter.value)
})
const submittedCount = computed(() => roster.value?.counts.submitted ?? 0)
const notSubmittedCount = computed(
  () => roster.value?.counts.not_submitted ?? 0,
)
const gradedCount = computed(() => roster.value?.counts.graded ?? 0)
const rosterNeedsReview = computed(
  () => roster.value?.counts.needs_review ?? 0,
)
/**
 * 「机器已判完」的人数。
 *
 * ★★ 四态模型里**没有**这一态，但它是老师最想知道的事实：
 *   扫描卷的填空/主观题必须人工录，所以 `DONE` 永远到不了 ——
 *   只看「已批改 0」会以为机器什么都没做（实际 783 题都判完了）。
 */
const autoDoneCount = computed(() => roster.value?.counts.auto_done ?? 0)
/**
 * 待批改人数（**学生维度**的聚合口径）。
 *
 * ★★ 为什么用它而不是 `pending_manual`：整份卷的「待批改」= 待自动批改
 *   ∪ 待人工批改。原来的状态条拿 `pending_manual` 出来写「待录分 N 人」，
 *   既是题目维度的词、又漏掉了还没跑自动批改的人 —— 于是同一份卷在作业
 *   详情叫「待批改」、在工作台叫「待录分」，两处数字还对不上。
 *   判据用后端算好的 `pending_grade`，前端不自己加（加漏一态不会报错）。
 */
const pendingGradeCount = computed(
  () => roster.value?.counts.pending_grade ?? 0,
)
const needsReviewStudents = computed(
  () => roster.value?.counts.needs_review_students ?? 0,
)

function clearRosterFilter(): void {
  rosterStateFilter.value = ''
  rosterPage.value = 1
}

function onRosterFilter(): void {
  rosterPage.value = 1
}

async function loadRoster(): Promise<void> {
  rosterLoading.value = true
  try {
    roster.value = await G.getRoster(id.value)
  } catch (e) {
    // 名单失败不该把整页打空：下面的进度/明细仍然可用
    roster.value = null
    console.warn('批改名单加载失败', e)
  } finally {
    rosterLoading.value = false
  }
}

/** 该生批改进度文案（规格 1.1：客观题 x/y · 待人工 n）。 */
function gradingStateLabel(row: G.GradingRosterRow): string {
  return row.grading_state_label ?? G.gradingStateLabel(row.grading_state)
}

function canAutoGrade(row: G.GradingRosterRow): boolean {
  return !!row.student_id && row.grading_state === 'PENDING_AUTO'
}

/** 单生自动批改。★ 后端接口就是单生的（一个学生数据异常不该拖垮全班）。 */
async function handleGradeOne(row: G.GradingRosterRow): Promise<void> {
  if (!row.student_id) {
    ElMessage.warning('该生还没有身份行，无法批改')
    return
  }
  if (!canAutoGrade(row)) {
    ElMessage.warning(row.grading_state === 'DONE'
      ? '该生已批改完成'
      : '该生当前没有待自动批改的客观题')
    return
  }
  gradingOne.value = row.row_id
  try {
    const r = await G.autoGrade(id.value, { student_ids: [row.student_id] })
    // ★ 手动批改后必须重新拉 roster：状态/统计立即更新
    await Promise.all([loadRoster(), refresh()])
    ElMessage.success(
      `已批改 ${row.student_name || row.student_no}：${r.graded} 题`,
    )
    if (r.needs_review) {
      ElMessage.warning(`其中 ${r.needs_review} 条机器不确定，需人工确认`)
    }
    if (r.recompute_failed?.length) {
      ElMessage.warning('学情重算未全部成功，掌握度可能暂缺')
    }
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '批改失败')
  } finally {
    gradingOne.value = null
  }
}

/** 查看详情：该生**全部题**（含未批的主观题）+ 扫描图/标注图。 */
async function openDetail(row: G.GradingRosterRow): Promise<void> {
  if (!row.student_id) return
  detailRow.value = row
  detailVisible.value = true
  detailLoading.value = true
  detailItems.value = []
  activeScanIndex.value = 0
  scanMode.value = 'annotated'
  try {
    detailItems.value = await G.getStudentItems(id.value, row.student_id)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '加载逐题详情失败')
  } finally {
    detailLoading.value = false
  }
  await loadDetailImages(row)
}

async function loadDetailImages(
  row: G.GradingRosterRow, forceAnnotated = false,
): Promise<void> {
  const pages = row.scan_pages ?? []
  if (forceAnnotated) {
    for (const p of pages) {
      const key = `annotated:${p.card_id}`
      const old = detailImages.value[key]
      if (old) URL.revokeObjectURL(old)
      delete detailImages.value[key]
    }
  }
  await Promise.all(pages.flatMap((p) => {
    const jobs: Promise<void>[] = []
    if (!detailImages.value[`display:${p.card_id}`]) {
      jobs.push((p.display_asset_id
        ? getAssetBlob(p.display_asset_id)
        : O.getCardDisplayBlob(p.card_id)
      ).then((b) => {
        detailImages.value[`display:${p.card_id}`] =
          URL.createObjectURL(b)
      }).catch(() => undefined))
    }
    if (!detailImages.value[`raw:${p.card_id}`]) {
      jobs.push(getAssetBlob(p.raw_asset_id).then((b) => {
        detailImages.value[`raw:${p.card_id}`] = URL.createObjectURL(b)
      }).catch(() => undefined))
    }
    if (!detailImages.value[`annotated:${p.card_id}`]) {
      jobs.push(O.getAnnotatedCardBlob(p.card_id).then((b) => {
        detailImages.value[`annotated:${p.card_id}`] =
          URL.createObjectURL(b)
      }).catch(() => undefined))
    }
    return jobs
  }))
}

const scanPages = computed(() => detailRow.value?.scan_pages ?? [])

function scanUrl(prefix: 'annotated' | 'display' | 'raw',
                  cardId: number): string {
  return detailImages.value[`${prefix}:${cardId}`] ?? ''
}

const activeScanUrl = computed(() => {
  const p = scanPages.value[activeScanIndex.value]
  if (!p) return ''
  return scanUrl(scanMode.value, p.card_id) || scanUrl('display', p.card_id)
})

const scanPreviewList = computed(() =>
  scanPages.value
    .map((p) => scanUrl(scanMode.value, p.card_id)
      || scanUrl('display', p.card_id))
    .filter(Boolean),
)

onBeforeUnmount(() => {
  for (const u of Object.values(detailImages.value)) URL.revokeObjectURL(u)
})

const STATUS_LABEL: Record<string, string> = {
  NOT_STARTED: '未开始',
  IN_PROGRESS: '作答中',
  SUBMITTED: '已交卷',
  SCANNED: '已扫描',
  ABSENT: '缺考',
  PARTIAL: '部分完成',
  GRADED: '已批改',
}
function statusLabel(row: G.GradingRosterRow): string {
  return row.status_label ?? STATUS_LABEL[row.status]
    ?? `未知状态（${row.status}）`
}

/** 来源小字：扫描 / 线上（空则 —）。 */
function sourceText(row: G.GradingRosterRow): string {
  const source =
    row.answer_source === 'SCAN'
      ? '扫描'
      : row.answer_source === 'ONLINE'
        ? '线上'
        : '—'
  return row.submitted_at ? `${source} · ${timeText(row.submitted_at)}` : source
}

/** 合并后的「状态」列：未交就是未交，已交才谈批改状态。 */
function rowStateLabel(row: G.GradingRosterRow): string {
  return row.submitted ? gradingStateLabel(row) : '未交'
}

function rowStateTone(
  row: G.GradingRosterRow,
): 'info' | 'warning' | 'success' | 'danger' | 'primary' {
  if (!row.submitted) return 'info'
  return (G.GRADING_STATE_TONE[row.grading_state] ?? 'info') as
    | 'info' | 'warning' | 'success' | 'danger'
}

/** 未交卷的行压低对比度（Element Plus 的行 class 钩子）。 */
function rosterRowClass({ row }: { row: G.GradingRosterRow }): string {
  return row.submitted ? '' : 'roster-row--idle'
}

/** 交卷时间显示（空则 —）。 */
function timeText(v: string | null): string {
  if (!v) return '—'
  return new Date(v).toLocaleString('zh-CN', { hour12: false })
}

onMounted(async () => {
  const sid = Number(route.query.student_id)
  if (sid) filterStudent.value = sid
  store.reset()
  await store.load(id.value)
  await Promise.all([store.loadStudents(), loadRoster()])
  await refresh()
  if (sid) {
    const row = rosterRows.value.find((r) => r.student_id === sid)
    if (row) await openDetail(row)
  }
})

/**
 * 批改全班（**只批已交卷的**）。
 *
 * ★★ 整批**一次提交**（2026-11-22 改）：后端 `run_auto_grade_batch`
 *   本来就是「逐生独立、单个学生失败不影响其余」的循环，前端再套一层
 *   逐生 HTTP 只是白等 —— 45 人 × (往返 + 0.5s 学情重算) ≈ 25 秒，
 *   而且中途关掉页面就只批了一半、界面还看不出批到谁。
 *   现在一次传全部 `student_ids`，由服务端跑同一份循环。
 *
 * ★ 失败的学生从 `failed[].student_id` 反查学号：接口返回的是 id，
 *   直接显示 `#12` 老师对不上人。
 *
 * ★★ 范围为什么是「已交卷」而不是「名单里所有人」：
 *   给未交卷的学生也批一遍，会给他们建出一批 0 分记录，
 *   成绩单上就出现大量**假的 0 分** —— 而老师需要的是
 *   「谁还没交」这个信息（名单视图里已经单独列了）。
 */
async function handleAutoGrade(): Promise<void> {
  const targets = rosterRows.value.filter(
    (r) => r.submitted && r.student_id
      && r.grading_state === 'PENDING_AUTO')
  if (!targets.length) {
    // ★ 用 pending_grade（学生维度总口径）而不是 pending_manual：
    //   提示语说的是「还有几个人要批」，那是整份卷的事，不是「几道题待录分」。
    const waiting = roster.value?.counts.pending_grade ?? 0
    const tip = waiting
      ? `没有待自动批改的客观题；还有 ${waiting} 人待批改`
      : '没有需要自动批改的学生'
    ElMessage.warning(tip)
    return
  }
  try {
    await ElMessageBox.confirm(
      `对 ${targets.length} 名**已交卷**的学生执行自动批改？\n` +
        '只批选择题与判断题；扫描卷的填空题和主观题需人工录分。\n' +
        '未交卷的学生不会产生记录。',
      '批改全班',
      { confirmButtonText: '开始批改', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  grading.value = true
  failMsg.value = ''
  const noOf = (sid?: number): string =>
    targets.find((t) => t.student_id === sid)?.student_no ?? `#${sid ?? '?'}`
  try {
    const r = await G.autoGrade(id.value, {
      student_ids: targets.map((t) => t.student_id as number),
    })
    // ★ 队列模式下返回的是「已受理」而不是汇总（计数一律 0），
    //   不能拿去当成绩宣布 —— 否则界面会说「批了 0 题」。
    if (r.queued) {
      ElMessage.success(
        `已提交后台批改（${targets.length} 人），可以关闭页面，回来再看结果`,
      )
      return
    }
    await Promise.all([loadRoster(), refresh()])
    const failed = r.failed ?? []
    if (failed.length) {
      failMsg.value =
        `${r.students ?? targets.length} 人中 ${failed.length} 人失败：` +
        failed
          .map((f) => `${noOf(f.student_id)}（${f.error}）`)
          .join('；')
      ElMessage.warning(`部分失败：${failed.length} 人`)
    } else {
      ElMessage.success(
        `已完成 ${r.students ?? targets.length} 人的批改：` +
          `判 ${r.graded} 题，${r.needs_review} 条机器不确定待复核`,
      )
    }
    if (r.recompute_failed?.length) {
      ElMessage.warning(
        `${r.recompute_failed.length} 人学情重算未成功，掌握度可能暂缺`,
      )
    }
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '批改失败')
  } finally {
    grading.value = false
  }
}

async function handleConfirmOne(row: G.ScoreRow): Promise<void> {
  try {
    await G.confirmScore(row.id, { modified: false, reason: '教师确认' })
    await refresh()
    ElMessage.success('已确认')
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '确认失败')
  }
}

/** 改分：先填新分，再以 `modified=true` 确认（会触发学情重算）。 */
async function handleModify(row: G.ScoreRow): Promise<void> {
  try {
    const { value } = await ElMessageBox.prompt(
      `第 ${row.seq} 题（满分 ${Number(row.max_score).toFixed(0)}）改分为：`,
      '教师改分',
      {
        inputValue: row.score,
        inputPattern: /^\d+(\.\d+)?$/,
        inputErrorMessage: '请输入数字',
        confirmButtonText: '保存',
        cancelButtonText: '取消',
      },
    )
    const v = Number(value)
    if (v < 0 || v > Number(row.max_score)) {
      ElMessage.warning(`分数需在 0 – ${Number(row.max_score).toFixed(0)} 之间`)
      return
    }
    // ★ 人工录分接口，然后用 modified=true 确认（触发重算）
    await G.manualScore(id.value, {
      student_id: row.student_id,
      paper_item_id: row.paper_item_id,
      score: v,
      reason: '教师改分',
    })
    await refresh()
    ElMessage.success('已改分（学情已重算）')
  } catch (e) {
    if (e === 'cancel' || e === 'close') return
    ElMessage.error(e instanceof Error ? e.message : '改分失败')
  }
}

/** 详情表里这道题是不是「整题（有小问）」。 */
function hasSubRow(row: G.GradingStudentItem): boolean {
  return (row.sub_questions?.length ?? 0) > 0
}

/**
 * 详情表「得分」列的补充说明。
 *
 * ★ 只给总分时提示「未按小问给分」：否则老师看到一个 6/10 会以为
 *   明细已经在了，学情却聚合不到任何小问。
 */
function scoreNote(row: G.GradingStudentItem): string {
  if (!hasSubRow(row)) return ''
  return Object.keys(row.sub_scores || {}).length ? '逐问' : '仅总分'
}

/** 详情表里的录分/改分（主观题、填空题、客观题都可用）。 */
async function handleManualItem(item: G.GradingStudentItem): Promise<void> {
  const row = detailRow.value
  if (!row?.student_id) return
  // ★ 整题（有小问）走逐问给分对话框：只给一个总分会让学情聚合不到小问。
  //   判据看 `sub_questions` 有没有内容，不看 `sub_scores`
  //   —— 后者在「只给过总分」时也是空对象。
  if ((item.sub_questions?.length ?? 0) > 0) {
    openSubDialog(item)
    return
  }
  try {
    const { value } = await ElMessageBox.prompt(
      `第 ${item.seq} 题（满分 ${Number(item.max_score).toFixed(0)}）录分：`,
      item.needs_manual ? '主观题录分' : '教师改分',
      {
        inputValue: item.score ?? '0',
        inputPattern: /^\d+(\.\d+)?$/,
        inputErrorMessage: '请输入数字',
        confirmButtonText: '保存',
        cancelButtonText: '取消',
      },
    )
    const v = Number(value)
    if (v < 0 || v > Number(item.max_score)) {
      ElMessage.warning(`分数需在 0 – ${Number(item.max_score).toFixed(0)} 之间`)
      return
    }
    await G.manualScore(id.value, {
      student_id: row.student_id,
      paper_item_id: item.paper_item_id,
      score: v,
      reason: item.needs_manual ? '主观题录分' : '教师改分',
    })
    await Promise.all([loadRoster(), refresh()])
    detailItems.value = await G.getStudentItems(id.value, row.student_id)
    await loadDetailImages(row, true)
    ElMessage.success('已保存，批改状态已更新')
  } catch (e) {
    if (e === 'cancel' || e === 'close') return
    ElMessage.error(e instanceof Error ? e.message : '录分失败')
  }
}

async function handleVoid(row: G.ScoreRow): Promise<void> {
  try {
    await ElMessageBox.confirm(`作废第 ${row.seq} 题的评分？`, '作废', {
      confirmButtonText: '作废',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  try {
    await G.voidScore(row.id, '教师作废')
    await refresh()
    ElMessage.success('已作废')
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '作废失败')
  }
}

const studentName = (sid: number): string =>
  store.students.find((s) => s.student_id === sid)?.student_name ?? `#${sid}`

function rosterActions(row: G.GradingRosterRow): RowAction[] {
  const out: RowAction[] = []
  if (row.grading_state === 'PENDING_AUTO') {
    out.push({
      key: 'grade',
      label: '批改',
      disabled: !row.submitted || !row.student_id,
    })
  } else if (row.grading_state === 'PENDING_MANUAL') {
    out.push({
      key: 'detail',
      label: '录分',
      disabled: !row.student_id,
    })
  } else {
    out.push({
      key: 'detail',
      label: '查看详情',
      disabled: !row.student_id,
    })
  }
  if (
    out[0]?.key === 'grade' &&
    row.student_id
  ) {
    out.push({ key: 'detail', label: '查看详情' })
  }
  return out
}

function onRosterAction(key: string, row: G.GradingRosterRow): void {
  if (key === 'grade') void handleGradeOne(row)
  if (key === 'detail') openDetail(row)
}

/** 手机卡片上只放一个动作：当前状态最该做的那件事（批改 / 录分 / 看详情） */
function primaryAction(row: G.GradingRosterRow): RowAction | undefined {
  return rosterActions(row)[0]
}

function onScoreAction(key: string, row: G.ScoreRow): void {
  if (key === 'modify') void handleModify(row)
  if (key === 'void') void handleVoid(row)
}

function onHeaderCommand(command: string): void {
  if (command === 'detail') {
    void router.push({ name: 'AssignmentDetail', params: { id: id.value } })
  } else if (command === 'review') {
    void router.push({ name: 'AssignmentReview', params: { id: id.value } })
  }
}
</script>

<template>
  <div v-loading="loading" class="zf-stack gw-grid">
    <PageHeader>
      <template #title>批改 · {{ store.detail?.title ?? '' }}</template>
      <template #desc>
        {{ store.detail?.classroom_name }} · {{ store.detail?.paper_title }}
      </template>
      <template #actions>
        <el-button @click="refresh">刷新</el-button>
        <el-dropdown trigger="click" @command="onHeaderCommand">
          <el-button>更多</el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="detail">
                返回作业详情
              </el-dropdown-item>
              <el-dropdown-item command="review">
                主观题阅卷
              </el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
        <el-button
          v-if="pendingAuto > 0"
          type="primary"
          :loading="grading"
          :disabled="!submittedCount"
          @click="handleAutoGrade"
        >
          批改全班 · {{ pendingAuto }} 人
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
    <el-alert
      v-if="failMsg"
      type="warning"
      :closable="false"
      show-icon
      title="部分学生批改失败"
      :description="failMsg"
    />

    <!-- ── ★ 学生名单（交卷情况 + 批改进度） ── -->
    <section class="zf-card gw-roster">
      <div class="zf-card__head">
        <h2 class="zf-card__title">学生名单</h2>
      </div>
      <div class="zf-card__body">
        <!-- ★ 状态条：交卷 / 批改分布放在同一行，筛选与总数靠右。
             原来五个 tag 挤在卡片标题行、筛选又单独占一行，扫一眼断成两截。 -->
        <div class="gw-bar">
          <span class="gw-chip is-ok">已交卷 {{ submittedCount }}</span>
          <span v-if="notSubmittedCount" class="gw-chip">未交 {{ notSubmittedCount }}</span>
          <!-- ★★ 「机器已判完 N 人」是这一行里最容易被漏掉的事实：
               扫描卷的填空/主观题必须人工录分，`DONE` 永远到不了，
               只有一个「已批改 0」可看 —— 老师会以为机器没干活。 -->
          <span v-if="autoDoneCount" class="gw-chip is-ok">
            机器已判完 {{ autoDoneCount }} 人
          </span>
          <span v-if="gradedCount" class="gw-chip is-ok">已批改 {{ gradedCount }} 人</span>
          <!-- ★★ 「待批改」是**学生维度**（整份卷），后面跟「人」；
               「待录分 / 待复核」是**题目维度**，后面跟「题」。
               单位写错等于把两个维度的数字混成一个 —— 老师第一次看到
               「待录分 4 人」会去找「哪 4 道题」，而它其实是 4 个人。 -->
          <span v-if="pendingGradeCount" class="gw-chip is-warn">
            待批改 {{ pendingGradeCount }} 人
          </span>
          <span v-if="rosterNeedsReview" class="gw-chip is-bad">
            待复核 {{ rosterNeedsReview }} 题
            <template v-if="needsReviewStudents">
              · {{ needsReviewStudents }} 人
            </template>
          </span>
          <div class="sp"></div>
          <el-select
            v-model="rosterStateFilter"
            clearable
            size="small"
            placeholder="按批改状态筛选"
            style="width: 168px"
            @change="onRosterFilter"
          >
            <el-option
              v-for="(l, v) in G.GRADING_STATE_LABEL"
              :key="v"
              :label="l"
              :value="v"
            />
          </el-select>
          <span class="zf-dim gw-count">共 {{ filteredRosterRows.length }} 人</span>
          <el-button
            v-if="rosterFilterText"
            size="small"
            text
            @click="clearRosterFilter"
          >
            清除
          </el-button>
        </div>
        <!-- ★ 手机端名单改卡片（2026-12-04）：
             390px 下表格要横向滚才能看到得分与状态，而「谁还没批、得几分」
             正是老师站在教室里最想一眼看到的两件事。 -->
        <ul class="gw-cards">
          <li
            v-for="row in pagedRosterRows"
            :key="row.student_id ?? row.student_no"
            class="gw-card"
          >
            <div class="gw-card__top">
              <div class="gw-card__who">
                <b>{{ row.student_name }}</b>
                <span>{{ row.student_no }}</span>
              </div>
              <div class="gw-card__score">
                <template v-if="row.total_score !== null">
                  <b>{{ row.total_score }}</b>
                  <small>分</small>
                </template>
                <small v-else class="gw-card__noscore">未出分</small>
              </div>
            </div>
            <div class="gw-card__mid">
              <el-tag size="small" :type="rowStateTone(row)" effect="light">
                {{ rowStateLabel(row) }}
              </el-tag>
              <!-- ★ 机器判 0/0（没有客观题可判）不显示：它只是噪音，
                   还会让人误以为「机器一道都没判」 -->
              <span
                v-if="row.submitted && row.auto_item_count"
                class="gw-card__fact"
              >
                机器 {{ row.scored_auto }}/{{ row.auto_item_count }}
              </span>
              <span v-if="row.needs_review" class="gw-card__fact is-bad">
                待复核 {{ row.needs_review }}
              </span>
              <span v-if="row.remaining_manual" class="gw-card__fact is-bad">
                待录分 {{ row.remaining_manual }} 题
              </span>
            </div>
            <div class="gw-card__foot">
              <span class="gw-card__src">{{ sourceText(row) }}</span>
              <el-button
                size="small"
                :type="primaryAction(row)?.key === 'grade' ? 'primary' : 'default'"
                :disabled="primaryAction(row)?.disabled"
                @click="primaryAction(row) && onRosterAction(primaryAction(row)!.key, row)"
              >
                {{ primaryAction(row)?.label ?? '详情' }}
              </el-button>
            </div>
          </li>
          <li v-if="!rosterLoading && !pagedRosterRows.length" class="gw-card is-empty">
            名单里还没有学生
          </li>
        </ul>
        <el-table
          v-loading="rosterLoading"
          :data="pagedRosterRows"
          size="default"
          max-height="560"
          class="gw-table"
          :row-class-name="rosterRowClass"
        >
          <el-table-column prop="student_no" label="学号" width="110" />
          <!-- ★ 姓名副行只留来源：交卷时间单独成列（让表格铺满卡片宽度） -->
          <el-table-column label="姓名" width="140">
            <template #default="{ row }">
              <div class="gw-name">{{ row.student_name }}</div>
              <div class="gw-sub">{{ sourceText(row) }}</div>
            </template>
          </el-table-column>
          <!-- ★ 状态与批改状态合并为一列：未交显示「未交」，已交显示批改状态。
               两列并排时，「已交卷 / 待人工批改」看起来像两条互相矛盾的结论。
               ★★ 四态模型保持不变（用户 2026-11-22 明确要求）：
                  「客观题批完了、等录分」不做成第五态，而是靠右侧
                  「机器判 x/y」+「待复核 n」两列把事实摆出来。 -->
          <el-table-column label="状态" width="110">
            <template #default="{ row }">
              <el-tag size="small" :type="rowStateTone(row)" effect="light">
                {{ rowStateLabel(row) }}
              </el-tag>
            </template>
          </el-table-column>
          <!-- ★★ 「机器判」而不是「客观题」（2026-11-22）：
               这一列的本质是「机器能判的题里，已经判了几道」。
               写成「客观题」时 29/29 与旁边「待人工 27 题」看着像矛盾，
               其实是两件事：机器判完 29 道客观题，另有 27 道要人录。
               ★ 分子是**机器落分**的题数，`needs_review` 的题也算判过
                 （机器给了 0 分但标了「不确定」），它单独在下一列显示。 -->
          <el-table-column label="机器判" width="96">
            <template #default="{ row }">
              <span
                v-if="row.submitted"
                class="gw-num"
                :title="`机器能判 ${row.auto_item_count} 题，已判 ${row.scored_auto} 题`"
              >
                {{ row.scored_auto }}/{{ row.auto_item_count }}
              </span>
              <span v-else class="zf-dim">—</span>
            </template>
          </el-table-column>
          <!-- ★★ 新增（2026-11-22）：该生有多少条「机器判不准」。
               没有这一列，「待录分」和「待复核」在名单上长得一样，
               而前者要老师逐题录分、后者只要核一眼 AI 认的字。 -->
          <el-table-column label="待复核" width="88">
            <template #default="{ row }">
              <span
                v-if="row.submitted && row.needs_review"
                class="gw-num is-bad"
                :title="`${row.needs_review} 条机器判不准，需逐条核对`"
              >
                {{ row.needs_review }} 题
              </span>
              <span v-else-if="row.submitted" class="zf-dim">0</span>
              <span v-else class="zf-dim">—</span>
            </template>
          </el-table-column>
          <!-- ★★ 术语口径（2026-12-04 定稿，全站只此一份）：
                 · 学生维度（整份卷，单位「人」）：待批改 / 待自动批改 / 待人工批改 / 已批改
                 · 题目维度（一条作答，单位「题」）：未出分 / 机器已判 / 待复核 / 待录分 / 已录分
               本列是**题目维度**，所以叫「待录分」；状态条的「待批改」是
               **学生维度**。两者不能互换：原来状态条写「待录分 N 人」，
               词是题的、单位是人的，老师会去找「哪 N 道题」。 -->
          <el-table-column label="待录分" width="88">
            <template #default="{ row }">
              <span
                v-if="row.submitted && row.remaining_manual"
                class="gw-num is-bad"
                :title="`${row.remaining_manual} 道填空/主观题要人工录分`"
              >
                {{ row.remaining_manual }} 题
              </span>
              <span v-else class="zf-dim">—</span>
            </template>
          </el-table-column>
          <el-table-column label="得分" width="80">
            <template #default="{ row }">
              <b v-if="row.total_score !== null" class="gw-score">
                {{ row.total_score }}
              </b>
              <span v-else class="zf-dim">—</span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="132" fixed="right">
            <template #default="{ row }">
              <RowActions
                :items="rosterActions(row)"
                @action="onRosterAction($event, row)"
              />
            </template>
          </el-table-column>
          <template #empty>
            <EmptyState
              v-if="!rosterLoading"
              text="名单里还没有学生"
            />
          </template>
        </el-table>
        <div class="roster-pager">
          <el-pagination
            v-model:current-page="rosterPage"
            v-model:page-size="rosterPageSize"
            :total="filteredRosterRows.length"
            :page-sizes="[20, 50, 100]"
            layout="total, sizes, prev, pager, next"
            background
            small
          />
        </div>
      </div>
    </section>

    <!-- ── 进度 ── -->
    <section
      v-if="progress && progress.total > 0"
      class="zf-card gw-progress"
    >
      <div class="zf-card__head">
        <h2 class="zf-card__title">批改进度</h2>
        <!-- ★★ 单位必须写出来（2026-12-03）：「12 / 12」没有单位时，
             老师会当成 12 个学生都批完了。而这个数是**评分条数**（人×题）：
             45 人的班、每份 12 道题，满分是 540，不是 45。
             同一屏上方的名单是「人」口径（已交卷 1 人），两个口径并列
             且都不标单位，必然被读成一个意思。
             ★ 这条是已知缺陷的老账：`progress().done/total` 一直是题口径。 -->
        <span class="zf-dim" style="font-size: var(--zf-text-xs)">
          {{ progress.done }} / {{ progress.total }} 道评分
        </span>
      </div>
      <div class="zf-card__body">
        <el-progress
          :percentage="progressPct"
          :stroke-width="10"
          :show-text="false"
        />
        <div class="statgrid">
          <div>
            <div class="n">{{ progress.total }}</div>
            <!-- ★「评分总数」读不出是题还是人，补成「条（人×题）」。 -->
            <div class="l">评分条数（人×题）</div>
          </div>
          <div>
            <div class="n ok">{{ progress.done }}</div>
            <!-- ★ 这里是**条**口径（人×题），不是整份卷：写「已批改」会与
                 名单状态里的「已批改 N 人」撞词，两个数字还差着人数倍。 -->
            <div class="l">已出分</div>
          </div>
          <div>
            <div class="n warn">{{ progress.needs_review }}</div>
            <div class="l">待复核</div>
          </div>
          <div>
            <div class="n">{{ machineJudged }}</div>
            <div class="l">机器已判</div>
          </div>
        </div>
      </div>
    </section>

    <!-- ── 待复核队列（题目维度：机器判不准、要人核一眼的题） ── -->
    <section v-if="queue && queue.count" class="zf-card gw-queue">
      <div class="zf-card__head">
        <h2 class="zf-card__title">待复核</h2>
        <el-tag v-if="queue.count" type="warning" size="small">
          {{ queue.count }} 条
        </el-tag>
        <el-tag v-else type="success" size="small">已清空</el-tag>
      </div>
      <div class="zf-card__body">
        <!-- ★ 这段文案必须留（措辞随「批量确认」下线改过一次）：
             没有它，老师会以为「机器判过 = 都算数」，而这一列恰恰是
             机器**自己拿不准**的那些，必须逐条看或改分。 -->
        <el-table v-if="queue.items.length" :data="queue.items" size="small">
          <el-table-column label="学生" width="110">
            <template #default="{ row }">
              {{ row.student_name || studentName(row.student_id) }}
            </template>
          </el-table-column>
          <el-table-column prop="seq" label="题号" width="64" />
          <el-table-column label="题型" width="120">
            <template #default="{ row }">
              {{ G.questionTypeLabel(row.question_type) }}
            </template>
          </el-table-column>
          <el-table-column label="得分" width="110">
            <template #default="{ row }">{{ G.scoreText(row) }}</template>
          </el-table-column>
          <el-table-column label="置信度" width="92">
            <template #default="{ row }">
              {{ Number(row.confidence).toFixed(3) }}
            </template>
          </el-table-column>
          <el-table-column label="判分说明" min-width="220">
            <template #default="{ row }">
              <span class="zf-dim" style="font-size: var(--zf-text-xs)">
                {{ (row.deduction_reasons || []).map(G.reasonText).join('；') || '—' }}
              </span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="150">
            <template #default="{ row }">
              <el-button size="small" text type="primary" @click="handleConfirmOne(row)">
                确认
              </el-button>
              <el-button size="small" text @click="handleModify(row)">改分</el-button>
            </template>
          </el-table-column>
        </el-table>
        <EmptyState v-else text="没有需要人工确认的评分" />
      </div>
    </section>

    <!-- ── 评分明细 ── -->
    <section class="zf-card gw-scores">
      <div class="zf-card__head">
        <h2 class="zf-card__title">评分明细</h2>
        <div class="zf-row">
          <el-select
            v-model="filterState"
            clearable
            size="small"
            placeholder="全部状态"
            style="width: 150px"
          >
            <el-option
              v-for="(l, v) in G.SCORE_STATE_LABEL"
              :key="v"
              :label="l"
              :value="v"
            />
          </el-select>
          <el-select
            v-model="filterStudent"
            clearable
            filterable
            size="small"
            placeholder="全部学生"
            style="width: 150px"
          >
            <el-option
              v-for="s in store.students"
              :key="s.student_id"
              :label="`${s.student_no} ${s.student_name}`"
              :value="s.student_id"
            />
          </el-select>
          <span class="zf-dim" style="font-size: var(--zf-text-xs)">
            显示 {{ shown.length }} / {{ scores.length }}
          </span>
        </div>
      </div>
      <div class="zf-card__body">
        <el-table :data="shown" size="small" max-height="560">
          <el-table-column label="学生" width="96" show-overflow-tooltip>
            <template #default="{ row }">
              {{ row.student_name || studentName(row.student_id) }}
            </template>
          </el-table-column>
          <el-table-column prop="seq" label="题号" width="54" />
          <el-table-column label="题型" width="90">
            <template #default="{ row }">
              {{ G.questionTypeLabel(row.question_type) }}
            </template>
          </el-table-column>
          <el-table-column label="得分" width="94">
            <template #default="{ row }">{{ G.scoreText(row) }}</template>
          </el-table-column>
          <el-table-column label="对错" width="60">
            <template #default="{ row }">
              <el-tag
                v-if="row.is_correct === true"
                size="small"
                type="success"
              >
                对
              </el-tag>
              <el-tag
                v-else-if="row.is_correct === false"
                size="small"
                type="danger"
              >
                错
              </el-tag>
              <span v-else class="zf-dim">—</span>
            </template>
          </el-table-column>
          <el-table-column label="状态" width="108">
            <template #default="{ row }">
              <el-tag size="small" :type="G.SCORE_STATE_TONE[row.state]">
                {{ row.state_label || G.scoreStateLabel(row.state) }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="判分说明" min-width="160">
            <template #default="{ row }">
              <span class="zf-dim score-reason">
                {{ (row.deduction_reasons || []).map(G.reasonText).join('；') || '—' }}
              </span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="116">
            <template #default="{ row }">
              <RowActions
                :items="[
                  { key: 'modify', label: '改分', disabled: row.state === 'VOID' },
                  { key: 'void', label: '作废', danger: true, disabled: row.state === 'VOID' },
                ]"
                @action="onScoreAction($event, row)"
              />
            </template>
          </el-table-column>
          <template #empty>
            <EmptyState
              v-if="!loading"
              text="还没有评分记录"
            />
          </template>
        </el-table>
      </div>
    </section>

    <!-- ── ★ 单生详情（逐题全量 + 扫描图/标注图） ── -->
    <el-dialog
      v-model="detailVisible"
      :title="`批改详情 · ${detailRow?.student_no ?? ''} ${detailRow?.student_name ?? ''}`"
      width="min(1000px, 90vw)"
      top="5vh"
      class="grading-detail-dialog"
    >
      <div v-if="detailRow" class="detail-head">
        <span>状态：<b>{{ statusLabel(detailRow) }}</b></span>
        <span>批改状态：<b>{{ gradingStateLabel(detailRow) }}</b></span>
        <span>交卷：{{ timeText(detailRow.submitted_at) }}</span>
        <span>得分：<b>{{ detailRow.total_score ?? '—' }}</b></span>
        <span>
          客观题：{{ detailRow.scored_auto }} / {{ detailRow.auto_item_count }}
          · 待人工 {{ detailRow.remaining_manual }}
        </span>
      </div>
      <div class="detail-body">
        <aside v-if="scanPages.length" class="scan-pane">
          <div class="scan-toolbar">
            <el-radio-group v-model="scanMode" size="small">
              <el-radio-button value="annotated">标注</el-radio-button>
              <el-radio-button value="display">校正</el-radio-button>
              <el-radio-button value="raw">原图</el-radio-button>
            </el-radio-group>
          </div>
          <div class="scan-main">
            <ScanImageViewer
              v-if="activeScanUrl"
              :src="activeScanUrl"
              :preview-list="scanPreviewList"
              :initial-index="activeScanIndex"
              alt="扫描答题卡"
            />
            <div v-else class="zf-dim scan-empty">扫描图加载中…</div>
            <div class="scan-page-tabs">
              <el-button
                v-for="(p, i) in scanPages"
                :key="p.card_id"
                size="small"
                :type="i === activeScanIndex ? 'primary' : 'default'"
                @click="activeScanIndex = i"
              >
                第 {{ p.page_no ?? i + 1 }} 页
                <span v-if="p.status_label" class="zf-dim">
                  · {{ p.status_label }}
                </span>
              </el-button>
            </div>
            <div class="scan-legend" aria-label="标注图颜色">
              <span><i class="is-ok" />正确</span>
              <span><i class="is-bad" />错误</span>
              <span class="zf-dim">未作答不标</span>
            </div>
          </div>
        </aside>
        <section class="score-pane">
          <!-- ★ 无扫描图时不占左栏：线上作答没有原图可对照，
               留一列空白只会把右侧评分表挤到必须横向滚动。 -->
          <div v-if="!scanPages.length" class="scan-none">
            线上作答 · 无扫描图
          </div>
          <el-table
            v-loading="detailLoading"
            :data="detailItems"
            size="small"
            max-height="55vh"
          >
            <el-table-column prop="seq" label="题号" width="58" fixed="left" />
            <el-table-column label="题型" width="96">
              <template #default="{ row }">
                {{ row.question_type_label || G.questionTypeLabel(row.question_type) }}
              </template>
            </el-table-column>
            <el-table-column label="学生答案" min-width="150">
              <template #default="{ row }">
                <!-- ★ 识别存疑题的作答记录可能根本写不出来（浅涂/漏涂），
                     此时若显示「未作答」，老师会以为学生没答——
                     这正是需求 1 里要分开的两种情形。 -->
                <span
                  class="detail-ans"
                  :class="{
                    'is-wrong': row.is_correct === false,
                    'is-correct': row.is_correct === true,
                    'is-uncertain': row.method === 'OMR_UNCERTAIN',
                  }"
                >
                  {{ row.student_answer
                    || (row.method === 'OMR_UNCERTAIN' ? '（涂点未识别清楚）' : '（未作答）') }}
                </span>
              </template>
            </el-table-column>
            <el-table-column label="正确答案" min-width="120">
              <template #default="{ row }">
                <span class="detail-ans detail-ans--std">
                  {{ row.correct_answer || '—' }}
                </span>
              </template>
            </el-table-column>
            <el-table-column label="得分" width="112">
              <template #default="{ row }">
                <b v-if="row.score !== null">{{ row.score }}</b>
                <span v-else class="zf-dim">未录</span>
                <span class="zf-dim"> / {{ Number(row.max_score).toFixed(0) }}</span>
                <div v-if="scoreNote(row)" class="zf-dim detail-score-note">
                  {{ scoreNote(row) }}
                </div>
              </template>
            </el-table-column>
            <el-table-column label="状态" width="112">
              <template #default="{ row }">
                <el-tag
                  v-if="row.method === 'OMR_UNCERTAIN'"
                  size="small"
                  type="warning"
                  effect="plain"
                >
                  识别存疑
                </el-tag>
                <el-tag v-else size="small" :type="G.SCORE_STATE_TONE[row.state]">
                  {{ row.state_label || G.scoreStateLabel(row.state) }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column label="判分说明" min-width="160">
              <template #default="{ row }">
                <span class="zf-dim" style="font-size: var(--zf-text-xs)">
                  {{ (row.deduction_reasons || []).map(G.reasonText).join('；') || '—' }}
                </span>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="96" fixed="right">
              <template #default="{ row }">
                <el-button
                  size="small"
                  text
                  type="primary"
                  @click="handleManualItem(row)"
                >
                  {{ hasSubRow(row)
                    ? (Object.keys(row.sub_scores || {}).length ? '改各问' : '逐问给分')
                    : (row.needs_manual || row.score === null ? '录分' : '改分') }}
                </el-button>
              </template>
            </el-table-column>
            <template #empty>
              <EmptyState
                v-if="!detailLoading"
                text="这名学生还没有可显示的题目"
              />
            </template>
          </el-table>
        </section>
      </div>
      <template #footer>
        <el-button @click="detailVisible = false">关闭</el-button>
      </template>
    </el-dialog>

    <!-- ★★ 整题逐问给分（按人批这边的入口） -->
    <el-dialog
      v-model="subDialogVisible"
      :title="`第 ${subDialogItem?.seq ?? ''} 题 · 逐问给分`"
      width="720px"
      append-to-body
      :close-on-click-modal="false"
    >
      <div v-if="subDialogItem" class="subs">
        <div class="subs__head">
          <span class="subs__title">
            共 {{ subList.length }} 问 · 合计
            <b>{{ round1(subSum) }}</b> / {{ Number(subDialogItem.max_score).toFixed(0) }} 分
          </span>
          <span class="subs__tools">
            <el-button size="small" text @click="fillSubs('full')">各问满分</el-button>
            <el-button size="small" text @click="fillSubs('zero')">各问 0 分</el-button>
          </span>
        </div>
        <div
          v-for="q in subList"
          :key="q.no"
          class="subs__row"
          :class="{ 'is-missing': subMissing.includes(q.no) }"
        >
          <span class="subs__no">({{ q.no }})</span>
          <div class="subs__body">
            <div class="subs__meta">
              {{ q.type_label }} · {{ Number(q.score).toFixed(0) }} 分
            </div>
            <div v-if="q.stem_text" class="subs__stem">{{ q.stem_text }}</div>
            <div class="subs__ans">
              <span class="zf-dim">参考答案：</span>{{ q.answer_text || '—' }}
            </div>
            <div class="subs__ans">
              <span class="zf-dim">学生作答：</span>{{ q.student_answer || '（未作答）' }}
            </div>
          </div>
          <el-input-number
            v-model="subInputs[q.no]"
            :min="0"
            :max="Number(q.score)"
            :step="0.5"
            :precision="1"
            controls-position="right"
            size="small"
            placeholder="未给分"
            class="subs__input"
          />
        </div>
      </div>
      <template #footer>
        <el-button @click="subDialogVisible = false">取消</el-button>
        <el-button
          type="primary"
          :loading="subDialogSaving"
          @click="saveSubScores"
        >
          保存
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.gw-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 300px;
  gap: var(--zf-space-4);
  align-items: start;
}
.gw-grid > * {
  min-width: 0;
}
.gw-grid > .zf-page-head,
.gw-grid > .el-alert {
  grid-column: 1 / -1;
}
.gw-roster,
.gw-scores {
  grid-column: 1;
}
.gw-progress,
.gw-queue {
  grid-column: 2;
}
@media (max-width: 1280px) {
  .gw-grid {
    display: flex;
    flex-direction: column;
  }
}
.statgrid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(96px, 1fr));
  gap: var(--zf-space-3);
  margin-top: var(--zf-space-3);
}
.statgrid .n {
  font-size: var(--zf-text-lg);
  font-weight: var(--zf-weight-semibold);
  font-variant-numeric: tabular-nums;
}
.statgrid .n.ok {
  color: var(--zf-success);
}
.statgrid .n.warn {
  color: var(--zf-warning);
}
.statgrid .l {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}

/* ════ 学生名单：状态条 + 紧凑行 ════ */
.gw-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: var(--zf-space-3);
}
.gw-chip {
  display: inline-block;
  padding: 2px 10px;
  border-radius: 999px;
  font-size: var(--zf-text-xs);
  background: var(--zf-bg-subtle);
  color: var(--zf-text-secondary);
  font-variant-numeric: tabular-nums;
}
.gw-chip.is-ok {
  background: var(--zf-success-bg, #e8f5ec);
  color: var(--zf-success, #2f7d4f);
}
.gw-chip.is-warn {
  background: var(--zf-warning-bg, #fdf3e2);
  color: var(--zf-warning, #9a6208);
}
.gw-chip.is-bad {
  background: var(--zf-danger-bg, #fdecec);
  color: var(--zf-danger, #c0392b);
}
.gw-count {
  font-size: var(--zf-text-xs);
}
.gw-name {
  font-size: var(--zf-text-sm);
  color: var(--zf-text-primary);
  line-height: 1.4;
}
.gw-sub {
  font-size: 11px;
  color: var(--zf-text-tertiary);
  line-height: 1.4;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.gw-num {
  font-variant-numeric: tabular-nums;
  font-size: var(--zf-text-sm);
}
.gw-num.is-bad {
  color: var(--zf-danger, #c0392b);
}
.gw-score {
  font-size: var(--zf-text-base);
  font-variant-numeric: tabular-nums;
}
.gw-table :deep(.el-table__row td.el-table__cell) {
  padding: 7px 0;
}
.score-reason {
  font-size: var(--zf-text-xs);
}

.roster-pager {
  display: flex;
  justify-content: flex-end;
  padding-top: var(--zf-space-3);
}
/* 详情弹窗：1000px / top 5vh / 高度不超过 90vh */
:deep(.grading-detail-dialog) {
  width: 90vw !important;
  max-width: 1000px;
  max-height: 90vh;
  display: flex;
  flex-direction: column;
  margin-bottom: 0;
}
:deep(.grading-detail-dialog .el-dialog__body) {
  flex: none;
  /* ★ 不再写死 90vh-150px：只有两道题时那是近 500px 的空白。
     改成「按内容，最多 90vh」，滚动仍留在表内（表格 max-height）。 */
  height: auto;
  max-height: calc(90vh - 150px);
  min-height: 0;
  overflow: auto;
  box-sizing: border-box;
}
.detail-body {
  display: flex;
  gap: var(--zf-space-4);
  align-items: stretch;
  height: auto;
  min-height: 0;
}
.scan-pane {
  width: 320px;
  flex: none;
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-height: 0;
}
.scan-toolbar { flex: none; }
.scan-main {
  flex: 1;
  max-height: 52vh;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.scan-main :deep(.viewer-shell) {
  flex: 1;
  min-height: 0;
}
@media (max-width: 768px) {
  :deep(.grading-detail-dialog) { width: 96vw !important; }
  :deep(.grading-detail-dialog .el-dialog__body) { height: 75vh; }
  .detail-body { flex-direction: column; }
  .scan-pane { width: 100%; height: 40vh; }
}

/* ── 手机名单卡片（2026-12-04）─────────────────────────────
   ★ 只在 ≤720px 出现：桌面/平板上八列表格更快扫读，不需要卡片。
   ★ 顺序按「老师最想先看到的」排：姓名 → 得分 → 状态 → 待办 → 动作。 */
.gw-cards { display: none; }

@media (max-width: 720px) {
  .gw-table { display: none; }
  .roster-pager { padding-left: 0; padding-right: 0; }
  /* 手机上「每页 20 条」与总条数占掉半行，翻页键才是要点的 */
  .roster-pager :deep(.el-pagination__sizes),
  .roster-pager :deep(.el-pagination__total) { display: none; }

  .gw-cards {
    display: grid;
    gap: 8px;
    margin: 0;
    padding: 0;
    list-style: none;
  }
  .gw-card {
    display: grid;
    gap: 8px;
    padding: 12px 14px;
    border: 1px solid var(--zf-border-subtle);
    border-radius: var(--zf-radius-md);
    background: var(--zf-bg-surface);
  }
  .gw-card.is-empty {
    color: var(--zf-text-tertiary);
    font-size: var(--zf-text-sm);
    text-align: center;
  }
  .gw-card__top {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: var(--zf-space-3);
  }
  .gw-card__who {
    display: grid;
    gap: 2px;
    min-width: 0;
  }
  .gw-card__who b {
    font-size: var(--zf-text-md);
    font-weight: var(--zf-weight-semibold);
    color: var(--zf-text-primary);
  }
  .gw-card__who span {
    color: var(--zf-text-tertiary);
    font-size: var(--zf-text-xs);
    font-variant-numeric: tabular-nums;
  }
  .gw-card__score {
    flex: none;
    display: flex;
    align-items: baseline;
    gap: 2px;
  }
  .gw-card__score b {
    font-size: var(--zf-text-xl);
    font-variant-numeric: tabular-nums;
    color: var(--zf-text-primary);
  }
  /* 未出分不做成一个大破折号：那是「0 分」的视觉近亲 */
  .gw-card__noscore { color: var(--zf-text-tertiary); }
  .gw-card__score small {
    color: var(--zf-text-tertiary);
    font-size: var(--zf-text-xs);
  }
  .gw-card__mid {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
  }
  .gw-card__fact {
    color: var(--zf-text-secondary);
    font-size: var(--zf-text-xs);
    font-variant-numeric: tabular-nums;
  }
  .gw-card__fact.is-bad { color: var(--zf-danger); }
  .gw-card__foot {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--zf-space-3);
    padding-top: 8px;
    border-top: 1px dashed var(--zf-border-subtle);
  }
  .gw-card__src {
    color: var(--zf-text-tertiary);
    font-size: var(--zf-text-xs);
  }
}
.scan-page-tabs {
  flex: none;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.scan-legend {
  flex: none;
  display: flex;
  align-items: center;
  gap: var(--zf-space-3);
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}
.scan-legend span {
  display: inline-flex;
  align-items: center;
  gap: var(--zf-space-1);
}
.scan-legend i {
  width: 8px;
  height: 8px;
  border-radius: 50%;
}
.scan-legend .is-ok {
  background: var(--zf-success);
}
.scan-legend .is-bad {
  background: var(--zf-danger);
}
.scan-empty {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  border: 1px dashed var(--zf-border-subtle);
}
.score-pane {
  flex: 1;
  min-width: 0;
  min-height: 0;
}
/* 线上作答：没有原图可对照，用一行说明代替整列空白 */
.scan-none {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
  padding: 0 0 var(--zf-space-2);
}
:deep(.roster-row--idle) {  color: var(--zf-text-secondary);
}
.detail-head {
  display: flex;
  flex-wrap: wrap;
  gap: 6px var(--zf-space-4);
  margin-bottom: var(--zf-space-3);
  padding: 8px 12px;
  background: var(--zf-bg-subtle);
  border-radius: var(--zf-radius-md, 8px);
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
}
.detail-ans {
  font-family: var(--zf-font-mono, ui-monospace, monospace);
  word-break: break-all;
}
/* 学生答案：错→红、对→绿（与标注图同一套语义色） */
.detail-ans.is-wrong {
  color: var(--zf-danger);
  font-weight: 600;
}
.detail-ans.is-correct {
  color: var(--zf-success);
}
/* 正确答案列：始终用成功色，与「学生答错的红」形成对照 */
.detail-ans--std {
  color: var(--zf-success);
}
/* 识别存疑：不是学生答错，也不是没答——用警示色，别用红 */
.detail-ans.is-uncertain {
  color: var(--zf-warning, #d98600);
  font-style: italic;
  font-weight: 500;
}

/* ── 整题逐问给分 ──
   ★ 列宽 `auto minmax(0, 1fr) auto`：中间列必须能收缩，
     否则长题干（作图题常有整段材料）会把输入框挤出对话框。
   ★ 不用 `justify-content: center` —— 溢出时居中会把左端推到
     滚不到的位置（座位表那次踩过，V-136）。 */
.subs {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
  max-height: 62vh;
  overflow-y: auto;
}
.subs__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-3);
  flex-wrap: wrap;
  padding-bottom: var(--zf-space-2);
  border-bottom: 1px solid var(--zf-border-subtle);
}
.subs__title {
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
}
.subs__title b {
  color: var(--zf-text-primary);
}
.subs__row {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  gap: var(--zf-space-3);
  align-items: start;
  padding: var(--zf-space-2) 0;
  border-bottom: 1px dashed var(--zf-border-subtle);
}
.subs__row.is-missing {
  /* 漏填：整行淡淡标一下，不弹错误——老师边填边看才知道还差哪一问 */
  background: color-mix(in srgb, var(--zf-warning, #d98600) 8%, transparent);
}
.subs__no {
  font-weight: 600;
  color: var(--zf-text-secondary);
  padding-top: 2px;
}
.subs__body {
  min-width: 0;
}
.subs__meta {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}
.subs__stem {
  margin: 2px 0;
  font-size: var(--zf-text-sm);
  white-space: pre-wrap;
  word-break: break-word;
}
.subs__ans {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-primary);
  white-space: pre-wrap;
  word-break: break-word;
}
.subs__input {
  width: 108px;
}
/* 得分列下方的「逐问 / 仅总分」小字 */
.detail-score-note {
  font-size: var(--zf-text-xs);
  line-height: 1.1;
}
</style>
