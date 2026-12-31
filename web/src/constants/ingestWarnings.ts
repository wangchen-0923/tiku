/**
 * 导入告警码 → 人话（**单一事实源**）。
 *
 * ★ 为什么单独一个文件：
 *   后端只产 `CODE: 诊断信息`，中文一律在这里维护。后端改文案不用碰前端，
 *   前端改文案不用碰后端；也不会再出现「界面上写着 AI_ANSWER_UNAVAILABLE」
 *   这种把内部代码糊到老师脸上的情况（2026-10-31 验收反馈）。
 *
 * ★ 每句话只讲两件事：**缺什么 + 现在该做什么**。控制在 20 字内。
 *   看不懂的时候改布局，不要在这张表里堆解释（AGENTS.md 规则 1）。
 *
 * ★ 未登记的 code **不裸展示**：显示兜底文案，原码进 `title` 与日志。
 *   信息一条都不删，只是不摆在老师面前。
 */

export type NoteTone = 'ok' | 'warn' | 'danger'

export interface WarningSpec {
  /** 给老师看的一句话 */
  text: string
  /** ok = 仅告知；warn = 要核对；danger = 必须自己处理 */
  tone: NoteTone
}

/**
 * 语气约定（与「两类 AI 提示不要长得一样」的验收要求一致）：
 *   · danger：「AI 压根没给」→ 老师必须自己填，不能等他核对
 *   · warn  ：「AI 给了但没把握」→ 建议值已保留，请核对
 *   · ok    ：正向信息（已识别、已建议、已处理）
 */
export const INGEST_WARNINGS: Record<string, WarningSpec> = {
  // ── 公式（第十轮）──
  // ★ 两条分开：`TEXT_FIXED` 是「已经改了，告诉你改了哪」，ok 语气；
  //   `SUSPECT` 是「不敢改，你来看一眼」，warn 语气。
  //   合成一条会让「改了」和「没改」长得一样 —— 而这两件事的处理方式相反。
  FORMULA_TEXT_FIXED: { text: '公式符号已按原意规范（详情见下）', tone: 'ok' },
  FORMULA_SUSPECT: { text: '公式可能认错了，请核对', tone: 'warn' },

  // ── AI：答案 ──
  AI_ANSWER_UNAVAILABLE: { text: 'AI 没生成答案，请手动填写', tone: 'danger' },
  AI_ANSWER_LOW_CONFIDENCE: { text: 'AI 答案把握不大，请核对', tone: 'warn' },
  AI_ANSWER_BAD_PAYLOAD: { text: 'AI 返回格式异常，请手动填写', tone: 'danger' },
  AI_ANSWER_CONFLICT: { text: '多 AI 答案不一致，请核对', tone: 'warn' },

  // ── AI：知识点 ──
  AI_NODE_UNAVAILABLE: { text: '没匹配到知识点，请手动选择', tone: 'danger' },
  AI_NODE_LOW_CONFIDENCE: { text: '知识点把握不大，请核对', tone: 'warn' },
  AI_NODE_BAD_PAYLOAD: { text: 'AI 返回格式异常，请手动选知识点', tone: 'danger' },
  AI_NODE_NO_CANDIDATE: { text: '这门课还没有可匹配的知识点', tone: 'danger' },
  // ★ 2026-11-15：`node_id=0` 的独立语义。系统提示明确要求「没有匹配就返回 0」，
  //   模型照做；修前把 0 判成 BAD_PAYLOAD，界面显示「AI 返回格式异常」，
  //   老师只会反复重试。真相是**候选里没有这道题的匹配项** —— 该做的是
  //   确认科目选得对不对，而不是再点一次 AI。
  //   ★ 用 warn 不用 danger：这不是故障，是「没对上」。
  AI_NODE_NO_MATCH: {
    text: '这个科目的知识点里没找到匹配项，请确认科目',
    tone: 'warn',
  },
  // ★★ 2026-11-16：候选的键名被脱敏吃掉的守卫态。老师看到这句话什么都不用做
  //   （重试也不会好），它是指给开发看的：脱敏白名单或候选键名漂了。
  //   用 danger 而不是 warn —— 这一条说明「本次推荐结果不可信」，不是「没对上」。
  AI_NODE_NAMES_MASKED: {
    text: 'AI 没能读到知识点名称，本次推荐结果不可信，请手动选择',
    tone: 'danger',
  },

  // ── AI：难度（缺失时已按中等兜底，所以不是 danger）──
  AI_DIFFICULTY_UNAVAILABLE: { text: '没判断出难度，已按中等填写', tone: 'warn' },
  AI_DIFFICULTY_LOW_CONFIDENCE: { text: '难度把握不大，已按中等填写', tone: 'warn' },
  AI_DIFFICULTY_BAD_PAYLOAD: { text: 'AI 返回格式异常，已按中等填写', tone: 'warn' },

  // ── AI：建议已写入，等人工确认 ──
  AI_SUGGESTED_ANSWER: { text: 'AI 建议了答案，请核对', tone: 'ok' },
  AI_SUGGESTED_ANSWER_LOW_CONFIDENCE: { text: 'AI 答案把握不大，请核对', tone: 'warn' },
  // ★ A1：`suggest_answer` 的「不覆盖」两档。★ 必须各说各的 ——
  //   「你已经有答案，我不动它」是**保护**，不是失败；压成「没生成」
  //   老师会以为 AI 坏了，然后自己去把已有答案删掉再点一次。
  AI_ANSWER_EXISTS: { text: '已有答案，未覆盖', tone: 'ok' },
  AI_ANSWER_EXPLAIN_EXIST: { text: '答案与解析都已存在，未覆盖', tone: 'ok' },
  AI_SUGGESTED_NODE: { text: 'AI 推荐了知识点，请核对', tone: 'ok' },
  AI_SUGGESTED_DIFFICULTY: { text: 'AI 给了难度建议，请核对', tone: 'ok' },
  AI_EXPLAIN_UNAVAILABLE: { text: '解析没生成，可稍后补写', tone: 'warn' },
  // ★ A1：解析失败的四档（修前全压成上面那一条，老师只能反复重试）
  AI_EXPLAIN_NO_KB: { text: '这题没挂知识点，补不了依据', tone: 'danger' },
  AI_EXPLAIN_BAD_PAYLOAD: { text: 'AI 返回格式异常，解析未生成', tone: 'warn' },
  AI_EXPLAIN_SKIPPED: { text: '已有解析，未覆盖', tone: 'ok' },
  // ★ G3：解析「给了但没把握」与「不能用」必须分开 —— 前者请核对，
  //   后者一个字都不许写进去（解析说选 B、答案是 A）。
  AI_EXPLAIN_LOW_CONFIDENCE: { text: '解析把握不大，请核对', tone: 'warn' },
  AI_EXPLAIN_CONTRADICTS_ANSWER: {
    text: '解析与答案矛盾，未采用', tone: 'danger',
  },
  // ★ A3/A4：改写被保护性判据拦下。**不是报错，是「这一版不能用」** ——
  //   建议文本仍会展示，老师可以看着 suggestion 手改。
  AI_REWRITE_NUMBER_CHANGED: { text: '改动了数值，未采纳', tone: 'danger' },
  AI_REWRITE_SYMBOL_CHANGED: { text: '改动了公式符号，未采纳', tone: 'danger' },
  AI_REWRITE_TOO_LONG: { text: '改写后字数增长过多，未采纳', tone: 'warn' },
  AI_REWRITE_EMPTY: { text: '题目缺内容，无法改写', tone: 'danger' },
  AI_REWRITE_UNAVAILABLE: { text: 'AI 未接通，改写未生成', tone: 'danger' },
  AI_REWRITE_BAD_PAYLOAD: { text: 'AI 返回格式异常，改写未生成', tone: 'warn' },
  // ★ P0（2026-11-10）：AI 把公式的 TeX 写坏了。与上面两条不同 ——
  //   那两条是「内容变了不敢用」，这条是「语法就是错的，存进去会印出
  //   字面反斜杠」（`render-service` 是 throwOnError:false，不报错）。
  AI_REWRITE_TEX_INVALID: {
    text: '公式写法有语法错误，未采纳', tone: 'danger',
  },
  AI_REWRITE_TEX_PREEXISTING: {
    text: '原文的公式本来就有语法问题', tone: 'warn',
  },
  AI_EXPLAIN_WEB_UNAVAILABLE: { text: '服务器没配联网，请关掉联网重试', tone: 'warn' },
  // ★ B 组：批量 AI 的两档「没做成」。区别很重要 ——
  //   前者是钱的问题（充值或减少勾选就能解决），后者要查配置。
  AI_CREDIT_INSUFFICIENT: { text: '积分余额不足，未执行', tone: 'danger' },
  AI_UNAVAILABLE: { text: 'AI 未接通，这一步没做成', tone: 'danger' },

  // ── 切题与选项 ──
  OPTIONS_MISSING: { text: '选项缺失，请在右侧补填', tone: 'danger' },
  OPTION_LABEL_GAP: { text: '选项字母跳号，可能漏识别', tone: 'danger' },
  OPTION_CONTENT_MISSING: { text: '有选项只有字母，请补内容', tone: 'danger' },
  OPTIONS_LABEL_GUESSED: { text: '选项字母是推断的，请核对', tone: 'warn' },
  ANSWER_MISSING: { text: '答案未填写', tone: 'warn' },
  NO_ANSWER: { text: '答案未填写', tone: 'warn' },
  TYPE_INFERRED: { text: '题型是推断的，请核对', tone: 'warn' },
  // ★ G1：题型判据一条都没命中，按分析题兜底（猜错会连带答案解析失败）。
  TYPE_UNKNOWN_AS_ANALYSIS: { text: '题型无法确定，已按分析题处理', tone: 'warn' },
  // ★ G1：判断题段里切出了 3 个以上选项行（OCR 把下一题的行并进来了）。
  //   题型仍按标题判判断题（标题比残缺选项可靠），但这份选项要老师看一眼。
  OPTIONS_IN_JUDGE_SECTION: { text: '判断题里出现了选项行，请核对', tone: 'warn' },
  // ★ G1：答案字符串解析不出（`A、B均对` / `1.5` / 空着半截乱码）。
  ANSWER_UNPARSED: { text: '答案格式无法识别，请手动填写', tone: 'danger' },
  SEGMENT_UNCERTAIN: { text: '切题把握不大，请核对题干', tone: 'warn' },
  // ★ VISION 路径：质量门失败后模型直接切题，题号与分段都可能错。
  SEGMENT_BY_VISION: { text: '按版面识别切题，请核对题号与分段', tone: 'warn' },
  MANUAL_CROP: { text: '手动框选的题，请核对题干和选项', tone: 'warn' },
  TWO_COLUMN_SUSPECT: { text: '疑似双栏排版，请核对题序', tone: 'warn' },
  QUESTION_COUNT_MISMATCH: { text: '题数与卷面不符，请核对', tone: 'warn' },

  // ── 批次级（显示在批次头的告警条上，不挂在某道题下）──
  EMPTY_RECT: { text: '框选区域没有内容', tone: 'warn' },
  OPTION_NOT_FOUND: { text: '没找到对应选项', tone: 'warn' },
  SCORE_NOT_FOUND: { text: '没识别到分值', tone: 'warn' },
  SOURCE_NOT_ARCHIVED: { text: '原卷未归档，暂时无法回看', tone: 'warn' },
  NO_ITEMS: { text: '这份卷子没切出题目', tone: 'danger' },
  SEGMENT_ERROR: { text: '自动切题失败，可用手动切题', tone: 'danger' },
  // ★ `PAGE_COUNT_MISMATCH` 是 `quality.BATCH_LEVEL_PREFIXES` 里的四个之一。
  //   漏登记的表现不是报错，而是老师看到一排 `PAGE_COUNT_MISMATCH` 小圆片
  //   —— 和 V-102 修好之前一模一样（那条只修了题目级，批次头漏了）。
  PAGE_COUNT_MISMATCH: { text: '页数与原卷不符，请核对', tone: 'warn' },
  // ★ P5：符号认出来了，但**位置读不出**（压在图上、落在字中间）。
  //   这些一个字都没补进题干 —— 不说出来的话，老师看到「已标注」以为补好了。
  SYMBOL_TEXT_UNPLACED: { text: '有符号认出来了但没补进题干，请手动补', tone: 'warn' },
  // ★ R4（2026-11-04 · 4392 第 5 题）：这四个选项是卷面上的矢量小图，
  //   抽取层取不到（既不进 `images`，也不成表格），于是界面上「有图、挂题干、
  //   选项空着」，谁也没说图少了。danger = 必须老师自己挂，不能等系统补。
  OPTION_FIGURES_NOT_FOUND: { text: '选项图没识别到，请手动挂图', tone: 'danger' },
  // ── 单题重新框选（第六轮第 7 项）──
  // ★ 这四个只在「重新切题」的预览里出现，但登记在这里而不是组件内部：
  //   告警文案全站只有一张表，两边各写一套迟早对不上。
  RESEGMENT_EMPTY: { text: '框内没识别到文字，请重框或换一处', tone: 'warn' },
  RESEGMENT_MULTI_SUB: { text: '这块不止一个小问，暂只能按一题录', tone: 'danger' },
  RESEGMENT_NOT_QUESTION: { text: '这块看着不是题目（页眉或页码？）', tone: 'warn' },
  AI_RESEGMENT_FAILED: { text: 'AI 这次没成，下面是按行切分的结果', tone: 'warn' },
  // ★ 2026-11-10 需求 4：点了「AI 增强识别」却没走视觉（没源文件 /
  //   没接通多模态模型 / 视觉调用失败）。**必须与「AI 没成」分开**：
  //   这一条是「成了，但只按文字重切」，公式并没有被图像校对过。
  RESEGMENT_VISION_SKIPPED: {
    text: '这次只按文字重切，公式未按图像校对', tone: 'warn',
  },
  // ── 公式语法闸门 / 数字守恒（2026-11-10 P0/P1）──
  // ★ 这一族和上面那族不同：`TEX_INVALID` 是**硬错**（存进去导出会印出
  //   字面反斜杠），只是预览端不拦人 —— 拦在写入口。
  TEX_INVALID: {
    text: '这段公式的写法有语法错误，导出可能印成乱码', tone: 'danger',
  },
  RESEGMENT_DIGITS_CHANGED: {
    text: '数字和原图文字不一致，请核对', tone: 'warn',
  },

  // ── 选项/答案格式规范（2026-11-10 需求 2）──
  // ★ 这一族**只提醒、不拦截**：格式规范化必然要动写法，按「数字/符号
  //   序列不变」的旧判据它全都会被判成「改了内容」。所以这里没有
  //   danger —— 每一条都能采纳，只是请老师核对一眼。
  //   与 `AI_REWRITE_*_CHANGED`（danger、未采纳）**不能合并**：
  //   那两条的语义是「这一版不能用」。
  FORMAT_NUMBER_CHANGED: { text: '选项里的数值写法变了，请核对', tone: 'warn' },
  FORMAT_SYMBOL_CHANGED: { text: '选项里的公式符号变了，请核对', tone: 'warn' },
  FORMAT_OPTIONS_LOST: { text: 'AI 少回了几个选项，其余保持原样', tone: 'warn' },
  FORMAT_ANSWER_CHANGED: { text: '答案写法变了，请核对是否同一个', tone: 'warn' },
  // ★ 模型自述「哪没改、为什么」。detail 里就是它的原话（已截断 160 字）。
  FORMAT_MODEL_NOTE: { text: 'AI 说明了一处没改的理由', tone: 'warn' },

  // ── 答案文件匹配（2026-11-09）──
  // ★ 这几条是**逐题**提示：命中了、但需不需要老师动手，四种情况不同。
  ANSWER_FILE_CONFLICT: { text: '卷面与答案文件不一致，请择一', tone: 'danger' },
  ANSWER_FILE_ALIGNED_BY_ORDER: { text: '这一题的答案按顺序贴的，请核对', tone: 'warn' },
  ANSWER_FILE_SEP_GUESS: { text: '答案这一行没写分隔符，按题号切开的', tone: 'warn' },
  ANSWER_FILE_MULTI_NOT_SPLIT: { text: '这道题按小问填，答案册的整段没拆', tone: 'danger' },
  ANSWER_FILE_UNPARSED: { text: '答案册这条与题型不符，未写入', tone: 'danger' },
  // ── 答案文件：批次级 ──
  // ★ 整份不可用时，批次头必须看得见 —— 否则老师只看到「已上传」
  //   和一行空白，真因（扫描版）只写在日志里。
  ANSWER_FILE_SCANNED_PDF: {
    text: '答案文件是扫描版，暂不支持，请传电子版', tone: 'danger',
  },
  ANSWER_FILE_UNSUPPORTED_FORMAT: {
    text: '答案文件格式不支持（Word / 电子版 PDF / txt）', tone: 'danger',
  },
  ANSWER_FILE_EMPTY_FILE: { text: '答案文件是空的', tone: 'danger' },
  ANSWER_FILE_ANSWER_KEY_EMPTY: {
    text: '答案文件里没解析出题号，请检查格式', tone: 'danger',
  },
  ANSWER_FILE_FILE_UNREADABLE: { text: '答案文件读不开，请重新导出', tone: 'danger' },
}

/** 题组类只用于配对，不进老师视野 */
export const INGEST_WARNINGS_HIDDEN = new Set(['GROUP_CHILD', 'GROUP_HEADER'])

/**
 * 前缀表：code 带动态后缀的（`FIGURE_xxx` / `RESEQ_FROM_12`）。
 * 按顺序匹配，先精确后前缀。
 */
export const INGEST_WARNING_PREFIXES: Array<[string, WarningSpec]> = [
  // `OPTION_CONTENT_MISSING_B` —— 后缀是**选项字母**（切题层逐个记的）。
  // 必须排在 `OPTION_` 之类更宽的前缀之前，否则会落到泛化文案上。
  ['OPTION_CONTENT_MISSING', { text: '该选项只有字母，请补内容', tone: 'danger' }],
  // `NO_ANSWER_Q7` / `OPTION_COUNT_ANOMALY_Q7` —— 后缀是**题号**。
  // 精确表里的 `NO_ANSWER` 匹配不到带后缀的，落到兜底会得到
  // 「有一条提示未能显示说明」×N（2026-11-01 D2 反馈的原样复现）。
  ['NO_ANSWER_Q', { text: '答案未填写', tone: 'warn' }],
  ['OPTION_COUNT_ANOMALY_Q', { text: '选项数量异常，请核对', tone: 'warn' }],
  ['FIGURE_UNBOUND', { text: '有图片没找到归属，请手动指定', tone: 'warn' }],
  ['FIGURE_', { text: '有图片待处理，请核对', tone: 'warn' }],
  ['RESEQ_FROM_', { text: '题号已重排，请核对', tone: 'warn' }],
  // `ZERO_QUESTIONS_ON_PAGE_7` —— 后缀是**页码**不是题号，写在这里是为了
  // 老师看到「第 7 页没切出题」而不是一串常量名。
  ['ZERO_QUESTIONS_ON_PAGE', { text: '这一页没切出题目，请核对原件', tone: 'danger' }],
]

/** 未登记 code 的兜底文案（原码进 title，不删信息） */
export const UNKNOWN_WARNING_TEXT = '有一条提示未能显示说明'

export interface ParsedWarning {
  code: string
  /** 冒号后的诊断信息（`provider=echo` / `confidence=0.32`），进 title */
  detail: string
  text: string
  tone: NoteTone
  known: boolean
}

/** `CODE: 诊断信息` → 拆成 code 与 detail */
export function splitWarning(raw: string): { code: string; detail: string } {
  const s = (raw || '').trim()
  const i = s.indexOf(':')
  if (i < 0) return { code: s, detail: '' }
  return { code: s.slice(0, i).trim(), detail: s.slice(i + 1).trim() }
}

/**
 * 解析一条告警。
 *
 * @returns `null` 表示**不展示**（题组配对标记等内部约定）
 */
export function parseWarning(raw: string): ParsedWarning | null {
  const { code, detail } = splitWarning(raw)
  if (!code) return null
  if (INGEST_WARNINGS_HIDDEN.has(code)) return null

  const exact = INGEST_WARNINGS[code]
  if (exact) return { code, detail, text: exact.text, tone: exact.tone, known: true }

  for (const [prefix, spec] of INGEST_WARNING_PREFIXES) {
    if (code.startsWith(prefix)) {
      return { code, detail, text: spec.text, tone: spec.tone, known: true }
    }
  }
  return { code, detail, text: UNKNOWN_WARNING_TEXT, tone: 'warn', known: false }
}

/** 批量解析，丢掉需要隐藏的 */
export function parseWarnings(raws: string[]): ParsedWarning[] {
  const out: ParsedWarning[] = []
  for (const raw of raws) {
    const p = parseWarning(raw)
    if (p) out.push(p)
  }
  return out
}

/** 归并后的一条告警：同一句话只出现一次，条数用 `count` 表示 */
export interface WarningGroup extends ParsedWarning {
  count: number
  /** 各条的 `detail`（进 tooltip，一条都不删） */
  details: string[]
}

/**
 * 按「同一句话」归并。
 *
 * ★★ 为什么必须归并（D2 · 2026-11-01）：批次头的告警条是按条渲染的，
 *   一个 43 题的批次能塞进 53 条，其中 49 条是逐题的。老师看到的是
 *   一排看不出区别的小圆片 + 「+49 条」，等于没有信息。
 *   归并之后是「选项字母跳号 ×12」，一眼能判断要不要回去核原件。
 *
 * ★ 归并键用 `text` 而不是 `code`：`NO_ANSWER_Q7` 与 `NO_ANSWER_Q9`
 *   是两个 code、同一个问题，按 code 归并会得到 43 条只差数字的圆片。
 * ★ `known=false`（兜底文案）**单独占一组**，不与其他未登记码合并 ——
 *   否则「有一条提示未能显示说明 ×4」会把四个不同的问题压成一条，
 *   老师永远不知道是哪四个。
 */
export function groupWarnings(ws: ParsedWarning[]): WarningGroup[] {
  const m = new Map<string, WarningGroup>()
  for (const w of ws) {
    const key = w.known ? `T:${w.text}` : `C:${w.code}`
    const g = m.get(key)
    if (g) {
      g.count += 1
      if (w.detail) g.details.push(w.detail)
    } else {
      m.set(key, { ...w, count: 1, details: w.detail ? [w.detail] : [] })
    }
  }
  return [...m.values()]
}
