/**
 * 异步任务查询 API（`/api/v1/tasks/`）。
 *
 * ★★ 异步化的价值**全在这个模块**。
 *
 *   「点完按钮，界面转圈，然后什么都不知道」比同步慢更糟 ——
 *   同步至少知道「没跑完是因为它还在跑」。有了这三个端点，界面才能
 *   回答老师真正关心的三个问题：
 *
 *       跑完了吗（`is_terminal`）
 *       跑到哪了（`percent` / `done` / `total`）
 *       为什么没成（`error` / `result.failed`）
 *
 * ★ 可见范围（与 `/api/v1/audit/*` 同一口径，后端已收窄）：
 *   L3 系统管理员 列表与明细都 **403**；L2 本校全部；L1 **仅自己发起的**；
 *   别人的任务返回 **404 而不是 403**（403 等于确认 id 存在）。
 *   → 所以前端不需要自己判权限，拿到 404 就是「不是你的」。
 */

import { http } from './http'

export interface Paged<T> {
  items: T[]
  total: number
}

/** 终态：到这几种就不会再变了，轮询必须停。 */
export const TERMINAL_STATUSES = [
  'SUCCESS',
  'PARTIAL',
  'FAILED',
  'CANCELLED',
] as const

export function isTerminal(status: string): boolean {
  return (TERMINAL_STATUSES as readonly string[]).includes(status)
}

/** 状态的中文名。★ 后端也给了 `status_label`，这里只作兜底。 */
export const TASK_STATUS_LABEL: Record<string, string> = {
  PENDING: '排队中',
  RUNNING: '处理中',
  SUCCESS: '已完成',
  PARTIAL: '部分完成',
  FAILED: '失败',
  CANCELLED: '已取消',
}

/**
 * 状态的**语气**。
 *
 * ★★ `PARTIAL` 是 warning 而不是 success —— 它意味着「有一部分没成」。
 *   染成绿色会让老师以为全好了，于是不去看失败明细，
 *   而那几道题就是没生成 / 没批改。
 */
export const TASK_STATUS_TONE: Record<
  string,
  'info' | 'success' | 'warning' | 'danger'
> = {
  PENDING: 'info',
  RUNNING: 'info',
  SUCCESS: 'success',
  PARTIAL: 'warning',
  FAILED: 'danger',
  CANCELLED: 'info',
}

/** 列表项（**不含** `params` / `result`：列表页用不到，而且可能很大）。 */
export interface TaskRunBrief {
  id: number
  kind: string
  kind_label: string
  status: string
  status_label: string
  biz_type: string
  biz_id: number | null
  biz_title: string
  biz_exists: boolean
  biz_meta: Record<string, unknown>
  error_summary: string
  created_by_name: string
  total: number
  done: number
  failed: number
  percent: number
  is_terminal: boolean
  /** 毫秒；未开始时为 null（显示「—」而不是 0） */
  duration_ms: number | null
  celery_task_id: string
  created_at: string
  started_at: string | null
  finished_at: string | null
  acknowledged_at: string | null
}

/** 与后端 TaskKind 同步的任务类型筛选选项。 */
export const TASK_KIND_OPTIONS: Array<{ value: string; label: string }> = [
  { value: 'AUTO_GRADE', label: '整班自动批改' },
  { value: 'AI_GENERATE', label: 'AI 生题' },
  { value: 'JUDGE_ERROR_TAG', label: '错因判定' },
  { value: 'EXAM_PROOFREAD', label: '真题整卷校对' },
  { value: 'INGEST_AI', label: '导入 AI 增强' },
  { value: 'INGEST_PARSE', label: '导入切题' },
  { value: 'SCAN_FILL_BLANK', label: '扫描填空批改' },
  { value: 'KNOWLEDGE_PARSE', label: '资料 AI 拆解' },
  { value: 'KNOWLEDGE_NORMALIZE', label: '资料原文整理' },
]

/**
 * 明细（多出 `params` / `result` / `error`）。
 *
 * ★ `error` 在**非失败**状态也可能有值：`PARTIAL` 的失败原因就写在这里，
 *   而 `PARTIAL` 恰恰是最需要看原因的状态。
 */
export interface TaskRunDetail extends TaskRunBrief {
  params: Record<string, unknown>
  result: Record<string, unknown> | null
  error: string
  created_by: number | null
}

export async function listTaskRuns(params: {
  kind?: string
  status?: string
  /** 只返回未结束的（页面刷新后恢复轮询用） */
  active?: boolean
  /**
   * 只返回**需要人处理**的（未结束 + 未消解的部分完成 + 失败）；传 `false` 取补集（已处理）。
   *
   * ★ 判据在后端（`TaskRunListView`）：前端不自己拼状态集合 ——
   *   拼漏一类不会报错，只会安静地少显示几条。
   */
  attention?: boolean
  /** 只看当前登录用户发起的任务 */
  mine?: boolean
  page?: number
  pageSize?: number
} = {}): Promise<Paged<TaskRunBrief>> {
  return http.get<Paged<TaskRunBrief>>('/api/v1/tasks/', {
    kind: params.kind,
    status: params.status,
    active: params.active ? '1' : undefined,
    attention: params.attention === undefined ? undefined : (params.attention ? '1' : '0'),
    mine: params.mine ? '1' : undefined,
    page: params.page,
    page_size: params.pageSize,
  })
}

/** 轮询用的单条查询。 */
export async function getTaskRun(id: number): Promise<TaskRunDetail> {
  return http.get<TaskRunDetail>(`/api/v1/tasks/${id}/`)
}

/** 标记单条异常任务为已知悉，移出待处理。 */
export async function acknowledgeTaskRun(id: number): Promise<TaskRunBrief> {
  return http.post<TaskRunBrief>(`/api/v1/tasks/${id}/acknowledge/`, {})
}

/** 批量标记当前筛选范围的异常任务为已知悉。 */
export async function acknowledgeAllTaskRuns(payload: {
  kind?: string
  mine?: boolean
  only_missing_biz?: boolean
} = {}): Promise<{ acknowledged: number }> {
  return http.post<{ acknowledged: number }>('/api/v1/tasks/acknowledge-all/', payload)
}
