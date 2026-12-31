<script setup lang="ts">
/**
 * 试卷列表 + 新建。
 *
 * ★★ 新建时**必须能选定组卷方式**，因为那决定了后续能不能自动组卷：
 *
 *     MANUAL  手动加题（自己从候选池挑）
 *     RULE    规则组卷（填抽题规则，一键自动抽）
 *
 *   而 `RULE` 又**必须同时给 `compose_config`** —— 后端会拒
 *   （「按规则组卷必须提供 compose_config」）。所以在对话框里
 *   就得让老师把大题配置填好，不能建完空卷再补。
 *
 * ★ 「同 seed 可复现」（TC-PAP-107）需要一个能被钉死的种子，
 *   所以对话框里有 `random_seed`，留空则由后端随机生成。
 */
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import * as api from '@/api/paper'
import type { ComposeMode, PaperBrief, PaperPurpose } from '@/api/paper'
import { getCourseTree, listCourses } from '@/api/knowledge'
import type { Course, CourseTree } from '@/api/knowledge'
import KnowledgeNodeTreePicker from '@/components/KnowledgeNodeTreePicker.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import FilterBar from '@/components/ui/FilterBar.vue'
import PageHeader from '@/components/ui/PageHeader.vue'
import RowActions, { type RowAction } from '@/components/ui/RowActions.vue'
import SelectionBar, { type BatchAction } from '@/components/ui/SelectionBar.vue'
import {
  failureSummary, runBatch, type BatchResult,
} from '@/utils/batch'

const router = useRouter()

const rows = ref<PaperBrief[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
const loading = ref(false)
const error = ref('')
const courses = ref<Course[]>([])
const filters = reactive({
  status: '', courseId: undefined as number | undefined, keyword: '',
})

const dialog = ref(false)
const creating = ref(false)
const form = reactive({
  course_id: undefined as number | undefined,
  title: '',
  purpose: 'QUIZ' as PaperPurpose,
  compose_mode: 'RULE' as ComposeMode,
  /** 学情组卷（DIAGNOSIS）必填：本次要针对的薄弱知识点 id */
  knowledge_nodes: [] as number[],
  difficulty_expect: undefined as number | undefined,
  random_seed: undefined as number | undefined,
  sections: [
    {
      type: 'SINGLE_CHOICE',
      count: 10,
      score_each: 4,
      difficulty_range: [1, 5] as [number, number],
      title: '一、单项选择题',
    },
  ] as api.ComposeSection[],
})

const PURPOSE_LABEL: Record<string, string> = {
  EXAM: '考试',
  QUIZ: '小测',
  HOMEWORK: '作业',
  PRACTICE: '练习',
}

const typeOptions = Object.entries(api.QUESTION_TYPE_LABEL).map(([value, label]) => ({
  value,
  label,
}))

const expectTotal = computed(() =>
  form.sections.reduce((s, x) => s + (Number(x.count) || 0), 0),
)
const expectScore = computed(() =>
  form.sections.reduce(
    (s, x) =>
      s +
      (x.type === 'FILL_BLANK' && Number(x.target_score) > 0
        ? Number(x.target_score)
        : (Number(x.count) || 0) * (Number(x.score_each) || 0)),
    0,
  ),
)

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const d = await api.listPapers({
      page: page.value,
      pageSize: pageSize.value,
      status: filters.status || undefined,
      courseId: filters.courseId,
      keyword: filters.keyword.trim() || undefined,
    })
    rows.value = d.items
    total.value = d.total
  } catch (e) {
    error.value = String((e as Error)?.message ?? e)
    rows.value = []
    total.value = 0
  } finally {
    loading.value = false
  }
}

onMounted(async () => {
  try {
    const d = await listCourses()
    courses.value = d.items
    if (courses.value.length) form.course_id = courses.value[0].id
  } catch {
    courses.value = []
  }
  await load()
})

function openCreate(): void {
  form.title = ''
  form.purpose = 'QUIZ'
  form.compose_mode = 'RULE'
  form.knowledge_nodes = []
  form.difficulty_expect = undefined
  form.random_seed = undefined
  aiBlueprintIntent.value = ''
  form.sections = [
    {
      type: 'SINGLE_CHOICE',
      count: 10,
      score_each: 4,
      difficulty_range: [1, 5],
      title: '一、单项选择题',
    },
  ]
  dialog.value = true
  void loadNodeOptions()
}

const aiBlueprintIntent = ref('')
const aiBlueprintLoading = ref(false)

async function handleAiBlueprint(): Promise<void> {
  if (!form.course_id) {
    ElMessage.warning('请先选择课程')
    return
  }
  const intent = aiBlueprintIntent.value.trim()
  if (!intent) {
    ElMessage.warning('请先输入组卷意图，例如：期中测验，20 题 100 分')
    return
  }
  aiBlueprintLoading.value = true
  try {
    const plan = await api.planPaperBlueprint({
      course_id: form.course_id,
      intent,
      purpose: form.purpose,
      node_ids: form.knowledge_nodes.length ? [...form.knowledge_nodes] : undefined,
    })
    if (plan.sections?.length) {
      form.sections = plan.sections.map((s) => ({
        type: s.type,
        count: s.count,
        score_each: s.score_each,
        difficulty_range: s.difficulty_range,
        title: s.title,
      }))
    }
    if (plan.focus_node_ids?.length) {
      form.knowledge_nodes = plan.focus_node_ids
    }
    const scopeTxt = plan.matched_scope_summary ? `（${plan.matched_scope_summary}）` : ''
    ElMessage.success(
      `已按 AI 蓝图回填 ${plan.total_questions} 题 / ${plan.estimated_total_score} 分${scopeTxt}`,
    )
  } catch (e) {
    ElMessage.error(String((e as Error)?.message ?? e))
  } finally {
    aiBlueprintLoading.value = false
  }
}

/**
 * 学情组卷的知识点候选（当前课程知识树摊平成 NODE）。
 *
 * ★ 只在切到 `DIAGNOSIS` 时才拉 —— 规则/手动组卷用不到，
 *   提前拉一次等于让老师等一个用不上的请求。
 * ★ 必须摊平成 `level === 'NODE'`：把章/任务的 id 传进
 *   `knowledge_nodes` 筛不出任何题，表现为「候选池为空」而不是报错。
 */
const courseTree = ref<CourseTree | null>(null)
const nodesLoading = ref(false)

async function loadNodeOptions(): Promise<void> {
  if (!form.course_id) {
    courseTree.value = null
    return
  }
  nodesLoading.value = true
  try {
    courseTree.value = await getCourseTree(form.course_id)
  } catch (e) {
    courseTree.value = null
    ElMessage.error((e as Error).message || '读取知识点失败')
  } finally {
    nodesLoading.value = false
  }
}

watch(
  () => form.course_id,
  () => {
    // 换课程后旧知识点 id 必然失效，必须清空 —— 留着就是错卷
    form.knowledge_nodes = []
    if (dialog.value) void loadNodeOptions()
  },
)

async function handleCreate(autoCompose = false): Promise<void> {
  if (!form.course_id || !form.title.trim()) {
    ElMessage.warning('请填写课程与标题')
    return
  }
  const needsSections =
    form.compose_mode === 'RULE' || form.compose_mode === 'DIAGNOSIS'
  if (needsSections && !form.sections.length) {
    ElMessage.warning('该组卷方式必须至少配置一个大题')
    return
  }
  if (form.compose_mode === 'DIAGNOSIS' && !form.knowledge_nodes.length) {
    // ★ 不选知识点时后端会照常出卷、并在说明里写一个空清单 ——
    //   那就与规则组卷完全一样了，老师却以为「按弱项出的」。
    ElMessage.warning('学情组卷必须选择至少一个知识点，否则与规则组卷没有区别')
    return
  }
  creating.value = true
  try {
    const p = await api.createPaper({
      course_id: form.course_id,
      title: form.title.trim(),
      purpose: form.purpose,
      compose_mode: form.compose_mode,
      compose_config:
        form.compose_mode === 'MANUAL'
          ? undefined
          : {
              sections: form.sections.map((s) => ({
                ...s,
                count: Number(s.count),
                score_each: Number(s.score_each),
                ...(s.type === 'FILL_BLANK' && Number(s.target_score) > 0
                  ? { target_score: Number(s.target_score) }
                  : {}),
              })),
              ...(form.knowledge_nodes.length
                ? { knowledge_nodes: [...form.knowledge_nodes] }
                : {}),
            },
      difficulty_expect: form.difficulty_expect ?? null,
      random_seed: form.random_seed ?? null,
    })
    if (autoCompose && needsSections) {
      try {
        await api.composeByRule(p.id, { allow_partial: false })
        ElMessage.success('已创建并完成组卷')
      } catch (ce) {
        // 候选不足等业务分支：照样跳到组卷页看缺口清单
        ElMessage.warning(
          ce instanceof Error ? `已创建，但自动组卷有提示：${ce.message}` : '已创建，请到工作台查看缺口',
        )
      }
    } else {
      ElMessage.success('已创建，正在打开组卷工作台')
    }
    dialog.value = false
    await router.push({ name: 'PaperCompose', params: { id: p.id } })
  } catch (e) {
    ElMessage.error(String((e as Error)?.message ?? e))
  } finally {
    creating.value = false
  }
}

/** 行操作：组卷/预览常驻，派生进「更多」，删除（危险）永远不常驻且仅草稿可见 */
function rowActions(row: PaperBrief): RowAction[] {
  const acts: RowAction[] = [
    { key: 'compose', label: row.status === 'DRAFT' ? '继续编辑' : '查看' },
    { key: 'preview', label: '预览' },
    { key: 'duplicate', label: '复制为草稿' },
    { key: 'variant', label: '生成等值 B 卷' },
  ]
  if (row.can_edit !== false) acts.push({ key: 'rename', label: '重命名' })
  if (row.status === 'FINALIZED' && row.can_edit !== false) {
    acts.push({ key: 'archive', label: '归档', danger: true })
  }
  if (row.status === 'DRAFT') acts.push({ key: 'delete', label: '删除', danger: true })
  return acts
}

function onRowAction(key: string, row: PaperBrief): void {
  if (key === 'compose') void router.push({ name: 'PaperCompose', params: { id: row.id } })
  else if (key === 'preview') void router.push({ name: 'PaperExport', params: { id: row.id } })
  else if (key === 'duplicate') void handleDuplicate(row)
  else if (key === 'variant') void handleVariantPaper(row)
  else if (key === 'delete') void handleDelete(row)
  else if (key === 'rename') void handleRename(row)
  else if (key === 'archive') void handleArchive(row)
}

async function handleRename(row: PaperBrief): Promise<void> {
  try {
    const { value } = await ElMessageBox.prompt('试卷标题', '重命名试卷', {
      inputValue: row.title,
      inputValidator: (v) => !!v.trim() || '标题不能为空',
      confirmButtonText: '保存',
      cancelButtonText: '取消',
    })
    await api.updatePaper(row.id, { title: value.trim() })
    ElMessage.success('已重命名')
    await load()
  } catch (e) {
    if (e === 'cancel' || e === 'close') return
    ElMessage.error(String((e as Error)?.message ?? e))
  }
}

async function handleArchive(row: PaperBrief): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `归档「${row.title}」？历史作答、成绩与卷面快照都会保留。`,
      '归档试卷',
      { confirmButtonText: '归档', cancelButtonText: '取消', type: 'warning' },
    )
    await api.archivePaper(row.id)
    ElMessage.success('已归档')
    await load()
  } catch (e) {
    if (e === 'cancel' || e === 'close') return
    ElMessage.error(String((e as Error)?.message ?? e))
  }
}

async function handleDelete(row: PaperBrief): Promise<void> {
  try {
    await api.deletePaper(row.id)
    ElMessage.success(`已删除「${row.title}」`)
    await load()
  } catch (e) {
    ElMessage.error(String((e as Error)?.message ?? e))
  }
}

/** 行点击进组卷（与「组卷」按钮同一条路；按钮各自 stop） */
function onRowClick(row: PaperBrief, column?: { type?: string }): void {
  // ★ 勾选列与操作列不触发整行跳转：老师点复选框时不该被带走
  if (column?.type === 'selection') return
  void router.push({ name: 'PaperCompose', params: { id: row.id } })
}

async function handleDuplicate(row: PaperBrief): Promise<void> {
  try {
    await api.duplicatePaper(row.id)
    ElMessage.success('已派生为新卷（草稿）')
    await load()
  } catch (e) {
    ElMessage.error(String((e as Error)?.message ?? e))
  }
}

async function handleVariantPaper(row: PaperBrief): Promise<void> {
  try {
    const res = await api.generateVariantPaper(row.id, { variant_label: 'B' })
    ElMessage.success(
      `已生成等值 ${res.variant_label} 卷（替换 ${res.replaced_count}/${res.total_items} 题）`,
    )
    await router.push({ name: 'PaperCompose', params: { id: res.paper_id } })
  } catch (e) {
    ElMessage.error(String((e as Error)?.message ?? e))
  }
}

function reload(): void {
  page.value = 1
  void load()
}

/* ── 批量操作（2026-12-04）──────────────────────────────────
   ★ 只把「此刻真的能做的」放进批量条：
     归档只对已定稿、删除只对草稿。混选时按钮上写明可作用几条，
     剩下的不会被偷偷跳过 —— 数量对不上就是最典型的静默降级。 */
const selected = ref<PaperBrief[]>([])
const batchKey = ref('')
const tableRef = ref<{ clearSelection: () => void } | null>(null)

const batchActions = computed<BatchAction[]>(() => {
  const archivable = selected.value.filter(
    (r) => r.status === 'FINALIZED' && r.can_edit !== false,
  )
  const deletable = selected.value.filter((r) => r.status === 'DRAFT')
  const acts: BatchAction[] = []
  if (archivable.length) {
    acts.push({ key: 'archive', label: `归档 ${archivable.length} 份` })
  }
  if (deletable.length) {
    acts.push({ key: 'delete', label: `删除 ${deletable.length} 份`, danger: true })
  }
  return acts
})

function onSelectionChange(rows: PaperBrief[]): void {
  selected.value = rows
}

function clearSelection(): void {
  selected.value = []
  tableRef.value?.clearSelection()
}

async function onBatch(key: string): Promise<void> {
  if (key === 'archive') await batchArchive()
  else if (key === 'delete') await batchDelete()
}

async function batchArchive(): Promise<void> {
  const targets = selected.value.filter(
    (r) => r.status === 'FINALIZED' && r.can_edit !== false,
  )
  if (!targets.length) return
  try {
    await ElMessageBox.confirm(
      `归档选中的 ${targets.length} 份试卷？历史作答、成绩与卷面快照都会保留。`,
      '批量归档',
      { confirmButtonText: '归档', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  batchKey.value = 'archive'
  try {
    const r = await runBatch(targets.map((t) => t.id), (id) => api.archivePaper(id))
    reportBatch('归档', r)
    clearSelection()
    await load()
  } finally {
    batchKey.value = ''
  }
}

async function batchDelete(): Promise<void> {
  const targets = selected.value.filter((r) => r.status === 'DRAFT')
  if (!targets.length) return
  try {
    await ElMessageBox.confirm(
      `删除选中的 ${targets.length} 份草稿？删除后不可恢复。`,
      '批量删除',
      { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  batchKey.value = 'delete'
  try {
    const r = await runBatch(targets.map((t) => t.id), (id) => api.deletePaper(id))
    reportBatch('删除', r)
    clearSelection()
    await load()
  } finally {
    batchKey.value = ''
  }
}

/** ★ 部分失败必须摊开说：成功 5 条、失败 1 条时只说「已完成」是撒谎 */
function reportBatch(verb: string, r: BatchResult): void {
  if (!r.failed.length) {
    ElMessage.success(`已${verb} ${r.ok} 份`)
    return
  }
  ElMessage.warning(
    `已${verb} ${r.ok} 份，${r.failed.length} 份未成功：${failureSummary(r.failed)}`,
  )
}
</script>

<template>
  <div class="zf-stack">
    <PageHeader title="试卷">
      <template #actions>
        <el-button @click="router.push({ name: 'SheetList' })">答题卡排版</el-button>
        <el-button type="primary" @click="openCreate">新建试卷</el-button>
      </template>
    </PageHeader>

    <el-alert
      v-if="error"
      type="error"
      :closable="false"
      show-icon
      title="加载失败"
      :description="error"
    />

    <section class="zf-card">
      <FilterBar flat>
        <span class="pp-listhead__t">全部试卷</span>
        <span class="zf-dim">共 {{ total }} 份</span>
        <div class="sp"></div>
        <el-input
          v-model="filters.keyword"
          clearable
          placeholder="搜索试卷标题"
          size="small"
          style="width: 180px"
          @keyup.enter="reload"
          @clear="reload"
        />
        <el-select
          v-model="filters.status"
          clearable
          placeholder="全部状态"
          size="small"
          style="width: 140px"
          @change="reload"
        >
          <el-option
            v-for="(l, v) in api.PAPER_STATUS_LABEL"
            :key="v"
            :label="l"
            :value="v"
          />
        </el-select>
        <el-select
          v-model="filters.courseId"
          clearable
          placeholder="全部课程"
          size="small"
          style="width: 190px"
          @change="reload"
        >
          <el-option
            v-for="c in courses"
            :key="c.id"
            :label="c.name"
            :value="c.id"
          />
        </el-select>
        <template #right>
          <el-button size="small" @click="load">刷新</el-button>
        </template>
      </FilterBar>
      <SelectionBar
        :count="selected.length"
        :total="rows.length"
        :actions="batchActions"
        :busy-key="batchKey"
        @clear="clearSelection"
        @action="onBatch"
      />
      <el-table
        ref="tableRef"
        v-loading="loading"
        :data="rows"
        row-key="id"
        class="pp-table"
        @row-click="onRowClick"
        @selection-change="onSelectionChange"
      >
        <!-- ★ 勾选列固定在最左：表格可横向滚动时，勾选框不能跟着跑出视野 -->
        <el-table-column type="selection" width="44" fixed="left" />
        <el-table-column label="试卷" min-width="240">
          <template #default="{ row }">
            <div class="pp-title">{{ row.title }}</div>
            <div class="pp-id">#{{ row.id }}</div>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="92">
          <template #default="{ row }">
            <el-tag size="small" :type="api.PAPER_STATUS_TONE[row.status]">
              {{ api.PAPER_STATUS_LABEL[row.status] }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="用途" width="76">
          <template #default="{ row }">
            {{ PURPOSE_LABEL[row.purpose] ?? row.purpose }}
          </template>
        </el-table-column>
        <el-table-column label="组卷方式" width="104">
          <template #default="{ row }">
            <el-tag
              size="small"
              :type="row.compose_mode === 'RULE' ? 'success'
                : row.compose_mode === 'DIAGNOSIS' ? 'warning' : 'info'"
            >
              {{ api.COMPOSE_MODE_LABEL[row.compose_mode as ComposeMode] ?? row.compose_mode }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="题量" width="70">
          <template #default="{ row }">{{ row.item_count }}</template>
        </el-table-column>
        <el-table-column label="总分" width="76">
          <template #default="{ row }">
            {{ Number(row.total_score).toFixed(0) }}
          </template>
        </el-table-column>
        <el-table-column label="操作" width="170" fixed="right">
          <template #default="{ row }">
            <RowActions :items="rowActions(row)" @action="(k) => onRowAction(k, row)" />
          </template>
        </el-table-column>
        <template #empty>
          <EmptyState
            v-if="!loading"
            tone="guide"
            text="还没有试卷"
            action-text="新建试卷"
            @action="openCreate"
          />
        </template>
      </el-table>

      <div class="pager">
        <el-pagination
          v-model:current-page="page"
          v-model:page-size="pageSize"
          :total="total"
          :page-sizes="[20, 50, 100]"
          layout="total, sizes, prev, pager, next"
          background
          @current-change="load"
          @size-change="reload"
        />
      </div>
    </section>

    <!-- ── 新建对话框 ── -->
    <el-dialog v-model="dialog" title="新建试卷" width="720px">
      <el-form label-width="88px">
        <el-form-item label="课程">
          <el-select v-model="form.course_id" style="width: 260px">
            <el-option
              v-for="c in courses"
              :key="c.id"
              :label="`${c.name}（${c.code}）`"
              :value="c.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="标题">
          <el-input v-model="form.title" placeholder="如：2026 秋季期中考试 A 卷" />
        </el-form-item>
        <el-form-item label="用途">
          <el-select v-model="form.purpose" style="width: 160px">
            <el-option
              v-for="(l, v) in PURPOSE_LABEL"
              :key="v"
              :label="l"
              :value="v"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="组卷方式">
          <el-radio-group v-model="form.compose_mode">
            <el-radio value="RULE">规则组卷（填规则后一键自动抽题）</el-radio>
            <el-radio value="DIAGNOSIS">学情组卷（只抽所选薄弱知识点的题）</el-radio>
            <el-radio value="MANUAL">手动组卷（自己从候选池挑）</el-radio>
          </el-radio-group>
        </el-form-item>

        <el-form-item
          v-if="form.compose_mode === 'RULE' || form.compose_mode === 'DIAGNOSIS'"
          label="知识点范围"
        >
          <KnowledgeNodeTreePicker
            v-model="form.knowledge_nodes"
            :tree="courseTree"
            :loading="nodesLoading"
            max-height="220px"
          />
        </el-form-item>

        <template
          v-if="form.compose_mode === 'RULE' || form.compose_mode === 'DIAGNOSIS'"
        >
          <el-form-item label="AI 蓝图">
            <div class="zf-row" style="width: 100%">
              <el-input
                v-model="aiBlueprintIntent"
                size="small"
                placeholder="输入教学意图（如：期中摸底，20题100分，偏基础）"
                style="flex: 1"
                @keyup.enter="handleAiBlueprint"
              />
              <el-button
                size="small"
                type="primary"
                plain
                :loading="aiBlueprintLoading"
                @click="handleAiBlueprint"
              >
                AI 规划蓝图
              </el-button>
            </div>
          </el-form-item>
          <el-divider content-position="left">抽题规则</el-divider>
          <div
            v-for="(s, idx) in form.sections"
            :key="idx"
            class="sec"
          >
            <div class="zf-row">
              <el-input
                v-model="s.title"
                size="small"
                placeholder="大题标题"
                style="width: 180px"
              />
              <el-select
                v-model="s.type"
                size="small"
                style="width: 130px"
                @change="(v: string) => {
                  if (v === 'FILL_BLANK' && !(Number(s.target_score) > 0)) {
                    s.target_score = Math.max(s.score_each || 1, (s.count || 1) * (s.score_each || 1))
                  }
                }"
              >
                <el-option
                  v-for="o in typeOptions"
                  :key="o.value"
                  :label="o.label"
                  :value="o.value"
                />
              </el-select>
              <el-input-number
                v-model="s.count"
                size="small"
                :min="1"
                :max="200"
                controls-position="right"
                style="width: 100px"
              />
              <span class="zf-dim">题 ×</span>
              <el-input-number
                v-model="s.score_each"
                size="small"
                :min="0.5"
                :max="100"
                :step="0.5"
                controls-position="right"
                style="width: 100px"
              />
              <span class="zf-dim">{{ s.type === 'FILL_BLANK' ? '分/空' : '分' }}</span>
              <template v-if="s.type === 'FILL_BLANK'">
                <span class="zf-dim">· 总分</span>
                <el-input-number
                  :model-value="Number(s.target_score) > 0 ? Number(s.target_score) : (Number(s.count) || 1) * (Number(s.score_each) || 1)"
                  size="small"
                  :min="Number(s.score_each) || 0.5"
                  :max="500"
                  :step="Number(s.score_each) || 0.5"
                  controls-position="right"
                  style="width: 96px"
                  @update:model-value="(v: number | undefined) => { s.target_score = v ?? null }"
                />
                <span class="zf-dim">
                  分({{ Math.round((Number(s.target_score) > 0 ? Number(s.target_score) : (Number(s.count) || 1) * (Number(s.score_each) || 1)) / (Number(s.score_each) || 1)) }}空)
                </span>
              </template>
              <el-button
                v-if="form.sections.length > 1"
                size="small"
                type="danger"
                text
                @click="form.sections.splice(idx, 1)"
              >
                删除
              </el-button>
            </div>
          </div>
          <el-button
            size="small"
            @click="form.sections.push({
              type: 'TRUE_FALSE', count: 5, score_each: 2,
              difficulty_range: [1, 5], title: '' })"
          >
            加大题
          </el-button>
          <p class="zf-muted" style="font-size: var(--zf-text-xs); margin-top: 8px">
            合计 <b>{{ expectTotal }}</b> 题 / <b>{{ expectScore }}</b> 分
          </p>
        </template>

        <el-divider content-position="left">可选</el-divider>
        <el-form-item label="期望难度">
          <el-input-number
            v-model="form.difficulty_expect"
            :min="1"
            :max="5"
            :step="0.1"
            controls-position="right"
            placeholder="留空自动算"
          />
        </el-form-item>
        <el-form-item label="随机种子">
          <el-input-number
            v-model="form.random_seed"
            :min="0"
            controls-position="right"
            placeholder="留空随机"
            style="width: 200px"
          />
          <span class="zf-dim" style="margin-left: 8px; font-size: var(--zf-text-xs)">
            填了就能「同种子复现同一份卷」（验收项 TC-PAP-107）
          </span>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialog = false">取消</el-button>
        <template v-if="form.compose_mode === 'RULE' || form.compose_mode === 'DIAGNOSIS'">
          <el-button :loading="creating" @click="handleCreate(false)">
            仅创建空卷
          </el-button>
          <el-button type="primary" :loading="creating" @click="handleCreate(true)">
            创建并立即组卷
          </el-button>
        </template>
        <el-button v-else type="primary" :loading="creating" @click="handleCreate(false)">
          创建并打开
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.sp {
  flex: 1;
}
.pp-listhead {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  flex-wrap: wrap;
  padding: 10px var(--zf-space-5);
  border-bottom: 1px solid var(--zf-border-subtle);
}
.pp-listhead__t {
  font-size: var(--zf-text-sm);
  font-weight: var(--zf-weight-semibold);
}
.pp-title {
  font-size: var(--zf-text-sm);
  color: var(--zf-text-primary);
}
.pp-id {
  font-family: var(--zf-font-mono);
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}
.pp-table :deep(.el-table__row) {
  cursor: pointer;
}
.pager {
  display: flex;
  justify-content: flex-end;
  padding: var(--zf-space-4) var(--zf-space-5);
  border-top: 1px solid var(--zf-border-subtle);
}
.sec {
  padding: var(--zf-space-2) 0;
}
</style>
