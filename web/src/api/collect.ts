/**
 * 手机扫码采集（`/c/:token`）。
 *
 * ★★ 除「建会话」外，其余接口**都不带 JWT**，身份由 `X-Collect-Token`
 *   请求头承载：
 *
 *   - 手机上根本没有 JWT（老师是扫码进来的，不该为了拍几张图登录一次）；
 *   - 令牌**不进 URL**（URL 会进浏览器历史、反代 access log、
 *     老师转发给别人时一起发出去）。
 *
 *   ★ 路由参数里的 token 由页面读到后放内存（`ref`），请求时带头。
 *     刷新页面 token 还在 URL 里，所以刷新也能继续拍——这是有意的。
 */

import { request } from '@/api/http'

export interface CollectSession {
  token: string
  batch_id: number
  assignment_id: number
  expires_in: number
  expires_at: string
  max_image_bytes: number
  /**
   * **四个角标围成的四边形**应有的宽高比（宽/高），不是纸张比例。
   * `null` = 模板没配页面设置，手机端跳过倾斜校验。
   */
  aspect: number | null
  /** 相对路径 `/c/{token}`，二维码内容由前端补 origin */
  path?: string
}

export interface CollectSessionInfo {
  batch_id: number
  assignment_id: number
  assignment_title: string
  classroom_name: string
  batch_status: string
  cards_in_batch: number
  aspect: number | null
  max_image_bytes: number
}

export interface CollectCardStatus {
  card_id: number
  status: string
  student_id: number | null
  student_no: string
  student_name: string
  page_no: number
  fail_reason: string
  student_no_flags: string[]
  uncertain_count: number
}

export interface CollectRosterItem {
  student_id: number
  student_no: string
  name: string
}

export interface CollectUploadResult {
  card_id: number
  duplicate: boolean
  /** 命中重复图时为 `DUPLICATE`，否则是批次识别提交结果 */
  recognition: string
}

function tokenHeader(token: string): Record<string, string> {
  return { 'X-Collect-Token': token }
}

/** 建采集会话（**教师 JWT**，在电脑上点「用手机拍」时调）。 */
export async function createCollectSession(
  batchId: number,
  assignmentId: number,
): Promise<CollectSession> {
  return request<CollectSession>('omr/collect/session/', {
    method: 'POST',
    body: { batch_id: batchId, assignment_id: assignmentId },
  })
}

/** 手机端进场自检：令牌还有效吗、拍的是哪份作业。 */
export async function getCollectSessionInfo(
  token: string,
): Promise<CollectSessionInfo> {
  return request<CollectSessionInfo>('omr/collect/session/info/', {
    anonymous: true,
    headers: tokenHeader(token),
  })
}

/** 传一张卡。命中重复图时后端不建新卡，返回同一个 `card_id`。 */
export async function uploadCollectCard(
  token: string,
  file: File,
  fieldName = 'file',
): Promise<CollectUploadResult> {
  const fd = new FormData()
  // ★ 文件名必须带扩展名：后端按 content_type + 扩展名落 Asset，
  //   手机相机给的 `blob` 没扩展名会让 MIME 猜成 octet-stream。
  fd.append(fieldName, file, file.name || 'card.jpg')
  return request<CollectUploadResult>('omr/collect/cards/', {
    method: 'POST',
    body: fd,
    anonymous: true,
    headers: tokenHeader(token),
  })
}

export async function getCollectCard(
  token: string,
  cardId: number,
): Promise<CollectCardStatus> {
  return request<CollectCardStatus>(`omr/collect/cards/${cardId}/`, {
    anonymous: true,
    headers: tokenHeader(token),
  })
}

export async function getCollectRoster(
  token: string,
): Promise<{ total: number; items: CollectRosterItem[] }> {
  return request<{ total: number; items: CollectRosterItem[] }>(
    'omr/collect/roster/',
    { anonymous: true, headers: tokenHeader(token) },
  )
}

/** 学号认不出时从名册指派。 */
export async function assignCollectStudent(
  token: string,
  cardId: number,
  studentId: number,
): Promise<CollectCardStatus> {
  return request<CollectCardStatus>(
    `omr/collect/cards/${cardId}/student/`,
    {
      method: 'POST',
      body: { student_id: studentId },
      anonymous: true,
      headers: tokenHeader(token),
    },
  )
}

/** 卡的识别态是否还需要等（后端 `PENDING` / `PROCESSING`）。 */
export function cardIsPending(c: { status: string }): boolean {
  return c.status === 'PENDING' || c.status === 'PROCESSING'
}

/**
 * 手机上「这张卡现在什么情况」的一句话。
 *
 * ★ 判据是 `student_id`，不是 `status`：`AUTO_OK` 只说明**客观题批完了**，
 *   学号区涂改/漏涂时 `student` 依然为空——那正是需要老师补一刀的情况。
 */
export function cardHeadline(c: CollectCardStatus): {
  tone: 'ok' | 'warn' | 'bad' | 'muted'
  text: string
} {
  if (c.status === 'PENDING' || c.status === 'PROCESSING') {
    return { tone: 'muted', text: '识别中…' }
  }
  if (c.status === 'FAILED') {
    return { tone: 'bad', text: c.fail_reason || '识别失败，请重拍' }
  }
  if (c.status === 'VOID') return { tone: 'muted', text: '已作废' }
  if (!c.student_id) {
    return { tone: 'warn', text: '学号没认出来，请指定学生' }
  }
  const who = [c.student_no, c.student_name].filter(Boolean).join(' · ')
  if (c.status === 'NEEDS_REVIEW') {
    const n = c.uncertain_count || 0
    return { tone: 'warn', text: `${who}${n ? ` · ${n} 题待复核` : ' · 待复核'}` }
  }
  return { tone: 'ok', text: who || '已识别' }
}
