/**
 * 图库 API（P2）。
 *
 * ★ 两个族列表接口刻意分开，前端不要合成一个：
 *
 *     listFamilies()        管理用：含半成品，每条带 `completeness`
 *     listFamilyCandidates() 出 F3 题用：**只含够 1 正 3 错**的族
 *
 *   合成一个「传个参数就行」的接口，一定会有调用点忘传参数，然后老师在
 *   半成品族里选完 4 个槽位、提交时被拒——比一开始看不见糟得多。
 *
 * ★ 分页信封是 `{ items, total, next, previous }`，不是 DRF 默认的
 *   `{ results, count }`（后端 `ZfJSONRenderer` 改写过）。
 */

import { http } from './http'

export interface Paged<T> {
  items: T[]
  total: number
  next: string | null
  previous: string | null
}

export type FigureRole = 'CORRECT' | 'DISTRACTOR' | 'NEUTRAL'
export type ViewKind = 'FRONT' | 'TOP' | 'LEFT' | 'SECTION' | 'AXONO'
export type OptionalViewKind = ViewKind | ''
export type LifecycleStatus = 'DRAFT' | 'ACTIVE' | 'ARCHIVED'
export type DefectKind =
  | 'MISSING_LINE'
  | 'WRONG_LINETYPE'
  | 'ALIGNMENT'
  | 'SECTION_POS'
  | 'WRONG_VIEW'

/** 族「够不够出题」——**算出来的，不是存的字段**。 */
export interface Completeness {
  n_correct: number
  n_distractor: number
  n_total: number
  required: { correct: number; distractor: number }
  is_complete: boolean
  /** 可直接展示的缺口文案，如「还缺 2 张干扰画法」 */
  missing: string[]
}

export interface FigureAsset {
  id: number
  asset_id: number
  title: string
  figure_type: string
  figure_type_display: string
  view_kind: OptionalViewKind
  view_kind_display: string
  /** 这张图画的是什么形体；为空表示未标注（不做族一致性校验） */
  subject_shape: string
  complexity: number
  /**
   * 原图像素尺寸。
   *
   * ★ 后端从 `media.Asset` 读，**可能为 null**（早期上传的图没解析过）。
   *   前端用它先占好比例，避免一屏 30 张图先跳一下再归位；
   *   为 null 时退化成固定比例。
   */
  width: number | null
  height: number | null
  /** 原图字节数，用于提示「这张是原图，加载慢」 */
  byte_size: number | null
  /** 已被多少道题目引用 */
  question_count: number
  tags: string[]
  question_types: string[]
  family: number | null
  family_name: string
  family_role: FigureRole | ''
  defect_kind: DefectKind | ''
  source_type: string
  copyright_note: string
  usable_publicly: boolean
  status: LifecycleStatus
  course_id: number
  /** 上传人（`0`/`null` = 未标注归属的历史图） */
  created_by_id: number | null
  /**
   * 上传人显示名。空串表示「未标注归属」。
   * ★ 图库的读是机构内共享的，列表默认混排所有人 —— 卡片上不写是谁的，
   *   老师就没法判断「这张能不能改、找谁改」。
   */
  created_by_name: string
  created_at: string
  updated_at: string
  /**
   * 当前用户能否修改这张图（后端按 `created_by` 判定）。
   * ★ 为 false 时抽屉以只读打开 —— 不要用「先让改、失败再提示」的方式。
   */
  can_edit?: boolean
}

export interface FigureFamily {
  id: number
  name: string
  view_kind: ViewKind
  view_kind_display: string
  subject_shape: string
  knowledge_node_id: number | null
  status: LifecycleStatus
  note: string
  course_id: number
  created_by_id: number | null
  created_by_name: string
  can_edit?: boolean
  completeness: Completeness
  created_at: string
  updated_at: string
}

/** 出 F3 题时的可选族（已过滤成「够 1 正 3 错」）。 */
export interface FamilyCandidate {
  id: number
  name: string
  view_kind: ViewKind
  view_kind_display: string
  subject_shape: string
  n_correct: number
  n_distractor: number
}

export interface FigureAnnotation {
  id: number
  figure_id: number
  name: string
  /** 归一化 0~1 坐标，与图片尺寸解耦 */
  points: { label: string; x: number; y: number }[]
  leader_lines: unknown[]
  created_at: string
}

export interface OptionSlot {
  label: 'A' | 'B' | 'C' | 'D'
  figure_id: number
}

export interface FigureOptionSet {
  id: number
  family_id: number
  question_id: number | null
  slots: OptionSlot[]
  arrangement: 'FIXED' | 'SHUFFLE'
  created_at: string
}

/** 选项组翻成 `QuestionImage` 的创建参数（后端已保证挂载点是 OPTION_A~D）。 */
export interface QuestionImageRow {
  question_id: number
  attach_point: string
  asset_id: number
  seq_in_question: number
}

// ── 底图 ──────────────────────────────────────────────────────

export function listFigures(params: {
  q?: string
  tags?: string[]
  course_id?: number
  node_id?: number
  family_id?: number
  figure_type?: string
  view_kind?: string
  complexity_max?: number
  /**
   * 只看某位教师上传的图。
   * ★ `0` 是「未标注归属」（迁移前上传的历史图），与 `listFigureCreators()`
   *   里那一项的 `id` 同值 —— 不要把它当「没传」丢掉，否则那一批图没有任何入口。
   */
  owner_id?: number
  /** 传 1 连草稿/归档一起看 */
  all?: 1
  page?: number
  page_size?: number
} = {}) {
  return http.get<Paged<FigureAsset>>('/api/v1/figures/assets/', {
    ...params,
    tags: params.tags?.length ? params.tags.join(',') : undefined,
  })
}

/** 「按人筛选」下拉的一项。 */
export interface FigureCreator {
  /** `0` = 未标注归属（历史图） */
  id: number
  /** 显示名；`id=0` 时为空串 */
  name: string
  count: number
  is_me: boolean
}

/**
 * 谁上传了图（下拉选项）。
 *
 * ★ 计数与列表同源（后端同一个收窄），所以「张三 12 张」点进去就是 12 张。
 * ★ 只返回有图的人 —— 几十个 0 张的账号只会让下拉变长、选了没反应。
 */
export function listFigureCreators(params: {
  course_id?: number
  all?: 1
} = {}) {
  return http.get<{ items: FigureCreator[] }>('/api/v1/figures/creators/', params)
}

export function getFigure(id: number) {
  return http.get<FigureAsset>(`/api/v1/figures/assets/${id}/`)
}

export function createFigure(body: {
  asset_id: number
  course_id: number
  title: string
  figure_type?: string
  view_kind?: OptionalViewKind
  subject_shape?: string
  complexity?: number
  tags?: string[]
  question_types?: string[]
  source_type?: string
  copyright_note?: string
  usable_publicly?: boolean
  status?: LifecycleStatus
}) {
  return http.post<FigureAsset>('/api/v1/figures/assets/', body)
}

export function updateFigure(
  id: number,
  body: Partial<{
    title: string
    figure_type: string
    view_kind: OptionalViewKind
    complexity: number
    tags: string[]
    question_types: string[]
    source_type: string
    copyright_note: string
    usable_publicly: boolean
    status: LifecycleStatus
  }>,
) {
  return http.patch<FigureAsset>(`/api/v1/figures/assets/${id}/`, body)
}

/** 软删。★ 还在族里会被拒（后端返回 400 并说明先移出族）。 */
export function deleteFigure(id: number) {
  return http.del<{ id: number }>(`/api/v1/figures/assets/${id}/`)
}

export function attachFigureNode(id: number, nodeId: number) {
  return http.post<{ figure_id: number; node_id: number }>(
    `/api/v1/figures/assets/${id}/nodes/`,
    { node_id: nodeId },
  )
}

/** 这张图已挂在哪些知识点上。★ 不做成底图字段：列表里带会让每行多一次 join。 */
export interface FigureNodeLink {
  node_id: number
  name: string
  code: string
  /** Decimal 以字符串返回 */
  weight: string
  source: 'AI' | 'TEACHER'
}

export function listFigureNodes(id: number) {
  return http.get<FigureNodeLink[]>(`/api/v1/figures/assets/${id}/nodes/`)
}

/** 摘掉挂载。★ 幂等：本来没挂也返回成功（界面语义是「点一下它就不在列表里」）。 */
export function detachFigureNode(id: number, nodeId: number) {
  return http.del<{ figure_id: number; node_id: number }>(
    `/api/v1/figures/assets/${id}/nodes/`,
    { node_id: nodeId },
  )
}

// ── 标注 ──────────────────────────────────────────────────────

export function listAnnotations(figureId: number) {
  return http.get<FigureAnnotation[]>(`/api/v1/figures/assets/${figureId}/annotations/`)
}

/** 同名标注是**更新**（幂等键 `(figure, name)`），不会产生重复方案。 */
export function upsertAnnotation(
  figureId: number,
  body: {
    name: string
    points: { label: string; x: number; y: number }[]
    leader_lines?: unknown[]
  },
) {
  return http.post<FigureAnnotation>(
    `/api/v1/figures/assets/${figureId}/annotations/`,
    body,
  )
}

export function deleteAnnotation(figureId: number, annotationId: number) {
  return http.del<{ figure_id: number; annotation_id: number }>(
    `/api/v1/figures/assets/${figureId}/annotations/`,
    { annotation_id: annotationId },
  )
}

// ── 图族 ──────────────────────────────────────────────────────

/** 管理用列表：**含半成品**，每条带 `completeness`。 */
export function listFamilies(params: { course_id?: number; status?: LifecycleStatus } = {}) {
  return http.get<FigureFamily[]>('/api/v1/figures/families/', params)
}

/** 出 F3 题时的可选项：只含够 1 正 3 错的族。 */
export function listFamilyCandidates(params: { course_id?: number; node_id?: number } = {}) {
  return http.get<FamilyCandidate[]>('/api/v1/figures/families/', {
    usable: 1,
    ...params,
  })
}

/** 族成员（详情用）。与 `FigureAsset` 是两套字段：这里是「在族里的身份」，不重复底图元数据。 */
export interface FamilyMember {
  id: number
  title: string
  family_role: FigureRole | ''
  defect_kind: DefectKind | ''
  asset_id: number
  width: number | null
  height: number | null
}

/** 族详情：**含半成品**（与 `FamilyCandidate` 的「只列完整」是两回事）。 */
export interface FamilyDetail {
  id: number
  name: string
  view_kind: ViewKind
  subject_shape: string
  status: LifecycleStatus
  course_id: number
  note: string
  knowledge_node_id: number | null
  created_by_id: number | null
  created_by_name: string
  can_edit?: boolean
  members: FamilyMember[]
  completeness: Completeness
}

export function getFamily(id: number) {
  return http.get<FamilyDetail>(`/api/v1/figures/families/${id}/`)
}

export function createFamily(body: {
  course_id: number
  name: string
  view_kind: ViewKind
  subject_shape: string
  knowledge_node_id?: number
  status?: LifecycleStatus
  note?: string
}) {
  return http.post<FigureFamily>('/api/v1/figures/families/', body)
}

/** 改族。★ 不能改 `view_kind`（族内已有图，改了全部失配），后端会拒。 */
export function updateFamily(
  id: number,
  body: Partial<{
    name: string
    subject_shape: string
    note: string
    status: LifecycleStatus
    knowledge_node_id: number | null
  }>,
) {
  return http.patch<FigureFamily>(`/api/v1/figures/families/${id}/`, body)
}

/**
 * 删族（软删）。
 *
 * ★ 返回 `released_members`：被解绑的图**不会**跟着消失。界面要把这句话
 *   说出来，否则老师会以为「删族=删图」而不敢点。
 * ★ 已被出题用过的族会被拒（400），提示改用归档。
 */
export function deleteFamily(id: number) {
  return http.del<{ id: number; released_members: number }>(
    `/api/v1/figures/families/${id}/`,
  )
}

/** 加成员。★ 视图/形体与族不一致会被 400 拒（不是静默忽略）。 */
export function addFamilyMember(
  familyId: number,
  body: { asset_id: number; role: FigureRole; defect_kind?: DefectKind | '' },
) {
  return http.post<{ family_id: number; asset_id: number; completeness: Completeness }>(
    `/api/v1/figures/families/${familyId}/members/`,
    body,
  )
}

export function removeFamilyMember(familyId: number, assetId: number) {
  return http.del<{ family_id: number; completeness: Completeness }>(
    `/api/v1/figures/families/${familyId}/members/`,
    { asset_id: assetId },
  )
}

/**
 * 改族内成员的角色 / 错误类型。
 *
 * ★ 不要用「先移除再加回来」代替：
 *   移除会把 `family_role` 与 `defect_kind` 一起清空，中间那一刻族是
 *   **不完整**的，恰好有人在出题就会撞上 `FIGURE.FAMILY_INCOMPLETE`。
 */
export function updateFamilyMember(
  familyId: number,
  body: { asset_id: number; role?: FigureRole; defect_kind?: DefectKind | '' },
) {
  return http.patch<{
    family_id: number
    asset_id: number
    family_role: FigureRole | ''
    defect_kind: DefectKind | ''
    completeness: Completeness
  }>(`/api/v1/figures/families/${familyId}/members/`, body)
}

// ── 选项组（F3）────────────────────────────────────────────────

export interface PreviewSlot {
  label: 'A' | 'B' | 'C' | 'D'
  figure_id: number
  asset_id: number
  title: string
  is_correct: boolean
  width: number | null
  height: number | null
}

/** 只读抽取 4 个选项槽位（不写库，避免取消建题留下孤儿行）。 */
export function previewOptionSet(body: {
  family_id: number
  arrangement?: 'FIXED' | 'SHUFFLE'
  distractor_kinds?: DefectKind[]
}) {
  return http.post<{
    family_id: number
    family_name: string
    arrangement: 'FIXED' | 'SHUFFLE'
    slots: PreviewSlot[]
  }>('/api/v1/figures/option-sets/preview/', body)
}

/** 按族生成 A~D 四个槽位。★ 族不完整会返回 409，**不会**「有几张绑几张」。 */
export function buildOptionSet(body: {
  family_id: number
  question_id?: number
  arrangement?: 'FIXED' | 'SHUFFLE'
  distractor_kinds?: DefectKind[]
  slots?: OptionSlot[]
}) {
  return http.post<FigureOptionSet>('/api/v1/figures/option-sets/', body)
}

export function getOptionSetImages(optionSetId: number) {
  return http.get<{ option_set_id: number; rows: QuestionImageRow[] }>(
    `/api/v1/figures/option-sets/${optionSetId}/images/`,
  )
}

// ── 一键收录 & 智能推荐 ───────────────────────────────────────

export function collectFigure(body: {
  asset_id: number
  course_id: number
  title: string
  figure_type?: string
  view_kind?: OptionalViewKind
  subject_shape?: string
  node_ids?: number[]
  source_type?: string
}) {
  return http.post<{ figure: FigureAsset; already_existed: boolean }>(
    '/api/v1/figures/assets/collect/',
    body,
  )
}

export function getCollectedFigureMap(assetIds: number[]) {
  if (!assetIds.length) return Promise.resolve({ collected: {} as Record<string, number> })
  return http.get<{ collected: Record<string, number> }>(
    '/api/v1/figures/assets/collected-map/',
    { asset_ids: assetIds.join(',') },
  )
}

export interface RecommendedAsset {
  id: number
  asset_id: number
  title: string
  figure_type: string
  figure_type_display: string
  view_kind: OptionalViewKind
  view_kind_display: string
  subject_shape: string
  width: number | null
  height: number | null
  score: number
  match_reasons: string[]
}

export interface RecommendedFamily {
  id: number
  name: string
  view_kind: ViewKind
  view_kind_display: string
  subject_shape: string
  score: number
  match_reasons: string[]
  members: Array<{
    id: number
    asset_id: number
    title: string
    family_role: FigureRole | ''
    width: number | null
    height: number | null
  }>
}

export function recommendFigures(params: {
  question_id?: number
  course_id?: number
  node_id?: number
  kind?: string
  figure_type?: string
  view_kind?: string
  subject_shape?: string
  description?: string
}) {
  return http.get<{
    spec: Record<string, unknown> | null
    assets: RecommendedAsset[]
    families: RecommendedFamily[]
  }>('/api/v1/figures/recommend/', params)
}
