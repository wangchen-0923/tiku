<script setup lang="ts">
/**
 * 概览 · 继续工作台。
 *
 * ★ 待办只在有值时占位置；待办清空后，页面仍然要能回答
 *   「我上次做到哪、从哪儿继续」。
 * ★ 最近工作全部来自真实接口，不造示例数据。
 */
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'

import { http } from '@/api/http'
import { listAssignments } from '@/api/assignment'
import type { AssignmentBrief } from '@/api/assignment'
import { listPapers } from '@/api/paper'
import type { PaperBrief } from '@/api/paper'
import { listClassrooms } from '@/api/org'
import type { Classroom } from '@/api/org'
import { countQuestions } from '@/api/questionbank'
import EmptyState from '@/components/ui/EmptyState.vue'
import PageHeader from '@/components/ui/PageHeader.vue'

interface WorkbenchCard {
  key: string
  title: string
  count: number
  unit: string
  tone: 'info' | 'warning' | 'danger' | 'success'
  hint: string
  action: { label: string; path: string; query: Record<string, string | number> }
  source: { api: string; query: Record<string, unknown>; kind: string }
}

interface RecentItem {
  key: string
  kind: '试卷' | '作业'
  title: string
  meta: string
  updatedAt: string
  routeName: 'PaperCompose' | 'AssignmentDetail'
  id: number
}

const router = useRouter()

const loading = ref(true)
const recentLoading = ref(true)
const errorMsg = ref('')
const cards = ref<WorkbenchCard[]>([])
const note = ref('')

const recentPapers = ref<PaperBrief[]>([])
const recentAssignments = ref<AssignmentBrief[]>([])
const classrooms = ref<Classroom[]>([])

const total = ref<number | null>(null)
const usable = ref<number | null>(null)

const usableRatio = computed(() => {
  if (!total.value || usable.value === null) return ''
  return `${Math.round((usable.value / total.value) * 100)}%`
})

const pendingTotal = computed(() =>
  cards.value.reduce((n, c) => n + c.count, 0),
)

const activeCards = computed(() => cards.value.filter((c) => c.count > 0))
const clearedNames = computed(() =>
  cards.value.filter((c) => c.count === 0).map((c) => c.title),
)

const activeClassrooms = computed(() =>
  classrooms.value.filter((c) => (c.status ?? 'ACTIVE') === 'ACTIVE'),
)

const recentItems = computed<RecentItem[]>(() => {
  const papers: RecentItem[] = recentPapers.value.map((p) => ({
    key: `paper-${p.id}`,
    kind: '试卷',
    title: p.title,
    meta: [p.course_name, `${p.item_count} 题`, `${p.total_score} 分`]
      .filter(Boolean)
      .join(' · '),
    updatedAt: p.updated_at,
    routeName: 'PaperCompose',
    id: p.id,
  }))
  const assignments: RecentItem[] = recentAssignments.value.map((a) => ({
    key: `assignment-${a.id}`,
    kind: '作业',
    title: a.title,
    meta: [a.classroom_name, a.paper_title].filter(Boolean).join(' · '),
    updatedAt: a.updated_at || a.published_at || a.created_at,
    routeName: 'AssignmentDetail',
    id: a.id,
  }))
  return [...papers, ...assignments]
    .sort((a, b) => Date.parse(b.updatedAt) - Date.parse(a.updatedAt))
    .slice(0, 5)
})

const TONE_STYLE: Record<WorkbenchCard['tone'], string> = {
  danger: 'var(--zf-danger)',
  warning: 'var(--zf-warning)',
  info: 'var(--zf-info)',
  success: 'var(--zf-success)',
}

function go(card: WorkbenchCard): void {
  void router.push({ path: card.action.path, query: card.action.query as never })
}

function openRecent(item: RecentItem): void {
  void router.push({ name: item.routeName, params: { id: item.id } })
}

function openClassroom(c: Classroom): void {
  void router.push({ name: 'Classroom', query: { c: String(c.id) } })
}

function shortDate(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  return new Intl.DateTimeFormat('zh-CN', {
    month: 'numeric',
    day: 'numeric',
  }).format(d)
}

async function load(): Promise<void> {
  loading.value = true
  recentLoading.value = true
  errorMsg.value = ''

  const [wb, t, u] = await Promise.allSettled([
    http.get<{ cards: WorkbenchCard[]; note: string; generated_at: string }>(
      '/api/v1/workbench/',
    ),
    countQuestions(),
    countQuestions({ onlyUsable: true }),
  ])

  if (wb.status === 'fulfilled') {
    cards.value = wb.value.cards ?? []
    note.value = wb.value.note ?? ''
  } else {
    errorMsg.value = String(wb.reason?.message ?? wb.reason)
  }
  if (t.status === 'fulfilled') total.value = t.value
  if (u.status === 'fulfilled') usable.value = u.value
  loading.value = false

  const [papers, assignments, rooms] = await Promise.allSettled([
    listPapers({ pageSize: 5 }),
    listAssignments({ pageSize: 5 }),
    listClassrooms(),
  ])
  if (papers.status === 'fulfilled') recentPapers.value = papers.value.items
  if (assignments.status === 'fulfilled') {
    recentAssignments.value = assignments.value.items
  }
  if (rooms.status === 'fulfilled') classrooms.value = rooms.value
  recentLoading.value = false
}

onMounted(load)
</script>

<template>
  <div class="zf-stack">
    <PageHeader title="概览">
      <template #actions>
        <span v-if="!loading && cards.length" class="home__summary">
          <b>{{ activeCards.length }}</b> 项待处理
          <span class="zf-dim">· {{ pendingTotal }} 件</span>
        </span>
      </template>
    </PageHeader>

    <el-alert
      v-if="errorMsg"
      type="error"
      :closable="false"
      show-icon
      title="待办统计读取失败"
      :description="errorMsg"
    />

    <el-alert
      v-if="note"
      type="info"
      :closable="false"
      show-icon
      :title="note"
    />

    <div v-loading="loading || recentLoading" class="home__grid">
      <section class="home__main">
        <div class="home__sectionhead">
          <h2>继续工作</h2>
          <span class="zf-dim">按最近更新</span>
        </div>

        <div v-if="recentItems.length" class="home__recent">
          <button
            v-for="item in recentItems"
            :key="item.key"
            type="button"
            class="home__recentrow"
            @click="openRecent(item)"
          >
            <span
              class="home__kind"
              :class="item.kind === '作业' ? 'home__kind--assignment' : 'home__kind--paper'"
            >{{ item.kind }}</span>
            <span class="home__recentbody">
              <b>{{ item.title }}</b>
              <small>{{ item.meta }}</small>
            </span>
            <span class="home__recentdate">{{ shortDate(item.updatedAt) }}</span>
            <span class="home__chev" aria-hidden="true">›</span>
          </button>
        </div>

        <EmptyState
          v-else-if="!recentLoading"
          tone="guide"
          text="还没有试卷或作业"
        >
          <template #actions>
            <el-button size="small" @click="router.push({ name: 'PaperList' })">
              去组卷
            </el-button>
            <el-button
              size="small"
              type="primary"
              @click="router.push({ name: 'AssignmentList' })"
            >
              去布置作业
            </el-button>
          </template>
        </EmptyState>

        <div v-if="activeClassrooms.length" class="home__sectionhead">
          <h2>班级</h2>
          <RouterLink class="home__link" :to="{ name: 'Classroom' }">
            全部班级
          </RouterLink>
        </div>
        <div v-if="activeClassrooms.length" class="home__classes">
          <button
            v-for="c in activeClassrooms.slice(0, 6)"
            :key="c.id"
            type="button"
            class="home__class"
            @click="openClassroom(c)"
          >
            <b>{{ c.name }}</b>
            <small>
              {{ [c.grade, c.major_name].filter(Boolean).join(' · ') || c.academic_year }}
            </small>
            <span>{{ c.student_count ?? '—' }} 人</span>
          </button>
        </div>

        <div class="home__sectionhead">
          <h2>快捷开始</h2>
          <span class="zf-dim">常用动作</span>
        </div>
        <div class="home__quick">
          <button type="button" @click="router.push({ name: 'PaperList' })">
            <span class="home__quickicon" aria-hidden="true">
              <svg viewBox="0 0 24 24"><path d="M6 3h9l4 4v14H6zM14 3v5h5M9 12h7M9 16h5" /></svg>
            </span>
            <span><b>组一份卷</b><small>从题库选题、配分、定稿</small></span>
          </button>
          <button type="button" @click="router.push({ name: 'AssignmentList' })">
            <span class="home__quickicon" aria-hidden="true">
              <svg viewBox="0 0 24 24"><path d="M7 4h10v3H7zM5 5h2M17 5h2v16H5V5M9 11l1.5 1.5L14 9M9 17h6" /></svg>
            </span>
            <span><b>布置作业</b><small>选卷、选班、设置时间窗</small></span>
          </button>
          <button type="button" @click="router.push({ name: 'ImportPaper' })">
            <span class="home__quickicon" aria-hidden="true">
              <svg viewBox="0 0 24 24"><path d="M12 16V4M7 9l5-5 5 5M5 16v4h14v-4" /></svg>
            </span>
            <span><b>导入新题</b><small>上传 PDF / Word，校对后入库</small></span>
          </button>
        </div>
      </section>

      <aside class="home__side">
        <div class="home__sectionhead">
          <h2>待处理</h2>
          <span v-if="!loading" class="zf-dim">{{ activeCards.length }} 项</span>
        </div>

        <div v-if="activeCards.length" class="home__todos">
          <button
            v-for="c in activeCards"
            :key="c.key"
            type="button"
            class="home__todo"
            @click="go(c)"
          >
            <span class="home__todotop">
              <b>{{ c.title }}</b>
              <span class="home__count" :style="{ color: TONE_STYLE[c.tone] }">
                {{ c.count }}
                <small>{{ c.unit }}</small>
              </span>
            </span>
            <span class="home__todohint">{{ c.hint }}</span>
            <span class="home__todoaction">{{ c.action.label }} →</span>
          </button>
        </div>

        <EmptyState
          v-else-if="!loading && cards.length"
          text="当前没有待处理事项"
        />
        <EmptyState
          v-else-if="!loading && !cards.length && !errorMsg"
          text="没有需要处理的待办"
        />

        <p v-if="!loading && clearedNames.length" class="home__cleared">
          {{ clearedNames.join('、') }} 已清空
        </p>
      </aside>
    </div>

    <p class="home__meta">
      题库 {{ total ?? '—' }} 题 · 可组卷 {{ usable ?? '—' }} 题
      <span v-if="usableRatio" class="zf-dim">（{{ usableRatio }}）</span>
    </p>
  </div>
</template>

<style scoped>
.home__summary {
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
  font-variant-numeric: tabular-nums;
}

.home__summary b {
  color: var(--zf-text-primary);
  font-size: var(--zf-text-lg);
}

.home__grid {
  display: grid;
  grid-template-columns: minmax(0, 1.55fr) minmax(300px, 0.85fr);
  gap: var(--zf-space-5);
  align-items: start;
}

.home__main,
.home__side {
  min-width: 0;
}

.home__sectionhead {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--zf-space-3);
  margin: 0 0 var(--zf-space-2);
}

.home__sectionhead:not(:first-child) {
  margin-top: var(--zf-space-6);
}

.home__sectionhead h2 {
  margin: 0;
  font-size: var(--zf-text-md);
  font-weight: var(--zf-weight-semibold);
}

.home__link {
  color: var(--zf-brand);
  font-size: var(--zf-text-xs);
  text-decoration: none;
}

.home__recent,
.home__todos {
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-lg);
  overflow: hidden;
}

.home__recentrow {
  display: grid;
  grid-template-columns: 42px minmax(0, 1fr) auto 14px;
  align-items: center;
  gap: var(--zf-space-3);
  width: 100%;
  padding: var(--zf-space-3) var(--zf-space-4);
  border: 0;
  border-bottom: 1px solid var(--zf-border-subtle);
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.home__recentrow:last-child {
  border-bottom: 0;
}

.home__recentrow:hover {
  background: var(--zf-bg-hover);
}

.home__recentrow:hover .home__chev {
  color: var(--zf-brand);
  transform: translateX(2px);
}

.home__kind {
  display: inline-flex;
  justify-content: center;
  padding: 2px 0;
  border-radius: var(--zf-radius-xs);
  font-size: var(--zf-text-xs);
  font-weight: var(--zf-weight-medium);
}
.home__kind--assignment {
  background: var(--zf-brand-subtle);
  color: var(--zf-brand);
}
.home__kind--paper {
  background: var(--zf-bg-subtle);
  color: var(--zf-text-secondary);
}

.home__recentbody {
  display: flex;
  flex-direction: column;
  min-width: 0;
  gap: 2px;
}

.home__recentbody b,
.home__recentbody small {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.home__recentbody b {
  font-size: var(--zf-text-sm);
  font-weight: var(--zf-weight-medium);
}

.home__recentbody small {
  color: var(--zf-text-tertiary);
  font-size: var(--zf-text-xs);
}

.home__recentdate {
  color: var(--zf-text-tertiary);
  font-size: var(--zf-text-xs);
  font-variant-numeric: tabular-nums;
}

.home__chev {
  color: var(--zf-text-tertiary);
  font-size: var(--zf-text-lg);
  transition: color var(--zf-duration-fast) var(--zf-ease-fast),
    transform var(--zf-duration-fast) var(--zf-ease-fast);
}

.home__classes {
  display: flex;
  flex-wrap: wrap;
  gap: var(--zf-space-2);
}

.home__class {
  display: flex;
  flex: 0 1 200px;
  flex-direction: column;
  gap: 2px;
  padding: var(--zf-space-3);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-surface);
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.home__class:hover {
  border-color: var(--zf-brand-border);
}

.home__class b {
  font-size: var(--zf-text-sm);
  font-weight: var(--zf-weight-medium);
}

.home__class small {
  color: var(--zf-text-tertiary);
  font-size: var(--zf-text-xs);
}

.home__class span {
  margin-top: var(--zf-space-1);
  color: var(--zf-text-secondary);
  font-size: var(--zf-text-xs);
  font-variant-numeric: tabular-nums;
}

.home__todo {
  display: flex;
  flex-direction: column;
  gap: 5px;
  width: 100%;
  padding: var(--zf-space-3) var(--zf-space-4);
  border: 0;
  border-bottom: 1px solid var(--zf-border-subtle);
  background: var(--zf-bg-surface);
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.home__todo:last-child {
  border-bottom: 0;
}

.home__todo:hover {
  background: var(--zf-bg-hover);
}

.home__todotop {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--zf-space-3);
}

.home__todohint {
  color: var(--zf-text-secondary);
  font-size: var(--zf-text-xs);
  line-height: var(--zf-leading-loose);
}

.home__count {
  flex: none;
  min-width: 2ch;
  text-align: right;
  font-size: var(--zf-text-2xl);
  font-weight: var(--zf-weight-semibold);
  line-height: 1;
  font-variant-numeric: tabular-nums;
}

.home__count small {
  color: var(--zf-text-tertiary);
  font-size: var(--zf-text-xs);
  font-weight: var(--zf-weight-normal);
}

.home__todoaction {
  color: var(--zf-brand);
  font-size: var(--zf-text-xs);
}

.home__cleared {
  margin: var(--zf-space-2) 0 0;
  padding: 0 var(--zf-space-1);
  color: var(--zf-text-tertiary);
  font-size: var(--zf-text-xs);
}

.home__quick {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: var(--zf-space-2);
}
.home__quick > button {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 72px;
  padding: 12px 14px;
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-surface);
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: border-color var(--zf-duration-fast) var(--zf-ease-fast),
    background var(--zf-duration-fast) var(--zf-ease-fast);
}
.home__quick > button:hover { border-color: var(--zf-brand-border); background: var(--zf-brand-subtle); }
.home__quick > button:focus-visible { outline: 2px solid var(--zf-brand); outline-offset: 2px; }
.home__quickicon {
  display: grid;
  flex: none;
  place-items: center;
  width: 34px;
  height: 34px;
  border-radius: 8px;
  background: var(--zf-bg-subtle);
  color: var(--zf-brand);
}
.home__quickicon svg { width: 18px; height: 18px; fill: none; stroke: currentColor; stroke-width: 1.5; stroke-linecap: round; stroke-linejoin: round; }
.home__quick span:last-child { display: grid; gap: 2px; min-width: 0; }
.home__quick b { font-size: var(--zf-text-sm); font-weight: var(--zf-weight-medium); }
.home__quick small { overflow: hidden; color: var(--zf-text-tertiary); font-size: 11px; white-space: nowrap; text-overflow: ellipsis; }

.home__meta {
  margin: 0;
  padding-top: var(--zf-space-1);
  color: var(--zf-text-secondary);
  font-size: var(--zf-text-xs);
  font-variant-numeric: tabular-nums;
}
@media (max-width: 900px) {
  .home__quick { grid-template-columns: 1fr; }
  .home__quick > button { min-height: 60px; }
}

@media (max-width: 1000px) {
  .home__grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
