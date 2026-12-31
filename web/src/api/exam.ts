/**
 * 真题库（`/api/v1/exams/`）。
 *
 * ★ 这里只放**读**：考点画像与命题规范。真题的录入是另一条动线
 *   （按卷录、逐题录），等它对上老师的实际录入节奏再做界面，
 *   先把「看」这一步打通 —— 看不见统计，录进来也没人用。
 */

import { http } from './http'

/** 一个知识点在课程里的热度行 */
export interface ExamNodeHeat {
  node_id: number
  name: string
  code: string
  /** 已考次数（一道题挂多个点时，每个点各算一次） */
  total: number
  last_year: number | null
  top_level: string | null
  top_level_label: string
  level_distribution: Record<string, number>
  figure: { with_figure: number; ratio: number }
  /** 该点下「没标认知层级」的题数 */
  untagged_level: number
}

export interface ExamHeat {
  scope: {
    /** `false` = 含未校卷。界面必须显示出来，否则口径只有后端知道 */
    verified_only: boolean
    course_id: number | null
    items: number
  }
  node_count: number
  /** 本课程还没归知识点的真题数（它们不进任何点的画像） */
  unassigned_items: number
  nodes: ExamNodeHeat[]
}

/** 单个知识点的考点画像 */
export interface ExamNodeProfile {
  node: { id: number; name: string; code: string; course_id: number | null }
  scope: { verified_only: boolean; course_id: number | null; items: number }
  total: number
  years: {
    first: number | null
    last: number | null
    spanned: number
    by_year: Record<string, number>
  }
  recent: { from: number | null; to: number | null; count: number; by_year: Record<string, number> }
  previous: { from: number | null; to: number | null; count: number }
  /** `UP` / `FLAT` / `DOWN` / `NEW` / `UNKNOWN` */
  trend: string
  trend_note: string
  level_distribution: Record<string, number>
  level_display: Record<string, string>
  unlabeled_level: number
  type_distribution: Record<string, number>
  type_display: Record<string, string>
  figure: { with_figure: number; ratio: number; hot: boolean }
  unassigned_items: number | null
  top_level: string | null
  top_type: string | null
  /** 规则生成的出题建议，每一句都能在字段里核到出处 */
  hint: string
}

export interface ExamSpec {
  course_id: number
  rules: Record<string, unknown>
  is_default: boolean
  derived_from: Record<string, unknown>
  updated_at: string | null
  updated_by: string
}

export async function getCourseHeat(
  courseId: number,
  verifiedOnly = true,
): Promise<ExamHeat> {
  return http.get<ExamHeat>('/api/v1/exams/profile/nodes/', {
    course_id: courseId,
    ...(verifiedOnly ? {} : { verified: 0 }),
  })
}

export async function getNodeProfile(
  nodeId: number,
  courseId?: number,
  verifiedOnly = true,
): Promise<ExamNodeProfile> {
  return http.get<ExamNodeProfile>(`/api/v1/exams/profile/nodes/${nodeId}/`, {
    ...(courseId ? { course_id: courseId } : {}),
    ...(verifiedOnly ? {} : { verified: 0 }),
  })
}

export async function getExamSpec(courseId: number): Promise<ExamSpec> {
  return http.get<ExamSpec>(`/api/v1/exams/specs/${courseId}/`)
}

export async function saveExamSpec(
  courseId: number,
  rules: Record<string, unknown>,
  derivedFrom?: Record<string, unknown>,
): Promise<ExamSpec> {
  return http.put<ExamSpec>(`/api/v1/exams/specs/${courseId}/`, {
    rules,
    ...(derivedFrom ? { derived_from: derivedFrom } : {}),
  })
}

export async function resetExamSpec(courseId: number): Promise<ExamSpec> {
  return http.post<ExamSpec>(`/api/v1/exams/specs/${courseId}/reset/`, {})
}

// ══════════════════════════════════════════════════════════════
//  录入（P0-5 框选录入用）
// ══════════════════════════════════════════════════════════════
//
// ★ 上面那一段只有「读」。录入动线要建卷、建题、改题，所以这一段是写。
//   两段放同一个文件，因为它们**共用同一套字段口径**：
//   选项键名是 `text` 而不是题库的 `content_text`，
//   难度是卷面系数 `difficulty_p` 而不是 1–5 档 `difficulty`。
//   分开两个文件的话，这两处口径迟早会被抄错一份（而抄错不报错）。

/** 真题卷 */
export interface ExamPaper {
  id: number
  course_id: number
  course_name: string
  folder_id?: number | null
  folder_name?: string
  title: string
  exam_type: string
  exam_type_display: string
  year: number | null
  region: string
  /** 卷面题数（老师填的，标「已校」时用来对账） */
  item_count: number | null
  /** 已录题数（后端现算） */
  recorded_count: number
  /** AI 学习标杆题数 */
  exemplar_count?: number
  total_score: string | null
  source_file_id: number | null
  /** ★ 框选录入的批次锚点。null = 还没上传原卷 */
  source_batch_id: number | null
  verified: boolean
  note: string
  created_at: string
  updated_at: string
}

/** 一条字段级的「AI 改过」留痕。 */
export interface AiAppliedRecord {
  /** ★ 录入时的原文（第一次采纳前）。回滚与「按原文统计」都靠它 */
  before: string
  audit_id: number | null
  count: number
  at: string
}

/** 真题题目（卷内一道题，**不是**题库成员） */
export interface ExamItemRecord {
  id: number
  paper_id: number
  paper_title: string
  paper_year: number | null
  seq: number
  question_type: string
  question_type_display: string
  stem_text: string
  /** ★ 键名是 `text`（不是题库的 `content_text`） */
  options: Array<{ label: string; text: string }>
  answer_text: string
  analysis_text: string
  cognitive_level: string
  cognitive_level_display: string
  /** 卷面难度系数 0~1，字符串（DRF Decimal）；拿不到就是 null */
  difficulty_p: string | null
  score: string | null
  figure_layout?: '' | 'below' | 'right' | 'grid2'
  /** 框选录入的来源位置 `{page, bbox}`；不是框选的题这里是空对象 */
  source_ref: { page?: number; bbox?: number[] }
  is_exemplar?: boolean
  exemplar_note?: string
  /**
   * AI 采纳留痕 `{field: {before, audit_id, count, at}}`。
   * ★ 有值说明这个字段被 AI 改过，`before` 是**录入时的原文**。
   *   前端据此在字段旁标「AI 改过」——不标的话老师看的是 AI 写的字，
   *   却以为那是卷面原文。
   */
  ai_applied: Record<string, AiAppliedRecord>
  nodes: Array<{ id: number; name: string; code: string; is_primary: boolean }>
  figures: Array<{ asset_id: number; caption: string; content_url: string }>
  created_at: string
  updated_at: string
}

export interface ExamPaperWriteBody {
  course_id: number
  title: string
  exam_type?: string
  year?: number | null
  region?: string
  item_count?: number | null
  total_score?: number | null
  source_file_id?: number | null
  source_batch_id?: number | null
  folder_id?: number | null
  note?: string
}

export interface ExamItemWriteBody {
  seq: number
  question_type: string
  stem_text: string
  options?: Array<{ label: string; text: string }>
  answer_text?: string
  analysis_text?: string
  cognitive_level?: string
  difficulty_p?: number | null
  score?: number | null
  figure_layout?: '' | 'below' | 'right' | 'grid2'
  node_ids?: number[]
  primary_node_id?: number | null
  figure_asset_ids?: number[]
  /** 来源框 `{page, bbox}`（页图 px）。★ 录入页靠它把已录题画回画布上 */
  source_ref?: { page?: number; bbox?: number[] }
  is_exemplar?: boolean
  exemplar_note?: string
}

export interface ListPapersParams {
  courseId?: number
  folderId?: number | null
  examType?: string
  q?: string
  pageSize?: number
}

export async function listPapers(
  courseIdOrParams?: number | ListPapersParams,
): Promise<{ items: ExamPaper[] }> {
  const params: ListPapersParams = typeof courseIdOrParams === 'number'
    ? { courseId: courseIdOrParams }
    : (courseIdOrParams || {})
  const query: Record<string, string | number> = {}
  if (params.courseId) query.course_id = params.courseId
  if (params.folderId !== undefined && params.folderId !== null) query.folder_id = params.folderId
  if (params.examType) query.exam_type = params.examType
  if (params.q) query.q = params.q
  if (params.pageSize) query.page_size = params.pageSize
  return http.get<{ items: ExamPaper[] }>('/api/v1/exams/papers/', query)
}

export async function deletePaper(paperId: number): Promise<{ deleted: boolean }> {
  return http.del<{ deleted: boolean }>(`/api/v1/exams/papers/${paperId}/`)
}

export interface ExamFolderNode {
  id: number
  name: string
  parent_id: number | null
  sort_order: number
  paper_count: number
  total_paper_count: number
  children: ExamFolderNode[]
}

export interface ExamFolderFlat {
  id: number
  name: string
  parent_id: number | null
  sort_order: number
  depth: number
  path: string
  paper_count: number
}

export interface ExamFolderTreeResp {
  all_count: number
  unfiled_count: number
  tree: ExamFolderNode[]
  flat: ExamFolderFlat[]
}

export async function listExamFolders(params?: {
  course_id?: number
  exam_type?: string
}): Promise<ExamFolderTreeResp> {
  const query: Record<string, string | number> = {}
  if (params?.course_id) query.course_id = params.course_id
  if (params?.exam_type) query.exam_type = params.exam_type
  return http.get<ExamFolderTreeResp>('/api/v1/exams/folders/', query)
}

export async function createExamFolder(body: {
  name: string
  parent_id?: number | null
  sort_order?: number
}): Promise<{ id: number; name: string; parent_id: number | null; sort_order: number }> {
  return http.post('/api/v1/exams/folders/', body)
}

export async function updateExamFolder(
  id: number,
  body: { name?: string; parent_id?: number | null; sort_order?: number },
): Promise<{ id: number; name: string; parent_id: number | null; sort_order: number }> {
  return http.patch(`/api/v1/exams/folders/${id}/`, body)
}

export async function deleteExamFolder(
  id: number,
): Promise<{ deleted: boolean; moved_papers: number; moved_children: number }> {
  return http.del(`/api/v1/exams/folders/${id}/`)
}

export async function verifyPaper(
  paperId: number,
  verified = true,
): Promise<ExamPaper> {
  return http.post<ExamPaper>(`/api/v1/exams/papers/${paperId}/verify/`, { verified })
}

export async function createPaper(
  body: ExamPaperWriteBody,
): Promise<ExamPaper> {
  return http.post<ExamPaper>('/api/v1/exams/papers/', body)
}

export async function patchPaper(
  paperId: number,
  body: Partial<ExamPaperWriteBody>,
): Promise<ExamPaper> {
  return http.patch<ExamPaper>(`/api/v1/exams/papers/${paperId}/`, body)
}

export async function listItems(
  paperId: number,
): Promise<{ items: ExamItemRecord[] }> {
  return http.get<{ items: ExamItemRecord[] }>(
    `/api/v1/exams/papers/${paperId}/items/`,
  )
}

export async function listPaperItems(
  paperId: number,
  params: { is_exemplar?: boolean; q?: string } = {},
): Promise<{ items: ExamItemRecord[] }> {
  const query: Record<string, string | number> = {}
  if (params.is_exemplar !== undefined) query.is_exemplar = params.is_exemplar ? 1 : 0
  if (params.q) query.q = params.q
  return http.get<{ items: ExamItemRecord[] }>(
    `/api/v1/exams/papers/${paperId}/items/`,
    query,
  )
}

export interface ExamExemplarSummary {
  id: number
  paper_id: number
  paper_title: string
  year: number | null
  region: string
  seq: number
  question_type: string
  stem_text: string
  options: Array<{ label: string; text: string }>
  answer_text: string
  analysis_text: string
  cognitive_level: string
  is_exemplar: boolean
  exemplar_note: string
  tier: string
}

export interface ExamLearningContext {
  course_id: number
  verified_paper_count: number
  verified_item_count: number
  exemplar_count: number
  exemplars: ExamExemplarSummary[]
  spec: ExamSpec
  profile_summary: Array<{
    node_id: number
    total: number
    top_level: string | null
    top_type: string | null
    figure_ratio: number
    trend: string
    hint: string
  }>
}

export interface ExamSpecDeriveResult {
  course_id: number
  applied: boolean
  stats: {
    paper_count: number
    item_count: number
    exemplar_count: number
    type_distribution: Record<string, number>
    cognitive_distribution: Record<string, number>
    with_figure_count: number
    figure_ratio: number
    avg_stem_chars: number
    p90_stem_chars: number
    option_count_mode: number
    top_cognitive_level: string
  }
  suggested_rules: Record<string, unknown>
  spec: ExamSpec
}

export async function listExemplars(params: {
  course_id?: number
  node_id?: number
  question_type?: string
  q?: string
  all?: boolean
} = {}): Promise<{ items: ExamItemRecord[] }> {
  const query: Record<string, string | number> = {}
  if (params.course_id) query.course_id = params.course_id
  if (params.node_id) query.node_id = params.node_id
  if (params.question_type) query.question_type = params.question_type
  if (params.q) query.q = params.q
  if (params.all) query.all = 1
  return http.get<{ items: ExamItemRecord[] }>('/api/v1/exams/exemplars/', query)
}

export async function deriveExamSpec(
  courseId: number,
  apply = false,
): Promise<ExamSpecDeriveResult> {
  return http.post<ExamSpecDeriveResult>(
    `/api/v1/exams/specs/${courseId}/derive/`,
    { apply },
  )
}

export async function getExamLearningContext(params: {
  course_id?: number
  node_ids?: number[]
  question_type?: string
  limit?: number
}): Promise<ExamLearningContext> {
  const query: Record<string, string | number> = {}
  if (params.course_id) query.course_id = params.course_id
  if (params.node_ids?.length) query.node_ids = params.node_ids.join(',')
  if (params.question_type) query.question_type = params.question_type
  if (params.limit) query.limit = params.limit
  return http.get<ExamLearningContext>('/api/v1/exams/learning-context/', query)
}

export async function createItem(
  paperId: number,
  body: ExamItemWriteBody,
): Promise<ExamItemRecord> {
  return http.post<ExamItemRecord>(
    `/api/v1/exams/papers/${paperId}/items/`, body,
  )
}

export async function patchItem(
  itemId: number,
  body: Partial<ExamItemWriteBody>,
): Promise<ExamItemRecord> {
  return http.patch<ExamItemRecord>(`/api/v1/exams/items/${itemId}/`, body)
}

// ── AI 校对（P1-1 / P1-2）────────────────────────────────────

/** 一条校对建议。`start/end` 是**后端返回的 `text`** 的字符偏移。 */
export interface ProofreadSpan {
  start: number
  end: number
  before: string
  after: string
  /**
   * `GLYPH` = 字形混淆 / 断行粘连 → 可一键全采纳；
   * `CONTENT` = 内容存疑 → **永远逐条**（「AI 说这里错了」本身可能就是错的）
   */
  kind: 'GLYPH' | 'CONTENT'
  reason: string
  confidence: number
}

export interface ProofreadResult {
  item_id: number
  field: string
  field_label: string
  /** 校对所用的原文（可能是截断后的前 2000 字）；span 偏移指向它 */
  text: string
  truncated: boolean
  spans: ProofreadSpan[]
  counts: { glyph: number; content: number }
  /** 被安全阀丢弃的条数。★ 全丢弃时 `warnings` 会说明原因 */
  dropped: {
    invalid: number
    protected: number
    unlocated: number
    overflow: number
  }
  /** `OK` = 有结论（可能是「没发现问题」）；`UNAVAILABLE` = 这次没帮上忙 */
  status: 'OK' | 'UNAVAILABLE'
  error?: string
  call_log_id: number | null
  provider: string
  model: string
  prompt_version: number | null
  cost_yuan: number
  warnings: string[]
}

/**
 * 对一道题的某个字段做 OCR 校对。
 *
 * ★ **不动字段**：只返回建议。要让改动生效必须再调 `applyAiText`。
 * ★ `field` 取值：`stem` / `answer` / `analysis` / `option:<字母>`。
 */
export async function proofreadItem(
  itemId: number,
  field: string,
): Promise<ProofreadResult> {
  return http.post<ProofreadResult>(
    `/api/v1/exams/items/${itemId}/proofread/`, { field },
  )
}

/**
 * 采纳若干条建议（改字段 + 留痕 + 审计）。
 *
 * ★ 一次调用记**一条**审计，明细在它的 `reason` 里 ——
 *   所以「一键全采纳」与「勾三条采纳」走的是同一个接口，
 *   区别只在 `spans` 的长度。
 */
export async function applyAiText(
  itemId: number,
  field: string,
  spans: ProofreadSpan[],
): Promise<ExamItemRecord> {
  return http.post<ExamItemRecord>(
    `/api/v1/exams/items/${itemId}/ai-apply/`, { field, spans },
  )
}

// ══════════════════════════════════════════════════════════════
//  整卷批量校对（P1-3）
// ══════════════════════════════════════════════════════════════

/** 一条落库的建议。★ 与单字段校对的 `ProofreadSpan` **不是同一个东西** */
export interface SuggestionRecord {
  id: number
  item_id: number
  seq: number
  field: string
  field_label: string
  start: number
  end: number
  before: string
  after: string
  kind: 'GLYPH' | 'CONTENT'
  reason: string
  confidence: number
  status: 'PENDING' | 'ADOPTED' | 'IGNORED'
  /**
   * 原文在这一段上已经被改过（建议过期）。
   *
   * ★ 后端**现算**，不是存的状态：拿 `before` 与原文 `[start,end)` 逐字比。
   *   所以它随时可以变 —— 老师手改完再看列表，这条就变 true 了。
   *   过期条目不该给「采纳」按钮（点了必然 409）。
   */
  is_stale: boolean
}

/** 按题分组的一桶建议 */
export interface SuggestionBucket {
  item_id: number
  seq: number
  /** 题干前 60 字，用于在列表里认出是哪道题 */
  stem: string
  suggestions: SuggestionRecord[]
}

export interface PaperSuggestions {
  paper_id: number
  title: string
  /** 0 = 该卷还没有任何批次 */
  run_id: number
  total: number
  pending: number
  glyph: number
  content: number
  stale: number
  items: SuggestionBucket[]
}

/** 整卷校对的任务摘要（inline 模式下直接拿到，queued 模式下从任务中心看） */
export interface PaperProofreadSummary {
  paper_id: number
  title: string
  item_total: number
  fields_total: number
  /** ★ `done + failed + unavailable + skipped == total`（互斥） */
  fields_done: number
  fields_failed: number
  fields_unavailable: number
  /** 中止后**根本没机会跑**的字段数（目前只由「余额不足」造成） */
  fields_skipped: number
  /**
   * 中止原因标记。`''` = 跑完了；`CREDIT` = 积分余额不足提前停了。
   *
   * ★ 必须与「N 个字段失败」分开呈现：前者要充值，后者要报障。
   */
  aborted: '' | 'CREDIT'
  aborted_reason: string
  fields_truncated: number
  suggestion_count: number
  glyph: number
  content: number
  items_hit: number
  cost_yuan: number
  failed: Array<{ item_id: number; seq: number; field: string; error: string }>
  dropped: Record<string, number>
  top: Array<{
    item_id: number
    seq: number
    field: string
    field_label: string
    before: string
    after: string
    kind: string
  }>
}

export interface PaperProofreadDispatch {
  run_id: number
  /** ★ 必须按它分叉：`true` 时 `summary` 是 `null`（还没开始跑） */
  queued: boolean
  task_id: string
  summary: PaperProofreadSummary | null
  /** 投递失败后回退同步执行时才有 */
  dispatch_fallback?: string
}

/**
 * 投递整卷校对。
 *
 * ★★ `queued=true` 时**没有** `summary`。此时界面不能显示「发现 0 处」——
 *   任务还没开始跑，那句话是彻底的谎话。
 */
export async function proofreadPaper(
  paperId: number,
): Promise<PaperProofreadDispatch> {
  return http.post<PaperProofreadDispatch>(
    `/api/v1/exams/papers/${paperId}/proofread/`, {},
  )
}

/**
 * 取整卷校对建议（按题分组）。
 *
 * ★ 默认只返回**最新一批**。`runId` 传 `0` 表示「不看批次，全部历史」。
 */
export async function listPaperSuggestions(
  paperId: number,
  params: { status?: string; runId?: number } = {},
): Promise<PaperSuggestions> {
  const query: Record<string, string | number> = {}
  if (params.status) query.status = params.status
  if (params.runId !== undefined) query.run_id = params.runId
  return http.get<PaperSuggestions>(
    `/api/v1/exams/papers/${paperId}/proofread/suggestions/`, query,
  )
}

export interface AdoptSuggestionResult {
  suggestion_id: number
  item_id: number
  field?: string
  /** 改后的字段全文（只含被采纳的那一次） */
  text?: string
  status: SuggestionRecord['status']
  /** `true` = 这条之前已经采纳过，本次什么都没改 */
  already: boolean
}

/**
 * 采纳一条整卷建议。
 *
 * ★ 走的是**单字段采纳的同一条后端链路**，所以过期（409）与
 *   动数字/单位（400）两道闸门在这里同样生效 —— 不用前端再判一次。
 */
export async function adoptSuggestion(
  suggestionId: number,
): Promise<AdoptSuggestionResult> {
  return http.post<AdoptSuggestionResult>(
    `/api/v1/exams/suggestions/${suggestionId}/adopt/`, {},
  )
}

/** 忽略一条建议：只改状态，**不动原文、不记审计** */
export async function ignoreSuggestion(
  suggestionId: number,
): Promise<{ suggestion_id: number; status: SuggestionRecord['status'] }> {
  return http.post<{ suggestion_id: number; status: SuggestionRecord['status'] }>(
    `/api/v1/exams/suggestions/${suggestionId}/ignore/`, {},
  )
}

/** 考试类型（与后端 `ExamType` 一致，不新增枚举） */
export const EXAM_TYPE_LABELS: Record<string, string> = {
  GAOKAO: '高考',
  PROVINCE: '省级统考',
  CITY: '市级统考',
  SCHOOL: '校级考试',
  OTHER: '其他',
}

/** 认知层级（★ 人工下拉，不给 AI 猜） */
export const COGNITIVE_LEVEL_LABELS: Record<string, string> = {
  REMEMBER: '识记',
  UNDERSTAND: '理解',
  APPLY: '应用',
  ANALYZE: '分析',
}

/** 真题题型（与 `QuestionType` 一致） */
export const EXAM_QTYPE_LABELS: Record<string, string> = {
  SINGLE_CHOICE: '单选题',
  MULTIPLE_CHOICE: '多选题',
  TRUE_FALSE: '判断题',
  FILL_BLANK: '填空题',
  SHORT_ANSWER: '简答题',
  ANALYSIS: '分析题',
  CALCULATION: '计算题',
  DRAWING: '作图题',
  ESSAY: '论述题',
}
