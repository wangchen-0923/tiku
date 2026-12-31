<script setup lang="ts">
/**
 * 学生端个人知识图谱（同款深空星图 · 只读纯享版）。
 *
 * 复用 `X-Student-Token` 仅展示本人掌握度星核、薄弱点快捷定位、
 * 前置依赖溯源链及权威 ACTIVE 知识卡复习区。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { Graph, NodeEvent, type GraphData } from '@antv/g6'

import * as SP from '@/api/studentPractice'
import MathText from '@/components/MathText.vue'

const props = defineProps<{
  pendingCount: number
}>()

const emit = defineEmits<{
  (e: 'go-practices'): void
}>()

const containerRef = ref<HTMLElement | null>(null)
let graph: Graph | null = null
let resizeObserver: ResizeObserver | null = null
let renderSeq = 0

const courses = ref<SP.StudentGraphCourse[]>([])
const courseId = ref<number | undefined>(undefined)
const graphData = ref<SP.StudentCourseGraphData | null>(null)
const loading = ref(false)
const layoutMode = ref<'force' | 'dagre'>('force')
const groupBy = ref<'none' | 'chapter'>('none')
const themeMode = ref<'dark' | 'light'>('dark')
const onlyConnected = ref(true)

const selectedNodeId = ref<number | null>(null)
const traceLoading = ref(false)
const traceResult = ref<SP.StudentTraceWeakResult | null>(null)

const isDark = computed(() => themeMode.value === 'dark')
const isDonut = computed(() => layoutMode.value === 'force' && groupBy.value === 'none')

const filteredEdges = computed(() => graphData.value?.edges ?? [])

const filteredNodes = computed(() => {
  const all = graphData.value?.nodes ?? []
  if (!onlyConnected.value || filteredEdges.value.length === 0) return all
  const connected = new Set<number>()
  for (const e of filteredEdges.value) {
    connected.add(e.from_node_id)
    connected.add(e.to_node_id)
  }
  return all.filter((n) => connected.has(n.id))
})

const weakNodes = computed(() =>
  (graphData.value?.nodes ?? []).filter((n) => n.mastery_level === 'WEAK').slice(0, 6),
)

const nodeDegreeMap = computed(() => {
  const deg = new Map<number, number>()
  for (const e of filteredEdges.value) {
    deg.set(e.from_node_id, (deg.get(e.from_node_id) ?? 0) + 1)
    deg.set(e.to_node_id, (deg.get(e.to_node_id) ?? 0) + 1)
  }
  return deg
})

function masteryVisual(n: SP.StudentGraphNode) {
  const dark = isDark.value
  const pct = n.mastery != null ? Math.round(n.mastery * 100) : null
  if (n.mastery_level === 'MASTERED') {
    return {
      fill: dark ? '#0b221e' : '#ecfdf5',
      stroke: '#10b981',
      text: dark ? '#d1fae5' : '#065f46',
      badgeText: pct != null ? `${pct}%` : '已掌握',
      badgeFill: '#059669',
      ratio: n.mastery ?? 0.9,
    }
  }
  if (n.mastery_level === 'LEARNING') {
    return {
      fill: dark ? '#241a08' : '#fffbeb',
      stroke: '#f59e0b',
      text: dark ? '#fef3c7' : '#92400e',
      badgeText: pct != null ? `${pct}%` : '巩固中',
      badgeFill: '#d97706',
      ratio: n.mastery ?? 0.68,
    }
  }
  if (n.mastery_level === 'WEAK') {
    return {
      fill: dark ? '#280f18' : '#fef2f2',
      stroke: '#f43f5e',
      text: dark ? '#ffe4e6' : '#991b1b',
      badgeText: pct != null ? `${pct}%` : '薄弱',
      badgeFill: '#e11d48',
      ratio: Math.max(n.mastery ?? 0.25, 0.12),
    }
  }
  return {
    fill: dark ? '#11192c' : '#f8fafc',
    stroke: dark ? '#475569' : '#cbd5e1',
    text: dark ? '#94a3b8' : '#475569',
    badgeText: '未测',
    badgeFill: dark ? '#334155' : '#94a3b8',
    ratio: 0,
  }
}

function buildG6Data(): GraphData {
  const dark = isDark.value
  const donut = isDonut.value

  const nodes = filteredNodes.value.map((n) => {
    const c = masteryVisual(n)
    const shortName = n.name.length > 11 ? `${n.name.slice(0, 11)}…` : n.name
    const deg = nodeDegreeMap.value.get(n.id) ?? 0
    const combo = groupBy.value === 'chapter' && n.chapter_id ? `c_ch_${n.chapter_id}` : undefined

    if (donut) {
      const size = Math.min(42, Math.max(26, 26 + deg * 2.2))
      const remain = Math.max(0, 1 - c.ratio)
      return {
        id: `n_${n.id}`,
        data: { rawId: n.id, name: n.name },
        style: {
          size,
          innerR: '58%',
          fill: dark ? '#0b1326' : '#ffffff',
          stroke: c.stroke,
          lineWidth: n.id === selectedNodeId.value ? 2.4 : 1.3,
          donuts: c.ratio > 0 ? [c.ratio, remain] : [0.001, 0.999],
          donutPalette: [c.stroke, dark ? '#1e293b' : '#e2e8f0'],
          halo: true,
          haloStroke: c.stroke,
          haloLineWidth: n.id === selectedNodeId.value ? 7 : 4,
          haloOpacity: n.id === selectedNodeId.value ? 0.36 : 0.16,
          labelText: shortName,
          labelFill: dark ? '#e2e8f0' : '#0f172a',
          labelFontSize: 10,
          labelFontWeight: 500,
          labelPlacement: 'bottom' as const,
          labelOffsetY: 4,
          labelBackground: true,
          labelBackgroundFill: dark ? 'rgba(15, 23, 42, 0.78)' : 'rgba(255, 255, 255, 0.88)',
          labelBackgroundRadius: 5,
          labelPadding: [2, 5] as [number, number],
        },
      }
    }

    const sub = n.mastery != null ? `掌握 ${Math.round(n.mastery * 100)}%` : '未测'
    return {
      id: `n_${n.id}`,
      ...(combo ? { combo } : {}),
      data: { rawId: n.id, name: n.name },
      style: {
        size: [176, 54] as [number, number],
        radius: 12,
        fill: c.fill,
        stroke: c.stroke,
        lineWidth: n.id === selectedNodeId.value ? 2.8 : 1.5,
        shadowColor: c.stroke,
        shadowBlur: n.id === selectedNodeId.value ? 18 : 8,
        shadowOpacity: dark ? 0.42 : 0.18,
        labelText: `${shortName}\n${sub}`,
        labelFill: c.text,
        labelFontSize: 11.5,
        labelFontWeight: 500,
        labelLineHeight: 16,
        labelPlacement: 'center' as const,
        badges: [
          {
            text: c.badgeText,
            placement: 'right-top' as const,
            fill: '#ffffff',
            backgroundFill: c.badgeFill,
            fontSize: 9.5,
            padding: [2, 5] as [number, number],
            radius: 6,
            offsetX: -6,
            offsetY: 6,
          },
        ],
      },
    }
  })

  const edges = filteredEdges.value.map((e) => {
    const isPre = e.relation === 'PREREQUISITE'
    return {
      id: `e_${e.id}`,
      source: `n_${e.from_node_id}`,
      target: `n_${e.to_node_id}`,
      style: {
        stroke: isPre ? (dark ? '#38bdf8' : '#2563eb') : (dark ? '#64748b' : '#94a3b8'),
        lineWidth: isPre ? 1.8 : 1.3,
        lineDash: isPre ? undefined : [5, 4],
        endArrow: isPre,
        endArrowSize: 7,
        opacity: dark ? 0.78 : 0.85,
      },
    }
  })

  const combos: Array<{ id: string; style?: Record<string, unknown> }> = []
  if (groupBy.value === 'chapter') {
    const seen = new Map<string, string>()
    for (const n of filteredNodes.value) {
      if (n.chapter_id && !seen.has(`c_ch_${n.chapter_id}`)) {
        seen.set(`c_ch_${n.chapter_id}`, n.chapter_name || '未分章')
      }
    }
    for (const [cid, title] of seen.entries()) {
      combos.push({
        id: cid,
        style: {
          labelText: title.length > 14 ? `${title.slice(0, 14)}…` : title,
          labelFill: dark ? '#cbd5e1' : '#334155',
          labelFontSize: 12,
          labelFontWeight: 600,
          labelPlacement: 'top' as const,
          labelOffsetY: -6,
        },
      })
    }
  }

  return combos.length ? { nodes, edges, combos } : { nodes, edges }
}

async function renderGraph() {
  if (!containerRef.value) return
  const seq = ++renderSeq
  const data = buildG6Data()
  const dark = isDark.value
  const donut = isDonut.value
  if (graph) {
    graph.destroy()
    graph = null
  }
  if (seq !== renderSeq) return

  graph = new Graph({
    container: containerRef.value,
    autoFit: 'view',
    padding: [36, 32, 52, 32],
    data,
    layout: groupBy.value === 'chapter'
      ? { type: 'combo-combined', comboPadding: 24, spacing: 40 }
      : layoutMode.value === 'force'
        ? { type: 'force', preventOverlap: true, nodeSize: 78, linkDistance: 138 }
        : { type: 'dagre', rankdir: 'LR', nodesep: 28, ranksep: 72 },
    node: {
      type: donut ? 'donut' : 'rect',
      state: {
        dim: { opacity: 0.14 },
        trace: {
          stroke: '#f43f5e',
          lineWidth: 3.2,
          halo: true,
          haloStroke: '#f43f5e',
          haloLineWidth: 12,
          haloOpacity: 0.42,
          shadowColor: '#f43f5e',
          shadowBlur: 18,
        },
      },
    },
    edge: {
      type: donut ? 'cubic' : 'cubic-horizontal',
      state: {
        dim: { opacity: 0.1 },
        trace: {
          stroke: '#f43f5e',
          lineWidth: 3.2,
          lineDash: [8, 4],
          halo: true,
          haloStroke: '#f43f5e',
          haloLineWidth: 8,
          haloOpacity: 0.38,
          opacity: 1,
        },
      },
    },
    combo: {
      type: 'rect',
      style: {
        radius: 14,
        padding: [24, 18, 18, 18],
        fill: dark ? 'rgba(30, 41, 59, 0.34)' : 'rgba(241, 245, 249, 0.72)',
        stroke: dark ? 'rgba(56, 189, 248, 0.32)' : 'rgba(100, 116, 139, 0.38)',
        lineWidth: 1.4,
        lineDash: [6, 4],
        collapsedSize: [156, 44],
        collapsedMarker: true,
      },
    },
    behaviors: groupBy.value === 'chapter'
      ? ['drag-canvas', 'zoom-canvas', 'drag-element', 'collapse-expand']
      : ['drag-canvas', 'zoom-canvas', 'drag-element'],
  })

  graph.on(NodeEvent.CLICK, (evt) => {
    const target = (evt as unknown as { target?: { id?: string } })?.target
    const gid = String(target?.id || '')
    if (!gid.startsWith('n_')) return
    const nid = Number(gid.slice(2))
    void selectAndTrace(nid)
  })

  await graph.render()
  if (seq !== renderSeq) return
  await graph.fitView()
}

async function selectAndTrace(nodeId: number) {
  selectedNodeId.value = nodeId
  traceLoading.value = true
  try {
    const res = await SP.traceStudentNodeWeak(nodeId, 3)
    traceResult.value = res
    if (graph) {
      const nSet = new Set(res.node_ids.map((id) => `n_${id}`))
      const eSet = new Set(res.edge_ids.map((id) => `e_${id}`))
      const states: Record<string, string[]> = {}
      for (const n of filteredNodes.value) {
        const id = `n_${n.id}`
        states[id] = nSet.has(id) ? ['trace'] : ['dim']
      }
      for (const e of filteredEdges.value) {
        const id = `e_${e.id}`
        states[id] = eSet.has(id) ? ['trace'] : ['dim']
      }
      await graph.setElementState(states, false)
    }
  } catch (e) {
    ElMessage.error((e as Error).message || '前置溯源失败')
  } finally {
    traceLoading.value = false
  }
}

async function loadCourses() {
  try {
    const res = await SP.listStudentGraphCourses()
    courses.value = res.items
    if (!courseId.value && courses.value.length) {
      courseId.value = courses.value[0].id
    }
  } catch (e) {
    ElMessage.error((e as Error).message || '获取课程列表失败')
  }
}

async function loadCourseGraph() {
  if (!courseId.value) return
  loading.value = true
  selectedNodeId.value = null
  traceResult.value = null
  try {
    graphData.value = await SP.getStudentCourseGraph(courseId.value)
  } catch (e) {
    ElMessage.error((e as Error).message || '加载个人图谱失败')
    return
  } finally {
    loading.value = false
  }
  await nextTick()
  await renderGraph()
  const firstTarget = weakNodes.value[0] ?? filteredNodes.value[0]
  if (firstTarget) {
    void selectAndTrace(firstTarget.id)
  }
}

const pct = (v: number | null) => (v == null ? '未测' : `${Math.round(v * 100)}%`)

onMounted(async () => {
  await loadCourses()
  if (containerRef.value) {
    resizeObserver = new ResizeObserver(() => {
      if (graph && containerRef.value) {
        graph.setSize(containerRef.value.clientWidth, containerRef.value.clientHeight)
      }
    })
    resizeObserver.observe(containerRef.value)
  }
})

onBeforeUnmount(() => {
  resizeObserver?.disconnect()
  graph?.destroy()
  graph = null
})

watch(courseId, () => {
  void loadCourseGraph()
})
watch([layoutMode, groupBy, themeMode, onlyConnected], () => {
  if (graphData.value) {
    void renderGraph()
  }
})
</script>

<template>
  <div class="sg-wrap">
    <!-- 顶部控制与个人掌握概览 -->
    <header class="sg-bar">
      <el-select v-model="courseId" size="small" style="width: 180px" placeholder="选择课程">
        <el-option v-for="c in courses" :key="c.id" :label="c.name" :value="c.id" />
      </el-select>

      <div v-if="graphData" class="sg-stats">
        <span class="pill ok">已掌握 {{ graphData.stats.mastered_count }}</span>
        <span class="pill warn">巩固中 {{ graphData.stats.learning_count }}</span>
        <span class="pill err">薄弱 {{ graphData.stats.weak_count }}</span>
        <span class="pill muted">未测 {{ graphData.stats.untested_count }}</span>
      </div>

      <span class="grow" />
      <el-radio-group v-model="layoutMode" size="small">
        <el-radio-button value="force">星网</el-radio-button>
        <el-radio-button value="dagre">分层</el-radio-button>
      </el-radio-group>
      <el-radio-group v-model="groupBy" size="small">
        <el-radio-button value="none">全图</el-radio-button>
        <el-radio-button value="chapter">按章</el-radio-button>
      </el-radio-group>
      <el-button size="small" @click="themeMode = isDark ? 'light' : 'dark'">
        {{ isDark ? '亮色' : '星图' }}
      </el-button>
    </header>

    <!-- 薄弱点快捷定位条 -->
    <div v-if="weakNodes.length" class="sg-weak-bar">
      <span class="sg-weak-label">薄弱点定位：</span>
      <button
        v-for="wn in weakNodes"
        :key="wn.id"
        class="weak-pill"
        :class="{ active: selectedNodeId === wn.id }"
        @click="selectAndTrace(wn.id)"
      >
        {{ wn.name }} ({{ pct(wn.mastery) }})
      </button>
    </div>

    <!-- 主体：左星图 + 右诊断卡片 -->
    <div class="sg-main">
      <div v-loading="loading" class="sg-stage" :class="{ dark: isDark }">
        <div ref="containerRef" class="sg-canvas" />
        <footer class="sg-legend" :class="{ dark: isDark }">
          <span class="leg"><i class="dot mastered" /> 已掌握≥80%</span>
          <span class="leg"><i class="dot learning" /> 巩固60~80%</span>
          <span class="leg"><i class="dot weak" /> 薄弱&lt;60%</span>
          <span class="leg"><i class="dot untested" /> 未测</span>
        </footer>
      </div>

      <aside class="sg-side" v-loading="traceLoading">
        <template v-if="traceResult">
          <section class="side-block">
            <div class="side-title">前置掌握度溯源链</div>
            <div class="chain-list">
              <div
                v-for="(cn, idx) in traceResult.ordered_chain"
                :key="cn.id"
                class="chain-item"
                :class="[cn.mastery_level.toLowerCase(), { target: cn.is_target }]"
                @click="selectAndTrace(cn.id)"
              >
                <span class="cidx">{{ idx + 1 }}</span>
                <span class="cname">{{ cn.name }}</span>
                <span class="cpct">{{ pct(cn.mastery) }}</span>
              </div>
            </div>
          </section>

          <section class="side-block">
            <div class="side-title">权威知识卡复习</div>
            <template v-if="traceResult.cards.length">
              <div v-for="card in traceResult.cards" :key="card.id" class="rev-card">
                <div class="rev-card__title">{{ card.title }}</div>
                <MathText tag="div" class="rev-card__body" :source="card.content" />
              </div>
            </template>
            <div v-else class="empty-tip">该知识点暂无已发布复习卡</div>
          </section>

          <el-button
            v-if="props.pendingCount > 0"
            type="primary"
            style="width: 100%"
            @click="emit('go-practices')"
          >
            有 {{ props.pendingCount }} 份待完成练习 → 去完成
          </el-button>
        </template>
        <div v-else class="empty-tip">点击图谱中任意知识点，查看前置薄弱溯源与复习要点</div>
      </aside>
    </div>
  </div>
</template>

<style scoped>
.sg-wrap { display: flex; flex-direction: column; gap: 10px; }
.sg-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.sg-stats { display: flex; flex-wrap: wrap; gap: 6px; font-size: 12px; }
.pill { padding: 2px 8px; border-radius: 999px; font-weight: 500; }
.pill.ok { background: #ecfdf5; color: #059669; }
.pill.warn { background: #fffbeb; color: #d97706; }
.pill.err { background: #fef2f2; color: #e11d48; }
.pill.muted { background: #f1f5f9; color: #64748b; }
.grow { flex: 1; }

.sg-weak-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; padding: 6px 10px; border-radius: 8px; background: #fef2f2; border: 1px solid #fecdd3; }
.sg-weak-label { font-size: 12px; font-weight: 600; color: #be123c; }
.weak-pill {
  padding: 2px 9px; border-radius: 999px; border: 1px solid #fda4af; background: #fff;
  color: #be123c; font-size: 12px; cursor: pointer;
}
.weak-pill.active { background: #e11d48; color: #fff; border-color: #e11d48; }

.sg-main { display: grid; grid-template-columns: minmax(0, 1.55fr) minmax(290px, 1fr); gap: 12px; min-height: 520px; }
@media (max-width: 900px) {
  .sg-main { grid-template-columns: 1fr; }
}
.sg-stage { position: relative; border-radius: 12px; overflow: hidden; border: 1px solid var(--zf-border); min-height: 480px; display: flex; }
.sg-canvas {
  flex: 1; width: 100%; height: 100%;
  background: radial-gradient(#cbd5e1 1px, transparent 1px), #f8fafc;
  background-size: 24px 24px, 100% 100%;
}
.sg-stage.dark .sg-canvas {
  background:
    radial-gradient(circle at 50% 42%, rgba(56, 189, 248, 0.14), transparent 58%),
    radial-gradient(rgba(148, 163, 184, 0.18) 1px, transparent 1px),
    linear-gradient(145deg, #070d1b 0%, #0d1526 55%, #0a1020 100%);
  background-size: 100% 100%, 24px 24px, 100% 100%;
}
.sg-legend {
  position: absolute; left: 10px; bottom: 10px; z-index: 10;
  display: inline-flex; gap: 10px; padding: 4px 10px; border-radius: 999px;
  background: rgba(255, 255, 255, 0.88); font-size: 11px; color: #475569;
}
.sg-legend.dark { background: rgba(11, 18, 34, 0.8); color: #cbd5e1; border: 1px solid rgba(56, 189, 248, 0.22); }
.leg { display: inline-flex; align-items: center; gap: 4px; }
.dot { width: 8px; height: 8px; border-radius: 50%; display: inline-block; }
.dot.mastered { background: #10b981; }
.dot.learning { background: #f59e0b; }
.dot.weak { background: #f43f5e; }
.dot.untested { background: #64748b; }

.sg-side {
  display: flex; flex-direction: column; gap: 12px;
  background: var(--zf-bg-surface); border: 1px solid var(--zf-border);
  border-radius: 12px; padding: 12px; max-height: 540px; overflow: auto;
}
.side-block { display: flex; flex-direction: column; gap: 8px; }
.side-title { font-size: 13px; font-weight: 600; color: var(--zf-text-primary); }
.chain-list { display: flex; flex-direction: column; gap: 6px; }
.chain-item {
  display: flex; align-items: center; gap: 8px; padding: 6px 10px;
  border-radius: 8px; border: 1px solid var(--zf-border); font-size: 12.5px; cursor: pointer;
}
.chain-item.weak { border-color: #fda4af; background: #fff1f2; color: #be123c; }
.chain-item.learning { border-color: #fcd34d; background: #fffbeb; color: #b45309; }
.chain-item.mastered { border-color: #6ee7b7; background: #ecfdf5; color: #047857; }
.chain-item.target { font-weight: 600; box-shadow: 0 0 0 1px currentColor; }
.cidx { width: 18px; height: 18px; border-radius: 50%; background: rgba(0, 0, 0, 0.08); display: inline-flex; align-items: center; justify-content: center; font-size: 11px; }
.cname { flex: 1; }
.cpct { font-variant-numeric: tabular-nums; font-weight: 600; }

.rev-card { padding: 10px; border-radius: 8px; border: 1px solid var(--zf-border); background: var(--zf-bg-subtle); }
.rev-card__title { font-size: 12.5px; font-weight: 600; margin-bottom: 4px; color: var(--zf-text-primary); }
.rev-card__body { font-size: 12.5px; line-height: 1.65; color: var(--zf-text-secondary); white-space: pre-wrap; }
.empty-tip { text-align: center; color: var(--zf-text-tertiary); font-size: 12.5px; padding: 24px 8px; }
</style>
