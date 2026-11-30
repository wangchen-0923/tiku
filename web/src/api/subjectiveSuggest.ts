/**
 * 主观题逐评分点建议分（P1）。
 *
 * ★★ 本模块**只取建议，不落分**。这是整个 P1 设计的核心护栏：
 *
 *     AI 只写 `score_points["ai_suggest"]`（独立键）
 *     教师点「采纳」后走人工录分入口，才写 `score_points["subs"]`
 *
 *   两者在库里是**两个不同的键**，不是同一字段的两种状态。原因很实在：
 *   `analytics/item_analysis` 与 `selectors._sub_scores_of()` 都无条件把
 *   `subs` 当真分读——把 AI 猜的分写进 `subs`，学生就凭空得到得分率，
 *   而且所有接口都是 200，没人会发现。
 *
 * ★ 所以这里刻意**没有** `applySuggest()` / `autoScore()` 这类函数。
 *   采纳是一个**教师动作**：把建议值填进输入框，再由教师按保存。
 */

import { http } from './http'

export type SuggestStatus =
  | 'OK'
  | 'PARTIAL'
  | 'UNSURE'
  | 'UNKNOWN'
  | 'FAILED'
  | 'SKIPPED_NOT_SUBJECTIVE'
  | 'SKIPPED_FINAL'

/** 一个评分点的建议。 */
export interface SuggestPoint {
  no: number
  /**
   * 建议分。`null` = 模型明确说「这一点判不了」。
   *
   * ★ 必须是 `string | null` 而不是 `number`：后端 Decimal 序列化成字符串，
   *   而 `null` 有独立语义（不是 0 分）。把它统一成 0 就等于
   *   「AI 说不知道」被记成「AI 说 0 分」。
   */
  suggest: string | number | null
  /** 该点满分（Decimal 字符串） */
  max: string
  /** 该点自己的置信度（0–1） */
  confidence?: number | null
  /** 得分依据，引具体内容 */
  reason?: string
  /** 缺口说明（丢在哪一步） */
  error_point?: string
}

/** 被剔除的评分点（越界 / 编号不存在）。 */
export interface SuggestInvalid {
  no: number
  why: string
}

/** 双评里的一次独立评分。 */
export interface DualRound {
  model: string
  total: string
  call_log_id: number | null
}

/**
 * 单评 / 双评的元信息。
 *
 * ★ `mode` 与 `degraded_reason` 必须一起看：请求了双评但机构只配了
 *   一个模型时，后端**显式退化**为单评并写 `degraded_reason`。
 *   界面要把这句话显示出来——否则「双评一直只有一个模型」永远没人发现。
 */
export interface ReviewMeta {
  mode: 'single' | 'dual'
  models?: string[]
  /** 合并策略：lower / average / higher */
  merge?: string
  /** 触发仲裁的分差阈值 */
  threshold?: string
  /** 两个模型的实质分差 */
  spread?: string
  /** 参与合并的各次总分 */
  totals?: string[]
  arbitrated?: boolean
  /** ★ 三次仍谈不拢：评分标准本身有歧义，需人工判分 */
  disagreement?: boolean
  rounds?: DualRound[]
  degraded_reason?: string
}

/** 落库的那份建议（`score_points["ai_suggest"]`）。 */
export interface SuggestPayload {
  status: SuggestStatus
  at: string
  provider: string
  model: string
  call_log_id: number | null
  prompt_version?: number | null
  /** 整题置信度（0–1）；双评取各次**最低** */
  confidence: number | null
  /** 整题摘要 */
  summary: string
  /** ★ 各点之和（后端派生），不是模型给的总分 */
  total: string
  max: string
  /** 这次用了几张卷面切图（0 = 纯文本建议） */
  images_used: number
  subs: SuggestPoint[]
  invalid: SuggestInvalid[]
  review: ReviewMeta
}

export interface SuggestResult {
  status: SuggestStatus
  score_id: number
  /** 建议正文；`null` 表示这次没产出建议（不是「建议 0 分」） */
  ai_suggest: SuggestPayload | null
  /** ★ 恒为 false：本接口从不改分，字段保留只为让调用方不误判 */
  changed: boolean
  state: string
  reason: string
  error: string
  call_log_id: number | null
  provider: string
  model: string
  prompt_template: string
  prompt_version: number | null
  cost_yuan: number
  from_cache: boolean
  images_used: number
  review_mode: 'single' | 'dual'
  review: ReviewMeta
  /** 路由降级链（预算不足换了便宜档） */
  degraded_from: string[]
}

export interface SuggestBatchResult {
  total: number
  ok: number
  failed: number
  skipped: number
  items: Array<{
    score_id: number
    status: SuggestStatus
    total?: string | null
    error: string
  }>
}

/** 给一条主观题作答取建议（**不改分**）。 */
export async function suggestSubjectiveScore(
  scoreResultId: number,
  opts: { force?: boolean; dual?: boolean; maxCostYuan?: number } = {},
): Promise<SuggestResult> {
  return http.post<SuggestResult>(
    `/api/v1/grading/scores/${scoreResultId}/ai-suggest/`,
    {
      force: opts.force === true,
      dual: opts.dual === true,
      max_cost_yuan: opts.maxCostYuan,
    },
  )
}

/**
 * 按「哪个学生 + 哪道题」取建议。
 *
 * ★★ 为什么需要它：主观题在教师动手之前**没有评分记录**
 *   （自动批改在设计上跳过主观题），而建议要挂在评分记录上。
 *   所以「45 份全都没批过」这个最常见的场景下，按 `score_id` 调用
 *   等于不可用——教师得先随手给个分才能取建议，那正好毁掉建议的意义。
 *
 *   本入口在后端会取/建一个 `PENDING` 空行（空行不是分数：
 *   `state=PENDING` 表示还没批，统计只读终态，不会被当成 0 分）。
 */
export async function suggestForStudent(
  assignmentId: number,
  opts: {
    studentId: number
    paperItemId: number
    force?: boolean
    dual?: boolean
    maxCostYuan?: number
  },
): Promise<SuggestResult> {
  return http.post<SuggestResult>(
    `/api/v1/grading/assignments/${assignmentId}/ai-suggest/`,
    {
      student_id: opts.studentId,
      paper_item_id: opts.paperItemId,
      force: opts.force === true,
      dual: opts.dual === true,
      max_cost_yuan: opts.maxCostYuan,
    },
  )
}

/** 批量取建议（逐条循环，单条失败不影响其他）。 */
export async function suggestSubjectiveScoresBatch(
  assignmentId: number,
  opts: {
    scoreResultIds?: number[]
    paperItemId?: number
    limit?: number
    dual?: boolean
    maxCostYuan?: number
  } = {},
): Promise<SuggestBatchResult> {
  return http.post<SuggestBatchResult>(
    `/api/v1/grading/assignments/${assignmentId}/ai-suggests/`,
    {
      score_result_ids: opts.scoreResultIds ?? [],
      paper_item_id: opts.paperItemId,
      limit: opts.limit ?? 20,
      dual: opts.dual === true,
      max_cost_yuan: opts.maxCostYuan,
    },
  )
}

// ══════════════════════════════════════════════════
//  展示辅助
// ══════════════════════════════════════════════════

/** 建议分的数字形式；`null`（判不了）不折算成 0。 */
export function suggestValue(p: SuggestPoint): number | null {
  if (p.suggest === null || p.suggest === undefined || p.suggest === '') {
    return null
  }
  const v = Number(p.suggest)
  return Number.isFinite(v) ? v : null
}

/**
 * 置信度的中文标签。
 *
 * ★ 阈值只是**文案分档**，不参与任何自动采纳决策——
 *   「置信度高就自动落分」是被明令禁止的（主观题永不自动落分）。
 */
export function confidenceLabel(c: number | null | undefined): string {
  if (c === null || c === undefined || Number.isNaN(c)) return '未给出置信度'
  if (c >= 0.85) return '高'
  if (c >= 0.6) return '中'
  return '低'
}

/** `0.72` → `72%` */
export function confidencePct(c: number | null | undefined): string {
  if (c === null || c === undefined || Number.isNaN(c)) return '—'
  return `${Math.round(c * 100)}%`
}

/** 双评提示条要显示的一句话；单评返回空串。 */
export function dualSummary(rv: ReviewMeta | null | undefined): string {
  if (!rv || rv.mode !== 'dual') return ''
  const models = (rv.models ?? []).filter(Boolean).join(' + ')
  const totals = (rv.totals ?? []).join(' / ')
  const extra = [
    `分差 ${rv.spread ?? '—'}（阈值 ${rv.threshold ?? '—'}）`,
    rv.arbitrated ? '已第三模型仲裁' : '',
    rv.disagreement ? '仍存在分歧' : '',
  ].filter(Boolean).join('，')
  return `${models}：${totals} 分，${extra}`
}
