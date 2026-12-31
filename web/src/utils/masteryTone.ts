/**
 * 掌握度 → 座位表色阶（五档）。
 *
 * ★★ 为什么**不复用** `api/analytics.ts` 的 `masteryBand()`：
 *
 *    `masteryBand()` 只有四档，分界是 0.4 / 0.6 / 0.8，服务于学情报告页；
 *    而座位表的色条要对上设计令牌 `--zf-mastery-0..4` 的**五档**
 *    （0.30 / 0.50 / 0.70 / 0.85，见 `tokens.css` 注释）。
 *
 *    直接改 `masteryBand()` 会改变既有报告页的配色，属独立任务；
 *    而让座位表硬套四档，会出现「同一个学生，热力图是黄、座位表是蓝」——
 *    老师不会去查阈值，只会觉得系统算错了。
 *
 *    所以这里独立一份，并在验收脚本里断言「座位表不得 import masteryBand」。
 *
 * ★ 数据不足（候选项置信度低于阈值）返回 `'na'`，**不返回最低档**：
 *   把「没考过」画成「严重薄弱」会让老师去补练一个根本没教过的点。
 */

export type SeatTone = 0 | 1 | 2 | 3 | 4 | 'na'

/** 与 `tokens.css` 的 `--zf-mastery-*` 注释逐字对应。改这里必须同步令牌注释。 */
export const TONE_THRESHOLDS = [
  { max: 0.3, tone: 0 as SeatTone },
  { max: 0.5, tone: 1 as SeatTone },
  { max: 0.7, tone: 2 as SeatTone },
  { max: 0.85, tone: 3 as SeatTone },
  { max: 1.01, tone: 4 as SeatTone },
]

export const TONE_LABEL: Record<string, string> = {
  na: '数据不足',
  '0': '严重薄弱',
  '1': '薄弱',
  '2': '不熟练',
  '3': '基本掌握',
  '4': '已掌握',
}

/**
 * @param mastery 0–1；`null` / `undefined` 视为数据不足
 * @param confidence 候选项置信度
 * @param minConfidence 后端 `heatmap.min_confidence` 给的值（**不要写死 0.5**）
 */
export function masteryTone(
  mastery: number | null | undefined,
  confidence: number | null | undefined,
  minConfidence: number,
): SeatTone {
  if (confidence == null || confidence < minConfidence) return 'na'
  return toneByValue(mastery)
}

/**
 * 只按值分档，**不看置信度**。
 *
 * ★ 用于「后端已经按置信度过滤过」的数据（例如班级概览的
 *   `tasks[].avg_mastery`、`cells[].mastery`）。前端再判一次置信度没有意义，
 *   但分档规则必须与座位表共用同一份 —— 否则会出现
 *   「同一个 0.72，进度条是蓝、座位格是黄」。
 */
export function toneByValue(v: number | null | undefined): SeatTone {
  if (v == null) return 'na'
  const x = Math.min(Math.max(v, 0), 1)
  for (const t of TONE_THRESHOLDS) {
    if (x < t.max) return t.tone
  }
  return 4
}

const TONE_COLOR_MAP: Record<SeatTone, string> = {
  na: 'var(--zf-mastery-na)',
  0: 'var(--zf-mastery-0)',
  1: 'var(--zf-mastery-1)',
  2: 'var(--zf-mastery-2)',
  3: 'var(--zf-mastery-3)',
  4: 'var(--zf-mastery-4)',
}

/** 色条颜色（CSS 变量，主题切换自动跟随）。 */
export function toneColor(tone: SeatTone): string {
  return TONE_COLOR_MAP[tone]
}

/** 极浅底色：与 `tint(0.17)` 同观感。 */
export function toneTint(tone: SeatTone): string {
  if (tone === 'na') return 'transparent'
  return `color-mix(in srgb, ${TONE_COLOR_MAP[tone]} 14%, transparent)`
}

/** `0.724` → `72%`。★ 整数百分比，不显示小数：座位格只有 120px 宽。 */
export function pct(v: number | null | undefined): string {
  if (v == null) return ''
  return `${Math.round(v * 100)}%`
}
