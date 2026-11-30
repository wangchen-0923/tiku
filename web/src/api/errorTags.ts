/**
 * 错因标签 API（U32：AI 先判 + 老师一键审）。
 *
 * ★★ 本文件存在的唯一理由，是**把两个「长得像但语义相反」的接口分开放**：
 *
 *     `GET /api/v1/analytics/error-tags/`           正式统计
 *                                                   = 老师确认过的 + 空白未答
 *     `GET /api/v1/grading/assignments/{id}/error-tag-candidates/`
 *                                                   待核实线索
 *                                                   = AI 判的、**没人确认**
 *
 *   前者可以写进报告给校长看，后者只能当待办清单。**绝不相加。**
 *   一旦页面上把这两个数字加起来，「AI 准确率」就成了既成事实 ——
 *   而从来没有一个人核对过它。这正是方案 B 要避免的事。
 *
 * ★ 为什么单条判定与老师确认要分成两个函数、两个端点：
 *   因为它们的**责任主体不同**。AI 判错是模型的问题，老师认错是
 *   教学判断的问题，审计里必须能分开查（`error_tag.ai_judge` /
 *   `error_tag.confirm` 两个动作码）。合成一个端点，事后就查不出
 *   「这条错因到底是谁认的」。
 */

import { http } from './http'

/** 六类错因。值即中文（后端 `ErrorTag` 的枚举值就是中文）。 */
export interface ErrorTagOption {
  value: string
  label: string
  /**
   * 是否推荐（按当前题型的常见错法排序后的前三个）。
   *
   * ★ 只影响**显示顺序与折叠**，不影响可选范围：四类都能选，
   *   不推荐的那几个收在「更多错因」里。隐藏会让某类错因永远统计不到。
   */
  recommended?: boolean
}

/** 一条待核实线索。 */
export interface ErrorTagCandidate {
  score_result_id: number
  student_id: number
  student_name: string
  paper_item_id: number
  /** 卷面题号（1 起），用于老师按卷面顺序核对。 */
  seq: number | null
  question_type: string
  /** 题干摘要（后端截 200 字）。核对要看得出题意。 */
  stem: string
  /** 学生实际写的答案（后端截 120 字）。这是 AI 判断的唯一依据。 */
  student_answer: string
  /** AI 判的错因（中文）。 */
  tag: string
  confidence: number | null
  /** AI 给的理由原文。**不是**老师的备注。 */
  note: string
  score: string
  max_score: string
}

export interface ErrorTagCandidates {
  assignment_id: number
  count: number
  truncated: boolean
  items: ErrorTagCandidate[]
  /**
   * 可选错因。
   *
   * ★ 由**后端**给，前端不要自己抄一份常量。抄一份不会立刻报错，
   *   只会表现为「后端加了新标签，老师在下拉里永远选不到」；
   *   或者后端改了中文名，前端提交旧名 → 400，老师以为是自己点错。
   */
  options: ErrorTagOption[]
  note: string
}

/** 单条判定的结果状态。 */
export type JudgeStatus =
  | 'OK'
  | 'SKIPPED_BLANK'
  | 'SKIPPED_TEACHER_CONFIRMED'
  | 'NO_TAG'
  | 'UNKNOWN_TAG'
  | 'FAILED'

export interface JudgeOneResult {
  status: JudgeStatus
  /** `null` 合法且常见：模型自述「判不出来」比硬凑一个强。 */
  tag: string | null
  /** 是否真的写进了评分记录。 */
  written: boolean
  error: string
  confidence: number | null
  reason: string
  from_cache: boolean
  cost_yuan: number
}

export interface ConfirmResult {
  score_result_id: number
  /** 确认后的标签。空数组 = 「看过了，不属于这六类」。 */
  confirmed_tags: string[]
  /** 老师改了 AI 的判断时才有值 —— 算 AI 准确率的唯一数据。 */
  ai_original: string | null
  recompute: { ok: boolean; error?: string }
}

export interface BatchJudgeSummary {
  judged: number
  skipped: number
  no_tag: number
  failed: number
  cost_yuan: number
  items: Array<{
    score_result_id: number
    status: string
    tag?: string | null
    error?: string
  }>
}

/**
 * 批量判定的返回。
 *
 * ★★ `queued=true` 时 `summary` **一定是 null**，不是「还没填」。
 *   后端刻意不返回假汇总（假汇总会让老师看到「已判定 0 条」而
 *   以为全部失败）。要看结果必须去轮询 `/tasks/{run_id}/`。
 */
export interface BatchJudgeResult {
  run_id: number | null
  task_id: string
  queued: boolean
  candidates: number
  summary: BatchJudgeSummary | null
  dispatch_fallback?: string
}

/** 让模型判一条。产出是**线索**，不进统计。 */
export async function judgeOne(
  scoreResultId: number,
): Promise<JudgeOneResult> {
  return http.post<JudgeOneResult>(
    `/api/v1/grading/scores/${scoreResultId}/ai-error-tag/`,
  )
}

/**
 * 批量判定。
 *
 * 不传 `scoreResultIds` / `paperItemIds` 时，后端自动挑「这一批里答错的、
 * 老师还没确认过的」题（最多 60 条）。自动挑而不是全判，是因为
 * 一个班 45 人 × 25 题 = 1125 次调用，而大半是同一处错 ——
 * 判 30 条已经够看出模式，全判是白花钱。
 */
export async function judgeBatch(
  assignmentId: number,
  opts: {
    scoreResultIds?: number[]
    paperItemIds?: number[]
    limit?: number
  } = {},
): Promise<BatchJudgeResult> {
  return http.post<BatchJudgeResult>(
    `/api/v1/grading/assignments/${assignmentId}/ai-error-tags/`,
    {
      score_result_ids: opts.scoreResultIds ?? [],
      paper_item_ids: opts.paperItemIds ?? [],
      limit: opts.limit ?? 30,
    },
  )
}

/**
 * 老师确认 —— **唯一**能让错因进正式统计的入口。
 *
 * ★ `tags: []` 是合法输入（「我看过了，不属于这六类」），
 *   与「还没人看」是两件事：前者清掉 AI 线索，后者留着。
 *   所以界面上「不属于六类」必须是一个**明确的按钮**，
 *   不能做成「什么都不选就提交」—— 那样没人分得清是没选还是确认没有。
 */
export async function confirmTags(
  scoreResultId: number,
  tags: string[],
  note = '',
): Promise<ConfirmResult> {
  return http.patch<ConfirmResult>(
    `/api/v1/grading/scores/${scoreResultId}/error-tags/`,
    { tags, note },
  )
}

/** 待核实线索清单（**不是**正式统计）。 */
export async function listCandidates(
  assignmentId: number,
  limit = 100,
  /** 当前卷面题：后端据此把该题型最常见的错因排前面（只排序，不隐藏） */
  paperItemId?: number,
): Promise<ErrorTagCandidates> {
  return http.get<ErrorTagCandidates>(
    `/api/v1/grading/assignments/${assignmentId}/error-tag-candidates/`,
    {
      limit,
      ...(paperItemId ? { paper_item_id: paperItemId } : {}),
    },
  )
}
