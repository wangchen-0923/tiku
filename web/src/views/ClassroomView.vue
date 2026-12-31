<script setup lang="ts">
/**
 * 班级工作台（`/classrooms`）。
 *
 * ★★ 这个页面是「**发布链路在第一步就断了**」的修复，本轮再往前走一步：
 *
 *    原来：班级列表 → 点名册 → 弹抽屉 → 关掉 → 回列表 → 再点下一个班。
 *    现在：**左栏班级常驻 + 主画布切模式**，切班/切模式都不跳页、不丢上下文。
 *
 * ★★ 三条后端语义约束，界面上必须**如实反映**（不能藏）：
 *     ① **学号不可改** —— 答题卡认人的唯一依据，改学号等于换一个人。
 *        所以编辑学生时学号只读，要换号只能「转出旧的 + 加入新的」。
 *     ② **删除是转出**（置 `LEFT`），不物理删除，保留历史成绩。
 *     ③ **座位地址与座号是两件事**：`seat_no` 是老师自己的座位号（答题卡/考场用），
 *        `seat_key` 是系统按排布算出来的坐标。表里两个都显示并注明。
 *
 * ★ 一级导航不动（有固定 9 项的守卫脚本），本页仍是 `/classrooms` 一个路由；
 *   当前班级与模式放进 query：`?c=12&mode=overview`，刷新/后退都能回到原位。
 */
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'

import * as A from '@/api/accounts'
import * as AS from '@/api/assignment'
import * as AN from '@/api/analytics'
import TaskProgressBar from '@/components/classroom/TaskProgressBar.vue'
import * as O from '@/api/org'
import { BusinessBranch } from '@/api/http'
import { useAuthStore } from '@/stores/auth'

import ClassSidebar from '@/components/classroom/ClassSidebar.vue'
import OverviewPanel from '@/components/classroom/OverviewPanel.vue'
import StudyPanel from '@/components/classroom/StudyPanel.vue'
import StudentProfileDrawer from '@/components/classroom/StudentProfileDrawer.vue'
import { masteryTone } from '@/utils/masteryTone'
import EmptyState from '@/components/ui/EmptyState.vue'
import PageHeader from '@/components/ui/PageHeader.vue'

type Mode = 'overview' | 'roster' | 'study'
interface StudyRow { roster_id: number; name: string; mastery: number | null }
interface WeakNode { name: string; code: string; avg: number; samples: number }
interface MasteryCell {
  node_id: number
  mastery: number
  confidence: number
  answered_count: number
}

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()

// ── 班级列表 ──
const classrooms = ref<O.Classroom[]>([])
const majors = ref<O.Major[]>([])
const loading = ref(false)
const error = ref('')

const majorName = computed(() => {
  const m = new Map<number, string>()
  for (const x of majors.value) m.set(x.id, x.name)
  return m
})

const currentId = ref<number | null>(null)
const current = computed(
  () => classrooms.value.find((c) => c.id === currentId.value) ?? null)
const mode = ref<Mode>('overview')

const MODES: Array<{ value: Mode; label: string }> = [
  { value: 'overview', label: '概览' },
  { value: 'roster', label: '名册' },
  { value: 'study', label: '学情' },
]

async function load() {
  loading.value = true
  error.value = ''
  try {
    const [cs, ms] = await Promise.all([
      O.listClassrooms({}),
      O.listMajors().catch(() => [] as O.Major[]),
    ])
    classrooms.value = cs
    majors.value = ms
    // 首次进入：优先用 query 里的班，否则第一个
    const want = Number(route.query.c) || null
    if (!currentId.value || !cs.some((c) => c.id === currentId.value)) {
      currentId.value = (want && cs.some((c) => c.id === want))
        ? want : (cs[0]?.id ?? null)
    }
    if (currentId.value != null) {
      await Promise.all([loadRoster(), loadOverview(currentId.value), loadAssignments()])
      // ★ 直接以 `?mode=study` 打开时**不走 `setMode`**，必须在这里补一次，
      //   否则学情面板永远空白（它的数据源是矩阵，不是概览）。
      if (mode.value === 'study') void loadHeatmap(currentId.value)
    }
  } catch (e) {
    error.value = e instanceof Error ? e.message : '加载失败'
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  const m = String(route.query.mode || '')
  if (m === 'roster' || m === 'study' || m === 'overview') mode.value = m
  /**
   * ★ 从作业详情「收卷 · 去处理」跳进来时，要直接落在**这个班、这份作业**的
   *   收交登记层。原来只带 `c` / `mode`，落点是班级首页 —— 老师看到的是
   *   座位表和一堆计数，得自己再点「登记收交」再选作业，等于「去处理」
   *   把他送回了起点。
   */
  const wantTask = Number(route.query.task) || null
  const wantCollect = route.query.collect === '1'
  void load().then(() => {
    if (!wantCollect) return
    if (wantTask && assignments.value.some((a) => a.id === wantTask)) {
      collectId.value = wantTask
    } else if (wantTask) {
      // ★ 不静默换成第一份：换了老师会以为登记的是这份作业
      ElMessage.warning('这份作业不在本班进行中的作业里，请在下方选择要登记的作业')
    }
    collectOpen.value = true
    // 用完即清：刷新或后退不该再自动展开这一层
    const q = { ...route.query }
    delete q.collect
    delete q.task
    void router.replace({ query: q })
  })
  void loadTeachers()
})

/** query 同步（`replace` 而不是 `push`：切班不是一次「导航」） */
watch([currentId, mode], () => {
  if (currentId.value == null) return
  void router.replace({
    query: { ...route.query, c: String(currentId.value), mode: mode.value },
  })
})

/** 概览面板要能在切换前拦住「有未保存的座位改动」。 */
const overviewRef = ref<InstanceType<typeof OverviewPanel> | null>(null)

async function confirmLeaveSeatmap(): Promise<boolean> {
  const fn = overviewRef.value?.confirmDiscard
  if (typeof fn !== 'function') return true
  return await fn()
}

async function selectClass(id: number): Promise<void> {
  if (id === currentId.value) return
  if (!(await confirmLeaveSeatmap())) return
  currentId.value = id
  mode.value = 'overview'
  await Promise.all([loadRoster(), loadOverview(id), loadAssignments()])
  void overviewRef.value?.reload()
}

async function setMode(next: Mode): Promise<void> {
  if (next === mode.value) return
  if (mode.value === 'overview' && !(await confirmLeaveSeatmap())) return
  mode.value = next
  if (next === 'roster' && !roster.value.length) await loadRoster()
  // ★ 学情模式要「班级薄弱知识点」清单，那是知识点级数据，按需拉矩阵
  if (next === 'study' && currentId.value != null) {
    await loadHeatmap(currentId.value)
  }
}

// ══════════════════════════════════════════════════════════════
//  班级：新建 / 编辑 / 删除
// ══════════════════════════════════════════════════════════════

const formVisible = ref(false)
const formMode = ref<'create' | 'edit'>('create')
const formSaving = ref(false)
const formError = ref('')
const editId = ref<number | null>(null)
const form = reactive<O.ClassroomInput>({
  name: '', grade: '', academic_year: '', grade_band: 'SECONDARY_VOCATIONAL',
  major_id: null, head_teacher_id: null,
  owner_id: null,
})

/**
 * 可被指派为归属人的教师。
 *
 * ★ 只有学校账户会加载这份数据 —— 教师改不了归属（后端 403），
 *   给他一个下拉框只会让他白点一次。
 */
const teachers = ref<A.AccountUser[]>([])

async function loadTeachers(): Promise<void> {
  if (!auth.can('org.classroom.assign')) return
  try {
    const r = await A.listAccounts({ role: 'TEACHER', isActive: true, pageSize: 200 })
    teachers.value = r.items
  } catch {
    teachers.value = []
  }
}

const GRADE_BANDS = [
  { value: 'SECONDARY_VOCATIONAL', label: '中职' },
  { value: 'SECONDARY', label: '普通高中' },
  { value: 'HIGHER_VOCATIONAL', label: '高职' },
]

function openCreate() {
  formMode.value = 'create'
  editId.value = null
  formError.value = ''
  const y = new Date().getFullYear()
  Object.assign(form, {
    name: '', grade: `${y}级`, academic_year: `${y}-${y + 1}`,
    grade_band: 'SECONDARY_VOCATIONAL', major_id: null,
    head_teacher_id: null, owner_id: null,
  })
  formVisible.value = true
}

function openEdit(c: O.Classroom) {
  formMode.value = 'edit'
  editId.value = c.id
  formError.value = ''
  Object.assign(form, {
    name: c.name, grade: c.grade, academic_year: c.academic_year,
    grade_band: c.grade_band, major_id: c.major_id,
    head_teacher_id: c.head_teacher_id,
    owner_id: c.owner_id ?? null,
  })
  formVisible.value = true
}

async function save() {
  if (!form.name.trim() || !form.grade.trim()
      || !form.academic_year.trim()) {
    formError.value = '班级名称、年级、学年都不能为空'
    return
  }
  formSaving.value = true
  formError.value = ''
  try {
    const payload: O.ClassroomInput & { status?: string } = { ...form }
    // ★ 只有学校账户能变更归属。教师若把回填的 `owner_id` 原样
    //   发回去，后端会因为「请求里出现了 owner_id」直接 403 ——
    //   哪怕值没变。所以这里必须删掉，不能靠值相等来规避。
    if (!auth.can('org.classroom.assign')) {
      delete (payload as { owner_id?: number | null }).owner_id
    }
    if (formMode.value === 'create') {
      await O.createClassroom(payload)
      ElMessage.success('班级已创建')
    } else if (editId.value != null) {
      await O.updateClassroom(editId.value, payload)
      ElMessage.success('已保存')
    }
    formVisible.value = false
    await load()
  } catch (e) {
    // ★ 把后端的说明原样展示（如「2026-2027 学年已存在班级「X」」），
    //   不要吞掉换成「保存失败」—— 那句话正是老师照做所需的全部信息
    formError.value = e instanceof Error ? e.message : '保存失败'
  } finally {
    formSaving.value = false
  }
}

async function remove(c: O.Classroom) {
  try {
    await ElMessageBox.confirm(
      `确定删除班级「${c.name}」？\n\n` +
      '删除是**软删除**（保留历史成绩可追溯）。\n' +
      '若班内还有在册学生，需要先把学生转出。',
      '删除班级',
      { type: 'warning', confirmButtonText: '删除',
        cancelButtonText: '取消', dangerouslyUseHTMLString: false },
    )
  } catch {
    return
  }
  try {
    await O.deleteClassroom(c.id, '界面删除')
    ElMessage.success('已删除')
    if (currentId.value === c.id) currentId.value = null
    await load()
  } catch (e) {
    // ★ 409 的 message 是「该班级还有 N 名在册学生，不能删除」
    //   这类**可照做的说明**，用 alert 展示全文而不是一行 toast
    ElMessageBox.alert(
      e instanceof Error ? e.message : '删除失败', '不能删除',
      { type: 'warning' },
    ).catch(() => {})
  }
}

// ══════════════════════════════════════════════════════════════
//  名册
// ══════════════════════════════════════════════════════════════

const roster = ref<O.RosterRow[]>([])
const rosterLoading = ref(false)
const rosterError = ref('')
const rosterBrief = ref<O.RosterBrief | null>(null)
/** ★ 默认只看「在册」；转出的学生默认不显示（但可以切过来看） */
const rosterStatus = ref<'ACTIVE' | 'LEFT' | ''>('ACTIVE')

const rosterClassroom = computed(() => current.value)

const activeCount = computed(
  () => roster.value.filter((r) => r.status !== 'LEFT').length)
const boundCount = computed(
  () => roster.value.filter((r) => r.is_bound).length)
const leftCount = computed(
  () => roster.value.filter((r) => r.status === 'LEFT').length)
const unboundCount = computed(() => activeCount.value - boundCount.value)

async function loadRoster() {
  const c = rosterClassroom.value
  if (!c) return
  rosterLoading.value = true
  rosterError.value = ''
  try {
    roster.value = await O.listRoster(c.id, {})
    // 详情里带名册摘要（推断位数）——独立取一次，失败不影响名册展示
    const detail = await O.getClassroom(c.id).catch(() => null)
    rosterBrief.value = detail?.roster_brief ?? null
  } catch (e) {
    rosterError.value = e instanceof Error ? e.message : '名册加载失败'
  } finally {
    rosterLoading.value = false
  }
}

const shownRoster = computed(() => {
  if (!rosterStatus.value) return roster.value
  return roster.value.filter(
    (r) => (r.status ?? 'ACTIVE') === rosterStatus.value)
})

// ── 单个学生：加 / 改 ──

const stuVisible = ref(false)
const stuMode = ref<'create' | 'edit'>('create')
const stuSaving = ref(false)
const stuError = ref('')
const stuEditId = ref<number | null>(null)
const stuForm = reactive({ student_no: '', name: '', seat_no: '' })

function openStuCreate() {
  stuMode.value = 'create'
  stuEditId.value = null
  stuError.value = ''
  Object.assign(stuForm, { student_no: '', name: '', seat_no: '' })
  stuVisible.value = true
}

function openStuEdit(r: O.RosterRow) {
  stuMode.value = 'edit'
  stuEditId.value = r.id
  stuError.value = ''
  Object.assign(stuForm, {
    student_no: r.student_no, name: r.name, seat_no: r.seat_no ?? '',
  })
  stuVisible.value = true
}

async function saveStu() {
  const c = rosterClassroom.value
  if (!c) return
  if (!stuForm.name.trim()) {
    stuError.value = '姓名不能为空'
    return
  }
  if (stuMode.value === 'create' && !stuForm.student_no.trim()) {
    stuError.value = '学号不能为空'
    return
  }
  stuSaving.value = true
  stuError.value = ''
  try {
    if (stuMode.value === 'create') {
      await O.addRosterStudent(c.id, {
        student_no: stuForm.student_no.trim(),
        name: stuForm.name.trim(),
        seat_no: stuForm.seat_no.trim(),
      })
      ElMessage.success('已加入名册')
    } else if (stuEditId.value != null) {
      // ★ 刻意**不传** student_no —— 后端也不接收（改学号等于换人）
      await O.updateRosterStudent(c.id, stuEditId.value, {
        name: stuForm.name.trim(),
        seat_no: stuForm.seat_no.trim(),
      })
      ElMessage.success('已保存')
    }
    stuVisible.value = false
    await loadRoster()
    await load()
    void overviewRef.value?.reload()
  } catch (e) {
    stuError.value = e instanceof Error ? e.message : '保存失败'
  } finally {
    stuSaving.value = false
  }
}

async function removeStu(r: O.RosterRow) {
  const c = rosterClassroom.value
  if (!c) return
  try {
    await ElMessageBox.confirm(
      `把「${r.name}（${r.student_no}）」转出该班？\n\n` +
      '★ 是**转出**不是删除：保留其历史成绩与答题记录，' +
      '状态置为「已转出」。若将来转回，会复用同一行。',
      '转出学生',
      { type: 'warning', confirmButtonText: '转出',
        cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await O.removeRosterStudent(c.id, r.id, '界面转出')
    ElMessage.success('已转出')
    await loadRoster()
    await load()
    void overviewRef.value?.reload()
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '转出失败')
  }
}

// ══════════════════════════════════════════════════════════════
//  导入（粘贴文本 / CSV）
// ══════════════════════════════════════════════════════════════

const impVisible = ref(false)
const impText = ref('')
const impReplace = ref(false)
const impBusy = ref(false)
const impError = ref('')
const impPreview = ref<Array<{ student_no: string; name: string
                               seat_no?: string }>>([])
const impValidation = ref<O.RosterValidation | null>(null)

/**
 * 解析粘贴的文本。
 *
 * ★ 容错优先：老师手上的名册来自各种表格，分隔符可能是
 *   制表符 / 逗号 / 全角逗号 / 多个空格，还可能带表头。
 */
function parseRows(text: string) {
  const out: Array<{ student_no: string; name: string; seat_no?: string }> = []
  const lines = text.split(/\r?\n/).map((l) => l.trim()).filter(Boolean)
  lines.forEach((line, idx) => {
    const parts = line.split(/[\t,，;；]+|\s{2,}/).map((s) => s.trim())
      .filter(Boolean)
    if (parts.length < 2) return
    // 表头：首格不是「像学号」的内容就跳过（只在第一行判断）
    if (idx === 0 && !/\d/.test(parts[0])) return
    const [no, name, seat] = parts
    out.push({ student_no: no, name, seat_no: seat })
  })
  return out
}

function openImport() {
  impText.value = ''
  impReplace.value = false
  impPreview.value = []
  impValidation.value = null
  impError.value = ''
  impVisible.value = true
}

async function doPreview() {
  const c = rosterClassroom.value
  if (!c) return
  impError.value = ''
  impValidation.value = null
  const rows = parseRows(impText.value)
  impPreview.value = rows
  if (!rows.length) {
    impError.value = '没有解析出任何学生。每行至少要有「学号」和「姓名」，用 Tab、逗号或空格分隔。'
    return
  }
  impBusy.value = true
  try {
    impValidation.value = await O.validateRoster(c.id, rows)
  } catch (e) {
    // ★ 后端预检失败时会把 `blocking` 放在错误 detail 里（`BusinessBranch.data`）
    if (e instanceof BusinessBranch) {
      const d = e.data as { blocking?: O.RosterIssue[] } | undefined
      impValidation.value = {
        can_import: false,
        blocking: d?.blocking ?? [],
        warnings: [],
        summary: e.message,
      }
    } else {
      impError.value = e instanceof Error ? e.message : '预检失败'
    }
  } finally {
    impBusy.value = false
  }
}

async function doImport() {
  const c = rosterClassroom.value
  if (!c || !impPreview.value.length) return
  impBusy.value = true
  impError.value = ''
  try {
    const r = await O.importRoster(c.id, impPreview.value, impReplace.value)
    ElMessage.success(
      `导入完成：新增 ${r.created}、更新 ${r.updated}`
      + (r.left ? `、转出 ${r.left}` : ''),
    )
    impVisible.value = false
    await loadRoster()
    await load()
    void overviewRef.value?.reload()
  } catch (e) {
    impError.value = e instanceof Error ? e.message : '导入失败'
  } finally {
    impBusy.value = false
  }
}

// ── 下载导入模板（前端生成，不依赖后端） ──

function downloadTemplate() {
  const csv = '\uFEFF学号,姓名,座位号\n'
    + '2026001,张三,01\n2026002,李四,02\n'
  const blob = new Blob([csv], { type: 'text/csv;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = '名册导入模板.csv'
  a.click()
  // ★ 必须回收：不释放会让 blob 常驻内存（大文件时明显）
  URL.revokeObjectURL(url)
}

// ══════════════════════════════════════════════════════════════
//  学情（掌握度 → 色条 / 薄弱点）
// ══════════════════════════════════════════════════════════════

const studyLoading = ref(false)
const heatmapLoading = ref(false)
/** 首屏概览（每人一行 + 每任务一行），一次请求取齐 */
const overview = ref<AN.ClassroomOverview | null>(null)
/** 知识点矩阵已拉过 → 同一个班不重复拉（切班时重置） */
const heatmapLoaded = ref(false)
/**
 * 账号 id → 掌握度；`null` = 数据不足。
 *
 * ★ 2026-12-02 起这是**任务级**均值（来自 `overview.students.avg_mastery`），
 *   不是知识点均值。原因：知识点级要求单点 confidence ≥ 0.5，而 required
 *   默认 5 —— 一次考试后每个点只考 1 次（0.2），实测 33 人里只有 2 人过阈，
 *   座位画布会一片灰；任务级把同一任务的证据合起来，24/33 有值。
 */
const masteryByStudent = ref(new Map<number, number | null>())
/**
 * 账号 id → 原始格子（按知识点，未聚合）。
 *
 * ★ 保留明细是为了「这个学生哪里弱」—— 只留均值的话，
 *   学生档案里只能说「掌握度 58%」，说不出哪一块弱。
 */
const cellsByStudent = ref(new Map<number, MasteryCell[]>())
/**
 * 当前按哪个任务看座位（`null` = 全部任务，按人均）。
 *
 * ★ 切到某个任务后，没测过该任务的学生显示为「数据不足」（灰），
 *   不是 0 分 —— 这是「未测评」和「掌握很差」必须分开的同一件事。
 */
const activeTaskId = ref<number | null>(null)
/** 抽屉里的任务级掌握度（懒加载，每次换人重拉） */
const profileTasks = ref<AN.StudentTaskMastery[]>([])

/**
 * 薄弱**任务**数（任务级口径，首屏就有）。
 *
 * ★ 原来这里是 `weakNodes.length`（知识点级），而知识点矩阵已改为按需加载：
 *   概览页首屏 `weakNodes` 恒为空 → 计数格永远显示「0 薄弱点」，
 *   老师会以为这个班没有薄弱环节。这是静默错误，不是显示细节。
 *   改成任务级后，首屏、座位、进度条、计数格是同一份数据。
 */
const weakTaskCount = computed(
  () => (overview.value?.tasks ?? [])
    .filter((t) => t.avg_mastery != null && t.avg_mastery < 0.5).length)

/** 座位实际使用的着色值：全部任务用均值，选了任务用该任务的 cell。 */
const seatMastery = computed(() => {
  const o = overview.value
  if (!o || activeTaskId.value === null) return masteryByStudent.value
  const m = new Map<number, number | null>()
  for (const st of o.students) m.set(st.student_id, null)
  for (const c of o.cells) {
    if (c.task_id === activeTaskId.value) m.set(c.student_id, c.mastery)
  }
  return m
})
/** node_id → 知识点名（cells 里只有 id） */
const nodeName = ref(new Map<number, string>())
const minConfidence = ref(0.5)
const weakNodes = ref<WeakNode[]>([])
const runningCount = ref(0)

async function loadOverview(classroomId: number): Promise<void> {
  studyLoading.value = true
  heatmapLoaded.value = false
  // ★ 切班必须清掉任务筛选：任务 id 在另一个班里可能对应完全不同的任务
  activeTaskId.value = null
  cellsByStudent.value = new Map()
  weakNodes.value = []
  try {
    const o = await AN.getClassroomOverview(classroomId)
    overview.value = o
    minConfidence.value = o.min_confidence ?? 0.5
    const m = new Map<number, number | null>()
    for (const st of o.students) m.set(st.student_id, st.avg_mastery)
    masteryByStudent.value = m
  } catch {
    // ★ 学情失败不该让整页报错：座位表与名册不依赖它。
    overview.value = null
    masteryByStudent.value = new Map()
  } finally {
    studyLoading.value = false
  }
}

/**
 * 知识点矩阵 —— **按需**拉，不进首屏。
 *
 * ★ 实测（45 人班 / 931 个 cell）单次 88 KB / 150–240 ms，而首屏座位
 *   只需要「每人一个数字」（4 KB）。触发点只有两个：切到「学情」、
 *   打开学生档案（抽屉要说「哪一块弱」，那必须有知识点级明细）。
 */
async function loadHeatmap(classroomId: number): Promise<void> {
  if (heatmapLoaded.value) return
  heatmapLoading.value = true
  try {
    const h = await AN.getHeatmap({ classroomId })
    nodeName.value = new Map(h.nodes.map((n) => [n.id, n.name]))
    const perStudent = new Map<number, MasteryCell[]>()
    for (const c of h.cells) {
      // ★ 明细一律留下（不管置信度）：档案里要说「考了几题、考成什么样」，
      //   过滤放在**展示口径**上，而不是数据层 —— 否则「未达置信度」
      //   与「没有作答记录」在界面上会变成同一件事。
      const list = perStudent.get(c.student_id) ?? []
      list.push({
        node_id: c.node_id, mastery: c.mastery,
        confidence: c.confidence, answered_count: c.answered_count,
      })
      perStudent.set(c.student_id, list)
    }
    cellsByStudent.value = perStudent
    weakNodes.value = h.node_summary
      .filter((n) => n.avg_mastery != null && n.avg_mastery < 0.6)
      .map((n) => ({
        name: n.name, code: n.code,
        avg: n.avg_mastery as number, samples: n.sample_students,
      }))
    heatmapLoaded.value = true
  } catch {
    cellsByStudent.value = new Map()
    nodeName.value = new Map()
    weakNodes.value = []
  } finally {
    heatmapLoading.value = false
  }
}

/**
 * 名册行 → 该生自己的薄弱知识点（升序，取到 6 条）。
 *
 * ★ 判据与「班级薄弱知识点」一致（< 60% 且置信度达标），
 *   否则同一个知识点在班级层是薄弱、在学生层不薄弱，老师没法解释。
 */
const weakByRoster = computed(() => {
  const out = new Map<number, Array<{ name: string; avg: number; samples: number }>>()
  for (const r of roster.value) {
    if (r.student_id == null) continue
    const cells = cellsByStudent.value.get(r.student_id) ?? []
    const list = cells
      .filter((c) => c.confidence >= minConfidence.value && c.mastery < 0.6)
      .map((c) => ({
        name: nodeName.value.get(c.node_id) ?? `知识点 #${c.node_id}`,
        avg: c.mastery,
        samples: c.answered_count,
      }))
      .sort((a, b) => a.avg - b.avg)
      .slice(0, 6)
    if (list.length) out.set(r.id, list)
  }
  return out
})

/** 本班进行中的作业（收交登记要选一份） */
const assignments = ref<AS.AssignmentBrief[]>([])

async function loadAssignments(): Promise<void> {
  const c = current.value
  if (!c) return
  try {
    // ★ 同时要列表和总数：列表给收交选择器，总数给计数格。
    //   原来只取 pageSize=1 的 total，选择器就得再发一次请求。
    const r = await AS.listAssignments({
      classroomId: c.id, status: 'PUBLISHED', pageSize: 50,
    })
    assignments.value = r.items ?? []
    runningCount.value = r.total ?? 0
  } catch {
    assignments.value = []
    runningCount.value = 0
  }
}

// ══════════════════════════════════════════════════════════════
//  班级看板（P2 的班级视角）：每份作业卡在哪一步
// ══════════════════════════════════════════════════════════════

const boardVisible = ref(false)
const boardLoading = ref(false)
const board = ref<AS.ProgressBoard | null>(null)

async function openBoard(): Promise<void> {
  const cid = currentId.value
  if (cid == null) return
  boardVisible.value = true
  boardLoading.value = true
  try {
    board.value = await AS.getProgressBoard(cid)
  } catch {
    board.value = null
  } finally {
    boardLoading.value = false
  }
}

/** 看板里点「去处理」：能直接进批改的就进，其余回详情页看时间线。 */
function boardGo(item: AS.ProgressBoardItem): void {
  const name = item.next === 'grade'
    ? 'GradingWorkbench'
    : item.next === 'analyze' ? 'AssignmentAnalytics'
    : 'AssignmentDetail'
  void router.push({ name, params: { id: item.assignment_id } })
}

// ══════════════════════════════════════════════════════════════
//  收交登记（P1）：把「本子收到没有」标在座位表上
// ══════════════════════════════════════════════════════════════

const collectOpen = ref(false)
const collectId = ref<number | null>(null)
const collectData = ref<AS.HandInPayload | null>(null)
const collectBusy = ref(false)
const handInTarget = ref<AS.HandInState>('HANDED')
/**
 * 框选到的学生（roster_id）。
 *
 * ★ 存 roster_id 而不是 student_id：座位表里空位、未绑账号的人也占座，
 *   由座位面板按 occupant 过滤后只回传真人；这一层再换成 student_id 调接口。
 */
const pickedIds = ref<number[]>([])

/**
 * 框选中「在本次作业名单里」的人数。
 *
 * ★ 座位表是全班的（45 人），而一次作业可能只布置给 8 个人。
 *   不给这个数，老师框完一整排点「标为已交」，结果只更新了 2 条 ——
 *   剩下 6 条静默丢弃，正是最典型的「看起来成了」。
 */
const pickedInList = computed(() => {
  let n = 0
  for (const id of pickedIds.value) {
    const row = roster.value.find((r) => r.id === id)
    if (!row || row.student_id == null) continue
    if (handInMap.value.get(row.student_id) !== 'NOT_IN_LIST') n += 1
  }
  return n
})
const pickedOutOfList = computed(() => pickedIds.value.length - pickedInList.value)

/** `student_id → 收交状态`（座位表按它上色） */
const handInMap = computed(() => {
  const m = new Map<number, AS.SeatHandInState>()
  const raw = collectData.value?.map ?? {}
  for (const [k, v] of Object.entries(raw)) m.set(Number(k), v)
  // ★ 不在本次作业名单里的学生必须**显式标出来**，不能让他取不到值：
  //   取不到就会回落显示掌握度百分比，同一屏混两套语义，
  //   老师会把「57%」读成「交了 57%」。
  for (const r of roster.value) {
    if (r.student_id == null) continue
    if (!(String(r.student_id) in raw)) m.set(r.student_id, 'NOT_IN_LIST')
  }
  return m
})

async function reloadCollect(): Promise<void> {
  const aid = collectId.value
  if (aid == null) {
    collectData.value = null
    return
  }
  try {
    collectData.value = await AS.getHandIn(aid)
  } catch {
    collectData.value = null
  }
}

/**
 * 点座位把学生标成工具栏当前选中的状态。
 *
 * ★ 不再循环切换。循环要求老师记住「下一次会变成什么」，与「我现在要
 *   标成未交」相比多一步判断。目标状态可见后再点座位，动作与结果一一对应。
 * ★ 仍需保留三态：标错了可以再点回未登记。
 */
async function toggleHandIn(rosterId: number): Promise<void> {
  const row = roster.value.find((r) => r.id === rosterId)
  const aid = collectId.value
  if (aid == null || collectBusy.value) return
  if (row?.student_id == null) {
    ElMessage.warning('这名学生没有绑定账号，无法登记收交')
    return
  }
  const next = handInTarget.value
  collectBusy.value = true
  try {
    const r = await AS.setHandIn(aid, [row.student_id], next)
    collectData.value = await AS.getHandIn(aid)
    if (r.skipped) ElMessage.info('这名学生已有「已交」记录（线上提交或已扫描），不能改判为未交')
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '登记失败')
  } finally {
    collectBusy.value = false
  }
}

/**
 * 对框选到的学生批量标记。
 *
 * ★★ 与单击共用同一个 `handInTarget`：老师在工具栏选「标为未交」，
 *   然后在座位表上划一排 —— 划完**不立刻生效**，要点一下按钮。
 *   原因：框选可能划过 20 个人，误划一次就改 20 条记录，
 *   而单点改错了还能再点回来。
 */
async function applyPicked(status: AS.HandInState): Promise<void> {
  const aid = collectId.value
  if (aid == null || !pickedIds.value.length || collectBusy.value) return
  const rows = roster.value.filter((r) => pickedIds.value.includes(r.id))
  const students = rows.map((r) => r.student_id).filter((x): x is number => x != null)
  const noAccount = rows.length - students.length
  if (!students.length) {
    ElMessage.warning('选中的人都没有绑定账号，无法登记')
    return
  }
  collectBusy.value = true
  try {
    const r = await AS.setHandIn(aid, students, status)
    collectData.value = await AS.getHandIn(aid)
    const label = status === 'HANDED' ? '已交' : status === 'MISSING' ? '未交' : '未登记'
    const extra: string[] = []
    if (r.skipped) extra.push(`${r.skipped} 人已有系统记录，未改判`)
    if (noAccount) extra.push(`${noAccount} 人未绑账号`)
    if (extra.length) {
      ElMessage.warning(`已标为${label} ${r.updated} 人；${extra.join('；')}`)
    } else {
      ElMessage.success(`已标为${label} ${r.updated} 人`)
    }
    clearPicked()
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '登记失败')
  } finally {
    collectBusy.value = false
  }
}

function clearPicked(): void {
  pickedIds.value = []
  overviewRef.value?.clearPicks()
}

/** 复制未交名单（学号 + 姓名，制表符分隔，粘进 Excel/微信都整齐） */
async function copyMissing(): Promise<void> {
  const list = collectData.value?.missing ?? []
  if (!list.length) {
    ElMessage.info('没有明确标记为未交的学生')
    return
  }
  const text = list.map((m) => `${m.student_no}\t${m.student_name}`).join('\n')
  try {
    await navigator.clipboard.writeText(text)
    ElMessage.success(`已复制 ${list.length} 人未交名单`)
  } catch {
    ElMessage.error('浏览器不允许写剪贴板，请手动选择复制')
  }
}

watch(collectOpen, async (open) => {
  if (!open) return
  if (collectId.value == null && assignments.value.length) {
    collectId.value = assignments.value[0].id
  }
  await reloadCollect()
})

watch(collectId, async (id) => {
  if (collectOpen.value && id != null) await reloadCollect()
})

const studyRows = computed<StudyRow[]>(() =>
  roster.value
    .filter((r) => (r.status ?? 'ACTIVE') !== 'LEFT')
    .map((r) => ({
      roster_id: r.id,
      name: r.display_name || r.name,
      mastery: r.student_id != null
        ? (masteryByStudent.value.get(r.student_id) ?? null) : null,
    })))

/** 座位表给的「未排座」——概览面板回调上来，避免同一次数据取两遍。 */
const seatUnplaced = ref(0)
function onSeatSummary(s: { unplaced: number } | null): void {
  seatUnplaced.value = s?.unplaced ?? 0
}

/**
 * 能不能改这个班 —— **只认后端给的 `can_manage`**。
 *
 * ★★ 旧判据是 `!!current.value`（只要选中了班就是 true），这对所有人说假话：
 *    ① 系统管理员（L3）看得到全平台班级，但**平台不碰教学数据**，改一律 403；
 *    ② 非归属教师能看同校的其他班，改也 403。
 *    两处都表现为「按钮能点，点下去报错」，而界面从头到尾没说自己只读。
 *
 * ★ 为什么不在这里按「角色 + owner 比对」自己算一遍：那等于把后端的
 *   `can_manage_classroom()` 复制一份。两份判据一定会漂移，且**漂移时不报错**。
 *   老接口没有该字段时按 `false`（往只读侧失败）。
 */
const canManage = computed(() => current.value?.can_manage === true)

// ══════════════════════════════════════════════════════════════
//  学生档案（座位表与名册共用一个抽屉）
// ══════════════════════════════════════════════════════════════

const profileId = ref<number | null>(null)
const profileVisible = ref(false)

const profileRow = computed(
  () => roster.value.find((r) => r.id === profileId.value) ?? null)

const profileMastery = computed(() => {
  const r = profileRow.value
  if (!r || r.student_id == null) return null
  return masteryByStudent.value.get(r.student_id) ?? null
})

const profileTone = computed(() => masteryTone(profileMastery.value, 1, 0))

const profileWeak = computed(() => profileId.value == null
  ? []
  : (weakByRoster.value.get(profileId.value) ?? []))

function openProfile(rosterId: number): void {
  profileId.value = rosterId
  profileVisible.value = true
  profileTasks.value = []
  // ★ 抽屉要说「这个学生哪一块弱」，必须有知识点级明细 —— 按需拉，
  //   但不要 await：抽屉先出来，明细到了再补，比让老师等 200ms 好。
  if (currentId.value != null) void loadHeatmap(currentId.value)

  const row = roster.value.find((r) => r.id === rosterId)
  const cid = currentId.value
  if (cid == null || row?.student_id == null) return
  // ★ 用 rosterId 校验回来的是不是同一个学生：连点两个人时，
  //   慢的那个请求后到会把上一个人的任务表盖到当前抽屉上。
  void AN.getStudentTaskMastery(cid, row.student_id)
    .then((d) => {
      if (profileId.value === rosterId) profileTasks.value = d.tasks
    })
    .catch(() => {
      if (profileId.value === rosterId) profileTasks.value = []
    })
}

/** 档案里点「编辑名册信息」→ 关抽屉、开编辑弹窗（两个弹层不能叠着）。 */
function editFromProfile(row: O.RosterRow): void {
  profileVisible.value = false
  openStuEdit(row)
}

/** 座位表保存/排布变更后：名册里的「座位」列与计数格都要刷新。 */
async function onSeatChanged(): Promise<void> {
  await Promise.all([loadRoster(), load(), loadAssignments()])
}
</script>

<template>
  <div class="cls">
    <ClassSidebar
      :classrooms="classrooms"
      :current-id="currentId"
      :loading="loading"
      @select="selectClass"
      @create="openCreate"
      @edit="openEdit"
      @remove="remove"
    />

    <div class="cls__main" :class="{ 'cls__main--drawer': profileVisible }">
      <el-alert
        v-if="error" type="error" :title="error" show-icon :closable="false"
      />

      <div v-if="!current" class="zf-card">
        <EmptyState tone="guide" text="还没有班级">
          <template #action>
            <el-button v-if="canManage" type="primary" @click="openCreate">
              新建班级
            </el-button>
          </template>
        </EmptyState>
      </div>

      <template v-else>
        <!-- ══════ 页头 ══════ -->
        <PageHeader>
          <template #title>{{ current.name }}</template>
          <!-- ★ 这里不再写「在册 N 人」：正下方 20px 的计数格第一格就是它，
               同一个数在同一屏出现三次（页头 / 计数格 / 名册统计条）时，
               老师会以为它们是三个不同的指标。 -->
          <template #desc>
            {{ current.grade }} · {{ current.academic_year }}
            <span v-if="current.major_name || majorName.get(current.major_id ?? -1)">
              · {{ current.major_name || majorName.get(current.major_id ?? -1) }}
            </span>
          </template>
          <template #actions>
            <el-button v-if="canManage" size="small" @click="openEdit(current)">
              编辑班级
            </el-button>
            <!-- ★ 只在空班时出现。班里有人之后，导入入口在「名册」工具栏 ——
                 两处常驻会让老师以为是两个功能，其实是同一个弹窗。 -->
            <el-button
              v-if="canManage && !activeCount" size="small" type="primary"
              @click="openImport"
            >
              导入名册
            </el-button>
          </template>
        </PageHeader>

        <!-- ══════ 六个计数格（可下钻）══════ -->
        <div class="zf-counts cls__counts">
          <button type="button" class="zf-count cls__count" @click="setMode('roster')">
            <div class="zf-count__n">{{ activeCount }}</div>
            <div class="zf-count__l">在册</div>
          </button>
          <div class="zf-count">
            <div class="zf-count__n" :class="{ 'zf-count__n--zero': !unboundCount }">
              {{ unboundCount }}
            </div>
            <div class="zf-count__l">未绑账号</div>
          </div>
          <button type="button" class="zf-count cls__count" @click="setMode('overview')">
            <div class="zf-count__n" :class="{ 'zf-count__n--zero': !seatUnplaced }">
              {{ seatUnplaced }}
            </div>
            <div class="zf-count__l">未排座</div>
          </button>
          <button type="button" class="zf-count cls__count" @click="setMode('study')">
            <div class="zf-count__n" :class="{ 'zf-count__n--zero': !weakTaskCount }">
              {{ weakTaskCount }}
            </div>
            <div class="zf-count__l">薄弱任务</div>
          </button>
          <!-- ★ 这个数字原来**没有去处**：显示「8 进行中作业」，
               点了没反应。改成看板入口 —— 老师看到 8 之后下一句必然是
               「哪 8 份、哪份该我处理」。 -->
          <button type="button" class="zf-count cls__count" @click="openBoard">
            <div class="zf-count__n" :class="{ 'zf-count__n--zero': !runningCount }">
              {{ runningCount }}
            </div>
            <div class="zf-count__l">进行中作业</div>
          </button>
          <button
            type="button" class="zf-count cls__count"
            @click="rosterStatus = 'LEFT'; setMode('roster')"
          >
            <div class="zf-count__n" :class="{ 'zf-count__n--zero': !leftCount }">
              {{ leftCount }}
            </div>
            <div class="zf-count__l">已转出</div>
          </button>
        </div>

        <!-- ══════ 概览 ══════ -->
        <div v-show="mode === 'overview'">
          <!-- ══════ 收交登记（P1）：把「本子收到没有」标在座位表上 ══════
               ★ 不新建页面：这一层要的正是空间位置（谁坐哪、谁没交），
                 离开座位表就没意义。 -->
          <div class="cls__collect" :class="{ 'cls__collect--open': collectOpen }">
            <el-button
              size="small"
              :type="collectOpen ? 'primary' : 'default'"
              @click="collectOpen = !collectOpen"
            >
              {{ collectOpen ? '退出收交' : '登记收交' }}
            </el-button>

            <template v-if="collectOpen">
              <el-select
                v-model="collectId" size="small" placeholder="选择作业"
                style="width: 220px"
              >
                <el-option
                  v-for="a in assignments" :key="a.id"
                  :label="a.title" :value="a.id"
                />
              </el-select>

              <template v-if="collectData">
                <span class="cls__collect-stat">
                  已交 <b>{{ collectData.stats.handed }}</b>
                  · 未交
                  <b :class="{ 'cls__collect-warn': collectData.stats.missing }">
                    {{ collectData.stats.missing }}
                  </b>
                  · 未登记 {{ collectData.stats.unknown }}
                </span>
                <!-- ★ 两种手势、两个界面：
                     没框选时是「目标状态 + 逐个点」，框选后是「对这批人执行」。
                     同时显示两套会让老师不知道该点哪一边。 -->
                <template v-if="!pickedIds.length">
                  <el-radio-group v-model="handInTarget" size="small">
                    <el-radio-button value="HANDED">标为已交</el-radio-button>
                    <el-radio-button value="MISSING">标为未交</el-radio-button>
                    <el-radio-button value="UNKNOWN">清除登记</el-radio-button>
                  </el-radio-group>
                </template>
                <template v-else>
                  <span class="cls__picked">
                    已选 <b>{{ pickedIds.length }}</b> 人
                  </span>
                  <span v-if="pickedOutOfList" class="cls__picked-out">
                    {{ pickedOutOfList }} 人不在本次名单
                  </span>
                  <el-button
                    size="small" type="primary" :loading="collectBusy"
                    @click="applyPicked('HANDED')"
                  >
                    标为已交
                  </el-button>
                  <el-button
                    size="small" :loading="collectBusy"
                    @click="applyPicked('MISSING')"
                  >
                    标为未交
                  </el-button>
                  <el-button
                    size="small" :loading="collectBusy"
                    @click="applyPicked('UNKNOWN')"
                  >
                    清除登记
                  </el-button>
                  <el-button size="small" text @click="clearPicked">取消选择</el-button>
                </template>
                <el-button
                  size="small" :disabled="!collectData.stats.missing"
                  @click="copyMissing"
                >
                  复制未交名单
                </el-button>
              </template>
              <span v-else class="zf-dim">这个班还没有进行中的作业</span>
            </template>
          </div>

          <TaskProgressBar
            v-if="overview && overview.tasks.length"
            class="cls__progress"
            :tasks="overview.tasks"
            :active-task-id="activeTaskId"
            :loading="studyLoading"
            @select="activeTaskId = $event"
          />
          <OverviewPanel
            ref="overviewRef"
            :classroom-id="current.id"
            :classroom-name="current.name"
            :can-manage="canManage"
            :mastery="seatMastery"
            :weak-by-roster="weakByRoster"
            :dense="profileVisible"
            :collect-mode="collectOpen"
            :hand-in="handInMap"
            @toggle-hand-in="toggleHandIn"
            @pick-change="pickedIds = $event"
            @changed="onSeatChanged"
            @open-roster="setMode('roster')"
            @open-profile="openProfile"
            @summary="onSeatSummary"
          />
        </div>

        <!-- ══════ 名册 ══════ -->
        <div v-show="mode === 'roster'" class="cls__panel">
          <el-alert
            v-if="rosterError" type="error" :title="rosterError" show-icon
            :closable="false"
          />

          <!-- ★ 这里原有三格统计（在册 / 已绑系统账号 / 推断学号位数），
               已删除：前两个与上方计数格是同一份数据，只是一处说「在册」、
               另一处说「已绑」，老师得自己做减法；第三格的唯一用途
               （答题卡学号位数）并进下面那条告警，位数统一时根本不需要它。 -->

          <!-- 位数不统一告警：这会让 OMR 整片读错 -->
          <el-alert
            v-if="rosterBrief
                  && Object.keys(rosterBrief.digit_distribution || {}).length > 1"
            type="warning" show-icon :closable="false"
          >
            <template #title>
              <b>学号位数不统一</b> —— 答题卡的学号区按「出现最多的位数」排版，
              位数不一致的学生会整片读错。
            </template>
            <div class="zf-dim">
              {{
                Object.entries(rosterBrief.digit_distribution)
                  .map(([k, v]) => `${k} 位 ${v} 人`).join('、')
              }}
              · 答题卡学号区按
              {{ rosterBrief.inferred_digits ?? '—' }} 位排版
            </div>
          </el-alert>

          <div class="cls__toolbar">
            <el-radio-group v-model="rosterStatus" size="small">
              <el-radio-button label="ACTIVE">在册</el-radio-button>
              <el-radio-button label="LEFT">已转出</el-radio-button>
              <el-radio-button label="">全部</el-radio-button>
            </el-radio-group>
            <div class="cls__toolbar-acts">
              <el-button size="small" @click="downloadTemplate">
                下载导入模板
              </el-button>
              <el-button v-if="canManage" size="small" @click="openImport">
                批量导入
              </el-button>
              <el-button
                v-if="canManage" size="small" type="primary"
                @click="openStuCreate"
              >
                加一名学生
              </el-button>
            </div>
          </div>

          <div v-loading="rosterLoading" class="zf-card">
            <el-table :data="shownRoster" size="small" style="width: 100%">
              <!-- ★ 这两列最容易混：「座号」是老师自己编的编号（答题卡与考场
                   沿用），「座位」是系统按桌椅排布算出的坐标。光靠 `title`
                   要悬停才看得到，所以副标直接写进表头。 -->
              <el-table-column label="座号（自编）" width="104">
                <template #default="{ row }">{{ row.seat_no || '—' }}</template>
              </el-table-column>
              <el-table-column label="座位（系统）" width="108">
                <template #default="{ row }">
                  <span v-if="row.seat_key">{{ row.seat_key }}</span>
                  <span v-else class="zf-dim">未排</span>
                </template>
              </el-table-column>
              <el-table-column prop="student_no" label="学号" width="140" />
              <el-table-column label="姓名" min-width="120">
                <template #default="{ row }">
                  <!-- ★ 姓名是「看这个人」的入口，不是纯文本：
                       桌面从座位表点、触屏从名册点，两条路都通到同一个抽屉。 -->
                  <button type="button" class="cls__name" @click="openProfile(row.id)">
                    {{ row.display_name || row.name }}
                  </button>
                </template>
              </el-table-column>
              <el-table-column label="系统账号" width="110">
                <template #default="{ row }">
                  <el-tag v-if="row.is_bound" size="small" type="success">
                    已绑定
                  </el-tag>
                  <el-tag v-else size="small" type="info">未绑定</el-tag>
                </template>
              </el-table-column>
              <el-table-column label="状态" width="90">
                <template #default="{ row }">
                  <el-tag
                    size="small"
                    :type="(row.status ?? 'ACTIVE') === 'ACTIVE'
                      ? 'success' : 'warning'"
                  >
                    {{ (row.status ?? 'ACTIVE') === 'ACTIVE' ? '在册' : '已转出' }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column v-if="canManage" label="操作" width="150" align="right">
                <template #default="{ row }">
                  <el-button size="small" @click="openStuEdit(row)">编辑</el-button>
                  <el-button
                    v-if="(row.status ?? 'ACTIVE') === 'ACTIVE'"
                    size="small" type="warning" plain
                    @click="removeStu(row)"
                  >
                    转出
                  </el-button>
                </template>
              </el-table-column>
            </el-table>
          </div>
        </div>

        <!-- ══════ 学情 ══════ -->
        <div v-show="mode === 'study'">
          <StudyPanel
            :rows="studyRows"
            :weak-nodes="weakNodes"
            :min-confidence="minConfidence"
            :loading="studyLoading"
          />
        </div>

        <div class="cls__dock">
          <el-radio-group
            :model-value="mode" size="small"
            @update:model-value="setMode($event as Mode)"
          >
            <el-radio-button
              v-for="m in MODES" :key="m.value" :label="m.value"
            >
              {{ m.label }}
            </el-radio-button>
          </el-radio-group>
        </div>
      </template>
    </div>

    <!-- ══════════ 班级表单 ══════════ -->
    <el-dialog
      v-model="formVisible"
      :title="formMode === 'create' ? '新建班级' : '编辑班级'"
      width="520px"
    >
      <el-form label-width="88px" size="small">
        <el-form-item label="班级名称" required>
          <el-input v-model="form.name" placeholder="如 机械制造1班" />
        </el-form-item>
        <el-form-item label="年级" required>
          <el-input v-model="form.grade" placeholder="如 2026级" />
        </el-form-item>
        <el-form-item label="学年" required>
          <el-input v-model="form.academic_year" placeholder="如 2026-2027" />
        </el-form-item>
        <el-form-item label="学段">
          <el-select v-model="form.grade_band" style="width: 100%">
            <el-option
              v-for="g in GRADE_BANDS" :key="g.value"
              :label="g.label" :value="g.value"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="专业">
          <el-select
            v-model="form.major_id" clearable
            placeholder="不填表示不分专业" style="width: 100%"
          >
            <el-option
              v-for="m in majors" :key="m.id" :label="m.name" :value="m.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item v-if="auth.can('org.classroom.assign')" label="归属教师">
          <el-select
            v-model="form.owner_id" clearable filterable
            placeholder="指派给某位教师（离职转接 / 历史班）"
            style="width: 100%"
          >
            <el-option
              v-for="t in teachers" :key="t.id"
              :label="t.real_name || t.username" :value="t.id"
            />
          </el-select>
        </el-form-item>
      </el-form>
      <el-alert
        v-if="formError" type="error" :title="formError" show-icon
        :closable="false" style="margin-bottom: 8px"
      />
      <template #footer>
        <el-button @click="formVisible = false">取消</el-button>
        <el-button type="primary" :loading="formSaving" @click="save">
          保存
        </el-button>
      </template>
    </el-dialog>

    <!-- ══════════ 学生表单 ══════════ -->
    <el-dialog
      v-model="stuVisible"
      :title="stuMode === 'create' ? '加一名学生' : '编辑学生'"
      width="440px"
    >
      <el-form label-width="72px" size="small">
        <el-form-item
          :label="stuMode === 'edit' ? '学号（不可改）' : '学号'"
          required
        >
          <el-input
            v-model="stuForm.student_no"
            :disabled="stuMode === 'edit'"
            placeholder="与答题卡学号区一致"
          />
        </el-form-item>
        <el-form-item label="姓名" required>
          <el-input v-model="stuForm.name" />
        </el-form-item>
        <el-form-item label="座号（自编）">
          <el-input v-model="stuForm.seat_no" placeholder="可留空" />
        </el-form-item>
      </el-form>
      <el-alert
        v-if="stuError" type="error" :title="stuError" show-icon
        :closable="false"
      />
      <template #footer>
        <el-button @click="stuVisible = false">取消</el-button>
        <el-button type="primary" :loading="stuSaving" @click="saveStu">
          保存
        </el-button>
      </template>
    </el-dialog>

    <!-- ══════════ 学生档案（座位表与名册共用） ══════════ -->
    <!-- ══════════ 班级看板：进行中作业卡在哪 ══════════ -->
    <el-drawer
      v-model="boardVisible" title="进行中作业"
      :size="720" :modal="false"
    >
      <div v-loading="boardLoading" class="board">
        <p v-if="board && board.shown < board.total" class="board__more">
          共 {{ board.total }} 份，按「卡住多少」只列前 {{ board.shown }} 份
        </p>

        <div
          v-for="it in board?.items ?? []" :key="it.assignment_id"
          class="board__row"
        >
          <div class="board__main">
            <div class="board__title">{{ it.title }}</div>
            <div class="board__hint">{{ it.hint }}</div>
          </div>
          <el-tag
            size="small"
            :type="it.next === 'collect' || it.next === 'grade' ? 'warning' : 'info'"
          >
            {{ it.next_label }}
          </el-tag>
          <el-button size="small" @click="boardGo(it)">去处理</el-button>
        </div>

        <EmptyState
          v-if="board && !board.items.length"
          text="这个班没有进行中的作业"
        />
      </div>
    </el-drawer>

    <StudentProfileDrawer
      v-model="profileVisible"
      :row="profileRow"
      :classroom-name="current?.name ?? ''"
      :mastery="profileMastery"
      :tone="profileTone"
      :weak-nodes="profileWeak"
      :can-manage="canManage"
      :tasks="profileTasks"
      :min-confidence="minConfidence"
      @edit="editFromProfile"
    />

    <!-- ══════════ 导入 ══════════ -->
    <el-dialog v-model="impVisible" title="批量导入名册" width="640px">
      <el-alert
        type="info" :closable="false" show-icon
        style="margin-bottom: 10px"
      >
        <template #title>
          从 Excel 复制两列（学号、姓名）粘贴进来即可；第三列「座号」可选。
          先<b>预检</b>再导入 —— 学号重复或位数不一致必须让你先看到。
        </template>
      </el-alert>

      <el-input
        v-model="impText" type="textarea" :rows="8"
        placeholder="2026001&#9;张三&#9;01"
        @input="impValidation = null"
      />

      <div class="cls__impacts">
        <el-checkbox v-model="impReplace">
          整表替换（会把名册里不在本次名单中的人置为「已转出」）
        </el-checkbox>
        <el-button size="small" :loading="impBusy" @click="doPreview">
          预检
        </el-button>
      </div>

      <el-alert
        v-if="impError" type="error" :title="impError" show-icon
        :closable="false" style="margin-top: 8px"
      />

      <div v-if="impValidation" class="cls__impresult">
        <el-alert
          :type="impValidation.can_import ? 'success' : 'error'"
          :title="impValidation.summary" show-icon :closable="false"
        />
        <div v-if="impValidation.blocking.length" class="cls__issues">
          <b>阻断项</b>
          <div v-for="(it, i) in impValidation.blocking" :key="`b${i}`">
            第 {{ it.row }} 行 · {{ it.detail }}
          </div>
        </div>
        <div v-if="impValidation.warnings.length" class="cls__issues">
          <b>提示</b>
          <div v-for="(it, i) in impValidation.warnings" :key="`w${i}`">
            第 {{ it.row }} 行 · {{ it.detail }}
          </div>
        </div>
      </div>

      <template #footer>
        <el-button @click="impVisible = false">取消</el-button>
        <el-button
          type="primary" :loading="impBusy"
          :disabled="!impValidation?.can_import || !impPreview.length"
          @click="doImport"
        >
          导入 {{ impPreview.length }} 人
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.cls {
  display: flex;
  align-items: flex-start;
  gap: var(--zf-space-4);
}

.cls__main {
  flex: 1 1 auto;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-3);
  /* ★ 档案抽屉是 `:modal="false"`（不遮页面，方便边看边对照座位表），
     所以它不会自己让位 —— 右侧 420px 内的座位会被压住、点不到。
     这里主动留出那块宽度，代价是一次 200ms 的过渡。 */
  transition: padding-right 0.2s ease;
}

.cls__main--drawer { padding-right: 436px; }

/* 窗口不够宽时不留白：宁可挡住，也不要挤成一条缝 */
@media (max-width: 1440px) {
  .cls__main--drawer { padding-right: 0; }
}


/* 计数收成一条对象摘要：不再用六张等高大卡占据首屏 */
.cls__counts {
  display: flex;
  flex-wrap: wrap;
  align-items: stretch;
  padding: 2px 0;
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
}

.cls__counts > .zf-count {
  display: flex;
  align-items: baseline;
  gap: var(--zf-space-1);
  min-width: 0;
  padding: var(--zf-space-2) var(--zf-space-3);
  border: 0;
  border-right: 1px solid var(--zf-border-subtle);
  border-radius: 0;
  background: transparent;
  text-align: left;
}

.cls__counts > .zf-count:last-child {
  border-right: 0;
}

.cls__counts > .cls__count {
  font: inherit;
  cursor: pointer;
}

.cls__counts > .zf-count:hover {
  background: var(--zf-bg-hover);
}

.cls__counts .zf-count__n {
  font-size: var(--zf-text-base);
  line-height: 1.2;
}

.cls__counts .zf-count__l {
  margin: 0;
  white-space: nowrap;
}

.cls__panel { display: flex; flex-direction: column; gap: var(--zf-space-3); }
/* 学业进度条与座位表之间留一档间距：两者是同一屏的两个区块 */
.cls__progress { margin-bottom: var(--zf-space-3); }

/* 收交工具条：未展开时干净一行，展开后包成精致工具卡片 */
.cls__collect {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  margin-bottom: var(--zf-space-2);
  flex-wrap: wrap;
}

.cls__collect--open {
  margin-bottom: var(--zf-space-3);
  padding: var(--zf-space-2) var(--zf-space-3);
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
}

.cls__collect-stat {
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
  font-variant-numeric: tabular-nums;
}

.cls__collect-warn { color: var(--zf-danger); }

.cls__picked {
  padding: 2px 8px;
  border-radius: var(--zf-radius-xs);
  background: var(--zf-brand-subtle);
  color: var(--zf-text-secondary);
  font-size: var(--zf-text-xs);
}

.cls__picked b {
  color: var(--zf-brand);
  font-variant-numeric: tabular-nums;
}

.cls__picked-out {
  color: #a35b00;
  font-size: var(--zf-text-xs);
}

/* ── 班级看板（抽屉内） ── */
.board { display: flex; flex-direction: column; gap: var(--zf-space-2); }
.board__more { margin: 0 0 var(--zf-space-2); font-size: var(--zf-text-xs); color: var(--zf-text-tertiary); }
.board__row {
  display: flex;
  align-items: center;
  gap: var(--zf-space-3);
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

.cls__toolbar {
  display: flex; align-items: center; justify-content: space-between;
  gap: var(--zf-space-3); flex-wrap: wrap;
}
.cls__toolbar-acts { display: flex; gap: var(--zf-space-2); }

/* 模式切换固定在画布底部，主内容不再被一条模式栏切断 */
.cls__dock {
  position: sticky;
  bottom: 0;
  z-index: var(--zf-z-sticky);
  display: flex;
  justify-content: center;
  padding: var(--zf-space-2) 0;
  background: linear-gradient(
    to bottom,
    transparent,
    var(--zf-bg-page) 35%
  );
}

.cls__dock :deep(.el-radio-group) {
  padding: var(--zf-space-1);
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-pill);
  box-shadow: var(--zf-shadow-xs);
}

/* 名册里的姓名：是「看档案」的入口，长得像链接但用 button（键盘可达） */
.cls__name {
  padding: 0;
  font: inherit;
  color: var(--zf-brand-deep);
  background: none;
  border: 0;
  cursor: pointer;
  text-underline-offset: 2px;
}

.cls__name:hover { text-decoration: underline; }

.cls__impacts {
  display: flex; align-items: center; justify-content: space-between;
  margin-top: var(--zf-space-2);
}

.cls__impresult { display: flex; flex-direction: column; gap: var(--zf-space-2); margin-top: var(--zf-space-2); }

.cls__issues {
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
  max-height: 160px;
  overflow-y: auto;
}

/* 窄屏：左栏收进顶部（教师端基线 1366，这里只兜底更小的窗口） */
@media (max-width: 1200px) {
  .cls { flex-direction: column; }
  .cls :deep(.csd) {
    width: 100%;
    max-height: 240px;
    position: static;
  }
}
</style>
