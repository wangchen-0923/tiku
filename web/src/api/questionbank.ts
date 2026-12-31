/**
 * 题库 API。
 *
 * ★★ 响应契约（**必须按后端实际返回写，不能凭 DRF 默认约定猜**）：
 *
 *   DRF 分页默认给 `{count, next, previous, results}`，但本项目的
 *   `ZfJSONRenderer` 把它**改写**成了：
 *
 *       { code, message, data: { items, total, next, previous } }
 *
 *   即 `results → items`、`count → total`。
 *   我第一版按 DRF 默认写了 `data.results` / `data.count`，
 *   首页统计直接报 `KeyError`——**这类错误类型系统抓不到**，
 *   只有真的发一次请求才会暴露。
 *
 * ★ 列表是**摘要**，不含题干全文（后端刻意如此：几千条 × 每条几百字
 *   会让响应到几 MB）。字段是 `stem_preview`（80 字），
 *   详情走 `/questions/{id}/`。
 */

import { fetchBlob, http } from './http'

/** 本项目的分页信封（注意是 `items` / `total`，不是 `results` / `count`）。 */
export interface Paged<T> {
  items: T[]
  total: number
  next: string | null
  previous: string | null
}

/** 列表项（对齐后端 `QuestionListSerializer`）。 */
export interface QuestionBrief {
  id: number
  uuid: string
  type: string
  subject: string
  grade_band: string
  /** ★ 80 字摘要，不是全文（表格视图用） */
  stem_preview: string
  /** ★ 完整题干（卡片视图用）。与 `stem_preview` 并存各有消费方 */
  stem: string
  /** ★ 选项（卡片视图渲染 A/B/C/D；非选择题为 []） */
  options: QuestionOption[]
  /** ★ 答案（卡片里折叠展示，默认收起） */
  answer: string
  /** ★ 知识点，主知识点在前，最多 3 个 */
  knowledge: { name: string; is_primary: boolean }[]
  /**
   * 使用情况。★ `null` 表示**后端没算**（不是"没出过"）。
   * - `used_papers`：「组过几份卷」，含还没考的
   * - `exam_count`：「考过几场」，只有考过才有学生表现
   * - `lost_rate`：失分率 0–1，`null` = 样本不足（< rate_min_n）
   */
  usage: {
    used_papers: number
    exam_count: number
    lost_rate: number | null
    rate_min_n: number
  } | null
  /** ★ 题干提到图但一张配图都没有：会阻断定稿、进不了组卷池 */
  missing_figure: boolean
  status: string
  source_type: string
  /** ★ 字符串（后端是 Decimal，序列化成 "3.00"） */
  difficulty_effective: string
  difficulty_band: string
  difficulty_source: string
  /** ★ NULL = 未标注（不是默认档），不要当成"理解"显示 */
  cognitive_level: string | null
  has_figure: boolean
  figure_count: number
  /** ★ 小问数量（0 = 独立题）：整题化之后列表也要能看出来 */
  sub_count: number
  answer_count: number
  correct_rate: number | null
  task_id: number | null
  task_name: string
  created_at: string
  /** ★ 双轨（v2.0）：所属题库 */
  bank_id: number | null
  bank_kind: '' | 'PRIVATE' | 'PUBLIC'
  /** ★ 下载来的副本才有：来源公共题 id */
  source_question_id: number | null
  /** ★ 来源题已更新（漂移角标的数据源，只提示不自动同步） */
  source_drift: boolean
  /** 自由标签（如 ["期末必考", "易错"]） */
  tags?: string[]
  /** 个人星标收藏 */
  is_starred?: boolean
  /** 选项排版：'' 自动 / '1x4' / '2x2' / '1x1' */
  option_layout?: '' | '1x4' | '2x2' | '1x1'
  figure_layout?: '' | 'below' | 'right' | 'grid2'
  /** 列表卡片配图缩略图 */
  figures?: QuestionFigure[]
  /** 所属题夹摘要 */
  collections?: { id: number; name: string }[]
}

// ══════════════════════════════════════════════════
//  详情（对齐后端 `QuestionDetailSerializer`）
// ══════════════════════════════════════════════════

export interface QuestionOption {
  id: number
  /** 卷面标签 A/B/C/D… */
  label: string
  content_html: string
  content_text: string
  sort_order: number
  is_correct: boolean
  image_asset_id: number | null
}

export interface QuestionKnowledgeLink {
  knowledge_node_id: number
  node_name: string
  node_code: string
  weight: string
  is_primary: boolean
  source: string
}

// ══════════════════════════════════════════════════
//  整题的小问（一题多问 · 2026-11-07）
// ══════════════════════════════════════════════════
//
// ★★ 一道分析题 = 1 条 `Question` + N 个小问。小问**只存**在
//   `Question.sub_questions` 这个 JSON 里，不落 `question_option` 表；
//   每个小问的题型各自独立（同一道分析题里既有判断题又有计算题是常态）。
//
// ★ 序号 `no` 就是配图挂点（`SUB_1`…），所以它必须是 1..N 连续。

/** 一个小问的选项（选择题/判断题才有）。 */
export interface SubQuestionOption {
  label: string
  content_text: string
  content_html?: string
  is_correct?: boolean
}

/** 小问（后端归一后的形状，详情返回的就是它）。 */
export interface QuestionSubQuestion {
  no: number
  qtype: string
  /** 题干纯文本（`stem_html` 有值时前端用它渲染富文本） */
  stem_text: string
  stem_html?: string
  /** 配分（后端是 float） */
  score: number
  options: SubQuestionOption[]
  /** 形状随 qtype 变：`{value}` / `{blanks}` / `{text}` */
  answer: Record<string, unknown>
  /** 派生好的展示文本（`(1)` 这一问的答案） */
  answer_text: string
  /** 逐问解析（2026-11-07 导入页可编辑，落库白名单只认这个键名） */
  explanation_text?: string
}

/**
 * 新建时提交的小问。
 *
 * ★ 序号由前端**按顺序**给（删掉中间一问就要重排）：后端要求
 *   1..N 连续，跳号会直接 400 并说清「第 N 项写的是 M」。
 */
export interface SubQuestionInput {
  no: number
  qtype: string
  stem_text: string
  score: number
  options?: SubQuestionOption[]
  answer?: Record<string, unknown>
}

/** 能承载小问的父题型（与后端 `SUB_QUESTION_HOST_TYPES` 一致）。 */
export const SUB_QUESTION_HOST_TYPES: readonly string[] = [
  'ANALYSIS', 'CALCULATION', 'DRAWING',
]

/** 小问可用的题型（与后端 `SUB_QUESTION_TYPES` 一致；不含论述题）。 */
export const SUB_QUESTION_TYPES: ReadonlyArray<{ value: string; label: string }> = [
  { value: 'TRUE_FALSE', label: '判断题' },
  { value: 'SINGLE_CHOICE', label: '单选题' },
  { value: 'MULTIPLE_CHOICE', label: '多选题' },
  { value: 'FILL_BLANK', label: '填空题' },
  { value: 'SHORT_ANSWER', label: '简答题' },
  { value: 'CALCULATION', label: '计算题' },
  { value: 'DRAWING', label: '作图题' },
  { value: 'ANALYSIS', label: '分析题' },
]

/** 小问数量上限（与后端 `SUB_QUESTION_MAX` 一致：配图挂点只有 `SUB_1..12`）。 */
export const SUB_QUESTION_MAX = 12

export interface QuestionFigure {
  id: number
  asset_id: number
  /**
   * 出图路径（后端决定，前端**不要**自己拼）。
   *
   * ★★ 两种情况走**不同端点**，而且必须不同：
   *   · 本校题配图   → `/api/v1/media/assets/{id}/content/`
   *   · 公共题配图   → `/api/v1/media/public-figures/{id}/content/`
   *     公共题的图归平台机构，本校端点读不到；而 `asset_id` 只在机构内
   *     唯一 —— 自己拼 `/assets/12/content/` 会把「平台 12 号」和
   *     「本校 12 号」当成一张图（缓存串图，表现为「图显示了但不是这张」）。
   */
  content_url: string
  attach_point: string
  seq_in_question: number
  caption: string
  figure_category: string
  description: string
  /** ★ `PENDING` 的配图会**阻止**题目用于组卷（三个硬保证之一） */
  review_status: string
  binding_confidence: string | null
  binding_method: string
  quality_score: string | null
  quality_flags: unknown
}

/**
 * 题目详情。
 *
 * ★★ 难度有**四个字段**，不是一（设计文档 2.4）：
 *
 *     difficulty_manual    教师手填（有值时**优先级最高**）
 *     difficulty_ai        AI 估算
 *     difficulty_stat      正确率统计反推
 *     difficulty_effective 实际生效值（按上面优先级算出）
 *     difficulty_source    effective 来自哪个来源
 *
 *   ★ 所以「改难度」要改 `difficulty_manual`，而不是 `effective`
 *     —— 后者是派生值，改了也会被重算覆盖。
 */
export interface QuestionDetail {
  id: number
  uuid: string
  type: string
  subject: string
  grade_band: string
  course_id: number | null
  task_id: number | null
  task_name: string
  chapter_raw: string
  stem_html: string
  stem_text: string
  stem_hash: string
  options: QuestionOption[]
  /** ★ 形态随题型变化（选择题 `{"value":"C"}`；填空 `{"blanks":[...]}`） */
  answer: Record<string, unknown>
  answer_text: string
  answer_count: number
  explanation_html: string
  explanation_text: string
  difficulty_manual: string | null
  difficulty_ai: string | null
  difficulty_stat: string | null
  difficulty_effective: string
  difficulty_source: string
  difficulty_band: string
  cognitive_level: string | null
  has_figure: boolean
  figure_count: number
  /** ★ 小问数量（0 = 独立题）。没有它，列表上「整题」与「独立题」长得一样 */
  sub_count: number
  /** ★ 详情才给：小问清单（独立题为空数组） */
  sub_questions: QuestionSubQuestion[]
  figures: QuestionFigure[]
  /** ★ 干扰项质量提示（D5，空数组=没问题）。**只告警不阻断** —— 
   *  这四条都是「可疑」不是「错误」，改不改由老师定 */
  quality_warnings: QualityWarning[]
  knowledge_links: QuestionKnowledgeLink[]
  correct_rate: number | null
  source_type: string
  /** 溯源与质量信号（AI 生成的题才有内容） */
  source_ref: QuestionSourceRef
  figure_spec?: Record<string, unknown> | null
  status: string
  ai_evidence: unknown
  reviewed_at: string | null
  created_at: string
  updated_at: string
  tags?: string[]
  is_starred?: boolean
  option_layout?: '' | '1x4' | '2x2' | '1x1'
  figure_layout?: '' | 'below' | 'right' | 'grid2'
}

/** 干扰项质量提示（后端 `check_distractors` 的产出）。 */
export interface QualityWarning {
  rule: 'SENTINEL' | 'ECHO' | 'LENGTH' | 'POLARITY'
  message: string
  labels: string[]
}

/** 引证是否成立（后端 `generation._verify_quote` 的结论）。 */
export type CitationState = 'SUPPORTED' | 'UNSUPPORTED' | 'UNVERIFIED' | 'MISSING'

/** 答案反查结论（后端 `generation._verify_answers` 的产出）。 */
export type AnswerCheckState = 'CONFIRMED' | 'SUSPECT' | 'SKIPPED'

/**
 * 题目溯源（`question.source_ref`）。
 *
 * ★ 这是 AI 题的「凭据」：哪次调用生成的、引了哪几条知识库条目、
 *   依据是否成立、答案反查结论。老师复核时看的就是这里。
 * ★ 字段全部可选：老师手写的题没有 `source_ref`（后端存 `{}`）。
 */
export interface QuestionSourceRef {
  ai_call_log_id?: number
  prompt_template?: string
  prompt_version?: number | null
  /** 本次**注入**的全部条目（成本口径） */
  kb_entry_ids?: number[]
  /** 这道题**自报**用了哪几条（两级计分只认这个） */
  cited_entry_ids?: number[]
  /** 申报了但不在注入范围内的 id（模型在凭印象编 id 的证据） */
  cited_entry_ids_dropped?: number[]
  evidence_quote?: string
  citation_state?: CitationState
  citation_hit_entry_id?: number
  answer_check?: {
    state: AnswerCheckState
    /** 模型独立作答得到的答案 */
    model_answer?: string
    reason?: string
    confident?: boolean
  }
  confidence?: number
  index?: number
  [key: string]: unknown
}

export interface ListQuestionParams {
  page?: number
  pageSize?: number
  keyword?: string
  type?: string
  status?: string
  difficultyBand?: string
  /** ★ `''` 表示「只看未标注的题」；不传 = 不筛 */
  cognitiveLevel?: string
  sourceType?: string
  hasFigure?: boolean
  /** ★ 只看「配图待确认」的题（挡住组卷，首页待办卡的入口） */
  figurePending?: boolean
  onlyUsable?: boolean
  courseId?: number
  chapterId?: number
  taskId?: number
  nodeId?: number
  /**
   * 双轨（v2.0）：取哪个库的题。
   *
   * ★ 不传 = `private`（后端默认）。**不要**指望传空字符串表示「全部」——
   *   后端只认 `private` / `public`，`all` 会 400（见视图 docstring：
   *   两个列表的收窄口径不同，拼成一个 QuerySet 会破坏分页）。
   */
  bank?: 'private' | 'public'
  /** 只看**没组过卷**的题（防同一份题反复出） */
  unused?: boolean
  /** 题夹筛选 */
  collectionId?: number
  /** 标签筛选 */
  tag?: string
  /** 仅看星标收藏 */
  starred?: boolean
  /** 排序：newest / oldest / hardest / easiest / most_used / least_used / most_lost */
  ordering?: string
  /** 质检筛查：composite_figure / missing_fig_or_opt / dirty_text_formula / template_explanation / missing_meta */
  qualityIssue?: string
}

export async function listQuestions(
  params: ListQuestionParams = {},
): Promise<Paged<QuestionBrief>> {
  return http.get<Paged<QuestionBrief>>('/api/v1/questions/', {
    page: params.page,
    page_size: params.pageSize,
    // ★★ 后端读的参数名是 **`keyword`**。
    //    前端曾传 `search`，被静默忽略，**搜索框一直返回全部题**
    //    （实测：`?keyword=X` → total=1，`?search=X` → total=1944）。
    //    这类错**不报错**，只有真发请求比对总数才发现。
    keyword: params.keyword,
    type: params.type,
    status: params.status,
    difficulty_band: params.difficultyBand,
    // ★★ 这一行漏过一次：`difficultyBand` 有映射、`cognitiveLevel` 没有，
    //    于是选了「未标注」→ 下拉显示对了 → 列表**一条都没过滤**。
    //    这类错不报错，只有真发请求比对总条数才看得见。
    //    ★ 新增任何 `ListQuestionParams` 字段，必须同时加进这张映射表。
    cognitive_level: params.cognitiveLevel,
    source_type: params.sourceType,
    has_figure: params.hasFigure === undefined
      ? undefined
      : String(params.hasFigure),
    only_usable: params.onlyUsable ? 'true' : undefined,
    figure_pending: params.figurePending ? 'true' : undefined,
    // ★ 只看没组过卷的题（A1 配套）。判据在后端走 `PaperItem`，
    //   与卡片上「组过 N 次」同源 —— 否则会出现「筛了没组过却显示组过 2 次」。
    unused: params.unused ? 'true' : undefined,
    course_id: params.courseId,
    chapter_id: params.chapterId,
    task_id: params.taskId,
    node_id: params.nodeId,
    bank: params.bank,
    collection_id: params.collectionId,
    tag: params.tag,
    starred: params.starred ? 'true' : undefined,
    ordering: params.ordering,
    quality_issue: params.qualityIssue || undefined,
  })
}

/**
 * 只取总数。
 *
 * ★ `page_size=1` 让响应体最小 —— 我们要的只是 `total`，
 *   没必要把 20 条数据也传回来。
 */
export async function countQuestions(
  params: Omit<ListQuestionParams, 'page' | 'pageSize'> = {},
): Promise<number> {
  const data = await listQuestions({ ...params, pageSize: 1 })
  return data.total
}

/** 题目详情（含题干全文、选项、答案、解析、知识点、配图）。 */
export async function getQuestion(id: number): Promise<QuestionDetail> {
  return http.get<QuestionDetail>(`/api/v1/questions/${id}/`)
}

// ══════════════════════════════════════════════════
//  写入
// ══════════════════════════════════════════════════

/** 选项输入（对齐 `OptionInputSerializer`）。 */
export interface OptionInput {
  label: string
  content_text: string
  content_html?: string
  image_asset_id?: number | null
}

/**
 * 新建题目（**默认落 `DRAFT`**）。
 *
 * ★ 必填只有三项：`course_id` / `question_type` / `stem_text`。
 *   其余按题型给：选择题给 `options` + `answer`，填空题给
 *   `answer.blanks`。
 *
 * ★ `check_duplicate` 默认 **true**：后端会做三层去重，
 *   命中时返回业务分支（不是 4xx）——调用方要处理
 *   「疑似重复，是否继续」。
 */
export interface CreateQuestionBody {
  course_id: number
  question_type: string
  stem_text: string
  /**
   * ★ 整题化（2026-11-07）：带 `sub_questions` 时**不要**传 `answer` ——
   *   父题答案由各小问派生。两样都传会被后端拒（不许两处答案分叉）。
   */
  answer?: Record<string, unknown>
  /** 整题的小问（仅分析/计算/识图题）。父题答案由它们派生出来 */
  sub_questions?: SubQuestionInput[]
  options?: OptionInput[]
  /** ★ 这道题涉及的**全部**知识点（主 1 + 次 N）。 */
  node_ids?: number[]
  /** 主知识点（决定归哪一章）；不传取 `node_ids[0]`。 */
  primary_node_id?: number | null
  task_id?: number | null
  explanation?: string
  difficulty?: number | null
  /** 识记/理解/应用/分析；不传 = 未标注 */
  cognitive_level?: string | null
  source_type?: string
  source_ref?: string
  check_duplicate?: boolean
  tags?: string[]
  is_starred?: boolean
  option_layout?: '' | '1x4' | '2x2' | '1x1'
  figure_layout?: '' | 'below' | 'right' | 'grid2'
  /** 教师自建私有题直接设为 APPROVED，无需走审核 */
  auto_approve?: boolean
  /** 创建后直接加入指定题夹 */
  collection_id?: number | null
}

/** 新建。返回详情（`created` 201）。 */
export async function createQuestion(
  body: CreateQuestionBody,
): Promise<QuestionDetail> {
  return http.post<QuestionDetail>('/api/v1/questions/', body)
}

/**
 * 修改题目（部分字段）。
 *
 * ★ 后端只接受这 7 个字段：`stem_text` / `answer` / `options` /
 *   `explanation` / `difficulty` / `task_id` / `node_ids`。
 *   改**题型**或**课程**不在其中 —— 那是「另一道题」，
 *   应该新建而不是改（否则已有作答记录会失去意义）。
 *
 * ★★ `difficulty` 改的是 `difficulty_manual`（教师手填）。
 *   它优先级最高，所以这是**人工补难度标注的唯一通路** ——
 *   也是解决「题库难度全是 3.00」的办法。
 */
export interface UpdateQuestionBody {
  stem_text?: string
  answer?: Record<string, unknown>
  options?: OptionInput[]
  explanation?: string
  /** ★ 写入 `difficulty_manual`，1–5（允许 0.5 步长） */
  difficulty?: number | null
  /** ★ 传 `''` = 清空为未标注；不传 = 不改 */
  cognitive_level?: string | null
  task_id?: number | null
  /** ★ 全量替换：不在列表里的旧关联会被删除。 */
  node_ids?: number[]
  /** ★ 主知识点；不传 = 保留原主（不会被列表顺序悄悄改掉）。 */
  primary_node_id?: number | null
  tags?: string[]
  sub_questions?: SubQuestionInput[]
  figure_order?: number[]
  is_starred?: boolean
  option_layout?: '' | '1x4' | '2x2' | '1x1'
  figure_layout?: '' | 'below' | 'right' | 'grid2'
  /** 已通过的私有题在编辑页原地保存，不退回草稿 */
  in_place?: boolean
}

/** 编辑某题时可挂的知识点（主 / 次分开给，判据在后端）。 */
export interface QuestionNodeOption {
  id: number
  code: string
  name: string
  task_id: number | null
  task_name: string
  in_question_task: boolean
}

export interface QuestionNodeOptions {
  current: Array<{
    node_id: number
    code: string
    name: string
    is_primary: boolean
    weight: string
    source: string
  }>
  primary_options: QuestionNodeOption[]
  secondary_options: QuestionNodeOption[]
  task_id: number | null
  course_id: number | null
  note: string
}

export async function getQuestionNodeOptions(
  id: number,
): Promise<QuestionNodeOptions> {
  return http.get<QuestionNodeOptions>(`/api/v1/questions/${id}/node-options/`)
}

export async function updateQuestion(
  id: number,
  body: UpdateQuestionBody,
): Promise<QuestionDetail> {
  return http.patch<QuestionDetail>(`/api/v1/questions/${id}/`, body)
}

/**
 * 删除题目。
 *
 * ★ 后端接受一个可选的 `reason`（≤500 字）用于审计。
 *   `http.del` 支持带 body，所以这里传得进去。
 */
export async function deleteQuestion(
  id: number,
  reason = '',
): Promise<{ id: number }> {
  return http.del<{ id: number }>(`/api/v1/questions/${id}/`, undefined, {
    reason,
  })
}

/**
 * 审核入参。
 *
 * ★★ 是 `action: "APPROVE" | "REJECT"`，**不是** `approve: true/false`。
 *   我第一版按布尔写，后端直接 400：「`action` 该字段是必填项」。
 */
export interface ReviewBody {
  action: 'APPROVE' | 'REJECT'
  reason?: string
}

/**
 * 撤回为草稿（**编辑已审核题目的唯一合法路径**）。
 *
 * ★★ 为什么需要它：
 *
 *   `PATCH /questions/{id}/` 对 `APPROVED` 的题返回 **409**，
 *   错误信息是「请先调用 revise 撤回为草稿」。
 *   而**这个端点是后来才补的** —— 原来服务方法 `revise_question()`
 *   存在、`urls.py` 里却没有路径，于是照着提示做**没有任何接口可调**，
 *   已审核的题就改不了了。
 *
 *   ★ 而「打标」（关联知识点）恰恰常在审核之后才想起来补。
 *
 * ★ 撤回为什么是必要的（不是过度设计）：已发布的试卷用**快照**，
 *   改了题库不会改到历史卷。若允许直接改已审核的题，
 *   老师会以为「卷子上的题也变了」而不去重发 ——
 *   撤回会同时把引用它的**未发布**试卷标记为需重新定稿，让影响面可见。
 */
export async function reviseQuestion(
  id: number,
  reason = '',
): Promise<QuestionDetail> {
  return http.post<QuestionDetail>(`/api/v1/questions/${id}/revise/`, {
    reason,
  })
}

/** 审核（通过 / 驳回）。 */
export async function approveQuestion(
  id: number,
  body: ReviewBody,
): Promise<QuestionDetail> {
  return http.post<QuestionDetail>(`/api/v1/questions/${id}/approve/`, body)
}

/** 相似题（三层去重的结果）。 */
export async function listSimilarQuestions(
  id: number,
): Promise<QuestionBrief[]> {
  const d = await http.get<{ items?: QuestionBrief[] } | QuestionBrief[]>(
    `/api/v1/questions/${id}/similar/`,
  )
  if (Array.isArray(d)) return d
  return (d as { items?: QuestionBrief[] }).items ?? []
}

/**
 * AI 生成解析（`gen_explanation`）。
 *
 * ★ 默认 `apply=false`：**只生成不回写**，前端把它填进编辑框让老师过一眼。
 *   解析是要给学生看的内容，模型直接改进库风险太高，
 *   而且会覆盖掉老师可能已经改过的版本。
 *
 * ★ 三种「生成成功但不该落库」的情况后端会带 `blocked_reason` 回来：
 *   `EMPTY_EXPLANATION` / `INSUFFICIENT_EVIDENCE` / `LOW_CONFIDENCE`。
 *   界面必须把它们当**提示**展示，而不是当成功。
 */
export interface ExplanationResult {
  question_id: number
  status: string
  applied: boolean
  explanation?: string
  key_points?: string[]
  citations?: number[]
  confidence?: number
  grounded?: boolean
  blocked_reason?: string
  error?: string
  provider?: string
  model?: string
  call_log_id?: number | null
  cost_yuan?: number
  latency_ms?: number
  tokens?: { input: number; output: number }
}

export async function generateExplanation(
  id: number,
  opts: { apply?: boolean; force?: boolean } = {},
): Promise<ExplanationResult> {
  return http.post<ExplanationResult>(
    `/api/v1/questions/${id}/generate-explanation/`,
    { apply: opts.apply === true, force: opts.force === true },
  )
}

// ══════════════════════════════════════════════════
//  题库双轨（v2.0）：提交 / 审核 / 下载
// ══════════════════════════════════════════════════

/** 提交到公共库的结果（`POST /questions/{id}/submit-to-public/`）。 */
export interface SubmitToPublicResult {
  public_question_id: number
  status: string
  submitted_at: string
  /**
   * 跟着题一起进公共库的配图数。
   *
   * ★ B4·方案三：配图默认**一起带过去**（后端把每张图的字节复制成
   *   平台机构自己的一份 asset）。所以「提交后掉图」已经不存在了。
   */
  shared_figures: number
  /** 明确选择「不带配图」而丢掉的张数（走 `dropFigures` 逃生门时 > 0） */
  dropped_figures: number
  node_codes: string[]
}

/**
 * 把本校私有题提交到公共库（**复制**，本校那道题不受影响）。
 *
 * ★ 配图默认一起带过去（B4·方案三）。后端对**未确认**的图会返回 409
 *   （`data.unconfirmed_count` / `data.unconfirmed_image_ids`）——
 *   那是在说「请先去确认配图」，不是「请丢掉配图」。
 *
 * ★★ `dropFigures` 是**逃生门**而不是主路径：只有老师明确
 *   「这题的图不方便共享」时才传 true。
 *   ★ 不要为了「让他能提交」而在这条分支里默认传 true —— 那是静默丢图。
 */
export async function submitToPublic(
  id: number,
  opts: { note?: string; dropFigures?: boolean } = {},
): Promise<SubmitToPublicResult> {
  return http.post<SubmitToPublicResult>(
    `/api/v1/questions/${id}/submit-to-public/`,
    { note: opts.note ?? '', drop_figures: opts.dropFigures === true },
  )
}

/** 审核队列项（对齐后端 `PublicReviewQueueView`）。 */
export interface PublicReviewItem {
  id: number
  stem_preview: string
  type: string
  status: string
  course_name: string
  task_name: string
  submitted_from_org_id: number | null
  submitted_from_org_name: string
  submitted_from_question_id: number | null
  submitted_at: string | null
  submit_note: string
  node_codes: string[]
  /** 提交时带进公共库的配图数（B4·方案三） */
  shared_figures: number
  /** 提交时明确丢弃的配图数（与 `shared_figures` 互斥） */
  dropped_figures: number
  /** 已等待小时数：> 72 应在界面上标红（R7 堆积可见） */
  waiting_hours: number | null
}

export interface PublicReviewQueue {
  stats: {
    pending: number
    approved: number
    rejected: number
    archived: number
    total: number
  }
  total: number
  limit: number
  offset: number
  items: PublicReviewItem[]
}

/** 公共题审核队列（系统管理员看全平台，学校平台账户看本校）。 */
export async function listPublicReviewQueue(params: {
  status?: string
  keyword?: string
  limit?: number
  offset?: number
} = {}): Promise<PublicReviewQueue> {
  return http.get<PublicReviewQueue>(
    '/api/v1/questions/public/review-queue/',
    {
      status: params.status,
      keyword: params.keyword,
      limit: params.limit,
      offset: params.offset,
    },
  )
}

/** 公共题详情（**含待审**；系统管理员看全部，学校平台账户看本校提交的）。
 *
 *  ★ 不能复用 `getQuestion(id)`：那个走 `for_org()`，只放行已审核的公共题，
 *    审核员点进待审题会 404（等于盲审）。
 */
export async function getPublicQuestion(id: number): Promise<QuestionDetail> {
  return http.get<QuestionDetail>(`/api/v1/questions/public/${id}/`)
}

/**
 * 「我的共享」一行（批次 E）。
 *
 * ★ 这是**公共库那份副本**，不是本校原件：审核状态与驳回理由都挂在副本上。
 *   `id` 是公共题 id，`source_question_id` 才是本校那道题的 id。
 */
export interface MyShareItem {
  id: number
  stem_preview: string
  type: string
  status: 'PENDING_REVIEW' | 'APPROVED' | 'REJECTED' | 'ARCHIVED'
  status_label: string
  course_name: string
  task_name: string
  submitted_at: string | null
  reviewed_at: string | null
  /** 驳回理由：老师收到的唯一反馈，被驳回时界面上必须在视野内 */
  reject_reason: string
  waiting_hours: number | null
  submit_note: string
  node_codes: string[]
  shared_figures: number
  dropped_figures: number
  source_question_id: number | null
}

export interface MySharesResult {
  items: MyShareItem[]
  total: number
  /** 四个状态的行数。★ 后端算：它必须与本次列表同源 */
  stats: {
    PENDING_REVIEW: number
    APPROVED: number
    REJECTED: number
    ARCHIVED: number
  }
}

/** 我提交到公共库的题及审核状态（教师看自己的，管理员看本校全部）。 */
export async function listMyShares(params: {
  status?: string
  limit?: number
} = {}): Promise<MySharesResult> {
  return http.get<MySharesResult>('/api/v1/questions/my-shares/', {
    status: params.status,
    limit: params.limit,
  })
}

/** 审核单道公共题。★ 驳回必须带 reason，否则后端 400 `REASON_REQUIRED`。 */
export async function reviewPublicQuestion(
  id: number,
  body: ReviewBody,
): Promise<{ id: number; status: string }> {
  return http.post<{ id: number; status: string }>(
    `/api/v1/questions/public/${id}/review/`,
    body,
  )
}

/** 批量审核（一次最多 50 道）。返回 `done` / `skipped` 两份清单。 */
export async function batchReviewPublic(
  questionIds: number[],
  body: ReviewBody,
): Promise<{ done: number[]; skipped: { id: number; why: string }[]; action: string }> {
  return http.post('/api/v1/questions/public/batch-review/', {
    question_ids: questionIds,
    action: body.action,
    reason: body.reason ?? '',
  })
}

/** 下架公共题。★ 已下载出去的副本不受影响（复制语义）。 */
export async function archivePublicQuestion(
  id: number,
  reason = '',
): Promise<{ id: number; status: string }> {
  return http.post<{ id: number; status: string }>(
    `/api/v1/questions/public/${id}/archive/`,
    { reason },
  )
}

export interface DownloadResult {
  question_id: number
  source_question_id: number
  source_version: string
  status: string
  course_id: number
  task_id: number | null
  /** 实际建好的关联（教师手动选的节点都在这） */
  mapped_nodes: { code: string; node_id: number }[]
  /**
   * 原题挂了哪些考点（编码）。
   *
   * ★ 只是「提示」，**不再参与任何自动匹配**（D6）：一人一棵树之后，
   *   同一个 code 在每个教师的树里各有一份，按 code 匹配会挂错或挂空。
   */
  source_node_codes: string[]
  /**
   * `true` = 这道题还没绑知识点，**不进组卷池**。
   *
   * ★★ 这个名字不能写错：原来前端读的是 `unmapped_node_codes`，
   *   后端早就删了这个键 —— 于是 `.length` 抛 TypeError、被 catch 捕获，
   *   界面提示「下载失败」，而题目其实已经建好了（V-176）。
   */
  needs_knowledge_binding: boolean
  /** 跟着题一起复制到本校的配图数（B4·方案三，含 F3 的选项图） */
  copied_figures: number
  /**
   * 拷贝失败的配图（存储里源对象不在了）。题照常下载，但**这几张图没有**。
   *
   * ★ 空数组 = 全都过来了。非空时必须显式告诉老师「自己补这几张」——
   *   静默跳过的话，他看到的是一道「题干写着『如图』但没有图」的题。
   */
  missing_figures: { image_id: number; attach_point: string; reason: string }[]
  /** 来源题当初提交时就没带图的数量（与 `missing_figures` 是两回事） */
  lost_figures: number
}

/**
 * 把公共题下载成本机构私有草稿。
 *
 * ★★ `courseId` 必填，而且必须是**本机构的课程**：
 *   公共题的 `course` 指向来源机构的课程，照抄会挂到别人的课程上
 *   （详见后端 `download_public` 的 docstring）。
 */
export async function downloadPublicQuestion(
  id: number,
  body: {
    courseId: number
    taskId?: number | null
    bankId?: number | null
    /** 教师在自己的树上选好的节点（D6 第 2 步）。不传 = 暂不绑定。 */
    nodeIds?: number[]
  },
): Promise<DownloadResult> {
  return http.post<DownloadResult>(
    `/api/v1/questions/public/${id}/download/`,
    {
      course_id: body.courseId,
      task_id: body.taskId ?? null,
      bank_id: body.bankId ?? null,
      node_ids: body.nodeIds ?? null,
    },
  )
}

/** 公共题挂了哪些考点（下载弹窗第二步用：教师按名字在自己树上找）。 */
export interface PublicQuestionNode {
  code: string
  name: string
  is_primary: boolean
  course_name: string
  chapter_name: string
  task_name: string
}

export async function getPublicQuestionKnowledge(
  id: number,
): Promise<{ source_nodes: PublicQuestionNode[]; note: string }> {
  return http.get<{ source_nodes: PublicQuestionNode[]; note: string }>(
    `/api/v1/questions/public/${id}/knowledge/`,
  )
}

/** 副本的来源与漂移状态。 */
export interface SourceStatus {
  is_copy: boolean
  source_question_id: number | null
  source_version: string
  source_status: string
  source_updated_at: string | null
  /** 来源题已更新（角标数据源）。**只提示，不自动同步。** */
  drifted: boolean
  source_available: boolean
}

export async function getSourceStatus(id: number): Promise<SourceStatus> {
  return http.get<SourceStatus>(`/api/v1/questions/${id}/source-status/`)
}

/**
 * 题库统计。
 * ★★ 这里的字段名是**照后端 `QuestionStatsView` 实测**写的。
 *   我第一版按印象写成 `total` / `by_difficulty_band`，
 *   而后端给的是 `usable_total` / `by_band` ——
 *   类型对不上时 TS 不会报错（因为 `[k: string]: unknown` 兜住了），
 *   界面只会安静地显示 `undefined`。
 */
export interface QuestionStats {
  /** 可组卷题数（不是题库总数 —— DRAFT 与未确认配图的题不算） */
  usable_total: number
  by_band?: Record<string, number>
  by_type?: Record<string, number>
  /**
   * 难度分层健康度 —— 「决策 7」的机械判据。
   *
   * ★★ 为什么需要它：题库全是默认难度 3.00、`difficulty_manual`
   *   全空时，个性化练习按掌握度推导出的 [1.0, 2.0] 区间取题
   *   **一道也拿不到**，而报错只给 `PRACTICE.BANK_INSUFFICIENT` ——
   *   **从报错看不出根因是数据而不是算法**。
   *
   *   `needs_annotation=true` 即「已处于挡住个性化练习的状态」。
   */
  difficulty?: {
    total: number
    /** 有 `difficulty_manual` 的题数（真人工标注） */
    manually_rated: number
    /** ★ 未人工标注的题数 —— 界面直说「还有 N 道是默认值」 */
    unrated: number
    /** 未标注占比（0–1） */
    unrated_ratio: number
    by_band: Record<string, number>
    /** ★ 档位种类数；`<= 1` 就是没分层 */
    band_count: number
    /** 出现最多的 `difficulty_effective` 值 */
    effective_mode: string
    /**
     * ★★ 是否**仍**处于「挡住个性化练习」的状态。
     *
     *   判据是**未标注占比 > 0.9**，不是「有没有标过」。
     *   只标 1 道题会让档位数变成 2、`manually_rated` 不再为 0 ——
     *   按「有没有标过」判，告警会立刻消失，
     *   而剩下 1900+ 道仍是默认值，练习照样取不到题。
     */
    needs_annotation: boolean
  }
  [k: string]: unknown
}

export async function getQuestionStats(): Promise<QuestionStats> {
  return http.get<QuestionStats>('/api/v1/questions/stats/')
}

// ══════════════════════════════════════════════════
//  展示辅助
// ══════════════════════════════════════════════════

/** 8 种题型（设计文档 2.3）。 */
export const QUESTION_TYPE_OPTIONS: Array<{ value: string; label: string }> = [
  { value: 'SINGLE_CHOICE', label: '单项选择' },
  { value: 'MULTIPLE_CHOICE', label: '多项选择' },
  { value: 'TRUE_FALSE', label: '判断题' },
  { value: 'FILL_BLANK', label: '填空题' },
  { value: 'SHORT_ANSWER', label: '简答题' },
  // ★ 分析题（2026-11-07 补）：后端 `QuestionType.ANALYSIS` 一直都在，
  //   但下拉里没有它 —— 于是「新建分析题」这条路在界面上**根本走不到**，
  //   线上新增的分析题只能来自导入。漏一个枚举值不会报错，只会让功能消失。
  { value: 'ANALYSIS', label: '分析题' },
  { value: 'CALCULATION', label: '计算题' },
  { value: 'DRAWING', label: '作图题' },
  { value: 'ESSAY', label: '论述题' },
]

/**
 * 难度是否只能是整数。
 *
 * ★★ 实测：`difficulty_manual` 是 **`IntegerField`**
 *   （`MinValueValidator(1)` / `MaxValueValidator(5)`），
 *   **不是** decimal。传 1.5 会被静默取整成 2。
 *
 *   ★ 这与文档里「难度 1–5，允许 0.5 步长」**不一致** ——
 *     `difficulty_effective` / `difficulty_ai` / `difficulty_stat`
 *     都是 `DecimalField(decimal_places=2)`，只有人工标注那个是整数。
 *     已记入开发进度记录（待裁决）。
 *
 *   所以界面上人工难度**只能给整数 1–5**，不给 0.5 步长 ——
 *   给了也会被静默取整，那比不让填更糟。
 */
export const MANUAL_DIFFICULTY_INTEGER_ONLY = true

/** 把难度说明书里的档位映射到整数（供选择器用）。 */
export const DIFFICULTY_CHOICES: Array<{ value: number; label: string }> = [
  { value: 1, label: '1 · 很易' },
  { value: 2, label: '2 · 较易' },
  { value: 3, label: '3 · 中等' },
  { value: 4, label: '4 · 较难' },
  { value: 5, label: '5 · 很难' },
]

/** 难度档位（后端 `difficulty_band`）→ 中文。 */
export const DIFFICULTY_BAND_LABEL: Record<string, string> = {
  EASY: '易',
  MEDIUM: '中',
  HARD: '难',
}

/**
 * 认知层级（后端 `cognitive_level`）→ 中文。
 *
 * ★ 与难度档**不是一回事**，界面上不要并成一个字段：
 *   难度是「这对学生有多难」，认知层级是「这题在考什么思维动作」。
 *   一道识记题可以很难（生僻术语默写），一道应用题可以很容易（套公式）。
 */
export const COGNITIVE_LEVEL_LABEL: Record<string, string> = {
  REMEMBER: '识记',
  UNDERSTAND: '理解',
  APPLY: '应用',
  ANALYZE: '分析',
}

/** 认知层级下拉项。`''` = 未标注（对应后端 NULL）。 */
export const COGNITIVE_LEVEL_OPTIONS: Array<{ value: string; label: string }> = [
  { value: '', label: '未标注' },
  { value: 'REMEMBER', label: '识记' },
  { value: 'UNDERSTAND', label: '理解' },
  { value: 'APPLY', label: '应用' },
  { value: 'ANALYZE', label: '分析' },
]

/**
 * 「未标注」的筛选哨兵，与后端 `COGNITIVE_LEVEL_UNSET` 同值。
 *
 * ★ 为什么筛选不能复用上一份选项：那一份里 `''` 已经表示「未标注」，
 *   而筛选还需要一个「不限」（不筛）。两个语义挤在同一个空串上，
 *   老师选「未标注」就会看到全部题 —— 这类混淆在界面上看不出来，
 *   只会让人觉得「筛了没用」。
 */
export const COGNITIVE_LEVEL_UNSET = '__UNSET__'

/** 认知层级筛选项。`''` = 不限，`__UNSET__` = 只看没标注的。 */
export const COGNITIVE_LEVEL_FILTER_OPTIONS: Array<{
  value: string
  label: string
}> = [
  { value: '', label: '不限认知' },
  { value: COGNITIVE_LEVEL_UNSET, label: '未标注' },
  { value: 'REMEMBER', label: '识记' },
  { value: 'UNDERSTAND', label: '理解' },
  { value: 'APPLY', label: '应用' },
  { value: 'ANALYZE', label: '分析' },
]

export const QUESTION_STATUS_LABEL: Record<string, string> = {
  DRAFT: '草稿',
  PENDING_REVIEW: '待审',
  APPROVED: '已通过',
  REJECTED: '已驳回',
}

export const QUESTION_STATUS_TONE: Record<
  string,
  'info' | 'success' | 'warning' | 'danger'
> = {
  DRAFT: 'info',
  PENDING_REVIEW: 'warning',
  APPROVED: 'success',
  REJECTED: 'danger',
}

/**
 * `difficulty_source` 的中文名。
 *
 * ★★ 取值照**后端 `DifficultySource` 枚举**列，不凭印象造。
 *   我第一版写了 `AI` 与 `STAT`，但枚举里**没有 `AI`**，
 *   而是 `MANUAL_STAT_BLEND`（标定与统计混合）。
 *   写错的后果是界面显示原始英文枚举值。
 *
 * ★ `MANUAL` = 教师**标定**（首次填），`MANUAL_OVERRIDE` = 教师
 *   **覆盖**已有的统计值。两者都表示「人工填过」。
 *
 * ★★ 但**不能**把 `DEFAULT` 也显示成「人工标注」——
 *   那正是导入数据曾经的自相矛盾：1944 题标着 `MANUAL`，
 *   而实际 `difficulty_manual` 非空的只有 4 道
 *   （导入脚本没设该字段，取了模型默认值 `MANUAL`）。
 *   已修导入脚本 + 数据。
 */
export const DIFFICULTY_SOURCE_LABEL: Record<string, string> = {
  MANUAL: '人工标注',
  MANUAL_OVERRIDE: '人工覆盖',
  MANUAL_STAT_BLEND: '人工+统计',
  STAT: '统计推断',
  DEFAULT: '默认值（未标注）',
}

/** 该来源是否表示「人工填过难度」。 */
export function isManuallyRated(source: string): boolean {
  return source === 'MANUAL' || source === 'MANUAL_OVERRIDE'
}

/** 判断题标签固定 A=正确 / B=错误（环境决定）。 */
export const TRUE_FALSE_OPTIONS: OptionInput[] = [
  { label: 'A', content_text: '正确' },
  { label: 'B', content_text: '错误' },
]

/** 该题型是否需要选项。 */
export function needsOptions(type: string): boolean {
  return (
    type === 'SINGLE_CHOICE' ||
    type === 'MULTIPLE_CHOICE' ||
    type === 'TRUE_FALSE'
  )
}

/**
 * 各题型的 `answer` 结构（**实测契约，不是猜的**）。
 *
 * ★★ 这里有三个容易写错的地方，都是实测确认过的：
 *
 *     ★ 单选与多选**共用 `value` 键**（不是 `value` / `values` 两个键）：
 *         `{"value": "A"}`         单选
 *         `{"value": ["A", "C"]}`  多选
 *
 *     ★ 判断题的 `value` 是**布尔值**（不是 "A"/"B" 字符串）：
 *         `{"value": true}`  → 正确
 *         `{"value": false}` → 错误
 *       传 `"B"` 会被后端拒：「判断题答案是布尔值 true/false」。
 *
 *     ★ 填空题是 `blanks` 数组，每项要有**非空**的 `accepted`：
 *         `{"blanks": [{"index": 1, "accepted": ["定位"]}]}`
 *
 *   我第一版按 `values` 键 + A/B 字符串写，三类全错。
 */
export const TRUE_FALSE_LABEL: Record<'true' | 'false', string> = {
  true: '正确',
  false: '错误',
}

/** 判断题的 `answer.value`（布尔）→ 界面用的 `'A' | 'B'`。 */
export function tfValueToLabel(
  answer: Record<string, unknown> | null | undefined,
): '' | 'A' | 'B' {
  const v = (answer ?? {}).value
  if (v === true) return 'A'
  if (v === false) return 'B'
  return ''
}

/** 界面的 `'A' | 'B'` → 判断题的布尔值（★ A=正确=true）。 */
export function tfLabelToValue(label: '' | 'A' | 'B'): boolean | null {
  if (label === 'A') return true
  if (label === 'B') return false
  return null
}

/** 选择题的答案标签（单选 `{value:"A"}` / 多选 `{value:["A","C"]}`）。 */
export function choiceLabels(
  answer: Record<string, unknown> | null | undefined,
): string[] {
  const v = (answer ?? {}).value
  if (typeof v === 'string') return v ? [v.toUpperCase()] : []
  if (Array.isArray(v)) return v.map((x) => String(x).toUpperCase())
  return []
}

/** 选择题答案（单选用一个字母，多选用数组）。 */
export function choiceAnswer(
  labels: string[],
  multi: boolean,
): Record<string, unknown> {
  const sorted = [...labels].sort()
  return { value: multi ? sorted : (sorted[0] ?? '') }
}

/** 判断题是否可自动批改（后端 `AUTO_GRADABLE_TYPES`）。 */
export function isAutoGradable(type: string): boolean {
  return (
    type === 'SINGLE_CHOICE' ||
    type === 'MULTIPLE_CHOICE' ||
    type === 'TRUE_FALSE' ||
    type === 'FILL_BLANK'
  )
}

/**
 * 这道题能不能按「整题」（一题多问）录入。
 *
 * ★ 判据来自后端 `SUB_QUESTION_HOST_TYPES`，前端只做**展示开关**：
 *   真正拦得住的是 `_validate_sub_questions()` —— 前端自己判一遍不是为了
 *   替代它，而是为了「选了论述题却看到小问录入区」这种错不出现。
 */
export function canHostSubQuestions(type: string): boolean {
  return SUB_QUESTION_HOST_TYPES.includes(type)
}

/**
 * 数出填空题的空数。
 *
 * ★ 题库里的空位标记是 **8 个半角下划线**（实测确认）。
 *   数不出时返回 1 —— 宁可给一个输入框，也不要给 0 个
 *   （那会让学生无法作答）。
 */
export function countBlanks(stem: string): number {
  const s = stem || ''
  return Math.max(
    1,
    (s.match(/_{3,}/g) ?? []).length + (s.match(/＿{3,}/g) ?? []).length,
  )
}

// ══════════════════════════════════════════════════════════════
//  配图确认（A31–A34）
// ══════════════════════════════════════════════════════════════
//
// ★ 这一组以前**只读**：抽屉里能看见「2 张待确认」，但没有任何按钮能处理。
//   而配图未确认的题会被 `usable_for_paper()` 排除 —— 永久不可组卷，
//   界面上看是一道正常的题，就是怎么也抽不出来。

export type FigureConfirmAction =
  | 'CONFIRM'
  | 'REJECT'
  | 'REBIND'
  | 'RECROP'
  | 'MANUAL_CAPTURE'
  | 'REPLACE'

export interface FigureConfirmResult {
  id: number
  question_id: number
  review_status: string
  /** ★ 换过图之后必须换缩略图：不换会让老师以为「换了没生效」再换一次 */
  asset_id: number
  confirm_method: string
  action: FigureConfirmAction
}

export interface FigureConfirmOptions {
  /** `REPLACE` / `MANUAL_CAPTURE`：换上的资源 */
  assetId?: number
  /** `RECROP` / `MANUAL_CAPTURE`：相对比例 0–1 的裁切框 */
  crop?: number[]
  /** `REBIND`：改归属到哪道题 */
  questionId?: number
  reason?: string
}

/**
 * 一次配图动作（确认 / 驳回 / 重绑 / 重裁 / 换图）。
 *
 * ★ `MANUAL_CAPTURE` 与 `REPLACE` 都**同时完成确认**，不需要再调一次
 *   `CONFIRM` —— 多一步的结果是老师换完就关抽屉，图停在 PENDING。
 */
export async function confirmFigure(
  figureId: number,
  action: FigureConfirmAction,
  opts: FigureConfirmOptions = {},
): Promise<FigureConfirmResult> {
  return http.post<FigureConfirmResult>(
    `/api/v1/questions/figures/${figureId}/confirm/`,
    {
      action,
      asset_id: opts.assetId,
      crop: opts.crop,
      question_id: opts.questionId,
      reason: opts.reason ?? '',
    },
  )
}

export interface FigureAttachResult {
  id: number
  question_id: number
  asset_id: number
  attach_point: string
  review_status: string
}

/** 给**已有**的题补挂一张配图（新挂的是 PENDING，还要再确认）。 */
export async function attachFigure(
  questionId: number,
  payload: {
    assetId: number
    attachPoint?: string
    caption?: string
    figureCategory?: string
    originImageId?: number
  },
): Promise<FigureAttachResult> {
  return http.post<FigureAttachResult>(
    `/api/v1/questions/${questionId}/figures/`,
    {
      asset_id: payload.assetId,
      attach_point: payload.attachPoint ?? 'STEM',
      caption: payload.caption ?? '',
      figure_category: payload.figureCategory ?? '',
      origin_image_id: payload.originImageId,
    },
  )
}

/** 解挂一张配图（软删 + 释放引用计数）。 */
export async function detachFigure(
  figureId: number,
  reason = '',
): Promise<void> {
  await http.post<{ id: number; detached: boolean }>(
    `/api/v1/questions/figures/${figureId}/detach/`,
    { reason },
  )
}

export interface BatchConfirmResult {
  confirmed: number
  skipped: number
  skipped_ids: number[]
  /** ★ 每张平均停留 < 2s 时为 true —— 只在传了 `viewedSeconds` 时才判 */
  suspicious_speed: boolean
  viewed_seconds: number | null
  per_figure_seconds: number | null
  ids: number[]
}

/**
 * 批量确认（四类非法条件会被整批拒绝）。
 *
 * ★ `viewedSeconds` 传了才算「可疑速度」。**不要**在这里编一个默认值：
 *   编了就等于伪造证据 —— 后端会把它当真的停留时长写进
 *   `confirm_evidence`，而那正是事后判断「有没有人真看」的唯一依据。
 */
export async function batchConfirmFigures(
  figureIds: number[],
  viewedSeconds?: number,
  reason = '',
): Promise<BatchConfirmResult> {
  return http.post<BatchConfirmResult>(
    '/api/v1/questions/figures/batch-confirm/',
    {
      figure_ids: figureIds,
      viewed_seconds: viewedSeconds,
      reason,
    },
  )
}

// ══════════════════════════════════════════════════
//  极速快贴 · 题夹 · 共享专题包 · 批量整理 · Word 导出
// ══════════════════════════════════════════════════

export interface QuickPasteItem {
  index: number
  question_type: string
  stem_text: string
  options: OptionInput[]
  answer: Record<string, unknown>
  explanation: string
  difficulty?: number | null
  tags?: string[]
  warnings: string[]
  duplicate?: {
    id: number
    stem_preview: string
    similarity: number
  } | null
}

export interface QuickPastePreviewResult {
  items: QuickPasteItem[]
  total: number
}

export async function previewQuickPaste(
  rawText: string,
  courseId?: number | null,
): Promise<QuickPastePreviewResult> {
  return http.post<QuickPastePreviewResult>(
    '/api/v1/questions/quick-paste/preview/',
    {
      raw_text: rawText,
      course_id: courseId ?? undefined,
    },
  )
}

export interface QuickPasteCommitBody {
  course_id: number
  items: Array<{
    question_type: string
    stem_text: string
    options?: OptionInput[]
    answer: Record<string, unknown>
    explanation?: string
    difficulty?: number | null
    tags?: string[]
  }>
  auto_approve?: boolean
  collection_id?: number | null
  tags?: string[]
  difficulty?: number | null
}

export interface QuickPasteCommitResult {
  created_count: number
  question_ids: number[]
  failed: Array<{ index: number; error: string }>
}

export async function commitQuickPaste(
  body: QuickPasteCommitBody,
): Promise<QuickPasteCommitResult> {
  return http.post<QuickPasteCommitResult>(
    '/api/v1/questions/quick-paste/commit/',
    body,
  )
}

export interface BatchUpdateQuestionsBody {
  question_ids: number[]
  add_tags?: string[]
  remove_tags?: string[]
  difficulty?: number | null
  cognitive_level?: string | null
  is_starred?: boolean
}

export async function batchUpdateQuestions(
  body: BatchUpdateQuestionsBody,
): Promise<{ updated: number }> {
  return http.post<{ updated: number }>(
    '/api/v1/questions/batch-update/',
    body,
  )
}

export type DocxExportMode = 'student' | 'teacher' | 'answer_end'

export interface ExportQuestionsDocxBody {
  title?: string
  mode: DocxExportMode
  question_ids?: number[]
  collection_id?: number | null
}

/** 导出题目为 Word (.docx) 并触发浏览器下载。 */
export async function exportQuestionsDocx(
  body: ExportQuestionsDocxBody,
): Promise<void> {
  const blob = await fetchBlob('/api/v1/questions/export-docx/', {
    method: 'POST',
    body,
  })
  const safeTitle = (body.title || '知否精选习题').replace(/[\\/:*?"<>|]/g, '_')
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `${safeTitle}.docx`
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export interface MyTagStat {
  tag: string
  count: number
}

export async function listMyTags(): Promise<MyTagStat[]> {
  const res = await http.get<{ items: MyTagStat[] }>('/api/v1/questions/my-tags/')
  return res.items ?? []
}

export type CollectionVisibility = 'PRIVATE' | 'SCHOOL' | 'PUBLIC'

export interface QuestionCollection {
  id: number
  name: string
  description: string
  course_id: number | null
  course_name: string
  tags: string[]
  visibility: CollectionVisibility
  is_pinned: boolean
  owner_id: number
  owner_name: string
  question_count: number
  clone_count: number
  source_collection_id: number | null
  created_at: string
  updated_at: string
}

export async function listCollections(): Promise<QuestionCollection[]> {
  const res = await http.get<{ items: QuestionCollection[] }>(
    '/api/v1/questions/collections/',
  )
  return res.items ?? []
}

export async function createCollection(body: {
  name: string
  description?: string
  course_id?: number | null
  tags?: string[]
  visibility?: CollectionVisibility
  is_pinned?: boolean
  question_ids?: number[]
}): Promise<QuestionCollection> {
  return http.post<QuestionCollection>('/api/v1/questions/collections/', body)
}

export async function listSharedCollections(params: {
  scope?: 'all' | 'school' | 'public'
  courseId?: number | null
  keyword?: string
} = {}): Promise<QuestionCollection[]> {
  const res = await http.get<{ items: QuestionCollection[] }>(
    '/api/v1/questions/collections/shared/',
    {
      scope: params.scope ?? 'all',
      course_id: params.courseId ?? undefined,
      keyword: params.keyword || undefined,
    },
  )
  return res.items ?? []
}

export async function getCollectionDetail(
  id: number,
): Promise<{ collection: QuestionCollection; items: QuestionBrief[] }> {
  return http.get<{ collection: QuestionCollection; items: QuestionBrief[] }>(
    `/api/v1/questions/collections/${id}/`,
  )
}

export async function updateCollection(
  id: number,
  body: Partial<{
    name: string
    description: string
    course_id: number | null
    tags: string[]
    visibility: CollectionVisibility
    is_pinned: boolean
  }>,
): Promise<QuestionCollection> {
  return http.patch<QuestionCollection>(
    `/api/v1/questions/collections/${id}/`,
    body,
  )
}

export async function deleteCollection(id: number): Promise<{ deleted: boolean }> {
  return http.del<{ deleted: boolean }>(`/api/v1/questions/collections/${id}/`)
}

export async function mutateCollectionItems(
  id: number,
  action: 'add' | 'remove',
  questionIds: number[],
): Promise<{ count: number; item_count: number }> {
  return http.post<{ count: number; item_count: number }>(
    `/api/v1/questions/collections/${id}/items/`,
    { action, question_ids: questionIds },
  )
}

export async function cloneCollection(
  id: number,
  body: {
    new_name?: string
    course_id?: number | null
    question_ids?: number[]
  } = {},
): Promise<{
  collection: QuestionCollection
  cloned_count: number
  question_ids: number[]
}> {
  return http.post<{
    collection: QuestionCollection
    cloned_count: number
    question_ids: number[]
  }>(`/api/v1/questions/collections/${id}/clone/`, body)
}

// ══════════════════════════════════════════════════
//  QuestionStudio 智能拆图 / 精修 / 草稿 AI 能力
// ══════════════════════════════════════════════════

export interface SmartSplitPreviewResult {
  asset_id: number
  image_url: string
  width: number
  height: number
  detector: 'vlm' | 'fallback_grid' | string
  mode: string
  layout_hint: string
  labels_inside_boxes: boolean
  stem_box: number[] | null
  option_boxes: Record<string, number[]>
  preview_crops: Record<string, string>
  warnings: string[]
}

export interface SmartSplitApplyBody {
  source_asset_id: number
  stem_box?: number[] | null
  option_boxes: Record<string, number[]>
  strip_labels?: boolean
  question_id?: number | null
  source_image_id?: number | null
  clear_placeholder_options?: boolean
}

export interface SmartSplitApplyResult {
  stem_asset: { asset_id: number; url: string; width: number; height: number; filename: string } | null
  option_assets: Record<string, { asset_id: number; url: string; width: number; height: number; filename: string }>
  detached_image_id: number | null
  created_figures: Array<{ id: number; attach_point: string; asset_id: number; url: string }>
}

export async function previewSmartSplitFigure(body: {
  asset_id: number
  question_id?: number | null
  expected_options?: string[]
  strip_labels?: boolean
}): Promise<SmartSplitPreviewResult> {
  return http.post<SmartSplitPreviewResult>('/api/v1/questions/figures/smart-split/preview/', body)
}

export async function applySmartSplitFigure(
  body: SmartSplitApplyBody,
): Promise<SmartSplitApplyResult> {
  return http.post<SmartSplitApplyResult>('/api/v1/questions/figures/smart-split/apply/', body)
}

export async function sliceFigureByDividers(body: {
  asset_id: number
  layout: '1x4' | '2x2'
  x_splits: number[]
  y_split?: number | null
  strip_labels?: boolean
}): Promise<{ options: Record<string, { asset_id: number; url: string; width: number; height: number }> }> {
  return http.post('/api/v1/questions/figures/slice-dividers/', body)
}

export async function eraseFigure(body: {
  asset_id: number
  strokes?: Array<{ points: Array<[number, number]>; radius: number }>
  rects?: Array<[number, number, number, number]>
  auto_trim?: boolean
}): Promise<{ asset_id: number; url: string; width: number; height: number }> {
  return http.post('/api/v1/questions/figures/erase/', body)
}

export async function cropFigure(body: {
  asset_id: number
  box: number[]
  normalized?: boolean
}): Promise<{ asset_id: number; url: string; width: number; height: number }> {
  return http.post('/api/v1/questions/figures/crop/', body)
}

export interface DraftAISolveResult {
  answer: Record<string, unknown> | null
  answer_raw: string
  explanation: string
  review: {
    status: string
    multi_ai: boolean
    failed_count: number
    existing_answer: string
    models: Array<{
      slot: string
      model: string
      ok: boolean
      error: string
      answer: string
      explanation: string
      claimed_answer?: string
      self_inconsistent?: boolean
      confidence: number
    }>
  } | null
  warnings: string[]
  figures: Array<Record<string, unknown>>
  skipped: boolean
}

export async function aiSolveQuestionDraft(body: {
  question_id?: number | null
  type: string
  stem_text: string
  options?: Array<{ label: string; content_text: string; image_asset_id?: number | null }>
  figures?: Array<{ asset_id: number; attach_point: string; url?: string }>
  answer?: Record<string, unknown> | null
  answer_raw?: string
  explanation?: string
  sub_questions?: SubQuestionInput[]
  mode?: 'all' | 'fill_missing' | 'review_existing'
  override_multi?: boolean | null
  force_explanation?: boolean
}): Promise<DraftAISolveResult> {
  return http.post<DraftAISolveResult>('/api/v1/questions/ai-solve/', body)
}

export interface DraftAIOptimizeSegment {
  field: string
  status: string
  before: string
  after: string
  reason?: string
  skip_reason?: string
  warnings?: string[]
  source_ref?: Record<string, unknown>
}

export async function aiOptimizeQuestionDraft(body: {
  question_id?: number | null
  course_id?: number | null
  type: string
  stem_text: string
  options?: Array<{ label: string; content_text: string; image_asset_id?: number | null }>
  figures?: Array<{ asset_id: number; attach_point: string; url?: string }>
  answer?: Record<string, unknown> | null
  answer_raw?: string
  explanation?: string
  sub_questions?: SubQuestionInput[]
}): Promise<{ segments: Record<string, DraftAIOptimizeSegment> }> {
  return http.post('/api/v1/questions/ai-optimize/', body)
}

export interface DraftAIMetaResult {
  task_id: number | null
  node_ids: number[]
  difficulty: number
  cognitive_level: 'REMEMBER' | 'UNDERSTAND' | 'APPLY' | 'ANALYZE'
  reason: string
}

export async function aiSuggestQuestionMeta(body: {
  question_id?: number | null
  course_id: number
  type: string
  stem_text: string
  options?: Array<{ label: string; content_text: string; image_asset_id?: number | null }>
  explanation?: string
}): Promise<DraftAIMetaResult> {
  return http.post<DraftAIMetaResult>('/api/v1/questions/ai-suggest-meta/', body)
}
