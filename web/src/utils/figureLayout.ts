/**
 * 题干图片排列（全站单一事实源）。
 *
 * 与后端 `apps/common/constants.py` 的 `FigureLayout` 一一对应：
 * - `''`（自动）：沿用默认行为（或跟随外层容器设定），最终兜底为 `below`
 * - `'below'`（下方居中）：题干下方单列居中
 * - `'right'`（题干右侧）：左文右图并排
 * - `'grid2'`（多图并排）：2 列横向网格并排
 */

export type FigureLayoutSetting = '' | 'below' | 'right' | 'grid2'
export type EffectiveFigureLayout = 'below' | 'right' | 'grid2'

export const FIGURE_LAYOUT_OPTIONS: Array<{
  value: FigureLayoutSetting
  label: string
}> = [
  { value: '', label: '自动' },
  { value: 'below', label: '下方居中' },
  { value: 'right', label: '题干右侧' },
  { value: 'grid2', label: '多图并排' },
]

export function resolveFigureLayout(
  setting: string | null | undefined,
  fallback: EffectiveFigureLayout = 'below',
): EffectiveFigureLayout {
  if (setting === 'below' || setting === 'right' || setting === 'grid2') {
    return setting
  }
  return fallback
}
