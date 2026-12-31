<script setup lang="ts">
/**
 * 知识库 · 结构（方案 51 §7.2）：可拖宽的树 + 卡详情。
 *
 * ★ 与旧 `KnowledgeView` 的区别：
 *   - 树到第五层（知识点下的知识卡），不再单列「卡列表」栏；
 *   - 详情五页签：正文 / 出处 / 题目 / 掌握度 / 版本；
 *   - 「AI 重构」只在卡有出处时可用，生成候选后跳审核页（不在本页弹提示）。
 *   - 课程选择在页头标题右侧：它是本页的前置条件，不是次要筛选。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { useRoute, useRouter } from 'vue-router'

import * as K from '@/api/knowledge'
import { BusinessBranch } from '@/api/http'
import { composeByRule, createPaper, type ComposeSection } from '@/api/paper'
import AiGenerateDrawer from '@/components/AiGenerateDrawer.vue'
import CourseGraphCanvas from '@/components/knowledge/CourseGraphCanvas.vue'
import MathText from '@/components/MathText.vue'
import PageHeader from '@/components/ui/PageHeader.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import StatTile from '@/components/ui/StatTile.vue'
import SkeletonBlock from '@/components/ui/SkeletonBlock.vue'
import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()

const courses = ref<K.Course[]>([])
const courseId = ref<number | undefined>(undefined)
// ★ 支持 `?view=graph` 直达「知识图谱」（JSON 建课完成后的「去知识图谱查看」）
const viewMode = ref<'tree' | 'graph'>(route.query.view === 'graph' ? 'graph' : 'tree')
const graphCanvasRef = ref<InstanceType<typeof CourseGraphCanvas> | null>(null)
const graphData = ref<K.CourseGraphData | null>(null)
const tree = ref<K.CourseTree | null>(null)
const loading = ref(false)

/** 展开的章 / 任务（节点默认展开当前选中的知识点） */
const openChapters = ref<Set<number>>(new Set())
const openTasks = ref<Set<number>>(new Set())
const treeQuery = ref('')

const filteredParts = computed(() => {
  const parts = tree.value?.parts ?? []
  const q = treeQuery.value.trim().toLowerCase()
  if (!q) return parts
  return parts
    .map((p) => {
      const chapters = p.chapters
        .map((ch) => {
          const chHit = ch.name.toLowerCase().includes(q)
          const tasks = (ch.children ?? [])
            .map((t) => {
              const tHit = t.name.toLowerCase().includes(q)
              const nodes = (t.children ?? []).filter(
                (n) => chHit || tHit || n.name.toLowerCase().includes(q),
              )
              if (chHit || tHit || nodes.length) return { ...t, children: nodes }
              return null
            })
            .filter(Boolean) as NonNullable<typeof ch.children>
          if (chHit || tasks.length) return { ...ch, children: tasks }
          return null
        })
        .filter(Boolean) as typeof p.chapters
      return chapters.length ? { ...p, chapters } : null
    })
    .filter(Boolean) as typeof parts
})

const selectedNodeId = ref<number | null>(null)
const selectedNodeName = ref('')
const entries = ref<K.KnowledgeEntry[]>([])
const selectedEntry = ref<K.KnowledgeEntry | null>(null)
const dtab = ref<'body' | 'qs' | 'mst'>('body')
const tracedNodeIds = ref<number[]>([])
const versionOpen = ref(false)
const aiGenOpen = ref(false)
const aiPresetNodes = ref<number[]>([])

// 薄弱前置链一键组巩固卷
const composeOpen = ref(false)
const composeBusy = ref(false)
const composeTitle = ref('')
const composeNodeIds = ref<number[]>([])
const composeSections = ref<Array<ComposeSection & { label: string }>>([
  { type: 'SINGLE_CHOICE', label: '单选题', title: '单选题', count: 5, score_each: 3, difficulty_range: [1, 4] },
  { type: 'TRUE_FALSE', label: '判断题', title: '判断题', count: 4, score_each: 2, difficulty_range: [1, 4] },
  { type: 'FILL_BLANK', label: '填空题', title: '填空题', count: 2, score_each: 3, difficulty_range: [1, 4] },
])

const spans = ref<K.EntrySourceSpan[]>([])
const refs = ref<K.EntryReference[]>([])
const versions = ref<K.EntryVersion[]>([])
const rewrites = ref<K.EntryRewrite[]>([])
const spanLoading = ref(false)
/** 掌握度（任务级聚合 + 引用本卡的题通过率）；切到该页签才拉 */
const mastery = ref<K.EntryMastery | null>(null)
const masteryLoading = ref(false)

const editing = ref(false)
const draft = ref('')
const draftTitle = ref('')
const draftType = ref('CONCEPT')
const draftSourceRef = ref('')
const saving = ref(false)

/** 新建知识卡弹窗 */
const createOpen = ref(false)
const newCard = ref({ title: '', content: '', entry_type: 'CONCEPT', source_ref: '' })
const creating = ref(false)

/** 树宽：拖拽 + 本地记忆（方案：260–560，双击复位 340） */
const treeW = ref(Number(localStorage.getItem('zf.kb.treeW') || 340))
const dragging = ref(false)

const nodeCardMap = computed(() => {
  const m = new Map<number, K.KnowledgeEntry[]>()
  if (selectedNodeId.value != null) m.set(selectedNodeId.value, entries.value)
  return m
})

const zeroQuestion = computed(() => {
  const out: { id: number; name: string }[] = []
  for (const part of tree.value?.parts ?? []) {
    for (const ch of part.chapters) {
      for (const t of ch.children ?? []) {
        for (const n of t.children ?? []) {
          if (n.level === 'NODE' && (n.question_count ?? 0) === 0) {
            out.push({ id: n.id, name: n.name })
          }
        }
      }
    }
  }
  return out
})

function onMoreCommand(cmd: string) {
  if (cmd === 'KnowledgeManage') {
    router.push({ name: 'KnowledgeManage', query: courseId.value ? { course_id: courseId.value } : undefined })
  } else if (cmd === 'SyllabusManage') {
    router.push({ name: 'SyllabusManage' })
  } else if (cmd === 'KnowledgeReviews') {
    router.push({ name: 'KnowledgeReviews' })
  }
}

const detailTabs = computed(() => [
  { key: 'body', label: '正文' },
  { key: 'qs', label: '题目', count: refs.value.length },
  { key: 'mst', label: '掌握度' },
] as const)

const selectedNodeEdges = computed(() => {
  if (!selectedNodeId.value || !graphData.value) return { pre: [], next: [], related: [] }
  const nodeMap = new Map(graphData.value.nodes.map((n) => [n.id, n.name]))
  const pre: Array<{ edgeId: number; nodeId: number; name: string }> = []
  const next: Array<{ edgeId: number; nodeId: number; name: string }> = []
  const related: Array<{ edgeId: number; nodeId: number; name: string }> = []
  for (const e of graphData.value.edges) {
    if (e.relation === 'PREREQUISITE') {
      if (e.to_node_id === selectedNodeId.value) {
        pre.push({ edgeId: e.id, nodeId: e.from_node_id, name: nodeMap.get(e.from_node_id) || `#${e.from_node_id}` })
      } else if (e.from_node_id === selectedNodeId.value) {
        next.push({ edgeId: e.id, nodeId: e.to_node_id, name: nodeMap.get(e.to_node_id) || `#${e.to_node_id}` })
      }
    } else if (e.relation === 'RELATED') {
      if (e.from_node_id === selectedNodeId.value) {
        related.push({ edgeId: e.id, nodeId: e.to_node_id, name: nodeMap.get(e.to_node_id) || `#${e.to_node_id}` })
      } else if (e.to_node_id === selectedNodeId.value) {
        related.push({ edgeId: e.id, nodeId: e.from_node_id, name: nodeMap.get(e.from_node_id) || `#${e.from_node_id}` })
      }
    }
  }
  return { pre, next, related }
})

async function removeEdge(edgeId: number) {
  try {
    await K.deleteKnowledgeEdge(edgeId)
    ElMessage.success('已移除关系')
    await graphCanvasRef.value?.reload()
  } catch (e) {
    ElMessage.error((e as Error).message || '移除失败')
  }
}

async function traceWeakChain() {
  if (!selectedNodeId.value) return
  try {
    const res = await K.traceWeakPrerequisites(selectedNodeId.value)
    tracedNodeIds.value = res.node_ids
    await graphCanvasRef.value?.highlightTrace(res.node_ids, res.edge_ids)
    ElMessage.success(`已定位 ${res.node_ids.length} 个关联前置节点`)
  } catch (e) {
    ElMessage.error((e as Error).message || '溯源失败')
  }
}

function openAiGenerate(nodeIds?: number[]) {
  const list = nodeIds?.length ? nodeIds : (selectedNodeId.value ? [selectedNodeId.value] : [])
  if (!list.length) {
    ElMessage.warning('请先选择一个知识点')
    return
  }
  aiPresetNodes.value = list
  aiGenOpen.value = true
}

const nodeNameById = computed(() => {
  const map = new Map<number, string>()
  for (const n of graphData.value?.nodes ?? []) {
    map.set(n.id, n.name)
  }
  if (selectedNodeId.value && selectedNodeName.value && !map.has(selectedNodeId.value)) {
    map.set(selectedNodeId.value, selectedNodeName.value)
  }
  return map
})

function openQuickCompose(nodeIds?: number[]) {
  const list = nodeIds?.length
    ? [...nodeIds]
    : (tracedNodeIds.value.length > 1
        ? [...tracedNodeIds.value]
        : (selectedNodeId.value ? [selectedNodeId.value] : []))
  if (!list.length || !courseId.value) {
    ElMessage.warning('请先选择一个知识点')
    return
  }
  const courseName = courses.value.find((c) => c.id === courseId.value)?.name || '课程'
  const dateStr = new Date().toISOString().slice(0, 10)
  const scopeLabel = list.length > 1 ? '薄弱前置巩固' : `${selectedNodeName.value || '专项'}巩固`
  composeTitle.value = `《${courseName}》${scopeLabel} · ${dateStr}`
  composeNodeIds.value = list
  composeOpen.value = true
}

function removeComposeNode(nid: number) {
  if (composeNodeIds.value.length <= 1) {
    ElMessage.warning('至少保留 1 个知识点')
    return
  }
  composeNodeIds.value = composeNodeIds.value.filter((id) => id !== nid)
}

async function submitQuickCompose() {
  if (!courseId.value || !composeNodeIds.value.length) return
  if (!composeTitle.value.trim()) {
    ElMessage.warning('请输入巩固卷名称')
    return
  }
  const sections: ComposeSection[] = composeSections.value
    .filter((s) => s.count > 0)
    .map((s) => ({
      type: s.type,
      title: s.title,
      count: Number(s.count),
      score_each: Number(s.score_each || 2),
      difficulty_range: s.difficulty_range,
    }))
  if (!sections.length) {
    ElMessage.warning('请至少保留一种题型且题量大于 0')
    return
  }

  composeBusy.value = true
  try {
    const paper = await createPaper({
      course_id: courseId.value,
      title: composeTitle.value.trim(),
      purpose: 'PRACTICE',
      compose_mode: 'RULE',
      compose_config: {
        knowledge_nodes: composeNodeIds.value,
        kp_max: 0,
        sections,
      },
    })
    try {
      const res = await composeByRule(paper.id, { allow_partial: true })
      ElMessage.success(`已组卷（共 ${res.item_count} 题），正在进入组卷页`)
    } catch (err) {
      if (err instanceof BusinessBranch) {
        ElMessage.warning('已按现有题库抽题（部分题型有缺口），进入组卷页可补题')
      } else {
        throw err
      }
    }
    composeOpen.value = false
    await router.push({ name: 'PaperCompose', params: { id: paper.id } })
  } catch (e) {
    ElMessage.error((e as Error).message || '一键组卷失败')
  } finally {
    composeBusy.value = false
  }
}

function goQuestionList() {
  if (!courseId.value || !selectedNodeId.value) return
  router.push({
    name: 'QuestionList',
    query: { courseId: String(courseId.value), nodeId: String(selectedNodeId.value) },
  })
}

async function loadCourses() {
  courses.value = (await K.listCourses()).items
  const fromQuery = Number(route.query.course_id || 0)
  courseId.value = fromQuery || courses.value[0]?.id
  if (courseId.value) await loadTree()
}

async function loadTree() {
  if (!courseId.value) return
  loading.value = true
  try {
    tree.value = await K.getCourseTree(courseId.value)
    const targetNodeId = Number(route.query.node_id || 0)
    // 优先定位 URL 指定的 node_id；否则选中第一个有卡的知识点
    let pick: { ch: number; task: number; node: { id: number; name: string } } | null = null
    for (const part of tree.value.parts) {
      for (const ch of part.chapters) {
        for (const t of ch.children ?? []) {
          const hit = targetNodeId
            ? (t.children ?? []).find((x) => x.level === 'NODE' && x.id === targetNodeId)
            : (t.children ?? []).find((x) => x.level === 'NODE' && (x.entry_count ?? 0) > 0)
          if (hit) { pick = { ch: ch.id, task: t.id, node: { id: hit.id, name: hit.name } }; break }
        }
        if (pick) break
      }
      if (pick) break
    }
    const fallbackCh = tree.value.parts[0]?.chapters[0]
    const fallbackTask = fallbackCh?.children?.[0]
    const fallbackNode = fallbackTask?.children?.find((n) => n.level === 'NODE')
    openChapters.value.add(pick?.ch ?? fallbackCh?.id ?? 0)
    openTasks.value.add(pick?.task ?? fallbackTask?.id ?? 0)
    const node = pick?.node ?? (fallbackNode ? { id: fallbackNode.id, name: fallbackNode.name } : null)
    if (node) await selectNode(node.id, node.name)
  } finally {
    loading.value = false
  }
}

async function selectNode(nodeId: number, name: string) {
  selectedNodeId.value = nodeId
  selectedNodeName.value = name
  tracedNodeIds.value = []
  selectedEntry.value = null
  entries.value = await K.listEntries({ nodeId })
  if (entries.value[0]) await selectEntry(entries.value[0])
}

async function loadMastery() {
  if (!selectedEntry.value) return
  masteryLoading.value = true
  try {
    mastery.value = await K.getEntryMastery(selectedEntry.value.id)
  } catch {
    // 掌握度是增强信息：取不到就显示"暂无"，不打断主流程
    mastery.value = null
  } finally {
    masteryLoading.value = false
  }
}

async function selectEntry(entry: K.KnowledgeEntry) {
  selectedEntry.value = entry
  dtab.value = 'body'
  editing.value = false
  draft.value = entry.content
  spans.value = []
  refs.value = []
  versions.value = []
  rewrites.value = []
  mastery.value = null
  await Promise.all([loadSpans(), loadRefs(), loadVersions(), loadRewrites()])
}

async function loadSpans() {
  if (!selectedEntry.value) return
  spanLoading.value = true
  try {
    spans.value = await K.listEntrySpans(selectedEntry.value.id)
  } catch {
    spans.value = []
  } finally {
    spanLoading.value = false
  }
}

async function loadRefs() {
  if (!selectedEntry.value) return
  try {
    refs.value = await K.listEntryReferences(selectedEntry.value.id)
  } catch {
    refs.value = []
  }
}

async function loadVersions() {
  if (!selectedEntry.value) return
  try {
    versions.value = await K.listEntryVersions(selectedEntry.value.id)
  } catch {
    versions.value = []
  }
}

async function loadRewrites() {
  if (!selectedEntry.value) return
  try {
    rewrites.value = await K.listEntryRewrites(selectedEntry.value.id)
  } catch {
    rewrites.value = []
  }
}

async function saveBody() {
  if (!selectedEntry.value) return
  if (!draft.value.trim()) {
    ElMessage.warning('正文不能为空')
    return
  }
  saving.value = true
  try {
    const updated = await K.updateEntry(selectedEntry.value.id, {
      title: draftTitle.value.trim() || selectedEntry.value.title,
      content: draft.value,
      entry_type: draftType.value || selectedEntry.value.entry_type,
      source_ref: draftSourceRef.value.trim(),
      node_ids: selectedEntry.value.node_ids,
      change_note: '编辑正文',
    } as K.EntryWriteBody)
    selectedEntry.value = updated
    editing.value = false
    await Promise.all([loadVersions(), loadSpans()])
    ElMessage.success(`已保存为 v${updated.current_version_no}`)
  } catch (e) {
    ElMessage.error((e as Error).message || '保存失败')
  } finally {
    saving.value = false
  }
}

function openCreateCard() {
  if (!selectedNodeId.value) {
    ElMessage.warning('请先从左侧选择一个知识点')
    return
  }
  newCard.value = { title: '', content: '', entry_type: 'CONCEPT', source_ref: '' }
  createOpen.value = true
}

async function submitNewCard() {
  if (!selectedNodeId.value) return
  if (!newCard.value.title.trim() || !newCard.value.content.trim()) {
    ElMessage.warning('标题和正文不能为空')
    return
  }
  creating.value = true
  try {
    const created = await K.createEntry({
      title: newCard.value.title.trim(),
      content: newCard.value.content.trim(),
      entry_type: newCard.value.entry_type,
      source_ref: newCard.value.source_ref.trim(),
      node_ids: [selectedNodeId.value],
    })
    createOpen.value = false
    ElMessage.success('已新建知识卡')
    entries.value = await K.listEntries({ nodeId: selectedNodeId.value })
    await selectEntry(created)
  } catch (e) {
    ElMessage.error((e as Error).message || '创建失败')
  } finally {
    creating.value = false
  }
}

function startEdit() {
  if (!selectedEntry.value) return
  editing.value = true
  draftTitle.value = selectedEntry.value.title || ''
  draftType.value = selectedEntry.value.entry_type || 'CONCEPT'
  draftSourceRef.value = selectedEntry.value.source_ref || ''
  draft.value = selectedEntry.value.content || ''
}

async function publish() {
  if (!selectedEntry.value) return
  try {
    await K.publishEntry(selectedEntry.value.id)
    ElMessage.success('已发布')
    selectedEntry.value.status = 'ACTIVE'
  } catch (e) {
    ElMessage.error((e as Error).message || '发布失败')
  }
}

function toggleChapter(id: number) {
  openChapters.value.has(id) ? openChapters.value.delete(id) : openChapters.value.add(id)
  openChapters.value = new Set(openChapters.value)
}
function toggleTask(id: number) {
  openTasks.value.has(id) ? openTasks.value.delete(id) : openTasks.value.add(id)
  openTasks.value = new Set(openTasks.value)
}

/* ── 拖拽调宽 ── */
function startDrag(e: MouseEvent) {
  dragging.value = true
  e.preventDefault()
  const move = (ev: MouseEvent) => {
    const left = (document.querySelector('.kbw') as HTMLElement)?.getBoundingClientRect().left ?? 0
    treeW.value = Math.max(260, Math.min(560, Math.round(ev.clientX - left)))
  }
  const up = () => {
    dragging.value = false
    localStorage.setItem('zf.kb.treeW', String(treeW.value))
    window.removeEventListener('mousemove', move)
    window.removeEventListener('mouseup', up)
  }
  window.addEventListener('mousemove', move)
  window.addEventListener('mouseup', up)
}
function resetWidth() {
  treeW.value = 340
  localStorage.setItem('zf.kb.treeW', '340')
}

const typeLabel = (t: string) => (K.ENTRY_TYPE_LABEL as Record<string, string>)[t] ?? t
const statusLabel = (s: string) => ({ DRAFT: '草稿', ACTIVE: '已发布', ARCHIVED: '归档' }[s] ?? s)

watch(courseId, () => loadTree())
onMounted(loadCourses)
</script>

<template>
  <div class="kbh">
    <PageHeader title="知识库">
      <template #actions>
        <div class="course">
          <span class="course__label">当前课程</span>
          <el-select v-model="courseId" size="small" style="width: 150px" placeholder="选择课程">
            <el-option v-for="c in courses" :key="c.id" :label="c.name" :value="c.id" />
          </el-select>
          <span class="course__meta">
            {{ tree?.chapter_count ?? 0 }} 章 · {{ tree?.task_count ?? 0 }} 任务
          </span>
        </div>
        <el-radio-group v-model="viewMode" size="small">
          <el-radio-button value="tree">知识树</el-radio-button>
          <el-radio-button value="graph">知识图谱</el-radio-button>
        </el-radio-group>
        <el-button type="primary" :disabled="!selectedNodeId" @click="openCreateCard">+ 新建知识卡</el-button>
        <el-dropdown trigger="click" @command="onMoreCommand">
          <el-button>更多</el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item v-if="auth.can('knowledge.node.manage')" command="KnowledgeManage">
                知识体系管理
              </el-dropdown-item>
              <el-dropdown-item command="KnowledgeReviews">待审队列</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </template>
    </PageHeader>

    <div v-if="zeroQuestion.length" class="problembar">
      <span>当前课程有 {{ zeroQuestion.length }} 个知识点暂无题目</span>
      <el-button link type="primary" size="small" @click="router.push({ name: 'QuestionMarkKnowledge', query: courseId ? { course_id: courseId } : undefined })">
        去补标
      </el-button>
    </div>

    <SkeletonBlock v-if="loading" variant="split" />

    <div v-else class="kbw" :class="{ 'graph-mode': viewMode === 'graph' }" :style="{ '--tree-w': treeW + 'px' }">
      <!-- 左：树 或 知识图谱 -->
      <section v-if="viewMode === 'graph'" class="panel">
        <CourseGraphCanvas
          v-if="courseId"
          ref="graphCanvasRef"
          :course-id="courseId"
          :selected-node-id="selectedNodeId"
          @select-node="(n) => selectNode(n.id, n.name)"
          @graph-loaded="(g) => (graphData = g)"
        />
      </section>
      <section v-else class="panel">
        <header class="panel__head">
          <h2>知识点树</h2>
          <span class="spacer" />
          <el-input
            v-model="treeQuery"
            size="small"
            clearable
            placeholder="搜索章 / 任务 / 点"
            style="width: 170px"
          />
        </header>
        <div class="panel__body">
          <div v-for="part in filteredParts" :key="part.part">
            <div class="part">{{ part.part }}</div>
            <div v-for="ch in part.chapters" :key="ch.id">
              <button class="row lv1" :class="{ open: !!treeQuery.trim() || openChapters.has(ch.id) }" @click="toggleChapter(ch.id)">
                <i class="caret" />
                <span class="label">{{ ch.name }}</span>
              </button>
              <template v-if="!!treeQuery.trim() || openChapters.has(ch.id)">
                <div v-for="t in ch.children ?? []" :key="t.id">
                  <button class="row lv2" :class="{ open: !!treeQuery.trim() || openTasks.has(t.id) }" @click="toggleTask(t.id)">
                    <i class="caret" />
                    <span class="label">{{ t.name }}</span>
                  </button>
                  <template v-if="!!treeQuery.trim() || openTasks.has(t.id)">
                    <div v-for="n in t.children ?? []" :key="n.id">
                      <button
                        v-if="n.level === 'NODE'"
                        class="row lv3"
                        :class="{ active: n.id === selectedNodeId }"
                        @click="selectNode(n.id, n.name)"
                      >
                        <i class="dot" />
                        <span class="label">{{ n.name }}</span>
                        <span class="count">{{ n.entry_count ?? 0 }}</span>
                      </button>
                      <template v-if="n.id === selectedNodeId">
                        <button
                          v-for="e in nodeCardMap.get(n.id) ?? []"
                          :key="e.id"
                          class="row lv4"
                          :class="{ active: e.id === selectedEntry?.id }"
                          @click="selectEntry(e)"
                        >
                          <i class="carddot" />
                          <span class="label">{{ e.title || '（未命名卡）' }}</span>
                          <span class="tag">{{ typeLabel(e.entry_type) }}</span>
                          <span v-if="e.status === 'DRAFT'" class="draft">草稿</span>
                        </button>
                      </template>
                    </div>
                  </template>
                </div>
              </template>
            </div>
          </div>
          <EmptyState v-if="!tree?.parts?.length" text="这门课还没有知识点" />
        </div>
      </section>

      <div class="splitter" :class="{ dragging }" title="拖动调宽 · 双击复位" @mousedown="startDrag" @dblclick="resetWidth" />

      <!-- 详情 -->
      <section class="panel detail">
        <template v-if="selectedEntry">
          <header class="detail__head">
            <div class="detail__title">
              <h2>{{ selectedEntry.title || '（未命名卡）' }}</h2>
              <span class="tag brand">{{ typeLabel(selectedEntry.entry_type) }}</span>
              <span class="tag" :class="selectedEntry.status === 'ACTIVE' ? 'ok' : 'warn'">
                {{ statusLabel(selectedEntry.status) }} · v{{ selectedEntry.current_version_no }}
              </span>
            </div>
            <div class="detail__meta">
              <span>{{ selectedNodeName }}</span><span class="sep">·</span>
              <span v-if="selectedEntry.source_ref">来源 {{ selectedEntry.source_ref }}</span>
              <span v-if="selectedEntry.source_ref" class="sep">·</span>
              <span>题目 {{ refs.length }}</span><span class="sep">·</span>
              <span>被 AI 引用 {{ selectedEntry.cited_count ?? 0 }} 次</span>
            </div>
          </header>

          <nav class="detail__tabs">
            <button
              v-for="t in detailTabs"
              :key="t.key"
              class="dtab"
              :class="{ active: dtab === t.key }"
              @click="dtab = t.key"
            >
              {{ t.label }}<span v-if="'count' in t && t.count" class="cnt">{{ t.count }}</span>
            </button>
          </nav>

          <div class="detail__body">
            <!-- 图谱模式下：当前知识点卡切换与关系管理 -->
            <div v-if="viewMode === 'graph' && selectedNodeId" class="graph-node-bar">
              <div class="graph-cards">
                <span class="muted">本点知识卡：</span>
                <button
                  v-for="e in entries"
                  :key="e.id"
                  class="card-pill"
                  :class="{ on: e.id === selectedEntry.id }"
                  @click="selectEntry(e)"
                >
                  {{ e.title || '未命名卡' }}
                </button>
                <el-button link type="primary" size="small" @click="openCreateCard">+ 新建卡</el-button>
              </div>
              <div class="graph-edges">
                <span class="muted">前置({{ selectedNodeEdges.pre.length }})：</span>
                <el-tag
                  v-for="item in selectedNodeEdges.pre"
                  :key="item.edgeId"
                  size="small"
                  closable
                  @close="removeEdge(item.edgeId)"
                >{{ item.name }}</el-tag>
                <span class="muted">关联({{ selectedNodeEdges.related.length }})：</span>
                <el-tag
                  v-for="item in selectedNodeEdges.related"
                  :key="item.edgeId"
                  size="small"
                  type="info"
                  closable
                  @close="removeEdge(item.edgeId)"
                >{{ item.name }}</el-tag>
                <el-button link type="danger" size="small" @click="traceWeakChain">溯源前置链</el-button>
                <el-button
                  v-if="tracedNodeIds.length > 1"
                  link
                  type="primary"
                  size="small"
                  @click="openAiGenerate(tracedNodeIds)"
                >
                  针对前置链 AI 出题 ({{ tracedNodeIds.length }}点)
                </el-button>
                <el-button
                  link
                  type="success"
                  size="small"
                  @click="openQuickCompose()"
                >
                  {{ tracedNodeIds.length > 1 ? `一键组巩固卷 (${tracedNodeIds.length}点)` : '一键组巩固卷' }}
                </el-button>
              </div>
            </div>

            <!-- 正文 -->
            <template v-if="dtab === 'body'">
              <div v-if="editing" class="edit-form">
                <div class="edit-row">
                  <el-input v-model="draftTitle" size="small" placeholder="知识卡标题" style="flex: 1" />
                  <el-select v-model="draftType" size="small" style="width: 110px">
                    <el-option v-for="(label, val) in K.ENTRY_TYPE_LABEL" :key="val" :label="label" :value="val" />
                  </el-select>
                  <el-input v-model="draftSourceRef" size="small" placeholder="来源资料/页码" style="width: 160px" />
                </div>
                <el-input
                  v-model="draft"
                  type="textarea"
                  :rows="12"
                  maxlength="4000"
                  show-word-limit
                />
              </div>
              <MathText
                v-else
                tag="div"
                class="prose zf-prose"
                :source="selectedEntry.content || '（正文为空）'"
              />
              <div v-if="rewrites.some((r) => r.status === 'PENDING')" class="note warn">
                有 1 条重构候选待审核，采纳后正文会升到 v{{ (selectedEntry.current_version_no ?? 0) + 1 }}
              </div>
            </template>

            <!-- 题目 -->
            <template v-else-if="dtab === 'qs'">
              <div v-if="refs.length" class="qlist">
                <div v-for="r in refs" :key="r.id" class="qitem">
                  <span class="mono muted">v{{ r.version_no }}</span>
                  <span class="txt">{{ r.question_title || `题目 ${r.question_id}` }}</span>
                  <span class="tag">{{ r.source === 'AI' ? 'AI 引用' : '手工绑定' }}</span>
                </div>
              </div>
              <EmptyState v-else text="还没有题目显式引用这张卡；绑知识点会覆盖该点下全部卡" />
            </template>

            <!-- 掌握度 -->
            <template v-else>
              <div class="field">
                <div class="field__label">这张卡的使用情况</div>
                <div class="kh-kpis">
                  <StatTile density="sm" align="center" label="引用题数" :value="refs.length" />
                  <StatTile density="sm" align="center" label="AI 引用次数" :value="selectedEntry.cited_count ?? 0" />
                  <StatTile density="sm" align="center" label="被采纳次数" :value="selectedEntry.adopted_count ?? 0" />
                </div>
              </div>
              <div class="field">
                <div class="field__label">
                  所属任务的掌握度
                  <el-button link size="small" :loading="masteryLoading" @click="loadMastery">刷新</el-button>
                </div>
                <div v-if="masteryLoading" class="muted">读取中…</div>
                <template v-else-if="mastery && mastery.tasks.length">
                  <div v-for="t in mastery.tasks" :key="t.task_id" class="mtask">
                    <div class="mtask__row">
                      <span class="mtask__name">{{ t.task_name || `任务 ${t.task_id}` }}</span>
                      <b v-if="t.mastery_task != null" class="mtask__v">{{ (t.mastery_task * 100).toFixed(1) }}%</b>
                      <span v-else class="muted">暂无数据</span>
                    </div>
                    <el-progress
                      v-if="t.mastery_task != null"
                      :percentage="Math.round(t.mastery_task * 100)" :stroke-width="6" :show-text="false"
                    />
                    <div class="mtask__m">
                      {{ t.students }} 名学生 · {{ t.node_count }} 个知识点 · 证据权重 {{ t.evidence_weight }}
                    </div>
                  </div>
                </template>
                <p v-else class="muted">这个任务还没有掌握度数据（学生作答并批改后才有）。</p>
              </div>
              <div class="field">
                <div class="field__label">引用本卡的题</div>
                <div class="kh-kpis">
                  <StatTile density="sm" align="center" label="显式绑卡的题" :value="mastery?.question_accuracy.explicit_questions ?? 0" />
                  <StatTile density="sm" align="center" label="作答人次" :value="mastery?.question_accuracy.answered ?? 0" />
                  <StatTile
                    density="sm"
                    align="center"
                    label="通过率"
                    :value="mastery?.question_accuracy.correct_rate != null ? (mastery.question_accuracy.correct_rate * 100).toFixed(1) + '%' : '—'"
                  />
                </div>
                <p class="muted">
                  这里的数字是<b>题</b>的口径（通过率按作答人次加权），与上面的任务掌握度并列展示，不合成一个分数。
                  绑知识点的题不会出现在「显式绑卡」里——它覆盖该点下全部卡。
                </p>
                <el-button size="small" @click="router.push({ name: 'Classroom' })">去班级学情</el-button>
              </div>
            </template>
          </div>

          <footer class="detail__foot">
            <template v-if="editing">
              <el-button type="primary" :loading="saving" @click="saveBody">保存（升版）</el-button>
              <el-button @click="editing = false; draft = selectedEntry.content">取消</el-button>
            </template>
            <template v-else>
              <el-button @click="startEdit">编辑</el-button>
              <el-button type="primary" plain @click="openAiGenerate()">AI 出题</el-button>
              <el-button @click="goQuestionList">查看相关题</el-button>
              <el-button v-if="selectedEntry.status === 'DRAFT'" type="primary" @click="publish">发布</el-button>
            </template>
            <span class="spacer" />
            <el-button v-if="versions.length > 1" link size="small" @click="versionOpen = true">
              历史版本 ({{ versions.length }})
            </el-button>
          </footer>
        </template>
        <EmptyState v-else text="从左侧选一个知识点，再选一张卡">
          <template v-if="selectedNodeId" #action>
            <el-button type="primary" size="small" @click="openCreateCard">+ 为「{{ selectedNodeName }}」新建知识卡</el-button>
          </template>
        </EmptyState>
      </section>
    </div>

    <el-dialog v-model="createOpen" :title="`新建知识卡 · ${selectedNodeName}`" width="540px">
      <div class="edit-form">
        <div class="edit-row">
          <el-input v-model="newCard.title" placeholder="知识卡标题" style="flex: 1" />
          <el-select v-model="newCard.entry_type" style="width: 120px">
            <el-option v-for="(label, val) in K.ENTRY_TYPE_LABEL" :key="val" :label="label" :value="val" />
          </el-select>
        </div>
        <el-input v-model="newCard.source_ref" placeholder="来源资料/页码（选填，如：教材 P12）" />
        <el-input v-model="newCard.content" type="textarea" :rows="6" placeholder="输入独立可读的知识条目正文…" maxlength="4000" show-word-limit />
      </div>
      <template #footer>
        <el-button @click="createOpen = false">取消</el-button>
        <el-button type="primary" :loading="creating" @click="submitNewCard">保存</el-button>
      </template>
    </el-dialog>
    <el-dialog v-model="versionOpen" title="历史版本" width="460px">
      <div class="vline">
        <div v-for="(v, i) in versions" :key="v.id" class="vitem" :class="{ cur: i === 0 }">
          <div class="vt">v{{ v.version_no }}<span v-if="i === 0" class="tag ok">当前</span></div>
          <div class="vm">{{ v.change_note || '无说明' }} · {{ v.created_at?.slice(0, 16) }}</div>
        </div>
      </div>
    </el-dialog>

    <el-dialog v-model="composeOpen" title="薄弱巩固卷 · 快速组卷" width="520px">
      <div class="edit-form">
        <div class="field__label" style="margin-bottom: 0">试卷名称</div>
        <el-input v-model="composeTitle" placeholder="输入巩固卷标题" />
        <div class="field__label" style="margin-bottom: 0; margin-top: 6px">
          目标知识点 ({{ composeNodeIds.length }})
        </div>
        <div class="graph-edges">
          <el-tag
            v-for="nid in composeNodeIds"
            :key="nid"
            size="small"
            closable
            @close="removeComposeNode(nid)"
          >{{ nodeNameById.get(nid) || `#${nid}` }}</el-tag>
        </div>
        <div class="field__label" style="margin-bottom: 0; margin-top: 6px">题型配比（仅抽取已审核且配图确认的题目）</div>
        <el-table :data="composeSections" size="small">
          <el-table-column label="题型" prop="label" width="100" />
          <el-table-column label="题量">
            <template #default="{ row }">
              <el-input-number v-model="row.count" :min="0" :max="30" size="small" controls-position="right" style="width: 90px" />
            </template>
          </el-table-column>
          <el-table-column label="每题分值">
            <template #default="{ row }">
              <el-input-number v-model="row.score_each" :min="1" :max="20" size="small" controls-position="right" style="width: 90px" />
            </template>
          </el-table-column>
        </el-table>
      </div>
      <template #footer>
        <el-button @click="composeOpen = false">取消</el-button>
        <el-button type="primary" :loading="composeBusy" @click="submitQuickCompose">
          生成并进入组卷
        </el-button>
      </template>
    </el-dialog>

    <AiGenerateDrawer
      v-model="aiGenOpen"
      :preset-course-id="courseId"
      :preset-node-ids="aiPresetNodes"
      @open-question="(id) => router.push({ name: 'QuestionList', query: { open: String(id) } })"
    />
  </div>
</template>

<style scoped>
.kbh { display: flex; flex-direction: column; gap: var(--zf-space-4); }
.course {
  display: inline-flex; align-items: center; gap: var(--zf-space-2); height: 34px;
  padding: 0 10px; border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md); background: var(--zf-bg-surface); cursor: default;
}
.course__label { font-size: var(--zf-text-xs); color: var(--zf-text-tertiary); }
.course__meta { font-size: var(--zf-text-xs); color: var(--zf-text-tertiary); font-variant-numeric: tabular-nums; }
.problembar {
  display: flex; align-items: center; gap: 10px; padding: 6px var(--zf-space-3);
  border: 1px solid var(--zf-border); border-radius: var(--zf-radius-md);
  background: var(--zf-bg-subtle); font-size: var(--zf-text-sm); color: var(--zf-text-secondary);
}

.kbw { display: grid; grid-template-columns: var(--tree-w, 340px) 8px minmax(0, 1fr); gap: 0; }
.kbw.graph-mode { grid-template-columns: minmax(520px, 1.4fr) 8px minmax(340px, 1fr); }
.panel { background: var(--zf-bg-surface); border: 1px solid var(--zf-border); border-radius: var(--zf-radius-lg); overflow: hidden; }
.panel__head { height: 42px; display: flex; align-items: center; gap: var(--zf-space-2); padding: 0 var(--zf-space-3); border-bottom: 1px solid var(--zf-border-subtle); }
.panel__head h2 { margin: 0; font-size: var(--zf-text-sm); font-weight: var(--zf-weight-medium); color: var(--zf-text-secondary); }
.panel__head .muted { font-size: var(--zf-text-xs); color: var(--zf-text-tertiary); }
.panel__body { padding: var(--zf-space-2); max-height: calc(100vh - 210px); overflow: auto; }
.spacer { flex: 1; }
.muted { color: var(--zf-text-tertiary); }
.mtask { padding: var(--zf-space-2) 0; border-bottom: 1px dashed var(--zf-border-subtle); }
.mtask:last-child { border-bottom: none; }
.mtask__row { display: flex; align-items: baseline; gap: var(--zf-space-2); }
.mtask__name { flex: 1; font-size: var(--zf-text-sm); color: var(--zf-text-primary); }
.mtask__v { font-size: var(--zf-text-md); color: var(--zf-text-primary); }
.mtask__m { margin-top: 3px; font-size: var(--zf-text-xs); color: var(--zf-text-tertiary); }
.mono { font-family: var(--zf-font-mono); font-size: var(--zf-text-xs); }

.part { margin: 10px 6px var(--zf-space-1); font-size: var(--zf-text-xs); color: var(--zf-text-tertiary); letter-spacing: .3px; }
.row {
  width: 100%; display: flex; align-items: center; gap: 6px; height: 30px;
  padding: 0 6px; border: 0; background: transparent; border-radius: var(--zf-radius-sm);
  color: var(--zf-text-secondary); font-size: var(--zf-text-base); text-align: left; cursor: pointer;
}
.row:hover { background: var(--zf-bg-hover); color: var(--zf-text-primary); }
.row.active { background: var(--zf-brand-subtle); color: var(--zf-brand); font-weight: var(--zf-weight-medium); }
.row .label { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.row.lv2 { padding-left: 22px; }
.row.lv3 { padding-left: var(--zf-space-10); font-size: var(--zf-text-sm); }
.row.lv4 { padding-left: 58px; font-size: var(--zf-text-sm); height: 28px; color: var(--zf-text-tertiary); }
.row.lv4.active { color: var(--zf-brand); }
.caret { width: 0; height: 0; border-left: 5px solid currentColor; border-top: 4px solid transparent; border-bottom: 4px solid transparent; opacity: .55; transition: transform .14s; }
.row.open .caret { transform: rotate(90deg); }
.dot { width: 5px; height: 5px; border-radius: 50%; background: currentColor; opacity: .45; }
.carddot { width: 5px; height: 5px; border-radius: var(--zf-radius-xs); background: currentColor; opacity: .5; }
.count { font-family: var(--zf-font-mono); font-size: var(--zf-text-xs); color: var(--zf-text-tertiary); background: var(--zf-bg-subtle); border: 1px solid var(--zf-border-subtle); border-radius: var(--zf-radius-pill); padding: 0 5px; line-height: 16px; }
.tag { font-size: var(--zf-text-xs); line-height: 16px; padding: 0 var(--zf-space-1); border-radius: var(--zf-radius-xs); border: 1px solid var(--zf-border); color: var(--zf-text-tertiary); }
.tag.brand { color: var(--zf-brand); background: var(--zf-brand-subtle); border-color: var(--zf-brand-border); }
.tag.ok { color: var(--zf-success-text); background: var(--zf-success-bg); border-color: var(--zf-success-bg); }
.tag.warn { color: var(--zf-warning-text); background: var(--zf-warning-bg); border-color: var(--zf-warning-bg); }
.tag.mono { font-family: var(--zf-font-mono); }
.draft { font-size: var(--zf-text-xs); color: var(--zf-warning-text); border: 1px solid var(--zf-warning-bg); background: var(--zf-warning-bg); border-radius: var(--zf-radius-xs); padding: 0 var(--zf-space-1); line-height: 15px; }

.splitter { cursor: col-resize; position: relative; }
.splitter::after { content: ''; position: absolute; left: 3px; top: 0; bottom: 0; width: 2px; background: var(--zf-border); border-radius: var(--zf-radius-xs); }
.splitter:hover::after, .splitter.dragging::after { background: var(--zf-brand); }

.detail { display: flex; flex-direction: column; }
.detail__head { padding: 14px var(--zf-space-4) 10px; border-bottom: 1px solid var(--zf-border-subtle); }
.detail__title { display: flex; align-items: center; gap: var(--zf-space-2); flex-wrap: wrap; }
.detail__title h2 { margin: 0; font-size: var(--zf-text-lg); font-weight: var(--zf-weight-semibold); }
.detail__meta { margin-top: var(--zf-space-2); font-size: var(--zf-text-xs); color: var(--zf-text-tertiary); display: flex; gap: 6px; flex-wrap: wrap; }
.sep { color: var(--zf-border-strong); }
.detail__tabs { display: flex; gap: 2px; padding: 0 var(--zf-space-3); border-bottom: 1px solid var(--zf-border-subtle); }
.dtab { height: 38px; padding: 0 10px; border: 0; background: none; color: var(--zf-text-secondary); font-size: var(--zf-text-sm); position: relative; cursor: pointer; }
.dtab.active { color: var(--zf-brand); font-weight: var(--zf-weight-medium); }
.dtab.active::after { content: ''; position: absolute; left: 8px; right: 8px; bottom: -1px; height: 2px; background: var(--zf-brand); border-radius: var(--zf-radius-xs); }
.cnt { font-family: var(--zf-font-mono); font-size: var(--zf-text-xs); color: var(--zf-text-tertiary); margin-left: var(--zf-space-1); }
.detail__body { padding: var(--zf-space-4) var(--zf-space-5); max-height: calc(100vh - 330px); overflow: auto; }
.prose { white-space: pre-wrap; line-height: 1.85; font-size: var(--zf-text-base); }
.note { margin-top: 14px; padding: 9px var(--zf-space-3); border-radius: var(--zf-radius-md); font-size: var(--zf-text-sm); }
.note.warn { border: 1px solid var(--zf-warning); background: var(--zf-warning-bg); color: var(--zf-warning-text); }
.span { border: 1px solid var(--zf-border); border-radius: var(--zf-radius-md); padding: 10px var(--zf-space-3); margin-bottom: var(--zf-space-2); background: var(--zf-bg-subtle); }
.span__src { font-size: var(--zf-text-sm); color: var(--zf-text-secondary); }
.span blockquote { margin: var(--zf-space-2) 0 0; padding-left: var(--zf-space-2); border-left: 2px solid var(--zf-brand-border); font-size: var(--zf-text-sm); line-height: 1.7; color: var(--zf-text-primary); }
.span__foot { display: flex; align-items: center; gap: var(--zf-space-2); margin-top: var(--zf-space-2); font-size: var(--zf-text-xs); color: var(--zf-text-tertiary); }
.qlist .qitem { display: flex; align-items: center; gap: var(--zf-space-2); padding: 9px 2px; border-bottom: 1px dashed var(--zf-border-subtle); font-size: var(--zf-text-sm); }
.qlist .qitem .txt { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.field { margin-bottom: 18px; }
.field__label { font-size: var(--zf-text-xs); color: var(--zf-text-tertiary); margin-bottom: var(--zf-space-2); }
.kh-kpis {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: var(--zf-space-3);
}
.vline { position: relative; padding-left: var(--zf-space-4); }
.vline::before { content: ''; position: absolute; left: 3px; top: 6px; bottom: 6px; width: 1px; background: var(--zf-border); }
.vitem { position: relative; padding: var(--zf-space-1) 0 var(--zf-space-3); }
.vitem::before { content: ''; position: absolute; left: -16px; top: 9px; width: 7px; height: 7px; border-radius: 50%; background: var(--zf-bg-surface); border: 1.5px solid var(--zf-border-strong); }
.vitem.cur::before { border-color: var(--zf-brand); background: var(--zf-brand-subtle); }
.vt { font-size: var(--zf-text-sm); display: flex; gap: 6px; align-items: center; }
.vm { font-size: var(--zf-text-xs); color: var(--zf-text-tertiary); margin-top: 2px; }
.detail__foot { display: flex; align-items: center; gap: var(--zf-space-2); padding: 10px var(--zf-space-4); border-top: 1px solid var(--zf-border-subtle); }
.detail__foot .muted { font-size: var(--zf-text-xs); }
.edit-form { display: flex; flex-direction: column; gap: 10px; }
.edit-row { display: flex; gap: var(--zf-space-2); align-items: center; }
.graph-node-bar {
  margin-bottom: var(--zf-space-3); padding: 10px var(--zf-space-3);
  border: 1px solid var(--zf-border); border-radius: var(--zf-radius-md);
  background: var(--zf-bg-subtle); display: flex; flex-direction: column; gap: var(--zf-space-2);
}
.graph-cards, .graph-edges { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; font-size: var(--zf-text-xs); }
.card-pill {
  padding: 2px var(--zf-space-2); border-radius: var(--zf-radius-pill); border: 1px solid var(--zf-border);
  background: var(--zf-bg-surface); font-size: var(--zf-text-xs); cursor: pointer;
}
.card-pill.on { border-color: var(--zf-brand); color: var(--zf-brand); background: var(--zf-brand-subtle); }
</style>
