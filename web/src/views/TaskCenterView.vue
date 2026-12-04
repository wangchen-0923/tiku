<script setup lang="ts">
/**
 * 全局任务中心。
 *
 * ★ 复用已有 `/tasks/` 契约，不另建任务体系。导入切题、知识库拆解、
 *   整卷校对、批量批改、练习生成都从这里找回，不再依赖「别关页面」。
 *
 * ★★ 默认视图是「需要处理」，不是「全部」。
 *   老师打开这一页只问一件事：**有什么卡住了要我管**。全部成功的整班自动批改
 *   是台账不是待办 —— 实测 770 条任务里 734 条是「整班自动批改 · 全部成功」，
 *   默认全量展示时，真正要处理的那几条被埋在第 20 页以后。
 *   判据在后端 `attention=1`（未结束 + 部分完成 + 失败），前端不拼状态集合。
 */
import { ElMessage } from 'element-plus'
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'

import * as T from '@/api/tasks'
import EmptyState from '@/components/ui/EmptyState.vue'
import PageHeader from '@/components/ui/PageHeader.vue'

type Scope = 'attention' | 'done' | 'all'

const router = useRouter()
const rows = ref<T.TaskRunBrief[]>([])
const loading = ref(false)
const error = ref('')
const scope = ref<Scope>('attention')
const page = ref(1)
const pageSize = ref(30)
const total = ref(0)
const counts = ref({ attention: 0, all: 0 })
const activeCount = ref(0)

/** 已完成 = 全部 − 需要处理（含已取消），不另发一次请求去数。 */
const doneCount = computed(() => Math.max(0, counts.value.all - counts.value.attention))

async function loadSummary(): Promise<void> {
  try {
    const [attention, all, active] = await Promise.all([
      T.listTaskRuns({ attention: true, pageSize: 1 }),
      T.listTaskRuns({ pageSize: 1 }),
      T.listTaskRuns({ active: true, pageSize: 1 }),
    ])
    counts.value = { attention: attention.total, all: all.total }
    activeCount.value = active.total
  } catch {
    // 概览失败不阻断列表
  }
}

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const d = await T.listTaskRuns({
      // ★ 「已完成」也走后端（attention=0 取补集），不在前端拉全量再筛 ——
      //   本地筛只会筛到当前页，看着像「没有已完成的任务」。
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
    loading.value = false
  }
}

function setScope(next: Scope): void {
  if (next === scope.value) return
  scope.value = next
  page.value = 1
  void load()
}

function changePage(next: number): void {
  page.value = next
  void load()
}

/** 后端 biz_type 是小写蛇形；键名必须照抄，不能按枚举猜大小写。 */
const BIZ_ROUTE: Record<string, string> = {
  ingest_batch: 'ImportPaper',
  knowledge_node: 'Knowledge',
  knowledge_document: 'KnowledgeBase',
  exam_paper: 'ExamProfile',
  assignment: 'AssignmentDetail',
  paper: 'PaperCompose',
  question: 'QuestionList',
}

/** 列表页给老师看的业务名。`biz_type` 是内部枚举，印出来等于没给信息。 */
const BIZ_LABEL: Record<string, string> = {
  ingest_batch: '导入切题',
  knowledge_node: '知识体系',
  knowledge_document: '知识库',
  exam_paper: '真题',
  assignment: '作业',
  paper: '试卷',
  question: '题库',
}

/** 只有详情类路由吃 id；列表页多传 params 会产生无意义地址。 */
const ID_ROUTES = new Set(['AssignmentDetail', 'PaperCompose', 'ExamProfile'])

function canOpen(row: T.TaskRunBrief): boolean {
  return !!BIZ_ROUTE[String(row.biz_type || '').toLowerCase()] && !!row.biz_id
}

function openTask(row: T.TaskRunBrief): void {
  const name = BIZ_ROUTE[String(row.biz_type || '').toLowerCase()]
  if (!name || !row.biz_id) {
    ElMessage.info('这条任务由原入口创建，回到对应页面查看结果')
    return
  }
  void router.push({
    name,
    params: ID_ROUTES.has(name) ? { id: row.biz_id } : {},
  })
}

function formatCount(n: number): string {
  return new Intl.NumberFormat('zh-CN').format(n)
}

function statusToneClass(row: T.TaskRunBrief): string {
  return `is-${String(row.status || '').toLowerCase()}`
}

const emptyText = computed(() => {
  if (scope.value === 'attention') return '没有需要处理的任务'
  if (scope.value === 'done') return '还没有已完成的任务'
  return '还没有后台任务。导入、AI 校对与批量批改跑起来后会出现在这里。'
})

function durationText(ms: number | null): string {
  if (ms === null || ms === undefined) return '—'
  if (ms < 1000) return `${ms} ms`
  if (ms < 60000) return `${(ms / 1000).toFixed(1)} 秒`
  return `${Math.floor(ms / 60000)} 分 ${Math.round((ms % 60000) / 1000)} 秒`
}

function whenText(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '—'
  const now = new Date()
  const hm = d.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
  if (d.toDateString() === now.toDateString()) return `今天 ${hm}`
  const yesterday = new Date(now)
  yesterday.setDate(now.getDate() - 1)
  if (d.toDateString() === yesterday.toDateString()) return `昨天 ${hm}`
  return d.toLocaleDateString('zh-CN', { month: 'numeric', day: 'numeric' })
}

onMounted(() => {
  void load()
  void loadSummary()
})
</script>

<template>
  <div class="zf-stack tc">
    <PageHeader title="任务">
      <template #desc>离开页面不会中止任务。</template>
      <template #actions>
        <span v-if="activeCount" class="tc__live">
          <i aria-hidden="true" />{{ activeCount }} 项正在处理
        </span>
        <el-button @click="load">刷新</el-button>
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
        <el-button size="small" @click="load">重试</el-button>
      </template>
    </el-alert>

    <!-- ★ 三个口径：需要处理 / 已完成 / 全部。
         原来这里和下面的 tab 条是**同一份四态数据写两遍**（统计卡 + tab），
         老师要自己把「全部 770 / 处理中 0 / 部分完成 92 / 失败 36」和
         「全部 / 处理中 / 部分完成 / 失败」对上号。合并后只剩一处事实。 -->
    <section class="tc__summary" aria-label="任务范围">
      <button
        type="button"
        class="tc__metric"
        :class="{ 'is-active': scope === 'attention' }"
        :aria-pressed="scope === 'attention'"
        @click="setScope('attention')"
      >
        <span>需要处理</span>
        <b>{{ formatCount(counts.attention) }}</b>
      </button>
      <button
        type="button"
        class="tc__metric"
        :class="{ 'is-active': scope === 'done' }"
        :aria-pressed="scope === 'done'"
        @click="setScope('done')"
      >
        <span>已完成</span>
        <b>{{ formatCount(doneCount) }}</b>
      </button>
      <button
        type="button"
        class="tc__metric"
        :class="{ 'is-active': scope === 'all' }"
        :aria-pressed="scope === 'all'"
        @click="setScope('all')"
      >
        <span>全部</span>
        <b>{{ formatCount(counts.all) }}</b>
      </button>
    </section>

    <section class="zf-card tc__card">
      <div class="tc__bar">
        <span class="tc__scopelabel">
          {{
            scope === 'attention' ? '未结束、部分完成与失败的任务'
              : scope === 'done' ? '全部成功的任务' : '所有任务'
          }}
        </span>
        <span class="tc__total">共 {{ formatCount(total) }} 项</span>
      </div>

      <div v-loading="loading" class="tc__list">
        <button
          v-for="row in rows"
          :key="row.id"
          type="button"
          class="tc__row"
          :class="{ 'is-static': !canOpen(row) }"
          @click="openTask(row)"
        >
          <span class="tc__mark" :class="`is-${row.status.toLowerCase()}`" aria-hidden="true" />
          <span class="tc__main">
            <span class="tc__titleline">
              <b>{{ row.kind_label || row.kind }}</b>
              <el-tag size="small" :type="T.TASK_STATUS_TONE[row.status] ?? 'info'" effect="plain">
                {{ row.status_label || T.TASK_STATUS_LABEL[row.status] || row.status }}
              </el-tag>
            </span>
            <span class="tc__meta">
              {{ BIZ_LABEL[String(row.biz_type || '').toLowerCase()] || '未关联业务' }}
              <i aria-hidden="true">·</i>
              {{ whenText(row.created_at) }}
            </span>
            <span class="tc__mobileprogress" :class="statusToneClass(row)">
              <span class="tc__track"><i :style="{ width: `${Math.max(0, Math.min(100, row.percent || 0))}%` }" /></span>
              <span>{{ row.done }}/{{ row.total }}<template v-if="row.failed"> · 失败 {{ row.failed }}</template></span>
            </span>
          </span>
          <span class="tc__progresscell" :class="statusToneClass(row)">
            <span class="tc__track"><i :style="{ width: `${Math.max(0, Math.min(100, row.percent || 0))}%` }" /></span>
            <small>{{ row.done }}/{{ row.total }}<template v-if="row.failed"> · 失败 {{ row.failed }}</template></small>
          </span>
          <span class="tc__duration">{{ durationText(row.duration_ms) }}</span>
          <span class="tc__open">
            {{ canOpen(row) ? '查看' : '原入口' }}
            <svg v-if="canOpen(row)" viewBox="0 0 16 16" aria-hidden="true"><path d="m6 3 5 5-5 5" /></svg>
          </span>
        </button>

        <EmptyState
          v-if="!loading && !rows.length"
          :text="emptyText"
          :action-text="scope !== 'all' ? '查看全部任务' : ''"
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
  min-height: 68px;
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
  gap: 16px;
  min-height: 48px;
  padding: 8px 20px;
  border-bottom: 1px solid var(--zf-border-subtle);
}
.tc__scopelabel { color: var(--zf-text-secondary); font-size: var(--zf-text-sm); }
.tc__total { color: var(--zf-text-tertiary); font-size: var(--zf-text-xs); font-variant-numeric: tabular-nums; }

.tc__list { min-height: 220px; }
.tc__row {
  display: grid;
  grid-template-columns: 4px minmax(220px, 1.4fr) minmax(170px, 0.9fr) 88px 58px;
  align-items: center;
  gap: 16px;
  width: 100%;
  min-height: 66px;
  padding: 12px 20px 12px 0;
  border: 0;
  border-bottom: 1px solid var(--zf-border-subtle);
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: background var(--zf-duration-fast) var(--zf-ease-fast);
}
.tc__row:last-child { border-bottom: 0; }
.tc__row:hover { background: var(--zf-bg-hover); }
.tc__row.is-static { cursor: default; }
.tc__row.is-static:hover { background: transparent; }
.tc__row.is-static .tc__open { color: var(--zf-text-disabled); }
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
.tc__titleline b { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; font-weight: var(--zf-weight-medium); }
.tc__meta { color: var(--zf-text-tertiary); font-size: var(--zf-text-xs); }
.tc__meta i { padding: 0 4px; font-style: normal; }
.tc__progresscell { display: grid; gap: 5px; }
.tc__track { display: block; height: 4px; overflow: hidden; border-radius: 999px; background: var(--zf-border-subtle); }
.tc__track i {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--zf-brand);
  transition: width var(--zf-duration-slow) var(--zf-ease-slow);
}
.tc__progresscell.is-success .tc__track i,
.tc__mobileprogress.is-success .tc__track i { background: var(--zf-success); }
.tc__progresscell.is-partial .tc__track i,
.tc__mobileprogress.is-partial .tc__track i { background: var(--zf-warning); }
.tc__progresscell.is-failed .tc__track i,
.tc__mobileprogress.is-failed .tc__track i { background: var(--zf-danger); }
.tc__progresscell small { color: var(--zf-text-tertiary); font-size: 11px; font-variant-numeric: tabular-nums; }
.tc__duration { color: var(--zf-text-secondary); font-size: var(--zf-text-xs); font-variant-numeric: tabular-nums; white-space: nowrap; }
.tc__open {
  display: inline-flex;
  align-items: center;
  justify-content: flex-end;
  gap: 2px;
  color: var(--zf-text-tertiary);
  font-size: var(--zf-text-xs);
  transition: color var(--zf-duration-fast) var(--zf-ease-fast);
}
.tc__row:hover .tc__open { color: var(--zf-brand); }
.tc__open svg { width: 14px; height: 14px; fill: none; stroke: currentColor; stroke-width: 1.5; }
.tc__mobileprogress { display: none; }
.tc__pager { display: flex; justify-content: flex-end; padding: 12px 20px; border-top: 1px solid var(--zf-border-subtle); }

@keyframes tc-pulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.45; }
}

@media (prefers-reduced-motion: reduce) {
  .tc__mark.is-running,
  .tc__mark.is-pending { animation: none; }
}

@media (max-width: 900px) {
  .tc__summary { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .tc__bar { padding: 10px 16px; }
}

@media (max-width: 720px) {
  .tc__metric { min-height: 60px; padding: 12px 14px; }
  .tc__metric b { font-size: 20px; }
  .tc__row {
    grid-template-columns: 3px minmax(0, 1fr) 20px;
    gap: 12px;
    min-height: 0;
    padding: 14px 14px 14px 0;
  }
  .tc__progresscell, .tc__duration { display: none; }
  .tc__mobileprogress {
    display: flex;
    align-items: center;
    gap: 8px;
    margin-top: 3px;
    color: var(--zf-text-tertiary);
    font-size: 11px;
    font-variant-numeric: tabular-nums;
  }
  .tc__mobileprogress .tc__track { flex: 1; }
  .tc__open { font-size: 0; }
  .tc__open svg { width: 16px; height: 16px; }
  .tc__pager { padding: 10px 12px; }
}
</style>
