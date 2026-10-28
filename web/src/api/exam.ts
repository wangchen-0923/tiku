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
  title: string
  exam_type: string
  exam_type_display: string
  year: number | null
  region: string
  /** 卷面题数（老师填的，标「已校」时用来对账） */
  item_count: number | null
  /** 已录题数（后端现算） */
  recorded_count: number
  total_score: string | null
  source_file_id: number | null
  /** ★ 框选录入的批次锚点。null = 还没上传原卷 */
  source_batch_id: number | null
  verified: boolean
  note: string
  created_at: string
  updated_at: string
}

/** 真题题目 */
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
  /** 框选录入的来源位置 `{page, bbox}`；不是框选的题这里是空对象 */
  source_ref: { page?: number; bbox?: number[] }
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
  node_ids?: number[]
  primary_node_id?: number | null
  figure_asset_ids?: number[]
  /** 来源框 `{page, bbox}`（页图 px）。★ 录入页靠它把已录题画回画布上 */
  source_ref?: { page?: number; bbox?: number[] }
}

export async function listPapers(
  courseId?: number,
): Promise<{ items: ExamPaper[] }> {
  return http.get<{ items: ExamPaper[] }>('/api/v1/exams/papers/', {
    ...(courseId ? { course_id: courseId } : {}),
  })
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

export async function verifyPaper(
  paperId: number,
): Promise<ExamPaper> {
  return http.post<ExamPaper>(`/api/v1/exams/papers/${paperId}/verify/`)
}

export async function listItems(
  paperId: number,
): Promise<{ items: ExamItemRecord[] }> {
  return http.get<{ items: ExamItemRecord[] }>(
    `/api/v1/exams/papers/${paperId}/items/`,
  )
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
