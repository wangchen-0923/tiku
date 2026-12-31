/**
 * 知识体系 API（组卷时选知识点范围用）。
 *
 * ★ 课程树是**三层嵌套的普通 dict**，不是模型实例：
 *
 *     { course, parts: [ { part, part_seq, chapters: [
 *         { id, name, code, children: [       // children = 任务（TASK）
 *             { id, name, code, children: [   // children = 知识点（NODE）
 *                 { id, name, code, seq_in_task, exam_weight, ... } ] } ] } ] } ] }
 *
 *   ★ `level` 字段标明层级（CHAPTER / TASK / NODE）——不要靠嵌套深度猜，
 *     因为「篇」是属性而不是一层（见 README）。
 */

import { http } from './http'
import type { Paged } from './paper'

/** 课程状态：`ACTIVE` 启用 / `ARCHIVED` 归档（可逆下线，不是删除）。 */
export type CourseStatus = 'ACTIVE' | 'ARCHIVED'

export interface Course {
  id: number
  name: string
  code: string
  grade_band?: string
  level?: string
  total_hours?: number | null
  /** 展示排序（管理页可改） */
  sort_order?: number
  /** 建课程时**恒为** `ACTIVE`；只有 `PATCH` 能改成 `ARCHIVED` */
  status?: CourseStatus
  chapter_count?: number
  task_count?: number
  node_count?: number
  entry_count?: number

  // ── 归属与共享（2026-11-22 批次 B）──
  /** 创建人 id。★ 教师的课只归他自己，看别人的走资产管理页 */
  created_by?: number | null
  creator_name?: string
  /** `PERSONAL` 我的课 / `PUBLIC` 公共课程库（只读，可挂载） */
  kind?: 'PERSONAL' | 'PUBLIC'
  /** 提交共享的状态；`NONE` 表示从没提交过 */
  review_status?: 'NONE' | 'PENDING' | 'APPROVED' | 'REJECTED'
  /** 从公共库挂载而来时的源课程 id（判重与「检查更新」用） */
  source_id?: number | null
  source_name?: string
  review_note?: string
  /**
   * ★ 能不能改这门课（含增删章/任务/知识点）。
   *   **必须用后端给的这一位**，不要在前端按 `kind` 自己算：
   *   「我建的公共课」与「别人建的公共课」`kind` 一样、`can_edit` 不同。
   */
  can_edit?: boolean

  // ── 只有「公共课程库 / 待审核队列」两个接口会带的**树形计数** ──
  //   ★ 它们是 `_course_counts()` 现算的，字段名就是 `chapters/tasks/nodes`，
  //     **不是** `chapter_count`（那是另一个选择器的字段）。
  //     名字写错不会有任何报错：界面上就是「项目 0 · 任务 0 · 知识点 0」。
  chapters?: number
  tasks?: number
  nodes?: number
}

export interface TreeNode {
  id: number
  name: string
  code: string
  level: 'CHAPTER' | 'TASK' | 'NODE' | string
  seq?: number
  seq_in_task?: number
  part_seq?: number
  part_name?: string
  is_practical?: boolean
  exam_weight?: number
  question_count?: number
  entry_count?: number
  /** 当前用户给这颗知识点打的个性标签（批次 C） */
  tags?: KnowledgeTag[]
  children?: TreeNode[]
}

export interface ChapterNode extends TreeNode {
  children: TreeNode[]
}

export interface PartNode {
  part: string
  part_seq: number
  chapters: ChapterNode[]
}

export interface CourseTree {
  course: Course
  parts: PartNode[]
  chapter_count: number
  task_count: number
  node_count: number
}

export async function listCourses(params?: {
  /** ★ 只有平台管理员能传；不传就是看自己的（含管理员自己的视图） */
  owner_id?: number
  major_id?: number
}): Promise<Paged<Course>> {
  // ★ `http.get` 的第二个参数是**扁平的 query 表**，不是 axios 的
  //   `{ params: {...} }`。传成后者会被整个丢掉（`URLSearchParams`
  //   拿到一个对象值，拼出来的串是 `[object Object]`）——
  //   表现为「筛选条件永远不生效」，而且不报错。
  return http.get<Paged<Course>>('/api/v1/knowledge/courses/', {
    owner_id: params?.owner_id,
    major_id: params?.major_id,
  })
}

/** 公共课程库（`kind=PUBLIC` 且已审核通过）。 */
export async function listPublicCourses(): Promise<{
  count: number
  items: Course[]
}> {
  return http.get<{ count: number; items: Course[] }>(
    '/api/v1/knowledge/public-courses/')
}

/** 公共课程的树（挂载弹窗的勾选框数据源）。 */
export async function getPublicCourseTree(courseId: number): Promise<{
  course_id: number
  course_name: string
  course_code: string
  chapters: Array<{
    id: number
    name: string
    code: string
    seq: number
    level: string
    tasks: Array<{
      id: number
      name: string
      code: string
      seq: number
      level: string
      nodes: Array<{
        id: number
        name: string
        code: string
        level: string
        entry_count: number
      }>
    }>
  }>
}> {
  return http.get(`/api/v1/knowledge/public-courses/${courseId}/tree/`)
}

export interface MountBody {
  /** `NEW` = 新建一门课挂载；数字 = 挂到自己已有的课程 */
  target: 'NEW' | number
  new_course?: { name?: string; code?: string }
  /** 三样都不给 = 整门课。给了就按选择复制（层级闭包由后端补齐） */
  chapter_ids?: number[]
  task_ids?: number[]
  node_ids?: number[]
}

export interface MountResult {
  course_id: number
  course_name: string
  already_mounted: boolean
  chapters: number
  tasks: number
  nodes: number
  entries: number
  skipped_chapters: string[]
}

/** 把公共课程（可只选部分层级）复制到自己的课程下。 */
export async function mountPublicCourse(
  courseId: number, body: MountBody,
): Promise<MountResult> {
  return http.post<MountResult>(
    `/api/v1/knowledge/public-courses/${courseId}/mount/`, body)
}

/** 把自己的课程提交到公共库审核。 */
export async function submitCourseToPublic(courseId: number): Promise<{
  course_id: number
  review_status: string
}> {
  return http.post(`/api/v1/knowledge/courses/${courseId}/submit-to-public/`)
}

/** 待审核队列（平台管理员看本校，系统管理员看全部）。 */
export async function listPublicReviewQueue(): Promise<{
  count: number
  items: Course[]
}> {
  return http.get<{ count: number; items: Course[] }>(
    '/api/v1/knowledge/public-review/')
}

/** 审核：`approve=false` 时 `note` 是驳回理由（会显示给提交人）。 */
export async function reviewPublicCourse(
  courseId: number, body: { approve: boolean; note?: string },
): Promise<Record<string, unknown>> {
  return http.post(`/api/v1/knowledge/public-review/${courseId}/`, body)
}

export async function getCourseTree(courseId: number): Promise<CourseTree> {
  return http.get<CourseTree>(`/api/v1/knowledge/courses/${courseId}/tree/`)
}

/**
 * 把课程树摊平成知识点列表。
 *
 * ★ 组卷的 `knowledge_nodes` 只要**知识点（NODE）**的 id，
 *   不要章/任务的 id——传错了后端筛不出任何题，
 *   而表现为「候选池为空」而不是报错。
 */
export function flattenNodes(tree: CourseTree | null): Array<
  TreeNode & { taskName: string; chapterName: string }
> {
  if (!tree) return []
  const out: Array<TreeNode & { taskName: string; chapterName: string }> = []
  for (const part of tree.parts) {
    for (const chapter of part.chapters) {
      for (const task of chapter.children ?? []) {
        for (const node of task.children ?? []) {
          if (node.level !== 'NODE') continue
          out.push({
            ...node,
            taskName: task.name,
            chapterName: chapter.name,
          })
        }
      }
    }
  }
  return out
}

// ══════════════════════════════════════════════════
//  知识点（扁平列表 —— 带题数/知识库充分性）
// ══════════════════════════════════════════════════

/**
 * 知识点列表项（对齐后端 `/knowledge/courses/{id}/nodes/`）。
 *
 * ★★ 这个端点比 `tree/` 有用得多：它带三个**运营指标** ——
 *
 *     `question_count`  该知识点有多少道可用题
 *     `entry_count`     有多少条知识库条目
 *     `kb_sufficient`   知识库是否够 AI 生成（`KB_MIN_ENTRIES` 门禁）
 *
 *   `tree/` 只有结构。所以「知识体系」页左树用 `tree/`、
 *   右侧指标用这个端点，**两者按 id 对齐**。
 */
export interface KnowledgeNodeRow {
  id: number
  name: string
  code: string
  task_id: number
  task_name: string
  chapter_seq: number
  chapter_name: string
  seq_in_task: number
  exam_weight: number
  /** ★ 该知识点的可用题数（0 表示讲练脱节） */
  question_count: number
  entry_count: number
  /** ★ 知识库是否达到 AI 生成的最低条数 */
  kb_sufficient: boolean
  /** 当前用户给这颗知识点打的个性标签（批次 C） */
  tags?: KnowledgeTag[]
}

export async function listCourseNodes(
  courseId: number,
): Promise<KnowledgeNodeRow[]> {
  const d = await http.get<{ items?: KnowledgeNodeRow[] }>(
    `/api/v1/knowledge/courses/${courseId}/nodes/`,
  )
  return d.items ?? []
}

/** 知识点详情（含前置链）。★ `exam_weight` 是字符串（Decimal）。 */
export interface KnowledgeNodeDetail {
  id: number
  name: string
  code: string
  path: string
  level: number
  seq_in_task: number
  sort_order: number
  course_id: number
  task_id: number
  task_name: string
  exam_weight: string
  is_template: boolean
  status: string
  entry_count: number
  kb_sufficient: boolean
  question_count: number
  /** 当前用户给这颗知识点打的个性标签（批次 C） */
  tags?: KnowledgeTag[]
  created_at: string
  updated_at: string
  prerequisites: Array<{
    id?: number
    node_id?: number
    name?: string
    code?: string
    [k: string]: unknown
  }>
}

export async function getNode(id: number): Promise<KnowledgeNodeDetail> {
  return http.get<KnowledgeNodeDetail>(`/api/v1/knowledge/nodes/${id}/`)
}

// ══════════════════════════════════════════════════
//  知识点个性标签（批次 C · 方案第 4 条）
// ══════════════════════════════════════════════════
//
//  ★★ 三条业务边界，界面上也要写出来，别让它变成「看起来全能」：
//
//    1. 标签是**我自己的**：别人打的标我看不见，我打的别人也看不见；
//    2. 只能挂**我有写权限的**知识点：公共课程库里的节点要先挂载出副本；
//    3. 公共题库的题挂在来源机构的树上，**我的标签对它无效** ——
//       所以「按标签出题」只覆盖「自己建的题 + 自己下载的题」。

/** 标签色板。★ 与后端 `tags.py` 的 `PRESET_COLORS` 必须一致。 */
export const TAG_COLORS = [
  '#C0392B', '#D68910', '#1E8449',
  '#1F618D', '#6C3483', '#117A65',
] as const

export interface KnowledgeTag {
  id: number
  name: string
  /** `#RRGGBB`；空串 = 用界面默认色 */
  color: string
  sort_order?: number
  /** 挂了多少个知识点（列表接口返回） */
  node_count?: number
  /** 标签来源：`PERSONAL` 手打 / `SYLLABUS_PUBLIC` 考纲预置 / `SYLLABUS_COPY` 考纲副本 */
  origin?: 'PERSONAL' | 'SYLLABUS_PUBLIC' | 'SYLLABUS_COPY'
  is_preset?: boolean
  copy_from_id?: number | null
}

/** 组卷下拉的三组标签（预置考纲 / 我的副本 / 个人标签）。 */
export interface SelectableTagGroups {
  presets: KnowledgeTag[]
  copies: KnowledgeTag[]
  personal: KnowledgeTag[]
}

/** 考纲（一个考纲 = 一个标签）。 */
export interface ExamSyllabus {
  id: number
  name: string
  code: string | null
  description: string
  kind: 'PUBLIC_PRESET' | 'PERSONAL_COPY'
  status: 'DRAFT' | 'PUBLISHED'
  color: string
  tag_id: number
  node_count: number
  source_id: number | null
  source_name: string | null
  /** 平台预置只读，只能复制后配置 */
  readonly: boolean
}

export interface SyllabusGroups {
  presets: ExamSyllabus[]
  copies: ExamSyllabus[]
}

export async function listTags(): Promise<KnowledgeTag[]> {
  const d = await http.get<{ items?: KnowledgeTag[] }>('/api/v1/knowledge/tags/')
  return d.items ?? []
}

export async function createTag(body: {
  name: string
  color?: string
}): Promise<KnowledgeTag> {
  return http.post<KnowledgeTag>('/api/v1/knowledge/tags/', body)
}

export async function updateTag(
  id: number,
  body: { name?: string; color?: string; sort_order?: number },
): Promise<KnowledgeTag> {
  return http.patch<KnowledgeTag>(`/api/v1/knowledge/tags/${id}/`, body)
}

export async function deleteTag(
  id: number,
): Promise<{ id: number; removed_links: number }> {
  return http.del<{ id: number; removed_links: number }>(
    `/api/v1/knowledge/tags/${id}/`,
  )
}

/** 某知识点上的标签（我自己的）。 */
export async function getNodeTags(nodeId: number): Promise<KnowledgeTag[]> {
  const d = await http.get<{ tags?: KnowledgeTag[] }>(
    `/api/v1/knowledge/nodes/${nodeId}/tags/`,
  )
  return d.tags ?? []
}

/** **覆盖式**设置：提交的数组就是最终结果（空数组 = 清空）。 */
export async function setNodeTags(
  nodeId: number,
  tagIds: number[],
): Promise<KnowledgeTag[]> {
  const d = await http.put<{ tags?: KnowledgeTag[] }>(
    `/api/v1/knowledge/nodes/${nodeId}/tags/`,
    { tag_ids: tagIds },
  )
  return d.tags ?? []
}

// ── 组卷下拉：三组标签 ──
export async function listSelectableTags(): Promise<SelectableTagGroups> {
  return http.get<SelectableTagGroups>('/api/v1/knowledge/tags/selectable/')
}

// ── 批量打标（增量，不覆盖未提及的标签）──
export interface BulkTagResult {
  affected: number
  added_links: number
  removed_links: number
  skipped_full: number[]
  skipped_no_permission: number[]
  skipped_missing: number[]
}

export async function bulkApplyTags(body: {
  node_ids: number[]
  add_tag_ids?: number[]
  remove_tag_ids?: number[]
  scope?: { chapter_id?: number; task_id?: number }
}): Promise<BulkTagResult> {
  return http.post<BulkTagResult>('/api/v1/knowledge/nodes/tags/bulk/', body)
}

// ── 考纲设置 ──
export async function listSyllabi(): Promise<SyllabusGroups> {
  return http.get<SyllabusGroups>('/api/v1/knowledge/syllabus/')
}

export async function copySyllabus(
  id: number,
  name?: string,
): Promise<{ id: number; tag_id: number; name: string; idempotent: boolean }> {
  return http.post(`/api/v1/knowledge/syllabus/${id}/copy/`, { name: name ?? '' })
}

export async function getSyllabusMembers(id: number): Promise<{
  id: number; name: string; tag_id: number
  readonly: boolean; node_ids: number[]
}> {
  return http.get(`/api/v1/knowledge/syllabus/${id}/`)
}

export async function saveSyllabusMembers(
  id: number,
  nodeIds: number[],
): Promise<{ id: number; saved: number; added: number; removed: number;
  skipped_no_permission: number[]; node_count: number }> {
  return http.put(`/api/v1/knowledge/syllabus/${id}/members/`, { node_ids: nodeIds })
}

export async function updateSyllabus(
  id: number,
  body: { name?: string; description?: string; color?: string; status?: string },
): Promise<{ id: number; name: string; status: string }> {
  return http.patch(`/api/v1/knowledge/syllabus/${id}/`, body)
}

export async function deleteSyllabus(
  id: number,
): Promise<{ id: number; removed_links: number }> {
  return http.del(`/api/v1/knowledge/syllabus/${id}/`)
}

// ── 章/任务改名（按 id，只动 name）──
export async function renameChapter(
  id: number, name: string,
): Promise<{ id: number; name: string }> {
  return http.patch(`/api/v1/knowledge/chapters/${id}/`, { name })
}

export async function renameTask(
  id: number, name: string, objectives?: string[],
): Promise<{ id: number; name: string }> {
  return http.patch(`/api/v1/knowledge/tasks/${id}/`, {
    name, ...(objectives ? { objectives } : {}),
  })
}

// ══════════════════════════════════════════════════
//  知识库条目
// ══════════════════════════════════════════════════

/** 条目归属人。`null` 表示**学校统一导入的公共条目**。 */
export interface EntryOwner {
  id: number
  name: string
}

/** 拦住改/删的知识点（Q7：该知识点下已有题）。 */
export interface EntryBlockingNode {
  node_id: number
  code: string
  name: string
  question_count: number
}

export interface KnowledgeEntry {
  id: number
  title: string
  content: string
  /** 8 种类型之一（见 `ENTRY_TYPE_LABEL`） */
  entry_type: string
  source_type: string
  source_ref: string
  course_id: number | null
  chapter_id: number | null
  node_ids: number[]
  status: string
  adopted_count: number
  /** 被 AI 生成引用的次数（后端 `cited_count`；老接口可能不返回） */
  cited_count?: number
  created_at: string
  updated_at: string
  /** 归属老师；`null` = 学校统一导入的公共条目 */
  owner: EntryOwner | null
  /**
   * 当前登录者能否改 / 删 / 归档这一条。
   *
   * ★★ 这个字段是**后端算好的结论**，前端不要自己再用
   *   `owner.id === me.id` 推一遍 —— 两边一旦算得不一样，
   *   就会出现「按钮是亮的、点下去 403」或反过来。
   *   判据在后端 `assert_entry_writable()` + Q7 闸门，
   *   与 `blocking_nodes` 同源。
   */
  editable: boolean
  /** 不能改的原因（有题的知识点）。空数组 = 没被 Q7 拦住 */
  blocking_nodes: EntryBlockingNode[]
  /** ★ 仅待匹配列表返回：该卡在所属课程里的候选知识点（确定性匹配）。 */
  suggestions?: Array<{
    node_id: number; name: string; code: string
    score: number; label: string; reason: string
  }>
  /** ★ 2026-12-01：`structure` 已删，正文只看 `content`（单段） */
  current_version_no?: number
  /** ★ P3 多块对照：知识卡绑定的原文块（含页码、正文、标记态） */
  block_refs?: Array<{
    id: number
    block_id: number
    document_id: number
    document_title: string
    seq: number
    weight: string
    info_points: Array<{ text: string; start: number; end: number }>
    page_no: number | null
    heading_path: string
    text: string
    start_offset: number | null
    end_offset: number | null
    revision: number
    lifecycle: 'ACTIVE' | 'FLAGGED' | 'DEPRECATED'
    error_msg?: string
    sha256: string
  }>
}

/** 写条目的白名单。
 *
 * ★ 与后端 `EntryUpdateSerializer` 逐字对应：**没有** `course_id` /
 *   `chapter_id`（章节归属由知识点反推），传了后端会 400 而不是忽略。
 */
export interface EntryWriteBody {
  title?: string
  content?: string
  entry_type?: string
  source_type?: string
  source_ref?: string
  /** 传了就**整体替换**关联；替换后为空会被后端拒绝 */
  node_ids?: number[]
  /** ★ P3 多块对照：整体替换绑定块；`[]` = 清空 */
  block_ids?: number[]
  /** 本次改了什么（必填，版本留痕） */
  change_note?: string
}

// ── 条目版本与引用追溯 ──
export interface EntryVersion {
  id: number
  version_no: number
  title: string
  /** 该版本的正文快照（不可变；`structure` 已删，版本内容只看这里） */
  content: string
  change_note: string
  created_at: string | null
  created_by: string | null
  ref_count: number
}

export interface EntryReference {
  id: number
  question_id: number
  question_title: string
  version_no: number
  /** ★ 2026-12-01：引用只锁版本，`section/section_index` 已从后端删除。 */
  source: string
}

export async function listEntryVersions(
  entryId: number,
): Promise<EntryVersion[]> {
  const d = await http.get<{ items?: EntryVersion[] }>(
    `/api/v1/knowledge/entries/${entryId}/versions/`,
  )
  return d.items ?? []
}

export async function listEntryReferences(
  entryId: number,
): Promise<EntryReference[]> {
  const d = await http.get<{ items?: EntryReference[] }>(
    `/api/v1/knowledge/entries/${entryId}/references/`,
  )
  return d.items ?? []
}

export async function listEntries(q: {
  nodeId?: number
  chapterId?: number
  pageSize?: number
} = {}): Promise<KnowledgeEntry[]> {
  const d = await http.get<{ items?: KnowledgeEntry[] }>(
    '/api/v1/knowledge/entries/',
    {
      node_id: q.nodeId,
      chapter_id: q.chapterId,
      page_size: q.pageSize ?? 100,
    },
  )
  return d.items ?? []
}

export async function getEntry(id: number): Promise<KnowledgeEntry> {
  return http.get<KnowledgeEntry>(`/api/v1/knowledge/entries/${id}/`)
}

export async function createEntry(
  // ★ 单段正文：`content` 必填，后端 `create_entry` 直接生成 v1 快照。
  body: EntryWriteBody & { title: string; node_ids: number[]; content: string },
): Promise<KnowledgeEntry> {
  return http.post<KnowledgeEntry>('/api/v1/knowledge/entries/', body)
}

export async function updateEntry(
  id: number,
  body: EntryWriteBody,
): Promise<KnowledgeEntry> {
  return http.patch<KnowledgeEntry>(`/api/v1/knowledge/entries/${id}/`, body)
}

/** 删除 = **软删 + 审计**（与「归档」不同，见 `archiveEntry`）。 */
export async function deleteEntry(
  id: number,
  reason = '',
): Promise<KnowledgeEntry & { deleted_at: string | null }> {
  return http.del<KnowledgeEntry & { deleted_at: string | null }>(
    `/api/v1/knowledge/entries/${id}/`, undefined, { reason },
  )
}

/** 归档 = 只改 `status`，**可逆、不写审计**。 */
export async function archiveEntry(id: number): Promise<KnowledgeEntry> {
  return http.post<KnowledgeEntry>(
    `/api/v1/knowledge/entries/${id}/archive/`,
  )
}

// ══════════════════════════════════════════════════
//  健康度与缺口
// ══════════════════════════════════════════════════

export interface KbHealth {
  course_id: number | null
  total_nodes: number
  covered_nodes: number
  total_entries: number
  adopted_entries: number
  /** 0–1 小数：有知识库条目的知识点占比 */
  coverage: number
  /** 0–1 小数：条目被 AI 采纳的比例 */
  utilisation: number
  /** ★ 是否达到「AI 可生成」的门槛 */
  sufficient_for_generation: boolean
}

export async function getKbHealth(courseId?: number): Promise<KbHealth> {
  return http.get<KbHealth>('/api/v1/knowledge/health/', {
    course_id: courseId,
  })
}

/** 缺知识库的知识点（AI 生成会被 L1 闸门拦下）。 */
export async function listNodesLackingKb(
  courseId: number,
): Promise<Array<{ id: number; name: string; code: string
                  entry_count: number; question_count: number }>> {
  const d = await http.get<{
    items?: Array<{ id: number; name: string; code: string
                    entry_count: number; question_count: number }>
  }>('/api/v1/knowledge/nodes/lacking-kb/', { course_id: courseId })
  return d.items ?? []
}

// ══════════════════════════════════════════════════
//  ★ 知识点标注升级（21 文档任务五）
// ══════════════════════════════════════════════════
//
//  ★★ 覆盖率**只计 `CONFIRMED`**：AI 标的 `PENDING` 不算。
//     否则 AI 一跑覆盖率就「达标」，而没人看过那些标注 ——
//     「达标」变成了「跑过一次 AI」，报表就失去意义。

export interface KnowledgeAlias {
  id: number
  node_id: number
  node_name?: string
  alias: string
  /** 归一化后的形式（后端用它做唯一性判定） */
  alias_normalized?: string
  source?: string
  created_at?: string
}

export interface AliasResolveResult {
  matched: boolean
  node_id: number | null
  /** `alias` 命中别名 / `name` 命中节点名 / 空串表示没命中 */
  via: '' | 'alias' | 'name' | string
  /** ★ 命中多个节点时 `matched=false` + 候选，**系统不猜** */
  candidates: Array<{ node_id: number; name: string; via: string }>
}

export async function listAliases(
  nodeId?: number,
): Promise<KnowledgeAlias[]> {
  const d = await http.get<{ items?: KnowledgeAlias[] }>(
    '/api/v1/knowledge/aliases/',
    { node_id: nodeId },
  )
  return d.items ?? []
}

/** 新增别名。★ 已指向别的节点时 400（正确动作是先合并，不是再加一条）。 */
export async function addAlias(body: {
  node_id: number
  alias: string
}): Promise<{ id: number; node_id: number; alias: string }> {
  return http.post('/api/v1/knowledge/aliases/', body)
}

export async function resolveAlias(
  text: string,
  courseId?: number,
): Promise<AliasResolveResult> {
  return http.get<AliasResolveResult>('/api/v1/knowledge/aliases/resolve/', {
    text,
    course_id: courseId,
  })
}

/** 合并历史（可按节点过滤）。 */
export interface MergeLog {
  id: number
  source_id: number
  source_name: string
  target_id: number
  target_name: string
  counts: Record<string, number>
  reason: string
  operator_name?: string
  created_at: string
  rolled_back_at: string | null
  can_rollback: boolean
}

export async function listMerges(nodeId?: number): Promise<MergeLog[]> {
  const d = await http.get<{ items?: MergeLog[] }>(
    '/api/v1/knowledge/merges/',
    { node_id: nodeId },
  )
  return d.items ?? []
}

/** 把 `sourceId` 并进 `targetId`（写可回滚日志）。 */
export async function mergeNodes(body: {
  source_id: number
  target_id: number
  reason?: string
}): Promise<{ log_id: number; counts: Record<string, number> }> {
  return http.post(`/api/v1/knowledge/nodes/${body.target_id}/merge/`, body)
}

/** 按日志反向恢复。★ 已回滚过的会被拒（不能重复回滚）。 */
export async function rollbackMerge(
  logId: number,
): Promise<{ question_links_reverted: number
             question_links_restored: number
             edges_restored: number }> {
  return http.post(`/api/v1/knowledge/merges/${logId}/rollback/`)
}

/** 标注覆盖率报表（目标：覆盖率 ≥ 90%、主标签率 ≥ 85%）。 */
export interface CoverageNodeRow {
  node_id: number
  code: string
  name: string
  task_id: number | null
  task_name: string
  chapter_id: number | null
  chapter_name: string
  question_count: number
  /** 该节点题数 / 课程总题数 */
  share: number
}

export interface CoverageReport {
  course_id: number | null
  total_questions: number
  tagged_questions: number
  /** 0–1 小数（只有 CONFIRMED 计入） */
  coverage_ratio: number
  primary_tagged_questions: number
  primary_ratio: number
  /** 有标注但没有主标签：组卷时不知道该抽哪个考点 */
  conflict_questions: number
  conflict_ratio: number
  /** AI 标了但没人确认的题数 */
  pending_ai_questions: number
  target: { coverage: number; primary: number }
  meets_target: boolean
  nodes: CoverageNodeRow[]
  chapters: Array<{ chapter_name: string; node_count: number
                    covered_node_count: number; question_count: number }>
  untagged_node_count: number
}

export async function getCoverage(
  courseId?: number,
): Promise<CoverageReport> {
  return http.get<CoverageReport>('/api/v1/knowledge/coverage/', {
    course_id: courseId,
  })
}

/** 待人工确认的标注（★ 按 `confidence` 升序：最不可信的排在最前）。 */
export interface TagReviewRow {
  /** 标注关联行 id —— 确认/驳回都传它 */
  link_id: number
  question_id: number
  question_type: string
  stem_preview: string
  node_id: number
  node_name: string
  is_primary: boolean
  /** `AI` / `TEACHER` / `IMPORT` */
  source: string
  confidence: number | null
  review_state: 'PENDING' | 'CONFIRMED' | 'REJECTED'
}

export async function listTagReviewQueue(q: {
  state?: 'PENDING' | 'CONFIRMED' | 'REJECTED'
  courseId?: number
  limit?: number
} = {}): Promise<{ total: number; count: number; items: TagReviewRow[] }> {
  return http.get('/api/v1/knowledge/tag-review/', {
    state: q.state ?? 'PENDING',
    limit: q.limit ?? 100,
    course_id: q.courseId,
  })
}

export async function reviewTag(
  linkId: number,
  body: { state: 'CONFIRMED' | 'REJECTED'; reason?: string },
): Promise<{ link_id: number; review_state: string }> {
  return http.post(`/api/v1/knowledge/tag-review/${linkId}/`, body)
}

// ══════════════════════════════════════════════════
//  展示辅助
// ══════════════════════════════════════════════════

/** 知识条目的 8 种类型。★ 与后端 `KnowledgeEntryType` 一一对应，
 *  不保留前端旧枚举（PRINCIPLE/PROCEDURE/PARAMETER/FORMULA/SAFETY）：
 *  那些值后端不认，会在 parse 阶段回落 CONCEPT、commit 阶段直接 400。 */
export const ENTRY_TYPE_LABEL: Record<string, string> = {
  CONCEPT: '概念',
  THEOREM: '定理·公式',
  METHOD: '方法',
  EXAMPLE: '例题',
  COMMON_ERROR: '常见错误',
  SYLLABUS: '考纲要求',
  EXPERIMENT: '实验·实训',
  REFERENCE: '参考资料',
}

/** AI 生题 LIMITED 模式的依据白名单（后端 `core_covered_nodes()` 只认这两类）。 */
export const CORE_ENTRY_TYPES: readonly string[] = ['CONCEPT', 'THEOREM']

export function isCoreEntryType(entryType: string): boolean {
  return CORE_ENTRY_TYPES.includes(entryType)
}

/** 列表徽标只表达「能否作为 AI 生题依据」，不再把 8 类当内容类别标签展示。 */
export function entryTypeBadge(entryType: string): string {
  return isCoreEntryType(entryType) ? '核心依据' : '辅助材料'
}

export const ENTRY_SOURCE_LABEL: Record<string, string> = {
  TEACHER_INPUT: '教师录入',
  AI_GENERATED: 'AI 生成',
  IMPORTED: '外部导入',
  ADOPTED: '采纳',
}

/** 知识点是否「讲练脱节」：有知识库但没题。 */
export function isLectureWithoutPractice(n: KnowledgeNodeRow): boolean {
  return n.entry_count > 0 && n.question_count === 0
}

/** 知识点是否「有题但没知识库」（AI 生成会被闸门拦下）。 */
export function isPracticeWithoutLecture(n: KnowledgeNodeRow): boolean {
  return n.question_count > 0 && !n.kb_sufficient
}

// ══════════════════════════════════════════════════
//  ★ 课程与知识点的写操作（计划 U08 / U09，2026-10-21）
// ══════════════════════════════════════════════════
//
// ★★ 后端拒绝**未声明字段**（400），不是静默忽略。
//   所以这里的 payload 类型要严格：多传一个键就会被拒，
//   而那条报错会完整列出「可用字段」——这是刻意的。

/**
 * 一条「引用」。
 *
 * 删除课程/知识点被拒（409 `KNOWLEDGE.IN_USE`）时，后端列出的就是它：
 *
 *     { kind: 'question', label: '题目', count: 12,
 *       samples: ['联轴器的主要作用…'], hint: '先在题库里把这些题改挂…' }
 *
 * ★ `blocking === false` 的项（如前置关系）**不阻止删除**，
 *   只是告知「删的时候会顺带清掉」。
 */
export interface EntityReference {
  kind: string
  label: string
  count: number
  samples: string[]
  hint?: string
  blocking?: boolean
}

export interface CourseDetail extends Course {
  /** 下级引用清点。为空数组 = 可以改编码 / 可以删除 */
  references?: EntityReference[]
}

/**
 * 建课程的请求体。
 *
 * ★★ **没有 `status`，这不是遗漏。**
 *
 *   后端 `create_course()` 把新课程恒建为 `ACTIVE`
 *   （`payload["status"] = CourseStatus.ACTIVE` 写死在服务层），
 *   `CourseCreateSerializer` 的白名单里也就没有 `status`。
 *   所以建课程时带 `status` 会被判成「未声明字段」→ 400，
 *   而老师看到的是一句「不支持修改这些字段：status」——
 *   在「新建」这个动作上说「修改」，谁都读不懂。
 *
 *   要改状态：建完之后走 `PATCH`（`CourseUpdateBody.status`）。
 *
 * ★ 这个类型与 `CourseUpdateBody` **分开**是有意的：
 *   合成一个可选字段全开的口袋，编译器就不拦了，
 *   错误只能等到运行时 400 才暴露。
 */
export interface CourseCreateBody {
  name: string
  code: string
  major_id?: number | null
  grade_band?: string
  level?: string
  textbook?: Record<string, unknown>
  total_hours?: number | null
  style_config?: Record<string, unknown>
  sort_order?: number
}

/** 改课程的请求体（`partial` 语义，全部可选，含只有改才能动的 `status`）。 */
export interface CourseUpdateBody {
  name?: string
  code?: string
  major_id?: number | null
  grade_band?: string
  level?: string
  textbook?: Record<string, unknown>
  total_hours?: number | null
  style_config?: Record<string, unknown>
  sort_order?: number
  status?: CourseStatus
}

export async function getCourse(id: number): Promise<CourseDetail> {
  return http.get<CourseDetail>(`/api/v1/knowledge/courses/${id}/`)
}

export async function createCourse(body: CourseCreateBody): Promise<Course> {
  return http.post<Course>('/api/v1/knowledge/courses/', body)
}

export async function updateCourse(
  id: number,
  body: CourseUpdateBody,
): Promise<Course> {
  return http.patch<Course>(`/api/v1/knowledge/courses/${id}/`, body)
}

export async function deleteCourse(id: number): Promise<void> {
  await http.del(`/api/v1/knowledge/courses/${id}/`)
}

// ── 章 / 任务（只有「建」，改删还没做）──

export interface ChapterRow {
  id: number
  name: string
  code: string
  seq: number
  part_seq: number | null
  part_name: string
  task_count?: number
}

export async function listChapters(courseId: number): Promise<ChapterRow[]> {
  const d = await http.get<{ items?: ChapterRow[] } | ChapterRow[]>(
    '/api/v1/knowledge/chapters/',
    { course_id: courseId },
  )
  return Array.isArray(d) ? d : (d.items ?? [])
}

export async function createChapter(body: {
  course_id: number
  name: string
  seq: number
  part_seq?: number | null
  part_name?: string
}): Promise<ChapterRow> {
  return http.post<ChapterRow>('/api/v1/knowledge/chapters/', body)
}

export interface TaskRow {
  id: number
  name: string
  code: string
  seq: number
  chapter_id: number
  is_practical?: boolean
  node_count?: number
}

export async function createTask(body: {
  chapter_id: number
  name: string
  seq: number
  is_practical?: boolean
}): Promise<TaskRow> {
  return http.post<TaskRow>('/api/v1/knowledge/tasks/', body)
}

// ── 知识点 ──

export interface NodeWriteBody {
  name?: string
  code?: string
  seq_in_task?: number | null
  sort_order?: number
  exam_weight?: number
  status?: string
  /** ★ 就是「移动」：换任务 = 换章（甚至换课程），`code` 不重算 */
  task_id?: number
  deprecated?: boolean
}

export async function updateNode(
  id: number,
  body: NodeWriteBody,
): Promise<KnowledgeNodeDetail> {
  return http.patch<KnowledgeNodeDetail>(
    `/api/v1/knowledge/nodes/${id}/`, body)
}

/**
 * 新建知识点（既有端点 `POST /knowledge/nodes/`）。
 *
 * ★ `seq_in_task` 必填：它决定编码里的 `K` 序号。让后端自动分配，
 *   等于「插一个知识点把后面所有知识点的编码都改掉」。
 */
export async function createNode(body: {
  task_id: number
  name: string
  seq_in_task: number
  exam_weight?: number
}): Promise<KnowledgeNodeDetail & { auto_matched_entries?: number }> {
  // ★ 后端会在建点后顺手认领「标题/正文明显指向它」的待匹配知识卡，
  //   回传 `auto_matched_entries`，前端据此提示，别让老师以为多了几张卡是 bug。
  return http.post('/api/v1/knowledge/nodes/', body)
}

export async function deleteNode(id: number): Promise<void> {
  await http.del(`/api/v1/knowledge/nodes/${id}/`)
}

/** 知识点详情里的引用清点（`getNode` 返回值上多一个 `references`）。 */
export interface KnowledgeNodeDetailWithRefs extends KnowledgeNodeDetail {
  references?: EntityReference[]
}

export async function getNodeWithRefs(
  id: number,
): Promise<KnowledgeNodeDetailWithRefs> {
  return http.get<KnowledgeNodeDetailWithRefs>(
    `/api/v1/knowledge/nodes/${id}/`)
}

// ══════════════════════════════════════════════════════════════
//  独立知识库 · 资料域 API（P1 HTTP 闭环）
//  ★ 纯追加：不影响上面知识体系 API 的任何导出。
// ══════════════════════════════════════════════════════════════

/** 资料可见范围：ORG 机构可见 / PERSONAL 仅创建人可见。 */
export type KnowledgeVisibility = 'ORG' | 'PERSONAL'
/** 资料解析状态（R58：进行态与失败态分开）。 */
export type DocumentParseStatus =
  | 'PENDING' | 'EXTRACTING' | 'EXTRACTED' | 'PARSING' | 'PARSED'
  | 'EXTRACT_FAILED' | 'PARSE_FAILED' | 'RETRYING' | 'CANCELED'

export interface KnowledgeDocumentItem {
  id: number
  title: string
  /** ★ 2026-12-01 课程隔离：资料必须归属一门课程；null = 存量未归类。 */
  course_id: number | null
  /** 课程名（未归类时为空串，界面显示「未归类」）。 */
  course_name: string
  source_filename: string
  parse_status: DocumentParseStatus
  /** ★ 2026-12-05：切块前的 AI 原文整理状态。 */
  normalize_status?: 'PENDING' | 'RUNNING' | 'DONE' | 'FAILED' | 'SKIPPED'
  normalized_at?: string | null
  visibility: KnowledgeVisibility
  page_count: number
  char_count: number
  full_text_sha256: string
  current_revision: number
  commit_batch_count: number
  commit_entry_count: number
  block_count?: number
  node_count?: number
  /** 不显示裸 PARSED：由后端按 status + commit_entry_count 判定。 */
  is_complete: boolean
  created_by_id: number | null
  created_at: string | null
}

/** P4 · AI 拆解产出的候选知识卡（尚未入库）。 */
export interface KnowledgeCandidate {
  index: number
  /** 幂等键的一部分：同一 batch 内从 1 递增，commit 原样回传。 */
  candidate_seq: number
  /** 来源原文块 seq（与 KnowledgeSourceBlock.seq 同源）。 */
  section_no: number | null
  heading_path: string
  title: string
  content: string
  entry_type: string
  source_ref: string
  suggested_node_ids: number[]
  /** 知识点来源：MODEL=模型选的 / HEADING=按标题兜底补的 / NONE=没有。 */
  node_match_source?: 'MODEL' | 'HEADING' | 'COURSE' | 'NONE'
  confidence?: number
  warnings?: string[]
  /** ★ 2026-12-01：模型对原文的补全/改正，逐条说明依据（没有校准就是空）。 */
  calibration_notes?: string[]
  /** 未挂点的候选：课程内确定性匹配出的候选点（老师手动挂点时直接可选）。 */
  match_candidates?: Array<{
    node_id: number; name: string; code: string
    score: number; label: string; reason: string
  }>
  /** commit 后回写的实际绑定块 id（parse 阶段没有）。 */
  block_ids?: number[]
}

/** 资料体检的一条结论（AI 拆解时顺带产出）。 */
export interface KnowledgeAuditItem {
  section_no: number
  heading_path?: string
  kind: 'ERROR' | 'MISSING' | 'INCONSISTENT' | 'OUTDATED'
  severity: 'HIGH' | 'MEDIUM' | 'LOW'
  quote: string
  issue: string
  suggestion: string
}

export interface KnowledgeParseResult {
  document_id: number
  batch_ref: string
  parse_status: DocumentParseStatus
  task: string
  filename: string
  text_chars: number
  blocks_total: number
  blocks_called: number
  /** 自动分批数（每批 ≤ 40 块；44 块 = 2 批）。 */
  batch_count: number
  candidates: KnowledgeCandidate[]
  /** ★ 2026-12-01 资料体检：原文的错误/缺失/矛盾（只读，不改原文）。 */
  material_audit?: KnowledgeAuditItem[]
  audit_counts?: Record<'HIGH' | 'MEDIUM' | 'LOW', number>
  /** 拆解时资料还没挂知识点：候选由课程内匹配兜底。 */
  no_node_hints?: boolean
  candidates_matched_by_course?: number
  dropped: Array<{ section_no: number; reason: string; title: string }>
  errors: Array<{
    section_no: number; code: string; detail: string; call_log_id: number
  }>
  ai: {
    calls: Array<Record<string, unknown>>
    status_counts: Record<string, number>
    cost_yuan_total: number
    all_ok: boolean
  }
  node_hints: {
    used: Array<{ node_id: number; node_name?: string }>
    dropped: Array<Record<string, unknown>>
    requested: number
    over_cap: boolean
  }
  warnings: string[]
  /** 知识点匹配的可观测口径（候选池 / 命中块数 / 补挂条数）。 */
  node_match?: {
    pool_nodes: number
    pool_courses: number[]
    pool_truncated: boolean
    blocks_with_heading_match: number
    candidates_filled_by_heading: number
  }
  persisted: false
}

export interface KnowledgeCommitResult {
  document_id: number
  batch_ref: string
  requested: number
  created: number
  skipped: number
  failed: number
  created_items: Array<KnowledgeCandidate & { entry_id: number }>
  skipped_items: Array<Record<string, unknown>>
  failed_items: Array<Record<string, unknown>>
  created_entry_ids: number[]
  /** ★ 已入库但没有任何知识点（进入待匹配）。 */
  pending?: Array<KnowledgeCandidate & { entry_id: number; needs_match: boolean }>
  pending_count?: number
  parse_status: DocumentParseStatus
  commit_batch_count: number
  commit_entry_count: number
}

export interface KnowledgeBlockFlagItem {
  id: number
  reason: string
  flagged_at: string | null
  flagged_by_id: number | null
  resolved_by_revision: number | null
  /** 来自旧 revision 的等价块标记（P1-22）：文案须标注 revision。 */
  historical?: boolean
  from_revision?: number
  label?: string
}

export interface KnowledgeSourceBlockItem {
  id: number
  seq: number
  revision: number
  document_id?: number
  occurrence?: number
  page_no: number | null
  heading_path: string
  text: string
  char_count?: number
  sha256: string
  start_offset?: number | null
  end_offset?: number | null
  lifecycle: 'ACTIVE' | 'FLAGGED' | 'DEPRECATED'
  error_msg?: string
  prev_text?: string
  next_text?: string
  flags?: KnowledgeBlockFlagItem[]
  historical_flags?: KnowledgeBlockFlagItem[]
}

/** 题目「依据」区逐条证据（P3：`GET /questions/{id}/evidences/`）。 */
interface QuestionEvidenceBase {
  /** P1：新证据定位在原文 span，旧证据兼容 block；两者都无时 missing。 */
  locator_type: 'block' | 'span' | 'missing'
  evidence_id: number
  question_ref_id: number
  entry_id: number | null
  entry_title: string
  entry_version_no: number | null
  is_current: boolean
  node_id: number | null
  evidence_quote: string
  verify_state: 'QUOTE_FOUND' | 'QUOTE_NOT_FOUND' | 'UNVERIFIED'
  verified_at: string | null
  verify_method: string
  flags?: KnowledgeBlockFlagItem[]
  historical_flags?: KnowledgeBlockFlagItem[]
}
/** 旧块证据，字段与迁移前完全一致。 */
export interface QuestionEvidenceBlock extends QuestionEvidenceBase, KnowledgeSourceBlockItem {
  locator_type: 'block'
  /** 与 EvidenceService.trace 同口径的别名（block_dict 用 id/text）。 */
  block_id: number
  block_text: string
}
/** 新口径：原文区间证据，不再伪造 seq/块号。 */
export interface QuestionEvidenceSpan extends QuestionEvidenceBase {
  locator_type: 'span'
  span_id: number
  document_id: number
  document_title: string
  heading_path: string
  start: number
  end: number
  text: string
  char_count: number
  span_quote: string
  span_verify_state: string
}
export interface QuestionEvidenceMissing extends QuestionEvidenceBase {
  locator_type: 'missing'
  text: string
}
export type QuestionEvidenceItem =
  | QuestionEvidenceBlock
  | QuestionEvidenceSpan
  | QuestionEvidenceMissing

export interface QuestionEvidencesResult {
  question_id: number
  items: QuestionEvidenceItem[]
  total: number
  documents: Array<{
    id: number; title: string; visibility: KnowledgeVisibility
    current_revision: number
  }>
}

/** 资料列表（scope_assets：教师只看自己，管理员 ?owner_id= 看他人）。 */
export async function listKnowledgeDocuments(params?: {
  parse_status?: string
  owner_id?: number
  /** 按课程收窄（知识库按课程隔离）；与 `unassigned` 互斥。 */
  course_id?: number
  /** 只看存量未归类资料（`course_id` 为空）。 */
  unassigned?: 1
  page?: number
  page_size?: number
}): Promise<Paged<KnowledgeDocumentItem>> {
  return http.get<Paged<KnowledgeDocumentItem>>(
    '/api/v1/knowledge/documents/', params)
}

/** 上传资料：multipart，上传即抽取切块。 */
export async function uploadKnowledgeDocument(
  file: File, title: string, visibility: KnowledgeVisibility, courseId: number,
): Promise<KnowledgeDocumentItem & {
  warnings: string[]
  /** ★ 2026-12-05：上传后先 AI 整理，返回该字段供前端轮询详情。 */
  normalize_run_id?: number
  extract: {
    document_id: number
    block_count: number
    normalize_run_id?: number
    created_blocks?: number
    full_text_sha256?: string
    parse_status?: string
  }
}> {
  const fd = new FormData()
  fd.append('file', file)
  if (title) fd.append('title', title)
  fd.append('visibility', visibility)
  // ★ 课程必填（后端缺了直接 400）：不给「默认第一门课」的静默兜底
  fd.append('course_id', String(courseId))
  return http.upload('/api/v1/knowledge/documents/', fd)
}

/** 资料详情（含原文块、关联知识点）。 */
export async function getKnowledgeDocument(
  id: number,
): Promise<KnowledgeDocumentItem & { blocks: KnowledgeSourceBlockItem[]; nodes: Array<{ id: number; name: string; source: string }> }> {
  return http.get(`/api/v1/knowledge/documents/${id}/`)
}

/** 待匹配知识卡（没有任何知识点，先入库后挂点）。 */
export async function listUnmatchedEntries(params: {
  courseId?: number; pageSize?: number
} = {}): Promise<{ items: KnowledgeEntry[]; total: number }> {
  return http.get('/api/v1/knowledge/entries/', {
    unmatched: 1,
    course_id: params.courseId,
    page_size: params.pageSize ?? 50,
  })
}

/** 手动给待匹配卡挂知识点（不产版本）。 */
export async function matchEntry(
  entryId: number, nodeIds: number[],
): Promise<KnowledgeEntry> {
  return http.post<KnowledgeEntry>(
    `/api/v1/knowledge/entries/${entryId}/match/`, { node_ids: nodeIds })
}

/** 批量自动匹配待匹配卡；`dryRun` 只算不写。 */
export async function autoMatchEntries(params: {
  courseId?: number; dryRun?: boolean; entryIds?: number[]
} = {}): Promise<{
  checked: number
  matched: Array<{ entry_id: number; title: string; node_id: number; node_name: string; score: number }>
  matched_count: number
  skipped: Array<{ entry_id: number; title: string; reason: string; candidates: unknown[] }>
  skipped_count: number
  dry_run: boolean
}> {
  return http.post('/api/v1/knowledge/entries/auto-match/', {
    course_id: params.courseId,
    dry_run: Boolean(params.dryRun),
    entry_ids: params.entryIds,
  })
}

/** 改资料所属课程（存量未归类资料归位；已挂点必须都属于目标课程）。 */
export async function setDocumentCourse(
  id: number, courseId: number,
): Promise<KnowledgeDocumentItem> {
  return http.patch<KnowledgeDocumentItem>(
    `/api/v1/knowledge/documents/${id}/`, { course_id: courseId })
}

/** 软删资料（历史引用仍可追溯）。 */
export async function deleteKnowledgeDocument(id: number): Promise<void> {
  await http.del(`/api/v1/knowledge/documents/${id}/`)
}

/** 切换共享范围（同事务级联重算 DERIVED 知识卡）。 */
export async function setDocumentVisibility(
  id: number, visibility: KnowledgeVisibility,
): Promise<{ document_id: number; visibility: string; recomputed_entries: number; changed_entries: number }> {
  return http.put(`/api/v1/knowledge/documents/${id}/visibility/`, { visibility })
}

/** 维护资料↔知识点（覆盖式，空数组清空）。 */
export async function setDocumentNodes(
  id: number, nodeIds: number[],
): Promise<{ document_id: number; node_ids: number[]; created: number }> {
  return http.put(`/api/v1/knowledge/documents/${id}/nodes/`, { node_ids: nodeIds })
}

/** 证据追溯（题目读权限，软删资料仍可读）。 */
export async function traceEvidence(refId: number): Promise<{
  question_id: number; ref_id: number
  items: Array<{
    evidence_id: number; block_id: number; block_text: string
    evidence_quote: string; verify_state: string
    verified_at: string | null; verify_method: string
  }>
}> {
  return http.get(`/api/v1/knowledge/evidence/${refId}/trace/`)
}

/** 知识点下资料（按 visibility 过滤；该端点只返回 items/total，无分页游标）。 */
export async function listNodeDocuments(nodeId: number): Promise<{
  items: KnowledgeDocumentItem[]; total: number
}> {
  return http.get(`/api/v1/knowledge/nodes/${nodeId}/documents/`)
}

/** P3 · 整份重新切块（旧块转 DEPRECATED，保留历史引用可追溯）。 */
export async function reextractDocument(
  id: number, fullText: string,
): Promise<{
  document_id: number
  revision: number
  block_count: number
  created_blocks: number
  full_text_sha256: string
  parse_status: string
  rollback_hint: string
  previous_sha256: string | null
}> {
  return http.post(`/api/v1/knowledge/documents/${id}/reextract/`, { text: fullText })
}

/** P4 · AI 拆解资料全文 → 候选知识卡（不落库；node_hints 省略时用资料已挂知识点）。 */
export async function parseKnowledgeDocument(
  id: number, body?: { node_hints?: number[]; batch_ref?: string },
): Promise<KnowledgeParseResult> {
  return http.post<KnowledgeParseResult>(
    `/api/v1/knowledge/documents/${id}/parse/`, body || {})
}

/** P4.5 · 后台拆解任务进度。
 *  ★ 轮询期间 `candidates` 恒为 `null`（体积小）；终态成功才带整包结果。
 *  ★ `expired: true` = 候选缓存已过期（1 小时），需要重跑——不是「一条都没拆出」。 */
export interface KnowledgeParseJob {
  run_id: number | null
  status: '' | 'PENDING' | 'RUNNING' | 'SUCCESS' | 'PARTIAL' | 'FAILED' | 'CANCELLED'
  stage: string
  stage_label: string
  done: number
  total: number
  /** `total > 0` 才是真百分比；否则 null，前端不许自己补一个数。 */
  percent: number | null
  stale: boolean
  error: string
  result: Record<string, unknown>
  candidates: KnowledgeParseResult | null
  expired?: boolean
  started_at: string | null
  finished_at: string | null
}

/** P4.5 · 发起后台拆解，立即返回 run_id（不等 AI）。 */
export async function parseKnowledgeDocumentAsync(
  id: number, body?: { node_hints?: number[]; batch_ref?: string },
): Promise<{ run_id: number; status: string; blocks_total: number }> {
  return http.post<{ run_id: number; status: string; blocks_total: number }>(
    `/api/v1/knowledge/documents/${id}/parse-async/`, body || {})
}

/** P4.5 · 查后台拆解进度；成功时一并拿候选。 */
export async function getKnowledgeParseJob(
  id: number,
): Promise<KnowledgeParseJob> {
  return http.get<KnowledgeParseJob>(
    `/api/v1/knowledge/documents/${id}/parse-job/`)
}

/** P4 · 老师确认后的候选逐条入库；带 document_id 才会绑原文块。 */
export async function commitKnowledgeDocument(
  id: number, body: { candidates: KnowledgeCandidate[]; batch_ref?: string },
): Promise<KnowledgeCommitResult> {
  return http.post<KnowledgeCommitResult>(
    `/api/v1/knowledge/documents/${id}/commit/`, body)
}

/** P3 · 题目「依据」区逐条证据（含原文块定位、上下文、当前+历史标记）。 */
export async function listQuestionEvidences(
  questionId: number,
): Promise<QuestionEvidencesResult> {
  return http.get(`/api/v1/knowledge/questions/${questionId}/evidences/`)
}

/** P3 · 证据池诊断（按知识点取原文块）。 */
export async function collectEvidence(nodeIds: number[]): Promise<{
  items: Array<{
    block_id: number; text: string; page_no: number | null
    sha256: string; entry_id: number; weight: string
  }>
  total: number
}> {
  return http.get('/api/v1/knowledge/evidence/collect/', {
    node_ids: nodeIds.join(','),
  })
}

// ══════════════════════════════════════════════════════════════
//  文档质量体检（2026-12-20 P1 已从块切到段；历史函数名保留兼容）
// ══════════════════════════════════════════════════════════════

/** 段质量总览 + 缺陷清单；`segments/grade_dist` 是 P1 段口径。 */
export interface BlockQualityOverview {
  document_id: number
  revision: number
  segments: number
  grade_dist: Record<string, number>
  /** 有缺陷标记的段（含 TAIL 这种零宽信息标记） */
  defect_segments: number
  /** 真的降级了的段（B/C） */
  degraded_segments: number
  /** 只有 TAIL 标记的段：段尾是图注/表格/公式，教材常态，不影响判定 */
  info_segments: number
  items: Array<{
    segment_id: number
    ordinal: number
    heading_path: string
    grade: string
    defects: Array<{ code: string; start: number; end: number; text: string }>
  }>
}

export async function getBlockQuality(
  id: number,
): Promise<BlockQualityOverview> {
  return http.get<BlockQualityOverview>(
    `/api/v1/knowledge/documents/${id}/quality/`)
}

// ══════════════════════════════════════════════════════════════
//  方案 51：出处 / 重构候选 / 审核队列 / 题绑卡
// ══════════════════════════════════════════════════════════════

export interface EntrySourceSpan {
  id: number
  document_id: number
  document_title: string
  start: number
  end: number
  heading_path: string
  quote: string
  primary: boolean
  verify_state: 'EXACT' | 'ANCHORED' | 'UNRESOLVED'
  method: string
  verified_at: string | null
}

export interface EntryRewrite {
  id: number
  status: 'PENDING' | 'ACCEPTED' | 'REJECTED' | 'STALE'
  base_version_no: number
  title_before: string
  title_after: string
  content_before: string
  content_after: string
  entry_type_after: string
  spans: Array<Record<string, unknown>>
  warnings: string[]
  reason: string
  created_at: string | null
  decided_at: string | null
}

export interface ReviewItem {
  kind: 'NEW' | 'REWRITE' | 'STALE_CARD'
  id: number
  entry_id: number
  title: string
  base_version_no: number
  target_version_no: number
  warnings: string[]
  stale?: boolean
  nodes?: number[]
  spans?: number
  created_at: string | null
  question_id?: number
  ref_version_no?: number
  current_version_no?: number
  stale_code?: 'STALE_CARD' | null
}

export async function listEntrySpans(entryId: number): Promise<EntrySourceSpan[]> {
  return http.get<EntrySourceSpan[]>(`/api/v1/knowledge/entries/${entryId}/spans/`)
}

export async function setEntrySpans(
  entryId: number,
  spans: Array<{ document_id: number; start: number; end: number; heading_path?: string; quote: string; primary?: boolean }>,
): Promise<EntrySourceSpan[]> {
  return http.post<EntrySourceSpan[]>(`/api/v1/knowledge/entries/${entryId}/spans/`, { spans })
}

export async function listEntryRewrites(entryId: number): Promise<EntryRewrite[]> {
  return http.get<EntryRewrite[]>(`/api/v1/knowledge/entries/${entryId}/rewrites/`)
}

export async function triggerReforge(entryId: number, force = false): Promise<{ rewrite_id: number; reused?: boolean; warnings?: string[] }> {
  return http.post(`/api/v1/knowledge/entries/${entryId}/rewrites/`, { force })
}

export async function acceptRewrite(entryId: number, rewriteId: number): Promise<{ entry_id: number; version_no: number }> {
  return http.post(`/api/v1/knowledge/entries/${entryId}/rewrites/${rewriteId}/accept/`)
}

export async function rejectRewrite(entryId: number, rewriteId: number, reason: string): Promise<{ rewrite_id: number }> {
  return http.post(`/api/v1/knowledge/entries/${entryId}/rewrites/${rewriteId}/reject/`, { reason })
}

export async function publishEntry(entryId: number): Promise<{ entry_id: number; status: string }> {
  return http.post(`/api/v1/knowledge/entries/${entryId}/publish/`)
}

export async function listReviews(kind: 'all' | 'new' | 'rewrite' | 'stale' = 'all'): Promise<{
  items: ReviewItem[]
  counts: { all: number; new: number; rewrite: number; stale: number }
  total: number
}> {
  return http.get(`/api/v1/knowledge/reviews/`, { kind })
}

export async function batchAcceptReviews(payload: { rewrite_ids?: number[]; entry_ids?: number[] }): Promise<{
  accepted: Array<Record<string, unknown>>
  failed: Array<{ id: number; code: string; message: string }>
}> {
  return http.post(`/api/v1/knowledge/reviews/accept-batch/`, payload)
}

export interface CardScope {
  /** 显式绑定的卡 id */
  explicit: number[]
  /** 绑定的知识点覆盖的卡 id（含子树） */
  from_nodes: number[]
  /** 实际依据 = 显式 ∪ 绑点覆盖 */
  all: number[]
  node_ids: number[]
  cards: Array<{ id: number; title: string }>
}

export async function getQuestionCardScope(questionId: number): Promise<CardScope> {
  return http.get(`/api/v1/knowledge/questions/${questionId}/card-scope/`)
}

/** 跨任务/跨知识点搜可绑的 ACTIVE 卡（ORG 或本人 PERSONAL）。 */
export async function searchKnowledgeCards(q: string, limit = 20): Promise<{
  q: string; total: number
  items: Array<{
    id: number; title: string; entry_type: string; current_version_no: number
    course_id: number | null; course_name: string
  }>
}> {
  return http.get(`/api/v1/knowledge/entries/search/?q=${encodeURIComponent(q)}&limit=${limit}`)
}

/** 题目当前显式绑定的知识卡（`is_current=True`）。 */
export async function listQuestionEntryRefs(questionId: number): Promise<Array<{
  id: number
  entry_id: number
  title: string
  version_title: string
  version_no: number
  current_version_no: number
  is_stale: boolean
  stale_code: 'STALE_CARD' | null
  source: string
}>> {
  return http.get(`/api/v1/knowledge/questions/${questionId}/entry-refs/`)
}

export async function bindQuestionEntry(questionId: number, entryId: number): Promise<{ id: number }> {
  return http.post(`/api/v1/knowledge/questions/${questionId}/entry-refs/`, { entry_id: entryId })
}

export async function unbindQuestionEntry(questionId: number, refId: number): Promise<{ id: number }> {
  return http.del(`/api/v1/knowledge/questions/${questionId}/entry-refs/${refId}/`)
}

// ══════════════════════════════════════════════════════════════
//  方案 51 §7.3 资料页：知识点段（块退场后的唯一粒度）
// ══════════════════════════════════════════════════════════════

export type SegmentAction = 'PENDING' | 'NEW' | 'UPDATE' | 'SKIP'

export interface KnowledgeSegmentItem {
  id: number
  document_id: number
  revision: number
  ordinal: number
  heading_path: string
  text: string
  char_start: number
  char_end: number
  char_count: number
  status: 'PENDING' | 'PARSED' | 'FAILED'
  action: SegmentAction
  matched_entry_id: number | null
  matched_entry_title: string
  confidence: number
  node_ids: number[]
  candidate_count: number
  warnings: string[]
  parsed_at: string | null
  /** 动作已被执行（生成过卡 / 候选）的时间；为空表示还没执行 */
  applied_at: string | null
  applied_result: {
    kind?: 'created' | 'rewrite' | 'skipped'
    entry_id?: number | null
    rewrite_id?: number | null
    title?: string
    reason?: string
  }
}

export interface DocumentSegments {
  document_id: number
  revision: number
  total: number
  actions: Record<string, number>
  /** NEW/UPDATE 且尚未执行（applied_at 为空）的段数；已生成的不算 */
  pending_actionable: number
  candidates: number
  page: number
  page_size: number
  items: KnowledgeSegmentItem[]
}

/** 资料的知识点段（首次访问会自动切段）。 */
export async function listDocumentSegments(
  id: number, params?: { page?: number; page_size?: number },
): Promise<DocumentSegments> {
  return http.get<DocumentSegments>(
    `/api/v1/knowledge/documents/${id}/segments/`, params)
}

/** 就地改判一段：NEW 新建卡 / UPDATE 更新指定卡 / SKIP 跳过。 */
export async function setSegmentAction(
  segmentId: number,
  body: { action: SegmentAction; entry_id?: number },
): Promise<KnowledgeSegmentItem> {
  return http.patch<KnowledgeSegmentItem>(
    `/api/v1/knowledge/segments/${segmentId}/`, body)
}

export interface EntryMasteryTask {
  task_id: number
  task_name: string
  mastery_task: number | null
  evidence_weight: number
  students: number
  node_count: number
}

export interface EntryMastery {
  entry_id: number
  nodes: Array<{ node_id: number; name: string }>
  tasks: EntryMasteryTask[]
  question_accuracy: {
    explicit_questions: number
    answered: number
    correct_rate: number | null
  }
  basis: Record<string, string>
}

/** 卡的使用情况：任务级掌握度 + 引用本卡的题通过率（不产出卡级掌握度）。 */
export async function getEntryMastery(id: number): Promise<EntryMastery> {
  return http.get<EntryMastery>(`/api/v1/knowledge/entries/${id}/mastery/`)
}

// ══════════════════════════════════════════════════════════════
//  方案 51 §S4：按段落动作生成（NEW → 草稿卡 / UPDATE → 重构候选）
// ══════════════════════════════════════════════════════════════

export interface ApplyCreated {
  segment_id: number
  ordinal: number
  kind: 'created'
  entry_id: number
  title: string
  nodes: number[]
  spans: number
  warnings?: string[]
}

export interface ApplyRewrite {
  segment_id: number
  ordinal: number
  kind: 'rewrite'
  entry_id: number
  rewrite_id: number
  title: string
  content_chars?: number
  warnings?: string[]
}

export interface ApplySkipped {
  segment_id: number
  ordinal: number
  kind: 'skipped'
  reason: string
  entry_id?: number
}

export interface ApplyFailed {
  segment_id: number
  ordinal: number
  action: string
  reason: string
}

export interface ApplyResult {
  document_id: number
  requested: number
  created: ApplyCreated[]
  rewrites: ApplyRewrite[]
  skipped: ApplySkipped[]
  failed: ApplyFailed[]
  remaining: number
  done: number
}

/** 执行一批段落动作（≤limit 段）；`remaining` 为 0 表示全部处理完。 */
export async function applyDocumentSegments(
  id: number,
  body?: { segment_ids?: number[]; limit?: number },
): Promise<ApplyResult> {
  return http.post<ApplyResult>(`/api/v1/knowledge/documents/${id}/apply/`, body || {})
}

// ══════════════════════════════════════════════════════════════
//  课程知识图谱（KnowledgeEdge + KnowledgeMastery）
// ══════════════════════════════════════════════════════════════

export type MasteryLevel = 'MASTERED' | 'LEARNING' | 'WEAK' | 'UNTESTED'
export type GraphRelationType = 'PREREQUISITE' | 'RELATED'

export interface CourseGraphNode {
  id: number
  code: string
  name: string
  chapter_id: number | null
  chapter_name: string
  task_id: number | null
  task_name: string
  exam_weight: number
  entry_count: number
  question_count: number
  mastery: number | null
  confidence: number | null
  mastery_level: MasteryLevel
}

export interface CourseGraphEdge {
  id: number
  from_node_id: number
  to_node_id: number
  relation: GraphRelationType
  weight: number
}

export interface CourseGraphData {
  course: { id: number; code: string; name: string }
  chapters: Array<{ id: number; seq: number; name: string }>
  nodes: CourseGraphNode[]
  edges: CourseGraphEdge[]
  stats: {
    node_count: number
    edge_count: number
    lacking_kb_count: number
    lacking_question_count: number
    weak_count: number
  }
}

export interface GraphEdgeSuggestion {
  from_node_id: number
  from_name: string
  to_node_id: number
  to_name: string
  relation: GraphRelationType
  reason: string
}

export interface TraceWeakResult {
  target_node_id: number
  node_ids: number[]
  edge_ids: number[]
  nodes: Array<{
    id: number
    name: string
    is_target: boolean
    mastery: number | null
    confidence: number | null
    mastery_level: MasteryLevel
  }>
}

export async function getCourseGraph(
  courseId: number,
  params?: { classroom_id?: number; student_id?: number },
): Promise<CourseGraphData> {
  return http.get<CourseGraphData>(`/api/v1/knowledge/courses/${courseId}/graph/`, params)
}

export async function createKnowledgeEdge(body: {
  from_node_id: number
  to_node_id: number
  relation: GraphRelationType
  weight?: number
}): Promise<CourseGraphEdge> {
  return http.post<CourseGraphEdge>('/api/v1/knowledge/edges/', body)
}

export async function bulkCreateKnowledgeEdges(
  courseId: number,
  edges: Array<{
    from_node_id: number
    to_node_id: number
    relation: GraphRelationType
    weight?: number
  }>,
): Promise<{ created: number; created_ids: number[]; skipped: Array<{ reason: string }> }> {
  return http.post('/api/v1/knowledge/edges/bulk/', { course_id: courseId, edges })
}

export async function deleteKnowledgeEdge(edgeId: number): Promise<{ id: number }> {
  return http.del<{ id: number }>(`/api/v1/knowledge/edges/${edgeId}/`)
}

export async function traceWeakPrerequisites(
  nodeId: number,
  params?: { classroom_id?: number; student_id?: number; max_depth?: number },
): Promise<TraceWeakResult> {
  return http.get<TraceWeakResult>(`/api/v1/knowledge/nodes/${nodeId}/trace-weak/`, params)
}

export async function autoBuildCourseGraph(
  courseId: number,
  body?: { chapter_id?: number; apply?: boolean },
): Promise<{
  suggestions: GraphEdgeSuggestion[]
  dropped_cycles: Array<{ from_name: string; to_name: string }>
  applied: number
}> {
  return http.post(`/api/v1/knowledge/courses/${courseId}/graph/auto-build/`, body || {})
}

// ══════════════════════════════════════════════════════════════
//  分章 JSON 建课导入（Web 向导）· 后端单一事实源
//  `POST /api/v1/knowledge/courses/import-pack/{preview,commit}/`
// ══════════════════════════════════════════════════════════════

export interface PackImportCheckItem {
  code: string
  state: 'PASS' | 'WARN' | 'FAIL'
  detail: string
  /** 仅解析/结构类错误带文件定位（前端据此标红文件与行号） */
  file?: string
  line?: number
  col?: number
}

export interface PackImportChecks {
  items: PackImportCheckItem[]
  total: number
  pass: number
  warn: number
  fail: number
}

export interface PackImportCounts {
  parts: number
  chapters: number
  tasks: number
  knowledge_nodes: number
  knowledge_entries: number
  edges: number
}

export interface PackImportFile {
  name: string
  role: 'course' | 'chapter' | 'pack' | string
  ok: boolean
  error?: string | null
  line?: number | null
}

export interface PackImportOutlineNode {
  seq?: number
  code?: string
  name?: string
  entries?: number
}

export interface PackImportOutlineTask {
  seq?: number
  code?: string
  name?: string
  knowledge: PackImportOutlineNode[]
}

export interface PackImportOutlineChapter {
  seq?: number
  code?: string
  name?: string
  tasks: PackImportOutlineTask[]
}

export interface PackImportPreview {
  can_commit: boolean
  error: string | null
  course: {
    name: string
    code: string
    grade_band: string
    level: string
    textbook: Record<string, unknown>
    style_config: Record<string, unknown>
  } | null
  counts: PackImportCounts
  files: PackImportFile[]
  checks: PackImportChecks
  outline: PackImportOutlineChapter[]
  outline_total_chapters: number
  outline_truncated: boolean
}

export interface PackImportCommitResult {
  course_id: number
  course: { id: number; code: string; name: string; kind: 'PUBLIC' | 'PERSONAL'; major_id: number }
  counts: PackImportCounts
  checks: PackImportChecks
  stats: {
    course: number
    chapter: number
    task: number
    node: number
    entry: number
    version: number
    edge_ok: number
    edge_skipped: number
    created: Record<string, number>
    skipped: Record<string, number>
    warnings: string[]
    course_id: number
  }
  sync_edges: boolean
}

function packForm(files: File[]): FormData {
  const fd = new FormData()
  // ★ 多文件必须用重复的 `files` 键（后端 request.FILES.getlist("files")）
  for (const f of files) fd.append('files', f, f.name)
  return fd
}

/** 质检预览（不写库）：上传 course.json + 分章 JSON，或单个已合并知识体系包。 */
export async function previewPackImport(files: File[]): Promise<PackImportPreview> {
  return http.upload<PackImportPreview>(
    '/api/v1/knowledge/courses/import-pack/preview/',
    packForm(files),
  )
}

/** 确认入库：后端口径 26 项质检 0 FAIL 才放行，单事务幂等写入。 */
export async function commitPackImport(
  files: File[],
  params: { major_id: number; kind: 'PUBLIC' | 'PERSONAL'; sync_edges?: boolean },
): Promise<PackImportCommitResult> {
  const fd = packForm(files)
  fd.append('major_id', String(params.major_id))
  fd.append('kind', params.kind)
  fd.append('sync_edges', params.sync_edges === false ? 'false' : 'true')
  return http.upload<PackImportCommitResult>(
    '/api/v1/knowledge/courses/import-pack/commit/',
    fd,
  )
}

/** 取提示词模板与操作指南正文（服务端随代码部署，前端不另抄一份）。 */
export function getPackImportDocs(): Promise<{
  template: string
  guide: string
  template_filename: string
  guide_filename: string
}> {
  return http.get('/api/v1/knowledge/courses/import-pack/docs/')
}
