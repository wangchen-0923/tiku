/**
 * 卷面题块转录 API（P0.5，2026-11-20 接通）。
 *
 * ★ 图来自答题卡模板的精确毫米坐标切图（SubjectiveCrop.asset_id，
 *   以及大题框上下文），不是整页图交给模型猜位置。
 * ★ 只产出「学生写了什么」的线索，**不判分、不改状态**，教师终审。
 */

import { http } from './http'

export type CropTranscribeStatus = 'OK' | 'UNSURE' | 'UNKNOWN' | 'FAILED'

export interface CropImageInfo {
  asset_id: number
  kind: string
  page_no?: number | null
  part_index?: number
  rect: Record<string, number | string>
}

export interface CropTranscribeResult {
  status: CropTranscribeStatus
  /** 转录文本；null = 图中看不清，模型没有猜。 */
  transcription: string | null
  legible: boolean
  confidence: number | null
  note: string
  error: string
  score_result_id: number
  call_log_id: number | null
  model: string
  prompt_template: string
  cost_yuan: number
  latency_ms: number | null
  images: CropImageInfo[]
}

/** 让视觉模型转录一条评分记录对应的精确题块图。 */
export async function transcribeCrop(
  scoreResultId: number,
): Promise<CropTranscribeResult> {
  return http.post<CropTranscribeResult>(
    `/api/v1/grading/scores/${scoreResultId}/ai-transcribe/`,
    {},
  )
}
