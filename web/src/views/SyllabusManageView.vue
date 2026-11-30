<script setup lang="ts">
/**
 * 考纲设置页（知识体系升级 · 一个考纲 = 一个标签）。
 *
 * ★★ 三栏布局的含义是「选哪份名单 → 勾哪些知识点 → 保存生效」：
 *     左：考纲列表（预置只读 / 我的副本可改）
 *     中：成员配置（切课程、展开章-任务-知识点树、勾选）
 *     右：已选成员（按课程分组、可移除、显示总数）
 *
 * ★ 保存一步完成「存名单 + 写标签」，没有第二步「同步标签」按钮 ——
 *   因为组卷读的就是同一份 KnowledgeNodeTag，两步会留下中间不一致态。
 */
import { ElMessage, ElMessageBox } from 'element-plus'
import type { TreeInstance } from 'element-plus'
import { computed, nextTick, onMounted, ref, watch } from 'vue'

import {
  copySyllabus, deleteSyllabus, getSyllabusMembers,
  listCourses, listSyllabi, renameChapter, renameTask,
  saveSyllabusMembers, updateSyllabus,
  type CourseTree, type ExamSyllabus, type SyllabusGroups,
} from '@/api/knowledge'
import { flattenNodes, getCourseTree } from '@/api/knowledge'
import type { Course, TreeNode } from '@/api/knowledge'

/** el-tree 用的节点：补齐 level 字段，便于「改名」按钮区分章/任务。 */
type TreeData = TreeNode & { children?: TreeData[] }

const loading = ref(false)
const saving = ref(false)
const groups = ref<SyllabusGroups>({ presets: [], copies: [] })
const selectedId = ref<number | null>(null)
const selected = ref<ExamSyllabus | null>(null)
const readOnly = ref(false)
/** 后端返回的成员 id（单独存，避免污染 ExamSyllabus 类型） */
const memberIds = ref<number[]>([])

// 成员配置
const courses = ref<Course[]>([])
const courseId = ref<number | null>(null)
const tree = ref<TreeData[]>([])
const rawTree = ref<CourseTree | null>(null)
const treeRef = ref<TreeInstance | null>(null)
const picked = ref<number[]>([])
/** 跨课程累积的成员：{ courseId: nodeIds }，切课程不清空 */
const pickedByCourse = ref<Record<number, number[]>>({})

const allCourses = computed(() => courses.value)
const currentSyllabus = computed(() => selected.value)
const pickedCount = computed(() =>
  Object.values(pickedByCourse.value).reduce((n, ids) => n + ids.length, 0))

onMounted(async () => {
  await loadCourses()
  await loadSyllabi()
})

async function loadCourses(): Promise<void> {
  try {
    const paged = await listCourses()
    courses.value = paged.items
    if (!courseId.value && courses.value.length) {
      courseId.value = courses.value[0].id
    }
  } catch {
    courses.value = []
  }
}

async function loadSyllabi(): Promise<void> {
  loading.value = true
  try {
    groups.value = await listSyllabi()
    // 默认选中第一个副本；没有副本则选第一个预置（只读预览）。
    const first = groups.value.copies[0] ?? groups.value.presets[0]
    if (first) {
      await selectSyllabus(first.id)
    }
  } finally {
    loading.value = false
  }
}

async function selectSyllabus(id: number): Promise<void> {
  selectedId.value = id
  try {
    const detail = await getSyllabusMembers(id)
    selected.value = (
      groups.value.copies.find((s) => s.id === id)
      ?? groups.value.presets.find((s) => s.id === id)
    ) ?? null
    memberIds.value = detail.node_ids
    readOnly.value = detail.readonly
    // 后端只返回 node_id，前端按当前课程树反推 course 分组。
    await loadTreeForCourse()
    distributeMembers(detail.node_ids)
  } catch {
    selected.value = null
  }
}

/** 把成员 id 按节点所属课程摊到 pickedByCourse。
 * ★ 预置考纲可能跨多课程，当前只加载了一门课的树 ——
 *   未在当前树里的成员先放进一个「其它课程」桶，不丢。 */
function distributeMembers(nodeIds: number[]): void {
  const flat = flattenNodes(rawTree.value)
  const inTree = new Set(flat.map((n) => n.id))
  const bucket: Record<number, number[]> = {}
  for (const nid of nodeIds) {
    if (inTree.has(nid) && courseId.value) {
      (bucket[courseId.value] ??= []).push(nid)
    } else {
      (bucket[0] ??= []).push(nid)
    }
  }
  pickedByCourse.value = bucket
  picked.value = courseId.value ? (bucket[courseId.value] ?? []) : []
  void nextTick(() => {
    treeRef.value?.setCheckedKeys(picked.value, false)
  })
}

async function loadTreeForCourse(): Promise<void> {
  if (!courseId.value) { tree.value = []; rawTree.value = null; return }
  try {
    const ct = await getCourseTree(courseId.value)
    rawTree.value = ct
    // ★ CourseTree 是 { parts:[{chapters:[{children:tasks}]}] }，
    //   el-tree 要的是扁平 children 数组。展开「篇」这一层，章作顶层。
    tree.value = ct.parts.flatMap((part) =>
      part.chapters.map((ch) => ({
        ...(ch as unknown as TreeNode),
        level: 'CHAPTER',
        children: (ch.children ?? []).map((t) => ({
          ...(t as unknown as TreeNode),
          level: 'TASK',
          children: (t.children ?? []).map((n) => ({
            ...(n as unknown as TreeNode), level: 'NODE',
          })),
        })),
      })),
    )
  } catch {
    tree.value = []
    rawTree.value = null
  }
}

function removeMember(nid: number): void {
  picked.value = picked.value.filter((x) => x !== nid)
  void nextTick(() => treeRef.value?.setCheckedKeys(picked.value, false))
}

/** 树勾选变化时收集 NODE 级 id（章/任务被勾会连带子节点，这里取实际叶子）。 */
function onTreeCheck(): void {
  if (!treeRef.value || !courseId.value) return
  const flat = flattenNodes(rawTree.value)
  const nodeIds = new Set(flat.map((n) => n.id))
  const checked = treeRef.value.getCheckedKeys(false).filter((k) => nodeIds.has(Number(k)))
  picked.value = checked.map(Number)
}

watch(courseId, async () => {
  // 切课程前把当前勾选存回桶里（不写后端，等「保存并同步」统一提交）。
  if (courseId.value) pickedByCourse.value[courseId.value] = [...picked.value]
  await loadTreeForCourse()
  const nextId = courseId.value
  picked.value = nextId ? (pickedByCourse.value[nextId] ?? []) : []
  void nextTick(() => treeRef.value?.setCheckedKeys(picked.value, false))
})

async function onCopy(id: number): Promise<void> {
  const res = await copySyllabus(id)
  await loadSyllabi()
  await selectSyllabus(res.id)
  ElMessage.success(res.idempotent
    ? '你已经复制过这份考纲，已定位到原来的副本'
    : '已复制，现在可以配置自己的成员了')
}

async function onSave(): Promise<void> {
  if (!selected.value || readOnly.value) return
  saving.value = true
  try {
    // 合并所有课程的成员；桶 0 是「当前树之外的历史成员」，原样保留。
    const merged: number[] = []
    for (const [cid, ids] of Object.entries(pickedByCourse.value)) {
      if (Number(cid) === 0) { merged.push(...ids); continue }
      if (Number(cid) === courseId.value) { merged.push(...picked.value) }
      else { merged.push(...ids) }
    }
    const res = await saveSyllabusMembers(selected.value.id, merged)
    ElMessage.success(`已同步 ${res.saved} 个知识点到「${selected.value.name}」`)
    await loadSyllabi()
  } finally {
    saving.value = false
  }
}

async function onRename(): Promise<void> {
  if (!selected.value || readOnly.value) return
  try {
    const { value } = await ElMessageBox.prompt('输入新的考纲名称', '改名', {
      inputValue: selected.value.name,
    })
    if (!value?.trim()) return
    await updateSyllabus(selected.value.id, { name: value.trim() })
    ElMessage.success('已改名')
    await loadSyllabi()
    await selectSyllabus(selected.value.id)
  } catch { /* 用户取消 */ }
}

async function onToggleStatus(): Promise<void> {
  if (!selected.value || readOnly.value) return
  const next = selected.value.status === 'PUBLISHED' ? 'DRAFT' : 'PUBLISHED'
  await updateSyllabus(selected.value.id, { status: next })
  ElMessage.success(next === 'PUBLISHED' ? '已发布，组卷下拉可选' : '已转草稿，组卷下拉不可见')
  await loadSyllabi()
  await selectSyllabus(selected.value.id)
}

async function onDelete(): Promise<void> {
  if (!selected.value || readOnly.value) return
  try {
    await ElMessageBox.confirm(
      `删除「${selected.value.name}」会移除它所有知识点的这个标记，历史试卷不受影响。确定吗？`,
      '删除考纲', { type: 'warning' },
    )
    await deleteSyllabus(selected.value.id)
    ElMessage.success('已删除考纲')
    selectedId.value = null
    await loadSyllabi()
  } catch { /* 用户取消 */ }
}

/** 章/任务改名：知识体系的编辑入口（原来只能建不能改）。 */
async function onRenameNode(node: TreeNode): Promise<void> {
  try {
    const { value } = await ElMessageBox.prompt(
      `当前名称：${node.name}`, `修改${node.level === 'CHAPTER' ? '章' : '任务'}名称`,
      { inputValue: node.name },
    )
    if (!value?.trim()) return
    if (node.level === 'CHAPTER') await renameChapter(node.id, value.trim())
    else await renameTask(node.id, value.trim())
    ElMessage.success('名称已更新（编码与序号未变）')
    await loadTreeForCourse()
  } catch { /* 用户取消 */ }
}
</script>

<template>
  <div class="syl">
    <div class="syl__head">
      <div>
        <h1 class="syl__title">考纲设置</h1>
        <p class="zf-muted syl__sub">
          一份考纲 = 一份知识点名单 = 一个组卷标签。预置考纲只读，复制成自己的副本后才能配置成员。
        </p>
      </div>
      <div class="zf-row">
        <RouterLink :to="{ name: 'KnowledgeManage' }" class="zf-link">返回知识体系管理</RouterLink>
      </div>
    </div>

    <div v-loading="loading" class="syl__grid">
      <!-- 左栏：考纲列表 -->
      <aside class="syl__col syl__col--left">
        <div class="syl__col-head">预置考纲 <span class="zf-dim">只读</span></div>
        <div
          v-for="s in groups.presets" :key="s.id"
          class="syl__item" :class="{ 'is-active': selectedId === s.id }"
          @click="selectSyllabus(s.id)"
        >
          <span class="syl__dot" :style="{ background: s.color || '#1F618D' }" />
          <span class="syl__item-name">{{ s.name }}</span>
          <span class="syl__badge">预置</span>
          <button class="syl__mini" title="复制成我的副本" @click.stop="onCopy(s.id)">复制</button>
        </div>

        <div class="syl__col-head syl__col-head--gap">我的副本</div>
        <div
          v-for="s in groups.copies" :key="s.id"
          class="syl__item" :class="{ 'is-active': selectedId === s.id }"
          @click="selectSyllabus(s.id)"
        >
          <span class="syl__dot" :style="{ background: s.color || '#1E8449' }" />
          <span class="syl__item-name">{{ s.name }}</span>
          <span class="syl__badge syl__badge--soft">{{ s.status === 'PUBLISHED' ? '已发布' : '草稿' }}</span>
        </div>
        <div v-if="!groups.copies.length" class="syl__empty">还没有副本，点上方「复制」创建</div>
      </aside>

      <!-- 中栏：成员配置 -->
      <section class="syl__col syl__col--mid">
        <template v-if="currentSyllabus">
          <div class="syl__col-head">
            成员配置 · {{ currentSyllabus.name }}
            <span v-if="readOnly" class="syl__readonly">只读预览，请复制后配置</span>
          </div>
          <div class="syl__toolbar">
            <el-select v-model="courseId" placeholder="选择课程" size="small" filterable style="width: 220px">
              <el-option v-for="c in allCourses" :key="c.id" :label="c.name" :value="c.id" />
            </el-select>
            <span class="zf-dim" style="font-size: var(--zf-text-xs)">
              切换课程继续勾选，已选成员不会清空
            </span>
          </div>
          <el-tree
            ref="treeRef"
            :data="tree" node-key="id" show-checkbox
            :props="{ label: 'name', children: 'children' }"
            :check-strictly="false"
            @check="onTreeCheck"
            class="syl__tree"
          >
            <template #default="{ node, data }">
              <span class="syl__tree-node">
                <span>{{ node.label }}</span>
                <button
                  v-if="data.level === 'CHAPTER' || data.level === 'TASK'"
                  class="syl__mini" title="改名（编码/序号不变）"
                  @click.stop="onRenameNode(data)"
                >改名</button>
              </span>
            </template>
          </el-tree>
        </template>
        <div v-else class="syl__empty">请从左栏选一份考纲</div>
      </section>

      <!-- 右栏：已选成员 -->
      <aside class="syl__col syl__col--right">
        <div class="syl__col-head">已选成员 <span class="syl__count">{{ pickedCount }}</span></div>
        <div class="syl__members">
          <div v-for="ids in pickedByCourse" :key="ids[0] ?? 0" class="syl__member-group">
            <div v-for="nid in ids" :key="nid" class="syl__member">
              <span>#{{ nid }}</span>
              <button
                class="syl__mini" title="移除"
                @click="removeMember(nid)"
              >×</button>
            </div>
          </div>
          <div v-if="!pickedCount" class="syl__empty">还没有选成员</div>
        </div>
        <div v-if="currentSyllabus" class="syl__actions">
          <button class="zf-btn zf-btn--primary" :disabled="readOnly || saving" @click="onSave">
            {{ saving ? '同步中…' : '保存并同步' }}
          </button>
          <template v-if="currentSyllabus && !readOnly">
            <button class="zf-btn" @click="onRename">改名</button>
            <button class="zf-btn" @click="onToggleStatus">
              {{ currentSyllabus.status === 'PUBLISHED' ? '转草稿' : '发布' }}
            </button>
            <button class="zf-btn zf-btn--danger" @click="onDelete">删除</button>
          </template>
        </div>
      </aside>
    </div>
  </div>
</template>

<style scoped>
.syl { padding: 20px; }
.syl__head { display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 16px; }
.syl__title { font-size: 20px; font-weight: 600; margin: 0 0 4px; }
.syl__sub { margin: 0; font-size: 13px; }
.syl__grid { display: grid; grid-template-columns: 220px minmax(360px, 1fr) 240px; gap: 12px; min-height: 560px; }
.syl__col { background: var(--zf-surface, #fff); border: 1px solid var(--zf-border, #e5e7eb); border-radius: 10px; padding: 14px; display: flex; flex-direction: column; }
.syl__col-head { font-size: 14px; font-weight: 600; margin-bottom: 10px; display: flex; align-items: center; gap: 8px; }
.syl__col-head--gap { margin-top: 20px; }
.syl__readonly { font-size: 12px; font-weight: 400; color: var(--zf-warning, #b45309); }
.syl__item { display: flex; align-items: center; gap: 8px; padding: 8px; border-radius: 6px; cursor: pointer; font-size: 13px; }
.syl__item:hover { background: var(--zf-hover, #f3f4f6); }
.syl__item.is-active { background: var(--zf-active, #e0e7ff); }
.syl__item-name { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.syl__dot { width: 8px; height: 8px; border-radius: 50%; flex: none; }
.syl__badge { font-size: 11px; padding: 1px 5px; border-radius: 4px; background: var(--zf-muted-bg, #f3f4f6); color: var(--zf-muted-text, #6b7280); }
.syl__badge--soft { background: var(--zf-info-bg, #eff6ff); color: var(--zf-info, #1d4ed8); }
.syl__mini { border: none; background: transparent; color: var(--zf-primary, #2563eb); cursor: pointer; font-size: 12px; padding: 0 4px; }
.syl__empty { color: var(--zf-muted-text, #9ca3af); font-size: 12px; padding: 16px 4px; }
.syl__toolbar { display: flex; align-items: center; gap: 10px; margin-bottom: 10px; flex-wrap: wrap; }
.syl__tree { flex: 1; overflow: auto; }
.syl__tree-node { display: flex; align-items: center; gap: 8px; }
.syl__count { font-size: 12px; font-weight: 400; color: var(--zf-primary, #2563eb); }
.syl__members { flex: 1; overflow: auto; }
.syl__member { display: flex; justify-content: space-between; align-items: center; padding: 5px 4px; font-size: 12px; border-bottom: 1px solid var(--zf-border, #f0f0f0); }
.syl__actions { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 12px; }
</style>
