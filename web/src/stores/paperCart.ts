import { computed, ref } from 'vue'
import { defineStore } from 'pinia'

export interface CartQuestion {
  id: number
  type: string
  typeLabel: string
  stemPreview: string
  courseId?: number
  score: number
}

const STORAGE_KEY = 'zf.paper_cart.v1'

const DEFAULT_SCORE: Record<string, number> = {
  SINGLE_CHOICE: 2,
  MULTIPLE_CHOICE: 3,
  TRUE_FALSE: 1,
  FILL_BLANK: 2,
  SHORT_ANSWER: 5,
  CALCULATION: 8,
  DRAWING: 10,
  ANALYSIS: 10,
}

function readStored(): CartQuestion[] {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return []
    const arr = JSON.parse(raw)
    return Array.isArray(arr) ? arr : []
  } catch {
    return []
  }
}

export const usePaperCartStore = defineStore('paperCart', () => {
  const items = ref<CartQuestion[]>(readStored())

  function persist() {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(items.value))
  }

  const idSet = computed(() => new Set(items.value.map((x) => x.id)))
  const count = computed(() => items.value.length)
  const totalScore = computed(() =>
    items.value.reduce((s, x) => s + Number(x.score || 0), 0),
  )

  const byType = computed(() => {
    const m = new Map<string, { label: string; count: number }>()
    for (const it of items.value) {
      const cur = m.get(it.type) ?? { label: it.typeLabel || it.type, count: 0 }
      cur.count += 1
      m.set(it.type, cur)
    }
    return [...m.values()]
  })

  function has(id: number): boolean {
    return idSet.value.has(id)
  }

  function add(q: Omit<CartQuestion, 'score'> & { score?: number }) {
    if (idSet.value.has(q.id)) return
    items.value.push({
      ...q,
      score: q.score ?? DEFAULT_SCORE[q.type] ?? 2,
    })
    persist()
  }

  function remove(id: number) {
    items.value = items.value.filter((x) => x.id !== id)
    persist()
  }

  function toggle(q: Omit<CartQuestion, 'score'> & { score?: number }): boolean {
    if (has(q.id)) {
      remove(q.id)
      return false
    }
    add(q)
    return true
  }

  function setScore(id: number, score: number) {
    const hit = items.value.find((x) => x.id === id)
    if (hit) {
      hit.score = Math.max(0.5, Number(score) || 1)
      persist()
    }
  }

  function clear() {
    items.value = []
    persist()
  }

  return {
    items,
    count,
    totalScore,
    byType,
    has,
    add,
    remove,
    toggle,
    setScore,
    clear,
  }
})
