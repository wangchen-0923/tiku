/**
 * 座位表状态（草稿 / 脏计数 / 冲突 / 保存）。
 *
 * ★★ 这里只有**一份**座位映射的真相：`draft`（`roster_id → seat_key`）。
 *    `slots`（有哪些位置）永远来自后端 —— 前端**不展开地址**。
 *    两套地址算法必然漂移，而漂移的后果是「屏幕上一套、导出另一套」，
 *    两边都不报错。
 *
 * ★★ 草稿是**内存态**，不进 localStorage：
 *    排座是一次连续操作，「昨天的没保存的座位」隔天恢复出来比重排更危险
 *    —— 桌子可能已经搬了。
 */

import { computed, ref, type Ref } from 'vue'
import { ElMessageBox } from 'element-plus'

import * as O from '@/api/org'
import { ApiError } from '@/api/http'

/** 拖拽落点：`slot` 是座位地址，`null` 表示拖回「未排座」。 */
export type DropTarget = string | null

export function useSeatmap(classroomId: Ref<number | null>) {
  const payload = ref<O.SeatmapPayload | null>(null)
  const loading = ref(false)
  const saving = ref(false)
  const error = ref('')

  /** 服务端已保存的映射（判断脏用） */
  const original = ref(new Map<number, string>())
  /** 当前草稿 */
  const draft = ref(new Map<number, string>())

  // ── 读取 ────────────────────────────────────────────────

  async function load(): Promise<void> {
    const id = classroomId.value
    if (id == null) return
    loading.value = true
    error.value = ''
    try {
      const data = await O.getSeatmap(id)
      applyPayload(data)
    } catch (e) {
      error.value = e instanceof Error ? e.message : '座位表加载失败'
      payload.value = null
      original.value = new Map()
      draft.value = new Map()
    } finally {
      loading.value = false
    }
  }

  function applyPayload(data: O.SeatmapPayload): void {
    payload.value = data
    const map = new Map<number, string>()
    for (const s of data.seats) map.set(s.student.roster_id, s.slot)
    for (const p of data.unplaced) map.set(p.roster_id, '')
    original.value = new Map(map)
    draft.value = new Map(map)
  }

  // ── 派生 ────────────────────────────────────────────────

  /** 全班在册的人（已排 + 未排），按学号序（后端给的序）。 */
  const people = computed<O.SeatPerson[]>(() => {
    const p = payload.value
    if (!p) return []
    return [...p.seats.map((s) => s.student), ...p.unplaced]
      .sort((a, b) => a.student_no.localeCompare(b.student_no))
  })

  const personById = computed(() => {
    const m = new Map<number, O.SeatPerson>()
    for (const p of people.value) m.set(p.roster_id, p)
    return m
  })

  /** 座位地址 → 人。渲染单元格时按 slot 查这张表。 */
  const occupant = computed(() => {
    const m = new Map<string, O.SeatPerson>()
    for (const p of people.value) {
      const key = draft.value.get(p.roster_id) || ''
      if (key) m.set(key, p)
    }
    return m
  })

  /** 坐标来源：只对「服务端推算出来的那些人」有值。 */
  const sourceById = computed(() => {
    const m = new Map<number, O.SeatSource>()
    for (const s of payload.value?.seats ?? []) m.set(s.student.roster_id, s.source)
    return m
  })

  /** 未排座（草稿态）：包括被拖走的和本来就没座的。 */
  const unplaced = computed<O.SeatPerson[]>(() =>
    people.value.filter((p) => !(draft.value.get(p.roster_id) || '')))

  const layout = computed<O.SeatLayout | null>(
    () => payload.value?.layout ?? null)

  /** 座位列数 —— ★ 只用于**算视觉列宽**，不用于算地址。 */
  const lanes = computed(() => {
    const l = layout.value
    return l ? l.groups * l.per : 0
  })

  const capacity = computed(() => {
    const l = layout.value
    return l ? l.rows * l.groups * l.per + l.side.l + l.side.r : 0
  })

  const seatedCount = computed(() => people.value.length - unplaced.value.length)

  /** 改动处数（不是布尔）—— 草稿条要写「3 处改动未保存」。 */
  const dirtyCount = computed(() => {
    let n = 0
    for (const p of people.value) {
      if ((draft.value.get(p.roster_id) || '')
          !== (original.value.get(p.roster_id) || '')) n += 1
    }
    return n
  })
  const dirty = computed(() => dirtyCount.value > 0)

  /** 同座两人（草稿态）。保存前就拦住，不给后端 409 的机会。 */
  const conflicts = computed(() => {
    const byKey = new Map<string, O.SeatPerson[]>()
    for (const p of people.value) {
      const k = draft.value.get(p.roster_id) || ''
      if (!k) continue
      const arr = byKey.get(k) ?? []
      arr.push(p)
      byKey.set(k, arr)
    }
    const out: Array<{ key: string; names: string[] }> = []
    for (const [key, list] of byKey) {
      if (list.length > 1) out.push({ key, names: list.map((x) => x.display_name) })
    }
    return out.sort((a, b) => a.key.localeCompare(b.key))
  })
  const canSave = computed(() => dirty.value && !saving.value && conflicts.value.length === 0)

  /** 有几人的坐标是**推算**出来的（不是老师排的）。 */
  const inferredCount = computed(() => {
    let n = 0
    for (const p of people.value) {
      const s = sourceById.value.get(p.roster_id)
      const key = draft.value.get(p.roster_id)
      if (key && s && s !== 'LAYOUT') n += 1
    }
    return n
  })

  const capacityGap = computed(() => {
    const active = people.value.length
    const cap = capacity.value
    return { active, cap, diff: cap - active }
  })

  // ── 拖拽 ────────────────────────────────────────────────

  /**
   * 把一个人放到某个座位。
   *
   * ★★ 落点有人的处理是**互换**，不是顶掉：
   *    老师的意图 99% 是「你俩换一下」。顶掉会让对方掉进未排座，
   *    而且**不报错** —— 她只是发现名单里多了一个人，不知道什么时候。
   */
  function place(rosterId: number, target: DropTarget): void {
    const next = new Map(draft.value)
    const from = next.get(rosterId) || ''
    if (!target) { next.set(rosterId, ''); draft.value = next; return }
    if (target === from) return

    const other = people.value.find(
      (p) => (next.get(p.roster_id) || '') === target)
    if (other) next.set(other.roster_id, from)   // from 为空 → 对方变未排座
    next.set(rosterId, target)
    draft.value = next
  }

  function resetDraft(): void {
    draft.value = new Map(original.value)
  }

  /** 切换班级 / 切走模式前调用。返回 `false` 表示用户选择了留下。 */
  async function confirmDiscard(): Promise<boolean> {
    if (!dirty.value) return true
    try {
      await ElMessageBox.confirm(
        `有 ${dirtyCount.value} 处座位改动还没保存。\n\n` +
        '离开后这些改动会丢弃，座位表与导出仍用**已保存**的座位。',
        '放弃未保存的改动？',
        { type: 'warning', confirmButtonText: '丢弃改动',
          cancelButtonText: '留下继续排' },
      )
      return true
    } catch {
      return false
    }
  }

  // ── 写 ──────────────────────────────────────────────────

  /** 提交用的全量映射：每个人都显式给地址，未排座给 `null`。 */
  function draftPayload(): Array<{ roster_id: number; seat_key: string | null }> {
    return people.value.map((p) => ({
      roster_id: p.roster_id,
      seat_key: draft.value.get(p.roster_id) || null,
    }))
  }

  async function save(): Promise<boolean> {
    const p = payload.value
    if (!p) return false
    if (conflicts.value.length) return false
    saving.value = true
    error.value = ''
    try {
      const data = await O.putSeatmap(p.classroom.id, {
        version: p.version,
        seats: draftPayload(),
      })
      applyPayload(data)
      return true
    } catch (e) {
      // ★ 三种失败要分开说。合成「保存失败」会让老师反复点保存。
      if (e instanceof ApiError) {
        if (e.code === 'ORG.SEATMAP_STALE') {
          error.value = `${e.message}（本次未写入，请刷新后重排）`
        } else if (e.code === 'ORG.SEAT_CONFLICT') {
          const extra = e.extra<{ conflicts?: Array<{ key: string; names: string[] }> }>(
            'conflicts')
          const first = extra?.conflicts?.[0]
          error.value = first
            ? `${first.key} 有两人：${first.names.join('、')}`
            : e.message
        } else if (e.code === 'ORG.SEAT_KEY_INVALID') {
          error.value = `${e.message}（排布可能已被改小）`
        } else {
          error.value = e.message
        }
      } else {
        error.value = e instanceof Error ? e.message : '保存失败'
      }
      return false
    } finally {
      saving.value = false
    }
  }

  /**
   * 应用新排布。
   *
   * ★★ 排布变更**立即落库**，不进草稿：改桌型/排数会作废一部分座位地址，
   *    若留在草稿里，界面得自己展开一套地址空间（第二套算法）。
   *    同时把当前草稿一起提交，避免「改排布把刚拖好的人冲掉」。
   */
  async function applyLayout(next: O.SeatLayout): Promise<{
    ok: boolean
    cleared: Array<{ roster_id: number; name: string; old_key: string }>
  }> {
    const p = payload.value
    if (!p) return { ok: false, cleared: [] }
    saving.value = true
    error.value = ''
    // 先记下「现在有座的人」，改完再比 —— 之后 people 已经换成新响应了
    const before = people.value
      .map((x) => ({
        roster_id: x.roster_id,
        name: x.display_name,
        old_key: draft.value.get(x.roster_id) || '',
      }))
      .filter((x) => x.old_key)
    try {
      const data = await O.putSeatmap(p.classroom.id, {
        version: p.version,
        layout: next,
        seats: draftPayload(),
      })
      applyPayload(data)
      // 服务端保存接口的 `cleared` 明细不回传（那是服务层返回值），
      // 这里用「原本有座、现在没座」对比得出，不假装知道更多。
      const cleared = before.filter((x) => !(draft.value.get(x.roster_id) || ''))
      return { ok: true, cleared }
    } catch (e) {
      error.value = e instanceof Error ? e.message : '排布保存失败'
      return { ok: false, cleared: [] }
    } finally {
      saving.value = false
    }
  }

  /**
   * 一键排座 → 落成**草稿**（不直接落库）。
   *
   * ★ 服务端 `dry_run=true` 只算不写，老师能看见结果、能反悔，
   *   确认后再点保存。直接落库的话，「点错了」就得靠撤销 —— 而撤销更贵。
   */
  async function autoSeat(opts: {
    order?: 'row' | 'col'
    includeSide?: boolean
    keepPinned?: boolean
  } = {}): Promise<{ ok: boolean; unplaced: number }> {
    const p = payload.value
    if (!p) return { ok: false, unplaced: 0 }
    saving.value = true
    error.value = ''
    try {
      const res = await O.autoSeatmap(p.classroom.id, {
        order: opts.order ?? null,
        include_side: opts.includeSide ?? false,
        keep_pinned: opts.keepPinned ?? false,
        dry_run: true,
      })
      const next = new Map<number, string>()
      for (const s of res.seats) next.set(s.roster_id, s.seat_key)
      for (const rid of res.unplaced) next.set(rid, '')
      // 保持「没参与排座的人」原样（已转出的人本就不在 people 里）
      for (const person of people.value) {
        if (!next.has(person.roster_id)) {
          next.set(person.roster_id, draft.value.get(person.roster_id) || '')
        }
      }
      draft.value = next
      return { ok: true, unplaced: res.unplaced.length }
    } catch (e) {
      error.value = e instanceof Error ? e.message : '排座失败'
      return { ok: false, unplaced: 0 }
    } finally {
      saving.value = false
    }
  }

  return {
    payload, loading, saving, error,
    /** ★ 草稿映射本身（`roster_id → seat_key`）。只读用，不要直接改。 */
    draft,
    people, personById, occupant, sourceById, unplaced,
    layout, lanes, capacity, capacityGap,
    seatedCount, dirty, dirtyCount, conflicts, canSave, inferredCount,
    load, place, resetDraft, confirmDiscard, save, applyLayout, autoSeat,
  }
}
