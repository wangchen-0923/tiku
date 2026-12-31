<script setup lang="ts">
/**
 * 知识体系管理（`/knowledge/manage`）。
 *
 * ★★ 与 `/knowledge`（知识体系**浏览**页）的分工：
 *
 *     /knowledge          看指标 —— 哪个知识点没题、知识库够不够
 *     /knowledge/manage   改结构 —— 加章、加任务、加知识点、移动、删除
 *
 *   分开的理由不是「页面太长」，而是**动作性质不同**：
 *   浏览页是老师和教研天天打开的，管理页一学期动几次。
 *   把「删除知识点」这种不可逆按钮放在天天看的那一页上，迟早误点。
 *
 * ★★ 这一页的三条硬约束（都来自后端，不是前端自己定的）：
 *
 *   1. **课程编码有下级数据后锁定**（409 `KNOWLEDGE.CODE_LOCKED`）
 *      章/任务/知识点的编码都以课程编码为前缀，改它会让整棵树错位。
 *   2. **课程/知识点被引用不能删**（409 `KNOWLEDGE.IN_USE`）
 *      响应带 `data.references`，这一页把它**原样列出来**——
 *      只给一句「不能删除」等于让老师自己猜。
 *   3. **移动知识点不改编码**（`code` 是稳定标识，不是位置描述）
 *      界面上明确写出这一点，否则老师会以为「移动之后编号会跟着变」。
 */
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import * as K from '@/api/knowledge'
import type {
  Course,
  CourseDetail,
  CourseTree,
  EntityReference,
  KnowledgeNodeDetailWithRefs,
  TreeNode,
} from '@/api/knowledge'
import { ApiError } from '@/api/http'
import { LEVEL } from '@/constants/permissions'
import { useAuthStore } from '@/stores/auth'
import KnowledgeEntryEditor from '@/components/KnowledgeEntryEditor.vue'
import NodeTagPanel from '@/components/NodeTagPanel.vue'
import NodeOpsPanel from '@/components/NodeOpsPanel.vue'
import PackImportDrawer from '@/components/knowledge/PackImportDrawer.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import PageHeader from '@/components/ui/PageHeader.vue'

// ══════════════════════════════════════════════════
//  基础状态
// ══════════════════════════════════════════════════

const courses = ref<Course[]>([])
const courseId = ref<number | undefined>(undefined)
const courseDetail = ref<CourseDetail | null>(null)
const tree = ref<CourseTree | null>(null)
const loading = ref(false)
const error = ref('')

interface FlatNode {
  key: string
  type: 'CHAPTER' | 'TASK' | 'NODE'
  id: number
  name: string
  code: string
  data: TreeNode
  children?: FlatNode[]
}

const selected = ref<FlatNode | null>(null)
const nodeDetail = ref<KnowledgeNodeDetailWithRefs | null>(null)

function errMsg(e: unknown): string {
  if (e instanceof ApiError) return e.message
  return e instanceof Error ? e.message : '请求失败'
}

/** 从 409 里取引用清单。★ `ApiError.data` 就是后端 `_build_response` 的 `data`。 */
function refsFromError(e: unknown): EntityReference[] {
  if (e instanceof ApiError) {
    const r = e.extra<EntityReference[]>('references')
    if (Array.isArray(r)) return r
  }
  return []
}

/**
 * 树数据。
 *
 * ★★ `node-key` 要拼 `type-id`：章 / 任务 / 知识点在**三张表**里，
 *   主键各自从 1 开始 —— 章 1 与知识点 1 是两条完全不同的记录，
 *   直接用 `id` 当 key 会让 el-tree 把两次点击认成同一个节点，
 *   表现为「点了知识点却展开/高亮了章」。
 */
const treeData = computed<FlatNode[]>(() => {
  if (!tree.value) return []
  const out: FlatNode[] = []
  for (const p of tree.value.parts) {
    for (const ch of p.chapters ?? []) {
      const chapter: FlatNode = {
        key: `CHAPTER-${ch.id}`,
        type: 'CHAPTER',
        id: ch.id,
        name: ch.name,
        code: ch.code,
        data: ch,
        children: [],
      }
      for (const t of ch.children ?? []) {
        const task: FlatNode = {
          key: `TASK-${t.id}`,
          type: 'TASK',
          id: t.id,
          name: t.name,
          code: t.code,
          data: t,
          children: [],
        }
        for (const n of t.children ?? []) {
          task.children!.push({
            key: `NODE-${n.id}`,
            type: 'NODE',
            id: n.id,
            name: n.name,
            code: n.code,
            data: n,
          })
        }
        chapter.children!.push(task)
      }
      out.push(chapter)
    }
  }
  return out
})

/** 全部任务（移动目标下拉）。★ 含所在章，跨章移动时老师要知道自己选的是哪一章。 */
const allTasks = computed(() => {
  const out: Array<{ id: number; label: string; chapterName: string }> = []
  for (const ch of treeData.value) {
    for (const t of ch.children ?? []) {
      out.push({
        id: t.id,
        label: `${t.name}（${t.code}）`,
        chapterName: ch.name,
      })
    }
  }
  return out
})

/** 全部知识点（条目面板「关联知识点」多选使用）。
 *  ★ 只在管理页需要：条目可以跨任务挂，所以不能只给当前任务下的点。 */
const allNodes = computed(() =>
  treeData.value
    .flatMap((c) => c.children ?? [])
    .flatMap((t) => t.children ?? [])
    .map((n) => ({ id: n.id, name: n.name, code: n.code })),
)

/** 章下拉（建任务用） */
const allChapters = computed(() =>
  treeData.value.map((c) => ({ id: c.id, label: `${c.name}（${c.code}）` })),
)

// ══════════════════════════════════════════════════
//  加载
// ══════════════════════════════════════════════════

async function loadCourses(): Promise<void> {
  const paged = await K.listCourses()
  courses.value = paged.items ?? []
  if (!courseId.value) courseId.value = courses.value[0]?.id
}

async function loadCourse(): Promise<void> {
  if (!courseId.value) return
  loading.value = true
  error.value = ''
  try {
    const [t, d] = await Promise.all([
      K.getCourseTree(courseId.value),
      K.getCourse(courseId.value),
    ])
    tree.value = t
    courseDetail.value = d
    // 选中的节点在刷新后可能已经不在树里（被删/被移动），清掉
    if (selected.value) {
      const still = findNode(selected.value.key)
      if (!still) clearSelection()
    }
    // 右栏不再长期停在「未选择」：有知识点就打开第一个，教师可直接干活
    if (!selected.value) {
      const walk = (rows: FlatNode[]): FlatNode | null => {
        for (const row of rows) {
          if (row.type === 'NODE') return row
          const hit = walk(row.children ?? [])
          if (hit) return hit
        }
        return null
      }
      const first = walk(treeData.value)
      if (first) void onNodeClick(first)
    }
  } catch (e) {
    error.value = errMsg(e)
  } finally {
    loading.value = false
  }
}

onMounted(async () => {
  try {
    await loadCourses()
    await loadCourse()
  } catch (e) {
    error.value = errMsg(e)
  }
})

// ── JSON 批量建课（挂在本页页头的向导抽屉）──
const packImportOpen = ref(false)

async function onPackImported(payload: { courseId: number; kind: string }): Promise<void> {
  try {
    if (payload.kind === 'PUBLIC') {
      switchTab('public')
      await loadPublicCourses()
    } else {
      switchTab('mine')
      await loadCourses()
      courseId.value = payload.courseId
    }
  } catch (e) {
    error.value = errMsg(e)
  }
}

watch(courseId, () => {
  clearSelection()
  void loadCourse()
})

function findNode(key: string): FlatNode | null {
  const walk = (rows: FlatNode[]): FlatNode | null => {
    for (const r of rows) {
      if (r.key === key) return r
      const hit = walk(r.children ?? [])
      if (hit) return hit
    }
    return null
  }
  return walk(treeData.value)
}

/** 条目增删改之后刷新：树上的「知识库 N」与引用清单都来自后端。 */
async function reloadAfterEntryChange(): Promise<void> {
  await loadCourse()
  if (selected.value?.type === 'NODE') await onNodeClick(selected.value)
}

/** 同任务下的知识点（合并目标只能在这里选：跨任务合并没有语义）。 */
const siblingNodes = computed(() => {
  const cur = selected.value
  if (!cur || cur.type !== 'NODE') return []
  for (const chapter of treeData.value) {
    for (const task of chapter.children ?? []) {
      const nodes = task.children ?? []
      if (nodes.some((n) => n.id === cur.id)) {
        return nodes.map((n) => ({ id: n.id, name: n.name, code: n.code }))
      }
    }
  }
  return []
})

/** 合并/回滚之后：源节点可能已被标记合并，重新选之前先确认它还在树里。 */
async function reloadAfterNodeOps(): Promise<void> {
  const keepId = selected.value?.id
  await loadCourse()
  if (!keepId) return
  const exists = treeData.value.some((chapter) =>
    (chapter.children ?? []).some((task) =>
      (task.children ?? []).some((n) => n.id === keepId)))
  if (exists) {
    await onNodeClick(selected.value as FlatNode)
  } else {
    clearSelection()
  }
}

function clearSelection(): void {
  selected.value = null
  nodeDetail.value = null
}

async function onNodeClick(node: FlatNode): Promise<void> {
  selected.value = node
  nodeDetail.value = null
  if (node.type !== 'NODE') return
  try {
    nodeDetail.value = await K.getNodeWithRefs(node.id)
  } catch (e) {
    // ★ 详情读失败不该让整页报错，右侧降级为「只有树上的信息」
    nodeDetail.value = null
    error.value = errMsg(e)
  }
}

/** 课程为什么不能删 / 不能改编码 —— 直接显示后端的清点结果。 */
const courseRefs = computed<EntityReference[]>(
  () => courseDetail.value?.references ?? [],
)
const courseLocked = computed(() => courseRefs.value.length > 0)

/** 知识点引用：只把 `blocking` 的当「拦住删除的原因」。 */
const nodeRefs = computed<EntityReference[]>(
  () => (nodeDetail.value?.references ?? []).filter(
    (r) => r.blocking !== false),
)
const nodeSoftRefs = computed<EntityReference[]>(
  () => (nodeDetail.value?.references ?? []).filter(
    (r) => r.blocking === false),
)

// ══════════════════════════════════════════════════
//  课程表单
// ══════════════════════════════════════════════════

const courseDlg = ref(false)
const courseMode = ref<'create' | 'edit'>('create')
const courseSaving = ref(false)
const courseForm = reactive({
  name: '',
  code: '',
  total_hours: 64 as number | null,
  sort_order: 0,
  // ★ 只在「修改课程」时出现：新课程恒为启用（见 saveCourse 的说明）
  status: 'ACTIVE' as K.CourseStatus,
})

function openCourseCreate(): void {
  courseMode.value = 'create'
  courseForm.name = ''
  courseForm.code = ''
  courseForm.total_hours = 64
  courseForm.sort_order = 0
  courseDlg.value = true
}

function openCourseEdit(): void {
  if (!courseDetail.value) return
  courseMode.value = 'edit'
  courseForm.name = courseDetail.value.name
  courseForm.code = courseDetail.value.code
  courseForm.total_hours = (courseDetail.value as { total_hours?: number | null })
    .total_hours ?? null
  courseForm.sort_order = courseDetail.value.sort_order ?? 0
  courseForm.status = courseDetail.value.status ?? 'ACTIVE'
  courseDlg.value = true
}

async function saveCourse(): Promise<void> {
  if (!courseForm.name.trim()) {
    ElMessage.warning('课程名不能为空')
    return
  }
  if (!courseForm.code.trim()) {
    ElMessage.warning('课程编码不能为空（它是全部知识点编码的前缀）')
    return
  }
  courseSaving.value = true
  try {
    // ★★ 建课程**不带 status**：后端把新课程恒建为「启用」，
    //   建课程的白名单里没有 status，带了就是 400
    //   （「不支持修改这些字段：status」——在新建动作上说「修改」）。
    //   类型上是 `CourseCreateBody`，编译器会拦住这类误传。
    const base: K.CourseCreateBody = {
      name: courseForm.name.trim(),
      code: courseForm.code.trim().toUpperCase(),
      total_hours: courseForm.total_hours,
      sort_order: courseForm.sort_order,
    }
    if (courseMode.value === 'create') {
      const c = await K.createCourse(base)
      ElMessage.success(`课程「${c.name}」已创建`)
      await loadCourses()
      // ★ 建完直接切过去：老师新建课程的意图就是「开始往里加章」
      courseId.value = c.id
    } else if (courseId.value) {
      await K.updateCourse(courseId.value, {
        ...base,
        status: courseForm.status,
      })
      ElMessage.success('课程已更新')
      await loadCourse()
      await loadCourses()
    }
    courseDlg.value = false
  } catch (e) {
    // ★ 改编码被锁时列引用，别只说「失败」
    const rs = refsFromError(e)
    if (rs.length) {
      showRefs('课程编码已锁定 / 不能删除的原因', rs)
    } else {
      ElMessage.error(errMsg(e))
    }
  } finally {
    courseSaving.value = false
  }
}

async function removeCourse(): Promise<void> {
  if (!courseId.value || !courseDetail.value) return
  try {
    await ElMessageBox.confirm(
      `删除课程「${courseDetail.value.name}」？\n\n`
      + '只有**完全没有章、题、卷**的课程才能删。\n'
      + '想保留数据但不再使用，请把状态改为「归档」。',
      '删除课程',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await K.deleteCourse(courseId.value)
    ElMessage.success('课程已删除')
    courseId.value = undefined
    await loadCourses()
    await loadCourse()
  } catch (e) {
    const rs = refsFromError(e)
    if (rs.length) showRefs('这门课还有下级数据，不能删除', rs)
    else ElMessage.error(errMsg(e))
  }
}

// ══════════════════════════════════════════════════
//  章 / 任务表单
// ══════════════════════════════════════════════════

const chapterDlg = ref(false)
const chapterSaving = ref(false)
const chapterForm = reactive({
  seq: 1,
  name: '',
  part_seq: null as number | null,
  part_name: '',
})

function openChapterCreate(): void {
  chapterForm.seq = treeData.value.length + 1
  chapterForm.name = ''
  chapterForm.part_seq = null
  chapterForm.part_name = ''
  chapterDlg.value = true
}

async function saveChapter(): Promise<void> {
  if (!courseId.value) return
  if (!chapterForm.name.trim()) {
    ElMessage.warning('章名不能为空')
    return
  }
  chapterSaving.value = true
  try {
    await K.createChapter({
      course_id: courseId.value,
      name: chapterForm.name.trim(),
      seq: chapterForm.seq,
      part_seq: chapterForm.part_seq || null,
      part_name: chapterForm.part_name.trim(),
    })
    ElMessage.success('章已创建')
    chapterDlg.value = false
    await loadCourse()
  } catch (e) {
    ElMessage.error(errMsg(e))
  } finally {
    chapterSaving.value = false
  }
}

const taskDlg = ref(false)
const taskSaving = ref(false)
const taskForm = reactive({
  chapter_id: null as number | null,
  seq: 1,
  name: '',
  is_practical: false,
})

function openTaskCreate(chapterId?: number): void {
  taskForm.chapter_id = chapterId ?? allChapters.value[0]?.id ?? null
  const ch = treeData.value.find((c) => c.id === taskForm.chapter_id)
  taskForm.seq = (ch?.children?.length ?? 0) + 1
  taskForm.name = ''
  taskForm.is_practical = false
  taskDlg.value = true
}

async function saveTask(): Promise<void> {
  if (!taskForm.chapter_id) {
    ElMessage.warning('请选择所属章')
    return
  }
  if (!taskForm.name.trim()) {
    ElMessage.warning('任务名不能为空')
    return
  }
  taskSaving.value = true
  try {
    await K.createTask({
      chapter_id: taskForm.chapter_id,
      name: taskForm.name.trim(),
      seq: taskForm.seq,
      is_practical: taskForm.is_practical,
    })
    ElMessage.success('任务已创建')
    taskDlg.value = false
    await loadCourse()
  } catch (e) {
    ElMessage.error(errMsg(e))
  } finally {
    taskSaving.value = false
  }
}

// ══════════════════════════════════════════════════
//  知识点表单（新建 / 编辑 + 移动）
// ══════════════════════════════════════════════════

/** 知识库条目的两种编辑形态：legacy（单段内容）/ structured（六段+版本）。 */

const nodeDlg = ref(false)
const nodeMode = ref<'create' | 'edit'>('create')
const nodeSaving = ref(false)
const nodeForm = reactive({
  task_id: null as number | null,
  name: '',
  code: '',
  seq_in_task: 1 as number | null,
  exam_weight: 1,
  sort_order: 0,
  status: 'ACTIVE',
  deprecated: false,
})

function openNodeCreate(taskId?: number): void {
  nodeMode.value = 'create'
  nodeForm.task_id = taskId ?? allTasks.value[0]?.id ?? null
  const task = treeData.value
    .flatMap((c) => c.children ?? [])
    .find((t) => t.id === nodeForm.task_id)
  const siblings = task?.children ?? []
  nodeForm.seq_in_task = siblings.length + 1
  nodeForm.name = ''
  nodeForm.exam_weight = 1
  nodeDlg.value = true
}

function openNodeEdit(): void {
  if (!nodeDetail.value || selected.value?.type !== 'NODE') return
  nodeMode.value = 'edit'
  nodeForm.task_id = nodeDetail.value.task_id
  nodeForm.name = nodeDetail.value.name
  nodeForm.code = nodeDetail.value.code
  nodeForm.seq_in_task = nodeDetail.value.seq_in_task
  nodeForm.exam_weight = Number(nodeDetail.value.exam_weight ?? 1)
  nodeForm.sort_order = nodeDetail.value.sort_order ?? 0
  nodeForm.status = nodeDetail.value.status ?? 'ACTIVE'
  nodeForm.deprecated = false
  nodeDlg.value = true
}

async function saveNode(): Promise<void> {
  if (!nodeForm.name.trim()) {
    ElMessage.warning('知识点名不能为空')
    return
  }
  nodeSaving.value = true
  try {
    if (nodeMode.value === 'create') {
      if (!nodeForm.task_id) {
        ElMessage.warning('请选择所属任务')
        return
      }
      // ★ 建节点走的是既有端点（`POST /knowledge/nodes/`），
      //   它的必填项是 task_id + name + seq_in_task。
      const createdNode = await K.createNode({
        task_id: nodeForm.task_id,
        name: nodeForm.name.trim(),
        seq_in_task: nodeForm.seq_in_task ?? 1,
        exam_weight: nodeForm.exam_weight,
      })
      const adopted = createdNode.auto_matched_entries || 0
      ElMessage.success(
        adopted
          ? `知识点已创建，并自动匹配 ${adopted} 张待匹配知识卡`
          : '知识点已创建',
      )
    } else if (selected.value?.type === 'NODE') {
      const body: K.NodeWriteBody = {
        name: nodeForm.name.trim(),
        seq_in_task: nodeForm.seq_in_task,
        exam_weight: nodeForm.exam_weight,
        sort_order: nodeForm.sort_order,
        status: nodeForm.status,
        deprecated: nodeForm.deprecated,
        task_id: nodeForm.task_id ?? undefined,
      }
      await K.updateNode(selected.value.id, body)
      ElMessage.success('知识点已更新')
    }
    nodeDlg.value = false
    await loadCourse()
    if (selected.value?.type === 'NODE') await onNodeClick(selected.value)
  } catch (e) {
    ElMessage.error(errMsg(e))
  } finally {
    nodeSaving.value = false
  }
}

async function removeNode(): Promise<void> {
  if (selected.value?.type !== 'NODE') return
  const name = selected.value.name
  try {
    await ElMessageBox.confirm(
      `删除知识点「${name}」？\n\n`
      + '只要有题目、知识库条目或学生掌握度挂在它上面，就会被拒绝。\n'
      + '想保留历史数据，请改为「废弃」。',
      '删除知识点',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await K.deleteNode(selected.value.id)
    ElMessage.success('知识点已删除')
    clearSelection()
    await loadCourse()
  } catch (e) {
    const rs = refsFromError(e)
    if (rs.length) showRefs('这个知识点还有引用，不能删除', rs)
    else ElMessage.error(errMsg(e))
  }
}

// ══════════════════════════════════════════════════
//  引用清单弹窗
// ══════════════════════════════════════════════════

const refsDlg = ref(false)
const refsTitle = ref('')
const refsRows = ref<EntityReference[]>([])

function showRefs(title: string, rows: EntityReference[]): void {
  refsTitle.value = title
  refsRows.value = rows
  refsDlg.value = true
}

// ══════════════════════════════════════════════════
//  公共课程库 · 挂载 · 共享审核（2026-11-22 批次 B）
// ══════════════════════════════════════════════════
//
// ★★ 为什么这一页要加「公共课程库」Tab，而不是另外开一个页面：
//
//   教师建课的**第一件事**往往是「先从公共库挂一门，再改」。
//   如果挂载入口在另一个页面，他就会先手动建一门空课、再发现
//   公共库里有现成的 —— 然后要么重建、要么手工照抄一遍结构。
//   Tab 放在同一页，等于把「新建」和「挂载」摆在一起给他选。

const auth = useAuthStore()
const isAdmin = computed(() => auth.level >= LEVEL.SCHOOL)

const tab = ref<'mine' | 'public' | 'review'>('mine')

const publicCourses = ref<Course[]>([])
const publicLoading = ref(false)
const reviewQueue = ref<Course[]>([])
const reviewLoading = ref(false)

/** 我的课程里当前这门可不可以改（后端 `can_edit`）。 */
const canEditCurrent = computed(() => courseDetail.value?.can_edit === true)
/** 当前课程是不是公共库课程（只读，只能挂载或者看）。 */
const currentIsPublic = computed(() => courseDetail.value?.kind === 'PUBLIC')

async function loadPublicCourses(): Promise<void> {
  publicLoading.value = true
  try {
    const r = await K.listPublicCourses()
    publicCourses.value = r.items ?? []
  } catch (e) {
    error.value = errMsg(e)
  } finally {
    publicLoading.value = false
  }
}

async function loadReviewQueue(): Promise<void> {
  reviewLoading.value = true
  try {
    const r = await K.listPublicReviewQueue()
    reviewQueue.value = r.items ?? []
  } catch (e) {
    error.value = errMsg(e)
  } finally {
    reviewLoading.value = false
  }
}

function switchTab(t: 'mine' | 'public' | 'review'): void {
  tab.value = t
  // ★ 懒加载：管理员不一定会点「待审核」，教师也不一定看公共库。
  //   进页面就并发拉三个列表，首屏会慢一倍。
  if (t === 'public' && !publicCourses.value.length) void loadPublicCourses()
  if (t === 'review' && !reviewQueue.value.length) void loadReviewQueue()
}

// ── 挂载弹窗 ──────────────────────────────────────
interface MountTreeNode {
  key: string
  label: string
  type: 'CHAPTER' | 'TASK' | 'NODE'
  id: number
  entryCount?: number
  children?: MountTreeNode[]
}

const mountDlg = ref(false)
const mountSource = ref<Course | null>(null)
const mountLoading = ref(false)
const mountSaving = ref(false)
/** `NEW` 或已有课程 id */
const mountTarget = ref<'NEW' | number>('NEW')
const mountNewName = ref('')
const mountTree = ref<MountTreeNode[]>([])
/**
 * 勾中的节点 key（`TYPE-id`）。
 *
 * ★ 用 `@check` 事件回填而不是 `treeRef.getCheckedKeys()`：
 *   组件 ref 的类型在 `vue-tsc` 里是 `unknown`，要么写 `any`
 *   （项目禁）要么引入 `ElTree` 的实例类型（版本一升就断）。
 *   事件回调的参数是显式声明的，稳。
 */
const mountCheckedKeys = ref<string[]>([])

function onMountCheck(state: { checkedKeys: Array<string | number> }): void {
  mountCheckedKeys.value = (state?.checkedKeys ?? []).map(String)
}

/** 全选（= 整门课）。★ 交给后端做闭包，这里只管勾上根节点。 */
function checkAllMount(): void {
  mountCheckedKeys.value = mountTree.value.map((c) => c.key)
}

function toMountTree(
  chapters: Awaited<ReturnType<typeof K.getPublicCourseTree>>['chapters'],
): MountTreeNode[] {
  return chapters.map((ch) => ({
    key: `CHAPTER-${ch.id}`,
    label: `项目 ${ch.seq} · ${ch.name}`,
    type: 'CHAPTER' as const,
    id: ch.id,
    children: (ch.tasks ?? []).map((t) => ({
      key: `TASK-${t.id}`,
      label: `任务 ${t.seq} · ${t.name}`,
      type: 'TASK' as const,
      id: t.id,
      children: (t.nodes ?? []).map((n) => ({
        key: `NODE-${n.id}`,
        label: `${n.name}${n.entry_count ? `（知识库 ${n.entry_count}）` : '（无知识库）'}`,
        type: 'NODE' as const,
        id: n.id,
        entryCount: n.entry_count,
      })),
    })),
  }))
}

async function openMount(c: Course): Promise<void> {
  mountSource.value = c
  mountTarget.value = 'NEW'
  mountNewName.value = `${c.name}（我的）`
  mountTree.value = []
  mountCheckedKeys.value = []
  mountDlg.value = true
  mountLoading.value = true
  try {
    const t = await K.getPublicCourseTree(c.id)
    mountTree.value = toMountTree(t.chapters)
  } catch (e) {
    ElMessage.error(errMsg(e))
    mountDlg.value = false
  } finally {
    mountLoading.value = false
  }
}

/** 勾选的层级按类型拆开提交；什么都不勾 = 整门课。 */
function checkedPayload(): {
  chapter_ids?: number[]
  task_ids?: number[]
  node_ids?: number[]
} {
  const keys = mountCheckedKeys.value
  const ids = { chapter_ids: [] as number[], task_ids: [] as number[], node_ids: [] as number[] }
  for (const raw of keys) {
    const key = String(raw)
    const [type, idStr] = key.split('-')
    const id = Number(idStr)
    if (!id) continue
    if (type === 'CHAPTER') ids.chapter_ids.push(id)
    else if (type === 'TASK') ids.task_ids.push(id)
    else if (type === 'NODE') ids.node_ids.push(id)
  }
  const out: { chapter_ids?: number[]; task_ids?: number[]; node_ids?: number[] } = {}
  if (ids.chapter_ids.length) out.chapter_ids = ids.chapter_ids
  if (ids.task_ids.length) out.task_ids = ids.task_ids
  if (ids.node_ids.length) out.node_ids = ids.node_ids
  return out
}

async function confirmMount(): Promise<void> {
  if (!mountSource.value) return
  mountSaving.value = true
  try {
    const r = await K.mountPublicCourse(mountSource.value.id, {
      target: mountTarget.value,
      new_course: mountTarget.value === 'NEW'
        ? { name: mountNewName.value || undefined }
        : undefined,
      ...checkedPayload(),
    })
    ElMessage.success(
      r.already_mounted
        ? `你已挂载过这门课，已为你打开《${r.course_name}》`
        : `已复制 ${r.chapters} 个项目 / ${r.tasks} 个任务 / ${r.nodes} 个知识点 / ${r.entries} 条知识库内容`,
    )
    mountDlg.value = false
    tab.value = 'mine'
    await loadCourses()
    courseId.value = r.course_id
    await loadCourse()
  } catch (e) {
    ElMessage.error(errMsg(e))
  } finally {
    mountSaving.value = false
  }
}

// ── 提交共享 / 审核 ──────────────────────────────
async function submitCurrentCourse(): Promise<void> {
  if (!courseId.value) return
  try {
    await ElMessageBox.confirm(
      `把「${courseDetail.value?.name}」提交到公共课程库？\n\n`
      + '提交后由平台管理员审核。通过后会**复制一份**进公共库，'
      + '你自己的这门课不受影响、可以继续改。',
      '提交共享',
      { type: 'info', confirmButtonText: '提交审核', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await K.submitCourseToPublic(courseId.value)
    ElMessage.success('已提交，等待平台管理员审核')
    await loadCourse()
  } catch (e) {
    ElMessage.error(errMsg(e))
  }
}

async function doReview(c: Course, approve: boolean): Promise<void> {
  let note = ''
  if (!approve) {
    try {
      const r = await ElMessageBox.prompt(
        '驳回后提交人会看到这条理由，请写清楚该怎么改。',
        '驳回共享申请',
        { confirmButtonText: '驳回', cancelButtonText: '取消', inputPlaceholder: '例如：知识点层级与教材不一致' },
      )
      note = r.value ?? ''
    } catch {
      return
    }
  }
  try {
    await K.reviewPublicCourse(c.id, { approve, note })
    ElMessage.success(approve ? '已通过并发布到公共课程库' : '已驳回')
    await loadReviewQueue()
    if (tab.value === 'review' && !reviewQueue.value.length) {
      // 审完了就把他带回公共库看一眼结果
      await loadPublicCourses()
    }
  } catch (e) {
    ElMessage.error(errMsg(e))
  }
}

const REVIEW_LABEL: Record<string, string> = {
  NONE: '未提交',
  PENDING: '待审核',
  APPROVED: '已通过',
  REJECTED: '已驳回',
}

function onCourseCommand(command: string): void {
  if (command === 'edit') openCourseEdit()
  else if (command === 'remove') void removeCourse()
  else if (command === 'submit') void submitCurrentCourse()
}
</script>

<template>
  <div class="km">
    <PageHeader
      title="知识体系管理"
      desc="课程 → 章 → 任务 → 知识点"
    >
      <template #actions>
        <el-button
          v-if="auth.can('knowledge.node.manage')"
          data-testid="open-pack-import"
          @click="packImportOpen = true"
        >
          JSON 批量建课
        </el-button>
        <template v-if="tab === 'mine'">
          <el-dropdown trigger="click" @command="onCourseCommand">
            <el-button>课程操作</el-button>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item
                  command="edit"
                  :disabled="!canEditCurrent"
                >
                  修改课程
                </el-dropdown-item>
                <el-dropdown-item
                  v-if="canEditCurrent && !currentIsPublic"
                  command="submit"
                  :disabled="courseDetail?.review_status === 'PENDING'"
                >
                  {{
                    courseDetail?.review_status === 'PENDING'
                      ? '审核中'
                      : '提交到公共库'
                  }}
                </el-dropdown-item>
                <el-dropdown-item
                  command="remove"
                  divided
                  :disabled="!canEditCurrent"
                >
                  <span class="km__danger">删除课程</span>
                </el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
          <el-button type="primary" @click="openCourseCreate">
            新建课程
          </el-button>
        </template>
      </template>
    </PageHeader>

    <PackImportDrawer v-model="packImportOpen" @imported="onPackImported" />

    <div class="km__bar">
      <el-radio-group
        :model-value="tab"
        size="small"
        @update:model-value="switchTab($event as 'mine' | 'public' | 'review')"
      >
        <el-radio-button value="mine">我的课程</el-radio-button>
        <el-radio-button value="public">公共课程库</el-radio-button>
        <el-radio-button v-if="isAdmin" value="review">
          待审核{{ reviewQueue.length ? `（${reviewQueue.length}）` : '' }}
        </el-radio-button>
      </el-radio-group>
      <el-select
        v-if="tab === 'mine'"
        v-model="courseId"
        placeholder="选择课程"
        style="width: 220px"
        filterable
      >
        <el-option
          v-for="c in courses"
          :key="c.id"
          :label="`${c.name}（${c.code}）`"
          :value="c.id"
        />
      </el-select>
      <div class="sp" />
      <RouterLink :to="{ name: 'SyllabusManage' }" class="zf-link">
        考纲设置
      </RouterLink>
    </div>

    <el-alert
      v-if="error"
      type="error"
      :closable="false"
      show-icon
      :title="error"
    />

    <!-- ── 课程级提示：编码被锁 / 不能删 ── -->
    <el-alert
      v-if="tab === 'mine' && courseLocked"
      type="info"
      :closable="false"
      show-icon
    >
      <template #title>
        课程「{{ courseDetail?.name }}」下已有
        {{ courseRefs.map((r) => `${r.label} ${r.count}`).join('、') }}
      </template>
      <p class="km__note">
        因此<strong>课程编码不可修改</strong>、<strong>课程不可删除</strong>——
        章 / 任务 / 知识点的编码都以前缀
        <span class="zf-mono">{{ courseDetail?.code }}</span> 生成。
        不想再使用请把状态改为「归档」。
      </p>
    </el-alert>

    <template v-if="tab === 'mine'">
    <!-- ★ 空状态引导（批次 B · D6）。
         教师账号一开始就是干净的（没有课、没有知识点、没有题），
         而「组卷要先有知识点」—— 不引导的话他会以为系统坏了。 -->
    <el-alert
      v-if="!loading && !courses.length"
      type="warning"
      :closable="false"
      show-icon
      title="你的知识库还是空的"
    >
      <p class="km__note">
        课程、项目、任务、知识点都要你自己建，或者从<strong>公共课程库</strong>
        挂载一门现成的（会复制一份到你名下，公共库后续更新不会自动同步）。
        组卷、个性化练习、学情统计都按知识点取数，<strong>没有课程就组不了卷</strong>。
      </p>
      <div class="zf-row" style="margin-top: 8px">
        <el-button type="primary" size="small" @click="switchTab('public')">
          从公共课程库挂载
        </el-button>
        <el-button size="small" @click="openCourseCreate">自己新建一门</el-button>
      </div>
    </el-alert>

    <!-- 当前课程是公共库课程时的只读提示 -->
    <el-alert
      v-if="currentIsPublic && !canEditCurrent"
      type="info"
      :closable="false"
      show-icon
      title="这是公共课程库里的课程，只读"
    >
      <p class="km__note">
        要改结构请先挂载到自己的课程：进「公共课程库」→ 找到这门课 → 挂载。
        挂载会复制一份完整的树（含知识库内容）到你名下。
      </p>
    </el-alert>

    <div class="km__body">
      <!-- ══════════ 左：树 ══════════ -->
      <section class="zf-card km__tree">
        <div class="zf-card__head">
          <h2 class="zf-card__title">结构</h2>
          <div class="zf-row">
            <el-button size="small" @click="openChapterCreate">新建章</el-button>
            <el-button size="small" :disabled="!courseId" @click="openTaskCreate()">
              新建任务
            </el-button>
            <el-button
              size="small"
              :disabled="!selected || selected.type === 'NODE'"
              @click="openNodeCreate(selected?.type === 'TASK'
                ? selected.id : undefined)"
            >
              新建知识点
            </el-button>
            <el-button size="small" @click="loadCourse">刷新</el-button>
          </div>
        </div>
        <div v-loading="loading" class="zf-card__body km__treebody">
          <el-tree
            v-if="treeData.length"
            :data="treeData"
            node-key="key"
            :props="{ label: 'name', children: 'children' }"
            default-expand-all
            highlight-current
            :expand-on-click-node="false"
            @node-click="onNodeClick"
          >
            <template #default="{ data }">
              <span class="km__node">
                <el-tag
                  size="small"
                  :type="data.type === 'CHAPTER' ? 'info'
                    : data.type === 'TASK' ? 'success' : 'warning'"
                  effect="plain"
                >
                  {{ data.type === 'CHAPTER' ? '章'
                    : data.type === 'TASK' ? '任务' : '知识点' }}
                </el-tag>
                <span class="km__nodename">{{ data.name }}</span>
                <span class="zf-mono zf-dim km__code">{{ data.code }}</span>
                <span
                  v-if="data.type === 'NODE'"
                  class="zf-dim km__entry"
                >知识库 {{ data.data.entry_count ?? 0 }}</span>
                <!-- 个性标签（批次 C）：一眼看出哪些考点标过，不用逐个点开 -->
                <el-tag
                  v-for="t in (data.data.tags ?? [])"
                  :key="t.id"
                  size="small"
                  effect="plain"
                  class="km__tag"
                  :style="t.color ? { color: t.color, borderColor: t.color } : {}"
                >{{ t.name }}</el-tag>
              </span>
            </template>
          </el-tree>
          <EmptyState v-else-if="!loading" text="这门课还没有章。点「新建章」开始。" />
        </div>
      </section>

      <!-- ══════════ 右：详情 + 知识库条目 ══════════ -->
      <div class="km__side">
      <section class="zf-card km__detail">
        <div class="zf-card__head">
          <h2 class="zf-card__title">
            <template v-if="selected">{{ selected.name }}</template>
            <template v-else>未选择</template>
          </h2>
          <div class="zf-row">
            <el-button
              v-if="selected?.type === 'NODE'"
              size="small"
              @click="openNodeEdit"
            >
              编辑 / 移动
            </el-button>
            <el-button
              v-if="selected?.type === 'NODE'"
              size="small"
              type="danger"
              plain
              @click="removeNode"
            >
              删除
            </el-button>
            <el-button
              v-if="selected?.type === 'CHAPTER'"
              size="small"
              @click="openTaskCreate(selected.id)"
            >
              在本章建任务
            </el-button>
            <el-button
              v-if="selected?.type === 'TASK'"
              size="small"
              @click="openNodeCreate(selected.id)"
            >
              在任务下建知识点
            </el-button>
          </div>
        </div>

        <div class="zf-card__body">
          <EmptyState v-if="!selected" text="在左侧选一个章 / 任务 / 知识点" />

          <template v-else>
            <div class="zf-kv">
              <span class="zf-kv__k">编码</span>
              <span class="zf-kv__v"><span class="zf-mono">{{ selected.code }}</span></span>
            </div>
            <div class="zf-kv">
              <span class="zf-kv__k">层级</span>
              <span class="zf-kv__v">{{ selected.type }}</span>
            </div>

            <!-- 章 -->
            <template v-if="selected.type === 'CHAPTER'">
              <div class="zf-kv">
                <span class="zf-kv__k">章号</span>
                <span class="zf-kv__v">{{ selected.data.seq }}</span>
              </div>
              <div class="zf-kv">
                <span class="zf-kv__k">篇</span>
                <span class="zf-kv__v">
                  {{ selected.data.part_name || '（未设）' }}
                  <span v-if="selected.data.part_seq" class="zf-dim">
                    · 第 {{ selected.data.part_seq }} 篇
                  </span>
                </span>
              </div>
              <div class="zf-kv">
                <span class="zf-kv__k">任务数</span>
                <span class="zf-kv__v">{{ selected.children?.length ?? 0 }}</span>
              </div>
            </template>

            <!-- 任务 -->
            <template v-if="selected.type === 'TASK'">
              <div class="zf-kv">
                <span class="zf-kv__k">章内序号</span>
                <span class="zf-kv__v">{{ selected.data.seq }}</span>
              </div>
              <div class="zf-kv">
                <span class="zf-kv__k">实训任务</span>
                <span class="zf-kv__v">
                  {{ selected.data.is_practical ? '是' : '否' }}
                </span>
              </div>
              <div class="zf-kv">
                <span class="zf-kv__k">知识点数</span>
                <span class="zf-kv__v">{{ selected.children?.length ?? 0 }}</span>
              </div>
            </template>

            <!-- 知识点 -->
            <template v-if="selected.type === 'NODE'">
              <div class="zf-kv">
                <span class="zf-kv__k">教材序号</span>
                <span class="zf-kv__v">{{ nodeDetail?.seq_in_task ?? '—' }}</span>
              </div>
              <div class="zf-kv">
                <span class="zf-kv__k">考纲权重</span>
                <span class="zf-kv__v">{{ nodeDetail?.exam_weight ?? '—' }}</span>
              </div>
              <div class="zf-kv">
                <span class="zf-kv__k">状态</span>
                <span class="zf-kv__v">{{ nodeDetail?.status ?? '—' }}</span>
              </div>

              <el-alert
                v-if="nodeRefs.length"
                type="warning"
                :closable="false"
                show-icon
                class="km__refs"
              >
                <template #title>
                  已被引用，不能删除：{{
                    nodeRefs.map((r) => `${r.label} ${r.count}`).join('、')
                  }}
                </template>
                <p v-for="r in nodeRefs" :key="r.kind" class="km__note">
                  · {{ r.label }} {{ r.count }}
                  <span v-if="r.hint" class="zf-dim">—— {{ r.hint }}</span>
                </p>
              </el-alert>

              <el-alert
                v-else-if="nodeDetail"
                type="success"
                :closable="false"
                show-icon
                title="没有引用，可以删除"
                class="km__refs"
              />

              <p v-if="nodeSoftRefs.length" class="zf-dim km__note">
                删除时会顺带清理：{{
                  nodeSoftRefs.map((r) => `${r.label} ${r.count}`).join('、')
                }}
              </p>

              <p class="zf-dim km__note">
                移动知识点到别的任务时，<strong>编码不会重算</strong>——
                编码是稳定标识（题目引用它、老师教案上写着它），
                不是位置描述。
              </p>

              <!-- 个性标签（批次 C）：老师自己的分类，组卷时可按它筛题 -->
              <NodeTagPanel
                :node-id="selected.id"
                :node-name="selected.name"
              />

              <NodeOpsPanel
                :node-id="selected.id"
                :node-name="selected.name"
                :siblings="siblingNodes"
                @changed="reloadAfterNodeOps"
              />
            </template>
          </template>
        </div>
      </section>

      <!-- ★ 知识点下的知识卡（2026-12-01 收口为一套编辑器）
           ★★ 曾经并列两套（六段结构化 / 旧版单段），判据各写一遍：
             旧版允许改「有题」知识点下的卡、结构化版不允许；旧版没有依据块。
             老师在哪一页点，规则就不一样，而这类分叉不会报错。
             现在只有 `KnowledgeEntryEditor`：单段正文 + 多块对照。 -->
      <template v-if="selected?.type === 'NODE'">
        <KnowledgeEntryEditor
          :node-id="selected.id"
          :nodes="allNodes"
          @changed="reloadAfterEntryChange"
        />
      </template>
      </div>
    </div>
    </template>

    <!-- ══════════ 公共课程库 ══════════ -->
    <section v-else-if="tab === 'public'" class="zf-card km__public">
      <div class="zf-card__head">
        <h2 class="zf-card__title">公共课程库</h2>
        <div class="zf-row">
          <span class="zf-muted km__entry">
            只读资源。挂载会<b>复制</b>一份完整的树到你名下，含知识库内容。
          </span>
          <el-button size="small" @click="loadPublicCourses">刷新</el-button>
        </div>
      </div>

      <el-skeleton v-if="publicLoading" :rows="4" animated />
      <EmptyState v-else-if="!publicCourses.length" text="公共课程库还是空的：平台管理员审核通过的课程会出现在这里" />
      <div v-else class="km__plist">
        <div v-for="c in publicCourses" :key="c.id" class="km__prow">
          <div class="km__pmain">
            <div class="km__pname">
              {{ c.name }}
              <span class="zf-mono km__pcode">{{ c.code }}</span>
            </div>
            <!-- ★ 字段名是 `chapters / tasks / nodes`（后端 `_course_counts()`
                 现算的），不是 `chapter_count`。别做 `?? chapter_count` 的
                 双写兜底 —— 那样字段名漂了也不会有人发现，界面只是显示 0。 -->
            <div class="zf-muted km__entry">
              项目 {{ c.chapters ?? 0 }} ·
              任务 {{ c.tasks ?? 0 }} ·
              知识点 {{ c.nodes ?? 0 }}
              <template v-if="c.creator_name"> · 维护：{{ c.creator_name }}</template>
            </div>
          </div>
          <el-button type="primary" size="small" @click="openMount(c)">
            挂载到我的课程
          </el-button>
        </div>
      </div>
    </section>

    <!-- ══════════ 待审核（管理员）══════════ -->
    <section v-else-if="tab === 'review'" class="zf-card km__public">
      <div class="zf-card__head">
        <h2 class="zf-card__title">待审核的共享课程</h2>
        <div class="zf-row">
          <el-button size="small" @click="loadReviewQueue">刷新</el-button>
        </div>
      </div>

      <el-skeleton v-if="reviewLoading" :rows="3" animated />
      <EmptyState v-else-if="!reviewQueue.length" text="没有待审核的课程" />
      <div v-else class="km__plist">
        <div v-for="c in reviewQueue" :key="c.id" class="km__prow">
          <div class="km__pmain">
            <div class="km__pname">
              {{ c.name }}
              <span class="zf-mono km__pcode">{{ c.code }}</span>
              <el-tag size="small" type="warning">{{ REVIEW_LABEL[c.review_status ?? 'NONE'] }}</el-tag>
            </div>
            <div class="zf-muted km__entry">
              提交人：{{ c.creator_name || '—' }} ·
              项目 {{ c.chapters ?? 0 }} / 任务 {{ c.tasks ?? 0 }} / 知识点 {{ c.nodes ?? 0 }}
            </div>
          </div>
          <div class="zf-row">
            <el-button type="primary" size="small" @click="doReview(c, true)">
              通过
            </el-button>
            <el-button size="small" @click="doReview(c, false)">驳回</el-button>
          </div>
        </div>
      </div>
    </section>

    <!-- ══════════ 挂载弹窗 ══════════ -->
    <el-dialog v-model="mountDlg" title="挂载公共课程" width="620px">
      <p class="zf-muted km__note">
        把 <strong>{{ mountSource?.name }}</strong> 的部分或全部层级
        <strong>复制</strong>到你的课程里。公共库后续更新不会自动同步。
      </p>

      <el-form label-width="90px" style="margin-top: 12px">
        <el-form-item label="挂到哪">
          <el-radio-group v-model="mountTarget">
            <el-radio value="NEW">新建一门课程</el-radio>
            <el-radio :value="courseId ?? -1" :disabled="!courses.length">
              已有课程
            </el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item v-if="mountTarget === 'NEW'" label="课程名">
          <el-input v-model="mountNewName" placeholder="留空则用「原名（我的）」" />
        </el-form-item>
        <el-form-item v-else label="目标课程">
          <el-select v-model="mountTarget" placeholder="选择课程" filterable style="width: 100%">
            <el-option
              v-for="c in courses"
              :key="c.id"
              :label="`${c.name}（${c.code}）`"
              :value="c.id"
            />
          </el-select>
        </el-form-item>
      </el-form>

      <div class="km__mounthead">
        <span><strong>复制哪些层级</strong></span>
        <div class="zf-row">
          <span class="zf-muted km__entry">不勾 = 整门课</span>
          <el-button size="small" text @click="checkAllMount">全选</el-button>
          <el-button size="small" text @click="mountCheckedKeys = []">清空</el-button>
        </div>
      </div>

      <el-skeleton v-if="mountLoading" :rows="4" animated />
      <div v-else class="km__mounttree">
        <el-tree
          :data="mountTree"
          node-key="key"
          show-checkbox
          default-expand-all
          :props="{ label: 'label', children: 'children' }"
          :default-checked-keys="mountCheckedKeys"
          @check="onMountCheck"
        />
      </div>

      <template #footer>
        <el-button @click="mountDlg = false">取消</el-button>
        <el-button type="primary" :loading="mountSaving" @click="confirmMount">
          开始复制
        </el-button>
      </template>
    </el-dialog>

    <!-- ══════════ 课程表单 ══════════ -->
    <el-dialog
      v-model="courseDlg"
      :title="courseMode === 'create' ? '新建课程' : '修改课程'"
      width="460px"
    >
      <el-form label-width="88px">
        <el-form-item label="课程名" required>
          <el-input v-model="courseForm.name" placeholder="机械基础" />
        </el-form-item>
        <el-form-item label="课程编码" required>
          <el-input
            v-model="courseForm.code"
            placeholder="JXJC"
            :disabled="courseMode === 'edit' && courseLocked"
          />
          <div class="km__fieldnote">
            <template v-if="courseMode === 'edit' && courseLocked">
              已有下级数据，<strong>编码已锁定</strong>（改它会让整棵树错位）。
            </template>
            <template v-else>
              全部章 / 任务 / 知识点编码以此为前缀，确定后尽量别改。
            </template>
          </div>
        </el-form-item>
        <el-form-item label="总课时">
          <el-input-number
            v-model="courseForm.total_hours"
            :min="0"
            :max="2000"
          />
        </el-form-item>
        <el-form-item label="排序">
          <el-input-number v-model="courseForm.sort_order" :min="0" />
        </el-form-item>
        <!-- ★ 新建时没有「状态」：新课程恒为「启用」（后端写死）。
             一门还没有任何章 / 题 / 卷的课程无从「归档下线」，
             留着这个下拉等于给老师一个选了也不生效的控件。 -->
        <el-form-item v-if="courseMode === 'edit'" label="状态">
          <el-select v-model="courseForm.status" style="width: 100%">
            <el-option label="启用" value="ACTIVE" />
            <el-option label="归档" value="ARCHIVED" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="courseDlg = false">取消</el-button>
        <el-button type="primary" :loading="courseSaving" @click="saveCourse">
          保存
        </el-button>
      </template>
    </el-dialog>

    <!-- ══════════ 新建章 ══════════ -->
    <el-dialog v-model="chapterDlg" title="新建章" width="420px">
      <el-form label-width="88px">
        <el-form-item label="章号" required>
          <el-input-number v-model="chapterForm.seq" :min="1" :max="99" />
        </el-form-item>
        <el-form-item label="章名" required>
          <el-input v-model="chapterForm.name" placeholder="第1章 金属材料" />
        </el-form-item>
        <el-form-item label="篇号">
          <el-input-number
            v-model="chapterForm.part_seq"
            :min="1"
            :max="99"
            placeholder="可空"
          />
        </el-form-item>
        <el-form-item label="篇名">
          <el-input v-model="chapterForm.part_name" placeholder="可空" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="chapterDlg = false">取消</el-button>
        <el-button type="primary" :loading="chapterSaving" @click="saveChapter">
          创建
        </el-button>
      </template>
    </el-dialog>

    <!-- ══════════ 新建任务 ══════════ -->
    <el-dialog v-model="taskDlg" title="新建任务" width="420px">
      <el-form label-width="88px">
        <el-form-item label="所属章" required>
          <el-select v-model="taskForm.chapter_id" style="width: 100%">
            <el-option
              v-for="c in allChapters"
              :key="c.id"
              :label="c.label"
              :value="c.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="章内序号" required>
          <el-input-number v-model="taskForm.seq" :min="1" :max="99" />
        </el-form-item>
        <el-form-item label="任务名" required>
          <el-input v-model="taskForm.name" placeholder="任务1 认识金属材料" />
        </el-form-item>
        <el-form-item label="实训">
          <el-switch v-model="taskForm.is_practical" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="taskDlg = false">取消</el-button>
        <el-button type="primary" :loading="taskSaving" @click="saveTask">
          创建
        </el-button>
      </template>
    </el-dialog>

    <!-- ══════════ 知识点表单 ══════════ -->
    <el-dialog
      v-model="nodeDlg"
      :title="nodeMode === 'create' ? '新建知识点' : '编辑 / 移动知识点'"
      width="480px"
    >
      <el-form label-width="96px">
        <el-form-item :label="nodeMode === 'create' ? '所属任务' : '移到任务'" required>
          <el-select v-model="nodeForm.task_id" style="width: 100%" filterable>
            <el-option
              v-for="t in allTasks"
              :key="t.id"
              :label="`${t.chapterName} / ${t.label}`"
              :value="t.id"
            />
          </el-select>
          <div v-if="nodeMode === 'edit'" class="km__fieldnote">
            换任务 = 移动（可跨章、跨课程）。<strong>编码不变。</strong>
          </div>
        </el-form-item>
        <el-form-item label="名称" required>
          <el-input v-model="nodeForm.name" placeholder="金属材料的力学性能" />
        </el-form-item>
        <el-form-item label="教材序号">
          <el-input-number
            v-model="nodeForm.seq_in_task"
            :min="1"
            :max="99"
          />
        </el-form-item>
        <el-form-item label="考纲权重">
          <el-input-number
            v-model="nodeForm.exam_weight"
            :min="0"
            :max="9.99"
            :step="0.5"
          />
        </el-form-item>
        <template v-if="nodeMode === 'edit'">
          <el-form-item label="排序">
            <el-input-number v-model="nodeForm.sort_order" :min="0" />
          </el-form-item>
          <el-form-item label="状态">
            <el-select v-model="nodeForm.status" style="width: 100%">
              <el-option label="启用" value="ACTIVE" />
              <el-option label="已归档/已并入" value="ARCHIVED" />
            </el-select>
          </el-form-item>
          <el-form-item label="废弃">
            <el-switch v-model="nodeForm.deprecated" />
            <span class="zf-dim km__inline">
              考纲已删、不再参与组卷。与「状态=ARCHIVED」不同：
              废弃保留历史引用，归档表示已并入别处。
            </span>
          </el-form-item>
        </template>
      </el-form>
      <template #footer>
        <el-button @click="nodeDlg = false">取消</el-button>
        <el-button type="primary" :loading="nodeSaving" @click="saveNode">
          保存
        </el-button>
      </template>
    </el-dialog>

    <!-- ══════════ 引用清单 ══════════ -->
    <el-dialog v-model="refsDlg" :title="refsTitle" width="560px">
      <el-table :data="refsRows" size="small" border>
        <el-table-column prop="label" label="类型" width="110" />
        <el-table-column prop="count" label="数量" width="80" align="right" />
        <el-table-column label="示例">
          <template #default="{ row }">
            <span v-if="row.samples?.length" class="zf-dim">
              {{ row.samples.join('；') }}
            </span>
            <span v-else class="zf-dim">—</span>
          </template>
        </el-table-column>
      </el-table>
      <div class="km__refsnote">
        <p v-for="r in refsRows" :key="r.kind" class="zf-muted km__note">
          <strong>{{ r.label }}</strong>
          <span v-if="r.hint">：{{ r.hint }}</span>
        </p>
      </div>
      <template #footer>
        <el-button type="primary" @click="refsDlg = false">知道了</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.km {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-4);
}

.km__bar {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  flex-wrap: wrap;
}

.km__danger {
  color: var(--zf-danger);
}

.km__body {
  display: grid;
  grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr);
  gap: var(--zf-space-4);
  align-items: start;
}

.km__side {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-4);
  min-width: 0;
}

.km__treebody {
  max-height: 62vh;
  overflow: auto;
}

.km__node {
  display: inline-flex;
  align-items: center;
  gap: var(--zf-space-2);
  font-size: var(--zf-text-sm);
  max-width: 100%;
}

.km__nodename {
  color: var(--zf-text-primary);
}

.km__code {
  font-size: var(--zf-text-xs);
}

.km__entry {
  font-size: var(--zf-text-xs);
}

.km__tag {
  margin-left: 4px;
  transform: scale(0.86);
  transform-origin: left center;
}

.km__note {
  margin: var(--zf-space-1) 0 0;
  font-size: var(--zf-text-xs);
  line-height: var(--zf-leading-loose);
}

.km__refs {
  margin: var(--zf-space-3) 0;
}

.km__refsnote {
  margin-top: var(--zf-space-3);
}

.km__fieldnote {
  margin-top: 2px;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary, var(--zf-text-secondary));
  line-height: var(--zf-leading-loose);
}

.km__inline {
  margin-left: var(--zf-space-2);
  font-size: var(--zf-text-xs);
}

/* ── 公共课程库 / 待审核（批次 B）── */
.km__public {
  margin-top: var(--zf-space-3);
}

.km__plist {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
}

.km__prow {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-3);
  padding: var(--zf-space-3);
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-md);
}

.km__pmain {
  min-width: 0;
}

.km__pname {
  font-weight: 600;
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
}

.km__pcode {
  font-weight: 400;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}

.km__mounthead {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin: var(--zf-space-3) 0 var(--zf-space-2);
}

.km__mounttree {
  max-height: 340px;
  overflow: auto;
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-md);
  padding: var(--zf-space-2);
}

@media (max-width: 1100px) {
  .km__body {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
