/**
 * 扫描/拍照填空题的 AI 自动批改（切图 → 视觉转录 → 判等 → 落分）。
 *
 * ★★ 与 `fillBlankEquiv.ts`（AI 判等）的区别，别混：
 *
 *   |          | 判等（ai-fill-equiv）      | 本文件（ai-scan-fill-blank）      |
 *   |----------|---------------------------|-----------------------------------|
 *   | 适用对象 | **线上**作答、规则拿不准的  | **扫描/拍照**、根本还没判过的       |
 *   | 输入     | 学生已经写下的文字答案      | 一张手写题块图                     |
 *   | 做什么   | 判「意思是否等价」          | 先认字，再判等，再落分              |
 *   | 会改分吗 | 高置信才改                  | 会：判对直接进统计（教师可覆盖）     |
 *
 *   ★ 一句话：判等是「看一眼」，批改是「从头判一遍」。扫描卷上
 *     学生压根没有文字答案，判等无从下手——这才是「填空没有 AI 阅卷」的由来。
 */
import { http } from './http'

/**
 * 单份批改结果 —— **两种题型共用一套键名**（`AiGradeResult`）。
 *
 * ★★ 为什么必须共用：填空题走 `ai-scan-fill-blank`（视觉转录 → 判等），
 *   主观题走 `ai-auto-grade`（逐评分点 → 双评 → 判决）。两条后端链路不同，
 *   但前端只有**一个队列**。若各返回一套键名，模板里迟早出现
 *   「填空有分数、主观题显示 —」这类只在某题型上出现的空列，
 *   而且不报错。
 */
export interface AiGradeResult {
  /** 直通后端，不在前端重新发明 */
  status:
    | 'OK'
    | 'NEEDS_REVIEW'
    | 'SKIPPED_LOCKED'
    | 'SKIPPED_NOT_FILL_BLANK'
    | 'SKIPPED_NOT_SUBJECTIVE'
    | 'SKIPPED_DISABLED'
    | 'SKIPPED_NOT_AUTO_TYPE'
    | 'SKIPPED_DUAL_UNAVAILABLE'
    | 'NO_CROP'
    | 'FAILED'
  /** AI 从图里认出来的字（仅填空）。教师判断这条结论该不该信，全靠它。 */
  transcription: string | null
  transcription_confidence: number | null
  score: string | null
  max_score: string | null
  /** 逐小问得分（主观题整题）；空表示独立题或不适用 */
  subs?: Array<{
    no: number
    score: string | null
    max: string | null
    reason?: string
  }>
  method: string | null
  state: string | null
  equivalent?: boolean | null
  confidence: number | null
  /** 判定码（主观题）：OK / LOW_CONFIDENCE / POINT_UNJUDGED / DUAL_DISAGREE … */
  rule?: string | null
  note: string
  error: string
  cost_yuan: number
  /**
   * 这道题的最新进度（后端随每份结果一起回）。
   * ★ 左栏标签要**逐份**变：靠这个数字直接赋值，不再用 `total - graded`
   *   自己相减（那会把待复核算进未批，标签永远对不上）。
   */
  item_progress?: AiItemProgress
}

/** 单题进度四件套（后端唯一口径，前端不推导）。 */
export interface AiItemProgress {
  graded: number
  needs_review: number
  pending: number
  total: number
}

/** 旧名保留：填空题的调用点与相册脚本都在用它，改名只evolves语义不改契约。 */
export type ScanFillResult = AiGradeResult

/** 整题批量结果：逐份状态都要能摊开看，不能只给一个总数。 */
export interface ScanFillBatchResult {
  status: 'OK' | 'PARTIAL' | 'SKIPPED_NOT_FILL_BLANK'
  total: number
  /** 直接给分（进统计）的份数 */
  graded: number
  /** 转人工复核的份数 */
  needs_review: number
  skipped: number
  failed: number
  error?: string
  items: Array<ScanFillResult & { student_id: number }>
}

/** 批一份（某个学生的某道填空题）。 */
export async function scanGradeOne(
  assignmentId: number,
  body: {
    studentId: number
    paperItemId: number
    /** 对「上次判定存疑」的记录重跑；默认不吃二遍成本 */
    force?: boolean
    maxCostYuan?: number
  },
): Promise<ScanFillResult> {
  const res = await http.post<ScanFillResult>(
    `/api/v1/grading/assignments/${assignmentId}/ai-scan-fill-blank/`,
    {
      student_id: body.studentId,
      paper_item_id: body.paperItemId,
      force: body.force ?? false,
      max_cost_yuan: body.maxCostYuan ?? null,
    },
  )
  return res
}

/**
 * 批一份**主观题**：逐评分点推理（双评）→ 过闸自动落分 / 异常转人工。
 *
 * ★ 与 `scanGradeOne` 同一结果契约；与「AI 评分建议」的区别是：
 *   建议只写建议，这个**会落分**（AUTO_GRADED）或**暂记 + 待复核**
 *   （NEEDS_REVIEW）。落分依据见后端 `classify_auto` 的六类异常。
 */
export async function aiAutoGradeOne(
  assignmentId: number,
  body: { studentId: number; paperItemId: number; maxCostYuan?: number },
): Promise<AiGradeResult> {
  return http.post<AiGradeResult>(
    `/api/v1/grading/assignments/${assignmentId}/ai-auto-grade/`,
    {
      student_id: body.studentId,
      paper_item_id: body.paperItemId,
      max_cost_yuan: body.maxCostYuan ?? null,
    },
  )
}

/** 批整题（这个班这道填空题一次批完）。 */
export async function scanGradeItem(
  assignmentId: number,
  body: {
    paperItemId: number
    studentIds?: number[]
    maxStudents?: number
    force?: boolean
    maxCostYuan?: number
  },
): Promise<ScanFillBatchResult> {
  const res = await http.post<ScanFillBatchResult>(
    `/api/v1/grading/assignments/${assignmentId}/ai-scan-fill-blanks/`,
    {
      paper_item_id: body.paperItemId,
      student_ids: body.studentIds ?? [],
      max_students: body.maxStudents ?? null,
      force: body.force ?? false,
      max_cost_yuan: body.maxCostYuan ?? null,
    },
  )
  return res
}

// ══════════════════════════════════════════════════════════
//  AI 批改窗口的队列模型
//
//  ★★ 为什么队列在前端而不是后端：每份都要调一次视觉模型（8–15 秒），
//     整班 40 多份就是 8 分钟。这批活塞进一个 HTTP 请求会被网关切断，
//     而切断时后端仍在跑 —— 老师看到「失败」重试，同样那批图再花一次钱。
//     所以**逐份一个请求**，队列由前端掌握：能暂停、能终止、能关窗后台跑。
// ══════════════════════════════════════════════════════════

/**
 * 单份在队列里的状态。
 * ★ `skipped` / `failed` 必须分开：前者是「本来就该跳过」（已定稿），
 *   后者是「这一份出事了」（没有切图、模型报错），需要老师回头处理。
 */
export type AiGradeTaskStatus =
  | 'queued'      // 还没轮到
  | 'running'     // 正在认字
  | 'graded'      // 已直接给分（进统计）
  | 'review'      // 已转人工复核
  | 'skipped'     // 跳过（已定稿 / 已批过 / 非填空）
  | 'failed'      // 失败（无切图 / 模型报错），需人工兜底
  | 'cancelled'   // 被终止，没跑

/** 队列里的一份。字段是**渲染所需的全部**，不在模板里再算。 */
export interface AiGradeTaskRow {
  studentId: number
  studentNo: string
  studentName: string
  /**
   * 派发时的原始序号（第几份）。
   * ★ 列表会按「当前焦点置顶 + 已完成往后排」重排，**显示序号必须用它**，
   *   不能用 `v-for` 的下标 —— 否则「第 5 份」会随排序跳来跳去。
   */
  seq: number
  status: AiGradeTaskStatus
  /** AI 从图里认出来的字；老师判断「这分能不能信」的唯一依据 */
  transcription: string | null
  transcriptionConfidence: number | null
  /**
   * 逐小问得分（主观题整题）。
   * ★ 主观题没有「转录」，它给的是**按评分点的分**：
   *   不把 subs 带上来，这一行就只能写「没认出内容」——
   *   而它其实判得很清楚（截图 08 抓到的假象）。
   */
  subs?: Array<{ no: number; score: string | null; max: string | null }>
  score: string | null
  maxScore: string | null
  note: string
  error: string
  /** 这一份是「上次存疑，本次强制重批」 */
  forced: boolean
  /** 耗时（毫秒）：让老师感知「为什么慢」，而不是以为卡死了 */
  elapsedMs: number | null
}

/**
 * 服务端的**批改记录**行（2026-11-22 新增）。
 *
 * ★★ 为什么要单独一套：`AiGradeTaskRow` 是**本次运行**的队列（前端自己
 *   攒出来的），而「一键后台批改」跑在服务端（`TaskRun`），它写进库里的
 *   那些结果前端一行都不知道 —— 于是老师回到阅卷页想复核 AI 认成了什么，
 *   下方框里空空如也。这一套直接读 `ScoreResult`，刷新、换设备都在。
 *
 * ★ 与队列行**不合并**：队列有 queued/running/skipped 这些只属于
 *   「这一次派发」的状态，混进历史记录里会让「18 份里 5 份跳过」
 *   这种本次汇报和历史结果纠缠在一起，说不清哪句是事实。
 */
export interface AiRecordRow {
  scoreId: number
  studentId: number
  studentNo: string
  studentName: string
  /** 已落分的分数（字符串，Decimal 直传） */
  score: string
  maxScore: string
  /** 评分状态中文（机器已判 / 待复核 / 教师已确认 / 教师已改分 …） */
  stateLabel: string
  /** 是否「机器判不准，等老师看」 */
  needsReview: boolean
  /** 谁给的这分：AI·看图 / 机器·涂点 / 人工 … */
  methodLabel: string
  /** AI 认出的字（填空）；主观题为空 */
  transcription: string
  transcriptionConfidence: number | null
  /** 机器自己写的原因（判不准/漏读/裁切等） */
  reason: string
  /** 判分依据（如「第1空：精确匹配」），比 reason 更偏技术 */
  ruleDetail: string
}

/** 批改方式的中文名。★ 一个口径只写一次，别在模板里散落字符串。 */
export const METHOD_LABEL: Record<string, string> = {
  AUTO_EXACT: '机器·涂点',
  AUTO_NORMALIZED: '机器·归一',
  AUTO_FUZZY: '机器·模糊',
  AUTO_SYNONYM: '机器·同义',
  AI_EQUIV: 'AI·判等',
  AI_TRANSCRIBE: 'AI·看图',
  AI_SUBJECTIVE: 'AI·判分',
  MANUAL: '人工',
  MANUAL_AGGREGATE: '人工·整题',
}

export function methodLabel(method: string): string {
  return METHOD_LABEL[method] ?? method ?? ''
}

/** 批改窗口的完整运行态。整块由阅卷页持有，组件只读。 */export interface AiGradeRunState {
  /** 窗口是否可见。★ 关窗 ≠ 停止：关窗只把 `open` 置 false，队列照跑 */
  open: boolean
  /** 排队 / 跑 / 暂停 / 终止中 / 完 / 停 / 出错 */
  phase: 'idle' | 'running' | 'paused' | 'stopping' | 'done' | 'stopped' | 'error'
  itemId: number | null
  itemSeq: number | null
  /** 这一题走的是哪条链路（只影响文案，不影响渲染结构） */
  kind: 'FILL_BLANK' | 'SUBJECTIVE' | ''
  /** 跟随预览：批到谁就把预览与分数框切到谁（老师可关） */
  follow: boolean
  /** 跟随时的提示：这一份老师手动改过 / AI 结果未写入输入框 */
  followNote: string
  maxScore: string
  stemText: string
  rows: ScanFillTaskRow[]
  done: number
  total: number
  graded: number
  review: number
  skipped: number
  failed: number
  /** 累计花费（元）：视觉转录按实测 0 元，仍照实显示，不为好看省略 */
  cost: number
  /** 一句话结论（跑完/终止后填） */
  message: string
  /** 本题批完后自动切到的下一题；null 表示没有下一题可批 */
  next: { itemId: number; seq: number; pending: number } | null
  /** 跑批期间老师换过题，结束后没有抢导航，需要提示回哪一题看结果 */
  leftItem: { seq: number } | null
  /**
   * 当前聚焦的那一份（预览里正在看的那个学生）。
   * ★ 队列列表据此把它排到第一行并高亮：老师批到第 7 份时，
   *   第 7 行就在眼前，不用在一屏 40 行里往下翻找。
   */
  focusStudentId: number | null
  /** 本次批改开始时间（毫秒）；持久化后用于说明「什么时候批的」 */
  startedAt: number | null
  /** 本次批改结束时间（毫秒）；未结束为 null */
  finishedAt: number | null
}

// 旧名兼容（组件与页面已改用新名，保留别名避免外部脚本引用断裂）
export type ScanFillTaskStatus = AiGradeTaskStatus
export type ScanFillTaskRow = AiGradeTaskRow
export type ScanFillRunState = AiGradeRunState

/** 能把结果归到队列状态上的唯一入口（别在模板里各判各的）。 */
export function classifyResult(r: AiGradeResult): AiGradeTaskStatus {
  if (r.status === 'OK') {
    return r.state === 'NEEDS_REVIEW' ? 'review' : 'graded'
  }
  if (r.status === 'NEEDS_REVIEW') return 'review'
  // ★ 一切 `SKIPPED_*`（已定稿 / 非本题型 / 机构没开 / 双评没配够）
  //   都是「本来就该跳过」，不是故障 —— 用前缀判，避免每加一个跳过原因
  //   就漏一处，于是它被显示成红色「失败」。
  if (r.status.startsWith('SKIPPED')) return 'skipped'
  // ★ 没有切图 / 判分失败：这一份需要老师回头处理，不能混进「跳过」
  return 'failed'
}

/** 队列状态 → 中文标签（窗口内逐行显示）。 */
export function taskStatusLabel(s: AiGradeTaskStatus): string {
  // ★ 面向教师一律说「待复核」（2026-11-21 术语统一）：
  //   「转人工」是后端的动作描述，不是老师要执行的状态名。
  return {
    queued: '排队中',
    running: '识别中',
    graded: '已批改',
    review: '待复核',
    skipped: '已跳过',
    failed: '失败',
    cancelled: '未派发',
  }[s]
}

/** 结果 → 一句人话（与后端 `_scan_fill_message` 同口径，前端本地提示用）。 */
export function scanFillSummary(r: AiGradeResult): string {
  const seen = r.transcription ? `（AI 认作「${r.transcription}」）` : ''
  if (r.status === 'OK') {
    if (r.state === 'NEEDS_REVIEW') {
      return `已批改，待复核${seen}：${r.note || '结论不确定'}`
    }
    return `AI 判分 ${r.score} / ${r.max_score} 分${seen}，可覆盖`
  }
  if (r.status === 'NEEDS_REVIEW') {
    return `待复核${seen}：${r.error || r.note || '结论不确定'}`
  }
  // ★ 一律优先回显后端给的 `note`：它写着**为什么**跳过
  //   （「机构未开启」「未配置双评」「作文只给建议」），
  //   前端自己编一句话会把原因抹平，老师就不知道该找谁开开关。
  if (r.status.startsWith('SKIPPED')) return r.note || '已跳过'
  if (r.status === 'NO_CROP') return '这道题没有题块切图，无法转录'
  return '判分失败，可稍后重试'
}

// ══════════════════════════════════════════════════════════
//  整卷「一键后台批改」（2026-11-21）
//
//  ★★ 与上面那个前端队列的分工：
//     · 队列（`AiGradeRunState`）：按**一题**看 45 个人，老师盯着进度；
//     · 本组：按**整卷**一次丢后台，关页面也在跑，回来看异常题。
//     两者**必须互斥**：后台任务 RUNNING 时把队列的「开始批改」置灰，
//     否则同一份判两遍、钱花两遍（`grade_one` 的 `_LOCKED_STATES`
//     只挡「教师已定稿」，挡不住「机器刚批完还没定稿」）。
//
//  ★ 费用按 token 折算，不是「份数 × 常数」：旧口径高估 5 倍，
//    见 `docs/扫卷自动化-开发方案.md` 3.3。
// ══════════════════════════════════════════════════════════

export interface ScanFillBlankEstimate {
  calls: number
  tokens_in: number
  tokens_out: number
  /** 单份（含 20% 余量与判等折算） */
  per_call_yuan: number
  raw_yuan: number
  /** 已向上取整到 0.1 元 */
  total_yuan: number
  /**
   * `route`     —— 平台代付，这个数就是会扣的钱
   * `reference` —— 机构自带 Key，路由价为 0，这里是**参考价**
   * `none`      —— 没有可用路由，估不出来
   */
  price_source: 'route' | 'reference' | 'none'
  provider: string
  model: string
  /** 基准从哪来：org（本机构）/ platform（全平台）/ fallback（内置常量） */
  basis: { source: string; sample_size: number; in: number; out: number }
  equiv: { calls: number; rate: number; total_yuan: number; price_source: string }
  limit_yuan: number
  needs_confirm: boolean
}

export interface ScanFillBlankPrecheck {
  total: number
  skipped_locked: number
  skipped_review: number
  item_ids: number[]
  estimate: ScanFillBlankEstimate
  needs_confirm: boolean
  running_run_id: number | null
}

export interface ScanFillBlankJob {
  run_id: number | null
  status: string | null
  status_label?: string
  done: number
  total: number
  failed: number
  result: Record<string, unknown>
  error: string
  estimate: ScanFillBlankEstimate | null
  cancel_requested?: boolean
  /** 进程中断被判定为失败（不是老师点的取消） */
  stale?: boolean
  /** 无任务时后端顺带返回的预检结果 */
  precheck?: ScanFillBlankPrecheck
}

export interface ScanFillBlankSubmitResult {
  run_id: number | null
  submitted: boolean
  /** 已有任务在跑，复用了它而不是新建 */
  reused: boolean
  total: number
  skipped_locked: number
  skipped_review: number
  estimate: ScanFillBlankEstimate
}

const jobBase = (assignmentId: number): string =>
  `/api/v1/grading/assignments/${assignmentId}/ai-scan-fill-blanks/job`

export async function getScanFillBlankJob(
  assignmentId: number,
): Promise<ScanFillBlankJob> {
  return http.get<ScanFillBlankJob>(`${jobBase(assignmentId)}/`)
}

export async function submitScanFillBlankJob(
  assignmentId: number,
  body: {
    paper_item_ids?: number[]
    force?: boolean
    /** 预估超上限时必须显式传 true，否则后端 400 且不投递 */
    confirm_cost?: boolean
  } = {},
): Promise<ScanFillBlankSubmitResult> {
  return http.post<ScanFillBlankSubmitResult>(`${jobBase(assignmentId)}/`, body)
}

export async function cancelScanFillBlankJob(
  assignmentId: number,
): Promise<{ cancelled: boolean; run_id: number | null }> {
  return http.post<{ cancelled: boolean; run_id: number | null }>(
    `${jobBase(assignmentId)}/cancel/`,
    {},
  )
}

/** 后台任务在跑（前端据此置灰逐份队列）。 */
export function jobIsRunning(job: ScanFillBlankJob | null): boolean {
  return !!job && (job.status === 'PENDING' || job.status === 'RUNNING')
}

/** 钱的口径一句话：自带 Key 时千万不能说成「平台会扣」。 */
export function priceHint(est: ScanFillBlankEstimate | null): string {
  if (!est) return ''
  if (est.price_source === 'reference') {
    return '参考价，实际由机构向厂商结算'
  }
  if (est.price_source === 'none') {
    return '未配置可用模型，金额无法估算'
  }
  return ''
}

/** token 数的紧凑写法：204060 → 204k */
export function compactTokens(n: number): string {
  if (n >= 10000) return `${Math.round(n / 1000)}k`
  return String(n)
}

