/**
 * 图库枚举的中文标签（唯一来源）。
 *
 * ★★ 为什么必须集中：`FigureType` / `ViewKind` / `FamilyRole` / `DefectKind`
 *   会在四个地方出现（图库筛选、底图抽屉、族编辑器、F3 弹窗）。各写一份
 *   必然分叉 —— 某处写成「轴测图」另一处「轴测」，不报错，只是同一个值
 *   在界面上有两个名字，老师会以为是两种东西。
 *
 * ★ 取值必须与后端 `apps/figure/models.py` 的 `TextChoices` 逐字一致。
 *   后端没有独立的 label 接口（与 `role_label` 不同），所以这里是抄写；
 *   改动时**两边一起改**。
 */

import type { DefectKind, LifecycleStatus, ViewKind } from '@/api/figure'

export interface Option<T extends string = string> {
  value: T
  label: string
}

/** 图形类型：这张图**怎么画出来的**。 */
export const FIGURE_TYPE_OPTIONS: Option[] = [
  { value: 'THREE_VIEW', label: '三视图' },
  { value: 'PART', label: '零件图' },
  { value: 'ASSEMBLY', label: '装配图' },
  { value: 'SECTION', label: '剖视图' },
  { value: 'KINEMATIC', label: '机构简图' },
  { value: 'TOLERANCE', label: '公差标注' },
  { value: 'PROCESS', label: '工艺流程图' },
  { value: 'INSTRUMENT', label: '仪器读数' },
  { value: 'SCHEMATIC', label: '原理/电路图' },
  { value: 'CHART', label: '图表曲线' },
  { value: 'OTHER', label: '通用配图' },
]

export const FIGURE_TYPE_LABEL: Record<string, string> = Object.fromEntries(
  FIGURE_TYPE_OPTIONS.map((o) => [o.value, o.label]),
)

/** 视图种类：族内必须同一种，否则选项之间不可比。 */
export const VIEW_KIND_OPTIONS: Option<ViewKind>[] = [
  { value: 'FRONT', label: '主视' },
  { value: 'TOP', label: '俯视' },
  { value: 'LEFT', label: '左视' },
  { value: 'SECTION', label: '剖视' },
  { value: 'AXONO', label: '轴测' },
]

export const VIEW_KIND_LABEL: Record<string, string> = Object.fromEntries(
  VIEW_KIND_OPTIONS.map((o) => [o.value, o.label]),
)

/** 族内角色。`CORRECT` 是**唯一真源**，没有另外的「正确答案指针」。 */
export const FAMILY_ROLE_LABEL: Record<string, string> = {
  CORRECT: '正确画法',
  DISTRACTOR: '干扰画法',
  NEUTRAL: '无关',
}

/** 干扰图的错误类型：决定这道题考的是哪种错法。 */
export const DEFECT_KIND_OPTIONS: Option<DefectKind>[] = [
  { value: 'MISSING_LINE', label: '漏线' },
  { value: 'WRONG_LINETYPE', label: '虚实线错' },
  { value: 'ALIGNMENT', label: '长对正错' },
  { value: 'SECTION_POS', label: '剖切位置错' },
  { value: 'WRONG_VIEW', label: '视图选错' },
]

export const DEFECT_KIND_LABEL: Record<string, string> = Object.fromEntries(
  DEFECT_KIND_OPTIONS.map((o) => [o.value, o.label]),
)

/** 图的来源。教材图默认仅校内可用（版权）。 */
export const SOURCE_TYPE_OPTIONS: Option[] = [
  { value: 'SELF_DRAWN', label: '自绘' },
  { value: 'TEXTBOOK', label: '教材' },
  { value: 'PUBLIC', label: '公开素材' },
]

export const SOURCE_TYPE_LABEL: Record<string, string> = Object.fromEntries(
  SOURCE_TYPE_OPTIONS.map((o) => [o.value, o.label]),
)

export const FIGURE_STATUS_LABEL: Record<LifecycleStatus, string> = {
  DRAFT: '草稿',
  ACTIVE: '启用',
  ARCHIVED: '归档',
}

/** 复杂度：1 简单 / 2 中等 / 3 复杂。决定能配多难的题。 */
export const COMPLEXITY_LABEL: Record<number, string> = {
  1: '简单',
  2: '中等',
  3: '复杂',
}
