/**
 * 试卷导入 API（`ingest`）。
 *
 * ★★ 上传走 **multipart**，不能用 `http.post`（那个会 `JSON.stringify`）。
 *   这里单独一个 `upload`，但仍复用同一套信封解析与错误语义 ——
 *   否则「上传失败」会变成一句 `Unexpected token`。
 */

import { ApiError, BusinessBranch, fetchBlob, http, tokenStore } from './http'

/**
 * 整题里的一个小问（对应 `Question.sub_questions[i]`）。
 *
 * ★ 小问不是题目：它没有自己的题号、不进组卷池、不单独计题量。
 *   序号 `no` 由**服务端**重排（删除某一问后前端不要自己编号）。
 */
export interface SubQuestion {
  no: number
  stem_text: string
  stem_html?: string
  /** 填空 / 简答 / 判断 / 单选 / 多选 / 计算 / 作图 / 分析 */
  qtype: string
  options: Array<{
    label: string
    content_text: string
    content_html?: string
    is_correct?: boolean
  }>
  answer: Record<string, unknown>
  /** 答案的展示文本（`(n) …` 由父题汇总时用） */
  answer_text?: string
  /** 逐问解析（2026-11-07）。★ 键名与入库白名单一致 ——
   *  后端 `_validate_sub_questions` 是严格白名单，写成 `explanation`
   *  会在入库时静默消失。 */
  explanation_text?: string
  /** 卷面配分；0 = 还没定 */
  score: number
  /** 切题时记下的位置（配图归属按小问的 y 区间判） */
  page?: number | null
  y0?: number | null
  bbox?: number[] | null
  warnings?: string[]
}

export interface IngestItem {
  id: number
  seq: number
  status: 'PENDING' | 'CONFIRMED' | 'EDITED' | 'DISCARDED'
  stem_text: string
  qtype: string
  options: Array<{ label: string; content_text: string }>
  answer_raw: string
  answer: Record<string, unknown> | null
  stem_bbox?: number[] | null
  node_confidence?: number | null
  option_layout?: '' | '1x4' | '2x2' | '1x1'
  figure_layout?: '' | 'below' | 'right' | 'grid2'
  ai_review?: IngestAIReview | null
  health?: {
    is_clean: boolean
    severity?: 'broken' | 'incomplete' | 'clean'
    reasons: Array<{ code: string; label: string }>
    broken_reasons?: Array<{ code: string; label: string }>
    incomplete_reasons?: Array<{ code: string; label: string }>
  }
  /**
   * 答案来源（2026-11-09）：
   * `PAPER` 卷面自带 / `ANSWER_FILE` 答案册 / `AI` AI 建议 /
   * `MANUAL` 老师手改 / `''` 存量批次（没有这个概念）。
   * ★ 徽标按它换：答案册是**人工确认过的输入**，不能与「AI 建议」同款 ——
   *   后者要复核，前者不必。
   */
  answer_source?: 'PAPER' | 'ANSWER_FILE' | 'AI' | 'MANUAL' | ''
  /** 答案册这一题的命中明细（没命中时为 `null`） */
  answer_file?: {
    orig_no: number
    section_index: number | null
    section_key: string
    /** `KEY` = 按题号命中；`ORDER` = 按顺序贴（没有独立证据） */
    aligned_by: 'KEY' | 'ORDER'
    text: string
    file_line: number
    /** `true` = 卷面与答案册一致 */
    agree: boolean | null
    /** 卷面与答案册不一致：两边各自的值，等老师选 */
    conflict: { paper: string; file: string } | null
    unparsed?: boolean
  } | null
  explanation: string
  group_title: string
  group_shared_figure?: {
    asset_id: number
    url: string
    source_seq: number | null
    group_title: string
  } | null
  shared_material?: {
    text?: string
    prompt?: string
    asset_id: number | null
    asset_ids?: number[]
    start: number
    end: number
    source_seq?: number
  } | null
  node_id: number | null
  /** 难度 1–5（★ 审核时逐题确认，2026-10-17 口径） */
  difficulty: number | null
  /**
   * 结构：`single` 独立题 / `multi` 整题（材料题干 + 小问）/
   * `group` 共用先决条件说明（不是题目，不入库）。
   * ★ 2026-11-07 整题化：不再有 `child`（小题不再是独立条目）。
   */
  kind: 'single' | 'multi' | 'group'
  /** 小题在组内的序号（1 起） */
  group_seq: number
  /**
   * 整题的小问（`kind === 'multi'` 时非空）。
   * ★ 小问**不是题目**：不进组卷池、不单独计入题量，序号由服务端重排。
   */
  sub_questions?: SubQuestion[]
  /** 从 PDF 里抽出的配图（asset_id + 位置 + 归属） */
  figures: Array<{
    asset_id: number
    page: number
    /** PDF **点**（pt）。切题时从 PDF 抽图得到，与页图 px 差 2.778 倍 */
    bbox?: number[]
    /**
     * 同一张图的 bbox，换算成 **200dpi 页图 px**（P4 · 2026-11-02）。
     * ★ 裁剪对话框预填选区、`suggestMontage`、`SelectionCanvas` 全是这个口径。
     * ★ 前端**不许**拿 `bbox` 自己乘 2.778：画布的坐标只有一个口径，
     *   换算在 `rect_pts_to_px` 里做一次。这个字段就是那份结果。
     */
    bbox_px?: number[]
    width?: number
    height?: number
    montage_candidate?: boolean
    is_ai_sketch?: boolean
    /**
     * 在卷面上的显示比例（2026-11-10 需求 1）。
     * ★ 语义是**相对原尺寸**：1.0 / 缺省 = 按自身 dpi 的物理尺寸。
     *   入库后落到 `QuestionImage.source_ref.display_scale`，组卷再落到
     *   `PaperItem.figure_display_scale`，导出按它排版 —— 不是只看不印。
     */
    display_scale?: number
    /** STEM / MATERIAL / OPTIONS / OPTION_A..D */
    attach_point?: string
    /** CAPTION / OPTION_POS / OPTION_EMPTY_TEXT / SEQUENCE / AMBIGUOUS / MANUAL */
    binding_method?: string
    binding_confidence?: number
    /**
     * 这张图的归属是「猜的」，需要老师确认。
     * ★ 判据由后端给（G2 · 2026-11-02）：次优方向、顺序兜底、
     *   两张图抢同一字母都算。界面不要自己按置信度阈值推断 ——
     *   存量 45 张 SEQUENCE 的 confidence 都是 0.60，那是历史值不是判据。
     */
    needs_review?: boolean
    /**
     * 老师确认过这张图的归属（第七轮）。
     * ★ 有它就不再按 `binding_method` 兜底判「待确认」——
     *   否则确认后 `binding_method` 还是 SEQUENCE，标签会一直挂着。
     * ★ 它**不改变组卷门禁**：入库后的 `QuestionImage` 仍是待确认。
     */
    confirmed_at?: string
    confirmed_by?: number
    confirm_method?: string
    /** 归属依据明细（点「为什么挂在这」时展示） */
    attach_debug?: {
      candidates?: Array<{
        label?: string
        owner?: number
        dx?: number
        dy?: number
        kind?: string
        score?: number
      }>
      chosen?: { label?: string; method?: string; attach_point?: string } | null
      reason?: string
      /** 被本判据推翻的原判定（如「原图注『第19题图』」）。推翻必须留痕 */
      overridden?: {
        method?: string
        caption?: string
        reason?: string
      } | null
      /** 单张宽幅图 = 几个选项图拼在一起，可以一键拆分 */
      montage_candidate?: boolean
    is_ai_sketch?: boolean
      /**
       * 自动拆分的字母依据（第八轮）：
       * `LETTER` 卷面字母 / `LETTER_POSITION` 认出部分按位置补齐 /
       * `LAYOUT_ORDER` 一个字母都没认出，按填满网格的阅读顺序 /
       * `EVEN_ORDER` 均分猜边界。
       * ★ 界面据它换标签文案 —— 「按顺序推的」不许长得像「认出来的」。
       */
      letter_source?: string
      /** 没拆的原因（`NOT_READY_NO_LABEL` 时必给），别让老师猜 */
      auto_split_reason?: string
    }
    /** C1：这张图是切题时自动拆出来的（界面要标出来、且可撤销） */
    auto_split?: boolean
    /** C1：来自哪张母图（`asset:<id>`），撤销用它定位 */
    source_figure_ref?: string
    /** C1：母图的 asset id（撤销要把它放回来） */
    source_figure_asset_id?: number | null
    /** C1：拆分框（**图内 px**，与 `SelectionCanvas` 同一口径） */
    split_rect?: number[]
    manual?: boolean
    /**
     * 一图多配（第十轮）：这张图由多道题共用。
     * `shared_seq` 是图注写明的题号区间（「第 12-15 题图」→ `[12,15]`），
     * 手工勾的共用没有区间（空数组）。
     */
    shared?: boolean
    shared_seq?: number[]
    shared_text?: string
    /** 这张图被共用给了哪些题（来源题那一行才有） */
    shared_item_ids?: number[]
    /** 图注（如「第 6 题图」）；后端没有时页面按题目补默认文案 */
    caption?: string
    prev_asset_id?: number
    edited?: boolean
  }>
  /** AI 建议（答案解析/知识点/难度），必须人工确认 */
  ai_suggestions: Record<string, {
    value: unknown
    confidence: number
    method?: string
    model?: string
    call_log_id?: number | null
  }>
  /** 题组类型：MATERIAL / ANALYSIS / CALCULATION / DRAWING */
  group_kind?: string
  section_title?: string
  /** 题组头序号（apply 时按它找组） */
  group_no?: number | null
  /** 小题所属题组头序号 */
  parent_group_no?: number | null
  warnings: string[]
  review_note: string
  question_id: number | null
  discard_reason: string
  page: number | null
  /**
   * 题块自己在页上的位置（**页图 px**，与 `figures[].bbox_px` 同一口径）。
   * ★ 配图页靠它**定位到这道题所在的那一处**（B3）。
   * ★ `null` = 后端没有位置信息 —— 前端必须显式降级到第 1 页并说出来，
   *   不许拿第 1 页假装定位过了。
   */
  bbox_px?: number[] | null
  /**
   * 自动拆分记录（C1）。撤销靠它 —— 不是靠「原图还在」：
   * 原图按 C2 已从 `figures` 里移除，但资源一直留着，放得回来。
   */
  auto_splits?: Array<{
    source_figure_ref?: string
    source_asset_id?: number | null
    page?: number | null
    bbox?: number[] | null
    attach_point_original?: string
    blocks?: Array<{
      asset_id?: number
      attach_point?: string
      rect?: number[]
    }>
    /** true = 人工上传/贴图或 AI 参考草图 */
    is_ai_sketch?: boolean
  }>
}

export interface IngestAIReviewModel {
  slot: string
  model: string
  ok: boolean
  error: string
  answer: string
  explanation: string
  claimed_answer?: string
  self_inconsistent?: boolean
  confidence: number
}

export interface IngestAIReview {
  status: 'SINGLE' | 'AGREED' | 'CONFLICT' | 'VERIFIED' | 'EXISTING_CONFLICT' | 'RESOLVED'
  multi_ai: boolean
  failed_count?: number
  resolved_by?: string
  existing_answer: string
  models: IngestAIReviewModel[]
}

export interface AISolverSlotConfig {
  credential_id: number | null
  model: string
}

export interface AISolverConfig {
  multi_ai_enabled: boolean
  drawing_svg_enabled: boolean
  primary: AISolverSlotConfig
  reviewers: AISolverSlotConfig[]
}

export interface UsableAICredential {
  id: number
  scope: 'ORG' | 'PERSONAL'
  vendor: string
  provider: string
  model: string
  label: string
}

export interface IngestExamMeta {
  enabled?: boolean
  year?: number | null
  exam_type?: 'GAOKAO' | 'PROVINCE' | 'CITY' | 'SCHOOL' | 'OTHER' | string
  region?: string
  title?: string
  course_id?: number | null
  mode?: 'BOTH' | 'EXAM_ONLY' | string
  backed_up_paper_id?: number | null
}

export interface IngestExamBackupResult {
  paper_id: number
  title: string
  year: number | null
  exam_type: string
  region: string
  item_count: number
  created: boolean
  already_backed_up: boolean
}

export interface IngestBatch {
  id: number
  source_type: string
  /** 中文标签（后端 `get_source_type_display()` 给）。页面只显示这个，
      不自己维护「枚举 → 人话」的第二张表。 */
  source_type_label?: string
  /** `BANK`=题库导入 / `MANUAL`=真题框选录入。手动切题只对 BANK 开放 */
  purpose?: 'BANK' | 'MANUAL'
  status: string
  /** 批次状态的中文标签（后端 `get_status_display()` 给） */
  status_label?: string
  engine?: 'LOCAL' | 'VISION' | string
  auto_approve?: boolean
  default_tags?: string[]
  target_collection_id?: number | null
  detected_count: number
  confirmed_count: number
  /**
   * 批次选定的**科目范围**（2026-11-15）。
   *
   * ★★ `[]` = 全部科目，与「后端没返回这个字段」是两种不同的意思 ——
   *   前者是老师主动不选，后者是旧后端。判断一律用 `Array.isArray()`，
   *   不要写 `b.course_ids ?? []`：那会把「没给」伪装成「全部科目」，
   *   于是知识点下拉拉全校节点，而老师以为自己选过范围。
   */
  course_ids?: number[]
  exam_meta?: IngestExamMeta
  warnings: string[]
  counts: Record<string, number>
  items: IngestItem[]
  /** 解析日志：`ai_scope` / `ai` / `figures` / `quality` 等 */
  parse_log?: {
    ai_scope?: AiScope[]
    ai?: {
      assist?: {
        checked?: boolean
        level3_attempted?: boolean
        level3_count?: number
      }
      answer?: { attempted?: number; written?: number; skipped?: number }
      node?: { attempted?: number; written?: number; skipped?: number }
      difficulty?: {
        attempted?: number
        written?: number
        skipped?: number
        /** AI 没判出难度时按「中等」兜底的道数（后端 `DEFAULT_DIFFICULTY`） */
        defaulted?: number
      }
      /** 失败码 → 条数。★ 「AI 挂了」与「AI 说没把握」靠它分得开 */
      codes?: Record<string, number>
      errors?: string[]
      [k: string]: unknown
    }
    figures?: { count?: number; issues?: string[] }
    [k: string]: unknown
  }
  /**
   * 答案文件匹配报告（2026-11-09）。
   *
   * ★★ `null` = 这个批次**没有上传**答案文件 —— 界面上整行不渲染。
   *   渲染成「0/25」会让老师以为答案一条都没配上，去查一份不存在的册子。
   */
  answer_match?: AnswerMatch | null
}

export type PageRole = 'PAPER' | 'ANSWER_SHEET' | 'ANSWER_KEY'

export interface InspectedPage {
  page_no: number
  pdf_page: number
  side: string
  role: PageRole
  reason: string
  preview_head: string
  thumb_data_url: string
  pending?: boolean
}

export interface PageInspectResult {
  supported: boolean
  reason?: string
  status?: 'SCANNING' | 'DONE' | 'FAILED'
  inspect_id?: string | null
  done?: number
  total?: number
  total_pages: number
  did_split_landscape: boolean
  summary: { paper: number; answer_sheet: number; answer_key: number }
  pages: InspectedPage[]
}

/** 答案文件匹配报告（`IngestBatch.answer_match`）。 */
export interface AnswerMatch {
  file?: {
    asset_id?: number | null
    filename?: string
    source_type?: string
    embedded?: boolean
    source_pages?: number[]
  }
  /** 整份不可用（扫描版 / 一条都解析不出）。与「部分对不上」不同 */
  error?: { code: string; detail: string }
  items_total?: number
  entries_total?: number
  /** 命中的题数（含一致与冲突） */
  matched?: number
  /** 其中两侧答案一致的 */
  agree?: number
  conflict_count?: number
  /** 切题有、册里无（批次内 `seq`） */
  missing?: number[]
  /** 册里有、切题无 */
  unmatched?: Array<{
    section: string
    orig_no: number
    text: string
    line: number
    /** `MULTI_NOT_SPLIT` = 挂在小问结构题上，本轮不拆 */
    note?: string
  }>
  unmatched_total?: number
  /** 整题（小问结构）：册子里有答案但本轮不拆 */
  skipped_multi?: number[]
  /** 按顺序贴的命中数（没有独立证据，校对页要能看出来） */
  aligned_by_order?: number
  /** 答案册里漏了分隔符、按「7 C」形态切分的条数 */
  split_guess?: number
  unparsed?: Array<{ seq: number; line: number; text: string; warnings: string[] }>
  /** 解析不出题号的行（带行号） */
  parse_errors?: Array<{ line: number; text: string; reason: string }>
  parse_errors_total?: number
  preamble_lines?: number
  sections?: Array<{
    key: string
    booklet_title: string
    booklet_count: number
    paper_count: number
    paper_title?: string
  }>
  /** 明细被截断（`*_total` 才是真实条数） */
  truncated?: boolean
}

export interface IngestUploadResult {
  batch_id: number
  /** `BANK` / `MANUAL` —— 后端回显，别在前端自己记 */
  purpose?: string
  detected: number
  /** 页数。框选录入靠它决定画布翻几页 */
  pages?: number
  strategy: string
  warnings: string[]
  items: Array<Record<string, unknown>>
  /**
   * AI 已交给后台（G4）。
   *
   * ★★ `items[].answer / explanation` 这时**多半是空的**，那是预期：
   *   切题同步返回、AI 异步补。页面要立刻显示「AI 处理中 0/N」，
   *   靠轮询 `getAIProgress()` 推进，而不是等上传响应里出现答案
   *   （那等于把异步又改回同步，就是原来那个「转圈的页面」）。
   * ★ `actions` 为空 = 老师没勾 AI，不该显示进度条。
   */
  ai_job?: {
    run_id?: number | null
    submitted?: boolean
    actions?: AiScope[]
    error?: string
  }
}

/** AI 后台进度的快照（`GET batches/{id}/ai-progress/`）。 */
export interface IngestAIProgress {
  run_id: number | null
  /** `''` = 这一批从没跑过 AI；其余见 `TaskRunStatus` */
  status: string
  total: number
  done: number
  failed: number
  actions: AiScope[]
  /**
   * 进程中断（服务重启）已被后端就地判 `FAILED`。
   * ★ 与「正在跑但很慢」不是一回事：这里要显示「重跑」按钮。
   */
  stale: boolean
  error: string
  started_at?: string | null
  finished_at?: string | null
}

export interface IngestApplyResult {
  batch_id: number
  requested: number
  created: number
  skipped: number
  failed: number
  explained: number
  created_items: Array<{ seq: number; question_id: number }>
  skipped_items: Array<{ seq: number; reason: string; detail?: string }>
  failed_items: Array<{ seq: number; reason: string }>
  mode?: string
  exam_backup?: IngestExamBackupResult | null
  exam_backup_error?: string
}

async function envelope<T>(res: Response): Promise<T> {
  const text = await res.text()
  let payload: { code?: string; message?: string; data?: T } | null = null
  try {
    payload = text ? JSON.parse(text) : null
  } catch {
    payload = null
  }
  if (!res.ok) {
    throw new ApiError(
      res.status,
      payload?.code ?? `HTTP.${res.status}`,
      payload?.message || `请求失败（HTTP ${res.status}）`,
      payload?.data,
    )
  }
  if (!payload) {
    throw new ApiError(res.status, 'RESPONSE.NOT_ENVELOPE',
      '后端返回的不是约定的 JSON 信封')
  }
  if (payload.code && payload.code !== 'OK') {
    throw new BusinessBranch(payload.code, payload.message ?? '', payload.data)
  }
  return payload.data as T
}

/** AI 介入范围（默认只勾辅助识别） */
export type AiScope = 'assist' | 'explain' | 'answer' | 'node' | 'difficulty'

/**
 * 上传并处理。`aiScope` 决定这批题允许 AI 介入哪些环节。
 *
 * ★★ `purpose` 决定走哪条动线：
 *   - `BANK`（默认）：自动切题 → 逐题校对 → 入库成 `question`
 *   - `MANUAL`：**不切题**，只备页表与行坐标 → 老师框选 → 落 `exam_item`
 *   两条路都要抽行与页表，所以共用这个接口；但 MANUAL 不会产出 `IngestItem`，
 *   也不会出现在「导入批次」列表里（列表默认只列 BANK）。
 */
export async function uploadPaper(
  file: File, aiScope: AiScope[] = ['assist'],
  purpose: 'BANK' | 'MANUAL' = 'BANK',
  /**
   * 上传时选的**科目范围**（2026-11-15，多选）。
   *
   * ★★ 它决定「AI 推荐知识点」的候选范围。`[]` / 不传 = **全部科目** ——
   *   这不是「漏选」，是老师主动要跨科目找知识点（综合卷就是这种）。
   *   给了只选一门，AI 就只在这门的节点里找。
   *
   * ★ 不传时请求体里**没有 `course_ids` 这个键**，后端 default=list → `[]`。
   *   与传空数组等价，但少一个空键：DRF 的 ListField 对 multipart 的
   *   空值处理与缺键不同，缺键更明确。
   */
  courseIds?: number[] | null,
  /**
   * 参考答案文件（2026-11-09，可选）。
   * ★★ 不传时**请求体里没有 `answer_file` 这个键** —— 不是空字符串、
   *   也不是空 Blob。后端按「没有这个键」判「这次没有答案文件」，
   *   按空文件则直接 400（那是「传错了」，不是「没传」）。
   */
  answerFile?: File | null,
  opts?: {
    engine?: 'LOCAL' | 'VISION'
    targetCollectionId?: number | null
    defaultTags?: string[]
    autoApprove?: boolean
    pageRoles?: Array<{ page_no: number; role: PageRole }>
  },
): Promise<IngestUploadResult> {
  const fd = new FormData()
  fd.append('file', file)
  // ★ 数组字段用重复 key（DRF ListField 认这种 multipart 写法）
  for (const s of aiScope) fd.append('ai_scope', s)
  fd.append('purpose', purpose)
  for (const cid of courseIds ?? []) fd.append('course_ids', String(cid))
  if (answerFile) fd.append('answer_file', answerFile)
  if (opts?.engine) fd.append('engine', opts.engine)
  if (opts?.targetCollectionId) {
    fd.append('target_collection_id', String(opts.targetCollectionId))
  }
  for (const t of opts?.defaultTags ?? []) fd.append('default_tags', t)
  if (opts?.autoApprove !== undefined) {
    fd.append('auto_approve', opts.autoApprove ? 'true' : 'false')
  }
  if (opts?.pageRoles && opts.pageRoles.length) {
    fd.append('page_roles', JSON.stringify(opts.pageRoles))
  }
  const headers: Record<string, string> = { Accept: 'application/json' }
  const t = tokenStore.access
  if (t) headers.Authorization = `Bearer ${t}`
  let res: Response
  try {
    res = await fetch('/api/v1/ingest/batches/', {
      method: 'POST', headers, body: fd,
    })
  } catch (e) {
    throw new ApiError(0, 'NETWORK.UNREACHABLE',
      `连接不上后端（${String(e)}）。请确认后端已在 127.0.0.1:8001 运行。`)
  }
  return envelope<IngestUploadResult>(res)
}

export async function inspectPages(file: File): Promise<PageInspectResult> {
  const fd = new FormData()
  fd.append('file', file)
  const headers: Record<string, string> = { Accept: 'application/json' }
  const t = tokenStore.access
  if (t) headers.Authorization = `Bearer ${t}`
  let res: Response
  try {
    res = await fetch('/api/v1/ingest/inspect-pages/', {
      method: 'POST', headers, body: fd,
    })
  } catch (e) {
    throw new ApiError(0, 'NETWORK.UNREACHABLE',
      `连接不上后端（${String(e)}）。请确认后端已在 127.0.0.1:8001 运行。`)
  }
  return envelope<PageInspectResult>(res)
}

export async function getInspectPagesStatus(inspectId: string): Promise<PageInspectResult> {
  return http.get<PageInspectResult>(`/api/v1/ingest/inspect-pages/${inspectId}/`)
}

export async function getBatch(id: number): Promise<IngestBatch> {
  const r = await fetch(`/api/v1/ingest/batches/${id}/`, {
    headers: {
      Accept: 'application/json',
      ...(tokenStore.access
        ? { Authorization: `Bearer ${tokenStore.access}` } : {}),
    },
  })
  return envelope<IngestBatch>(r)
}

/**
 * AI 后台进度（G4）。
 *
 * ★ 进度存在后端 `TaskRun` 里，不在前端内存里 —— 这样关闭页面、切路由、
 *   刷新、第二天再来都能接着显示。前端**不许**自己拿 `items` 里有没有
 *   解析去推断进度：那样「已跑完但 3 道解析失败」会一直显示「处理中」。
 */
export async function getAIProgress(batchId: number): Promise<IngestAIProgress> {
  const r = await fetch(`/api/v1/ingest/batches/${batchId}/ai-progress/`, {
    headers: {
      Accept: 'application/json',
      ...(tokenStore.access
        ? { Authorization: `Bearer ${tokenStore.access}` } : {}),
    },
  })
  return envelope<IngestAIProgress>(r)
}

export interface ItemPatch {
  stem_text?: string
  qtype?: string
  options?: Array<{ label: string; content_text: string }>
  /** 结构化答案（选择题 {value}、判断题 {value:bool}、填空 {blanks}） */
  answer?: Record<string, unknown> | null
  answer_raw?: string
  explanation?: string
  node_id?: number | null
  difficulty?: number | null
  option_layout?: '' | '1x4' | '2x2' | '1x1'
  figure_layout?: '' | 'below' | 'right' | 'grid2'
  shared_material_text?: string
  status?: 'CONFIRMED' | 'DISCARDED'
  discard_reason?: string
  /**
   * 整题（`kind === 'multi'`）的小问。
   * ★ 只对整题有意义：独立题传了会被后端拒（「这道题不是整题」），
   *   因为静默丢弃会让前端以为存上了、下次打开就没了。
   * ★ 序号由后端 `_renumber_sub_questions()` 重排，前端传的顺序即最终顺序。
   */
  sub_questions?: SubQuestion[]
}

export async function patchItem(
  itemId: number, patch: ItemPatch,
): Promise<IngestItem> {
  const headers: Record<string, string> = {
    Accept: 'application/json', 'Content-Type': 'application/json',
  }
  if (tokenStore.access) headers.Authorization = `Bearer ${tokenStore.access}`
  const r = await fetch(`/api/v1/ingest/items/${itemId}/`, {
    method: 'PATCH', headers, body: JSON.stringify(patch),
  })
  return envelope<IngestItem>(r)
}

/**
 * 入库：只处理**已确认**的题。
 *
 * ★ 不再传 `task_id`（2026-10-17 口径）：任务是每道题选的**知识点**反推的。
 *   知识点与难度都是入库前置条件，缺一道就会被列进 `failed`。
 */
export async function applyBatch(
  batchId: number,
  body: {
    explain_missing?: boolean
    target_collection_id?: number | null
    auto_create_collection_name?: string
    default_tags?: string[]
    auto_approve?: boolean
    partial?: boolean
    exam_meta?: IngestExamMeta
  } = {},
): Promise<IngestApplyResult & { collection?: { id: number; name: string } | null }> {
  const headers: Record<string, string> = {
    Accept: 'application/json', 'Content-Type': 'application/json',
  }
  if (tokenStore.access) headers.Authorization = `Bearer ${tokenStore.access}`
  const r = await fetch(`/api/v1/ingest/batches/${batchId}/apply/`, {
    method: 'POST', headers, body: JSON.stringify(body),
  })
  return envelope<IngestApplyResult>(r)
}

export async function updateBatchExamMeta(
  batchId: number,
  examMeta: IngestExamMeta,
): Promise<{ id: number; exam_meta: IngestExamMeta }> {
  const headers: Record<string, string> = {
    Accept: 'application/json', 'Content-Type': 'application/json',
  }
  if (tokenStore.access) headers.Authorization = `Bearer ${tokenStore.access}`
  const r = await fetch(`/api/v1/ingest/batches/${batchId}/`, {
    method: 'PATCH',
    headers,
    body: JSON.stringify({ exam_meta: examMeta }),
  })
  return envelope<{ id: number; exam_meta: IngestExamMeta }>(r)
}

export async function backupBatchToExam(
  batchId: number,
  examMeta?: IngestExamMeta,
): Promise<IngestExamBackupResult> {
  const headers: Record<string, string> = {
    Accept: 'application/json', 'Content-Type': 'application/json',
  }
  if (tokenStore.access) headers.Authorization = `Bearer ${tokenStore.access}`
  const r = await fetch(`/api/v1/ingest/batches/${batchId}/backup-exam/`, {
    method: 'POST',
    headers,
    body: JSON.stringify(examMeta || {}),
  })
  return envelope<IngestExamBackupResult>(r)
}

/** 题型标签 */
export const QTYPE_LABELS: Record<string, string> = {
  SINGLE_CHOICE: '单选',
  MULTIPLE_CHOICE: '多选',
  TRUE_FALSE: '判断',
  FILL_BLANK: '填空',
  SHORT_ANSWER: '简答',
  ANALYSIS: '分析',
  CALCULATION: '计算',
  DRAWING: '作图',
  ESSAY: '论述',
}

/**
 * 删掉这一题的一张素材（B1 · 2.1）。
 *
 * ★ 只摘「这一题对这张图的引用」，**不物理删资源** ——
 *   同一张图可能还挂在别的题上，物理删了就是一片死链，而当时不报错。
 * ★ 返回**删完之后**的完整 `item`：下标会重排，前端照它重画，
 *   不许自己算（那是「删中间一张后预览显示错图」的根因）。
 */
export async function deleteFigure(
  itemId: number, index: number,
): Promise<{ item: IngestItem; removed: {
  index: number
  asset_id: number | null
  attach_point: string
  reason: string
}; remaining: number }> {
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (tokenStore.access) headers.Authorization = `Bearer ${tokenStore.access}`
  const r = await fetch(
    `/api/v1/ingest/items/${itemId}/figures/${index}/`, {
      method: 'DELETE', headers,
    })
  return envelope<{ item: IngestItem; removed: {
    index: number
    asset_id: number | null
    attach_point: string
    reason: string
  }; remaining: number }>(r)
}

/**
 * 撤销一次自动拆分（C1）。
 *
 * ★ 还原靠**拆分记录**（`auto_splits`），不靠「原图还在」——
 *   原图按 C2 已经从 `figures` 里移除了。
 */
export async function undoAutoSplit(
  itemId: number, sourceFigureRef = '',
): Promise<{ item: IngestItem; restored_asset_id: number | null
  removed: number }> {
  const headers: Record<string, string> = {
    Accept: 'application/json', 'Content-Type': 'application/json',
  }
  if (tokenStore.access) headers.Authorization = `Bearer ${tokenStore.access}`
  const r = await fetch(
    `/api/v1/ingest/items/${itemId}/figures/undo-split/`, {
      method: 'POST', headers,
      body: JSON.stringify({ source_figure_ref: sourceFigureRef }),
    })
  return envelope<{ item: IngestItem; restored_asset_id: number | null
    removed: number }>(r)
}

/**
 * 确认这张素材挂对了（第七轮）。
 *
 * ★ 只清核对界面的 `needs_review` 标签 —— **不改变组卷门禁**：
 *   入库后的 `QuestionImage` 仍是 `PENDING`，仍要在题库侧确认一次。
 *   想清楚这一点再决定要不要在界面上说「确认后就能组卷」。
 */
export async function confirmFigure(
  itemId: number, index: number,
): Promise<{ item: IngestItem
  confirmed: { index: number; asset_id: number | null
    attach_point: string; already: boolean } }> {
  const headers: Record<string, string> = {
    Accept: 'application/json', 'Content-Type': 'application/json',
  }
  if (tokenStore.access) headers.Authorization = `Bearer ${tokenStore.access}`
  const r = await fetch(
    `/api/v1/ingest/items/${itemId}/figures/${index}/confirm/`,
    { method: 'POST', headers, body: '{}' })
  return envelope<{ item: IngestItem
    confirmed: { index: number; asset_id: number | null
      attach_point: string; already: boolean } }>(r)
}

/** 「共用」被跳过的原因码 → 人话。**只这一份**，界面不许自己写第二套。 */
export const SHARE_SKIP_LABELS: Record<string, string> = {
  TARGET_NOT_FOUND: '这道题不在本批里',
  TARGET_IN_LIBRARY: '这道题已入库，配图要去题库改',
  TARGET_DISCARDED: '这道题被丢弃了',
  ALREADY_HAS_FIGURE: '已经有这张图了',
}

/**
 * 一图多配（第十轮）：把**这一张图**挂给本批别的题。
 *
 * ★ 逐题各写一条 `figures[]`、共用同一个 `asset_id` —— 不是共享一行。
 *   共享一行时在 A 题删图会把 B 题的也删掉，而界面只删了一张。
 * ★ 返回的 `skipped` 必须逐条显示：目标是「已入库」时这次共用根本没发生，
 *   只说「成功 3 道」会让老师以为其余的也挂上了。
 */
export async function shareFigure(
  itemId: number, index: number, targets: number[],
): Promise<{
  item: IngestItem
  shared: Array<{ id: number; seq: number | null }>
  skipped: Array<{ id: number; reason: string }>
  touched: number[]
}> {
  return http.post(
    `/api/v1/ingest/items/${itemId}/figures/${index}/share/`, { targets })
}

/** 人工调整配图归属（拖拽/指定题目） */
export async function moveFigure(
  itemId: number,
  index: number,
  body: { target_item_id?: number; target_seq?: number; attach_point?: string },
): Promise<{ source: IngestItem; target: IngestItem }> {
  const headers: Record<string, string> = {
    Accept: 'application/json', 'Content-Type': 'application/json',
  }
  if (tokenStore.access) headers.Authorization = `Bearer ${tokenStore.access}`
  const r = await fetch(
    `/api/v1/ingest/items/${itemId}/figures/${index}/move/`, {
      method: 'POST', headers, body: JSON.stringify(body),
    })
  return envelope<{ source: IngestItem; target: IngestItem }>(r)
}

/**
 * 调一张配图在卷面上的大小（2026-11-10 · 需求 1）。
 *
 * ★ `scale` 的语义是**相对原尺寸**：`1.0` = 按图片自身 dpi 的物理尺寸，
 *   后端 `layout.figure_geometry` 用同一个口径算印刷宽度。
 *   传 1.0 等于「恢复原尺寸」，后端会把键删掉。
 * ★ 返回**完整 figures**：下标重排、别的图状态都以它为准，前端不许自己拼。
 */
export async function setFigureScale(
  itemId: number, index: number, scale: number,
): Promise<{ figures: IngestItem['figures']; index: number; display_scale: number }> {
  return http.post<{ figures: IngestItem['figures']; index: number; display_scale: number }>(
    `/api/v1/ingest/items/${itemId}/figures/${index}/scale/`, { scale })
}

/**
 * 取校对页配图的 object URL（调用方负责 `URL.revokeObjectURL`）。
 *
 * ★ 为什么用 fetch 再转 blob：鉴权是 JWT 在 localStorage，
 *   `<img src>` 不会带 `Authorization` 头。
 */
export async function fetchFigureBlob(
  itemId: number, index: number,
): Promise<string> {
  const headers: Record<string, string> = {}
  if (tokenStore.access) headers.Authorization = `Bearer ${tokenStore.access}`
  const r = await fetch(`/api/v1/ingest/items/${itemId}/figures/${index}/`, {
    headers,
  })
  if (!r.ok) {
    throw new ApiError(r.status, `HTTP.${r.status}`,
      `配图读取失败（HTTP ${r.status}）`)
  }
  return URL.createObjectURL(await r.blob())
}

// ══════════════════════════════════════════════════════════════
//  框选切题（P0-2 / P0-3 / P0-4）
// ══════════════════════════════════════════════════════════════
//
// ★★ 这一组的坐标只有一个口径：**页图 px（200dpi）**。
//    前端拿到 `width/height` 就是图的自然尺寸，画布的 CSS 尺寸另算；
//    换算只在画布组件里做一次（`rect / scale`），别的任何地方都不许再乘除 ——
//    乘两次的结果是「框总是偏一点」，而它不会报错。

/** 一页的行（吸附依据）。bbox 是页图 px 的 `[x0,y0,x1,y1]` */
export interface PageLine {
  text: string
  bbox: [number, number, number, number]
  /** 行中心 y，吸附按它算 */
  y: number
  page?: number
}

export interface PageSummary {
  page_no: number
  width: number
  height: number
  dpi: number
  line_count: number
  /** 页图是**懒渲染**的，第一次要图之前这里是 false */
  has_image: boolean
}

export interface PageListResult {
  batch_id: number
  pages: PageSummary[]
  /** ★ false = 老批次（P0-1 之前导入的，没有页表），必须重新导入 */
  rebuildable: boolean
}

export interface PageDetail {
  page_no: number
  width: number
  height: number
  dpi: number
  has_image: boolean
  lines: PageLine[]
  /** 这一页上已经录过的题（`bbox` 是来源框，用来画已有的框） */
  items: Array<{
    id: number
    seq: number
    status: string
    bbox: number[] | null
    stem_preview: string
    /** true = 人工上传/贴图或 AI 参考草图 */
    is_ai_sketch?: boolean
  }>
}

export interface IngestAIReviewModel {
  slot: string
  model: string
  ok: boolean
  error: string
  answer: string
  explanation: string
  claimed_answer?: string
  self_inconsistent?: boolean
  confidence: number
}

export interface IngestAIReview {
  status: 'SINGLE' | 'AGREED' | 'CONFLICT' | 'VERIFIED' | 'EXISTING_CONFLICT' | 'RESOLVED'
  multi_ai: boolean
  failed_count?: number
  resolved_by?: string
  existing_answer: string
  models: IngestAIReviewModel[]
}

export interface AISolverSlotConfig {
  credential_id: number | null
  model: string
}

export interface AISolverConfig {
  multi_ai_enabled: boolean
  drawing_svg_enabled: boolean
  primary: AISolverSlotConfig
  reviewers: AISolverSlotConfig[]
}

export interface UsableAICredential {
  id: number
  scope: 'ORG' | 'PERSONAL'
  vendor: string
  provider: string
  model: string
  label: string
}

/** 框选识别的结果。`field=ITEM` 时带全所有字段 */
export interface RecognizeResult {
  field: string
  /** 吸附后的框（页图 px） */
  bbox: number[]
  raw_text: string
  line_count: number
  warnings: string[]
  /** 题干 / 答案 / 解析 / 分值的文本值 */
  value: string
  /** 题干剥出来的卷面题号 */
  printed_seq?: number | null
  /** ★ 键名是 `text` —— 与真题口径一致，不是题库的 `content_text` */
  options?: Array<{ label: string; text: string }>
  answer_text?: string
  analysis_text?: string
  score?: string
  page_no: number
  qtype: string
}

/** 页清单 */
export async function listPages(batchId: number): Promise<PageListResult> {
  return http.get<PageListResult>(`/api/v1/ingest/batches/${batchId}/pages/`)
}

/** 一页的行表 + 已录题 */
export async function getPage(
  batchId: number, pageNo: number,
): Promise<PageDetail> {
  return http.get<PageDetail>(
    `/api/v1/ingest/batches/${batchId}/pages/${pageNo}/`)
}

/**
 * 取页图的 object URL（调用方负责 `URL.revokeObjectURL`）。
 *
 * ★ 为什么不用 `<img src="/api/...">`：鉴权是 JWT 在 localStorage，
 *   `<img>` 不会带 `Authorization` —— 和配图那条完全同一个理由。
 */
export async function fetchPageImage(
  batchId: number, pageNo: number,
): Promise<string> {
  const headers: Record<string, string> = {}
  if (tokenStore.access) headers.Authorization = `Bearer ${tokenStore.access}`
  const r = await fetch(
    `/api/v1/ingest/batches/${batchId}/pages/${pageNo}/image/`, { headers })
  if (!r.ok) {
    throw new ApiError(r.status, `HTTP.${r.status}`,
      `页图加载失败（HTTP ${r.status}）`)
  }
  return URL.createObjectURL(await r.blob())
}

export type RecognizeField =
  | 'ITEM' | 'STEM' | 'OPTIONS' | 'ANSWER' | 'ANALYSIS' | 'SCORE'
  | 'OPTION_A' | 'OPTION_B' | 'OPTION_C' | 'OPTION_D'
  | 'OPTION_E' | 'OPTION_F' | 'OPTION_G' | 'OPTION_H'

/**
 * 识别一个框。
 *
 * `rect` 是**页图 px**（200dpi）的 `[x0,y0,x1,y1]`，不是显示 px。
 * 后端会把它吸附到最近的行，并返回吸附后的 `bbox` ——
 * 前端应当用返回的 bbox 画框，而不是用鼠标拖出来的那个，
 * 否则屏幕上看到的框与实际识别范围不一致（老师会以为"识别漏字了"）。
 */
export async function recognize(
  batchId: number,
  body: { page: number; rect: number[]; field: RecognizeField; qtype?: string },
): Promise<RecognizeResult> {
  return http.post<RecognizeResult>(
    `/api/v1/ingest/batches/${batchId}/recognize/`, body)
}

/** 按框裁配图（后端从源文件 300dpi 裁，不走前端上传） */
export async function cropFigure(
  batchId: number,
  body: { page: number; rect: number[] },
): Promise<{
  asset_id: number
  width: number
  height: number
  byte_size: number
  dpi: number
}> {
  return http.post(
    `/api/v1/ingest/batches/${batchId}/figures/`, body, {})
}

export interface CroppedFigure {
  asset_id: number
  rect: number[]
  width: number
  height: number
  byte_size: number
}

/**
 * 一次框 N 个框，批量裁出 N 张配图（四选项图拆分用）。
 *
 * ★ 只裁不绑：老师要先看预览「裁对了没有」，再决定哪张挂 A/B/C/D。
 *   裁完直接绑等于让他闭着眼提交。
 */
export async function cropFiguresBatch(
  batchId: number,
  body: { page: number; rects: number[][] },
): Promise<{ items: CroppedFigure[] }> {
  return http.post<{ items: CroppedFigure[] }>(
    `/api/v1/ingest/batches/${batchId}/figures/batch/`, body)
}

/** 拼图自动拆分给出的一块（页图 px） */
export interface MontageBlock {
  rect: number[]        // [x0, y0, x1, y1]
  label: string | null  // A/B/C/D；null = 这一块附近没有字母，需人工指定
}

/**
 * 拼图自动拆分**建议**（C4）：只给框，不裁不绑。
 *
 * ★ 几何在后端算（空白投影 + 字母一对一配对）。前端拿到 blocks 后
 *   直接填进画布，老师可以拖/删，再走 `cropFiguresBatch` → `attachItemFigures`。
 * ★ `label` 为 null 的块**不要**按顺序猜字母：缺 B 的拼图按顺序排会全错位。
 */
export async function suggestMontage(
  batchId: number,
  body: { page: number; rect?: number[] | null },
): Promise<{
  is_montage: boolean
  blocks: MontageBlock[]
  reason: string
}> {
  return http.post(
    `/api/v1/ingest/batches/${batchId}/figures/suggest/`, body)
}

/** 建图族的参数。★ 四项必填：族的「视图种类/图形类型/共同形体」是全族共享的 */export interface FigureFamilyPayload {
  view_kind: string
  figure_type: string
  subject_shape: string
  /** 正确选项字母（A/B/C/D），必须与本题的正确答案一致 */
  correct_label: string
}

/**
 * 把裁好的图绑到题干 / OPTION_A~D；给了 `family` 就顺带存进图库（1 正 3 干扰）。
 *
 * ★ A4（2026-11-04）`replace_index` 区分两个动作，不许混：
 *   · 给 `replace_index` → **替换**该位置那张素材（素材数不变，老师点「调整」）；
 *   · 不给 / null → **追加**（素材数 +1，顶部「添加」或勾了「另存为新素材」）。
 */
export async function attachItemFigures(
  itemId: number,
  body: {
    /** ★ `page` / `rect`（200dpi 页图 px）：这张图是从哪个框裁出来的。
     *  带上它后端才会落 `bbox` + `bbox_px`，下次「调整」才能预填原框
     *  —— 不带就只有 `asset_id`，点调整会退化成「请手动框住它」。 */
    figures: Array<{ asset_id: number; attach_point: string
      page?: number; rect?: number[] }>
    family?: FigureFamilyPayload | null
    replace_index?: number | null
    replace_by_attach_point?: boolean
  },
): Promise<{
  item: IngestItem
  attached: number
  /** true = 替换（素材数不变），false = 追加 */
  replaced: boolean
  family?: {
    id: number
    name: string
    is_complete: boolean
    missing: string[]
  } | null
}> {
  return http.post(
    `/api/v1/ingest/items/${itemId}/figures/attach/`, body)
}

/** 取任意 asset 的 object URL（配图缩略图用） */
export async function fetchAssetBlob(
  assetId: number,
): Promise<string> {
  const headers: Record<string, string> = {}
  if (tokenStore.access) headers.Authorization = `Bearer ${tokenStore.access}`
  const r = await fetch(`/api/v1/media/assets/${assetId}/content/`, { headers })
  if (!r.ok) {
    throw new ApiError(r.status, `HTTP.${r.status}`,
      `配图读取失败（HTTP ${r.status}）`)
  }
  return URL.createObjectURL(await r.blob())
}

/** 手动框选切一道题的结果（V-101） */
export interface ManualCropResult {
  item: IngestItem
  recognize: {
    /** 后端吸附后的框（页图 px）—— 画布要用它画回去，不用鼠标拖出来的那个 */
    bbox: number[]
    line_count: number
    warnings: string[]
  }
}

/**
 * 在题库批次里手动框选切一道题（V-101）。
 *
 * ★ 为什么独立于「框选识别」：`recognize` 是**只读**的（识别即写库会让
 *   框错一次变成库里错一条），所以「看一眼」和「存下来」必须是两次请求，
 *   老师看完觉得对了再存。
 *
 * ★ `qtype` 可选。手动切题本来就是「自动判型没弄对」时才用的，
 *   让机器再猜一次没意义：分析题只有一段答案文字、没有选项也没有 `____`，
 *   推断层只能退回单选。老师选了就按选的来。
 *
 * ★ 只对 `purpose=BANK` 的批次有效。真题录入批次的题要落 `exam_item`，
 *   两条线串了会让真题进组卷池。
 */
export async function createManualItem(
  batchId: number,
  body: { page: number; rect: number[]; qtype?: string },
): Promise<ManualCropResult> {
  return http.post<ManualCropResult>(
    `/api/v1/ingest/batches/${batchId}/items/`, body)
}

/** AI 建议（A3/A4）：**只出建议，不写库** */
export interface AIRewriteResult {
  /** 被保护性判据放行才为 true —— false 时 `after` 仍返回，供老师看「它想改成什么」 */
  ok: boolean
  /** 失败/拦截码：`AI_REWRITE_NUMBER_CHANGED` / `_SYMBOL_CHANGED` / `_TOO_LONG`
   *  / `_EMPTY` / `_UNAVAILABLE` / `_BAD_PAYLOAD` / `AI_EXPLAIN_NO_KB` /
   *  `AI_EXPLAIN_WEB_UNAVAILABLE` */
  code: string
  before: string
  after: string
  /** 风格样本来源：`EXAM`=真题样本 / `GENERAL`=通用风格（**必须显式标注**） */
  source_ref?: {
    style_source?: 'EXAM' | 'GENERAL'
    sample_count?: number
    kb_source?: 'NODE' | 'COURSE' | 'NONE'
    [k: string]: unknown
  }
  detail?: string
}

/**
 * A1 · 一份「答案建议 + 解析建议」。
 *
 * ★ `after` 为空串 + `blocked` 有值 = **这一项不覆盖**（已有答案/已有解析）。
 *   ★ 这两件事必须分得清：「模型没给出来」和「你已经有、我不动」
 *     在界面上如果都显示成「无建议」，老师会以为 AI 没干活。
 */
export interface AISuggestPart {
  before: string
  after: string
  /** 非空 = 这一项**不覆盖**（如「已有答案，未覆盖」） */
  blocked: string
  low_confidence: boolean
}

/** `kind=answer` 的返回：**一次请求**拿答案与解析两份建议 */
export interface AIAnswerResult {
  ok: boolean
  code: string
  detail?: string
  answer?: AISuggestPart | null
  explanation?: AISuggestPart | null
  source_ref?: {
    kb_entry_ids?: number[]
    kb_titles?: string[]
    kb_scope?: 'NODE' | 'COURSE' | 'NONE'
    web_search?: boolean
    confidence?: number | null
    model?: string
    grounded?: boolean
    [k: string]: unknown
  }
  answer_filled?: boolean
  explanation_filled?: boolean
}

export async function rewriteItem(
  itemId: number,
  body: { kind: 'stem' | 'explanation' | 'answer'; useWeb?: boolean; subNo?: number },
): Promise<AIRewriteResult> {
  return http.post<AIRewriteResult>(
    `/api/v1/ingest/items/${itemId}/ai/rewrite/`,
    { kind: body.kind, use_web: !!body.useWeb,
      ...(body.subNo ? { sub_no: body.subNo } : {}) })
}

/** 单题重切（第六轮第 7 项）的返回。
 *
 *  ★ 字段块与 `RecognizeResult` 同形（`value` / `options[].text` /
 *    `answer_text` …），预览渲染才能只有一套。
 *  ★ `source` 说明这份结果是谁给的：`rules` = 按行切分，`ai` = 大模型判的。
 *    界面必须显示它 —— 两件事的可信度不同，混作一谈等于让老师以为
 *    每条都过了大模型。 */
export interface ResegmentResult {
  field: string
  bbox: number[]
  /** 框内原文（逐行拼接）。老师用它比对「AI 是不是把内容吞了」 */
  raw_text: string
  line_count: number
  page_no: number
  warnings: string[]
  value: string
  printed_seq?: number | null
  options: Array<{ label: string; text: string }>
  answer_text: string
  analysis_text: string
  score: string
  qtype: string
  /** 模型认为这块里有几个小问（0/1 = 单问） */
  sub_question_count: number
  notes: string
  source: 'rules' | 'ai'
  /** 公式增强（第十轮）：已改的**无歧义**写法，逐条留档 */
  formula_fixes?: Array<{ field: string; rule: string; count: number }>
  /** 有歧义、**没敢改**的地方（`O`/`0`、`l`/`1`、单位上标…） */
  formula_suspects?: Array<{
    field: string
    code: string
    hint: string
    sample: string
  }>
  /**
   * 公式**语法**闸门（2026-11-10 P0）：写法已经坏到导出会印乱码的地方。
   *
   * ★ 与 `formula_suspects` 不是一回事：那个是「可能认错，不敢改」，
   *   这个是「已经错了」。后端三处出口用同一个 `formula_gate`，
   *   预览端只提醒不拦人 —— 拦在写入口（`apply_suggestion`）。
   */
  formula_issues?: Array<{
    field: string
    /** `TEX_BARE_COMMAND` / `TEX_UNBALANCED_DOLLAR` / … */
    code: string
    detail: string
  }>
  ai: {
    attempted: boolean
    ok: boolean
    /**
     * 这次**实际拿到结果**的通道（2026-11-10 需求 4）：
     * `vision` = 把框内原图交给多模态模型看图识别；
     * `text`   = 没有源文件/没接通视觉模型/视觉调用失败，退回 OCR 行表；
     * `none`   = 两条都没成，结果仍是规则通道的按行切分。
     * ★ 必须按它换文案：按钮写着「增强识别」却只做了文字重切时不提示，
     *   等于让老师以为公式已经被图像校对过。
     */
    mode?: 'vision' | 'text' | 'none'
    /** 视觉这条到底试没试过（区分「没接通」与「接通过但失败」） */
    vision_attempted?: boolean
    /** 降级说明：为什么没走视觉 / 视觉那条怎么挂的 */
    note?: string
    reason?: string
    prompt_source?: string
    prompt_fallback?: string | null
    model?: string
    cost_yuan?: number
  }
}

/** 按类别框选时，一类框的采纳结果（第十轮第 2 项）。 */
export interface ResegmentAdoptFigure {
  /** 页号（页图 px 口径） */
  page: number
  /** 这一类的每个框（页图 px） */
  rects: number[][]
  /** `STEM` = 题干图片（挂 STEM）；`OPTION_GROUP` = 选项图组（按顺序挂 A/B/C…） */
  attach: 'STEM' | 'OPTION_GROUP'
}

/**
 * 「采纳」的载荷。
 *
 * ★ 为什么把图片也塞进 payload 而不是在弹窗里直接写库：
 *   这个弹窗的契约是**不写库**（框错一次很常见，识别即写库会让一次手抖
 *   直接变成库里错一条）。文本走 `patchItem`、图片走
 *   `cropFiguresBatch` + `attachItemFigures`，都由调用方执行 ——
 *   写在弹窗里就成了第二条写路径，判据会分叉。
 */
export interface ResegmentAdopt {
  value?: string
  qtype?: string
  options?: Array<{ label: string; text: string }>
  answer_text?: string
  analysis_text?: string
  figures: ResegmentAdoptFigure[]
}

/** 对一道题重新框选（只出预览，不写库；采纳走 `patchItem`） */
export async function resegmentItem(
  itemId: number,
  body: { page: number; rect: number[]; useAi: boolean; courseName?: string },
): Promise<ResegmentResult> {
  return http.post<ResegmentResult>(
    `/api/v1/ingest/items/${itemId}/resegment/`,
    {
      page: body.page,
      rect: body.rect,
      use_ai: !!body.useAi,
      course_name: body.courseName || '',
    })
}

/** A1 · 建议弹窗用：`kind=answer` 时返回的是两份建议，形状不同 */
export async function rewriteAnswer(
  itemId: number,
  subNo?: number,
): Promise<AIAnswerResult> {
  return http.post<AIAnswerResult>(
    `/api/v1/ingest/items/${itemId}/ai/rewrite/`,
    { kind: 'answer', ...(subNo ? { sub_no: subNo } : {}) })
}

/* ══════════════════════════════════════════════════════════════
   5.3（2026-11-10）· 「AI 优化」三合一
   ══════════════════════════════════════════════════════════════ */

/** 段名 = 采纳时 `applyAISuggestion({kind})` 的取值域（一个不多一个不少） */
export type AIOptimizeField = 'stem' | 'options' | 'answer' | 'explanation'

/**
 * 一段建议的状态。
 *
 * ★ 刻意把「为什么不采纳」和「有没有内容」分成两个维度：
 *   `BLOCKED` 也带 `after`（老师要能看见 AI 想改成什么），
 *   `SKIPPED` 则连内容都没有（没跑）。压成一档会让「被拦下」
 *   和「没钱跑」长得一样。
 */
export type AIOptimizeStatus =
  /** 有可采纳的建议 */
  | 'SUGGESTED'
  /** 给了内容，但不能直接采纳（保护性判据拦下 / 建议端说不覆盖已有内容） */
  | 'BLOCKED'
  /** 跑了，结果与当前一致，无需采纳 */
  | 'SAME'
  /** 跑了但没拿到内容 */
  | 'FAILED'
  /** 没跑：题型不适用 / 已有内容 / 余额不足 */
  | 'SKIPPED'

/** 5.3 · 一段建议（题干 / 选项 / 答案 / 解析） */
export interface AIOptimizeSegment {
  field: AIOptimizeField
  status: AIOptimizeStatus
  before: string
  after: string
  code: string
  detail: string
  source_ref?: Record<string, unknown>
  low_confidence: boolean
  /** 没跑 / 被拦 / 失败时**必须**有话说，界面直接显示它 */
  skip_reason: string
  /**
   * 异常**提醒**（`"CODE: 说明"`），2026-11-10 需求 2。
   *
   * ★ 与 `skip_reason` 是两件事：那一位表示「这段没跑」，
   *   而这里表示「跑了、也给了建议，但有几处请核对」。
   *   格式规范必然要动写法，按旧判据会被整段判成「改了内容」而不能采纳，
   *   所以它只提醒、不拦。
   */
  warnings?: string[]
  /**
   * 选项段专用：结构化的 `[{label, text}]`。
   *
   * ★ 采纳时**必须**回传它，不能把 `after` 再解析回选项 ——
   *   多行选项会被拆错，而且不报错。
   */
  after_options?: Array<{ label: string; text: string }>
}

/** 一个计费单元的预检结果（`units` 里缺口金额就在这儿） */
export interface AIOptimizeUnit {
  /** `stem` / `answer_pair` / `explanation` */
  unit: string
  /** `bulk._TASK_OF` 的动作名，排障时看它 */
  action: string
  need_yuan: string
  ok: boolean
  uses_own_key: boolean
  unknown: boolean
  /** `ok=false` 时才有：还差多少钱（元） */
  missing_yuan?: string
}

export interface AIOptimizePrecheck {
  need_yuan: string
  balance_yuan: string
  uses_own_key: boolean
  provider: string
  unknown: boolean
  units: AIOptimizeUnit[]
}

export interface AIOptimizeResult {
  /** 有一段可采纳就为 true */
  ok: boolean
  /** 恒定四段、固定顺序：stem / options / answer / explanation（卷面阅读顺序） */
  segments: AIOptimizeSegment[]
  precheck: AIOptimizePrecheck
  /** 因余额不足停在哪一个单元（正常跑完是空串） */
  stopped_unit: string
  sub_no?: number | null
}

/**
 * 5.3 · 一次拿到四段建议（题干改写 / 选项格式 / 答案 / 解析）。
 *
 * ★ 2026-11-10 需求 2 起，「选项」单列一段：AI 优化现在也管选项的文本与
 *   格式规范（标点、空格、单位、公式 TeX）。它**只提醒、不拦** ——
 *   格式规范化必然在动写法，用「内容不许变」的旧判据会把整段判死。
 *
 * ★ 取代了原来「AI 改写 / AI 生成答案 / AI 生成解析」三个按钮。
 *   **仍然只出建议，不写库** —— 采纳仍走 `applyAISuggestion`（唯一写入口）。
 * ★ 没有 `kind` 参数：四段由后端按「有什么、缺什么」定，
 *   让前端挑就等于把「该点哪个按钮」的判断又还给了老师。
 */
export async function optimizeItem(
  itemId: number,
  body: { useWeb?: boolean; subNo?: number } = {},
): Promise<AIOptimizeResult> {
  return http.post<AIOptimizeResult>(
    `/api/v1/ingest/items/${itemId}/ai/optimize/`,
    { use_web: !!body.useWeb, ...(body.subNo ? { sub_no: body.subNo } : {}) })
}

/** 采纳 AI 建议 —— 唯一写入口。被拦时后端回 400 且带 `code`，不写任何字。 */
export async function applyAISuggestion(
  itemId: number,
  body: {
    kind: 'stem' | 'options' | 'explanation' | 'answer'
    /** `kind=options` 时可以留空：真正的载荷走 `options` */
    text: string
    /**
     * 选项段的**结构化**载荷（`kind=options` 必传）。
     * ★ 后端按字母逐条合并（保留 `is_correct` 等键），
     *   少给的字母保持原样、多给的直接忽略 —— 所以这里只传改过的那些也行。
     */
    options?: Array<{ label: string; text: string }>
    sourceRef?: Record<string, unknown>
    /** 整题的第几问（1 起）。不传 = 作用于题本身 */
    subNo?: number
  },
): Promise<IngestItem> {
  return http.post<IngestItem>(
    `/api/v1/ingest/items/${itemId}/ai/apply/`,
    { kind: body.kind, text: body.text, source_ref: body.sourceRef || {},
      ...(body.options && body.options.length ? { options: body.options } : {}),
      ...(body.subNo ? { sub_no: body.subNo } : {}) })
}

/** 一次采纳**多段**建议（「全部采纳」）。被拦时后端回 400 且带 `code`，
 *  且**整批回滚** —— 不存在「前两段改了、第三段没改」的中间状态。
 *
 * ★ 为什么不让前端循环调 `applyAISuggestion`：那样第二段失败时第一段
 *   已经写库了，界面只能说「改了 1 段」，而老师点的是「全部采纳」，
 *   他没法从这句话推出该去核对哪一段。
 * ★ 载荷与单段完全一致（`kind` / `text` / `options` / `source_ref`），
 *   后端也是逐段调同一个写入函数，没有第二套判据。 */
export async function applyAISuggestions(
  itemId: number,
  body: {
    segments: Array<{
      kind: 'stem' | 'options' | 'explanation' | 'answer'
      text: string
      options?: Array<{ label: string; text: string }>
      sourceRef?: Record<string, unknown>
    }>
    /** 整题的第几问（1 起）。不传 = 作用于题本身 */
    subNo?: number
  },
): Promise<IngestItem> {
  return http.post<IngestItem>(
    `/api/v1/ingest/items/${itemId}/ai/apply-all/`,
    {
      segments: body.segments.map((s) => ({
        kind: s.kind, text: s.text, source_ref: s.sourceRef || {},
        ...(s.options && s.options.length ? { options: s.options } : {}),
      })),
      ...(body.subNo ? { sub_no: body.subNo } : {}),
    })
}

/** 可批量执行的 AI 动作（**与后端白名单一致**，多传会被 400） */
export type BulkAction =
  | 'answer' | 'node' | 'difficulty' | 'stem_style' | 'explanation'

export interface BulkAICell {
  item_id: number
  seq: number
  action: BulkAction
  ok: boolean
  /** 空串表示「无需告警的跳过」（例如非客观题跳过生成答案） */
  code: string
  detail: string
}

export interface BulkAIResult {
  /** 预检口径：按上限估「题数 × 动作数」，中途不冻结 */
  precheck: {
    ok: boolean
    need_yuan: string
    balance_yuan: string
    /** 机构自带 Key（单价 0）→ 不走积分 */
    uses_own_key: boolean
    /** `echo` 表示 AI 未接通：失败原因是没配 Key，不是余额 */
    provider?: string
    /** 余额/估价读不到 → 放行（逐题的 hold 仍会拦） */
    unknown: boolean
  }
  results: BulkAICell[]
  summary: Record<string, number>
  /** 中途余额耗尽时非空，剩余题已按 `AI_CREDIT_INSUFFICIENT` 记账 */
  stopped: string
}

/**
 * 批量 AI（B 组）。
 *
 * ★★ `itemIds` **必传**：批量只对勾选的题生效。留空当「全部」是最危险的
 *   默认值 —— 勾了 5 道却改了 43 道，界面上看不出来。
 * ★ 余额不足后端回 **402** 且带 `precheck`（需多少/有多少），
 *   整批一道请求都不发；前端必须如实显示金额，不能报成「成功了 0 道」。
 */
export async function bulkAI(
  batchId: number,
  body: { itemIds: number[]; actions: BulkAction[]; useWeb?: boolean },
): Promise<BulkAIResult> {
  return http.post<BulkAIResult>(
    `/api/v1/ingest/batches/${batchId}/items/ai/bulk/`,
    { item_ids: body.itemIds, actions: body.actions, use_web: !!body.useWeb })
}

/**
 * 批次列表行（E 组）。
 *
 * ★★ 计数全部**后端现算**（`annotate`），不信 `detected_count` /
 *   `confirmed_count` 这两个冗余列 —— 它们只在开始/入库时各写一次，
 *   中途丢弃、改状态、手动补题都不会动它们。
 * ★ BANK 与 MANUAL 的完成度字段名**故意不同**（`pending` vs
 *   `pending_items`）：两套口径混算就会得出「还有 3 道没录」而其实是在
 *   等真题条目。
 */
export interface IngestBatchRow {
  id: number
  purpose: 'BANK' | 'MANUAL'
  status: string
  source_type: string
  title: string
  created_at: string
  /** 活跃时间 = 最后一题的更新时间，没有题时退回 `created_at` */
  updated_at: string
  /** `PARSING` / `IN_PROGRESS` / `HAS_GAP` / `STALLED` / `COMPLETED` */
  reason: string | null
  warnings: string[]
  detected_count: number
  confirmed_count: number
  /** BANK：切出几道题 */
  total: number
  /** BANK：已确认（含人工改过）几道 */
  done: number
  discarded: number
  /** BANK：还差几道没处理 */
  pending?: number
  /** MANUAL：还差几条真题没录（与 `pending` 分开，别混算） */
  pending_items?: number
  /** 继续录入落到第一道未完成题；MANUAL 为 null（续录在真题录入页） */
  next_seq: number | null
  /** 已确认但没入库的缺口（标了完成却少了题，就是它） */
  missing_in_db: number
  /**
   * F1 判据②：**是哪几道**没入库（题号）。只有 `missing_in_db` 这个数字时，
   * 老师得自己翻 12 道题去找；给了题号界面才能列出来/跳过去。
   * ★ 无缺口时为空数组（后端为此不发 SQL）。
   */
  missing_seqs: number[]
  /** `missing_seqs` 只列了前 20 道 —— 必须明说，不许静默截断 */
  missing_truncated: boolean
}

/**
 * F1：放弃剩余题目（破坏性，前端必须二次确认）。
 *
 * ★ 后端会把未确认的题标丢弃、确认过的先入库，然后收尾批次；
 *   已入库的题不受影响。返回 `imported` / `discarded` 供界面如实说结果。
 */
export async function abandonBatch(batchId: number): Promise<{
  imported: number
  discarded: number
}> {
  return http.post(`/api/v1/ingest/batches/${batchId}/abandon/`)
}

/**
 * F1：删除这条导入任务（**破坏性、不可恢复**，前端必须二次确认）。
 *
 * ★ 清到哪一层由后端定：删批次 + 级联 `IngestItem` / `IngestPage`；
 *   **已入库的 question 保留**。返回的 `kept_questions` 必须显示在确认框里 ——
 *   不说就是让老师自己猜已入库的题会不会跟着没。
 * ★ 2026-11-04：后端确认这是**硬删**（`ingest_batch` 没有 `deleted_at`），
 *   所以回执里多了文件名/题数/页数 —— 删错行时老师看提示就能立刻发现。
 */
export async function deleteBatch(batchId: number): Promise<{
  kept_questions: number
  /** 随批次一起删掉的题目行数（含未入库的） */
  deleted_items: number
  /** 随批次一起删掉的页表行数 */
  deleted_pages: number
  /** 文件名，用于核对删的是哪一份 */
  filename: string
  /** 恒为 true：`deleted_at` 不存在，删了不可恢复 */
  hard_deleted: boolean
}> {
  return http.del(`/api/v1/ingest/batches/${batchId}/`)
}

/**
 * 改批次的**科目范围**（校对页「科目」可改，2026-11-16）。
 *
 * ★ 与上传时是同一份口径：`[]` = 全部科目。
 * ★ 收回范围时，已经挂在**范围外**知识点上的题会越界。后端默认**拒绝**
 *   （400，`data.out_of_scope` 列出 `{item_id, seq, node_id, course_id}`），
 *   前端据此弹一次确认；确认后带 `clearOutOfScope=true` 重发，
 *   后端才清空这些题的知识点（并在回执里逐条列出来）。
 * ★ 回执里的 `ai_rerun` 恒为 false：改范围**不重算**已有 AI 建议 ——
 *   重算要走「批量 AI → 知识点」或逐题的 AI 入口。
 */
export interface IngestScopeChange {
  batch_id: number
  /** 新的范围（归一后的，可能与提交顺序不同：后端去重保序） */
  course_ids: number[]
  previous_course_ids: number[]
  /** 越界明细（`clearOutOfScope=true` 时就是要被清空的那批） */
  out_of_scope: Array<{
    item_id: number
    seq: number
    node_id: number
    course_id: number | null
    reason: string
  }>
  /** 真正被清空知识点的题（回执，逐条） */
  cleared: Array<{ item_id: number; seq: number; node_id: number }>
  cleared_count: number
  /** 恒 false：改范围不重算 AI 建议 */
  ai_rerun: boolean
}

export async function updateBatchScope(
  batchId: number,
  courseIds: number[],
  clearOutOfScope = false,
): Promise<IngestScopeChange> {
  return http.patch<IngestScopeChange>(
    `/api/v1/ingest/batches/${batchId}/`,
    { course_ids: courseIds, clear_out_of_scope: clearOutOfScope },
  )
}

/**
 * 切题进度（F2 判据③：进度来源可追溯，就是这个端点）。
 *
 * ★★ `percent` 为 **null** 时表示「这一阶段算不出总数」——
 *   前端必须显示「阶段名 + 已处理 N」，**不许**自己补一个 50% 上去。
 *   后端 `parse_job.progress()` 的注释把这条写死了。
 */
export interface IngestParseProgress {
  run_id: number | null
  /** `TaskRunStatus`；`RUNNING` 期间持续推进 */
  status: string
  /** `UPLOAD` / `EXTRACT` / `SEGMENT` / `LAYOUT` / `SAVE` / `AI` / `DONE` */
  stage: string
  /** 中文阶段名（后端 `STAGE_LABELS` 给，前端不另写一张映射表） */
  stage_label: string
  done: number
  total: number
  /** `total > 0` 才有值，否则 null —— 见上 */
  percent: number | null
  /** 进程中断（服务重启）已被后端就地判 FAILED：要显示「重传」而不是继续等 */
  stale: boolean
  error: string
  /**
   * 本阶段开始时刻（ISO 8601，后端 `started_at`）。
   * ★ 只用于显示「已用时 N 秒」—— 那是**真实计时**，不是补出来的百分比：
   *   `LAYOUT`（视觉兜底一次整卷调用）这类阶段 `total` 恒为 0，
   *   界面上必须有东西在动，否则 60 秒的等待和卡死长得一模一样。
   */
  started_at?: string | null
}

export async function getParseProgress(
  batchId: number,
): Promise<IngestParseProgress> {
  return http.get(`/api/v1/ingest/batches/${batchId}/parse-progress/`)
}

export interface IngestBatchListResult {
  items: IngestBatchRow[]
  total: number
  limit: number
  offset: number
  has_more: boolean
  purpose: string
  unfinished: boolean
}

export async function listBatches(
  params: {
    purpose?: 'BANK' | 'MANUAL'
    unfinished?: boolean
    limit?: number
    offset?: number
  } = {},
): Promise<IngestBatchListResult> {
  const q = new URLSearchParams()
  if (params.purpose) q.set('purpose', params.purpose)
  // ★ 默认只要未完成：这是「接着上次继续」的入口，不是历史档案
  q.set('unfinished', params.unfinished === false ? '0' : '1')
  q.set('limit', String(params.limit ?? 20))
  q.set('offset', String(params.offset ?? 0))
  return http.get<IngestBatchListResult>(`/api/v1/ingest/batches/?${q}`)
}

// ══════════════════════════════════════════════════════════
//  行内符号字典（P5）：标注一次，全批复用
// ══════════════════════════════════════════════════════════

export interface SymbolOccurrence {
  page: number
  bbox: number[]
  text: string
  /** 坐标口径 px / pt / unknown（存量页表缺口径）。混用不报错，必须显式带 */
  unit: string
}

export interface SymbolGroup {
  /** 位图字节的 sha1。★ 原样带回，不许自己拼（拼错=标注成功但一处没套上） */
  key: string
  count: number
  /** 字典里的写法；未标注时为空串 */
  text: string
  source: string
  annotated: boolean
  /** 这一批是**标注之前**导入的 → 题干里的字还没补上 */
  stale: boolean
  occurrences: SymbolOccurrence[]
}

/**
 * 本批的行内符号（按位图指纹分组）。
 *
 * ★★ 为什么要这个接口：φ / ≤ / ▽ 这类符号是**位图**，不在 PDF 文本层里，
 *   OCR 也认不出（实测 15 张里 13 张空、2 张猜成 `1`/`m`）。于是题干读起来
 *   是「32H8」而不是「φ32H8」，而**没有任何一处报错**。
 */
export async function listSymbols(batchId: number): Promise<{
  items: SymbolGroup[]
  applied: number
  unplaced: number
  /** E 组：由后端判定「本批是否还有需要标记的符号」，前端只用它决定按钮渲染 */
  has_pending: boolean
}> {
  return http.get(`/api/v1/ingest/batches/${batchId}/symbols/`)
}

/**
 * 标注一个符号：写进本机构字典 + 回填本批页表 +
 * **按切题时落的定位直接改写本批题干**（E 组，不用重新导入）。
 *
 * ★ `needs_reimport=true` 只剩三种情况：有 stale（锚对不上、一个字没改）、
 *   存量老批次没有定位信息、或本批有符号却一处都没补上。
 * ★ `stale_slots > 0` 时界面必须说「N 处位置已变，未改字」，不能说「已补好」。
 */
export async function annotateSymbol(
  batchId: number,
  body: { key: string; text: string },
): Promise<{
  key: string
  text: string
  created: boolean
  occurrences: number
  pages: number
  needs_reimport: boolean
  applied_items: number
  applied_slots: number
  stale_slots: number
  legacy_batch: number
}> {
  return http.post(
    `/api/v1/ingest/batches/${batchId}/symbols/`, body)
}

// ══════════════════════════════════════════════════════════
//  切题训练（P6）
// ══════════════════════════════════════════════════════════

export interface TrainReason {
  value: string
  label: string
  /** 该原因对应的处置要求（草稿里会写进提示词的那一句） */
  guide: string
}

export interface TrainSample {
  batch_id: number
  label: string
  status: string
  pages: number
  item_count: number
  judged: number
  fixed: number
  /** ★ 分母是**已判定**题，不是全部题。为 null 表示还没判过任何题 */
  hit_rate: number | null
}

export interface TrainItem {
  item_id: number
  seq: number
  printed_seq: number | null
  kind: string
  qtype: string
  group_title: string
  group_shared_figure?: {
    asset_id: number
    url: string
    source_seq: number | null
    group_title: string
  } | null
  shared_material?: {
    text?: string
    prompt?: string
    asset_id: number | null
    asset_ids?: number[]
    start: number
    end: number
    source_seq?: number
  } | null
  stem: string
  option_count: number
  /** 整题的小问数（`kind === 'multi'` 时 > 0，其他题为 0） */
  sub_count: number
  line_range: [number, number] | null
  page: number
  warnings: string[]
  verdict: string
  reason: string
  reason_note: string
}

export interface TrainProfile {
  item_total: number
  judged: number
  ok: number
  fixed: number
  hit_rate: number | null
  top_reasons: Array<{ reason: string; label: string; count: number }>
  min_fixes_for_draft: number
  can_generate: boolean
}

export interface TrainReplayColumn {
  metric: string
  baseline: number | null
  candidate: number | null
  gain?: number | null
  improved?: boolean
  usable?: boolean
  n?: number
  coverage?: number | null
}

export interface TrainDraft {
  id: number
  version: number
  status: string
  few_shot: number
  support_item_ids: number[]
  reason_counts: Record<string, number>
  created_at: string | null
  replay: {
    status: string
    why: string
    columns: TrainReplayColumn[]
  }
}

/** 原因枚举。★ 唯一来源是后端 `FeedbackReason`，前端不另写一张表。 */
export async function trainingReasons(): Promise<{
  items: TrainReason[]
}> {
  return http.get('/api/v1/ingest/training/reasons/')
}

/** 样本列表。`reason` 非空时只返回含该类修正的批次（Top 原因可点）。 */
export async function trainingSamples(reason = ''): Promise<{
  items: TrainSample[]
  reason: string
}> {
  const q = reason ? `?reason=${encodeURIComponent(reason)}` : ''
  return http.get(`/api/v1/ingest/training/samples/${q}`)
}

export async function trainingItems(batchId: number): Promise<{
  batch_id: number
  label: string
  items: TrainItem[]
}> {
  return http.get(`/api/v1/ingest/training/batches/${batchId}/items/`)
}

/** 提交判定。★ 一次一批，不是一题一请求（逐题发会留下半批判定）。 */
export async function trainingJudge(
  batchId: number,
  rows: Array<{
    item_id: number
    verdict: 'OK' | 'FIX'
    reason?: string
    note?: string
    line_range?: number[]
    qtype?: string
  }>,
): Promise<{
  written: number
  skipped: Array<{ item_id: number; why: string }>
  reason_counts: Record<string, number>
}> {
  return http.post(
    `/api/v1/ingest/training/batches/${batchId}/judge/`, { rows })
}

/**
 * G 组（方案 A）：待复核的自动记录 + 条数。
 *
 * ★ 首页显示「切题训练 · N 条待复核」的 N 就是这里的 `count`，
 *   由后端数（AUTO 且未复核），前端不自己算 —— 自己算会把 MANUAL 也数进去，
 *   于是这个数字只涨不落，老师点进去发现没有待办。
 */
export interface TrainPendingItem {
  id: number
  item_id: number
  seq: number | null
  batch_id: number | null
  reason: string
  note: string
  from: string | number | null
  to: string | number | null
  created_at: string
}

export async function trainingPending(limit = 20): Promise<{
  items: TrainPendingItem[]
  count: number
}> {
  return http.get('/api/v1/ingest/training/pending/', { limit })
}

/**
 * 复核自动记录（G 组）：老师说「这算判错」或「这只是顺手调整」。
 *
 * ★ 只改状态不删记录。★ 未经复核的自动记录**不进错误画像**：
 *   那里面有「老师只是顺手调一下」的噪声，进了画像会写出错误的提示词。
 */
export async function trainingReview(
  ids: number[], verdict: 'CONFIRMED' | 'REJECTED',
): Promise<{ written: number; verdict: string; pending: number }> {
  return http.post('/api/v1/ingest/training/review/', { ids, verdict })
}

export async function trainingProfile(): Promise<TrainProfile> {
  return http.get('/api/v1/ingest/training/profile/')
}

export async function trainingDrafts(): Promise<{
  items: TrainDraft[]
  platform_default: { id: number; version: number; source: string } | null
}> {
  return http.get('/api/v1/ingest/training/drafts/')
}

/** 生成草稿（L2）。★ 产出 DRAFT，ACTIVE 不动。 */
export async function trainingGenerate(): Promise<{
  id: number
  version: number
  few_shot: number
  support_item_ids: number[]
  reason_counts: Record<string, number>
  base_version: number
}> {
  return http.post('/api/v1/ingest/training/drafts/', {})
}

/** 回放三列指标。没有真模型时 `status=unavailable`，发布会被拦。 */
export async function trainingReplay(draftId: number): Promise<{
  status: string
  why?: string
  columns?: TrainReplayColumn[]
  batches?: number
}> {
  return http.post(
    `/api/v1/ingest/training/drafts/${draftId}/replay/`, {})
}

export async function trainingPublish(draftId: number): Promise<{
  published: boolean
  why?: string
  version: number
}> {
  return http.post(
    `/api/v1/ingest/training/drafts/${draftId}/publish/`, {})
}

// ══════════════════════════════════════════════════
//  导入升级：健康预检 · 一键收尾 · 高频纠偏 · 模板与报告
// ══════════════════════════════════════════════════

export interface BatchHealth {
  batch_id: number
  total: number
  clean_pending_count: number
  issue_count: number
  broken_count?: number
  incomplete_count?: number
  confirmed_count: number
  discarded_count: number
  issue_groups: Array<{
    code: string
    label: string
    count: number
    seqs: number[]
    /** true = 人工上传/贴图或 AI 参考草图 */
    is_ai_sketch?: boolean
  }>
}

export interface IngestAIReviewModel {
  slot: string
  model: string
  ok: boolean
  error: string
  answer: string
  explanation: string
  claimed_answer?: string
  self_inconsistent?: boolean
  confidence: number
}

export interface IngestAIReview {
  status: 'SINGLE' | 'AGREED' | 'CONFLICT' | 'VERIFIED' | 'EXISTING_CONFLICT' | 'RESOLVED'
  multi_ai: boolean
  failed_count?: number
  resolved_by?: string
  existing_answer: string
  models: IngestAIReviewModel[]
}

export interface AISolverSlotConfig {
  credential_id: number | null
  model: string
}

export interface AISolverConfig {
  multi_ai_enabled: boolean
  drawing_svg_enabled: boolean
  primary: AISolverSlotConfig
  reviewers: AISolverSlotConfig[]
}

export interface UsableAICredential {
  id: number
  scope: 'ORG' | 'PERSONAL'
  vendor: string
  provider: string
  model: string
  label: string
}

export interface BatchReport {
  batch_id: number
  status: string
  target_collection_id: number | null
  summary: {
    total: number
    imported: number
    discarded: number
    pending: number
  }
  items: Array<{
    seq: number
    item_id: number
    outcome: 'IMPORTED' | 'DISCARDED' | 'PENDING'
    question_id: number | null
    discard_reason: string
    stem_preview: string
    is_clean: boolean
    reasons: Array<{ code: string; label: string }>
    /** true = 人工上传/贴图或 AI 参考草图 */
    is_ai_sketch?: boolean
  }>
}

export interface IngestAIReviewModel {
  slot: string
  model: string
  ok: boolean
  error: string
  answer: string
  explanation: string
  claimed_answer?: string
  self_inconsistent?: boolean
  confidence: number
}

export interface IngestAIReview {
  status: 'SINGLE' | 'AGREED' | 'CONFLICT' | 'VERIFIED' | 'EXISTING_CONFLICT' | 'RESOLVED'
  multi_ai: boolean
  failed_count?: number
  resolved_by?: string
  existing_answer: string
  models: IngestAIReviewModel[]
}

export interface AISolverSlotConfig {
  credential_id: number | null
  model: string
}

export interface AISolverConfig {
  multi_ai_enabled: boolean
  drawing_svg_enabled: boolean
  primary: AISolverSlotConfig
  reviewers: AISolverSlotConfig[]
}

export interface UsableAICredential {
  id: number
  scope: 'ORG' | 'PERSONAL'
  vendor: string
  provider: string
  model: string
  label: string
}

export async function downloadExcelTemplate(): Promise<void> {
  const blob = await fetchBlob('/api/v1/ingest/template/')
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = 'zhifou_question_template.xlsx'
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export async function inspectXlsx(file: File): Promise<{
  headers: string[]
  sample_rows: string[][]
  guessed_map: Record<string, number>
}> {
  const fd = new FormData()
  fd.append('file', file)
  return http.upload('/api/v1/ingest/xlsx-inspect/', fd)
}

export async function getBatchHealth(batchId: number): Promise<BatchHealth> {
  return http.get<BatchHealth>(`/api/v1/ingest/batches/${batchId}/health/`)
}

export async function aiAutofillBatch(
  batchId: number,
  force = false,
): Promise<{
  batch_id: number
  filled_nodes: number
  filled_difficulty: number
  low_confidence_seqs: number[]
}> {
  return http.post(`/api/v1/ingest/batches/${batchId}/ai-autofill/`, { force })
}

export async function confirmCleanItems(batchId: number): Promise<{
  confirmed_count: number
  confirmed_ids: number[]
  blocked_count: number
  blocked: Array<{ seq: number; id: number; reasons: Array<{ code: string; label: string }> }>
}> {
  return http.post(`/api/v1/ingest/batches/${batchId}/items/confirm-clean/`, {})
}

export async function batchPatchItems(
  batchId: number,
  body: {
    item_ids: number[]
    qtype?: string
    node_id?: number
    difficulty?: number
    status?: string
  },
): Promise<{ updated: number }> {
  return http.post(`/api/v1/ingest/batches/${batchId}/items/batch-patch/`, body)
}

export async function pasteAnswersBatch(
  batchId: number,
  rawText: string,
  apply = true,
): Promise<{
  parsed_count: number
  matched_count: number
  updated: number
  conflicts: Array<{ seq: number; old: string; new: string }>
  unmatched: number[]
  matched: Array<{ seq: number; answer_raw: string; valid: boolean }>
}> {
  return http.post(`/api/v1/ingest/batches/${batchId}/paste-answers/`, {
    raw_text: rawText,
    apply,
  })
}

export async function getBatchReport(batchId: number): Promise<BatchReport> {
  return http.get<BatchReport>(`/api/v1/ingest/batches/${batchId}/report/`)
}

export async function downloadIssuesCsv(batchId: number): Promise<void> {
  const blob = await fetchBlob(`/api/v1/ingest/batches/${batchId}/issues.csv`)
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `ingest_batch_${batchId}_issues.csv`
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export async function mergeItemWithPrev(itemId: number): Promise<{
  merged_into_id: number
  batch_id: number
  detected_count: number
}> {
  return http.post(`/api/v1/ingest/items/${itemId}/merge-prev/`, {})
}

export async function splitItem(
  itemId: number,
  body: { split_at?: number; second_stem?: string } = {},
): Promise<{
  first_id: number
  second_id: number
  detected_count: number
}> {
  return http.post(`/api/v1/ingest/items/${itemId}/split/`, body)
}

export async function splitFigureByDividers(
  itemId: number,
  body: {
    source_index?: number | null
    source_asset_id?: number | null
    page?: number | null
    rect?: number[] | null
    layout: '1x4' | '2x2'
    x_splits: number[]
    y_split?: number | null
    strip_labels?: boolean
    attach?: boolean
  },
): Promise<{
  item?: IngestItem
  figures: Array<{ label: string; attach_point: string; asset_id: number; width: number; height: number }>
  attached: boolean
}> {
  return http.post(`/api/v1/ingest/items/${itemId}/figures/split-dividers/`, body)
}

export async function eraseFigureRegions(
  itemId: number,
  index: number,
  body: {
    strokes?: Array<{ points: Array<[number, number]>; radius: number }>
    rects?: Array<[number, number, number, number]>
    auto_trim?: boolean
    revert?: boolean
  },
): Promise<{
  item: IngestItem
  figure: IngestItem['figures'][number]
  asset_id: number
  prev_asset_id: number
}> {
  return http.post(`/api/v1/ingest/items/${itemId}/figures/${index}/erase/`, body)
}

export async function uploadItemFigure(
  itemId: number,
  payload: {
    attach_point: string
    file?: File
    data_url?: string
    replace_by_attach_point?: boolean
  },
): Promise<{
  item: IngestItem
  asset_id: number
  attach_point: string
}> {
  if (payload.file) {
    const fd = new FormData()
    fd.append('file', payload.file)
    fd.append('attach_point', payload.attach_point)
    fd.append('replace_by_attach_point', String(payload.replace_by_attach_point ?? true))
    const token = tokenStore.access
    const res = await fetch(`/api/v1/ingest/items/${itemId}/figures/upload/`, {
      method: 'POST',
      headers: token ? { Authorization: `Bearer ${token}` } : {},
      body: fd,
    })
    const json = await res.json().catch(() => ({}))
    if (!res.ok) {
      throw new ApiError(res.status, json.code || 'UPLOAD_ERROR', json.message || '上传失败', json)
    }
    return json.data ?? json
  }
  return http.post(`/api/v1/ingest/items/${itemId}/figures/upload/`, {
    attach_point: payload.attach_point,
    data_url: payload.data_url || '',
    replace_by_attach_point: payload.replace_by_attach_point ?? true,
  })
}

export async function getAISolverConfig(): Promise<{
  config: AISolverConfig
  credentials: UsableAICredential[]
}> {
  return http.get('/api/v1/ingest/ai-solver-config/')
}

export async function saveAISolverConfig(config: AISolverConfig): Promise<{
  config: AISolverConfig
  credentials: UsableAICredential[]
}> {
  return http.put('/api/v1/ingest/ai-solver-config/', config)
}

export async function solveItem(
  itemId: number,
  opts: { mode?: 'all' | 'fill_missing' | 'review_existing'; multi_ai?: boolean } = {},
): Promise<{ item: IngestItem; review: IngestAIReview | null; skipped: boolean }> {
  return http.post(`/api/v1/ingest/items/${itemId}/ai-solve/`, opts)
}

export async function adoptSolveChoice(
  itemId: number,
  body: {
    action: 'use_model' | 'keep_existing' | 'manual'
    model_index?: number
    answer_raw?: string
    explanation?: string
  },
): Promise<{ item: IngestItem; review: IngestAIReview | null }> {
  return http.post(`/api/v1/ingest/items/${itemId}/ai-solve/adopt/`, body)
}

export async function startBatchSolve(
  batchId: number,
  mode: 'fill_missing' | 'review_existing' | 'all' = 'fill_missing',
): Promise<{ run_id: number | null; submitted: boolean; error: string }> {
  return http.post(`/api/v1/ingest/batches/${batchId}/ai-solve-batch/`, { mode })
}
