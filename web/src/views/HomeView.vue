<script setup lang="ts">
/**
 * 概览 · 教师开工驾驶舱（v2）。
 *
 * 原则：
 * - 首屏骨架屏，不整屏遮罩闪跳；
 * - 顶部 4 项核心指标可点击直达；
 * - 主栏聚焦「继续工作（最近试卷/作业）+ 班级直达」，每条带明确下一步动作；
 * - 侧栏聚焦「待处理清单 + 快捷开始」，零冗余解释段。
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
import SkeletonBlock from '@/components/ui/SkeletonBlock.vue'
import StatTile from '@/components/ui/StatTile.vue'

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
  cta: string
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
    cta: '编辑试卷',
  }))
  const assignments: RecentItem[] = recentAssignments.value.map((a) => ({
    key: `assignment-${a.id}`,
    kind: '作业',
    title: a.title,
    meta: [a.classroom_name, a.paper_title].filter(Boolean).join(' · '),
    updatedAt: a.updated_at || a.published_at || a.created_at,
    routeName: 'AssignmentDetail',
    id: a.id,
    cta: '查看进度',
  }))
  return [...papers, ...assignments]
    .sort((a, b) => Date.parse(b.updatedAt) - Date.parse(a.updatedAt))
    .slice(0, 6)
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
  <div class="zf-stack home">
    <PageHeader title="概览">
      <template #actions>
        <el-button @click="router.push({ name: 'ImportPaper' })">导入试卷</el-button>
        <el-button @click="router.push({ name: 'PaperList' })">组卷</el-button>
        <el-button type="primary" @click="router.push({ name: 'AssignmentList' })">
          布置作业
        </el-button>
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

    <!-- 顶部四项核心指标带 -->
    <SkeletonBlock v-if="loading" variant="metrics" :rows="4" />
    <section v-else class="home__kpis">
      <StatTile
        density="lg"
        interactive
        label="可组卷题库"
        :value="usable ?? '—'"
        :unit="total !== null ? `/ ${total}` : ''"
        :sub="usableRatio ? `可用率 ${usableRatio}` : ''"
        @click="router.push({ name: 'QuestionList' })"
      />

      <StatTile
        density="lg"
        interactive
        label="待处理事项"
        :value="pendingTotal"
        unit="件"
        :sub="`${activeCards.length} 类待办`"
        :alert="pendingTotal > 0"
        @click="activeCards[0] ? go(activeCards[0]) : router.push({ name: 'QuestionList' })"
      />

      <StatTile
        density="lg"
        interactive
        label="在教班级"
        :value="activeClassrooms.length"
        unit="个"
        sub="座位表与学情画布"
        @click="router.push({ name: 'Classroom' })"
      />

      <StatTile
        density="lg"
        interactive
        kind="text"
        label="知识库"
        value="知识卡"
        sub="树结构与审核队列"
        @click="router.push({ name: 'Knowledge' })"
      />
    </section>

    <div class="home__grid">
      <section class="home__main">
        <!-- 最近工作 -->
        <div class="home__panel">
          <div class="home__panelhead">
            <h2>继续工作</h2>
            <div class="home__panelacts">
              <RouterLink class="home__link" :to="{ name: 'PaperList' }">全部试卷</RouterLink>
              <RouterLink class="home__link" :to="{ name: 'AssignmentList' }">全部作业</RouterLink>
            </div>
          </div>

          <SkeletonBlock v-if="recentLoading" variant="list" :rows="4" />

          <div v-else-if="recentItems.length" class="home__recent">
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
              <span class="home__recentdate zf-num">{{ shortDate(item.updatedAt) }}</span>
              <span class="home__cta">{{ item.cta }} ›</span>
            </button>
          </div>

          <EmptyState
            v-else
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
        </div>

        <!-- 班级快捷网格 -->
        <div v-if="activeClassrooms.length" class="home__panel">
          <div class="home__panelhead">
            <h2>班级</h2>
            <RouterLink class="home__link" :to="{ name: 'Classroom' }">
              全部班级 ›
            </RouterLink>
          </div>
          <div class="home__classes">
            <button
              v-for="c in activeClassrooms.slice(0, 6)"
              :key="c.id"
              type="button"
              class="home__class"
              @click="openClassroom(c)"
            >
              <span class="home__classtop">
                <b>{{ c.name }}</b>
                <span class="home__classcnt zf-num">{{ c.student_count ?? '—' }} 人</span>
              </span>
              <small>
                {{ [c.grade, c.major_name].filter(Boolean).join(' · ') || c.academic_year }}
              </small>
            </button>
          </div>
        </div>
      </section>

      <aside class="home__side">
        <div class="home__panel">
          <div class="home__panelhead">
            <h2>待处理</h2>
            <span v-if="!loading" class="home__summary zf-num">{{ activeCards.length }} 项</span>
          </div>

          <SkeletonBlock v-if="loading" variant="cards" :rows="3" />

          <div v-else-if="activeCards.length" class="home__todos">
            <button
              v-for="c in activeCards"
              :key="c.key"
              type="button"
              class="home__todo"
              :style="{ '--todo-tone': TONE_STYLE[c.tone] }"
              @click="go(c)"
            >
              <span class="home__todotop">
                <b>{{ c.title }}</b>
                <span class="home__count zf-num">
                  {{ c.count }}
                  <small>{{ c.unit }}</small>
                </span>
              </span>
              <span class="home__todohint">{{ c.hint }}</span>
              <span class="home__todoaction">{{ c.action.label }} →</span>
            </button>
          </div>

          <EmptyState
            v-else-if="cards.length"
            text="待办已全部清空"
          />
          <EmptyState
            v-else-if="!errorMsg"
            text="暂无待处理事项"
          />

          <p v-if="!loading && clearedNames.length" class="home__cleared">
            已清空：{{ clearedNames.join('、') }}
          </p>
        </div>
      </aside>
    </div>
  </div>
</template>

<style scoped>
.home__summary {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}

.home__kpis {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: var(--zf-space-3);
}

.home__grid {
  display: grid;
  grid-template-columns: minmax(0, 1.65fr) minmax(300px, 1fr);
  gap: var(--zf-space-4);
  align-items: start;
}

.home__main,
.home__side {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-4);
  min-width: 0;
}

.home__panel {
  padding: var(--zf-space-5);
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-lg);
}

.home__panelhead {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-3);
  margin-bottom: var(--zf-space-4);
}

.home__panelhead h2 {
  margin: 0;
  font-size: var(--zf-text-md);
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-text-primary);
}

.home__panelacts {
  display: flex;
  align-items: center;
  gap: var(--zf-space-4);
}

.home__link {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  text-decoration: none;
}

.home__link:hover {
  color: var(--zf-brand);
}

.home__recent {
  display: flex;
  flex-direction: column;
}

.home__recentrow {
  display: grid;
  grid-template-columns: 44px minmax(0, 1fr) auto auto;
  align-items: center;
  gap: var(--zf-space-3);
  width: 100%;
  padding: var(--zf-space-3) var(--zf-space-2);
  border: 0;
  border-bottom: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-md);
  background: transparent;
  color: var(--zf-text-primary);
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: background-color var(--zf-duration-fast) var(--zf-ease-fast);
}

.home__recentrow:last-child {
  border-bottom: 0;
}

.home__recentrow:hover {
  background: var(--zf-bg-subtle);
}

.home__kind {
  display: inline-grid;
  place-items: center;
  height: 22px;
  border-radius: var(--zf-radius-sm);
  font-size: 11px;
  font-weight: var(--zf-weight-semibold);
}

.home__kind--paper {
  background: var(--zf-brand-subtle);
  color: var(--zf-brand);
}

.home__kind--assignment {
  background: var(--zf-success-bg);
  color: var(--zf-success);
}

.home__recentbody {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.home__recentbody b {
  font-size: var(--zf-text-sm);
  font-weight: var(--zf-weight-medium);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.home__recentbody small {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.home__recentdate {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}

.home__cta {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  white-space: nowrap;
}

.home__recentrow:hover .home__cta {
  color: var(--zf-brand);
}

.home__classes {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(190px, 1fr));
  gap: var(--zf-space-3);
}

.home__class {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: var(--zf-space-3) var(--zf-space-4);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-subtle);
  color: var(--zf-text-primary);
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition:
    border-color var(--zf-duration-fast) var(--zf-ease-fast),
    background-color var(--zf-duration-fast) var(--zf-ease-fast);
}

.home__class:hover {
  border-color: var(--zf-brand-border);
  background: var(--zf-bg-surface);
}

.home__classtop {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-2);
}

.home__classtop b {
  font-size: var(--zf-text-sm);
  font-weight: var(--zf-weight-semibold);
}

.home__classcnt {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}

.home__class small {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}

.home__todos {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-3);
}

.home__todo {
  display: flex;
  flex-direction: column;
  gap: 6px;
  width: 100%;
  padding: var(--zf-space-3) var(--zf-space-4);
  border: 1px solid var(--zf-border);
  border-left: 3px solid var(--todo-tone, var(--zf-brand));
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-subtle);
  color: var(--zf-text-primary);
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition:
    background-color var(--zf-duration-fast) var(--zf-ease-fast),
    border-color var(--zf-duration-fast) var(--zf-ease-fast);
}

.home__todo:hover {
  background: var(--zf-bg-surface);
  border-color: var(--zf-border-strong);
  border-left-color: var(--todo-tone, var(--zf-brand));
}

.home__todotop {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--zf-space-2);
}

.home__todotop b {
  font-size: var(--zf-text-sm);
  font-weight: var(--zf-weight-semibold);
}

.home__count {
  font-size: var(--zf-text-xl);
  font-weight: var(--zf-weight-semibold);
  color: var(--todo-tone, var(--zf-brand));
}

.home__count small {
  margin-left: 2px;
  font-size: var(--zf-text-xs);
  font-weight: var(--zf-weight-normal);
  color: var(--zf-text-tertiary);
}

.home__todohint {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  line-height: 1.45;
}

.home__todoaction {
  font-size: var(--zf-text-xs);
  font-weight: var(--zf-weight-medium);
  color: var(--zf-brand);
}

.home__cleared {
  margin: var(--zf-space-4) 0 0;
  padding-top: var(--zf-space-3);
  border-top: 1px dashed var(--zf-border-subtle);
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}

@media (max-width: 1080px) {
  .home__kpis {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .home__grid {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 600px) {
  .home__kpis {
    grid-template-columns: 1fr;
  }

  .home__recentrow {
    grid-template-columns: 42px minmax(0, 1fr);
  }

  .home__recentdate,
  .home__cta {
    display: none;
  }
}
</style>
