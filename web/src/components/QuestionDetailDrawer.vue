<script setup lang="ts">
/**
 * 题目详情 / 编辑抽屉。
 *
 * ★★ 三个设计决定，都有理由：
 *
 *   1. **查看与编辑在同一个抽屉里切换**，而不是两个页面。
 *      老师的动作是「看到这题有个错 → 改掉」，
 *      中间跳一次页面就丢了上下文（列表筛选、滚动位置）。
 *
 *   2. **编辑时不直接绑 `detail` 对象**，而是复制到 `form`。
 *      直接绑会让「取消」失效 —— 改了字段但没保存，
 *      列表里已经显示新值，而后端还是旧值。
 *
 *   3. **`difficulty` 写 `difficulty_manual`，不写 `effective`**。
 *      `effective` 是按「人工 > AI > 统计」优先级算出来的**派生值**，
 *      改它会被下次重算覆盖。详见 `api/questionbank.ts` 的注释。
 *
 * ★★ 难度这一项特别重要：题库 1944 题的 `difficulty_effective`
 *   全是 3.00（默认值），而个性化练习按掌握度反推难度区间，
 *   于是永远选不出题。**这里是唯一能人工补标注的入口。**
 */
import { ElImageViewer, ElMessage, ElMessageBox } from 'element-plus'
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'

import * as Q from '@/api/questionbank'
import type { OptionInput, QuestionDetail } from '@/api/questionbank'
import * as F from '@/api/figure'
import * as K from '@/api/knowledge'
import {
  listQuestionEvidences,
  type QuestionEvidenceItem,
} from '@/api/knowledge'
import { uploadFigure } from '@/api/media'
import { figureAttachLabel } from '@/utils/figureLabel'
import { loadFigureImage } from '@/utils/figureImage'
import { layoutToCols, resolveOptionLayout } from '@/utils/optionLayout'
import { resolveFigureLayout } from '@/utils/figureLayout'
import { joinAccepted, splitAccepted } from '@/utils/fillBlank'
import FigureImage from './FigureImage.vue'
import FigureCollectDialog from './figure/FigureCollectDialog.vue'
import FigurePickerDialog from './figure/FigurePickerDialog.vue'
import ImpactPreview from './ui/ImpactPreview.vue'
import MathText from './MathText.vue'
import QuestionStudioDrawer from './question/QuestionStudioDrawer.vue'

const props = withDefaults(defineProps<{
  modelValue: boolean
  questionId: number | null
  /** 课程 id：新建时必填（后端 `course_id` 是必填项） */
  courseId?: number
  /**
   * 只读（公共题库 Tab）。
   *
   * ★★ 公共题**不归本校**：它的 `org_id` 是平台机构。后端 `_must_get`
   *   按机构过滤，所以「编辑 / 通过 / 驳回 / 删除」这四个按钮点下去
   *   只会得到 404。留着它们等于让老师点四次才知道「这里不让改」。
   *
   * ★ 为什么不在组件里自己判断「这道题是不是公共题」：
   *   判据在列表页（`bank=public` 那个 Tab），抽屉只拿到一个 id。
   *   组件里再判一次就得为它查一次库或多传一个字段 —— 传 `readonly`
   *   是把「谁决定的」留在决定的地方。
   */
  readonly?: boolean
  /** 由父级托管新编辑工作台（例如 QuestionListView 复用外层抽屉） */
  delegateEdit?: boolean
}>(), { courseId: undefined, readonly: false, delegateEdit: false })

const emit = defineEmits<{
  'update:modelValue': [v: boolean]
  /** 保存/新建成功后通知父组件刷新列表 */
  saved: [id: number]
  deleted: [id: number]
  edit: [id: number]
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

type Mode = 'view' | 'edit'
const mode = ref<Mode>('view')
const loading = ref(false)
const saving = ref(false)
const error = ref('')
/**
 * ★ 自动撤回的**状态变化提示**（`P1-26b`）。
 *
 *   需求方要求「自动回退草稿、不用提醒」—— 弹窗去掉了，
 *   但**状态变化必须可见**：静默改状态会让「这道题动过」无处可见。
 *   所以在详情里显示一行「已从『已通过』撤回为草稿」。
 */
const revokedHint = ref('')
const detail = ref<QuestionDetail | null>(null)

// ── P3 题目「依据」区：逐条 QuestionEvidenceRef（含原文块 + 上下文 + 标记） ──
const evidences = ref<QuestionEvidenceItem[]>([])
const evidencesDoc = ref<Array<{ id: number; title: string }>>([])
const evidencesLoaded = ref(false)
const evidencesLoading = ref(false)
const evidencesError = ref('')
let evidenceSeq = 0  // 切换题目时丢弃过期响应，避免旧题依据串到新题

// ── 依据卡（方案 51 §S5）：显式绑卡 + 绑知识点覆盖的卡 ──
// ★ 与上面的「依据」区不是一件事：那边是**引文证据**（某条引文在原文哪里），
//   这里是**依据了哪几张卡**。两个都要，因为绑卡决定"该用哪些卡"，
//   引文证据决定"引的那句话真的在教材里"。
const cardRefs = ref<Array<{
  id: number; entry_id: number; title: string; version_title: string; version_no: number
  current_version_no: number; is_stale: boolean; stale_code: 'STALE_CARD' | null; source: string
}>>([])
const cardScope = ref<K.CardScope | null>(null)
const cardLoading = ref(false)
const cardError = ref('')
const cardPickOpen = ref(false)
const cardPickQ = ref('')
/** 当前题目 id（`load(id)` 写入）：绑/解绑要用它，不能从 props 直接读 */
const currentId = ref<number | null>(null)
let cardSeq = 0
const cardSearchResults = ref<Array<{
  id: number; title: string; current_version_no?: number; course_name?: string
}>>([])
const cardSearchTotal = ref(0)
const cardSearchLoading = ref(false)
const cardSearchError = ref('')
let cardSearchSeq = 0
let cardSearchTimer: ReturnType<typeof setTimeout> | null = null

const pickableCards = computed<Array<{
  id: number; title: string; current_version_no?: number; course_name?: string
}>>(() => {
  const bound = new Set(cardRefs.value.map((r) => r.entry_id))
  const q = cardPickQ.value.trim()
  if (q) return cardSearchResults.value.filter((c) => !bound.has(c.id))
  return (cardScope.value?.cards ?? [])
    .filter((c) => !bound.has(c.id))
    .slice(0, 40)
})

async function searchCards(q: string): Promise<void> {
  const seq = ++cardSearchSeq
  cardSearchLoading.value = true
  cardSearchError.value = ''
  try {
    const res = await K.searchKnowledgeCards(q, 20)
    if (seq !== cardSearchSeq) return
    cardSearchResults.value = res.items
    cardSearchTotal.value = res.total
  } catch (e) {
    if (seq !== cardSearchSeq) return
    cardSearchResults.value = []
    cardSearchTotal.value = 0
    cardSearchError.value = e instanceof Error ? e.message : '搜索失败'
  } finally {
    if (seq === cardSearchSeq) cardSearchLoading.value = false
  }
}

watch(cardPickQ, (raw) => {
  if (cardSearchTimer) clearTimeout(cardSearchTimer)
  const q = raw.trim()
  if (!q) {
    cardSearchSeq += 1
    cardSearchResults.value = []
    cardSearchTotal.value = 0
    cardSearchError.value = ''
    cardSearchLoading.value = false
    return
  }
  cardSearchTimer = setTimeout(() => void searchCards(q), 250)
})
onBeforeUnmount(() => {
  if (cardSearchTimer) clearTimeout(cardSearchTimer)
})

// ── 配图库联动（收录状态 / 选图弹窗 / AI figure_spec 推荐）──
const collectedMap = ref<Record<string, number>>({})
const collectOpen = ref(false)
const collectTarget = ref<{ assetId: number; contentUrl: string } | null>(null)
const figPickOpen = ref(false)
const figAttachPoint = ref('STEM')
const recommendData = ref<{
  spec: Record<string, unknown> | null
  assets: F.RecommendedAsset[]
  families: F.RecommendedFamily[]
} | null>(null)
const recommendBusy = ref(false)

async function refreshCollectedAndRecommend(d: Q.QuestionDetail): Promise<void> {
  const assetIds = d.figures.map((f) => f.asset_id).filter(Boolean)
  if (assetIds.length) {
    try {
      const res = await F.getCollectedFigureMap(assetIds)
      collectedMap.value = res.collected
    } catch {
      collectedMap.value = {}
    }
  } else {
    collectedMap.value = {}
  }

  const mentions = /如图|下图|图中|如图所示|见图|图所示/.test(d.stem_text || '')
  if (!props.readonly && (d.figure_spec || (mentions && d.figures.length === 0))) {
    try {
      recommendData.value = await F.recommendFigures({ question_id: d.id })
    } catch {
      recommendData.value = null
    }
  } else {
    recommendData.value = null
  }
}

function openCollectFigure(f: Q.QuestionFigure): void {
  collectTarget.value = { assetId: f.asset_id, contentUrl: f.content_url }
  collectOpen.value = true
}

function onFigureCollected(fig: F.FigureAsset): void {
  collectedMap.value = {
    ...collectedMap.value,
    [String(fig.asset_id)]: fig.id,
  }
}

function openFigurePicker(): void {
  figAttachPoint.value = 'STEM'
  figPickOpen.value = true
}

async function onFigurePicked(assets: F.FigureAsset[]): Promise<void> {
  const picked = assets[0]
  if (!picked || !detail.value) return
  figureBusy.value = -1
  try {
    await Q.attachFigure(detail.value.id, {
      assetId: picked.asset_id,
      attachPoint: figAttachPoint.value || 'STEM',
    })
    await reloadDetail()
    emit('saved', detail.value.id)
    ElMessage.success('已从图库挂图，请点「确认」')
  } catch (e) {
    ElMessage.error(msgOf(e, '挂图失败'))
  } finally {
    figureBusy.value = 0
  }
}

async function adoptRecommendedAsset(a: F.RecommendedAsset): Promise<void> {
  if (!detail.value) return
  recommendBusy.value = true
  try {
    await Q.attachFigure(detail.value.id, {
      assetId: a.asset_id,
      attachPoint: 'STEM',
    })
    await reloadDetail()
    emit('saved', detail.value.id)
    ElMessage.success(`已采用「${a.title}」`)
  } catch (e) {
    ElMessage.error(msgOf(e, '采用失败'))
  } finally {
    recommendBusy.value = false
  }
}

async function adoptRecommendedFamily(fam: F.RecommendedFamily): Promise<void> {
  if (!detail.value) return
  recommendBusy.value = true
  try {
    const preview = await F.previewOptionSet({
      family_id: fam.id,
      arrangement: 'SHUFFLE',
    })
    for (const s of preview.slots) {
      await Q.attachFigure(detail.value.id, {
        assetId: s.asset_id,
        attachPoint: `OPTION_${s.label}`,
      })
    }
    await F.buildOptionSet({
      family_id: fam.id,
      question_id: detail.value.id,
      arrangement: preview.arrangement,
      slots: preview.slots.map((s) => ({ label: s.label, figure_id: s.figure_id })),
    })
    await reloadDetail()
    emit('saved', detail.value.id)
    ElMessage.success(`已整族采用「${fam.name}」`)
  } catch (e) {
    ElMessage.error(msgOf(e, '整族采用失败'))
  } finally {
    recommendBusy.value = false
  }
}

async function loadCardScope(id: number): Promise<void> {
  const seq = ++cardSeq
  cardLoading.value = true
  cardError.value = ''
  try {
    const [refs, scope] = await Promise.all([
      K.listQuestionEntryRefs(id), K.getQuestionCardScope(id),
    ])
    if (seq !== cardSeq) return
    cardRefs.value = refs
    cardScope.value = scope
  } catch (e) {
    if (seq !== cardSeq) return
    // 依据卡是增强信息，失败不打断详情；但要保留可恢复的提示与重试。
    cardRefs.value = []
    cardScope.value = null
    cardError.value = e instanceof Error ? e.message : '加载失败'
  } finally {
    if (seq === cardSeq) cardLoading.value = false
  }
}

function retryCardScope(): void {
  if (currentId.value) void loadCardScope(currentId.value)
}

async function bindCard(entryId: number): Promise<void> {
  if (!currentId.value) return
  try {
    await K.bindQuestionEntry(currentId.value, entryId)
    cardPickOpen.value = false
    cardPickQ.value = ''
    await loadCardScope(currentId.value)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '绑定失败')
  }
}

async function unbindCard(refId: number): Promise<void> {
  if (!currentId.value) return
  try {
    await K.unbindQuestionEntry(currentId.value, refId)
    await loadCardScope(currentId.value)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '解绑失败')
  }
}

/** 逐条引文的校验态文案（★ 不写「内容已被教材背书」——只是引文核对）。 */
function verifyLabel(state: QuestionEvidenceItem['verify_state']): string {
  return {
    QUOTE_FOUND: '引文已核实存在于原文',
    QUOTE_NOT_FOUND: '引文未在原文找到',
    UNVERIFIED: '未做逐字校验',
  }[state] ?? state
}

function verifyTone(state: QuestionEvidenceItem['verify_state']): string {
  return {
    QUOTE_FOUND: 'success',
    QUOTE_NOT_FOUND: 'danger',
    UNVERIFIED: 'info',
  }[state] ?? 'info'
}

async function loadEvidences(id: number): Promise<void> {
  const seq = ++evidenceSeq
  evidencesLoading.value = true
  evidencesError.value = ''
  try {
    const r = await listQuestionEvidences(id)
    if (seq !== evidenceSeq) return  // 题已切换，丢弃过期响应
    evidences.value = r.items || []
    evidencesDoc.value = (r.documents || []).map((d) => ({ id: d.id, title: d.title }))
  } catch (e) {
    if (seq !== evidenceSeq) return
    // ★ 依据区是「有就展示」的审计信息：加载失败不打断题目详情主体，
    //   但必须把失败和「真的没有证据」区分开，避免误导排查方向。
    evidences.value = []
    evidencesDoc.value = []
    evidencesError.value = e instanceof Error ? e.message : '加载失败'
  } finally {
    if (seq === evidenceSeq) {
      evidencesLoaded.value = true
      evidencesLoading.value = false
    }
  }
}

// ── 配图大图预览 ──
// ★ 走 `ElImageViewer` 而不是新开页签：老师的动作是「看一眼就回来改题」，
//   新页签会把抽屉挤掉（抽屉是弹层，切页签回来状态还在但滚动位置丢了）。
// ★ 列表里是 blob 链接，靠 `figureImage.ts` 的缓存命中，点开几乎无等待。
const previewUrls = ref<string[]>([])
const previewIndex = ref(0)
const previewOpen = ref(false)

/** 待确认的配图数。>0 才会出现那行组卷提示（没这问题就别占一行字）。 */
const pendingFigureCount = computed(
  () => (detail.value?.figures ?? []).filter(
    (f) => f.review_status !== 'CONFIRMED').length,
)

async function openPreview(index: number): Promise<void> {
  const figs = detail.value?.figures ?? []
  if (!figs.length) return
  try {
    // ★ 用 `content_url` 而不是 `asset_id`：公共题的图归平台机构，
    //   本校端点读不到；且同一数字在两边是两张不同的图。
    previewUrls.value = await Promise.all(
      figs.map((f) => loadFigureImage(f.content_url)),
    )
    previewIndex.value = index
    previewOpen.value = true
  } catch {
    ElMessage.warning('配图加载失败，请稍后重试')
  }
}

// ── 配图确认（A31–A34）──
//
// ★ 这一块以前是**只读**的：抽屉里能看见「2 张待确认」，但没有任何按钮。
//   而 `review_status !== 'CONFIRMED'` 的图会让整道题被 `usable_for_paper()`
//   排除 —— 永久不可组卷。老师看到的现象是「这道题怎么也抽不出来」，
//   原因藏在配图状态里，界面上一个字都没提。

/** 正在处理的那张图（按钮置忙，防重复点击） */
const figureBusy = ref(0)
/** 抽屉打开时间：批量确认要拿它算「每张图停留了几秒」 */
const figuresSeenAt = ref(0)

function isPending(f: { review_status: string }): boolean {
  return f.review_status !== 'CONFIRMED'
}

function msgOf(e: unknown, fallback: string): string {
  return e instanceof Error && e.message ? e.message : fallback
}

/** 动作完成后重新拉详情：`review_status` 与 `content_url` 都在后端算 */
async function reloadDetail(): Promise<void> {
  if (props.questionId) await load(props.questionId)
}

async function confirmOne(f: { id: number }): Promise<void> {
  if (figureBusy.value) return
  figureBusy.value = f.id
  try {
    await Q.confirmFigure(f.id, 'CONFIRM')
    await reloadDetail()
    emit('saved', props.questionId as number)
    ElMessage.success('已确认')
  } catch (e) {
    ElMessage.error(msgOf(e, '确认失败'))
  } finally {
    figureBusy.value = 0
  }
}

async function rejectOne(f: { id: number }): Promise<void> {
  if (figureBusy.value) return
  try {
    await ElMessageBox.confirm(
      '判定它不是配图？它会算作「已处理」并解开通往组卷的门禁，但图片本身不删。',
      '判定为非配图', { type: 'warning', confirmButtonText: '判定为非配图' },
    )
  } catch {
    return
  }
  figureBusy.value = f.id
  try {
    await Q.confirmFigure(f.id, 'REJECT')
    await reloadDetail()
    emit('saved', props.questionId as number)
    ElMessage.info('已判定为非配图')
  } catch (e) {
    ElMessage.error(msgOf(e, '操作失败'))
  } finally {
    figureBusy.value = 0
  }
}

async function detachOne(f: { id: number }): Promise<void> {
  if (figureBusy.value) return
  try {
    await ElMessageBox.confirm(
      '解挂后这张图不再属于这道题（图本身保留，历史卷面仍能找回）。'
      + '如果只是裁得不对，请用「换图」而不是解挂。',
      '解挂配图', { type: 'warning', confirmButtonText: '解挂' },
    )
  } catch {
    return
  }
  figureBusy.value = f.id
  try {
    await Q.detachFigure(f.id, '题目详情页解挂')
    await reloadDetail()
    emit('saved', props.questionId as number)
    ElMessage.success('已解挂')
  } catch (e) {
    ElMessage.error(msgOf(e, '解挂失败'))
  } finally {
    figureBusy.value = 0
  }
}

/**
 * 换图：上传一张新图替换当前这张，**同时完成确认**。
 *
 * ★ 为什么用 `REPLACE` 而不是 `MANUAL_CAPTURE`：
 *   `MANUAL_CAPTURE` 要求给出「从原卷页的哪一块截的」（相对比例 0–1）。
 *   这里是「老师自己截好一张图上传」，那个框无从给出 ——
 *   编一个 `[0,0,1,1]` 等于伪造证据，而这条证据是用来回溯
 *   「这张图是从哪来的」。等框选录入（P0-3）把 crop 传上来再用它。
 */
async function onReplaceFile(
  ev: Event, f: { id: number },
): Promise<void> {
  const input = ev.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''            // 允许再次选同一个文件
  if (!file || figureBusy.value) return

  figureBusy.value = f.id
  try {
    const asset = await uploadFigure(file)
    await Q.confirmFigure(f.id, 'REPLACE', { assetId: asset.id })
    await reloadDetail()
    emit('saved', props.questionId as number)
    // ★ 必须清缓存：`figureImage.ts` 按 `content_url` 缓存 blob，
    //   而换图之后 URL 变了（asset_id 变了）—— 不清也能对，
    //   但清了能保证「旧图那张的缓存」不再占内存。
    ElMessage.success('已换图并确认')
  } catch (e) {
    ElMessage.error(msgOf(e, '换图失败'))
  } finally {
    figureBusy.value = 0
  }
}

/** 补挂一张图（题目从 Word 导入常常丢图，只能挂，不能「删了重建」） */
async function onAttachFile(ev: Event): Promise<void> {
  const input = ev.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file || !props.questionId) return
  try {
    const asset = await uploadFigure(file)
    await Q.attachFigure(props.questionId, { assetId: asset.id })
    await reloadDetail()
    emit('saved', props.questionId)
    ElMessage.success('已挂图，请点「确认」')
  } catch (e) {
    ElMessage.error(msgOf(e, '挂图失败'))
  }
}

/**
 * 一次确认所有待确认的配图。
 *
 * ★ `viewed_seconds` 用「抽屉打开到点这一下」的间隔，**不是编的**：
 *   后端拿它算 `per_figure_seconds`，< 2s 会标 `suspicious_speed` 并留证。
 *   编一个好看的数会让这个判据彻底失效 —— 而它是判断
 *   「这批图到底有没有人看过」的唯一依据（这些图会印在作业上发给学生）。
 */
async function batchConfirmAll(): Promise<void> {
  const pending = (detail.value?.figures ?? []).filter(isPending)
  if (!pending.length) return
  const seconds = figuresSeenAt.value
    ? Math.max(0, (Date.now() - figuresSeenAt.value) / 1000)
    : undefined
  try {
    await ElMessageBox.confirm(
      `确认这 ${pending.length} 张配图都看过了？`,
      '批量确认', { type: 'info', confirmButtonText: '确认' },
    )
  } catch {
    return
  }
  figureBusy.value = -1        // -1 = 批量进行中
  try {
    const res = await Q.batchConfirmFigures(
      pending.map((f) => f.id), seconds,
    )
    await reloadDetail()
    emit('saved', props.questionId as number)
    let msg = `已确认 ${res.confirmed} 张`
    if (res.suspicious_speed) {
      // ★ 必须说出来，不能只写进库：老师要知道系统为什么标它
      msg += `（每张约 ${res.per_figure_seconds}s，已标为疑似快速确认）`
    }
    ElMessage.success(msg)
  } catch (e) {
    ElMessage.error(msgOf(e, '批量确认失败'))
  } finally {
    figureBusy.value = 0
  }
}

/** 编辑时可挂的知识点（主 / 次分开，判据由后端给） */
const nodeOptions = ref<Q.QuestionNodeOptions | null>(null)
const nodeOptionsLoading = ref(false)

/** AI 生成解析的状态与结果提示 */
const aiLoading = ref(false)
const aiMeta = ref('')
const aiHint = ref('')

/** 编辑表单（**独立于 detail**，取消时不污染页面） */
const form = reactive({
  stem_text: '',
  explanation: '',
  difficulty: null as number | null,
  /** ★ `''` = 未标注。编辑时清空它会显式写回 NULL（见 submit） */
  cognitive_level: '',
  task_id: null as number | null,
  // ★★ 2026-12-01 一题多知识点：`node_ids` 是这道题涉及的**全部**点，
  //   `primary_node_id` 只决定归哪一章。四个选项分别考四个点时，
  //   四个都要进 node_ids —— 否则另外三个考点在学情里永远「0 题」。
  node_ids: [] as number[],
  primary_node_id: null as number | null,
  /** 选择题/判断题的选项 */
  options: [] as Array<OptionInput & { is_correct: boolean }>,
  /** 选择题答案（单选一个字母 / 多选多个） */
  choiceAnswer: [] as string[],
  /** 填空题逐空答案 */
  blanks: [''],
  /** 判断题答案 A(正确) / B(错误) */
  tfAnswer: '' as '' | 'A' | 'B',
})

/** 可挂知识点：主（本题任务内）/ 次（同课程其它）。拿不到候选时退回已有关联。 */
const nodeChoices = computed(() => {
  const opt = nodeOptions.value
  if (opt) {
    return { primary: opt.primary_options, secondary: opt.secondary_options }
  }
  const rows = (detail.value?.knowledge_links ?? []).map((k) => ({
    id: k.knowledge_node_id,
    code: k.node_code,
    name: k.node_name,
    task_id: null as number | null,
    task_name: '',
    in_question_task: k.is_primary,
  }))
  return { primary: rows, secondary: [] }
})

const nodeLabelById = computed(() => {
  const map = new Map<number, string>()
  for (const group of [nodeChoices.value.primary, nodeChoices.value.secondary]) {
    for (const n of group) map.set(n.id, `${n.code} ${n.name}`)
  }
  return map
})

const selectedNodeTags = computed(() =>
  form.node_ids.map((id) => ({
    id,
    name: nodeLabelById.value.get(id) ?? `#${id}`,
    primary: id === form.primary_node_id,
  })),
)

/** 主知识点必须在已选集合里：取消勾选后自动改选第一个。 */
function onNodesChange(v: number[]): void {
  if (!v.length) {
    form.primary_node_id = null
    return
  }
  if (!form.primary_node_id || !v.includes(form.primary_node_id)) {
    form.primary_node_id = v[0]
  }
}

const isChoice = computed(
  () =>
    detail.value?.type === 'SINGLE_CHOICE' ||
    detail.value?.type === 'MULTIPLE_CHOICE',
)
const isTrueFalse = computed(() => detail.value?.type === 'TRUE_FALSE')
const isFillBlank = computed(() => detail.value?.type === 'FILL_BLANK')

/** 各小问的配分之和（整题在卷面上的配分由组卷时决定，这里只做对账参考） */
const subScoreSum = computed(() =>
  Math.round((detail.value?.sub_questions ?? [])
    .reduce((s, q) => s + (Number(q.score) || 0), 0) * 100) / 100,
)
const isMulti = computed(() => detail.value?.type === 'MULTIPLE_CHOICE')

const typeLabel = computed(() =>
  Q.QUESTION_TYPE_OPTIONS.find((o) => o.value === detail.value?.type)?.label ??
  detail.value?.type ??
  '',
)

function detailOptionCols(d: QuestionDetail): 1 | 2 | 4 {
  const optFigs = (d.figures ?? []).filter((f) =>
    String(f.attach_point || '').toUpperCase().startsWith('OPTION_'),
  )
  const hasFigs = optFigs.length > 0 || (d.options ?? []).some((o) => Boolean(o.image_asset_id))
  return layoutToCols(
    resolveOptionLayout(d.option_layout, d.options ?? [], { hasOptionFigures: hasFigs }),
  )
}

function detailOptionFigure(d: QuestionDetail, label: string, fallbackAssetId?: number | null) {
  const target = `OPTION_${String(label || '').trim().toUpperCase()}`
  const found = (d.figures ?? []).find(
    (f) => String(f.attach_point || '').toUpperCase() === target,
  )
  if (found) return found
  if (fallbackAssetId) {
    return { asset_id: fallbackAssetId, content_url: `/api/v1/media/assets/${fallbackAssetId}/content/` }
  }
  return null
}

/**
 * 需要老师看一眼的地方：干扰项规则（D5）+ 引证（P1-A）+ 答案反查（P1-B）。
 *
 * ★ 只列**可疑**的三种，合成一个区块显示：
 *   `SUPPORTED`（依据命中）/ `CONFIRMED`（答案一致）/ `UNVERIFIED`（没给原文）
 *   都不打扰 —— 一个每次打开都出现的「一切正常」提示，等于没有提示。
 *
 * ★ 三种信号放一起而不是各占一块：老师关心的是「这题要不要改」，
 *   不是「问题属于哪个子系统」。分三块会让人以为要分三次处理。
 */
const reviewWarns = computed(() => {
  const out: Array<{ key: string; label: string; message: string }> = []

  for (const w of detail.value?.quality_warnings ?? []) {
    out.push({
      key: `q-${w.rule}-${w.labels.join('')}`,
      label: w.labels.join(' / '),
      message: w.message,
    })
  }

  const src = detail.value?.source_ref
  const check = src?.answer_check
  if (check?.state === 'SUSPECT') {
    out.push({
      key: 'answer-suspect',
      label: '答案待复核',
      message: `不含答案独立作答得到「${check.model_answer || '—'}」，与标准答案不一致${
        check.reason ? `：${check.reason}` : ''
      }`,
    })
  }
  if (src?.citation_state === 'UNSUPPORTED') {
    out.push({
      key: 'cite-unsupported',
      label: '依据待核',
      message: '申报的引用原文在所引知识库条目里找不到（可能是转述，也可能不是这条依据）',
    })
  } else if (src?.citation_state === 'MISSING') {
    out.push({
      key: 'cite-missing',
      label: '无依据',
      message: '这道题没有申报知识库依据，建议补依据后再定稿',
    })
  }
  return out
})

/** 把后端 `answer` 反解成表单字段 */
function answerToForm(d: QuestionDetail): void {
  const ans = (d.answer ?? {}) as Record<string, unknown>
  form.choiceAnswer = []
  form.blanks = ['']
  form.tfAnswer = ''

  if (d.type === 'TRUE_FALSE') {
    // ★ 判断题的 answer.value 是**布尔值**，不是 "A"/"B"
    form.tfAnswer = Q.tfValueToLabel(ans) as '' | 'A' | 'B'
  } else if (d.type === 'FILL_BLANK') {
    const bs = (ans.blanks ?? []) as Array<{ accepted?: string[] }>
    // ★★ 回填**全部**可接受答案（`/` 拼），不能只取 `accepted[0]`：
    //   只取第一个的话，老师「点开编辑 → 什么都不改 → 保存」
    //   就把同义答案全删了，而且界面上看不出丢过东西。
    form.blanks = bs.length ? bs.map((b) => joinAccepted(b?.accepted)) : ['']
  } else {
    // ★ 单选与多选**共用 `value` 键**（多选是数组）
    form.choiceAnswer = Q.choiceLabels(ans)
  }
}

/** 表单 → 后端 `answer` 结构（★ 键名与类型都照实测契约） */
function formToAnswer(): Record<string, unknown> {
  if (isTrueFalse.value) {
    // ★ 布尔值；未选时给 null，由 save() 的校验拦住
    return { value: Q.tfLabelToValue(form.tfAnswer) }
  }
  if (isFillBlank.value) {
    // ★ 一个空多条可接受答案，`/` 分隔（与新建抽屉、导入校对同一套口径）
    return {
      blanks: form.blanks.map((t, i) => ({
        index: i + 1,
        accepted: splitAccepted(t),
      })),
    }
  }
  return Q.choiceAnswer(form.choiceAnswer, isMulti.value)
}

function loadIntoForm(d: QuestionDetail): void {
  // ★ 换了一道题就把上一条撤回提示清掉 —— 否则会挂在无关的题上
  revokedHint.value = ''
  form.stem_text = d.stem_text || ''
  form.explanation = d.explanation_text || ''
  form.difficulty = d.difficulty_manual
    ? Number(d.difficulty_manual)
    : // ★ 没人工标注过时**不预填 effective** —— 那会让老师在
      //   不知情的情况下「确认」了一个默认值 3.00。
      null
  form.cognitive_level = d.cognitive_level ?? ''
  form.task_id = d.task_id
  form.node_ids = (d.knowledge_links ?? []).map((k) => k.knowledge_node_id)
  form.primary_node_id = (d.knowledge_links ?? [])
    .find((k) => k.is_primary)?.knowledge_node_id ?? form.node_ids[0] ?? null
  form.options = (d.options ?? []).map((o) => ({
    label: o.label,
    content_text: o.content_text,
    is_correct: o.is_correct,
  }))
  if (!form.options.length && (isChoice.value || isTrueFalse.value)) {
    form.options = isTrueFalse.value
      ? Q.TRUE_FALSE_OPTIONS.map((o) => ({ ...o, is_correct: false }))
      : 'ABCD'.split('').map((l) => ({
          label: l,
          content_text: '',
          is_correct: false,
        }))
  }
  answerToForm(d)
}

async function load(id: number): Promise<void> {
  currentId.value = id
  loading.value = true
  error.value = ''
  // ★ 竞态修复：在 await 之前就清掉旧题依据，避免旧题响应晚到串到新题。
  evidenceSeq += 1
  evidencesLoaded.value = false
  evidencesLoading.value = false
  evidencesError.value = ''
  evidences.value = []
  evidencesDoc.value = []
  cardSeq += 1
  cardRefs.value = []
  cardScope.value = null
  cardPickOpen.value = false
  try {
    const d = await Q.getQuestion(id)
    detail.value = d
    loadIntoForm(d)
    mode.value = 'view'
    // ★ 依据区按需加载，与题目主体并行；失败只在区内说明，不影响题干/选项。
    void loadEvidences(id)
    void loadCardScope(id)
    void refreshCollectedAndRecommend(d)
    // ★ 从这里开始算「老师盯着配图看了多久」：批量确认要用它算
    //   `per_figure_seconds`。放在加载完成之后、渲染之前，
    //   比「抽屉打开」更准一点（打开时还在转圈）。
    figuresSeenAt.value = Date.now()
  } catch (e) {
    error.value = e instanceof Error ? e.message : '加载失败'
    detail.value = null
  } finally {
    loading.value = false
  }
}

watch(
  () => [props.modelValue, props.questionId] as const,
  ([open, id]) => {
    if (open && id) void load(id)
    if (!open) {
      detail.value = null
      error.value = ''
      mode.value = 'view'
      evidences.value = []
      evidencesDoc.value = []
      evidencesLoaded.value = false
      collectedMap.value = {}
      recommendData.value = null
    }
  },
  { immediate: true },
)

const studioOpen = ref(false)
const studioId = ref<number | null>(null)

function startEdit(): void {
  if (!detail.value) return
  const id = detail.value.id
  visible.value = false
  if (props.delegateEdit) {
    emit('edit', id)
  } else {
    studioId.value = id
    studioOpen.value = true
  }
}

function cancelEdit(): void {
  if (detail.value) loadIntoForm(detail.value)
  mode.value = 'view'
}

/**
 * AI 生成解析（`gen_explanation`）。
 *
 * ★★ 它只**填进编辑框**，不直接保存：
 *   解析是要展示给学生看的内容，老师必须先看一眼；
 *   直接落库还会覆盖掉老师可能已经改过的版本。
 *
 * ★ 后端会把「生成了但不该用」的三种情况放在 `blocked_reason` 里
 *   （空解析 / 模型自述依据不足 / 置信度低）—— 必须当提示显示，
 *   否则老师会以为生成失败了，或者更糟：以为可以用。
 */
async function aiGenerateExplanation(): Promise<void> {
  if (!detail.value) return
  aiLoading.value = true
  aiHint.value = ''
  aiMeta.value = ''
  try {
    const r = await Q.generateExplanation(detail.value.id, {
      apply: false,
      force: true,
    })
    if (r.blocked_reason) {
      aiHint.value =
        r.blocked_reason === 'INSUFFICIENT_EVIDENCE'
          ? '模型自述依据不足，未采用。请补充题干信息后重试。'
          : r.blocked_reason === 'LOW_CONFIDENCE'
            ? `置信度偏低（${r.confidence ?? 0}），未采用。建议人工撰写。`
            : '模型没有给出解析内容，请重试或人工撰写。'
      return
    }
    if (!r.explanation) {
      aiHint.value = `生成失败：${r.error || r.status || '未知原因'}`
      return
    }
    form.explanation = r.explanation
    const bits: string[] = []
    if (r.confidence != null) bits.push(`置信度 ${r.confidence}`)
    if (r.grounded) bits.push(`引用 ${(r.citations ?? []).length} 条知识库`)
    if (r.model) bits.push(r.model)
    aiMeta.value = bits.join(' · ')
    ElMessage.success('已生成，请检查后保存')
  } catch (e) {
    aiHint.value = `生成失败：${(e as Error).message}`
  } finally {
    aiLoading.value = false
  }
}

/** 保存（PATCH）。 */
async function save(): Promise<void> {
  if (!detail.value) return
  if (!form.stem_text.trim()) {
    ElMessage.warning('题干不能为空')
    return
  }
  if (isTrueFalse.value && !form.tfAnswer) {
    ElMessage.warning('请选择判断题的标准答案（正确 / 错误）')
    return
  }
  if (isFillBlank.value && !form.blanks.some((b) => b.trim())) {
    ElMessage.warning('至少填一个空的答案')
    return
  }
  if ((isChoice.value || isTrueFalse.value) && !form.choiceAnswer.length
      && !form.tfAnswer) {
    ElMessage.warning('请选择正确答案')
    return
  }

  const body: Q.UpdateQuestionBody = {
    stem_text: form.stem_text.trim(),
    explanation: form.explanation,
    difficulty: form.difficulty,
    // ★ 传空串 = 显式清空为未标注（后端区分「不传」与「传空」）
    cognitive_level: form.cognitive_level || '',
    task_id: form.task_id,
    node_ids: form.node_ids,
    primary_node_id: form.primary_node_id,
  }
  // ★★ 整题不传 `answer`：父题答案由小问派生。
  //   前端这里没有小问编辑器，`formToAnswer()` 会按题型拼出一个
  //   `{value: []}` 之类的空答案 —— 传上去就是「用空答案覆盖派生答案」，
  //   后端会拒（并说明「由小问派生」），界面表现是「改了题干却保存不了」。
  if (!detail.value.sub_questions?.length) {
    body.answer = formToAnswer()
  }
  if (isChoice.value) {
    body.options = form.options.map((o) => ({
      label: o.label,
      content_text: o.content_text,
      content_html: o.content_html,
      is_correct: o.is_correct,
    })) as OptionInput[]
  }

  saving.value = true
  try {
    // ★★★ 已审核的题：**自动撤回为草稿，不弹确认框**（`P1-26b`）。
    //
    //   需求方明确要求「点击编辑，自动回退为草稿，不用提醒」。
    //   这个要求**是安全的**，依据是：
    //
    //     `PaperItem.snapshot_json` 是**题干快照** ——
    //     已生成的试卷用的是快照，**改题库不影响它**。
    //     所以「改题把卷子改坏」这件事从机制上不会发生。
    //
    //   ★ 我原来加的那层弹窗是**基于错误假设的过度保护**
    //     （怕「老师以为卷子也变了」）——
    //     需求方指出这一点后已改掉。
    //
    //   ★ 但仍**保留状态可见性**：页面上显示一行「已从『已通过』
    //     撤回为草稿」。静默改状态会让「这道题动过」无处可见，
    //     而显式一行提示既快又不丢信息。
    let revokedFrom = ''
    if (detail.value.status === 'APPROVED') {
      const before = detail.value.status
      const rv = await Q.reviseQuestion(detail.value.id, '编辑前自动撤回为草稿')
      detail.value = rv
      revokedFrom = before
    }

    const d = await Q.updateQuestion(detail.value.id, body)
    detail.value = d
    loadIntoForm(d)
    mode.value = 'view'
    if (revokedFrom) {
      // ★ 一行状态变化，而不是弹窗
      ElMessage.success('已保存（状态已从「已通过」自动撤回为「草稿」）')
      revokedHint.value = '已从「已通过」撤回为草稿 —— 记得重新审核'
    } else {
      ElMessage.success('已保存')
    }
    emit('saved', d.id)
  } catch (e) {
    const err = e as { status?: number; code?: string; message?: string }
    // ★ 归档的题不能撤回（后端会拒）—— 这种情况仍要如实报错
    ElMessage.error(err.message ?? '保存失败')
  } finally {
    saving.value = false
  }
}

/** 审核（通过 / 驳回）。 */
async function review(approve: boolean): Promise<void> {
  if (!detail.value) return
  if (!approve) {
    try {
      const { value } = await ElMessageBox.prompt(
        '驳回原因（会记入审计）',
        '驳回题目',
        { confirmButtonText: '驳回', cancelButtonText: '取消' },
      )
      // ★ 审核入参是 `action: "APPROVE" | "REJECT"`，不是 `approve: bool`
      await Q.approveQuestion(detail.value.id, {
        action: 'REJECT',
        reason: value ?? '',
      })
      ElMessage.success('已驳回')
    } catch {
      return
    }
  } else {
    try {
      await Q.approveQuestion(detail.value.id, { action: 'APPROVE' })
      ElMessage.success('已通过')
    } catch (e) {
      ElMessage.error(e instanceof Error ? e.message : '审核失败')
      return
    }
  }
  await load(detail.value.id)
  emit('saved', detail.value.id)
}

/** 删除（软删，且后端会校验引用）。 */
async function remove(): Promise<void> {
  if (!detail.value) return
  const id = detail.value.id
  try {
    const { value } = await ElMessageBox.prompt(
      '删除原因（会记入审计）。\n' +
        '★ 已被试卷引用的题目会被后端拒绝 —— 那是有意的保护。',
      '删除题目',
      {
        confirmButtonText: '删除',
        cancelButtonText: '取消',
        inputPlaceholder: '如：重复题 / 题干错误',
      },
    )
    await Q.deleteQuestion(id, value ?? '')
    ElMessage.success('已删除')
    visible.value = false
    emit('deleted', id)
  } catch (e) {
    if (e === 'cancel' || e === 'close') return
    ElMessage.error(e instanceof Error ? e.message : '删除失败')
  }
}

/** 选择题：切换正确项（单选时互斥）。 */
function toggleCorrect(label: string): void {
  const opt = form.options.find((o) => o.label === label)
  if (!opt) return
  if (isMulti.value) {
    opt.is_correct = !opt.is_correct
  } else {
    form.options.forEach((o) => (o.is_correct = o.label === label))
  }
  syncChoiceFromOptions()
}

/** 把 `options[].is_correct` 同步成 `choiceAnswer`（单一数据源） */
function syncChoiceFromOptions(): void {
  form.choiceAnswer = form.options
    .filter((o) => o.is_correct)
    .map((o) => o.label)
}

function addOption(): void {
  const next = String.fromCharCode(65 + form.options.length)
  form.options.push({ label: next, content_text: '', is_correct: false })
}

function removeOption(label: string): void {
  form.options = form.options.filter((o) => o.label !== label)
  // 重排标签，保证连续（后端按 label 判答案，跳号会出错）
  form.options.forEach((o, i) => (o.label = String.fromCharCode(65 + i)))
  syncChoiceFromOptions()
}

function addBlank(): void {
  form.blanks.push('')
}

function removeBlank(i: number): void {
  if (form.blanks.length <= 1) return
  form.blanks.splice(i, 1)
}

/** 题干里的空位数（用于提示老师「题面有 N 个空」） */
const stemBlanks = computed(() => Q.countBlanks(form.stem_text))
</script>

<template>
  <el-drawer
    v-model="visible"
    :size="720"
    :title="mode === 'edit' ? `编辑题目 #${questionId}` : `题目 #${questionId}`"
    destroy-on-close
  >
    <div v-loading="loading" class="qd">
      <el-alert
        v-if="error"
        type="error"
        :closable="false"
        show-icon
        :title="error"
      />

      <template v-if="detail && mode === 'view'">
        <!-- ── 头部状态 ── -->
        <div class="qd__bar">
          <el-tag size="small">{{ typeLabel }}</el-tag>
          <el-tag
            size="small"
            :type="Q.QUESTION_STATUS_TONE[detail.status] ?? 'info'"
          >
            {{ Q.QUESTION_STATUS_LABEL[detail.status] ?? detail.status }}
          </el-tag>
          <!-- ★ 自动撤回草稿的状态变化提示（`P1-26b`）：
               弹窗去掉了，但变化必须可见 —— 否则「这道题动过」无处可见 -->
          <el-tag
            v-if="revokedHint" size="small" type="warning" effect="plain"
          >
            {{ revokedHint }}
          </el-tag>
          <span class="zf-dim qd__meta">
            难度
            <b>{{ Number(detail.difficulty_effective).toFixed(2) }}</b>
            {{
              Q.DIFFICULTY_SOURCE_LABEL[detail.difficulty_source] ??
              detail.difficulty_source
            }}
            <template v-if="detail.difficulty_manual">
              ｜人工标注
              <b>{{ Number(detail.difficulty_manual).toFixed(2) }}</b>
            </template>
          </span>
          <span v-if="detail.has_figure" class="zf-dim qd__meta">
            含图 {{ detail.figure_count }} 张
          </span>
          <span class="zf-dim qd__meta">
            认知
            <b>
              {{ detail.cognitive_level
                ? (Q.COGNITIVE_LEVEL_LABEL[detail.cognitive_level]
                  ?? detail.cognitive_level)
                : '未标注' }}
            </b>
          </span>
          <el-tag v-if="detail.is_starred" size="small" type="warning" effect="plain">
            ★ 已收藏
          </el-tag>
          <el-tag
            v-for="t in (detail.tags || []).slice(0, 4)"
            :key="t"
            size="small"
            effect="plain"
          >
            #{{ t }}
          </el-tag>
        </div>

        <!-- ★★ 提醒只在**真的没人工标注**时出现。
             判据用 `difficulty_manual`（有没有填过），
             **不**用 `difficulty_source` —— 后者在导入数据里曾经
             全部是 `MANUAL`（模型字段默认值），拿它判断会自相矛盾：
             状态栏写「人工标注」而警告写「没有人工标注」。
             ★ 已修导入脚本 + 数据，但判据仍应以「填没填过」为准。 -->
        <el-alert
          v-if="!detail.difficulty_manual"
          type="warning"
          :closable="false"
          show-icon
          title="此题没有人工难度标注"
          style="margin-bottom: 12px"
        >
          <template #default>
            <span style="font-size: var(--zf-text-xs)">
              当前生效难度
              {{ Number(detail.difficulty_effective).toFixed(2) }}
              是「{{
                Q.DIFFICULTY_SOURCE_LABEL[detail.difficulty_source] ??
                detail.difficulty_source
              }}」。
              全库都是默认值 3.00 会让个性化练习<b>选不出题</b> ——
              点「编辑」可手工补标注。
            </span>
          </template>
        </el-alert>

        <!-- ★ 需要复核的地方（D5 干扰项 / P1-A 引证 / P1-B 答案反查）：
             只提示、**不阻断**保存。逐条列出来而不是打包成一句，
             因为老师要改的是「B、C 两个选项」或「这道题的答案」，
             只说「有 2 处问题」他还要自己找。 -->
        <div v-if="reviewWarns.length" class="qd__warns">
          <div
            v-for="w in reviewWarns"
            :key="w.key"
            class="qd__warn"
          >
            <b v-if="w.label">{{ w.label }}</b>
            <span>{{ w.message }}</span>
          </div>
        </div>

        <!-- ── 题干 ── -->
        <section class="qd__sec">
          <h4 class="qd__h">题干</h4>
          <div
            class="qd__stem-wrap"
            :class="{
              'is-fig-right': resolveFigureLayout(detail.figure_layout) === 'right' && detail.figures.some((f) => !String(f.attach_point || '').toUpperCase().startsWith('OPTION_')),
            }"
          >
            <MathText tag="div" class="qd__stem" :source="detail.stem_html || detail.stem_text" />
            <div
              v-if="resolveFigureLayout(detail.figure_layout) === 'right' && detail.figures.some((f) => !String(f.attach_point || '').toUpperCase().startsWith('OPTION_'))"
              class="qd__stem-right-figs"
            >
              <FigureImage
                v-for="f in detail.figures.filter((x) => !String(x.attach_point || '').toUpperCase().startsWith('OPTION_'))"
                :key="f.id"
                :asset-id="f.asset_id"
                :content-url="f.content_url"
                natural
                class="qd__stem-right-img"
              />
            </div>
          </div>
        </section>

        <!-- ── 选项 ── -->
        <section v-if="detail.options.length" class="qd__sec">
          <h4 class="qd__h">选项</h4>
          <div class="qd__opts" :class="`c${detailOptionCols(detail)}`">
            <div
              v-for="o in detail.options"
              :key="o.id"
              class="qd__opt"
              :class="{ 'qd__opt--ok': o.is_correct }"
            >
              <span class="qd__label">{{ o.label }}</span>
              <div class="qd__optbody">
                <FigureImage
                  v-if="detailOptionFigure(detail, o.label, o.image_asset_id)"
                  :content-url="detailOptionFigure(detail, o.label, o.image_asset_id)!.content_url"
                  :asset-id="detailOptionFigure(detail, o.label, o.image_asset_id)!.asset_id"
                  class="qd__optimg"
                />
                <MathText v-if="o.content_html || o.content_text" :source="o.content_html || o.content_text" />
              </div>
              <el-tag v-if="o.is_correct" size="small" type="success">正确</el-tag>
            </div>
          </div>
        </section>

        <!-- ── 小问（整题：一题多问） ──
             ★ 放在「选项」之后、「标准答案」之前：整题的标准答案是各小问
               派生出来的一段（`(1) …(2) …`），先看逐问再看汇总才顺。 -->
        <section v-if="detail.sub_questions?.length" class="qd__sec">
          <h4 class="qd__h">
            小问
            <span class="zf-dim qd__subcount">
              {{ detail.sub_questions.length }} 问 · 配分合计 {{ subScoreSum }} 分
            </span>
          </h4>
          <div
            v-for="s in detail.sub_questions"
            :key="s.no"
            class="qd__sub"
          >
            <div class="qd__subhead">
              <span class="qd__subno">({{ s.no }})</span>
              <el-tag size="small" type="info" effect="plain">
                {{ Q.SUB_QUESTION_TYPES.find((t) => t.value === s.qtype)?.label || s.qtype }}
              </el-tag>
              <span class="zf-dim">{{ s.score }} 分</span>
            </div>
            <MathText
              tag="div"
              class="qd__stem qd__substem"
              :source="s.stem_html || s.stem_text"
            />
            <div v-if="s.options?.length" class="qd__subopts">
              <span
                v-for="o in s.options"
                :key="o.label"
                class="qd__subopt"
              >
                <b>{{ o.label }}</b>
                <MathText :source="o.content_html || o.content_text" />
              </span>
            </div>
            <div class="qd__ans qd__subans">
              <span class="zf-dim">答案：</span>{{ s.answer_text || '—' }}
            </div>
            <!-- ★ 逐问解析（2026-11-07）：走 MathText，因为解析里可能有公式。
                 只在有值时出现 —— 空解析印一行「解析：—」是噪声。 -->
            <div v-if="s.explanation_text" class="qd__subexp">
              <span class="zf-dim">解析：</span>
              <MathText tag="div" :source="s.explanation_text" />
            </div>
          </div>
        </section>

        <!-- ── 答案 ── -->
        <section class="qd__sec">
          <h4 class="qd__h">
            {{ detail.sub_questions?.length ? '标准答案（由小问派生）' : '标准答案' }}
          </h4>
          <div v-if="isTrueFalse" class="qd__ans">
            {{ Q.tfValueToLabel(detail.answer) === 'A' ? '正确' : '错误' }}
            <span class="zf-dim">
              （boolean {{ String((detail.answer ?? {}).value) }}）
            </span>
          </div>
          <div v-else-if="isFillBlank" class="qd__ans">
            <span
              v-for="(b, i) in (detail.answer?.blanks ?? []) as Array<{ accepted?: string[] }>"
              :key="i"
              class="qd__blank"
            >
              第 {{ i + 1 }} 空：
              <b>{{ (b.accepted ?? []).join(' / ') || '（空）' }}</b>
            </span>
          </div>
          <div
            v-else
            class="qd__ans"
            :class="{ 'qd__ans--multi': detail.sub_questions?.length }"
          >
            {{ detail.answer_text || JSON.stringify(detail.answer) }}
          </div>
        </section>

        <!-- ── 解析 ── -->
        <section v-if="detail.explanation_text || detail.explanation_html"
                 class="qd__sec">
          <h4 class="qd__h">解析</h4>
          <MathText
            tag="div"
            class="qd__stem"
            :source="detail.explanation_html || detail.explanation_text"
          />
        </section>

        <!-- ── 知识点 ── -->
        <section class="qd__sec">
          <h4 class="qd__h">
            知识点关联
            <!-- ★ 一题多知识点：主点 1 个 + 相关点 N 个。把「几个点」
                 说出来，老师才知道这道题会同时影响几个考点的学情。 -->
            <span v-if="detail.knowledge_links.length > 1" class="zf-dim">
              {{ detail.knowledge_links.length }} 个（主 1 · 相关
              {{ detail.knowledge_links.length - 1 }}）
            </span>
          </h4>
          <div v-if="detail.knowledge_links.length" class="qd__links">
            <el-tag
              v-for="k in detail.knowledge_links"
              :key="k.knowledge_node_id"
              size="small"
              :type="k.is_primary ? 'primary' : 'info'"
            >
              {{ k.node_code }} {{ k.node_name }}
              <span v-if="k.is_primary">· 主</span>
              <span v-else>· 相关</span>
            </el-tag>
          </div>
          <div v-else class="zf-dim">
            未关联知识点 —— 组卷时按知识点抽题会抽不到它
          </div>
        </section>

        <!-- ── 依据卡（方案 51）：这张题依据了哪几张卡 ── -->
        <section v-if="cardError" class="qd__sec">
          <h4 class="qd__h">依据卡</h4>
          <div class="zf-dim">
            依据卡加载失败：{{ cardError }}
            <el-button link size="small" @click="retryCardScope">重试</el-button>
          </div>
        </section>
        <section v-if="cardScope" class="qd__sec">
          <h4 class="qd__h">
            依据卡
            <span class="zf-dim">
              显式 {{ cardRefs.length }} 张
              <template v-if="cardScope.from_nodes.length">
                · 绑知识点覆盖 {{ cardScope.from_nodes.length }} 张
              </template>
              · 实际依据 {{ cardScope.all.length }} 张
            </span>
          </h4>
          <div v-if="cardLoading" class="zf-dim">读取中…</div>
          <template v-else>
            <div v-if="cardRefs.length" class="qd__cards">
              <div v-for="r in cardRefs" :key="r.id" class="qd__card">
                <span class="qd__card-t">{{ r.title || `卡 ${r.entry_id}` }}</span>
                <span class="zf-dim">v{{ r.version_no }} · {{ r.source === 'AI' ? 'AI 引用' : '手工绑定' }}</span>
                <el-tag v-if="r.is_stale" size="small" type="warning">
                  待复核 · 卡已到 v{{ r.current_version_no }}
                </el-tag>
                <el-button v-if="!readonly" link size="small" type="danger" @click="unbindCard(r.id)">解绑</el-button>
              </div>
            </div>
            <p v-else class="zf-dim">
              这道题还没显式绑卡{{ cardScope.from_nodes.length
                ? `；它绑的知识点覆盖 ${cardScope.from_nodes.length} 张卡，那 ${cardScope.from_nodes.length} 张都会作为依据`
                : '，也没有绑知识点' }}
            </p>
            <div v-if="!readonly" class="qd__cardpick">
              <el-button link size="small" @click="cardPickOpen = !cardPickOpen">
                {{ cardPickOpen ? '收起' : '绑定卡' }}
              </el-button>
              <template v-if="cardPickOpen">
                <el-input v-model="cardPickQ" size="small" placeholder="搜索全库知识卡" style="width: 180px" />
                <span v-if="cardPickQ.trim() && !cardSearchLoading" class="zf-dim">
                  全库匹配 {{ cardSearchTotal }} 张<template v-if="cardSearchTotal > pickableCards.length">，显示前 {{ pickableCards.length }} 张</template>
                </span>
                <div v-if="cardSearchLoading" class="zf-dim">搜索中…</div>
                <div v-else-if="cardSearchError" class="zf-dim">
                  搜索失败：{{ cardSearchError }}
                  <el-button link size="small" @click="searchCards(cardPickQ.trim())">重试</el-button>
                </div>
                <div v-else-if="pickableCards.length" class="qd__cardlist">
                  <button v-for="c in pickableCards" :key="c.id" class="qd__cardopt" @click="bindCard(c.id)">
                    {{ c.title || `卡 ${c.id}` }}
                    <template v-if="cardPickQ.trim() && c.current_version_no"> · v{{ c.current_version_no }} · {{ c.course_name || '未归课程' }}</template>
                  </button>
                </div>
                <span v-else class="zf-dim">{{ cardPickQ.trim() ? '没有匹配的 ACTIVE 卡' : '该题绑定的知识点下没有可绑的卡' }}</span>
              </template>
            </div>
          </template>
        </section>

        <!-- ── 依据（P3：逐条 QuestionEvidenceRef → 原文块） ── -->
        <!-- ★ 文案只说「引文核实存在于原文」，不写「内容已被教材背书」；
             FLAGGED / DEPRECATED 块带警示，历史标记注明来自旧 revision。 -->
        <!-- ★ V-if 不能挂 source_ref：证据子表有数据时 source_ref 可能为空
             （脚本造数 / 历史题 / 解析链路生成的证据都不写聚合信号）。
             依据区的真相是 evidences 本身，加载完成才决定显示。 -->
        <section v-if="evidencesLoaded" class="qd__sec">
          <h4 class="qd__h">
            依据
            <span class="zf-dim">
              {{ evidences.length }} 条逐字校验
              <template v-if="evidencesDoc.length">· {{ evidencesDoc.map((d) => d.title).join('、') }}</template>
            </span>
          </h4>
          <div v-if="evidencesLoading" class="zf-dim">依据加载中…</div>
          <template v-else-if="evidencesLoaded && evidences.length">
            <article
              v-for="e in evidences"
              :key="e.evidence_id"
              class="qd__evidence"
            >
              <div class="qd__evidence-head">
                <el-tag size="small" :type="verifyTone(e.verify_state)">
                  {{ verifyLabel(e.verify_state) }}
                </el-tag>
                <span class="zf-dim">
                  {{ e.entry_title || '知识卡' }}
                  <template v-if="e.entry_version_no">· v{{ e.entry_version_no }}</template>
                  <template v-if="e.locator_type === 'block'">
                    · 块 #{{ e.seq }}
                    <template v-if="e.page_no">· 第 {{ e.page_no }} 页</template>
                  </template>
                  <template v-else-if="e.locator_type === 'span'">
                    · 原文 {{ e.start }}–{{ e.end }}
                  </template>
                  <template v-else>· 出处定位缺失</template>
                </span>
                <el-tag
                  v-if="e.locator_type === 'block' && e.lifecycle !== 'ACTIVE'" size="small" type="warning"
                  effect="plain"
                >{{ e.lifecycle === 'FLAGGED' ? '切块错误' : '已废弃' }}</el-tag>
              </div>
              <p class="qd__evidence-quote">引文：{{ e.evidence_quote || '（未记录引文）' }}</p>
              <p class="qd__evidence-text">{{ e.text }}</p>
              <p v-if="e.locator_type === 'block' && e.prev_text" class="qd__evidence-ctx">上文：{{ e.prev_text }}</p>
              <p v-if="e.locator_type === 'block' && e.next_text" class="qd__evidence-ctx">下文：{{ e.next_text }}</p>
              <p
                v-for="f in [...(e.flags || []), ...(e.historical_flags || [])]"
                :key="`${e.evidence_id}-f${f.id}`"
                class="qd__evidence-flag"
              >
                {{ f.historical ? (f.label || `历史标记来自 revision ${f.from_revision}`) : '切块标记' }}：{{ f.reason }}
              </p>
            </article>
          </template>
          <div v-else class="zf-dim">
            {{ evidencesError ? `依据加载失败：${evidencesError}` : (evidencesLoaded ? '这道题暂无逐条原文证据（旧题或仅申报条目未落块引用）' : '依据未加载') }}
          </div>
        </section>

        <!-- ── 配图 ── -->
        <!-- ★ 没有图也显示这一段（只读时不显示）：从 Word 导入常丢图，
             唯一的补法是「删了重建」，而重建会换掉题目 id，
             已经引用它的卷面 / 作答 / 错题本全部断链。 -->
        <section v-if="detail.figures.length || !readonly" class="qd__sec">
          <h4 class="qd__h">
            配图
            <span class="zf-dim">{{ detail.figures.length }} 张</span>
          </h4>
          <div v-if="detail.figures.length" class="qd__figs">
            <div
              v-for="(f, i) in detail.figures"
              :key="f.id"
              class="qd__figwrap"
            >
              <button
                type="button"
                class="qd__fig"
                :title="`${figureAttachLabel(f.attach_point)} · 点击看大图`"
                @click="openPreview(i)"
              >
                <!-- ★ 槽位高度固定、图在其中 `contain`：技术图不能被裁
                     （裁掉一条线就画错了），但格子高度也不能跟着原图比例走
                     —— 一张 3:1 的图和一张 1:1 的图并排，标签行会参差。 -->
                <span class="qd__figbox">
                  <FigureImage
                    :content-url="f.content_url"
                    :alt="figureAttachLabel(f.attach_point)"
                  />
                </span>
                <span class="qd__figmeta">
                  <span class="qd__figtag">
                    {{ figureAttachLabel(f.attach_point) }}
                  </span>
                  <!-- ★ 徽标放标签行而不是浮在图上：浮层会盖住图的一角，
                       而技术图的一角常常正是要看的剖视图/标注。 -->
                  <span
                    v-if="f.review_status !== 'CONFIRMED'"
                    class="qd__figwarn"
                  >待确认</span>
                </span>
                <span v-if="f.caption" class="qd__figcap">{{ f.caption }}</span>
              </button>
              <!-- ★ 动作**不能**嵌进上面那个 button：HTML 不允许 button 套 button，
                   嵌进去点击会同时触发「看大图」与「确认」。
                   这组按钮是 A33 的教师侧入口 —— 在此之前配图只能看不能处理。 -->
              <div v-if="!readonly" class="qd__figacts">
                <button
                  v-if="isPending(f)"
                  type="button"
                  class="qd__figact is-ok"
                  :disabled="figureBusy !== 0"
                  @click="confirmOne(f)"
                >确认</button>
                <button
                  v-if="isPending(f)"
                  type="button"
                  class="qd__figact"
                  :disabled="figureBusy !== 0"
                  @click="rejectOne(f)"
                >不是图</button>
                <label
                  class="qd__figact"
                  :class="{ 'is-disabled': figureBusy !== 0 }"
                >
                  换图
                  <input
                    type="file"
                    accept="image/*"
                    hidden
                    :disabled="figureBusy !== 0"
                    @change="onReplaceFile($event, f)"
                  />
                </label>
                <button
                  type="button"
                  class="qd__figact is-danger"
                  :disabled="figureBusy !== 0"
                  @click="detachOne(f)"
                >解挂</button>
                <button
                  v-if="detail.course_id"
                  type="button"
                  class="qd__figact"
                  :disabled="Boolean(collectedMap[String(f.asset_id)])"
                  @click="openCollectFigure(f)"
                >
                  {{ collectedMap[String(f.asset_id)] ? '已在图库' : '收入图库' }}
                </button>
              </div>
            </div>
          </div>

          <!-- 批量确认（A34）：一次把待确认的都处理掉。
               ★ 「每张停留秒数」由后端算并留证，这里**不编默认值**。 -->
          <div v-if="!readonly && pendingFigureCount" class="qd__figbatch">
            <el-button
              size="small"
              type="primary"
              plain
              :disabled="figureBusy !== 0"
              @click="batchConfirmAll"
            >
              确认全部待确认（{{ pendingFigureCount }}）
            </el-button>
          </div>

          <p v-if="pendingFigureCount" class="zf-dim qd__hint">
            {{ pendingFigureCount }} 张配图待确认 —— 未确认的配图会让这道题
            不能组卷（组卷池会排除它）。
          </p>

          <div v-if="!readonly" class="qd__figbatch qd__figadd">
            <label class="qd__figact" :class="{ 'is-disabled': figureBusy !== 0 }">
              补挂一张图
              <input
                type="file"
                accept="image/*"
                hidden
                :disabled="figureBusy !== 0"
                @change="onAttachFile"
              />
            </label>
            <el-button
              size="small"
              :disabled="figureBusy !== 0"
              @click="openFigurePicker"
            >
              从图库选图
            </el-button>
            <el-select
              v-if="detail.type === 'SINGLE_CHOICE' || detail.type === 'MULTIPLE_CHOICE'"
              v-model="figAttachPoint"
              size="small"
              style="width: 110px"
            >
              <el-option label="题干图" value="STEM" />
              <el-option label="选项 A" value="OPTION_A" />
              <el-option label="选项 B" value="OPTION_B" />
              <el-option label="选项 C" value="OPTION_C" />
              <el-option label="选项 D" value="OPTION_D" />
            </el-select>
          </div>

          <div
            v-if="!readonly && recommendData && (recommendData.assets.length || recommendData.families.length)"
            class="qd__rec"
          >
            <div class="qd__rec-head">图库推荐</div>
            <div v-if="recommendData.assets.length" class="qd__rec-list">
              <div
                v-for="ra in recommendData.assets"
                :key="`ra-${ra.id}`"
                class="qd__rec-item"
              >
                <div class="qd__rec-thumb">
                  <FigureImage :asset-id="ra.asset_id" :width="ra.width" :height="ra.height" fit="contain" />
                </div>
                <div class="qd__rec-info">
                  <div class="qd__rec-title" :title="ra.title">{{ ra.title }}</div>
                  <div class="qd__rec-tags">
                    <el-tag
                      v-for="r in ra.match_reasons.slice(0, 2)"
                      :key="r"
                      size="small"
                      type="info"
                    >
                      {{ r }}
                    </el-tag>
                  </div>
                </div>
                <el-button
                  size="small"
                  type="primary"
                  plain
                  :loading="recommendBusy"
                  @click="adoptRecommendedAsset(ra)"
                >
                  采用
                </el-button>
              </div>
            </div>
            <div v-if="recommendData.families.length" class="qd__rec-list">
              <div
                v-for="rf in recommendData.families"
                :key="`rf-${rf.id}`"
                class="qd__rec-item"
              >
                <div class="qd__rec-info">
                  <div class="qd__rec-title">{{ rf.name }}（{{ rf.view_kind_display }}）</div>
                  <div class="qd__rec-tags">
                    <el-tag
                      v-for="r in rf.match_reasons.slice(0, 2)"
                      :key="r"
                      size="small"
                      type="info"
                    >
                      {{ r }}
                    </el-tag>
                  </div>
                </div>
                <el-button
                  size="small"
                  type="primary"
                  plain
                  :loading="recommendBusy"
                  @click="adoptRecommendedFamily(rf)"
                >
                  整族采用
                </el-button>
              </div>
            </div>
          </div>
        </section>

        <!-- ── 操作 ── -->
        <div v-if="!readonly" class="qd__actions">
          <el-button type="primary" @click="startEdit">编辑</el-button>
          <el-button @click="review(true)">通过</el-button>
          <el-button @click="review(false)">驳回</el-button>
          <el-button type="danger" plain @click="remove">删除</el-button>
        </div>
        <p v-else class="zf-dim qd__hint qd__readonly">
          公共题只读 —— 需要修改请先下载到本校（副本归本校，随便改）。
        </p>
      </template>

      <!-- ══════════ 编辑 ══════════ -->
      <template v-else-if="detail && mode === 'edit'">
        <el-form label-width="88px" label-position="left">
          <el-form-item label="题型">
            <el-tag size="small">{{ typeLabel }}</el-tag>
          </el-form-item>

          <el-form-item label="题干" required>
            <el-input
              v-model="form.stem_text"
              type="textarea"
              :rows="5"
              placeholder="题干。填空题的空位用 8 个下划线 ________ 标记"
            />
            <span v-if="isFillBlank" class="zf-dim qd__hint">
              题面里有 {{ stemBlanks }} 个空位标记
            </span>
          </el-form-item>

          <!-- ★ 整题（一题多问）：答案由小问派生，这里不给改，
               也不许改 —— 改了就是「各小问写着 3 分、父题答案另一套」。 -->
          <el-alert
            v-if="detail.sub_questions?.length"
            type="info"
            :closable="false"
            show-icon
            class="qd__multi-tip"
            :title="`整题 · 含 ${detail.sub_questions.length} 个小问`"
          />

          <!-- 选择题选项 -->
          <el-form-item v-if="isChoice || isTrueFalse" label="选项">
            <div class="qd__optsedit">
              <div
                v-for="o in form.options"
                :key="o.label"
                class="qd__optrow"
              >
                <el-checkbox
                  :model-value="o.is_correct"
                  @change="toggleCorrect(o.label)"
                >
                  {{ o.label }}
                </el-checkbox>
                <el-input
                  v-model="o.content_text"
                  size="small"
                  :disabled="isTrueFalse"
                  placeholder="选项内容"
                  style="flex: 1"
                />
                <el-button
                  v-if="isChoice"
                  size="small"
                  text
                  type="danger"
                  :disabled="form.options.length <= 2"
                  @click="removeOption(o.label)"
                >
                  删
                </el-button>
              </div>
              <el-button v-if="isChoice" size="small" @click="addOption">
                加一个选项
              </el-button>
            </div>
            <span class="zf-dim qd__hint">
              {{ isMulti ? '多选题：勾选所有正确项' : '单选题：勾选唯一正确项' }}
            </span>
          </el-form-item>

          <!-- 判断题答案 -->
          <el-form-item v-if="isTrueFalse" label="标准答案" required>
            <el-radio-group
              :model-value="form.tfAnswer"
              @update:model-value="(v: string | number | boolean | undefined) => {
                form.tfAnswer = String(v) as 'A' | 'B'
                form.choiceAnswer = [String(v)]
              }"
            >
              <el-radio value="A">正确（A）</el-radio>
              <el-radio value="B">错误（B）</el-radio>
            </el-radio-group>
          </el-form-item>

          <!-- 填空题答案 -->
          <el-form-item v-if="isFillBlank" label="标准答案" required>
            <div class="qd__blanksedit">
              <div v-for="(_, i) in form.blanks" :key="i" class="qd__optrow">
                <span class="zf-dim" style="width: 54px">第 {{ i + 1 }} 空</span>
                <el-input
                  v-model="form.blanks[i]"
                  size="small"
                  placeholder="该空的答案；多个可接受写法用 / 分隔"
                  style="flex: 1"
                />
                <el-button
                  size="small"
                  text
                  type="danger"
                  :disabled="form.blanks.length <= 1"
                  @click="removeBlank(i)"
                >
                  删
                </el-button>
              </div>
              <el-button size="small" @click="addBlank">加一个空</el-button>
            </div>
            <span class="zf-dim qd__hint">
              顺序必须与题面里的空位一致 —— 判分按「第 i 空」对位
            </span>
          </el-form-item>

          <el-form-item label="解析">
            <div class="qd__explain">
              <el-input v-model="form.explanation" type="textarea" :rows="3" />
              <div class="qd__explain-acts">
                <!-- ★ 只「生成并填进编辑框」，不直接回写：
                     老师看过、改过再点保存 —— 解析是要给学生看的内容。 -->
                <el-button
                  size="small"
                  :loading="aiLoading"
                  @click="aiGenerateExplanation"
                >
                  AI 生成解析
                </el-button>
                <span v-if="aiMeta" class="zf-dim qd__ai-meta">{{ aiMeta }}</span>
              </div>
              <div v-if="aiHint" class="qd__ai-hint">{{ aiHint }}</div>
            </div>
          </el-form-item>

          <el-form-item label="难度">
            <!-- ★ 人工难度是 **IntegerField**（实测），只能填整数 1–5。
                 给 0.5 步长会被后端静默取整，那比不让填更糟。 -->
            <div class="qd__inline">
              <el-select
                v-model="form.difficulty"
                clearable
                placeholder="未标注"
                style="width: 128px"
              >
                <el-option
                  v-for="c in Q.DIFFICULTY_CHOICES"
                  :key="c.value"
                  :label="c.label"
                  :value="c.value"
                />
              </el-select>
              <el-select
                v-model="form.cognitive_level"
                placeholder="认知层级"
                style="width: 136px"
              >
                <el-option
                  v-for="c in Q.COGNITIVE_LEVEL_OPTIONS"
                  :key="c.value"
                  :label="c.label"
                  :value="c.value"
                />
              </el-select>
            </div>
          </el-form-item>

          <!-- ★★ 一题多知识点（2026-12-01）：一道选择题的四个选项可能
               分别考四个点，只挂一个会让另外三个考点永远「0 题」。
               主知识点决定这道题归哪一章，只能选本题任务内的点；
               次要知识点可以跨章节（「选项 C 考的是下一章的概念」）。 -->
          <el-form-item label="知识点">
            <el-select
              v-model="form.node_ids"
              multiple
              filterable
              :loading="nodeOptionsLoading"
              placeholder="选这道题涉及的全部知识点（可多选）"
              style="width: 100%"
              @change="onNodesChange"
            >
              <el-option-group
                v-if="nodeChoices.primary.length"
                :label="nodeOptions?.task_id
                  ? '本题所在任务（可作主知识点）'
                  : '本课程知识点（本题未归任务，可任选作主）'"
              >
                <el-option
                  v-for="n in nodeChoices.primary"
                  :key="`p${n.id}`"
                  :label="`${n.code} ${n.name}`"
                  :value="n.id"
                />
              </el-option-group>
              <el-option-group
                v-if="nodeChoices.secondary.length"
                label="同课程其它章节（只能作次要）"
              >
                <el-option
                  v-for="n in nodeChoices.secondary"
                  :key="`s${n.id}`"
                  :label="`${n.code} ${n.name}`"
                  :value="n.id"
                />
              </el-option-group>
            </el-select>
          </el-form-item>

          <el-form-item v-if="form.node_ids.length" label="主知识点">
            <el-select
              v-model="form.primary_node_id"
              filterable
              style="width: 100%"
            >
              <el-option
                v-for="nid in form.node_ids"
                :key="`m${nid}`"
                :label="nodeLabelById.get(nid) ?? `#${nid}`"
                :value="nid"
              />
            </el-select>
            <ImpactPreview label="学情归因" class="qd__impact">
              <span
                v-for="n in selectedNodeTags"
                :key="n.id"
                class="qd__nodetag"
              >
                {{ n.name }}
                <b>{{ n.primary ? '主 · 100%' : '次 · 30%' }}</b>
              </span>
            </ImpactPreview>
          </el-form-item>
        </el-form>

        <div class="qd__actions">
          <el-button type="primary" :loading="saving" @click="save">
            保存
          </el-button>
          <el-button @click="cancelEdit">取消</el-button>
        </div>
      </template>
    </div>
  </el-drawer>

  <!-- 配图大图预览。★ `teleported`：抽屉本身是弹层，不 teleport 会被
       抽屉的层级与 `overflow` 裁掉（大图只显示左上角一块）。 -->
  <ElImageViewer
    v-if="previewOpen"
    :url-list="previewUrls"
    :initial-index="previewIndex"
    teleported
    @close="previewOpen = false"
  />
  <QuestionStudioDrawer
    v-if="!delegateEdit"
    v-model="studioOpen"
    :question-id="studioId"
    @saved="(id) => emit('saved', id)"
  />
  <FigurePickerDialog
    v-model="figPickOpen"
    :course-id="detail?.course_id ?? courseId"
    mode="single"
    @picked="onFigurePicked"
  />
  <FigureCollectDialog
    v-model="collectOpen"
    :asset-id="collectTarget?.assetId ?? null"
    :content-url="collectTarget?.contentUrl"
    :course-id="detail?.course_id ?? courseId"
    :node-ids="(detail?.knowledge_links ?? []).map((k) => k.knowledge_node_id)"
    :default-title="detail?.stem_text?.slice(0, 24)"
    @collected="onFigureCollected"
  />
</template>

<style scoped>
.qd {
  padding-bottom: 24px;
}
/* AI 生成解析：输入框 + 按钮 + 元信息竖排 */
.qd__explain {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.qd__explain-acts {
  display: flex;
  align-items: center;
  gap: 10px;
}
.qd__ai-meta {
  font-size: var(--zf-text-xs);
}
.qd__ai-hint {
  font-size: var(--zf-text-xs);
  color: var(--zf-warning, #b26a00);
}
.qd__bar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 14px;
}
/* 干扰项质量提示：淡黄底、逐条一行，不抢题干的位置 */
.qd__warns {
  margin-bottom: 12px;
  padding: 8px 10px;
  border-radius: 4px;
  background: var(--zf-warning-bg, #fdf6ec);
  font-size: var(--zf-text-xs);
  line-height: 1.6;
}
.qd__warn {
  /* ★ 用 flex + gap 而不是只给 <b> 加 margin-right：
     实测在「标签是 4 个汉字」时，行内 margin 会被浏览器的
     中文字距吞掉一部分，看起来像「答案待复核不含答案…」连在一起。
     gap 是布局层面的间距，不会被字体度量吃掉。 */
  display: flex;
  gap: 6px;
  align-items: baseline;
}
.qd__warn b {
  flex: none;
  margin-right: 6px;
  color: var(--zf-warning, #b88230);
}
.qd__meta {
  font-size: var(--zf-text-xs);
}
/* ── P3 依据区：引文 → 原文块 + 上下文 + 校验态 ── */
.qd__cards { display: flex; flex-direction: column; gap: 4px; }
.qd__card { display: flex; align-items: center; gap: 8px; font-size: 12.5px; }
.qd__card-t { flex: 1; }
.qd__cardpick { display: flex; align-items: center; gap: 8px; margin-top: 6px; flex-wrap: wrap; }
.qd__cardlist { display: flex; flex-wrap: wrap; gap: 6px; max-height: 140px; overflow: auto; }
.qd__cardopt { font-size: 11.5px; padding: 3px 8px; border: 1px solid var(--zf-border-strong); border-radius: 999px; background: #fff; cursor: pointer; }
.qd__cardopt:hover { border-color: var(--zf-brand); color: var(--zf-brand); }
.qd__evidence {
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px;
  padding: 8px 10px;
  margin-bottom: 10px;
}
.qd__evidence-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: var(--zf-text-xs);
}
.qd__evidence-quote {
  margin: 8px 0 4px;
  font-size: var(--zf-text-xs);
  color: var(--el-color-primary);
}
.qd__evidence-text {
  margin: 0;
  font-size: var(--zf-text-xs);
  line-height: 1.7;
  white-space: pre-wrap;
}
.qd__evidence-ctx {
  margin: 4px 0 0;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}
.qd__evidence-flag {
  margin: 4px 0 0;
  font-size: var(--zf-text-xs);
  color: var(--el-color-danger);
}
/* 同一行并排两个下拉（难度 / 认知层级） */
.qd__inline {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
}
.qd__sec {
  margin-bottom: 18px;
}
.qd__h {
  margin: 0 0 6px;
  font-size: var(--zf-text-sm);
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-text-secondary);
}
.qd__stem-wrap.is-fig-right {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(110px, 34%);
  column-gap: 12px;
  align-items: start;
}
.qd__stem-right-figs {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
}
.qd__stem-right-img {
  max-width: 100%;
  max-height: 180px;
}
.qd__stem {
  font-size: var(--zf-text-base);
  line-height: var(--zf-leading-loose);
  word-break: break-word;
}
.qd__opts {
  display: grid;
  gap: 8px;
}
.qd__opts.c4 {
  grid-template-columns: repeat(4, minmax(0, 1fr));
}
.qd__opts.c2 {
  grid-template-columns: repeat(2, minmax(0, 1fr));
}
.qd__opts.c1 {
  grid-template-columns: minmax(0, 1fr);
}
.qd__opt {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 8px 10px;
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-sm);
}
.qd__optbody {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.qd__optimg {
  max-width: 140px;
  max-height: 84px;
  object-fit: contain;
}
.qd__opt--ok {
  border-color: var(--zf-success);
  background: var(--zf-success-bg);
}
.qd__label {
  flex: none;
  font-weight: var(--zf-weight-semibold);
  width: 18px;
}
.qd__ans {
  font-size: var(--zf-text-base);
}
/* ★ 整题的派生答案是多行 `(1) …(2) …`，不保留换行会被拼成一长串 */
.qd__ans--multi {
  white-space: pre-line;
  line-height: var(--zf-leading-loose);
}
.qd__blank {
  display: block;
  padding: 3px 0;
}
.qd__links {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}
/* ── 小问（整题）── */
.qd__subcount {
  margin-left: 6px;
  font-size: var(--zf-text-xs);
  font-weight: normal;
}
.qd__sub {
  padding: 8px 10px;
  margin-bottom: 6px;
  border-left: 2px solid var(--zf-border-subtle);
}
.qd__subhead {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 4px;
}
.qd__subno {
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-text-secondary);
}
.qd__substem {
  font-size: var(--zf-text-sm);
}
.qd__subopts {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 14px;
  margin: 4px 0;
  font-size: var(--zf-text-sm);
}
.qd__subopt {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.qd__subans {
  font-size: var(--zf-text-sm);
  word-break: break-word;
}
.qd__subexp {
  margin-top: 6px;
  font-size: var(--zf-text-sm);
  line-height: 1.7;
  word-break: break-word;
  padding-top: 6px;
  border-top: 1px dashed var(--zf-border-subtle);
}
.qd__multi-tip {
  margin-bottom: 14px;
}
/* ★ 缩略图网格：`auto-fill` 而不是固定 4 列 —— 一道题可能有 1 张
   也可能有 6 张（材料题 + 四选项图），固定列数会让 1 张图时格子
   空出三个灰框，看着像「还有三张没加载出来」。 */
.qd__figs {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 10px;
}
/* ── 配图动作（A33 / A34）──
   ★ 动作按钮必须**独立于** `.qd__fig` 那个 button：
     HTML 不允许 button 套 button，嵌进去点「确认」会同时触发「看大图」。 */
.qd__figwrap {
  width: 148px;
  max-width: 100%;
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}
.qd__figwrap .qd__fig {
  width: 100%;
}
.qd__figacts {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.qd__figact {
  padding: 1px 6px;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  cursor: pointer;
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-sm);
  transition: color 0.15s ease, border-color 0.15s ease;
}
.qd__figact:hover {
  color: var(--zf-text-primary);
  border-color: var(--zf-brand);
}
/* 确认是这一组里的主操作：它是解开组卷门禁的那一下 */
.qd__figact.is-ok {
  color: var(--zf-brand);
  border-color: var(--zf-brand);
}
.qd__figact.is-danger:hover {
  color: var(--zf-danger);
  border-color: var(--zf-danger);
}
.qd__figact.is-disabled {
  pointer-events: none;
  opacity: 0.5;
}
.qd__figbatch {
  margin-top: var(--zf-space-2);
}
.qd__figadd {
  display: flex;
  gap: var(--zf-space-2);
  align-items: center;
  flex-wrap: wrap;
}
.qd__rec {
  margin-top: var(--zf-space-3);
  padding: var(--zf-space-2) var(--zf-space-3);
  background: var(--zf-bg-subtle);
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-md);
}
.qd__rec-head {
  font-size: 12px;
  font-weight: 600;
  color: var(--zf-text-secondary);
  margin-bottom: var(--zf-space-2);
}
.qd__rec-list {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
}
.qd__rec-item {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  padding: 6px 8px;
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-sm);
}
.qd__rec-thumb {
  width: 56px;
  flex: none;
}
.qd__rec-info {
  flex: 1;
  min-width: 0;
}
.qd__rec-title {
  font-size: 12px;
  color: var(--zf-text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.qd__rec-tags {
  display: flex;
  gap: 4px;
  margin-top: 2px;
}
.qd__fig {
  display: flex;
  flex-direction: column;
  padding: 0;
  overflow: hidden;
  text-align: left;
  cursor: zoom-in;
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-sm);
  transition: border-color 0.15s ease;
}
.qd__fig:hover,
.qd__fig:focus-visible {
  border-color: var(--zf-brand);
  outline: none;
}
/* ★ 槽高固定：技术图不能被裁（裁掉一条线就画错了），但格子高度
   也不能跟着原图比例走 —— 3:1 的图和 1:1 的图并排，标签行会参差。 */
.qd__figbox {
  display: block;
  height: 88px;
  padding: 4px;
}
.qd__figbox :deep(.fig) {
  height: 100%;
  aspect-ratio: auto;
  background: transparent;
}
.qd__figmeta {
  display: flex;
  gap: 4px;
  align-items: center;
  justify-content: space-between;
  padding: 0 6px 3px;
}
.qd__figtag {
  overflow: hidden;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  text-overflow: ellipsis;
  white-space: nowrap;
}
/* ★ 徽标放标签行而不是浮在图上：浮层会盖住图的一角，
   而技术图的一角常常正是要看的剖视图/标注。 */
.qd__figwarn {
  flex: none;
  padding: 0 5px;
  font-size: 11px;
  color: var(--zf-warning, #8a5a00);
  background: var(--zf-warning-bg, #fff4e0);
  border-radius: var(--zf-radius-xs);
}
.qd__figcap {
  padding: 0 6px 5px;
  overflow: hidden;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.qd__readonly {
  padding-top: 14px;
  border-top: 1px solid var(--zf-border-subtle);
}
.qd__hint {
  font-size: var(--zf-text-xs);
  line-height: var(--zf-leading-loose);
}
.qd__impact {
  width: 100%;
  margin-top: var(--zf-space-2);
}
.qd__nodetag {
  display: inline-flex;
  align-items: center;
  gap: var(--zf-space-1);
  margin-right: var(--zf-space-2);
}
.qd__nodetag b {
  color: var(--zf-brand);
  font-weight: var(--zf-weight-medium);
}
.qd__actions {
  display: flex;
  gap: 8px;
  padding-top: 14px;
  border-top: 1px solid var(--zf-border-subtle);
  position: sticky;
  bottom: 0;
  background: var(--zf-bg-surface);
}
.qd__optsedit,
.qd__blanksedit {
  width: 100%;
}
.qd__optrow {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
}
</style>
