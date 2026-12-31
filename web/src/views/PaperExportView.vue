<script setup lang="ts">
/**
 * 试卷预览与导出页（`P1-62b` / 契约 v3.2）。
 *
 * 左：版式参数（`PaperLayoutForm`）  右：预览（试卷 / 参考答案 / 答案与解析）
 */
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  computed,
  onBeforeUnmount,
  onMounted,
  ref,
  watch,
} from 'vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'

import * as P from '@/api/paper'
import PaperAnswerPreview from '@/components/paper/PaperAnswerPreview.vue'
import PaperLayoutForm from '@/components/paper/PaperLayoutForm.vue'
import PaperPreviewCanvas from '@/components/paper/PaperPreviewCanvas.vue'
import PageHeader from '@/components/ui/PageHeader.vue'

const route = useRoute()
const router = useRouter()
const paperId = computed(() => Number(route.params.id))

/** 与后端 `DEFAULT_LAYOUT` 对齐的客户端初值（全局舒适默认值）。 */
const DEFAULT_CONFIG: P.PaperLayoutConfig = {
  page_size: 'A4',
  orientation: 'PORTRAIT',
  margin_mm: 20,
  line_spacing: 1.5,
  base_font_pt: 10.5,
  title_font_pt: 16,
  title_text: '',
  show_title: true,
  student_fields: ['学号', '班级', '姓名'],
  student_line_extra: '',
  notes_text: '',
  show_notes: false,
  show_page_number: true,
  page_number_align: 'center',
  answer_bracket: true,
  show_score: true,
  option_font_pt: null,
  option_cols_default: null,
  option_indent_mm: 4,
  section_space_before_mm: 4,
  section_space_after_mm: 2,
  question_gap_mm: 1.5,
  column_count: 1,
  column_gap_mm: 12,
  show_column_divider: true,
  show_binding_line: false,
  binding_width_mm: 22,
  subjective_blank_mm: 0,
  show_running_head: false,
  option_cols_by_seq: {},
  blank_blocks: [],
}

const paper = ref<P.PaperDetail | null>(null)
const cfg = ref<P.PaperLayoutConfig>({ ...DEFAULT_CONFIG })
const savedCfgSnapshot = ref<P.PaperLayoutConfig>({ ...DEFAULT_CONFIG })
const layout = ref<P.PaperLayoutResult | null>(null)
const answerKey = ref<P.PaperAnswerKey | null>(null)
const answerLoading = ref(false)

const viewMode = ref<'paper' | 'answer' | 'analysis'>('paper')
const includeStemInAnalysis = ref(true)
const twoPage = ref(false)
const currentPage = ref(1)
const canvasRef = ref<InstanceType<typeof PaperPreviewCanvas> | null>(null)

const loading = ref(true)
const previewing = ref(false)
const exporting = ref('')
const saving = ref(false)
const error = ref('')
const dirty = ref(false)
const zoomPercent = ref<number | null>(null)

let syncing = true
let reqSeq = 0
let timer: ReturnType<typeof setTimeout> | null = null
let nextDelay = 400

const items = computed(() => paper.value?.items ?? [])
const questionOptions = computed(() =>
  items.value.map((it) => ({
    seq: it.seq,
    label: it.stem_preview || '',
    type: it.question_type,
  })),
)
const CHOICE_TYPES = new Set([
  'SINGLE_CHOICE', 'MULTIPLE_CHOICE', 'MULTI_CHOICE',
])
const choiceQuestions = computed(() =>
  items.value
    .filter((it) => CHOICE_TYPES.has(it.question_type))
    .map((it) => ({
      seq: it.seq,
      preview: (it.stem_preview || '').slice(0, 20),
      type: it.question_type,
    })),
)

const issues = computed(() => layout.value?.issues ?? [])
const blockingLocal = computed<P.LayoutIssue[]>(() =>
  items.value.length
    ? []
    : [{
        code: 'PAPER.NO_QUESTIONS',
        message: '这份试卷还没有题，无法导出。请先回组卷页加题。',
        blocking: true,
      }],
)
const blocking = computed(() => [
  ...blockingLocal.value,
  ...issues.value.filter((i) => i.blocking),
])
const warnings = computed(() => issues.value.filter((i) => !i.blocking))
const pageCount = computed(() => layout.value?.page_count ?? 0)

function mergeSaved(raw: Record<string, unknown> | undefined): P.PaperLayoutConfig {
  return { ...DEFAULT_CONFIG, ...(raw as P.PaperLayoutConfig ?? {}) }
}

function cloneCfg(c: P.PaperLayoutConfig): P.PaperLayoutConfig {
  return JSON.parse(JSON.stringify(c)) as P.PaperLayoutConfig
}

watch(
  cfg,
  () => {
    if (syncing) return
    dirty.value = true
    if (timer) clearTimeout(timer)
    const delay = nextDelay
    nextDelay = 400
    timer = setTimeout(() => {
      timer = null
      void refreshPreview()
    }, delay)
  },
  { deep: true },
)

watch(viewMode, (m) => {
  if (m !== 'paper' && !answerKey.value) {
    void loadAnswerKey()
  }
})

function onInteract(kind: 'input' | 'slider'): void {
  nextDelay = kind === 'slider' ? 200 : 400
}

function applyPreset(preset: 'a4_1col' | 'a3_2col' | 'b5_compact'): void {
  if (preset === 'a4_1col') {
    Object.assign(cfg.value, {
      page_size: 'A4',
      orientation: 'PORTRAIT',
      column_count: 1,
      show_binding_line: false,
      margin_mm: 20,
      line_spacing: 1.5,
      base_font_pt: 10.5,
      option_indent_mm: 4,
      section_space_before_mm: 4,
      section_space_after_mm: 2,
      question_gap_mm: 1.5,
    })
  } else if (preset === 'a3_2col') {
    Object.assign(cfg.value, {
      page_size: 'A3',
      orientation: 'LANDSCAPE',
      column_count: 2,
      column_gap_mm: 12,
      show_column_divider: true,
      show_binding_line: true,
      binding_width_mm: 22,
      margin_mm: 16,
      line_spacing: 1.4,
      base_font_pt: 10,
      option_indent_mm: 4,
      section_space_before_mm: 4,
      section_space_after_mm: 2,
      question_gap_mm: 1.5,
    })
  } else {
    Object.assign(cfg.value, {
      page_size: 'B5',
      orientation: 'PORTRAIT',
      column_count: 1,
      show_binding_line: false,
      margin_mm: 14,
      line_spacing: 1.35,
      base_font_pt: 9.5,
      option_indent_mm: 3,
      section_space_before_mm: 3,
      section_space_after_mm: 1.5,
      question_gap_mm: 1,
    })
  }
}

function applyDensity(density: 'compact' | 'comfortable' | 'loose'): void {
  if (density === 'compact') {
    Object.assign(cfg.value, {
      margin_mm: 14,
      line_spacing: 1.3,
      option_indent_mm: 3,
      section_space_before_mm: 2.5,
      section_space_after_mm: 1,
      question_gap_mm: 0.5,
    })
  } else if (density === 'comfortable') {
    Object.assign(cfg.value, {
      margin_mm: 20,
      line_spacing: 1.5,
      option_indent_mm: 4,
      section_space_before_mm: 4,
      section_space_after_mm: 2,
      question_gap_mm: 1.5,
    })
  } else {
    Object.assign(cfg.value, {
      margin_mm: 24,
      line_spacing: 1.8,
      option_indent_mm: 6,
      section_space_before_mm: 6,
      section_space_after_mm: 3,
      question_gap_mm: 3,
    })
  }
}

function undoChanges(): void {
  cfg.value = cloneCfg(savedCfgSnapshot.value)
  dirty.value = false
  void refreshPreview()
  ElMessage.success('已撤销未保存改动')
}

function resetDefaults(): void {
  cfg.value = cloneCfg(DEFAULT_CONFIG)
  ElMessage.info('已恢复默认版式（保存后生效）')
}

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    paper.value = await P.getPaper(paperId.value)
    syncing = true
    cfg.value = mergeSaved(paper.value.layout_config)
    await refreshPreview({ initial: true })
  } catch (e) {
    error.value = e instanceof Error ? e.message : '加载失败'
  } finally {
    loading.value = false
  }
}

async function loadAnswerKey(): Promise<void> {
  answerLoading.value = true
  try {
    answerKey.value = await P.getPaperAnswerKey(paperId.value)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '加载答案与解析失败')
  } finally {
    answerLoading.value = false
  }
}

async function refreshPreview(
  opts: { initial?: boolean } = {},
): Promise<void> {
  const seq = ++reqSeq
  previewing.value = true
  error.value = ''
  try {
    const res = await P.previewPaperLayout(paperId.value, cfg.value)
    if (seq !== reqSeq) return
    layout.value = res
    if (opts.initial) {
      syncing = true
      const merged = mergeSaved({ ...res.config })
      cfg.value = merged
      savedCfgSnapshot.value = cloneCfg(merged)
      await new Promise((r) => setTimeout(r, 0))
      syncing = false
      dirty.value = false
    }
    await loadImages(res)
  } catch (e) {
    if (seq !== reqSeq) return
    error.value = e instanceof Error ? e.message : '排版计算失败'
  } finally {
    if (seq === reqSeq) previewing.value = false
  }
}

const imageUrls = ref<Record<number, string>>({})
const objectUrls: string[] = []
const pendingImages = new Set<number>()
let alive = true

async function loadImages(lay: P.PaperLayoutResult): Promise<void> {
  const ids: number[] = []
  const seen = new Set<number>()
  for (const p of lay.pages) {
    for (const b of p.blocks) {
      if (b.asset_id && !seen.has(b.asset_id) && !imageUrls.value[b.asset_id] && !pendingImages.has(b.asset_id)) {
        seen.add(b.asset_id)
        ids.push(b.asset_id)
      }
    }
  }
  const concurrency = 6
  for (let i = 0; i < ids.length; i += concurrency) {
    const chunk = ids.slice(i, i + concurrency)
    await Promise.all(
      chunk.map(async (id) => {
        pendingImages.add(id)
        try {
          const blob = await P.getAssetBlob(id)
          if (!alive) return
          const url = URL.createObjectURL(blob)
          objectUrls.push(url)
          imageUrls.value = { ...imageUrls.value, [id]: url }
        } catch {
          // 缺图不阻断
        } finally {
          pendingImages.delete(id)
        }
      }),
    )
  }
}

onBeforeUnmount(() => {
  alive = false
  if (timer) clearTimeout(timer)
  for (const url of objectUrls) URL.revokeObjectURL(url)
  objectUrls.length = 0
  imageUrls.value = {}
})

async function save(): Promise<boolean> {
  saving.value = true
  try {
    const updated = await P.saveLayoutConfig(paperId.value, cfg.value)
    paper.value = updated
    syncing = true
    const merged = mergeSaved(updated.layout_config)
    cfg.value = merged
    savedCfgSnapshot.value = cloneCfg(merged)
    await new Promise((r) => setTimeout(r, 0))
    syncing = false
    dirty.value = false
    ElMessage.success('版式已保存')
    return true
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '保存失败')
    return false
  } finally {
    saving.value = false
  }
}

type ExportTarget =
  | 'paper-pdf'
  | 'paper-docx'
  | 'answer-pdf'
  | 'answer-docx'
  | 'analysis-pdf'
  | 'analysis-docx'

async function doExportTarget(target: ExportTarget): Promise<void> {
  if (dirty.value && target.startsWith('paper-')) {
    try {
      await ElMessageBox.confirm(
        '当前面板参数尚未保存。导出会使用当前参数；可以先保存到试卷，或不保存直接导出。',
        '有未保存的版式改动',
        {
          confirmButtonText: '保存并导出',
          cancelButtonText: '不保存，直接导出',
          distinguishCancelAndClose: true,
          type: 'warning',
        },
      )
      const ok = await save()
      if (!ok) return
    } catch (action) {
      if (action !== 'cancel') return
    }
  }
  exporting.value = target
  try {
    if (target === 'paper-pdf') {
      await P.exportPaper(paperId.value, 'pdf', { layout: cfg.value })
      ElMessage.success('已开始下载试卷 PDF')
    } else if (target === 'paper-docx') {
      await P.exportPaper(paperId.value, 'docx', { layout: cfg.value })
      ElMessage.success('已开始下载试卷 Word')
    } else if (target === 'answer-pdf') {
      await P.exportAnswer(paperId.value, { format: 'pdf', mode: 'answer', layout: cfg.value })
      ElMessage.success('已开始下载参考答案 PDF')
    } else if (target === 'answer-docx') {
      await P.exportAnswer(paperId.value, { format: 'docx', mode: 'answer', layout: cfg.value })
      ElMessage.success('已开始下载参考答案 Word')
    } else if (target === 'analysis-pdf') {
      await P.exportAnswer(paperId.value, {
        format: 'pdf',
        mode: 'analysis',
        include_stem: includeStemInAnalysis.value,
        layout: cfg.value,
      })
      ElMessage.success('已开始下载答案与解析 PDF')
    } else {
      await P.exportAnswer(paperId.value, {
        format: 'docx',
        mode: 'analysis',
        include_stem: includeStemInAnalysis.value,
        layout: cfg.value,
      })
      ElMessage.success('已开始下载答案与解析 Word')
    }
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '导出失败')
  } finally {
    exporting.value = ''
  }
}

function primaryExport(fmt: 'pdf' | 'docx'): void {
  const target: ExportTarget = `${viewMode.value}-${fmt}`
  void doExportTarget(target)
}

const primaryWordLabel = computed(() => {
  if (viewMode.value === 'answer') return '导出答案 Word'
  if (viewMode.value === 'analysis') return '导出解析 Word'
  return '导出 Word'
})
const primaryPdfLabel = computed(() => {
  if (viewMode.value === 'answer') return '导出答案 PDF'
  if (viewMode.value === 'analysis') return '导出解析 PDF'
  return '导出 PDF'
})

function goBack(): void {
  if (window.history.length > 1) {
    router.back()
  } else {
    void router.push({ name: 'PaperCompose', params: { id: paperId.value } })
  }
}

function goCompose(): void {
  void router.push({ name: 'PaperCompose', params: { id: paperId.value } })
}

function stepPage(delta: number): void {
  const next = Math.min(Math.max(currentPage.value + delta, 1), Math.max(pageCount.value, 1))
  canvasRef.value?.scrollToPage(next)
}

onBeforeRouteLeave(async () => {
  if (!dirty.value) return true
  try {
    await ElMessageBox.confirm(
      '有未保存的版式改动，离开后会丢失。确定离开？',
      '离开页面',
      { confirmButtonText: '离开', cancelButtonText: '留在本页' },
    )
    return true
  } catch {
    return false
  }
})

function onBeforeUnload(e: BeforeUnloadEvent): void {
  if (!dirty.value) return
  e.preventDefault()
  e.returnValue = ''
}

onMounted(() => {
  window.addEventListener('beforeunload', onBeforeUnload)
  void load()
})
onBeforeUnmount(() => window.removeEventListener('beforeunload', onBeforeUnload))
</script>

<template>
  <div v-loading="loading" class="pex">
    <PageHeader>
      <template #title>
        <div class="pex__title-row">
          <el-button size="small" plain @click="goBack">← 返回</el-button>
          <el-button size="small" text type="primary" @click="goCompose">进入组卷</el-button>
          <span>{{ paper?.title ?? '试卷导出' }}</span>
          <el-tag
            v-if="paper" size="small"
            :type="P.PAPER_STATUS_TONE[paper.status]"
          >
            {{ P.PAPER_STATUS_LABEL[paper.status] }}
          </el-tag>
          <el-tag v-if="dirty" size="small" type="warning">未保存</el-tag>
        </div>
      </template>
      <template #desc>
        {{ pageCount }} 页 · {{ layout?.page_width_mm ?? '—' }}×{{ layout?.page_height_mm ?? '—' }}mm
        · {{ (cfg.column_count ?? 1) > 1 ? `${cfg.column_count}栏` : '单栏' }}
        <template v-if="cfg.show_binding_line"> · 左侧密封装订线</template>
      </template>
      <template #actions>
        <el-button v-if="dirty" @click="undoChanges">撤销改动</el-button>
        <el-button @click="resetDefaults">恢复默认</el-button>
        <el-button :loading="saving" @click="save">保存版式</el-button>
        <el-button
          :loading="exporting.endsWith('-docx')"
          :disabled="!!blocking.length"
          @click="primaryExport('docx')"
        >
          {{ primaryWordLabel }}
        </el-button>
        <el-button
          type="primary"
          :loading="exporting.endsWith('-pdf')"
          :disabled="!!blocking.length"
          @click="primaryExport('pdf')"
        >
          {{ primaryPdfLabel }}
        </el-button>
        <el-dropdown trigger="click" @command="(c: any) => doExportTarget(c)">
          <el-button>更多导出</el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="paper-pdf" :disabled="!!blocking.length">
                导出试卷 PDF
              </el-dropdown-item>
              <el-dropdown-item command="paper-docx" :disabled="!!blocking.length">
                导出试卷 Word
              </el-dropdown-item>
              <el-dropdown-item command="answer-pdf" divided :disabled="!!blocking.length">
                导出参考答案 PDF
              </el-dropdown-item>
              <el-dropdown-item command="answer-docx" :disabled="!!blocking.length">
                导出参考答案 Word
              </el-dropdown-item>
              <el-dropdown-item command="analysis-pdf" divided :disabled="!!blocking.length">
                导出答案与解析 PDF
              </el-dropdown-item>
              <el-dropdown-item command="analysis-docx" :disabled="!!blocking.length">
                导出答案与解析 Word
              </el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </template>
    </PageHeader>

    <el-alert
      v-if="error" type="error" :title="error" show-icon
      :closable="false" class="pex__dirty"
    />

    <!-- ── 左参数 / 右预览 ── -->
    <div class="pex__body">
      <aside class="pex__left">
        <PaperLayoutForm
          v-model="cfg"
          v-model:include-stem="includeStemInAnalysis"
          :paper-title="paper?.title ?? ''"
          :question-options="questionOptions"
          :choice-questions="choiceQuestions"
          :view-mode="viewMode"
          @interact="onInteract"
          @apply-preset="applyPreset"
          @apply-density="applyDensity"
        />
      </aside>

      <section class="pex__right">
        <div class="pex__toolbar">
          <div class="pex__tool-group">
            <el-radio-group v-model="viewMode" size="small">
              <el-radio-button value="paper">试卷</el-radio-button>
              <el-radio-button value="answer">参考答案</el-radio-button>
              <el-radio-button value="analysis">答案与解析</el-radio-button>
            </el-radio-group>
          </div>

          <div v-if="viewMode === 'paper'" class="pex__tool-group">
            <span v-if="previewing" class="zf-dim">排版中…</span>
            <template v-else-if="pageCount > 0">
              <el-button size="small" :disabled="currentPage <= 1" @click="stepPage(-1)">
                ‹
              </el-button>
              <span class="zf-dim">{{ currentPage }} / {{ pageCount }} 页</span>
              <el-button size="small" :disabled="currentPage >= pageCount" @click="stepPage(1)">
                ›
              </el-button>
            </template>
            <el-button
              size="small"
              :type="twoPage ? 'primary' : 'default'"
              plain
              @click="twoPage = !twoPage"
            >
              {{ twoPage ? '单页' : '双页' }}
            </el-button>
            <el-select
              :model-value="zoomPercent === null ? 'fit' : zoomPercent"
              size="small" style="width: 106px"
              @update:model-value="(v: string | number) =>
                zoomPercent = v === 'fit' ? null : Number(v)"
            >
              <el-option label="适应宽度" value="fit" />
              <el-option label="50%" :value="50" />
              <el-option label="75%" :value="75" />
              <el-option label="100%" :value="100" />
              <el-option label="125%" :value="125" />
              <el-option label="150%" :value="150" />
            </el-select>
          </div>
        </div>

        <div class="pex__canvas">
          <PaperPreviewCanvas
            v-if="viewMode === 'paper'"
            ref="canvasRef"
            :layout="layout"
            :zoom-percent="zoomPercent"
            :image-urls="imageUrls"
            :loading="previewing"
            :two-page="twoPage"
            @update:current-page="(p: number) => currentPage = p"
          />
          <PaperAnswerPreview
            v-else
            :answer-key="answerKey"
            :mode="viewMode"
            :include-stem="includeStemInAnalysis"
            :loading="answerLoading"
            :base-font-pt="cfg.base_font_pt"
            :line-spacing="cfg.line_spacing"
            :title-text="cfg.title_text"
          />
        </div>
      </section>
    </div>

    <!-- ── 底部问题区：仅在有阻断或告警时显示，平时让出预览空间 ── -->
    <div v-if="blocking.length || warnings.length" class="pex__issues">
      <div v-if="blocking.length" class="pex__issues-col">
        <div class="pex__issues-title pex__issues-title--block">
          阻断项 {{ blocking.length }}
        </div>
        <div
          v-for="i in blocking" :key="`b-${i.code}`"
          class="pex__issue pex__issue--block"
        >
          <b>{{ i.code }}</b> {{ i.message }}
        </div>
      </div>
      <div v-if="warnings.length" class="pex__issues-col">
        <div class="pex__issues-title pex__issues-title--warn">
          告警项 {{ warnings.length }}
        </div>
        <div
          v-for="i in warnings" :key="`w-${i.code}`"
          class="pex__issue pex__issue--warn"
        >
          <b>{{ i.code }}</b> {{ i.message }}
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.pex {
  display: flex;
  flex-direction: column;
  gap: 8px;
  height: calc(100vh - 88px);
  min-height: 520px;
}
.pex__title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.pex__dirty { margin: 0; }

.pex__body {
  display: grid;
  grid-template-columns: 380px 1fr;
  gap: 12px;
  flex: 1;
  min-height: 0;
}
.pex__left {
  display: flex;
  flex-direction: column;
  overflow: hidden;
  padding-right: 6px;
  border-right: 1px solid var(--zf-border);
  min-height: 0;
}
.pex__right { display: flex; flex-direction: column; min-width: 0; min-height: 0; }
.pex__toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding-bottom: 6px;
  flex-wrap: wrap;
}
.pex__tool-group {
  display: flex;
  align-items: center;
  gap: 8px;
}
.pex__canvas { flex: 1; min-height: 0; }

.pex__issues {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
  gap: 12px;
  max-height: 130px;
  overflow: auto;
  border-top: 1px solid var(--zf-border);
  padding-top: 6px;
}
.pex__issues-col { min-width: 0; }
.pex__issues-title { font-size: 12px; font-weight: 700; margin-bottom: 4px; }
.pex__issues-title--block { color: #b91c1c; }
.pex__issues-title--warn { color: #b45309; }
.pex__issue {
  font-size: 12px;
  line-height: 1.5;
  padding: 3px 8px;
  border-radius: 4px;
  margin-bottom: 4px;
  word-break: break-word;
}
.pex__issue--block { background: #fef2f2; color: #991b1b; }
.pex__issue--warn { background: #fffbeb; color: #92400e; }
</style>
