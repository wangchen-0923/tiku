/**
 * 教师端「个性化练习 / 一生一卷」API。
 *
 * ★★ 与 `assignment.ts`（作业）分模块：作业是「全班一份卷」，
 *   练习是「按学情为单个学生生成的专属卷」，走 `/api/v1/practice/`。
 *
 * ★ 教师的真实动线（也是本模块的调用顺序）：
 *     选学生 → dry_run 预演（零副作用）→ 看题目与选题理由
 *     → 真生成 → 审阅 → approve → publish（下发 + 班级可见）
 *   预演是刻意设计的：没有它，任何一次试错都会在库里留下垃圾练习集。
 *
 * ★ 所有接口带教师 JWT，与 `/p/`（学生令牌）、`/s/`（扫码）物理隔离。
 */

import { fetchBlob, http, request } from './http'
import type { Paged } from './paper'

export type PracticeSetStatus =
  | 'GENERATED'
  | 'TEACHER_APPROVED'
  | 'PUBLISHED'
  | 'COMPLETED'
  | 'EXPIRED'
  | 'CANCELLED'

export const PRACTICE_STATUS_LABEL: Record<string, string> = {
  GENERATED: '待审核',
  TEACHER_APPROVED: '已确认',
  PUBLISHED: '已下发',
  COMPLETED: '已完成',
  EXPIRED: '已过期',
  CANCELLED: '已取消',
}

export const PRACTICE_STATUS_TONE: Record<string, string> = {
  GENERATED: 'info',
  TEACHER_APPROVED: 'warning',
  PUBLISHED: 'primary',
  COMPLETED: 'success',
  EXPIRED: 'danger',
  CANCELLED: 'info',
}

/** 练习集列表项（对齐 `PracticeSetSerializer`）。 */
export interface PracticeSetBrief {
  id: number
  serial_no: string
  status: PracticeSetStatus
  student_id: number
  student_no?: string
  student_name?: string
  source_assignment_id: number | null
  /** ★ 后端序列化器当前**不返回**此键（列表/详情都只用 `paper_id`）。 */
  source_paper_id?: number | null
  paper_id: number
  paper_title?: string
  is_stale?: boolean
  item_count?: number
  target_nodes: number[]
  gen_config: Record<string, unknown>
  effect_delta: Record<string, unknown>
  created_at: string
}

/**
 * 练习题位（对齐 `PracticeSetItemSerializer`）。
 *
 * ★ 这里曾写成 `stem_text` / `q_type` / `score` —— 后端根本没有这三个键，
 *   于是审阅区永远显示「题 12345」。真实键名是 `stem_preview` /
 *   `difficulty_band` / `node_name`。
 */
export interface PracticeSetItem {
  id: number
  seq: number
  paper_item_id: number
  question_id: number
  stem_preview: string
  target_node_id: number | null
  node_name: string
  node_code: string
  reason: string
  difficulty_band?: string | null
}

export interface PracticeSetDetail extends PracticeSetBrief {
  items: PracticeSetItem[]
}

/**
 * 补测配额与冷却期（`PracticeService._retake_status()`）。
 *
 * ★ 只有 `PUBLISHED` / `COMPLETED` / `EXPIRED` 占配额；
 *   未下发的草稿不占 —— 教师反复调参数重出属于正常迭代。
 */
export interface RetakeInfo {
  used: number
  max_count: number
  interval_days: number
  seq: number
  remaining: number
  last_generated_at: string | null
  /** 非空表示当前**不能**生成，内容即拒绝原因（可直接展示） */
  blocked_reason: string
}

/** 预演返回的题位（后端键名是 `slots`，不是 `items`）。 */
export interface GenerateSlot {
  seq: number
  qtype: string
  score: string
  target_node_id: number | null
  difficulty_band?: string
  difficulty_range?: number[]
  question_id: number
  stem_preview?: string
  reason: string
}

/** 预演结果（`dry_run=true`，零副作用）。 */
export interface GeneratePreview {
  dry_run: true
  student_id: number
  strategy: string
  target_nodes: number[]
  slots: GenerateSlot[]
  summary: Record<string, unknown>
  notes: string
  retake: RetakeInfo
}

/** 真生成的结果（已落库，状态为 GENERATED）。 */
export interface GenerateCreated {
  practice_set_id: number
  serial_no: string
  paper_id: number
  item_count: number
  strategy: string
  target_nodes: number[]
  summary: Record<string, unknown>
  status?: PracticeSetStatus
  is_stale?: boolean
}

/** 批量生成结果：部分成功是常态，必须有 `skipped` 明细。 */
export interface BatchGenerateResult {
  created: GenerateCreated[]
  skipped: Array<{ student_id: number; reason: string; detail: string }>
  gaps: Array<Record<string, unknown>>
  created_count: number
  skipped_count: number
}

/**
 * 下发结果。
 *
 * ★ 契约按后端 `PracticeService.publish()` 的真实返回对齐：
 *   只有这六个键。此前这里声明了 `entry_url` / `valid_days` / `end_at`，
 *   后端并不返回 —— 读出来恒为 `undefined`，界面上就是「看起来有、实际没有」。
 *   单人入口要自己用 `publish_token` 拼 `/s/{token}/`。
 */
export interface PublishResult {
  practice_set_id: number
  assignment_id: number
  publish_token: string
  status: PracticeSetStatus
  student_count: number
  idempotent?: boolean
}

/** 练习包导出结果（ZIP 存 media.Asset，按 retain_hours 过期）。 */
export interface PracticePackExport {
  asset_id: number
  file_name: string
  count: number
  retain_hours: number
  issues: Array<Record<string, unknown>>
}

/** 班级练习码（签名串，发班级群供学生长期进入）。 */
export interface ClassEntryCode {
  entry_code: string
  classroom_id: number
  classroom_name: string
  entry_url: string
  valid_days: number
}

const base = '/api/v1/practice'

/**
 * 生成建议（预演，**零副作用**）。
 *
 * ★ 与真生成拆成两个函数而不是 `dry_run` 开关：
 *   两者返回**结构不同**（预演给 `slots` + `retake`，真生成给 `practice_set_id`），
 *   用一个布尔参数合并，类型就只能写成「可能都有的联合」，
 *   调用方读错键时编译器一声不响（这里曾经就因此把预演读成空列表）。
 */
export async function previewPractice(body: {
  source_assignment_id: number
  student_id: number
}): Promise<GeneratePreview> {
  return request<GeneratePreview>(`${base}/generate/`, {
    method: 'POST',
    body: { ...body, dry_run: true },
  })
}

/** 真生成（落库，状态 GENERATED，需教师确认后才可下发）。 */
export async function generatePractice(body: {
  source_assignment_id: number
  student_id: number
}): Promise<GenerateCreated> {
  return request<GenerateCreated>(`${base}/generate/`, {
    method: 'POST',
    body: { ...body, dry_run: false },
  })
}

/** 批量为一次作业的多名学生生成（逐生独立，部分成功）。 */
export async function generatePracticeBatch(body: {
  source_assignment_id: number
  student_ids: number[]
}): Promise<BatchGenerateResult> {
  return request<BatchGenerateResult>(`${base}/generate-batch/`, {
    method: 'POST',
    body,
  })
}

/** 练习集列表。 */
export async function listPracticeSets(params: {
  student_id?: number
  source_assignment_id?: number
  status?: string
  only_stale?: boolean
  page?: number
  page_size?: number
} = {}): Promise<Paged<PracticeSetBrief>> {
  const query = new URLSearchParams()
  if (params.student_id) query.set('student_id', String(params.student_id))
  if (params.source_assignment_id) {
    query.set('source_assignment_id', String(params.source_assignment_id))
  }
  if (params.status) query.set('status', params.status)
  if (params.only_stale) query.set('only_stale', '1')
  if (params.page) query.set('page', String(params.page))
  if (params.page_size) query.set('page_size', String(params.page_size))
  const qs = query.toString()
  return http.get<Paged<PracticeSetBrief>>(`${base}/sets/${qs ? `?${qs}` : ''}`)
}

/** 练习集详情（含选题理由）。 */
export async function getPracticeSet(id: number): Promise<PracticeSetDetail> {
  return request<PracticeSetDetail>(`${base}/sets/${id}/`)
}

/** 教师审核（approve=true 确认，false 退回）。 */
export async function approvePractice(
  id: number,
  body: { approve?: boolean; reason?: string } = {},
): Promise<PracticeSetDetail> {
  return request<PracticeSetDetail>(`${base}/sets/${id}/approve/`, {
    method: 'POST',
    body,
  })
}

/** 下发为专属任务（学生端「我的练习」可见）。 */
export async function publishPractice(
  id: number,
  body: { valid_days?: number; title?: string } = {},
): Promise<PublishResult> {
  return request<PublishResult>(`${base}/sets/${id}/publish/`, {
    method: 'POST',
    body,
  })
}

/** 标记知识点掌握度已变化，触发下次重新生成。 */
export async function markPracticeStale(body: {
  org_id?: number
  knowledge_node_ids: number[]
}): Promise<Record<string, unknown>> {
  return request(`${base}/mark-stale/`, { method: 'POST', body })
}

/** 生成班级练习码（教师端按班签发）。 */
export async function getClassEntryCode(
  classroomId: number,
): Promise<ClassEntryCode> {
  return request<ClassEntryCode>(`${base}/classes/${classroomId}/entry-code/`)
}

/**
 * 导出练习包（ZIP：每人一份卷 PDF + 通用答题卡 + 对号清单）。
 *
 * ★ 同参数二次导出后端会复用未过期的缓存产物，连点两次不会多存一份。
 */
export async function exportPracticePack(body: {
  practice_set_ids: number[]
  include_sheet?: boolean
}): Promise<PracticePackExport> {
  return request<PracticePackExport>(`${base}/export/`, {
    method: 'POST',
    body,
  })
}

/** 下载导出产物（走 media 资产端点，仅限本机构）。 */
export async function downloadPracticePack(assetId: number): Promise<Blob> {
  return fetchBlob(`/api/v1/media/assets/${assetId}/content/`)
}

/** 某练习集对应学生在本次作业的批改统计。 */
export async function getAssignmentPracticeStats(
  assignmentId: number,
): Promise<Record<string, unknown>> {
  return request(`${base}/assignments/${assignmentId}/stats/`)
}

/** 待教师复核的练习集。 */
export async function listAssignmentPending(
  assignmentId: number,
): Promise<Record<string, unknown>> {
  return request(`${base}/assignments/${assignmentId}/pending/`)
}

/** 教师代查学生取题入口（保留端点；真实学生端走 /p/）。 */
export async function getPracticeForStudent(setId: number): Promise<unknown> {
  return request(`${base}/sets/${setId}/student/`)
}
