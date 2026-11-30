<script setup lang="ts">
/**
 * 主观题阅卷（`/assignments/:id/review`，21 文档任务一）。
 *
 * ★★ 为什么要有这一页（而不是把「批改工作台」改一改）：
 *
 *   老师改卷的动线是**按题**的：拿起第 11 题的 45 份，一份份看、
 *   一份份给分，然后换第 12 题。而工作台是**按学生**的：
 *   点开一个人，看他的全部题。
 *
 *   两者不是同一个操作换了个皮肤：
 *     按人批  每换一个人就要重新定位「第 11 题在哪」，切图重看 45 次
 *     按题批  一道题的答题区固定在同一块屏幕位置，眼睛不用重新找
 *
 * ★★ 三个刻意的设计：
 *
 *   1. **保存后自动跳下一位**（后端返回 `next_student`）。
 *      不给「下一位」按钮让人点 —— 45 份就是 45 次多余的点击。
 *   2. **切图优先，大题兜底**。「看整体」把整页图裁到整道大题答题区
 *      （如填空题 seq31~40 全范围）并放大，而非铺整页加小红框；
 *      切图本身缺失时仍回退整页校正图，不让老师去跑命令行。
 *   3. **快捷键流**：Enter 保存并下一位 / ←→ 换人 / A 看整体 / Esc 退出。
 *      改卷是重复劳动，键盘比鼠标快一个数量级。
 *
 * ★★ 内存必须自己管：切图是 200–400KB/张的 JPEG，
 *   `URL.createObjectURL` 出来的 URL 不会自动释放。
 *   这里维护一个显式缓存（上限 60 条）+ 卸载时全部 `revokeObjectURL`，
 *   否则批一个班能吃掉几百 MB。
 */
import { ElMessage } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import * as G from '@/api/grading'
import { confirmTags, listCandidates, type ErrorTagOption } from '@/api/errorTags'
import { judgeFillEquiv } from '@/api/fillBlankEquiv'
import * as A from '@/api/answerCluster'
import * as S from '@/api/subjectiveSuggest'
import * as SF from '@/api/scanFillBlank'
import { ApiError } from '@/api/http'
import { getAssetBlob } from '@/api/paper'
import AiScanDock from '@/components/AiScanDock.vue'
import ScanFillBlankJobBar from '@/components/ScanFillBlankJobBar.vue'
import MathText from '@/components/MathText.vue'
import ScanImageViewer from '@/components/ScanImageViewer.vue'
import { joinAccepted, splitAccepted } from '@/utils/fillBlank'
import { useAssignmentStore } from '@/stores/assignment'

const route = useRoute()
const router = useRouter()
const store = useAssignmentStore()
const id = computed(() => Number(route.params.id))

// ══════════════════════════════════════════════════
//  左栏：主观题清单
// ══════════════════════════════════════════════════

const items = ref<G.ReviewItemProgress[]>([])
const overall = ref<{
  graded: number
  needs_review: number
  total: number
}>({ graded: 0, needs_review: 0, total: 0 })
const activeItemId = ref<number | null>(null)
const itemsLoading = ref(false)

const activeItem = computed(
  () => items.value.find((i) => i.paper_item_id === activeItemId.value) ?? null,
)

const overallPct = computed(() => {
  const t = overall.value.total
  return t ? Math.round((overall.value.graded / t) * 100) : 0
})

async function loadItems(): Promise<void> {
  itemsLoading.value = true
  try {
    const d = await G.getReviewItems(id.value)
    items.value = d.items
    overall.value = {
      graded: d.overall.graded,
      // ★ 后端给了就照用，没给才落 0：三个数必须同源，
      //   否则「已批 + 待复核」和总数对不上。
      needs_review: d.overall.needs_review ?? 0,
      total: d.overall.total,
    }
    // ★ 默认落在**第一道还没批完**的题上：老师打开就是要接着批，
    //   而不是从头再看一遍已经批完的题。
    if (!items.value.some((i) => i.paper_item_id === activeItemId.value)) {
      const firstPending = items.value.find((i) => i.pending > 0)
      activeItemId.value = firstPending?.paper_item_id
        ?? items.value[0]?.paper_item_id
        ?? null
    }
    ensureDockItem()
  } catch (e) {
    error.value = e instanceof Error ? e.message : '加载题目清单失败'
  } finally {
    itemsLoading.value = false
  }
}

// ══════════════════════════════════════════════════
//  中栏：同一题的逐份学生
// ══════════════════════════════════════════════════

const rows = ref<G.ReviewStudentRow[]>([])
const rowsLoading = ref(false)
const index = ref(0)
/**
 * 中栏筛选。
 *
 * `review` 是**本地筛**（后端只认 all/pending）：`NEEDS_REVIEW` 在库里
 * 与「已批」并列，而不是「未批」的一种；把它塞进后端 pending 过滤
 * 会让「只看未批」漏掉真正需要人看的那些。
 */
type RowFilter = 'all' | 'pending' | 'review'
const rowFilter = ref<RowFilter>('all')
const maxScore = ref(0)
const stemText = ref('')
//: 参考答案与解析——阅卷时对照用。空串表示题库未录入，不是加载失败
const answerText = ref('')
const explanationText = ref('')
/**
 * 参考答案的**结构化** JSON（后端与 `answer_text` 同源给）。
 *
 * ★ 只用于「更正答案」弹窗预填。**不从 `answerText` 反解析**：
 *   `；` 分空、`/` 分同义都是展示分隔符，反解析会把一条含 `/` 的答案劈成两条。
 */
const refAnswer = ref<Record<string, unknown>>({})
const refOpen = ref(true)
const error = ref('')

// ── 更正标准答案（阅卷现场） ────────────────────────────────
const answerOpen = ref(false)
const answerSaving = ref(false)
const answerSync = ref(false)
const answerReason = ref('')
/** 填空：一行 = 一个空，行内 `/` 分同义答案 */
const ansBlanks = ref<string[]>([''])
/** 选择：正确项字母串（`A` / `AC` / `A,C` 都认） */
const ansChoiceText = ref('')
/** 判断题：`''` 未选 / `'true'` 正确 / `'false'` 错误（字符串避免 v-model 联合类型打架） */
const ansBoolText = ref<'' | 'true' | 'false'>('')
/** 主观题：参考答案文本 */
const ansText = ref('')

const itemType = computed(() => String(activeItem.value?.type || ''))
const isFillItem = computed(() => itemType.value === 'FILL_BLANK')
const isMultiItem = computed(() => itemType.value === 'MULTIPLE_CHOICE')
const isChoiceItem = computed(
  () => itemType.value === 'SINGLE_CHOICE' || itemType.value === 'MULTIPLE_CHOICE',
)
const isBoolItem = computed(() => itemType.value === 'TRUE_FALSE')

const row = computed<G.ReviewStudentRow | null>(
  () => rows.value[index.value] ?? null,
)
const rowCount = computed(() => rows.value.length)

/**
 * @param preserveStudent 刷新后是否留在当前学生。
 *   ★ 判等/保存这类「原地改一行」必须传 true：否则会重新落到第一个未批的人，
 *     老师刚判完就被弹走，看不到回填后的分数。切题/切过滤条件仍走默认 false。
 */
async function loadRows(preserveStudent = false): Promise<void> {
  const currentStudentId = preserveStudent
    ? (rows.value[index.value]?.student_id ?? null) : null
  const itemId = activeItemId.value
  if (!itemId) {
    rows.value = []
    subQuestions.value = []
    answerText.value = ''
    refAnswer.value = {}
    explanationText.value = ''
    return
  }
  rowsLoading.value = true
  error.value = ''
  // ★★ 这里**不再** `clearCache()`（2026-11-21）：
  //   切筛选、保存后刷新、判等后重取都会走 `loadRows()`，
  //   而每次清缓存意味着老师翻回上一份要重新下载整张图 ——
  //   「同一题内翻页应该瞬时」这件事被这一行抵消掉了。
  //   换题才清（`pickItem()` 里），离开页面由 `onUnmounted` 统一释放。
  try {
    const d = await G.getReviewStudents(id.value, itemId, {
      filter: rowFilter.value === 'pending' ? 'pending' : 'all',
      pageSize: 200,
      // ★ 显式不生成切图：缺的按份补（批到谁补谁）。
      //   不传的话会走后端默认值，而这个默认值两头都改过，
      //   显式写死比依赖默认值可信。
      ensureCrops: false,
    })
    // ★ `review` 是本地筛：后端 `filter` 只有 all/pending 两个值，
    //   把「待复核」当成第三种传给后端会被静默忽略（返回全部），
    //   而老师会以为筛出来了，实际上还是全班。
    rows.value = rowFilter.value === 'review'
      ? d.items.filter((r) => String(r.score_state || '') === 'NEEDS_REVIEW')
      : d.items
    maxScore.value = Number(d.max_score || 0)
    // ★ 整题的小问随同一份响应下发（序号/题型/配分/参考答案都由后端给）。
    //   切换题目必须**同时**换掉它，否则上一题的小问会挂在这一题下面，
    //   而配分对不上时只会表现为「后端说第 2 问超配分」这种看不懂的错。
    subQuestions.value = d.sub_questions || []
    stemText.value = d.stem_text || ''
    // ★ 答案/解析随题目一起返回（服务端已按快照优先派生为纯文本），
    //   不要在前端拼填空题的多空答案——口径只允许有一套。
    answerText.value = d.answer_text || ''
    refAnswer.value = d.answer || {}
    explanationText.value = d.explanation_text || ''
    // ★ 落点是「第一个还没批的」：`all` 模式下从头开始会在已批的人身上打转
    const firstPending = rows.value.findIndex((r) => !r.graded)
    const kept = currentStudentId === null ? -1
      : rows.value.findIndex((r) => r.student_id === currentStudentId)
    index.value = kept >= 0 ? kept : (firstPending >= 0 ? firstPending : 0)
    partIndex.value = 1
    // ★ 批改记录与中栏并行取：两者互不依赖，串起来就白等一个来回
    await Promise.all([syncInputs(), loadAiRecords()])
  } catch (e) {
    error.value = e instanceof Error ? e.message : '加载学生名单失败'
  } finally {
    rowsLoading.value = false
  }
}

/** 把当前这一份的既有分数 / 评语填进输入框。 */
async function syncInputs(): Promise<void> {
  const r = row.value
  // ★ 用 `number | undefined` 而不是字符串：`el-input-number` 要数字，
  //   传字符串会让「清空」变成 NaN，而 NaN < max 的比较永远是 false，
  //   于是空分数会被当成合法值提交。
  // ★ 已有分用已有分；没有分（下一份未批）时用「上一份的分数」预填，
  //   省去每份重复点分值。preferredScore 在切题时会被清空，不会跨题串分。
  scoreInput.value = r?.score != null ? Number(r.score) : preferredScore.value
  commentInput.value = r?.comment ?? ''
  // 错因快捷选中按份重置（换学生不沿用上一人的错因）
  selectedTags.value = []
  // ★ 逐问输入框按这名学生**已录**的小问分回填。已存过的整题分
  //   （`sub_scores` 为空）不回填到各问 —— 那是「一个总分」，
  //   拆到各问上就是凭空编出明细，学情会把它当成真实的小问得分。
  subInputs.value = {}
  if (hasSubs.value && r) {
    for (const q of subQuestions.value) {
      const v = r.sub_scores?.[String(q.no)]
      subInputs.value[q.no] = v != null && v !== '' ? Number(v) : undefined
    }
  }
  /** 本次编辑是否采纳了 AI 建议（切人/保存后重置） */
  aiAdopted.value = false
  partIndex.value = 1
  pageMode.value = false
  await loadImage()
  void prefetchNext()
}

// ══════════════════════════════════════════════════
//  图片：切图 / 整页兜底
// ══════════════════════════════════════════════════

/** 缓存上限：够覆盖「当前 + 前后各 20 份」，再多就该淘汰了。 */
const CACHE_LIMIT = 60
const cache = new Map<string, string>()
const cacheOrder: string[] = []

const cropUrl = ref('')
const cropLoading = ref(false)
/** 当前这条是回退出来的整页图（不是裁剪图） */
const usingPageFallback = ref(false)
/**
 * 这名学生确实没有任何可展示的答卷图。
 *
 * ★ 与「加载失败」分开：纯线上作业**本来就没有扫描件**，那是正常状态，
 *   不是错误。以前它走 `error` → 顶部一条红警报「无法阅卷」，
 *   老师会以为这份卷子坏了，而实际上右侧完全能正常给分。
 */
const imageMissing = ref(false)

const parts = computed(() => row.value?.crops ?? [])
const partIndex = ref(1)

function remember(key: string, url: string): void {
  cache.set(key, url)
  cacheOrder.push(key)
  while (cacheOrder.length > CACHE_LIMIT) {
    const old = cacheOrder.shift()
    if (!old) break
    const v = cache.get(old)
    if (v) URL.revokeObjectURL(v)
    cache.delete(old)
  }
}

function clearCache(): void {
  for (const url of cache.values()) URL.revokeObjectURL(url)
  cache.clear()
  cacheOrder.length = 0
  cropUrl.value = ''
  pageUrl.value = ''
}

/** 取某张资产图片的 objectURL（带缓存）。 */
async function assetUrl(assetId: number): Promise<string> {
  const key = `a${assetId}`
  const hit = cache.get(key)
  if (hit) return hit
  const blob = await getAssetBlob(assetId)
  const url = URL.createObjectURL(blob)
  remember(key, url)
  return url
}

/** 取当前这份学生的答题图（切图优先，缺切图时后端回退整页）。 */
async function loadImage(): Promise<void> {
  const r = row.value
  if (!r || !activeItemId.value) {
    cropUrl.value = ''
    return
  }
  cropLoading.value = true
  imageMissing.value = false
  try {
    const part = parts.value.find((p) => p.part_index === partIndex.value)
      ?? parts.value[0]
    if (part) {
      usingPageFallback.value = false
      cropUrl.value = await assetUrl(part.asset_id)
    } else {
      // ★ 没有切图：走阅卷接口的兜底（后端会回退整页校正图 / 原图）
      usingPageFallback.value = true
      const key = `p${r.student_id}:${activeItemId.value}`
      const hit = cache.get(key)
      if (hit) {
        cropUrl.value = hit
      } else {
        const blob = await G.getReviewCrop(
          id.value, activeItemId.value, r.student_id,
        )
        const url = URL.createObjectURL(blob)
        remember(key, url)
        cropUrl.value = url
      }
    }
  } catch (e) {
    cropUrl.value = ''
    // ★ 纯线上作业没有答卷图是**正常状态**，不是错误：
    //   `SCAN.DISPLAY_UNAVAILABLE` 挂到 imageMissing 上，让中栏展示
    //   线上作答原文；其余失败才是真的要报错。
    // ★ 字面值必须与后端 `ErrorCode.SCAN_DISPLAY_UNAVAILABLE` 逐字一致
    //   （`apps/common/exceptions.py` 里是 `"SCAN.DISPLAY_UNAVAILABLE"`）。
    //   这里曾经写成下划线版 `SCAN_DISPLAY_UNAVAILABLE`，判断恒为假，
    //   于是「没有扫描件」永远被当成加载失败 → 顶部红警 + 中栏一直
    //   「正在取图…」，纯线上作业的老师完全没法看原文。别改回去。
    if (e instanceof ApiError && e.code === 'SCAN.DISPLAY_UNAVAILABLE') {
      imageMissing.value = true
    } else {
      error.value = e instanceof Error ? e.message : '切图加载失败'
    }
  } finally {
    cropLoading.value = false
  }
}

/**
 * 预取下一份。
 *
 * ★ 批卷时人手速比网络快：等老师按 Enter 才去取图，
 *   每一次都要白等 200–500ms。提前取好，翻页就变成瞬时的。
 * ★ 失败**静默**：预取只是优化，不该弹错误框。
 */
async function prefetchNext(): Promise<void> {
  const next = rows.value[index.value + 1]
  const itemId = activeItemId.value
  if (!next || !itemId) return
  const part = next.crops?.[0]
  try {
    if (part) await assetUrl(part.asset_id)
    else {
      const key = `p${next.student_id}:${itemId}`
      if (!cache.has(key)) {
        const blob = await G.getReviewCrop(id.value, itemId, next.student_id)
        remember(key, URL.createObjectURL(blob))
      }
    }
  } catch {
    /* 预取失败无所谓 */
  }
}

// ══════════════════════════════════════════════════
//  整页视图（切图不够看时：字迹出了框、要对照题干）
// ══════════════════════════════════════════════════

const pageMode = ref(false)
const pageUrl = ref('')
const pageLoading = ref(false)
const pageMap = ref<Record<number, NonNullable<
  G.GradingRosterRow['scan_pages']>>>({})

/** 当前「看整体」真正要放大到的矩形：优先整道大题，退化到整题。 */
const overallTarget = computed<G.CropRect | null>(() =>
  row.value?.section_rect?.w_mm
    ? row.value.section_rect
    : (row.value?.overall_rect || row.value?.rect || null),
)

/**
 * ★★ 把整页图「裁到大题区域并放大」：外层容器 overflow:hidden + 目标纵横比，
 * 内层整页图绝对定位、按 `页宽/区域宽` 放大，再按 `sec.x/sec.w`、`sec.y/sec.h`
 * 反向平移。这样大题外接框恰好铺满容器，老师看到的就是整道大题答题区。
 * 纯 CSS，零新接口、零新资产、不开后端裁剪。
 *
 * 推导（容器宽 C，区域 r，页 pw×ph）：
 *   图宽 = C·pw/r.w → 图片 x=sec.x 落在 C·sec.x/r.w → 相对容器 sec.x/r.w；
 *   图高 = C·ph/r.w → 图片 y=sec.y 落在 C·sec.y/r.w，容器高=C·r.h/r.w
 *        → 相对容器 sec.y/r.h。故 left=-sec.x/r.w, top=-sec.y/r.h。
 */
const sectionBoxStyle = computed(() => {
  const r = overallTarget.value
  if (!r || !r.w_mm || !r.h_mm) return null
  return { aspectRatio: `${r.w_mm} / ${r.h_mm}` }
})

const sectionImgStyle = computed(() => {
  const r = overallTarget.value
  if (!r || !r.w_mm || !r.h_mm) return null
  const pw = row.value?.page_width_mm || 210
  return {
    width: `${(pw / r.w_mm) * 100}%`,
    left: `${-((r.x_mm ?? 0) / r.w_mm) * 100}%`,
    top: `${-((r.y_mm ?? 0) / r.h_mm) * 100}%`,
  }
})

/** 当前批的小题在大题裁切视图里的高亮框（相对大题区域定位）。 */
const currentInSectionStyle = computed(() => {
  const sec = overallTarget.value
  const cur = row.value?.overall_rect || row.value?.rect
  // 有独立大题矩形时在整道大题里画红框标出「当前批的小题」（用整题分段外接框
  // overall_rect，多段作文也能框全）；退化到单题矩形时整块就是当前题，不画子框。
  if (!row.value?.section_rect?.w_mm || !sec?.w_mm || !sec?.h_mm || !cur?.w_mm) {
    return null
  }
  return {
    left: `${(((cur.x_mm ?? 0) - (sec.x_mm ?? 0)) / sec.w_mm) * 100}%`,
    top: `${(((cur.y_mm ?? 0) - (sec.y_mm ?? 0)) / sec.h_mm) * 100}%`,
    width: `${(cur.w_mm / sec.w_mm) * 100}%`,
    height: `${((cur.h_mm ?? 0) / sec.h_mm) * 100}%`,
  }
})

async function togglePage(): Promise<void> {
  pageMode.value = !pageMode.value
  if (!pageMode.value) return
  const r = row.value
  if (!r) return
  pageLoading.value = true
  try {
    if (!pageMap.value[r.student_id]) {
      const roster = await G.getRoster(id.value)
      const hit = roster.items.find((x) => x.student_id === r.student_id)
      if (hit?.scan_pages?.length) {
        pageMap.value[r.student_id] = hit.scan_pages
      }
    }
    const pages = pageMap.value[r.student_id] ?? []
    const want = r.page_no ?? 1
    const page = pages.find((p) => p.page_no === want) ?? pages[0]
    if (!page) {
      ElMessage.warning('这名学生没有可用的整页扫描图')
      pageMode.value = false
      return
    }
    const assetId = page.display_asset_id || page.raw_asset_id
    pageUrl.value = await assetUrl(assetId)
  } catch (e) {
    ElMessage.warning(e instanceof Error ? e.message : '整页图加载失败')
    pageMode.value = false
  } finally {
    pageLoading.value = false
  }
}

// ══════════════════════════════════════════════════
//  打分
// ══════════════════════════════════════════════════

const scoreInput = ref<number | undefined>(undefined)
const commentInput = ref('')
const saving = ref(false)

/** 整题分数框实例：数字键自动聚焦用（逐问模式聚焦第一问）。 */
type NumberInputRef = { focus: () => void }
const scoreNumberRef = ref<NumberInputRef | null>(null)
const subNumberRefs = ref<Record<number, NumberInputRef | null>>({})

/** 模板里给 el-input-number 收集 ref 用（内联箭头在模板里不能写 TS 注解）。 */
function setSubRef(no: number) {
  return (el: unknown) => {
    subNumberRefs.value[no] = (el as NumberInputRef | null)
  }
}

/**
 * 上一次给分（仅同题换人时沿用）。
 * ★ 切学生后新一份往往还没批，分数框会被清空；老师连着批同一道题时
 *   每份都要重新点分值，很累。记住上一份的分数预填即可。
 * ★ 只在「同题下一位」沿用；切到别的题（pickItem）必须清空——不同题
 *   配分不同，串过去会造成静默错分。
 */
const preferredScore = ref<number | undefined>(undefined)

/**
 * 常见错因快捷选择（对齐后端 ErrorTag 四类，不自己抄常量）。
 *
 * ★ 选项从 `error-tag-candidates` 的 `options` 取（后端单一事实源）。
 * ★ 选中的标签**不写进 reason 文本**：走 `confirmTags(score_id, tags)`，
 *   它用 `replace_learning_tags` 合并，不会覆盖 AI 已判的错因线索。
 * ★ 顺序按**当前题的题型**由后端排（计算题把「计算错误」推第一）：
 *   把 `paper_item_id` 传过去，切题时重取一次即可 —— 选项本身不随之增减，
 *   所以不需要每次切题都请一次，只在题型变了时重取。
 */
const errorTagOptions = ref<ErrorTagOption[]>([])
const selectedTags = ref<string[]>([])
//: 「更多错因」展开状态：默认只显示推荐的三个
const tagMoreOpen = ref(false)
//: 题型变了才重取选项（同一题型顺序相同）
let tagOptionsForType = ''

const primaryTagOptions = computed(
  () => errorTagOptions.value.filter((o) => o.recommended !== false))
const extraTagOptions = computed(
  () => errorTagOptions.value.filter((o) => o.recommended === false))

async function loadErrorTagOptions(force = false): Promise<void> {
  const itemId = activeItemId.value
  const qtype = String(activeItem.value?.type || '')
  if (!force && qtype && qtype === tagOptionsForType
      && errorTagOptions.value.length) {
    return
  }
  try {
    const res = await listCandidates(id.value, 1, itemId ?? undefined)
    errorTagOptions.value = res.options ?? []
    tagOptionsForType = qtype
  } catch {
    // ★ 拿不到选项时不清空：清空会让已经选中的标签变成无处可点的孤儿
    if (!errorTagOptions.value.length) errorTagOptions.value = []
  }
}

/**
 * 整题的小问清单（独立题为空数组）。
 *
 * ★★ 有小问就**必须逐问给分**，不再提供「整题一个总分」的录法：
 *   只给总分就没有明细（`score_points.subs` 为空），学情无法按小问聚合——
 *   而按小问聚合正是「把 N 问合成一道题」的意义。老师也确实是一问一问
 *   打分的，逐问给只是把这个事实落到库里。
 */
const subQuestions = ref<G.ReviewSubQuestion[]>([])
const hasSubs = computed(() => subQuestions.value.length > 0)

/** 每问的输入分值（键是小问序号）。 */
const subInputs = ref<Record<number, number | undefined>>({})

const subSum = computed(() =>
  subQuestions.value.reduce(
    (s, q) => s + (Number(subInputs.value[q.no]) || 0), 0),
)

/**
 * 还没给分的小问序号。
 *
 * ★★ 这一条是**必需**的，不是体验优化：后端对「没提交的小问」按 0 分计
 *   并记 `subs_missing`。老师漏填第 (3) 问就会让学生静默丢分，
 *   而界面上总分一算就对（因为 0 也是加数）。所以这里拦住，
 *   让老师显式填 0 —— 那才表示「这一问确实零分」。
 */
const subMissing = computed(() =>
  subQuestions.value
    .filter((q) => {
      const v = subInputs.value[q.no]
      return v === undefined || v === null || !Number.isFinite(Number(v))
    })
    .map((q) => q.no),
)

/** 保留 1 位小数（0.5 分制；避免 2+3.5 之类的浮点尾巴显示成 5.5000001）。 */
function round1(v: number): number {
  return Math.round((v + Number.EPSILON) * 10) / 10
}

/** 各问批量填分：`full` 按各问配分填满，`zero` 全填 0。 */
function fillSubs(mode: 'full' | 'zero'): void {
  const next: Record<number, number | undefined> = {}
  for (const q of subQuestions.value) {
    next[q.no] = mode === 'full' ? Number(q.score) : 0
  }
  // ★ 「各问满分 / 各问 0 分」是**教师自己的批量动作**，不是采纳建议。
  //   不重置标记的话，先采纳再改全能干，留痕会记成「AI 建议被采纳」，
  //   而实际分数与建议完全不同——校准样本就被污染了。
  aiAdopted.value = false
  // ★ 整体换新对象：逐个改属性在 `Record` 上也能触发，但换对象能让
  //   「全填 0」与「原本就是 0」在界面上都立刻反映为「已填」。
  subInputs.value = next
}

const finishedAll = computed(
  () => overall.value.total > 0 && overall.value.graded >= overall.value.total,
)

/**
 * 左栏进度就地更新（不整页刷新：刷新会把滚动位置和输入框都冲掉）。
 *
 * ★★ 四个数**直接采用后端给的**（2026-11-21）：
 *   以前这里只拿 `graded / total`，然后用 `total - graded` 当「未批」，
 *   把待复核的份算成了未批 —— 左栏标签与徽标从此各说各话。
 *   现在只做赋值，不再推导。
 */
function syncItemProgress(p: {
  graded: number
  needs_review?: number
  pending?: number
  total: number
}): void {
  const it = activeItem.value
  if (!it) return
  const reviews = p.needs_review ?? it.needs_review ?? 0
  it.graded = p.graded
  it.needs_review = reviews
  it.pending = p.pending !== undefined
    ? p.pending
    : Math.max(0, p.total - p.graded - reviews)
  if (p.total) it.total_students = p.total
  overall.value = {
    graded: items.value.reduce((s, i) => s + i.graded, 0),
    needs_review: items.value.reduce((s, i) => s + (i.needs_review || 0), 0),
    total: items.value.reduce((s, i) => s + i.total_students, 0),
  }
}

/**
 * AI 每批完一份，就地推进左栏（`kind` 决定加哪一格）。
 *
 * ★ 为什么需要它：AI 批改走的是队列循环，**不是** `save()`，
 *   所以以前整批跑完之前左栏数字一动不动，老师看到的是「延时」。
 *   后端随每份结果回 `item_progress`，这里优先用它；拿不到才本地 +1
 *   （降级路径，只用于旧后端）。
 */
function bumpItemProgress(
  kind: 'graded' | 'review',
  p?: SF.AiItemProgress,
): void {
  if (p) {
    syncItemProgress(p)
    return
  }
  const it = activeItem.value
  if (!it) return
  if (kind === 'graded') it.graded += 1
  else it.needs_review = (it.needs_review || 0) + 1
  it.pending = Math.max(0, it.pending - 1)
  overall.value = {
    graded: items.value.reduce((s, i) => s + i.graded, 0),
    needs_review: items.value.reduce((s, i) => s + (i.needs_review || 0), 0),
    total: items.value.reduce((s, i) => s + i.total_students, 0),
  }
}

// ══════════════════════════════════════════════════════════════
//  更正标准答案（阅卷现场）
// ══════════════════════════════════════════════════════════════
//
// ★★ 为什么这件事只能在阅卷页做：
//    判分取 `PaperItem.snapshot_json["answer"]` 优先，而已定稿卷子的
//    快照被刻意冻结（`refresh_snapshots` 只允许 DRAFT）。老师在批改时
//    发现「参考答案漏了同义写法」，去题库改**对这份卷完全无效** ——
//    唯一合规路径原本是「复制新卷重新定稿」，等于这一班白批。
//
// ★ 这里改的是**卷面快照**，只影响这份卷；要不要顺带改题库由勾选框决定。
// ★ 不改任何已落库的分数：历史分要变必须老师自己改分或重批。

/** 打开弹窗：把当前结构化答案摊进编辑态，按题型各给一套控件。 */
function openAnswerEdit(): void {
  if (hasSubs.value) {
    ElMessage.warning(
      '这是一题多问，各小问的答案请到题库的「小问编辑器」里改，'
      + '这里改会整组覆盖，容易改错位',
    )
    return
  }
  const a = refAnswer.value || {}
  if (isFillItem.value) {
    const bs = (a.blanks as Array<{ accepted?: string[] }> | undefined) ?? []
    ansBlanks.value = bs.length ? bs.map((b) => joinAccepted(b?.accepted)) : ['']
  } else if (isChoiceItem.value) {
    const v = a.value
    ansChoiceText.value = Array.isArray(v) ? v.map(String).join('') : String(v ?? '')
  } else if (isBoolItem.value) {
    ansBoolText.value = a.value === true ? 'true' : a.value === false ? 'false' : ''
  } else {
    ansText.value = String(a.text ?? '')
  }
  answerReason.value = ''
  answerSync.value = false
  answerOpen.value = true
}

function addBlankRow(): void {
  ansBlanks.value = [...ansBlanks.value, '']
}

function removeBlankRow(i: number): void {
  if (ansBlanks.value.length <= 1) return
  ansBlanks.value = ansBlanks.value.filter((_, k) => k !== i)
}

/** 编辑态 → 后端 `answer`。返回 null = 校验没过（已经提示过）。 */
function buildAnswer(): Record<string, unknown> | null {
  if (isFillItem.value) {
    const blanks = ansBlanks.value.map((t, i) => ({
      index: i + 1,
      accepted: splitAccepted(t),
    }))
    const empty = blanks.findIndex((b) => !b.accepted.length)
    if (empty >= 0) {
      ElMessage.warning(`第 ${empty + 1} 空至少填一个答案`)
      return null
    }
    return { blanks }
  }
  if (isBoolItem.value) {
    if (!ansBoolText.value) {
      ElMessage.warning('请选择「正确」或「错误」')
      return null
    }
    return { value: ansBoolText.value === 'true' }
  }
  if (isChoiceItem.value) {
    // ★ 老师手打时 `AC` / `A,C` / `A、C` 都可能出现，统一归一成大写字母：
    //   要求固定格式只会让人重填，而值本身没有歧义。
    const letters = [
      ...new Set(ansChoiceText.value.toUpperCase().replace(/[^A-Z]/g, '').split('')),
    ]
    if (!letters.length) {
      ElMessage.warning('请填正确选项的字母，如 A 或 AC')
      return null
    }
    if (!isMultiItem.value && letters.length > 1) {
      ElMessage.warning('单选题只能有一个正确项')
      return null
    }
    return { value: isMultiItem.value ? letters : letters[0] }
  }
  const text = ansText.value.trim()
  if (!text) {
    ElMessage.warning('参考答案不能为空')
    return null
  }
  return { text }
}

async function submitAnswer(): Promise<void> {
  const itemId = activeItemId.value
  if (!itemId) return
  const body = buildAnswer()
  if (!body) return
  answerSaving.value = true
  try {
    const res = await G.correctAnswer(id.value, itemId, {
      answer: body,
      sync_to_question: answerSync.value,
      reason: answerReason.value.trim(),
    })
    // ★ 直接用后端派生的文本覆盖右栏：前端再拼一遍必然与
    //   `answer_text_of()` 分叉（多空 `；` / 同义 `/` 就是两套写法）。
    answerText.value = res.answer_text
    refAnswer.value = res.answer
    answerOpen.value = false
    const tail = res.affected_scores
      ? `；已有 ${res.affected_scores} 份按旧答案判过，要改这些分请逐份改或重批`
      : ''
    ElMessage.success(`标准答案已更正${tail}`)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '更正失败，请重试')
  } finally {
    answerSaving.value = false
  }
}

async function save(goNext = true): Promise<void> {
  const r = row.value
  const itemId = activeItemId.value
  if (!r || !itemId || saving.value) return

  // ★ 有小问 → 逐问给分；独立题 → 整题总分。**两条路只选一条**：
  //   同时提交总分与小问分时后端会校验「两者必须相等」，不等直接拒。
  let payload: { score?: number; sub_scores?: Record<string, number> }
  if (hasSubs.value) {
    if (subMissing.value.length) {
      ElMessage.warning(
        `第 ${subMissing.value.join('、')} 问还没给分`
        + '（确实 0 分请填 0 —— 漏填会被当成 0 分，学生就白丢了）')
      return
    }
    payload = {
      sub_scores: Object.fromEntries(
        subQuestions.value.map(
          (q) => [String(q.no), Number(subInputs.value[q.no])])
      ),
    }
  } else {
    const val = Number(scoreInput.value)
    if (scoreInput.value === undefined || !Number.isFinite(val)) {
      ElMessage.warning('请先填分数')
      return
    }
    if (val < 0 || val > maxScore.value) {
      ElMessage.warning(`分数应在 0–${maxScore.value} 之间`)
      return
    }
    payload = { score: val }
  }
  saving.value = true
  // ★ 先记下「本次有没有采纳」，再去请求：`aiAdopted` 在成功后要清零，
  //   清了就不知道该行要不要显示「采纳过 AI 建议」这个持久标记了。
  const adoptedNow = aiAdopted.value
  // ★ 这份保存前是不是「待复核」：决定保存后要不要把它从复核队列里摘掉。
  //   库里 `NEEDS_REVIEW → TEACHER_MODIFIED` 已经对了，缺的是界面反馈。
  const wasReview = String(r.score_state || '') === 'NEEDS_REVIEW'
  try {
    const res = await G.reviewScore(id.value, {
      student_id: r.student_id,
      paper_item_id: itemId,
      ...payload,
      reason: commentInput.value.trim(),
      // ★ 采纳留痕：只在本次确实点了「采纳建议」时为真。
      //   不用「有建议就传 true」——那会把教师独立判分的样本也标成
      //   采纳样本，P2 校准的对照就废了。
      ai_adopted: adoptedNow,
    })
    aiAdopted.value = false
    // ★ 记住这份的分数供「同题下一位」预填。逐问模式不记整体分：
    //   各问配分不同，沿用上一人的逐问组合更易错，保持每份从头填。
    if (!hasSubs.value && scoreInput.value != null) {
      preferredScore.value = Number(scoreInput.value)
    }
    r.score = res.score
    r.score_state = res.state
    r.graded = true
    r.comment = commentInput.value.trim()
    // ★ 采纳留痕落到本行：不写的话要等下一次整页刷新才出现标记，
    //   而老师保存完就会立刻翻页，正好错过。
    r.ai_adopted = adoptedNow
    // ★ 回填明细：不写的话「下一位」再回来时这题的逐问输入是空的，
    //   老师会以为没批过而重批一遍。
    r.sub_scores = payload.sub_scores
      ? Object.fromEntries(
        Object.entries(payload.sub_scores).map(([k, v]) => [k, String(v)]))
      : {}
    // ★ 四个数直接采用后端（含 needs_review），不再自己相减
    syncItemProgress(res.item_progress)

    // ★★ 复核完这一份的界面反馈（2026-11-21）：
    //   库里 `NEEDS_REVIEW` 已被 `enter_manual_score` 转成终态，
    //   但左栏徽标没减、列表没重筛，老师看到的是「复核了却还在待复核里」。
    if (wasReview) {
      const it = activeItem.value
      if (it && res.item_progress) {
        // syncItemProgress 已经写入了后端绝对值，这里只补本地的队列计数
        it.needs_review = res.item_progress.needs_review
      }
      if (aiRun.review > 0 && aiRun.itemId === itemId) {
        const task = aiRun.rows.find((x) => x.studentId === r.student_id)
        if (task && task.status === 'review') {
          task.status = 'graded'
          task.score = res.score
          aiRun.review = Math.max(0, aiRun.review - 1)
          aiRun.graded += 1
        }
      }
      // 右栏的「状态」标签跟着变（模板读 `row.score_state`，上面已赋值）
      r.score_state = res.state
    }
    // ★ 当前筛的是「待复核」：复核完的这份必须**立刻离开列表**，
    //   否则它仍然躺在待复核清单里，看起来像没生效。
    if (wasReview && rowFilter.value === 'review') {
      rows.value = rows.value.filter((x) => x.student_id !== r.student_id)
      index.value = Math.min(index.value, Math.max(0, rows.value.length - 1))
      await syncInputs()
    }

    // ★ 错因快捷选择：分数落库后单独确认标签。
    //   走 confirmTags 而不是塞进 reason——后者会被 enter_manual_score
    //   用 [{"reason":...}] 整体覆盖 deduction_reasons，冲掉 AI 线索。
    //   标签写失败不能吞：明确报错，老师才知道错因没进统计。
    if (selectedTags.value.length) {
      try {
        await confirmTags(res.score_id, [...selectedTags.value])
      } catch (tagErr) {
        ElMessage.warning(
          '分数已保存，但错因确认失败：'
          + (tagErr instanceof Error ? tagErr.message : '请重试'))
      }
    }

    if (!goNext) {
      ElMessage.success(wasReview ? '已复核并保存' : '已保存')
      return
    }
    const next = res.next_student
    if (next) {
      if (wasReview) {
        ElMessage.success(
          '已复核：从待复核移出'
          + `（本题还剩 ${res.item_progress?.needs_review ?? 0} 份）`)
      }
      // ★★ 下一份是「未批」而当前筛的是「待复核」/「未批」——
      //   列表里没有他，`goTo` 找不到就会「界面纹丝不动」。
      //   先切回「全部」，再定位。
      if (next.kind === 'pending' && rowFilter.value !== 'all') {
        rowFilter.value = 'all'
        await loadRows()
      }
      let at = rows.value.findIndex((x) => x.student_id === next.student_id)
      if (at < 0) {
        await loadRows(true)
        at = rows.value.findIndex((x) => x.student_id === next.student_id)
      }
      if (at >= 0) await goTo(at)
    } else {
      // ★ 只有「待复核与未批都空了」才走到这里 —— 这时才允许换题。
      ElMessage.success(`第 ${activeItem.value?.seq ?? ''} 题已无待复核、无未批`)
      await loadItems()
      const remain = items.value.find((i) => i.pending > 0)
      if (remain) {
        activeItemId.value = remain.paper_item_id
        await loadRows()
      }
    }
  } catch (e) {
    if (e instanceof ApiError && e.code === 'GRADING.SCORE_EXCEED_MAX') {
      // ★ 用后端 detail：整题时它会指明「第 3 问录入 5 分超过该问配分 4 分」，
      //   统一改写成「超过该题配分」会让老师对着整题总分找不到哪儿超了。
      ElMessage.error(
        (e instanceof Error && e.message)
        || `分数超过该题配分（${maxScore.value} 分）`)
    } else {
      ElMessage.error(e instanceof Error ? e.message : '保存失败')
    }
  } finally {
    saving.value = false
  }
}

/**
 * AI 批改窗口 · 队列控制器。
 *
 * ★★ 为什么不直接调后端的批量端点：
 *   每份都要调一次视觉模型（实测 8–15 秒），一个班 45 份就是 8 分钟。
 *   塞进**一个 HTTP 请求**里必然被网关超时切断，而切断时后端还在跑，
 *   老师看到「失败」重试一遍——同样那 45 份再花一次钱。
 *
 *   所以队列在前端：**逐份一个请求**（10 秒级，安全），持在页面这一层
 *   而不是窗口组件里 —— 这样「后台批改」（关窗）不会掐断队列。
 *
 * ★★ 暂停 / 终止都**不打断手上那一份**：
 *   视觉调用已经发出去了，中断拿不到结果、钱却照扣；掐断再重批付两遍。
 *   所以两个命令的真实语义都是「这一份批完就不再派新的」，
 *   界面必须把这句话写出来（老师会以为按钮没生效而连点）。
 */
const aiRun = reactive<SF.AiGradeRunState>({
  open: true,
  phase: 'idle',
  itemId: null,
  itemSeq: null,
  kind: '',
  follow: true,
  followNote: '',
  maxScore: '0',
  stemText: '',
  rows: [],
  done: 0,
  total: 0,
  graded: 0,
  review: 0,
  skipped: 0,
  failed: 0,
  cost: 0,
  message: '',
  next: null,
  leftItem: null,
  //: 队列列表的聚焦行（= 预览里正在看的那份），由 `focusIfInQueue()` 维护
  focusStudentId: null,
  startedAt: null,
  finishedAt: null,
})
/** 已批过的也重批（默认关：同一份不重复花钱）。★ 开了才传 force */
const forceRedo = ref(false)

// ══════════════════════════════════════════════════
//  AI 队列的持久化（2026-11-21，用户要求**永久保留**）
//
//  ★★ 为什么必须落盘：刷新页面或临时离开阅卷页，队列就没了 ——
//     而库里只记得「这一份有分」，不记得「这一分是 AI 给的、
//     AI 当时认成了什么」。老师回来看到的是一份「都批过了」的名单，
//     却不知道哪几份该复核、哪几份压根没跑过。
//
//  ★ 不设过期（用户明确要求）：队列记录与任务同寿，任务删了它才该走。
//     代价是 localStorage 会攒，所以提供「清空本次记录」的显式出口。
//  ★ 恢复时**以库为准对齐**：队列说「已给分」而库里是 PENDING 的，
//     说明中途回滚过 —— 标回未批，不让老师以为自己批过。
// ══════════════════════════════════════════════════
const AI_RUN_KEY = computed(() => `zf.review.aiRun.${id.value}`)
let aiRunSaveTimer: number | null = null

function persistAiRun(): void {
  const key = AI_RUN_KEY.value
  if (!aiRun.rows.length) {
    localStorage.removeItem(key)
    return
  }
  try {
    localStorage.setItem(key, JSON.stringify({
      v: 1,
      itemId: aiRun.itemId,
      itemSeq: aiRun.itemSeq,
      kind: aiRun.kind,
      maxScore: aiRun.maxScore,
      // ★ 只存渲染需要的字段，`next` / `leftItem` 这类瞬时导航不存
      rows: aiRun.rows,
      done: aiRun.done,
      total: aiRun.total,
      graded: aiRun.graded,
      review: aiRun.review,
      skipped: aiRun.skipped,
      failed: aiRun.failed,
      cost: aiRun.cost,
      phase: aiRun.phase,
      startedAt: aiRun.startedAt,
      finishedAt: aiRun.finishedAt,
    }))
  } catch {
    // 存不下（隐私模式 / 配额满）不该影响批改本身
  }
}

/** 队列变了就记一次（防抖：批改过程中每份都会改，逐次写太吵）。 */
watch(aiRun, () => {
  if (aiRunSaveTimer !== null) window.clearTimeout(aiRunSaveTimer)
  aiRunSaveTimer = window.setTimeout(persistAiRun, 400)
}, { deep: true })

/** 清空本次记录（队列 + 落盘），保留已落库的分数不动。 */
function clearAiRun(): void {
  localStorage.removeItem(AI_RUN_KEY.value)
  aiRun.itemId = null
  aiRun.itemSeq = null
  aiRun.kind = ''
  aiRun.rows = []
  aiRun.done = 0
  aiRun.total = 0
  aiRun.graded = 0
  aiRun.review = 0
  aiRun.skipped = 0
  aiRun.failed = 0
  aiRun.cost = 0
  aiRun.message = ''
  aiRun.next = null
  aiRun.leftItem = null
  aiRun.focusStudentId = null
  aiRun.phase = 'idle'
  aiRun.startedAt = null
  aiRun.finishedAt = null
}

/**
 * 恢复上次的队列（进页面时调一次）。
 *
 * ★ `running` / `paused` / `stopping` 一律恢复成 `stopped` 并写明中断：
 *   页面已经刷新，队列循环**客观上没有在跑** —— 显示成「批改中」
 *   会让老师坐在那里等一个永远不会来的结果。
 */
function restoreAiRun(): void {
  const key = AI_RUN_KEY.value
  const raw = localStorage.getItem(key)
  if (!raw) return
  let saved: Record<string, unknown>
  try {
    saved = JSON.parse(raw) as Record<string, unknown>
  } catch {
    localStorage.removeItem(key)
    return
  }
  if (saved.v !== 1 || !Array.isArray(saved.rows) || !saved.rows.length) {
    localStorage.removeItem(key)
    return
  }
  const savedItemId = Number(saved.itemId || 0)
  //: 旧任务的队列不该出现在新任务里；题不在了也丢弃
  if (!savedItemId
      || !items.value.some((i) => i.paper_item_id === savedItemId)) {
    localStorage.removeItem(key)
    return
  }
  const rawPhase = String(saved.phase || 'done')
  const wasRunning = ['running', 'paused', 'stopping'].includes(rawPhase)
  const rows = (saved.rows as SF.AiGradeTaskRow[]).map((r, i) => ({
    ...r,
    // ★ 老记录没有 `seq`（该字段是 11-21 加的），按数组顺序补
    seq: Number(r.seq) || i + 1,
  }))
  aiRun.itemId = savedItemId
  aiRun.itemSeq = saved.itemSeq ? Number(saved.itemSeq) : null
  aiRun.kind = (saved.kind as SF.AiGradeRunState['kind']) || ''
  aiRun.maxScore = String(saved.maxScore || '0')
  aiRun.rows = rows
  aiRun.done = Number(saved.done || 0)
  aiRun.total = Number(saved.total || rows.length)
  aiRun.graded = Number(saved.graded || 0)
  aiRun.review = Number(saved.review || 0)
  aiRun.skipped = Number(saved.skipped || 0)
  aiRun.failed = Number(saved.failed || 0)
  aiRun.cost = Number(saved.cost || 0)
  aiRun.startedAt = saved.startedAt ? Number(saved.startedAt) : null
  aiRun.finishedAt = saved.finishedAt ? Number(saved.finishedAt) : null
  aiRun.phase = wasRunning ? 'stopped' : (rawPhase as SF.AiGradeRunState['phase'])
  aiRun.message = wasRunning
    ? `上次批改在 ${aiRun.done}/${aiRun.total} 份处中断`
      + '（页面刷新或离开导致）；未批的可以重新开始'
    : ''
  aiRun.next = null
  aiRun.leftItem = null
  aiRun.focusStudentId = null
  // ★ 恢复的这一题就是当前题，否则老师得自己去左栏找
  if (aiRun.rows.length && activeItemId.value !== savedItemId) {
    activeItemId.value = savedItemId
  }
}

/**
 * 用库里的真实状态对齐队列（恢复后调一次）。
 *
 * ★ 只改「结论型」状态，不动 `running` / `queued`：
 *   两者语义不同 —— 前者是「库说这份已经有定论了」，
 *   后者是「这一份还没跑」。把 queued 改成 graded 会让老师以为批过。
 */
function alignRunWithRows(): void {
  const FINAL = ['AUTO_GRADED', 'MANUAL_ENTERED',
    'TEACHER_CONFIRMED', 'TEACHER_MODIFIED']
  for (const t of aiRun.rows) {
    const r = rows.value.find((x) => x.student_id === t.studentId)
    if (!r) continue
    const st = String(r.score_state || '')
    if (FINAL.includes(st)) {
      // ★★ `skipped` 不能被改写成 `graded`（2026-11-21 截图验收抓到）：
      //    「跳过」的含义是**本次没送模型、库里本来就有定论**，
      //    这正是「库里有终态」的一种，两者不矛盾。
      //    一律盖成 graded 的话，刷新后「跳过 6」会变成「已批改 6」——
      //    老师会以为这 6 份是这次 AI 批的，而实际上一个模型调用都没发。
      if (t.status !== 'skipped') t.status = 'graded'
      if (r.score !== null) t.score = r.score
    } else if (st === 'NEEDS_REVIEW') {
      t.status = 'review'
      if (r.score !== null) t.score = r.score
    } else if (t.status === 'graded' || t.status === 'review') {
      // 队列说批过、库里没有定论 → 中途回滚或被人删了分，退回未批
      t.status = 'queued'
      t.score = null
      t.transcription = null
      t.transcriptionConfidence = null
      t.note = ''
      t.error = ''
    }
  }
  // 统计按对齐后的实际状态重算（不沿用落盘里的旧计数）
  aiRun.graded = aiRun.rows.filter((t) => t.status === 'graded').length
  aiRun.review = aiRun.rows.filter((t) => t.status === 'review').length
  aiRun.skipped = aiRun.rows.filter((t) => t.status === 'skipped').length
  aiRun.failed = aiRun.rows.filter((t) => t.status === 'failed').length
  aiRun.total = aiRun.rows.length
  aiRun.done = aiRun.graded + aiRun.review + aiRun.skipped + aiRun.failed
}

// ── 停靠 AI 区的界面状态 ──
//   ★ 高度记 localStorage：老师把 AI 区拖高一次，下次进来还是这个高度。
//     不记的话每次都要重拖，而「拖高」恰恰是这个布局最常做的动作。
const AI_H_KEY = 'zf.review.aiDock.height'
const aiCollapsed = ref(false)
const aiHeight = ref(Number(localStorage.getItem(AI_H_KEY) || 300) || 300)
const aiTab = ref<'queue' | 'suggest' | 'records'>('queue')
/**
 * 整卷后台批改正在跑（2026-11-21）。
 * ★ 用来置灰逐份队列的「开始批改本题」：两边同时跑，同一份判两遍、
 *   钱花两遍。`grade_one` 只挡「教师已定稿」，挡不住「机器刚批完」。
 */
const fillJobRunning = ref(false)
watch(aiHeight, (v) => localStorage.setItem(AI_H_KEY, String(v)))
//: 这一题能不能给评分建议（主观题；填空没有评分点）
const aiSuggestAvailable = computed(() => {
  const t = String(activeItem?.value?.type || '')
  return ['SHORT_ANSWER', 'ANALYSIS', 'CALCULATION', 'DRAWING', 'ESSAY'].includes(t)
})
//: 这一题还要批多少份（开始按钮上的数字）
const aiPendingCount = computed(() => {
  const locked = ['MANUAL_ENTERED', 'TEACHER_CONFIRMED', 'TEACHER_MODIFIED']
  return rows.value.filter((r) => {
    const st = String(r.score_state || '')
    if (locked.includes(st)) return false
    if (!forceRedo.value && ['AUTO_GRADED', 'NEEDS_REVIEW'].includes(st)) {
      return false
    }
    return true
  }).length
})
// ══════════════════════════════════════════════════
//  批改记录（服务端已落库的结果，含「一键后台批改」跑出来的）
//
//  ★★ 为什么必须有这一份（2026-11-22，用户反馈 5）：
//    一键后台批改跑在服务端（`TaskRun` + `scan_fill_blank_job`），
//    它写进 `ScoreResult` 的结果前端队列一无所知；而 dock 的队列
//    只渲染本次运行攒出来的 `aiRun.rows`。于是老师回来复核时，
//    下方框里空空如也 —— AI 认成了什么、为什么转人工，全看不到。
//    这里直接读库（按当前题过滤），刷新、换设备、换时间都在。
// ══════════════════════════════════════════════════
const aiRecords = ref<SF.AiRecordRow[]>([])
const aiRecordsLoading = ref(false)

/** 学号只能从名单里查：`ScoreResult` 只带学生姓名，不带学号。 */
function studentNoOf(sid: number): string {
  return rows.value.find((r) => r.student_id === sid)?.student_no ?? ''
}

function toRecord(r: G.ScoreRow): SF.AiRecordRow {
  const sp = (r.score_points ?? {}) as Record<string, unknown>
  const rawConf = sp.transcription_confidence
  const conf = typeof rawConf === 'number'
    ? rawConf
    : (r.confidence ? Number(r.confidence) : NaN)
  return {
    scoreId: r.id,
    studentId: r.student_id,
    studentNo: studentNoOf(r.student_id),
    studentName: r.student_name || '',
    score: r.score ?? '0',
    maxScore: r.max_score ?? '0',
    stateLabel: r.state_label || r.state,
    needsReview: r.state === 'NEEDS_REVIEW',
    methodLabel: SF.methodLabel(r.method),
    transcription: String(sp.transcription ?? ''),
    transcriptionConfidence: Number.isFinite(conf) && conf > 0 ? conf : null,
    // ★ 机器自己的话优先用 `ai_review_reason`（「AI 看不清这份手写填空」），
    //   它比 `note` 短且是给人看的结论；`note` 是模型的原始描述，太长。
    reason: String(sp.ai_review_reason ?? sp.note ?? ''),
    ruleDetail: String(sp.rule_detail ?? ''),
  }
}

async function loadAiRecords(): Promise<void> {
  const itemId = activeItemId.value
  if (!itemId) {
    aiRecords.value = []
    return
  }
  aiRecordsLoading.value = true
  try {
    // ★ 必须带 `paperItemId`：不带会返回整卷记录，
    //   于是「第 7 题」页签里夹着第 39 题的人。
    const list = await G.listScores({
      assignmentId: id.value,
      paperItemId: itemId,
      limit: 1000,
    })
    aiRecords.value = list
      .filter((r) => r.paper_item_id === itemId)
      .map(toRecord)
  } catch (e) {
    // 记录读不到不该打断阅卷：主视图（中栏）还能用
    console.warn('批改记录加载失败', e)
  } finally {
    aiRecordsLoading.value = false
  }
}

/**
 * 后台整卷批改跑完之后要刷的东西。
 *
 * ★★ 「批完只刷新它自己那块」正是反馈 6 的根因：任务条只更新自己的汇总，
 *   题号清单、进度、中栏状态、数量标签全停在旧值，老师必须手动刷新页面。
 *   这里一次把这些一起重拉，`loadRows(true)` 留在当前学生。
 */
async function reloadAfterFillJob(): Promise<void> {
  await Promise.all([
    loadItems(),
    loadRows(rows.value.length > 0),
    loadAiRecords(),
  ])
  // ★ 跑完直接把老师带到「批改记录」：他此刻要做的就是复核 AI 认成了什么，
  //   让他在两个页签之间自己找，等于把刚补上的信息又藏起来。
  if (aiRecords.value.length) aiTab.value = 'records'
}

const aiRunBusy = computed(
  () => ['running', 'paused', 'stopping'].includes(aiRun.phase),
)/** 控制位不进展示态：它们是命令，不是界面 */
let aiStopFlag = false
let aiPauseFlag = false

/** 教师已定稿的状态：AI 不得覆盖人的结论 */
const LOCKED_STATES = ['MANUAL_ENTERED', 'TEACHER_CONFIRMED', 'TEACHER_MODIFIED']

/**
 * 停靠区的「满分 / 题号」必须跟当前题对齐。
 *
 * ★ 为什么单独有这一步：以前 `maxScore` 只在「开始批改」时才写进 aiRun，
 *   于是还没开批时停靠区显示「满分 0 分」（截图 01 抓到的真实现象），
 *   老师会以为这题没配分。
 * ★ 队列一旦存在就**不再改** header：那批结果属于 `aiRun.itemId` 那道题，
 *   改了会让「第 31 题的 18 份结果」挂到「第 35 题 5 分」下面。
 */
function ensureDockItem(): void {
  if (aiRun.rows.length || aiRunBusy.value) return
  const meta = activeItem.value
  if (!meta) return
  aiRun.itemId = meta.paper_item_id
  aiRun.itemSeq = meta.seq
  aiRun.maxScore = String(meta.max_score ?? 0)
  aiRun.stemText = meta.stem_text || ''
}

/** 清掉上一题的队列（老师自己换了题，那批结果就不再是「眼前这道题」的）。 */
function resetDockQueue(): void {
  aiRun.rows = []
  aiRun.phase = 'idle'
  aiRun.done = 0
  aiRun.total = 0
  aiRun.graded = 0
  aiRun.review = 0
  aiRun.skipped = 0
  aiRun.failed = 0
  aiRun.cost = 0
  aiRun.message = ''
  aiRun.next = null
  aiRun.leftItem = null
  aiRun.followNote = ''
}

/**
 * 左栏点题（**人点**的入口）。
 *
 * ★ 与内部 `pickItem` 分开：批完自动切下一题也走 pickItem，
 *   那条路径必须保留「本题批完 + 只看转人工 N 份」的收尾界面；
 *   人主动换题才该把旧队列清掉。
 */
async function pickItemByUser(itemId: number): Promise<void> {
  if (itemId !== activeItemId.value && !aiRunBusy.value
      && aiRun.rows.length && aiRun.itemId !== itemId) {
    resetDockQueue()
  }
  await pickItem(itemId)
}

/**
 * 能进 AI 批改队列的题型。
 *
 * ★ 作文（ESSAY）/ 作图（DRAWING）刻意**不在**其中：后端白名单
 *   （`subjective_auto.AUTO_TYPES`）就不含它们，放进队列只会
 *   整班返回 `SKIPPED_NOT_AUTO_TYPE` —— 老师点了 45 次「跳过」。
 */
const AI_GRADE_TYPES = ['FILL_BLANK', 'SHORT_ANSWER', 'ANALYSIS', 'CALCULATION']

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

/**
 * 把这一题的学生排成队列。
 *
 * ★ 三种「还没跑就确定不用跑」的，直接标好状态跳过去，**不发请求**：
 *   已定稿（人已下结论）、没有切图（必然 NO_CROP）、以及**已批过的**
 *   （默认重跑等于重复花钱，要重跑必须老师勾选）。
 */
function buildScanTasks(
  list: G.ReviewStudentRow[], maxScore: string, kind: string = 'FILL_BLANK',
): SF.AiGradeTaskRow[] {
  return list.map((r, i) => {
    const st = String(r.score_state || '')
    const task: SF.AiGradeTaskRow = {
      studentId: r.student_id,
      studentNo: r.student_no,
      studentName: r.student_name,
      // ★ 原始派发序号：列表会重排，显示序号必须跟着人走而不是跟着行位置
      seq: i + 1,
      status: 'queued',
      transcription: null,
      transcriptionConfidence: null,
      score: r.score,
      maxScore: maxScore,
      note: '',
      error: '',
      forced: false,
      elapsedMs: null,
    }
    if (LOCKED_STATES.includes(st)) {
      task.status = 'skipped'
      task.error = '教师已定稿，AI 不覆盖'
      return task
    }
    // ★★ 不再因为「没有切图」就判死（2026-11-21）：
    //   后端已改为**按份补切图**（批到谁给谁补一张），历史卡也能直接批。
    //   以前这里把 `!has_crop` 直接标 failed，等于把「补一下就能批」
    //   的份全部跳过 —— 而那正是老卷子最常见的情况。
    //
    //   只有「既没图、也没作答文字」才是真的无从下手（纯线上空答）。
    if (kind === 'FILL_BLANK' && !r.has_crop
        && !String(r.student_answer || '').trim()) {
      task.status = 'failed'
      task.error = '没有答题图，也没有作答文字'
      return task
    }
    if ((st === 'AUTO_GRADED' || st === 'NEEDS_REVIEW') && !forceRedo.value) {
      task.status = 'skipped'
      task.error = st === 'NEEDS_REVIEW'
        ? '上次判定存疑；勾选「重批已批过的」可再跑一次'
        : 'AI 已批过；勾选「重批已批过的」可再跑一次'
      return task
    }
    // 上次存疑的必须显式 force，否则后端按设计直接返回「不重跑」
    task.forced = st === 'NEEDS_REVIEW'
    return task
  })
}

/** 结果落到队列行上（分类口径只有 `classifyResult` 一处）。 */
function applyScanResult(
  t: SF.AiGradeTaskRow, res: SF.AiGradeResult, ms: number,
): void {
  t.status = SF.classifyResult(res)
  t.transcription = res.transcription
  t.transcriptionConfidence = res.transcription_confidence
  // ★ 主观题的「证据」是逐问得分，不是转录：不带上来就只能显示「没认出内容」
  t.subs = (res.subs ?? []).map((sb) => ({
    no: sb.no, score: sb.score, max: sb.max,
  }))
  if (res.score !== null) t.score = res.score
  if (res.max_score) t.maxScore = res.max_score
  t.note = res.note || ''
  t.error = t.status === 'skipped' || t.status === 'failed' ? (res.error || '') : ''
  t.elapsedMs = ms
  aiRun.cost += Number(res.cost_yuan || 0)
  // ★ 每份落定就推进左栏（2026-11-21）：
  //   以前只在整批结束 `loadItems()` 时刷一次，老师说「数量标记有延时」。
  //   后端随结果回了 `item_progress`，这里直接采用（绝对值，不累加，
  //   所以「重批同一份」不会把数字加两遍）。
  if (t.status === 'graded') {
    aiRun.graded += 1
    bumpItemProgress('graded', res.item_progress)
  } else if (t.status === 'review') {
    aiRun.review += 1
    bumpItemProgress('review', res.item_progress)
  } else if (t.status === 'skipped') aiRun.skipped += 1
  else aiRun.failed += 1
}

/**
 * 把结果同步到主界面的那一行，老师切回来看时分数已经在了。
 *
 * ★ 现在**当前行也更新**（以前跳过）：跟随预览后，AI 判的就是眼前这一份，
 *   不更新的话「分数框写着 AI 的分、行数据还是旧的」，
 *   下一次 `syncInputs()` 会把输入框打回旧值 —— 看起来像 AI 白判了。
 *   输入框本身由 `applyFollow` 单独处理（老师手动改过的不覆盖）。
 */
function patchScanRow(t: SF.AiGradeTaskRow, res: SF.AiGradeResult): void {
  const at = rows.value.findIndex((r) => r.student_id === t.studentId)
  if (at < 0) return
  const r = rows.value[at]
  if (res.score !== null) r.score = res.score
  if (res.state) r.score_state = res.state as G.ScoreState
  r.graded = ['AUTO_GRADED', 'MANUAL_ENTERED', 'TEACHER_CONFIRMED',
    'TEACHER_MODIFIED'].includes(String(res.state || ''))
}

// ══════════════════════════════════════════════════
//  跟随预览：批到谁，中栏就切到谁
// ══════════════════════════════════════════════════
//
//  ★★ 这条链路的判据全在「基线」上：
//     派发给某一份之前，把**当时输入框里的分数**记下来；
//     这一份批完时，如果输入框**仍然等于基线**，说明老师没动过，
//     才把 AI 的分写进去。老师在这 10 秒里改过，就不覆盖 ——
//     他手上那个数是他自己判的，机器不该悄悄换掉。
//
///: 中栏顶部的「AI 正在判谁 / 判了多少」徽标
const aiFollow = reactive<{
  studentId: number | null
  text: string
  /** 为什么转人工（模型原话可能几十字）：只进 title，不进徽标 */
  reason: string
  kind: 'running' | 'ok' | 'review' | ''
}>({ studentId: null, text: '', reason: '', kind: '' })
///: 派发时的输入框基线（老师改过就不覆盖）
let aiBaseline: { studentId: number; score: number | undefined } | null = null

async function followStudent(studentId: number): Promise<void> {
  const at = rows.value.findIndex((r) => r.student_id === studentId)
  if (at < 0) return          // 被筛选掉了：不抢导航，也不写基线
  if (at !== index.value) {
    index.value = at
    await syncInputs()
  }
  aiBaseline = { studentId, score: scoreInput.value }
  const r = rows.value[at]
  aiFollow.studentId = studentId
  aiFollow.kind = 'running'
  aiFollow.text = `AI 正在判 ${r.student_name || r.student_no}`
}

/**
 * 把 AI 的结果写进当前这一份的分数框（**老师没动过才写**）。
 *
 * ★ 为什么不直接 `loadRows()`：那会整块换掉 rows，正在跑的那一行
 *   `t` 的引用失效，队列后续计数会错位；而且每次 10 秒级都刷一次列表，
 *   滚动位置会跳。
 */
async function applyFollow(t: SF.AiGradeTaskRow, res: SF.AiGradeResult): Promise<void> {
  if (aiFollow.studentId !== t.studentId) return
  const cur = rows.value[index.value]
  if (!cur || cur.student_id !== t.studentId) return

  const touched = aiBaseline !== null
    && aiBaseline.studentId === t.studentId
    && scoreInput.value !== aiBaseline.score

  if (res.score !== null && !touched) {
    scoreInput.value = Number(res.score)
    // 整题：逐问一起回填，否则「合计」与各问对不上，老师还得手填一遍
    if (res.subs?.length) {
      for (const sb of res.subs) {
        if (sb.score !== null && sb.score !== undefined) {
          subInputs.value[sb.no] = Number(sb.score)
        }
      }
    }
    aiRun.followNote = ''
  } else if (touched) {
    aiRun.followNote =
      '这一份你手动改过，AI 的结果没写进输入框（库里已经存了，切走再回来会看到）'
  }

  const review = String(res.state || '') === 'NEEDS_REVIEW'
    || res.status === 'NEEDS_REVIEW'
  aiFollow.kind = review ? 'review' : 'ok'
  // ★ 徽标只写结论，理由进 title：模型的原话经常几十个字，
  //   塞进这一行会把中栏顶栏挤坏（截图 05 实证）。
  aiFollow.reason = review ? String(res.note || res.rule || '') : ''
  aiFollow.text = review
    ? 'AI 判不准，待复核'
    : `AI 给 ${res.score ?? '—'} / ${res.max_score ?? '—'} 分`
}

/** 唯一一条主循环。逐个学生跑，跑完落总结、自动切下一题。 */
async function runAiScanLoop(): Promise<void> {
  aiStopFlag = false
  aiPauseFlag = false
  aiRun.phase = 'running'
  const itemId = aiRun.itemId
  if (!itemId) return

  for (const t of aiRun.rows) {
    if (t.status !== 'queued') continue
    // ★ 暂停：在派发下一份之前拦住。轮询而不是 Promise，
    //   因为暂停可能在请求进行中就被点了，回来时必须立刻停住。
    while (aiPauseFlag && !aiStopFlag) {
      aiRun.phase = 'paused'
      await sleep(150)
    }
    if (aiStopFlag) break
    aiRun.phase = 'running'

    // ★ 派发前切预览：老师看到的图必须就是 AI 正在判的那一张。
    //   放在请求**之前**而不是之后 —— 8–15 秒里他看着别人的图，
    //   等结果出来再切，会误以为「AI 判的是图上这个人」。
    if (aiRun.follow) await followStudent(t.studentId)
    // ★ 无论是否跟随预览，队列第一行都切到正在批的这一份：
    //   老师关掉「跟随预览」是为了不被抢导航，不是想在一屏 40 行里
    //   往下翻着找「现在批到谁」。
    aiRun.focusStudentId = t.studentId

    t.status = 'running'
    const t0 = Date.now()
    try {
      const res = aiRun.kind === 'SUBJECTIVE'
        ? await SF.aiAutoGradeOne(id.value, {
          studentId: t.studentId,
          paperItemId: itemId,
        })
        : await SF.scanGradeOne(id.value, {
          studentId: t.studentId,
          paperItemId: itemId,
          force: t.forced,
        })
      applyScanResult(t, res, Date.now() - t0)
      patchScanRow(t, res)
      await applyFollow(t, res)
    } catch (e) {
      // ★ 单份失败不打断整批：一份图坏掉不该让剩下 40 份都停下
      t.status = 'failed'
      t.error = e instanceof Error ? e.message : '批改请求失败'
      t.elapsedMs = Date.now() - t0
      aiRun.failed += 1
    }
    aiRun.done += 1
  }

  await finishAiScan()
  // ★ 后台批改结束后窗口是关着的：不给提示，老师只会看到浮条突然消失，
  //   既不知道批完了没有，也不知道有几份转人工。提示里带上总结。
  if (!aiRun.open) {
    // ★ 一次性 toast 与「列表下方那段话」不是一回事：窗口关着时老师看不到
    //   队列，只靠这一句知道结果。所以它保留，但只说数字，不复述
    //   「已切到第几题」（他切过去自己就看见了）。
    // ★ 用局部变量读 phase：TS 会把上面的赋值收窄成 running/paused，
    //   直接比较 'stopped' 会被判成「两个类型没有交集」。
    const phaseNow: string = aiRun.phase
    const head = aiRun.leftItem ? `第 ${aiRun.leftItem.seq} 题` : '本题'
    const detail = `已批改 ${aiRun.graded} 份`
      + `，待复核 ${aiRun.review} 份`
      + (aiRun.skipped ? `，跳过 ${aiRun.skipped} 份` : '')
      + (aiRun.failed ? `，失败 ${aiRun.failed} 份` : '')
    const text = `${head}${phaseNow === 'stopped' ? '已终止' : '已批完'}：${detail}`
    if (aiRun.failed) ElMessage.warning(text)
    else ElMessage.success(text)
  }
}

/** 收尾：标记未跑的、同步主界面、自动切到下一道还有待批的填空题。 */
async function finishAiScan(): Promise<void> {
  const stopped = aiStopFlag
  for (const t of aiRun.rows) {
    if (t.status === 'queued') t.status = 'cancelled'
  }
  aiRun.phase = stopped ? 'stopped' : 'done'
  aiRun.finishedAt = Date.now()
  // ★ 不再往 `message` 里拼「本题批完：直接给分 17 份，转人工 6 份…」
  //   （2026-11-21 用户要求删除）：那三个数字已在进度条下方常驻，
  //   同一信息说第二遍只是噪音。`message` 现在只承载「上次被中断」
  //   这类界面自己说不清的话（见 `restoreAiRun()`）。
  aiRun.message = ''

  // ★ 老师在后台批改期间换了题：不抢导航，只告诉他结果在哪一题
  const left = aiRun.itemId !== activeItemId.value
  if (left) {
    aiRun.leftItem = { seq: aiRun.itemSeq ?? 0 }
    aiRun.next = null
    await loadItems()
    return
  }

  await loadRows(true)
  await loadItems()
  aiRun.leftItem = null

  if (stopped) {
    aiRun.next = null
    return
  }
  // ★ 只切到**AI 能处理的题型**（填空 + 主观题）。作文虽在主观题集合里，
  //   但它只给建议不自动落分，切过去「继续批」会变成一句假话。
  const next = items.value.find(
    (i) => AI_GRADE_TYPES.includes(i.type) && i.pending > 0
      && i.paper_item_id !== aiRun.itemId,
  )
  if (!next) {
    aiRun.next = null
    return
  }
  await pickItem(next.paper_item_id)
  aiRun.next = {
    itemId: next.paper_item_id, seq: next.seq, pending: next.pending,
  }
}

/**
 * 开始批某一题（缺省=当前题）。
 *
 * ★ 窗口一开就开跑，不是「打开窗口再点一次开始」——老师点的是
 *   「开始 AI 批改本题」，多一次确认只是多一次点击。
 */
async function startAiScan(targetItemId?: number): Promise<void> {
  if (aiRunBusy.value) return
  const target = targetItemId ?? activeItemId.value
  if (!target) return
  const meta = items.value.find((i) => i.paper_item_id === target)
  if (!meta) {
    ElMessage.warning('找不到这道题，请刷新后重试')
    return
  }
  if (!AI_GRADE_TYPES.includes(meta.type)) {
    ElMessage.info(`这道题（${meta.type_label || meta.type}）不支持 AI 批改`)
    return
  }
  if (target !== activeItemId.value) {
    // ★ 走 pickItem：它会清掉「沿用上一题的分数」并整块换掉 rows/subQuestions
    await pickItem(target)
  }

  // ★ 变量名不能叫 `maxScore`：模块级已有一个同名 ref（当前题的配分），
  //   同名会变成「自己引用自己」，TS 直接报 used before declaration。
  const itemMax = String(meta.max_score ?? maxScore.value)
  const kind = meta.type === 'FILL_BLANK' ? 'FILL_BLANK' : 'SUBJECTIVE'
  const tasks = buildScanTasks(rows.value, itemMax, kind)
  aiRun.itemId = target
  aiRun.itemSeq = meta.seq
  aiRun.kind = kind
  aiRun.followNote = ''
  aiFollow.studentId = null
  aiFollow.text = ''
  aiFollow.kind = ''
  // ★ 空白名或不存在的题一律先回队列页签：进来停在「评分建议」上
  //   会让老师以为「开始批改」这个按钮不见了。
  aiTab.value = 'queue'
  aiRun.maxScore = itemMax
  aiRun.stemText = meta.stem_text || stemText.value
  aiRun.rows = tasks
  aiRun.total = tasks.filter((t) => t.status === 'queued').length
  aiRun.done = 0
  aiRun.graded = 0
  aiRun.review = 0
  aiRun.skipped = tasks.filter((t) => t.status === 'skipped').length
  aiRun.failed = tasks.filter((t) => t.status === 'failed').length
  aiRun.cost = 0
  aiRun.next = null
  aiRun.leftItem = null
  aiRun.message = ''
  aiRun.open = true
  aiRun.startedAt = Date.now()
  aiRun.finishedAt = null
  aiRun.focusStudentId = null

  if (!aiRun.total) {
    aiRun.phase = 'done'
    aiRun.message = tasks.length
      ? `没有需要批改的：${tasks.length} 份都已定稿、已批过或没有切图`
      : '这道题还没有学生作答记录'
    return
  }
  void runAiScanLoop()
}

function pauseAiScan(): void {
  if (aiRun.phase !== 'running') return
  aiPauseFlag = true
  // 立刻置为「已暂停」让按钮状态可信；正在识别的那一份仍会跑完
  aiRun.phase = 'paused'
}

function resumeAiScan(): void {
  if (aiRun.phase !== 'paused') return
  aiPauseFlag = false
  aiRun.phase = 'running'
}

function stopAiScan(): void {
  if (!aiRunBusy.value) return
  aiStopFlag = true
  aiPauseFlag = false      // 解除暂停的等待，让循环能走到 break
  aiRun.phase = 'stopping'
}

/**
 * 重批队列里的某一份（**只给转人工 / 失败的行**）。
 *
 * ★★ 这是「AI 批改这一份」唯一正当的落点：
 *   主流程必须是批量（老师点一次批全班）；单份的用途只有三种 ——
 *   补救遗留、怀疑认错字、新题型先试一份。把它做成右栏常驻按钮，
 *   会让老师养成「一份一份点」的习惯，那比手动判还慢。
 *
 * ★ 计数要**先减后加**：这一行原来已计入 review/failed，
 *   不改就会统计成两份（老师在总结里会看到「转人工 4 份」而实际只有 3 份）。
 */
async function retryAiOne(studentId: number): Promise<void> {
  if (aiRunBusy.value || !aiRun.itemId) return
  const t = aiRun.rows.find((r) => r.studentId === studentId)
  if (!t) return
  if (t.status === 'review') aiRun.review = Math.max(0, aiRun.review - 1)
  else if (t.status === 'failed') aiRun.failed = Math.max(0, aiRun.failed - 1)
  else if (t.status === 'graded') aiRun.graded = Math.max(0, aiRun.graded - 1)
  aiRun.done = Math.max(0, aiRun.done - 1)
  t.status = 'queued'
  t.forced = true
  t.error = ''
  t.note = ''
  aiRun.message = ''
  aiRun.phase = 'running'
  // ★ 重批的这一份冒到第一行（老师刚点的就是他）
  aiRun.focusStudentId = studentId
  void runAiScanLoop()
}

/** 只看待复核（中栏筛选 + AI 区结束态的入口都走这里）。 */
async function onlyReview(): Promise<void> {
  rowFilter.value = 'review'
  await loadRows()
}

/** 左栏「待复核 N」徽标：切到该题 + 直接筛出待复核。 */
async function openReviewOf(itemId: number): Promise<void> {
  if (itemId !== activeItemId.value) await pickItemByUser(itemId)
  await onlyReview()
}

/**
 * 结束态「只看转人工的 N 份」。
 *
 * ★ 必须落在**刚批完那道题**上：批完会自动切到下一题，而
 *   `onlyReview()` 筛的是「当前题」—— 下一题当然没有转人工的份，
 *   点了以后列表是空的（截图 06 抓到：点了按钮界面纹丝不动）。
 */
async function reviewRunItem(): Promise<void> {
  const itemId = aiRun.itemId
  if (!itemId) return
  if (itemId !== activeItemId.value) await pickItemByUser(itemId)
  await onlyReview()
}

/**
 * AI 填空判等（P0-1）：规则拿不准时补一次语义判等。
 *
 * ★ 只对填空题、且尚未给出确定结论的行显示按钮。判等高置信会改分，
 *   但仍是 AI 建议——老师看到改分后照常可手动覆盖。
 * ★ 判等后刷新这一行（分数/状态/明细都变了），不整页刷新。
 */
const judging = ref(false)
async function judgeEquiv(): Promise<void> {
  const r = row.value
  if (!r?.score_id || judging.value) return
  judging.value = true
  // ★ 提示留到刷新之后再弹：以前是「已改分」先出现而分数还是旧的，
  //   老师会以为改分没生效。现在提示与回填后的分数同时可见。
  type Notice = { kind: 'success' | 'info' | 'warning'; text: string }
  let notice: Notice | null = null
  try {
    const res = await judgeFillEquiv(r.score_id)
    if (res.status === 'OK') {
      notice = {
        kind: 'success',
        text: res.changed
          ? `AI 判等已改分（${res.equivalent ? '判等价' : '判不等价'}，置信度 ${Math.round((res.confidence ?? 0) * 100)}%），可手动覆盖`
          : `AI 判等：${res.equivalent ? '等价' : '不等价'}（分数未变）`,
      }
    } else if (res.status === 'UNSURE') {
      notice = { kind: 'info', text: 'AI 拿不准，已转待复核，请按卷面判分' }
    } else if (res.status === 'SKIPPED_ALREADY_CORRECT') {
      notice = { kind: 'info', text: '规则已明确判对，无需判等' }
    } else {
      notice = { kind: 'warning', text: 'AI 判等未生效：' + (res.error || res.status) }
    }
    // ★ 重新取这一行的分数/状态/明细（判等可能改了分），并留在本学生
    await loadRows(true)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '判等失败')
  } finally {
    judging.value = false
  }
  if (notice) {
    if (notice.kind === 'success') ElMessage.success(notice.text)
    else if (notice.kind === 'info') ElMessage.info(notice.text)
    else ElMessage.warning(notice.text)
  }
}

// ══════════════════════════════════════════════════
//  P1 逐评分点建议分（**只建议，不落分**）
// ══════════════════════════════════════════════════
//
//  ★★ 这一块最要紧的不是「怎么把建议显示出来」，而是
//     **建议与得分在界面上必须一眼可分**：
//
//       得分      老师填的 / 已确认的，落在 `score_points.subs`
//       AI 建议   AI 给的，落在 `score_points.ai_suggest`，**不生效**
//
//     如果建议被直接预填进输入框，老师扫一眼看到「有分」就 Enter，
//     等于 AI 自动落分——而主观题永不自动落分是硬约束。
//     所以建议只以标签形式挂在输入框旁边，必须**显式点「采纳」**
//     才会进输入框，且采纳后仍要老师按保存。

const suggesting = ref(false)
/** 本次编辑是否采纳了 AI 建议（只影响留痕，不改变分数含义） */
const aiAdopted = ref(false)
/** 这次是否走双评仲裁（两次调用，成本翻倍，默认关） */
const dualSuggest = ref(false)

/** 当前这份的建议（与后端同一份数据：读的是 `ai_suggest`，不是 `subs`）。 */
const currentSuggest = computed(() => row.value?.ai_suggest ?? null)

/** 按小问序号索引的建议，模板里 O(1) 取。 */
const suggestByNo = computed<Record<number, S.SuggestPoint>>(() => {
  const out: Record<number, S.SuggestPoint> = {}
  for (const s of currentSuggest.value?.subs ?? []) out[s.no] = s
  return out
})

/** 独立题：合成出来的唯一评分点（后端 `_brief` 就是这么造的）。 */
const wholeSuggest = computed<S.SuggestPoint | null>(
  () => currentSuggest.value?.subs?.[0] ?? null,
)

/** 有可填的建议点（全是 `null` 就不该显示「采纳」按钮）。 */
const adoptable = computed(() =>
  (currentSuggest.value?.subs ?? []).some((s) => S.suggestValue(s) !== null),
)

/**
 * 双评 / 降级提示条。
 *
 * ★ 三件事必须在界面上说清楚，否则老师会误判 AI 的可信度：
 *   1. 这次到底是双评还是单评（请求了双评但没配够模型 → 显式退化）
 *   2. 两个模型差多少（分差 / 阈值）
 *   3. 分歧大时**不要**按建议判分
 */
const suggestBanner = computed<{
  kind: 'success' | 'info' | 'warning'
  title: string
  desc: string
} | null>(() => {
  const sug = currentSuggest.value
  if (!sug) return null
  const rv = sug.review
  if (rv?.degraded_reason) {
    return {
      kind: 'warning',
      title: '双评未生效，本次为单评',
      desc: `${rv.degraded_reason}。单评建议的可信度低于双评，请更谨慎地核对。`,
    }
  }
  if (rv?.mode !== 'dual') return null
  const line = S.dualSummary(rv)
  if (rv.disagreement) {
    return {
      kind: 'warning',
      title: '两个模型分歧较大',
      desc: `${line}。三次仍谈不拢，说明这道题的评分标准本身可能有歧义，`
        + '请完全按卷面判分，不要按建议给分。',
    }
  }
  return {
    kind: 'success',
    title: rv.arbitrated ? '双评已仲裁' : '双评一致',
    desc: `${line}。合并策略：${
      rv.merge === 'average' ? '取平均取整'
        : rv.merge === 'higher' ? '取高分' : '取低分（保守）'}。`,
  }
})

/** 建议点的显示文本：`3 / 4`；判不了时明确写「判不了」而不是 0。 */
function suggestText(p: S.SuggestPoint): string {
  const v = S.suggestValue(p)
  const max = p.max ? ` / ${p.max}` : ''
  return v === null ? `判不了${max}` : `${v}${max}`
}

/**
 * 采纳建议（填进输入框）。
 *
 * ★ 只填**模型给出数值**的点：`suggest: null` 表示「这一点判不了」，
 *   填 0 就是把「不知道」当成「零分」，学生会白丢分。
 * @param no 只采纳某一问；不传则全部采纳
 */
function adoptSuggest(no?: number): void {
  const sug = currentSuggest.value
  if (!sug) return
  let filled = 0

  if (hasSubs.value) {
    const next = { ...subInputs.value }
    for (const s of sug.subs ?? []) {
      if (no != null && s.no !== no) continue
      const v = S.suggestValue(s)
      if (v === null) continue
      next[s.no] = v
      filled += 1
    }
    subInputs.value = next
  } else {
    const p = sug.subs?.[0]
    const v = p ? S.suggestValue(p) : null
    if (v !== null) {
      scoreInput.value = v
      filled = 1
    }
  }

  if (!filled) {
    ElMessage.info('这一份没有可填的建议（模型判定为无法评分）')
    return
  }
  // ★ 采纳只是**预填**，分数还没落库；后面老师仍可逐点改写。
  //   `ai_adopted` 记的是「这份分数是看了 AI 建议后填的」这个事实，
  //   改写过的明细也会随分数一起留档（P2 校准要这对样本）。
  aiAdopted.value = true
  notifyAdopted()
}

function notifyAdopted(): void {
  ElMessage.success(
    hasSubs.value
      ? '已把建议填进各问，请逐点核对后保存（可改写）'
      : '已填入建议分，请核对后保存（可改写）',
  )
}

/**
 * 取一次 AI 建议。
 *
 * ★ 不刷新整页名单：本接口**只写建议**，分数 / 状态 / 明细都不变，
 *   重新拉 200 行只为拿一个只读字段，纯属浪费且会冲掉滚动位置。
 *   直接把返回的建议挂到当前行上（与后端落库的是同一份）。
 */
async function runSuggest(): Promise<void> {
  const r = row.value
  const itemId = activeItemId.value
  if (!r || !itemId || suggesting.value) return
  suggesting.value = true
  try {
    // ★ 有评分记录走按 id 的入口；没有就走「按坐标」的入口（后端会补一个
    //   PENDING 空行）。后者是**阅卷页真正会用到的路径**：主观题在教师
    //   动手之前没有任何评分记录，只按 score_id 调用等于永远点不动。
    const res = r.score_id
      ? await S.suggestSubjectiveScore(r.score_id, { dual: dualSuggest.value })
      : await S.suggestForStudent(id.value, {
        studentId: r.student_id,
        paperItemId: itemId,
        dual: dualSuggest.value,
      })
    if (res.ai_suggest) r.ai_suggest = res.ai_suggest
    // 后端补建了空行就把 id 接住：后续「AI 判等 / 看卷面」都要用它
    if (!r.score_id && res.score_id) r.score_id = res.score_id

    if (res.status === 'OK' || res.status === 'PARTIAL') {
      const sug = res.ai_suggest
      const conf = S.confidencePct(sug?.confidence)
      const tail = res.status === 'PARTIAL'
        ? `，${sug?.invalid?.length ?? 0} 个评分点不可用已剔除`
        : ''
      ElMessage.success(
        `AI 建议 ${sug?.total ?? '—'} / ${sug?.max ?? '—'} 分`
        + `（置信度 ${conf}${tail}）。核对后可点「采纳建议」`,
      )
    } else if (res.status === 'UNSURE') {
      ElMessage.info('AI 没把握，未给出建议，请按卷面判分')
    } else if (res.status === 'SKIPPED_FINAL') {
      ElMessage.info('这一份已定稿，未覆盖教师结论')
    } else if (res.status === 'SKIPPED_NOT_SUBJECTIVE') {
      ElMessage.info('这不是主观题，不需要评分建议')
    } else {
      ElMessage.warning('建议生成失败：' + (res.error || res.status))
    }
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : 'AI 建议失败')
  } finally {
    suggesting.value = false
  }
}

// ══════════════════════════════════════════════════
//  P1 答案聚类（**只读组织，不套分**）
// ══════════════════════════════════════════════════
//
//  ★ 后端返回体里没有任何「按簇给分」的入口，这里也不造一个。
//    聚类的作用是让老师先看清「45 份里其实只有 6 种写法」，
//    以及从同簇分数分散度发现「标准答案可能有歧义」。

const clusterOpen = ref(false)
const clusterLoading = ref(false)
const clusterData = ref<A.AnswerClustersResult | null>(null)
const clusterError = ref('')

async function openClusters(): Promise<void> {
  const itemId = activeItemId.value
  if (!itemId) return
  clusterOpen.value = true
  clusterLoading.value = true
  clusterError.value = ''
  try {
    clusterData.value = await A.fetchAnswerClusters(id.value, itemId)
  } catch (e) {
    clusterData.value = null
    clusterError.value = e instanceof Error ? e.message : '聚类失败'
  } finally {
    clusterLoading.value = false
  }
}

/** 在簇里点某位学生 → 跳到中栏那一份（只导航，不改任何数据）。 */
async function jumpToStudent(studentId: number): Promise<void> {
  let at = rows.value.findIndex((x) => x.student_id === studentId)
  if (at < 0) {
    // ★★ 「待复核」是本地筛：点一条已批过的任务，当前 rows 里当然没有他。
    //   以前这里直接弹「不在当前筛选结果里」，老师理解为报错，
    //   而他的诉求恰恰是「让我看一眼那一份」。
    //   现在自动切回「全部」再定位 —— 筛选是被动让位的，不是拒绝。
    if (rowFilter.value !== 'all') {
      rowFilter.value = 'all'
      await loadRows(true)
      at = rows.value.findIndex((x) => x.student_id === studentId)
    }
  }
  if (at < 0) {
    ElMessage.info('这名学生不在本题名单里')
    return
  }
  clusterOpen.value = false
  await goTo(at)
}

/**
 * 队列列表与预览同步（2026-11-21）。
 *
 * ★ 只在这名学生**确实在这次队列里**时才设焦点：
 *   老师手工翻到一个不在队列里的学生（已批过的、别的题的），
 *   不该把队列第一行换成他 —— 那会让「本次批了哪几份」失焦。
 */
function focusIfInQueue(studentId: number | null | undefined): void {
  if (!studentId) return
  if (!aiRun.rows.some((t) => t.studentId === studentId)) return
  aiRun.focusStudentId = studentId
}

async function goTo(i: number): Promise<void> {
  if (i < 0 || i >= rows.value.length) return
  if (i !== index.value) {
    index.value = i
    await syncInputs()
  }
  // ★ 预览切人 → 队列对应行冒到第一行（不再需要往下滚着找）
  focusIfInQueue(rows.value[i]?.student_id)
}

async function prev(): Promise<void> {
  await goTo(index.value - 1)
}

async function next(): Promise<void> {
  await goTo(index.value + 1)
}

// ══════════════════════════════════════════════════
//  切换题目 / 筛选
// ══════════════════════════════════════════════════

async function pickItem(itemId: number): Promise<void> {
  if (itemId === activeItemId.value) return
  activeItemId.value = itemId
  // ★ 换题才清图缓存（2026-11-21）：不同题的切图是不同资产，
  //   留着占内存；而**同题内**翻页必须命中缓存，否则每次都要重下。
  //   以前清在 `loadRows()` 里，等于翻一页就清一次。
  clearCache()
  // ★ 切题清空沿用分：不同题配分不同，绝不能把上一题的分数带过来。
  preferredScore.value = undefined
  // ★ 徽标也得清：它讲的是「上一题某一分的判读结论」，
  //   留着会挂到新题的学生头上（截图 05 抓到：第 32 题的图上写着第 31 题的理由）。
  aiFollow.studentId = null
  aiFollow.text = ''
  aiFollow.reason = ''
  aiFollow.kind = ''
  aiBaseline = null
  // ★ 换题：队列焦点作废（新题的队列还没建）
  aiRun.focusStudentId = null
  ensureDockItem()
  await loadRows()
  // ★ 题型变了才重取错因选项（同题型顺序相同，不白花一次请求）
  void loadErrorTagOptions()
}

async function onFilterChange(): Promise<void> {
  await loadRows()
}

// ══════════════════════════════════════════════════
//  快捷键
// ══════════════════════════════════════════════════

/**
 * 数字键自动聚焦分数输入：老师看完答案直接按数字即可录入，
 * 不必先用鼠标点分数框。独立题聚焦整题框；逐问模式聚焦第一处未填的小问。
 */
function focusScoreForDigit(): void {
  if (hasSubs.value) {
    const no = subMissing.value[0] ?? subQuestions.value[0]?.no
    if (no != null) subNumberRefs.value[no]?.focus()
    return
  }
  scoreNumberRef.value?.focus()
}

function onKeydown(e: KeyboardEvent): void {
  const el = e.target as HTMLElement | null
  const inField = !!el
    && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA'
        || el.isContentEditable)

  // ★ 数字键：焦点不在输入控件时，自动聚焦分数框。
  //   不拦截组合键（Alt/Ctrl+数字是浏览器快捷键），不拦正在输入的状态。
  if (!inField && /^[0-9]$/.test(e.key)
      && !e.ctrlKey && !e.metaKey && !e.altKey && !saving.value
      && !finishedAll.value && !pageMode.value) {
    focusScoreForDigit()
    return
  }

  // ★ 输入框里只接管 Ctrl/Cmd+Enter：
  //   评语要多行时 Enter 必须是换行，否则老师打不出第二句。
  if (inField && !(e.key === 'Enter' && (e.ctrlKey || e.metaKey))) return

  switch (e.key) {
    case 'Enter':
      e.preventDefault()
      void save(true)
      break
    case 'ArrowLeft':
      e.preventDefault()
      void prev()
      break
    case 'ArrowRight':
      e.preventDefault()
      void next()
      break
    case 'a':
    case 'A':
      e.preventDefault()
      void togglePage()
      break
    case 's':
    case 'S':
      e.preventDefault()
      void next()
      break
    case 'Escape': {
      // ★★ 弹层开着时 Esc 只关弹层，不准退出阅卷（2026-11-21 截图验收抓到）：
      //    筛选下拉展开时按 Esc，Element Plus 会关掉下拉，而这里**同时**
      //    执行了 `router.back()` —— 老师只是想把下拉收起来，
      //    结果整页被弹回上一屏，正在看的那一份也没了。
      //    （下拉不是 dialog，不会吃掉按键，所以必须在页面这一层让位。）
      const popperOpen = Array
        .from(document.querySelectorAll('.el-popper'))
        .some((el) => (el as HTMLElement).offsetParent !== null)
      if (popperOpen) return
      e.preventDefault()
      if (pageMode.value) void togglePage()
      else router.back()
      break
    }
    default:
      break
  }
}

// ══════════════════════════════════════════════════
//  生命周期
// ══════════════════════════════════════════════════

onMounted(async () => {
  window.addEventListener('keydown', onKeydown)
  if (!store.detail || store.detail.id !== id.value) {
    void store.load(id.value).catch(() => undefined)
  }
  await loadItems()
  // ★ 先恢复上次的队列，它会（必要时）把当前题切回那一题；
  //   再拉这一题的逐份名单，然后用库里的真实状态对齐队列。
  //   顺序反了会把队列对齐到「上一题」的名单上。
  restoreAiRun()
  await loadRows()
  if (aiRun.rows.length && aiRun.itemId === activeItemId.value) {
    alignRunWithRows()
  }
  void loadErrorTagOptions()
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown)
  clearCache()
  // ★ 离开页面就收队：手上那一份让它自然跑完（结果仍会落库），
  //   不再派新的。不这么做的话，老师切走后队列还在后台默默花钱。
  aiStopFlag = true
  aiPauseFlag = false
})
</script>

<template>
  <div class="review">
    <!-- ═════════ 顶栏 ═════════ -->
    <header class="review__head">
      <div class="review__title">
        <h1 class="page-title">主观题阅卷</h1>
        <p class="zf-muted review__sub">
          {{ store.detail?.title ?? '' }}
          <span v-if="store.detail?.classroom_name">
            · {{ store.detail.classroom_name }}
          </span>
        </p>
      </div>
      <div class="zf-row">
        <span class="review__overall">
          整卷 <b>{{ overall.graded }}</b> / {{ overall.total }}
          （{{ overallPct }}%）
        </span>
        <el-button
          size="small"
          @click="router.push({ name: 'GradingWorkbench', params: { id } })"
        >
          按学生批
        </el-button>
        <el-button
          size="small"
          @click="router.push({ name: 'AssignmentDetail', params: { id } })"
        >
          返回详情
        </el-button>
      </div>
    </header>

    <el-alert
      v-if="error"
      type="error"
      :closable="false"
      show-icon
      :title="error"
      class="review__alert"
    />

    <div class="review__body">
      <!-- ═════════ 左栏：题目清单 ═════════ -->
      <aside v-loading="itemsLoading" class="panel panel--left">
        <div class="panel__head">
          <span>主观题（{{ items.length }}）</span>
          <span class="zf-dim">已批 / 应批 · 待复核单列</span>
        </div>
        <div v-if="!items.length && !itemsLoading" class="zf-empty">
          这份卷没有主观题，全部由机器批改
        </div>
        <ul class="item-list">
          <li
            v-for="it in items"
            :key="it.paper_item_id"
            class="item"
            :class="{
              'item--active': it.paper_item_id === activeItemId,
              'item--done': it.pending === 0 && !it.needs_review,
            }"
            @click="pickItemByUser(it.paper_item_id)"
          >
            <div class="item__top">
              <span class="item__seq">第 {{ it.seq }} 题</span>
              <span class="item__tags">
                <!-- ★ 待复核必须**单独**显示，不能混进「未批」：
                     它是「批过但不敢定稿」，是老师唯一需要动脑的地方。
                     点它 = 切到该题 + 直接筛出这几份。 -->
                <button
                  v-if="it.needs_review"
                  type="button"
                  class="item__review"
                  :title="`${it.needs_review} 份 AI 判过但需要人看：点击只看这几份`"
                  @click.stop="openReviewOf(it.paper_item_id)"
                >
                  待复核 {{ it.needs_review }}
                </button>
                <el-tag
                  size="small"
                  :type="it.pending === 0 && !it.needs_review ? 'success' : 'warning'"
                >
                  {{ it.graded }}/{{ it.total_students }}
                </el-tag>
              </span>
            </div>
            <div class="item__meta">
              {{ it.type_label }} · {{ it.max_score }} 分
              <span v-if="it.section_title"> · {{ it.section_title }}</span>
            </div>
            <!-- ★ 阅卷页也要渲染公式：老师判断「学生这一步对不对」
                 靠的就是题面里的公式能不能看清 -->
            <MathText
              tag="div"
              class="item__stem"
              :source="it.stem_text || '（无题干快照）'"
            />
            <div class="item__bar">
              <span
                class="item__bar-fill"
                :style="{
                  width: it.total_students
                    ? (it.graded / it.total_students) * 100 + '%'
                    : '0%',
                }"
              />
            </div>
          </li>
        </ul>
      </aside>

      <!-- ═════════ 中栏：答题图 ═════════ -->
      <main class="panel panel--mid">
        <div class="panel__head">
          <span>
            <template v-if="row">
              {{ row.student_no }} {{ row.student_name }}
              <span class="zf-dim">
                · 第 {{ activeItem?.seq }} 题 · 第
                {{ index + 1 }}/{{ rowCount }} 份
              </span>
            </template>
            <template v-else>答题图</template>
            <!-- ★ 跟随预览的实时徽标：AI 正在判谁 / 判了多少。
                 没有它，「AI 在跑」这件事只体现在下方清单里，
                 而老师看的是中间这张图 —— 他不会往下看。 -->
            <el-tag
              v-if="aiFollow.text"
              size="small"
              :type="aiFollow.kind === 'review' ? 'warning'
                : aiFollow.kind === 'ok' ? 'success' : 'primary'"
              effect="plain"
              class="mid__aibadge"
              :title="aiFollow.reason || aiFollow.text"
            >
              {{ aiFollow.text }}
            </el-tag>
          </span>
          <div class="zf-row">
            <!-- ★ 三态筛选：`待复核` 是**批过但不敢定稿**，
                 它不是「未批」的一种。混在「只看未批」里，
                 老师永远不知道该去复核哪几份。 -->
            <el-select
              v-model="rowFilter"
              size="small"
              style="width: 118px"
              @change="onFilterChange"
            >
              <el-option label="全部" value="all" />
              <el-option label="未批" value="pending" />
              <el-option
                label="待复核"
                value="review"
                :disabled="!activeItem?.needs_review"
              />
            </el-select>
            <el-button
              size="small"
              :disabled="index <= 0"
              @click="prev"
            >
              上一份
            </el-button>
            <el-button
              size="small"
              :disabled="index >= rowCount - 1"
              @click="next"
            >
              下一份
            </el-button>
            <el-button size="small" @click="togglePage">
              {{ pageMode ? '看切图' : '看整体' }}
            </el-button>
            <!-- ★ 聚类是「这道题一共有多少种写法」，**只读**：
                 分组看人、发现评分标准歧义，不提供按簇套分。 -->
            <el-button
              size="small"
              :disabled="!activeItemId"
              @click="openClusters"
            >
              答案聚类
            </el-button>
          </div>
        </div>

        <!-- ★ 中栏内部改成上下两段：预览（弹性）+ AI 区（停靠、可拖高）。
             以前 AI 是 780px 弹窗，直接压掉一半答题图。 -->
        <div class="midcol">
        <div v-loading="rowsLoading || cropLoading" class="viewer">
          <!-- 多段（跨页作文）：按段切换，不把 4 张图竖着挤在一屏 -->
          <div v-if="parts.length > 1 && !pageMode" class="parts">
            <el-radio-group
              v-model="partIndex"
              size="small"
              @change="loadImage"
            >
              <el-radio-button
                v-for="p in parts"
                :key="p.part_index"
                :value="p.part_index"
              >
                第 {{ p.part_index }} 段
                <span v-if="p.page_no">（P{{ p.page_no }}）</span>
              </el-radio-button>
            </el-radio-group>
          </div>

          <div
            v-if="pageMode"
            v-loading="pageLoading"
            class="page-view"
          >
            <div
              v-if="sectionBoxStyle"
              class="section-view"
              :style="sectionBoxStyle"
            >
              <img
                v-if="pageUrl"
                :src="pageUrl"
                :style="sectionImgStyle || undefined"
                alt="大题答题区扫描图"
              >
              <span
                v-if="currentInSectionStyle"
                class="section-view__current"
                :style="currentInSectionStyle"
              />
            </div>
            <p class="zf-dim page-view__hint">
              当前显示整道大题的答题范围<span v-if="row?.section_title">（{{ row.section_title }}）</span>，
              已自动放大到全题。<template v-if="currentInSectionStyle">红框 = 正在批的这道小题。</template>
              按 A 切回单题切图。
            </p>
          </div>

          <ScanImageViewer
            v-else-if="cropUrl"
            :src="cropUrl"
            alt="答题切图"
          />
          <!-- ★ 纯线上作业：没有扫描件，这里放**学生写的原文**。
               否则中栏一片空白，老师只能盲判。 -->
          <div v-else-if="imageMissing" class="online-answer">
            <div class="online-answer__head">
              <el-tag size="small" type="info" effect="plain">线上作答</el-tag>
              <span class="zf-dim">
                这份作业在线上提交，没有扫描件；下面是学生原文
              </span>
            </div>
            <div v-if="row?.student_answer" class="online-answer__body">
              {{ row.student_answer }}
            </div>
            <div v-else class="zf-empty">这名学生没有填写作答内容（空白）</div>
          </div>
          <div v-else class="zf-empty">正在取图…</div>
        </div>

        <!-- ═════════ AI 区（**停靠在预览下方**，不是弹窗） ═════════
             ★★ 状态在**页面**这一层，不在组件里：收起（后台批改）
               只把高度压成一条窄条，队列照跑；组件卸载也不会掐断循环。
             ★★ 所有 AI 动作都在这里：批改队列 / 评分建议。
               右栏只留「用建议 / 采纳建议」——它们是分数输入框的注解，
               搬下来会让老师来回滚动核对，反而更慢。 -->
        <ScanFillBlankJobBar
          :assignment-id="id"
          @running-change="fillJobRunning = $event"
          @finished="reloadAfterFillJob"
        />
        <AiScanDock
          :state="aiRun"
          :locked="fillJobRunning"
          :collapsed="aiCollapsed"
          :height="aiHeight"
          :force-redo="forceRedo"
          :tab="aiTab"
          :suggest-available="aiSuggestAvailable"
          :pending-count="aiPendingCount"
          :type-label="activeItem?.type_label || ''"
          :records="aiRecords"
          :records-loading="aiRecordsLoading"
          @update:collapsed="aiCollapsed = $event"
          @update:height="aiHeight = $event"
          @update:forceRedo="forceRedo = $event"
          @update:follow="aiRun.follow = $event"
          @update:tab="aiTab = $event"
          @start="startAiScan()"
          @pause="pauseAiScan"
          @resume="resumeAiScan"
          @stop="stopAiScan"
          @continue-next="startAiScan(aiRun.next?.itemId)"
          @jump="jumpToStudent"
          @retry="retryAiOne"
          @review-only="reviewRunItem()"
          @clear-run="clearAiRun"
          @reload-records="loadAiRecords"
        >
          <template #tools>
            <!-- ★ P0-1 填空判等（**线上作答**专用）：扫描卷在
                 `Response` 里没有文字答案，判等只会返回「拿不准」，
                 所以只在这一种行上出现，且不占队列位置。 -->
            <el-button
              v-if="row?.question_type === 'FILL_BLANK' && !row?.has_crop
                && row?.graded && row?.is_correct === null"
              size="small"
              :loading="judging"
              @click="judgeEquiv"
            >
              AI 判等
            </el-button>
          </template>
          <template #suggest>
            <div class="dsug">
              <div class="dsug__bar">
                <el-button
                  size="small"
                  :loading="suggesting"
                  :disabled="!activeItemId || saving"
                  @click="runSuggest"
                >
                  取这一份的评分建议
                </el-button>
                <el-checkbox v-model="dualSuggest" size="small">
                  双评仲裁
                </el-checkbox>
                <span class="zf-dim dsug__hint">
                  只给建议、不落分；要落分走「批改队列」
                </span>
                <el-button
                  v-if="adoptable"
                  size="small"
                  text
                  @click="adoptSuggest()"
                >
                  全部采纳
                </el-button>
              </div>

              <el-alert
                v-if="suggestBanner"
                :type="suggestBanner.kind"
                :title="suggestBanner.title"
                :description="suggestBanner.desc"
                :closable="false"
                show-icon
                class="dsug__alert"
              />

              <div v-if="currentSuggest" class="dsug__sum">
                <el-tag size="small" type="info" effect="plain">
                  AI 建议合计 {{ currentSuggest.total }} / {{ currentSuggest.max }}
                </el-tag>
                <span class="zf-dim">
                  置信 {{ S.confidenceLabel(currentSuggest.confidence) }}
                  · {{ currentSuggest.status }}
                </span>
              </div>
              <div v-if="currentSuggest?.subs?.length" class="dsug__list">
                <div
                  v-for="p in currentSuggest.subs"
                  :key="p.no"
                  class="dsug__row"
                >
                  <span class="dsug__no">({{ p.no }})</span>
                  <b class="dsug__val">
                    {{ S.suggestValue(p) ?? '判不了' }}
                    <span class="zf-dim">/ {{ p.max ?? '—' }}</span>
                  </b>
                  <span class="dsug__why">{{ p.reason || '（无理由）' }}</span>
                  <el-button
                    v-if="S.suggestValue(p) !== null"
                    size="small"
                    text
                    @click="adoptSuggest(p.no)"
                  >
                    填入
                  </el-button>
                </div>
              </div>
              <p v-else class="zf-dim dsug__empty">
                还没有建议。点上面的按钮取一次（单份一份调用，成本约 0.03 元）。
              </p>
            </div>
          </template>
        </AiScanDock>
        </div>
      </main>

      <!-- ═════════ 右栏：打分 ═════════ -->
      <aside class="panel panel--right">
        <div class="panel__head">
          <span>评分</span>
          <span class="score__headright">
            <!-- ★ 采纳留痕：这一份是「看了 AI 建议后填的」。持久标记，
                 不是保存前的临时提示——过一周回来看，只有它能回答
                 「这个分是我自己判的吗」。 -->
            <el-tag
              v-if="row?.ai_adopted"
              size="small"
              type="info"
              effect="plain"
            >
              采纳过 AI 建议
            </el-tag>
            <!-- ★ 判据用 `score_state` 而不是 `graded`：
                 转人工复核（NEEDS_REVIEW）不是终态，`graded` 为假，
                 于是这一行会「有分、有暂记、却没有任何状态说明」——
                 老师看不出它是机器判了不敢定稿，还是会以为没批过。
                 `score_state` 在 PENDING 空行上为空串，天然不会误显示。 -->
            <span v-if="row?.score_state" class="zf-dim">
              {{ G.scoreStateLabel(row.score_state) }}
            </span>
          </span>
        </div>

        <div class="score">
          <!-- ═════════ P1：AI 评分建议（只建议，不落分） ═════════
               ★ 放在两个分支**之前**：独立题与整题都能用。
               ★ 「双评仲裁」是显式开关而不是默认值：它要调两次模型，
                 成本翻倍，且只有主观题、只有机构配了至少 2 个模型才真正生效
                 （没配够时后端会退化并说明原因，界面照实提示）。 -->
          <!-- ★ 采纳留痕提示放在**最上面**，紧贴建议按钮：
               以前它在评语框和保存按钮之间，1440 屏下正好在折叠线以下，
               老师点完「采纳建议」根本看不到「本次将记为采纳」，
               留痕就变成了只有数据库知道的事（截图验收抓到的）。 -->
          <div v-if="aiAdopted" class="score__adopted">
            <el-tag size="small" type="success" effect="plain">
              本次将记为「采纳 AI 建议」
            </el-tag>
            <span class="zf-dim">
              逐点改写过的值会与建议一起留档（供后续校准），不影响分数本身
            </span>
          </div>

          <!-- ═════════ 独立题：整题一个分数 ═════════ -->
          <template v-if="!hasSubs">
            <div class="score__row">
              <label class="score__label">得分</label>
              <el-input-number
                ref="scoreNumberRef"
                v-model="scoreInput"
                :min="0"
                :max="maxScore"
                :step="0.5"
                :precision="1"
                controls-position="right"
                style="width: 150px"
              />
              <span class="zf-muted">/ {{ maxScore }} 分</span>
            </div>

            <div class="score__quick">
              <el-button
                v-for="v in [0, maxScore * 0.25, maxScore * 0.5,
                            maxScore * 0.75, maxScore]"
                :key="v"
                size="small"
                text
                @click="scoreInput = Math.round(v * 10) / 10"
              >
                {{ Math.round(v * 10) / 10 }}
              </el-button>
            </div>

            <!-- ★ 建议分**单独一行、不预填**：预填进输入框就等于
                 AI 自动落分，而老师扫一眼看到有分就直接 Enter 了。 -->
            <div v-if="wholeSuggest" class="sugline">
              <el-tag size="small" type="info" effect="plain">
                AI 建议 {{ suggestText(wholeSuggest) }}
              </el-tag>
              <span v-if="wholeSuggest.reason" class="zf-dim sugline__why"
                    :title="wholeSuggest.reason">
                {{ wholeSuggest.reason }}
              </span>
              <el-button
                v-if="S.suggestValue(wholeSuggest) !== null"
                size="small"
                text
                @click="adoptSuggest()"
              >
                用建议
              </el-button>
            </div>

          </template>

          <!-- ═════════ 整题（N 个小问）：逐问给分 ═════════
               ★ 没有「整题一个总分」的入口：只给总分就没有明细，
                 学情无法按小问聚合，而那正是整题化的目的。
               ★ 合计是**算出来的**，不是老师填的：让老师既填各问又填总分，
                 两者不一致时无论取哪个都是在悄悄改分。 -->
          <template v-else>
            <div class="subs">
              <div class="subs__head">
                <span class="subs__title">逐问给分（{{ subQuestions.length }} 问）</span>
                <span class="subs__sum">
                  合计 <b>{{ round1(subSum) }}</b> / {{ maxScore }} 分
                </span>
              </div>
              <div class="subs__tools">
                <el-button size="small" text @click="fillSubs('full')">
                  各问满分
                </el-button>
                <el-button size="small" text @click="fillSubs('zero')">
                  各问 0 分
                </el-button>
                <!-- ★ 采纳 ≠ 落分：只把数值填进输入框，仍需老师核对后保存。
                     「模型说判不了」的点不会填 0，宁可留空让老师必须看一眼。 -->
                <el-button
                  size="small"
                  text
                  type="primary"
                  :disabled="!adoptable"
                  @click="adoptSuggest()"
                >
                  采纳建议
                </el-button>
                <span class="zf-dim subs__tools-hint">
                  漏填会被当成 0 分，请逐问给分
                </span>
              </div>

              <div
                v-for="q in subQuestions"
                :key="q.no"
                class="subs__row"
                :class="{ 'is-missing': subMissing.includes(q.no) }"
              >
                <div class="subs__no">({{ q.no }})</div>
                <div class="subs__main">
                  <MathText tag="div" class="subs__stem" :source="q.stem_text" />
                  <div class="subs__meta">
                    <span class="subs__type">{{ q.type_label }}</span>
                    <MathText
                      v-if="q.answer_text"
                      tag="span"
                      class="subs__ans"
                      :source="`参考答案：${q.answer_text}`"
                    />
                  </div>
                  <!-- ★ 这一问的 AI 建议（P1）：与输入框里**老师填的分**
                       严格分开——建议是标签，得分是数字框，不混。
                       ★ 放在 `.subs__main` **外面**、跨整行：右栏本来只有
                       340px，减去题号与输入框后 `.subs__main` 只剩 100
                       px 出头，理由会被挤成每行十来个字的窄条（截图验收
                       时抓到的）。建议理由正是老师判断「要不要采纳」的
                       唯一依据，挤没了等于逼老师盲点「用」。 -->
                </div>
                <div class="subs__input">
                  <el-input-number
                    :ref="setSubRef(q.no)"
                    v-model="subInputs[q.no]"
                    :min="0"
                    :max="Number(q.score)"
                    :step="0.5"
                    :precision="1"
                    size="small"
                    controls-position="right"
                    style="width: 110px"
                  />
                  <span class="zf-muted">/ {{ q.score }}</span>
                </div>
                <div
                  v-if="suggestByNo[q.no]"
                  class="subs__sug subs__sug--full"
                >
                  <el-tag size="small" type="info" effect="plain">
                    建议 {{ suggestText(suggestByNo[q.no]) }}
                  </el-tag>
                  <span
                    v-if="suggestByNo[q.no].error_point"
                    class="subs__sug-gap"
                  >
                    缺口：{{ suggestByNo[q.no].error_point }}
                  </span>
                  <el-button
                    v-if="S.suggestValue(suggestByNo[q.no]) !== null"
                    size="small"
                    text
                    type="primary"
                    class="subs__sug-use"
                    @click="adoptSuggest(q.no)"
                  >
                    用
                  </el-button>
                  <span
                    v-if="suggestByNo[q.no].reason"
                    class="zf-dim subs__sug-why"
                    :title="suggestByNo[q.no].reason"
                  >
                    {{ suggestByNo[q.no].reason }}
                  </span>
                </div>
              </div>
            </div>
          </template>

          <!-- 常见错因快捷选择：选中后随给分一起确认，进正式错因统计。
               选项来自后端 ErrorTag 六类，不在前端硬编码。 -->
          <div v-if="errorTagOptions.length" class="score__row score__row--col">
            <span class="score__label">常见错因（可多选）</span>
            <div class="etags">
              <el-checkbox-group v-model="selectedTags" size="small">
                <el-checkbox-button
                  v-for="opt in (tagMoreOpen ? errorTagOptions : primaryTagOptions)"
                  :key="opt.value"
                  :value="opt.value"
                >
                  {{ opt.label }}
                </el-checkbox-button>
              </el-checkbox-group>
              <!-- ★ 只折叠、不隐藏：四类都能选，只是不常用的收起来。
                   真删掉会让这类错因永远统计不到（数据口径问题）。 -->
              <el-button
                v-if="extraTagOptions.length"
                size="small"
                text
                type="primary"
                class="etags__more"
                @click="tagMoreOpen = !tagMoreOpen"
              >
                {{ tagMoreOpen ? '收起' : `更多（${extraTagOptions.length}）` }}
              </el-button>
            </div>
          </div>

          <div class="score__row score__row--col">
            <label class="score__label">评语 / 扣分原因</label>
            <el-input
              v-model="commentInput"
              type="textarea"
              :rows="4"
              maxlength="500"
              show-word-limit
              placeholder="写清楚扣在哪一步。会随成绩一起出现在学情与错题本里"
            />
          </div>

          <div class="score__actions">
            <el-button
              type="primary"
              :loading="saving"
              @click="save(true)"
            >
              保存并下一位
              <span class="kbd-inline">Enter</span>
            </el-button>
            <el-button :disabled="saving" @click="save(false)">
              仅保存
            </el-button>
          </div>

          <div v-if="stemText" class="score__stem">
            <div class="score__stem-title">题干预览</div>
            <div class="score__stem-body">{{ stemText }}</div>
          </div>

          <!-- ═════════ 答案与解析（阅卷对照用）═════════
               ★ 放在题干预览正下方：老师看完题干紧接着看答案，
                 不用在「题干」和「答案」之间来回滚动。
               ★ 只读展示，不提供编辑入口——题库是答案的唯一来源，
                 在这里改会让「快照/题库」两处口径不一致。 -->
          <div
            v-if="stemText || answerText || explanationText"
            class="refbox"
          >
            <button
              type="button"
              class="refbox__head"
              :aria-expanded="refOpen"
              @click="refOpen = !refOpen"
            >
              <span class="refbox__title">答案与解析</span>
              <span class="refbox__toggle">{{ refOpen ? '收起' : '展开' }}</span>
            </button>

            <div v-show="refOpen" class="refbox__body">
              <div class="refbox__sec refbox__sec--answer">
                <div class="refbox__label">参考答案</div>
                <MathText
                  v-if="answerText"
                  tag="div"
                  class="refbox__text refbox__text--answer"
                  :source="answerText"
                />
                <div v-else class="refbox__empty refbox__empty--warn">
                  题库未录入参考答案，请按评分标准把握
                </div>
              </div>

              <div class="refbox__sec">
                <div class="refbox__label">解析</div>
                <MathText
                  v-if="explanationText"
                  tag="div"
                  class="refbox__text"
                  :source="explanationText"
                />
                <div v-else class="refbox__empty">暂无解析</div>
              </div>

              <!-- 更正答案：批改现场唯一能改「尺子」的入口。
                   台账口径统一到「只影响这份卷」，题库同步是显式勾选。 -->
              <div class="refbox__actions">
                <el-button
                  size="small"
                  text
                  type="primary"
                  :disabled="hasSubs"
                  @click="openAnswerEdit"
                >
                  参考答案有误？更正
                </el-button>
                <span class="zf-dim refbox__tip">
                  {{ hasSubs ? '一题多问：请到题库改各小问答案' : '只影响这份卷，不自动改已出的分' }}
                </span>
              </div>
            </div>
          </div>

        </div>

        <!-- 快捷键提示做面板 footer（不参与 .score 滚动）：
             旧版它在滚动区里用 margin-top:auto 吸底，展开答案时会压住解析。
             压成紧凑单行，省下约 5 行高度给答案与解析。 -->
        <div class="score__keys" role="note">
          <span><kbd>0-9</kbd> 录分</span>
          <span><kbd>Enter</kbd> 存并下一位</span>
          <span><kbd>← →</kbd> 切份</span>
          <span><kbd>A</kbd> 看整体</span>
          <span><kbd>Esc</kbd> 返回</span>
        </div>
      </aside>
    </div>

    <!-- ═════════ 更正标准答案（阅卷现场） ═════════ -->
    <!-- ★ 改的是这份卷的快照答案，判分立刻按新答案；已出的分不动。 -->
    <el-dialog
      v-model="answerOpen"
      title="更正标准答案"
      width="560px"
      :close-on-click-modal="false"
    >
      <div class="ansfix">
        <div class="ansfix__meta">
          第 {{ activeItem?.seq ?? '' }} 题 · {{ activeItem?.type_label || itemType }}
          <span class="zf-dim">（只改这份卷，已出的分不变）</span>
        </div>

        <template v-if="isFillItem">
          <div v-for="(_, i) in ansBlanks" :key="i" class="ansfix__row">
            <span class="ansfix__no">第 {{ i + 1 }} 空</span>
            <el-input
              v-model="ansBlanks[i]"
              size="small"
              placeholder="多个可接受写法用 / 分隔（如 定位/定位基准）"
            />
            <el-button
              size="small"
              text
              type="danger"
              :disabled="ansBlanks.length <= 1"
              @click="removeBlankRow(i)"
            >
              删
            </el-button>
          </div>
          <el-button size="small" @click="addBlankRow">加一个空</el-button>
          <div class="ansfix__hint">
            学生写其中任一个都算对；多空按空均分。
          </div>
        </template>

        <template v-else-if="isBoolItem">
          <el-select v-model="ansBoolText" size="small" placeholder="选择正确答案">
            <el-option label="正确" value="true" />
            <el-option label="错误" value="false" />
          </el-select>
        </template>

        <template v-else-if="isChoiceItem">
          <el-input
            v-model="ansChoiceText"
            size="small"
            :placeholder="isMultiItem ? '正确选项字母，如 AC' : '正确选项字母，如 A'"
          />
          <div class="ansfix__hint">
            {{ isMultiItem ? '多选：填全部正确项' : '单选：只填一个字母' }}
          </div>
        </template>

        <template v-else>
          <el-input
            v-model="ansText"
            type="textarea"
            :rows="4"
            placeholder="参考答案（纯文本；带公式的请写进解析）"
          />
        </template>

        <el-checkbox v-model="answerSync" class="ansfix__sync">
          同时写回题库（下届组卷复用）
        </el-checkbox>
        <el-input
          v-model="answerReason"
          size="small"
          placeholder="更正理由（记入审计，可留空）"
        />
      </div>
      <template #footer>
        <el-button @click="answerOpen = false">取消</el-button>
        <el-button type="primary" :loading="answerSaving" @click="submitAnswer">
          保存
        </el-button>
      </template>
    </el-dialog>

    <!-- ═════════ 全部批完 ═════════ -->
    <el-dialog
      :model-value="finishedAll && !rowsLoading"
      title="这道卷的主观题已全部批完"
      width="420"
      @close="loadItems"
    >
      <p class="zf-muted">
        整卷 {{ overall.graded }} / {{ overall.total }} 份已完成。
        接下来可以去看学情与题目分析。
      </p>
      <template #footer>
        <el-button @click="router.push({ name: 'GradingWorkbench', params: { id } })">
          去核对成绩
        </el-button>
        <el-button
          type="primary"
          @click="router.push({ name: 'AssignmentAnalytics', params: { id } })"
        >
          看学情
        </el-button>
      </template>
    </el-dialog>

    <!-- ═════════ P1 同题答案聚类（只读组织，不套分） ═════════
         ★ 抽屉里**没有**「给这一簇多少分」这类操作，后端也不提供。
           依据方案 5.2：相似答案 ≠ 相同得分。这里做的是两件事：
             · 让老师知道「45 份里其实只有 6 种写法」，批的时候心里有数
             · 用同簇内的分数分散度提示「这道题的评分标准可能有歧义」 -->
    <el-drawer
      v-model="clusterOpen"
      title="同题答案聚类"
      size="520px"
    >
      <div v-loading="clusterLoading" class="cluster">
        <el-alert
          v-if="clusterError"
          type="error"
          :title="clusterError"
          :closable="false"
          show-icon
        />
        <template v-else-if="clusterData">
          <div class="cluster__sum">
            共 <b>{{ clusterData.clusters.length }}</b> 组 ·
            作答 {{ clusterData.answered }} / {{ clusterData.total_students }} 人 ·
            满分 {{ clusterData.max_score }} 分
          </div>
          <p class="zf-dim cluster__note">{{ clusterData.note }}</p>

          <div
            v-for="c in clusterData.clusters"
            :key="c.index"
            class="cbox"
          >
            <div class="cbox__head">
              <span class="cbox__idx">第 {{ c.index }} 组</span>
              <el-tag size="small" :type="c.method === 'exact' ? 'info' : 'warning'">
                {{ A.clusterMethodLabel(c.method) }}
              </el-tag>
              <span class="zf-dim">{{ c.size }} 人</span>
              <span
                v-if="A.clusterSpread(c) !== null && A.clusterSpread(c)! > 0"
                class="cbox__spread"
              >
                同组分数 {{ c.score_min }}–{{ c.score_max }}（
                {{ c.graded_count }} 份已批）
              </span>
            </div>
            <div class="cbox__sample">{{ c.sample || '（未作答）' }}</div>
            <!-- ★ 分数分散是**信号**：分散大说明标准可能有歧义，
                 值得回头核对答案，而不是把这一组统一成分数。 -->
            <div
              v-if="A.clusterSpread(c) !== null && A.clusterSpread(c)! > 0"
              class="cbox__warn"
            >
              同一种写法给出了不同分数，可能是评分标准有歧义，建议核对
            </div>
            <div class="cbox__members">
              <button
                v-for="m in c.members"
                :key="m.student_id"
                type="button"
                class="cmember"
                @click="jumpToStudent(m.student_id)"
              >
                {{ m.student_name }}
                <span v-if="m.score !== null" class="cmember__score">
                  {{ m.score }}
                </span>
                <span v-else class="cmember__score cmember__score--none">未批</span>
              </button>
              <span v-if="c.truncated" class="zf-dim">
                还有 {{ c.truncated }} 人未列出
              </span>
            </div>
          </div>
        </template>
        <div v-else-if="!clusterLoading" class="zf-empty">
          这道题还没有可聚类的作答
        </div>
      </div>
    </el-drawer>

  </div>
</template>

<style scoped>
/* ★ 三栏用**固定左右 + 自适应中**：中栏是图，宽度必须能撑开；
   左右两栏是文字，宽度超出只是浪费（还会挤压答题图）。 */
.review {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-3);
  /* ★★ 高度必须从**布局令牌**算，不能写 `100vh - 常数`（2026-11-21 二次返工）。
     布局实际给出的是 `100vh - --zf-layout-topbar(56) - 2 × --zf-layout-page-padding(24)`，
     上一版写死 `100vh - 96px`，比可用高度**多 8px**：`.review` 自己没溢出
     （overflow:hidden 兜住了），但这 8px 把 `.zf-main` 顶高，整页
     `scrollHeight` 807→815，页面右侧因此多出一条几乎看不见的滚动条 ——
     滚轮在阅卷页上滚一下，三栏整体上下抖 8px，老师感知到的就是
     「评分栏在跟着页面滚」。
     ★ 也**不能**用 `height: 100%` 代替：`.zf-main` 是 flex 子项，其
       `height` 计算值仍是 `auto`，百分比会退化回 auto（实测右栏高度
       从 636 变成 1210，整页可滚 507px，比原来糟得多）。
     ★ 令牌与 `.zf-topbar` / `.zf-main` 共用同一来源，以后改顶栏或内边距
       不会再次失配。 */
  height: calc(100vh - var(--zf-layout-topbar) - var(--zf-layout-page-padding) * 2);
  max-height: calc(100vh - var(--zf-layout-topbar) - var(--zf-layout-page-padding) * 2);
  overflow: hidden;
  /* ★ 小屏（笔记本 1366×768）下 520 会超过可用高度，用 min() 让位 */
  min-height: min(520px, calc(100vh - 120px));
}
.review__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--zf-space-4);
  flex-wrap: wrap;
}
.review__title { min-width: 0; }
.review__sub { margin: 2px 0 0; font-size: var(--zf-text-sm); }
.review__overall {
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
  font-variant-numeric: tabular-nums;
}
.review__alert { margin: 0; }
.review__body {
  flex: 1;
  min-height: 0;
  display: grid;
  /* ★ 宽屏给右栏更多：逐问给分 + AI 理由 + 错因都在这一栏，
     窄了会一层层互相挤（P1 截图验收时从 340 调到 360）。 */
  grid-template-columns: 264px minmax(0, 1fr) 360px;
  /* ★ 行高必须显式 minmax(0, 1fr)（2026-11-21）：
     grid 子项默认 `min-height:auto`，会被内容撑开 —— 三栏都变高之后
     `.score` 的 `overflow-y:auto` 就永远触发不了，只能滚整页。 */
  grid-template-rows: minmax(0, 1fr);
  gap: var(--zf-space-3);
}
.panel {
  display: flex;
  flex-direction: column;
  min-height: 0;
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-lg);
  box-shadow: var(--zf-shadow-sm);
  overflow: hidden;
}
.panel__head {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-2);
  padding: var(--zf-space-3) var(--zf-space-4);
  border-bottom: 1px solid var(--zf-border-subtle);
  font-size: var(--zf-text-sm);
  font-weight: var(--zf-weight-medium);
}

/* ── 左栏 ── */
.item-list {
  list-style: none;
  margin: 0;
  padding: var(--zf-space-2);
  overflow-y: auto;
  flex: 1;
  min-height: 0;
}
.item {
  padding: var(--zf-space-2) var(--zf-space-3);
  border-radius: var(--zf-radius-md);
  cursor: pointer;
  border: 1px solid transparent;
  transition: background var(--zf-duration-fast) var(--zf-ease-base);
}
.item:hover { background: var(--zf-bg-hover); }
.item--active {
  background: var(--zf-brand-soft, var(--zf-bg-hover));
  border-color: var(--zf-brand);
}
.item--done .item__seq { color: var(--zf-text-tertiary); }
.item__top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-2);
}
.item__seq { font-weight: var(--zf-weight-medium); }
.item__meta {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  margin-top: 2px;
}
.item__stem {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
  margin-top: 4px;
  overflow: hidden;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}
.item__bar {
  margin-top: 6px;
  height: 4px;
  background: var(--zf-bg-hover);
  border-radius: var(--zf-radius-pill);
  overflow: hidden;
}
.item__bar-fill {
  display: block;
  height: 100%;
  background: var(--zf-brand);
}

/* ── 中栏：预览 + 停靠 AI 区 ── */
/* ★ 中栏内部纵排：预览优先占满，AI 区固定高度（可拖、可收起）。
   以前 AI 是弹窗，把预览压掉一半 —— 用户第一句就是「窗口遮住了预览」。 */
.midcol {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.midcol > .viewer { min-height: 220px; }
/* ★ 徽标只占一行、超长省略：它的理由可能几十个字（模型原话），
   放开了会把右侧「上一份/下一份/看整体/答案聚类」挤成竖排（截图 05 抓到）。
   ★ 刻意**不给**外层 span 加 nowrap/overflow：徽标放不下时要能自己
   折到第二行（截图 02 的正确形态），一加 nowrap 它就被裁成半截看不见。 */
.mid__aibadge {
  margin-left: 8px;
  font-weight: 400;
  max-width: 320px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  vertical-align: middle;
}
.panel--mid > .panel__head > .zf-row { flex: none; }

/* 左栏「待复核 N」：单独一颗按钮而不是 tag —— 它要能点 */
.item__tags { display: flex; align-items: center; gap: 4px; }
.item__review {
  border: 1px solid var(--zf-warning, #b88230);
  background: transparent;
  color: var(--zf-warning, #b88230);
  border-radius: 999px;
  padding: 0 6px;
  font-size: 11px;
  line-height: 16px;
  cursor: pointer;
  font-variant-numeric: tabular-nums;
}
.item__review:hover {
  background: color-mix(in srgb, var(--zf-warning, #b88230) 12%, transparent);
}

/* ── AI 区「评分建议」页签（紧凑版：详细逐点仍在右侧输入框旁）── */
.dsug { display: flex; flex-direction: column; gap: var(--zf-space-2); }
.dsug__bar {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  flex-wrap: wrap;
}
.dsug__hint { font-size: var(--zf-text-xs); }
.dsug__alert { margin: 0; }
.dsug__sum {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  font-size: var(--zf-text-xs);
  flex-wrap: wrap;
}
.dsug__list {
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  overflow: hidden;
}
.dsug__row {
  display: grid;
  grid-template-columns: 34px 84px 1fr auto;
  align-items: baseline;
  gap: var(--zf-space-2);
  padding: 4px var(--zf-space-2);
  border-bottom: 1px solid var(--zf-border-subtle);
  font-size: var(--zf-text-xs);
}
.dsug__row:last-child { border-bottom: none; }
.dsug__no { color: var(--zf-text-tertiary); }
.dsug__val {
  color: var(--zf-text-primary);
  font-variant-numeric: tabular-nums;
}
.dsug__why { color: var(--zf-text-secondary); line-height: 1.5; }
.dsug__empty { margin: 0; font-size: var(--zf-text-xs); }

/* ── 中栏 ── */
.viewer {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  padding: var(--zf-space-2) var(--zf-space-3) var(--zf-space-3);
}
.parts { flex: none; padding: 0 0 var(--zf-space-2); }
.page-view {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  overflow: auto;
}
.page-view__inner {
  position: relative;
  display: inline-block;
  max-width: 100%;
}
.page-view__inner img {
  display: block;
  max-width: 100%;
  height: auto;
  user-select: none;
}
/* ★ 高亮框用百分比定位：整页图会随容器缩放，用 px 会错位。 */
.page-view__rect {
  position: absolute;
  border: 2px solid var(--zf-danger, #d93025);
  background: rgba(217, 48, 37, 0.12);
  border-radius: 2px;
  pointer-events: none;
  box-shadow: 0 0 0 9999px rgba(0, 0, 0, 0.06);
}
/* ★★ 看整体：把整页图裁到大题答题区并放大铺满。 */
.section-view {
  position: relative;
  width: 100%;
  max-width: 100%;
  overflow: hidden;
  background: #fff;
  border: 1px solid var(--zf-border, #dcdfe6);
  border-radius: 3px;
}
.section-view img {
  position: absolute;
  display: block;
  max-width: none;   /* 覆盖整页图的 max-width:100%，允许放大 */
  height: auto;
  user-select: none;
}
.section-view__current {
  position: absolute;
  border: 2px solid var(--zf-danger, #d93025);
  background: rgba(217, 48, 37, 0.10);
  border-radius: 2px;
  pointer-events: none;
}
.page-view__hint {
  font-size: var(--zf-text-xs);
  margin: var(--zf-space-2) 0 0;
  text-align: center;
}

/* ── 右栏 ── */
.score {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  /* ★ 滚到底不把页面带走（2026-11-21）：右栏内容多时，
     鼠标停在上面继续滚会让整个阅卷页跟着动，看起来像「栏内滚不动」。 */
  overscroll-behavior: contain;
  padding: var(--zf-space-4);
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-3);
}
/* ★★ 右栏的每一块都**不许被压缩**（2026-11-21 三次返工的真凶）。
   `.score` 是 flex 列容器，默认 `flex-shrink: 1`；而 `.refbox`（答案与解析）
   带 `overflow: hidden`，按 flex 规范它的自动最小尺寸会退化为 0 ——
   于是右栏内容一旦超出容器高度，浏览器不是让 `.score` 滚动，
   而是先把「答案与解析」**压成 2px**（实测 1440×620：h=2，只剩两条边框），
   老师看到的就是「右栏内容超出容器，怎么滚也看不到答案」。
   滚动应该由 `.score` 自己承担，子项一律按内容高度排布。 */
.score > * { flex: none; }
.score__row {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
}
.score__row--col {
  flex-direction: column;
  align-items: stretch;
  gap: var(--zf-space-1);
}
.score__label {
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
  min-width: 44px;
}
.score__quick {
  display: flex;
  gap: var(--zf-space-1);
  flex-wrap: wrap;
}

/* P0-1 填空判等入口：按钮 + 一句必要说明（「可覆盖」是安全承诺，非装饰） */
.score__equiv {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  margin-top: var(--zf-space-2);
  flex-wrap: wrap;
  font-size: var(--zf-font-sm);
}
.transcribe__meta {
  display: flex;
  gap: var(--zf-space-4);
  font-size: var(--zf-font-sm);
  color: var(--zf-text-muted);
  margin-bottom: var(--zf-space-3);
}
.transcribe__label {
  font-weight: 600;
  margin-bottom: var(--zf-space-2);
}
.transcribe__text {
  padding: var(--zf-space-3);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius, 6px);
  background: var(--zf-bg-subtle);
  font-size: 18px;
  min-height: 48px;
  word-break: break-all;
}

/* ── 整题：逐问给分 ──
   ★ 行内三列（序号 / 题干+答案 / 分数输入），题干列必须 `min-width: 0`
     才能让长题干折行而不是把输入框顶出面板。 */
.subs {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
}
.subs__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--zf-space-2);
}
.subs__title {
  font-size: var(--zf-text-sm);
  font-weight: 600;
  color: var(--zf-text-secondary);
}
.subs__sum {
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
}
.subs__sum b {
  font-size: var(--zf-text-lg);
  color: var(--zf-primary);
}
.subs__tools {
  display: flex;
  align-items: center;
  gap: var(--zf-space-1);
  flex-wrap: wrap;
}
.subs__tools-hint {
  font-size: var(--zf-text-xs);
}
.subs__row {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  align-items: start;
  gap: var(--zf-space-2);
  padding: var(--zf-space-2);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-subtle, transparent);
}
/* 没给分的问标黄：一致地提醒「这里还空着」，而不是靠老师自己数 */
.subs__row.is-missing {
  border-color: var(--zf-warning, #e6a23c);
}
.subs__no {
  font-size: var(--zf-text-sm);
  font-weight: 600;
  color: var(--zf-text-secondary);
  line-height: 28px;
}
.subs__main {
  min-width: 0;
}
.subs__stem {
  font-size: var(--zf-text-sm);
  line-height: 1.5;
  word-break: break-word;
}
.subs__meta {
  margin-top: 2px;
  display: flex;
  gap: var(--zf-space-2);
  flex-wrap: wrap;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}
.subs__type {
  flex: none;
  padding: 0 4px;
  border-radius: var(--zf-radius-sm);
  background: var(--zf-fill-2, rgba(0, 0, 0, 0.04));
}
.subs__ans {
  min-width: 0;
  word-break: break-word;
}
.subs__input {
  display: flex;
  align-items: center;
  gap: 4px;
  flex: none;
}
.score__actions {
  display: flex;
  gap: var(--zf-space-2);
  flex-wrap: wrap;
}
.kbd-inline {
  margin-left: 6px;
  font-size: var(--zf-text-xs);
  opacity: 0.75;
}
.score__stem {
  border: 1px dashed var(--zf-border);
  border-radius: var(--zf-radius-md);
  padding: var(--zf-space-2) var(--zf-space-3);
  background: var(--zf-bg-subtle);
}
.score__stem-title {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  margin-bottom: 2px;
}
.score__stem-body {
  font-size: var(--zf-text-xs);
  white-space: pre-wrap;
  max-height: 160px;
  overflow-y: auto;
  color: var(--zf-text-primary);
}

/* ── 答案与解析 ──
   ★ 与题干预览刻意用不同视觉：题干是「虚线」框（辅助信息），
     答案是「左侧色条 + 实线」的对照区（判分依据），
     老师扫一眼就能分清哪个是题目、哪个是标准。 */
.refbox {
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-surface);
  overflow: hidden;
}
.refbox__head {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-2);
  padding: var(--zf-space-2) var(--zf-space-3);
  background: var(--zf-bg-subtle);
  border: 0;
  cursor: pointer;
  font: inherit;
  text-align: left;
}
.refbox__head:hover { background: var(--zf-bg-hover); }
.refbox__title {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}
.refbox__toggle {
  font-size: var(--zf-text-xs);
  color: var(--zf-brand);
}
.refbox__body {
  padding: var(--zf-space-2) var(--zf-space-3) var(--zf-space-3);
  display: grid;
  gap: var(--zf-space-3);
}
.refbox__sec {
  border-left: 2px solid var(--zf-border-strong);
  padding-left: var(--zf-space-2);
}
.refbox__sec--answer { border-left-color: var(--zf-brand); }
.refbox__label {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
  margin-bottom: 2px;
}
.refbox__text {
  font-size: var(--zf-text-xs);
  line-height: 1.7;
  white-space: pre-wrap;
  max-height: 180px;
  overflow-y: auto;
  color: var(--zf-text-primary);
}
.refbox__text--answer {
  font-size: var(--zf-text-sm);
  font-weight: 500;
  max-height: 140px;
}
/* 更正答案入口：贴着「解析」下方，一行按钮 + 一句口径提示 */
.refbox__actions {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  flex-wrap: wrap;
  padding-top: 2px;
  border-top: 1px dashed var(--zf-border);
}
.refbox__tip {
  font-size: var(--zf-text-xs);
}

/* 更正答案弹窗 */
.ansfix {
  display: grid;
  gap: var(--zf-space-2);
}
.ansfix__meta {
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
}
.ansfix__row {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
}
.ansfix__no {
  width: 56px;
  flex: none;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}
.ansfix__hint {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
  line-height: 1.6;
}
.ansfix__sync {
  margin-top: var(--zf-space-2);
}
.refbox__empty {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}
/* ★ 缺答案是「需要老师自己拿标准」的警示，不能和「暂无解析」同色 */
.refbox__empty--warn { color: var(--zf-warning); }
/* 常见错因快捷 chips：横向换行，紧凑 */
.etags :deep(.el-checkbox-button__inner) {
  font-size: var(--zf-text-xs);
  padding: 5px 8px;
}
.etags { display: flex; flex-wrap: wrap; gap: 4px; }

/* 面板 footer：flex 列里 flex:none 固定在底部，不参与 .score 滚动，
   不再用 margin-top:auto 抢占解析空间。紧凑单行 + 横向滚动防溢出。 */
.score__keys {
  flex: none;
  padding: var(--zf-space-2) var(--zf-space-3);
  border-top: 1px solid var(--zf-border-subtle);
  background: var(--zf-bg-subtle);
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  display: flex;
  flex-wrap: wrap;
  gap: 4px 12px;
}
kbd {
  font-family: var(--zf-font-mono);
  border: 1px solid var(--zf-border);
  border-bottom-width: 2px;
  border-radius: 4px;
  padding: 0 4px;
  background: var(--zf-bg-subtle);
  font-size: 11px;
}

/* 窄屏：三栏塌成上下 */
@media (max-width: 1200px) {
  /* ★★ 必须把 `max-height` / `overflow` 一起放掉（2026-11-21 截图验收抓到）：
     只覆盖 `height: auto` 时，基础规则上的 `max-height: calc(100vh-96px)`
     与 `overflow: hidden` 仍在，三栏竖排后被压进一个屏高里，
     **右栏被挤成 32px 高的一条**（实测 1024 视口：scrollHeight 415，
     clientHeight 32）——比「不能滚」更糟：内容根本露不出来。
     窄屏本来就该整页滚动，栏内滚动交给 `.score` 自己。 */
  .review { height: auto; max-height: none; overflow: visible; }
  .review__body {
    grid-template-columns: 1fr;
    /* 单列竖排时三行各按内容取高 */
    grid-template-rows: none;
  }
  .panel--left .item-list { max-height: 240px; }
  .panel--mid { min-height: 420px; }
  /* 评分栏要有可见高度再谈「栏内滚动」，否则滚到底也看不见东西 */
  .panel--right { min-height: 420px; }
}

/* 宽屏：右栏再放宽一点。
   右栏要同时装「逐问输入框 + AI 建议理由 + 常见错因 + 评语」，
   1440 下 360px 刚好够，1920 下没必要让老师读一行二十个字的理由。 */
@media (min-width: 1680px) {
  .review__body { grid-template-columns: 280px minmax(0, 1fr) 420px; }
}

/* ══════════════ P1：AI 建议分 ══════════════
   ★ 视觉上必须与「得分」区分开：建议用标签（灰底细边），
     得分用数字输入框。两者同色同样式时老师会看错，
     而看错的后果是把「AI 猜的」当「已经给过的」直接跳过。 */


/* 独立题的建议行 */
.sugline {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: var(--zf-space-2);
}
.sugline__why {
  font-size: var(--zf-text-xs);
  line-height: 1.5;
  /* ★ 同 `.subs__sug-why`：独占一行吃满宽度。理由常有三五十字，
     挤在标签旁边只会剩十来个字；给三行足够读完大意，全文在 title 里。 */
  flex: 1 1 100%;
  min-width: 0;
  display: -webkit-box;
  -webkit-line-clamp: 3;
  line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

/* 逐问区：每一问的建议行（跨整行，与题号/输入框脱钩） */
.subs__sug {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 4px;
  padding: 4px 6px;
  border-radius: var(--zf-radius-sm);
  background: var(--zf-bg-subtle);
}
/* ★ 从 `.subs__main` 里挪出来跨整行：见模板里的注释。
   不跨行的话右栏 340px 扣掉题号与输入框只剩 100px 出头，
   理由会被压成每行十来个字。 */
.subs__sug--full {
  grid-column: 1 / -1;
  margin-top: 0;
}
.subs__sug-use { margin-left: auto; }
.subs__sug-why {
  font-size: var(--zf-text-xs);
  line-height: 1.5;
  /* ★ 独占一行、占满整行宽度：理由常有三五十字，挤在标签旁边
     只会剩十来个字；给三行足够读完大意，全文仍在 title 里。 */
  flex: 1 1 100%;
  min-width: 0;
  display: -webkit-box;
  -webkit-line-clamp: 3;
  line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

/* 纯线上作答：中栏没有图，改放学生原文 */
.online-answer {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
  height: 100%;
  padding: var(--zf-space-3);
  overflow: hidden;
}
.online-answer__head {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  font-size: var(--zf-text-xs);
  flex-wrap: wrap;
}
.online-answer__body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: var(--zf-space-3);
  border-radius: var(--zf-radius-md);
  border: 1px solid var(--zf-border-subtle);
  background: var(--zf-bg-subtle);
  font-size: var(--zf-text-md);
  line-height: 1.9;
  white-space: pre-wrap;
  color: var(--zf-text-primary);
}
/* 「缺口」用警示色：它说的是「这一步丢了分」 */
.subs__sug-gap {
  font-size: var(--zf-text-xs);
  color: var(--zf-warning);
}

/* 采纳留痕提示：告诉老师这次分数会被记成「看了建议后填的」 */
.score__adopted {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 6px;
  font-size: var(--zf-text-xs);
  /* 右栏是限高 flex 列，默认会被压扁 */
  flex: none;
}

/* ══════════════ P1：答案聚类抽屉 ══════════════ */
.cluster { min-height: 120px; }
.cluster__sum {
  font-size: var(--zf-text-sm);
  margin-bottom: var(--zf-space-2);
}
.cluster__note {
  font-size: var(--zf-text-xs);
  line-height: 1.6;
  margin: 0 0 var(--zf-space-3);
}
.cbox {
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  padding: var(--zf-space-2) var(--zf-space-3);
  margin-bottom: var(--zf-space-2);
}
.cbox__head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: var(--zf-text-xs);
  margin-bottom: 6px;
}
.cbox__idx { font-weight: var(--zf-weight-medium); }
/* 同组分数分散：警示色 —— 这是「标准可能有歧义」的信号 */
.cbox__spread { color: var(--zf-warning); }
.cbox__sample {
  font-size: var(--zf-text-sm);
  line-height: 1.6;
  white-space: pre-wrap;
  max-height: 96px;
  overflow-y: auto;
  padding: 6px 8px;
  border-radius: var(--zf-radius-sm);
  background: var(--zf-bg-subtle);
}
.cbox__warn {
  font-size: var(--zf-text-xs);
  color: var(--zf-warning);
  margin-top: 4px;
}
.cbox__members {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 6px;
}
.cmember {
  font: inherit;
  font-size: var(--zf-text-xs);
  border: 1px solid var(--zf-border);
  background: var(--zf-bg-surface);
  border-radius: 999px;
  padding: 1px 8px;
  cursor: pointer;
  color: var(--zf-text-primary);
}
.cmember:hover { border-color: var(--zf-primary); color: var(--zf-primary); }
.cmember__score {
  margin-left: 4px;
  font-variant-numeric: tabular-nums;
  color: var(--zf-text-secondary);
}
.cmember__score--none { color: var(--zf-text-tertiary); }
</style>
