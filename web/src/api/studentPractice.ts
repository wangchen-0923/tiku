/**
 * 学生空间「我的练习 / 我的结果」API。
 *
 * ★★ 这**不是**扫码答题（`student.ts`），而是跨任务的入口：
 *     ① 首次：班级练习码 + 学号 + 姓名认人 → 设密码；
 *     ② 之后：账号（或学号 + 班级码） + 密码登录；
 *     两条路都拿到同一种签名学生令牌 → 列出本人全部练习
 *     （待完成 / 已完成 / 已过期）→ 回看结果。
 *   真正取题 / 交卷仍走 `student.ts` 的 `/s/{publish_token}` 链路。
 *
 * ★ 令牌只用于 `/p/` 的列表与结果，**不用于取卷**。
 *   它存 `sessionStorage`，关标签页即失效；提供显式「切换学生 / 清除」，
 *   抵消中职「同一台手机多人共用」带来的串号风险。
 *
 * ★ 所有请求 `anonymous: true`（不接教师 JWT），令牌走 `X-Student-Token`。
 */

import { request } from './http'

const TOKEN_KEY = 'zf.student.practice.token'
const META_KEY = 'zf.student.practice.meta'

/** 会话级学生令牌（跨任务，但关页失效）。 */
export const studentPracticeSession = {
  get(): string {
    return sessionStorage.getItem(TOKEN_KEY) ?? ''
  },
  set(token: string, meta: StudentIdentity): void {
    sessionStorage.setItem(TOKEN_KEY, token)
    sessionStorage.setItem(META_KEY, JSON.stringify(meta))
  },
  meta(): StudentIdentity | null {
    const raw = sessionStorage.getItem(META_KEY)
    if (!raw) return null
    try {
      return JSON.parse(raw) as StudentIdentity
    } catch {
      return null
    }
  },
  clear(): void {
    sessionStorage.removeItem(TOKEN_KEY)
    sessionStorage.removeItem(META_KEY)
  },
}

export interface StudentIdentity {
  student_no: string
  name: string
  /** 账号密码升级后返回的完整账号 `stu-{org_id}-{学号}`。 */
  username?: string
  /** 该身份行是否已经设置过可用密码。 */
  has_password?: boolean
}

export interface EnterResult extends StudentIdentity {
  token: string
}

export interface LoginResult extends StudentIdentity {
  token: string
  username: string
  has_password: true
}

export interface PasswordResult {
  username: string
  has_password: true
}

/** 我的练习列表项（对齐 `StudentMineView` 的三态分组）。 */
export interface MinePractice {
  id: number
  serial_no: string
  status: 'PUBLISHED' | 'COMPLETED' | 'EXPIRED'
  title: string
  end_at: string | null
  entry_url: string
  item_count: number
}

export interface MineGroups {
  pending: MinePractice[]
  completed: MinePractice[]
  expired: MinePractice[]
}

/** 我的结果（对齐 `StudentResultView`）。 */
export interface PracticeResult {
  serial_no: string
  status: string
  total_score: string
  items: Array<{
    seq: number
    score: string | null
    max_score: string
    is_correct: boolean | null
    needs_review: boolean
    error_reasons: string[]
  }>
  /** { node_id: { before, after, delta } } */
  mastery_changes: Record<string, { before: number; after: number; delta: number }>
  effect_measured_at: string | null
}

const base = '/api/v1/p'

/** 认人：班级练习码 + 学号 + 姓名 → 学生令牌。 */
export async function enterPractice(
  body: { entry_code: string; student_no: string; name: string },
): Promise<EnterResult> {
  const data = await request<EnterResult>(`${base}/enter/`, {
    method: 'POST',
    body,
    anonymous: true,
  })
  studentPracticeSession.set(data.token, {
    student_no: data.student_no,
    name: data.name,
    username: data.username,
    has_password: data.has_password,
  })
  return data
}

/** 账号密码登录：返回与班级码认人相同的学生令牌。 */
export async function loginStudent(body: {
  account: string
  password: string
  entry_code?: string
}): Promise<LoginResult> {
  const data = await request<LoginResult>(`${base}/login/`, {
    method: 'POST',
    body,
    anonymous: true,
  })
  studentPracticeSession.set(data.token, {
    student_no: data.student_no,
    name: data.name,
    username: data.username,
    has_password: data.has_password,
  })
  return data
}

/** 首次设密 / 已设密后改密（已设密时必须带 old_password）。 */
export async function setStudentPassword(body: {
  new_password: string
  old_password?: string
}): Promise<PasswordResult> {
  return request<PasswordResult>(`${base}/password/`, {
    method: 'POST',
    body,
    anonymous: true,
    headers: authHeaders(),
  })
}

function authHeaders(): Record<string, string> {
  const token = studentPracticeSession.get()
  return token ? { 'X-Student-Token': token } : {}
}

/** 我的练习（三态分组）。 */
export async function listMinePractices(): Promise<MineGroups> {
  return request<MineGroups>(`${base}/mine/`, {
    anonymous: true,
    headers: authHeaders(),
  })
}

/** 我的结果。 */
export async function getMyResult(psId: number): Promise<PracticeResult> {
  return request<PracticeResult>(`${base}/mine/${psId}/result/`, {
    anonymous: true,
    headers: authHeaders(),
  })
}

export interface StudentGraphCourse {
  id: number
  code: string
  name: string
  node_count: number
  edge_count: number
  sampled_count: number
  mastered_count: number
  learning_count: number
  weak_count: number
  untested_count: number
}

export interface StudentGraphNode {
  id: number
  code: string
  name: string
  chapter_id: number | null
  chapter_name: string
  task_id: number | null
  task_name: string
  exam_weight: number
  entry_count: number
  mastery: number | null
  confidence: number | null
  mastery_level: 'MASTERED' | 'LEARNING' | 'WEAK' | 'UNTESTED'
}

export interface StudentGraphEdge {
  id: number
  from_node_id: number
  to_node_id: number
  relation: 'PREREQUISITE' | 'RELATED'
  weight: number
}

export interface StudentCourseGraphData {
  course: { id: number; code: string; name: string }
  chapters: Array<{ id: number; seq: number; name: string }>
  nodes: StudentGraphNode[]
  edges: StudentGraphEdge[]
  stats: {
    node_count: number
    edge_count: number
    mastered_count: number
    learning_count: number
    weak_count: number
    untested_count: number
  }
}

export interface StudentTraceWeakResult {
  target_node_id: number
  node_ids: number[]
  edge_ids: number[]
  ordered_chain: Array<{
    id: number
    name: string
    is_target: boolean
    depth: number
    mastery: number | null
    confidence: number | null
    mastery_level: 'MASTERED' | 'LEARNING' | 'WEAK' | 'UNTESTED'
  }>
  cards: Array<{
    id: number
    title: string
    entry_type: string
    content: string
    source_ref: string
  }>
}

export async function listStudentGraphCourses(): Promise<{ items: StudentGraphCourse[] }> {
  return request<{ items: StudentGraphCourse[] }>(`${base}/graph/courses/`, {
    anonymous: true,
    headers: authHeaders(),
  })
}

export async function getStudentCourseGraph(courseId: number): Promise<StudentCourseGraphData> {
  return request<StudentCourseGraphData>(`${base}/graph/courses/${courseId}/`, {
    anonymous: true,
    headers: authHeaders(),
  })
}

export async function traceStudentNodeWeak(
  nodeId: number,
  maxDepth = 3,
): Promise<StudentTraceWeakResult> {
  return request<StudentTraceWeakResult>(
    `${base}/graph/nodes/${nodeId}/trace-weak/?max_depth=${maxDepth}`,
    {
      anonymous: true,
      headers: authHeaders(),
    },
  )
}
