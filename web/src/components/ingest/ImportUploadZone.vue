<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus'
import type { UploadFile } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

import * as I from '@/api/ingest'
import type {
  IngestBatchRow,
  IngestParseProgress,
  InspectedPage,
  PageRole,
} from '@/api/ingest'
import { listCourses } from '@/api/knowledge'
import type { Course } from '@/api/knowledge'
import * as Q from '@/api/questionbank'
import type { QuestionCollection } from '@/api/questionbank'
import ImportExcelMappingDialog from '@/components/ingest/ImportExcelMappingDialog.vue'
import PageHeader from '@/components/ui/PageHeader.vue'

const emit = defineEmits<{
  'open-batch': [batchId: number]
}>()

const file = ref<File | null>(null)
const answerFile = ref<File | null>(null)
const uploading = ref(false)
const engine = ref<'VISION' | 'LOCAL'>(
  (localStorage.getItem('zf.ingest.engine') as 'VISION' | 'LOCAL') || 'VISION',
)
const courses = ref<Course[]>([])
const collections = ref<QuestionCollection[]>([])
const uploadCourseIds = ref<number[]>([])
const targetCollectionId = ref<number | null>(null)
const defaultTags = ref<string[]>([])
const tagInput = ref('')
const autoApprove = ref(true)

const batches = ref<IngestBatchRow[]>([])
const batchesTotal = ref(0)
const batchesHasMore = ref(false)
const batchesLoading = ref(false)
const batchesLoadingMore = ref(false)
const parseProg = ref<IngestParseProgress | null>(null)
const parseFailed = ref(false)
const parseElapsed = ref(0)
const excelMapOpen = ref(false)
const excelHeaders = ref<string[]>([])
const excelSamples = ref<string[][]>([])
const excelGuessed = ref<Record<string, number>>({})
const customColumnMap = ref<Record<string, number> | null>(null)
const inspectedPages = ref<InspectedPage[]>([])
const inspectingPages = ref(false)
const inspectScanning = ref(false)
const inspectDone = ref(0)
const inspectTotal = ref(0)
const manualOverridePages = ref<Set<number>>(new Set())
let inspectSeq = 0
let inspectTimer: ReturnType<typeof setInterval> | null = null

let pollTimer: ReturnType<typeof setInterval> | null = null
let elapsedTimer: ReturnType<typeof setInterval> | null = null

const isWordFile = computed(() => !!file.value && /\.docx?$/i.test(file.value.name))
const isExcelFile = computed(() => !!file.value && /\.xlsx?$/i.test(file.value.name))
const pageSummary = computed(() => ({
  total: inspectedPages.value.length,
  paper: inspectedPages.value.filter((p) => p.role === 'PAPER').length,
  answerKey: inspectedPages.value.filter((p) => p.role === 'ANSWER_KEY').length,
  answerSheet: inspectedPages.value.filter((p) => p.role === 'ANSWER_SHEET').length,
}))
const embeddedAnswerPageNos = computed(() =>
  inspectedPages.value.filter((p) => p.role === 'ANSWER_KEY').map((p) => p.page_no),
)

function formatPageRange(nos: number[]): string {
  if (!nos.length) return ''
  const sorted = [...nos].sort((a, b) => a - b)
  if (sorted.length >= 3 && sorted[sorted.length - 1] - sorted[0] === sorted.length - 1) {
    return `${sorted[0]}–${sorted[sorted.length - 1]}`
  }
  return sorted.join('、')
}

const ROLE_ORDER: PageRole[] = ['PAPER', 'ANSWER_KEY', 'ANSWER_SHEET']
const ROLE_LABEL: Record<PageRole, string> = {
  PAPER: '试卷',
  ANSWER_KEY: '答案',
  ANSWER_SHEET: '跳过',
}

function stopInspectPolling(): void {
  if (inspectTimer) {
    clearInterval(inspectTimer)
    inspectTimer = null
  }
}

function cyclePageRole(p: InspectedPage): void {
  const idx = ROLE_ORDER.indexOf(p.role)
  p.role = ROLE_ORDER[(idx + 1) % ROLE_ORDER.length]
  p.reason = '人工指定'
  manualOverridePages.value.add(p.page_no)
}

function applyInspectState(res: I.PageInspectResult): void {
  inspectDone.value = res.done ?? res.total_pages ?? 0
  inspectTotal.value = res.total ?? res.total_pages ?? 0
  const byNo = new Map((res.pages ?? []).map((x) => [x.page_no, x]))
  for (const cur of inspectedPages.value) {
    const nxt = byNo.get(cur.page_no)
    if (!nxt) continue
    cur.pending = nxt.pending
    cur.preview_head = nxt.preview_head || cur.preview_head
    if (!manualOverridePages.value.has(cur.page_no)) {
      cur.role = nxt.role
      cur.reason = nxt.reason
    }
  }
}

async function runInspectPages(rawFile: File): Promise<void> {
  const token = ++inspectSeq
  stopInspectPolling()
  inspectedPages.value = []
  inspectScanning.value = false
  inspectDone.value = 0
  inspectTotal.value = 0
  manualOverridePages.value = new Set()
  if (!/\.(pdf|docx?)$/i.test(rawFile.name)) return
  inspectingPages.value = true
  try {
    const res = await I.inspectPages(rawFile)
    if (token !== inspectSeq) return
    if (!res.supported) return
    inspectedPages.value = res.pages ?? []
    inspectDone.value = res.done ?? inspectedPages.value.length
    inspectTotal.value = res.total ?? inspectedPages.value.length
    if (res.status === 'SCANNING' && res.inspect_id) {
      inspectScanning.value = true
      const iid = res.inspect_id
      inspectTimer = setInterval(() => {
        void (async () => {
          try {
            const st = await I.getInspectPagesStatus(iid)
            if (token !== inspectSeq) {
              stopInspectPolling()
              return
            }
            applyInspectState(st)
            if (st.status !== 'SCANNING') {
              inspectScanning.value = false
              stopInspectPolling()
            }
          } catch {
            stopInspectPolling()
            if (token === inspectSeq) inspectScanning.value = false
          }
        })()
      }, 1200)
    }
  } catch {
    if (token === inspectSeq) inspectedPages.value = []
  } finally {
    if (token === inspectSeq) inspectingPages.value = false
  }
}

function onPickMainFile(uf: UploadFile): void {
  if (uf.raw) {
    file.value = uf.raw
    customColumnMap.value = null
    void runInspectPages(uf.raw)
  }
}

async function openExcelMapping(): Promise<void> {
  if (!file.value) return
  try {
    const info = await I.inspectXlsx(file.value)
    excelHeaders.value = info.headers
    excelSamples.value = info.sample_rows
    excelGuessed.value = info.guessed_map
    excelMapOpen.value = true
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '读取 Excel 表头失败')
  }
}

function onPickAnswerFile(uf: UploadFile): void {
  if (uf.raw) answerFile.value = uf.raw
}

function addTag(): void {
  const v = tagInput.value.trim()
  if (v && !defaultTags.value.includes(v)) defaultTags.value.push(v)
  tagInput.value = ''
}

function removeTag(t: string): void {
  defaultTags.value = defaultTags.value.filter((x) => x !== t)
}

const BATCH_STATUS_LABEL: Record<string, string> = {
  SEGMENTED: '待校对',
  REVIEWING: '校对中',
  PARSING: '解析中',
  UPLOADED: '待解析',
  FAILED: '失败',
  COMPLETED: '已完成',
}

function statusLabel(s: string): string {
  return BATCH_STATUS_LABEL[s] || s
}

async function loadMeta(): Promise<void> {
  batchesLoading.value = true
  try {
    const [cRes, colRes, bRes] = await Promise.all([
      listCourses().catch(() => ({ items: [] as Course[] })),
      Q.listCollections().catch(() => [] as QuestionCollection[]),
      I.listBatches({ purpose: 'BANK', limit: 20, offset: 0 }).catch(() => ({
        items: [] as IngestBatchRow[],
        total: 0,
        has_more: false,
      })),
    ])
    courses.value = cRes.items ?? []
    collections.value = colRes
    batches.value = bRes.items ?? []
    batchesTotal.value = bRes.total ?? batches.value.length
    batchesHasMore.value = !!bRes.has_more
  } finally {
    batchesLoading.value = false
  }
}

async function loadMoreBatches(): Promise<void> {
  if (batchesLoadingMore.value || !batchesHasMore.value) return
  batchesLoadingMore.value = true
  try {
    const res = await I.listBatches({
      purpose: 'BANK',
      limit: 20,
      offset: batches.value.length,
    })
    const seen = new Set(batches.value.map((x) => x.id))
    const next = (res.items ?? []).filter((x) => !seen.has(x.id))
    batches.value = [...batches.value, ...next]
    batchesTotal.value = res.total ?? batches.value.length
    batchesHasMore.value = !!res.has_more
  } finally {
    batchesLoadingMore.value = false
  }
}

function stopPolling(): void {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
  if (elapsedTimer) {
    clearInterval(elapsedTimer)
    elapsedTimer = null
  }
}

function startPolling(batchId: number): void {
  stopPolling()
  parseElapsed.value = 0
  parseFailed.value = false
  elapsedTimer = setInterval(() => {
    parseElapsed.value += 1
  }, 1000)

  const tick = async () => {
    try {
      const p = await I.getParseProgress(batchId)
      parseProg.value = p
      if (p.status === 'SUCCEEDED' || p.stage === 'DONE') {
        stopPolling()
        uploading.value = false
        parseProg.value = null
        emit('open-batch', batchId)
      } else if (p.status === 'FAILED' || p.stale) {
        stopPolling()
        uploading.value = false
        parseFailed.value = true
      }
    } catch {
      /* continue polling */
    }
  }
  void tick()
  pollTimer = setInterval(() => void tick(), 1500)
}

async function handleUpload(): Promise<void> {
  if (!file.value) {
    ElMessage.warning('请先选择试卷文件')
    return
  }
  localStorage.setItem('zf.ingest.engine', engine.value)
  uploading.value = true
  parseProg.value = {
    run_id: null,
    status: 'PENDING',
    stage: 'UPLOAD',
    stage_label: '上传文件中',
    done: 0,
    total: 0,
    percent: null,
    stale: false,
    error: '',
  }
  try {
    const res = await I.uploadPaper(
      file.value,
      ['assist', 'node', 'difficulty'],
      'BANK',
      uploadCourseIds.value,
      answerFile.value,
      {
        engine: engine.value,
        targetCollectionId: targetCollectionId.value,
        defaultTags: defaultTags.value,
        autoApprove: autoApprove.value,
        pageRoles: inspectedPages.value.length
          ? (inspectScanning.value
              ? inspectedPages.value
                  .filter((p) => manualOverridePages.value.has(p.page_no))
                  .map((p) => ({ page_no: p.page_no, role: p.role }))
              : inspectedPages.value.map((p) => ({ page_no: p.page_no, role: p.role })))
          : undefined,
      },
    )
    startPolling(res.batch_id)
  } catch (e) {
    uploading.value = false
    parseProg.value = null
    ElMessage.error(e instanceof Error ? e.message : '上传失败')
  }
}

async function handleDownloadTemplate(): Promise<void> {
  try {
    await I.downloadExcelTemplate()
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '下载模板失败')
  }
}

async function handleDeleteBatch(b: IngestBatchRow): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `删除导入批次 #${b.id}？已入库的题目会保留在题库中，未入库的待校对条目将一并移除。`,
      '删除批次',
      { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning' },
    )
    await I.deleteBatch(b.id)
    batches.value = batches.value.filter((x: IngestBatchRow) => x.id !== b.id)
    ElMessage.success('批次已删除')
  } catch {
    /* cancel */
  }
}

onMounted(() => void loadMeta())
onBeforeUnmount(() => {
  stopPolling()
  stopInspectPolling()
})

defineExpose({ reload: loadMeta })
</script>

<template>
  <section class="imp__landing">
    <PageHeader title="导入题库">
      <template #actions>
        <el-button @click="handleDownloadTemplate">下载 Excel 模板</el-button>
      </template>
    </PageHeader>

    <div class="imp-grid">
      <!-- 左：上传配置卡 -->
      <section class="zf-card imp-upload-card">
        <div class="imp-engine-row">
          <span class="imp-lbl">识别引擎</span>
          <el-radio-group v-model="engine" size="small">
            <el-radio-button value="VISION">AI 视觉高精度</el-radio-button>
            <el-radio-button value="LOCAL">本地免费引擎</el-radio-button>
          </el-radio-group>
        </div>

        <el-upload
          drag
          :auto-upload="false"
          :show-file-list="false"
          accept=".doc,.docx,.pdf,.xlsx,.xls,.png,.jpg,.jpeg,.webp"
          :on-change="onPickMainFile"
          class="imp-drop"
        >
          <div class="imp-drop-inner">
            <b v-if="file" class="imp-filename">{{ file.name }}</b>
            <b v-else>拖拽试卷文件到此处，或点击选择</b>
          </div>
        </el-upload>

        <div v-if="isWordFile" class="imp-warn-line">
          Word 会同步排版生成高清页图，支持原卷对照与框选裁图。
        </div>
        <div v-if="isExcelFile" class="imp-warn-line imp-excel-bar">
          <span>{{ customColumnMap ? '已配置自定义列映射' : '默认按首行中文表头自动识别列' }}</span>
          <el-button link type="primary" size="small" @click="openExcelMapping">
            调整 Excel 列映射
          </el-button>
        </div>

        <div v-if="inspectingPages || inspectedPages.length" class="imp-page-inspect">
          <div class="imp-pi-head">
            <span v-if="inspectingPages">正在解析页面缩略图…</span>
            <span v-else-if="inspectScanning" class="imp-pi-summary">
              共 {{ pageSummary.total }} 页 · 识别中 {{ inspectDone }}/{{ inspectTotal }}（可点击缩略图手动调整）
            </span>
            <span v-else class="imp-pi-summary">
              共 {{ pageSummary.total }} 页 · 试卷 {{ pageSummary.paper }} 页
              <template v-if="pageSummary.answerKey > 0">
                · <b class="is-ans">参考答案 {{ pageSummary.answerKey }} 页</b>（自动提取匹配）
              </template>
              <template v-if="pageSummary.answerSheet > 0">
                · <b class="is-sheet">答题卡 {{ pageSummary.answerSheet }} 页</b>（剔除）
              </template>
            </span>
          </div>
          <div v-if="inspectedPages.length" class="imp-pi-strip">
            <div
              v-for="pg in inspectedPages"
              :key="pg.page_no"
              class="imp-pi-card"
              :class="`is-${pg.role.toLowerCase()}`"
              :title="pg.reason || pg.preview_head"
              @click="cyclePageRole(pg)"
            >
              <img v-if="pg.thumb_data_url" :src="pg.thumb_data_url" :alt="`第${pg.page_no}页`" />
              <div class="imp-pi-foot">
                <span>P{{ pg.page_no }}</span>
                <span class="imp-pi-badge">{{ ROLE_LABEL[pg.role] }}</span>
              </div>
            </div>
          </div>
        </div>

        <div class="imp-form-grid">
          <div class="imp-field">
            <label>科目范围（用于匹配知识点）</label>
            <el-select
              v-model="uploadCourseIds"
              multiple
              filterable
              clearable
              collapse-tags
              placeholder="不选 = 全部科目"
              style="width: 100%"
            >
              <el-option
                v-for="c in courses"
                :key="c.id"
                :label="`${c.name} (${c.code})`"
                :value="c.id"
              />
            </el-select>
          </div>

          <div class="imp-field">
            <label>入库目标题夹</label>
            <el-select
              v-model="targetCollectionId"
              clearable
              placeholder="自动新建同名题夹"
              style="width: 100%"
            >
              <el-option
                v-for="col in collections"
                :key="col.id"
                :label="col.name"
                :value="col.id"
              />
            </el-select>
          </div>

          <div class="imp-field">
            <label>参考答案文件（可选）</label>
            <div class="imp-ans-row">
              <el-upload
                :auto-upload="false"
                :show-file-list="false"
                accept=".docx,.pdf,.txt"
                :on-change="onPickAnswerFile"
              >
                <el-button size="small">选择答案文件</el-button>
              </el-upload>
              <span class="imp-ans-name">
                {{
                  answerFile
                    ? answerFile.name
                    : embeddedAnswerPageNos.length
                      ? `自动识别原卷第 ${formatPageRange(embeddedAnswerPageNos)} 页`
                      : '未选择'
                }}
              </span>
              <el-button v-if="answerFile" link size="small" @click="answerFile = null">
                清除
              </el-button>
            </div>
          </div>

          <div class="imp-field">
            <label>统一标签</label>
            <div class="imp-tags">
              <el-tag
                v-for="t in defaultTags"
                :key="t"
                closable
                size="small"
                @close="removeTag(t)"
              >
                {{ t }}
              </el-tag>
              <el-input
                v-model="tagInput"
                size="small"
                placeholder="回车添加标签"
                style="width: 120px"
                @keyup.enter="addTag"
              />
            </div>
          </div>
        </div>

        <div class="imp-upload-foot">
          <el-switch
            v-model="autoApprove"
            active-text="入库直接可用"
            inactive-text="存为草稿"
          />
          <el-button
            type="primary"
            size="large"
            :loading="uploading"
            @click="handleUpload"
          >
            上传并识别
          </el-button>
        </div>

        <div v-if="parseProg" class="imp-prog">
          <div class="imp-prog-head">
            <span>{{ parseProg.stage_label || '识别中' }}</span>
            <span>
              <template v-if="parseProg.percent !== null">{{ parseProg.percent }}%</template>
              <template v-else>已处理 {{ parseProg.done }} · {{ parseElapsed }}s</template>
            </span>
          </div>
          <el-progress
            :percentage="parseProg.percent ?? 50"
            :indeterminate="parseProg.percent === null"
            :status="parseFailed ? 'exception' : undefined"
            :show-text="false"
            :stroke-width="8"
          />
          <p v-if="parseFailed" class="imp-prog-err">
            {{ parseProg.error || '切题失败' }}
          </p>
        </div>
      </section>

      <!-- 右：历史批次 + 切题训练入口 -->
      <aside class="imp-side">
        <div class="zf-card imp-batches-card">
          <div class="imp-card-head">
            <span>最近导入批次</span>
            <el-button link size="small" @click="loadMeta">刷新</el-button>
          </div>
          <div v-loading="batchesLoading" class="imp-batch-list">
            <div v-if="!batchesLoading && !batches.length" class="imp-empty">
              暂无历史导入批次
            </div>
            <div
              v-for="b in batches"
              :key="b.id"
              class="imp-batch-row"
              @click="emit('open-batch', b.id)"
            >
              <div class="imp-batch-main">
                <span class="imp-batch-name">{{ b.title || `批次 #${b.id}` }}</span>
                <span class="imp-batch-meta">
                  {{ b.detected_count }} 题 · 已入库 {{ b.confirmed_count }} · {{ statusLabel(b.status) }}
                </span>
              </div>
              <el-button
                link
                type="danger"
                size="small"
                @click.stop="handleDeleteBatch(b)"
              >
                删
              </el-button>
            </div>
            <el-button
              v-if="batchesHasMore"
              class="imp-load-more"
              size="small"
              text
              :loading="batchesLoadingMore"
              @click="loadMoreBatches"
            >
              加载更多（{{ batches.length }}/{{ batchesTotal }}）
            </el-button>
          </div>
        </div>

        <slot name="training" />
      </aside>
    </div>

    <ImportExcelMappingDialog
      v-model="excelMapOpen"
      :headers="excelHeaders"
      :sample-rows="excelSamples"
      :guessed-map="excelGuessed"
      @confirm="(m) => { customColumnMap = m }"
    />
  </section>
</template>

<style scoped>
.imp__landing {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.imp-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.45fr) minmax(280px, 1fr);
  gap: 16px;
  align-items: start;
}
.imp-upload-card {
  padding: 18px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.imp-engine-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.imp-lbl {
  font-size: 13px;
  font-weight: 600;
  color: var(--zf-text-primary);
}
.imp-drop {
  width: 100%;
}
.imp-drop :deep(.el-upload-dragger) {
  padding: var(--zf-space-6) var(--zf-space-4);
  border-color: var(--zf-border-strong);
  border-radius: var(--zf-radius-md);
}
.imp-drop :deep(.el-upload-dragger:hover) {
  border-color: var(--zf-brand);
  background: var(--zf-brand-subtle);
}
.imp-filename {
  color: var(--zf-brand);
  font-weight: 600;
}
.imp-warn-line {
  font-size: 12px;
  color: var(--zf-text-secondary);
  background: var(--zf-bg-subtle);
  padding: 6px 10px;
  border-radius: var(--zf-radius-sm);
}
.imp-excel-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.imp-form-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}
.imp-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.imp-field label {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--zf-text-secondary);
}
.imp-ans-row {
  display: flex;
  align-items: center;
  gap: 8px;
}
.imp-ans-name {
  font-size: 12px;
  color: var(--zf-text-tertiary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 220px;
}
.imp-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}
.imp-upload-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-top: 6px;
  border-top: 1px solid var(--zf-border-subtle);
}
.imp-prog {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: var(--zf-space-3);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-subtle);
}
.imp-prog-head {
  display: flex;
  justify-content: space-between;
  font-size: 12.5px;
  color: var(--zf-text-secondary);
}
.imp-prog-err {
  margin: 0;
  font-size: 12px;
  color: var(--zf-danger);
}
.imp-side {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-3);
}
.imp-batches-card {
  padding: var(--zf-space-3);
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
}
.imp-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 13px;
  font-weight: 600;
  color: var(--zf-text-primary);
}
.imp-batch-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 360px;
  overflow-y: auto;
}
.imp-batch-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: var(--zf-space-2) var(--zf-space-3);
  border-radius: var(--zf-radius-md);
  border: 1px solid var(--zf-border-subtle);
  cursor: pointer;
  transition: background-color 0.15s, border-color 0.15s;
}
.imp-batch-row:hover {
  background: var(--zf-bg-hover);
  border-color: var(--zf-border);
}
.imp-batch-main {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.imp-batch-name {
  font-size: 13px;
  font-weight: 500;
  color: var(--zf-text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.imp-batch-meta {
  font-size: 11.5px;
  color: var(--zf-text-tertiary);
}
.imp-empty {
  padding: 28px var(--zf-space-3);
  text-align: center;
  font-size: 12.5px;
  color: var(--zf-text-tertiary);
}
.imp-load-more {
  width: 100%;
  margin-top: 2px;
}
.imp-train-card {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: var(--zf-space-3) var(--zf-space-4);
  border-radius: var(--zf-radius-lg);
  border: 1px solid var(--zf-border);
  background: var(--zf-bg-surface);
  cursor: pointer;
}
.imp-train-card:hover {
  border-color: var(--zf-brand);
}
.imp-train-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--zf-text-primary);
}
.imp-train-count {
  font-size: 12px;
  color: var(--zf-brand);
}
.imp-page-inspect {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  border-radius: var(--zf-radius-md);
  border: 1px solid var(--zf-border-subtle);
  background: var(--zf-bg-subtle);
}
.imp-pi-head {
  font-size: 12.5px;
  color: var(--zf-text-secondary);
}
.imp-pi-summary .is-ans {
  color: #16a34a;
  font-weight: 600;
}
.imp-pi-summary .is-sheet {
  color: #d97706;
  font-weight: 600;
}
.imp-pi-strip {
  display: flex;
  gap: 8px;
  overflow-x: auto;
  padding-bottom: 2px;
}
.imp-pi-card {
  flex: 0 0 74px;
  display: flex;
  flex-direction: column;
  border-radius: 6px;
  border: 1.5px solid var(--zf-border);
  background: #fff;
  overflow: hidden;
  cursor: pointer;
  user-select: none;
  transition: border-color 0.15s, transform 0.12s;
}
.imp-pi-card:hover {
  transform: translateY(-1px);
}
.imp-pi-card.is-paper {
  border-color: #3b82f6;
}
.imp-pi-card.is-answer_key {
  border-color: #16a34a;
}
.imp-pi-card.is-answer_sheet {
  border-color: #9ca3af;
  opacity: 0.72;
}
.imp-pi-card img {
  width: 74px;
  height: 98px;
  object-fit: cover;
  display: block;
}
.imp-pi-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 2px 5px;
  font-size: 11px;
  font-weight: 600;
  background: #f8fafc;
}
.imp-pi-card.is-paper .imp-pi-badge {
  color: #2563eb;
}
.imp-pi-card.is-answer_key .imp-pi-badge {
  color: #16a34a;
}
.imp-pi-card.is-answer_sheet .imp-pi-badge {
  color: #6b7280;
}
</style>
