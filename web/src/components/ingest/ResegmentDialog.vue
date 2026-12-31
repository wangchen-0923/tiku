<template>
  <el-dialog
    :model-value="modelValue"
    title="重新切题"
    width="1080px"
    append-to-body
    destroy-on-close
    @update:model-value="close"
  >
    <div class="rsg">
      <!-- 左：页图 + 框选 -->
      <div class="rsg__left">
        <div class="rsg__bar">
          <el-button size="small" :disabled="pageNo <= firstPage || loading"
            @click="gotoPage(pageNo - 1)">上一页</el-button>
          <span class="rsg__pageno">
            第 {{ pageNo }} 页
            <template v-if="pages.length"> / 共 {{ pages.length }} 页</template>
          </span>
          <el-button size="small" :disabled="pageNo >= lastPage || loading"
            @click="gotoPage(pageNo + 1)">下一页</el-button>
          <el-radio-group v-model="mode" size="small" class="rsg__mode">
            <el-radio-button value="item">整题</el-radio-button>
            <el-radio-button value="region">按类别</el-radio-button>
          </el-radio-group>
          <span class="rsg__hint">
            {{ mode === 'item'
              ? '在图上拖出这道题的范围'
              : '选类别后拖框，每类可以框多个' }}
          </span>
        </div>

        <!-- 类别选择：拖框前先表态「这一块是什么」，各块独立识别 -->
        <div v-if="mode === 'region'" class="rsg__kinds">
          <span class="rsg__kinds-label">这一块是：</span>
          <el-radio-group v-model="activeKind" size="small">
            <el-radio-button v-for="k in REGION_KINDS" :key="k.key"
              :value="k.key" :title="k.hint">
              {{ k.label }}
            </el-radio-button>
          </el-radio-group>
          <span class="rsg__hint">
            {{ REGION_KINDS.find((k) => k.key === activeKind)?.hint }}
          </span>
          <el-button size="small" text type="danger"
            :disabled="!regions.length" @click="regions = []; activeRegion = 0">
            清空框
          </el-button>
        </div>

        <div v-if="loading" class="rsg__loading">加载页图…</div>
        <SelectionCanvas
          v-else-if="pageImage"
          ref="canvasRef"
          :src="pageImage"
          :width="pageW"
          :height="pageH"
          :boxes="mode === 'region' ? regionBoxes : boxes"
          :editable="mode === 'region'"
          :busy="busy"
          @select="onSelect"
          @update:box="onRegionBox"
        />
        <div v-else class="rsg__loading">这一页没有可用页图（老批次需重新导入）</div>
      </div>

      <!-- 右：识别结果 -->
      <div class="rsg__right">
        <div class="rsg__row">
          <el-switch
            v-model="useAi"
            :disabled="busy || (mode === 'region' ? !textRegions.length : !rect)"
            active-text="AI 辅助"
            @change="onAiToggle"
          />
          <el-button size="small" type="primary" :loading="busy"
            :disabled="mode === 'region' ? !regions.length : !rect"
            @click="mode === 'region' ? runAllRegions() : run()">
            {{ mode === 'region' ? '识别全部' : '重新分析' }}
          </el-button>
        </div>
        <p class="rsg__tip">
          {{ mode === 'region'
            ? '每个框各自识别：题干/选项出文字，图片类只算边界（采纳时才裁图）。'
            : (useAi
              ? 'AI 会按框住的文字重判题型与字段；它会多说一句「这块里有几个小问」。'
              : '不开 AI 时按行切分，不花积分。') }}
        </p>

        <!-- ── 按类别：逐块列出类别、识别结果与错误 ── -->
        <template v-if="mode === 'region'">
          <div v-if="!regions.length" class="rsg__empty">
            选好上面的类别，在图上拖框。框完点「识别全部」。
          </div>
          <ul v-else class="rsg__regions">
            <li v-for="(r, i) in regions" :key="i" class="rsg__region"
              :class="{ 'is-active': i === activeRegion }"
              @click="activeRegion = i">
              <div class="rsg__region-head">
                <el-tag size="small" effect="plain">
                  {{ i + 1 }} {{ kindLabel(r.kind) }}
                </el-tag>
                <el-select :model-value="r.kind" size="small"
                  style="width: 110px" @click.stop
                  @update:model-value="(v: string) => setRegionKind(i, v as RegionKind)">
                  <el-option v-for="k in REGION_KINDS" :key="k.key"
                    :label="k.label" :value="k.key" />
                </el-select>
                <el-button size="small" text type="danger"
                  @click.stop="removeRegion(i)">删</el-button>
              </div>
              <div class="rsg__region-body">
                <span class="rsg__hint">
                  第 {{ r.page }} 页 ·
                  {{ Math.round(r.rect[2] - r.rect[0]) }}×{{ Math.round(r.rect[3] - r.rect[1]) }} px
                </span>
                <span v-if="r.error" class="rsg__err">{{ r.error }}</span>
                <span v-else-if="r.kind === 'STEM' || r.kind === 'OPTIONS'">
                  {{ !r.result ? '未识别' : (r.kind === 'STEM'
                    ? `题干 ${r.result.value.length} 字`
                    : `认出 ${r.result.options.length} 个选项`) }}
                </span>
                <span v-else-if="r.kind === 'OPTION_GROUP'">
                  {{ r.blocks.length
                    ? `采纳时切成 ${r.blocks.length} 张`
                    : '没找到分界（整块当一张）' }}
                </span>
                <span v-else>采纳时裁成一张图挂题干</span>
              </div>
            </li>
          </ul>
          <p class="rsg__tip">
            采纳只改你框过的类别：题干/选项走文本更新，图片类裁好图挂上。
          </p>
        </template>

        <template v-else>
        <div v-if="!result" class="rsg__empty">
          框好之后点「重新分析」。
        </div>
        <template v-else>
          <div class="rsg__badges">
            <el-tag size="small"
              :type="result.source === 'ai' ? 'primary' : 'info'" effect="plain">
              {{ result.source === 'ai' ? 'AI 判定' : '按行切分' }}
            </el-tag>
            <el-tag v-if="result.qtype" size="small" effect="plain">
              {{ result.qtype }}
            </el-tag>
            <el-tag v-if="result.sub_question_count >= 2" size="small"
              type="danger" effect="dark">
              这块有 {{ result.sub_question_count }} 个小问
            </el-tag>
          </div>

          <el-alert
            v-for="w in warnList" :key="w.code"
            :title="w.text" :type="alertTone(w.tone)" :closable="false"
            show-icon class="rsg__warn"
          />

          <div class="rsg__fields">
            <label class="rsg__label">框内原文（{{ result.line_count }} 行）</label>
            <pre class="rsg__raw">{{ result.raw_text || '（空）' }}</pre>

            <label class="rsg__label">题干</label>
            <div class="rsg__val">{{ result.value || '（空）' }}</div>

            <template v-if="result.options.length">
              <label class="rsg__label">选项</label>
              <div class="rsg__val">
                <div v-for="o in result.options" :key="o.label">
                  {{ o.label }}. {{ o.text }}
                </div>
              </div>
            </template>

            <template v-if="result.answer_text">
              <label class="rsg__label">答案</label>
              <div class="rsg__val">{{ result.answer_text }}</div>
            </template>

            <template v-if="result.analysis_text">
              <label class="rsg__label">解析</label>
              <div class="rsg__val">{{ result.analysis_text }}</div>
            </template>

            <template v-if="result.notes">
              <label class="rsg__label">判断依据</label>
              <div class="rsg__val rsg__val--muted">{{ result.notes }}</div>
            </template>

            <!-- 公式增强（第十轮）：改了什么、哪几处没敢改，都摆出来。
                 ★ 只给「改了」不给「可疑」会让老师以为公式已经校对过；
                   只给「可疑」不给「改了」会让他以为系统什么都没做。 -->
            <template v-if="result.formula_fixes?.length">
              <label class="rsg__label">公式写法已规范</label>
              <div class="rsg__val rsg__val--muted">
                <span v-for="(f, i) in result.formula_fixes" :key="i">
                  {{ f.field }}：{{ f.rule }} ×{{ f.count }}
                  <template v-if="i < result.formula_fixes.length - 1">；</template>
                </span>
              </div>
            </template>
            <template v-if="result.formula_suspects?.length">
              <label class="rsg__label">公式可能认错（未改动）</label>
              <div class="rsg__val rsg__err">
                <div v-for="(m, i) in result.formula_suspects" :key="i">
                  {{ m.hint }} —— 原文「{{ m.sample }}」
                </div>
              </div>
            </template>
          </div>
        </template>
        </template>
      </div>
    </div>

    <template #footer>
      <el-button @click="close(false)">取消</el-button>
      <el-button v-if="mode === 'region'" type="primary"
        :disabled="!regions.length" @click="adoptRegions">
        采纳这 {{ regions.length }} 块{{ figureRegions.length
          ? `（含 ${figureRegions.length} 处图片）` : '' }}
      </el-button>
      <el-button v-else type="primary" :disabled="!result" @click="adopt">
        采纳
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
/**
 * 单题重新框选（第六轮第 7 项）。
 *
 * ★★ 这个弹窗**不写库**：它只把「这块是什么」摆出来，采纳由调用方走
 *   既有的 `PATCH /ingest/items/{id}/`。理由和 `FigureCropDialog` 一样 ——
 *   框错一次很常见，识别即写库会让一次手抖直接变成库里错一条。
 *
 * ★★ AI 与规则两条通道都保留结果可见：
 *   · `useAi=false` → 后端只跑按行切分，不花积分；
 *   · `useAi=true`  → 额外调大模型重判。**失败时不冒充成功**：
 *     结果里 `ai.ok=false`，下面照常显示「按行切分」的结果，
 *     并用一条告警明说「AI 这次没成」。静默降级会让老师以为 AI 看过一遍。
 */
import { computed, nextTick, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import SelectionCanvas, { type CanvasBox } from './SelectionCanvas.vue'
import * as I from '@/api/ingest'
import { parseWarnings } from '@/constants/ingestWarnings'
import type { ParsedWarning } from '@/constants/ingestWarnings'

const props = defineProps<{
  modelValue: boolean
  item: I.IngestItem
  batchId: number
  /** 只进提示词做上下文，不影响判据 */
  courseName?: string
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  /** 老师点了采纳。**未写库** —— 由调用方转成 patch 并保存 */
  (e: 'adopt', result: I.ResegmentAdopt): void
}>()

const canvasRef = ref<InstanceType<typeof SelectionCanvas> | null>(null)
const pages = ref<number[]>([])
const pageNo = ref(1)
const pageImage = ref('')
const pageW = ref(0)
const pageH = ref(0)
const loading = ref(false)
const busy = ref(false)
const useAi = ref(false)
/** 当前框（页图 px）。老师新拖的框优先，没有就用题目自己的位置 */
const rect = ref<number[] | null>(null)
const result = ref<I.ResegmentResult | null>(null)

/* ══════════════════════════════════════════════════════════════
   按类别框选（第十轮第 2 项）
   ══════════════════════════════════════════════════════════════
   ★ 原来的「整题」模式只能框一个框、整块重判。而真实的错法常常是
     「题干对、选项错」「题干对、图缺」，整块重判会把对的部分也覆盖掉。
     按类别框选让老师**只指出哪一块是什么**，各块独立识别、独立采纳。
   ★ `STEM` / `OPTIONS` 走同一套 `resegmentItem`（文本通道）；
     `STEM_FIGURE` / `OPTION_GROUP` 只算几何（裁图在采纳时做），
     因为图片不需要「识别文字」。 */
type RegionKind = 'STEM' | 'OPTIONS' | 'STEM_FIGURE' | 'OPTION_GROUP'

const REGION_KINDS: Array<{ key: RegionKind; label: string; hint: string }> = [
  { key: 'STEM', label: '题干', hint: '只框题干文字' },
  { key: 'OPTIONS', label: '选项', hint: '框住 A–D 选项文字' },
  { key: 'STEM_FIGURE', label: '题干图片', hint: '框住题干里的图' },
  { key: 'OPTION_GROUP', label: '选项图组', hint: '框住并排的几个选项图，采纳时按序拆' },
]

interface Region {
  kind: RegionKind
  rect: number[]
  page: number
  result: I.ResegmentResult | null
  /** 选项图组：`suggest` 给的块（页图 px）；空=没找到分界，采纳时整块当一张 */
  blocks: number[][]
  error: string
}

const mode = ref<'item' | 'region'>('item')
const activeKind = ref<RegionKind>('STEM')
const regions = ref<Region[]>([])
const activeRegion = ref(0)

function kindLabel(kind: RegionKind): string {
  return REGION_KINDS.find((k) => k.key === kind)?.label ?? kind
}

/** 画布上画区域：带类别与序号，颜色按「文本类/图片类」分档 */
const regionBoxes = computed<CanvasBox[]>(() => regions.value.map((r, i) => ({
  rect: r.rect,
  label: `${i + 1} ${kindLabel(r.kind)}`,
  tone: (r.kind === 'STEM' || r.kind === 'OPTIONS') ? 'figure' : 'draft',
})))

const textRegions = computed(() => regions.value.filter(
  (r) => r.kind === 'STEM' || r.kind === 'OPTIONS'))

/** 采纳时会真的产生图片的区域数（采纳按钮的判据之一） */
const figureRegions = computed(() => regions.value.filter(
  (r) => r.kind === 'STEM_FIGURE' || r.kind === 'OPTION_GROUP'))

function addRegion(r: number[]): void {
  regions.value.push({
    kind: activeKind.value, rect: r, page: pageNo.value,
    result: null, blocks: [], error: '',
  })
  activeRegion.value = regions.value.length - 1
}

function removeRegion(i: number): void {
  regions.value.splice(i, 1)
  if (activeRegion.value >= regions.value.length) {
    activeRegion.value = Math.max(0, regions.value.length - 1)
  }
}

function setRegionKind(i: number, kind: RegionKind): void {
  const r = regions.value[i]
  if (!r) return
  r.kind = kind
  // 换了类别，旧结果不再对应当前类别 → 作废（留着会让人以为已经识别过）
  r.result = null
  r.blocks = []
  r.error = ''
}

/** 框被拖动/缩放后同步（区域坐标必须以画布为准） */
function onRegionBox(i: number, rect: number[]): void {
  const r = regions.value[i]
  if (!r) return
  r.rect = [...rect]
  r.result = null
  r.blocks = []
}

/**
 * 识别一个区域（只出预览）。
 *
 * ★ 文本类走 `resegmentItem`，图片类只算几何：
 *   图片不需要「识别文字」，`suggestMontage` 只回答「这块里有几个分界」。
 * ★ 选项图组找不到分界时**不报错**：整块当一张图仍然可以采纳
 *   （老师可能就是想框一张选项图），界面如实写「没找到分界」。
 */
async function runRegion(r: Region): Promise<void> {
  r.error = ''
  r.result = null
  if (r.kind === 'STEM' || r.kind === 'OPTIONS') {
    try {
      r.result = await I.resegmentItem(props.item.id, {
        page: r.page, rect: r.rect, useAi: useAi.value,
        courseName: props.courseName,
      })
      if (useAi.value && !r.result.ai.ok) {
        r.error = r.result.ai.reason || 'AI 这次没成，下面是按行切的结果'
      }
    } catch (e) {
      r.error = (e as Error).message
    }
    return
  }
  if (r.kind === 'OPTION_GROUP') {
    try {
      const s2 = await I.suggestMontage(props.batchId, {
        page: r.page, rect: r.rect,
      })
      r.blocks = s2.is_montage ? s2.blocks.map((b) => b.rect) : []
      if (!s2.is_montage) r.error = '没找到分界：采纳时整块当一张选项图'
    } catch (e) {
      r.error = (e as Error).message
    }
  }
}

async function runAllRegions(): Promise<void> {
  if (!regions.value.length) return
  busy.value = true
  try {
    for (const r of regions.value) await runRegion(r)
  } finally {
    busy.value = false
  }
}

const firstPage = computed(() => pages.value[0] ?? 1)
const lastPage = computed(() => pages.value[pages.value.length - 1] ?? 1)

/** 画布上画出来：题目原来的位置（灰色） + 老师刚框的（蓝色） */
const boxes = computed<CanvasBox[]>(() => {
  const out: CanvasBox[] = []
  const orig = props.item.bbox_px
  if (Array.isArray(orig) && orig.length === 4) {
    out.push({ rect: orig, label: '原位置', tone: 'done' })
  }
  if (rect.value) out.push({ rect: rect.value, label: '新框', tone: 'draft' })
  return out
})

/**
 * 告警码 → 人话与语气。
 *
 * ★ 走 `constants/ingestWarnings` 的 `parseWarnings`，**不在这里再写一张表**：
 *   自己按 `INGEST_WARNINGS[code]` 查会漏掉前缀码与未登记码的兜底，
 *   于是同一条告警在别处有话说、在这里显示裸码。
 */
const warnList = computed(() => parseWarnings(result.value?.warnings ?? []))

function alertTone(tone: ParsedWarning['tone']): 'warning' | 'error' | 'info' {
  if (tone === 'danger') return 'error'
  if (tone === 'warn') return 'warning'
  return 'info'
}

function revoke(url: string): void {
  if (url) URL.revokeObjectURL(url)
}

function close(v = false): void {
  emit('update:modelValue', v)
}

function onSelect(r: number[]): void {
  // ★ 按类别模式下，每拖一个框就是**加一个区域**（不是替换上一个框）：
  //   老师要框「题干 + 选项 + 一张图」，共三块。原来那套「一个框」的语义
  //   在这条动线上等于让他框三次、只剩最后一个。
  if (mode.value === 'region') {
    addRegion(r)
    return
  }
  rect.value = r
  // 换了框，旧结果就作废 —— 留着会让老师以为那是新框的结果
  result.value = null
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
    await nextTick()
    // 落到题目原来的位置；没有位置信息就适应窗口（并说出来，不假装定位过）
    const orig = props.item.bbox_px
    if (Array.isArray(orig) && orig.length === 4) {
      await canvasRef.value?.focusRect(orig)
    } else {
      canvasRef.value?.zoomFit()
    }
  } catch (e) {
    ElMessage.error(`第 ${pageNo.value} 页加载失败：${(e as Error).message}`)
  } finally {
    loading.value = false
  }
}

async function gotoPage(n: number): Promise<void> {
  if (n < firstPage.value || n > lastPage.value) return
  pageNo.value = n
  await loadPage()
}

async function run(): Promise<void> {
  if (!rect.value) return
  busy.value = true
  try {
    result.value = await I.resegmentItem(props.item.id, {
      page: pageNo.value,
      rect: rect.value,
      useAi: useAi.value,
      courseName: props.courseName,
    })
    if (useAi.value && !result.value.ai.ok) {
      // ★ 明确说出来，别让「AI 没成」看起来像「AI 判成这样」
      ElMessage.warning(result.value.ai.reason || 'AI 这次没成')
    }
  } catch (e) {
    ElMessage.error(`重新分析失败：${(e as Error).message}`)
  } finally {
    busy.value = false
  }
}

/**
 * 打开 AI 辅助就**立刻重分析一次**。
 *
 * ★ 这是需求原文的口径：「框选后，打开 AI 辅助，会调动大模型重新分析」。
 *   如果只切开关不重跑，老师会盯着上一次（按行切的）结果以为 AI 已经看过了
 *   —— 那是这个功能最容易骗到人的地方。
 */
async function onAiToggle(v: boolean | string | number): Promise<void> {
  if (!v || !rect.value) return
  await run()
}

function adopt(): void {
  if (!result.value) return
  emit('adopt', {
    value: result.value.value,
    qtype: result.value.qtype,
    options: result.value.options,
    answer_text: result.value.answer_text,
    analysis_text: result.value.analysis_text,
    figures: [],
  })
  close(false)
}

/**
 * 采纳「按类别」的结果。
 *
 * ★ 文本只取**各类的第一块有内容的**：题干框了两块时拼起来是最坏的结果
 *   （两段之间还夹着别的题的选项），所以取第一块并让老师自己改。
 *   而更常见的情况是「只框了题干」「只框了选项图组」—— 那时另一项为空，
 *   调用方按 `undefined` 跳过对应字段，不会把已有内容清掉。
 * ★ 图片区域只报**几何**，裁与挂由调用方做（这个弹窗不写库）。
 */
function adoptRegions(): void {
  if (!regions.value.length) return
  const stem = textRegions.value
    .find((r) => r.kind === 'STEM' && (r.result?.value || '').trim())
  const opt = textRegions.value
    .find((r) => r.kind === 'OPTIONS' && (r.result?.options.length ?? 0))
  const figures: I.ResegmentAdoptFigure[] = []
  for (const r of regions.value) {
    if (r.kind === 'STEM_FIGURE') {
      figures.push({ page: r.page, rects: [r.rect], attach: 'STEM' })
    } else if (r.kind === 'OPTION_GROUP') {
      // 有分界就按分界拆，没有就整块当一张（界面上已如实写了原因）
      figures.push({
        page: r.page,
        rects: r.blocks.length ? r.blocks : [r.rect],
        attach: 'OPTION_GROUP',
      })
    }
  }
  if (!stem && !opt && !figures.length) {
    ElMessage.warning('还没有可采纳的内容：先框一块并点「识别全部」')
    return
  }
  emit('adopt', {
    value: stem?.result?.value,
    qtype: opt?.result?.qtype,
    options: opt?.result?.options,
    answer_text: opt?.result?.answer_text,
    analysis_text: undefined,
    figures,
  })
  close(false)
}

async function bootstrap(): Promise<void> {
  result.value = null
  useAi.value = false
  rect.value = null
  // ★ 每次打开都回到「整题」并清空区域：上一次框的区域坐标是那一页的，
  //   留在画布上会被当成这次的结果（而页可能已经不同）。
  mode.value = 'item'
  regions.value = []
  activeRegion.value = 0
  activeKind.value = 'STEM'
  pages.value = []
  pageNo.value = props.item.page ?? 1
  try {
    const res = await I.listPages(props.batchId)
    if (!res.rebuildable || !res.pages.length) {
      ElMessage.warning('这批没有页表（老批次），请重新导入后再用重新切题')
      return
    }
    pages.value = res.pages.map((p) => p.page_no).filter((n) => n > 0)
    if (!pages.value.includes(pageNo.value)) pageNo.value = firstPage.value
    await loadPage()
  } catch (e) {
    ElMessage.error(`页列表加载失败：${(e as Error).message}`)
  }
}

/**
 * `immediate` 是必须的，不是保险。
 *
 * ★★ `v-if="resegItem && batch"` 与 `v-model` 在同一次点击里同时生效：
 *   组件**挂载那一刻** `modelValue` 已经是 `true`，而 `watch` 默认
 *   不比较初始值 —— 于是 `bootstrap()` 一次都不跑，弹窗里永远是
 *   「这一页没有可用页图」，而控制台一个错都没有（实测 2026-11-05）。
 */
watch(() => props.modelValue, (v) => {
  if (v) void bootstrap()
}, { immediate: true })
</script>

<style scoped>
.rsg {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 380px;
  gap: var(--zf-space-3);
  min-height: 460px;
}
.rsg__left { min-width: 0; }
.rsg__bar {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  margin-bottom: var(--zf-space-1);
}
.rsg__pageno { font-size: var(--zf-text-sm); color: var(--zf-text-secondary); }
.rsg__hint { margin-left: auto; font-size: var(--zf-text-xs); color: var(--zf-text-tertiary); }
.rsg__loading {
  padding: var(--zf-space-6);
  text-align: center;
  color: var(--zf-text-tertiary);
  font-size: var(--zf-text-sm);
}
.rsg__right {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
  min-width: 0;
}
.rsg__row { display: flex; align-items: center; gap: var(--zf-space-2); }
.rsg__tip {
  margin: 0;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
  line-height: 1.5;
}
.rsg__empty {
  padding: var(--zf-space-6) 0;
  text-align: center;
  color: var(--zf-text-tertiary);
  font-size: var(--zf-text-sm);
}
.rsg__badges {
  display: flex;
  flex-wrap: wrap;
  gap: var(--zf-space-1);
  align-items: center;
}
.rsg__warn { margin: 0; }
.rsg__mode { margin-left: auto; }
.rsg__kinds {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  margin-bottom: var(--zf-space-1);
  flex-wrap: wrap;
}
.rsg__kinds-label {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}
.rsg__regions {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-1);
  max-height: 380px;
  overflow: auto;
}
.rsg__region {
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-sm);
  padding: 4px var(--zf-space-2);
  cursor: pointer;
}
.rsg__region.is-active { border-color: var(--zf-brand); }
.rsg__region-head {
  display: flex;
  align-items: center;
  gap: var(--zf-space-1);
}
.rsg__region-body {
  display: flex;
  gap: var(--zf-space-2);
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  flex-wrap: wrap;
}
.rsg__err { color: var(--zf-warning); }
.rsg__fields {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-1);
  overflow: auto;
  max-height: 420px;
}
.rsg__label {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
  margin-top: var(--zf-space-1);
}
.rsg__raw {
  margin: 0;
  padding: var(--zf-space-2);
  background: var(--zf-bg-subtle);
  border-radius: var(--zf-radius-sm);
  font-size: var(--zf-text-xs);
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-all;
  max-height: 120px;
  overflow: auto;
}
.rsg__val {
  font-size: var(--zf-text-sm);
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
}
.rsg__val--muted { color: var(--zf-text-tertiary); font-size: var(--zf-text-xs); }
</style>
