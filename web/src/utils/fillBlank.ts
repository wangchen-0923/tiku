/**
 * 填空题「一个空可以有多个可接受答案」的**唯一**读写口径。
 *
 * ★★ 为什么必须只有一套：
 *   同一份 `accepted: ["定位", "定位基准"]` 在四个地方要读写 ——
 *   题库新建、题库编辑、导入校对、大题小问。
 *   各处各写一遍 `split('/')` 看着无害，但 `accepted[0]` 这种「只取第一个」
 *   的写法一旦出现在某一条读路径上，**保存一次就把老师的第二个答案吃掉**，
 *   而且不报错 —— 老师只会发现「上次设的同义答案又没了」。
 *
 * ★ 分隔符为什么是 `/` 而不是 `|`、`；`、`,`：
 *   · `|` 在「小问编辑器」里已经被占用（`|` 分空、`/` 分同义），
 *     两层结构必须用两个不同的符号，这里只负责「一个空内部」那一层；
 *   · `；` 是「空与空」的分隔（与后端 `answer_text_of()` 的 `；` 一致）；
 *   · `,` 会误伤「1,000」「a,b」这类本身就是单答案的内容。
 */

/** 把一个输入框的内容拆成可接受答案列表。空串、纯空白段一律丢弃。 */
export function splitAccepted(text: unknown): string[] {
  return String(text ?? '')
    .split('/')
    .map((x) => x.trim())
    .filter(Boolean)
}

/** 把 `accepted` 数组拼回一个输入框的显示值（编辑回填用）。 */
export function joinAccepted(accepted: unknown): string {
  return Array.isArray(accepted) ? accepted.map(String).join('/') : ''
}

/**
 * 空与空之间的分隔（`第 1 空 | 第 2 空`）。
 *
 * ★ 与 `splitAccepted` 分开是刻意的：`|` 切的是**空**，`/` 切的是**答案**。
 *   合并成一个函数就没法表达「这一行里既有空分隔又有同义分隔」。
 */
export function splitBlanks(text: unknown): string[] {
  return String(text ?? '')
    .split('|')
    .map((x) => x.trim())
}

export function joinBlanks(blanks: unknown): string {
  if (!Array.isArray(blanks)) return ''
  return blanks
    .map((b) => joinAccepted((b as { accepted?: unknown })?.accepted))
    .join(' | ')
}
