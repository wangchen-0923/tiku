<script setup lang="ts">
/**
 * 课程知识图谱画布（AntV G6 v5 · 旗舰星图版）。
 *
 * 特性：
 *   - 双主题沉浸画布：深空星图（默认） / 明净亮色，配悬浮毛玻璃控制岛
 *   - 双形态节点：
 *       · 星网关联（无分组）→ Donut 发光星核能量环（按核心度分级缩放）
 *       · 分层依赖 / 分组模式 → 科技玻璃态卡片（Ports + 状态 Badge + 霓虹光晕）
 *   - 章节 / 任务 Combo 分组：毛玻璃分组框，双击折叠/展开 + 全折叠/全展开
 *   - 聚光灯溯源 + 霓虹流光高亮（点击邻域 / traceWeak）+ 右下角鹰眼 Minimap
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { ComboEvent, Graph, NodeEvent, type GraphData } from '@antv/g6'

import * as K from '@/api/knowledge'
import { listClassrooms, type Classroom } from '@/api/org'

const props = defineProps<{
  courseId: number
  selectedNodeId: number | null
}>()

const emit = defineEmits<{
  (e: 'select-node', node: { id: number; name: string }): void
  (e: 'graph-loaded', data: K.CourseGraphData): void
}>()

const containerRef = ref<HTMLElement | null>(null)
let graph: Graph | null = null
let resizeObserver: ResizeObserver | null = null
let renderSeq = 0

const loading = ref(false)
const graphData = ref<K.CourseGraphData | null>(null)
const layoutMode = ref<'dagre' | 'force'>('dagre')
const viewPerspective = ref<'prep' | 'mastery'>('prep')
const groupBy = ref<'none' | 'chapter' | 'task'>('none')
const themeMode = ref<'dark' | 'light'>('dark')
const onlyConnected = ref(true)
const isFullscreen = ref(false)
const chapterId = ref<number | undefined>(undefined)
const classrooms = ref<Classroom[]>([])
const classroomId = ref<number | undefined>(undefined)
const searchNodeId = ref<number | undefined>(undefined)
const hoveredNode = ref<K.CourseGraphNode | null>(null)

// 添加关系弹窗
const addOpen = ref(false)
const addBusy = ref(false)
const addForm = ref<{
  from_node_id: number | undefined
  to_node_id: number | undefined
  relation: K.GraphRelationType
}>({
  from_node_id: undefined,
  to_node_id: undefined,
  relation: 'PREREQUISITE',
})

// AI 生成关系弹窗
const aiOpen = ref(false)
const aiBusy = ref(false)
const aiSaving = ref(false)
const aiSuggestions = ref<Array<K.GraphEdgeSuggestion & { _checked: boolean }>>([])
const aiDroppedCycles = ref(0)

const isDark = computed(() => themeMode.value === 'dark')
const isDonutMode = computed(() => layoutMode.value === 'force' && groupBy.value === 'none')

const chapterNodes = computed(() => {
  const all = graphData.value?.nodes ?? []
  if (!chapterId.value) return all
  return all.filter((n) => n.chapter_id === chapterId.value)
})

const chapterEdges = computed(() => {
  const ids = new Set(chapterNodes.value.map((n) => n.id))
  return (graphData.value?.edges ?? []).filter(
    (e) => ids.has(e.from_node_id) && ids.has(e.to_node_id),
  )
})

const filteredNodes = computed(() => {
  const base = chapterNodes.value
  if (!onlyConnected.value || chapterEdges.value.length === 0) return base
  const connected = new Set<number>()
  for (const e of chapterEdges.value) {
    connected.add(e.from_node_id)
    connected.add(e.to_node_id)
  }
  return base.filter((n) => connected.has(n.id))
})

const filteredNodeIds = computed(() => new Set(filteredNodes.value.map((n) => n.id)))

const filteredEdges = computed(() => {
  const ids = filteredNodeIds.value
  return chapterEdges.value.filter(
    (e) => ids.has(e.from_node_id) && ids.has(e.to_node_id),
  )
})

const allNodes = computed(() => graphData.value?.nodes ?? [])

const nodeDegreeMap = computed(() => {
  const deg = new Map<number, number>()
  for (const e of filteredEdges.value) {
    deg.set(e.from_node_id, (deg.get(e.from_node_id) ?? 0) + 1)
    deg.set(e.to_node_id, (deg.get(e.to_node_id) ?? 0) + 1)
  }
  return deg
})

const hoveredStats = computed(() => {
  const n = hoveredNode.value
  if (!n || !graphData.value) return { pre: 0, next: 0, rel: 0 }
  let pre = 0
  let next = 0
  let rel = 0
  for (const e of graphData.value.edges) {
    if (e.relation === 'PREREQUISITE') {
      if (e.to_node_id === n.id) pre += 1
      else if (e.from_node_id === n.id) next += 1
    } else if (e.from_node_id === n.id || e.to_node_id === n.id) {
      rel += 1
    }
  }
  return { pre, next, rel }
})

function nodeVisual(n: K.CourseGraphNode) {
  const dark = isDark.value
  if (viewPerspective.value === 'mastery') {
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

  // 备课视角
  if (n.entry_count === 0) {
    return {
      fill: dark ? '#26140c' : '#fff7ed',
      stroke: '#fb923c',
      text: dark ? '#ffedd5' : '#9a3412',
      badgeText: '缺卡',
      badgeFill: '#ea580c',
      ratio: n.question_count > 0 ? 0.4 : 0.12,
    }
  }
  if (n.question_count === 0) {
    return {
      fill: dark ? '#231e0a' : '#fefce8',
      stroke: '#facc15',
      text: dark ? '#fef9c3' : '#854d0e',
      badgeText: '缺题',
      badgeFill: '#ca8a04',
      ratio: 0.6,
    }
  }
  return {
    fill: dark ? '#0f1c38' : '#eff6ff',
    stroke: '#38bdf8',
    text: dark ? '#e0f2fe' : '#1e3a8a',
    badgeText: `${n.entry_count}卡·${n.question_count}题`,
    badgeFill: '#0284c7',
    ratio: 1,
  }
}

function comboIdFor(n: K.CourseGraphNode): string | undefined {
  if (groupBy.value === 'chapter' && n.chapter_id) return `c_ch_${n.chapter_id}`
  if (groupBy.value === 'task' && n.task_id) return `c_t_${n.task_id}`
  return undefined
}

function buildG6Data(): GraphData {
  const dark = isDark.value
  const donut = isDonutMode.value

  const nodes = filteredNodes.value.map((n) => {
    const c = nodeVisual(n)
    const shortName = n.name.length > 11 ? `${n.name.slice(0, 11)}…` : n.name
    const deg = nodeDegreeMap.value.get(n.id) ?? 0
    const combo = comboIdFor(n)

    if (donut) {
      const size = Math.min(42, Math.max(26, 26 + deg * 2.2))
      const remain = Math.max(0, 1 - c.ratio)
      return {
        id: `n_${n.id}`,
        ...(combo ? { combo } : {}),
        data: { rawId: n.id, name: n.name },
        style: {
          size,
          innerR: '58%',
          fill: dark ? '#0b1326' : '#ffffff',
          stroke: c.stroke,
          lineWidth: n.id === props.selectedNodeId ? 2.4 : 1.3,
          donuts: c.ratio > 0 ? [c.ratio, remain] : [0.001, 0.999],
          donutPalette: [c.stroke, dark ? '#1e293b' : '#e2e8f0'],
          halo: true,
          haloStroke: c.stroke,
          haloLineWidth: n.id === props.selectedNodeId ? 7 : 4,
          haloOpacity: n.id === props.selectedNodeId ? 0.36 : 0.16,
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

    const sub = viewPerspective.value === 'mastery'
      ? (n.mastery != null ? `掌握 ${Math.round(n.mastery * 100)}%` : '未测')
      : `${n.entry_count}卡 · ${n.question_count}题`

    return {
      id: `n_${n.id}`,
      ...(combo ? { combo } : {}),
      data: { rawId: n.id, name: n.name },
      style: {
        size: [182, 56] as [number, number],
        radius: 12,
        fill: c.fill,
        stroke: c.stroke,
        lineWidth: n.id === props.selectedNodeId ? 2.8 : 1.5,
        shadowColor: c.stroke,
        shadowBlur: n.id === props.selectedNodeId ? 18 : 8,
        shadowOpacity: dark ? 0.45 : 0.2,
        halo: n.id === props.selectedNodeId,
        haloStroke: c.stroke,
        haloLineWidth: 8,
        haloOpacity: 0.28,
        labelText: `${shortName}\n${sub}`,
        labelFill: c.text,
        labelFontSize: 11.5,
        labelFontWeight: 500,
        labelLineHeight: 16,
        labelPlacement: 'center' as const,
        ports: [
          { key: 'in', placement: [0, 0.5] as [number, number], r: 3, fill: c.stroke, stroke: dark ? '#0b1120' : '#ffffff', lineWidth: 1 },
          { key: 'out', placement: [1, 0.5] as [number, number], r: 3, fill: c.stroke, stroke: dark ? '#0b1120' : '#ffffff', lineWidth: 1 },
        ],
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
      data: { rawId: e.id, relation: e.relation },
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
  if (groupBy.value !== 'none') {
    const groupMeta = new Map<string, { title: string; count: number; weak: number }>()
    for (const n of filteredNodes.value) {
      const cid = comboIdFor(n)
      if (!cid) continue
      const title = groupBy.value === 'chapter'
        ? (n.chapter_name || '未分章')
        : (n.task_name || '未分任务')
      const cur = groupMeta.get(cid) ?? { title, count: 0, weak: 0 }
      cur.count += 1
      if (n.mastery_level === 'WEAK') cur.weak += 1
      groupMeta.set(cid, cur)
    }
    for (const [cid, meta] of groupMeta.entries()) {
      const shortTitle = meta.title.length > 14 ? `${meta.title.slice(0, 14)}…` : meta.title
      const suffix = viewPerspective.value === 'mastery' && meta.weak > 0
        ? ` · ${meta.weak}薄弱`
        : ` · ${meta.count}点`
      combos.push({
        id: cid,
        style: {
          labelText: `${shortTitle}${suffix}`,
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

function layoutConfig() {
  if (groupBy.value !== 'none') {
    return {
      type: 'combo-combined',
      comboPadding: 26,
      spacing: 42,
    }
  }
  if (layoutMode.value === 'force') {
    return {
      type: 'force',
      preventOverlap: true,
      nodeSize: 78,
      linkDistance: 138,
    }
  }
  return {
    type: 'dagre',
    rankdir: 'LR',
    nodesep: 30,
    ranksep: 78,
  }
}

async function renderGraph() {
  if (!containerRef.value) return
  const seq = ++renderSeq
  const data = buildG6Data()
  const dark = isDark.value
  const donut = isDonutMode.value
  if (graph) {
    graph.destroy()
    graph = null
  }
  if (seq !== renderSeq) return

  graph = new Graph({
    container: containerRef.value,
    autoFit: 'view',
    padding: [98, 36, 56, 36],
    data,
    layout: layoutConfig(),
    node: {
      type: donut ? 'donut' : 'rect',
      state: {
        highlight: {
          stroke: '#38bdf8',
          lineWidth: 3,
          halo: true,
          haloStroke: '#38bdf8',
          haloLineWidth: 10,
          haloOpacity: 0.35,
          shadowColor: '#38bdf8',
          shadowBlur: 18,
        },
        dim: { opacity: 0.14 },
        trace: {
          stroke: '#f43f5e',
          lineWidth: 3.2,
          halo: true,
          haloStroke: '#f43f5e',
          haloLineWidth: 12,
          haloOpacity: 0.42,
          shadowColor: '#f43f5e',
          shadowBlur: 20,
        },
      },
    },
    edge: {
      type: donut ? 'cubic' : 'cubic-horizontal',
      state: {
        highlight: {
          stroke: '#38bdf8',
          lineWidth: 2.8,
          halo: true,
          haloStroke: '#38bdf8',
          haloLineWidth: 7,
          haloOpacity: 0.3,
          opacity: 1,
        },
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
        fill: dark ? 'rgba(15, 23, 42, 0.62)' : 'rgba(241, 245, 249, 0.82)',
        stroke: dark ? 'rgba(56, 189, 248, 0.45)' : 'rgba(37, 99, 235, 0.42)',
        lineWidth: 1.6,
        lineDash: [6, 4],
        collapsedSize: [220, 62],
        collapsedMarker: true,
        collapsedMarkerFontSize: 12,
        collapsedMarkerFill: dark ? '#38bdf8' : '#2563eb',
      },
    },
    behaviors: groupBy.value !== 'none'
      ? ['drag-canvas', 'zoom-canvas', 'drag-element', 'collapse-expand']
      : ['drag-canvas', 'zoom-canvas', 'drag-element'],
  })

  graph.on(NodeEvent.CLICK, (evt) => {
    const target = (evt as unknown as { target?: { id?: string } })?.target
    const gid = String(target?.id || '')
    if (!gid.startsWith('n_')) return
    const nid = Number(gid.slice(2))
    const found = allNodes.value.find((n) => n.id === nid)
    if (found) {
      void highlightNeighborhood(nid)
      emit('select-node', { id: found.id, name: found.name })
    }
  })

  graph.on(NodeEvent.POINTER_ENTER, (evt) => {
    const target = (evt as unknown as { target?: { id?: string } })?.target
    const gid = String(target?.id || '')
    if (!gid.startsWith('n_')) return
    const nid = Number(gid.slice(2))
    hoveredNode.value = allNodes.value.find((n) => n.id === nid) ?? null
  })

  graph.on(NodeEvent.POINTER_LEAVE, () => {
    hoveredNode.value = null
  })

  graph.on(ComboEvent.DBLCLICK, () => {
    setTimeout(() => {
      void graph?.fitView()
    }, 240)
  })

  await graph.render()
  await graph.fitView()
}

async function highlightNeighborhood(nodeId: number) {
  if (!graph) return
  const activeNodes = new Set<string>([`n_${nodeId}`])
  const activeEdges = new Set<string>()
  for (const e of filteredEdges.value) {
    if (e.from_node_id === nodeId || e.to_node_id === nodeId) {
      activeEdges.add(`e_${e.id}`)
      activeNodes.add(`n_${e.from_node_id}`)
      activeNodes.add(`n_${e.to_node_id}`)
    }
  }
  const states: Record<string, string[]> = {}
  for (const n of filteredNodes.value) {
    const id = `n_${n.id}`
    states[id] = activeNodes.has(id) ? ['highlight'] : ['dim']
  }
  for (const e of filteredEdges.value) {
    const id = `e_${e.id}`
    states[id] = activeEdges.has(id) ? ['highlight'] : ['dim']
  }
  await graph.setElementState(states, false)
}

async function expandAllCombos() {
  if (!graph || groupBy.value === 'none') return
  const combos = graph.getComboData?.() ?? []
  for (const c of combos) {
    await graph.expandElement(c.id, false)
  }
  await graph.fitView()
}

async function collapseAllCombos() {
  if (!graph || groupBy.value === 'none') return
  const combos = graph.getComboData?.() ?? []
  for (let i = 0; i < combos.length; i++) {
    const cid = combos[i].id
    await graph.collapseElement(cid, false)
    await graph.translateElementTo(cid, [(i % 3) * 290, Math.floor(i / 3) * 150], false)
  }
  await graph.fitView()
}

async function highlightTrace(nodeIds: number[], edgeIds: number[]) {
  if (!graph) return
  if (groupBy.value !== 'none') {
    await expandAllCombos()
  }
  const nSet = new Set(nodeIds.map((id) => `n_${id}`))
  const eSet = new Set(edgeIds.map((id) => `e_${id}`))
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
  if (nodeIds.length) {
    await graph.fitView()
  }
}

async function loadGraph() {
  if (!props.courseId) return
  loading.value = true
  try {
    graphData.value = await K.getCourseGraph(props.courseId, {
      classroom_id: viewPerspective.value === 'mastery' ? classroomId.value : undefined,
    })
    emit('graph-loaded', graphData.value)
    await renderGraph()
  } catch (e) {
    ElMessage.error((e as Error).message || '加载图谱失败')
  } finally {
    loading.value = false
  }
}

async function loadClassrooms() {
  try {
    classrooms.value = await listClassrooms()
    if (!classroomId.value && classrooms.value.length) {
      classroomId.value = classrooms.value[0].id
    }
  } catch {
    classrooms.value = []
  }
}

async function onSearchPick(nid: number | undefined) {
  if (!nid || !graph) return
  await highlightNeighborhood(nid)
  await graph.focusElement(`n_${nid}`)
  const found = allNodes.value.find((n) => n.id === nid)
  if (found) emit('select-node', { id: found.id, name: found.name })
}

function openAddDialog() {
  addForm.value = {
    from_node_id: props.selectedNodeId ?? undefined,
    to_node_id: undefined,
    relation: 'PREREQUISITE',
  }
  addOpen.value = true
}

async function submitAddEdge() {
  if (!addForm.value.from_node_id || !addForm.value.to_node_id) {
    ElMessage.warning('请选择源知识点和目标知识点')
    return
  }
  addBusy.value = true
  try {
    await K.createKnowledgeEdge({
      from_node_id: addForm.value.from_node_id,
      to_node_id: addForm.value.to_node_id,
      relation: addForm.value.relation,
    })
    ElMessage.success('已添加关系')
    addOpen.value = false
    await loadGraph()
  } catch (e) {
    ElMessage.error((e as Error).message || '添加失败')
  } finally {
    addBusy.value = false
  }
}

async function runAutoBuild() {
  aiOpen.value = true
  aiBusy.value = true
  aiSuggestions.value = []
  aiDroppedCycles.value = 0
  try {
    const res = await K.autoBuildCourseGraph(props.courseId, {
      chapter_id: chapterId.value,
      apply: false,
    })
    aiSuggestions.value = res.suggestions.map((s) => ({ ...s, _checked: true }))
    aiDroppedCycles.value = res.dropped_cycles.length
  } catch (e) {
    ElMessage.error((e as Error).message || 'AI 生成关系失败')
  } finally {
    aiBusy.value = false
  }
}

async function saveAiSuggestions() {
  const picked = aiSuggestions.value.filter((s) => s._checked)
  if (!picked.length) {
    ElMessage.warning('请至少勾选一条关系')
    return
  }
  aiSaving.value = true
  try {
    const r = await K.bulkCreateKnowledgeEdges(
      props.courseId,
      picked.map((p) => ({
        from_node_id: p.from_node_id,
        to_node_id: p.to_node_id,
        relation: p.relation,
      })),
    )
    ElMessage.success(`已保存 ${r.created} 条图谱关系`)
    aiOpen.value = false
    await loadGraph()
  } catch (e) {
    ElMessage.error((e as Error).message || '保存失败')
  } finally {
    aiSaving.value = false
  }
}

async function fitCanvas() {
  if (graph) await graph.fitView()
}

async function toggleFullscreen() {
  isFullscreen.value = !isFullscreen.value
  await nextTick()
  if (graph && containerRef.value) {
    graph.setSize(containerRef.value.clientWidth, containerRef.value.clientHeight)
    await graph.fitView()
  }
}

function onKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape' && isFullscreen.value) {
    void toggleFullscreen()
  }
}

defineExpose({ reload: loadGraph, highlightTrace })

onMounted(async () => {
  window.addEventListener('keydown', onKeydown)
  await Promise.all([loadClassrooms(), loadGraph()])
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
  window.removeEventListener('keydown', onKeydown)
  resizeObserver?.disconnect()
  graph?.destroy()
  graph = null
})

watch(() => props.courseId, () => {
  chapterId.value = undefined
  hoveredNode.value = null
  void loadGraph()
})

watch([layoutMode, groupBy, themeMode, chapterId, onlyConnected], () => {
  if (graphData.value) {
    void renderGraph()
  }
})
watch([viewPerspective, classroomId], () => {
  void loadGraph()
})
</script>

<template>
  <div class="gwrap" :class="{ fullscreen: isFullscreen, dark: isDark }">
    <div class="gstage">
      <div ref="containerRef" v-loading="loading" class="gcanvas" />

      <!-- 顶部悬浮毛玻璃工具岛 -->
      <header class="gtool-float">
        <el-radio-group v-model="layoutMode" size="small">
          <el-radio-button value="dagre">分层</el-radio-button>
          <el-radio-button value="force">星网</el-radio-button>
        </el-radio-group>

        <el-radio-group v-model="groupBy" size="small">
          <el-radio-button value="none">不分组</el-radio-button>
          <el-radio-button value="chapter">按章</el-radio-button>
          <el-radio-button value="task">按任务</el-radio-button>
        </el-radio-group>

        <template v-if="groupBy !== 'none'">
          <el-button size="small" @click="expandAllCombos">全展开</el-button>
          <el-button size="small" @click="collapseAllCombos">全折叠</el-button>
        </template>

        <el-radio-group v-model="viewPerspective" size="small">
          <el-radio-button value="prep">备课</el-radio-button>
          <el-radio-button value="mastery">学情</el-radio-button>
        </el-radio-group>

        <el-select
          v-if="viewPerspective === 'mastery'"
          v-model="classroomId"
          size="small"
          style="width: 120px"
          placeholder="班级"
        >
          <el-option v-for="c in classrooms" :key="c.id" :label="c.name" :value="c.id" />
        </el-select>

        <el-select v-model="chapterId" size="small" clearable placeholder="全部章节" style="width: 136px">
          <el-option v-for="ch in graphData?.chapters ?? []" :key="ch.id" :label="ch.name" :value="ch.id" />
        </el-select>

        <el-select
          v-model="searchNodeId"
          size="small"
          filterable
          clearable
          placeholder="定位节点"
          style="width: 126px"
          @change="onSearchPick"
        >
          <el-option v-for="n in filteredNodes" :key="n.id" :label="n.name" :value="n.id" />
        </el-select>

        <el-checkbox v-if="chapterEdges.length" v-model="onlyConnected" size="small">
          仅已建边({{ filteredNodes.length }}/{{ chapterNodes.length }})
        </el-checkbox>

        <span class="grow" />
        <el-button size="small" @click="themeMode = isDark ? 'light' : 'dark'">
          {{ isDark ? '亮色' : '星图' }}
        </el-button>
        <el-button size="small" @click="openAddDialog">+ 关系</el-button>
        <el-button size="small" type="primary" plain @click="runAutoBuild">AI 建边</el-button>
        <el-button size="small" @click="fitCanvas">居中</el-button>
        <el-button size="small" @click="toggleFullscreen">{{ isFullscreen ? '退出' : '全屏' }}</el-button>
      </header>

      <!-- 空关系引导条 -->
      <div v-if="!loading && graphData && filteredEdges.length === 0" class="gempty">
        <span>暂无关系连线</span>
        <el-button size="small" type="primary" @click="runAutoBuild">AI 生成关系</el-button>
        <el-button size="small" @click="openAddDialog">手动添加</el-button>
      </div>

      <!-- 悬停节点知识雷达卡（左下角，避让右下 Minimap） -->
      <div v-if="hoveredNode" class="ghover">
        <div class="ghover__title">{{ hoveredNode.name }}</div>
        <div class="ghover__path">{{ hoveredNode.chapter_name }} · {{ hoveredNode.task_name }}</div>
        <div class="ghover__metrics">
          <span>知识卡 <b>{{ hoveredNode.entry_count }}</b></span>
          <span>题目 <b>{{ hoveredNode.question_count }}</b></span>
          <span>前置 <b>{{ hoveredStats.pre }}</b></span>
          <span>后续 <b>{{ hoveredStats.next }}</b></span>
          <span>关联 <b>{{ hoveredStats.rel }}</b></span>
        </div>
        <div v-if="viewPerspective === 'mastery'" class="ghover__mst">
          <div class="ghover__mst-row">
            <span>班级掌握度</span>
            <b>{{ hoveredNode.mastery != null ? `${Math.round(hoveredNode.mastery * 100)}%` : '未测' }}</b>
          </div>
          <div class="ghover__bar">
            <div
              class="ghover__bar-fill"
              :style="{ width: `${Math.round((hoveredNode.mastery ?? 0) * 100)}%` }"
            />
          </div>
        </div>
      </div>

      <!-- 底部悬浮图例 -->
      <footer class="glegend-float">
        <span class="leg"><i class="line solid" /> 前置</span>
        <span class="leg"><i class="line dash" /> 关联</span>
        <span class="divider" />
        <template v-if="viewPerspective === 'prep'">
          <span class="leg"><i class="dot ok" /> 备齐</span>
          <span class="leg"><i class="dot warn" /> 缺题</span>
          <span class="leg"><i class="dot err" /> 缺卡</span>
        </template>
        <template v-else>
          <span class="leg"><i class="dot mastered" /> 已掌握≥80%</span>
          <span class="leg"><i class="dot learning" /> 巩固60~80%</span>
          <span class="leg"><i class="dot weak" /> 薄弱&lt;60%</span>
          <span class="leg"><i class="dot untested" /> 未测</span>
        </template>
      </footer>
    </div>

    <!-- 手动添加关系 -->
    <el-dialog v-model="addOpen" title="添加知识点关系" width="460px">
      <el-form label-width="90px">
        <el-form-item label="关系类型">
          <el-radio-group v-model="addForm.relation">
            <el-radio value="PREREQUISITE">前置依赖 (A → B)</el-radio>
            <el-radio value="RELATED">横向关联 (A ↔ B)</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item :label="addForm.relation === 'PREREQUISITE' ? '前置知识点' : '知识点 A'">
          <el-select v-model="addForm.from_node_id" filterable style="width: 100%" placeholder="选择知识点">
            <el-option v-for="n in allNodes" :key="n.id" :label="`${n.chapter_name} / ${n.name}`" :value="n.id" />
          </el-select>
        </el-form-item>
        <el-form-item :label="addForm.relation === 'PREREQUISITE' ? '后续知识点' : '知识点 B'">
          <el-select v-model="addForm.to_node_id" filterable style="width: 100%" placeholder="选择知识点">
            <el-option v-for="n in allNodes" :key="n.id" :label="`${n.chapter_name} / ${n.name}`" :value="n.id" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="addOpen = false">取消</el-button>
        <el-button type="primary" :loading="addBusy" @click="submitAddEdge">确定</el-button>
      </template>
    </el-dialog>

    <!-- AI 生成关系预览 -->
    <el-dialog v-model="aiOpen" title="AI 推荐知识图谱关系" width="680px">
      <div v-if="aiBusy" class="muted" style="padding: 24px 0; text-align: center">
        正在分析课程知识点目录并过滤成环关系…
      </div>
      <template v-else>
        <div v-if="aiDroppedCycles" class="muted" style="margin-bottom: 8px">
          已自动过滤 {{ aiDroppedCycles }} 条成环建议。请勾选确认要保存的关系：
        </div>
        <el-table v-if="aiSuggestions.length" :data="aiSuggestions" max-height="360" size="small">
          <el-table-column width="42">
            <template #default="{ row }">
              <el-checkbox v-model="row._checked" />
            </template>
          </el-table-column>
          <el-table-column label="源知识点" prop="from_name" min-width="140" />
          <el-table-column label="关系" width="90">
            <template #default="{ row }">
              <el-tag size="small" :type="row.relation === 'PREREQUISITE' ? 'primary' : 'info'">
                {{ row.relation === 'PREREQUISITE' ? '前置' : '关联' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="目标知识点" prop="to_name" min-width="140" />
          <el-table-column label="依据" prop="reason" min-width="160" />
        </el-table>
        <div v-else class="muted" style="padding: 20px 0; text-align: center">
          暂无可推荐的关系边（可尝试选择单个章节或手动添加）。
        </div>
      </template>
      <template #footer>
        <el-button @click="aiOpen = false">关闭</el-button>
        <el-button
          type="primary"
          :loading="aiSaving"
          :disabled="aiBusy || !aiSuggestions.some((s) => s._checked)"
          @click="saveAiSuggestions"
        >
          保存选中关系
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.gwrap { display: flex; flex-direction: column; height: 100%; min-height: 560px; position: relative; overflow: hidden; border-radius: 10px; }
.gwrap.fullscreen { position: fixed; inset: 0; z-index: 2000; height: 100vh; border-radius: 0; }
.gstage { flex: 1; min-height: 520px; position: relative; display: flex; }

.gcanvas {
  flex: 1; width: 100%; height: 100%;
  background:
    radial-gradient(circle at 50% 45%, rgba(59, 130, 246, 0.08), transparent 60%),
    radial-gradient(#cbd5e1 1px, transparent 1px),
    #f8fafc;
  background-size: 100% 100%, 24px 24px, 100% 100%;
}
.gwrap.dark .gcanvas {
  background:
    radial-gradient(circle at 50% 42%, rgba(56, 189, 248, 0.14), transparent 58%),
    radial-gradient(circle at 18% 82%, rgba(99, 102, 241, 0.12), transparent 50%),
    radial-gradient(rgba(148, 163, 184, 0.18) 1px, transparent 1px),
    linear-gradient(145deg, #070d1b 0%, #0d1526 55%, #0a1020 100%);
  background-size: 100% 100%, 100% 100%, 26px 26px, 100% 100%;
}

/* 顶部悬浮毛玻璃控制岛 */
.gtool-float {
  position: absolute; top: 10px; left: 10px; right: 10px; z-index: 12;
  display: flex; flex-wrap: wrap; align-items: center; gap: 6px;
  padding: 7px 10px; border-radius: 12px;
  background: rgba(255, 255, 255, 0.86);
  border: 1px solid rgba(203, 213, 225, 0.8);
  box-shadow: 0 8px 24px rgba(15, 23, 42, 0.08);
  backdrop-filter: blur(12px);
}
.gwrap.dark .gtool-float {
  background: rgba(11, 18, 34, 0.78);
  border: 1px solid rgba(56, 189, 248, 0.22);
  box-shadow: 0 10px 28px rgba(0, 0, 0, 0.42);
  color: #e2e8f0;
}
.gwrap.dark .gtool-float :deep(.el-checkbox__label) { color: #cbd5e1; }
.gwrap.dark .gtool-float :deep(.el-radio-button__inner) {
  background: rgba(30, 41, 59, 0.75);
  border-color: rgba(71, 85, 105, 0.65);
  color: #cbd5e1;
}
.gwrap.dark .gtool-float :deep(.el-radio-button__original-radio:checked + .el-radio-button__inner) {
  background: #0284c7;
  border-color: #38bdf8;
  color: #ffffff;
  box-shadow: none;
}
.gwrap.dark .gtool-float :deep(.el-button:not(.el-button--primary)) {
  background: rgba(30, 41, 59, 0.78);
  border-color: rgba(71, 85, 105, 0.65);
  color: #e2e8f0;
}
.gwrap.dark .gtool-float :deep(.el-input__wrapper),
.gwrap.dark .gtool-float :deep(.el-select__wrapper) {
  background: rgba(15, 23, 42, 0.82);
  box-shadow: 0 0 0 1px rgba(71, 85, 105, 0.65) inset;
  color: #e2e8f0;
}
.gwrap.dark .gtool-float :deep(.el-select__selected-item) { color: #e2e8f0; }

.grow { flex: 1; }

.gempty {
  position: absolute; top: 72px; left: 50%; transform: translateX(-50%); z-index: 10;
  display: flex; align-items: center; gap: 10px;
  padding: 8px 14px; border-radius: 10px;
  background: rgba(255, 255, 255, 0.9); border: 1px solid var(--zf-border);
  font-size: 12.5px; color: var(--zf-text-secondary);
}
.gwrap.dark .gempty {
  background: rgba(15, 23, 42, 0.9); border-color: rgba(56, 189, 248, 0.3); color: #cbd5e1;
}

/* 悬停知识雷达卡（左下角） */
.ghover {
  position: absolute; left: 14px; bottom: 48px; z-index: 12; width: 256px;
  padding: 11px 13px; border-radius: 12px;
  background: rgba(255, 255, 255, 0.94); border: 1px solid var(--zf-border);
  box-shadow: 0 12px 30px rgba(15, 23, 42, 0.14); backdrop-filter: blur(10px);
  pointer-events: none; font-size: 12px;
}
.gwrap.dark .ghover {
  background: rgba(11, 18, 34, 0.9);
  border: 1px solid rgba(56, 189, 248, 0.35);
  box-shadow: 0 14px 36px rgba(0, 0, 0, 0.52);
  color: #e2e8f0;
}
.ghover__title { font-size: 13.5px; font-weight: 600; color: inherit; }
.ghover__path { margin-top: 2px; font-size: 11px; opacity: 0.72; }
.ghover__metrics { margin-top: 8px; display: flex; flex-wrap: wrap; gap: 10px; opacity: 0.88; }
.ghover__mst { margin-top: 8px; padding-top: 8px; border-top: 1px dashed rgba(148, 163, 184, 0.3); }
.ghover__mst-row { display: flex; justify-content: space-between; margin-bottom: 5px; }
.ghover__bar { height: 5px; border-radius: 99px; background: rgba(148, 163, 184, 0.25); overflow: hidden; }
.ghover__bar-fill { height: 100%; border-radius: 99px; background: linear-gradient(90deg, #38bdf8, #10b981); }

/* 底部悬浮图例岛 */
.glegend-float {
  position: absolute; left: 14px; bottom: 10px; z-index: 12;
  display: inline-flex; align-items: center; gap: 12px;
  padding: 5px 12px; border-radius: 999px;
  background: rgba(255, 255, 255, 0.88);
  border: 1px solid rgba(203, 213, 225, 0.8);
  backdrop-filter: blur(10px);
  font-size: 11.5px; color: #475569;
}
.gwrap.dark .glegend-float {
  background: rgba(11, 18, 34, 0.78);
  border: 1px solid rgba(56, 189, 248, 0.22);
  color: #cbd5e1;
}
.divider { width: 1px; height: 12px; background: rgba(148, 163, 184, 0.4); }
.leg { display: inline-flex; align-items: center; gap: 5px; }
.line { display: inline-block; width: 16px; height: 0; border-top: 2px solid #38bdf8; }
.line.dash { border-top-style: dashed; border-color: #94a3b8; }
.dot { width: 8px; height: 8px; border-radius: 50%; display: inline-block; }
.dot.ok { background: #38bdf8; box-shadow: 0 0 6px #38bdf8; }
.dot.warn { background: #facc15; box-shadow: 0 0 6px #facc15; }
.dot.err { background: #fb923c; box-shadow: 0 0 6px #fb923c; }
.dot.mastered { background: #10b981; box-shadow: 0 0 6px #10b981; }
.dot.learning { background: #f59e0b; box-shadow: 0 0 6px #f59e0b; }
.dot.weak { background: #f43f5e; box-shadow: 0 0 6px #f43f5e; }
.dot.untested { background: #64748b; }
.muted { font-size: 12.5px; color: var(--zf-text-tertiary); }
</style>
