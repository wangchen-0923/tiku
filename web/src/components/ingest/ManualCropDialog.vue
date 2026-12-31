<script setup lang="ts">
/**
 * 手动切题对话框（V-101）—— 自动切题漏掉的题，用框补回来。
 *
 * ★★ 为什么需要它：
 *   自动切题按「大题标题 + 题号」分块。一道没有 ABCD 选项、标题又写成
 *   `2. 分析题` 的大题很容易整段漏掉或被并进上一题。而老师**看得出来** ——
 *   他在画布上一框就知道是哪几行。缺的只是一个「把这几行存成一道题」的按钮。
 *
 * ★★ 为什么分两步（看一眼 → 存下来）：
 *   后端识别接口是故意只读的（识别即写库会让「框歪一次」直接变成
 *   「库里错一条」）。所以先 `recognize` 给老师看题干/选项/答案，
 *   他确认框对了再 `createManualItem` 落库。合成一个请求就回到了那个坑里。
 *
 * ★★ 为什么画布上要画出**已录的题**：
 *   手动补题最常见的错不是框歪，而是**框到已经存在的题**（自动切题切过的
 *   那几道正好在它旁边）。看不清边界就会重复录，重复录的题在列表里
 *   和正常题长得一模一样，直到组卷时才发现两道一样的题。
 *
 * ★★ 几何一律交给后端：这里只把 `SelectionCanvas` 给的**页图 px**
 *   原样传上去。前端再做一次换算，就会出现两套坐标口径。
 */
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

import * as I from '@/api/ingest'
import type { IngestItem, RecognizeResult } from '@/api/ingest'
import SelectionCanvas from '@/components/ingest/SelectionCanvas.vue'
import type { CanvasBox } from '@/components/ingest/SelectionCanvas.vue'
import { parseWarnings } from '@/constants/ingestWarnings'

const props = defineProps<{
  modelValue: boolean
  batchId: number
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  /** 新建成功：父组件负责插进列表并选中它 */
  (e: 'created', item: IngestItem): void
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

/** 题型：留空 = 让后端推断（推断结果会带告警让老师核对） */
const QTYPE_OPTIONS = Object.entries(I.QTYPE_LABELS).map(([value, label]) => ({
  value, label,
}))

// ── 页图 ──
const pages = ref<number[]>([])
const pageNo = ref(1)
const pageImage = ref('')
const pageW = ref(0)
const pageH = ref(0)
const loading = ref(false)

// ── 已录的题（画回画布，防止重复录）──
const existing = ref<CanvasBox[]>([])
const existingCount = ref(0)

// ── 本次框 ──
const rect = ref<number[] | null>(null)
const qtype = ref('')
const box = computed<CanvasBox[]>(() => {
  const out = [...existing.value]
  if (rect.value) out.push({ rect: rect.value, label: '新题', tone: 'draft' })
  return out
})

// ── 识别预览 ──
const preview = ref<RecognizeResult | null>(null)
const previewing = ref(false)
const submitting = ref(false)

/** 预览里的告警已经过「码 → 人话」转换，不再把 `EMPTY_RECT:` 这种糊给老师 */
const previewNotes = computed(() =>
  parseWarnings(preview.value?.warnings || []).map((n) => n.text))

function revoke(url: string): void {
  if (url.startsWith('blob:')) URL.revokeObjectURL(url)
}

function resetLocal(): void {
  rect.value = null
  preview.value = null
  existing.value = []
  existingCount.value = 0
  qtype.value = ''
}

async function loadPages(): Promise<void> {
  try {
    const res = await I.listPages(props.batchId)
    if (!res.rebuildable || !res.pages.length) {
      ElMessage.warning('这套卷没有页表（旧版本导入的），请重新上传原卷后再手动切题')
      pages.value = []
      return
    }
    pages.value = res.pages.map((p) => p.page_no).filter((n) => n > 0)
    pageNo.value = pages.value[0] ?? 1
    await loadPage()
  } catch (e) {
    ElMessage.error(`页列表加载失败：${(e as Error).message}`)
  }
}

async function loadPage(): Promise<void> {
  loading.value = true
  try {
    const url = await I.fetchPageImage(props.batchId, pageNo.value)
    revoke(pageImage.value)
    pageImage.value = url
    const d = await I.getPage(props.batchId, pageNo.value)
    pageW.value = d.width
    pageH.value = d.height
    resetLocal()
    // ★ 已录的题画回去：`bbox` 为空的是老批次（没记框），只计数不画
    existing.value = d.items
      .filter((x) => Array.isArray(x.bbox) && x.bbox.length === 4)
      .map((x) => ({
        rect: x.bbox as number[],
        label: `第${x.seq}题`,
        tone: 'done' as const,
      }))
    existingCount.value = d.items.length
  } catch (e) {
    ElMessage.error(`第 ${pageNo.value} 页加载失败：${(e as Error).message}`)
  } finally {
    loading.value = false
  }
}

function onSelect(r: number[]): void {
  // 一次只留一个框：这是「切一道题」，框完两个要么重框要么分两次提交
  rect.value = r
  preview.value = null
}

/** 看一眼：只识别，不落库 */
async function doPreview(): Promise<void> {
  if (!rect.value) {
    ElMessage.warning('先在左边拖出一个框')
    return
  }
  previewing.value = true
  try {
    const res = await I.recognize(props.batchId, {
      page: pageNo.value,
      rect: rect.value,
      field: 'ITEM',
      qtype: qtype.value,
    })
    preview.value = res
    // ★ 用**后端吸附后**的框重画：用鼠标拖出来的那个，屏幕上看到的边界
    //   与实际识别范围不一致，老师会以为「识别漏字了」。
    if (Array.isArray(res.bbox) && res.bbox.length === 4) rect.value = res.bbox
  } catch (e) {
    ElMessage.error(`识别失败：${(e as Error).message}`)
  } finally {
    previewing.value = false
  }
}

async function submit(): Promise<void> {
  if (!rect.value) return
  submitting.value = true
  try {
    const res = await I.createManualItem(props.batchId, {
      page: pageNo.value,
      rect: rect.value,
      qtype: qtype.value || undefined,
    })
    emit('created', res.item)
    ElMessage.success(`已切成第 ${res.item.seq} 题，请核对`)
    visible.value = false
  } catch (e) {
    ElMessage.error(`切题失败：${(e as Error).message}`)
  } finally {
    submitting.value = false
  }
}

watch(() => props.modelValue, (open) => {
  if (!open) {
    resetLocal()
    revoke(pageImage.value)
    pageImage.value = ''
    return
  }
  void loadPages()
})
</script>

<template>
  <el-dialog v-model="visible" title="手动切题" width="1080px"
    append-to-body destroy-on-close>
    <div class="mcd">
      <section class="mcd__viewer">
        <div class="mcd__pager">
          <el-button size="small" :disabled="pageNo <= (pages[0] ?? 1) || loading"
            @click="pageNo = Math.max(pages[0] ?? 1, pageNo - 1); loadPage()">
            上一页
          </el-button>
          <span class="mcd__hint">
            第 {{ pageNo }} 页
            <template v-if="pages.length"> / 共 {{ pages.length }} 页</template>
          </span>
          <el-button size="small"
            :disabled="pageNo >= (pages[pages.length - 1] ?? 1) || loading"
            @click="pageNo = Math.min(pages[pages.length - 1] ?? 1, pageNo + 1); loadPage()">
            下一页
          </el-button>
        </div>
        <div v-if="loading" class="mcd__empty">加载页图…</div>
        <SelectionCanvas v-else-if="pageImage" :src="pageImage"
          :width="pageW" :height="pageH" :boxes="box"
          :busy="previewing || submitting" @select="onSelect" />
        <div v-else class="mcd__empty">没有可切题的页图</div>
        <p class="mcd__hint">
          在图上拖出一个框，把一道题（题干 + 选项 + 答案）整段圈进来。
          蓝色框是已经录过的题，别重复框。
          <template v-if="existingCount">
            本页已录 {{ existingCount }} 道。
          </template>
        </p>
      </section>

      <section class="mcd__panel">
        <div class="mcd__block">
          <h4>框</h4>
          <p v-if="rect" class="mcd__hint">
            {{ Math.round(rect[2] - rect[0]) }} × {{ Math.round(rect[3] - rect[1]) }} px
          </p>
          <p v-else class="mcd__hint">还没框</p>
          <div class="mcd__field">
            <label>题型</label>
            <el-select v-model="qtype" size="small" clearable
              placeholder="自动判断">
              <el-option v-for="q in QTYPE_OPTIONS" :key="q.value"
                :label="q.label" :value="q.value" />
            </el-select>
          </div>
          <p class="mcd__hint">
            分析题、计算题这类没有 ABCD 选项的，自动判断往往判不出来，手动选一下更准。
          </p>
          <div class="mcd__actions">
            <el-button :disabled="!rect" :loading="previewing"
              @click="doPreview">
              先看一眼
            </el-button>
          </div>
        </div>

        <div v-if="preview" class="mcd__block">
          <h4>识别结果</h4>
          <dl class="mcd__kv">
            <dt>题干</dt>
            <dd class="mcd__stem">{{ preview.value || '（空）' }}</dd>
            <dt>题型</dt>
            <dd>{{ I.QTYPE_LABELS[preview.qtype] || preview.qtype || '—' }}</dd>
            <template v-if="preview.options?.length">
              <dt>选项</dt>
              <dd>
                <span v-for="(o, i) in preview.options" :key="i" class="mcd__opt">
                  {{ o.label }}. {{ o.text }}
                </span>
              </dd>
            </template>
            <dt>答案</dt>
            <dd>{{ preview.answer_text || '（没识别到）' }}</dd>
          </dl>
          <ul v-if="previewNotes.length" class="mcd__notes">
            <li v-for="t in previewNotes" :key="t">{{ t }}</li>
          </ul>
          <p class="mcd__hint">
            这只是预览，还什么都没存。确认框对了再点下面那个按钮。
          </p>
        </div>
      </section>
    </div>

    <template #footer>
      <el-button @click="visible = false">取消</el-button>
      <el-button type="primary" :disabled="!rect" :loading="submitting"
        @click="submit">
        切成一道题
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.mcd {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 340px;
  gap: var(--zf-space-3);
}
.mcd__pager {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  margin-bottom: var(--zf-space-2);
}
.mcd__empty {
  padding: 48px 0;
  text-align: center;
  color: var(--zf-text-tertiary);
  border: 1px dashed var(--zf-border-subtle);
  border-radius: var(--zf-radius-md);
}
.mcd__hint {
  color: var(--zf-text-tertiary);
  font-size: 12px;
  margin: var(--zf-space-1) 0 0;
  line-height: 1.6;
}
.mcd__block {
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-md);
  padding: var(--zf-space-2);
  margin-bottom: var(--zf-space-2);
}
.mcd__block h4 { margin: 0 0 var(--zf-space-1); font-size: 13px; }
.mcd__field {
  display: grid;
  grid-template-columns: 48px minmax(0, 1fr);
  align-items: center;
  gap: var(--zf-space-1);
  margin-top: 6px;
  font-size: 12px;
}
.mcd__actions { margin-top: var(--zf-space-2); }
.mcd__kv {
  display: grid;
  grid-template-columns: 40px minmax(0, 1fr);
  gap: 4px var(--zf-space-1);
  margin: 0;
  font-size: 12px;
}
.mcd__kv dt { color: var(--zf-text-tertiary); }
.mcd__kv dd { margin: 0; color: var(--zf-text-primary); }
.mcd__stem { white-space: pre-wrap; word-break: break-word; }
.mcd__opt { display: block; }
.mcd__notes {
  margin: var(--zf-space-1) 0 0;
  padding-left: 16px;
  font-size: 12px;
  color: var(--zf-warning);
}
@media (max-width: 900px) {
  .mcd { grid-template-columns: minmax(0, 1fr); }
}
</style>
