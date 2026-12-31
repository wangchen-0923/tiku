<script setup lang="ts">
/**
 * 课程资料入库 · 极简 3 步闭环：
 *   1. 选择课程并上传教学资料（.docx / .pdf / .txt / .md）
 *   2. 点击「AI 提炼知识卡」（自动推荐挂载知识点）
 *   3. 一屏勾选/微调标题、正文、出处备注与挂载知识点 → 一键归档入库
 */
import { computed, onMounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useRoute, useRouter } from 'vue-router'

import * as K from '@/api/knowledge'
import EmptyState from '@/components/ui/EmptyState.vue'
import PageHeader from '@/components/ui/PageHeader.vue'

interface EditableCandidate extends K.KnowledgeCandidate {
  _selected: boolean
}

const route = useRoute()
const router = useRouter()

const courses = ref<K.Course[]>([])
const courseId = ref<number | undefined>(undefined)
const courseNodes = ref<ReturnType<typeof K.flattenNodes>>([])
const docPreviewText = ref('')

const docs = ref<K.KnowledgeDocumentItem[]>([])
const total = ref(0)
const loading = ref(false)
const selectedId = ref<number | null>(null)
const detail = ref<K.KnowledgeDocumentItem | null>(null)

const upFile = ref<File | null>(null)
const upTitle = ref('')
const upVisibility = ref<K.KnowledgeVisibility>('ORG')
const upBusy = ref(false)
const fileInput = ref<HTMLInputElement | null>(null)

const parsing = ref(false)
const parseProgress = ref('')
const batchRef = ref('')
const cands = ref<EditableCandidate[]>([])
const commitBusy = ref(false)

const selectedCands = computed(() => cands.value.filter((c) => c._selected))
const allSelected = computed({
  get: () => cands.value.length > 0 && selectedCands.value.length === cands.value.length,
  set: (v: boolean) => {
    for (const c of cands.value) c._selected = v
  },
})

const entryTypeOptions = Object.entries(K.ENTRY_TYPE_LABEL).map(([value, label]) => ({
  value,
  label,
}))

async function loadCourses() {
  courses.value = (await K.listCourses()).items
  const qId = Number(route.query.course_id || 0)
  courseId.value = qId || courses.value[0]?.id
}

async function loadNodes() {
  if (!courseId.value) {
    courseNodes.value = []
    return
  }
  try {
    const tree = await K.getCourseTree(courseId.value)
    courseNodes.value = K.flattenNodes(tree)
  } catch {
    courseNodes.value = []
  }
}

async function loadDocs() {
  loading.value = true
  try {
    const page = await K.listKnowledgeDocuments({ course_id: courseId.value, page_size: 100 })
    docs.value = page.items
    total.value = page.total
    const qDoc = Number(route.query.document_id || 0)
    const targetId = qDoc && docs.value.some((d) => d.id === qDoc)
      ? qDoc
      : (selectedId.value && docs.value.some((d) => d.id === selectedId.value)
          ? selectedId.value
          : docs.value[0]?.id)
    if (targetId) await selectDoc(targetId)
    else {
      selectedId.value = null
      detail.value = null
      cands.value = []
    }
  } finally {
    loading.value = false
  }
}

async function selectDoc(id: number) {
  selectedId.value = id
  cands.value = []
  batchRef.value = ''
  docPreviewText.value = ''
  try {
    detail.value = await K.getKnowledgeDocument(id)
    const seg = await K.listDocumentSegments(id, { page: 1, page_size: 40 })
    docPreviewText.value = seg.items.map((s) => s.text).join('\n\n')
    await loadCandidates()
  } catch (e) {
    ElMessage.error((e as Error).message || '读取资料失败')
  }
}

async function loadCandidates() {
  if (!selectedId.value) return
  try {
    const job = await K.getKnowledgeParseJob(selectedId.value)
    const raw = job.candidates?.candidates ?? []
    batchRef.value = job.candidates?.batch_ref ?? ''
    cands.value = raw.map((c) => ({
      ...c,
      source_ref: c.source_ref || (detail.value ? `《${detail.value.title}》` : ''),
      _selected: true,
    }))
  } catch {
    cands.value = []
  }
}

function pickFile() {
  fileInput.value?.click()
}

function onFile(e: Event) {
  const f = (e.target as HTMLInputElement).files?.[0]
  if (f) {
    upFile.value = f
    upTitle.value = f.name.replace(/\.[^.]+$/, '')
  }
}

async function doUpload() {
  if (!upFile.value) {
    ElMessage.warning('先选文件')
    return
  }
  if (!courseId.value) {
    ElMessage.warning('请先选择课程')
    return
  }
  upBusy.value = true
  try {
    const created = await K.uploadKnowledgeDocument(
      upFile.value,
      upTitle.value || upFile.value.name,
      upVisibility.value,
      courseId.value,
    )
    ElMessage.success('资料已上传')
    upFile.value = null
    upTitle.value = ''
    await loadDocs()
    if (created.id) await selectDoc(created.id)
  } catch (e) {
    ElMessage.error((e as Error).message || '上传失败')
  } finally {
    upBusy.value = false
  }
}

async function removeDoc(doc: K.KnowledgeDocumentItem) {
  try {
    await ElMessageBox.confirm(
      `确认移除资料《${doc.title}》？已入库的知识卡不会被删除。`,
      '移除资料',
      { type: 'warning' },
    )
    await K.deleteKnowledgeDocument(doc.id)
    ElMessage.success('已移除')
    if (selectedId.value === doc.id) selectedId.value = null
    await loadDocs()
  } catch {
    // 取消
  }
}

async function parseNow() {
  if (!selectedId.value) return
  parsing.value = true
  parseProgress.value = '正在提交…'
  try {
    const r = await K.parseKnowledgeDocumentAsync(selectedId.value)
    parseProgress.value = `已提交（共 ${r.blocks_total} 部分），AI 提炼中…`
    for (let i = 0; i < 100; i += 1) {
      await new Promise((res) => setTimeout(res, 2500))
      const job = await K.getKnowledgeParseJob(selectedId.value)
      if (job.total > 0) {
        parseProgress.value = `AI 提炼中（${job.done}/${job.total}）…`
      }
      if (job.status && ['SUCCESS', 'FAILED', 'PARTIAL'].includes(job.status)) {
        if (job.status === 'FAILED') {
          ElMessage.error(job.error || 'AI 提炼失败')
        }
        break
      }
    }
    await loadCandidates()
    if (cands.value.length) {
      ElMessage.success(`已提炼 ${cands.value.length} 张知识卡，请勾选确认后归档`)
    } else {
      ElMessage.warning('本次未提炼出知识卡，请检查资料正文是否清晰')
    }
  } catch (e) {
    ElMessage.error((e as Error).message || '提炼失败')
  } finally {
    parsing.value = false
    parseProgress.value = ''
  }
}

async function commitSelected() {
  if (!selectedId.value || !selectedCands.value.length) return
  commitBusy.value = true
  try {
    const payload = selectedCands.value.map(({ _selected, ...rest }, idx) => ({
      ...rest,
      candidate_seq: Number(rest.candidate_seq || idx + 1),
    }))
    const r = await K.commitKnowledgeDocument(selectedId.value, {
      candidates: payload,
      batch_ref: batchRef.value || `doc-${selectedId.value}-${Date.now()}`,
    })
    const msg = `归档完成：新增 ${r.created} 张，跳过重复 ${r.skipped} 张`
      + (r.failed ? `，失败 ${r.failed} 张` : '')
    if (r.failed) ElMessage.warning(msg)
    else ElMessage.success(msg)
    cands.value = cands.value.filter((c) => !c._selected)
    await selectDoc(selectedId.value)
  } catch (e) {
    ElMessage.error((e as Error).message || '归档失败')
  } finally {
    commitBusy.value = false
  }
}

onMounted(async () => {
  await loadCourses()
  await Promise.all([loadNodes(), loadDocs()])
})

watch(courseId, async () => {
  selectedId.value = null
  await Promise.all([loadNodes(), loadDocs()])
})
</script>

<template>
  <div class="src">
    <PageHeader title="课程资料入库">
      <template #actions>
        <el-select v-model="courseId" size="small" style="width: 170px" placeholder="选择课程">
          <el-option v-for="c in courses" :key="c.id" :label="c.name" :value="c.id" />
        </el-select>
        <el-button @click="router.push({ name: 'Knowledge', query: courseId ? { course_id: courseId } : undefined })">
          返回知识库
        </el-button>
      </template>
    </PageHeader>

    <div class="src__body">
      <!-- 左：本课程已归档资料 -->
      <section class="panel list">
        <div class="panel__head">
          <h2>课程资料（{{ total }}）</h2>
          <span class="grow" />
          <el-button size="small" type="primary" @click="pickFile">上传资料</el-button>
        </div>
        <input ref="fileInput" type="file" accept=".docx,.pdf,.txt,.md" hidden @change="onFile" />

        <div v-if="upFile" class="up">
          <div class="up__name">{{ upFile.name }}</div>
          <el-input v-model="upTitle" size="small" placeholder="资料标题" />
          <div class="up__row">
            <el-select v-model="upVisibility" size="small" style="flex: 1">
              <el-option label="本校可见" value="ORG" />
              <el-option label="仅自己可见" value="PERSONAL" />
            </el-select>
            <el-button size="small" @click="upFile = null">取消</el-button>
            <el-button size="small" type="primary" :loading="upBusy" @click="doUpload">确认上传</el-button>
          </div>
        </div>

        <div v-if="loading" class="pad muted">加载中…</div>
        <div v-else-if="!docs.length" class="pad">
          <EmptyState text="还没有资料，点击右上角上传教材或讲义" />
        </div>
        <ul v-else class="doclist">
          <li
            v-for="d in docs"
            :key="d.id"
            class="doc"
            :class="{ on: d.id === selectedId }"
            @click="selectDoc(d.id)"
          >
            <div class="doc__top">
              <span class="doc__t">{{ d.title }}</span>
              <el-button link type="danger" size="small" @click.stop="removeDoc(d)">移除</el-button>
            </div>
            <div class="doc__m">
              {{ (d.char_count || 0).toLocaleString() }} 字 · {{ d.created_at?.slice(0, 10) || '' }}
            </div>
          </li>
        </ul>
      </section>

      <!-- 右：AI 提炼与一屏勾选挂点 -->
      <section class="panel main">
        <template v-if="!detail">
          <div class="pad">
            <EmptyState text="从左侧选择或上传一份资料，即可提炼为知识点下的知识卡" />
          </div>
        </template>
        <template v-else>
          <div class="panel__head">
            <h2>{{ detail.title }}</h2>
            <span class="muted mono">{{ (detail.char_count || 0).toLocaleString() }} 字</span>
            <span class="grow" />
            <span v-if="parseProgress" class="muted">{{ parseProgress }}</span>
            <el-button type="primary" size="small" :loading="parsing" @click="parseNow">
              {{ cands.length ? '重新 AI 提炼' : 'AI 提炼知识卡' }}
            </el-button>
          </div>

          <!-- 有待确认候选：一屏编辑 + 勾选 + 改挂点 -->
          <template v-if="cands.length">
            <div class="candbar">
              <el-checkbox v-model="allSelected">
                全选（已选 {{ selectedCands.length }} / {{ cands.length }} 张）
              </el-checkbox>
              <span class="grow" />
              <el-button
                type="primary"
                size="small"
                :loading="commitBusy"
                :disabled="!selectedCands.length"
                @click="commitSelected"
              >
                一键归档选中（{{ selectedCands.length }}）
              </el-button>
            </div>

            <div class="candlist">
              <article v-for="(c, idx) in cands" :key="idx" class="cand" :class="{ off: !c._selected }">
                <div class="cand__row">
                  <el-checkbox v-model="c._selected" />
                  <el-input v-model="c.title" size="small" placeholder="知识卡标题" style="flex: 1" />
                  <el-select v-model="c.entry_type" size="small" style="width: 110px">
                    <el-option v-for="o in entryTypeOptions" :key="o.value" :label="o.label" :value="o.value" />
                  </el-select>
                  <el-input v-model="c.source_ref" size="small" placeholder="来源页码/章节" style="width: 150px" />
                </div>
                <el-input
                  v-model="c.content"
                  type="textarea"
                  :rows="3"
                  placeholder="知识卡正文"
                  class="cand__body"
                />
                <div class="cand__nodes">
                  <span class="cand__nlabel">挂载知识点：</span>
                  <el-select
                    v-model="c.suggested_node_ids"
                    multiple
                    filterable
                    size="small"
                    placeholder="选择归属知识点"
                    style="flex: 1"
                  >
                    <el-option
                      v-for="n in courseNodes"
                      :key="n.id"
                      :label="`${n.chapterName} / ${n.taskName} / ${n.name}`"
                      :value="n.id"
                    />
                  </el-select>
                </div>
              </article>
            </div>
          </template>

          <!-- 无候选时展示提取正文预览 -->
          <div v-else class="preview">
            <div class="preview__bar">
              <span>提取原文预览</span>
              <span class="muted">点击右上角「AI 提炼知识卡」自动拆分并推荐挂载知识点</span>
            </div>
            <pre class="preview__text">{{ docPreviewText || '（暂无提取文本）' }}</pre>
          </div>
        </template>
      </section>
    </div>
  </div>
</template>

<style scoped>
.src { display: flex; flex-direction: column; gap: var(--zf-space-3); height: 100%; min-height: 0; }
.src__body { flex: 1; display: grid; grid-template-columns: 320px minmax(0, 1fr); gap: 12px; min-height: 0; }
.panel { background: var(--zf-bg-surface); border: 1px solid var(--zf-border); border-radius: var(--zf-radius-lg); display: flex; flex-direction: column; min-height: 0; overflow: hidden; }
.panel__head { height: 44px; flex: none; display: flex; align-items: center; gap: 10px; padding: 0 14px; border-bottom: 1px solid var(--zf-border-subtle); }
.panel__head h2 { margin: 0; font-size: 14px; font-weight: 600; color: var(--zf-text-primary); }
.grow { flex: 1; }
.pad { padding: 20px; }
.muted { font-size: 12px; color: var(--zf-text-tertiary); }
.mono { font-family: var(--zf-font-mono); font-size: 12px; }

.up { flex: none; padding: 12px; border-bottom: 1px solid var(--zf-border-subtle); background: var(--zf-bg-subtle); display: flex; flex-direction: column; gap: 8px; }
.up__name { font-size: 12px; color: var(--zf-text-secondary); word-break: break-all; }
.up__row { display: flex; gap: 8px; align-items: center; }

.doclist { list-style: none; margin: 0; padding: 8px; overflow: auto; }
.doc { padding: 10px 12px; border-radius: var(--zf-radius-md); cursor: pointer; margin-bottom: 4px; }
.doc:hover { background: var(--zf-bg-hover); }
.doc.on { background: var(--zf-brand-subtle); }
.doc__top { display: flex; align-items: center; gap: 6px; }
.doc__t { flex: 1; min-width: 0; font-size: 13px; font-weight: 500; color: var(--zf-text-primary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.doc__m { margin-top: 3px; font-size: 11.5px; color: var(--zf-text-tertiary); }

.candbar { flex: none; display: flex; align-items: center; gap: 12px; padding: 10px 14px; border-bottom: 1px solid var(--zf-border-subtle); background: var(--zf-bg-subtle); }
.candlist { flex: 1; overflow: auto; padding: 12px 14px; display: flex; flex-direction: column; gap: 10px; }
.cand { border: 1px solid var(--zf-border); border-radius: var(--zf-radius-md); padding: 12px; display: flex; flex-direction: column; gap: 8px; background: var(--zf-bg-surface); }
.cand.off { opacity: 0.55; }
.cand__row { display: flex; align-items: center; gap: 8px; }
.cand__nodes { display: flex; align-items: center; gap: 8px; }
.cand__nlabel { font-size: 12px; color: var(--zf-text-secondary); white-space: nowrap; }

.preview { flex: 1; min-height: 0; display: flex; flex-direction: column; }
.preview__bar { flex: none; display: flex; justify-content: space-between; padding: 8px 14px; font-size: 12px; color: var(--zf-text-secondary); border-bottom: 1px solid var(--zf-border-subtle); }
.preview__text { flex: 1; overflow: auto; margin: 0; padding: 14px; font-family: inherit; font-size: 13px; line-height: 1.75; white-space: pre-wrap; color: var(--zf-text-secondary); }
</style>
