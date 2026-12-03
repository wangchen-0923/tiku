<script setup lang="ts">
/**
 * 作业列表 + 新建任务。
 *
 * ★★ 新建表单里没有「答题卡」字段（2026-10-19）：
 *
 *   答题卡绑定只在作业详情页的「答题卡绑定」区域完成。
 *   创建后未绑卡可保存草稿；发布时未绑卡会被阻断并提示去详情绑定。
 *   线下扫描作业必须关闭逐生乱序；纯线上作业可开启。
 *
 * ★★ 时间窗是**左闭右开**，且后端按本地时区解释。
 *   Element Plus 的 `datetime` 选择器给的是 Date 对象，
 *   `toISOString()` 会转成 UTC 带 `Z`，这是对的
 *   （README 第八节：ISO 8601 带时区）。
 */
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'

import * as A from '@/api/assignment'
import type { CreateAssignmentBody } from '@/api/assignment'
import { listPapers } from '@/api/paper'
import type { PaperBrief } from '@/api/paper'
import EmptyState from '@/components/ui/EmptyState.vue'
import PageHeader from '@/components/ui/PageHeader.vue'
import RowActions, { type RowAction } from '@/components/ui/RowActions.vue'
import SelectionBar, { type BatchAction } from '@/components/ui/SelectionBar.vue'
import { failureSummary, runBatch } from '@/utils/batch'

const router = useRouter()

const rows = ref<A.AssignmentBrief[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
const loading = ref(false)
const error = ref('')

const papers = ref<PaperBrief[]>([])
const classrooms = ref<Array<{ id: number; name: string; grade: string }>>([])
const filters = reactive({ status: '', keyword: '' })

const dialog = ref(false)
const creating = ref(false)
const form = reactive({
  paper_id: undefined as number | undefined,
  classroom_id: undefined as number | undefined,
  title: '',
  range: null as [Date, Date] | null,
  shuffle_questions: false,
  shuffle_options: false,
  allow_late: false,
  pass_ratio: 0.6,
  // ★ 交卷自动批改（2026-10-17）：默认关，由老师显式勾选
  auto_grade_on_submit: false,
})

/** 只有已定稿的卷能建任务（后端也拦，这里提前过滤，省一次往返） */
const usablePapers = computed(() =>
  papers.value.filter((p) => p.status === 'FINALIZED'),
)

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const d = await A.listAssignments({
      page: page.value,
      pageSize: pageSize.value,
      status: filters.status || undefined,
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
  await load()
  try {
    const [p, c] = await Promise.allSettled([
      listPapers({ pageSize: 100 }),
      import('@/api/org').then((m) => m.listClassrooms()),
    ])
    if (p.status === 'fulfilled') papers.value = p.value.items
    if (c.status === 'fulfilled') classrooms.value = c.value
  } catch {
    /* 下拉数据拿不到不阻塞列表 */
  }
})

function openCreate(): void {
  form.paper_id = undefined
  form.classroom_id = undefined
  form.title = ''
  form.range = null
  form.shuffle_questions = false
  form.shuffle_options = false
  form.allow_late = false
  form.pass_ratio = 0.6
  dialog.value = true
}
async function handleCreate(): Promise<void> {
  // ★ 不要写 `return ElMessage.warning(...)`：`ElMessage.warning` 返回
  //   `MessageHandler` 而不是 void，TS 会报「类型不匹配」。
  //
  // ★★ 用**局部常量 + 显式收窄**，不要靠 `missing.length` 推断：
  //    TypeScript 无法从「missing 里没有 X」推出「X 不是 undefined」，
  //    所以即使校验通过了，下面 `paper_id: form.paper_id` 仍会报
  //    「`number | undefined` 不能赋给 `number`」。
  const { paper_id, classroom_id, range } = form
  const title = form.title.trim()

  const missing: string[] = []
  if (!paper_id) missing.push('已定稿的试卷')
  if (!classroom_id) missing.push('班级')
  if (!title) missing.push('任务标题')
  if (!range?.[0] || !range?.[1]) missing.push('开始与结束时间')
  if (missing.length) {
    ElMessage.warning(`请填写：${missing.join('、')}`)
    return
  }
  if (range![0] >= range![1]) {
    ElMessage.warning('结束时间必须晚于开始时间')
    return
  }
  // ★ 到这里这几个值一定存在；用非空断言把类型收窄到 `number` / `Date`
  const [startAt, endAt] = range as [Date, Date]

  const body: CreateAssignmentBody = {
    paper_id: paper_id as number,
    classroom_id: classroom_id as number,
    title,
    // ★ 转 ISO 8601 带时区（`toISOString()` 给 UTC + Z）
    start_at: startAt.toISOString(),
    end_at: endAt.toISOString(),
    // ★ 答题卡不在新建时选；绑定只在作业详情页完成。
    shuffle_questions: form.shuffle_questions,
    shuffle_options: form.shuffle_options,
    allow_late: form.allow_late,
    pass_ratio: form.pass_ratio,
    auto_grade_on_submit: form.auto_grade_on_submit,
  }

  creating.value = true
  try {
    const a = await A.createAssignment(body)
    dialog.value = false
    ElMessage.success('已创建（草稿）。下一步去详情页发布')
    await router.push({ name: 'AssignmentDetail', params: { id: a.id } })
  } catch (e) {
    ElMessage.error(String((e as Error)?.message ?? e))
  } finally {
    creating.value = false
  }
}

function reload(): void {
  page.value = 1
  void load()
}

/* ── 批量操作（2026-12-04）──────────────────────────────────
   ★ 三个动作各有自己的状态前提，互不重叠：
       关闭收卷 → 只有「已发布」
       归档     → 已发布 / 已关闭（草稿归档没有意义，它还没发出去）
       删除     → 只有草稿
     批量条按当前选中项实时算出可做几条，做不了的不会被静默放过。 */
const selected = ref<A.AssignmentBrief[]>([])
const batchKey = ref('')
const tableRef = ref<{ clearSelection: () => void } | null>(null)

const batchActions = computed<BatchAction[]>(() => {
  const closable = selected.value.filter((r) => r.status === 'PUBLISHED')
  const archivable = selected.value.filter(
    (r) => r.status === 'PUBLISHED' || r.status === 'CLOSED',
  )
  const deletable = selected.value.filter((r) => r.status === 'DRAFT')
  const acts: BatchAction[] = []
  if (closable.length) {
    acts.push({ key: 'close', label: `关闭收卷 ${closable.length} 份` })
  }
  if (archivable.length) {
    acts.push({ key: 'archive', label: `归档 ${archivable.length} 份` })
  }
  if (deletable.length) {
    acts.push({ key: 'delete', label: `删除 ${deletable.length} 份`, danger: true })
  }
  return acts
})

function onSelectionChange(rows: A.AssignmentBrief[]): void {
  selected.value = rows
}

function clearSelection(): void {
  selected.value = []
  tableRef.value?.clearSelection()
}

async function onBatch(key: string): Promise<void> {
  const targets = selected.value.filter((r) =>
    key === 'close' ? r.status === 'PUBLISHED'
      : key === 'archive' ? (r.status === 'PUBLISHED' || r.status === 'CLOSED')
        : r.status === 'DRAFT',
  )
  if (!targets.length) return

  const verb = key === 'close' ? '关闭收卷' : key === 'archive' ? '归档' : '删除'
  const hint = key === 'close'
    ? '关闭后学生不能再提交，已交的答卷仍可批改。'
    : key === 'archive'
      ? '归档后从默认列表收起，成绩与学情保留。'
      : '删除后不可恢复，仅草稿可删。'
  try {
    await ElMessageBox.confirm(
      `${verb}选中的 ${targets.length} 份作业？${hint}`,
      `批量${verb}`,
      { confirmButtonText: verb, cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }

  batchKey.value = key
  try {
    const run = key === 'close'
      ? (id: number) => A.closeAssignment(id)
      : key === 'archive'
        ? (id: number) => A.archiveAssignment(id)
        : (id: number) => A.deleteAssignment(id)
    const r = await runBatch(targets.map((t) => t.id), run)
    if (!r.failed.length) {
      ElMessage.success(`已${verb} ${r.ok} 份`)
    } else {
      ElMessage.warning(
        `已${verb} ${r.ok} 份，${r.failed.length} 份未成功：${failureSummary(r.failed)}`,
      )
    }
    clearSelection()
    await load()
  } finally {
    batchKey.value = ''
  }
}

function rowActions(row: A.AssignmentBrief): RowAction[] {
  const acts: RowAction[] = [
    { key: 'detail', label: '详情' },
    { key: 'grading', label: '批改' },
    { key: 'analytics', label: '学情' },
  ]
  if (row.status === 'PUBLISHED') {
    acts.push({ key: 'close', label: '关闭收卷', danger: true })
  }
  if (row.status === 'PUBLISHED' || row.status === 'CLOSED') {
    acts.push({ key: 'archive', label: '归档', danger: true })
  }
  if (row.status === 'DRAFT') {
    acts.push({ key: 'delete', label: '删除草稿', danger: true })
  }
  return acts
}

async function onRowAction(key: string, row: A.AssignmentBrief): Promise<void> {
  if (key === 'detail') {
    void router.push({ name: 'AssignmentDetail', params: { id: row.id } })
    return
  }
  if (key === 'grading') {
    void router.push({ name: 'GradingWorkbench', params: { id: row.id } })
    return
  }
  if (key === 'analytics') {
    void router.push({ name: 'AssignmentAnalytics', params: { id: row.id } })
    return
  }
  try {
    if (key === 'close') {
      await ElMessageBox.confirm(
        `关闭「${row.title}」后学生不能再提交；未交学生不会被自动判缺考。`,
        '关闭收卷',
        { confirmButtonText: '关闭收卷', cancelButtonText: '取消', type: 'warning' },
      )
      await A.closeAssignment(row.id)
      ElMessage.success('已关闭收卷')
    } else if (key === 'archive') {
      await ElMessageBox.confirm(
        `归档「${row.title}」？历史作答、成绩与学情都会保留。`,
        '归档作业',
        { confirmButtonText: '归档', cancelButtonText: '取消', type: 'warning' },
      )
      await A.archiveAssignment(row.id)
      ElMessage.success('已归档')
    } else if (key === 'delete') {
      await ElMessageBox.confirm(
        `删除草稿「${row.title}」？此操作会从列表移除草稿。`,
        '删除草稿',
        { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning' },
      )
      await A.deleteAssignment(row.id)
      ElMessage.success('草稿已删除')
    }
    await load()
  } catch (e) {
    if (e === 'cancel' || e === 'close') return
    ElMessage.error(String((e as Error)?.message ?? e))
  }
}

// ══════════════════════════════════════════════════
//  列表单元格的紧凑格式化
//
//  ★★ 这个表格的目标是「一屏看完一次作业」：
//     原来的列宽合计 1330px，1366 屏还要横向滚动才能看到「操作」。
//     现在把「试卷 + 答题卡」并成一列双行、时间窗压成一行，
//     列宽合计降到 ~940px，常见 1280 分辨率一屏即可看完。
//
//  ★ 压缩显示不等于丢信息：完整内容一律进 tooltip。
// ══════════════════════════════════════════════════

const pad2 = (n: number): string => String(n).padStart(2, '0')

function fmtClock(d: Date): string {
  return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`
}

function fmtDay(d: Date): string {
  return `${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`
}

/** 时间窗压一行：同一天只写一次日期；跨年时日期带年份。 */
function fmtRange(start: string, end: string): string {
  const s = new Date(start)
  const e = new Date(end)
  if (Number.isNaN(s.getTime()) || Number.isNaN(e.getTime())) return '—'
  if (s.getFullYear() !== e.getFullYear()) {
    const full = (x: Date): string => `${x.getFullYear()}-${fmtDay(x)}`
    return `${full(s)} ${fmtClock(s)} → ${full(e)} ${fmtClock(e)}`
  }
  if (fmtDay(s) === fmtDay(e)) {
    return `${fmtDay(s)} ${fmtClock(s)}–${fmtClock(e)}`
  }
  return `${fmtDay(s)} ${fmtClock(s)} → ${fmtDay(e)} ${fmtClock(e)}`
}

/** 时间窗的完整文本（tooltip 用，避免压缩后看不出年份）。 */
function fullRange(start: string, end: string): string {
  const s = new Date(start)
  const e = new Date(end)
  if (Number.isNaN(s.getTime()) || Number.isNaN(e.getTime())) return '—'
  return `${s.toLocaleString()} – ${e.toLocaleString()}`
}

/** 答题卡的一行文本（双行主信息列的第二行 + tooltip）。 */
function sheetText(row: A.AssignmentBrief): string {
  if (!row.sheet_template_id) return '未绑定答题卡'
  const name = row.sheet_template_name || `#${row.sheet_template_id}`
  const ver = row.sheet_template_version ? ` v${row.sheet_template_version}` : ''
  return `${name}${ver}`
}

// ══════════════════════════════════════════════════════════════
//  「卡住的作业」看板（跨班）
// ══════════════════════════════════════════════════════════════

const boardVisible = ref(false)
const boardLoading = ref(false)
const board = ref<A.ProgressBoard | null>(null)

/** 不传 classroom_id → 后端按「我教的班」跨班取。 */
async function openBoard(): Promise<void> {
  boardVisible.value = true
  boardLoading.value = true
  try {
    board.value = await A.getProgressBoard(undefined, 12)
  } catch {
    board.value = null
  } finally {
    boardLoading.value = false
  }
}

function boardGo(item: A.ProgressBoardItem): void {
  const name = item.next === 'grade'
    ? 'GradingWorkbench'
    : item.next === 'analyze' ? 'AssignmentAnalytics'
    : 'AssignmentDetail'
  void router.push({ name, params: { id: item.assignment_id } })
}
</script>

<template>
  <div class="zf-stack">
    <PageHeader title="作业">
      <template #actions>
        <el-button @click="openBoard">卡住的作业</el-button>
        <el-button type="primary" @click="openCreate">新建任务</el-button>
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
      <div class="list-head">
        <span class="list-head__t">全部作业</span>
        <span class="zf-dim">共 {{ total }} 次</span>
        <div class="sp"></div>
        <el-input
          v-model="filters.keyword"
          clearable
          placeholder="搜索作业标题"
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
            v-for="(l, v) in A.ASSIGNMENT_STATUS_LABEL"
            :key="v"
            :label="l"
            :value="v"
          />
        </el-select>
        <el-button size="small" @click="load">刷新</el-button>
      </div>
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
        class="list-table"
        @selection-change="onSelectionChange"
      >
        <el-table-column type="selection" width="44" fixed="left" />
        <!-- ★ 不显示 ID 列：它对老师没有意义，64px 却是压不进一屏的主因之一。
             要 ID 时在详情页 URL 上就能看到。 -->
        <el-table-column label="标题" min-width="180" show-overflow-tooltip>
          <template #default="{ row }">
            <a
              href="javascript:void(0)"
              @click="router.push({ name: 'AssignmentDetail', params: { id: row.id } })"
            >
              {{ row.title }}
            </a>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="88">
          <template #default="{ row }">
            <el-tag size="small" :type="A.ASSIGNMENT_STATUS_TONE[row.status]">
              {{ A.assignmentStatusLabel(row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column
          label="班级"
          width="120"
          show-overflow-tooltip
          prop="classroom_name"
        />
        <!-- ★★ 试卷 + 答题卡合成一列（双行）：
             这两者在老师眼里是「这份作业考什么、用什么卡」，
             拆成两列各占 170/190px，实际大部分文字是溢出的。
             双行后 210px 就装得下，完整内容走 tooltip。 -->
        <el-table-column label="试卷 / 答题卡" min-width="210">
          <template #default="{ row }">
            <el-tooltip placement="top" :show-after="300">
              <template #content>
                <div>试卷：{{ row.paper_title }}</div>
                <div>
                  答题卡：{{ sheetText(row) }}
                  <template v-if="!row.sheet_template_id">（发布前需绑定）</template>
                </div>
              </template>
              <div class="pcell">
                <div class="pcell__paper">{{ row.paper_title }}</div>
                <div class="pcell__sheet">
                  <template v-if="row.sheet_template_id">
                    <el-tag size="small" type="success">卡</el-tag>
                    <span class="pcell__name">{{ sheetText(row) }}</span>
                  </template>
                  <span v-else class="zf-dim">未绑定答题卡</span>
                </div>
              </div>
            </el-tooltip>
          </template>
        </el-table-column>
        <!-- ★ 时间窗一行显示：190px 够放「10-20 08:00 → 10-21 18:00」，
             完整时间（含年份）在 tooltip 里。 -->
        <el-table-column label="时间窗" width="190">
          <template #default="{ row }">
            <el-tooltip placement="top" :show-after="300" :content="fullRange(row.start_at, row.end_at)">
              <span class="zftime">{{ fmtRange(row.start_at, row.end_at) }}</span>
            </el-tooltip>
          </template>
        </el-table-column>
        <el-table-column label="乱序" width="92">
          <template #default="{ row }">
            <el-tag v-if="row.shuffle_questions" size="small" type="info" class="shuffle-tag">
              题序
            </el-tag>
            <el-tag v-if="row.shuffle_options" size="small" type="info" class="shuffle-tag">
              选项
            </el-tag>
            <span
              v-if="!row.shuffle_questions && !row.shuffle_options"
              class="zf-dim"
            >
              关
            </span>
          </template>
        </el-table-column>
        <!-- ★ 列表直接给三条主链路，而不是只留「详情」再让老师多点两次：
             作业列表最常见的下一步就是看批改进度或看学情。 -->
        <el-table-column label="操作" width="170">
          <template #default="{ row }">
            <RowActions :items="rowActions(row)" @action="(k) => onRowAction(k, row)" />
          </template>
        </el-table-column>
        <template #empty>
          <EmptyState
            v-if="!loading"
            tone="guide"
            text="还没有作业"
            action-text="新建任务"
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

    <!-- ── 新建任务 ── -->
    <el-dialog v-model="dialog" title="新建任务" width="680px">
      <el-form label-width="96px">
        <el-form-item label="试卷">
          <el-select
            v-model="form.paper_id"
            filterable
            placeholder="只能选已定稿的试卷"
            style="width: 100%"
          >
            <el-option
              v-for="p in usablePapers"
              :key="p.id"
              :label="`${p.title}（${p.item_count} 题 / ${Number(p.total_score).toFixed(0)} 分）`"
              :value="p.id"
            />
          </el-select>
          <span
            v-if="!usablePapers.length"
            class="zf-dim"
            style="font-size: var(--zf-text-xs)"
          >
            还没有已定稿的试卷。先在「试卷」页组卷并定稿。
          </span>
        </el-form-item>

        <el-form-item label="班级">
          <el-select
            v-model="form.classroom_id"
            filterable
            placeholder="选择班级"
            style="width: 260px"
          >
            <el-option
              v-for="c in classrooms"
              :key="c.id"
              :label="c.name"
              :value="c.id"
            />
          </el-select>
          <span
            v-if="!classrooms.length"
            class="zf-dim"
            style="font-size: var(--zf-text-xs)"
          >
            还没有班级与名册，请先在「机构」里建班并导入名册。
          </span>
        </el-form-item>

        <el-form-item label="标题">
          <el-input v-model="form.title" placeholder="如：2026 秋季期中考试" />
        </el-form-item>

        <el-form-item label="时间窗">
          <el-date-picker
            v-model="form.range"
            type="datetimerange"
            range-separator="至"
            start-placeholder="开始时间"
            end-placeholder="结束时间"
            style="width: 100%"
          />
        </el-form-item>

        <el-form-item label="乱序">
          <el-checkbox v-model="form.shuffle_questions">题目乱序</el-checkbox>
          <el-checkbox v-model="form.shuffle_options">选项乱序</el-checkbox>
          <div class="zf-dim" style="width: 100%; font-size: var(--zf-text-xs)">
            乱序按「每个学生」冻结；线下扫描作业必须关闭乱序，
            纯线上作业可开启。答题卡在作业详情页绑定。
          </div>
        </el-form-item>

        <el-form-item label="允许迟交">
          <el-switch v-model="form.allow_late" />
          <span class="zf-dim" style="margin-left: 8px; font-size: var(--zf-text-xs)">
            关闭后，到截止时间学生无法再进入答题
          </span>
        </el-form-item>

        <el-form-item label="交卷自动批改">
          <el-switch v-model="form.auto_grade_on_submit" />
          <span class="zf-dim" style="margin-left: 8px; font-size: var(--zf-text-xs)">
            勾选后，学生一交卷就自动批改他这一份（客观题与填空题）；
            发布后也能在作业详情页改
          </span>
        </el-form-item>

        <el-form-item label="及格线">
          <el-input-number
            v-model="form.pass_ratio"
            :min="0"
            :max="1"
            :step="0.05"
            controls-position="right"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialog = false">取消</el-button>
        <el-button type="primary" :loading="creating" @click="handleCreate">
          创建（草稿）
        </el-button>
      </template>
    </el-dialog>
  </div>

  <!-- ══════════ 卡住的作业（跨班） ══════════ -->
  <el-drawer v-model="boardVisible" title="卡住的作业" :size="720" :modal="false">
    <div v-loading="boardLoading" class="board">
      <p v-if="board && board.shown < board.total" class="board__more">
        共 {{ board.total }} 份进行中，按「卡住多少」只列前 {{ board.shown }} 份
      </p>

      <div
        v-for="it in board?.items ?? []" :key="it.assignment_id"
        class="board__row"
      >
        <div class="board__main">
          <div class="board__title">{{ it.title }}</div>
          <div class="board__hint">{{ it.hint }}</div>
        </div>
        <el-tag size="small">{{ it.classroom_name }}</el-tag>
        <el-tag
          size="small"
          :type="it.next === 'collect' || it.next === 'grade' ? 'warning' : 'info'"
        >
          {{ it.next_label }}
        </el-tag>
        <el-button size="small" @click="boardGo(it)">去处理</el-button>
      </div>

      <p v-if="board && !board.items.length" class="board__more">
        没有卡住的作业。
      </p>
    </div>
  </el-drawer>
</template>

<style scoped>
.sp {
  flex: 1;
}
.list-head {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  flex-wrap: wrap;
  padding: 10px var(--zf-space-5);
  border-bottom: 1px solid var(--zf-border-subtle);
}
/* ── 卡住的作业（抽屉内） ── */
.board { display: flex; flex-direction: column; gap: var(--zf-space-2); }
.board__more { margin: 0; font-size: var(--zf-text-xs); color: var(--zf-text-tertiary); }
.board__row {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  padding: 10px 12px;
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-md);
}
.board__main { flex: 1; min-width: 0; }
.board__title {
  font-size: var(--zf-text-sm);
  overflow: hidden; white-space: nowrap; text-overflow: ellipsis;
}
.board__hint { font-size: var(--zf-text-xs); color: var(--zf-text-tertiary); margin-top: 2px; }

.list-head__t {
  font-size: var(--zf-text-sm);
  font-weight: var(--zf-weight-semibold);
}
.pager {
  display: flex;
  justify-content: flex-end;
  padding: var(--zf-space-4) var(--zf-space-5);
  border-top: 1px solid var(--zf-border-subtle);
}

/* ── 紧凑表格 ──
   行高从默认 ~48px 收到 ~40px，配合压窄的列宽让一次作业一屏看完。 */
.list-table :deep(.el-table__cell) {
  padding: 6px 0;
}
.list-table :deep(.cell) {
  line-height: 1.35;
}
/* 试卷 / 答题卡 双行单元格：第一行主信息，第二行弱化 */
.pcell {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.pcell__paper {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.pcell__sheet {
  display: flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}
.pcell__name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
/* 时间窗：等宽数字，避免每行宽度跳动 */
.zftime {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.shuffle-tag + .shuffle-tag {
  margin-left: 4px;
}
</style>
