<script setup lang="ts">
/**
 * 资产管理（`/admin-assets`）· 平台管理员看某一位教师名下的资产。
 *
 * ★★ 为什么这一页是**独立页面**，而不是给题库/试卷页加个「看全校」开关：
 *
 *   用户 2026-11-22 的原话是「admin 可以看全校，但不是混在一起的，
 *   专门设计一个资产管理页面，选择教师账号，查看该教师账号下的资产」。
 *
 *   混合视图的问题不在于「能看到」，而在于**列表里分不清谁是谁的**：
 *   一页 20 条里 3 条自己的、17 条别人的，而列上没有归属人字段，
 *   管理员一旦误操作就改在别人的资产上。所以分成两种视图：
 *
 *     日常视图（题库/试卷页）= 「我的」
 *     本页                    = 「某个人的、**只读**」
 *
 * ★★ 三条这一页必须自己守住的规矩：
 *
 *   1. **只读**。本页所有请求都是 GET，页面上一律不出「编辑 / 删除」
 *      按钮 —— 不是"先藏起来再说"，而是**后端根本没有写接口**。
 *      要改内容就走对应模块的详情页，那条路上有归属判据会按人 403。
 *
 *   2. **先选人，再看东西**。右侧清空态写清楚「在左侧选一位教师」，
 *      而不是进门就并发拉全校数据 —— 那等于又造了一个混合视图。
 *
 *   3. **计数与列表同源**。左侧那个「题 12」来自后端同一个 filter，
 *      所以它和右侧「题目」页签的 `total` 必然相等。
 *      本页**不做**「自己数一遍列表长度」的兜底：两处各数一遍早晚会漂移，
 *      而漂移的表现只是"数字对不上"，没人会报这个 bug。
 *
 * ★ 一个刻意的缺口：五类资产里有**作业**，但后端没有 `assignments/`
 *   列表接口（作业的取舍是「看数量就够了，要看内容去作业模块」）。
 *   所以「作业」只出现在汇总数字里，没有对应的页签 —— 这是设计，
 *   不是没做完。
 */
import { computed, onMounted, ref } from 'vue'

import * as AS from '@/api/assets'
import { ApiError } from '@/api/http'

// ── 左栏：教师列表 ──
const teachers = ref<AS.AssetTeacher[]>([])
const total = ref(0)
const loadingTeachers = ref(false)
const search = ref('')
const page = ref(1)
/** ★ 一所学校几十位教师，一页 50 足够；翻页会打断「先找人」这个动作。 */
const PAGE_SIZE = 50

// ── 右栏：选中的教师 ──
const selected = ref<AS.AssetTeacher | null>(null)
const summary = ref<AS.AssetSummary | null>(null)
const loadingSummary = ref(false)

type TabKey = 'questions' | 'papers' | 'courses' | 'classrooms'
const tab = ref<TabKey>('questions')
/** 已经拉过数据的页签。★ 切回来不重拉，除非点「刷新」。 */
const loaded = ref<Record<TabKey, boolean>>({
  questions: false,
  papers: false,
  courses: false,
  classrooms: false,
})

const questions = ref<AS.AssetQuestion[]>([])
const questionTotal = ref(0)
const questionPage = ref(1)
const loadingQuestions = ref(false)

const papers = ref<AS.AssetPaper[]>([])
const paperTotal = ref(0)
const paperPage = ref(1)
const loadingPapers = ref(false)

const courses = ref<AS.AssetCourse[]>([])
const loadingCourses = ref(false)

const classrooms = ref<AS.AssetClassroom[]>([])
const loadingClassrooms = ref(false)

const error = ref('')

// ── 显示名映射（★ 数据库值是英文码，界面必须给中文） ──
const TYPE_LABEL: Record<string, string> = {
  SINGLE_CHOICE: '单选题',
  MULTIPLE_CHOICE: '多选题',
  TRUE_FALSE: '判断题',
  FILL_BLANK: '填空题',
  SHORT_ANSWER: '简答题',
  ANALYSIS: '分析题',
  CALCULATION: '计算题',
  DRAWING: '作图题',
  ESSAY: '论述题',
}
const Q_STATUS_LABEL: Record<string, string> = {
  DRAFT: '草稿',
  PENDING_REVIEW: '待审核',
  APPROVED: '已审核',
  REJECTED: '已拒绝',
  ARCHIVED: '归档',
}
const P_STATUS_LABEL: Record<string, string> = {
  DRAFT: '草稿',
  FINALIZED: '已定稿',
  ARCHIVED: '归档',
}
const KIND_LABEL: Record<string, string> = {
  PERSONAL: '个人',
  PUBLIC: '公共',
}
const REVIEW_LABEL: Record<string, string> = {
  NONE: '未提交',
  PENDING: '待审核',
  APPROVED: '已通过',
  REJECTED: '已驳回',
}

const statTiles = computed(() => {
  const c = summary.value?.counts
  if (!c) return []
  return [
    { key: 'questions', label: '题目', value: c.questions },
    { key: 'papers', label: '试卷', value: c.papers },
    { key: 'assignments', label: '作业', value: c.assignments },
    { key: 'courses', label: '课程', value: c.courses },
    { key: 'classrooms', label: '班级', value: c.classrooms },
  ]
})

function errMsg(e: unknown): string {
  if (e instanceof ApiError) {
    // ★ 跨机构 / 非教师角色后端一律返 404（不返 403：连「存在」都不暴露），
    //   所以这里不要把它改写成「权限不足」。
    return e.message
  }
  return e instanceof Error ? e.message : '请求失败'
}

async function loadTeachers(): Promise<void> {
  loadingTeachers.value = true
  error.value = ''
  try {
    const r = await AS.listAssetTeachers({
      search: search.value.trim(),
      page: page.value,
      pageSize: PAGE_SIZE,
    })
    teachers.value = r.items
    total.value = r.total
  } catch (e) {
    error.value = errMsg(e)
  } finally {
    loadingTeachers.value = false
  }
}

function doSearch(): void {
  page.value = 1
  void loadTeachers()
}

function onPage(p: number): void {
  page.value = p
  void loadTeachers()
}

async function selectTeacher(t: AS.AssetTeacher): Promise<void> {
  selected.value = t
  summary.value = null
  questions.value = []
  papers.value = []
  courses.value = []
  classrooms.value = []
  questionPage.value = 1
  paperPage.value = 1
  loaded.value = {
    questions: false, papers: false, courses: false, classrooms: false,
  }
  tab.value = 'questions'
  await loadSummary()
  await ensureTab('questions')
}

async function loadSummary(): Promise<void> {
  if (!selected.value) return
  loadingSummary.value = true
  try {
    summary.value = await AS.getAssetSummary(selected.value.id)
  } catch (e) {
    error.value = errMsg(e)
  } finally {
    loadingSummary.value = false
  }
}

async function loadQuestions(): Promise<void> {
  if (!selected.value) return
  loadingQuestions.value = true
  try {
    const r = await AS.listAssetQuestions(selected.value.id, {
      page: questionPage.value,
      pageSize: 20,
    })
    questions.value = r.items
    questionTotal.value = r.total
    loaded.value.questions = true
  } catch (e) {
    error.value = errMsg(e)
  } finally {
    loadingQuestions.value = false
  }
}

async function loadPapers(): Promise<void> {
  if (!selected.value) return
  loadingPapers.value = true
  try {
    const r = await AS.listAssetPapers(selected.value.id, {
      page: paperPage.value,
      pageSize: 20,
    })
    papers.value = r.items
    paperTotal.value = r.total
    loaded.value.papers = true
  } catch (e) {
    error.value = errMsg(e)
  } finally {
    loadingPapers.value = false
  }
}

async function loadCourses(): Promise<void> {
  if (!selected.value) return
  loadingCourses.value = true
  try {
    const r = await AS.listAssetCourses(selected.value.id)
    courses.value = r.items
    loaded.value.courses = true
  } catch (e) {
    error.value = errMsg(e)
  } finally {
    loadingCourses.value = false
  }
}

async function loadClassrooms(): Promise<void> {
  if (!selected.value) return
  loadingClassrooms.value = true
  try {
    const r = await AS.listAssetClassrooms(selected.value.id)
    classrooms.value = r.items
    loaded.value.classrooms = true
  } catch (e) {
    error.value = errMsg(e)
  } finally {
    loadingClassrooms.value = false
  }
}

/** 切页签时才拉 —— 进页面只拉「题目」一枪，其余按需。 */
async function ensureTab(k: TabKey): Promise<void> {
  if (loaded.value[k]) return
  if (k === 'questions') await loadQuestions()
  else if (k === 'papers') await loadPapers()
  else if (k === 'courses') await loadCourses()
  else await loadClassrooms()
}

function onTabChange(name: string | number): void {
  void ensureTab(String(name) as TabKey)
}

async function refreshAll(): Promise<void> {
  await loadTeachers()
  if (selected.value) {
    await loadSummary()
    loaded.value = {
      questions: false, papers: false, courses: false, classrooms: false,
    }
    await ensureTab(tab.value)
  }
}

onMounted(loadTeachers)
</script>

<template>
  <div class="am">
    <header class="zf-page-head">
      <div>
        <h1 class="zf-page-title">资产管理</h1>
        <p class="zf-page-desc">
          选一位教师，查看他名下的<b>题目、试卷、课程、班级</b>。
          本页<b>只读</b> —— 要改内容请去对应模块。
        </p>
      </div>
      <div class="am__acts">
        <el-button @click="refreshAll">刷新</el-button>
      </div>
    </header>

    <el-alert
      v-if="error"
      type="error"
      :title="error"
      show-icon
      :closable="false"
    />

    <div class="am__grid">
      <!-- ══════════ 左：教师 ─═════════ -->
      <section class="zf-card am__side">
        <div class="zf-card__head">
          <h2 class="zf-card__title">教师</h2>
          <span class="zf-dim">{{ total }} 个</span>
        </div>
        <div class="zf-card__body am__side-body">
          <el-input
            v-model="search"
            size="small"
            placeholder="搜用户名 / 姓名"
            clearable
            @keyup.enter="doSearch"
            @clear="doSearch"
          />

          <div v-loading="loadingTeachers" class="am__list">
            <button
              v-for="t in teachers"
              :key="t.id"
              type="button"
              class="am__row"
              :class="{ 'am__row--on': selected?.id === t.id }"
              @click="selectTeacher(t)"
            >
              <span class="am__row-main">
                <span class="am__row-name">
                  {{ t.real_name || t.username }}
                  <span v-if="!t.is_active" class="am__badge">已停用</span>
                </span>
                <span class="am__row-sub">{{ t.username }}</span>
              </span>
              <span class="am__row-nums">
                <span>题 {{ t.question_count }}</span>
                <span>卷 {{ t.paper_count }}</span>
                <span>课 {{ t.course_count }}</span>
              </span>
            </button>

            <div v-if="!loadingTeachers && teachers.length === 0" class="zf-empty">
              这所学校还没有教师账号 —— 先到「设置 › 教师账号」授权
            </div>
          </div>

          <el-pagination
            v-if="total > PAGE_SIZE"
            layout="prev, pager, next"
            :total="total"
            :page-size="PAGE_SIZE"
            :current-page="page"
            small
            @current-change="onPage"
          />
        </div>
      </section>

      <!-- ══════════ 右：该教师的资产 ─═════════ -->
      <section class="zf-card am__main">
        <div v-if="!selected" class="zf-empty" style="padding: 64px 16px">
          在左侧选一位教师，这里显示他名下的资产。
        </div>

        <template v-else>
          <div class="zf-card__head">
            <div>
              <h2 class="zf-card__title">
                {{ selected.real_name || selected.username }}
                <span class="zf-dim" style="font-weight: normal">
                  · {{ selected.username }}
                </span>
              </h2>
              <p class="am__hint">
                <template v-if="summary?.readonly">
                  只读视图：下列内容均为该教师创建，本页不提供修改入口。
                </template>
                <template v-else>正在读取该教师的资产…</template>
              </p>
            </div>
            <el-tag size="small" type="info">只读</el-tag>
          </div>

          <div class="zf-card__body">
            <div v-loading="loadingSummary" class="am__stats">
              <div v-for="s in statTiles" :key="s.key" class="am__stat">
                <span class="am__stat-v">{{ s.value }}</span>
                <span class="am__stat-k">{{ s.label }}</span>
              </div>
            </div>

            <el-tabs v-model="tab" @tab-change="onTabChange">
              <!-- ── 题目 ── -->
              <el-tab-pane label="题目" name="questions">
                <el-table
                  v-loading="loadingQuestions"
                  :data="questions"
                  size="small"
                  empty-text="这位教师名下还没有题目"
                  style="width: 100%"
                >
                  <el-table-column prop="id" label="ID" width="72" />
                  <el-table-column label="题干" min-width="320">
                    <template #default="{ row }">
                      {{ row.stem || '（无题干）' }}
                    </template>
                  </el-table-column>
                  <el-table-column label="题型" width="110">
                    <template #default="{ row }">
                      {{ TYPE_LABEL[row.type] || row.type }}
                    </template>
                  </el-table-column>
                  <el-table-column label="状态" width="100">
                    <template #default="{ row }">
                      <el-tag
                        size="small"
                        :type="row.status === 'APPROVED' ? 'success' : 'info'"
                      >
                        {{ Q_STATUS_LABEL[row.status] || row.status }}
                      </el-tag>
                    </template>
                  </el-table-column>
                  <el-table-column label="难度" width="90">
                    <template #default="{ row }">
                      {{ row.difficulty_band || '—' }}
                    </template>
                  </el-table-column>
                </el-table>
                <el-pagination
                  v-if="questionTotal > 20"
                  layout="prev, pager, next, total"
                  :total="questionTotal"
                  :page-size="20"
                  :current-page="questionPage"
                  style="margin-top: 12px"
                  @current-change="(p: number) => { questionPage = p; loadQuestions() }"
                />
              </el-tab-pane>

              <!-- ── 试卷 ── -->
              <el-tab-pane label="试卷" name="papers">
                <el-table
                  v-loading="loadingPapers"
                  :data="papers"
                  size="small"
                  empty-text="这位教师名下还没有试卷"
                  style="width: 100%"
                >
                  <el-table-column prop="id" label="ID" width="72" />
                  <el-table-column prop="title" label="标题" min-width="300" />
                  <el-table-column label="状态" width="100">
                    <template #default="{ row }">
                      <el-tag
                        size="small"
                        :type="row.status === 'FINALIZED' ? 'success' : 'info'"
                      >
                        {{ P_STATUS_LABEL[row.status] || row.status }}
                      </el-tag>
                    </template>
                  </el-table-column>
                  <el-table-column label="总分" width="90">
                    <template #default="{ row }">
                      {{ row.total_score ?? '—' }}
                    </template>
                  </el-table-column>
                </el-table>
                <el-pagination
                  v-if="paperTotal > 20"
                  layout="prev, pager, next, total"
                  :total="paperTotal"
                  :page-size="20"
                  :current-page="paperPage"
                  style="margin-top: 12px"
                  @current-change="(p: number) => { paperPage = p; loadPapers() }"
                />
              </el-tab-pane>

              <!-- ── 课程知识库 ── -->
              <el-tab-pane label="课程" name="courses">
                <el-table
                  v-loading="loadingCourses"
                  :data="courses"
                  size="small"
                  empty-text="这位教师名下还没有课程（他可以在「知识体系管理」里自建或挂载公共课程）"
                  style="width: 100%"
                >
                  <el-table-column prop="id" label="ID" width="72" />
                  <el-table-column label="课程" min-width="220">
                    <template #default="{ row }">
                      {{ row.name }}
                      <!-- ★ 挂载来源要说出来：公共库课程挂载出来的是副本，
                           出问题时得知道它来自哪一门。 -->
                      <div v-if="row.source_name" class="am__src">
                        挂载自「{{ row.source_name }}」
                      </div>
                    </template>
                  </el-table-column>
                  <el-table-column prop="code" label="编码" width="140" />
                  <el-table-column label="归属" width="90">
                    <template #default="{ row }">
                      {{ KIND_LABEL[row.kind] || row.kind }}
                    </template>
                  </el-table-column>
                  <el-table-column label="共享" width="100">
                    <template #default="{ row }">
                      <el-tag
                        v-if="row.review_status && row.review_status !== 'NONE'"
                        size="small"
                        :type="row.review_status === 'APPROVED' ? 'success' : 'info'"
                      >
                        {{ REVIEW_LABEL[row.review_status] || row.review_status }}
                      </el-tag>
                      <span v-else class="zf-dim">—</span>
                    </template>
                  </el-table-column>
                  <el-table-column label="项目 / 任务 / 知识点" width="170">
                    <template #default="{ row }">
                      {{ row.chapters }} / {{ row.tasks }} / {{ row.nodes }}
                    </template>
                  </el-table-column>
                </el-table>
              </el-tab-pane>

              <!-- ── 班级 ── -->
              <el-tab-pane label="班级" name="classrooms">
                <el-table
                  v-loading="loadingClassrooms"
                  :data="classrooms"
                  size="small"
                  empty-text="这位教师名下还没有班级"
                  style="width: 100%"
                >
                  <el-table-column prop="id" label="ID" width="72" />
                  <el-table-column prop="name" label="班级" min-width="220" />
                  <el-table-column label="年级" width="120">
                    <template #default="{ row }">
                      {{ row.grade || '—' }}
                    </template>
                  </el-table-column>
                  <el-table-column label="学生数" width="100">
                    <template #default="{ row }">
                      {{ row.student_count ?? '—' }}
                    </template>
                  </el-table-column>
                  <el-table-column label="身份" width="110">
                    <template #default="{ row }">
                      <el-tag size="small" :type="row.is_owner ? 'warning' : 'info'">
                        {{ row.is_owner ? '归属人' : '班主任' }}
                      </el-tag>
                    </template>
                  </el-table-column>
                </el-table>
              </el-tab-pane>
            </el-tabs>

            <p class="am__hint" style="margin-top: 12px">
              作业共 <b>{{ summary?.counts.assignments ?? 0 }}</b> 份 ——
              作业要看成色请去「作业」模块，本页只看数量。
            </p>
          </div>
        </template>
      </section>
    </div>
  </div>
</template>

<style scoped>
.am {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-4);
}

.am__acts {
  display: flex;
  gap: var(--zf-space-2);
}

.am__grid {
  display: grid;
  grid-template-columns: 320px minmax(0, 1fr);
  gap: var(--zf-space-3);
  align-items: start;
}

@media (max-width: 1100px) {
  .am__grid {
    grid-template-columns: 1fr;
  }
}

.am__side-body {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
  max-height: calc(100vh - 260px);
  overflow: auto;
}

.am__list {
  display: flex;
  flex-direction: column;
  min-height: 120px;
}

/* ★ 每一行是 `<button>`：键盘能 Tab 到、Enter 能进。
   用 `div @click` 键盘用户永远选不到人。 */
.am__row {
  display: flex;
  flex-direction: column;
  gap: 2px;
  width: 100%;
  padding: var(--zf-space-3) var(--zf-space-2);
  border: none;
  border-top: 1px solid var(--zf-border-subtle);
  background: transparent;
  text-align: left;
  font: inherit;
  color: inherit;
  cursor: pointer;
}

.am__row:first-child {
  border-top: none;
}

.am__row:hover {
  background: var(--zf-bg-hover);
}

.am__row:focus-visible {
  outline: 2px solid var(--zf-brand);
  outline-offset: -2px;
  border-radius: var(--zf-radius-sm);
}

/* 选中态用左侧色条而不是整块底色：整块高亮会让「当前是谁」
   和「鼠标悬停在哪」看起来一样。 */
.am__row--on {
  background: var(--zf-bg-hover);
  box-shadow: inset 3px 0 0 var(--zf-brand);
}

.am__row-name {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  font-size: var(--zf-text-sm);
  font-weight: var(--zf-weight-medium);
  color: var(--zf-text-primary);
}

.am__row-sub {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}

.am__row-nums {
  display: flex;
  gap: var(--zf-space-3);
  margin-top: 2px;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}

.am__badge {
  padding: 0 6px;
  border-radius: var(--zf-radius-sm);
  background: var(--zf-border-subtle);
  font-size: var(--zf-text-xs);
  font-weight: normal;
  color: var(--zf-text-tertiary);
}

.am__hint {
  margin: 2px 0 0;
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
  line-height: var(--zf-leading-loose);
}

.am__stats {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: var(--zf-space-2);
  margin-bottom: var(--zf-space-3);
}

@media (max-width: 900px) {
  .am__stats {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

.am__stat {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: var(--zf-space-3);
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-md);
}

.am__stat-v {
  font-size: var(--zf-text-xl);
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-text-primary);
}

.am__stat-k {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}

.am__src {
  margin-top: 2px;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}
</style>
