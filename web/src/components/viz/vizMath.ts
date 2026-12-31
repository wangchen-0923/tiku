export interface LinePointInput {
  key?: string | number
  label: string
  value: number | null
  meta?: string
  active?: boolean
}

export interface ComputedLinePoint {
  rawIndex: number
  key: string | number
  label: string
  value: number
  meta?: string
  active: boolean
  x: number
  y: number
}

export interface LineGeometryResult {
  status: 'empty' | 'single' | 'series'
  points: ComputedLinePoint[]
  polyline: string
  areaPath: string
  yTicks: Array<{ value: number; y: number }>
  minY: number
  maxY: number
}

export function computeLineGeometry(
  data: LinePointInput[],
  opts: {
    width: number
    height: number
    padL?: number
    padR?: number
    padT?: number
    padB?: number
    domain?: [number, number]
  },
): LineGeometryResult {
  const padL = opts.padL ?? 40
  const padR = opts.padR ?? 20
  const padT = opts.padT ?? 20
  const padB = opts.padB ?? 24
  const plotW = Math.max(1, opts.width - padL - padR)
  const plotH = Math.max(1, opts.height - padT - padB)

  const valid = data
    .map((d, idx) => ({ d, idx }))
    .filter(
      (item): item is { d: LinePointInput & { value: number }; idx: number } =>
        item.d.value !== null && Number.isFinite(item.d.value),
    )

  if (valid.length === 0) {
    return {
      status: 'empty',
      points: [],
      polyline: '',
      areaPath: '',
      yTicks: [],
      minY: 0,
      maxY: 0,
    }
  }

  const values = valid.map((v) => v.d.value)
  let minVal = Math.min(...values)
  let maxVal = Math.max(...values)

  if (opts.domain && opts.domain[1] > opts.domain[0]) {
    minVal = opts.domain[0]
    maxVal = opts.domain[1]
  } else if (minVal === maxVal) {
    const pad = Math.max(1, Math.abs(minVal) * 0.1)
    minVal = minVal - pad
    maxVal = maxVal + pad
  } else {
    const rawSpan = maxVal - minVal
    const nextMin = minVal >= 0 ? Math.max(0, minVal - rawSpan * 0.1) : minVal - rawSpan * 0.1
    const nextMax = maxVal + rawSpan * 0.1
    minVal = nextMin
    maxVal = nextMax
  }

  const span = Math.max(1e-9, maxVal - minVal)
  const mapY = (val: number): number => {
    const clamped = Math.min(maxVal, Math.max(minVal, val))
    const ratio = (clamped - minVal) / span
    return Math.round((padT + (1 - ratio) * plotH) * 10) / 10
  }

  const yTicks = [minVal, (minVal + maxVal) / 2, maxVal].map((v) => ({
    value: v,
    y: mapY(v),
  }))

  if (valid.length === 1) {
    const item = valid[0]
    const cx = Math.round((padL + plotW / 2) * 10) / 10
    const cy = mapY(item.d.value)
    const pt: ComputedLinePoint = {
      rawIndex: item.idx,
      key: item.d.key ?? item.idx,
      label: item.d.label,
      value: item.d.value,
      meta: item.d.meta,
      active: Boolean(item.d.active),
      x: cx,
      y: cy,
    }
    return {
      status: 'single',
      points: [pt],
      polyline: '',
      areaPath: '',
      yTicks,
      minY: minVal,
      maxY: maxVal,
    }
  }

  const points: ComputedLinePoint[] = valid.map((item, i) => {
    const x = Math.round((padL + (i / (valid.length - 1)) * plotW) * 10) / 10
    const y = mapY(item.d.value)
    return {
      rawIndex: item.idx,
      key: item.d.key ?? item.idx,
      label: item.d.label,
      value: item.d.value,
      meta: item.d.meta,
      active: Boolean(item.d.active),
      x,
      y,
    }
  })

  const polyline = points.map((p) => `${p.x},${p.y}`).join(' ')
  const baseY = Math.round((padT + plotH) * 10) / 10
  const areaPath =
    `M ${points[0].x},${baseY} ` +
    points.map((p) => `L ${p.x},${p.y}`).join(' ') +
    ` L ${points[points.length - 1].x},${baseY} Z`

  return {
    status: 'series',
    points,
    polyline,
    areaPath,
    yTicks,
    minY: minVal,
    maxY: maxVal,
  }
}

export interface SparklineGeometryResult {
  status: 'insufficient' | 'series'
  polyline: string
  lastPoint: { x: number; y: number } | null
}

export function computeSparklineGeometry(
  values: Array<number | null>,
  width = 72,
  height = 22,
  pad = 2,
): SparklineGeometryResult {
  const valid = values.filter((v): v is number => v !== null && Number.isFinite(v))
  if (valid.length < 2) {
    return { status: 'insufficient', polyline: '', lastPoint: null }
  }
  const plotW = Math.max(1, width - pad * 2)
  const plotH = Math.max(1, height - pad * 2)
  const minVal = Math.min(...valid)
  const maxVal = Math.max(...valid)
  const span = maxVal - minVal

  const pts = valid.map((v, i) => {
    const x = Math.round((pad + (i / (valid.length - 1)) * plotW) * 10) / 10
    const y =
      span === 0
        ? Math.round((pad + plotH / 2) * 10) / 10
        : Math.round((pad + (1 - (v - minVal) / span) * plotH) * 10) / 10
    return { x, y }
  })

  return {
    status: 'series',
    polyline: pts.map((p) => `${p.x},${p.y}`).join(' '),
    lastPoint: pts[pts.length - 1],
  }
}

export function computeBarRatios(
  items: Array<{ value: number | null; max?: number }>,
  globalMax?: number,
): Array<number | null> {
  if (!items.length) return []
  const validPositives = items
    .map((it) => it.value)
    .filter((v): v is number => v !== null && Number.isFinite(v) && v > 0)
  const fallbackMax = validPositives.length ? Math.max(...validPositives) : 1
  const baseMax =
    globalMax !== undefined && Number.isFinite(globalMax) && globalMax > 0
      ? globalMax
      : fallbackMax

  return items.map((it) => {
    if (it.value === null || !Number.isFinite(it.value)) return null
    const denom =
      it.max !== undefined && Number.isFinite(it.max) && it.max > 0 ? it.max : baseMax
    const ratio = it.value / denom
    return Math.min(1, Math.max(0, ratio))
  })
}

export function parseWatchTrendValues(detail: string): number[] {
  if (!detail) return []
  const matches = detail.match(/-?\d+(?:\.\d+)?/g)
  if (!matches) return []
  const nums = matches.map(Number).filter((n) => Number.isFinite(n))
  if (nums.length < 2) return []
  // 若为排名走势（如「第 12 → 15 → 19 名」），名次数字越大越退步，取负以保持向上=进步、向下=退步
  if (detail.includes('名') && !detail.includes('%')) {
    return nums.map((n) => -n)
  }
  return nums
}
