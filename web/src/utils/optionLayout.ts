/**
 * 选项排版（单一事实源）。
 *
 * 供题库卡片（QuestionListView）、题目详情（QuestionDetailDrawer）、
 * 题目编辑工作台（QuestionStudioDrawer）与导题校对（ImportReviewWorkspace）共用，
 * 避免四处各写一套字符数阈值并导致公式/代码/选项图误判。
 */

export type OptionLayoutSetting = '' | '1x4' | '2x2' | '1x1'
export type EffectiveOptionLayout = '1x4' | '2x2' | '1x1'

export interface OptionLayoutItem {
  content_text?: string | null
  image_asset_id?: number | null
}

export interface OptionLayoutContext {
  hasOptionFigures?: boolean
  /** 若提供各选项图的像素框 [x1,y1,x2,y2]，当中心 Y 落差 <= 45px 时优先推荐 1x4 */
  figureBboxes?: Array<number[] | null | undefined>
}

export const LAYOUT_LABEL: Record<EffectiveOptionLayout, string> = {
  '1x4': '1×4',
  '2x2': '2×2',
  '1x1': '1列',
}

/**
 * 估算含 LaTeX 公式选项的近似视觉字符宽度（中文=1，英文/数字=0.55）。
 */
export function estimateVisualTextWidth(raw: string): number {
  let s = String(raw || '').trim()
  if (!s) return 0
  // 去掉 $...$ 定界符
  s = s.replace(/\$\$?/g, '')
  // 常见 LaTeX 包装指令转近似占位，避免把控制词长度算成显示宽度
  s = s
    .replace(/\\frac\{([^{}]*)\}\{([^{}]*)\}/g, '$1/$2')
    .replace(/\\text\{([^{}]*)\}/g, '$1')
    .replace(/\\mathrm\{([^{}]*)\}/g, '$1')
    .replace(/\\(?:left|right|cdot|times|div|pm|mp|le|ge|ne|approx|phi|varphi|alpha|beta|gamma|delta|theta|pi|mu|Omega|degree)\b/g, 'x')
    .replace(/\\[a-zA-Z]+/g, 'x')
    .replace(/[{}_^]/g, '')
    .replace(/\s+/g, ' ')
    .trim()

  let width = 0
  for (const ch of s) {
    width += ch.charCodeAt(0) > 127 ? 1 : 0.55
  }
  return width
}

/**
 * 按选项内容与配图自动推断最佳排版。
 */
export function inferOptionLayout(
  options: OptionLayoutItem[],
  ctx: OptionLayoutContext = {},
): EffectiveOptionLayout {
  const list = options || []
  const hasFigs =
    ctx.hasOptionFigures !== undefined
      ? ctx.hasOptionFigures
      : list.some((o) => Boolean(o.image_asset_id))

  if (hasFigs) {
    const boxes = (ctx.figureBboxes || []).filter(
      (b): b is number[] => Array.isArray(b) && b.length === 4,
    )
    if (boxes.length >= 2) {
      const ys = boxes.map((b) => (b[1] + b[3]) / 2)
      if (Math.max(...ys) - Math.min(...ys) <= 45) return '1x4'
    }
    return '2x2'
  }

  if (!list.length) return '1x1'

  const hasMultilineOrCode = list.some((o) => {
    const t = o.content_text || ''
    return t.includes('\n') || t.includes('```')
  })

  if (hasMultilineOrCode) {
    const maxLineW = list.reduce((mx, o) => {
      const lines = (o.content_text || '')
        .split(/\r?\n/)
        .filter((l) => !l.trim().startsWith('```'))
      const m = lines.reduce((a, l) => Math.max(a, estimateVisualTextWidth(l)), 0)
      return Math.max(mx, m)
    }, 0)
    return maxLineW <= 28 ? '2x2' : '1x1'
  }

  const maxVisual = list.reduce(
    (mx, o) => Math.max(mx, estimateVisualTextWidth(o.content_text || '')),
    0,
  )
  if (maxVisual <= 8 && list.length === 4) return '1x4'
  if (maxVisual <= 18) return '2x2'
  return '1x1'
}

/**
 * 结合人工锁定值与自动推断，返回最终生效的排版。
 */
export function resolveOptionLayout(
  setting: string | null | undefined,
  options: OptionLayoutItem[],
  ctx: OptionLayoutContext = {},
): EffectiveOptionLayout {
  if (setting === '1x4' || setting === '2x2' || setting === '1x1') {
    return setting
  }
  return inferOptionLayout(options, ctx)
}

export function layoutToCols(layout: EffectiveOptionLayout): 1 | 2 | 4 {
  if (layout === '1x4') return 4
  if (layout === '2x2') return 2
  return 1
}
