/**
 * 配图挂载点的中文名（图库、导入校对、题目详情共用）。
 *
 * ★★ 为什么必须只有一处：挂载点决定**组卷时图印在哪里**。
 *   `OPTION_C` 印到选项 C 下面；写成「选项」或者干脆不印，四选项题的
 *   四个选项就全是空的 —— 而题能打开、能审核、能进组卷池，没人报错。
 *   三处各写一份时，最容易出现的就是「导入页显示对了、详情页显示错了」。
 *
 * ★ 认不出的值**原样返回**而不是硬套「题干」：套成题干会让判错时
 *   看不见任何异常（四张图全挂题干，看起来还挺整齐）。
 */

/** `QuestionImage.attach_point` → 中文。空值按题干（与后端默认值一致）。 */
export function figureAttachLabel(attachPoint?: string | null): string {
  const p = attachPoint || 'STEM'
  if (p === 'STEM') return '题干'
  if (p === 'MATERIAL') return '材料'
  if (p.startsWith('OPTION_')) return `选项 ${p.slice('OPTION_'.length)}`
  return p
}
