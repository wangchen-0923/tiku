<script setup lang="ts">
/**
 * 全局任务中心。
 *
 * 定位：实时进度 + 可消解异常 + 历史台账。
 * - 默认聚焦「待处理」（进行中 + 未消解的部分成功/失败），排除历史噪声；
 * - 列表直出业务对象名、发起人（管理员视角）与单行中文失败原因；
 * - 点击行打开详情抽屉（复用 `/api/v1/tasks/{id}/`），支持一键「已知悉」与精准业务跳转。
 */
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import * as T from '@/api/tasks'
import EmptyState from '@/components/ui/EmptyState.vue'
import PageHeader from '@/components/ui/PageHeader.vue'
import { LEVEL } from '@/constants/permissions'
import { useAuthStore } from '@/stores/auth'

type Scope = 'attention' | 'done' | 'all'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const isOrgAdmin = computed(() => auth.level >= LEVEL.SCHOOL)

const rows = ref<T.TaskRunBrief[]>([])
const loading = ref(false)
const error = ref('')
const scope = ref<Scope>('attention')
const kindFilter = ref('')
const mineOnly = ref(false)
const page = ref(1)
const pageSize = ref(30)
const total = ref(0)
const counts = ref({ attention: 0, all: 0 })
const activeCount = ref(0)

const drawerOpen = ref(false)
const detailLoading = ref(false)
const detail = ref<T.TaskRunDetail | null>(null)
const ackBusyId = ref<number | null>(null)
const ackAllBusy = ref(false)

let pollTimer: number | null = null

const doneCount = computed(() => Math.max(0, counts.value.all - counts.value.attention))

const BIZ_LABEL: Record<string, string> = {
  ingest_batch: '导入切题',
  knowledge_node: '知识体系',
  knowledge_document: '知识库资料',
  exam_paper: '真题',
  assignment: '作业',
  paper: '试卷',
  question: '题库',
}

function stopPoll(): void {
  if (pollTimer !== null) {
    window.clearTimeout(pollTimer)
    pollTimer = null
  }
}

function schedulePoll(): void {
  stopPoll()
  if (activeCount.value > 0) {
    pollTimer = window.setTimeout(() => {
      void refreshAll(true)
    }, 4000)
  }
}

async function loadSummary(): Promise<void> {
  try {
    const base = {
      kind: kindFilter.value || undefined,
      mine: mineOnly.value || undefined,
      pageSize: 1,
    }
    const [attention, all, active] = await Promise.all([
      T.listTaskRuns({ ...base, attention: true }),
      T.listTaskRuns({ ...base }),
      T.listTaskRuns({ ...base, active: true }),
    ])
    counts.value = { attention: attention.total, all: all.total }
    activeCount.value = active.total
    schedulePoll()
  } catch {
    // 汇总失败不阻断列表
  }
}

async function load(silent = false): Promise<void> {
  if (!silent) loading.value = true
  error.value = ''
  try {
    const d = await T.listTaskRuns({
      kind: kindFilter.value || undefined,
      mine: mineOnly.value || undefined,
      attention: scope.value === 'all' ? undefined : scope.value === 'attention',
      page: page.value,
      pageSize: pageSize.value,
    })
    rows.value = d.items
    total.value = d.total
  } catch (e) {
    error.value = e instanceof Error ? e.message : '任务列表读取失败'
    rows.value = []
    total.value = 0
  } finally {
    if (!silent) loading.value = false
  }
}

async function refreshAll(silent = false): Promise<void> {
  await Promise.all([load(silent), loadSummary()])
}

function setScope(next: Scope): void {
  if (next === scope.value) return
  scope.value = next
  page.value = 1
  void load()
}

function onFilterChange(): void {
  page.value = 1
  void refreshAll()
}

function changePage(next: number): void {
  page.value = next
  void load()
}

function canAcknowledge(row: T.TaskRunBrief): boolean {
  return (row.status === 'PARTIAL' || row.status === 'FAILED') && !row.acknowledged_at
}

function resolveTarget(row: T.TaskRunBrief): {
  name: string
  params?: Record<string, string | number>
  query?: Record<string, string | number>
} | null {
  if (!row.biz_exists) return null
  const bt = String(row.biz_type || '').toLowerCase()
  const id = row.biz_id
  const courseId = Number(row.biz_meta?.course_id || 0)

  if (bt === 'ingest_batch' && id) {
    return { name: 'ImportPaper', query: { batch: id } }
  }
  if (bt === 'knowledge_document' && id) {
    return {
      name: 'KnowledgeSources',
      query: courseId ? { course_id: courseId, document_id: id } : { document_id: id },
    }
  }
  if (bt === 'knowledge_node' && id) {
    return {
      name: 'Knowledge',
      query: courseId ? { course_id: courseId, node_id: id } : { node_id: id },
    }
  }
  if (bt === 'assignment' && id) {
    return { name: 'AssignmentDetail', params: { id } }
  }
  if (bt === 'paper' && id) {
    return { name: 'PaperCompose', params: { id } }
  }
  if (bt === 'exam_paper') {
    return { name: 'ExamLibrary' }
  }
  if (bt === 'question') {
    return { name: 'QuestionList' }
  }
  return null
}

function goTarget(row: T.TaskRunBrief): void {
  const target = resolveTarget(row)
  if (!target) {
    ElMessage.info(row.biz_exists ? '请在原发起入口查看' : '关联对象已被删除，无法跳转')
    return
  }
  drawerOpen.value = false
  void router.push(target as never)
}

async function openDetail(rowOrId: T.TaskRunBrief | number): Promise<void> {
  const id = typeof rowOrId === 'number' ? rowOrId : rowOrId.id
  drawerOpen.value = true
  detailLoading.value = true
  try {
    detail.value = await T.getTaskRun(id)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '任务详情读取失败')
    drawerOpen.value = false
  } finally {
    detailLoading.value = false
  }
}

async function ackOne(row: T.TaskRunBrief): Promise<void> {
  ackBusyId.value = row.id
  try {
    const updated = await T.acknowledgeTaskRun(row.id)
    ElMessage.success('已移入「已处理」')
    if (detail.value?.id === row.id) {
      detail.value = { ...detail.value, ...updated }
    }
    await refreshAll(true)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '操作失败')
  } finally {
    ackBusyId.value = null
  }
}

async function ackAll(): Promise<void> {
  const pendingReview = Math.max(0, counts.value.attention - activeCount.value)
  if (pendingReview <= 0) return
  try {
    await ElMessageBox.confirm(
      `将当前筛选范围内的 ${pendingReview} 条异常任务标记为已知悉，移出「待处理」。历史记录仍可在「已处理」中查看。`,
      '全部标记已知悉',
      {
        confirmButtonText: '确认标记',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }

  ackAllBusy.value = true
  try {
    const res = await T.acknowledgeAllTaskRuns({
      kind: kindFilter.value || undefined,
      mine: mineOnly.value || undefined,
    })
    ElMessage.success(`已处理 ${res.acknowledged} 条异常任务`)
    page.value = 1
    await refreshAll()
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '批量操作失败')
  } finally {
    ackAllBusy.value = false
  }
}

function formatCount(n: number): string {
  return new Intl.NumberFormat('zh-CN').format(n)
}

function statusToneClass(row: T.TaskRunBrief): string {
  return `is-${String(row.status || '').toLowerCase()}`
}

const emptyText = computed(() => {
  if (scope.value === 'attention') return '当前没有待处理的异常或运行中任务'
  if (scope.value === 'done') return '还没有已完成的任务记录'
  return '还没有后台任务记录'
})

function durationText(ms: number | null): string {
  if (ms === null || ms === undefined) return '—'
  if (ms < 1000) return `${ms} ms`
  if (ms < 60000) return `${(ms / 1000).toFixed(1)} 秒`
  return `${Math.floor(ms / 60000)} 分 ${Math.round((ms % 60000) / 1000)} 秒`
}

function whenText(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '—'
  const now = new Date()
  const hm = d.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
  if (d.toDateString() === now.toDateString()) return `今天 ${hm}`
  const yesterday = new Date(now)
  yesterday.setDate(now.getDate() - 1)
  if (d.toDateString() === yesterday.toDateString()) return `昨天 ${hm}`
  return `${d.toLocaleDateString('zh-CN', { month: 'numeric', day: 'numeric' })} ${hm}`
}

const resultCodeEntries = computed(() => {
  const codes = detail.value?.result?.codes
  if (!codes || typeof codes !== 'object') return []
  return Object.entries(codes as Record<string, unknown>)
})

onMounted(() => {
  void refreshAll()
  const openId = Number(route.query.open || 0)
  if (Number.isFinite(openId) && openId > 0) {
    void openDetail(openId)
  }
})

onBeforeUnmount(stopPoll)
</script>

<template>
  <div class="zf-stack tc">
    <PageHeader title="任务">
      <template #actions>
        <span v-if="activeCount" class="tc__live">
          <i aria-hidden="true" />{{ activeCount }} 项进行中
        </span>
        <el-button @click="refreshAll()">刷新</el-button>
      </template>
    </PageHeader>

    <el-alert
      v-if="error"
      type="error"
      :closable="false"
      show-icon
      :title="error"
    >
      <template #default>
        <el-button size="small" @click="refreshAll()">重试</el-button>
      </template>
    </el-alert>

    <section class="tc__summary" aria-label="任务范围">
      <button
        type="button"
        class="tc__metric"
        :class="{ 'is-active': scope === 'attention' }"
        :aria-pressed="scope === 'attention'"
        @click="setScope('attention')"
      >
        <span>待处理</span>
        <b>{{ formatCount(counts.attention) }}</b>
      </button>
      <button
        type="button"
        class="tc__metric"
        :class="{ 'is-active': scope === 'done' }"
        :aria-pressed="scope === 'done'"
        @click="setScope('done')"
      >
        <span>已处理</span>
        <b>{{ formatCount(doneCount) }}</b>
      </button>
      <button
        type="button"
        class="tc__metric"
        :class="{ 'is-active': scope === 'all' }"
        :aria-pressed="scope === 'all'"
        @click="setScope('all')"
      >
        <span>全部记录</span>
        <b>{{ formatCount(counts.all) }}</b>
      </button>
    </section>

    <section class="zf-card tc__card">
      <div class="tc__bar">
        <div class="tc__filters">
          <el-select
            v-model="kindFilter"
            clearable
            size="small"
            placeholder="全部类型"
            style="width: 156px"
            @change="onFilterChange"
          >
            <el-option
              v-for="opt in T.TASK_KIND_OPTIONS"
              :key="opt.value"
              :label="opt.label"
              :value="opt.value"
            />
          </el-select>

          <el-checkbox
            v-if="isOrgAdmin"
            v-model="mineOnly"
            size="small"
            @change="onFilterChange"
          >
            仅看我的
          </el-checkbox>
        </div>

        <div class="tc__barright">
          <span class="tc__total">共 {{ formatCount(total) }} 项</span>
          <el-button
            v-if="scope === 'attention' && counts.attention > activeCount"
            size="small"
            :loading="ackAllBusy"
            @click="ackAll"
          >
            全部已知悉
          </el-button>
        </div>
      </div>

      <div v-loading="loading" class="tc__list">
        <div
          v-for="row in rows"
          :key="row.id"
          role="button"
          tabindex="0"
          class="tc__row"
          @click="openDetail(row)"
          @keydown.enter="openDetail(row)"
        >
          <span class="tc__mark" :class="`is-${row.status.toLowerCase()}`" aria-hidden="true" />
          <span class="tc__main">
            <span class="tc__titleline">
              <b>{{ row.biz_title || row.kind_label || row.kind }}</b>
              <el-tag size="small" :type="T.TASK_STATUS_TONE[row.status] ?? 'info'" effect="plain">
                {{ row.status_label || T.TASK_STATUS_LABEL[row.status] || row.status }}
              </el-tag>
              <span v-if="!row.biz_exists" class="tc__ghost">原对象已删除</span>
            </span>
            <span class="tc__meta">
              {{ row.kind_label || row.kind }}
              <i aria-hidden="true">·</i>
              {{ BIZ_LABEL[String(row.biz_type || '').toLowerCase()] || '系统任务' }}
              <template v-if="isOrgAdmin && row.created_by_name">
                <i aria-hidden="true">·</i>
                {{ row.created_by_name }}
              </template>
              <i aria-hidden="true">·</i>
              {{ whenText(row.created_at) }}
            </span>
            <span v-if="row.error_summary" class="tc__errline">
              {{ row.error_summary }}
            </span>
          </span>

          <span class="tc__progresscell" :class="statusToneClass(row)">
            <span class="tc__track">
              <i :style="{ width: `${Math.max(0, Math.min(100, row.percent || 0))}%` }" />
            </span>
            <small>{{ row.done }}/{{ row.total }}<template v-if="row.failed"> · 失败 {{ row.failed }}</template></small>
          </span>

          <span class="tc__duration">{{ durationText(row.duration_ms) }}</span>

          <span class="tc__actions" @click.stop>
            <el-button
              v-if="canAcknowledge(row)"
              size="small"
              plain
              :loading="ackBusyId === row.id"
              @click="ackOne(row)"
            >
              已知悉
            </el-button>
            <el-button
              v-if="resolveTarget(row)"
              size="small"
              link
              type="primary"
              @click="goTarget(row)"
            >
              前往 →
            </el-button>
          </span>
        </div>

        <EmptyState
          v-if="!loading && !rows.length"
          :text="emptyText"
          :action-text="scope !== 'all' ? '查看全部记录' : ''"
          @action="setScope('all')"
        />
      </div>

      <div v-if="total > pageSize" class="tc__pager">
        <el-pagination
          :current-page="page"
          :page-size="pageSize"
          :total="total"
          layout="prev, pager, next"
          background
          @current-change="changePage"
        />
      </div>
    </section>

    <el-drawer
      v-model="drawerOpen"
      title="任务详情"
      size="460px"
      destroy-on-close
    >
      <div v-loading="detailLoading" class="tc__drawer">
        <template v-if="detail">
          <div class="tc__dhead">
            <div>
              <h3>{{ detail.biz_title || detail.kind_label || detail.kind }}</h3>
              <p class="tc__dsub">
                {{ detail.kind_label }} · #{{ detail.id }}
                <template v-if="detail.created_by_name"> · {{ detail.created_by_name }}</template>
              </p>
            </div>
            <el-tag :type="T.TASK_STATUS_TONE[detail.status] ?? 'info'" effect="plain">
              {{ detail.status_label || T.TASK_STATUS_LABEL[detail.status] || detail.status }}
            </el-tag>
          </div>

          <div v-if="!detail.biz_exists" class="tc__dnotice">
            该任务关联的业务对象已被删除，无法继续跳转处理。
          </div>

          <div class="tc__dgrid">
            <div><span>进度</span><b>{{ detail.done }} / {{ detail.total }}（{{ detail.percent }}%）</b></div>
            <div><span>失败项</span><b>{{ detail.failed }}</b></div>
            <div><span>耗时</span><b>{{ durationText(detail.duration_ms) }}</b></div>
            <div><span>创建时间</span><b>{{ whenText(detail.created_at) }}</b></div>
            <div><span>结束时间</span><b>{{ whenText(detail.finished_at) }}</b></div>
            <div v-if="detail.acknowledged_at">
              <span>已知悉时间</span><b>{{ whenText(detail.acknowledged_at) }}</b>
            </div>
          </div>

          <div v-if="detail.error || detail.error_summary" class="tc__dblock">
            <h4>异常原因</h4>
            <pre class="tc__dpre">{{ detail.error || detail.error_summary }}</pre>
          </div>

          <div v-if="resultCodeEntries.length" class="tc__dblock">
            <h4>失败分布</h4>
            <ul class="tc__dcodes">
              <li v-for="[code, cnt] in resultCodeEntries" :key="code">
                <span>{{ code }}</span>
                <b>{{ cnt }}</b>
              </li>
            </ul>
          </div>

          <div v-if="detail.result && Object.keys(detail.result).length" class="tc__dblock">
            <h4>执行摘要</h4>
            <pre class="tc__dpre">{{ JSON.stringify(detail.result, null, 2) }}</pre>
          </div>

          <div class="tc__dfoot">
            <el-button
              v-if="canAcknowledge(detail)"
              type="primary"
              plain
              :loading="ackBusyId === detail.id"
              @click="ackOne(detail)"
            >
              标记已知悉
            </el-button>
            <el-button
              v-if="resolveTarget(detail)"
              type="primary"
              @click="goTarget(detail)"
            >
              前往处理 →
            </el-button>
          </div>
        </template>
      </div>
    </el-drawer>
  </div>
</template>

<style scoped>
.tc__live {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  color: var(--zf-info);
  font-size: var(--zf-text-sm);
}
.tc__live i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
  box-shadow: 0 0 0 4px var(--zf-info-bg);
}

.tc__summary {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 1px;
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-lg);
  background: var(--zf-border);
  overflow: hidden;
}
.tc__metric {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  min-height: 64px;
  padding: 14px 18px;
  border: 0;
  background: var(--zf-bg-surface);
  color: var(--zf-text-secondary);
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: background var(--zf-duration-fast) var(--zf-ease-fast);
}
.tc__metric:hover { background: var(--zf-bg-subtle); }
.tc__metric.is-active {
  background: var(--zf-brand-subtle);
  box-shadow: inset 0 -2px var(--zf-brand);
}
.tc__metric span { font-size: var(--zf-text-xs); }
.tc__metric b {
  color: var(--zf-text-primary);
  font-size: 24px;
  font-weight: var(--zf-weight-semibold);
  line-height: 1;
  font-variant-numeric: tabular-nums;
}

.tc__card { overflow: hidden; }
.tc__bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
  min-height: 48px;
  padding: 10px 20px;
  border-bottom: 1px solid var(--zf-border-subtle);
}
.tc__filters {
  display: flex;
  align-items: center;
  gap: 14px;
}
.tc__barright {
  display: flex;
  align-items: center;
  gap: 12px;
}
.tc__total { color: var(--zf-text-tertiary); font-size: var(--zf-text-xs); font-variant-numeric: tabular-nums; }

.tc__list { min-height: 220px; }
.tc__row {
  display: grid;
  grid-template-columns: 4px minmax(240px, 1.6fr) minmax(140px, 0.7fr) 76px minmax(128px, auto);
  align-items: center;
  gap: 16px;
  width: 100%;
  min-height: 68px;
  padding: 12px 20px 12px 0;
  border-bottom: 1px solid var(--zf-border-subtle);
  background: transparent;
  cursor: pointer;
  transition: background var(--zf-duration-fast) var(--zf-ease-fast);
}
.tc__row:last-child { border-bottom: 0; }
.tc__row:hover { background: var(--zf-bg-hover); }
.tc__row:focus-visible { outline: 2px solid var(--zf-brand); outline-offset: -2px; }
.tc__mark { align-self: stretch; border-radius: 0 2px 2px 0; background: var(--zf-border); }
.tc__mark.is-success, .tc__mark.is-completed { background: var(--zf-success); }
.tc__mark.is-running, .tc__mark.is-pending {
  background: var(--zf-info);
  animation: tc-pulse 1.8s ease-in-out infinite;
}
.tc__mark.is-partial { background: var(--zf-warning); }
.tc__mark.is-failed { background: var(--zf-danger); }

.tc__main { display: grid; gap: 3px; min-width: 0; }
.tc__titleline { display: flex; align-items: center; gap: 8px; min-width: 0; }
.tc__titleline b {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
  font-weight: var(--zf-weight-medium);
  color: var(--zf-text-primary);
}
.tc__ghost {
  flex: none;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}
.tc__meta { color: var(--zf-text-tertiary); font-size: var(--zf-text-xs); }
.tc__meta i { padding: 0 4px; font-style: normal; }
.tc__errline {
  color: var(--zf-danger);
  font-size: var(--zf-text-xs);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tc__progresscell { display: grid; gap: 5px; }
.tc__track { display: block; height: 4px; overflow: hidden; border-radius: 999px; background: var(--zf-border-subtle); }
.tc__track i {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--zf-brand);
  transition: width var(--zf-duration-slow) var(--zf-ease-slow);
}
.tc__progresscell.is-success .tc__track i { background: var(--zf-success); }
.tc__progresscell.is-partial .tc__track i { background: var(--zf-warning); }
.tc__progresscell.is-failed .tc__track i { background: var(--zf-danger); }
.tc__progresscell small { color: var(--zf-text-tertiary); font-size: 11px; font-variant-numeric: tabular-nums; }
.tc__duration { color: var(--zf-text-secondary); font-size: var(--zf-text-xs); font-variant-numeric: tabular-nums; white-space: nowrap; }
.tc__actions {
  display: inline-flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
}
.tc__pager { display: flex; justify-content: flex-end; padding: 12px 20px; border-top: 1px solid var(--zf-border-subtle); }

.tc__drawer { display: flex; flex-direction: column; gap: 16px; }
.tc__dhead { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; }
.tc__dhead h3 { margin: 0; font-size: var(--zf-text-md); color: var(--zf-text-primary); }
.tc__dsub { margin: 4px 0 0; font-size: var(--zf-text-xs); color: var(--zf-text-tertiary); }
.tc__dnotice {
  padding: 8px 12px;
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-subtle);
  color: var(--zf-text-secondary);
  font-size: var(--zf-text-xs);
}
.tc__dgrid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px 14px;
  padding: 12px;
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-subtle);
}
.tc__dgrid div { display: flex; flex-direction: column; gap: 2px; }
.tc__dgrid span { font-size: 11px; color: var(--zf-text-tertiary); }
.tc__dgrid b { font-size: var(--zf-text-xs); font-weight: var(--zf-weight-medium); color: var(--zf-text-primary); }
.tc__dblock h4 { margin: 0 0 6px; font-size: var(--zf-text-xs); color: var(--zf-text-secondary); }
.tc__dpre {
  margin: 0;
  padding: 10px 12px;
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-subtle);
  font-size: 12px;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 220px;
  overflow: auto;
}
.tc__dcodes { list-style: none; margin: 0; padding: 0; display: grid; gap: 6px; }
.tc__dcodes li {
  display: flex;
  justify-content: space-between;
  padding: 6px 10px;
  border-radius: var(--zf-radius-sm);
  background: var(--zf-bg-subtle);
  font-size: var(--zf-text-xs);
}
.tc__dfoot { display: flex; justify-content: flex-end; gap: 10px; padding-top: 8px; border-top: 1px solid var(--zf-border-subtle); }

@keyframes tc-pulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.45; }
}

@media (prefers-reduced-motion: reduce) {
  .tc__mark.is-running,
  .tc__mark.is-pending { animation: none; }
}

@media (max-width: 900px) {
  .tc__bar { padding: 10px 16px; }
  .tc__row {
    grid-template-columns: 3px minmax(0, 1fr) auto;
    gap: 12px;
    padding: 14px 14px 14px 0;
  }
  .tc__progresscell, .tc__duration { display: none; }
}
</style>
