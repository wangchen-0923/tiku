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
  // ★ `OPTIONS` 是「整组选项图」（一张宽幅图里并排几个选项图，还没拆）。
  //   不认它就会落到最后一行原样返回 `OPTIONS` —— 界面上是一串英文。
  if (p === 'OPTIONS') return '选项图组'
  if (p.startsWith('OPTION_')) return `选项 ${p.slice('OPTION_'.length)}`
  // ★ 整题的小问图（2026-11-07）：`SUB_3` → 「第 3 问」。
  //   原样返回会让老师在配图面板上看到 `SUB_3` 这种内部枚举。
  if (p.startsWith('SUB_')) return `第 ${p.slice('SUB_'.length)} 问`
  return p
}

/**
 * `binding_method` → 中文（导入校对页「这张图怎么归到这道题的」）。
 *
 * ★ 与 `figureAttachLabel` 同一个理由：这三个值是内部枚举，印在页面上
 *   老师看不懂（`SEQUENCE` / `OPTION_POS` 各自代表什么，只有写代码的人知道）。
 * ★ 认不出时**不返回空串**（会让那一行看起来少了半句），返回原值。
 */
export function figureBindLabel(method?: string | null): string {
  const m = method || 'SEQUENCE'
  if (m === 'CAPTION') return '图注指明'
  if (m === 'OPTION_POS') return '按选项位置'
  // ★ 与 OPTION_POS 是两回事：那条靠 A/B/C/D 字母定位，
  //   这条靠「选择题 + 选项一个字都没有 + 图在题干之后」推断。
  //   两者印成同一句，老师就无法判断「要不要复核」。
  if (m === 'OPTION_EMPTY_TEXT') return '按无字选项图'
  // ★ 2026-11-02（P2）：矢量表格（附表 1/2/3）渲染成图后挂题干。
  //   单独一句是因为「附表」和「配图」是两种东西：附表的宿主靠
  //   「它上方最近的题」判，而且常常是**跨页/跨栏**续接到上一题 ——
  //   老师看到「附表 · 续接上一题」才知道这张表为什么挂在这里。
  if (m === 'TABLE') return '附表（续接上一题）'
  // ★ 2026-11-02（P3-L2）：图落在选项区、但本题选项都是**文字** ——
  //   图不可能是某个选项的内容，所以挂回题干。
  //   ★ 与 OPTION_EMPTY_TEXT 必须分开印：那条的正相反（选项一个字都没有），
  //     两条印成一句，老师就看不出「这题到底是选项有字还是没字」。
  if (m === 'OPTION_TEXT_ONLY') return '选项是文字，图归题干'
  // ★ 2026-11-04（D 组）：空白带切不出时的**按比例等分**。
  //   必须与 AUTO_SPLIT 分开印 —— 那条是按画面里真实的空白带切的，
  //   这条是「块数对、边界靠均分猜」；印成同一句老师会以为切得很准。
  if (m === 'EVEN_SPLIT') return '按比例等分（请核对边界）'
  // ★ 与 AUTO_SPLIT 对应：自动拆分（按空白带）
  if (m === 'AUTO_SPLIT') return '自动拆分（按空白带）'
  if (m === 'SEQUENCE') return '按顺序推断'
  if (m === 'AMBIGUOUS') return '有争议'
  if (m === 'MANUAL') return '手工指定'
  return m
}
