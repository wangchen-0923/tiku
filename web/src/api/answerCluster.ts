/**
 * 同题答案聚类（P1）。
 *
 * ★★ 定位：**只组织，不套分**。
 *
 *   聚类回答的是「45 份里有多少种写法」，用来让教师一份份看的时候
 *   心里有数、用来发现「这道题的标准答案是不是有歧义」（同簇内分数
 *   分散度大就是这个信号）。
 *
 *   它**不回答**「这一簇该给几分」。方案 5.2 章的证据很明确：
 *   相似答案不等价于相同得分——同一句话在两道题里、在不同评分点下
 *   分数可以差一倍。所以后端返回体里**没有任何套分入口**，
 *   前端也不该用「点击簇 → 填分」来制造一个。
 *
 * ★ 相似度不是模型算的：归一化等价键（NFKC + 去空白标点 + 分数数值化）
 *   + 字符 bigram Jaccard。实测近似答案 ≈0.65、无关答案 ≈0.0，
 *   阈值默认 0.6 就落在这条缝里。
 */

import { http } from './http'

/** 一个簇里的成员（该生这道题的作答与当前分数）。 */
export interface ClusterMember {
  student_id: number
  student_no: string
  student_name: string
  text: string
  /** 当前分数（Decimal 字符串）；未批为 `null` */
  score: string | null
  state: string
}

export interface AnswerCluster {
  /** 1 起的簇号（按人数降序排） */
  index: number
  size: number
  /**
   * `exact` = 归一化后完全一致；`near` = 近似合并；
   * `blank` = 未作答/空白。
   *
   * ★ `near` 是**相似**不是**相同**，界面要区别对待：
   *   把近似簇显示成「写法一样」会让教师以为可以按簇套分。
   */
  method: 'exact' | 'near' | 'blank'
  /** 代表样本（原样，不截断到归一化形式） */
  sample: string
  /** 归一化后的键（排查「为什么这两份被并到一起」用） */
  normalized: string
  members: ClusterMember[]
  /** 因超上限未列出的成员数 */
  truncated: number
  /** 簇内已批分数的最小值/最大值——★ 只展示分散度，不用来套分 */
  score_min: string | null
  score_max: string | null
  graded_count: number
}

export interface AnswerClustersResult {
  paper_item_id: number
  max_score: string
  total_students: number
  answered: number
  clusters: AnswerCluster[]
  /** ★ 后端固定文案：说明「不提供按簇套分」及其依据 */
  note: string
}

/**
 * 取某道题的答案聚类（**只读**）。
 *
 * @param similarityMin 近似合并阈值（0–1），默认 0.6
 */
export async function fetchAnswerClusters(
  assignmentId: number,
  paperItemId: number,
  similarityMin = 0.6,
): Promise<AnswerClustersResult> {
  return http.get<AnswerClustersResult>(
    `/api/v1/grading/assignments/${assignmentId}/review/clusters/`,
    { paper_item_id: paperItemId, similarity_min: similarityMin },
  )
}

/** 簇方法的中文说明。 */
export const CLUSTER_METHOD_LABEL: Record<string, string> = {
  exact: '完全相同',
  near: '写法相近',
  blank: '未作答',
}

export function clusterMethodLabel(m: string): string {
  return CLUSTER_METHOD_LABEL[m] ?? `未知方式（${m}）`
}

/**
 * 簇内分数是否分散。
 *
 * ★ 这是**信号**不是**判据**：分散大说明评分标准可能有歧义，
 *   值得回头核对一遍标准答案，而不是「把这一簇的分数统一掉」。
 *   返回 `null` 表示样本不足（已批 < 2 份），不能下结论。
 */
export function clusterSpread(c: AnswerCluster): number | null {
  if (c.graded_count < 2 || c.score_min === null || c.score_max === null) {
    return null
  }
  const lo = Number(c.score_min)
  const hi = Number(c.score_max)
  if (!Number.isFinite(lo) || !Number.isFinite(hi)) return null
  return hi - lo
}
