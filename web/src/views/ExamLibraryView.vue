<template>
  <div class="exam-lib">
    <header class="exam-lib__bar">
      <div class="exam-lib__filters">
        <el-select
          v-model="courseId"
          placeholder="全部课程"
          clearable
          style="width: 180px"
          @change="reloadAll"
        >
          <el-option v-for="c in courses" :key="c.id" :label="c.name" :value="c.id" />
        </el-select>
        <el-select
          v-model="examTypeFilter"
          placeholder="全部类型"
          clearable
          style="width: 130px"
          @change="reloadAll"
        >
          <el-option
            v-for="(label, key) in EXAM_TYPE_LABELS"
            :key="key"
            :label="label"
            :value="key"
          />
        </el-select>
      </div>
      <div class="exam-lib__actions">
        <el-button @click="router.push({ name: 'ExamEntry' })">框选录题</el-button>
        <el-button type="primary" @click="router.push({ name: 'ImportPaper' })">
          导题录真题
        </el-button>
      </div>
    </header>

    <div class="exam-lib__body">
      <!-- 左侧：一体化真题资源树（文件夹 + 真题卷同树呈现） -->
      <ExamResourceTree
        :folders="folderData.tree"
        :flat-folders="folderData.flat"
        :papers="papers"
        :selected-paper-id="selectedPaper?.id ?? null"
        :loading="treeLoading"
        @select-paper="selectPaper"
        @refresh="reloadAll"
        @paper-renamed="onPaperRenamed"
        @paper-deleted="onPaperDeleted"
        @edit-paper-meta="openMetaDialog"
      />

      <!-- 右侧：仿真试卷预览 -->
      <main class="exam-lib__main">
        <template v-if="selectedPaper">
          <div class="preview-toolbar">
            <div class="preview-toolbar__left">
              <div class="scale-group" role="group" aria-label="缩放比例">
                <button
                  v-for="s in SCALE_OPTIONS"
                  :key="s"
                  type="button"
                  class="scale-btn"
                  :class="{ 'is-on': Math.abs(scale - s) < 0.01 }"
                  @click="scale = s"
                >
                  {{ Math.round(s * 100) }}%
                </button>
              </div>
              <el-checkbox v-model="showAnswer">显示答案与考点</el-checkbox>
              <div class="toolbar-fig">
                <span class="toolbar-fig__lbl">配图</span>
                <FigureLayoutPicker
                  :model-value="defaultFigureLayout"
                  :allow-auto="false"
                  size="sm"
                  @update:model-value="(v) => { defaultFigureLayout = (v || 'below') as EffectiveFigureLayout }"
                />
              </div>
            </div>

            <div class="preview-toolbar__right">
              <el-input
                v-model="keyword"
                placeholder="搜索题干或标杆要点"
                clearable
                size="small"
                style="width: 190px"
                @change="loadItems"
              />
              <el-checkbox v-model="onlyExemplars" @change="loadItems">仅看标杆</el-checkbox>
              <el-button
                :type="selectedPaper.verified ? 'default' : 'primary'"
                plain
                size="small"
                :loading="verifying"
                @click="togglePaperVerify"
              >
                {{ selectedPaper.verified ? '取消已校对' : '标记已校对' }}
              </el-button>
            </div>
          </div>

          <ExamPaperPreview
            :paper="selectedPaper"
            :items="items"
            :loading="itemsLoading"
            :only-exemplars="onlyExemplars"
            :scale="scale"
            :show-answer="showAnswer"
            :default-figure-layout="defaultFigureLayout"
            :note-drafts="noteDrafts"
            @toggle-exemplar="toggleExemplar"
            @save-note="saveNote"
            @update:note-draft="onUpdateNoteDraft"
            @update-figure-layout="handleFigureLayoutUpdate"
          />
        </template>
        <div v-else class="exam-lib__empty">
          <p>暂无选中的真题试卷</p>
          <el-button type="primary" size="small" @click="router.push({ name: 'ImportPaper' })">
            去导题校对录入
          </el-button>
        </div>
      </main>
    </div>

    <!-- 编辑试卷属性弹窗（仅改年份/地区/考试类型，重命名走树内行内编辑） -->
    <el-dialog v-model="metaOpen" title="编辑试卷属性" width="380px">
      <el-form label-width="80px">
        <el-form-item label="年份">
          <el-input-number
            v-model="metaForm.year"
            :min="1990"
            :max="2100"
            controls-position="right"
            style="width: 150px"
          />
        </el-form-item>
        <el-form-item label="地区">
          <el-input v-model="metaForm.region" maxlength="80" placeholder="可选" />
        </el-form-item>
        <el-form-item label="考试类型">
          <el-select v-model="metaForm.exam_type" style="width: 160px">
            <el-option
              v-for="(label, key) in EXAM_TYPE_LABELS"
              :key="key"
              :label="label"
              :value="key"
            />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="metaOpen = false">取消</el-button>
        <el-button type="primary" :loading="metaSaving" @click="submitMeta">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { listCourses, type Course } from '@/api/knowledge'
import {
  EXAM_TYPE_LABELS,
  listExamFolders,
  listPaperItems,
  listPapers,
  patchItem,
  patchPaper,
  verifyPaper,
  type ExamFolderTreeResp,
  type ExamItemRecord,
  type ExamPaper,
} from '@/api/exam'
import ExamPaperPreview from '@/components/exam/ExamPaperPreview.vue'
import ExamResourceTree from '@/components/exam/ExamResourceTree.vue'
import FigureLayoutPicker from '@/components/ui/FigureLayoutPicker.vue'
import type { EffectiveFigureLayout, FigureLayoutSetting } from '@/utils/figureLayout'

const router = useRouter()

const SCALE_OPTIONS = [0.85, 1, 1.15]

const courses = ref<Course[]>([])
const courseId = ref<number | undefined>(undefined)
const examTypeFilter = ref<string>('')
const folderData = reactive<ExamFolderTreeResp>({
  all_count: 0,
  unfiled_count: 0,
  tree: [],
  flat: [],
})

const papers = ref<ExamPaper[]>([])
const treeLoading = ref(false)
const selectedPaper = ref<ExamPaper | null>(null)

const items = ref<ExamItemRecord[]>([])
const itemsLoading = ref(false)
const onlyExemplars = ref(false)
const keyword = ref('')
const verifying = ref(false)
const scale = ref(1)
const showAnswer = ref(false)
const defaultFigureLayout = ref<EffectiveFigureLayout>('below')
const noteDrafts = reactive<Record<number, string>>({})

// ── 试卷属性编辑弹窗 ──
const metaOpen = ref(false)
const metaSaving = ref(false)
const metaPaperId = ref<number | null>(null)
const metaForm = reactive<{
  year: number | undefined
  region: string
  exam_type: string
}>({
  year: undefined,
  region: '',
  exam_type: 'SCHOOL',
})

async function reloadAll() {
  treeLoading.value = true
  try {
    const [folderRes, paperRes] = await Promise.all([
      listExamFolders({
        course_id: courseId.value,
        exam_type: examTypeFilter.value || undefined,
      }),
      listPapers({
        courseId: courseId.value,
        examType: examTypeFilter.value || undefined,
        pageSize: 200,
      }),
    ])
    folderData.all_count = folderRes.all_count
    folderData.unfiled_count = folderRes.unfiled_count
    folderData.tree = folderRes.tree || []
    folderData.flat = folderRes.flat || []
    papers.value = paperRes.items || []

    if (selectedPaper.value) {
      const still = papers.value.find((p) => p.id === selectedPaper.value?.id)
      selectedPaper.value = still || papers.value[0] || null
    } else {
      selectedPaper.value = papers.value[0] || null
    }
    if (selectedPaper.value) {
      await loadItems()
    } else {
      items.value = []
    }
  } catch (e: unknown) {
    ElMessage.error(e instanceof Error ? e.message : '加载真题目录失败')
  } finally {
    treeLoading.value = false
  }
}

async function selectPaper(p: ExamPaper) {
  if (selectedPaper.value?.id === p.id) return
  selectedPaper.value = p
  await loadItems()
}

async function loadItems() {
  if (!selectedPaper.value) return
  itemsLoading.value = true
  try {
    const res = await listPaperItems(selectedPaper.value.id, {
      ...(onlyExemplars.value ? { is_exemplar: true } : {}),
      ...(keyword.value.trim() ? { q: keyword.value.trim() } : {}),
    })
    items.value = res.items || []
    for (const it of items.value) {
      noteDrafts[it.id] = it.exemplar_note || ''
    }
  } catch (e: unknown) {
    ElMessage.error(e instanceof Error ? e.message : '加载题目失败')
  } finally {
    itemsLoading.value = false
  }
}

function onPaperRenamed(updated: ExamPaper) {
  const row = papers.value.find((p) => p.id === updated.id)
  if (row) row.title = updated.title
  if (selectedPaper.value?.id === updated.id) {
    selectedPaper.value = { ...selectedPaper.value, title: updated.title }
  }
}

async function onPaperDeleted(paperId: number) {
  if (selectedPaper.value?.id === paperId) {
    selectedPaper.value = null
  }
  await reloadAll()
}

function openMetaDialog(p: ExamPaper) {
  metaPaperId.value = p.id
  metaForm.year = p.year ?? undefined
  metaForm.region = p.region || ''
  metaForm.exam_type = p.exam_type || 'SCHOOL'
  metaOpen.value = true
}

async function submitMeta() {
  if (metaPaperId.value === null) return
  metaSaving.value = true
  try {
    const updated = await patchPaper(metaPaperId.value, {
      year: metaForm.year ?? null,
      region: metaForm.region.trim(),
      exam_type: metaForm.exam_type,
    })
    metaOpen.value = false
    if (selectedPaper.value?.id === updated.id) {
      selectedPaper.value = updated
    }
    ElMessage.success('试卷属性已更新')
    await reloadAll()
  } catch (e: unknown) {
    ElMessage.error(e instanceof Error ? e.message : '保存失败')
  } finally {
    metaSaving.value = false
  }
}

function onUpdateNoteDraft(payload: { id: number; value: string }) {
  noteDrafts[payload.id] = payload.value
}

async function handleFigureLayoutUpdate(payload: { item: ExamItemRecord; layout: FigureLayoutSetting }) {
  const { item, layout } = payload
  try {
    const updated = await patchItem(item.id, { figure_layout: layout })
    item.figure_layout = updated.figure_layout
    ElMessage.success('配图排列已更新')
  } catch (e: unknown) {
    ElMessage.error(e instanceof Error ? e.message : '更新配图排列失败')
  }
}

async function toggleExemplar(it: ExamItemRecord) {
  const next = !it.is_exemplar
  try {
    const updated = await patchItem(it.id, {
      is_exemplar: next,
      exemplar_note: noteDrafts[it.id] ?? it.exemplar_note ?? '',
    })
    it.is_exemplar = updated.is_exemplar
    it.exemplar_note = updated.exemplar_note
    if (selectedPaper.value) {
      const delta = next ? 1 : -1
      selectedPaper.value.exemplar_count = Math.max(0, (selectedPaper.value.exemplar_count || 0) + delta)
    }
    ElMessage.success(next ? '已设为 AI 学习标杆' : '已取消标杆')
  } catch (e: unknown) {
    ElMessage.error(e instanceof Error ? e.message : '更新失败')
  }
}

async function saveNote(it: ExamItemRecord) {
  const val = (noteDrafts[it.id] ?? '').trim()
  if (val === (it.exemplar_note || '')) return
  try {
    const updated = await patchItem(it.id, { exemplar_note: val })
    it.exemplar_note = updated.exemplar_note
    noteDrafts[it.id] = updated.exemplar_note || ''
    ElMessage.success('出题要点已保存')
  } catch (e: unknown) {
    ElMessage.error(e instanceof Error ? e.message : '保存要点失败')
  }
}

async function togglePaperVerify() {
  if (!selectedPaper.value) return
  verifying.value = true
  try {
    const updated = await verifyPaper(selectedPaper.value.id, !selectedPaper.value.verified)
    selectedPaper.value.verified = updated.verified
    const row = papers.value.find((p) => p.id === updated.id)
    if (row) row.verified = updated.verified
    ElMessage.success(updated.verified ? '已标记为已校对' : '已取消已校对')
  } catch (e: unknown) {
    ElMessage.error(e instanceof Error ? e.message : '操作失败')
  } finally {
    verifying.value = false
  }
}

onMounted(async () => {
  try {
    const res = await listCourses()
    courses.value = res.items || []
  } catch {
    courses.value = []
  }
  await reloadAll()
})
</script>

<style scoped>
.exam-lib {
  display: flex;
  flex-direction: column;
  gap: 14px;
  height: 100%;
  min-height: 0;
}
.exam-lib__bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  flex-shrink: 0;
}
.exam-lib__filters,
.exam-lib__actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.exam-lib__body {
  display: grid;
  grid-template-columns: 300px 1fr;
  gap: 16px;
  min-height: 0;
  flex: 1;
}
.exam-lib__main {
  border: 1px solid var(--el-border-color);
  border-radius: 12px;
  background: var(--el-bg-color);
  display: flex;
  flex-direction: column;
  min-height: 0;
  overflow: hidden;
}
.preview-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 10px 14px;
  border-bottom: 1px solid var(--el-border-color-lighter);
  background: var(--el-bg-color);
  flex-shrink: 0;
}
.preview-toolbar__left,
.preview-toolbar__right {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.toolbar-fig {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.toolbar-fig__lbl {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.scale-group {
  display: inline-flex;
  border: 1px solid var(--el-border-color);
  border-radius: 6px;
  overflow: hidden;
}
.scale-btn {
  border: none;
  border-right: 1px solid var(--el-border-color);
  background: var(--el-bg-color);
  color: var(--el-text-color-regular);
  font-size: 12px;
  padding: 4px 10px;
  cursor: pointer;
}
.scale-btn:last-child {
  border-right: none;
}
.scale-btn.is-on {
  background: var(--el-color-primary);
  color: #fff;
  font-weight: 600;
}
.exam-lib__empty {
  padding: 40px 16px;
  text-align: center;
  color: var(--el-text-color-secondary);
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
}
@media (max-width: 960px) {
  .exam-lib__body {
    grid-template-columns: 1fr;
  }
}
</style>
