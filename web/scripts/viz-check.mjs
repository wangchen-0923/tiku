import assert from 'node:assert/strict'
import {
  computeBarRatios,
  computeLineGeometry,
  computeSparklineGeometry,
  parseWatchTrendValues,
} from '../src/components/viz/vizMath.ts'

// 1. LineChart: 空数组 & 全 null -> status === 'empty'
const emptyRes = computeLineGeometry([], { width: 640, height: 156 })
assert.equal(emptyRes.status, 'empty')
assert.equal(emptyRes.points.length, 0)

const allNullRes = computeLineGeometry(
  [
    { label: '01', value: null },
    { label: '02', value: Number.NaN },
  ],
  { width: 640, height: 156 },
)
assert.equal(allNullRes.status, 'empty')

// 2. LineChart: 单点 -> status === 'single'，不连线且坐标有限
const singleRes = computeLineGeometry(
  [
    { label: '01', value: null },
    { label: '02', value: 72 },
  ],
  { width: 640, height: 156 },
)
assert.equal(singleRes.status, 'single')
assert.equal(singleRes.points.length, 1)
assert.equal(singleRes.points[0].rawIndex, 1)
assert.ok(Number.isFinite(singleRes.points[0].x) && Number.isFinite(singleRes.points[0].y))
assert.equal(singleRes.polyline, '')

// 3. LineChart: 全相同值（含全 0 与全 50）-> 不得出现 NaN
for (const sameVal of [0, 50, -10]) {
  const sameRes = computeLineGeometry(
    [
      { label: 'A', value: sameVal },
      { label: 'B', value: sameVal },
      { label: 'C', value: sameVal },
    ],
    { width: 640, height: 156 },
  )
  assert.equal(sameRes.status, 'series')
  assert.equal(sameRes.points.length, 3)
  for (const pt of sameRes.points) {
    assert.ok(Number.isFinite(pt.x) && Number.isFinite(pt.y), `NaN on sameVal=${sameVal}`)
  }
  assert.equal(sameRes.points[0].y, sameRes.points[1].y)
  assert.equal(sameRes.points[1].y, sameRes.points[2].y)
}

// 4. LineChart: 极大值 & 缺失点过滤（null 不当成 0）
const hugeRes = computeLineGeometry(
  [
    { label: 'A', value: 10 },
    { label: 'B', value: null },
    { label: 'C', value: 1_000_000_000 },
  ],
  { width: 640, height: 156, padT: 20, padB: 20 },
)
assert.equal(hugeRes.status, 'series')
assert.equal(hugeRes.points.length, 2)
assert.equal(hugeRes.points[0].rawIndex, 0)
assert.equal(hugeRes.points[1].rawIndex, 2)
assert.ok(hugeRes.points[1].y >= 20 && hugeRes.points[1].y <= 136)
assert.ok(hugeRes.points[0].y > hugeRes.points[1].y)

// 5. Sparkline 边界
assert.equal(computeSparklineGeometry([]).status, 'insufficient')
assert.equal(computeSparklineGeometry([null, 42]).status, 'insufficient')
const sparkSame = computeSparklineGeometry([60, 60, 60], 72, 22)
assert.equal(sparkSame.status, 'series')
assert.equal(sparkSame.lastPoint?.y, 11)
const sparkHuge = computeSparklineGeometry([0, 1e8], 72, 22, 2)
assert.equal(sparkHuge.status, 'series')
assert.equal(sparkHuge.lastPoint?.y, 2)

// 6. BarList 边界
assert.deepEqual(computeBarRatios([]), [])
assert.deepEqual(computeBarRatios([{ value: null }, { value: 50 }, { value: 100 }]), [
  null,
  0.5,
  1,
])
assert.deepEqual(computeBarRatios([{ value: 0 }, { value: 0 }]), [0, 0])
assert.deepEqual(computeBarRatios([{ value: 1e12 }, { value: 5e11 }]), [1, 0.5])

// 7. WatchItem 趋势文本解析
assert.deepEqual(parseWatchTrendValues('45% · 53%'), [45, 53])
assert.deepEqual(parseWatchTrendValues('第 12 → 15 → 19 名'), [-12, -15, -19])
assert.deepEqual(parseWatchTrendValues('仅 1 次'), [])

console.log('[OK] viz-check: 所有边界用例断言通过 (empty / single / identical / extreme / null)')
