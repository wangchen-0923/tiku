/**
 * 资源（配图）上传与读取。
 *
 * ★★ 这个文件此前不存在，是「配图从未跑通一次」的上游断点之一：
 *   后端 `MediaService.upload_directly()` 早就写好了魔数校验、大小上限、
 *   扩展名白名单，但**没有任何 HTTP 入口** —— 界面上无处传图。
 *   现在端点 `POST /api/v1/media/assets/` 已补，这里是唯一调用方。
 *
 * ★ 取字节用 `getAssetBlob`（`api/paper.ts`）：`<img src="/api/v1/media/...">`
 *   不带 `Authorization` 头会 401，必须用已认证的 fetch 再转 objectURL。
 */

import { http } from './http'

/** 上传成功后的资源信息。 */
export interface UploadedAsset {
  id: number
  kind: string
  mime: string
  byte_size: number
  /** 像素宽高，供排版算比例；解析失败时为 null（图仍可用）。 */
  width: number | null
  height: number | null
}

/**
 * 上传一张配图，返回 `asset_id`。
 *
 * 后端只接受 `QUESTION_FIGURE`（png/jpg/jpeg/webp/gif/bmp，≤5MB）。
 * 拒绝时是 400 + `MEDIA.*` 码，文案可直接展示给老师
 * （例如「文件内容与后缀 .png 不符：需要 PNG，实际看起来是 PHP」）。
 */
export async function uploadFigure(file: File): Promise<UploadedAsset> {
  const form = new FormData()
  form.append('file', file)
  return http.upload<UploadedAsset>('/api/v1/media/assets/', form)
}
