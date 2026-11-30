/**
 * 填空等价判定 API（P0-1，2026-11-20 接通）。
 *
 * ★★ 判等的定位：**规则拿不准时补一次语义判等**，不是替代判分主链。
 *   后端只在填空走完精确→归一化→同义词→模糊四步仍存疑时才判。
 *
 *   判等结论高置信会改分，但写 `method=AI_EQUIV` 审计留痕、教师可推翻；
 *   低置信转 NEEDS_REVIEW，不进最终统计。AI 结论永远不是终审。
 *
 * ★ 与错因判定分开：错因判的是「为什么错」（六类标签、不落分）；
 *   判等判的是「对不对」（等价布尔、可改分）。两者责任与后果不同，
 *   合成一个端点会让审计查不出「这条分是谁改的」。
 */

import { http } from './http'

export type FillEquivStatus =
  | 'OK'
  | 'UNSURE'
  | 'UNKNOWN'
  | 'FAILED'
  | 'SKIPPED_NOT_FILL_BLANK'
  | 'SKIPPED_FINAL'
  | 'SKIPPED_ALREADY_CORRECT'

export interface FillEquivResult {
  status: FillEquivStatus
  /** 语义是否等价；null = 模型拿不准（合法且常见）。 */
  equivalent: boolean | null
  confidence: number | null
  reason: string
  error: string
  /** 是否真的改了分。 */
  changed: boolean
  state: string
  call_log_id: number | null
  model: string
  cost_yuan: number
  from_cache: boolean
}

export interface FillEquivBatchResult {
  judged: number
  changed: number
  review: number
  failed: number
  cost_yuan: number
  items: Array<FillEquivResult & { score_result_id: number }>
}

/** 让模型判一条填空等价。 */
export async function judgeFillEquiv(
  scoreResultId: number,
  force = false,
): Promise<FillEquivResult> {
  return http.post<FillEquivResult>(
    `/api/v1/grading/scores/${scoreResultId}/ai-fill-equiv/`,
    { force },
  )
}

/** 批量判等。不传 ids 时后端自动挑存疑填空（最多 limit 条）。 */
export async function judgeFillEquivBatch(
  assignmentId: number,
  opts: {
    scoreResultIds?: number[]
    paperItemIds?: number[]
    limit?: number
  } = {},
): Promise<FillEquivBatchResult> {
  return http.post<FillEquivBatchResult>(
    `/api/v1/grading/assignments/${assignmentId}/ai-fill-equvs/`,
    {
      score_result_ids: opts.scoreResultIds ?? [],
      paper_item_ids: opts.paperItemIds ?? [],
      limit: opts.limit ?? 30,
    },
  )
}
