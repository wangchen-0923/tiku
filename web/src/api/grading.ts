/**
 * 批改 API。
 *
 * ★★ 一个刻意的区分：`state` 与 `is_correct` 不是一回事。
 *
 *     `state`       评分记录的**处理状态**（AUTO_GRADED / NEEDS_REVIEW /
 *                   TEACHER_CONFIRMED / TEACHER_MODIFIED / VOID）
 *     `is_correct`  这道题**答对没有**
 *
 *   所以「已批改」不等于「已确认」：自动批改完是 `AUTO_GRADED`，
 *   而「机器不确定」的是 `NEEDS_REVIEW`——**必须逐条看**，
 *   不能批量确认（那等于把仲裁环节跳过）。
 */

import { fetchBlob, http } from './http'

/**
 * AI 建议的结构。
 *
 * ★ 直接复用 `api/subjectiveSuggest.ts` 的定义，**不在这里抄一份**：
 *   抄一份的后果是两边字段慢慢分叉（比如这边漏了 `review`，
 *   于是「双评是否分歧」在阅卷页永远读到 undefined，而 TS 不报错——
 *   漏的字段在对面，这边只是个更窄的接口）。
 */
import type { SuggestPayload as AiSuggestPayload } from './subjectiveSuggest'
export type { SuggestPayload as AiSuggestPayload } from './subjectiveSuggest'

/**
 * 题型中文名。
 *
 * ★ 从 `paper.ts` 复用，**不在这里重复定义**——
 *   两张映射表迟早会分叉，而分叉的表现是
 *   「同一个题型在试卷页和批改页叫不同名字」。
 */
export { QUESTION_TYPE_LABEL, typeLabel as questionTypeLabel } from './paper'

export type ScoreState =
  | 'PENDING'
  | 'AUTO_GRADED'
  | 'NEEDS_REVIEW'
  | 'MANUAL_ENTERED'
  | 'TEACHER_CONFIRMED'
  | 'TEACHER_MODIFIED'
  | 'VOID'

export type GradingState =
  | 'NOT_SUBMITTED'
  | 'PENDING_AUTO'
  | 'PENDING_MANUAL'
  | 'DONE'

export interface ScoreRow {
  id: number
  assignment_id: number
  student_id: number
  student_name: string
  paper_item_id: number
  /** 卷面题号 */
  seq: number
  section_title: string
  question_type: string
  response_id: number | null
  /** ★ Decimal 以字符串传输（避免浮点误差） */
  score: string
  max_score: string
  score_ratio: number
  is_correct: boolean | null
  method: string
  confidence: string
  state: ScoreState
  state_label?: string
  is_final: boolean
  score_points: Record<string, unknown>
  deduction_reasons: Array<{ detail?: string; reason?: string }>
  /** ★ 学生答了什么（已还原到原题字母；填空是逐空 JSON 串） */
  student_answer?: string
  /** ★ 标准答案文本（取自卷面快照） */
  correct_answer?: string
  graded_at: string | null
  confirmed_at: string | null
}

/**
 * 批改工作台的**学生名单**行（2026-10-17 新增）。
 *
 * ★ 老师的心智是「这次作业，谁交了、谁批了」——
 *   所以工作台的主视图是这张表，而不是一长串逐题评分。
 */
export interface GradingRosterRow {
  /** ★ 学生身份行 id —— 所有「按学生」的调用都用它 */
  student_id: number | null
  /** 名单行 id（单生详情接口用它） */
  row_id: number
  student_no: string
  student_name: string
  /** NOT_STARTED / IN_PROGRESS / SUBMITTED / SCANNED / ABSENT / PARTIAL */
  status: string
  status_label?: string
  submitted: boolean
  entered_at: string | null
  submitted_at: string | null
  item_count: number
  /** 该生来源下「机器能批」的题数（扫描不含填空） */
  auto_item_count: number
  /** 需要人工录分的题数（扫描含填空） */
  subjective_item_count: number
  manual_item_count?: number
  scored: number
  scored_auto: number
  scored_manual: number
  remaining_auto: number
  remaining_manual: number
  auto_graded: number
  needs_review: number
  confirmed: number
  /** 是否已批改完成（grading_state=DONE） */
  graded: boolean
  has_scores?: boolean
  /** 机器能批的部分是否批完 */
  auto_done: boolean
  grading_state: GradingState
  grading_state_label?: string
  total_score: string | null
  /** ★ 该生的扫描页（需求 7：批改页左侧原图对照） */
  scan_pages?: Array<{
    card_id: number
    page_no: number | null
    status: string
    status_label?: string
    raw_asset_id: number
    display_asset_id?: number
    source_image_asset_id: number | null
    group_key: string
  }>
  /** ★ 作答来源：扫描 / 线上 */
  answer_source?: 'SCAN' | 'ONLINE'
  scan_status?: string
  scan_status_label?: string
}

export interface GradingRoster {
  assignment_id: number
  title?: string
  item_count: number
  auto_item_count: number
  subjective_item_count: number
  counts: {
    total: number
    submitted: number
    not_submitted: number
    graded: number
    pending_grade: number
    pending_auto: number
    pending_manual: number
    /** 机器判不准的**题数** */
    needs_review: number
    /** 机器判不准的**人数**（同一名学生多道题只算一人） */
    needs_review_students?: number
    /** 客观题已批完的人数（只剩填空/主观题要录分） */
    auto_done?: number
  }
  scan_auto_item_count?: number
  scan_manual_item_count?: number
  items: GradingRosterRow[]
}

/** 批改工作台的学生名单（交卷情况 + 批改进度）。 */
export async function getRoster(assignmentId: number): Promise<GradingRoster> {
  return http.get<GradingRoster>(
    `/api/v1/grading/assignments/${assignmentId}/roster/`,
  )
}

export interface GradingProgress {
  total: number
  by_state: Record<string, number>
  done: number
  needs_review: number
  /**
   * ★★ 机器已落分的题数（按 `method` 统计，与状态无关）。
   *
   *   不能用 `by_state.AUTO_GRADED` 代替：那个口径是「还没被确认的机器分」，
   *   一确认就归零，界面上会变成「已自动批改 0 题」——和事实相反。
   */
  machine?: number
  /** 0–1 小数 */
  progress: number
  /** 已交卷人数 */
  submitted?: number
  /**
   * 已交卷但客观题还没批完的**学生数**。
   * `0` 时「批改全班」按钮不应出现——目标集合为空，点了只会提示
   * 「没有需要自动批改的学生」。
   */
  pending_auto?: number
  pending_manual?: number
}

export interface AutoGradeResult {
  graded: number
  skipped_subjective: number
  no_response: number
  needs_review: number
  /** 本批覆盖的学生数（后端 `students`；单生调用时为 1） */
  students?: number
  /**
   * ★★ `true` 表示走了异步队列（`ZF_TASK_MODE=queued`）：
   *   此时 **所有计数都是 0**，必须去轮询 `tasks/{run_id}/`，
   *   不能拿它当「批了 0 题」宣布。
   */
  queued?: boolean
  run_id?: number
  task_id?: string
  failed: Array<{
    paper_item_id?: number
    seq?: number
    student_id?: number
    error: string
  }>
  failed_count?: number
  /**
   * ★★ 学情重算成功的人数。
   *
   *   「批改成功」不等于「学情算出来了」：重算是**派生数据**，
   *   它失败不影响分数，但会让学情页空白。
   *   所以必须单独报出来，否则老师只会以为「还没算」。
   */
  recompute_ok?: number
  recompute_failed?: Array<{ student_id: number; error: string }>
}

/** 批改 / 查询参数。 */
export interface ScoreQuery {
  assignmentId?: number
  studentId?: number
  paperItemId?: number
  state?: string
  limit?: number
  all?: boolean
}

export async function listScores(
  q: ScoreQuery = {},
): Promise<ScoreRow[]> {
  const d = await http.get<{ items: ScoreRow[] }>('/api/v1/grading/scores/', {
    assignment_id: q.assignmentId,
    student_id: q.studentId,
    paper_item_id: q.paperItemId,
    state: q.state,
    limit: q.limit ?? 500,
    all: q.all ? '1' : undefined,
  })
  return d.items ?? []
}

/** 单生全量逐题（含未批的主观题/填空题）。 */
export interface GradingStudentItem {
  paper_item_id: number
  seq: number
  section_title: string
  question_type: string
  question_type_label: string
  max_score: string
  score: string | null
  is_correct: boolean | null
  state: ScoreState | 'PENDING'
  state_label: string
  method: string
  confidence: string | null
  is_final: boolean
  student_answer: string
  correct_answer: string
  deduction_reasons: Array<{ detail?: string; reason?: string }>
  needs_manual: boolean
  /**
   * ★★ 整题的小问清单（独立题为空数组）。
   *
   *   与阅卷页 `ReviewStudentsResult.sub_questions` 同源
   *   （后端 `_review_subs()`），多一个 `student_answer` ——
   *   按人批时老师要并排看「这一问写了什么」和「这一问给几分」。
   */
  sub_questions: GradingSubQuestion[]
  /**
   * 已录的小问分 `{"1": "3.00"}`。
   *
   * ★ 空对象**不等于**各问 0 分：只给过总分时它也是空，
   *   界面不能把各问渲染成 0（那等于替老师补了一份假明细）。
   */
  sub_scores: Record<string, string>
}

/** 工作台详情表里的一道小问（只读展示 + 给分目标）。 */
export interface GradingSubQuestion {
  no: number
  qtype: string
  type_label: string
  stem_text: string
  /** Decimal 字符串 */
  score: string
  answer_text: string
  /** 学生这一问的作答（未作答为空串） */
  student_answer: string
}

export async function getStudentItems(
  assignmentId: number, studentId: number,
): Promise<GradingStudentItem[]> {
  const d = await http.get<{ items: GradingStudentItem[] }>(
    `/api/v1/grading/assignments/${assignmentId}/students/${studentId}/items/`,
  )
  return d.items ?? []
}

export async function getProgress(
  assignmentId: number,
): Promise<GradingProgress> {
  return http.get<GradingProgress>(
    `/api/v1/grading/assignments/${assignmentId}/progress/`,
  )
}

/**
 * 逐生自动批改（**不是整班一次**）。
 *
 * ★ 后端签名要求 `student_ids`；不传则服务层决定范围。
 *   `allow_partial` + `partial_factor` 用于「部分给分」的判断题。
 */
export async function autoGrade(
  assignmentId: number,
  body: {
    student_ids?: number[]
    allow_partial?: boolean
    partial_factor?: number
    subject?: string
  } = {},
): Promise<AutoGradeResult> {
  return http.post<AutoGradeResult>(
    `/api/v1/grading/assignments/${assignmentId}/auto-grade/`,
    body,
  )
}

export interface ReviewQueue {
  assignment_id: number
  count: number
  needs_review_total: number
  truncated: boolean
  items: ScoreRow[]
}

/** 待人工确认队列。★ `NEEDS_REVIEW` 必须逐条看，不能批量确认。 */
export async function getReviewQueue(
  assignmentId: number,
  limit = 200,
): Promise<ReviewQueue> {
  return http.get<ReviewQueue>(
    `/api/v1/grading/assignments/${assignmentId}/review-queue/`,
    { limit },
  )
}

/** 确认单条评分。★ `modified=true` 表示「改分后确认」，会触发学情重算。 */
export async function confirmScore(
  scoreId: number,
  body: { modified?: boolean; reason?: string } = {},
): Promise<ScoreRow> {
  return http.post<ScoreRow>(`/api/v1/grading/scores/${scoreId}/confirm/`, body)
}

export async function voidScore(
  scoreId: number,
  reason = '',
): Promise<ScoreRow> {
  return http.post<ScoreRow>(`/api/v1/grading/scores/${scoreId}/void/`, {
    reason,
  })
}

/** 批量确认某任务下 `AUTO_GRADED` 的评分（**不含** `NEEDS_REVIEW`）。 */
export async function confirmClass(
  assignmentId: number,
  body: { reason?: string; max_count?: number } = {},
): Promise<{ confirmed: number; needs_review_remaining: number }> {
  return http.post(
    `/api/v1/grading/assignments/${assignmentId}/confirm-class/`,
    body,
  )
}

/**
 * 人工录分（主观题：教师线下批改后录入）。
 *
 * ★ 整题（一道题 N 个小问）两种录法，**二选一**：
 *   · 只给总分 `score` —— 明细留空；
 *   · 逐问给 `sub_scores` —— 总分由后端求和，明细落 `score_points.subs`。
 *   两者混传且不等会被后端拒掉（否则「界面 8 分、库里 7 分」不会报错）。
 */
export async function manualScore(
  assignmentId: number,
  body: {
    student_id: number
    paper_item_id: number
    score?: number
    reason?: string
    sub_scores?: Record<string, number>
  },
): Promise<ScoreRow> {
  return http.post<ScoreRow>(
    `/api/v1/grading/assignments/${assignmentId}/manual-score/`,
    body,
  )
}

// ══════════════════════════════════════════════════
//  ★ 主观题阅卷（21 文档任务一）
// ══════════════════════════════════════════════════
//
//  ★★ 「按题」与「按人」是**两条轴**，数据源不同：
//
//      roster/  → 按学生看（谁交了、谁批完了）      —— 工作台
//      review/  → 按题看（第 11 题批了几份、下一位是谁）—— 阅卷页
//
//  老师的真实动线是**按题**的：一次只批「第 11 题」，45 份连着看。
//  按人批则每题都要重新找位置，切图要重看 45 次。

/** 阅卷页左栏：一道主观题的批改进度。 */
export interface ReviewItemProgress {
  paper_item_id: number
  /** 卷面题号 */
  seq: number
  type: string
  type_label: string
  section_title: string
  stem_text: string
  /** Decimal 字符串 */
  max_score: string
  /** 作答需求提示（写几行 / 多少字 / 几空） */
  part_hint: Record<string, number>
  /** ★ 分母只含**已交卷**的人：未交卷不该让进度到不了 100% */
  total_students: number
  graded: number
  /**
   * 批过但不敢定稿的份数（`NEEDS_REVIEW`）。
   *
   * ★ 与 `pending` **并列**，不是它的一部分：混进「未批」之后
   *   左栏的「7/23」看不出有 2 份需要人看，而那 2 份正是唯一要动脑的地方。
   *   它也不进 `graded` —— 进了会让「已批」虚高。
   */
  needs_review: number
  pending: number
}

export interface ReviewItemsResult {
  assignment_id: number
  items: ReviewItemProgress[]
  overall: { graded: number; needs_review?: number; total: number }
  pending: number
}

/** 某题某位学生的答题位置（切图矩形，单位 mm）。 */
export interface CropRect {
  x_mm?: number
  y_mm?: number
  w_mm?: number
  h_mm?: number
}

export interface ReviewStudentRow {
  student_id: number
  student_no: string
  student_name: string
  submitted_at: string | null
  /** ★ 第一段切图的资产 id；为 null 时会回退整页图 */
  crop_asset_id: number | null
  /** 切图在原页上的位置（mm）——「看整体」时按它高亮 */
  rect: CropRect
  /** ★ 「看整体」：整题所有同页分段的外接矩形（mm），比 rect 覆盖更全 */
  overall_rect?: CropRect
  /** ★★ 「看整体」放大目标：整道大题（同 section）所有小题的外接矩形（mm） */
  section_rect?: CropRect
  /** 当前大题标题（如「三、填空题」），提示文案用 */
  section_title?: string
  page_no: number | null
  /** ★ 页面尺寸（mm）：把 `rect` 换成整页高亮百分比要用它，别假设 A4 */
  page_width_mm?: number
  page_height_mm?: number
  part_index: number
  /** 跨页作文的总段数；0 表示单段 */
  part_count: number
  /** ★ 多段（跨页）全部切图，前端按 part_index 竖向拼接 */
  crops: Array<{
    asset_id: number
    part_index: number
    page_no: number | null
    rect: CropRect
  }>
  has_crop: boolean
  score: string | null
  score_state: ScoreState | ''
  /** ★ 评语：后端存在 `deduction_reasons[0].reason`，不新增字段 */
  comment: string
  graded: boolean
  /** ★ P0-1 填空判等：评分记录 id（单条判等端点入参） */
  score_id: number | null
  /** ★ 题型；仅 FILL_BLANK 显示「AI 判等」按钮 */
  question_type: string
  /** 机器是否给出确定结论；null=存疑（判等的适用对象） */
  is_correct: boolean | null
  /**
   * ★ 整题逐问给分：该学生**已录**的小问分（`{"1": "3.00"}`）。
   *
   *   只给总分的录法是空对象 —— 界面据此显示「未按小问给分」，
   *   而不是把各问渲染成 0 分（那会让老师以为已经批过了）。
   */
  sub_scores: Record<string, string>
  /**
   * ★★ AI **建议**分（P1），没有就是空对象。
   *
   *   与 `sub_scores` 是**两个不同的东西**，读的也是库里两个不同的键：
   *
   *     sub_scores      `score_points.subs`        教师已确认的得分
   *     ai_suggest      `score_points.ai_suggest`  AI 建议（尚未生效）
   *
   *   ★ 混读的后果不是报错，是**静默错分**：把建议当既有分数渲染，
   *     老师一看「有分」就不再判，而库里其实一分都没落。
   *   所以界面上建议分必须与得分**视觉可区分**，且不预填进输入框。
   */
  ai_suggest?: AiSuggestPayload | null
  /**
   * ★ 这一份最终是不是「看了 AI 建议后填的」（`score_points.ai_adopted`）。
   *
   *   只对已定稿的行有值：`PENDING` 空行上不可能有采纳记录。
   *   界面上给个小标记，一周后回头看才知道哪几份是自己独立判的。
   */
  ai_adopted?: boolean
  /**
   * ★ 线上作答原文（扫描卷为空串）。
   *
   *   纯线上作业既没有切图也没有扫描件，若不给这段文字，
   *   右栏只剩题干与参考答案 —— 老师是在盲判。
   */
  student_answer?: string
}

export interface ReviewStudentsResult {
  items: ReviewStudentRow[]
  total: number
  page: number
  page_size: number
  paper_item_id: number
  seq: number
  max_score: string
  stem_text: string
  /** ★ 参考答案（快照优先，服务端已派生为纯文本；试题库未录入时为空串） */
  answer_text: string
  /**
   * ★ 参考答案的**结构化** JSON（与 `answer_text` 同源同优先级）。
   *
   *   「更正答案」弹窗必须拿它预填，不能去反解析 `answer_text`：
   *   `；` 分空、`/` 分同义都是**展示**分隔符，老师完全可能在某一空里
   *   写含 `/` 的内容，反解析会把一条答案劈成两条。
   */
  answer: Record<string, unknown>
  /** ★ 答案解析（同上；部分老卷子没有解析，为空串） */
  explanation_text: string
  graded: number
  /**
   * ★★ 整题的小问清单（独立题为空数组）。
   *
   *   阅卷页「逐问给分」的唯一数据源：序号 / 题型 / 配分 / 参考答案
   *   全部来自后端 —— 前端不自己算配分，也不自己派生答案文本
   *   （两套口径必然漂移，且漂移时不抛异常）。
   */
  sub_questions: ReviewSubQuestion[]
}

/** 阅卷页的一个小问（只读展示 + 给分目标）。 */
export interface ReviewSubQuestion {
  no: number
  qtype: string
  type_label: string
  stem_text: string
  /** Decimal 字符串 */
  score: string
  answer_text: string
}

export interface ReviewScoreResult {
  score_id: number
  state: ScoreState
  score: string
  updated_at: string
  /** 该题最新进度（不是整卷）。★ 四个数一起给：前端不再自己相减 */
  item_progress: {
    graded: number
    needs_review: number
    pending: number
    total: number
  }
  /**
   * ★ 下一份要老师看的。
   *
   *   `kind` 是关键：
   *     `review`  = 本题还有待复核（**优先**，老师唯一要动脑的）
   *     `pending` = 待复核清完了，给下一份未批
   *
   *   `null` 表示**本题真的没有可看的了**（待复核与未批都空）——
   *   只有这时阅卷页才允许跳到下一题。
   */
  next_student: {
    student_id: number
    student_no: string
    student_name: string
    kind: 'review' | 'pending'
  } | null
}

export interface ReviewSummary {
  assignment_id: number
  title: string
  items: ReviewItemProgress[]
  overall: { graded: number; total: number }
  /** 0–1 小数 */
  progress: number
  finished: boolean
  students: number
}

/** 阅卷页左栏：主观题清单 + 逐题进度。★ 只含主观题。 */
export async function getReviewItems(
  assignmentId: number,
): Promise<ReviewItemsResult> {
  return http.get<ReviewItemsResult>(
    `/api/v1/grading/assignments/${assignmentId}/review/items/`,
  )
}

/**
 * 某题的逐份学生清单。
 *
 * @param filter `pending` 只看未批（连着批时用），`all` 全部
 * @param ensureCrops ★ 默认 true：缺切图的会**现生成**（历史卡也能直接批）
 */
export async function getReviewStudents(
  assignmentId: number,
  paperItemId: number,
  q: { filter?: 'pending' | 'all'; page?: number; pageSize?: number
       ensureCrops?: boolean } = {},
): Promise<ReviewStudentsResult> {
  return http.get<ReviewStudentsResult>(
    `/api/v1/grading/assignments/${assignmentId}/review/items/`
    + `${paperItemId}/students/`,
    {
      filter: q.filter ?? 'all',
      page: q.page ?? 1,
      page_size: q.pageSize ?? 50,
      // ★ 默认 0（2026-11-21）：列表现生成切图会把「打开一道题」变成
      //   几十秒的写库风暴（每人一张整页图解码 + 裁剪）。
      //   缺的按份补 —— 批到谁补谁，见 `ScanFillBlankService.grade_one`。
      ensure_crops: q.ensureCrops === true ? 1 : 0,
    },
  )
}

/**
 * 阅卷时就地更正**这道题在这份卷上**的标准答案。
 *
 * ★ 写的是卷面快照，不是题库：已定稿卷子的答案被刻意冻结
 *   （改题库对这份卷无效）。要不要顺带改题库由 `sync_to_question` 决定。
 * ★ 不改任何已落库的成绩：返回的 `affected_scores` 是「已按旧答案判过
 *   的份数」，供界面提示，不自动重批。
 */
export interface CorrectAnswerPayload {
  answer: Record<string, unknown>
  /** 同时把新答案写回题库（下届组卷复用）。默认 false */
  sync_to_question?: boolean
  /** 审计理由（可空，服务端给默认文案） */
  reason?: string
}

export interface CorrectAnswerResult {
  paper_item_id: number
  answer: Record<string, unknown>
  /** 服务端重新派生的展示文本——直接覆盖右栏，别在前端再拼一遍 */
  answer_text: string
  synced_to_question: boolean
  affected_scores: number
  corrected_at: string
}

export async function correctAnswer(
  assignmentId: number,
  paperItemId: number,
  body: CorrectAnswerPayload,
): Promise<CorrectAnswerResult> {
  return http.post<CorrectAnswerResult>(
    `/api/v1/grading/assignments/${assignmentId}/review/items/`
    + `${paperItemId}/answer/`,
    body,
  )
}

/**
 * 保存一道题的分并返回下一位。
 *
 * ★ 越界（> 配分）抛 `ApiError`，`code = GRADING.SCORE_EXCEED_MAX`；
 *   重复给分视为**修改**（`TEACHER_MODIFIED`），不新增记录。
 */
export async function reviewScore(
  assignmentId: number,
  body: { student_id: number; paper_item_id: number; score?: number
          reason?: string; sub_scores?: Record<string, number>
          /**
           * ★ 本次分数是「采纳 AI 建议」得来的。
           *
           *   只用于**留痕**（写 `score_points.ai_adopted` + 一条独立审计），
           *   不改变分数本身的含义：落了 `subs` 就是教师确认过的真分。
           *   P2 的置信度校准要靠这一对样本区分「AI 建议被原样采纳」与
           *   「教师自己填的」，所以必须如实传，不能图省事恒为 true。
           */
          ai_adopted?: boolean },
): Promise<ReviewScoreResult> {
  return http.post<ReviewScoreResult>(
    `/api/v1/grading/assignments/${assignmentId}/review/score/`,
    body,
  )
}

/** 整卷主观题完成情况（批完后的汇总页）。 */
export async function getReviewSummary(
  assignmentId: number,
): Promise<ReviewSummary> {
  return http.get<ReviewSummary>(
    `/api/v1/grading/assignments/${assignmentId}/review/summary/`,
  )
}

/**
 * 取切图**字节**（不是 URL）。
 *
 * ★★ 为什么不直接给 `<img src="/api/v1/...">`：
 *   资产接口要 `Authorization: Bearer`，而 `<img>` **带不上自定义头**。
 *   所以统一走后端中转 + `fetchBlob`。
 *
 * ★ 调用方**必须**在切换学生 / 离开页面时 `URL.revokeObjectURL`，
 *   否则 45 张切图会一直占着内存（实测切图 200–400KB/张）。
 *
 * 后端顺序：该题切图 → 该生整页校正图 → 原图。
 * 回退整页图时响应头带 `X-Zf-Fallback: PAGE`，前端据此决定
 * 「显示整页 + 高亮 rect」而不是「裁剪图」。
 */
export async function getReviewCrop(
  assignmentId: number,
  paperItemId: number,
  studentId: number,
  signal?: AbortSignal,
): Promise<Blob> {
  return fetchBlob(
    `/api/v1/grading/assignments/${assignmentId}/review/items/`
    + `${paperItemId}/crop/`,
    { query: { student_id: studentId }, signal },
  )
}

// ══════════════════════════════════════════════════
//  展示辅助
// ══════════════════════════════════════════════════

/**
 * 评分记录状态（**题目维度**：一条作答 / 一道题）。
 *
 * ★★ 术语口径（2026-12-04 定稿，两张表一起改，别只改一处）：
 *
 *   | 维度 | 词 | 含义 |
 *   |---|---|---|
 *   | 学生（整份卷） | **待批改** | 已交卷且 `grading_state != DONE`；细分「待自动批改 / 待人工批改」 |
 *   | 学生（整份卷） | 已批改 | `DONE`：该批的批了、该录的录了 |
 *   | 题目（一条作答） | **待录分** | 机器判不了，必须老师逐题给分 |
 *   | 题目（一条作答） | 待复核 | 机器判了但没把握，只要核一眼 |
 *
 *   这张表是**题目维度**，所以 `PENDING` 叫「未出分」而不是「待批改」——
 *   两者一个是题、一个是卷，同名会让「待批改 4」到底是 4 人还是 4 题
 *   永远说不清（实测老师会在两个页面上互相印证，然后发现对不上）。
 */
export const SCORE_STATE_LABEL: Record<string, string> = {
  PENDING: '未出分',
  AUTO_GRADED: '机器已判',
  NEEDS_REVIEW: '待复核',
  MANUAL_ENTERED: '已录分',
  TEACHER_CONFIRMED: '已确认',
  TEACHER_MODIFIED: '已改分',
  VOID: '已作废',
}

/** 未知评分状态统一中文。 */
export function scoreStateLabel(code: string | null | undefined): string {
  if (!code) return '—'
  return SCORE_STATE_LABEL[code] ?? `未知状态（${code}）`
}

/**
 * 批改状态（规格 1.1，**学生维度**：一名学生的一整份卷）。
 *
 * ★ 「待人工录分」改「待人工批改」（2026-12-04）：与「待自动批改」并列时，
 *   「录分」是题目维度的动作（一道一道给分），挂在整份卷上就变成了
 *   第四个说法 —— 老师对不上「待录分 N 人」和「待批改 4」是不是一件事。
 *   现在整份卷只用「批改」一个词根，题目维度只用「录分 / 复核」。
 *
 * ★ `待批改`（聚合）不在本表里：它是 PENDING_AUTO ∪ PENDING_MANUAL，
 *   由后端 `counts.pending_grade` 直接给，前端不自己数（数漏一态不报错）。
 */
export const GRADING_STATE_LABEL: Record<string, string> = {
  NOT_SUBMITTED: '未交卷',
  PENDING_AUTO: '待自动批改',
  PENDING_MANUAL: '待人工批改',
  DONE: '已批改',
}

export const GRADING_STATE_TONE: Record<
  string,
  'info' | 'success' | 'warning' | 'danger'
> = {
  NOT_SUBMITTED: 'info',
  PENDING_AUTO: 'warning',
  PENDING_MANUAL: 'warning',
  DONE: 'success',
}

export function gradingStateLabel(code: string | null | undefined): string {
  if (!code) return '—'
  return GRADING_STATE_LABEL[code] ?? `未知状态（${code}）`
}

export const SCORE_STATE_TONE: Record<
  string,
  'info' | 'success' | 'warning' | 'danger'
> = {
  AUTO_GRADED: 'info',
  NEEDS_REVIEW: 'warning',
  TEACHER_CONFIRMED: 'success',
  TEACHER_MODIFIED: 'success',
  VOID: 'danger',
}

/** 一个 0–1 小数 → 百分数（★ 全站比例都是 0–1 小数）。 */
export function pct(v: number | null | undefined, digits = 0): string {
  if (v === null || v === undefined || Number.isNaN(v)) return '—'
  return `${(v * 100).toFixed(digits)}%`
}

export function scoreText(row: ScoreRow): string {
  // ★★ 待复核的记录库里存的是 0 分（因为 `SCORE_FINAL_STATES` 不含
  //   `NEEDS_REVIEW`，它不进统计），可界面上写「0.0 / 2」会与旁边那句
  //   「不给 0 分，转人工核对」自相矛盾 —— 老师会以为已经判了 0。
  //   （2026-11-22 截图验收时抓到：待人工确认表 43 行全是 0.0 / 2。）
  if (row.state === 'NEEDS_REVIEW') {
    return `待定 / ${Number(row.max_score).toFixed(0)}`
  }
  return `${Number(row.score).toFixed(1)} / ${Number(row.max_score).toFixed(0)}`
}

/** 扣分理由的文字（后端两种键名都出现过）。 */
export function reasonText(r: { detail?: string; reason?: string }): string {
  return r.detail || r.reason || ''
}

export interface GradingBoardTotals {
  assignments_todo: number
  needs_review: number
  pending_manual: number
  pending_ai_tags: number
  unassigned_scans: number
}

export interface GradingBoardItem {
  assignment_id: number
  title: string
  status: string
  classroom_id: number
  classroom_name: string
  paper_id: number
  paper_title: string
  published_at: string | null
  total_students: number
  submitted_count: number
  item_count: number
  pending_manual_count: number
  needs_review_count: number
  pending_ai_tags_count: number
  unassigned_scan_count: number
  pending_total: number
}

export interface GradingBoard {
  totals: GradingBoardTotals
  items: GradingBoardItem[]
}

export async function getGradingBoard(
  params: { scope?: 'todo' | 'all'; classroomId?: number; limit?: number } = {},
): Promise<GradingBoard> {
  return http.get<GradingBoard>('/api/v1/grading/board/', {
    scope: params.scope ?? 'todo',
    classroom_id: params.classroomId,
    limit: params.limit ?? 30,
  })
}
