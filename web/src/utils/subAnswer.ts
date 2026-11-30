/**
 * 小问答案的「展示文本」——与后端 `apps/ingest/ai_rewrite.py:_answer_text()`
 * 同一套口径（只处理 `answer` JSON，不碰题级的 `answer_raw`）。
 *
 * ★★ 为什么不能有第二套拼法：
 *   AI 生成答案时，后端把 `answer` 摊成一行作为 `before` 返回；前端采纳前
 *   拿**当前**字段和它比对，判断老师有没有在生成建议之后又手改过。
 *   两边口径不一致的后果不是报错，而是每次采纳都弹一次「内容已变化」，
 *   老师多点几次之后就会习惯性点「仍然覆盖」，过期检查等于被废掉。
 *
 * 三种形状与 `_validate_sub_questions` 一致：
 *   · 简答/计算/分析/作图 `{text}`
 *   · 判断/选择 `{value: boolean | string | string[]}`
 *   · 填空 `{blanks: [{accepted: [...]}]}`
 */
import type { SubQuestion } from '@/api/ingest'

export function subAnswerText(s: SubQuestion): string {
  const a = (s.answer ?? {}) as Record<string, unknown>
  if ('text' in a) return String(a.text ?? '')
  if ('value' in a) {
    const v = a.value
    return Array.isArray(v) ? v.map(String).join('') : String(v ?? '')
  }
  const blanks = a.blanks
  if (Array.isArray(blanks)) {
    return blanks
      .map((b) => {
        const accepted = (b as { accepted?: unknown })?.accepted
        return Array.isArray(accepted) ? accepted.map(String).join('/') : ''
      })
      .join('；')
  }
  return ''
}
