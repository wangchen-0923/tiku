<script setup lang="ts">
/**
 * 真题 · 考点画像（`/exams`）。
 *
 * ★★ 这一页只回答三个问题（24 号 §5.2）：
 *     **考了几次 / 考到哪一层 / 爱不爱配图**。
 *   不是「真题列表」——真题的卷子与题目是录入动线，不在这里。
 *
 * ★★ 三个口径必须在界面上露出来，不能只有后端知道：
 *     ① 只统计**已人工校对**的卷子（可以临时放开看全量，但顶栏要标出来）
 *     ② 「近 3 年」是相对**库里最新一年**，不是今年 —— 所以要把窗口年份
 *        写出来（「近 3 年（2018–2020）」），否则老师会以为是今年往前数
 *     ③ 没归知识点的真题不进任何点的画像，单独一条提示，不然「考了 0 次」
 *        和「这题还没归点」看起来一样
 */
import { computed, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { useRouter } from 'vue-router'

import { getCourseHeat, getNodeProfile } from '@/api/exam'
import type { ExamHeat, ExamNodeHeat, ExamNodeProfile } from '@/api/exam'
import { listCourses } from '@/api/knowledge'
import type { Course } from '@/api/knowledge'

const courses = ref<Course[]>([])
const courseId = ref<number | undefined>(undefined)
const includeUnverified = ref(false)
const router = useRouter()

const heat = ref<ExamHeat | null>(null)
const profile = ref<ExamNodeProfile | null>(null)
const activeNodeId = ref<number | null>(null)
const loadingHeat = ref(false)
const loadingProfile = ref(false)

onMounted(async () => {
  try {
    const res = await listCourses()
    courses.value = res.items
    if (res.items.length) courseId.value = res.items[0].id
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '课程列表加载失败')
  }
})

watch([courseId, includeUnverified], () => void loadHeat())

async function loadHeat(): Promise<void> {
  if (!courseId.value) return
  loadingHeat.value = true
  try {
    heat.value = await getCourseHeat(courseId.value, !includeUnverified.value)
    // 默认展开考得最多的那个点：进页面就有内容，不用先点一下
    const first = heat.value.nodes[0]
    if (first) {
      await selectNode(first)
    } else {
      activeNodeId.value = null
      profile.value = null
    }
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '考点画像加载失败')
  } finally {
    loadingHeat.value = false
  }
}

async function selectNode(row: ExamNodeHeat): Promise<void> {
  if (!courseId.value) return
  activeNodeId.value = row.node_id
  loadingProfile.value = true
  try {
    profile.value = await getNodeProfile(
      row.node_id,
      courseId.value,
      !includeUnverified.value,
    )
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '这个点的画像加载失败')
  } finally {
    loadingProfile.value = false
  }
}

function onRowClick(row: ExamNodeHeat): void {
  if (row.node_id !== activeNodeId.value) void selectNode(row)
}

/** ★ 选中行要能看出来 —— 否则点了以后不知道右侧在看哪一个点 */
function rowClass({ row }: { row: ExamNodeHeat }): string {
  return row.node_id === activeNodeId.value ? 'is-active' : ''
}

/* ══════════════════════════════════════════════════════════════
   展示用派生
   ══════════════════════════════════════════════════════════════ */

const TREND: Record<string, { label: string; type: 'success' | 'warning' | 'info' | 'danger' }> = {
  UP: { label: '近 3 年升温', type: 'danger' },
  DOWN: { label: '近 3 年降温', type: 'info' },
  FLAT: { label: '近 3 年持平', type: 'info' },
  NEW: { label: '近 3 年才开考', type: 'warning' },
  UNKNOWN: { label: '趋势判不了', type: 'info' },
}

const trend = computed(() => TREND[profile.value?.trend ?? 'UNKNOWN'] ?? TREND.UNKNOWN)

/** 四档全列 + 未标单列。★ 未标不并进任何一档，否则分布形状是假的。 */
const levelBars = computed(() => {
  const p = profile.value
  if (!p) return []
  const rows = Object.entries(p.level_display).map(([code, label]) => ({
    key: code,
    label,
    value: p.level_distribution[code] ?? 0,
    muted: false,
  }))
  if (p.unlabeled_level) {
    rows.push({ key: '_none', label: '未标', value: p.unlabeled_level, muted: true })
  }
  return rows
})

const levelMax = computed(() =>
  Math.max(1, ...levelBars.value.map((r) => r.value)),
)

const typeRows = computed(() => {
  const p = profile.value
  if (!p) return []
  return Object.entries(p.type_distribution)
    .sort((a, b) => b[1] - a[1])
    .map(([code, value]) => ({ code, label: p.type_display[code] ?? code, value }))
})

const windowLabel = computed(() => {
  const r = profile.value?.recent
  if (!r || r.from == null || r.to == null) return '近 3 年'
  return `近 3 年（${r.from}–${r.to}）`
})

function pct(value: number): string {
  return `${Math.round(value * 100)}%`
}

function ratioText(row: ExamNodeHeat): string {
  if (!row.total) return '—'
  return `${row.figure.with_figure}/${row.total}`
}
</script>

<template>
  <div class="ex">
    <div class="ex__head">
      <div class="ex__title-wrap">
        <h1 class="ex__title">真题</h1>
        <p class="zf-muted ex__sub">
          往年考卷原来只用来算一件事：<strong>这个考点考了几次、考到哪一层、爱不爱配图</strong>。
          出题深度照它定，不靠感觉。
        </p>
      </div>
      <div class="ex__right">
        <el-select
          v-model="courseId"
          placeholder="选择课程"
          style="width: 200px"
          filterable
        >
          <el-option
            v-for="c in courses"
            :key="c.id"
            :label="`${c.name}（${c.code}）`"
            :value="c.id"
          />
        </el-select>
        <el-checkbox v-model="includeUnverified">含未校对卷</el-checkbox>
        <!-- ★ 录入入口挂在这里，不占一级导航：
             看着画像时才会想到「我这儿有一套卷还没录」。 -->
        <el-button
          size="small"
          type="primary"
          @click="router.push({ name: 'ExamEntry' })"
        >
          录入真题
        </el-button>
      </div>
    </div>

    <!-- ★ 口径变了就要说：含未校卷时数字会偏高，不能静悄悄地变 -->
    <el-alert
      v-if="includeUnverified"
      type="warning"
      :closable="false"
      show-icon
      title="当前含未校对的卷子"
      description="未校卷可能有缺题、答案标错、图丢失。下面所有数字都会偏高，只适合排查数据，不适合拿去定出题深度。"
    />

    <el-alert
      v-if="heat && heat.unassigned_items > 0"
      type="info"
      :closable="false"
      show-icon
      :title="`还有 ${heat.unassigned_items} 道真题没归知识点`"
      description="这些题不会出现在下面任何一个考点里 —— 它们不是「没考过」，只是还没归点。"
    />

    <div class="ex__body">
      <section class="ex__card ex__rank">
        <header class="ex__card-head">
          <h2 class="ex__h2">考点热度</h2>
          <span v-if="heat" class="zf-dim ex__meta">
            本课程 {{ heat.scope.items }} 道真题 · {{ heat.node_count }} 个考点
          </span>
        </header>

        <el-table
          v-loading="loadingHeat"
          :data="heat?.nodes ?? []"
          :row-class-name="rowClass"
          highlight-current-row
          size="small"
          style="width: 100%"
          @row-click="onRowClick"
        >
          <el-table-column label="考点" min-width="180">
            <template #default="{ row }">
              <div class="ex__node">{{ row.name }}</div>
              <div class="zf-dim ex__code">{{ row.code || '未编码' }}</div>
            </template>
          </el-table-column>
          <el-table-column label="考过" width="72" align="right">
            <template #default="{ row }">
              <strong>{{ row.total }}</strong> 次
            </template>
          </el-table-column>
          <el-table-column label="最近" width="72" align="right">
            <template #default="{ row }">{{ row.last_year ?? '—' }}</template>
          </el-table-column>
          <el-table-column label="最深到" width="88">
            <template #default="{ row }">
              <span v-if="row.top_level">{{ row.top_level_label }}</span>
              <span v-else class="zf-dim">未标</span>
            </template>
          </el-table-column>
          <el-table-column label="配图" width="72" align="right">
            <template #default="{ row }">{{ ratioText(row) }}</template>
          </el-table-column>
        </el-table>

        <p v-if="!loadingHeat && heat && !heat.nodes.length" class="zf-muted ex__empty">
          这门课还没有已校对的真题。录完一套卷子并按「已人工校对」标记后，
          这里才会出现考点统计。
        </p>
      </section>

      <section v-loading="loadingProfile" class="ex__card ex__detail">
        <template v-if="profile">
          <header class="ex__card-head">
            <h2 class="ex__h2">{{ profile.node.name }}</h2>
            <el-tag :type="trend.type" size="small" effect="plain">
              {{ trend.label }}
            </el-tag>
          </header>

          <div class="ex__stats">
            <div class="ex__stat">
              <span class="ex__num">{{ profile.total }}</span>
              <span class="zf-dim">历年共考</span>
            </div>
            <div class="ex__stat">
              <span class="ex__num">{{ profile.recent.count }}</span>
              <span class="zf-dim">{{ windowLabel }}</span>
            </div>
            <div class="ex__stat">
              <span class="ex__num">{{ profile.figure.with_figure }}</span>
              <span class="zf-dim">次配过图</span>
            </div>
          </div>

          <p class="zf-dim ex__note">{{ profile.trend_note }}</p>

          <h3 class="ex__h3">考到哪一层</h3>
          <div class="ex__bars">
            <div v-for="b in levelBars" :key="b.key" class="ex__bar-row">
              <span class="ex__bar-label" :class="{ 'is-muted': b.muted }">
                {{ b.label }}
              </span>
              <span class="ex__bar-track">
                <span
                  class="ex__bar-fill"
                  :class="{ 'is-muted': b.muted }"
                  :style="{ width: `${(b.value / levelMax) * 100}%` }"
                />
              </span>
              <span class="ex__bar-num">{{ b.value }}</span>
            </div>
          </div>

          <h3 class="ex__h3">常考题型</h3>
          <div class="ex__tags">
            <el-tag
              v-for="t in typeRows"
              :key="t.code"
              size="small"
              type="info"
              effect="plain"
            >
              {{ t.label }} {{ t.value }}
            </el-tag>
            <span v-if="!typeRows.length" class="zf-dim">—</span>
          </div>

          <p class="ex__figure">
            配图：{{ profile.figure.with_figure }}/{{ profile.total }}
            <span class="zf-dim">（{{ pct(profile.figure.ratio) }}）</span>
            <el-tag v-if="profile.figure.hot" size="small" type="warning" effect="plain">
              常配图
            </el-tag>
          </p>

          <div class="ex__hint">
            <span class="ex__hint-label">出题建议</span>
            <p class="ex__hint-text">{{ profile.hint }}</p>
          </div>

          <p class="zf-dim ex__src">
            口径：{{ profile.scope.verified_only ? '只算已校对卷' : '含未校对卷' }}
            <template v-if="profile.unassigned_items">
              · 本课程另有 {{ profile.unassigned_items }} 道真题未归知识点（不在此列）
            </template>
          </p>
        </template>

        <p v-else-if="!loadingHeat" class="zf-muted ex__empty">
          左侧选一个考点看它历年怎么考。
        </p>
      </section>
    </div>
  </div>
</template>

<style scoped>
.ex {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-4);
}

.ex__head {
  display: flex;
  gap: var(--zf-space-4);
  align-items: flex-start;
  justify-content: space-between;
}

.ex__title-wrap {
  min-width: 0;
}

.ex__title {
  margin: 0;
  font-size: 20px;
  font-weight: 600;
  color: var(--zf-text-primary);
}

.ex__sub {
  max-width: 760px;
  margin: var(--zf-space-1) 0 0;
  font-size: 13px;
  line-height: 1.6;
}

.ex__right {
  display: flex;
  flex: none;
  gap: var(--zf-space-3);
  align-items: center;
}

.ex__body {
  display: grid;
  grid-template-columns: minmax(360px, 1fr) minmax(320px, 420px);
  gap: var(--zf-space-4);
  align-items: start;
}

@media (max-width: 1080px) {
  .ex__body {
    grid-template-columns: 1fr;
  }
}

.ex__card {
  padding: var(--zf-space-4);
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-sm);
}

.ex__card-head {
  display: flex;
  gap: var(--zf-space-2);
  align-items: center;
  justify-content: space-between;
  margin-bottom: var(--zf-space-3);
}

.ex__h2 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--zf-text-primary);
}

.ex__h3 {
  margin: var(--zf-space-4) 0 var(--zf-space-2);
  font-size: 13px;
  font-weight: 600;
  color: var(--zf-text-secondary);
}

.ex__meta {
  font-size: var(--zf-text-xs);
}

.ex__node {
  font-size: 13px;
  color: var(--zf-text-primary);
}

.ex__code {
  font-size: 11px;
}

.ex__empty {
  margin: var(--zf-space-4) 0 0;
  font-size: 13px;
  line-height: 1.7;
}

/* 选中行要有「就是它」的视觉，否则点了以后不知道在看哪一个点 */
.ex__rank :deep(.is-active) {
  background: var(--zf-bg-hover, #f4f6fa);
}

.ex__stats {
  display: flex;
  gap: var(--zf-space-5);
}

.ex__stat {
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-size: var(--zf-text-xs);
}

.ex__num {
  font-size: 22px;
  font-weight: 600;
  line-height: 1.1;
  color: var(--zf-text-primary);
}

.ex__note {
  margin: var(--zf-space-2) 0 0;
  font-size: var(--zf-text-xs);
  line-height: 1.6;
}

.ex__bars {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.ex__bar-row {
  display: grid;
  grid-template-columns: 44px 1fr 28px;
  gap: 8px;
  align-items: center;
  font-size: var(--zf-text-xs);
}

.ex__bar-label {
  color: var(--zf-text-secondary);
}

.ex__bar-label.is-muted {
  color: var(--zf-text-tertiary, #9aa1ae);
}

.ex__bar-track {
  height: 8px;
  overflow: hidden;
  background: var(--zf-bg-muted, #eef0f4);
  border-radius: 4px;
}

.ex__bar-fill {
  display: block;
  height: 100%;
  background: var(--zf-brand);
  border-radius: 4px;
}

/* 未标用灰色：它不是一个档位，是「还不知道」 */
.ex__bar-fill.is-muted {
  background: var(--zf-text-tertiary, #c3c8d2);
}

.ex__bar-num {
  color: var(--zf-text-secondary);
  text-align: right;
}

.ex__tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.ex__figure {
  margin: var(--zf-space-3) 0 0;
  font-size: 13px;
}

.ex__hint {
  margin-top: var(--zf-space-4);
  padding: var(--zf-space-3);
  background: var(--zf-bg-muted, #f7f8fb);
  border-radius: var(--zf-radius-sm);
}

.ex__hint-label {
  font-size: 11px;
  color: var(--zf-text-secondary);
}

.ex__hint-text {
  margin: 2px 0 0;
  font-size: 13px;
  line-height: 1.7;
  color: var(--zf-text-primary);
}

.ex__src {
  margin: var(--zf-space-3) 0 0;
  font-size: 11px;
  line-height: 1.6;
}
</style>
