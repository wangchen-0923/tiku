<script setup lang="ts">
/**
 * 学情中心（`/analytics`）：跨场次班级学情、成绩趋势、待关注学生与任务掌握度总控台。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import * as A from '@/api/analytics'
import * as O from '@/api/org'
import EmptyState from '@/components/ui/EmptyState.vue'
import PageHeader from '@/components/ui/PageHeader.vue'
import StatTile from '@/components/ui/StatTile.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import BarList from '@/components/viz/BarList.vue'
import LineChart from '@/components/viz/LineChart.vue'
import Sparkline from '@/components/viz/Sparkline.vue'
import { parseWatchTrendValues, type LinePointInput } from '@/components/viz/vizMath'

const route = useRoute()
const router = useRouter()

const classrooms = ref<O.Classroom[]>([])
const classroomId = ref<number | undefined>(undefined)
const loadingClassrooms = ref(false)
const loading = ref(false)
const error = ref('')

const overview = ref<A.ClassroomOverview | null>(null)
const examsData = ref<A.ClassroomExams | null>(null)

const examsReversed = computed(() =>
  [...(examsData.value?.exams ?? [])].reverse(),
)

const measuredExams = computed(() =>
  (examsData.value?.exams ?? []).filter((e) => e.mean_rate !== null),
)

const measuredExamCount = computed(() => measuredExams.value.length)

const hoveredExamId = ref<number | null>(null)

const trendChartData = computed<LinePointInput[]>(() =>
  (examsData.value?.exams ?? []).map((e) => ({
    key: e.assignment_id,
    label: e.date.slice(5),
    value: e.mean_rate !== null ? Math.round(e.mean_rate * 100) : null,
    meta: e.title,
  })),
)

const activeChartIdx = computed<number | null>({
  get() {
    if (hoveredExamId.value === null) return null
    const idx = trendChartData.value.findIndex((d) => d.key === hoveredExamId.value)
    return idx >= 0 ? idx : null
  },
  set(idx) {
    if (idx === null || idx < 0 || idx >= trendChartData.value.length) {
      hoveredExamId.value = null
      return
    }
    hoveredExamId.value = Number(trendChartData.value[idx].key)
  },
})

function examRowClass({ row }: { row: A.ClassExam }): string {
  return hoveredExamId.value === row.assignment_id ? 'zf-row-active' : ''
}

// ── 关注学生个人薄弱点抽屉 ──
const watchDrawer = ref(false)
const watchStudent = ref<A.WatchItem | null>(null)
const watchLoading = ref(false)
const watchError = ref('')
const watchWeak = ref<A.WeakNodesResult | null>(null)
const watchMastery = ref<A.MasteryResult | null>(null)

async function openWatchDetail(w: A.WatchItem): Promise<void> {
  watchStudent.value = w
  watchDrawer.value = true
  watchLoading.value = true
  watchError.value = ''
  try {
    const [wk, ms] = await Promise.all([
      A.getWeakNodes(w.student_id),
      A.getStudentMastery(w.student_id),
    ])
    watchWeak.value = wk
    watchMastery.value = ms
  } catch (e) {
    watchError.value = e instanceof Error ? e.message : '加载学生学情失败'
    watchWeak.value = null
    watchMastery.value = null
  } finally {
    watchLoading.value = false
  }
}

function fmtPct(v: number | null | undefined, emptyText = '未测评'): string {
  if (v === null || v === undefined) return emptyText
  return `${Math.round(v * 100)}%`
}

function fmtDelta(v: number | null | undefined): string {
  if (v === null || v === undefined) return '—'
  const pts = (v * 100).toFixed(1)
  return v >= 0 ? `+${pts}%` : `${pts}%`
}

function masteryColor(v: number | null | undefined): string {
  if (v === null || v === undefined) return 'var(--zf-mastery-na)'
  if (v < 0.4) return 'var(--zf-mastery-0)'
  if (v < 0.6) return 'var(--zf-mastery-2)'
  if (v < 0.8) return 'var(--zf-mastery-3)'
  return 'var(--zf-mastery-4)'
}

function masteryBarTone(v: number): 'danger' | 'warning' | 'brand' | 'success' {
  if (v < 0.4) return 'danger'
  if (v < 0.6) return 'warning'
  if (v < 0.8) return 'brand'
  return 'success'
}

const watchMasteryBars = computed(() =>
  (watchMastery.value?.items ?? []).map((it) => ({
    key: it.node_id,
    label: it.node_name,
    subLabel: `作答 ${it.answered_count} 次`,
    value: Math.round(it.mastery * 100),
    max: 100,
    displayValue: `${Math.round(it.mastery * 100)}%`,
    tone: masteryBarTone(it.mastery),
  })),
)

function watchTone(reason: A.WatchItem['reason']): 'danger' | 'warning' | 'success' {
  if (reason === 'DROP_STREAK' || reason === 'FAIL_TWICE') return 'danger'
  return 'success'
}

async function loadAnalytics(): Promise<void> {
  if (!classroomId.value) {
    overview.value = null
    examsData.value = null
    return
  }
  loading.value = true
  error.value = ''
  try {
    const [ov, ex] = await Promise.all([
      A.getClassroomOverview(classroomId.value),
      A.classroomExams(classroomId.value),
    ])
    overview.value = ov
    examsData.value = ex
  } catch (e) {
    error.value = e instanceof Error ? e.message : '加载班级学情失败'
    overview.value = null
    examsData.value = null
  } finally {
    loading.value = false
  }
}

onMounted(async () => {
  loadingClassrooms.value = true
  try {
    classrooms.value = await O.listClassrooms()
    const qCid = Number(route.query.classroom_id)
    if (qCid && classrooms.value.some((c) => c.id === qCid)) {
      classroomId.value = qCid
    } else if (classrooms.value.length > 0) {
      classroomId.value = classrooms.value[0].id
    }
  } catch (e) {
    error.value = e instanceof Error ? e.message : '加载班级列表失败'
  } finally {
    loadingClassrooms.value = false
  }
})

watch(classroomId, (cid) => {
  if (cid) {
    void router.replace({ query: { ...route.query, classroom_id: String(cid) } })
  }
  void loadAnalytics()
})
</script>

<template>
  <div class="zf-stack">
    <PageHeader title="学情">
      <template #actions>
        <el-select
          v-model="classroomId"
          placeholder="选择班级"
          style="width: 220px"
          :loading="loadingClassrooms"
        >
          <el-option
            v-for="c in classrooms"
            :key="c.id"
            :label="c.name"
            :value="c.id"
          />
        </el-select>
        <el-button :loading="loading" @click="loadAnalytics">刷新</el-button>
        <el-button
          @click="router.push({ name: 'Classroom', query: classroomId ? { c: String(classroomId) } : undefined })"
        >
          班级工作台
        </el-button>
      </template>
    </PageHeader>

    <el-alert v-if="error" type="error" :closable="false" show-icon :title="error">
      <template #default>
        <el-button size="small" style="margin-top: 6px" @click="loadAnalytics">
          重试
        </el-button>
      </template>
    </el-alert>

    <EmptyState
      v-if="!loadingClassrooms && !classrooms.length"
      tone="guide"
      text="还没有班级"
      action-text="前往班级管理"
      @action="router.push({ name: 'Classroom' })"
    >
      先创建班级并导入学生名单，发布作业并批改后即可查看学情。
    </EmptyState>

    <template v-else>
      <div class="ac-kpis">
        <StatTile density="md" label="班级人数" :value="overview?.class.student_count ?? '—'" />
        <StatTile density="md" label="已测评人数" :value="overview?.class.measured_count ?? '—'" />
        <StatTile density="md" label="班级平均掌握度" :value="fmtPct(overview?.class.avg_mastery)" />
        <StatTile density="md" label="已测场次" :value="measuredExamCount" />
      </div>

      <div v-loading="loading" class="ac-grid">
        <section class="zf-card ac-panel ac-panel--wide">
          <div class="ac-panel__head">
            <h2>历次测验成绩趋势</h2>
          </div>

          <EmptyState
            v-if="!loading && !examsReversed.length"
            tone="guide"
            text="该班暂无测验记录"
            action-text="前往作业列表"
            @action="router.push({ name: 'AssignmentList' })"
          />

          <template v-else>
            <div class="ac-trend">
              <LineChart
                v-model:active-index="activeChartIdx"
                :data="trendChartData"
                :domain="[0, 100]"
                unit="%"
                empty-text="暂无有效成绩趋势"
                @select="(item) => router.push({ name: 'AssignmentAnalytics', params: { id: Number(item.key) } })"
              />
            </div>

            <el-table
              :data="examsReversed"
              size="small"
              stripe
              :row-class-name="examRowClass"
              @cell-mouse-enter="(row: A.ClassExam) => { hoveredExamId = row.assignment_id }"
              @cell-mouse-leave="() => { hoveredExamId = null }"
            >
            <el-table-column prop="title" label="作业 / 测验" min-width="150" show-overflow-tooltip>
              <template #default="{ row }">
                <el-link
                  type="primary"
                  @click="router.push({ name: 'AssignmentAnalytics', params: { id: row.assignment_id } })"
                >
                  {{ row.title }}
                </el-link>
              </template>
            </el-table-column>
            <el-table-column prop="date" label="日期" width="98" />
            <el-table-column label="实考" width="60" align="right">
              <template #default="{ row }">
                <span class="zf-num">{{ row.answered }}</span>
              </template>
            </el-table-column>
            <el-table-column label="平均得分率" width="130" align="right">
              <template #default="{ row }">
                <span v-if="row.mean_rate === null" class="ac-muted">未测评</span>
                <span v-else class="zf-num">
                  {{ fmtPct(row.mean_rate) }}
                  <small class="ac-muted">({{ row.mean }}/{{ row.total_score }})</small>
                </span>
              </template>
            </el-table-column>
            <el-table-column label="较上次" width="80" align="right">
              <template #default="{ row }">
                <span
                  class="zf-num"
                  :class="{
                    'ac-up': row.delta_rate !== null && row.delta_rate > 0,
                    'ac-down': row.delta_rate !== null && row.delta_rate < 0,
                  }"
                >
                  {{ fmtDelta(row.delta_rate) }}
                </span>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="136">
              <template #default="{ row }">
                <el-button
                  link
                  type="primary"
                  size="small"
                  @click="router.push({ name: 'AssignmentAnalytics', params: { id: row.assignment_id } })"
                >
                  单场分析
                </el-button>
                <el-button
                  link
                  size="small"
                  @click="router.push({ name: 'AssignmentPractice', params: { id: row.assignment_id } })"
                >
                  巩固练习
                </el-button>
              </template>
            </el-table-column>
          </el-table>
          </template>
        </section>

        <section class="zf-card ac-panel">
          <div class="ac-panel__head">
            <h2>需要关注学生</h2>
          </div>
          <div v-if="!(examsData?.watch?.length)" class="ac-empty-inline">
            暂无连续下滑或多次未达标学生
          </div>
          <ul v-else class="ac-watch">
            <li
              v-for="w in examsData.watch"
              :key="`${w.student_id}-${w.reason}`"
              class="ac-watch__row ac-watch__row--click"
              @click="openWatchDetail(w)"
            >
              <div class="ac-watch__top">
                <b>{{ w.student_name }}</b>
                <StatusTag :tone="watchTone(w.reason)" variant="soft">
                  {{ w.reason_label }}
                </StatusTag>
              </div>
              <div class="ac-watch__meta">
                <span class="ac-watch__detail zf-num">{{ w.detail }}</span>
                <Sparkline
                  :values="parseWatchTrendValues(w.detail)"
                  :tone="w.reason === 'RISE' ? 'success' : 'danger'"
                />
              </div>
            </li>
          </ul>
        </section>

        <section class="zf-card ac-panel ac-panel--full">
          <div class="ac-panel__head">
            <h2>教学任务掌握度</h2>
          </div>
          <div v-if="!(overview?.tasks?.length)" class="ac-empty-inline">
            暂无课程任务掌握度数据
          </div>
          <el-table v-else :data="overview.tasks" size="small" stripe>
            <el-table-column label="任务" min-width="220">
              <template #default="{ row }">
                <div>{{ row.task_name }}</div>
                <small class="ac-muted">{{ row.course_name }} · {{ row.chapter_name }}</small>
              </template>
            </el-table-column>
            <el-table-column label="已测 / 总人数" width="120" align="right">
              <template #default="{ row }">
                <span class="zf-num">{{ row.measured_students }} / {{ row.student_count }}</span>
              </template>
            </el-table-column>
            <el-table-column label="达标 / 薄弱" width="120" align="right">
              <template #default="{ row }">
                <span class="zf-num">{{ row.mastered_students }} / {{ row.weak_students }}</span>
              </template>
            </el-table-column>
            <el-table-column label="平均掌握度" width="220">
              <template #default="{ row }">
                <span v-if="row.avg_mastery === null" class="ac-muted">未测评</span>
                <div v-else class="ac-prog">
                  <el-progress
                    :percentage="Math.round(row.avg_mastery * 100)"
                    :color="masteryColor(row.avg_mastery)"
                    :stroke-width="8"
                  />
                </div>
              </template>
            </el-table-column>
          </el-table>
        </section>
      </div>
    </template>

    <el-drawer
      v-model="watchDrawer"
      :title="watchStudent ? `${watchStudent.student_name} · 个人学情` : '个人学情'"
      size="460px"
    >
      <div v-loading="watchLoading" class="zf-stack">
        <el-alert
          v-if="watchError"
          type="error"
          :closable="false"
          show-icon
          :title="watchError"
        />
        <template v-else>
          <section>
            <h3 class="ac-subhead">薄弱知识点</h3>
            <div v-if="!watchWeak?.items?.length" class="ac-empty-inline">
              暂无薄弱知识点记录
            </div>
            <el-table v-else :data="watchWeak.items" size="small">
              <el-table-column prop="node_name" label="知识点" min-width="140" />
              <el-table-column label="掌握度" width="84" align="right">
                <template #default="{ row }">
                  <span class="zf-num">{{ Math.round(row.mastery * 100) }}%</span>
                </template>
              </el-table-column>
              <el-table-column label="处置" width="84">
                <template #default="{ row }">
                  <el-tag size="small" :type="A.VERDICT_TONE[row.verdict] || 'info'">
                    {{ A.VERDICT_LABEL[row.verdict] || row.verdict }}
                  </el-tag>
                </template>
              </el-table-column>
            </el-table>
          </section>

          <section>
            <h3 class="ac-subhead">已测评知识点明细（{{ watchMastery?.items?.length ?? 0 }}）</h3>
            <BarList :items="watchMasteryBars" empty-text="暂无掌握度明细" />
          </section>
        </template>
      </div>
    </el-drawer>
  </div>
</template>

<style scoped>
.ac-kpis {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: var(--zf-space-3);
}

.ac-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 280px;
  gap: var(--zf-space-4);
  align-items: start;
}

.ac-panel {
  padding: var(--zf-space-4);
}

.ac-panel--full {
  grid-column: 1 / -1;
}

.ac-panel__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--zf-space-3);
  margin-bottom: var(--zf-space-3);
}

.ac-panel__head h2 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--zf-text-primary);
}

.ac-basis,
.ac-muted {
  font-size: 12px;
  color: var(--zf-text-tertiary);
}

.ac-up {
  color: var(--zf-success-text);
}

.ac-down {
  color: var(--zf-danger-text);
}

.ac-empty-inline {
  padding: var(--zf-space-5) 0;
  text-align: center;
  font-size: 13px;
  color: var(--zf-text-tertiary);
}

.ac-watch {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
}

.ac-watch__row {
  padding: var(--zf-space-2) var(--zf-space-3);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
}
.ac-watch__row--click {
  cursor: pointer;
}
.ac-watch__row--click:hover {
  border-color: var(--zf-brand);
}
.ac-trend {
  margin-bottom: var(--zf-space-3);
}
.ac-subhead {
  margin: 0 0 8px;
  font-size: 14px;
  font-weight: 600;
}

.ac-watch__top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-2);
}

.ac-watch__meta {
  margin-top: 6px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-2);
}

.ac-watch__detail {
  font-size: 12px;
  color: var(--zf-text-secondary);
}

.ac-prog {
  width: 180px;
}

@media (max-width: 1100px) {
  .ac-metrics {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .ac-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
