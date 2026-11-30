/**
 * 资产管理 API（决策 D1 · 批次 B）。
 *
 * ★★ 这一组接口**只给平台管理员**，且**全部是 GET**。
 *
 *   用户 2026-11-22 的原话：「admin 可以看全校，但不是混在一起的，
 *   专门设计一个资产管理页面，选择教师账号，查看该教师账号下的资产」。
 *
 *   所以这里的每一枪都是「某一位教师的」：
 *     `teachers/`                  教师列表（带五类资产计数）
 *     `teachers/{id}/`             单教师汇总（五类各多少）
 *     `teachers/{id}/questions/`   题目
 *     `teachers/{id}/papers/`      试卷
 *     `teachers/{id}/courses/`     课程知识库（树形**摘要**，不含节点内容）
 *     `teachers/{id}/classrooms/`  班级
 *
 * ★★ 三条不能违反的约定：
 *
 *   1. **不要在这里造写接口**。资产页是只读的；要看内容就跳去对应模块，
 *      那条路上有 `assert_content_writable` 会按归属判 403。
 *      在资产页另开写接口 = 又造一条不经过归属判据的写路径。
 *
 *   2. **`teacherId` 只能是本校教师**。后端 `_assert_teacher()` 对
 *      跨机构 / 非教师角色一律返 **404**（不返 403：连「存在」都不暴露），
 *      所以前端拿到 404 时不要自作聪明地提示「权限不足」。
 *
 *   3. **计数与列表同源**。`teachers/` 里的 `question_count`
 *      必须等于 `teachers/{id}/questions/` 的 `total`。
 *      前端不做「自己数一遍」的兜底 —— 两处各数一遍一定会漂移。
 */

import { http } from './http'
import type { Paged } from './paper'

/** `teachers/` 的一行。★ 五个计数由后端 `Coalesce(Subquery, 0)` 算出，不会为 null。 */
export interface AssetTeacher {
  id: number
  username: string
  real_name: string
  phone: string
  is_active: boolean
  question_count: number
  paper_count: number
  assignment_count: number
  course_count: number
  classroom_count: number
}

export async function listAssetTeachers(params: {
  search?: string
  page?: number
  pageSize?: number
} = {}): Promise<Paged<AssetTeacher>> {
  return http.get<Paged<AssetTeacher>>('/api/v1/admin/assets/teachers/', {
    search: params.search,
    page: params.page,
    page_size: params.pageSize,
  })
}

/** 单教师汇总。★ 进页面先打这一枪，再按需拉具体列表。 */
export interface AssetSummary {
  teacher: { id: number; username: string; real_name: string }
  counts: {
    questions: number
    papers: number
    assignments: number
    courses: number
    classrooms: number
  }
  /** 恒为 `true` —— 后端把「资产页只读」写进响应里，避免前端误加按钮。 */
  readonly: boolean
}

export async function getAssetSummary(teacherId: number): Promise<AssetSummary> {
  return http.get<AssetSummary>(`/api/v1/admin/assets/teachers/${teacherId}/`)
}

/** 题目行。★ 后端只回前 120 字的 `stem`，要看全文去题库。 */
export interface AssetQuestion {
  id: number
  type: string
  stem: string
  status: string
  difficulty_band: string
  bank_id: number | null
  created_at: string
}

export async function listAssetQuestions(
  teacherId: number,
  params: { status?: string; page?: number; pageSize?: number } = {},
): Promise<Paged<AssetQuestion>> {
  return http.get<Paged<AssetQuestion>>(
    `/api/v1/admin/assets/teachers/${teacherId}/questions/`,
    { status: params.status, page: params.page, page_size: params.pageSize },
  )
}

export interface AssetPaper {
  id: number
  title: string
  status: string
  /** ★ 后端 `str(Decimal)`，是**字符串** —— 直接当数字参与运算会拼串。 */
  total_score: string | null
  created_at: string
}

export async function listAssetPapers(
  teacherId: number,
  params: { page?: number; pageSize?: number } = {},
): Promise<Paged<AssetPaper>> {
  return http.get<Paged<AssetPaper>>(
    `/api/v1/admin/assets/teachers/${teacherId}/papers/`,
    { page: params.page, page_size: params.pageSize },
  )
}

/**
 * 课程行 = 课程 + 章/任务/知识点**计数**。
 *
 * ★ 不含节点内容：资产页的用途是「知道他有什么」，
 *   要看内容去知识库页（那里有 `assert_course_readable`）。
 */
export interface AssetCourse {
  id: number
  name: string
  code: string
  kind: string
  review_status: string
  source_name: string
  chapters: number
  tasks: number
  nodes: number
}

export async function listAssetCourses(
  teacherId: number,
): Promise<{ owner_id: number; count: number; items: AssetCourse[] }> {
  return http.get<{ owner_id: number; count: number; items: AssetCourse[] }>(
    `/api/v1/admin/assets/teachers/${teacherId}/courses/`,
  )
}

export interface AssetClassroom {
  id: number
  name: string
  grade: string
  student_count: number | null
  /** `false` 表示他是这个班的**班主任**而不是归属人（`owner`）。 */
  is_owner: boolean
}

export async function listAssetClassrooms(
  teacherId: number,
): Promise<{ owner_id: number; count: number; items: AssetClassroom[] }> {
  return http.get<{ owner_id: number; count: number; items: AssetClassroom[] }>(
    `/api/v1/admin/assets/teachers/${teacherId}/classrooms/`,
  )
}
