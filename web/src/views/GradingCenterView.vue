<script setup lang="ts">
/**
 * 批改中心（`/grading`）：跨班待批队列总控台。
 */
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'

import * as G from '@/api/grading'
import * as O from '@/api/org'
import EmptyState from '@/components/ui/EmptyState.vue'
import PageHeader from '@/components/ui/PageHeader.vue'
import StatTile from '@/components/ui/StatTile.vue'

const router = useRouter()
const loading = ref(false)
const error = ref('')
const board = ref<G.GradingBoard | null>(null)
const classrooms = ref<O.Classroom[]>([])

type MetricFilter = '' | 'manual' | 'review' | 'ai_tags' | 'unassigned'

const filters = reactive({
  scope: 'todo' as 'todo' | 'all',
  classroomId: undefined as number | undefined,
  keyword: '',
  metric: '' as MetricFilter,
})

function toggleMetric(m: MetricFilter): void {
  filters.metric = filters.metric === m ? '' : m
}

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    board.value = await G.getGradingBoard({
      scope: filters.scope,
      classroomId: filters.classroomId,
      limit: 40,
    })
  } catch (e) {
    error.value = e instanceof Error ? e.message : '加载待批列表失败'
    board.value = null
  } finally {
    loading.value = false
  }
}

onMounted(async () => {
  await load()
  try {
    classrooms.value = await O.listClassrooms()
  } catch {
    /* 班级下拉失败不阻断列表 */
  }
})

const shownItems = computed(() => {
  const kw = filters.keyword.trim().toLowerCase()
  let items = board.value?.items ?? []
  if (filters.metric === 'manual') {
    items = items.filter((it) => it.pending_manual_count > 0)
  } else if (filters.metric === 'review') {
    items = items.filter((it) => it.needs_review_count > 0)
  } else if (filters.metric === 'ai_tags') {
    items = items.filter((it) => it.pending_ai_tags_count > 0)
  } else if (filters.metric === 'unassigned') {
    items = items.filter((it) => it.unassigned_scan_count > 0)
  }
  if (!kw) return items
  return items.filter(
    (it) =>
      it.title.toLowerCase().includes(kw) ||
      it.classroom_name.toLowerCase().includes(kw) ||
      it.paper_title.toLowerCase().includes(kw),
  )
})

function primaryAction(row: G.GradingBoardItem): 'review' | 'tags' | 'analytics' {
  if (row.pending_manual_count > 0 || row.needs_review_count > 0) return 'review'
  if (row.pending_ai_tags_count > 0) return 'tags'
  return 'analytics'
}
</script>

<template>
  <div class="zf-stack">
    <PageHeader title="批改" />

    <el-alert
      v-if="error"
      type="error"
      :closable="false"
      show-icon
      :title="error"
    />

    <!-- 汇总指标（点击筛选对应队列） -->
    <div v-if="board" class="gc-kpis">
      <StatTile
        density="md"
        interactive
        label="待处理作业"
        :value="board.totals.assignments_todo"
        :active="filters.metric === ''"
        @click="filters.metric = ''"
      />
      <StatTile
        density="md"
        interactive
        label="待人工批改题次"
        :value="board.totals.pending_manual"
        tone="warning"
        :active="filters.metric === 'manual'"
        @click="toggleMetric('manual')"
      />
      <StatTile
        density="md"
        interactive
        label="机器存疑待确认"
        :value="board.totals.needs_review"
        tone="warning"
        :active="filters.metric === 'review'"
        @click="toggleMetric('review')"
      />
      <StatTile
        density="md"
        interactive
        label="AI 错因待核实"
        :value="board.totals.pending_ai_tags"
        :active="filters.metric === 'ai_tags'"
        @click="toggleMetric('ai_tags')"
      />
      <StatTile
        density="md"
        interactive
        label="未归属扫描页"
        :value="board.totals.unassigned_scans"
        :tone="board.totals.unassigned_scans > 0 ? 'warning' : 'default'"
        :active="filters.metric === 'unassigned'"
        @click="toggleMetric('unassigned')"
      />
    </div>

    <section class="zf-card">
      <div class="gc-head">
        <el-radio-group v-model="filters.scope" size="small" @change="load">
          <el-radio-button value="todo">待处理</el-radio-button>
          <el-radio-button value="all">全部已发布</el-radio-button>
        </el-radio-group>
        <el-select
          v-model="filters.classroomId"
          clearable
          filterable
          size="small"
          placeholder="全部班级"
          style="width: 160px"
          @change="load"
        >
          <el-option
            v-for="c in classrooms"
            :key="c.id"
            :label="c.name"
            :value="c.id"
          />
        </el-select>
        <el-input
          v-model="filters.keyword"
          clearable
          size="small"
          placeholder="搜索作业 / 试卷"
          style="width: 200px"
        />
        <div style="flex: 1" />
        <el-button size="small" :loading="loading" @click="load">刷新</el-button>
      </div>

      <el-table v-loading="loading" :data="shownItems" row-key="assignment_id">
        <el-table-column label="作业" min-width="200" show-overflow-tooltip>
          <template #default="{ row }">
            <a
              href="javascript:void(0)"
              @click="router.push({ name: 'AssignmentReview', params: { id: row.assignment_id } })"
            >
              {{ row.title }}
            </a>
          </template>
        </el-table-column>
        <el-table-column prop="classroom_name" label="班级" min-width="140" show-overflow-tooltip />
        <el-table-column label="已交" width="90">
          <template #default="{ row }">
            <span class="gc-num">{{ row.submitted_count }}/{{ row.total_students }}</span>
          </template>
        </el-table-column>
        <el-table-column label="待批改 / 核对" min-width="240">
          <template #default="{ row }">
            <div class="zf-row" style="flex-wrap: wrap; gap: 6px">
              <el-tag
                v-if="row.pending_manual_count > 0"
                size="small"
                type="warning"
                class="gc-taglink"
                @click="router.push({ name: 'AssignmentReview', params: { id: row.assignment_id } })"
              >
                待批 {{ row.pending_manual_count }}
              </el-tag>
              <el-tag
                v-if="row.needs_review_count > 0"
                size="small"
                type="danger"
                class="gc-taglink"
                @click="router.push({ name: 'AssignmentReview', params: { id: row.assignment_id }, query: { filter: 'review' } })"
              >
                存疑 {{ row.needs_review_count }}
              </el-tag>
              <el-tag
                v-if="row.pending_ai_tags_count > 0"
                size="small"
                type="info"
                class="gc-taglink"
                @click="router.push({ name: 'GradingErrorTags', params: { id: row.assignment_id } })"
              >
                错因 {{ row.pending_ai_tags_count }}
              </el-tag>
              <el-tag
                v-if="row.unassigned_scan_count > 0"
                size="small"
                type="warning"
                class="gc-taglink"
                @click="router.push({ name: 'SheetScan', query: { assignment_id: String(row.assignment_id), review: 'pending' } })"
              >
                未归属页 {{ row.unassigned_scan_count }}
              </el-tag>
              <span v-if="row.pending_total === 0" class="zf-dim">已清零</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="296" fixed="right">
          <template #default="{ row }">
            <div class="gc-ops">
              <el-button
                size="small"
                :type="primaryAction(row) === 'review' ? 'primary' : undefined"
                link
                @click="router.push({ name: 'AssignmentReview', params: { id: row.assignment_id } })"
              >
                按题阅卷
              </el-button>
              <el-button
                size="small"
                link
                @click="router.push({ name: 'GradingWorkbench', params: { id: row.assignment_id } })"
              >
                按人批改
              </el-button>
              <el-button
                size="small"
                :type="primaryAction(row) === 'tags' ? 'primary' : undefined"
                link
                @click="router.push({ name: 'GradingErrorTags', params: { id: row.assignment_id } })"
              >
                错因核实
              </el-button>
              <el-button
                size="small"
                :type="primaryAction(row) === 'analytics' ? 'primary' : undefined"
                link
                @click="router.push({ name: 'AssignmentAnalytics', params: { id: row.assignment_id } })"
              >
                学情分析
              </el-button>
            </div>
          </template>
        </el-table-column>
        <template #empty>
          <EmptyState
            v-if="!loading"
            :text="filters.scope === 'todo' ? '当前没有待批改的作业' : '还没有已发布的作业'"
            :action-text="filters.scope === 'todo' ? '查看全部已发布' : '去作业布置'"
            @action="filters.scope === 'todo' ? (filters.scope = 'all', load()) : router.push({ name: 'AssignmentList' })"
          />
        </template>
      </el-table>
    </section>
  </div>
</template>

<style scoped>
.gc-kpis {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: var(--zf-space-3);
}
@media (max-width: 1024px) {
  .gc-kpis { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
.gc-taglink {
  cursor: pointer;
}
.gc-head {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  flex-wrap: wrap;
  padding: 12px var(--zf-space-5);
  border-bottom: 1px solid var(--zf-border-subtle);
}
.gc-num {
  font-variant-numeric: tabular-nums;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}
.gc-ops {
  display: inline-flex;
  align-items: center;
  gap: var(--zf-space-3);
  white-space: nowrap;
}
.gc-ops :deep(.el-button + .el-button) {
  margin-left: 0;
}
</style>
