/**
 * 批量操作的执行器（2026-12-04）。
 *
 * ★★ 为什么在前端并发跑单条接口，而不是新造一批 `batch-*` 端点：
 *
 *   后端每条写接口都各自带**状态机与审计**（例如试卷归档要求已定稿、
 *   作业关闭要判是否在时间窗内、答题卡删除按状态区分「删草稿 / 弃用」）。
 *   再造一个批量端点，就要把这些判断复制一遍 —— 两份判据迟早分叉，
 *   而分叉的表现是「单条点不动、批量却成功了」，最难查。
 *
 *   前端并发调用同一批接口，判据只有一份；代价是失败要**逐条**回报。
 *   所以这个函数的返回值里 `failed` 一定带 id 与原因，界面必须显示，
 *   不允许只用一句「操作完成」盖住部分失败。
 */

export interface BatchFailure {
  id: number
  message: string
}

export interface BatchResult {
  ok: number
  failed: BatchFailure[]
}

/** 单批并发数：4 是「够快」与「别把后端连接池打满」的折中。 */
const CONCURRENCY = 4

export async function runBatch(
  ids: number[],
  run: (id: number) => Promise<unknown>,
  concurrency: number = CONCURRENCY,
): Promise<BatchResult> {
  const queue = [...ids]
  const failed: BatchFailure[] = []
  let ok = 0

  async function worker(): Promise<void> {
    for (;;) {
      const id = queue.shift()
      if (id === undefined) return
      try {
        await run(id)
        ok += 1
      } catch (e) {
        failed.push({
          id,
          message: e instanceof Error ? e.message : String(e ?? '未知错误'),
        })
      }
    }
  }

  await Promise.all(
    Array.from({ length: Math.min(concurrency, queue.length) }, () => worker()),
  )
  return { ok, failed }
}

/** 失败明细压成一句可读文案；数量多时只列前 3 条，避免提示框被撑爆。 */
export function failureSummary(failed: BatchFailure[]): string {
  const head = failed
    .slice(0, 3)
    .map((f) => `#${f.id}：${f.message}`)
    .join('；')
  return failed.length > 3 ? `${head}；另有 ${failed.length - 3} 条失败` : head
}
