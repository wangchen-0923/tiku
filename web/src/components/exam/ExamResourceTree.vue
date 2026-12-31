<template>
  <aside class="ert" v-loading="loading">
    <!-- 顶部精简工具行：搜索 + 行内新建根文件夹 + 全部展开/收起 -->
    <div class="ert__bar">
      <el-input
        v-model="keyword"
        placeholder="搜索文件夹或真题卷"
        clearable
        size="small"
        class="ert__search"
      />
      <button
        type="button"
        class="ert__tool-btn"
        title="新建根文件夹"
        aria-label="新建根文件夹"
        @click="startCreateFolder(null)"
      >
        +
      </button>
      <button
        type="button"
        class="ert__tool-btn"
        :title="allCollapsed ? '展开全部' : '收起全部'"
        :aria-label="allCollapsed ? '展开全部' : '收起全部'"
        @click="toggleCollapseAll"
      >
        {{ allCollapsed ? '⊞' : '⊟' }}
      </button>
    </div>

    <!-- 一体化资源树（单滚动区：文件夹 + 真题卷同树呈现） -->
    <div class="ert__scroll">
      <div v-if="!flatRows.length && !creatingFolder" class="ert__empty">
        <p>{{ keyword.trim() ? '没有匹配的文件夹或真题卷' : '暂无真题卷' }}</p>
      </div>

      <template v-for="row in flatRows" :key="row.key">
        <!-- 行内新建文件夹输入行 -->
        <div
          v-if="row.kind === 'new-folder'"
          class="ert__row ert__row--draft"
          :style="{ paddingLeft: `${8 + (row.depth - 1) * 16}px` }"
        >
          <span class="ert__caret-spacer" />
          <svg class="ert__icon ert__icon--folder" viewBox="0 0 16 16" aria-hidden="true">
            <path d="M1.5 3.5A1.5 1.5 0 0 1 3 2h3.1l1.4 1.5H13A1.5 1.5 0 0 1 14.5 5v7.5A1.5 1.5 0 0 1 13 14H3a1.5 1.5 0 0 1-1.5-1.5v-9z" fill="currentColor" opacity="0.2" stroke="currentColor" stroke-width="1.2" />
          </svg>
          <input
            ref="newFolderInputRef"
            v-model="newFolderName"
            type="text"
            class="ert__inline-input"
            maxlength="80"
            placeholder="输入文件夹名称，回车创建"
            @keyup.enter="commitCreateFolder"
            @keyup.esc="cancelCreateFolder"
            @blur="commitCreateFolder"
          />
        </div>

        <!-- 文件夹节点 -->
        <div
          v-else-if="row.kind === 'folder'"
          class="ert__row ert__row--folder"
          :class="{
            'is-drop': dragOverTarget === `folder:${row.folder.id}`,
          }"
          :style="{ paddingLeft: `${8 + (row.depth - 1) * 16}px` }"
          draggable="true"
          @click="toggleFolder(row.folder.id)"
          @dragstart="onDragStartFolder(row.folder.id, $event)"
          @dragend="onDragEnd"
          @dragover.prevent="onDragOverFolder(row.folder.id)"
          @dragleave="onDragLeave(`folder:${row.folder.id}`)"
          @drop.prevent="onDropToFolder(row.folder.id)"
        >
          <span class="ert__caret" :class="{ 'is-closed': isFolderCollapsed(row.folder.id) }">▾</span>
          <svg class="ert__icon ert__icon--folder" viewBox="0 0 16 16" aria-hidden="true">
            <path d="M1.5 3.5A1.5 1.5 0 0 1 3 2h3.1l1.4 1.5H13A1.5 1.5 0 0 1 14.5 5v7.5A1.5 1.5 0 0 1 13 14H3a1.5 1.5 0 0 1-1.5-1.5v-9z" fill="currentColor" opacity="0.18" stroke="currentColor" stroke-width="1.2" />
          </svg>

          <input
            v-if="editingKey === `folder:${row.folder.id}`"
            ref="renameInputRef"
            v-model="editingValue"
            type="text"
            class="ert__inline-input"
            maxlength="80"
            @click.stop
            @keyup.enter="commitRenameFolder(row.folder)"
            @keyup.esc="cancelRename"
            @blur="commitRenameFolder(row.folder)"
          />
          <span
            v-else
            class="ert__folder-name"
            :title="row.folder.name"
            @dblclick.stop="startRenameFolder(row.folder)"
          >
            {{ row.folder.name }}
          </span>

          <span v-if="row.folder.total_paper_count > 0" class="ert__cnt">
            {{ row.folder.total_paper_count }}
          </span>

          <div class="ert__ops" @click.stop>
            <button
              type="button"
              class="ert__op-btn"
              title="新建子文件夹"
              aria-label="新建子文件夹"
              @click="startCreateFolder(row.folder.id)"
            >
              +
            </button>
            <el-dropdown trigger="click" @command="(cmd: string) => onFolderCmd(cmd, row.folder)">
              <button type="button" class="ert__op-btn" aria-label="文件夹操作">⋯</button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item command="rename">重命名</el-dropdown-item>
                  <el-dropdown-item command="move">移动到…</el-dropdown-item>
                  <el-dropdown-item command="delete" divided>删除文件夹</el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </div>
        </div>

        <!-- 真题卷叶子节点 -->
        <div
          v-else-if="row.kind === 'paper'"
          role="button"
          tabindex="0"
          class="ert__row ert__row--paper"
          :class="{ 'is-active': selectedPaperId === row.paper.id }"
          :style="{ paddingLeft: `${8 + (row.depth - 1) * 16}px` }"
          draggable="true"
          @click="emit('select-paper', row.paper)"
          @keydown.enter="emit('select-paper', row.paper)"
          @dragstart="onDragStartPaper(row.paper, $event)"
          @dragend="onDragEnd"
        >
          <span class="ert__caret-spacer" />
          <svg class="ert__icon ert__icon--paper" viewBox="0 0 16 16" aria-hidden="true">
            <path d="M3.5 1.5h6l3 3v9.5a1 1 0 0 1-1 1h-8a1 1 0 0 1-1-1v-11.5a1 1 0 0 1 1-1z" fill="none" stroke="currentColor" stroke-width="1.2" />
            <path d="M5.5 7h5M5.5 9.5h5M5.5 12h3" stroke="currentColor" stroke-width="1.1" stroke-linecap="round" />
          </svg>

          <div class="ert__paper-main">
            <input
              v-if="editingKey === `paper:${row.paper.id}`"
              ref="renameInputRef"
              v-model="editingValue"
              type="text"
              class="ert__inline-input"
              maxlength="200"
              @click.stop
              @keyup.enter="commitRenamePaper(row.paper)"
              @keyup.esc="cancelRename"
              @blur="commitRenamePaper(row.paper)"
            />
            <div
              v-else
              class="ert__paper-title"
              :title="row.paper.title"
              @dblclick.stop="startRenamePaper(row.paper)"
            >
              {{ row.paper.title }}
            </div>

            <div class="ert__paper-sub">
              <span>{{ row.paper.course_name }}</span>
              <span v-if="row.paper.year">{{ row.paper.year }}</span>
              <span>{{ row.paper.recorded_count }}题</span>
              <span v-if="(row.paper.exemplar_count || 0) > 0" class="ert__star">
                ★{{ row.paper.exemplar_count }}
              </span>
              <span
                class="ert__dot"
                :class="row.paper.verified ? 'is-ok' : 'is-warn'"
                :title="row.paper.verified ? '已校对' : '未校对'"
              />
            </div>
          </div>

          <div class="ert__ops" @click.stop>
            <el-dropdown trigger="click" @command="(cmd: string) => onPaperCmd(cmd, row.paper)">
              <button type="button" class="ert__op-btn" aria-label="试卷操作">⋯</button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item command="rename">重命名</el-dropdown-item>
                  <el-dropdown-item command="meta">编辑属性</el-dropdown-item>
                  <el-dropdown-item command="move">移动到…</el-dropdown-item>
                  <el-dropdown-item command="delete" divided>删除真题卷</el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </div>
        </div>
      </template>

      <!-- 拖拽已归类项时的底部根目录落点 -->
      <div
        v-if="showRootDropZone"
        class="ert__root-drop"
        :class="{ 'is-drop': dragOverTarget === 'root' }"
        @dragover.prevent="dragOverTarget = 'root'"
        @dragleave="onDragLeave('root')"
        @drop.prevent="onDropToRoot"
      >
        拖至此处移出文件夹（根目录）
      </div>
    </div>

    <!-- 移动位置弹窗（文件夹或真题卷备用非拖拽入口） -->
    <el-dialog
      v-model="moveDialog.open"
      :title="moveDialog.kind === 'folder' ? '移动文件夹' : '移动到文件夹'"
      width="380px"
      append-to-body
    >
      <el-form label-width="82px">
        <el-form-item label="目标目录">
          <el-select v-model="moveDialog.targetId" style="width: 100%" placeholder="选择目录">
            <el-option label="根目录（未归类）" :value="null" />
            <el-option
              v-for="f in selectableMoveTargets"
              :key="f.id"
              :label="f.path"
              :value="f.id"
            />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="moveDialog.open = false">取消</el-button>
        <el-button type="primary" :loading="moveDialog.saving" @click="submitMove">确定</el-button>
      </template>
    </el-dialog>
  </aside>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  createExamFolder,
  deleteExamFolder,
  deletePaper,
  patchPaper,
  updateExamFolder,
  type ExamFolderFlat,
  type ExamFolderNode,
  type ExamPaper,
} from '@/api/exam'

const props = defineProps<{
  folders: ExamFolderNode[]
  flatFolders: ExamFolderFlat[]
  papers: ExamPaper[]
  selectedPaperId: number | null
  loading?: boolean
}>()

const emit = defineEmits<{
  (e: 'select-paper', paper: ExamPaper): void
  (e: 'refresh'): void
  (e: 'paper-renamed', paper: ExamPaper): void
  (e: 'paper-deleted', paperId: number): void
  (e: 'edit-paper-meta', paper: ExamPaper): void
}>()

const keyword = ref('')
const collapsedIds = ref<Set<number>>(new Set())

const allCollapsed = computed(
  () => props.flatFolders.length > 0 && props.flatFolders.every((f) => collapsedIds.value.has(f.id)),
)

function isFolderCollapsed(id: number): boolean {
  if (keyword.value.trim()) return false
  return collapsedIds.value.has(id)
}

function toggleFolder(id: number) {
  const next = new Set(collapsedIds.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  collapsedIds.value = next
}

function toggleCollapseAll() {
  if (allCollapsed.value) {
    collapsedIds.value = new Set()
  } else {
    collapsedIds.value = new Set(props.flatFolders.map((f) => f.id))
  }
}

// ── 行内新建文件夹 ──
const creatingFolder = ref<{ parentId: number | null } | null>(null)
const newFolderName = ref('')
const newFolderInputRef = ref<HTMLInputElement[] | HTMLInputElement | null>(null)
let creatingSubmitted = false

async function startCreateFolder(parentId: number | null) {
  if (parentId !== null) {
    const next = new Set(collapsedIds.value)
    next.delete(parentId)
    collapsedIds.value = next
  }
  creatingSubmitted = false
  newFolderName.value = ''
  creatingFolder.value = { parentId }
  await nextTick()
  const el = Array.isArray(newFolderInputRef.value)
    ? newFolderInputRef.value[0]
    : newFolderInputRef.value
  el?.focus()
}

function cancelCreateFolder() {
  creatingFolder.value = null
  newFolderName.value = ''
}

async function commitCreateFolder() {
  if (!creatingFolder.value || creatingSubmitted) return
  const name = newFolderName.value.trim()
  const parentId = creatingFolder.value.parentId
  creatingSubmitted = true
  creatingFolder.value = null
  newFolderName.value = ''
  if (!name) return
  try {
    await createExamFolder({ name, parent_id: parentId })
    ElMessage.success('文件夹已创建')
    emit('refresh')
  } catch (e: unknown) {
    ElMessage.error(e instanceof Error ? e.message : '创建文件夹失败')
  }
}

// ── 行内重命名（文件夹 & 真题卷统一就地编辑） ──
const editingKey = ref<string | null>(null)
const editingValue = ref('')
const editingOriginal = ref('')
const renameInputRef = ref<HTMLInputElement[] | HTMLInputElement | null>(null)
let renameLocked = false

async function focusRenameInput() {
  await nextTick()
  const el = Array.isArray(renameInputRef.value)
    ? renameInputRef.value[0]
    : renameInputRef.value
  if (el) {
    el.focus()
    el.select()
  }
}

function startRenameFolder(folder: ExamFolderNode) {
  renameLocked = false
  editingKey.value = `folder:${folder.id}`
  editingValue.value = folder.name
  editingOriginal.value = folder.name
  void focusRenameInput()
}

function startRenamePaper(paper: ExamPaper) {
  renameLocked = false
  editingKey.value = `paper:${paper.id}`
  editingValue.value = paper.title
  editingOriginal.value = paper.title
  void focusRenameInput()
}

function cancelRename() {
  renameLocked = true
  editingKey.value = null
  editingValue.value = ''
}

async function commitRenameFolder(folder: ExamFolderNode) {
  if (renameLocked || editingKey.value !== `folder:${folder.id}`) return
  renameLocked = true
  const next = editingValue.value.trim()
  editingKey.value = null
  if (!next || next === editingOriginal.value) return
  try {
    await updateExamFolder(folder.id, { name: next })
    ElMessage.success('文件夹已重命名')
    emit('refresh')
  } catch (e: unknown) {
    ElMessage.error(e instanceof Error ? e.message : '重命名失败')
  }
}

async function commitRenamePaper(paper: ExamPaper) {
  if (renameLocked || editingKey.value !== `paper:${paper.id}`) return
  renameLocked = true
  const next = editingValue.value.trim()
  editingKey.value = null
  if (!next || next === editingOriginal.value) return
  try {
    const updated = await patchPaper(paper.id, { title: next })
    ElMessage.success('真题卷已重命名')
    emit('paper-renamed', updated)
  } catch (e: unknown) {
    ElMessage.error(e instanceof Error ? e.message : '重命名失败')
  }
}

// ── 菜单命令 ──
function onFolderCmd(cmd: string, folder: ExamFolderNode) {
  if (cmd === 'rename') {
    startRenameFolder(folder)
  } else if (cmd === 'move') {
    moveDialog.open = true
    moveDialog.kind = 'folder'
    moveDialog.id = folder.id
    moveDialog.targetId = folder.parent_id
  } else if (cmd === 'delete') {
    void handleDeleteFolder(folder)
  }
}

function onPaperCmd(cmd: string, paper: ExamPaper) {
  if (cmd === 'rename') {
    startRenamePaper(paper)
  } else if (cmd === 'meta') {
    emit('edit-paper-meta', paper)
  } else if (cmd === 'move') {
    moveDialog.open = true
    moveDialog.kind = 'paper'
    moveDialog.id = paper.id
    moveDialog.targetId = paper.folder_id ?? null
  } else if (cmd === 'delete') {
    void handleDeletePaper(paper)
  }
}

async function handleDeleteFolder(folder: ExamFolderNode) {
  try {
    await ElMessageBox.confirm(
      `删除文件夹「${folder.name}」不会删除真题卷，其中的试卷与子文件夹将自动移至上一级目录。确认删除吗？`,
      '删除文件夹',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await deleteExamFolder(folder.id)
    ElMessage.success('文件夹已删除')
    emit('refresh')
  } catch (e: unknown) {
    ElMessage.error(e instanceof Error ? e.message : '删除失败')
  }
}

async function handleDeletePaper(paper: ExamPaper) {
  try {
    await ElMessageBox.confirm(
      `删除后，《${paper.title}》及其 ${paper.recorded_count} 道真题将从真题库移除，不再参与考点画像与 AI 生题学习（不会影响已入题库的题目）。确认删除吗？`,
      '删除真题卷',
      { type: 'warning', confirmButtonText: '确认删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await deletePaper(paper.id)
    ElMessage.success('真题卷已删除')
    emit('paper-deleted', paper.id)
  } catch (e: unknown) {
    ElMessage.error(e instanceof Error ? e.message : '删除失败')
  }
}

// ── 移动弹窗 ──
const moveDialog = reactive<{
  open: boolean
  kind: 'folder' | 'paper'
  id: number | null
  targetId: number | null
  saving: boolean
}>({
  open: false,
  kind: 'paper',
  id: null,
  targetId: null,
  saving: false,
})

const selectableMoveTargets = computed(() => {
  if (moveDialog.kind !== 'folder' || moveDialog.id === null) {
    return props.flatFolders
  }
  const excluded = new Set<number>([moveDialog.id])
  function walk(nodes: ExamFolderNode[], under: boolean) {
    for (const n of nodes) {
      const hit = under || n.id === moveDialog.id
      if (hit) excluded.add(n.id)
      walk(n.children, hit)
    }
  }
  walk(props.folders, false)
  return props.flatFolders.filter((f) => !excluded.has(f.id))
})

async function submitMove() {
  if (moveDialog.id === null) return
  moveDialog.saving = true
  try {
    if (moveDialog.kind === 'folder') {
      await updateExamFolder(moveDialog.id, { parent_id: moveDialog.targetId })
      ElMessage.success('文件夹已移动')
    } else {
      await patchPaper(moveDialog.id, { folder_id: moveDialog.targetId })
      ElMessage.success('真题卷已移动')
    }
    moveDialog.open = false
    emit('refresh')
  } catch (e: unknown) {
    ElMessage.error(e instanceof Error ? e.message : '移动失败')
  } finally {
    moveDialog.saving = false
  }
}

// ── 拖拽归类（支持试卷入目录、出目录回根目录、文件夹移动、悬停自动展开） ──
const dragPayload = ref<{ kind: 'paper' | 'folder'; id: number; inFolder: boolean } | null>(null)
const dragOverTarget = ref<string | null>(null)
let hoverExpandTimer: number | null = null

function clearHoverExpand() {
  if (hoverExpandTimer !== null) {
    window.clearTimeout(hoverExpandTimer)
    hoverExpandTimer = null
  }
}

onBeforeUnmount(clearHoverExpand)

function onDragStartPaper(paper: ExamPaper, ev: DragEvent) {
  dragPayload.value = { kind: 'paper', id: paper.id, inFolder: Boolean(paper.folder_id) }
  ev.dataTransfer?.setData('text/plain', `paper:${paper.id}`)
}

function onDragStartFolder(folderId: number, ev: DragEvent) {
  dragPayload.value = { kind: 'folder', id: folderId, inFolder: true }
  ev.dataTransfer?.setData('text/plain', `folder:${folderId}`)
}

function onDragEnd() {
  dragPayload.value = null
  dragOverTarget.value = null
  clearHoverExpand()
}

function onDragOverFolder(folderId: number) {
  const key = `folder:${folderId}`
  if (dragOverTarget.value === key) return
  dragOverTarget.value = key
  clearHoverExpand()
  if (collapsedIds.value.has(folderId)) {
    hoverExpandTimer = window.setTimeout(() => {
      const next = new Set(collapsedIds.value)
      next.delete(folderId)
      collapsedIds.value = next
    }, 450)
  }
}

function onDragLeave(targetKey: string) {
  if (dragOverTarget.value === targetKey) {
    dragOverTarget.value = null
    clearHoverExpand()
  }
}

const showRootDropZone = computed(() => Boolean(dragPayload.value?.inFolder))

async function onDropToFolder(targetFolderId: number) {
  const payload = dragPayload.value
  onDragEnd()
  if (!payload) return
  if (payload.kind === 'folder' && payload.id === targetFolderId) return
  try {
    if (payload.kind === 'paper') {
      await patchPaper(payload.id, { folder_id: targetFolderId })
      ElMessage.success('已归类到目标文件夹')
    } else {
      await updateExamFolder(payload.id, { parent_id: targetFolderId })
      ElMessage.success('文件夹已移动')
    }
    emit('refresh')
  } catch (e: unknown) {
    ElMessage.error(e instanceof Error ? e.message : '移动失败')
  }
}

async function onDropToRoot() {
  const payload = dragPayload.value
  onDragEnd()
  if (!payload) return
  try {
    if (payload.kind === 'paper') {
      await patchPaper(payload.id, { folder_id: null })
      ElMessage.success('已移至根目录')
    } else {
      await updateExamFolder(payload.id, { parent_id: null })
      ElMessage.success('已移至根目录')
    }
    emit('refresh')
  } catch (e: unknown) {
    ElMessage.error(e instanceof Error ? e.message : '移动失败')
  }
}

// ── 扁平化一体化渲染树 ──
type TreeRow =
  | { key: string; kind: 'new-folder'; depth: number }
  | { key: string; kind: 'folder'; depth: number; folder: ExamFolderNode }
  | { key: string; kind: 'paper'; depth: number; paper: ExamPaper }

const flatRows = computed<TreeRow[]>(() => {
  const kw = keyword.value.trim().toLowerCase()
  const folderIdSet = new Set(props.flatFolders.map((f) => f.id))
  const papersByFolder = new Map<number | null, ExamPaper[]>()
  for (const p of props.papers) {
    const fid = p.folder_id && folderIdSet.has(p.folder_id) ? p.folder_id : null
    if (!papersByFolder.has(fid)) papersByFolder.set(fid, [])
    papersByFolder.get(fid)!.push(p)
  }

  function paperMatches(p: ExamPaper): boolean {
    if (!kw) return true
    return (
      p.title.toLowerCase().includes(kw)
      || (p.region || '').toLowerCase().includes(kw)
      || (p.course_name || '').toLowerCase().includes(kw)
    )
  }

  function folderSubtreeMatches(f: ExamFolderNode): boolean {
    if (!kw) return true
    if (f.name.toLowerCase().includes(kw)) return true
    if ((papersByFolder.get(f.id) || []).some(paperMatches)) return true
    return f.children.some(folderSubtreeMatches)
  }

  const out: TreeRow[] = []

  if (creatingFolder.value && creatingFolder.value.parentId === null) {
    out.push({ key: 'new-folder-root', kind: 'new-folder', depth: 1 })
  }

  function walkFolder(f: ExamFolderNode, depth: number) {
    if (!folderSubtreeMatches(f)) return
    out.push({ key: `folder:${f.id}`, kind: 'folder', depth, folder: f })
    if (isFolderCollapsed(f.id)) return

    if (creatingFolder.value && creatingFolder.value.parentId === f.id) {
      out.push({ key: `new-folder-${f.id}`, kind: 'new-folder', depth: depth + 1 })
    }
    for (const child of f.children) {
      walkFolder(child, depth + 1)
    }
    for (const p of (papersByFolder.get(f.id) || [])) {
      if (paperMatches(p)) {
        out.push({ key: `paper:${p.id}`, kind: 'paper', depth: depth + 1, paper: p })
      }
    }
  }

  for (const root of props.folders) {
    walkFolder(root, 1)
  }

  for (const p of (papersByFolder.get(null) || [])) {
    if (paperMatches(p)) {
      out.push({ key: `paper:${p.id}`, kind: 'paper', depth: 1, paper: p })
    }
  }

  return out
})
</script>

<style scoped>
.ert {
  border: 1px solid var(--el-border-color);
  border-radius: 12px;
  background: var(--el-bg-color);
  display: flex;
  flex-direction: column;
  min-height: 0;
  height: 100%;
  overflow: hidden;
}

.ert__bar {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 10px 10px 8px;
  border-bottom: 1px solid var(--el-border-color-lighter);
  flex-shrink: 0;
}

.ert__search {
  flex: 1;
  min-width: 0;
}

.ert__tool-btn {
  width: 26px;
  height: 26px;
  flex-shrink: 0;
  border: 1px solid var(--el-border-color);
  background: var(--el-bg-color);
  color: var(--el-text-color-regular);
  border-radius: 6px;
  font-size: 14px;
  line-height: 1;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.ert__tool-btn:hover {
  border-color: var(--el-color-primary);
  color: var(--el-color-primary);
  background: var(--el-color-primary-light-9);
}

.ert__scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 6px;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.ert__row {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 8px;
  border-radius: 7px;
  border: 1px solid transparent;
  cursor: pointer;
  user-select: none;
  box-sizing: border-box;
}

.ert__row:hover {
  background: var(--el-fill-color-light);
}

.ert__row--paper {
  align-items: flex-start;
  padding-top: 7px;
  padding-bottom: 7px;
}

.ert__row--paper.is-active {
  background: var(--el-color-primary-light-9);
  border-color: var(--el-color-primary-light-5);
}

.ert__row--folder.is-drop {
  border-color: var(--el-color-primary);
  border-style: dashed;
  background: var(--el-color-primary-light-9);
}

.ert__caret,
.ert__caret-spacer {
  width: 12px;
  height: 16px;
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 11px;
  color: var(--el-text-color-secondary);
}

.ert__caret {
  transition: transform 0.14s ease;
}

.ert__caret.is-closed {
  transform: rotate(-90deg);
}

.ert__icon {
  width: 15px;
  height: 15px;
  flex-shrink: 0;
}

.ert__row--paper .ert__icon {
  margin-top: 2px;
}

.ert__icon--folder {
  color: #d97706;
}

.ert__icon--paper {
  color: var(--el-text-color-secondary);
}

.ert__row--paper.is-active .ert__icon--paper {
  color: var(--el-color-primary);
}

.ert__folder-name {
  flex: 1;
  min-width: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--el-text-color-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ert__cnt {
  font-size: 11px;
  color: var(--el-text-color-secondary);
  padding: 0 4px;
  flex-shrink: 0;
}

.ert__paper-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.ert__paper-title {
  font-size: 13px;
  font-weight: 500;
  line-height: 1.38;
  color: var(--el-text-color-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ert__row--paper.is-active .ert__paper-title {
  color: var(--el-color-primary);
  font-weight: 600;
}

.ert__paper-sub {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 11.5px;
  color: var(--el-text-color-secondary);
  flex-wrap: wrap;
}

.ert__star {
  color: #b45309;
  font-weight: 600;
}

.ert__dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  display: inline-block;
}

.ert__dot.is-ok {
  background: #15803d;
}

.ert__dot.is-warn {
  background: #d97706;
}

.ert__inline-input {
  flex: 1;
  width: 100%;
  min-width: 0;
  height: 24px;
  padding: 0 6px;
  font-size: 13px;
  color: var(--el-text-color-primary);
  background: #fff;
  border: 1px solid var(--el-color-primary);
  border-radius: 4px;
  outline: none;
  box-sizing: border-box;
}

.ert__ops {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  flex-shrink: 0;
  opacity: 0;
  transition: opacity 0.12s ease;
}

.ert__row:hover .ert__ops,
.ert__row.is-active .ert__ops,
.ert__row:focus-within .ert__ops {
  opacity: 1;
}

.ert__op-btn {
  border: none;
  background: transparent;
  color: var(--el-text-color-secondary);
  border-radius: 4px;
  width: 20px;
  height: 20px;
  font-size: 13px;
  line-height: 1;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.ert__op-btn:hover {
  background: var(--el-fill-color);
  color: var(--el-text-color-primary);
}

.ert__root-drop {
  margin-top: 8px;
  padding: 10px;
  border: 1px dashed var(--el-border-color-darker);
  border-radius: 8px;
  text-align: center;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.ert__root-drop.is-drop {
  border-color: var(--el-color-primary);
  color: var(--el-color-primary);
  background: var(--el-color-primary-light-9);
}

.ert__empty {
  padding: 32px 12px;
  text-align: center;
  font-size: 13px;
  color: var(--el-text-color-secondary);
}

.ert__empty p {
  margin: 0;
}
</style>
