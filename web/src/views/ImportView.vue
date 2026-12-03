<script setup lang="ts">
/**
 * 试卷导入向导（`ingest`）。
 *
 * ★★ 三句话说明这页为什么长这样：
 *
 *   1. **必须先选任务**。`task` 是组卷取数的最小粒度，导入的题没有任务
 *      就再也抽不到 —— 那种失效是静默的，比报错更糟。
 *   2. **逐题确认后才入库**。后端只处理 `CONFIRMED`/`EDITED`，
 *      未确认的题会以「未确认」被跳过并列出来。
 *   3. **结果分三桶**：入库 / 跳过（重复或未确认）/ 失败（结构不合法）。
 *      把跳过混进入库，老师会以为导进来了，其实没有。
 *
 * ★ 校对页只让改**会影响判分与组卷**的字段：题干、选项、答案、解析、题型、
 *   知识点。导入批次的原始识别结果（页码、告警）保留展示，便于回看原卷。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import type { UploadFile } from 'element-plus'

import * as I from '@/api/ingest'
import type { IngestBatch, IngestItem, IngestApplyResult } from '@/api/ingest'
import type { BulkAction, BulkAIResult, SubQuestion } from '@/api/ingest'
import { ApiError } from '@/api/http'
import * as KM from '@/api/knowledgeMark'
import { listCourses } from '@/api/knowledge'
import type { KnowledgeNodeRow } from '@/api/knowledge'
import { groupWarnings, parseWarning, parseWarnings } from '@/constants/ingestWarnings'
import type { ParsedWarning, WarningGroup } from '@/constants/ingestWarnings'
import ManualCropDialog from '@/components/ingest/ManualCropDialog.vue'
import ResegmentDialog from '@/components/ingest/ResegmentDialog.vue'
// ★ 5.2：原题预览浮窗。**不是弹窗** —— 遮罩会挡住编辑区，而它的全部意义
//   就是「一边看原图一边改字」。见组件头部说明。
import OriginPreviewPanel from '@/components/ingest/OriginPreviewPanel.vue'
import OptionSplitDialog from '@/components/ingest/OptionSplitDialog.vue'
import FigureCropDialog from '@/components/ingest/FigureCropDialog.vue'
import ShareFigureDialog from '@/components/ingest/ShareFigureDialog.vue'
import SymbolDictCard from '@/components/ingest/SymbolDictCard.vue'
import SubQuestionList from '@/components/ingest/SubQuestionList.vue'
// 卷面预览（2026-11-10 · 需求 6）：左侧栏的第二种显示模式 + 放大窗共用这一个组件。
// ★ 它按「打印卷面的排版规则」渲染，不是后端 layout 引擎的结果 —— 理由见组件头部。
import PaperSheetPreview from '@/components/ingest/PaperSheetPreview.vue'
// D2/D3（2026-11-03）：题干 / 答案 / 解析统一走新建题目那套输入组件，
// 公式工具条整页只挂一条（接入范式照抄 QuestionCreateDrawer.vue）。
// ★ 不新写插入逻辑：MathInput 在 focus 时自己注册到 utils/mathInsert 的
//   活动目标表，MathToolbar 通过同一张表找到光标所在输入框。
import MathInput from '@/components/MathInput.vue'
// ★ 第十一轮：左侧列表的题干预览也要渲染公式（原来是 `$…$` 原文）。
//   全站唯一富文本出口就是 MathText，不在这里自己写 v-html。
import MathText from '@/components/MathText.vue'
import { containsMath, truncateMath } from '@/utils/math'
// ★ 2026-11-10 需求 3：工具条从「粘性顶栏」改成「跟着聚焦输入框走的浮层」。
//   原来的 `.imp__mathbar { position: sticky; top: 0 }` 会压住下方正在编辑的
//   文本框（老师原话「漂浮在页面上方，对下方内容造成遮挡」）。
import MathPad from '@/components/ingest/MathPad.vue'
import { figureAttachLabel } from '@/utils/figureLabel'
import { joinAccepted, splitAccepted } from '@/utils/fillBlank'
import { subAnswerText } from '@/utils/subAnswer'
import EmptyState from '@/components/ui/EmptyState.vue'

const file = ref<File | null>(null)

function onPickMainFile(uploadFile: UploadFile): void {
  if (uploadFile.raw) file.value = uploadFile.raw
}
/**
 * 参考答案文件（可选，2026-11-09）。
 * ★ 不选时 `uploadPaper()` 不会带 `answer_file` 这个键 —— 后端按
 *   「没有这个键」判「这次没有答案册」，按空文件判「传错了」。
 */
const answerFile = ref<File | null>(null)

function onPickAnswerFile(uploadFile: UploadFile): void {
  if (uploadFile.raw) answerFile.value = uploadFile.raw
}
/**
 * 选中的是不是 Word。
 *
 * ★ 2026-11-16：Word 不再「只读文字」，后端会**先转成 PDF 排版**再切题
 *   （`docx_convert`）—— 内嵌图片、选项图、框选裁题全靠那一次转换。
 *   代价是抽取阶段多等 10–30 秒（调 Word/LibreOffice 排版，黑盒无进度）。
 *   必须在上传前就说明，否则老师看到「读取文件」停半分钟会以为卡死、刷新重传，
 *   于是库里多出两个批次而不知哪个有效。
 * ★ `.doc`（老二进制格式）同样能转，所以这里两个扩展名都算 Word。
 */
const isWordFile = computed(
  () => !!file.value && /\.docx?$/i.test(file.value.name))
const uploading = ref(false)
const applying = ref(false)
const batch = ref<IngestBatch | null>(null)
const items = ref<IngestItem[]>([])
const result = ref<IngestApplyResult | null>(null)
const explainMissing = ref(true)

/**
 * AI 介入范围（2026-10-17 需求方口径，2026-11-06 调整默认值）：
 * ★ 默认勾「辅助识别 + 推荐知识点 + 推荐难度」—— 老师提的第 7 项就是
 *   「导入时根据整道题自动匹配知识点和推荐难度」，默认不勾等于没做。
 * ★ 「生成解析 / 生成答案」仍要老师显式勾：这两个直接决定题目对错，
 *   而且答案建议是风险最高的一项。AI 产物一律标「AI 建议」。
 */
const aiScope = ref<I.AiScope[]>(['assist', 'node', 'difficulty'])
const AI_SCOPE_OPTIONS: Array<{ value: I.AiScope; label: string }> = [
  { value: 'assist', label: 'AI 兜底切题' },
  { value: 'explain', label: '生成解析' },
  { value: 'answer', label: '建议答案 · 必核对' },
  { value: 'node', label: '推荐知识点' },
  { value: 'difficulty', label: '推荐难度' },
]

/**
 * 科目范围（2026-11-15 起是**多选**）。
 *
 * ★★ 为什么不再是「当前课程」单值：一份跨科目的综合卷（机械基础 + 零件
 *   测量）本来就是常见场景，而 AI 推荐知识点只能在一个批次的一个范围里找。
 *   单值时上传页只能传「列表第一门」—— `Course.Meta.ordering` 是
 *   `["sort_order","id"]`，两门课都是 0 分，于是**永远是机械基础**。
 *   实测批次 10033 的卷子是《零件测量》，27 题里 22 题拿不到知识点。
 *
 * ★★ `uploadCourseIds` 与 `scopeCourseIds` 是**两个不同的东西**，不要合并：
 *   · `uploadCourseIds` —— 上传卡片上选的，只用于**下一次上传**；
 *   · `scopeCourseIds`  —— 当前批次的范围，从批次带下来，决定校对页
 *     知识点下拉拉哪几门课。
 *   合成一个的话，打开旧批次会把上传框的选项覆盖成那批的范围，
 *   下一次上传就悄悄沿用了上一批的科目 —— 界面上看不出。
 */
const courses = ref<Array<{ id: number; name: string; code: string }>>([])
/** 上传卡片：科目多选。`[]` = 全部科目（默认，也是「不选」的语义） */
const uploadCourseIds = ref<number[]>([])
/** 当前批次的科目范围。`[]` = 全部科目 */
const scopeCourseIds = ref<number[]>([])
/**
 * 服务端**已确认**的范围（改范围失败时要回滚到它）。
 *
 * ★ 为什么不能拿 `scopeCourseIds` 自己当"上一次"：`el-select` 的 `v-model`
 *   在 `change` 事件之前就已经改好了，失败时若无处回滚，界面会一直显示
 *   一个**库里并不存在**的范围 —— 而知识点下拉还按它取候选，
 *   于是老师看到「范围是 A+B，候选却按 B 算」。
 */
const scopeSaved = ref<number[]>([])
/** 改范围请求在途（避免连点两次互相覆盖） */
const scopeSaving = ref(false)
const nodesLoading = ref(false)

/** 当前课程的知识点（含所属任务名）—— 审核时逐题选，不预先选任务 */
const nodes = ref<KnowledgeNodeRow[]>([])

/** 选项行（每题一组，A/B/C/D 各一行） */
const optRows = ref<Record<number, Array<{ label: string; text: string }>>>({})
/** 每题保存中标记 */
const saving = ref<Record<number, boolean>>({})
/**
 * 配图预览的 object URL。
 *
 * ★★ 键里带 `asset_id`，**不只用下标**（B2 · 2026-11-03）：
 *   删掉中间一张之后下标整体前移，纯下标缓存会让
 *   「删除后剩下的缩略图」全部错位显示成别的图 ——
 *   不报错，老师只会以为自己删错了。
 */
const figUrls = ref<Record<string, string>>({})
/**
 * 拖拽中的配图（拖到另一题卡片上即改归属）
 */
const draggingFigure = ref<{ itemId: number; index: number } | null>(null)

/**
 * 侧栏「配图与素材」当前显示第几张（2026-11-05）。
 *
 * ★ 之前是**平铺全部**：一张 415pt 宽的图挤在 360px 面板里，旁边再挤三张，
 *   每张都只剩缩略图大小 —— 老师看不清是不是挂错了，而"挂错图"正是
 *   这个页面要解决的第一件事。改成单张完整预览 + 缩略图切换。
 * ★ 存下标而不是 asset_id：删除/重排之后 id 可能不在列表里，
 *   下标每次渲染时按当前长度夹一次，越界自然回落（见 `figIndex`）。
 */
const detailFigIndex = ref(0)
/** 配图「指定题目」下拉的目标题号（key = `${itemId}:${index}`） */
/** 配图挂载点（题干/材料/选项 A–D） */
const figAttach = ref<Record<string, string>>({})
const movingFigure = ref<Record<string, boolean>>({})

// ── 单题重新框选（第六轮第 7 项）──
//
// ★ 锁定题目 id 而不是存 item 对象，理由与素材抽屉相同：弹窗开着时
//   老师仍可能切题，存对象会跟着 computed 一起变，采纳时写到的就不是
//   打开弹窗时那道题了。
const resegOpen = ref(false)
const resegItemId = ref<number | null>(null)
/** 弹窗里那道题（找不到时返回 null —— 弹窗自己会关） */
const resegItem = computed<IngestItem | null>(() => (
  items.value.find((x) => x.id === resegItemId.value) ?? null
))

function openResegment(it: IngestItem): void {
  resegItemId.value = it.id
  resegOpen.value = true
}

// ── 原题预览浮窗（2026-11-09 · 5.2）──
//
// ★ `open` 放页面级：切下一题时浮窗**不重建**，老师摆好的位置与折叠状态
//   要留着（「对照到一半」的现场比每次都弹回默认位置值钱）。
const originOpen = ref(false)
/**
 * 这批能不能渲染页图（= 导入时源文件留档成功）。
 *
 * ★ 只有 true 时「原题预览」按钮才进 DOM —— 老批次没有源文件，
 *   页图端点会 400，置灰按钮会被当成「功能坏了」（口径①）。
 * ★ 判据取自既有 `GET batches/{id}/pages/`（与「重新切题」弹窗同一来源），
 *   不让前端自己从 `source_type` 猜：能不能重画页图只取决于源文件在不在。
 */
const originRebuildable = ref(false)

/** 这一题有没有可裁的原图区域（页 + 框都要有，缺一不可） */
function originReady(it: IngestItem | null | undefined): boolean {
  if (!it || !originRebuildable.value) return false
  const b = it.bbox_px
  if (!it.page || !Array.isArray(b) || b.length !== 4) return false
  return Math.abs(b[2] - b[0]) > 1 && Math.abs(b[3] - b[1]) > 1
}

async function loadOriginGate(batchId: number): Promise<void> {
  try {
    const res = await I.listPages(batchId)
    originRebuildable.value = res.rebuildable
  } catch {
    // 取不到就按「不可用」处理。后果只有一个：按钮不出现（不阻塞校对），
    // 与老批次的表现一致；页表端点整体不可用时这个页面本来也做不了重切题。
    originRebuildable.value = false
  }
}

/**
 * 采纳重切结果。**这里是唯一写入口** —— 弹窗与浮窗都只出预览。
 *
 * ★★ 键名转换只在这里做一次：后端给的是 `{label, text}`（真题/录入口径），
 *   而 `PATCH /ingest/items/{id}/` 读的是 `{label, content_text}`（题库口径）。
 *   两套混用不会报错，只会让选项**静默变空**（V-78 踩过）。
 * ★ 浮窗的「采纳这一项」也走这里：逐字段采纳只带那一个字段，
 *   `undefined` 的字段由下面的判据跳过，不会把已有内容清掉。
 */
async function applyAdopt(it: IngestItem, res: I.ResegmentAdopt): Promise<void> {
  // ★ 先掐掉待触发的自动保存：它带的是这次写入**之前**的字段值（见
  //   `dropPendingAutoSave`），否则采纳完 800ms 就被旧值盖回去。
  dropPendingAutoSave(it.id)
  const stem = (res.value ?? '').trim()
  const patch: I.ItemPatch = {}
  if (stem) patch.stem_text = stem
  // ★ 题型只在认得出来时写：`NONE` 是「这块不是题目」的标记，
  //   写进去会变成非法题型被后端拒，而那是模型在说「别采纳」。
  const QTYPES = new Set([
    'SINGLE_CHOICE', 'MULTIPLE_CHOICE', 'TRUE_FALSE', 'FILL_BLANK',
    'SHORT_ANSWER', 'ANALYSIS', 'CALCULATION', 'DRAWING', 'ESSAY',
  ])
  if (res.qtype && QTYPES.has(res.qtype)) patch.qtype = res.qtype
  if (res.options?.length) {
    patch.options = res.options.map((o) => ({
      label: o.label, content_text: o.text,
    }))
  }
  if (res.answer_text) patch.answer_raw = res.answer_text
  if (res.analysis_text) patch.explanation = res.analysis_text

  // ★★ 第十轮：按类别框选时，采纳可能**只**有图片（框了一块「选项图组」，
  //   没框文字）。旧判据是「没有题干就整条拒绝」，那会让老师框了图却什么都不发生。
  const hasPatch = Object.keys(patch).length > 0
  const hasFigures = (res.figures?.length ?? 0) > 0
  if (!hasPatch && !hasFigures) {
    ElMessage.warning('这块没识别出可写入的内容（请重框，或换个类别再试）')
    return
  }

  try {
    let updated: IngestItem = it
    if (hasPatch) updated = await I.patchItem(it.id, patch)

    // ★ 图片一路：先裁再挂，**先挂后删**在这里不适用（不是替换，是新增）。
    //   挂载点：题干图 → STEM；选项图组 → 按**当前还空着的**选项位顺次填，
    //   与「分割选项」同一套判据（不许按顺序猜字母，占用就跳过）。
    for (const f of res.figures ?? []) {
      if (!f.rects.length) continue
      const crop = await I.cropFiguresBatch(batch.value!.id, {
        page: f.page, rects: f.rects,
      })
      const used = new Set(
        (updated.figures ?? []).map((x) => String(x.attach_point || '')))
      const payload: Array<{
        asset_id: number; attach_point: string
        page: number; rect: number[]
      }> = []
      for (const c of crop.items) {
        let point = 'STEM'
        if (f.attach === 'OPTION_GROUP') {
          const slot = 'ABCDEFGH'.split('')
            .find((c2) => !used.has(`OPTION_${c2}`))
          point = slot ? `OPTION_${slot}` : 'STEM'
        }
        used.add(point)
        payload.push({
          asset_id: c.asset_id, attach_point: point,
          page: f.page, rect: c.rect,
        })
      }
      const r = await I.attachItemFigures(updated.id, {
        figures: payload, replace_index: null,
      })
      updated = r.item
    }

    const i = items.value.findIndex((x) => x.id === it.id)
    if (i >= 0) items.value[i] = updated
    // ★ 写完之后再掐一次：patch 是异步的，期间可能又排进一个定时器
    dropPendingAutoSave(updated.id)
    optRows.value[updated.id] = toRows(updated)
    ans.value[updated.id] = toAns(updated)
    if (hasFigures) void refreshFigurePreview(updated)
    ElMessage.success(`第 ${updated.seq} 题已更新`)
  } catch (e) {
    ElMessage.error(`写入失败：${(e as Error).message}`)
  }
}

/** 「重新切题」弹窗的采纳入口：按弹窗锁定的题目 id 转成一次 `applyAdopt` */
async function onResegmentAdopt(res: I.ResegmentAdopt): Promise<void> {
  const it = items.value.find((x) => x.id === resegItemId.value)
  if (!it) return
  await applyAdopt(it, res)
}

/**
 * 原题预览浮窗的逐项采纳。
 *
 * ★ 复用同一道写入口（`applyAdopt`），不另写一条 PATCH —— 两条写路径
 *   迟早会因为「题型该校验、答案该重解析」这些规则分叉。
 * ★ `applyAdopt` 会把 `items[i]` 换成服务端返回的那份，浮窗的 `props.item`
 *   跟着变，「当前」列自动刷新 —— 不需要在这里额外同步。
 */
async function onOriginAdopt(res: I.ResegmentAdopt): Promise<void> {
  const it = selectedItem.value
  if (!it) return
  await applyAdopt(it, res)
}
/**
 * 正确答案字母，给裁剪弹窗里「哪张是正解」做默认值。
 *
 * ★ 以前读的是素材抽屉里那道题（`managerItem`）；抽屉删掉之后
 *   直接读当前选中题 —— 裁剪弹窗本来也只服务当前这一道。
 */
const cropAnswerLabel = computed(() => {
  const raw = String(selectedItem.value?.answer_raw || '').toUpperCase()
  return raw.match(/[ABCD]/)?.[0] ?? ''
})

/** 素材变更后：**整题**预览缓存作废并重取（下标重排的坑全在这里封死） */
async function refreshFigurePreview(it: IngestItem): Promise<void> {
  for (const k of Object.keys(figUrls.value)) {
    if (k.startsWith(`${it.id}:`)) {
      URL.revokeObjectURL(figUrls.value[k])
      delete figUrls.value[k]
    }
  }
  await syncFigurePreviews(it)
}

/**
 * 自动加载本题所有配图预览（B2）。
 * ★ 不再要老师点「加载第 N 张」—— 那一步没有任何信息量，
 *   只会让「有图」看起来像「没图」。
 */
async function syncFigurePreviews(it: IngestItem): Promise<void> {
  for (const [i] of (it.figures ?? []).entries()) {
    const key = figureKey(it, i)
    if (figUrls.value[key]) continue
    try {
      figUrls.value[key] = await I.fetchFigureBlob(it.id, i)
    } catch {
      /* 单张失败不弹错：图上会显示占位，整块不至于崩 */
    }
  }
}

// ── 手动切题对话框（V-101：自动切题漏掉的题）──
const manualOpen = ref(false)

/**
 * 手动切出一道题之后：**整批重拉**，再选中新题。
 *
 * ★ 不往 `items` 里 push 一条了事：新题的 `warnings`、`overview` 统计、
 *   批次 `counts` 全都变了，只 push 一条会让「全部 N」和左侧列表对不上，
 *   而这种不一致没有任何地方会报错。
 */
async function onManualCreated(item: IngestItem): Promise<void> {
  const id = batch.value?.id
  if (!id) return
  try {
    await openBatch(id)
    const hit = items.value.find((x) => x.id === item.id)
    if (hit) {
      selectedId.value = hit.id
      filterMode.value = 'all'
      mobileDetail.value = true
    }
  } catch (e) {
    ElMessage.error(`刷新题目列表失败：${(e as Error).message}`)
  }
}

// ── 确认页布局状态（只影响展示，不改数据协议）──
const uploadOpen = ref(false)
const selectedId = ref<number | null>(null)
/** 窄屏（≤900px）时在「列表 / 详情」之间切换 */
const mobileDetail = ref(false)
const filterMode = ref<'all' | 'abnormal' | 'pending' | 'confirmed'>('all')
/**
 * 左侧栏的显示模式（2026-11-10 · 需求 6）。
 *
 * `list` = 逐题卡片（勾选 / 状态 / 校验提示，校对时用）；
 * `paper` = **卷面预览**，按打印试卷的格式排一遍，用来看「这批题印出来像不像样」。
 *
 * ★ 两种模式共用 `visibleItems` —— 预览模式必须跟着当前筛选走，
 *   否则「仅看异常」时预览里出现的是全部题，两边数字对不上。
 * ★ 模式存在组件里、不写 localStorage：它是「我现在要看什么」，
 *   不是长期偏好；下次打开批次回到列表模式更不容易迷路。
 */
const listMode = ref<'list' | 'paper'>('list')
/** 放大预览的题（`null` = 没开窗）。只记 id，不复制对象 —— 题对象会随保存变。 */
const sheetPreviewId = ref<number | null>(null)
const sheetPreviewItem = computed<IngestItem | null>(
  () => visibleItems.value.find((x) => x.id === sheetPreviewId.value) ?? null,
)
/** 放大预览窗的开关（可写：`el-dialog` 的 v-model 要 setter） */
const sheetPreviewOpen = computed({
  get: () => sheetPreviewId.value != null,
  set: (v: boolean) => { if (!v) sheetPreviewId.value = null },
})
const jumpSeq = ref<number | null>(null)
const bulkOpen = ref(false)
const bulkQtype = ref('')
const bulkResult = ref('')
const autoSaveTimers: Record<number, number> = {}
const editVersion: Record<number, number> = {}
const savedFlash = ref<Record<number, boolean>>({})

/** 筛选后的题目列表（仅影响展示） */
const visibleItems = computed(() => {
  const list = items.value
  if (filterMode.value === 'abnormal') return list.filter(isAbnormal)
  if (filterMode.value === 'pending') {
    return list.filter((x) => x.status === 'PENDING')
  }
  if (filterMode.value === 'confirmed') {
    return list.filter(
      (x) => x.status === 'CONFIRMED' || x.status === 'EDITED')
  }
  return list
})

const selectedItem = computed<IngestItem | null>(() => {
  const id = selectedId.value
  if (id != null) {
    const hit = items.value.find((x) => x.id === id)
    if (hit) return hit
  }
  return items.value.find((x) => x.kind !== 'group') ?? items.value[0] ?? null
})

const selectedIndex = computed(() =>
  selectedItem.value
    ? visibleItems.value.findIndex((x) => x.id === selectedItem.value!.id)
    : -1,
)

const detailItem = computed<IngestItem>(() => selectedItem.value as IngestItem)

/** 本题配图数（模板与下标夹取共用一处，不各写一遍 `?.length ?? 0`） */
const detailFigCount = computed(() => detailItem.value?.figures?.length ?? 0)

/** 夹过的下标：删图/换题之后不会指到空处 */
const figIndex = computed(() => {
  const n = detailFigCount.value
  return n ? Math.min(Math.max(detailFigIndex.value, 0), n - 1) : 0
})

/** 侧栏主预览当前那张 */
const currentFig = computed(() => detailItem.value?.figures?.[figIndex.value] ?? null)

// ★ 换题回到第 1 张：沿用上一题的下标会「新题的图从第 3 张开始显示」，
//   看起来像少了两张。
watch(() => detailItem.value?.id, () => { detailFigIndex.value = 0 })

/** 详情页「就近校验」列表 */
const detailNotes = computed(() =>
  selectedItem.value ? validationNotes(selectedItem.value) : [])

/**
 * 公式工具条是否展开（2026-11-09 · **有意反转 D3**）。
 *
 * ★★ 反转声明：2026-11-03 的 D3 是「聚焦任一文本框自动展开、失焦收起」。
 *   那个行为有两个真问题：① 老师点进题干只是想改两个字，工具条把首行
 *   顶下去，视线跳一次；② 它没有「关掉」的办法 —— 不用公式的人每次
 *   点输入框都要多看一眼那排按钮。
 *   现在改成**点击开关**：详情头一个按钮，页面级状态、默认关、切题不重置。
 *   ★ 下一个人若要「修回去」，先读上面两行 —— 这不是漏掉的自动展开，
 *     是被需求替换掉的行为（`@focusin/@focusout` 已全部删除，不要再加回来）。
 *
 * ★ `mathInsert` 的活动目标机制**不动**：`MathInput` 聚焦时仍把自己登记进
 *   `utils/mathInsert`，`MathToolbar` 从同一张表取目标 —— 所以开关开着时
 *   工具条插到「最后聚焦的那个框」，不需要把字段传进来。
 * ★ 目标表**不随失焦清空**（见 `mathInsert.ts` 第 19 行那段注释），
 *   于是开关刚打开、还没点任何框时，按钮可能已是可点状态（插到上次那个框）
 *   —— 比置灰更符合「我知道我要往哪写」的预期。
 * ★ 2026-11-10 需求 3：容器换成 `MathPad`（跟随聚焦框浮动、可关闭）。
 *   浮层自带「插入到：题干/选项 A」的提示，正好把上面这条「插到上次那个框」
 *   从**隐含约定**变成**看得见的说明**。
 */
const mathBarOn = ref(false)

function statusType(s: string): 'success' | 'info' | 'danger' | 'warning' {
  if (s === 'CONFIRMED' || s === 'EDITED') return 'success'
  if (s === 'DISCARDED') return 'danger'
  if (s === 'PENDING') return 'info'
  return 'warning'
}

function aiScopeLabel(s: string): string {
  return AI_SCOPE_OPTIONS.find((o) => o.value === s)?.label ?? s
}

function typeLabel(it: IngestItem): string {
  const base = I.QTYPE_LABELS[it.qtype] ?? (it.qtype || '未识别')
  // ★ 整题（2026-11-07）：一道题若干小问，标题必须让人一眼看出「这是整题」
  //   而不是「一道没有答案的分析题」。
  if (it.kind === 'multi') {
    const n = subCount(it)
    return n ? `${base} · ${n} 小问` : `${base} · 整题`
  }
  if (it.kind === 'group') return '共用条件说明'
  return base
}

/** 小问数（`sub_questions` 是唯一事实源，不看 `sub_count`） */
function subCount(it: IngestItem): number {
  return it.sub_questions?.length ?? 0
}

/**
 * 这个小问的答案填了没有。
 *
 * ★ 与后端 `_validate_sub_questions` 同口径（判断布尔、填空 blanks、
 *   选择 value、文字 text、作图允许空），两处不然会出现
 *   「界面说填完了、入库说缺答案」—— 老师只会看到一句「导入失败」。
 */
function hasSubAnswer(s: SubQuestion): boolean {
  const a = (s.answer ?? {}) as {
    value?: unknown; blanks?: unknown[]; text?: unknown
  }
  if (s.qtype === 'TRUE_FALSE') return typeof a.value === 'boolean'
  if (s.qtype === 'FILL_BLANK') {
    return Array.isArray(a.blanks) && a.blanks.length > 0
  }
  if (s.qtype === 'SINGLE_CHOICE' || s.qtype === 'MULTIPLE_CHOICE') {
    return Array.isArray(a.value) ? a.value.length > 0 : Boolean(a.value)
  }
  // 作图题的答案是图，文字可以为空
  if (s.qtype === 'DRAWING') return true
  return Boolean(String(a.text ?? '').trim())
}

/** 判断题/客观题/主观题的答案摘要 */
function answerSummary(it: IngestItem): string {
  if (it.kind === 'group') return '共用条件，不作为题目入库'
  if (it.kind === 'multi') {
    const subs = it.sub_questions ?? []
    if (!subs.length) return '整题没有小问'
    const done = subs.filter((s) => hasSubAnswer(s)).length
    return `小问答案：${done}/${subs.length} 已填`
  }
  const a = it.answer as
    | { value?: string | string[] | boolean; blanks?: unknown[]; text?: string }
    | null
  if (it.qtype === 'TRUE_FALSE') {
    const v = a?.value
    return typeof v === 'boolean' ? `答案：${v ? '正确' : '错误'}` : '答案：未设置'
  }
  if (it.qtype === 'FILL_BLANK') {
    const n = a?.blanks?.length ?? 0
    return n ? `答案：${n} 个空` : '答案：未设置'
  }
  if (SUBJECTIVE_QTYPES.has(it.qtype)) {
    return (a?.text || '').trim() ? '参考答案：已填写' : '参考答案：未填写'
  }
  const v = a?.value
  if (Array.isArray(v)) return v.length ? `答案：${v.join('')}` : '答案：未设置'
  return v ? `答案：${String(v)}` : '答案：未设置'
}

/** 选项摘要：图片型选项单独标出 */
function optionSummary(it: IngestItem): string {
  if (it.kind === 'group') return '共用条件'
  if (it.kind === 'multi') {
    const subs = it.sub_questions ?? []
    const withOpt = subs.filter((s) =>
      s.qtype === 'SINGLE_CHOICE' || s.qtype === 'MULTIPLE_CHOICE'
      || s.qtype === 'TRUE_FALSE').length
    return withOpt ? `小问选项：${withOpt} 问带选项` : '小问均为无选项题型'
  }
  if (SUBJECTIVE_QTYPES.has(it.qtype)) return '无 ABCD 选项'
  if (it.qtype === 'FILL_BLANK') return '无 ABCD 选项'
  const rows = optRows.value[it.id] ?? []
  const filled = rows.filter((r) => r.text.trim()).length
  const imgOpts = (it.figures ?? [])
    .filter((f) => (f.attach_point || '').startsWith('OPTION_'))
    .map((f) => (f.attach_point || '').replace('OPTION_', ''))
  if (imgOpts.length) {
    return `图片选项：${[...new Set(imgOpts)].sort().join('/')}`
  }
  return `选项：${filled} 个`
}

function hasFigure(it: IngestItem): boolean {
  return Boolean(it.figures && it.figures.length)
}

/**
 * 左侧列表的题干预览文本（**不含**渲染）。
 *
 * ★★ 第十一轮：截断从 `slice(0, 92)` 换成 `truncateMath`。
 *   裸 `slice` 会落在 `$\frac{1}{2}$` 中间，拿到 `$\frac{1` ——
 *   定界符不配对，整段退化成字面文本，看起来像「公式没渲染」，
 *   其实是截断的锅。`truncateMath` 会把边界扩到公式末尾。
 */
function stemPreview(it: IngestItem): string {
  const s = (it.stem_text || '').replace(/\s+/g, ' ').trim()
  if (!s) {
    return it.kind === 'group'
      ? '（共用条件，无题干）'
      : '（未识别到题干）'
  }
  return truncateMath(s, 92)
}

/**
 * 这条预览里有没有公式（有才挂 MathText，没有就走纯文本）。
 *
 * ★ 判据用**截断后**的文本：公式若落在 92 字之后，列表里本来就不显示它，
 *   这时还挂一个 KaTeX 组件就是白花一次渲染（50 题一屏就是 50 次）。
 */
function stemHasMath(it: IngestItem): boolean {
  return containsMath(stemPreview(it))
}

function noteTone(n: ParsedWarning): 'ok' | 'warn' | 'danger' {
  return n.tone
}

/** 拼一条本地提示（非后端 code 产生的，如「图片已人工调整」） */
function note(
  text: string,
  tone: ParsedWarning['tone'] = 'warn',
  code = '',
  detail = '',
): ParsedWarning {
  return { code, detail, text, tone, known: true }
}

/**
 * tooltip：原码与诊断信息。
 *
 * ★ 未登记的 code **必须**能查到原码 —— 界面上换成兜底文案是为了不糊老师脸，
 *   不是把信息删掉。排障时鼠标一放就能看到是哪条。
 */
function noteTitle(n: ParsedWarning): string {
  if (!n.code) return ''
  return n.detail ? `${n.code}：${n.detail}` : n.code
}

/**
 * 就近展示的校验/提示（异常 + 正向识别结果）。
 *
 * ★★ 返回**结构化对象**而不是字符串（2026-10-31 验收）：
 *   ① 后端只产 `CODE: 诊断信息`，中文一律查 `@/constants/ingestWarnings`；
 *   ② 语气（红/黄/绿）跟着 code 走，不再靠「文案里有没有『未』『待确认』」
 *      去猜 —— 那种写法改一个字颜色就掉，而且猜不出来；
 *   ③ 未登记的 code 显示兜底文案，原码进 `title` 与日志，不裸给老师看。
 */
function validationNotes(it: IngestItem): ParsedWarning[] {
  const out: ParsedWarning[] = []
  if (it.kind === 'group') {
    out.push(note('共用条件说明：不作为题目入库', 'ok'))
    return out
  }
  if (!it.qtype) out.push(note('题型未识别，请选择题型', 'warn'))
  if (it.kind === 'multi') {
    const subs = it.sub_questions ?? []
    if (!subs.length) {
      out.push(note('整题里没有小问，切题异常，请重新切题', 'danger'))
    } else {
      const missing = subs.filter((s) => !hasSubAnswer(s)).map((s) => s.no)
      if (missing.length) {
        out.push(note(
          `第 ${missing.join('、')} 问缺答案，整题入库会被拒`, 'warn'))
      }
    }
  }
  const optionFigs = (it.figures ?? [])
    .filter((f) => (f.attach_point || '').startsWith('OPTION_'))
  if (optionFigs.length) {
    const labels = [...new Set(optionFigs.map(
      (f) => (f.attach_point || '').replace('OPTION_', '')))].sort()
    out.push(note(`第 ${it.seq} 题选项图为图片（${labels.join('/')}）`, 'ok'))
  }
  const uncertain = (it.figures ?? []).filter(
    (f) => f.binding_method === 'SEQUENCE'
      || (f.binding_confidence != null && f.binding_confidence < 0.8),
  )
  if (uncertain.length) {
    out.push(note(`第 ${it.seq} 题图片归属待确认（按空间位置推测）`, 'warn'))
  }
  if (it.figures?.some((f) => f.manual)) out.push(note('图片已人工调整', 'ok'))
  // ★ P8/P9（2026-11-02）：「AI 建议」面板删了，它的 value 并到这里。
  //   只给**一条**汇总 —— 拆成三条会让「校验与提示」变成 AI 输出清单，
  //   而老师在这一栏读的是「哪里有问题、要不要处理」。
  //
  // ★★ 2026-11-02 真机截到的：「AI 建议: 答案 undefined · 难度 2」。
  //   原因是 `sug.answer` 这个键**存在**、但 `value` 是 `null`/`undefined`
  //   （AI 跑过但没给出答案建议）。`String(undefined)` 渲染成字面量
  //   "undefined" —— 老师看到的是一个不存在的答案。
  //   判据：值判空就**不显示这一项**（「没给建议」不是「给了个叫 undefined 的」）；
  //   三项都空就不出这条汇总，也不留一个空壳。
  const sug = it.ai_suggestions ?? {}
  const sugText = (k: string): string => {
    const box = sug[k] as { value?: unknown } | undefined
    const v = box && typeof box === 'object' ? box.value : box
    if (v === null || v === undefined || v === '') return ''
    return String(v)
  }
  const sugBits: string[] = []
  const sugAnswer = sugText('answer')
  const sugNode = sugText('node')
  const sugDiff = sugText('difficulty')
  if (sugAnswer) sugBits.push(`答案 ${sugAnswer}`)
  if (sugNode) sugBits.push(`知识点 #${sugNode}`)
  if (sugDiff) sugBits.push(`难度 ${sugDiff}`)
  if (sugBits.length) {
    out.push(note(`AI 建议：${sugBits.join(' · ')}`, 'ok'))
  }
  out.push(...parseWarnings(it.warnings ?? []))
  if (!it.node_id || it.difficulty == null) {
    out.push(note('确认前需选择知识点与难度', 'danger'))
  }
  // 同一条提示不重复（后端多个字段可能各写一次）
  const seen = new Set<string>()
  return out.filter((n) => {
    if (seen.has(n.text)) return false
    seen.add(n.text)
    return true
  })
}

/**
 * 批次头告警条的条目。
 *
 * ★★ 这里原来直接渲染后端原串（`{{ w.slice(0, 64) }}`），于是老师看到的是
 *   一排 `QUESTION_COUNT_MISMATCH` 小圆片 —— 与 V-102 修好之前的题目级告警
 *   一样是裸代码。题目级改了、批次头漏了，因为 W06 的判据只拦 `{{ w }}`
 *   这一种写法，`{{ w.slice(...) }}` 从它旁边走过去了。
 *   判据后来改成「批次头必须走 parseWarnings」，见 W07。
 */
const batchNotes = computed<ParsedWarning[]>(() =>
  parseWarnings(batch.value?.warnings ?? []))

/**
 * 批次头告警**按同一句话归并**（D2）。
 *
 * ★ 修前是 `batchNotes.slice(0, 4)` + 「+N 条」：一个 43 题的批次能挤进
 *   53 条，其中 49 条是逐题的，全映射不到 → 四个圆片都是
 *   「有一条提示未能显示说明 ×4」，等于什么都没说。
 *   后端已改成只回批次级/页级（`quality.top_level_issues`），
 *   这里再按句子归并，剩下的每一条都能读出「要回去核什么」。
 */
const groupedBatchNotes = computed<WarningGroup[]>(() =>
  groupWarnings(batchNotes.value))

/**
 * 折叠区开合。
 *
 * ★ 不写 localStorage（需求 4）：老师上次展开了、这次进来是收起的，
 *   比「永远展开」更让人困惑 —— 状态不一致本身就是一句谎。
 * ★ D4 第 1 小条：`.imp__batchwarn` 删除后，折叠区只剩「符号 + 题型分布」，
 *   不再承载告警；`locateWarning` 的跳转能力已迁到侧栏「校验与提示」。
 */
const ctxOpen = ref(false)

/**
 * 折叠按钮有没有东西可折。
 *
 * ★ D4 改：原判据是「有批次告警或异常题」，但告警 chip 已搬到侧栏，
 *   这里再写「异常 N 道」而展开后看不到告警，等于指了个空。
 *   现在只看题型分布本身有没有内容。
 * ★ 没有时 `.imp__ctxtoggle` **不渲染**（`v-if`，不是 `v-show`）。
 * ★ 注意折叠的只是摘要行与折叠区，`.imp__ctxbar` 本身常驻 ——
 *   「确认导入」是主操作，必须在任何滚动位置一级可见。
 */
const ctxHasHints = computed(() => overview.value.typeMap.length > 0)

/** 折叠按钮文案：是「题型分布」这一行本身的标签，不再冒充告警摘要 */
const ctxSummary = computed(() => '题型分布')

/** 原码进 tooltip：不删信息，但不当主文案 */
function batchNoteTitle(n: ParsedWarning | WarningGroup): string {
  const details = (n as WarningGroup).details
  if (details?.length) {
    const head = details.slice(0, 5).join('；')
    const more = details.length > 5 ? `；…共 ${details.length} 处` : ''
    return `${n.code}：${head}${more}`
  }
  return n.detail ? `${n.code}：${n.detail}` : n.code
}

/**
 * 整题里每问的完成情况（列表行上的小问 chip 用它）。
 * ★ 只读 `sub_questions`：`sub_count` 是筛选用的冗余列，展示一律以 JSON 为准。
 */
function subChips(it: IngestItem): Array<{
  no: number; done: boolean; label: string
}> {
  return (it.sub_questions ?? []).map((s) => ({
    no: s.no,
    done: hasSubAnswer(s),
    label: `(${s.no})`,
  }))
}

/** 异常判定：只影响「仅看异常项」筛选与标记，不改数据 */
function isAbnormal(it: IngestItem): boolean {
  if (it.kind === 'group') return false
  if (!it.qtype) return true
  // ★ 答案册与卷面给出**两个不同的答案**：这是必须人工裁决的异常，
  //   和「没答案」不是一回事 —— 后端已把两边值都留着，这里只负责筛出来。
  if (it.answer_file?.conflict) return true
  if (it.figures?.some(
    (f) => f.binding_method === 'SEQUENCE'
      || (f.binding_confidence != null && f.binding_confidence < 0.8),
  )) return true
  return it.warnings.some((w) =>
    w.startsWith('OPTIONS_MISSING')
    || w.startsWith('ANSWER_MISSING')
    || w.startsWith('NO_ANSWER')
    || w.startsWith('TYPE_INFERRED')
    || w.startsWith('SEGMENT_UNCERTAIN')
    || w.startsWith('FIGURE_')
    || /^AI_.*UNAVAILABLE/.test(w))
}

// ══════════════════════════════════════════════════════════════
//  答案文件匹配（2026-11-09）
// ══════════════════════════════════════════════════════════════
//
// ★★ `answer_match` 为 `null` = 这个批次**没传过**答案文件 ——
//   整条汇总行不渲染。渲染成「0/25」会让老师以为答案一条都没配上，
//   然后去查一份根本不存在的册子（「不渲染 ≠ 渲染 0」）。

/** 答案匹配报告（`null` = 没传答案文件） */
const answerMatch = computed(() => batch.value?.answer_match ?? null)

/** 汇总行文案：只拼**非零**的部分，不印一堆 `· 0` */
const answerMatchText = computed(() => {
  const a = answerMatch.value
  if (!a) return ''
  if (a.error) return `答案文件不可用：${a.error.detail}`
  const bits: string[] = [`答案匹配 ${a.matched ?? 0}/${a.items_total ?? 0}`]
  if (a.missing?.length) bits.push(`缺 ${a.missing.length}`)
  if (a.unmatched_total) bits.push(`多 ${a.unmatched_total}`)
  if (a.conflict_count) bits.push(`冲突 ${a.conflict_count}`)
  // ★ 「按顺序贴」必须露出来：那不是匹配上的，是猜上的
  if (a.aligned_by_order) bits.push(`按顺序 ${a.aligned_by_order}`)
  return bits.join(' · ')
})

/** 明细（缺的题号 / 多的条目 / 解析不出的行），给 popover 用 */
const answerMatchDetail = computed(() => {
  const a = answerMatch.value
  if (!a || a.error) return []
  const rows: string[] = []
  if (a.missing?.length) {
    rows.push(`切题有、册里无：第 ${a.missing.slice(0, 20).join('、')} 题`
      + (a.missing.length > 20 ? ` …共 ${a.missing.length} 题` : ''))
  }
  if (a.unmatched_total) {
    const head = (a.unmatched ?? []).slice(0, 10)
      .map((u) => `${u.section ? `${u.section} ` : ''}第${u.orig_no}题`
        + (u.note === 'MULTI_NOT_SPLIT' ? '（小问结构，未拆）' : ''))
    rows.push(`册里有、切题无：${head.join('；')}`
      + ((a.unmatched_total ?? 0) > head.length
        ? ` …共 ${a.unmatched_total} 条` : ''))
  }
  if (a.parse_errors_total) {
    const head = (a.parse_errors ?? []).slice(0, 5)
      .map((e) => `第${e.line}行「${e.text}」${e.reason}`)
    rows.push(`没解析出题号 ${a.parse_errors_total} 行：${head.join('；')}`)
  }
  if (a.skipped_multi?.length) {
    rows.push(`小问结构未拆 ${a.skipped_multi.length} 题`
      + '（需逐问填，本轮不自动拆）')
  }
  return rows
})

/** 答案来源徽标。`PAPER` / 空 不挂徽标 —— 卷面自带是默认情况 */
function answerSourceTag(it: IngestItem):
  { label: string; type: 'success' | 'warning' | 'info' } | null {
  const src = it.answer_source || ''
  if (src === 'ANSWER_FILE') return { label: '答案文件', type: 'success' }
  if (src === 'MANUAL') return { label: '手改', type: 'warning' }
  if (src === 'AI') return { label: 'AI 填的', type: 'info' }
  return null
}

/** 概览：总题数 / 各题型 / 图片 / AI / 待确认 */
const overview = computed(() => {
  const real = items.value.filter((x) => x.kind !== 'group')
  const typeMap = new Map<string, number>()
  for (const it of real) {
    const key = typeLabel(it)
    typeMap.set(key, (typeMap.get(key) ?? 0) + 1)
  }
  const allFigs = items.value.flatMap((x) => x.figures ?? [])
  const autoFigs = allFigs.filter(
    (f) => f.manual || f.binding_method === 'CAPTION'
      || f.binding_method === 'OPTION_POS',
  ).length
  const pendingFigs = allFigs.filter(
    (f) => f.binding_method === 'SEQUENCE'
      || (f.binding_confidence != null && f.binding_confidence < 0.8),
  ).length
  const unbound = (batch.value?.warnings ?? []).filter(
    (w) => w.startsWith('FIGURE_') && w.includes('UNBOUND')).length
  const ai = batch.value?.parse_log?.ai ?? {}
  const aiWritten = (ai.answer?.written ?? 0) + (ai.node?.written ?? 0)
    + (ai.difficulty?.written ?? 0)
  // ★★ 「AI 挂了」和「AI 说没把握」必须分得开（2026-10-31 验收）。
  //   统计口径是**题数**不是条数：一道题的答案/知识点/难度三处都失败，
  //   老师关心的是「几道题受影响」，不是「失败了几次调用」。
  let aiFailed = 0
  let aiLowConf = 0
  let aiNoCandidate = 0
  let aiNoMatch = 0
  for (const it of real) {
    const codes = new Set<string>()
    for (const w of it.warnings ?? []) {
      const p = parseWarning(w)
      if (p && p.code.startsWith('AI_')) codes.add(p.code)
    }
    if (codes.has('AI_NODE_NO_CANDIDATE')) aiNoCandidate += 1
    // ★ 2026-11-15：模型说「候选里没有匹配」（node_id=0）。
    //   它既不算「AI 挂了」也不算「没把握」—— 混进任何一档都会引导错方向：
    //   前者让人去查 key，后者让人重试。真相是该确认科目。
    if (codes.has('AI_NODE_NO_MATCH')) aiNoMatch += 1
    if ([...codes].some(
      (c) => c.endsWith('_UNAVAILABLE') || c.endsWith('_BAD_PAYLOAD'))) aiFailed += 1
    if ([...codes].some((c) => c.endsWith('_LOW_CONFIDENCE'))) aiLowConf += 1
  }
  const aiDefaulted = Number(ai.difficulty?.defaulted ?? 0)
  const aiScopes = batch.value?.parse_log?.ai_scope ?? []
  const aiHint = [
    aiScopes.map(aiScopeLabel).join('、') || '未勾选 AI',
    aiFailed ? `AI 未配置或调用失败 ${aiFailed} 道` : '',
    aiNoCandidate ? `知识点无候选 ${aiNoCandidate} 道` : '',
    aiNoMatch ? `知识点没匹配 ${aiNoMatch} 道` : '',
    aiLowConf ? `AI 把握不大 ${aiLowConf} 道` : '',
    aiDefaulted ? `难度按中等兜底 ${aiDefaulted} 道` : '',
  ].filter(Boolean).join('；')
  return {
    total: real.length,
    groups: items.value.filter((x) => x.kind === 'group').length,
    multi: items.value.filter((x) => x.kind === 'multi').length,
    // ★ 小问总数：整题**算一道题**（`total`），小问只是它的内部结构。
    //   两个数分开显示是必要的 —— 4392 那批「2 个题组 + 11 个小问」按
    //   旧口径会被报成 13 道题，老师对不上卷面的题号。
    subQuestions: items.value
      .filter((x) => x.kind === 'multi')
      .reduce((n, x) => n + (x.sub_questions?.length ?? 0), 0),
    typeMap: [...typeMap.entries()].sort((a, b) => b[1] - a[1]),
    figures: allFigs.length,
    autoFigures: autoFigs,
    pendingFigures: pendingFigs + unbound,
    aiScopes,
    aiWritten,
    aiUnavailable: aiFailed,
    aiLowConf,
    aiNoCandidate,
    aiDefaulted,
    aiHint,
    aiAssist: Boolean(ai.assist?.level3_attempted),
    pending: real.filter((x) => x.status === 'PENDING').length,
    abnormal: real.filter(isAbnormal).length,
    confirmed: real.filter(
      (x) => x.status === 'CONFIRMED' || x.status === 'EDITED').length,
  }
})

/**
 * 勾选集合：键是 `item.id`。
 *
 * ★★ 不许用数组下标：列表会因「丢弃 / 切筛选 / 重排」变序，
 *   勾了 #1 #2 #3，丢掉 #2 之后按下标提交，第 3 道会被当成第 2 道确认。
 *   这种错不报、不崩，只是**确认了另一道题**。
 * ★ 用 `reactive(Set)` 而不是 `ref<number[]>`：模板里 `has()` 能直接追踪。
 */
const checkedIds = reactive(new Set<number>())

/** 当前筛选下**可勾选**的题（题组材料与已丢弃的不参与） */
const checkableVisible = computed(() =>
  visibleItems.value.filter(
    (x) => x.kind !== 'group' && x.status !== 'DISCARDED'))

const checkedItems = computed(() =>
  checkableVisible.value.filter((x) => checkedIds.has(x.id)))

const allChecked = computed(() =>
  checkableVisible.value.length > 0
  && checkableVisible.value.every((x) => checkedIds.has(x.id)))

const someChecked = computed(() => {
  const n = checkableVisible.value.filter((x) => checkedIds.has(x.id)).length
  return n > 0 && n < checkableVisible.value.length
})

function toggleChecked(it: IngestItem): void {
  if (checkedIds.has(it.id)) checkedIds.delete(it.id)
  else checkedIds.add(it.id)
}

/**
 * 表头全选 / 取消全选。
 *
 * ★ 只作用于**当前筛选看得见的**那些题：老师先筛「仅看异常」点全选，
 *   本意是「把这批异常都确认掉」，不是「把没看见的 200 道也确认」。
 *   按钮上的「已选 N（当前筛选 M）」就是在说这件事。
 */
function toggleAll(): void {
  if (allChecked.value) {
    checkableVisible.value.forEach((x) => checkedIds.delete(x.id))
  } else {
    checkableVisible.value.forEach((x) => checkedIds.add(x.id))
  }
}

/**
 * 选中一道题 → 右侧校对切过去。
 *
 * `fromSheet`（2026-11-10 · 需求 1）：从**卷面预览**里点过来的。
 * 那种场景是「一边看卷面、一边校对」，点题只该换校对对象：
 *   · 不置 `mobileDetail` —— 它会在窄屏上把整个左栏换掉（卷面消失），
 *     而老师点题的目的恰恰是「留在卷面上继续看」；
 *   · 也不滚 `#imp-list-*` —— 卷面模式下根本没有那些行。
 */
function selectItem(it: IngestItem, fromSheet = false): void {
  selectedId.value = it.id
  if (!fromSheet) mobileDetail.value = true
  // ★ B2：详情打开后把本题配图**全部**取回来（选项图要显示在选项行里）。
  //   不再有「加载第 N 张」按钮 —— 那一步没有信息量，
  //   只会让「有图」看起来像「没图」。
  void syncFigurePreviews(it)
  if (fromSheet) return
  void nextTick(() => {
    document.getElementById(`imp-list-${it.id}`)
      ?.scrollIntoView({ block: 'nearest' })
  })
}

function selectRelative(delta: number): void {
  if (!visibleItems.value.length) return
  const cur = selectedIndex.value
  const next = cur < 0 ? 0 : Math.min(
    visibleItems.value.length - 1, Math.max(0, cur + delta))
  selectItem(visibleItems.value[next])
}

function jumpToSeq(): void {
  const seq = jumpSeq.value
  if (seq == null) return
  const hit = items.value.find((x) => x.seq === seq)
  if (!hit) {
    ElMessage.warning(`没有第 ${seq} 题`)
    return
  }
  if (!visibleItems.value.some((x) => x.id === hit.id)) {
    filterMode.value = 'all'
  }
  selectItem(hit)
}

function applyFilter(mode: typeof filterMode.value): void {
  filterMode.value = mode
  if (!visibleItems.value.some((x) => x.id === selectedItem.value?.id)) {
    const first = visibleItems.value[0]
    if (first) selectedId.value = first.id
  }
  // 窄屏：筛选后先回到列表，避免停在已不在筛选内的详情
  if (window.matchMedia('(max-width: 900px)').matches) {
    mobileDetail.value = false
  }
}

/**
 * 批次告警一键定位。
 *
 * ★ 参数从「原始字符串」改成 `ParsedWarning`：批次头现在渲染的是人话
 *   （`QUESTION_COUNT_MISMATCH` → 「题数与卷面不符」），拿人话去找题目
 *   一条都对不上。判据只能落在 **code / detail** 上，文案想改就改。
 * ★ 点完先收起折叠区：不收起的话，定位跳过去的题仍被展开的页头挡住，
 *   等于跳了个寂寞（需求 4）。收起放在函数**最前**，三个分支都不用各自记得。
 * ★ 原「定位异常」按钮已删 —— 异常数就在「仅看异常 N」上，点它能筛出来。
 *   这里保留的是它的**兜底语义**（批次级告警不属于任何一道题时落到第一条
 *   异常题），那条逻辑没有第二个入口可用，不能跟着按钮一起删。
 */
function locateWarning(n: ParsedWarning): void {
  ctxOpen.value = false
  // ① 先按码找：题目级告警里带着同一个码的，就是老师要看的那些
  const byCode = n.code
    ? items.value.find((x) => x.warnings.some((xw) => xw.startsWith(n.code)))
    : undefined
  if (byCode) {
    selectItem(byCode)
    return
  }
  // ② 码里带序号的（`RESEQ_FROM_12`）按序号找
  const m = `${n.code} ${n.detail}`.match(/(?:^|[^A-Za-z])Q?(\d{1,3})(?:[^\d]|$)/)
  const seq = m ? Number(m[1]) : null
  const bySeq = seq != null ? items.value.find((x) => x.seq === seq) : undefined
  if (bySeq) {
    selectItem(bySeq)
    return
  }
  // ③ 都没命中（批次级问题本来就不属于某一道题）→ 定位第一条异常
  const first = items.value.find((x) => isAbnormal(x))
  if (!first) {
    ElMessage.success('没有发现异常项')
    return
  }
  applyFilter('all')
  selectItem(first)
  ElMessage.info(`已定位到第 ${first.seq} 题`)
}

/** 列表缩略图：只预取每道题第一张，失败不打扰老师 */
async function preloadThumbnails(): Promise<void> {
  for (const it of items.value) {
    if (!it.figures?.length) continue
    const key = figureKey(it, 0)
    if (figUrls.value[key]) continue
    try {
      figUrls.value[key] = await I.fetchFigureBlob(it.id, 0)
    } catch {
      // 缩略图失败不提示，详情里点开仍会重试
    }
  }
}

function openUpload(): void {
  // ★ 在批次里点「重新导入」时，预填**当前批次的科目范围**：
  //   多半是同一科目的另一份卷子，重选一遍纯属白费。
  //   ★ 只在这里做一次性预填，不把两个状态绑成同一个 —— 合并的话，
  //     关掉对话框后上传框会一直保留上一批的范围，下一次上传就悄悄沿用。
  uploadCourseIds.value = [...scopeCourseIds.value]
  uploadOpen.value = true
}

/**
 * 小问编辑回写（`kind === 'multi'`）。
 *
 * ★★ 为什么整题**一次** PATCH 提交全部小问，不逐问打请求：
 *   逐问保存会出现「第 (2) 问存上了、(3) 问只改了半截」的半成品状态，
 *   而入库认的是「这一道题」的整体 —— 半成品会让老师看到「保存成功」
 *   却在入库时被拒（小问答案缺失/序号不连续）。
 *
 * ★★ 配图挂点是 `SUB_n`，它记的是**序号**而不是小问本身：
 *   删掉或上下移一小问后，后面每问的序号都会变，挂点若不跟着改，
 *   图就会静默挂到另一个小问下面（`SUB_3` 原指第 3 问，重排后指向原第 4 问）。
 *   所以这里做一次 `旧序号 → 新序号` 映射，本地改写挂点后
 *   逐条调 `moveFigure` 落库 —— 与后端 `_renumber_sub_questions()`
 *   **同一套「按数组顺序重排」**，两边算出来必然一致。
 */
function onSubsChange(it: IngestItem, subs: SubQuestion[]): void {
  const remap = new Map<number, number>()
  const next = subs.map((s, i) => {
    const oldNo = Number(s.no) || i + 1
    remap.set(oldNo, i + 1)
    return { ...s, no: i + 1 }
  })

  const moved: Array<{ index: number; point: string }> = []
  ;(it.figures ?? []).forEach((f, idx) => {
    const p = f.attach_point || ''
    if (!p.startsWith('SUB_')) return
    const to = remap.get(Number(p.slice('SUB_'.length)))
    if (to == null || `SUB_${to}` === p) return
    f.attach_point = `SUB_${to}`
    moved.push({ index: idx, point: `SUB_${to}` })
  })

  it.sub_questions = next
  scheduleAutoSave(it)
  if (moved.length) void persistSubFigurePoints(it, moved)
}

/** 小问上的「AI 优化」→ 复用题级那套 `askAiOptimize`，只多带一个 subNo。
 *  ★ 5.3 起小问也只有一个入口（原来三个：改写 / 生成答案 / 生成解析）。
 *  ★ 不另开小问专用弹窗：保护性判据、来源标注、采纳入口必须只有一份。 */
function onSubAI(subNo: number): void {
  if (!selectedItem.value) return
  void askAiOptimize(selectedItem.value, subNo)
}

/**
 * 把「小问配图挂点」的改写落库。
 *
 * ★ 只报错、**不回写响应里的 item**：`moveFigure` 返回的是服务端此刻的
 *   那一份，而本地刚改完的小问还没 PATCH 上去 —— 拿它覆盖 `items` 会把
 *   老师刚编辑的小问整段抹掉（看起来像「改一半自己还原了」）。
 */
async function persistSubFigurePoints(
  it: IngestItem,
  moved: Array<{ index: number; point: string }>,
): Promise<void> {
  for (const m of moved) {
    try {
      await I.moveFigure(it.id, m.index, { attach_point: m.point })
    } catch (e) {
      ElMessage.error(
        `小问配图挂点没存上（${m.point}）：${(e as Error).message}`)
    }
  }
}

/** 自动保存：点选项 / 改题型 / 删选项后 800ms 落库 */
function scheduleAutoSave(it: IngestItem): void {
  editVersion[it.id] = (editVersion[it.id] ?? 0) + 1
  const old = autoSaveTimers[it.id]
  if (old) window.clearTimeout(old)
  autoSaveTimers[it.id] = window.setTimeout(() => {
    delete autoSaveTimers[it.id]
    void save(it, undefined, { silent: true, auto: true })
  }, 800)
}

/**
 * 丢掉某题**待触发**的自动保存。
 *
 * ★★ 为什么必须有：`scheduleAutoSave` 闭包里带的是调用那一刻的**旧对象**。
 *   「点开题干 → 去浮窗点采纳」这条动线上，点采纳会让文本框 blur →
 *   800ms 后那个定时器拿**写前**的 `stem_text` 再 PATCH 一次，
 *   把刚采纳的文字原样盖回去。表现是「采纳了但没生效」，
 *   而且两次请求都 200，日志里看不出谁对谁错（5.2 探针实测踩到）。
 * ★ 只清定时器不够：在途的响应还要靠 `editVersion` 判新旧，
 *   所以顺手把版本推一格。
 */
function dropPendingAutoSave(itemId: number): void {
  const t = autoSaveTimers[itemId]
  if (t) {
    window.clearTimeout(t)
    delete autoSaveTimers[itemId]
  }
  editVersion[itemId] = (editVersion[itemId] ?? 0) + 1
}

function openBulk(): void {
  bulkResult.value = ''
  bulkQtype.value = ''
  bulkOpen.value = true
}

async function bulkConfirm(): Promise<void> {
  const targets = checkedItems.value
  if (!targets.length) {
    ElMessage.warning('先勾选要确认的题（表头可全选当前筛选）')
    return
  }
  // ★★ 勾了但**不满足条件**的必须点名，不许只报「成功 N 道」。
  //   只报成功数时，老师会以为「我勾的 5 道都成了」，
  //   其实有 2 道因为缺知识点/难度被静默跳过，直到入库时才炸。
  const notReady = targets.filter((it) => !ready(it))
  const already = targets.filter(
    (it) => it.status !== 'PENDING' && ready(it))
  const okTargets = targets.filter(
    (it) => it.status === 'PENDING' && ready(it))
  let ok = 0
  for (const it of okTargets) {
    if (await save(it, 'CONFIRMED', { silent: true })) ok += 1
  }
  const lines = [`勾选 ${targets.length} 道，成功确认 ${ok} 道`]
  if (notReady.length) {
    lines.push(`缺知识点或难度 ${notReady.length} 道`
      + `（第 ${notReady.map((x) => x.seq).join('、')} 题）`)
  }
  if (already.length) lines.push(`已是确认态 ${already.length} 道`)
  if (okTargets.length - ok > 0) lines.push(`保存失败 ${okTargets.length - ok} 道`)
  bulkResult.value = lines.join('；')
  if (ok && !notReady.length) ElMessage.success(`已确认 ${ok} 道`)
  else ElMessage.warning(lines.join('；'))
}

async function bulkApplyQtype(): Promise<void> {
  if (!bulkQtype.value) {
    ElMessage.warning('先选择题型')
    return
  }
  // ★★ 2026-11-01 改为**只作用于勾选的题**（原来作用于「当前筛选」）。
  //   同一个弹窗里两个按钮两种范围，是必然出错的：老师看着
  //   「批量确认 勾选的 5 道」再点「应用到当前筛选」，43 道题型全变了。
  //   B 组判据：批量动作一律以勾选为准，范围写在按钮上。
  const targets = checkedItems.value
  if (!targets.length) {
    ElMessage.warning('先勾选要修正题型的题（表头可全选当前筛选）')
    return
  }
  let ok = 0
  for (const it of targets) {
    it.qtype = bulkQtype.value
    onQtypeChange(it)
    if (await save(it, undefined, { silent: true })) ok += 1
  }
  bulkResult.value = `批量修正题型：成功 ${ok}/${targets.length} 道`
  ElMessage.success(`已批量修正 ${ok} 道题的题型`)
}

// ══════════════════════════════════════════════════════════════
//  B 组 · 批量 AI
//
//  ★★ 走**一个**后端入口（`batches/{id}/items/ai/bulk/`），不是前端
//     循环单题接口。理由在后端 `ingest/bulk.py` 里写着，关键是两条：
//     · 余额必须**整批预检**，循环调用会在第 7 题断掉，老师看到
//       「成功 6 道、失败 4 道」却不知道是钱不够；
//     · 结果必须**逐题逐动作**归因，一个总数说明不了「第 12 题为什么没成」。
// ══════════════════════════════════════════════════════════════

/** 可批量执行的 AI 动作（与后端 `bulk.ACTIONS` 白名单一一对应） */
const BULK_AI_OPTIONS: Array<{ value: BulkAction; label: string; hint: string }> = [
  { value: 'answer', label: '生成答案', hint: '只对客观题生效，非客观题会跳过并说明' },
  { value: 'node', label: '推荐知识点', hint: '从这门课已录知识点里选一个；没把握就不写' },
  { value: 'difficulty', label: '判难度', hint: '按内容给 1–5；没判出时按中等兜底' },
  { value: 'stem_style', label: '按真题风格改题干', hint: '只出建议，逐题采纳后才改字' },
  { value: 'explanation', label: '生成 / 优化解析', hint: '缺解析就生成；有解析只补推理' },
]

const bulkAiActions = ref<BulkAction[]>([])
const bulkUseWeb = ref(false)
const bulkAiBusy = ref(false)
const bulkAiResult = ref<BulkAIResult | null>(null)
/** 402 的原文（含「需多少 / 有多少」）。★ 不许压成一句「余额不足」 */
const bulkAiError = ref('')
const bulkAiPrecheck = ref<BulkAIResult['precheck'] | null>(null)

/** 批量设置的难度 / 知识点（人工指定，不走 AI） */
const bulkDifficulty = ref<number | null>(null)
const bulkNodeId = ref<number | null>(null)

/**
 * 把还没落库的自动保存立刻写回去。
 *
 * ★ 为什么需要：批量 AI 之后要重新拉批次（建议落在 `ai_suggestions` 里，
 *   不重拉看不见），而重拉会用后端数据覆盖表单。此刻表单里可能还有
 *   800ms 防抖没触发的改动 —— 直接覆盖等于**静默丢弃老师的编辑**。
 */
async function flushAutoSaves(): Promise<void> {
  for (const key of Object.keys(autoSaveTimers)) {
    const id = Number(key)
    const t = autoSaveTimers[id]
    if (t) window.clearTimeout(t)
    delete autoSaveTimers[id]
    const it = items.value.find((x) => x.id === id)
    if (it) await save(it, undefined, { silent: true })
  }
}

function bulkActionLabel(a: string): string {
  return BULK_AI_OPTIONS.find((o) => o.value === a)?.label ?? a
}

/** 结果码 → 人话。★ 未登记的码给兜底文案，原码进 title */
function bulkCellText(code: string, ok: boolean): string {
  if (ok) return '已写入'
  if (!code) return '跳过（无需处理）'
  return parseWarning(code)?.text ?? '这一步没做成，原因见详情'
}

async function runBulkAI(): Promise<void> {
  if (!batch.value) return
  const targets = checkedItems.value
  if (!targets.length) {
    ElMessage.warning('先勾选要 AI 处理的题（表头可全选当前筛选）')
    return
  }
  if (!bulkAiActions.value.length) {
    ElMessage.warning('至少选一个 AI 动作')
    return
  }
  if (bulkUseWeb.value) {
    // ★ 联网不是「可选增强」而是**没接通**：后端会显式失败。
    //   在发请求前拦住，省一次失败的往返，也避免老师以为查过网了。
    ElMessage.warning('这台服务器没有配置联网检索，请先关掉「允许联网」')
    return
  }
  bulkAiBusy.value = true
  bulkAiError.value = ''
  bulkAiPrecheck.value = null
  bulkAiResult.value = null
  try {
    const r = await I.bulkAI(batch.value.id, {
      itemIds: targets.map((x) => x.id),
      actions: bulkAiActions.value,
      useWeb: bulkUseWeb.value,
    })
    bulkAiResult.value = r
    // ★ 建议已经落进 `raw_segment.ai_suggestions`，重拉才看得见。
    //   重拉前先把未落库的编辑刷回去，别让重拉把它们冲掉。
    await flushAutoSaves()
    await openBatch(batch.value.id)
    const done = Object.entries(r.summary)
      .filter(([k]) => k.endsWith('_ok'))
      .reduce((s, [, v]) => s + v, 0)
    ElMessage.success(`批量 AI 完成：${done} 项有结果`)
  } catch (e) {
    const err = e as { status?: number; message?: string; data?: unknown }
    if (err.status === 402) {
      // ★ 402 = 整批拒绝，**一道请求都没发**。这里必须说清金额，
      //   否则老师会以为「跑了但全失败」，然后反复重试。
      const pre = (err.data as { precheck?: BulkAIResult['precheck'] } | undefined)
        ?.precheck
      bulkAiPrecheck.value = pre ?? null
      bulkAiError.value = err.message || '积分余额不足，整批未执行'
    } else {
      bulkAiError.value = err.message || '批量 AI 失败'
    }
  } finally {
    bulkAiBusy.value = false
  }
}

/** 批量设置难度（人工指定，不走 AI，不扣积分） */
async function bulkApplyDifficulty(): Promise<void> {
  if (bulkDifficulty.value == null) {
    ElMessage.warning('先选难度')
    return
  }
  const targets = checkedItems.value
  if (!targets.length) {
    ElMessage.warning('先勾选题目')
    return
  }
  let ok = 0
  for (const it of targets) {
    it.difficulty = bulkDifficulty.value
    if (await save(it, undefined, { silent: true })) ok += 1
  }
  bulkResult.value = `批量设置难度：成功 ${ok}/${targets.length} 道`
}

/** 批量设置知识点（人工指定） */
async function bulkApplyNode(): Promise<void> {
  if (bulkNodeId.value == null) {
    ElMessage.warning('先选知识点')
    return
  }
  const targets = checkedItems.value
  if (!targets.length) {
    ElMessage.warning('先勾选题目')
    return
  }
  let ok = 0
  for (const it of targets) {
    it.node_id = bulkNodeId.value
    if (await save(it, undefined, { silent: true })) ok += 1
  }
  bulkResult.value = `批量设置知识点：成功 ${ok}/${targets.length} 道`
}

// ══════════════════════════════════════════════════════════════
//  A3/A4 · 单题 AI 建议（只出建议，采纳后才改字）
// ══════════════════════════════════════════════════════════════

/**
 * 每题/每问一份「AI 优化」建议态。
 *
 * ★★ 5.3（2026-11-10）：原来是 `{kind, res|answerRes}` —— 一个入口只对应
 *   一个字段。三个按钮合并后，一次请求**恒回四段**（题干/选项/答案/解析），
 *   所以这里存的是 `segments` 数组，每段各自采纳。
 * ★ 为什么不再有 `kind`：段名就是 `field`，采纳时直接用它当 `kind`
 *   （两者取值域完全相同，不再做一次映射 —— 多一次映射就多一处会写错）。
 */
interface AISugState {
  busy: boolean
  /** 恒定四段、顺序固定（后端保证）；`busy` 时为空数组 */
  segs: I.AIOptimizeSegment[]
  /** 预检汇总（含各单元缺口金额），没跑时为 null */
  precheck: I.AIOptimizePrecheck | null
  error: string
}
/** 单题 AI 的「允许联网」开关：**默认关**，需要时老师自己打开。
 *  ★ 界面上没有这个复选框了（开着必然报错），参数与能力都还在。 */
const aiUseWeb = ref(false)

/**
 * A2 · 建议弹窗是否打开。
 *
 * ★ 原来是**内联**在字段下方的常驻区块：点完按钮老师要自己找它出现在哪，
 *   而「采纳完还留在那儿」会被理解成「还没采纳完」。
 *   改成弹窗后：**采纳或取消即关闭**，不留常驻面板。
 * ★ 数据一行没变（`before/after/source_ref/code` 都还在），
 *   搬的只是呈现方式。
 */
const aiSugOpen = ref(false)

/**
 * 5.3 · 点「AI 优化」：一次拿到三段建议，再开弹窗。
 *
 * ★ 一次请求而不是三次：三次往返之间余额可能就变了，
 *   而「第二段没钱、第三段不知道自己有没有跑」是没法解释给老师听的。
 * ★ 失败时把 `segs` 清空、`error` 落字：给的是**可读原因 + 可重试**，
 *   不是把上一版建议留在屏上让老师以为「这就是新结果」。
 */
async function askAiOptimize(it: IngestItem, subNo?: number): Promise<void> {
  const key = sugKey(it.id, subNo)
  activeAiKey.value = key
  activeSubNo.value = subNo
  aiSug.value = {
    ...aiSug.value,
    [key]: { busy: true, segs: [], precheck: null, error: '' },
  }
  aiSugOpen.value = true
  try {
    const r = await I.optimizeItem(it.id, { subNo, useWeb: aiUseWeb.value })
    aiSug.value = {
      ...aiSug.value,
      [key]: {
        busy: false, segs: r.segments, precheck: r.precheck ?? null, error: '',
      },
    }
    // ★ 一段可采纳的都没有时必须说一句：空弹窗会被当成「功能坏了」。
    //   具体原因各段自己带（`skip_reason`），这里只负责把人叫到弹窗里看。
    if (!r.segments.some((s) => s.status === 'SUGGESTED')) {
      ElMessage.warning('这一版没有可采纳的建议，每段都写了原因')
    }
  } catch (e) {
    const msg = (e as Error).message
    aiSug.value = {
      ...aiSug.value,
      [key]: { busy: false, segs: [], precheck: null, error: msg },
    }
    ElMessage.error(`AI 未生成建议：${msg}`)
  }
}

/** 每题/每问一份建议态，key = 题 id；小问额外带 `:no`。
 *  ★ 单题 key 仍是纯数字串（`String(id)`），JS 对象数字键自动转字符串，
 *    所以下面已有的 `aiSug.value[it.id]` 照样命中，不用全页改一遍。
 *  ★ 切题时不清空：老师可以「点 AI → 切到下一题看看 → 回来采纳」。 */
const aiSug = ref<Record<string, AISugState>>({})
/** 当前弹窗展示的是哪一份建议（小问与单题共用同一个弹窗） */
const activeAiKey = ref('')
const activeSubNo = ref<number | undefined>(undefined)

function sugKey(itemId: number, subNo?: number): string {
  return subNo ? `${itemId}:${subNo}` : String(itemId)
}

/** 小问组件要的 busy 标记：形如 `2`（第 2 问正在跑）。
 *  ★ 5.3 起不再带段名 —— 小问也只有一个「AI 优化」入口了。 */
const subAiBusy = computed<string | null>(() => {
  for (const [key, s] of Object.entries(aiSug.value)) {
    if (!s.busy || !key.includes(':')) continue
    return key.split(':')[1]
  }
  return null
})

/** 采纳前判「这段文字还是不是当初那份」。
 *  ★ 小问必须读小问自己的字段：读父题会永远判成「没变」，
 *    老师手改过的小问题干就被 AI 建议静默覆盖回去了。 */
function fieldCurrent(it: IngestItem, kind: string, subNo?: number): string {
  const sub = subNo
    ? (it.sub_questions ?? []).find((s) => s.no === subNo)
    : undefined
  if (sub) {
    if (kind === 'stem') return String(sub.stem_text ?? '')
    if (kind === 'explanation') return String(sub.explanation_text ?? '')
    if (kind === 'options') return optionsTextOf(sub.options)
    // ★ 与后端 `_answer_text(view)` 同口径：小问答案存在 `answer` JSON 里，
    //   没有 `answer_raw` / `answer_text`。读错字段会让每次采纳都误报过期。
    return subAnswerText(sub)
  }
  if (kind === 'stem') return String(it.stem_text ?? '')
  if (kind === 'explanation') return String(it.explanation ?? '')
  if (kind === 'options') return optionsTextOf(it.options)
  return String(it.answer_raw ?? '')
}

function dropAISug(it: IngestItem): void {
  const key = activeAiKey.value || String(it.id)
  delete aiSug.value[key]
  aiSug.value = { ...aiSug.value }
}

/** 弹窗当前这份建议（按 activeAiKey，不按 selectedItem —— 小问建议
 *  弹窗打开时 selectedItem 仍是同一道题，取不到「第几问」） */
const detailAiSug = computed<AISugState | null>(() =>
  activeAiKey.value ? (aiSug.value[activeAiKey.value] ?? null) : null)

/* ★ 5.3（2026-11-10）：这里原来有个 `askAI(it, kind)` —— 三个按钮
   （题干改写 / 生成答案 / 生成解析）各自带一个 `kind` 调它。
   三个按钮已合并成详情头的一个「AI 优化」，入口就是 `askAiOptimize()`。
   ★ 为什么删掉而不是留着兼容：留着就意味着「界面上只有一处入口，
   代码里有两条链路」，而下一个人照着旧函数加按钮时不会再想一遍
   「为什么合成一个」。（AGENTS.md 规则 1：同一动作合一。） */

/**
 * 弹窗标题（三段共用一份文案表，不各写一遍）
 *
 * ★★ 每段自己那行「依据什么生成」必须显示，且不足时要难看：
 *   `style_source=GENERAL` 意味着库里没有真题样本，这一版是按通用风格
 *   改的。把它标成「真题风格」等于把 AI 编的语气说成历年真题的语气，
 *   老师会据此判断难度与信度（A3 的硬要求）。
 */
const aiSugTitle = computed(() => {
  const who = activeSubNo.value ? `第 ${activeSubNo.value} 问 · ` : ''
  return `AI 优化建议 · ${who}题干 / 答案 / 解析`
})

/** 详情头「AI 优化」是否在跑。
 *
 * ★ 必须同时判「是这道题」：`detailAiSug` 跟着 `activeAiKey` 走，
 *   老师点完第 3 题再切到第 4 题时，第 4 题的按钮不该跟着转。
 * ★ 不带 `:` 的 key 才是题级的（小问是 `id:no`）—— 小问在跑不该
 *   让整题的按钮变成 loading。 */
const detailAiBusy = computed(() =>
  detailAiSug.value?.busy === true
  && activeAiKey.value === String(detailItem.value?.id ?? ''))

/** 段名 → 中文。三段是固定的，写成表而不是散在模板里说两遍。 */
const SEG_LABEL: Record<I.AIOptimizeField, string> = {
  stem: '题干',
  options: '选项',
  answer: '答案',
  explanation: '解析',
}

/**
 * 选项列表 → `A. 正文` 逐行文本。
 *
 * ★ 必须与后端 `ai_rewrite.options_text()` **逐字一致**：它只用于
 *   「生成建议之后老师有没有改过这一段」的比对。少一个空格就会
 *   每次采纳都弹「内容已变化」，而老师其实一个字没动 ——
 *   那种确认框点两次之后就会被无脑确认掉，等于保护失效。
 * ★ 两种正文键名都认（V-78）：核对页是 `content_text`，
 *   识别通道给 `text`。
 */
function optionsTextOf(
  opts: Array<{ label?: string; content_text?: string; text?: string }> | undefined,
): string {
  const rows: string[] = []
  for (const o of opts ?? []) {
    if (!o || typeof o !== 'object') continue
    const label = String(o.label ?? '').trim().toUpperCase()
    const body = String(o.content_text ?? o.text ?? '')
    if (!label && !body) continue
    rows.push(`${label}. ${body}`.trimEnd())
  }
  return rows.join('\n')
}

/**
 * 一段建议上的异常提醒（`CODE: 说明` → 人话）。
 *
 * ★ 复用全站唯一那张表（`@/constants/ingestWarnings`），不在这里
 *   再写一套中文：两边各写一套，改一处就会对不上，而界面上看不出来。
 * ★ 未登记的 code 不裸展示（表里已有兜底文案 + title 里留原码）。
 */
function segWarnings(seg: I.AIOptimizeSegment): ParsedWarning[] {
  return parseWarnings(seg.warnings ?? [])
}

/** 段状态 → 标签文案（`SUGGESTED` 不挂标签，能采纳就是正常态） */
function segTagText(s: I.AIOptimizeSegment): string {
  if (s.status === 'BLOCKED') return '不能直接采纳'
  if (s.status === 'SAME') return '与当前一致'
  if (s.status === 'FAILED') return '没生成出来'
  if (s.status === 'SKIPPED') return '没跑'
  return ''
}

function segTagType(
  s: I.AIOptimizeSegment,
): 'success' | 'warning' | 'info' | 'danger' {
  if (s.status === 'BLOCKED') return 'warning'
  if (s.status === 'FAILED') return 'danger'
  return 'info'
}

/** 这一段能不能点「采纳」：只有 SUGGESTED 且有内容才可以 */
function canAdoptSeg(s: I.AIOptimizeSegment): boolean {
  return s.status === 'SUGGESTED' && !!s.after.trim()
}

const adopting = ref(false)
/** 「全部采纳」单独一个 loading：它和单段采纳是两种等待，共用一个会
 *  让单段按钮在整批跑的时候也转圈，老师分不清哪次在等什么。 */
const adoptingAll = ref(false)

/** 这一段「生成之后老师有没有手改过」。
 *  ★ 单段采纳与全部采纳共用这一处判据：两处各写一遍比较，
 *    迟早有一处口径漂移（例如一边 trim 一边不 trim），
 *    表现是「同样的内容，一个入口弹确认、另一个不弹」。 */
function segStale(
  it: IngestItem, seg: I.AIOptimizeSegment, subNo?: number,
): boolean {
  const cur = fieldCurrent(it, seg.field, subNo)
  return (seg.before || '').trim() !== (cur || '').trim()
}

/** 当前弹窗里**能采纳**的段（`SUGGESTED` 且有内容）。 */
const adoptableSegs = computed<I.AIOptimizeSegment[]>(
  () => (detailAiSug.value?.segs ?? []).filter(canAdoptSeg))


/** 关闭弹窗：原文一字不变（建议态只是丢弃，不写库） */
function closeAISug(): void {
  aiSugOpen.value = false
  if (selectedItem.value) dropAISug(selectedItem.value)
  activeSubNo.value = undefined
}

/**
 * 这一段「依据什么生成」。
 *
 * ★★ 必须显示，且不足时要难看（A3 的硬要求）：
 *   `style_source=GENERAL` = 库里没有真题样本，这一版是按通用风格改的；
 *   `kb_scope≠NODE` = 没有知识库依据，内容全部来自模型。
 * ★ 5.3 起按**段**算：同一次请求里题干依据真题样本、解析依据知识库条目，
 *   合成一句话会让其中一段的来源变成谎话。
 * ★ 签名收进 null（2026-11-05 的教训保留）：关闭弹窗时先清状态、再走
 *   离场动画，中间那一帧真的是 null；用 `detailAiSug!` 硬断言会让整个
 *   渲染函数中断，表现是「弹窗在、按钮也在，但点取消没反应」。
 */
function segSourceText(s: I.AIOptimizeSegment | null): string {
  if (!s) return ''
  const ref = (s.source_ref ?? {}) as Record<string, unknown>
  const conf = ref.confidence == null ? ''
    : ` · 置信度 ${Math.round(Number(ref.confidence) * 100)}%`
  if (s.field === 'stem') {
    return ref.style_source === 'EXAM'
      ? `风格样本：真题 ${Number(ref.sample_count ?? 0)} 道`
      : '库里没有真题样本，这一版按「通用风格」改写'
  }
  if (s.field === 'options') {
    // ★ 格式规范既不引用知识库、也不改写内容 —— 说成「依据某某条目」
    //   或「全部来自模型」都是假话，老师会据此判断该不该采纳。
    return '只规范写法（标点 / 空格 / 单位 / 公式），内容一个字不改'
  }
  if (s.field === 'answer') {
    // ★ 2026-11-10 起答案段有两种来源：生成（`suggest_answer`）与
    //   **只规范写法**（`format_fields`，带 `source_ref.format_only`）。
    //   两者风险完全不同，不能共用一句话。
    if (ref.format_only) {
      return '只规范答案写法（字母大小写 / 标点 / 公式），答案本身不变'
    }
    // 答案是模型按题干+选项写的，没有「引用条目」这回事 —— 照实说。
    return `答案由模型给出${conf}`
  }
  const scope = String(ref.kb_scope ?? '')
  const titles = (ref.kb_titles as string[] | undefined) ?? []
  if (scope === 'NODE') {
    return `依据：该知识点的知识库条目 ${titles.length} 条`
      + (`${(ref.kb_entry_ids as number[] | undefined)?.length
        ? `（#${((ref.kb_entry_ids as number[]) ?? []).slice(0, 5).join('、')}）` : ''}`)
      + ` · 联网 ${ref.web_search ? '是' : '否'}${conf}`
  }
  if (scope === 'COURSE') {
    return `依据只到课程级（这题的知识点没挂知识库条目）· 联网 `
      + `${ref.web_search ? '是' : '否'}${conf}`
  }
  return `没有知识库依据，这段解析全部来自模型 · 联网 `
    + `${ref.web_search ? '是' : '否'}${conf}`
}

/** 依据不足 → 用告警色，别和「有真题样本」长得一样 */
function segSourceWeak(s: I.AIOptimizeSegment | null): boolean {
  if (!s) return false
  const ref = (s.source_ref ?? {}) as Record<string, unknown>
  if (s.field === 'stem') return ref.style_source !== 'EXAM'
  // ★ 格式规范不改内容，没有「依据强弱」这回事 —— 标红会让老师
  //   以为这一段有风险，而它恰恰是最安全的一段。
  if (ref.format_only) return false
  // 答案永远是模型写的，没有「引用条目」——恒弱，别让它看着像有依据。
  if (s.field === 'answer') return true
  return String(ref.kb_scope ?? '') !== 'NODE'
}

/** 把更新后的题并回本地（不整批重拉：那会冲掉其它题上未落库的编辑） */
function mergeUpdatedItem(updated: IngestItem): void {
  const idx = items.value.findIndex((x) => x.id === updated.id)
  if (idx < 0) return
  items.value[idx] = updated
  optRows.value[updated.id] = toRows(updated)
  ans.value[updated.id] = toAns(updated)
}

/**
 * ★ E 组：符号标注由后端**直接改写多道题的题干**，不只是当前这道题。
 *   重拉批次把新文本并回列表；不调 `openBatch` —— 那会重置选中题、筛选
 *   与滚动位置，把老师从当前题上拽走。
 * ★ 若此刻还有 800ms 防抖未落库的草稿，不许直接覆盖：覆盖 = 静默丢弃
 *   老师的编辑；而 `flushAutoSaves()` 又会拿「补字前」的旧文本写回去，
 *   把刚补的符号字抹掉。两条都不能走 —— 如实说明、不刷新、不假装成功。
 */
async function onSymbolApplied(): Promise<void> {
  if (!batch.value) return
  if (Object.keys(autoSaveTimers).length) {
    ElMessage.warning(
      '题干已补字；你还有正在编辑的内容，为避免覆盖，本次没有刷新列表。'
      + '重新打开批次即可看到补字结果。')
    return
  }
  const b = await I.getBatch(batch.value.id)
  for (const fresh of b.items ?? []) mergeUpdatedItem(fresh)
}

/**
 * 「匹配」按钮（2026-11-10 · 需求 5）：重新跑一次**题目属性**匹配
 * （知识点 + 难度）。
 *
 * ★★ 为什么复用批量 AI 端点而不新开一个单题端点：
 *   知识点/难度匹配的实现（`ai_assist._suggest_node` / `_suggest_difficulty`）
 *   与计费预检（`bulk.precheck_balance`）都只有那一份。单开一个
 *   `/ai/match/`，两份口径将来必然分叉 —— 典型表现是「批量匹配到了
 *   这门课的知识点、单题匹配到了别门课的」（`course_id` 漏传就会这样，
 *   而它不报错）。所以这里 `itemIds: [当前题]` 就是「单题匹配」，
 *   代价是响应形状是批量那一套（`results[]`），下面逐条判。
 * ★★ 只重匹配**知识点与难度**，不重判题型：题型决定选项结构与答案形态，
 *   AI 改判会连带清空选项/答案，而老师根本没法一眼看出被清了什么。
 * ★ 匹配是**服务端**按 `raw_segment` 算的 —— 本地 800ms 防抖草稿没上去，
 *   就等于拿旧题干去匹配。所以先 `flushAutoSaves()`。
 */
const matchingProps = ref(false)

/** 知识点显示名（匹配结果回显用；节点表没加载到就退回 id，不假装匹配上了） */
function nodeNameOf(nodeId: number | null | undefined): string {
  if (!nodeId) return '未匹配'
  const hit = nodes.value.find((n) => n.id === nodeId)
  return hit ? `${hit.code} ${hit.name}` : `知识点 #${nodeId}`
}

async function matchItemProps(it: IngestItem): Promise<void> {
  if (!batch.value || matchingProps.value) return
  matchingProps.value = true
  try {
    await flushAutoSaves()
    const res = await I.bulkAI(batch.value.id, {
      itemIds: [it.id], actions: ['node', 'difficulty'],
    })
    const bad = res.results.filter((r) => !r.ok)
    if (bad.length) {
      // ★ 不许「有失败也报成功」：两个动作里挂了一个，界面必须说清是哪个
      const act = bad[0].action === 'node' ? '知识点' : '难度'
      ElMessage.warning(
        `${act}没匹配出来：${bad[0].detail || bad[0].code || '未知原因'}`)
      return
    }
    // bulk 只回「成功/失败」，不回匹配到的值 —— 重拉一次才看得见新属性。
    // ★ 不调 `openBatch`：那会重置选中题与筛选（同 `onSymbolApplied` 的理由）。
    const b = await I.getBatch(batch.value.id)
    for (const fresh of b.items ?? []) mergeUpdatedItem(fresh)
    const now = items.value.find((x) => x.id === it.id) ?? it
    const diff = now.difficulty == null
      ? '难度未匹配' : `难度 ${DIFFICULTY_LABELS[now.difficulty] ?? now.difficulty}`
    ElMessage.success(`已重新匹配：${nodeNameOf(now.node_id)} · ${diff}`)
  } catch (e) {
    ElMessage.error(`匹配失败：${(e as Error).message}`)
  } finally {
    matchingProps.value = false
  }
}

/**
 * 采纳**某一段**建议。
 *
 * ★★ 采纳前必须比对 `before` 与**当前**字段：老师完全可能在生成建议之后
 *   又手改了题干/解析/答案。直接整体替换 = 静默回退他的编辑，
 *   而界面上看不出「哪一段被退回去了」。
 * ★ 真正写库只走后端 `ai/apply/`（那里会**再跑一次**保护性判据，
 *   不信前端回传的文本）—— 唯一写入口。
 * ★ 2026-11-16 起另有「全部采纳」（`adoptAllSegments`），但它**不是**
 *   第二个写入口：走的是 `ai/apply-all/`，后端逐段调同一个
 *   `apply_suggestion`，只是把整批包进一个事务。
 */
async function adoptSegment(
  it: IngestItem, seg: I.AIOptimizeSegment,
): Promise<void> {
  if (!canAdoptSeg(seg)) return
  const subNo = activeSubNo.value
  adopting.value = true
  try {
    if (segStale(it, seg, subNo)) {
      try {
        await ElMessageBox.confirm(
          '生成建议之后你改过这段内容，采纳会覆盖当前文字。继续吗？',
          '内容已变化', { type: 'warning', confirmButtonText: '仍然覆盖' },
        )
      } catch {
        return
      }
    }
    mergeUpdatedItem(await I.applyAISuggestion(it.id, {
      kind: seg.field,
      text: seg.after,
      // ★ 选项段必须带**结构化**载荷：后端按字母逐条合并，
      //   把 `after` 那一行文本再解析回选项会把多行选项拆错且不报错。
      ...(seg.field === 'options' ? { options: seg.after_options ?? [] } : {}),
      subNo,
      sourceRef: (seg.source_ref ?? {}) as Record<string, unknown>,
    }))
    const who = subNo ? `第 ${subNo} 问的` : ''
    ElMessage.success(`已采纳，${who}${SEG_LABEL[seg.field]}已更新`)
    // ★ 这一段落地后标成「与当前一致」：按钮还亮着就一定有人再点一次，
    //   而再点一次只会重复写库（后端允许，但它不是「没什么发生」）。
    seg.status = 'SAME'
    seg.before = seg.after
    // 四段都处理完才关弹窗 —— 关早了老师会以为「只改了一段」。
    const st = detailAiSug.value
    if (st && !st.segs.some((x) => canAdoptSeg(x))) {
      aiSugOpen.value = false
      dropAISug(it)
      activeSubNo.value = undefined
    }
  } catch (e) {
    ElMessage.error(`不能采纳：${(e as Error).message}`)
  } finally {
    adopting.value = false
  }
}

/**
 * 一次采纳**所有能采纳的段**（2026-11-16）。
 *
 * ★★ 整批是原子的：后端 `ai/apply-all/` 在一个事务里逐段写，
 *   任何一段被拦就整批回滚。前端循环调单段端点做不到这一点 ——
 *   第 2 段失败时第 1 段已经落库，老师只会看到「改了 1 段」。
 * ★ 只采纳 `SUGGESTED` 且有内容的段。`BLOCKED` 段本来就过不了写入口的
 *   判据，混进去会让整批全成不了 —— 而老师看着「4 段」点下去，
 *   得到的是「一段都没改」，那个结果无法解释。所以按钮上直接标了段数。
 * ★ 它与每段的「采纳」是**并列入口**，不是替代：不进这段逻辑就仍可逐段
 *   处理；已经逐段采纳过的段会变成 `SAME`，自然不计入这里的段数。
 * ★ 只有**真的有覆盖风险**时才弹确认（手改过 / 答案由模型重新作答）。
 *   没有风险还弹一次，老师两天后就会无脑确认，保护等于没有。
 */
async function adoptAllSegments(it: IngestItem | null): Promise<void> {
  // ★ 兜住「题被筛掉/切走」那一帧：footer 在弹窗里常驻，而
  //   `detailItem` 会先变 null、建议态后清 —— 不判空就是一次白屏。
  if (!it) return
  const segs = adoptableSegs.value
  if (!segs.length) return
  const subNo = activeSubNo.value

  const stale = segs.filter((s) => segStale(it, s, subNo))
  // ★ 答案段的两种来源风险完全不同：`format_only` 只规范写法，
  //   答案本身不变；否则是模型重新作答（会覆盖已有答案）。
  const answerByModel = segs.find(
    (s) => s.field === 'answer'
      && !(s.source_ref as Record<string, unknown> | undefined)?.format_only)
  if (stale.length || answerByModel) {
    const why: string[] = []
    if (stale.length) {
      why.push(`${stale.map((s) => SEG_LABEL[s.field]).join('、')}`
        + ' 在你生成建议后改过，采纳会覆盖这些改动')
    }
    if (answerByModel) why.push('答案由模型重新作答，会一并写入')
    try {
      await ElMessageBox.confirm(
        `${why.join('；')}。继续吗？`, '全部采纳',
        { type: 'warning', confirmButtonText: '仍然采纳' },
      )
    } catch {
      return
    }
  }

  adoptingAll.value = true
  try {
    mergeUpdatedItem(await I.applyAISuggestions(it.id, {
      segments: segs.map((s) => ({
        kind: s.field,
        text: s.after,
        // ★ 选项段必须带结构化载荷（与单段采纳同一理由：把 `after` 重新
        //   解析回选项会把多行选项拆错，而且不报错）。
        ...(s.field === 'options' ? { options: s.after_options ?? [] } : {}),
        sourceRef: (s.source_ref ?? {}) as Record<string, unknown>,
      })),
      subNo,
    }))
    const who = subNo ? `第 ${subNo} 问的` : ''
    ElMessage.success(`已采纳 ${segs.length} 段，${who}内容已更新`)
    // ★ 整批成功后弹窗直接关：四段都落地了，留着只会让人再点一次。
    aiSugOpen.value = false
    dropAISug(it)
    activeSubNo.value = undefined
  } catch (e) {
    // ★ 后端已整批回滚，这里**不许**把任何一段标成已采纳 ——
    //   标了就等于告诉老师「这段改好了」，而库里一个字没动。
    ElMessage.error(`不能全部采纳：${(e as Error).message}`)
  } finally {
    adoptingAll.value = false
  }
}

// ══════════════════════════════════════════════════════════════
//  D4 · 返回上一级（先把脏字段刷回去，再说「下次从这里继续」）
// ══════════════════════════════════════════════════════════════

async function goUp(): Promise<void> {
  // ★ 顺序不能反：先保存再提示。先提示「已自动保存」而后失败，
  //   老师就带着「已经存好了」的印象离开了，回来发现编辑没了。
  await flushAutoSaves()
  ElMessage.success('已自动保存，下次从这里继续')
  // ★★ 不上 `router.back()`（2026-11-01 真机验收改）：
  //   本页的「校对态 / 上传态」是**同一个路由的两种状态**，没有 URL
  //   参数可回退。用 back() 时两种人都拿不到想要的结果：
  //     · 从题库页点进来 → 被弹回题库页，看着像「按钮没反应」；
  //     · 直接打开链接 → history 上一页是登录页，直接被踢出去。
  //   所以「返回上一级」= 回到导入列表态（清掉当前批次）。批次已经逐题
  //   落库，回到列表后它会出现在「没做完的导入」里，正好接上。
  for (const url of Object.values(figUrls.value)) URL.revokeObjectURL(url)
  figUrls.value = {}
  batch.value = null
  items.value = []
  optRows.value = {}
  ans.value = {}
  selectedId.value = null
  filterMode.value = 'all'
  jumpSeq.value = null
  result.value = null
  originOpen.value = false
  originRebuildable.value = false
  void loadUnfinished()
  void loadTrainPending()
}

// ══════════════════════════════════════════════════════════════
//  E3 · 未完成的导入（下次从这里继续）
// ══════════════════════════════════════════════════════════════

/** 未完成批次的 `reason` → 一句话 + 语气 */
const REASON_SPEC: Record<string, { text: string; tone: 'ok' | 'warn' | 'danger' }> = {
  PARSING: { text: '正在解析', tone: 'ok' },
  IN_PROGRESS: { text: '还没做完', tone: 'warn' },
  HAS_GAP: { text: '中间有断号', tone: 'danger' },
  STALLED: { text: '停在半路', tone: 'danger' },
  COMPLETED: { text: '已完成', tone: 'ok' },
}

const unfinished = ref<I.IngestBatchRow[]>([])
/** 后端 `total`（**不是** `unfinished.value.length`）：页数要按全量算 */
const unfinishedTotal = ref(0)
const unfinishedBusy = ref(false)
/** 拉列表失败时如实显示，不当作「没有未完成任务」 */
const unfinishedError = ref('')

/**
 * C1（2026-11-04）：**后端分页**。
 *
 * ★★ 为什么不能「取全量再前端切片」：批次会越来越多，全量拉取在
 *   1000 批时是一次几十 MB 的请求；更糟的是「共 N 批」与页数会不一致
 *   （前端切片时 N 是数组长度，后端 total 是另一回事）。
 * ★ 换每页条数**必须回第 1 页**：停在第 3 页从 10 条切成 50 条，
 *   会直接跳过第 11–100 条，而界面上只显示「第 3 页」。
 */
const unfinishedPage = ref(1)
const unfinishedPageSize = ref(10)
const UNFINISHED_PAGE_SIZES = [10, 20, 50]
const unfinishedPageCount = computed(() => Math.max(
  1, Math.ceil(unfinishedTotal.value / Math.max(1, unfinishedPageSize.value)),
))

/**
 * G 组（方案 A）：待复核的自动记录条数。
 *
 * ★ 只在这里取一次、只用于显示 —— 训练页自己拉列表。
 * ★ 取失败**不静默置 0**：置 0 会让入口消失，老师以为没有待复核的；
 *   留 `null` 时模板 `v-if="trainPending > 0"` 同样不渲染，
 *   但错误要留痕（与 unfinishedError 同一口径）。
 */
const trainPending = ref(0)
const trainPendingError = ref('')

async function loadTrainPending(): Promise<void> {
  if (batch.value) return
  try {
    const r = await I.trainingPending(1)
    trainPending.value = r.count
    trainPendingError.value = ''
  } catch (e) {
    trainPendingError.value = (e as Error).message
  }
}

async function loadUnfinished(
  page = unfinishedPage.value,
  size = unfinishedPageSize.value,
): Promise<void> {
  if (batch.value) return
  unfinishedBusy.value = true
  unfinishedError.value = ''
  try {
    const safePage = Math.max(1, Math.floor(page) || 1)
    const safeSize = Math.max(1, Math.floor(size) || 10)
    const r = await I.listBatches({
      purpose: 'BANK',
      unfinished: true,
      limit: safeSize,
      offset: (safePage - 1) * safeSize,
    })
    unfinished.value = r.items
    unfinishedTotal.value = r.total
    unfinishedPage.value = safePage
    unfinishedPageSize.value = safeSize
    // ★ 删掉当前页最后一条后，后端会给空页 —— 退一页再拉，
    //   而不是让老师对着一张空列表以为「任务全没了」。
    if (!r.items.length && r.total > 0 && safePage > 1) {
      await loadUnfinished(Math.min(safePage - 1, Math.max(
        1, Math.ceil(r.total / safeSize))), safeSize)
    }
  } catch (e) {
    // ★ 不静默吞：失败与「没有未完成任务」是两件事，
    //   混在一起会让老师以为之前那批没了。
    unfinishedError.value = (e as Error).message
  } finally {
    unfinishedBusy.value = false
  }
}

/** 翻页（页码夹在 [1, 页数] 内，不许越界发出空查询） */
async function gotoUnfinishedPage(p: number): Promise<void> {
  const target = Math.min(Math.max(1, p), unfinishedPageCount.value)
  if (target === unfinishedPage.value) return
  await loadUnfinished(target)
}

/** 换每页条数 → 回第 1 页（理由见 `UNFINISHED_PAGE_SIZES` 上方） */
async function changeUnfinishedSize(n: number): Promise<void> {
  if (n === unfinishedPageSize.value) return
  await loadUnfinished(1, n)
}

function reasonOf(row: I.IngestBatchRow): { text: string; tone: 'ok' | 'warn' | 'danger' } {
  const k = row.reason ?? ''
  return REASON_SPEC[k] ?? { text: k || '未完成', tone: 'warn' }
}

function reasonTag(row: I.IngestBatchRow): 'danger' | 'warning' | 'info' {
  const t = reasonOf(row).tone
  return t === 'danger' ? 'danger' : t === 'warn' ? 'warning' : 'info'
}

/** 剩多少没处理：BANK 用 `pending`，MANUAL 用 `pending_items`（口径不同，别混） */
function pendingOf(row: I.IngestBatchRow): number {
  return row.pending ?? row.pending_items ?? 0
}

/** ★ F1：最后更新时间用相对说法（「3 小时前」），比一串 ISO 时间戳好读 */
function relativeTime(iso: string): string {
  if (!iso) return ''
  const t = new Date(iso).getTime()
  if (!Number.isFinite(t)) return ''
  const mins = Math.floor((Date.now() - t) / 60000)
  if (mins < 1) return '刚刚'
  if (mins < 60) return `${mins} 分钟前`
  const hours = Math.floor(mins / 60)
  if (hours < 24) return `${hours} 小时前`
  const days = Math.floor(hours / 24)
  if (days < 30) return `${days} 天前`
  return new Date(iso).toLocaleDateString('zh-CN')
}

/**
 * F1 任务管理：放弃剩余题目。
 *
 * ★ 确认文案必须说清后果（规则 1 的破坏性动作豁免）：
 *   未确认的题会被标丢弃。不说就是让老师点完才发现题没了。
 */
function abandonTip(row: I.IngestBatchRow): string {
  const n = pendingOf(row)
  return n
    ? `放弃这 ${n} 道没确认的题？它们会被标为丢弃，已确认的照常入库。`
    : '放弃这一批剩余题目？已确认的照常入库。'
}

/** ★ `kept_questions` 只能在删完才知道，所以确认文案里说的是「已入库的题会保留」
 *  ★★ 必须写「不可恢复」：后端是**硬删**（`ingest_batch` 没有 `deleted_at`），
 *     不写老师会以为只是从列表里拿掉。 */
function deleteTip(row: I.IngestBatchRow): string {
  return `删除任务「${row.title}」？不可恢复：未入库的题目和页表会一起删掉，`
    + '已入库的题保留。'
}

async function abandonTask(row: I.IngestBatchRow): Promise<void> {
  try {
    const r = await I.abandonBatch(row.id)
    ElMessage.success(`已放弃剩余：丢弃 ${r.discarded} 道，顺带入库 ${r.imported} 道`)
    await loadUnfinished()
  } catch (e) {
    ElMessage.error(`放弃失败：${(e as Error).message}`)
  }
}

async function removeTask(row: I.IngestBatchRow): Promise<void> {
  try {
    const r = await I.deleteBatch(row.id)
    // ★ 回执里带文件名：删错行时老师看这一句就能立刻发现（不可恢复）。
    //   `kept_questions` 照实说保留了几道，否则老师会以为全没了。
    ElMessage.success(
      `已删除「${r.filename || row.title}」（${r.deleted_items} 题 / `
      + `${r.deleted_pages} 页`
      + (r.kept_questions ? `，保留已入库的 ${r.kept_questions} 道题` : '')
      + '）')
    await loadUnfinished()
  } catch (e) {
    ElMessage.error(`删除失败：${(e as Error).message}`)
  }
}


/** 答案编辑状态（每题一份） */
interface AnsState {
  picked: string[]      // 选择题：选中的选项字母
  bool: boolean | null  // 判断题
  blanks: number        // 填空题的空数
  text: string          // 填空题：每行一个空的答案
}
const ans = ref<Record<number, AnsState>>({})

function toAns(it: IngestItem): AnsState {
  const a = it.answer as
    | { value?: string | string[] | boolean; blanks?: Array<{ accepted?: string[] }>; text?: string }
    | null
  if (it.qtype === 'TRUE_FALSE') {
    // ★ 判断题与选择题走同一套「选中项 = 答案」：
    //   true → A（正确），false → B（错误）
    return {
      picked: typeof a?.value === 'boolean' ? [a.value ? 'A' : 'B'] : [],
      bool: typeof a?.value === 'boolean' ? a.value : null,
      blanks: 1, text: '',
    }
  }
  if (it.qtype === 'FILL_BLANK') {
    const blanks = a?.blanks ?? []
    return {
      picked: [], bool: null,
      blanks: Math.max(1, blanks.length || (it.answer_raw ? 1 : 1)),
      text: blanks.map((b) => joinAccepted(b?.accepted)).join('\n'),
    }
  }
  if (SUBJECTIVE_QTYPES.has(it.qtype)) {
    return { picked: [], bool: null, blanks: 1, text: String(a?.text ?? it.answer_raw ?? '') }
  }
  const v = a?.value
  return { picked: Array.isArray(v) ? [...v] : v ? [String(v)] : [],
    bool: null, blanks: 1, text: '' }
}

/** 无选项题型：答案是一段文字（分析/计算/简答/作图/论述） */
const SUBJECTIVE_QTYPES = new Set([
  'ANALYSIS', 'CALCULATION', 'SHORT_ANSWER', 'DRAWING', 'ESSAY',
])

/** 这道题是否用「选项行 + 点选」形态（判断题也含在内） */
function hasOptionRows(it: IngestItem): boolean {
  return !SUBJECTIVE_QTYPES.has(it.qtype) && it.qtype !== 'FILL_BLANK'
}

function isPicked(it: IngestItem, label: string): boolean {
  return ans.value[it.id]?.picked.includes(label) ?? false
}

/**
 * ★★ 选中态 ⇄ 答案双向同步（2026-10-18 需求）。
 *
 * 选中项就是答案：点选后立刻写回 `it.answer` / `it.answer_raw`，
 * 保存时原样提交；后端返回后 `toAns()` 再按答案回填选中态。
 */
function syncAnswerFromPick(it: IngestItem): void {
  const st = ans.value[it.id]
  if (!st) return
  if (it.qtype === 'TRUE_FALSE') {
    const v = st.picked[0] === 'A' ? true : st.picked[0] === 'B' ? false : null
    st.bool = v
    it.answer = v == null ? null : { value: v }
    it.answer_raw = v == null ? '' : (v ? '对' : '错')
    return
  }
  if (!st.picked.length) {
    it.answer = null
    it.answer_raw = ''
    return
  }
  it.answer = { value: st.picked.length === 1 ? st.picked[0] : [...st.picked].sort() }
  it.answer_raw = st.picked.join('')
}

function pick(it: IngestItem, label: string): void {
  const st = ans.value[it.id]
  if (!st) return
  if (it.qtype === 'MULTIPLE_CHOICE') {
    st.picked = st.picked.includes(label)
      ? st.picked.filter((x) => x !== label)
      : [...st.picked, label].sort()
  } else {
    // 单选/判断：再点一次已选项可取消
    st.picked = st.picked.includes(label) ? [] : [label]
  }
  syncAnswerFromPick(it)
  scheduleAutoSave(it)
}

/** 从编辑状态生成后端要的 answer + answer_raw */
function buildAnswer(it: IngestItem): {
  answer: Record<string, unknown> | null
  raw: string
} {
  const st = ans.value[it.id]
  if (!st) return { answer: null, raw: it.answer_raw }
  if (it.qtype === 'TRUE_FALSE') {
    const v = st.picked[0] === 'A'
      ? true : st.picked[0] === 'B' ? false : null
    return v == null
      ? { answer: null, raw: '' }
      : { answer: { value: v }, raw: v ? '对' : '错' }
  }
  if (it.qtype === 'FILL_BLANK') {
    const lines = st.text.split('\n').map((x) => x.trim()).filter(Boolean)
    if (!lines.length) return { answer: null, raw: '' }
    return {
      answer: {
        blanks: lines.map((x, i) => ({
          index: i + 1, accepted: splitAccepted(x),
        })),
      },
      raw: lines.join('、'),
    }
  }
  if (SUBJECTIVE_QTYPES.has(it.qtype)) {
    const text = st.text.trim()
    return text
      ? { answer: { text }, raw: text }
      : { answer: null, raw: '' }
  }
  if (!st.picked.length) return { answer: null, raw: '' }
  return {
    answer: { value: st.picked.length === 1 ? st.picked[0] : st.picked },
    raw: st.picked.join(''),
  }
}

/** 难度标签（与难度打标页同一套口径） */
const DIFFICULTY_LABELS: Record<number, string> = {
  1: '很易', 2: '较易', 3: '中等', 4: '较难', 5: '很难',
}

/** 逐题确认进度 */
const progress = computed(() => {
  const total = items.value.length
  const done = items.value.filter(
    (x) => x.status === 'CONFIRMED' || x.status === 'EDITED').length
  const discarded = items.value.filter((x) => x.status === 'DISCARDED').length
  return { total, done, discarded, pending: total - done - discarded }
})

const canApply = computed(() =>
  !!batch.value && progress.value.done > 0
  && batch.value.status !== 'COMPLETED')

/**
 * 科目范围能不能改 —— 与后端 `pipeline.set_batch_scope` 的拒绝条件**逐条对应**。
 *
 * ★★ 为什么不「先让老师点、报错再说」：后端那两条拒绝（切题中 / 已完成）
 *   都不是可以当场挽救的错，弹一个 400 只教会老师「这个控件是坏的」。
 *   能提前判的就提前判，并把原因写在控件旁边。
 * ★ 后端仍必须独立再判一次（防绕过界面直接打接口），这里只是提示层。
 */
const scopeEditable = computed(() => {
  const st = batch.value?.status
  return !!st && st !== 'COMPLETED' && st !== 'UPLOADED' && st !== 'PARSING'
})
const scopeLockReason = computed(() => {
  const st = batch.value?.status
  if (st === 'COMPLETED') return '批次已完成，范围不能再改'
  if (st === 'UPLOADED' || st === 'PARSING') return '正在切题，完成后再改'
  return ''
})

/** 这道题能不能确认：知识点与难度都必须选（入库的前置条件） */
function ready(it: IngestItem): boolean {
  return it.node_id != null && it.difficulty != null
}

/**
 * 选项改为**独立输入框**（A/B/C/D 各一行），与题库编辑页一致。
 *
 * ★ 2026-10-17 需求方口径：识别后选项就应分开，不要让老师在
 *   一个文本框里改 `A.xxx B.yyy` —— 那种形态既容易改坏，也没法逐项挂图。
 */
interface OptRow { label: string; text: string }

function toRows(it: IngestItem): OptRow[] {
  // ★ 判断题固定 A=正确 / B=错误：选中项就是答案，不再单独给「对/错」按钮
  if (it.qtype === 'TRUE_FALSE') {
    return [
      { label: 'A', text: '正确' },
      { label: 'B', text: '错误' },
    ]
  }
  if (SUBJECTIVE_QTYPES.has(it.qtype) || it.qtype === 'FILL_BLANK') return []
  const rows: OptRow[] = (it.options ?? []).map((o) => ({
    label: o.label, text: o.content_text,
  }))
  // 选择题默认给满 4 行（缺的留空，老师可直接补）
  while (rows.length < 4) {
    rows.push({ label: String.fromCharCode(65 + rows.length), text: '' })
  }
  return rows
}

function optionsOf(it: IngestItem): Array<{ label: string; content_text: string }> {
  return (optRows.value[it.id] ?? [])
    .filter((r) => r.text.trim())
    .map((r) => ({ label: r.label, content_text: r.text.trim() }))
}

/**
 * 题型切换：选项行与答案形态必须跟着变。
 * ★ 选择题 → 判断题/主观题时清空旧答案，避免「A/B 选项答案」被当成
 *   判断题的布尔值或主观题文本提交（类型不兼容，入库会失败）。
 */
function onQtypeChange(it: IngestItem): void {
  it.answer = null
  it.answer_raw = ''
  optRows.value[it.id] = toRows(it)
  ans.value[it.id] = toAns(it)
  scheduleAutoSave(it)
}

function addOpt(it: IngestItem): void {
  const rows = optRows.value[it.id] ?? []
  const next = String.fromCharCode(65 + rows.length)
  rows.push({ label: next, text: '' })
  optRows.value[it.id] = rows
  scheduleAutoSave(it)
}

function removeOpt(it: IngestItem, index: number): void {
  const rows = optRows.value[it.id] ?? []
  const st = ans.value[it.id]
  // ★ 删除选项会重排字母：按「选项内容」把已选答案映射到新 label，
  //   否则选中态会指向另一个选项（选项与答案就不同步了）。
  const selectedTexts = new Set(
    (st?.picked ?? [])
      .map((label) => rows.find((r) => r.label === label)?.text ?? '')
      .filter(Boolean),
  )
  const kept = rows.filter((_, i) => i !== index)
  optRows.value[it.id] = kept.map((r, i) => ({
    label: String.fromCharCode(65 + i), text: r.text,
  }))
  if (st) {
    st.picked = (optRows.value[it.id] ?? [])
      .filter((r) => selectedTexts.has(r.text))
      .map((r) => r.label)
    syncAnswerFromPick(it)
  }
  scheduleAutoSave(it)
}

/**
 * 拉课程列表。
 *
 * ★★ 2026-11-15：**不再自动选第一门**。原来 `courses.value[0].id` 是
 *   「科目永远挂到机械基础」的起点 —— `Course.Meta.ordering` 是
 *   `["sort_order","id"]` 且两门课 sort_order 都是 0，于是 id=1 永远排第一；
 *   上传时前端就带着它，AI 自然只在这门的节点里找。
 *   「默认选一个」与「老师选了一个」在数据上长得一模一样，这是最坏的一种
 *   默认值。不选 = 全部科目，由 `uploadCourseIds` 空数组表达。
 */
async function loadCourses(): Promise<void> {
  try {
    const page = await listCourses()
    courses.value = page.items ?? []
  } catch (e) {
    ElMessage.error(`课程加载失败：${(e as Error).message}`)
  }
}

/** 科目 id → 名称（展示用；找不到就说 `科目 N`，不显示空白） */
function courseName(id: number): string {
  const c = courses.value.find((x) => x.id === id)
  return c ? c.name : `科目 ${id}`
}

/**
 * 批次的科目范围 → 给 AI 的课程上下文（`{{course_name}}`）。
 *
 * ★ 两个「重切」入口（浮窗的 AI 增强识别 / 弹窗的 AI 辅助）**必须传同一个值**：
 *   它俩调的是同一个后端函数、同一份 prompt，只有课程上下文不同的话，
 *   效果差异会被误读成「这个按钮不好用」。空串时模板按「本课程」理解。
 */
const scopeCourseLabel = computed<string>(() => {
  const ids = batch.value?.course_ids ?? []
  return ids.length ? ids.map((id) => courseName(id)).join(' + ') : ''
})

/** 知识点 id → 所属科目 id。多科目合并后，分组标题要靠它带科目名 */
const nodeCourseIds = ref<Record<number, number>>({})

/**
 * 按**当前批次的科目范围**拉知识点；范围为空 = 全部科目。
 *
 * ★★ 修前这里写死 `listKpNodes(1)`，全平台只认「机械基础」一门课 ——
 *   别的课的知识点一个都选不到，界面不报错，只是下拉里空空如也。
 *
 * ★ 为什么前端循环而不是新加一个「多科目知识点」端点：knowledge 侧的
 *   `courses/{id}/nodes/` 已经定了排序、字段与权限口径，新增端点会变成
 *   第二份口径（迟早与它分叉）。科目数是个位数，并发几个请求不值得造端点。
 *
 * ★★ 合并后必须记下每个节点属于哪门课（`nodeCourseIds`）：两门课都有
 *   「第一单元 · 任务一」，只用章节+任务当分组标题会出现**两个同名分组**，
 *   老师分不清是哪个科目的知识点。
 */
async function loadOptions(): Promise<void> {
  const ids = scopeCourseIds.value.length
    ? [...scopeCourseIds.value]
    : courses.value.map((c) => c.id)
  if (!ids.length) {
    nodes.value = []
    nodeCourseIds.value = {}
    return
  }
  nodesLoading.value = true
  try {
    const groups = await Promise.all(ids.map((id) => KM.listKpNodes(id)))
    const map: Record<number, number> = {}
    const rows: KnowledgeNodeRow[] = []
    groups.forEach((list, i) => {
      for (const n of list) {
        map[n.id] = ids[i]
        rows.push(n)
      }
    })
    nodes.value = rows
    nodeCourseIds.value = map
  } catch (e) {
    nodes.value = []
    nodeCourseIds.value = {}
    ElMessage.error(`知识点加载失败：${(e as Error).message}`)
  } finally {
    nodesLoading.value = false
  }
}

/**
 * 改当前批次的科目范围（校对页「科目」可改，2026-11-16）。
 *
 * ★★ 为什么这个下拉**必须回写批次**：2026-11-15 之前这里是个只改本地变量的
 *   下拉 —— 老师换了科目、批次上的范围一个字没变，重开又变回去，而且
 *   知识点候选也没跟着换。当时只好先改成只读标签（改不了至少不骗人）。
 *   现在有了 `PATCH /batches/{id}/`，它才重新可编辑。
 *
 * ★ 三种结果都要有明确反馈，不许静默：
 *   · 成功且无越界   → 「改为 N 门课」+ 重拉候选；
 *   · 成功但有越界题 → 先**问**一次（列出题号），授权后才清空并回执清了几道；
 *   · 失败           → 回滚到 `scopeSaved`，并说明失败原因。
 */
async function onScopeChange(next: number[]): Promise<void> {
  const id = batch.value?.id
  if (!id || scopeSaving.value) return
  scopeSaving.value = true
  try {
    let res: I.IngestScopeChange
    try {
      res = await I.updateBatchScope(id, next)
    } catch (e) {
      // ★ 只有「越界且未授权」这一种 400 才需要二次确认；
      //   其余（跨机构、批次在处理中…）直接报错，别拿确认框掩盖。
      const oos = e instanceof ApiError
        ? e.extra<Array<{ seq: number; reason: string }>>('out_of_scope')
        : undefined
      if (!oos?.length) throw e
      const seqs = oos.map((x) => x.seq)
      await ElMessageBox.confirm(
        `第 ${seqs.slice(0, 15).join('、')}${seqs.length > 15 ? ' 等' : ''} 题`
        + `（共 ${seqs.length} 题）的知识点不在新的科目范围里，继续会**清空**`
        + `这些题的知识点。`,
        '有题目的知识点超出新范围',
        { confirmButtonText: '清空并改范围', cancelButtonText: '取消', type: 'warning' },
      )
      res = await I.updateBatchScope(id, next, true)
    }
    applyScopeResult(res)
  } catch (e) {
    // ★ 回滚：`el-select` 在 change 之前就把 v-model 改了，
    //   不回滚的话界面会显示一个库里不存在的范围。
    scopeCourseIds.value = [...scopeSaved.value]
    if (e !== 'cancel' && e !== 'close') {
      ElMessage.error(`改科目范围失败：${(e as Error).message}`)
    }
    void loadOptions()
  } finally {
    scopeSaving.value = false
  }
}

/** 把服务端回执落到界面上（成功分支的唯一入口）。 */
function applyScopeResult(res: I.IngestScopeChange): void {
  scopeSaved.value = [...res.course_ids]
  scopeCourseIds.value = [...res.course_ids]
  if (batch.value) batch.value.course_ids = [...res.course_ids]
  // ★ 被清空的题要当场改掉本地状态：不清的话右侧「知识点」还显示旧值，
  //   老师会以为服务端没清，再点一次保存又把它写回去。
  for (const c of res.cleared) {
    const hit = items.value.find((x) => x.id === c.item_id)
    if (hit) (hit as { node_id: number | null }).node_id = null
  }
  const nameOf = res.course_ids.length
    ? res.course_ids.map(courseName).join(' + ')
    : '全部科目'
  if (res.cleared_count) {
    ElMessage.warning(
      `科目范围已改为「${nameOf}」，清空了 ${res.cleared_count} 道题的知识点，请重新选择`)
  } else {
    ElMessage.success(`科目范围已改为「${nameOf}」`)
  }
  // ★ 候选按新范围重拉 —— 不重拉的话下拉里还是旧范围的知识点，
  //   老师刚清空又得在错的候选里挑。
  void loadOptions()
}

/** 知识点按「科目 · 章节 · 任务」分组 —— 三级选择：科目范围 → 章节/任务 → 知识点 */
const nodeGroups = computed(() => {
  const m = new Map<string, { label: string; items: KnowledgeNodeRow[] }>()
  for (const n of nodes.value) {
    const key = `${n.chapter_seq ?? 0}|${n.task_id ?? 0}`
    if (!m.has(key)) {
      const cid = nodeCourseIds.value[n.id]
      m.set(key, {
        // ★ 单科目时不带科目名（全是同一门，重复 200 遍没有信息量）；
        //   多科目时必须有，否则分组标题会重名。
        label: [
          scopeCourseIds.value.length > 1 && cid != null ? courseName(cid) : '',
          n.chapter_name || '未分章',
          n.task_name || '未分任务',
        ].filter(Boolean).join(' · '),
        items: [],
      })
    }
    m.get(key)!.items.push(n)
  }
  return [...m.values()]
})

/** F2：切题进度快照（后端 `parse-progress/` 供数），null = 没在切 */
const parseProg = ref<I.IngestParseProgress | null>(null)
/** 本地记的上传开始时刻（`started_at` 要等后台线程起来才有，这一格用它） */
const parseStartedAt = ref(0)
/**
 * 已用时（秒）—— **真实计时**，不是补出来的百分比。
 *
 * ★★ 为什么必须有：`LAYOUT`（视觉兜底一次整卷模型调用）与 `EXTRACT`
 *   （扫描件逐页 OCR）这两格的 `total` 可能为 0，后端**拒绝**编百分比；
 *   而 4392 实测「切题 0%」挂 77 秒 —— 界面上没有任何东西在动，
 *   老师会以为卡死并重新上传（于是同一份卷子有两个批次）。
 *   计时是真的（`started_at` 与当前时刻相减），所以它不是假进度。
 * ★ 重算时机跟着轮询走（每 800ms 换一个新对象 → computed 失效重算）。
 */
const parseElapsed = computed(() => {
  const p = parseProg.value
  if (!p) return 0
  const base = p.started_at ? Date.parse(p.started_at) : parseStartedAt.value
  if (!base || Number.isNaN(base)) return 0
  return Math.max(0, Math.round((Date.now() - base) / 1000))
})
/** 切题失败/中断：进度条转红并给出可读原因，不许静默回到上传态 */
const parseFailed = ref(false)
/** 最后一次进度里的错误原文（进度条清空后仍要能报给老师） */
const parseErrText = ref('')
let parseTimer: number | null = null

function stopParseWatch(): void {
  if (parseTimer !== null) {
    clearInterval(parseTimer)
    parseTimer = null
  }
}

/**
 * 轮询切题进度直到收尾（F2 判据③：进度来源可追溯）。
 *
 * ★★ 为什么必须轮询：上传接口**只做归档+建行就返回**（`start_batch_async`），
 *   抽取/切题在后台线程跑。同步等到响应再进详情页，中间那 20–60 秒
 *   界面上就只有一个转圈 —— 那是「忙」不是「进度」。
 * ★ 终止条件只认后端状态：DONE / SUCCESS / FAILED / stale。
 *   **没有**「最多轮询 30 次就当成功」这种兜底 —— 那正是假进度。
 * ★ 超时保护仍要有（网络断了不能永远转），但超时后报「仍在处理」，
 *   并留一个「看结果」的出口，由老师决定，界面不替他下结论。
 */
function watchParse(batchId: number): Promise<void> {
  stopParseWatch()
  return new Promise((resolve) => {
    const deadline = Date.now() + PARSE_WATCH_TIMEOUT_MS
    parseTimer = window.setInterval(async () => {
      try {
        const p = await I.getParseProgress(batchId)
        parseProg.value = p
        parseErrText.value = p.error
          || (p.stale ? '切题进程中断（服务重启），请重新上传' : '')
        parseFailed.value = !!parseErrText.value
        const done = p.stage === 'DONE' || p.status === 'SUCCESS'
          || p.status === 'FAILED' || p.stale || !!p.error
        if (done) { stopParseWatch(); parseProg.value = null; resolve(); return }
      } catch {
        // ★ 单次轮询失败不当成切题失败：可能是网络抖一下。
        //   只有超时才收尾，且收尾时报的是「读不到进度」，不是「切题失败」。
      }
      if (Date.now() > deadline) {
        stopParseWatch()
        parseProg.value = null
        resolve()
      }
    }, PARSE_POLL_MS)
  })
}

/** 轮询间隔 800ms：切题典型 20–60s，即 25–75 次请求，开销可接受 */
const PARSE_POLL_MS = 800
/** 5 分钟兜底：OCR 大卷可能慢，但不能永远转圈 */
const PARSE_WATCH_TIMEOUT_MS = 5 * 60 * 1000

async function upload(): Promise<void> {
  if (!file.value) {
    ElMessage.warning('先选一个文件（Word / 电子版 PDF / Excel）')
    return
  }
  uploading.value = true
  result.value = null
  parseFailed.value = false
  parseStartedAt.value = Date.now()
  parseProg.value = { run_id: null, status: 'RUNNING', stage: 'UPLOAD',
    stage_label: '上传中', done: 0, total: 0, percent: null, stale: false,
    error: '', started_at: null }
  try {
    const r = await I.uploadPaper(
      file.value, aiScope.value, 'BANK',
      uploadCourseIds.value, answerFile.value)
    // ★ 上传字节本身已经结束，接下来是后端抽取/切题 —— 转由轮询供数
    await watchParse(r.batch_id)
    if (parseFailed.value) {
      // ★ 失败也进详情页：批次行在库里，老师要能看到它并决定重传或放弃。
      //   但不许报成「切好了」。
      await openBatch(r.batch_id)
      ElMessage.error(`切题未成功：${parseErrText.value || '请重新上传'}`)
    } else {
      await openBatch(r.batch_id)
      uploadOpen.value = false
      // ★ 成功后清空答案文件槽位：留着上一批的册子，下次上传会
      //   **静默**把它配到另一份试卷上 —— 而界面上看不出配错了。
      answerFile.value = null
      // ★★ C4（2026-11-04）：这里原来读 `r.detected` —— 那是**上传响应**
      //   里的字段，而 `start_batch` 在切题尚未发生时就返回，只能固定写 0
      //   （`pipeline.py` 原注释：「给一个假的题数没有任何意义」）。
      //   于是切题成功、界面却说「已切出 0 道」。
      // ★ 真值在 `batch.detected_count`（`openBatch` 已经把详情拉回来）；
      //   冗余列没写的老批次退回按 `IngestItem` 非组头行现算 ——
      //   两处都是同一份事实，不是估算，也不许再退回 `r.detected`。
      const detected = batch.value?.detected_count ?? 0
      const cutCount = detected > 0
        ? detected
        : items.value.filter((x) => x.kind !== 'group').length
      // ★ G4：AI 在后台跑，这时候**不能说「AI 已补好」**（那是假话）。
      //   说「正在后台补」，老师就知道可以边看边等，不必刷新重传。
      const acts = r.ai_job?.actions?.length ?? 0
      ElMessage.success(acts
        ? `已切出 ${cutCount} 道题，AI 正在后台补 ${acts} 项，可先逐题校对`
        : `已切出 ${cutCount} 道题，请逐题定难度与知识点后确认`)
    }
  } catch (e) {
    ElMessage.error(`上传/切题失败：${(e as Error).message}`)
  } finally {
    uploading.value = false
    stopParseWatch()
    parseProg.value = null
  }
}


/**
 * 打开批次。
 *
 * ★ F1 判据①：`focusSeq` 缺省时落在第一道**非组头**题；
 *   传了就定位到那一题（「继续」走 `next_seq`、「看缺口」走 `missing_seqs[0]`）。
 *   ★ 定位用的题号由**后端**给（列表行 `next_seq` / `missing_seqs`），
 *     前端不重算「哪道题没做完」—— 那是任务状态，后端唯一事实源。
 */
async function openBatch(id: number, focusSeq?: number): Promise<void> {
  const b = await I.getBatch(id)
  batch.value = b
  items.value = b.items ?? []
  // ★ 科目范围随批次走（2026-11-15）：上传时选了几门，校对页的知识点候选
  //   就只在这几门里。`[]` = 全部科目。
  //   ★ 只认 `Array.isArray()`，不写 `b.course_ids ?? []`：后者把「后端没给」
  //     伪装成「全部科目」，于是下拉里出现范围外的知识点，而没人知道为什么。
  scopeCourseIds.value = Array.isArray(b.course_ids) ? [...b.course_ids] : []
  // ★ 同时记一份「服务端确认过的」：改范围失败要回滚到它，
  //   否则界面会留下一个库里并不存在的范围（见 `scopeSaved` 的注释）。
  scopeSaved.value = [...scopeCourseIds.value]
  void loadOptions()
  // ★ 换批次要收掉上一批的浮窗：它的位置与对比卡属于上一批的题。
  //   判据（能不能重建页图）也随之作废，等下面的探针回来再定。
  originOpen.value = false
  originRebuildable.value = false
  optRows.value = {}
  ans.value = {}
  for (const it of items.value) {
    optRows.value[it.id] = toRows(it)
    ans.value[it.id] = toAns(it)
  }
  selectedId.value = (items.value.find((x) => x.kind !== 'group')
    ?? items.value[0])?.id ?? null
  mobileDetail.value = false
  filterMode.value = 'all'
  // 换批次回到列表模式，并收掉上一批的放大预览：那个 id 在新批次里不存在。
  listMode.value = 'list'
  sheetPreviewId.value = null
  jumpSeq.value = null
  if (focusSeq != null) {
    jumpSeq.value = focusSeq
    jumpToSeq()
  }
  void preloadThumbnails()
  // ★ 「原题预览」按钮的渲染判据（这批有没有留档源文件）。
  //   与重切题弹窗共用 `pages/` 这一个来源，不自己猜。
  void loadOriginGate(id)
  // ★ 每次打开批次都探一次 AI 进度：老师可能刚关过页面，
  //   后台还在跑（进度在库里，不在这个组件的内存里）。
  void startAIWatch(id)
}

// ══════════════════════════════════════════════════════════════
//  AI 后台进度（G4）
// ══════════════════════════════════════════════════════════════
//
// ★★ 为什么必须轮询、而不是「上传响应里等答案」：
//   切题同步返回、AI 异步补。上传响应里 `items[].answer` 那时是空的，
//   这是**设计**，不是丢数据。若页面以「有没有答案」判断是否处理完，
//   这页就会一直显示「AI 没跑」，而实际后台正在跑。
//
// ★ 为什么只在 `done` 推进时重拉题目：一次重拉会把整份 `items` 换掉，
//   老师正在改的题干会被覆盖。只在「有新的题被补完」时拉，并先 flush
//   防抖中的自动保存 —— 这条路径也不能静默丢编辑。
//
// ★ 退避 1s→2s→3s 封顶：固定 1s 在 40 题 × 30s 的场景下是 1200 次请求，
//   全打在同一个老师身上毫无意义。
const aiProg = ref<I.IngestAIProgress | null>(null)
/** 正在观察哪个批次。★ 用它判断「回来的响应还是不是当前批次」 */
const aiWatchId = ref<number | null>(null)
let aiTimer: number | null = null
let aiDelay = 1000
let aiLastDone = -1
let aiLastMerge = 0

/** 还没结束（`''` = 从没跑过，不算进行中） */
function aiRunning(p: I.IngestAIProgress | null): boolean {
  return !!p && (p.status === 'PENDING' || p.status === 'RUNNING')
}

/** 进度条文案。★ 不写「AI 处理中 0/0」——那和「卡死」长得一样 */
const aiProgressText = computed(() => {
  const p = aiProg.value
  if (!p) return ''
  if (p.status === 'PENDING') return 'AI 已排队，正在准备…'
  if (p.status === 'RUNNING') {
    if (!p.total) return 'AI 正在读取题目…'
    return `AI 处理中 ${p.done}/${p.total}`
  }
  if (p.status === 'SUCCESS') return `AI 已处理完 ${p.done} 道`
  if (p.status === 'PARTIAL') {
    // ★ 失败数由下面那条 `imp__aibar-sub` 单独说 —— 这里再带一句
    //   会渲染成「2 道没成功 2 道没成功」（2026-11-22 截图实证）。
    return `AI 已处理 ${p.done} 道`
  }
  if (p.status === 'FAILED') return 'AI 处理中断'
  if (p.status === 'CANCELLED') return 'AI 已取消'
  return ''
})

/** 进度百分比。★ `total=0` 时给 0，不给 NaN，也不给 100 */
const aiPercent = computed(() => {
  const p = aiProg.value
  if (!p || !p.total) return 0
  return Math.min(100, Math.round((p.done / p.total) * 100))
})

/** 进度条配色。★ 失败用 `exception`（红），有失败项用 `warning`（黄） */
const aiBarStatus = computed<'' | 'success' | 'warning' | 'exception'>(() => {
  const p = aiProg.value
  if (!p) return ''
  if (p.status === 'SUCCESS') return 'success'
  if (p.status === 'FAILED') return 'exception'
  if (p.status === 'PARTIAL') return 'warning'
  return ''
})

/** 能不能重跑：中断（`FAILED`）或有题没做成（`PARTIAL`）才有意义 */
const canRerun = computed(() => {
  const s = aiProg.value?.status
  return s === 'FAILED' || s === 'PARTIAL'
})

/** 手动刷新已补好的结果：只并字段，不重开观察（否则进度条会闪一下消失） */
function refreshAIItems(): void {
  if (batch.value) void mergeAIFields(batch.value.id)
}

function stopAIWatch(): void {
  if (aiTimer !== null) {
    window.clearTimeout(aiTimer)
    aiTimer = null
  }
  // ★ 置空观察目标：在途的响应回来时会因 `aiWatchId !== batchId` 被丢弃，
  //   不会把上一批的进度写到当前批次上。
  aiWatchId.value = null
  aiDelay = 1000
  aiLastDone = -1
}

function scheduleAI(batchId: number): void {
  if (aiTimer !== null) window.clearTimeout(aiTimer)
  aiTimer = window.setTimeout(() => {
    aiTimer = null
    void pollAI(batchId)
  }, aiDelay)
  aiDelay = Math.min(3000, aiDelay + 1000)
}

/**
 * 把后台补好的字段并回来。**只并 AI 拥有的字段**。
 *
 * ★ `status` 一律不并：老师可能刚确认过，后台并不知道。
 * ★ 老师动过的题（`editVersion` 有记录，或已不是 `PENDING`）只并
 *   告警与建议 —— 那两项是「AI 说了什么」，不是「题目内容」。
 */
async function mergeAIFields(batchId: number): Promise<void> {
  await flushAutoSaves()
  let fresh: IngestBatch
  try {
    fresh = await I.getBatch(batchId)
  } catch {
    return
  }
  if (aiWatchId.value !== batchId) return
  for (const inc of fresh.items ?? []) {
    const local = items.value.find((x) => x.id === inc.id)
    if (!local) continue
    const untouched = (editVersion[local.id] ?? 0) === 0
      && local.status === 'PENDING'
    if (untouched) {
      // ★ 只并这五项：它们是 AI 补的内容。`status` 一定不并（老师可能刚
      //   确认过），`stem_text`/`options`/`qtype` 也不并 —— 那是切题结果，
      //   后台不会碰，并回来只会把老师改过的字覆盖掉。
      local.answer = inc.answer
      local.answer_raw = inc.answer_raw
      local.explanation = inc.explanation
      local.node_id = inc.node_id
      local.difficulty = inc.difficulty
      ans.value = { ...ans.value, [inc.id]: toAns(local) }
    }
    // ★ 告警与建议对**所有**题都并：这是「AI 说了什么」，
    //   不是「题目内容」，覆盖它不会丢老师的编辑。
    local.warnings = inc.warnings
    local.ai_suggestions = inc.ai_suggestions
  }
}

async function pollAI(batchId: number): Promise<void> {
  if (aiWatchId.value !== batchId) return
  let p: I.IngestAIProgress
  try {
    p = await I.getAIProgress(batchId)
  } catch {
    // ★ 网络抖动不该让进度条消失：退避继续探，而不是清空状态。
    //   真的断了会在下一次成功时自愈；不提示是因为这不是老师的问题。
    if (aiWatchId.value === batchId) scheduleAI(batchId)
    return
  }
  if (aiWatchId.value !== batchId) return
  aiProg.value = p
  const terminal = !aiRunning(p)
  // ★ 节流：40 题会触发 40 次「整批重拉」，每次都要把全部题目传一遍。
  //   2 秒内的多次推进合成一次；**终态一定拉**（否则最后几道题的内容
  //   要等下一次轮询才出现，而那时已经没有下一次了）。
  if (p.done !== aiLastDone
      && (terminal || Date.now() - aiLastMerge > 2000)) {
    aiLastDone = p.done
    aiLastMerge = Date.now()
    await mergeAIFields(batchId)
  }
  if (aiRunning(p)) {
    scheduleAI(batchId)
    return
  }
  if (p.status === 'PARTIAL' || p.status === 'FAILED') {
    // ★ 别只说「失败」：老师要知道是**能改**还是**要去充值**
    ElMessage.warning(p.error || 'AI 没全部完成，未处理的题请手动补充')
  }
}

/** 打开批次 / 上传后调用。★ 无任务记录时静默返回（老批次本来就没跑过） */
async function startAIWatch(batchId: number): Promise<void> {
  stopAIWatch()
  aiWatchId.value = batchId
  aiProg.value = null
  await pollAI(batchId)
}

/**
 * 后台动作名 → 批量接口的动作名。
 *
 * ★ 两套枚举**故意不统一**：`ai_job` 里叫 `explain`（逐题生成解析），
 *   批量接口里叫 `explanation`（缺就生成、有就只补推理）。硬统一成
 *   一个名字会让「生成」与「优化」这两种语义混在一起 —— 而它们的
 *   扣费与幂等性都不一样。这里只做一次显式映射。
 */
const AI_TO_BULK: Record<string, I.BulkAction> = {
  answer: 'answer',
  node: 'node',
  difficulty: 'difficulty',
  explain: 'explanation',
}

/**
 * 重跑：**走已有批量接口**，不新写一套。
 *
 * ★ 只在 `FAILED`（进程中断）或 `PARTIAL`（有题没做成）时提供。
 *   不做自动续跑 —— 那会在老师不知情的情况下再扣一遍积分，
 *   而这件事没有撤销路径。
 */
const aiRerunning = ref(false)
async function rerunAI(): Promise<void> {
  if (!batch.value) return
  const acts = ((aiProg.value?.actions?.length
    ? aiProg.value.actions : aiScope.value) as string[])
    .map((a) => AI_TO_BULK[a])
    .filter((a): a is I.BulkAction => !!a)
  const targets = items.value.filter((x) => x.kind !== 'group')
  if (!acts.length || !targets.length) {
    ElMessage.warning('这批没有可重跑的 AI 项，请用「批量操作」逐题处理')
    return
  }
  aiRerunning.value = true
  try {
    const r = await I.bulkAI(batch.value.id, {
      itemIds: targets.map((x) => x.id),
      actions: acts,
    })
    await flushAutoSaves()
    await openBatch(batch.value.id)
    const done = Object.entries(r.summary)
      .filter(([k]) => k.endsWith('_ok'))
      .reduce((s, [, v]) => s + v, 0)
    ElMessage.success(`AI 重跑完成：${done} 项有结果`)
  } catch (e) {
    const err = e as { status?: number; message?: string }
    // ★ 402 = 余额不足，整批一道都没发。说清是钱的问题，别让老师以为 AI 坏了
    ElMessage.error(err.status === 402
      ? (err.message || '积分余额不足，AI 未执行')
      : `AI 重跑失败：${err.message || '未知原因'}`)
  } finally {
    aiRerunning.value = false
  }
}

async function save(
  it: IngestItem,
  status?: 'CONFIRMED' | 'DISCARDED',
  opts: { silent?: boolean; auto?: boolean } = {},
): Promise<boolean> {
  saving.value = { ...saving.value, [it.id]: true }
  const version = editVersion[it.id] ?? 0
  try {
    // ★★ 整题（`kind === 'multi'`）：答案与选项都**不存在这一层**（2026-11-07）
    //   · `answer` 必须传 `{}`：父题答案是后端 `_sub_answer_of()` 从小问派生的
    //     派生量，这里再传一份 `buildAnswer()` 的结果，两处必然分叉 ——
    //     后端会按「两处答案」拒掉，而界面只会说「保存失败」；
    //   · `options` 传 `[]`：选项在小问各自的 `options` 里，父题带 ABCD 会让
    //     `create_question` 把整道分析题当选择题去查选项数；
    //   · 小问整份提交，序号由后端 `_renumber_sub_questions()` 重排 ——
    //     前端删了第 2 问后仍可能传 1/3/4，前端自己编号的后果是
    //     「保存成功、入库时才报序号不连续」。
    const multi = it.kind === 'multi'
    const built = buildAnswer(it)
    const patch: I.ItemPatch = {
      stem_text: it.stem_text,
      qtype: it.qtype,
      answer: multi ? {} : built.answer,
      answer_raw: multi ? '' : built.raw,
      explanation: it.explanation,
      node_id: it.node_id,
      difficulty: it.difficulty,
      // ★ 判断题提交规范两选项；主观题不提交选项
      options: multi ? [] : (hasOptionRows(it) ? optionsOf(it) : []),
    }
    if (multi) patch.sub_questions = it.sub_questions ?? []
    if (status) patch.status = status
    if (status === 'CONFIRMED' && !ready(it)) {
      if (!opts.silent) {
        ElMessage.warning('确认前请先选好知识点与难度（入库的前置条件）')
      }
      return false
    }
    // ★ 选择题应有 4 个选项、判断题答案必须选「对/错」：
    //   这两条不拦保存，但确认时必须让老师看到问题（否则入库才失败）
    if (status === 'CONFIRMED') {
      if (it.qtype === 'SINGLE_CHOICE' && (patch.options ?? []).length !== 4) {
        if (!opts.silent) {
          ElMessage.warning(`这题有 ${(patch.options ?? []).length} 个选项，选择题应为 4 个`)
        }
        return false
      }
      if (it.qtype === 'TRUE_FALSE' && built.answer == null) {
        if (!opts.silent) {
          ElMessage.warning('判断题请先点选「A. 正确」或「B. 错误」')
        }
        return false
      }
      if (multi) {
        // ★ 整题的「答案」= 每个小问各有答案，父题自己没有。
        //   这里必须逐问点名 —— 只说「请填写参考答案」，老师会去题干框里
        //   找答案，而题干框本来就不该有答案。
        const subs = it.sub_questions ?? []
        if (!subs.length) {
          if (!opts.silent) {
            ElMessage.warning('这道题没有小问，整题入库会被拒（先重新切题或手动添加小问）')
          }
          return false
        }
        const missing = subs.filter((s) => !hasSubAnswer(s)).map((s) => s.no)
        if (missing.length) {
          if (!opts.silent) {
            ElMessage.warning(`第 ${missing.join('、')} 问还没填答案，整题入库会被拒`)
          }
          return false
        }
      } else if (!built.answer) {
        if (!opts.silent) {
          ElMessage.warning(SUBJECTIVE_QTYPES.has(it.qtype)
            ? '请先在下方填写参考答案（主观题）' : '请先设置答案')
        }
        return false
      }
    }
    if (status === 'DISCARDED') patch.discard_reason = '校对时丢弃'
    const updated = await I.patchItem(it.id, patch)
    // ★ 自动保存竞态保护：请求期间老师又改了，就不用旧响应覆盖新草稿
    if ((editVersion[it.id] ?? 0) === version) {
      const i = items.value.findIndex((x) => x.id === it.id)
      if (i >= 0) items.value[i] = updated
      optRows.value[it.id] = toRows(updated)
      ans.value[it.id] = toAns(updated)
    }
    savedFlash.value = { ...savedFlash.value, [it.id]: true }
    window.setTimeout(() => {
      savedFlash.value = { ...savedFlash.value, [it.id]: false }
    }, 1600)
    if (!opts.silent) {
      ElMessage.success(status === 'CONFIRMED' ? '已确认' : '已保存')
    }
    return true
  } catch (e) {
    if (!opts.silent) {
      ElMessage.error(`保存失败：${(e as Error).message}`)
    }
    return false
  } finally {
    saving.value = { ...saving.value, [it.id]: false }
  }
}

async function discard(it: IngestItem): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `丢弃第 ${it.seq} 题？丢弃的题不会入库。`, '确认丢弃',
      { confirmButtonText: '丢弃', cancelButtonText: '取消', type: 'warning' })
  } catch {
    return
  }
  await save(it, 'DISCARDED')
}

async function apply(): Promise<void> {
  if (!batch.value) return
  const done = progress.value.done
  const pend = progress.value.pending
  // ★ 只有上传时勾了「生成解析」才会真的调 AI；未勾选时后端也拒绝调用
  const useExplain = explainMissing.value && aiScope.value.includes('explain')
  try {
    await ElMessageBox.confirm(
      `将入库 **${done}** 道已确认的题${pend ? `；还有 ${pend} 道未确认，会被跳过（不会入库）` : ''}。` +
      (useExplain ? '\n缺解析的题会调用 AI 生成解析（每道约 0.002 元）。' : ''),
      '确认入库',
      { confirmButtonText: '确认入库', cancelButtonText: '再看看', type: 'warning' })
  } catch {
    return
  }
  applying.value = true
  try {
    result.value = await I.applyBatch(batch.value.id, {
      explain_missing: useExplain,
    })
    const r = result.value
    if (r.failed) {
      ElMessage.warning(`入库 ${r.created} 道；失败 ${r.failed} 道（见下方清单）`)
    } else {
      ElMessage.success(`入库 ${r.created} 道（跳过 ${r.skipped} 道）`)
    }
    await openBatch(batch.value.id)
  } catch (e) {
    ElMessage.error(`入库失败：${(e as Error).message}`)
  } finally {
    applying.value = false
  }
}

/**
 * 配图挂载点的中文说明（枚举→中文的唯一真源在 `utils/figureLabel`）。
 *
 * ★★ 为什么这里要单独包一层（2026-11-02 真机验收发现）：
 *   题组头（`kind === 'group'`）的配图**入库时一律变成「组的材料图」**，
 *   后端两处都强制改写挂载点：
 *     · `pipeline.apply_batch` —— 组头配图走
 *       `QuestionGroupService.create_group(figure_asset_ids=...)`；
 *     · `move_figure` —— `if kind == "group": point = "MATERIAL"`。
 *   也就是说库里那条 `STEM` 只是**暂存值**，界面上印「题干」是印错了：
 *   老师会以为这张图会跟着组里某道小题的题干走，实际它印在组材料区。
 *   ★ 错的形态和老缺陷同源 —— 界面说的与落库的不一致，而且**不报错**。
 *   ★ 不改 `figureLabel.ts`：那个工具被图库/题目详情共用，它们没有「题组头」
 *     这个概念；「组头即材料」是导入页的语义（依赖 `kind`）。
 */
function attachLabel(it: IngestItem, point?: string | null): string {
  if (it.kind === 'group') return figureAttachLabel('MATERIAL')
  return figureAttachLabel(point)
}
/** 归属方法的汉语说明（`SEQUENCE` 这类枚举不许印给老师） */
/**
 * 这张图的归属要不要老师确认。
 *
 * ★ 判据以后端 `needs_review` 为准；存量数据没这个字段（45 张 `SEQUENCE`），
 *   按 `binding_method` 兜一层 —— 两种都是「猜的」，不该长得像已确认。
 * ★ 不按 `binding_confidence` 判：存量 0.60 是历史值，阈值一旦改动，
 *   界面就会在没人改数据的情况下突然全变「待确认」或全变「已确认」。
 */
function figureNeedsReview(f: IngestItem['figures'][number]): boolean {
  // ★ 第七轮：老师明确确认过的，**不再按 `binding_method` 兜底判**。
  //   不清这条，确认后标签还在（`binding_method` 仍是 SEQUENCE），
  //   表现是「点了确认、按钮转一圈、标签照旧」—— 最容易被当成没保存。
  if (f.confirmed_at) return false
  if (f.needs_review) return true
  return f.binding_method === 'SEQUENCE' || f.binding_method === 'AMBIGUOUS'
}

function figureKey(it: IngestItem, index: number): string {
  return `${it.id}:${index}`
}

/** 选项图在本题 figures 里的下标（没有则 -1） */
function optionFigureIndex(it: IngestItem, label: string): number {
  return (it.figures ?? []).findIndex(
    (f) => f.attach_point === `OPTION_${label}`)
}

function optionFigureUrl(it: IngestItem, label: string): string {
  const i = optionFigureIndex(it, label)
  return i >= 0 ? (figUrls.value[figureKey(it, i)] ?? '') : ''
}

/** 应用一次归属调整（拖拽与「指定题目」共用） */
async function applyFigureMove(
  source: IngestItem, index: number, targetSeq: number,
): Promise<void> {
  if (!targetSeq || targetSeq === source.seq) return
  const target = items.value.find((x) => x.seq === targetSeq)
  if (!target) return
  const key = figureKey(source, index)
  movingFigure.value = { ...movingFigure.value, [key]: true }
  try {
    const body: { target_seq: number; attach_point?: string } = {
      target_seq: targetSeq,
    }
    const att = figAttach.value[key]
    if (att) body.attach_point = att
    const r = await I.moveFigure(source.id, index, body)
    const si = items.value.findIndex((x) => x.id === r.source.id)
    const ti = items.value.findIndex((x) => x.id === r.target.id)
    if (si >= 0) items.value[si] = r.source
    if (ti >= 0) items.value[ti] = r.target
    // ★★ 两张题的配图 index 都变了 → 两张的预览缓存都要作废并重取。
    //   只删不重取就是「改完了还显示旧图」；只重取不删就是「显示错的图」。
    void refreshFigurePreview(r.source)
    void refreshFigurePreview(r.target)
    savedFlash.value = {
      ...savedFlash.value, [r.source.id]: true, [r.target.id]: true,
    }
    window.setTimeout(() => {
      savedFlash.value = {
        ...savedFlash.value, [r.source.id]: false, [r.target.id]: false,
      }
    }, 1600)
    ElMessage.success(`配图已调整到第 ${targetSeq} 题`)
  } catch (e) {
    ElMessage.error(`调整配图失败：${(e as Error).message}`)
  } finally {
    movingFigure.value = { ...movingFigure.value, [key]: false }
  }
}

/**
 * 确认这张素材挂对了（第七轮）。
 *
 * ★ 只清核对界面的「待确认」标签，**不改变组卷门禁** —— 入库后的
 *   `QuestionImage` 仍是待确认，仍要在题库侧确认一次。界面上不写
 *   「确认后即可组卷」，那句话是假的。
 * ★ 已入库的题不给这个按钮：那时清标记对组卷没有任何影响，
 *   按钮留着就是「点了有反馈、实际没作用」。
 */
const confirmingFigure = ref<Record<string, boolean>>({})

/**
 * 一键分割（第七轮）：对「选项图组」那张拼图，切出 A/B/C/D 并让老师确认。
 * ★ 只对有 `montage_candidate` 的图显示入口 —— 那是后端给出的
 *   「这张宽幅图里并排放着几个选项图」判据，前端不许自己按宽高比猜。
 */
const splitOpen = ref(false)
const splitIndex = ref(0)
const splitItem = computed(() => selectedItem.value)

function openSplit(index: number) {
  if (!batch.value) return
  splitIndex.value = index
  splitOpen.value = true
}

/**
 * 「调整」（第九轮）：对着某一张图重新框选。
 *
 * ★ 与「一键分割」的分工：
 *   · 一键分割 = 只拆、不改框，适合「这张拼图分得对，就想拆开」；
 *   · 调整     = 进框选页，**框不对就自己改**，再决定「裁剪」还是「分割选项」。
 *   老师报的原话是「一键分割拆得不对时没有别的路」—— 而拆不对的根因
 *   十有八九是那张图的框本身就不准（整页识别时把相邻一张也框进来了）。
 *   所以这个入口不能只是把预览放大，必须能改框。
 *
 * ★ 复用 `FigureCropDialog` 的 `adjust` 意图（侧栏配图区同一个弹窗；
 *   素材管理抽屉已在第十一轮删除）：
 *   已经承载了「预填原框 + 默认不保留原图 + 一换多的收尾」，
 *   另写一个只读预览弹窗就是第二套口径。
 */
const adjustOpen = ref(false)
const adjustIndex = ref<number | null>(null)
const adjustItem = computed(() => selectedItem.value)
/**
 * 裁剪弹窗的入口意图（`add` = 整页框选加新图；`adjust` = 改这一张）。
 * ★ 两个入口共用一个弹窗实例，但语义不同 —— 见 `FigureCropDialog` 的 props。
 */
const cropIntent = ref<'add' | 'adjust'>('adjust')

function openAdjust(index: number) {
  if (!batch.value || !adjustItem.value) return
  cropIntent.value = 'adjust'
  adjustIndex.value = index
  adjustOpen.value = true
}

// ══════════════════════════════════════════════════════════
//  配图的添加 / 删除 / 挂载（第十一轮：从「素材管理」抽屉搬进侧栏）
// ══════════════════════════════════════════════════════════
//
// ★★ 为什么搬进来、并把那个抽屉删掉：
//   抽屉打开时盖住 62vw，而老师的动作是「看一眼这题有多少图 → 改一张 →
//   回头看题干对不对」。改一次就要关抽屉、回详情、再开抽屉 ——
//   三次往返全花在开关上。侧栏本来就在题干旁边，图也在侧栏里。
//   ★ 抽屉里唯一不是「单张图」的操作是「撤销自动拆分」（整组撤销），
//     它挪到面板底部一行小字：能力不丢，也不占动作行。

/** 挂载点。★ 组头只有一个合法值 —— 后端 `move_figure` 会静默改写成 MATERIAL。 */
type MountPoint = { value: string; label: string }
const MOUNT_POINTS: MountPoint[] = [
  { value: 'STEM', label: '题干图' },
  { value: 'MATERIAL', label: '材料图' },
  { value: 'OPTION_A', label: '选项 A' },
  { value: 'OPTION_B', label: '选项 B' },
  { value: 'OPTION_C', label: '选项 C' },
  { value: 'OPTION_D', label: '选项 D' },
]

/**
 * 这道题可选的挂载点。
 *
 * ★★ 整题（`kind=multi`）要能挂到**指定小问**（2026-11-16）：
 *   `SUB_n` 这个挂点在数据层早就有（切题会自动写、小问重排会跟着搬家），
 *   但下拉里一直没有 —— 老师只能靠自动归属，改不动。
 *   少这一项的表现是「图明明是第 3 问的，却只能挂题干」。
 *
 * ★ 只列**真实存在**的小问位：`SUB_7` 挂在一道只有 2 问的题上，后端会
 *   400（「这题只有 2 个小问」），界面不该先给一个点了就报错的选项。
 * ★ 组头（共用材料）没有小问，也不该多出这些位。
 */
function mountOptions(it: IngestItem): MountPoint[] {
  if (it.kind === 'group') {
    return MOUNT_POINTS.filter((m) => m.value === 'MATERIAL')
  }
  const subs = it.kind === 'multi' ? (it.sub_questions ?? []) : []
  const subPoints: MountPoint[] = subs.map((s, i) => {
    const no = Number(s.no) || i + 1
    return { value: `SUB_${no}`, label: `第 ${no} 问` }
  })
  return [...MOUNT_POINTS, ...subPoints]
}

/** 本题已占用的挂载点（下拉里禁掉，免得两张图挤同一个位置） */
function mountedPoints(it: IngestItem): string[] {
  return (it.figures ?? [])
    .map((f) => String(f.attach_point ?? ''))
    .filter(Boolean)
}

/** 「添加」= 整页框选补一张新素材（不预填、不替换） */
function openAdd(): void {
  if (!batch.value || !adjustItem.value) return
  cropIntent.value = 'add'
  adjustIndex.value = null
  adjustOpen.value = true
}

const attachingFigure = ref<Record<string, boolean>>({})
const removingFigure = ref<Record<string, boolean>>({})

/**
 * 改挂载点（题干 / 材料 / 选项 A–D）。
 *
 * ★ 与「拖到别的题」不是一件事：这里 `target_seq` 就是本题，只改位置。
 *   走同一个 `move_figure` 端点，是因为后端对「同题换位置」与
 *   「换到另一题」本来就是一段代码（两边都要重排下标）。
 * ★ 失败时不改本地数据：`el-select` 是受控的（`:model-value` 绑的是
 *   `currentFig.attach_point`），请求失败时界面自己弹回原值 —— 若这里
 *   乐观更新，老师会看到「改成功了但刷新后又变回去」。
 */
async function onSetAttach(
  it: IngestItem, index: number, point: string,
): Promise<void> {
  const f = it.figures?.[index]
  if (!f || !point || point === f.attach_point) return
  const key = figureKey(it, index)
  attachingFigure.value = { ...attachingFigure.value, [key]: true }
  try {
    const r = await I.moveFigure(it.id, index, {
      target_seq: it.seq, attach_point: point,
    })
    onFiguresChanged(r.source)
    ElMessage.success(`已改成「${attachLabel(it, point)}」`)
  } catch (e) {
    ElMessage.error(`改挂载点失败：${(e as Error).message}`)
  } finally {
    attachingFigure.value = { ...attachingFigure.value, [key]: false }
  }
}

/**
 * 删除这张素材（只摘本题这条引用，资源本身保留）。
 *
 * ★ 二次确认不能省：侧栏里「删除」紧挨着「共用」，两者后果差一个量级，
 *   而配图卡的点击区还兼着「拖到别的题」—— 手抖一次就是重挂一张图。
 */
async function onDeleteFigure(it: IngestItem, index: number): Promise<void> {
  const f = it.figures?.[index]
  if (!f) return
  try {
    await ElMessageBox.confirm(
      '删除这张素材？本题将不再显示它（资源本身保留，别的题引用不受影响）。',
      '删除素材',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  const key = figureKey(it, index)
  removingFigure.value = { ...removingFigure.value, [key]: true }
  try {
    const r = await I.deleteFigure(it.id, index)
    onFiguresChanged(r.item)
    // ★ 把「用户选中的下标」也往回挪一格：`figIndex` computed 会夹住显示，
    //   但 `detailFigIndex` 自己还指着越界值，下一题如果图更多就会「跳到中间」。
    if (detailFigIndex.value >= (r.item.figures?.length ?? 0)) {
      detailFigIndex.value = Math.max(0, (r.item.figures?.length ?? 1) - 1)
    }
    ElMessage.success(`已删除，本题还剩 ${r.remaining} 张`)
  } catch (e) {
    ElMessage.error(`删除失败：${(e as Error).message}`)
  } finally {
    removingFigure.value = { ...removingFigure.value, [key]: false }
  }
}

/** 本题被自动拆分的拼图（整组撤销用） */
const detailAutoSplits = computed(() => detailItem.value?.auto_splits ?? [])

/** 撤销切题时的自动拆分（整组，不是单张）—— 原在已删除的素材管理抽屉顶部 */
async function onUndoSplit(it: IngestItem, ref0: string): Promise<void> {
  try {
    const r = await I.undoAutoSplit(it.id, ref0)
    onFiguresChanged(r.item)
    ElMessage.success(`已撤销（移除 ${r.removed} 张，原图已放回）`)
  } catch (e) {
    ElMessage.error(`撤销失败：${(e as Error).message}`)
  }
}

/**
 * 「共用」（第十轮）：把这张图挂给本批另外几道题。
 *
 * ★ 与「调整」的区别：调整改的是**这一张图**（框、边界）；
 *   共用不改图，改的是「哪些题引用它」。真题里一张图服务连续几道题是常态。
 */
const shareOpen = ref(false)
const shareIndex = ref(0)
const shareItem = computed(() => selectedItem.value)

function openShare(index: number) {
  if (!batch.value || !shareItem.value) return
  shareIndex.value = index
  shareOpen.value = true
}

/**
 * 共用完成：来源题按返回的 `item` 刷新，目标题**逐题重取**。
 *
 * ★ 目标题必须重取，不能靠前端把这张图「补」进本地数组：
 *   后端会给每条共用记录补 `attach_point`（材料题是 MATERIAL）、
 *   `shared_from`、坐标 —— 前端自己拼一套就是第二套口径，
 *   而且下次保存会把它当成「老师手工加的图」再发一遍。
 */
async function onShared(p: { item: IngestItem; touched: number[] }) {
  onFiguresChanged(p.item)
  if (!batch.value || !p.touched.length) return
  try {
    const b = await I.getBatch(batch.value.id)
    const byId = new Map((b.items ?? []).map((x) => [x.id, x]))
    for (const id of p.touched) {
      const fresh = byId.get(id)
      const i = items.value.findIndex((x) => x.id === id)
      if (!fresh || i < 0) continue
      items.value[i] = fresh
      void refreshFigurePreview(fresh)
    }
  } catch (e) {
    // 目标题没刷出来不影响来源题的显示，但要说出来（否则老师以为没挂上）
    ElMessage.warning(`共用已生效，但题目列表刷新失败：${(e as Error).message}`)
  }
}

/**
 * 配图集合变了（一键分割 / 调整 / 分割选项 共用）。
 *
 * ★ 必须**整题**刷新预览缓存：这些操作都会重排 `figures` 的下标，
 *   只更新 item 不重取，主预览会显示**另一张图**的内容，
 *   而挂载点标签是对的 —— 看起来像"图挂错了"。
 */
function onFiguresChanged(updated: IngestItem) {
  const i = items.value.findIndex((x) => x.id === updated.id)
  if (i >= 0) items.value[i] = updated
  // 图的下标全变了 → 预览缓存必须作废重取（只删不重取=显示错的图）
  void refreshFigurePreview(updated)
}

// ══════════════════════════════════════════════════════════
//  配图大小（2026-11-10 · 需求 1）
// ══════════════════════════════════════════════════════════
//
// ★ 语义是**相对原尺寸**：100% = 按图片自身 dpi 的物理尺寸。这个数不是
//   「只影响看的缩放」，它会一路传到 PDF/Word（见 `pipeline.set_figure_scale`）。
// ★ 只给**非选项图**：选项图的大小由「选项格」决定（一张图占一格），
//   再叠一层缩放只会让同一排的四个选项图大小不一，看着像排错了。

/** 滑块拖动中的临时值（松手才落库，避免每动一格发一次请求） */
const figScaleLocal = ref<number | null>(null)
const figScaleBusy = ref(false)
/**
 * 上一次**已经发出去**的值。
 *
 * ★★ 为什么还需要它（`onFigureScale` 里已经比对过服务端值）：
 *   el-slider 的 `change` 在「键盘改完 + 后面那次失焦」会各发一次，
 *   两次的值**相同**。第二次触发时如果第一次的响应还没回来，
 *   `it.figures[i].display_scale` 仍是旧值 → 服务端值那道判据放行，
 *   于是同一个值被写两次（实测：连点 4 次左箭头发出 6 条请求）。
 *   两次写同一个值不会写坏数据，但它会白占一次事务、也让「调了几次」
 *   在审计里看不出真假。
 */
const figScaleSent = ref<number | null>(null)

// 切题 / 切图 → 丢掉临时值与「上次发出去的值」
watch(() => [detailItem.value?.id, figIndex.value], () => {
  figScaleLocal.value = null
  figScaleSent.value = null
})

/**
 * 这张图当前的显示比例（0.2–2.0）。
 * ★ 拖动中读本地草稿，松手后读服务端 —— 两者不一样时**以本地为准**，
 *   否则滑块会在松手瞬间跳回旧值（请求还没回来）。
 */
function figScaleOf(it: IngestItem | null): number {
  if (figScaleLocal.value != null) return figScaleLocal.value
  const v = Number(it?.figures?.[figIndex.value]?.display_scale ?? 1)
  return Number.isFinite(v) && v > 0 ? v : 1
}

/** 能不能调大小：未入库 + 不是选项图（判据见上面那段注释） */
function canResizeFigure(it: IngestItem | null): boolean {
  if (!it || it.question_id) return false
  const p = String(it.figures?.[figIndex.value]?.attach_point || '').toUpperCase()
  return !p.startsWith('OPTION')
}

async function onFigureScale(it: IngestItem, scale: number): Promise<void> {
  const value = Math.round(scale * 100) / 100
  const cur = Number(it.figures?.[figIndex.value]?.display_scale ?? 1)
  figScaleLocal.value = value
  if (Math.abs(value - cur) < 1e-6
      || (figScaleSent.value != null
          && Math.abs(value - figScaleSent.value) < 1e-6)) {
    figScaleLocal.value = null
    return
  }
  figScaleBusy.value = true
  figScaleSent.value = value
  try {
    const r = await I.setFigureScale(it.id, figIndex.value, value)
    // ★ 只替换 figures：接口只回图（下标、大小），别把整题换掉 ——
    //   那会把这一次没提交的其它编辑（题干草稿等）一起冲掉。
    const target = items.value.find((x) => x.id === it.id)
    if (target) target.figures = r.figures
    figScaleLocal.value = null
  } catch (e) {
    figScaleLocal.value = null
    ElMessage.error(`配图大小没存上：${(e as Error).message}`)
  } finally {
    figScaleBusy.value = false
  }
}

async function onConfirmFigure(it: IngestItem, index: number) {
  const key = figureKey(it, index)
  confirmingFigure.value = { ...confirmingFigure.value, [key]: true }
  try {
    const r = await I.confirmFigure(it.id, index)
    const i = items.value.findIndex((x) => x.id === r.item.id)
    if (i >= 0) items.value[i] = r.item
    ElMessage.success(r.confirmed.already ? '这张素材已确认过' : '素材已确认')
  } catch (e) {
    ElMessage.error(`确认失败：${(e as Error).message}`)
  } finally {
    confirmingFigure.value = { ...confirmingFigure.value, [key]: false }
  }
}

function onFigureDragStart(it: IngestItem, index: number): void {
  draggingFigure.value = { itemId: it.id, index }
}

async function onItemDrop(target: IngestItem): Promise<void> {
  const drag = draggingFigure.value
  draggingFigure.value = null
  if (!drag || drag.itemId === target.id) return
  const source = items.value.find((x) => x.id === drag.itemId)
  if (!source) return
  await applyFigureMove(source, drag.index, target.seq)
}

function statusTag(s: string): string {
  return ({ PENDING: '待确认', CONFIRMED: '已确认', EDITED: '改后确认',
    DISCARDED: '已丢弃' } as Record<string, string>)[s] ?? s
}

onMounted(() => {
  void loadCourses()
  // ★ E3：上传页顶部先列「上次没做完的」。没有任务时整块不渲染。
  void loadUnfinished()
  // ★ G 组方案 A：切题训练入口挂在这里，带待复核条数。
  void loadTrainPending()
})

onBeforeUnmount(() => {
  // ★ 离开页面只是**停止观察**，不是停止任务：后台线程还在跑，
  //   进度在库里。回来时 `openBatch` 会重新接上。
  stopAIWatch()
  for (const t of Object.values(autoSaveTimers)) window.clearTimeout(t)
  for (const url of Object.values(figUrls.value)) URL.revokeObjectURL(url)
})
</script>

<template>
  <!-- ★ `imp--workbench`：只在「打开了批次」时挂上。
       上传页要按内容高度自然伸展，工作台要**定高**才能让左右两栏内部滚动 ——
       两者用同一个高度模型的话，工作台要么被内容撑成几千像素（整页滚，
       列表就不再是「固定窗格」），要么上传页被强行压成一屏。 -->
  <div class="imp" :class="{ 'imp--workbench': !!batch }">
    <!-- ══════════════════════════════════════════════════════════
         ① 未导入：上传页
         ══════════════════════════════════════════════════════════ -->
    <section v-if="!batch" class="imp__landing">
      <div class="imp__landing-head">
        <div>
          <!-- ★ C2（2026-11-04）：`eyebrow`「导入题目」删除，标题合并成「导入题库」。
               原来「导入题目」+「把试卷导入题库」是同一件事说两遍，
               而顶栏导航已经写着「题库」—— 副标题不再提供信息。
               规则 1：不许补成 tooltip。 -->
          <h1 class="imp__title">导入题库</h1>
        </div>
        <!-- ★ C3（2026-11-04）：三步条（① 上传切题 / ② 逐题确认 / ③ 入库）删除。
               它是三个**静态** span（`is-active` 写死第一个），从不随状态变，
               也不被任何逻辑读取 —— 删掉不丢状态。当前做到哪一步由
               进度条与任务列表表达，**不许**把三步文字换个位置加回来。 -->
      </div>

      <el-card shadow="never" class="imp__uploadcard">
        <div class="imp__uploadrow">
          <div class="imp__filestate">
            <span class="imp__label">选择文件</span>
            <div class="imp__filepick">
              <el-upload
                :auto-upload="false"
                :show-file-list="false"
                accept=".doc,.docx,.pdf,.xlsx,.xls,.png,.jpg,.jpeg,.webp"
                :on-change="onPickMainFile"
              >
                <el-button>选择文件</el-button>
              </el-upload>
              <span v-if="file" class="imp__hint">{{ file.name }}</span>
              <span v-else class="zf-dim">未选择</span>
            </div>
            <!-- ★ 清单 #6（已签字）：空态灰字「Word / PDF / Excel / 图片」已删除，
                 与 `<input accept>` 后缀重复；「已选：」是状态反馈，保留。 -->
            <!-- ★ 2026-11-16：Word 要转 PDF 排版。这一句不是说明性装饰 ——
                 抽取阶段会安静地停 10–30 秒（外部程序排版，没有中间进度），
                 不说的话老师会当成卡死，刷新重传后库里就有两个批次。 -->
            <span v-if="isWordFile" class="imp__hint">
              Word 会先转成 PDF 排版再切题（约 10–30 秒），题目图片与框选裁题都能用
            </span>
          </div>
          <el-button type="primary" size="large" :loading="uploading"
            @click="upload">
            上传并切题
          </el-button>
        </div>

        <!-- 科目范围（多选）。
             ★★ 为什么必须在**上传时**选，而不是等切完题在校对页选：
               AI 推荐知识点跑在切题后台任务里（`ai_job`），老师看到校对页时
               推荐早就按上传时的范围算完了。修前这张卡片上没有这个控件，
               前端只能带 `courses[0]` —— 而 `Course.Meta.ordering` 是
               `["sort_order","id"]`，两门课都是 0 分，于是**永远是机械基础**。
               实测批次 10033：《零件测量》的卷子被限定在机械基础 262 个节点里，
               27 题有 22 题拿不到知识点。
             ★ 「不选」不是漏选，是**全部科目** —— 综合卷本来就要跨科目找。 -->
        <div class="imp__uploadrow">
          <div class="imp__filestate">
            <span class="imp__label">科目（可多选）</span>
            <el-select v-model="uploadCourseIds" multiple filterable clearable
              collapse-tags collapse-tags-tooltip size="small"
              placeholder="不选 = 全部科目" style="min-width: 280px">
              <el-option v-for="c in courses" :key="c.id"
                :label="`${c.name}（${c.code}）`" :value="c.id" />
            </el-select>
          </div>
        </div>

        <!-- 答案文件（可选）。
             ★ 放进同一张卡片的第二行，而不是另开一张卡：
               两者是**同一次上传**（同一个 multipart），分成两块会让人以为要传两次。
             ★ 不传时请求体里没有 `answer_file`，走原来那条路，一字不变。 -->
        <div class="imp__uploadrow imp__uploadrow--answer">
          <div class="imp__filestate">
            <span class="imp__label">答案文件（可选）</span>
            <div class="imp__filepick">
              <el-upload
                :auto-upload="false"
                :show-file-list="false"
                accept=".docx,.pdf,.txt"
                :on-change="onPickAnswerFile"
              >
                <el-button>选择文件</el-button>
              </el-upload>
              <span v-if="answerFile" class="imp__hint">
                {{ answerFile.name }}
              </span>
              <span v-else class="zf-dim">未选择</span>
            </div>
          </div>
          <el-button v-if="answerFile" text size="small"
            @click="answerFile = null">清除</el-button>
        </div>

        <!-- ★ F2：切题全程进度。数据来自 `GET batches/{id}/parse-progress/`
             （后端 `parse_job.progress()`，`TaskRun` 真在推进）——
             不是前端定时器走的动画。
             ★ `percent` 为 null 时（该阶段算不出总数）只给「阶段名 + 已处理 N」，
               **不许**补一个假的百分比。 -->
        <div v-if="parseProg" class="imp__parseprog">
          <div class="imp__parseprog-head">
            <span class="imp__label">{{ parseProg.stage_label || '处理中' }}</span>
            <span class="imp__hint">
              <template v-if="parseProg.percent !== null">
                {{ parseProg.percent }}%
              </template>
              <template v-else-if="parseProg.total > 0">
                已处理 {{ parseProg.done }} / {{ parseProg.total }}
              </template>
              <template v-else>
                已处理 {{ parseProg.done }}
              </template>
              <!-- ★ 真实计时：`LAYOUT` 这类算不出总数的阶段靠它证明「还在走」 -->
              <span v-if="parseElapsed > 0" class="imp__took">
                · 已用时 {{ parseElapsed }} 秒
              </span>
            </span>
          </div>
          <!-- 阶段条：`percent` 有值 → 真百分比（分母是页数/题数）；
               `percent` 为 null → **不确定态**，不给数字。
               ★★ 2026-11-04：原来这里写的是
                 `<el-progress :percentage="percent ?? 0" :indeterminate="..." />`，
                 两处都不对：① Element Plus 的 indeterminate 只给内层加动画，
                   宽度仍取 percentage，传 0 就是**一条空槽**（截图实证）；
                 ② 它自带的文字渲染会把 `0` 显示成「0%」——
                   正是「假百分比」这一条要禁掉的东西。
               所以不确定态换成本地一段滑动条：`aria-valuetext` 说「无法估算」，
               不写 `aria-valuenow`，辅助技术也不会读出编造的数字。 -->
          <el-progress v-if="parseProg.percent !== null"
            :percentage="parseProg.percent"
            :show-text="false"
            :status="parseFailed ? 'exception' : undefined"
            :stroke-width="8" />
          <div v-else class="imp__uncertain"
            :class="{ 'is-failed': parseFailed }"
            role="progressbar"
            aria-valuetext="处理中，无法估算进度比例">
            <span class="imp__uncertain-bar" />
          </div>
          <p v-if="parseFailed" class="imp__parseprog-err">
            {{ parseProg.error || '切题失败' }}
          </p>
        </div>

        <!-- ★ 清单 #3（已签字）：`.imp__hintblock` 整块删除。
             两行都是「预先解释后面会发生什么」：第一行说的知识点控件在本页并不存在；
             第二行是失败处置，而失败时「校验与提示」chip 会给可操作信息
             （规则 1 的豁免类不该预先铺在首页）。 -->

        <div class="imp__ai">
          <span class="imp__ai-label">AI 介入</span>
          <el-checkbox-group v-model="aiScope" size="small">
            <el-checkbox v-for="o in AI_SCOPE_OPTIONS" :key="o.value"
              :value="o.value">
              {{ o.label }}
            </el-checkbox>
          </el-checkbox-group>
          <!-- ★ P5：这里原来还有一句总述「AI 产出都标建议、确认后才入库」，已删
               —— 「AI 建议」面板本身已经删掉了，现在只剩校验 chip 上的
               「AI 建议：答案 B」，那句话在指一个界面上不存在的东西。
               勾选框的 `hint` 逐个说明了各自范围，不需要再补一句总述。 -->
        </div>
      </el-card>

      <!-- ★ 方案 A（2026-11-03 拍板）：切题训练入口从详情页页头挪到
           首页任务列表旁，训练从「要专门去的页面」变成「首页的一条待办」。
           ★ D4 第 4 小条删掉的是页头那个 RouterLink；这里补回**唯一**入口，
             两处不同时存在（verify_nav_hierarchy.py 会卡这一点）。
           ★ F1 重做任务列表时把它并进任务卡片头，G 组补「· N 条待复核」。 -->
      <div class="imp__hometraining">
        <!-- ★ G 组方案 A：训练入口从详情页工具行挪到首页任务列表旁，
             并显示「N 条待复核」。
             ★ 没有待复核时**整块不渲染**（规则 1：无数据不占一块）——
               训练是「有东西要复核才出现」，不是常驻菜单。 -->
        <RouterLink v-if="trainPending > 0" class="imp__tool-link"
          :to="{ name: 'IngestTraining' }">
          切题训练 · {{ trainPending }} 条待复核
        </RouterLink>
        <p v-if="trainPendingError" class="imp__hint">
          读不到待复核条数：{{ trainPendingError }}
        </p>
      </div>

      <!-- 上次没做完的（E3 / C1）：没有任务时整块不出现 -->
      <el-card v-if="unfinished.length || unfinishedTotal > 0 || unfinishedError"
        shadow="never" class="imp__resumecard">
        <div class="imp__resume-head">
          <span class="imp__label">没做完的导入</span>
          <span v-if="unfinishedTotal" class="imp__hint">
            共 {{ unfinishedTotal }} 批
          </span>
        </div>
        <p v-if="unfinishedError" class="imp__resumeerr">
          读不到未完成列表：{{ unfinishedError }}
        </p>
        <template v-else>
          <!-- ★ C1：规范列头。列与行用同一套 grid 模板，否则「状态」会
               在表头和数据行之间错开半个字 —— 那种错位没人报 bug，
               只会让老师觉得「这个表不可信」。 -->
          <div class="imp__resumeth" aria-hidden="true">
            <span>任务名称</span>
            <span>创建时间</span>
            <span>状态</span>
            <span>进度</span>
            <span>操作</span>
          </div>
          <ul class="imp__resumelist">
            <li v-for="r in unfinished" :key="r.id" class="imp__resumeli">
              <div class="imp__resumemain">
                <!-- 继续：★ F1 判据①落点 —— 进校对页定位到**第一道未完成题**，
                     不是第一题。`next_seq` 由后端算，前端不重算任务状态。 -->
                <button type="button" class="imp__resumego-btn"
                  @click="openBatch(r.id, r.next_seq ?? undefined)">
                  <span class="imp__resumetitle">{{ r.title }}</span>
                  <span class="imp__resumego">
                    {{ r.next_seq ? `从第 ${r.next_seq} 题继续` : '继续' }} →
                  </span>
                </button>

                <!-- ★ F1 判据②：不只是「还差 3 道」，要点得开看是哪几道。
                     题号由后端 `missing_seqs` 给（截断时明说，不静默）。 -->
                <p v-if="r.missing_in_db" class="imp__resumegap">
                  有 {{ r.missing_in_db }} 题未入库<template
                    v-if="r.missing_seqs?.length"
                  >（第 {{ r.missing_seqs.join('、') }} 题<template
                    v-if="r.missing_truncated">…</template>）</template>
                  <button type="button" class="imp__resumelink"
                    @click="openBatch(r.id, r.missing_seqs?.[0])">
                    去看
                  </button>
                </p>
              </div>

              <!-- ★ C1：创建时间列（原来的时间读的是 `updated_at` = 最近活动，
                   而列头写「创建时间」会名不副实；两列都放不下，按要求取创建） -->
              <span class="imp__resumetime">{{ relativeTime(r.created_at) }}</span>

              <el-tag size="small" :type="reasonTag(r)" effect="plain">
                {{ reasonOf(r).text }}
              </el-tag>

              <span class="imp__resumenum">
                {{ r.done }} / {{ r.total }}
                <template v-if="pendingOf(r)"> · 差 {{ pendingOf(r) }}</template>
              </span>

              <!-- ★ F1 任务管理：两个破坏性动作都要二次确认（规则 1 允许
                   后果说明）。「放弃剩余」让有缺口的批次不至于永远挂着。 -->
              <div class="imp__resumeact">
                <el-popconfirm :title="abandonTip(r)" width="260"
                  confirm-button-text="放弃剩余" cancel-button-text="再想想"
                  @confirm="abandonTask(r)">
                  <template #reference>
                    <el-button size="small" text type="warning">
                      放弃剩余
                    </el-button>
                  </template>
                </el-popconfirm>
                <el-popconfirm :title="deleteTip(r)" width="260"
                  confirm-button-text="删除任务" cancel-button-text="再想想"
                  @confirm="removeTask(r)">
                  <template #reference>
                    <el-button size="small" text type="danger">
                      删除任务
                    </el-button>
                  </template>
                </el-popconfirm>
              </div>
            </li>
          </ul>

          <!-- ★ C1：后端分页。每页条数 / 上一页 / 下一页 / 总数。
               删除一条**不跳回第 1 页**（见 `loadUnfinished` 的退页逻辑）。 -->
          <div class="imp__resumepager">
            <el-select :model-value="unfinishedPageSize" size="small"
              style="width: 104px"
              @change="(v: number) => changeUnfinishedSize(v)">
              <el-option v-for="n in UNFINISHED_PAGE_SIZES" :key="n"
                :label="`${n} 条/页`" :value="n" />
            </el-select>
            <el-button size="small" :disabled="unfinishedPage <= 1 || unfinishedBusy"
              @click="gotoUnfinishedPage(unfinishedPage - 1)">上一页</el-button>
            <span class="imp__hint">
              第 {{ unfinishedPage }} / {{ unfinishedPageCount }} 页
            </span>
            <el-button size="small"
              :disabled="unfinishedPage >= unfinishedPageCount || unfinishedBusy"
              @click="gotoUnfinishedPage(unfinishedPage + 1)">下一页</el-button>
          </div>
        </template>
      </el-card>
    </section>

    <!-- ══════════════════════════════════════════════════════════
         ② 已导入：确认工作台（顶部概览/操作栏 + 左列表 + 右详情）
         ══════════════════════════════════════════════════════════ -->
    <template v-else>
      <header class="imp__topbar">
        <div class="imp__topbar-row">
          <div class="imp__topbar-title">
            <h1 class="imp__title">批次 #{{ batch.id }}</h1>
            <el-tag size="small" :type="statusType(batch.status)" effect="plain">
              {{ batch.status_label || statusTag(batch.status) }}
            </el-tag>
            <!-- ★ D4 第 7 小条（2026-11-03）：四个筛选从工具行搬到
                 「标题 + 状态」这一行的右侧。删掉下面那一行工具区之后，
                 筛选不再和一堆按钮抢宽度，也不必再单独占一行。 -->
            <div class="imp__filters" role="tablist" aria-label="题目筛选">
              <button type="button" class="imp__filter"
                :class="{ 'is-active': filterMode === 'all' }"
                @click="applyFilter('all')">
                全部 {{ items.length }}
              </button>
              <button type="button" class="imp__filter is-abnormal"
                :class="{ 'is-active': filterMode === 'abnormal' }"
                @click="applyFilter('abnormal')">
                仅看异常 {{ overview.abnormal }}
              </button>
              <button type="button" class="imp__filter"
                :class="{ 'is-active': filterMode === 'pending' }"
                @click="applyFilter('pending')">
                待确认 {{ overview.pending }}
              </button>
              <button type="button" class="imp__filter"
                :class="{ 'is-active': filterMode === 'confirmed' }"
                @click="applyFilter('confirmed')">
                已确认 {{ overview.confirmed }}
              </button>
            </div>
            <!-- ★ 清单 #4 / D5（已签字）：批次头 `.imp__sourcetype` +
                 `.imp__headnote` 说明删除。内部枚举与题组材料个数不该印给老师
                 （个数在筛选与概览里已有副本）。标题行只剩 `#N + 状态 + 进度`。 -->
          </div>

          <div class="imp__topbar-actions">
            <el-button text size="small" @click="goUp">返回上一级</el-button>
            <el-button size="small" @click="openUpload">重新上传</el-button>
            <!-- ★ D4 第 2 小条：「批量操作」从这里挪到粘顶条，与
                 「手动切题」「确认导入」同处一行（裁决方案 B）。 -->
          </div>
        </div>
        <!-- 行 1.4：答案文件匹配（2026-11-09）。
             ★ `answer_match` 为 null（没传过答案文件）时**整块不渲染** ——
               渲染成「0/25」等于谎报「答案一条都没配上」。
             ★ 与下面的 AI 条同形（一条横条 + 右侧动作），
               两者是同一段流程里的两件事：答案从哪来、AI 干了什么。 -->
        <div v-if="answerMatch" class="imp__ansbar"
          :class="{ 'is-error': !!answerMatch.error }">
          <span class="imp__ansbar-text">{{ answerMatchText }}</span>
          <span v-if="answerMatch.unparsed?.length" class="imp__ansbar-sub">
            {{ answerMatch.unparsed.length }} 条与题型不符
          </span>
          <el-popover v-if="answerMatchDetail.length" placement="bottom-start"
            :width="420" trigger="click">
            <template #reference>
              <el-button text size="small">明细</el-button>
            </template>
            <ul class="imp__ansbar-list">
              <li v-for="(row, i) in answerMatchDetail" :key="i">{{ row }}</li>
            </ul>
          </el-popover>
          <!-- ★ 缺/多的题号可直接定位：`jumpSeq` 是既有的跳题入口，
               不另写一套「点这里跳到第 7 题」 -->
          <el-button v-if="answerMatch.missing?.length" text size="small"
            @click="jumpSeq = answerMatch.missing[0]; jumpToSeq()">
            看第 {{ answerMatch.missing[0] }} 题
          </el-button>
        </div>

        <!-- 行 1.5：AI 后台进度（G4）。
             ★ 只在**真跑过 AI** 时出现（`status` 为空 = 老批次，什么都不显示）。
             ★ 关页面/刷新回来这条还在：数据来自后端 `TaskRun`，不是内存。 -->
        <div v-if="aiProg && aiProg.status" class="imp__aibar"
          :class="`is-${aiProg.status.toLowerCase()}`">
          <el-progress class="imp__aibar-track" :percentage="aiPercent"
            :status="aiBarStatus" :stroke-width="6" :show-text="false" />
          <span class="imp__aibar-text">{{ aiProgressText }}</span>
          <!-- ★ 失败明细单独一句话：`PARTIAL` 时 "已处理 20/20" 会让人以为全好了 -->
          <span v-if="aiProg.failed > 0 && aiProg.status !== 'RUNNING'"
            class="imp__aibar-sub">{{ aiProg.failed }} 道没成功</span>
          <span v-if="aiProg.error" class="imp__aibar-sub" :title="aiProg.error">
            {{ aiProg.error }}
          </span>
          <div class="imp__aibar-actions">
            <el-button v-if="aiRunning(aiProg)" text size="small"
              @click="refreshAIItems">刷新结果</el-button>
            <el-button v-if="canRerun" size="small" :loading="aiRerunning"
              @click="rerunAI">
              {{ aiProg.status === 'FAILED' ? 'AI 处理中断 · 重跑' : '补跑没成功的' }}
            </el-button>
          </div>
        </div>

        <!-- ★★ D4 第 1/4/5/6/7 小条（2026-11-03）：整行工具区删除。
             · 四个筛选 → 上移到「标题 + 状态」右侧（本行不再有副本）；
             · 科目（课程）→ 移进侧栏「题目属性」、知识点上方；
             · 定位题号 / 上一题 / 下一题 → **删除**。替代的逐题浏览已经存在：
               左侧卡片 `@click="selectItem"` + `@keydown.up/down → selectRelative(±1)`，
               卡片上带题号/题型/状态/异常徽章，信息量比两个按钮大；
             · 手动切题 → 挪到粘顶条（批量操作左侧）；
             · 切题训练二级路由入口 → 删除，按方案 A 由 F 组挂到首页任务列表旁；
             · `.imp__batchwarn` → 整条删除，`locateWarning` 迁到侧栏
               「校验与提示」里的可点 chip（见该面板）。
             ★ 这四处都是**移位/删除**，不是新增，所以原位置必须清空 ——
               留着就是两处入口。 -->
      </header>

      <!-- ── 常驻工具条（`.imp__ctxbar`）──────────────────────────────
           ★★ D4 裁决方案 B（2026-11-03）：**粘顶条保留并升格**为唯一操作行。
             页头整体粘顶被否：`.imp--workbench` 是定高布局（左右两栏内部
             滚动、整页不滚），页头已有 2~3 行，粘顶会永久吃掉 110–140px，
             1280×800 下详情页可视区掉到 60% 以下。
           ★ 最终一行：`手动切题 ← 批量操作 ← 确认导入`（第 2/3 小条的
             左右顺序），三个按钮**全页各只有一处**。
           ★ 折叠只折 `imp__ctxpanel`，本行必须常驻 —— 「确认导入」在
             任何滚动位置都要能点（本组唯一的硬要求）。 -->
      <div class="imp__ctx">
        <div class="imp__ctxbar">
          <button v-if="ctxHasHints" type="button" class="imp__ctxtoggle"
            :aria-expanded="ctxOpen" @click="ctxOpen = !ctxOpen">
            <span>{{ ctxSummary }}</span>
            <span class="imp__ctxcaret" aria-hidden="true"
              :class="{ 'is-open': ctxOpen }">▾</span>
          </button>
          <span class="imp__ctxprogress">
            批次 #{{ batch.id }} · 已确认 {{ progress.done }}/{{ overview.total }}
            <template v-if="overview.subQuestions">
              · 小问 {{ overview.subQuestions }}
            </template>
          </span>
          <!-- ★ D4 第 3 小条：手动切题挪到批量操作**左侧**（原页头工具行已删） -->
          <el-button v-if="batch.purpose !== 'MANUAL'" plain size="small"
            @click="manualOpen = true">
            手动切题
          </el-button>
          <!-- ★ D4 第 2 小条：批量操作从页头 actions 挪下来 -->
          <el-button size="small" @click="openBulk">批量操作</el-button>
          <!-- ★ 按钮上不再带 (N)：`已确认 5/12` 就在左边，同一个数字说两遍 -->
          <el-button type="primary" size="small" :loading="applying"
            :disabled="!canApply" @click="apply">
            确认导入
          </el-button>
        </div>

        <!-- 折叠区：题型分布。
             ★ D4 第 1 小条：`.imp__batchwarn` 整条删除，
               `locateWarning` 已迁到侧栏「校验与提示」的可点 chip。
             ★ E 组：符号标记入口已移到详情页「保存」左侧，此处不再重复。 -->
        <div v-if="ctxOpen" class="imp__ctxpanel">
          <div class="imp__typebar">
            <span class="imp__metric"
              :title="`自动 ${overview.autoFigures} / 待确认 ${overview.pendingFigures}`">
              <b>{{ overview.figures }}</b> 图 · 自动 {{ overview.autoFigures }}
              / 待确认 {{ overview.pendingFigures }}
            </span>
            <span class="imp__metric" :title="overview.aiHint">
              <b>{{ overview.aiScopes.length }}</b> 项 AI 写入 {{ overview.aiWritten }}
              / 未生效 {{ overview.aiUnavailable }}
            </span>
            <span class="imp__typebar-label">题型</span>
            <span v-for="[label, count] in overview.typeMap" :key="label"
              class="imp__typechip">
              {{ label }} <b>{{ count }}</b>
            </span>
            <span v-if="!overview.typeMap.length" class="imp__hint">暂无题目</span>
          </div>
        </div>
      </div>

      <!-- 入库结果（顶部就近展示，不堆到页尾） -->
      <div v-if="result" class="imp__resultcard">
        <div class="imp__result-head">
          <el-tag type="success" effect="dark">入库 {{ result.created }}</el-tag>
          <el-tag type="info" effect="plain">跳过 {{ result.skipped }}</el-tag>
          <el-tag :type="result.failed ? 'danger' : 'info'" effect="plain">
            失败 {{ result.failed }}
          </el-tag>
          <span class="imp__hint">其中 AI 补解析 {{ result.explained }} 道</span>
          <el-button size="small" text @click="result = null">收起</el-button>
        </div>
        <ul v-if="result.skipped_items.length" class="imp__resultlist">
          <li v-for="s in result.skipped_items" :key="`s${s.seq}`">
            <button type="button" class="imp__linkbtn"
              @click="jumpSeq = s.seq; jumpToSeq()">第 {{ s.seq }} 题</button>
            ：{{ s.reason }}<span v-if="s.detail">（{{ s.detail }}）</span>
          </li>
        </ul>
        <ul v-if="result.failed_items.length"
          class="imp__resultlist imp__resultlist--bad">
          <li v-for="s in result.failed_items" :key="`f${s.seq}`">
            <button type="button" class="imp__linkbtn"
              @click="jumpSeq = s.seq; jumpToSeq()">第 {{ s.seq }} 题</button>
            ：{{ s.reason }}
          </li>
        </ul>
      </div>

      <!-- 主工作区：左列表 / 右详情 -->
      <div class="imp__workspace"
        :class="{ 'is-mobile-detail': mobileDetail }">
        <!-- ── 左：题目列表 ── -->
        <aside class="imp__listpane"
          :aria-label="listMode === 'paper' ? '卷面预览' : '题目列表'">
          <div class="imp__pane-head">
            <el-checkbox
              :model-value="allChecked"
              :indeterminate="someChecked"
              :disabled="!checkableVisible.length"
              @change="toggleAll">
              <span class="imp__hint">全选</span>
            </el-checkbox>
            <span>{{ listMode === 'paper' ? '卷面预览' : '题目列表' }}</span>
            <span class="imp__hint">
              {{ visibleItems.length }} / {{ items.length }}
              <template v-if="checkedIds.size">
                · 已选 {{ checkedItems.length }}
              </template>
            </span>
            <!-- ★ 2026-11-10（需求 6）：列表 ⇄ 卷面预览。
                 按钮文字写的是**点了会变成什么**（列表模式下显示「卷面」），
                 不写当前模式 —— 写当前模式的话，按钮看起来像状态标签，没人会点。 -->
            <el-button size="small" text class="imp__listmode"
              :title="listMode === 'list'
                ? '切成卷面预览：按打印试卷的格式排一遍'
                : '切回逐题列表'"
              @click="listMode = listMode === 'list' ? 'paper' : 'list'">
              {{ listMode === 'list' ? '卷面' : '列表' }}
            </el-button>
          </div>
          <div v-if="listMode === 'list'" class="imp__list" role="listbox"
            aria-label="逐题列表" aria-multiselectable="true">
            <div v-for="it in visibleItems" :id="`imp-list-${it.id}`"
              :key="it.id" class="imp__row"
              :class="{
                'is-selected': selectedItem?.id === it.id,
                'is-abnormal': isAbnormal(it),
                'is-done': it.status === 'CONFIRMED' || it.status === 'EDITED',
                'is-discarded': it.status === 'DISCARDED',
                'is-dragover': Boolean(draggingFigure),
                'is-checked': checkedIds.has(it.id),
              }"
              role="option" :aria-selected="selectedItem?.id === it.id"
              tabindex="0"
              @click="selectItem(it)"
              @keydown.up.prevent="selectRelative(-1)"
              @keydown.down.prevent="selectRelative(1)"
              @keydown.space.prevent="it.kind === 'group' || it.status === 'DISCARDED'
                ? undefined : toggleChecked(it)"
              @dragover.prevent @drop.stop="onItemDrop(it)">
              <!-- ★ 勾选区独立：点它只切换勾选，不改变右侧详情 -->
              <span class="imp__row-check" @click.stop>
                <el-checkbox
                  :model-value="checkedIds.has(it.id)"
                  :disabled="it.kind === 'group' || it.status === 'DISCARDED'"
                  @change="toggleChecked(it)" />
              </span>
              <span class="imp__row-seq">#{{ it.seq }}</span>
              <span class="imp__row-body">
                <span class="imp__row-top">
                  <el-tag size="small" effect="plain">{{ typeLabel(it) }}</el-tag>
                  <el-tag size="small" :type="statusType(it.status)" effect="plain">
                    {{ statusTag(it.status) }}
                  </el-tag>
                  <span v-if="isAbnormal(it)" class="imp__badge">异常</span>
                  <span v-if="saving[it.id]" class="imp__badge is-saving">
                    保存中
                  </span>
                </span>
                <span class="imp__row-stem">
                  <!-- ★★ 第十一轮：列表预览原来是 `stemPreview()` 的纯文本，
                       老师刚在右边打好 `$\varphi 50$`，左边照样显示这串代码，
                       看起来像「公式没生效」。含公式的走 MathText（与详情、
                       答题页同一个渲染出口），不含的仍是纯文本 —— 只有
                       `$` 的题才多一次 KaTeX（缓存按公式串命中，见 math.ts）。 -->
                  <MathText v-if="stemHasMath(it)" :source="stemPreview(it)"
                    mode="text" tag="span" />
                  <template v-else>{{ stemPreview(it) }}</template>
                </span>
                <span class="imp__row-meta">
                  <span>{{ answerSummary(it) }}</span>
                  <span>·</span>
                  <span>{{ optionSummary(it) }}</span>
                  <span v-if="hasFigure(it)">· 图 {{ it.figures?.length }}</span>
                </span>
                <!-- ★ 整题的小问完成情况：一眼看出「第几问还没填答案」，
                     不用点进右侧逐问翻。空心 = 缺答案，实心 = 已填。 -->
                <span v-if="subChips(it).length" class="imp__row-subs">
                  <span v-for="c in subChips(it)" :key="c.no"
                    class="imp__subchip" :class="{ 'is-done': c.done }"
                    :title="`第 ${c.no} 问${c.done ? '已填答案' : '缺答案'}`">
                    {{ c.label }}
                  </span>
                </span>
                <span v-if="validationNotes(it).length" class="imp__row-note"
                  :class="`is-${noteTone(validationNotes(it)[0])}`"
                  :title="noteTitle(validationNotes(it)[0])">
                  {{ validationNotes(it)[0].text }}
                </span>
              </span>
              <span v-if="figUrls[figureKey(it, 0)]" class="imp__row-thumb">
                <el-image :src="figUrls[figureKey(it, 0)]" fit="cover" />
              </span>
              <span v-else-if="hasFigure(it)" class="imp__row-thumb is-empty">
                图 {{ it.figures?.length }}
              </span>
            </div>

            <EmptyState v-if="!visibleItems.length" text="当前筛选没有题目" />
          </div>

          <!-- ★ 卷面预览（需求 6）：与列表共用 `visibleItems`，所以筛选照旧生效。
               ★ 交互（2026-11-10 · 需求 1）：**单击**切右侧校对、**双击**开放大窗。
                 单击不弹窗是刻意的：校对时一直在「看卷面 → 改右边」之间来回，
                 每点一次都弹窗等于每改一题多两次点击（弹 + 关）。 -->
          <div v-else class="imp__paperlist"
            title="单击题目切换右侧校对，双击放大预览">
            <PaperSheetPreview :items="visibleItems" :scale="0.82"
              :active-id="selectedItem?.id ?? null"
              @pick="(it: IngestItem) => selectItem(it, true)"
              @zoom="(it: IngestItem) => (sheetPreviewId = it.id)" />
          </div>
        </aside>

        <!-- ── 右：题目详情 ── -->
        <section v-if="selectedItem" class="imp__detailpane"
          :aria-label="`第 ${detailItem.seq} 题详情`"
          @dragover.prevent @drop="onItemDrop(detailItem)">
          <div class="imp__detail-head">
            <div class="imp__detail-headleft">
              <el-button class="imp__back" text size="small"
                @click="mobileDetail = false">← 返回列表</el-button>
              <span class="imp__detail-seq">第 {{ detailItem.seq }} 题</span>
              <!-- ★ 5.3（2026-11-10）：三个 AI 按钮（题干「AI 改写」/ 答案区
                   「AI 生成答案」/ 解析区「AI 优化解析」）合并成这一个。
                   判据是「同一个动作」：三者都是「让 AI 按这道题写一版建议、
                   我看过再决定要不要」，老师不该为「该点哪个」做判断。
                   弹窗里仍是三段，逐段可采纳，也可一次全部采纳。
                   ★ 放在工具按钮（Σ 公式 / 原题预览）**之前**：主动作在左。 -->
              <el-button size="small" class="imp__aiswitch"
                type="primary" :loading="detailAiBusy" :disabled="detailAiBusy"
                title="一次拿到题干 / 选项 / 答案 / 解析四段建议，可逐段采纳或全部采纳"
                @click="askAiOptimize(detailItem)">
                AI 优化
              </el-button>
              <!-- ★ 公式开关（2026-11-09，反转 D3 的自动展开）。
                   放这里而不是字段右上角：它是**页面级**状态（跨题保持、
                   同时影响题干/选项/答案/解析四个框），挂在某一个字段边上
                   会让人以为是「只作用于这一段」。 -->
              <el-button size="small" class="imp__mathswitch"
                :type="mathBarOn ? 'primary' : 'default'"
                :plain="mathBarOn"
                :aria-pressed="mathBarOn"
                title="公式工具条（点开后在当前输入框插入公式）"
                @click="mathBarOn = !mathBarOn">
                Σ 公式
              </el-button>
              <!-- ★ 原题预览（2026-11-09 · 5.2）。判据不满足就**不渲染**：
                   置灰会被当成「功能坏了」，而老批次确实没有原图可看。 -->
              <el-button v-if="originReady(detailItem)" size="small"
                class="imp__originswitch"
                :type="originOpen ? 'primary' : 'default'"
                :plain="originOpen"
                :aria-pressed="originOpen"
                title="原题预览（可拖动，点浮窗外空白折叠）"
                @click="originOpen = !originOpen">
                原题预览
              </el-button>
              <el-tag size="small" effect="plain">{{ typeLabel(detailItem) }}</el-tag>
              <el-tag size="small" :type="statusType(detailItem.status)"
                effect="plain">{{ statusTag(detailItem.status) }}</el-tag>
              <span v-if="saving[detailItem.id]" class="imp__saveflash">
                保存中…
              </span>
              <span v-else-if="savedFlash[detailItem.id]" class="imp__saveflash is-ok">
                ✓ 已自动保存
              </span>
            </div>
            <div class="imp__detail-actions">
              <!-- ★ E 组：符号标记入口在「保存」左侧；是否渲染由后端
                   `has_pending` 决定（无待标记符号时 DOM 里不存在按钮）。
                   标注会直接改写题干，`@applied` 负责把新文本并回列表。 -->
              <SymbolDictCard :batch-id="batch?.id ?? null"
                @applied="onSymbolApplied" />
              <!-- ★ 第六轮第 7 项：单题重新框选。
                   与上面的「手动切题」不是一件事：那个是从空白页录新题，
                   这个是把**已经切坏的这一道**重新框一遍再认。
                   放在动作行而不是侧栏，是因为它改的是整道题
                   （题干+选项+答案+解析），不只是某一格。 -->
              <el-button size="small" type="primary" plain
                :disabled="detailItem.kind === 'group'"
                @click="openResegment(detailItem)">重新切题</el-button>
              <!-- ★ D4 第 6 小条：上一题/下一题删除。逐题浏览靠左侧
                   列表点选 + `keydown.up/down`（同一处 `selectRelative`），
                   卡片上还带题号/题型/状态/异常徽章。 -->
              <el-button size="small" :loading="saving[detailItem.id]"
                @click="save(detailItem)">保存</el-button>
              <el-button v-if="detailItem.kind !== 'group'" size="small"
                type="primary" :loading="saving[detailItem.id]"
                :disabled="detailItem.status === 'DISCARDED' || !ready(detailItem)"
                @click="save(detailItem, 'CONFIRMED')">确认本题</el-button>
              <el-button size="small" type="danger" plain
                :disabled="detailItem.status === 'DISCARDED'"
                @click="discard(detailItem)">丢弃</el-button>
            </div>
          </div>

          <div class="imp__detail-scroll">
            <div class="imp__detail-grid">
              <!-- 详情主列 -->
              <div class="imp__detail-main">
                <!-- ★ D3 → 2026-11-09 反转：整页只挂**一条**公式工具条，
                     显隐由详情头的「Σ 公式」开关控制（`mathBarOn`），
                     不再随聚焦自动弹出。工具条作用于「最后聚焦的公式输入框」。
                     ★★ 2026-11-10 需求 3：**从粘性顶栏改成跟随式浮层**
                       （`MathPad`）。sticky 那版自己占位、滚动时却钉在
                       滚动区顶部 —— 题干/选项/解析会从它下面穿过去被压住，
                       正是「漂浮在页面上方、遮挡下方内容」的来源。
                       现在它贴在**当前聚焦输入框**的上方（放不下就下方），
                       右对齐、夹进视口，滚动与聚焦时重算位置。
                     ★ 不新写插入逻辑：MathInput 在 focus 时注册到
                       `utils/mathInsert`，MathToolbar 从同一张表取活动目标。 -->
                <MathPad v-if="mathBarOn" @close="mathBarOn = false" />
                <!-- ★ D1（2026-11-01）：这里原来还有一份 `imp__inline-notes`，
                     与右侧「校验与提示」面板渲染的是**同一个** `detailNotes`
                     computed。同一信息说两遍，按 AGENTS.md 规则 1 删上块。
                     右侧是唯一提示区，删掉的这 4 行不承载任何独有信息。 -->
                <div class="imp__field">
                  <div class="imp__field-head">
                    <label class="imp__label" :for="`stem-${detailItem.id}`">
                      题干
                    </label>
                    <!-- ★ 5.3：这里原来的「AI 改写」按钮已合并到详情头的
                         「AI 优化」（P8 搬到题干右上角的那个入口也随之删除）。
                         理由见详情头那段注释。 -->
                  </div>
                  <!-- ★ D2/D3（2026-11-03）：题干 / 答案 / 解析统一成
                       `MathInput`，三个框的样式常量只在 `.imp__texthost` 一处。
                       ★ 高度用 `autosize` 的 minRows/maxRows 区分（题干最长），
                         控件类型一致；`rows` 在传了 autosize 时不生效。
                       ★ `compact` 关掉的是「空框也挂一块『还没有内容』」，
                         **不是预览本身**：字段一旦含 `$…$`，MathInput 会把
                         渲染结果直接摆在输入框下面（V-129）。此前 compact
                         是全关预览，于是老师说「AI 没识别出公式」—— 他看到的
                         是 `$\varphi 80$mm` 原文，没有任何渲染证据。
                       ★ 公式工具条整页一条，显隐由详情头的「Σ 公式」开关控制
                         （2026-11-09 反转 D3 的聚焦自动展开）。 -->
                  <div class="imp__texthost">
                    <MathInput
                      :id="`stem-${detailItem.id}`"
                      v-model="detailItem.stem_text"
                      :autosize="{ minRows: 4, maxRows: 14 }"
                      placeholder="题干"
                      label="题干"
                      compact
                      @update:model-value="scheduleAutoSave(detailItem)"
                      @blur="scheduleAutoSave(detailItem)" />
                  </div>
                </div>

                <!-- ★ G5（2026-11-02）：`imp__field-grid`（题型/知识点/难度）
                     与 `imp__needbar` 整块搬去侧栏「判定」面板。
                     为什么：这三项是**同一件事**——「这道题怎么判分」。
                     它们原来横在主列，各占 150/1fr/150px，把题干那一栏
                     挤到只剩一半宽；而判定本身只需要 300px 的一列就够。
                     主列现在只剩「题干 + 选项/答案 + 解析」，即**内容**。 -->

                <!-- 题组材料：没有选项/答案 -->
                <div v-if="detailItem.kind === 'group'" class="imp__group-note">
                  这条是<b>共用条件说明</b>（「第 36~40 题共用」这类交代），
                  不作为题目入库，也不需要确认。
                </div>

                <!-- ★★ 整题（`kind === 'multi'`）：材料题干 + N 个小问。
                     答案与选项**都长在小问上**，父题一个都没有 —— 所以这里
                     整块换成小问编辑区；下面的「选项与答案」对整题不成立
                     （那会把整道分析题当成选择题去凑 4 个选项）。 -->
                <SubQuestionList v-else-if="detailItem.kind === 'multi'"
                  :item="detailItem"
                  :ai-busy="subAiBusy"
                  @change="(subs: SubQuestion[]) => onSubsChange(detailItem, subs)"
                  @ai="onSubAI" />

                <!-- 普通题：选项/答案 + 解析 -->
                <template v-else>
                  <section class="imp__section">
                    <div class="imp__section-head">
                      <span>{{ hasOptionRows(detailItem)
                        ? '选项与答案'
                        : detailItem.qtype === 'FILL_BLANK'
                          ? '填空答案' : '作答与答案' }}</span>
                      <!-- ★ G5：右侧那句「主观题填写参考答案」删了 ——
                           textarea 的 placeholder 已经把这件事说了两遍。
                           客观题保留「自动保存」：那是**行为**（不点保存也会存），
                           不是说明，删了老师会去点那个「保存」按钮。 -->
                      <span v-if="hasOptionRows(detailItem)"
                        class="imp__hint">自动保存</span>
                      <!-- ★ 答案来源徽标（2026-11-09）。
                           答案册是**人工确认过的输入**，AI 是**建议** ——
                           两者不许共用一套样式，否则老师会把册子里的答案
                           当成「AI 猜的」再核一遍，或反过来把 AI 猜的当既成事实。 -->
                      <el-tag v-if="answerSourceTag(detailItem)" size="small"
                        effect="plain"
                        :type="answerSourceTag(detailItem)!.type">
                        {{ answerSourceTag(detailItem)!.label }}
                      </el-tag>
                      <!-- ★ 5.3：答案区原来的「AI 生成答案」已合并到详情头的
                           「AI 优化」。它当年补的洞（答案区一个 AI 入口都没有）
                           现在由那个按钮覆盖，且答案与解析**仍是同一次调用**
                           产出 —— 拆开会让「答案说 A、解析说选 B」无法被发现。 -->
                    </div>

                    <!-- ★ 冲突：卷面与答案册给出两个不同的答案。
                         口径③：**两个都不赢**，`answer` 保持卷面值不动，
                         这里把两边都摆出来，改下方答案即为选边（5.2 才加「点选」）。
                         ★ 不做成「二选一按钮」是刻意的：本轮没有人工裁决的落点，
                           摆了按钮却只改一半状态，比不摆更糟。 -->
                    <div v-if="detailItem.answer_file?.conflict"
                      class="imp__ansfile-conflict">
                      <span class="imp__ansfile-src">卷面</span>
                      <b>{{ detailItem.answer_file.conflict.paper || '（空）' }}</b>
                      <span class="imp__ansfile-src">答案文件</span>
                      <b>{{ detailItem.answer_file.conflict.file || '（空）' }}</b>
                      <span class="imp__hint">改下方答案即为择一</span>
                    </div>

                    <div v-if="hasOptionRows(detailItem)" class="imp__opts">
                      <!-- ★ G5：删掉「点选即答案」——它与小节标题右侧那句
                           「点选即答案，自动保存」是同一句话，隔了 20px 说两遍。
                           下面这两种是**题型专属**的规则（判断题的 A/B 是什么、
                           多选题能不能多选），删了老师会真猜错，所以留下。 -->
                      <div v-if="detailItem.qtype === 'TRUE_FALSE'
                        || detailItem.qtype === 'MULTIPLE_CHOICE'"
                        class="imp__opt-hint">
                        <span v-if="detailItem.qtype === 'TRUE_FALSE'">
                          判断题：A. 正确 / B. 错误
                        </span>
                        <span v-else>可多选</span>
                      </div>
                      <div v-for="(r, ri) in (optRows[detailItem.id] ?? [])"
                        :key="ri" class="imp__opt-row"
                        :class="{ 'is-picked': isPicked(detailItem, r.label) }"
                        @click="pick(detailItem, r.label)">
                        <!-- ★★ 2026-11-09（确认页优化 5.1 · 需求 4）：两行 → **一行三段**。
                             原来是「head 独占一行（选择控件+字母+删）+ 文本框第二行」，
                             四个选项在 340px 的卡片里要占 8 行；三段式后每个选项
                             只占 1–4 行（随文字长短），字母与文本框首行对齐，
                             一列扫下去就能比对。
                             ★ 图片选项仍整行独占（`flex: 0 0 100%`）：几张视图 /
                               几个零件图就是这道题的全部信息，塞进 340px 等于看不清
                               （第七轮的结论，不推翻）。 -->
                        <div class="imp__opt-pick">
                          <!-- ★★ 2026-11-10（需求 2）：左边的选中圆圈（单选圈 /
                               多选框）删了。理由：整行本来就可点（`@click="pick"`），
                               圈只是把「这一行能选」再说一遍，却让 340px 的卡片里
                               每个选项少掉 20px 文字宽。选中状态改由 `.is-picked`
                               的整行底色 + 字母加粗表达，一眼仍能看出答案是哪几项。
                               ★ 单选题的「只能选一个」约束仍然成立：`pick()` 里
                                 按 qtype 分支覆盖 `picked`，不依赖控件。 -->
                          <span class="imp__opt-label"
                            @click.stop="pick(detailItem, r.label)">{{ r.label }}</span>
                        </div>
                        <!-- 中段：文本框占满剩余宽。`@click.stop` 保留 ——
                             老师点文本框是要改字，不许顺手把答案改了。 -->
                        <div class="imp__texthost is-opt" @click.stop>
                          <MathInput
                            :id="`opt-${detailItem.id}-${r.label}`"
                            v-model="r.text"
                            :autosize="{ minRows: 1, maxRows: 4 }"
                            compact
                            :label="`选项 ${r.label}`"
                            :placeholder="optionFigureIndex(detailItem, r.label) >= 0
                              ? '图片选项（可补充文字）' : '选项内容'"
                            @update:model-value="scheduleAutoSave(detailItem)"
                            @blur="scheduleAutoSave(detailItem)" />
                        </div>
                        <!-- ★★ 2026-11-10（需求 3）：原来的「删」字按钮换成
                             右上角一个红点：平时是个 7px 圆点（不占文字宽），
                             鼠标移上去原地扩展成「删除」按钮，点它才删。
                             判断题固定 A/B 不给删，所以红点也不出现。
                             ★ 用 `@click.stop` 是硬要求：红点压在卡片右上角，
                               冒泡上去会先触发 `pick()` —— 变成「点删除却选了答案」。 -->
                        <button v-if="detailItem.qtype !== 'TRUE_FALSE'"
                          type="button" class="imp__opt-dot"
                          :aria-label="`删除选项 ${r.label}`"
                          title="删除这个选项"
                          @click.stop="removeOpt(detailItem, ri)">
                          <span class="imp__opt-dotdot" aria-hidden="true" />
                          <span class="imp__opt-dotxt">删除</span>
                        </button>
                        <!-- 图片选项：整幅、不裁、点击看大图 -->
                        <el-image v-if="optionFigureIndex(detailItem, r.label) >= 0
                          && optionFigureUrl(detailItem, r.label)"
                          :src="optionFigureUrl(detailItem, r.label)"
                          :preview-src-list="[optionFigureUrl(detailItem, r.label)]"
                          preview-teleported hide-on-click-modal
                          fit="contain" class="imp__opt-fig"
                          @click.stop />
                        <span v-else-if="optionFigureIndex(detailItem, r.label) >= 0"
                          class="imp__opt-fig is-empty">图</span>
                      </div>
                      <div class="imp__opt-acts">
                        <el-button v-if="detailItem.qtype !== 'TRUE_FALSE'"
                          size="small" text type="primary"
                          @click="addOpt(detailItem)">+ 添加选项</el-button>
                        <span class="imp__picked">
                          本题答案：
                          <b>{{ ans[detailItem.id]?.picked.join('') || '未选' }}</b>
                        </span>
                        <span v-if="detailItem.qtype === 'SINGLE_CHOICE'
                          && optionsOf(detailItem).length !== 4"
                          class="imp__warn">
                          选项数 {{ optionsOf(detailItem).length }}（选择题应为 4）
                        </span>
                      </div>
                    </div>

                    <div v-else class="imp__ans">
                      <template v-if="detailItem.qtype === 'FILL_BLANK'">
                        <div class="imp__ans-row">
                          <span class="imp__label">空数</span>
                          <el-input-number v-model="ans[detailItem.id].blanks"
                            :min="1" :max="10" size="small"
                            controls-position="right" style="width: 90px"
                            @change="scheduleAutoSave(detailItem)" />
                        </div>
                        <div class="imp__texthost">
                          <MathInput
                            v-model="ans[detailItem.id].text"
                            :autosize="{ minRows: 3, maxRows: 10 }"
                            placeholder="每行一个空的答案；同一空多个可接受答案用 / 分隔"
                            label="填空答案"
                            compact
                            @update:model-value="scheduleAutoSave(detailItem)"
                            @blur="scheduleAutoSave(detailItem)" />
                        </div>
                      </template>
                      <template v-else>
                        <label class="imp__label">参考答案 / 作答要点</label>
                        <div class="imp__texthost">
                          <MathInput
                            v-model="ans[detailItem.id].text"
                            :autosize="{ minRows: 3, maxRows: 10 }"
                            placeholder="主观题无 ABCD 选项；这里填写参考答案或评分要点（入库前必须填）"
                            label="参考答案"
                            compact
                            @update:model-value="scheduleAutoSave(detailItem)"
                            @blur="scheduleAutoSave(detailItem)" />
                        </div>
                      </template>
                    </div>
                  </section>
                </template>

                <!-- ★ 解析留在外层：独立题与**整题**都有解析 —— 整题的解析是
                     「整道大题怎么解」，不属于某一个小问。原来它和「选项/答案」
                     同在一个 `<template v-else>` 里，整题一旦不走那个分支，
                     解析框会连着一块消失（老师会以为「这题没解析」）。
                     题组材料头（group）仍然不给解析：它本身不是题目。 -->
                <section v-if="detailItem.kind !== 'group'" class="imp__section">
                  <div class="imp__section-head">
                    <span>解析</span>
                    <!-- ★ 5.3：解析区原来的「AI 优化解析 / AI 生成解析」已合并到
                         详情头的「AI 优化」。那个按钮当年靠文案切换表达
                         「生成 / 优化」两种语义；现在由后端按解析空不空自动选
                         （空→生成、非空→优化），界面不再需要这个区分。 -->
                  </div>
                  <div class="imp__texthost">
                    <MathInput
                      v-model="detailItem.explanation"
                      :autosize="{ minRows: 3, maxRows: 12 }"
                      placeholder="解析（可选；勾选「生成解析」时缺解析会调用 AI）"
                      label="解析"
                      compact
                      @update:model-value="scheduleAutoSave(detailItem)"
                      @blur="scheduleAutoSave(detailItem)" />
                  </div>
                </section>

                <!-- ══ AI 建议层（A2 · 2026-11-03）═════════════════════
                     内联区块整块删除，改成**弹窗**（见页尾 `aiSugDialog`）。
                     ★ 为什么不留内联版本：采纳完面板还挂在那儿，
                       老师会以为「还有一份没处理」；而两个入口渲染同一份
                       建议态，改一处漏一处是早晚的事。
                     ★ 数据形状没变（`before/after/source_ref/code` 都还在），
                       搬的只是呈现方式。 -->

                <!-- ══ 校验与提示（P6）═══════════════════════════════
                     ★★ 从右侧栏搬到这里：老师的操作是「改题干 → 看提示 →
                        确认」，三件事在同一列从上往下做，不需要把视线
                        甩到屏幕最右边。
                     ★ 内容仍是同一份 `detailNotes`（没有复制判断逻辑）。 -->
                <section class="imp__section">
                  <div class="imp__section-head">
                    <span>校验与提示</span>
                    <el-tag v-if="isAbnormal(detailItem)" size="small"
                      type="warning" effect="plain">异常</el-tag>
                    <el-tag v-else size="small" type="success"
                      effect="plain">正常</el-tag>
                  </div>
                  <!-- ★ D4 第 1 小条（2026-11-03）：批次头 `.imp__batchwarn`
                       整条删除后，「从告警跳到题」不能跟着消失 ——
                       `locateWarning()` 的入口搬到这里，每条批次级提示
                       都是一个可点 chip，点完直接选中对应题。
                       ★ 与下面的逐题提示用同一套 inline chip 样式，
                         只是多了 `is-clickable`（虚线边框 + 手型）。 -->
                  <div v-if="groupedBatchNotes.length"
                    class="imp__notes is-batchnotes">
                    <button v-for="(n, i) in groupedBatchNotes" :key="`b-${i}`"
                      type="button" class="imp__notechip is-clickable"
                      :class="`is-${n.tone}`"
                      :title="batchNoteTitle(n)" @click="locateWarning(n)">
                      {{ n.text }}<span v-if="n.count > 1"
                        class="imp__notecount">×{{ n.count }}</span>
                    </button>
                  </div>
                  <!-- ★ D6：一条一个 `<li>` 换成 inline chips + flex-wrap。
                       宽度不够自然换行，不砍字、不折叠成「N 条提示」。
                       ★ 8 类提示仍全部渲染，靠 tone 分色而不是靠换行分隔。 -->
                  <div v-if="detailNotes.length" class="imp__notes">
                    <span v-for="n in detailNotes" :key="n.text"
                      class="imp__notechip" :class="`is-${noteTone(n)}`"
                      :title="noteTitle(n)">{{ n.text }}</span>
                  </div>
                  <p v-if="!detailNotes.length && !groupedBatchNotes.length"
                    class="imp__hint">未发现需要处理的问题</p>
                </section>

                <div class="imp__meta">
                  识别页码：{{ detailItem.page ?? '-' }}
                  <span v-if="detailItem.question_id">
                    · 已入库题目 #{{ detailItem.question_id }}
                  </span>
                  <span v-if="detailItem.discard_reason">
                    · 丢弃原因：{{ detailItem.discard_reason }}
                  </span>
                  <span v-if="detailItem.section_title">
                    · 大题：{{ detailItem.section_title }}
                  </span>
                </div>
              </div>

              <!-- 详情侧栏：题目属性 / 校验 / 配图 / AI / 题组
                   ★ G5：顺序是**按老师的操作顺序**排的 ——
                   先把「这道题的属性」（题型/科目/知识点/难度）定下来，
                   再看「有没有问题」（校验），然后处理配图，
                   最后才看 AI 建议与本组小题。 -->
              <aside class="imp__detail-aside">
                <section class="imp__panel">
                  <div class="imp__panel-head">
                    <h3>题目属性</h3>
                    <div class="imp__panel-head-right">
                      <!-- ★ 门槛提示跟着判定项一起搬过来：它说的就是这
                           三个字段没填全，留在主列会与控件分家 -->
                      <el-tag v-if="!ready(detailItem)" size="small"
                        type="danger" effect="plain">未填全</el-tag>
                      <el-tag v-else size="small" type="success"
                        effect="plain">可确认</el-tag>
                      <!-- ★★ 2026-11-10（需求 5）：重新匹配知识点 + 难度。
                           ★ 不放在知识点下拉旁边：它同时改「知识点」和「难度」，
                             贴着其中一个会让人以为只重算那一项。
                           ★ 已入库 / 已丢弃 / 题组标题不给点：前者属性归题库管，
                             后者根本不是一道题。理由写在 title 里，不靠置灰猜。 -->
                      <el-button size="small" type="primary" plain
                        class="imp__matchbtn"
                        :loading="matchingProps"
                        :disabled="matchingProps
                          || detailItem.kind === 'group'
                          || detailItem.status === 'CONFIRMED'
                          || detailItem.status === 'DISCARDED'"
                        :title="detailItem.kind === 'group'
                          ? '题组标题不是一道题，没有属性可匹配'
                          : detailItem.status === 'CONFIRMED'
                            ? '这道题已入库，属性请到题库改'
                            : detailItem.status === 'DISCARDED'
                              ? '这道题已丢弃'
                              : '按题干重新匹配知识点与难度（不改题型）'"
                        @click="matchItemProps(detailItem)">
                        匹配
                      </el-button>
                    </div>
                  </div>
                  <div class="imp__field-grid">
                    <div class="imp__field">
                      <label class="imp__label">题型</label>
                      <el-select v-model="detailItem.qtype" size="small"
                        style="width: 100%"
                        @change="onQtypeChange(detailItem)">
                        <el-option v-for="(lab, k) in I.QTYPE_LABELS" :key="k"
                          :label="lab" :value="k" />
                      </el-select>
                    </div>
                    <!-- ★★ 2026-11-16：这里**重新可编辑**。11-15 一度改成只读标签，
                         原因是当时的「科目」下拉只改前端变量、不回写批次 ——
                         老师换了科目，批次上的范围一个字都没变，重开又变回去，
                         知识点候选也没跟着换（那是更坏的一种「假控件」）。
                         现在 `PATCH /batches/{id}/` 会真的改库：
                           · 收回范围导致「已挂知识点越界」时**先弹确认**，
                             授权后才清空，并回执清了几道题；
                           · 改完按新范围重拉知识点候选；
                           · **不重算**已有 AI 建议（要走「批量 AI → 知识点」）。
                         ★ 放在知识点**上方**：先定范围，才看得懂下面的候选。 -->
                    <div class="imp__field">
                      <label class="imp__label">科目范围</label>
                      <el-select v-model="scopeCourseIds" multiple collapse-tags
                        collapse-tags-tooltip size="small"
                        placeholder="不选 = 全部科目"
                        :disabled="scopeSaving || !scopeEditable"
                        style="width: 100%"
                        @change="onScopeChange">
                        <el-option v-for="c in courses" :key="c.id"
                          :label="c.name" :value="c.id" />
                      </el-select>
                      <!-- ★ 不能改时**说出原因**：一个灰掉的下拉不解释原因，
                           老师只会反复点它，然后认定「这功能坏了」。 -->
                      <span v-if="scopeLockReason" class="imp__hint">
                        {{ scopeLockReason }}
                      </span>
                    </div>
                    <div class="imp__field imp__field--wide">
                      <label class="imp__label">
                        知识点 <em class="imp__required" aria-label="必选"
                          title="必选">*</em>
                      </label>
                      <el-select v-model="detailItem.node_id" size="small"
                        filterable clearable placeholder="知识点"
                        :loading="nodesLoading"
                        style="width: 100%"
                        @change="scheduleAutoSave(detailItem)">
                        <el-option-group v-for="(g, gi) in nodeGroups" :key="gi"
                          :label="g.label">
                          <el-option v-for="n in g.items" :key="n.id"
                            :label="`${n.code} ${n.name}`" :value="n.id" />
                        </el-option-group>
                        <template #empty>
                          <span class="imp__hint" style="padding: 0 12px">
                            所选科目还没有可用知识点，先去「知识库」建
                          </span>
                        </template>
                      </el-select>
                    </div>
                    <div class="imp__field">
                      <label class="imp__label">
                        难度 <em class="imp__required" aria-label="必选"
                          title="必选">*</em>
                      </label>
                      <el-select v-model="detailItem.difficulty" size="small"
                        clearable placeholder="难度" style="width: 100%"
                        @change="scheduleAutoSave(detailItem)">
                        <el-option v-for="(lab, k) in DIFFICULTY_LABELS" :key="k"
                          :label="`${k} ${lab}`" :value="Number(k)" />
                      </el-select>
                    </div>
                  </div>
                  <!-- ★ 清单 #1（已签字）：`.imp__needbar` 整块删除。
                       「确认本题」按钮 `:disabled="!ready(detailItem)"` + 知识点/难度
                       label 上的红色 `*` 已两次表达同一件事，这句是在替布局兜底。 -->
                </section>

                <section class="imp__panel">
                  <div class="imp__panel-head">
                    <h3>配图与素材</h3>
                    <span class="imp__hint">
                      {{ detailItem.figures?.length || 0 }} 张
                    </span>
                    <!-- ★★ 第十一轮：原来的「素材管理」按钮换成「添加」。
                         删/裁/增/归属四件事全部内联在这张卡片上（见下），
                         那个 62vw 的抽屉已删除 —— 它把「改一张图」变成了
                         「开抽屉、改、关抽屉」三步，而图本来就在这个面板里。
                         ★ 已入库的题不给：后端 `attach_figures` 直接 409，
                           留个按钮就是「点了有反馈、实际没作用」。 -->
                    <el-button v-if="!detailItem.question_id"
                      size="small" type="primary" plain
                      :loading="adjustOpen && cropIntent === 'add'"
                      @click="openAdd">
                      添加
                    </el-button>
                  </div>
                  <div v-if="!hasFigure(detailItem)" class="imp__figempty">
                    还没有素材
                  </div>
                  <div v-else class="imp__figlist">
                    <!-- ★ B2：只显示图。不再堆说明文字与「为什么挂在这」的
                         调试面板（那些在「校验与提示」里）。 -->
                    <!-- ★★ 2026-11-05：改成**单张完整预览**。原来多图平铺，
                         360px 面板里每张只剩缩略图大小，"图挂错没有"这件事
                         反而看不清。多张时用下面那条缩略图切换。 -->
                    <div v-if="currentFig" class="imp__figcard is-main"
                      draggable="true"
                      @dragstart="onFigureDragStart(detailItem, figIndex)"
                      @dragend="draggingFigure = null">
                      <div class="imp__figthumb">
                        <!-- ★ 第七轮：侧栏只有 300px 宽，图再怎么补也看不清细节
                             （实测量到 256×285，原图 481×535）。补的不是放大
                             容器，是**点击看原图**。 -->
                        <el-image v-if="figUrls[figureKey(detailItem, figIndex)]"
                          :src="figUrls[figureKey(detailItem, figIndex)]"
                          :preview-src-list="[
                            figUrls[figureKey(detailItem, figIndex)]]"
                          preview-teleported hide-on-click-modal
                          fit="contain" class="imp__fig" />
                        <span v-else class="imp__hint">加载中…</span>
                      </div>
                      <div class="imp__figcap">
                        <el-tag size="small" effect="plain">
                          {{ attachLabel(detailItem, currentFig.attach_point) }}
                        </el-tag>
                        <el-tag v-if="figureNeedsReview(currentFig)" size="small"
                          type="warning" effect="dark">待确认</el-tag>
                        <!-- ★ 第八轮：字母按「填满网格的阅读顺序」推出来的，
                             与「卷面字母 + 一对一配对」不是一个可信度。
                             不另开一个标签（这张卡上已有 3 个），
                             改这句文案本身 —— 差一个字，老师能看出依据。 -->
                        <el-tag v-if="currentFig.auto_split" size="small"
                          type="success" effect="plain">
                          {{ currentFig.attach_debug?.letter_source
                            === 'LAYOUT_ORDER'
                            ? '自动拆分（按顺序）' : '自动拆分' }}
                        </el-tag>
                        <!-- ★ 第十轮：共用图必须一眼看出来。它在几道题里
                             各有一份，老师在其中一道题里看到「这张图怎么
                             也在这」时，唯一的解释就在这个标签上。 -->
                        <el-tag v-if="currentFig.shared" size="small"
                          type="primary" effect="plain">
                          {{ currentFig.shared_seq?.length === 2
                            ? `共用（第${currentFig.shared_seq[0]}–${currentFig.shared_seq[1]}题）`
                            : (currentFig.shared_item_ids?.length
                              ? `共用给 ${currentFig.shared_item_ids.length} 题`
                              : '共用图') }}
                        </el-tag>
                        <span v-if="detailFigCount > 1" class="imp__figcount">
                          {{ figIndex + 1 }} / {{ detailFigCount }}
                        </span>
                      </div>
                      <!-- ★★ 第十一轮：挂载点从「素材管理」抽屉搬到这里。
                           上面那排标签是**只读**的结论，这里是**改**它的入口。
                           已占用的位置禁掉：两张图挂同一个选项时后端不报错，
                           组卷时只有一张生效，老师会以为另一张丢了。 -->
                      <div v-if="!detailItem.question_id" class="imp__figmount">
                        <span class="imp__figmount-label">挂到</span>
                        <el-select size="small" class="imp__figmount-sel"
                          :model-value="String(currentFig.attach_point ?? '')"
                          :loading="attachingFigure[
                            figureKey(detailItem, figIndex)]"
                          @change="(v: string) => onSetAttach(
                            detailItem, figIndex, v)">
                          <el-option v-for="m in mountOptions(detailItem)"
                            :key="m.value" :label="m.label" :value="m.value"
                            :disabled="m.value !== currentFig.attach_point
                              && mountedPoints(detailItem).includes(m.value)" />
                        </el-select>
                      </div>
                      <!-- ★ 需求 1（2026-11-10）：配图大小。100% = 原尺寸，
                           一路传到导出（PDF/Word 也按这个比例印）。
                           ★ 只给题干图/材料图/小问图：选项图的大小由选项格
                             决定，再叠一层缩放会让同一排四个图大小不一。
                           ★ 已入库的题不给（后端同样 409）。 -->
                      <div v-if="canResizeFigure(detailItem)" class="imp__figscale">
                        <span class="imp__figscale-label">大小</span>
                        <el-slider class="imp__figscale-slider"
                          :model-value="Math.round(figScaleOf(detailItem) * 100)"
                          :min="20" :max="200" :step="10"
                          :show-tooltip="false" :disabled="figScaleBusy"
                          @input="(v: number) => (figScaleLocal = v / 100)"
                          @change="(v: number) => onFigureScale(detailItem, v / 100)" />
                        <span class="imp__figscale-val">
                          {{ Math.round(figScaleOf(detailItem) * 100) }}%
                        </span>
                        <el-button v-if="figScaleOf(detailItem) !== 1"
                          size="small" link
                          @click="onFigureScale(detailItem, 1)">原尺寸</el-button>
                      </div>
                      <!-- ★ 动作单独一行：标签 + 按钮挤在 300px 里会
                           「确认」掉到第二行、「一键分割」再掉第三行，
                           而它们要表达的是「这张图怎么处理」。 -->
                      <!-- ★ 已入库的题（`question_id` 非空）一个都不给：
                           后端 `attach_figures` / `confirm_figure` 对已入库的
                           题直接 409，按钮留着就是"点了有反馈、实际没作用"。 -->
                      <div v-if="!detailItem.question_id" class="imp__figacts">
                        <el-button v-if="figureNeedsReview(currentFig)"
                          size="small" type="primary" plain
                          :loading="confirmingFigure[
                            figureKey(detailItem, figIndex)]"
                          @click.stop="onConfirmFigure(detailItem, figIndex)">
                          确认
                        </el-button>
                        <!-- ★ 第九轮：一键分割拆得不对时，还有别的路可走 ——
                             进框选页改框，再决定「裁剪」还是「分割选项」。 -->
                        <el-button size="small" plain
                          @click.stop="openAdjust(figIndex)">
                          调整
                        </el-button>
                        <!-- ★ 第十轮：真题里「一张图服务连续几道题」是常态
                             （卷面写「第 12-15 题图」）。图注规整的由后端
                             自动判 `SHARED_CAPTION`，这里给老师一条手工路。 -->
                        <el-button size="small" plain
                          @click.stop="openShare(figIndex)">
                          共用
                        </el-button>
                        <el-button v-if="currentFig.attach_debug?.montage_candidate"
                          size="small" type="primary" plain
                          @click.stop="openSplit(figIndex)">
                          一键分割
                        </el-button>
                        <!-- ★★ 第十一轮：删除从抽屉搬进来，且**排在最后**。
                             4 个按钮（确认/调整/共用/删除）在 284px 里正好一行；
                             「一键分割」是条件按钮，多出来时靠 `flex-wrap`
                             换到第二行，而不是把别的按钮压扁。 -->
                        <el-button size="small" type="danger" plain
                          :loading="removingFigure[
                            figureKey(detailItem, figIndex)]"
                          @click.stop="onDeleteFigure(detailItem, figIndex)">
                          删除
                        </el-button>
                      </div>
                    </div>

                    <!-- 缩略图条：只有一张时不渲染（那时它只是重复一遍主预览） -->
                    <div v-if="detailFigCount > 1" class="imp__figstrip">
                      <button v-for="(f, fi) in detailItem.figures" :key="fi"
                        type="button" class="imp__figmini"
                        :class="{ 'is-active': fi === figIndex }"
                        :title="attachLabel(detailItem, f.attach_point)"
                        @click="detailFigIndex = fi">
                        <el-image v-if="figUrls[figureKey(detailItem, fi)]"
                          :src="figUrls[figureKey(detailItem, fi)]" fit="cover" />
                        <span v-else class="imp__hint">…</span>
                        <span class="imp__figmini-no">{{ fi + 1 }}</span>
                      </button>
                    </div>
                  </div>
                  <!-- ★★ 第十一轮：撤销自动拆分从抽屉搬到这里。
                       它是**整组**操作（拆出来的是 N 张，撤销要全收回去），
                       所以不挂在某一张图下 —— 放面板底部一行小字，
                       既不占那排动作按钮，也不会被误认成「只撤这张」。 -->
                  <div v-if="!detailItem.question_id && detailAutoSplits.length"
                    class="imp__figsplits">
                    <div v-for="s in detailAutoSplits"
                      :key="s.source_figure_ref" class="imp__figsplit">
                      <span class="imp__hint">
                        第 {{ s.page ?? '—' }} 页的拼图被自动拆成
                        {{ (s.blocks ?? []).length }} 张
                      </span>
                      <el-button size="small" link
                        @click="onUndoSplit(
                          detailItem, String(s.source_figure_ref ?? ''))">
                        撤销
                      </el-button>
                    </div>
                  </div>
                </section>

                <!-- ★★ P8/P9（2026-11-02）：「AI 改写与解析」面板整块删除。
                     两个触发按钮已分别搬到题干 / 解析的右上角（主列），
                     建议层也搬到了解析下方 —— 留着这个面板就是**两处入口
                     做同一件事**，而且两处的建议态会各显示一份。
                     ★ 「允许联网」复选框一并删：文案自己写着
                       「本机未配置，开了会明确报错」，它从来不生效；
                       `aiUseWeb` 保留且默认 false，能力（参数透传）
                       没有丢，只是不再给一个必然报错的开关。
                     ★ 采纳能力没有丢：`adoptSegment` 现在挂在三段建议弹窗上，
                       一段一个按钮、字段同样标 EDITED。
                     ★ 5.3：那两个「右上角」的触发按钮也一并删了 ——
                       三个 AI 入口合并成详情头的一个「AI 优化」。 -->
                <!-- P8/P9（2026-11-02）：「AI 建议」面板删除。
                     ★ value 没有丢 —— `validationNotes` 里新增一条汇总
                       「AI 建议：答案 B（85%）· 知识点 #12」，
                       跟着「校验与提示」一起出现在主列。
                     ★ 它本来就没有采纳按钮（只列 value + confidence），
                       所以「删展示不等于删能力」在这里不构成能力丢失：
                       真正的采纳入口仍是「判定」面板的下拉与答案区点选。 -->

                <!-- ★ 整题化（2026-11-07）：原来的「本组小题」面板删除。
                     小问不再是一条条独立题目，而在这道题内部 ——
                     选它跳到「另一道题」这件事本身已经不成立了。
                     小问的浏览与编辑在主列的「小问」区（见下）。 -->

                <!-- ★★ P7（2026-11-02）：「识别信息」面板整块删除。
                     ★ 四个字段一个都没丢，各有更近的位置：
                       · 批次 / 来源 → 页头（老师看整批时就在那儿）
                       · 页码      → 主列 `imp__meta`「识别页码」
                       · 状态      → 左侧列表卡片的状态标签 + 筛选页签
                     ★ 它原来还有「已入库题号」「丢弃原因」「大题标题」
                       三个真正只在这里出现的字段？没有 —— 那三个
                       早就在 `imp__meta` 里了（这次核对过）。
                     所以删除 = 去掉一块「四个字段都已在别处」的重复面板，
                     不是删信息。 -->
              </aside>
            </div>
          </div>
        </section>
      </div>
    </template>

    <!-- ══════════════════════════════════════════════════════════
         ③ 重新导入 / 批量操作
         ══════════════════════════════════════════════════════════ -->
    <el-dialog v-model="uploadOpen" title="返回修改 / 重新导入"
      width="640px" append-to-body>
      <div class="imp__dialog">
        <p class="imp__hint">
          重新上传会新建批次；当前批次的未入库修改不会丢失。
        </p>
        <div class="imp__uploadrow">
          <div class="imp__filestate">
            <span class="imp__label">选择文件</span>
            <div class="imp__filepick">
              <el-upload
                :auto-upload="false"
                :show-file-list="false"
                accept=".doc,.docx,.pdf,.xlsx,.xls,.png,.jpg,.jpeg,.webp"
                :on-change="onPickMainFile"
              >
                <el-button>选择文件</el-button>
              </el-upload>
              <span v-if="file" class="imp__hint">{{ file.name }}</span>
              <span v-else class="zf-dim">未选择</span>
            </div>
          </div>
        </div>
        <!-- 科目范围：与首页上传卡片同一套语义（多选 / 不选 = 全部）。
             ★ 这里不能省：从批次里「重新导入」是另一个入口，少了它，
               老师会以为范围跟着上一批自动带过来了（`openUpload` 确实预填了，
               但预填可以被清空，看不到控件就不知道当前是什么范围）。 -->
        <div class="imp__uploadrow">
          <div class="imp__filestate">
            <span class="imp__label">科目（可多选）</span>
            <el-select v-model="uploadCourseIds" multiple filterable clearable
              collapse-tags collapse-tags-tooltip size="small"
              placeholder="不选 = 全部科目" style="min-width: 280px">
              <el-option v-for="c in courses" :key="c.id"
                :label="`${c.name}（${c.code}）`" :value="c.id" />
            </el-select>
          </div>
        </div>
        <div class="imp__ai">
          <span class="imp__ai-label">AI 介入</span>
          <el-checkbox-group v-model="aiScope" size="small">
            <el-checkbox v-for="o in AI_SCOPE_OPTIONS" :key="o.value"
              :value="o.value">{{ o.label }}</el-checkbox>
          </el-checkbox-group>
        </div>
      </div>
      <template #footer>
        <el-button @click="uploadOpen = false">取消</el-button>
        <el-button type="primary" :loading="uploading" @click="upload">
          上传并切题
        </el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="bulkOpen" title="批量操作" width="600px"
      append-to-body>
      <div class="imp__bulk">
        <section class="imp__bulk-section">
          <h4>批量确认</h4>
          <p class="imp__hint">
            只确认<b>你勾选的那几道</b>；缺知识点或难度的会点名列出，不会被静默跳过。
            当前勾选 {{ checkedItems.length }} 道（当前筛选 {{ checkableVisible.length }} 道）。
          </p>
          <el-button type="primary" :disabled="!checkedItems.length"
            @click="bulkConfirm">
            确认勾选的 {{ checkedItems.length }} 道
          </el-button>
        </section>

        <el-divider />

        <section class="imp__bulk-section">
          <h4>批量修正题型</h4>
          <p class="imp__hint">
            只改<b>你勾选的那几道</b>的题型，并清空该题旧答案形态；题干/选项文字不变。
            当前勾选 {{ checkedItems.length }} 道。
          </p>
          <div class="imp__bulk-row">
            <el-select v-model="bulkQtype" placeholder="选择题型"
              style="width: 180px">
              <el-option v-for="(lab, k) in I.QTYPE_LABELS" :key="k"
                :label="lab" :value="k" />
            </el-select>
            <el-button :disabled="!bulkQtype || !checkedItems.length"
              @click="bulkApplyQtype">
              应用到勾选的 {{ checkedItems.length }} 道
            </el-button>
          </div>
        </section>

        <el-divider />

        <section class="imp__bulk-section">
          <h4>批量设置难度 / 知识点</h4>
          <p class="imp__hint">
            人工指定，不调 AI、不扣积分。两样都是入库的前置条件。
          </p>
          <div class="imp__bulk-row">
            <el-select v-model="bulkDifficulty" clearable placeholder="难度"
              style="width: 130px">
              <el-option v-for="(lab, k) in DIFFICULTY_LABELS" :key="k"
                :label="`${k} ${lab}`" :value="Number(k)" />
            </el-select>
            <el-button :disabled="bulkDifficulty == null || !checkedItems.length"
              @click="bulkApplyDifficulty">
              设为难度
            </el-button>
          </div>
          <div class="imp__bulk-row">
            <el-select v-model="bulkNodeId" filterable clearable
              placeholder="知识点" :loading="nodesLoading" style="width: 240px">
              <el-option-group v-for="(g, gi) in nodeGroups" :key="gi"
                :label="g.label">
                <el-option v-for="n in g.items" :key="n.id"
                  :label="`${n.code} ${n.name}`" :value="n.id" />
              </el-option-group>
            </el-select>
            <el-button :disabled="bulkNodeId == null || !checkedItems.length"
              @click="bulkApplyNode">
              设为知识点
            </el-button>
          </div>
        </section>

        <el-divider />

        <section class="imp__bulk-section">
          <h4>批量 AI</h4>
          <p class="imp__hint">
            只处理<b>你勾选的 {{ checkedItems.length }} 道</b>。先按上限预检余额，
            不够就整批拒绝（一道请求都不发）；跑到一半没钱会立即停，剩余题记为「余额不足」。
            「改题干」「写解析」只产出<b>建议</b>，逐题采纳后才改字。
          </p>
          <el-checkbox-group v-model="bulkAiActions" size="small">
            <el-checkbox v-for="o in BULK_AI_OPTIONS" :key="o.value"
              :value="o.value">
              <el-tooltip :content="o.hint" placement="top">
                <span>{{ o.label }}</span>
              </el-tooltip>
            </el-checkbox>
          </el-checkbox-group>
          <div class="imp__bulk-row">
            <el-checkbox v-model="bulkUseWeb" size="small">
              允许联网（本机未配置，开了会明确报错）
            </el-checkbox>
          </div>
          <el-button type="primary"
            :loading="bulkAiBusy"
            :disabled="!checkedItems.length || !bulkAiActions.length"
            @click="runBulkAI">
            对勾选的 {{ checkedItems.length }} 道执行
          </el-button>

          <el-alert v-if="bulkAiError" type="error" :closable="false"
            :title="bulkAiError" class="imp__bulkalert" />
          <p v-if="bulkAiPrecheck && !bulkAiPrecheck.uses_own_key"
            class="imp__hint">
            本批预计需 {{ bulkAiPrecheck.need_yuan }} 元，
            当前 {{ bulkAiPrecheck.balance_yuan }} 元 —— 一道请求都没发。
          </p>

          <!-- 逐题逐动作的结果：批量最怕只给一个总数 -->
          <div v-if="bulkAiResult" class="imp__bulkresult">
            <div class="imp__bulkresult-head">
              <span>共 {{ bulkAiResult.results.length }} 项</span>
              <span v-if="bulkAiResult.stopped" class="imp__resumeerr">
                中途余额耗尽，剩余项未处理
              </span>
              <span v-if="bulkAiResult.precheck.uses_own_key" class="imp__hint">
                用自带 Key，不走积分
              </span>
            </div>
            <table class="imp__bulktable">
              <thead>
                <tr><th>题</th><th>动作</th><th>结果</th></tr>
              </thead>
              <tbody>
                <tr v-for="(c, i) in bulkAiResult.results" :key="i"
                  :class="{ 'is-fail': !c.ok && c.code }">
                  <td>第 {{ c.seq }} 题</td>
                  <td>{{ bulkActionLabel(c.action) }}</td>
                  <td :title="c.detail || c.code">
                    {{ bulkCellText(c.code, c.ok) }}
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <el-alert v-if="bulkResult" type="success" :closable="false"
          :title="bulkResult" class="imp__bulkalert" />
      </div>
      <template #footer>
        <el-button @click="bulkOpen = false">关闭</el-button>
      </template>
    </el-dialog>

    <!-- ★ 裁剪对话框全页只有**一份实例**（见下面的 `<FigureCropDialog>`）：
         「添加」与「调整」共用它，靠 `cropIntent` 区分语义。
         这里不再挂第二份 —— 两处入口做同一件事是最典型的
         「改了一处、另一处没改」，而且两个实例的 `item` 可能指向不同的题。 -->
    <!-- ══ 5.3 · AI 优化建议弹窗（题干 / 选项 / 答案 / 解析四段）══════
         一次请求恒回四段。**两种采纳入口并存**（2026-11-16）：
         每段各自一个「采纳」，弹窗底部再有一个「全部采纳」。
         它们不是互斥的选项 —— 想逐段过目就一段段点，想全收就一次点完。
         ★ 2026-11-10 需求 2 起「选项」单列一段（文本与格式规范）；
           它只提醒、不拦 —— 格式规范化必然要动写法。
         ★ 为什么不分三个弹窗：三段是同一道题的同一批建议，分开打开会让
           老师来回切换，而他真正要比对的是「这三段是不是同一套说法」。
         ★ 「全部采纳」为什么是原子的：原口径担心「混采让老师漏看答案」，
           那条担心仍然成立 —— 所以只在**真有覆盖风险**时弹一次确认
           （手改过 / 答案由模型重新作答），并写明会覆盖哪几段。
           没有风险的场合不该再拦一道，否则确认框会被无脑点掉。 -->
    <el-dialog v-model="aiSugOpen" width="860px" append-to-body
      :title="aiSugTitle" :close-on-click-modal="false">
      <div v-if="detailAiSug?.error" class="imp__aisugerr">
        {{ detailAiSug.error }}
      </div>
      <p v-else-if="detailAiSug?.busy" class="imp__hint">
        生成中…（一次调用拿到题干 / 选项 / 答案 / 解析四段建议）
      </p>

      <div v-else-if="detailAiSug" class="imp__segs">
        <section v-for="seg in detailAiSug.segs" :key="seg.field"
          class="imp__seg">
          <div class="imp__seghead">
            <span class="imp__label">{{ SEG_LABEL[seg.field] }}</span>
            <!-- 不能采纳的原因先给标签，详细原因在下面那行 —— 两处都要，
                 标签让老师一眼扫到「这段不用管」，那行说明为什么。 -->
            <el-tag v-if="segTagText(seg)" size="small" effect="plain"
              :type="segTagType(seg)">{{ segTagText(seg) }}</el-tag>
            <span v-if="seg.low_confidence" class="imp__hint">
              置信度偏低，请逐字核对
            </span>
            <span class="imp__segspacer" />
            <el-button v-if="canAdoptSeg(seg)" size="small" type="primary"
              :loading="adopting" :disabled="adoptingAll"
              @click="adoptSegment(detailItem!, seg)">
              采纳
            </el-button>
          </div>

          <!-- 没跑 / 被拦 / 失败：原因必须写出来，不许只留一段空白 -->
          <p v-if="seg.skip_reason" class="imp__hint">{{ seg.skip_reason }}</p>

          <!-- 异常**提醒**（2026-11-10 需求 2）：这一段跑了、也给了建议，
               但有几处要请老师核对。★ 与 `skip_reason` 并列而不是替换 ——
               「这段没跑」和「这段跑了但有疑点」是两种处理方式。 -->
          <!-- ★ 循环变量**不能叫 `w`**：`verify_ingest_warning_copy.py` 的 W06 会拦住
               模板里**所有**以 `w` 为根的插值（当初写 `{{ w.length > 64 ? … : w }}`
               从判据旁边走过去，老师直接看到 `QUESTION_COUNT_MISMATCH` 小圆片）。
               这里 `segWarnings()` 返回的是 `ParsedWarning[]`，渲染 `.text` 本身合规，
               但为了**不削弱那条判据**，改名而不是放宽正则。 -->
          <el-alert v-for="sn in segWarnings(seg)" :key="sn.code" :title="sn.text"
            :type="sn.tone === 'danger' ? 'error' : 'warning'"
            :closable="false" show-icon class="imp__segwarn">
            <template v-if="sn.detail" #default>
              <span class="imp__hint">{{ sn.detail }}</span>
            </template>
          </el-alert>

          <div v-if="seg.before || seg.after" class="imp__aisugcols">
            <div>
              <span class="imp__label">{{ SEG_LABEL[seg.field] }} · 原文</span>
              <pre class="imp__aisugtext is-before">{{ seg.before || '（原来是空的）' }}</pre>
            </div>
            <div>
              <span class="imp__label">{{ SEG_LABEL[seg.field] }} · 建议</span>
              <pre class="imp__aisugtext">{{ seg.after }}</pre>
            </div>
          </div>

          <p v-if="seg.detail" class="imp__aisugerr">{{ seg.detail }}</p>
          <!-- 来源强弱：`GENERAL` / `kb_scope≠NODE` 必须难看，见 segSourceWeak -->
          <p class="imp__aisugsrcleft" :class="{ 'is-weak': segSourceWeak(seg) }">
            {{ segSourceText(seg) }}
          </p>
        </section>

        <!-- 这一轮花了多少 / 余额多少。不说金额，老师只会看到「少了一段」 -->
        <p v-if="detailAiSug.precheck && !detailAiSug.precheck.unknown"
          class="imp__precheck">
          本次估算 {{ detailAiSug.precheck.need_yuan }} 元 ·
          余额 {{ detailAiSug.precheck.balance_yuan }} 元
          <span v-if="detailAiSug.precheck.uses_own_key">
            （机构自带 Key，不计积分）
          </span>
        </p>
      </div>

      <template #footer>
        <el-button @click="closeAISug">关闭</el-button>
        <!-- 「全部采纳」与每段那个「采纳」是**两个并列入口**，不是二选一的
             替代关系：老师想全收就一次点完，想逐段过目就一段段点，两者
             随时都在。所以只看「有没有可采纳的段」，不再按段数隐藏 ——
             只剩一段时它和段内的按钮作用重叠，但那是允许重叠，不是冲突。 -->
        <el-button v-if="adoptableSegs.length" type="primary"
          :loading="adoptingAll" :disabled="adopting"
          @click="adoptAllSegments(detailItem!)">
          全部采纳（{{ adoptableSegs.length }} 段）
        </el-button>
      </template>
    </el-dialog>

    <ManualCropDialog
      v-if="batch"
      v-model="manualOpen"
      :batch-id="batch.id"
      @created="onManualCreated" />

    <!-- 单题重新框选（第六轮第 7 项）。`v-if` 挂 item 而不是 batch：
         弹窗要的是「这一道题」，题目被删/切走时应当直接不存在。 -->
    <ResegmentDialog
      v-if="resegItem && batch"
      v-model="resegOpen"
      :batch-id="batch.id"
      :item="resegItem"
      :course-name="scopeCourseLabel"
      @adopt="onResegmentAdopt" />

    <!-- 原题预览浮窗（5.2）。**常挂**而不是跟着弹窗开关：
         切题时组件不能重建，否则拖好的位置和折叠状态会被重置。
         `:item` 换成新题时浮窗自己按新框重载。 -->
    <OriginPreviewPanel
      v-if="batch && selectedItem"
      v-model:open="originOpen"
      :item="detailItem"
      :batch-id="batch.id"
      :siblings="items"
      :course-name="scopeCourseLabel"
      @adopt="onOriginAdopt" />

    <!-- ★ 卷面放大预览（需求 6）。**双击**左侧卷面里的任意一道题打开
         （单击只切校对，见 `selectItem(it, true)`）。
         ★ `v-if="sheetPreviewItem"`：题被切走/筛掉时弹窗自己消失，
           不会留一个「预览第 12 题」而左边已经没有第 12 题的空窗。
         ★ `scale=1.22` + `sheet` 纸感：这是**看观感**的位置，和窄栏的
           「扫一眼有没有题」不是一个用途，所以字号与图都放大。
           选项列数仍按原题布局算（`optionCols`），不在这里写死。 -->
    <el-dialog
      v-model="sheetPreviewOpen"
      :title="sheetPreviewItem
        ? `卷面预览 · 第 ${sheetPreviewItem.seq} 题` : '卷面预览'"
      width="760px" top="6vh" append-to-body destroy-on-close>
      <div v-if="sheetPreviewItem" class="imp__sheetdlg">
        <PaperSheetPreview :items="[sheetPreviewItem]" :scale="1.22" sheet />
      </div>
      <template #footer>
        <span class="imp__hint">按打印卷面的排版规则渲染，不是导出校样</span>
        <el-button size="small" @click="sheetPreviewOpen = false">关闭</el-button>
      </template>
    </el-dialog>

    <!-- ★ 用 `v-if` 而不是只靠 `v-model`：弹窗打开时立刻要跑
         「建议 → 裁 → 取预览」三步，组件必须先挂载。 -->
    <OptionSplitDialog
      v-if="splitItem && batch"
      v-model="splitOpen"
      :batch-id="batch.id"
      :item="splitItem"
      :index="splitIndex"
      @done="onFiguresChanged" />

    <!-- 裁剪弹窗：**添加**与**调整**共用这一个实例（`intent` 区分语义）。
         ★ 第十一轮之前它挂在素材管理抽屉里，抽屉删掉后由侧栏两个按钮打开：
           「添加」= 整页框选加新图；「调整」= 预填这张图的框、默认替换。
         `v-if` 挂 item：题目被切走/删掉时这个弹窗应当直接不存在。 -->
    <FigureCropDialog
      v-if="adjustItem && batch"
      v-model="adjustOpen"
      :batch-id="batch.id"
      :item="adjustItem"
      :intent="cropIntent"
      :answer-label="cropAnswerLabel"
      :replace-index="adjustIndex"
      @updated="onFiguresChanged" />

    <!-- 共用（第十轮）：一图多配。`items` 传整批，弹窗自己算「哪些题不能再挂」。 -->
    <ShareFigureDialog
      v-if="shareItem && batch"
      v-model="shareOpen"
      :item="shareItem"
      :items="items"
      :index="shareIndex"
      @shared="onShared" />
  </div>
</template>
<style scoped>
/* ══════════════════════════════════════════════════════════════
   页面骨架
   ══════════════════════════════════════════════════════════════ */
.imp {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-4);
  min-width: 0;
}
/* ★★ 工作台定高：`100dvh` 减去「顶栏 + 上下留白」。
   为什么必须定高而不是 min-height：`.imp__workspace` 靠 `flex: 1` 吃剩余空间，
   而 flex 分配的前提是容器**有确定高度**。只给 min-height 时容器高度由内容
   决定，flex 就没有可分配的空间 —— 实测工作台被内容撑到 **5042px**，
   左右两栏的内部滚动全部失效，整页变成一条长卷轴（题目区「可见」只是
   被视口裁出来的假象）。
   为什么这个减法可以写死 `topbar + padding`：这两项是**页面外层**的固定开销，
   不随页头层次变化；页头自己的高度用 flex 交给它，不参与这个减法。
   原来的 `calc(100vh - 360px)` 之所以是错的，就是因为它把「页头 256px」也算进去了。 */
.imp--workbench {
  height: calc(100dvh - var(--zf-layout-topbar) - var(--zf-space-6) * 2);
  /* 矮屏兜底：压到 560 以下就没法逐题看了，宁可整页滚 */
  min-height: 560px;
}
.imp__title {
  margin: 2px 0 0;
  font-size: var(--zf-text-2xl);
  line-height: var(--zf-leading-tight);
  color: var(--zf-text-primary);
}
/* ★ 清单 #2（已签字）：`.imp__sub` 说明段样式随之删除（无调用方）。 */
.imp__hint {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
  line-height: var(--zf-leading-normal);
}
.imp__label {
  display: block;
  margin-bottom: var(--zf-space-1);
  font-size: var(--zf-text-sm);
  font-weight: var(--zf-weight-medium);
  color: var(--zf-text-secondary);
}
.imp__required { color: var(--zf-danger); font-style: normal; }
.imp__linkbtn {
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--zf-brand);
  font: inherit;
  cursor: pointer;
}
.imp__linkbtn:hover { text-decoration: underline; }

/* ══════════════════════════════════════════════════════════════
   ① 上传页
   ══════════════════════════════════════════════════════════════ */
.imp__landing {
  max-width: 920px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-4);
  padding-top: var(--zf-space-6);
}
.imp__landing-head {
  display: flex;
  justify-content: space-between;
  gap: var(--zf-space-6);
  align-items: flex-start;
}
/* ★ C3（2026-11-04）：`.imp__steps` 的样式随三步条一起删除（无调用方）。 */
.imp__uploadcard { padding: var(--zf-space-5); }
/* ★ F2：切题全程进度条（数据来自 `parse-progress/`，不是定时器动画） */
.imp__parseprog {
  margin-top: var(--zf-space-3);
  padding-top: var(--zf-space-3);
  border-top: 1px dashed var(--zf-border);
}
.imp__parseprog-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--zf-space-2);
  margin-bottom: var(--zf-space-1);
}
.imp__parseprog-head .imp__label { margin-bottom: 0; }
/* 已用时：与百分比同一行，弱化处理 —— 它是旁证，不是进度本身 */
.imp__took { margin-left: 4px; opacity: .72; }
/* ★ 不确定态：只有「在动」这个信息，没有任何比例含义。
   高度与 `el-progress :stroke-width="8"` 对齐，切换时高度不跳。 */
.imp__uncertain {
  position: relative;
  height: 8px;
  border-radius: var(--zf-radius-pill);
  background: var(--zf-bg-subtle);
  border: 1px solid var(--zf-border-subtle);
  overflow: hidden;
}
.imp__uncertain-bar {
  position: absolute;
  top: 0;
  left: -35%;
  width: 35%;
  height: 100%;
  border-radius: var(--zf-radius-pill);
  background: var(--zf-brand);
  animation: imp-uncertain 1.4s ease-in-out infinite;
}
.imp__uncertain.is-failed .imp__uncertain-bar { background: var(--zf-danger); }
@keyframes imp-uncertain {
  0% { left: -35%; }
  100% { left: 100%; }
}
/* 系统要求减少动效时：静止的一小段，仍然不表达比例 */
@media (prefers-reduced-motion: reduce) {
  .imp__uncertain-bar { left: 0; width: 35%; animation: none; }
}
.imp__parseprog-err {
  margin: var(--zf-space-2) 0 0;
  font-size: var(--zf-text-xs);
  color: var(--zf-danger);
}
.imp__uploadrow {
  display: flex;
  align-items: center;
  gap: var(--zf-space-4);
  flex-wrap: wrap;
}
.imp__filestate {
  flex: 1;
  min-width: 260px;
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-1);
}
.imp__filepick {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  min-width: 0;
}
.imp__filepick .imp__hint {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
/* ★ 2026-11-16：`.imp__scopetags`（只读标签组）整块删除 —— 科目范围已改回
   可编辑的多选下拉，那段样式没有调用方了。留着的代价是下一个人以为
   「还有个只读形态要用」，照着它去还原一个已经废掉的交互。 */
/* ★ 清单 #3（已签字）：`.imp__hintblock` 整块删除（无调用方）。 */
.imp__ai {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  flex-wrap: wrap;
  margin-top: var(--zf-space-3);
  padding-top: var(--zf-space-3);
  border-top: 1px dashed var(--zf-border);
}
.imp__ai-label {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}

/* ══════════════════════════════════════════════════════════════
   ② 顶部概览与操作栏（sticky）
   ══════════════════════════════════════════════════════════════ */
.imp__topbar {
  /* ★ 常态**不再整体 sticky**：它原来有 396px 高，一粘顶就把半屏吃掉。
     滚动后由 `.imp__ctxbar` 那条 40px 的上下文条接班。
     z-index 与 top 一起撤掉 —— 粘的不再是它，留着一个不生效的层级
     只会让下一个人误以为它还在参与层叠。 */
  position: static;
  display: flex;
  flex-direction: column;
  /* ★ 页头不参与父容器的空间分配：默认 `flex-shrink: 1` 会让它被工作台挤扁，
     挤扁的表现是文字被裁、按钮换行，而不是「高度变小」 —— 看不出根因。 */
  flex: 0 0 auto;
  gap: var(--zf-space-2);
  padding: var(--zf-space-2) var(--zf-space-4);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-lg);
  background: var(--zf-bg-surface);
  box-shadow: var(--zf-shadow-xs);
}
.imp__topbar-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-4);
  flex-wrap: wrap;
}
.imp__topbar-title {
  display: flex;
  align-items: baseline;
  gap: var(--zf-space-2);
  min-width: 240px;
  flex-wrap: wrap;
}
/* 页头里的 h1 比上传页的小一号：这里要的是「哪一批」，不是宣传语 */
.imp__topbar .imp__title { margin: 0; font-size: var(--zf-text-lg); }
/* ★ 清单 #4 / D5（已签字）：`.imp__sourcetype` / `.imp__headnote` 删除。
   标题行只剩 `#N + 状态 + 进度 + 筛选`。 */
.imp__topbar-actions {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  margin-left: auto;
  flex-wrap: wrap;
}
/* ── 折叠区里的两枚数据（原 `.imp__metrics` 的后两张卡）──
   ★ 只留这两项：配图自动/待确认、AI 写入/未生效，在筛选与题型里都没有副本。
     总题数 / 待确认 / 异常 / 已确认四项已删 —— 同等信息在 `.imp__filter` 上，
     而且那一份能点。 */
.imp__metric {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
  padding: 2px var(--zf-space-2);
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-pill);
  background: var(--zf-bg-subtle);
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  white-space: nowrap;
}
.imp__metric b { color: var(--zf-text-primary); }
.imp__typebar {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  flex-wrap: wrap;
  min-width: 0;
}
.imp__typebar-label {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}
.imp__typechip {
  padding: 2px var(--zf-space-2);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-pill);
  background: var(--zf-bg-surface);
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  white-space: nowrap;
}
.imp__typechip b { color: var(--zf-text-primary); }

/* ── 常驻上下文条 + 折叠区 ────────────────────────────────────────────
   ★ 两者包在**同一个** sticky 容器里：分开的话，`.imp` 的 24px 间隙会把
     摘要行和它的折叠内容撑成两张不相干的卡，看起来不像「这条能展开」。
   ★ 高度上限靠 `.imp__ctxbar { height: 40px }` 保证，与展开与否无关 ——
     展开只加下面那块，粘顶条的厚度不变（判据 3：≤ 48px）。 */
.imp__ctx {
  position: sticky;
  top: var(--zf-layout-topbar);
  z-index: var(--zf-z-sticky);
  display: flex;
  flex-direction: column;
  /* ★ 同上：这条的高度由内容决定，不许被工作台挤掉 ——
     挤掉时 `.imp__ctxbar` 会从 40px 缩到 34px（实测），
     现象是「按 40 写的高度却量出 34」，很难一眼看出是 flex 分配干的。 */
  flex: 0 0 auto;
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-surface);
  box-shadow: var(--zf-shadow-xs);
  overflow: hidden;
}
.imp__ctxbar {
  display: flex;
  align-items: center;
  gap: var(--zf-space-3);
  flex: 0 0 40px;
  height: 40px;
  padding: 0 var(--zf-space-3);
}
.imp__ctxtoggle {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  margin-left: -6px;
  padding: 2px 6px;
  border: 0;
  border-radius: var(--zf-radius-sm);
  background: transparent;
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
  cursor: pointer;
  white-space: nowrap;
}
.imp__ctxtoggle:hover { background: var(--zf-bg-hover); }
.imp__ctxcaret {
  display: inline-block;
  color: var(--zf-text-tertiary);
  transition: transform .15s ease;
}
/* 收起时 ▾（朝下=可展开），展开后翻上去 */
.imp__ctxcaret.is-open { transform: rotate(180deg); }
.imp__ctxprogress {
  margin-left: auto;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  white-space: nowrap;
}
.imp__ctxpanel {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
  padding: var(--zf-space-3);
  border-top: 1px dashed var(--zf-border);
}
/* ── AI 后台进度条（G4）──
   ★ 一条横贯页头的细带，不是弹窗、不是遮罩：切题已经完成，老师
     **现在就能校对**，进度只是告诉他「还有几道在补」。用遮罩挡住
     整页会把这个事实说反 —— 那看起来像「还不能用」。 */
.imp__aibar {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  padding: 6px var(--zf-space-3);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-subtle);
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
}
.imp__aibar.is-failed {
  border-color: var(--zf-danger, #d9534f);
  background: var(--zf-danger-bg, rgba(217, 83, 79, 0.08));
}
.imp__aibar.is-partial {
  border-color: var(--zf-warning, #d9a441);
  background: var(--zf-warning-bg, rgba(217, 164, 65, 0.08));
}
.imp__aibar-track { width: 160px; flex: none; }
.imp__aibar-text { color: var(--zf-text-primary); }
.imp__aibar-sub {
  /* ★ 明细单列，不挤在正文里：`PARTIAL` 的「20/20」与「3 道没成功」
     必须同时看得见，合成一句会读成「全好了」 */
  color: var(--zf-text-tertiary);
  max-width: 320px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.imp__aibar-actions { margin-left: auto; display: inline-flex; gap: 4px; }

/* ── 答案文件匹配条（2026-11-09）──────────────────────────────
   ★ 与 `.imp__aibar` 同形不同色：两条横条并排出现时，
     「答案从哪来」和「AI 干了什么」必须一眼分得开。
   ★ 只在传过答案文件时渲染（`answer_match !== null`）。 */
.imp__ansbar {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  padding: 6px var(--zf-space-3);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-subtle);
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
}
.imp__ansbar.is-error {
  border-color: var(--zf-danger, #d9534f);
  background: var(--zf-danger-bg, rgba(217, 83, 79, 0.08));
}
.imp__ansbar-text { color: var(--zf-text-primary); }
.imp__ansbar-sub { color: var(--zf-text-tertiary); }
.imp__ansbar-list {
  margin: 0;
  padding-left: 1.1em;
  font-size: var(--zf-text-sm);
  line-height: 1.7;
}
/* 上传页第二行：答案文件槽位。与第一行同一张卡片，只多一条虚线分隔 */
.imp__uploadrow--answer {
  margin-top: var(--zf-space-3);
  padding-top: var(--zf-space-3);
  border-top: 1px dashed var(--zf-border);
}
/* 冲突题：两边值并列。★ 不加红色报警语义 —— 它是「待裁决」不是「错」 */
.imp__ansfile-conflict {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  margin: var(--zf-space-2) 0;
  padding: 4px var(--zf-space-2);
  border-left: 2px solid var(--zf-warning, #d9a441);
  background: var(--zf-warning-bg, rgba(217, 164, 65, 0.08));
  border-radius: var(--zf-radius-sm);
  font-size: var(--zf-text-sm);
}
.imp__ansfile-src { color: var(--zf-text-tertiary); }
/* ★ D4：筛选整块搬进 `.imp__topbar-title`（标题 + 状态右侧）。
   该行是 `align-items: baseline`，筛选盒子有自己的边框和内边距，
   按基线对齐会往下沉一截 —— 单独让它居中。 */
.imp__topbar-title .imp__filters { align-self: center; }
.imp__filters {
  display: inline-flex;
  gap: 2px;
  padding: 2px;
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-subtle);
}
.imp__filter {
  border: 0;
  border-radius: var(--zf-radius-sm);
  background: transparent;
  padding: 5px var(--zf-space-3);
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
  cursor: pointer;
  white-space: nowrap;
}
.imp__filter:hover { background: var(--zf-bg-hover); }
.imp__filter.is-active {
  background: var(--zf-bg-surface);
  color: var(--zf-brand);
  font-weight: var(--zf-weight-semibold);
  box-shadow: var(--zf-shadow-xs);
}
.imp__filter.is-abnormal.is-active { color: var(--zf-danger); }
/* ★ 方案 A：训练入口做成文字按钮的样子，与首页卡片齐平。
   裸链接会带下划线与主题蓝，看起来像外部跳转。 */
.imp__tool-link {
  display: inline-flex;
  align-items: center;
  height: 24px;
  padding: 0 8px;
  font-size: var(--zf-text-sm);
  color: var(--zf-text-regular, #606266);
  text-decoration: none;
  border: 1px solid var(--zf-border);
  border-radius: 4px;
  background: transparent;
}
.imp__tool-link:hover {
  color: var(--zf-primary, #409eff);
  border-color: var(--zf-primary, #409eff);
}
.imp__hometraining { display: flex; justify-content: flex-end; }

/* ── 未完成导入（E3）：上传页顶部 ── */
.imp__resumecard {
  padding: var(--zf-space-4);
  border-left: 3px solid var(--zf-warning);
}
.imp__resume-head {
  display: flex;
  align-items: baseline;
  gap: var(--zf-space-2);
  margin-bottom: var(--zf-space-2);
}
/* ★★ C1（2026-11-04）：表头与数据行共用**同一套** grid 模板。
   分开写两套列宽，会在某个屏宽下错开半列 —— 那种错位没人报 bug，
   只会让老师觉得「这个表不可信」。 */
.imp__resumelist {
  list-style: none;
  margin: 0;
  padding: 0;
}
.imp__resumeth,
.imp__resumeli {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 92px 84px 112px 164px;
  gap: var(--zf-space-2);
  align-items: center;
}
.imp__resumeth {
  padding: 6px 8px;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
  border-bottom: 1px solid var(--zf-border);
}
.imp__resumeli {
  padding: 8px;
  border-bottom: 1px solid var(--zf-border-subtle);
}
.imp__resumeli:last-child { border-bottom: 0; }
.imp__resumeli:hover { background: var(--zf-bg-subtle); }
.imp__resumemain { min-width: 0; }
.imp__resumego-btn {
  width: 100%;
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  padding: 0;
  border: 0;
  background: none;
  cursor: pointer;
  text-align: left;
}
.imp__resumetime {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
  white-space: nowrap;
}
/* ★ F1 判据②：缺口不只是个数字，要看见是哪几道 */
.imp__resumegap {
  margin: 0;
  font-size: var(--zf-text-xs);
  color: var(--zf-danger);
}
.imp__resumelink {
  margin-left: var(--zf-space-1);
  padding: 0;
  border: 0;
  background: none;
  color: var(--zf-primary);
  font-size: var(--zf-text-xs);
  cursor: pointer;
}
.imp__resumeact {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: var(--zf-space-1);
}
/* ★ C1：分页条。分页在**后端**（`listBatches` 的 limit/offset + total），
   前端不再用「再看 N 批」累加 —— 那会在批次变多后越拉越大，而且
   「共 N 批」与列表页数会不一致。 */
.imp__resumepager {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: var(--zf-space-2);
  margin-top: var(--zf-space-2);
}
.imp__resumetitle {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--zf-text-primary);
}
.imp__resumenum {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}
.imp__resumego {
  font-size: var(--zf-text-xs);
  color: var(--zf-primary);
  white-space: nowrap;
}
.imp__resumeerr {
  margin: var(--zf-space-2) 0 0;
  font-size: var(--zf-text-xs);
  color: var(--zf-danger);
}

/* 入库结果 */
.imp__resultcard {
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-lg);
  background: var(--zf-bg-surface);
  padding: var(--zf-space-3) var(--zf-space-4);
}
.imp__result-head {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  flex-wrap: wrap;
}
.imp__resultlist {
  margin: var(--zf-space-2) 0 0;
  padding-left: var(--zf-space-5);
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  max-height: 120px;
  overflow: auto;
}
.imp__resultlist--bad { color: var(--zf-danger); }

/* ══════════════════════════════════════════════════════════════
   ③ 主工作区：左列表 / 右详情
   ══════════════════════════════════════════════════════════════ */
.imp__workspace {
  display: grid;
  /* ★ G5（2026-11-02）：列表列 380 → 340。题干在详情主列，
     列表列每多 40px，题干就少 40px；而列表里的行**本来就截断**显示
     （`第 12 题 · 表面粗糙度…`），多这 40px 不会让任何一行变完整。 */
  grid-template-columns: 340px minmax(0, 1fr);
  gap: var(--zf-space-4);
  /* ★ 高度不再写死「视口减常数」：页头多高由它自己决定，
     这块只负责吃掉剩下的空间（父容器 `.imp--workbench` 有确定高度）。
     `min-height` 保住「再挤也要能逐题看」的下限，破了就让整页滚。 */
  /* ★ 基础尺寸写 `0%` 而不是 `auto`：`auto` 会拿**内容高度**当基准，
     实测内容有 5000px，于是它有资格「要求」这么大的空间，再按比例把
     页头与上下文条一起挤小。写 0 之后它只吃剩下的，挤不动别人。 */
  flex: 1 1 0%;
  min-height: 320px;
  align-items: stretch;
}
.imp__listpane,
.imp__detailpane {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-lg);
  background: var(--zf-bg-surface);
  overflow: hidden;
}
.imp__pane-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-2);
  padding: var(--zf-space-3) var(--zf-space-4);
  border-bottom: 1px solid var(--zf-border);
  font-size: var(--zf-text-sm);
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-text-primary);
  flex: none;
}
.imp__list {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: var(--zf-space-2);
}

/* 卷面预览模式（需求 6）的滚动容器。
   ★ 与 `.imp__list` 同一条 flex 规则：不写 `min-height: 0`，
     内容一长就把左侧栏撑出滚动条之外，页头跟着被顶走。 */
.imp__paperlist {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: var(--zf-space-2);
}
.imp__sheetdlg { max-height: 70vh; overflow: auto; }

/* 列表行 */
.imp__row {
  width: 100%;
  display: flex;
  gap: var(--zf-space-2);
  align-items: flex-start;
  text-align: left;
  padding: var(--zf-space-2) var(--zf-space-2);
  border: 1px solid transparent;
  border-bottom-color: var(--zf-border-subtle);
  border-radius: var(--zf-radius-md);
  background: transparent;
  cursor: pointer;
  color: inherit;
  font: inherit;
}
.imp__row:hover { background: var(--zf-bg-hover); }
.imp__row.is-checked {
  background: color-mix(in srgb, var(--zf-brand) 6%, transparent);
}
/* ★ 勾选区独立于「选中该题」：点勾选框只切换勾选，不切右侧详情。
   用 `@click.stop` 拦住冒泡，样式上给一点左侧留白区分开。 */
.imp__row-check {
  display: inline-flex;
  align-items: center;
  padding-top: 2px;
  flex: 0 0 auto;
}
.imp__row:focus-visible {
  outline: 2px solid var(--zf-brand);
  outline-offset: 1px;
}
.imp__row.is-selected {
  border-color: var(--zf-brand-border);
  background: var(--zf-brand-subtle);
}
.imp__row.is-abnormal { border-left: 3px solid var(--zf-danger); }
.imp__row.is-done { border-left: 3px solid var(--zf-success); }
.imp__row.is-discarded { opacity: .5; }
.imp__row.is-dragover {
  outline: 1px dashed color-mix(in srgb, var(--zf-brand) 40%, transparent);
  outline-offset: -2px;
}
.imp__row-seq {
  flex: none;
  min-width: 34px;
  padding-top: 1px;
  font-family: var(--zf-font-mono);
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
}
.imp__row-body {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.imp__row-top {
  display: flex;
  align-items: center;
  gap: var(--zf-space-1);
  flex-wrap: wrap;
}
.imp__badge {
  padding: 0 6px;
  border-radius: var(--zf-radius-pill);
  background: var(--zf-danger-bg);
  color: var(--zf-danger);
  font-size: 11px;
  line-height: 18px;
}
.imp__badge.is-saving {
  background: var(--zf-warning-bg);
  color: var(--zf-warning);
}
.imp__row-stem {
  font-size: var(--zf-text-sm);
  color: var(--zf-text-primary);
  line-height: var(--zf-leading-normal);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.imp__row-meta {
  display: flex;
  gap: 4px;
  flex-wrap: wrap;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}
.imp__row-subs {
  display: flex;
  gap: 3px;
  flex-wrap: wrap;
  margin-top: 2px;
}
/* 整题的小问进度：空心 = 缺答案，实心 = 已填 */
.imp__subchip {
  padding: 0 4px;
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-sm);
  font-size: 10px;
  line-height: 14px;
  color: var(--zf-text-tertiary);
}
.imp__subchip.is-done {
  border-color: var(--zf-success);
  color: var(--zf-success);
}
.imp__row-note {
  font-size: 11px;
  color: var(--zf-warning);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.imp__row-note.is-ok { color: var(--zf-success); }
.imp__row-note.is-danger { color: var(--zf-danger); }
.imp__row-thumb {
  flex: none;
  width: 52px;
  height: 42px;
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-sm);
  overflow: hidden;
  background: var(--zf-bg-subtle);
}
.imp__row-thumb .el-image { width: 100%; height: 100%; }
.imp__row-thumb.is-empty {
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 11px;
  color: var(--zf-text-tertiary);
}

/* 详情头 */
.imp__detail-head {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-3);
  flex-wrap: wrap;
  padding: var(--zf-space-2) var(--zf-space-4);
  border-bottom: 1px solid var(--zf-border);
  background: var(--zf-bg-surface);
}
.imp__detail-headleft,
.imp__detail-actions {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  flex-wrap: wrap;
}
.imp__detail-seq {
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-text-primary);
}
.imp__back { display: none; }
.imp__saveflash { font-size: var(--zf-text-xs); color: var(--zf-text-tertiary); }
.imp__saveflash.is-ok { color: var(--zf-success); }
.imp__detail-scroll {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: var(--zf-space-4);
}
.imp__detail-grid {
  display: grid;
  /* ★ G5：侧栏 320 → 300，省下的 20px 全给题干。判定面板里最宽的是
     知识点下拉（`min-width: 0` + 省略号），300px 够用。 */
  grid-template-columns: minmax(0, 1fr) 300px;
  gap: var(--zf-space-4);
  align-items: start;
}
.imp__detail-main {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-4);
  min-width: 0;
}
.imp__detail-aside {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-3);
  min-width: 0;
}
.imp__field { min-width: 0; }

/* ★★ D2（2026-11-03）：题干 / 答案 / 解析的**唯一**样式事实源。
   改下面四个变量，三个框同时变（判据：字号 / 行高 / 内边距 / 边框色
   逐项一致，且「改一处三处同时变」）。
   MathInput 内部是 el-input textarea，用 :deep 穿透到 .el-textarea__inner；
   预览区也吃同一组变量，避免「输入框一套字号、预览另一套」。 */
.imp__texthost {
  --imp-text-font: var(--zf-text-sm);
  --imp-text-lh: var(--zf-leading-loose);
  --imp-text-pad: 8px 10px;
  --imp-text-border: var(--zf-border);
  min-width: 0;
}
.imp__texthost :deep(.el-textarea__inner) {
  font-size: var(--imp-text-font);
  line-height: var(--imp-text-lh);
  padding: var(--imp-text-pad);
  border-color: var(--imp-text-border);
  resize: vertical;
}
.imp__texthost :deep(.zf-minput__preview),
.imp__texthost :deep(.zf-minput__body) {
  font-size: var(--imp-text-font);
  line-height: var(--imp-text-lh);
}
/* ★ 2026-11-05：选项框也换成 MathInput（此前是裸 el-input，于是「点公式工具
   没反应」——工具条靠 focus 注册，没登记的框插不进去）。只改尺寸，
   字号/行高/边框仍吃 `.imp__texthost` 那一组，不另立一套。
   ★ 2026-11-09：原来这里还有 `resize: none; overflow: hidden`。
   现在选项框走 `autosize(1/4)`：高度由 element 算、`resize` 由 MathInput
   的 `:resize` 关，`overflow` 也由 MathInput 的 `.is-autosize` 接管
   （它必须能滚 —— `overflow: hidden` 会把超过 4 行的文字切掉且不报错）。 */
.imp__texthost.is-opt {
  --imp-text-pad: 2px 8px;
  min-width: 0;
}
/* ★ 2026-11-10 需求 3：`.imp__mathbar` 那条 `position: sticky` 已删除。
   它自己占位、滚动时却钉在滚动区顶部，内容从下面穿过去被压住。
   工具条现在是 `MathPad`（fixed 跟随聚焦框），位置逻辑与样式都在组件里，
   这里不再需要任何容器样式 —— 留一条空壳样式只会让人以为还能在这儿调。 */
/* ★ 字段头「标签 + 右侧小按钮」一行。用 space-between 而不是
   把按钮塞进 label 里 —— label 的 `for` 要指向 textarea，多一个
   按钮在里面会让点标签也触发按钮的焦点态。
   ★ 5.3：AI 入口已合并到详情头，字段头右侧现在只剩「自动保存」这类提示。 */
.imp__field-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-2);
}
/* AI 建议层：左侧一道竖线，和普通内容区隔开 —— 它是**临时**的，
   采纳或放弃后就消失，不能看起来像常驻的正文块。 */
.imp__aisugsec {
  border-left: 3px solid var(--zf-primary, #409eff);
  padding-left: var(--zf-space-2);
}
.imp__field-grid {
  /* ★ G5：从「150px + 1fr + 150px」的三列横排改成竖排。
     它现在住在 300px 宽的侧栏面板里，横排会把每个控件压到 90px 以下，
     题型下拉里的「多项选择题」会直接截成「多项…」。竖排还顺带让
     「题型 → 知识点 → 难度」的判定顺序从上往下读得出来。 */
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: var(--zf-space-2);
}
.imp__field--wide { min-width: 0; }
/* ★ 清单 #1（已签字）：`.imp__needbar` 删除（无调用方）。
   必选信息由 label 红 `*` + 「确认本题」按钮禁用态承担。 */
/* ★ D1：`.imp__inline-notes` / `.imp__note` 随详情主列提示条一并删除（无调用方）。
   提示只剩右侧一处，样式见 `.imp__notes`。 */
.imp__section {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
  padding-top: var(--zf-space-3);
  border-top: 1px solid var(--zf-border-subtle);
}
.imp__section-head,
.imp__panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-2);
  flex-wrap: wrap;
}
/* 「题目属性」右上角的 状态标签 + 匹配按钮 一组。
   ★ 不把按钮直接当 `.imp__panel-head` 的第三个子项：那会被
     `space-between` 摆到中间，和标签分家。 */
.imp__panel-head-right {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  margin-left: auto;
}
.imp__section-head span:first-child {
  font-size: var(--zf-text-sm);
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-text-primary);
}
.imp__group-note {
  padding: var(--zf-space-3);
  border-radius: var(--zf-radius-md);
  background: var(--zf-warning-bg);
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  line-height: var(--zf-leading-loose);
}
.imp__meta {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}

/* 侧栏面板 */
.imp__panel {
  padding: var(--zf-space-3);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-surface);
}
.imp__panel-head h3 {
  margin: 0;
  font-size: var(--zf-text-sm);
  color: var(--zf-text-primary);
}
/* ★ D6（2026-11-03）：提示区从「一条一行」改成 inline chips。
   `flex-wrap: wrap` 是核心：宽度不够自然换行，不砍字也不折叠成「N 条提示」。
   判据：1280×800 下高度 ≤ 改前 60%，8 类提示仍全部可见。 */
.imp__notes {
  display: flex;
  flex-wrap: wrap;
  gap: 5px 6px;
  margin: var(--zf-space-2) 0 0;
  padding: 0;
  list-style: none;
  font-size: var(--zf-text-xs);
  line-height: var(--zf-leading-normal);
}
.imp__notechip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  max-width: 100%;
  padding: 2px 8px;
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-pill);
  background: var(--zf-bg-subtle);
  color: var(--zf-text-secondary);
  font-size: var(--zf-text-xs);
  line-height: var(--zf-leading-normal);
  text-align: left;
}
.imp__notechip.is-ok { color: var(--zf-success); }
.imp__notechip.is-warn { color: var(--zf-warning); }
.imp__notechip.is-danger { color: var(--zf-danger); }
/* 批次级提示可点（D4 迁来的 locateWarning），用虚线边框与逐题提示区分，
   不额外加「批次」二字 —— 规则 1：删不动就改样式，不加文字。 */
.imp__notes.is-batchnotes { margin-bottom: 2px; }
.imp__notechip.is-clickable {
  border-style: dashed;
  cursor: pointer;
}
.imp__notechip.is-clickable:hover { border-color: var(--zf-primary); }
.imp__notecount { opacity: 0.7; }
.imp__kv {
  display: grid;
  grid-template-columns: 52px minmax(0, 1fr);
  gap: 4px var(--zf-space-2);
  margin-top: var(--zf-space-2);
  font-size: var(--zf-text-xs);
}
.imp__kv span { color: var(--zf-text-tertiary); }
.imp__kv b { color: var(--zf-text-secondary); font-weight: var(--zf-weight-normal); }
.imp__childlist {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-1);
  margin-top: var(--zf-space-2);
}
.imp__childbtn {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-2);
  width: 100%;
  padding: var(--zf-space-1) var(--zf-space-2);
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-sm);
  background: var(--zf-bg-subtle);
  color: var(--zf-text-secondary);
  font: inherit;
  font-size: var(--zf-text-xs);
  text-align: left;
  cursor: pointer;
}
.imp__childbtn:hover { border-color: var(--zf-brand-border); color: var(--zf-brand); }

/* ══════════════════════════════════════════════════════════════
   选项 / 答案 / 配图（沿用原交互，只换排版）
   ══════════════════════════════════════════════════════════════ */
/* ★ 第七轮：两列卡片。单列时一行 686px 里文本框占 524、图只占 40px；
   题目宽度足够两列，改两列后每张卡片约 340px，图能到 132px 高。 */
.imp__opts {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--zf-space-2);
  align-items: start;
}
/* 窄屏（<1100px 主列）退回单列：两列会把选项文字挤成一行两个字 */
@media (max-width: 1100px) {
  .imp__opts { grid-template-columns: minmax(0, 1fr); }
}
/* ★★ 2026-11-06（第十轮）：`.imp__opts` 是两列 grid，而提示行与动作行
   也是它的子项 —— 不跨列就会**占掉一个卡片位**。
   判断题只有 A/B 两个选项，子项是「提示 + A + B + 动作」四项，
   于是排成 (提示,A)(B,动作)：A 和 B 不在同一行，提示还被画成一张空卡片。
   四选项单选题没有提示行，子项 5 个，正好看不出错位 —— 所以这个 bug
   只在判断题上显形。让这两行横跨整行，与选项数无关。 */
.imp__opt-hint,
.imp__opt-acts { grid-column: 1 / -1; }
.imp__opt-hint { font-size: var(--zf-text-xs); color: var(--zf-text-tertiary); }
.imp__opt-row {
  /* ★ 2026-11-09（5.1 需求 4）：`column` → `wrap` 的横向三段。
     左（字母）· 中（文本框占满）· 右（原「删」，已改为右上角红点）。
     `align-items: flex-start` 是刻意的：文本框长到 4 行时，字母不该
     跟着垂到中间（那会让「这个字母属于哪个框」变得可疑）。
     ★ 2026-11-10：`position: relative` 给右上角红点做定位锚点，
       `padding-right` 留出红点的位置，避免首行文字压到它下面。 */
  position: relative;
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  gap: var(--zf-space-2);
  min-width: 0;
  padding: 6px 20px 6px var(--zf-space-2);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  cursor: pointer;
}
.imp__opt-row:hover { background: var(--zf-bg-hover); }
.imp__opt-row.is-picked {
  border-color: var(--zf-success);
  background: var(--zf-success-bg);
}
/* 左段：只剩字母。★ 2026-11-10 需求 2 删掉了这里的选择圆圈 ——
   整行可点，选中态由底色 +（下面这条）字母加粗表达。 */
.imp__opt-pick {
  display: flex;
  align-items: center;
  gap: var(--zf-space-1);
  flex: 0 0 auto;
  min-height: 26px;
  padding-top: 2px;
}
/* 中段：占满剩余宽 —— `min-width: 0` 是 flex 里长文本不撑破卡片的必要条件 */
.imp__opt-row .imp__texthost {
  flex: 1 1 0;
  min-width: 0;
}
.imp__opt-label {
  min-width: 14px;
  text-align: center;
  font-family: var(--zf-font-mono);
  color: var(--zf-text-secondary);
}
/* 选中态的可视落点：没有圆圈之后，字母是唯一「看哪个被选中」的地方。 */
.imp__opt-row.is-picked .imp__opt-label {
  color: var(--zf-success);
  font-weight: 700;
}
/* ── 选项删除：右上角红点 → 悬停原地展开成「删除」────────────────
   为什么不是常驻按钮：四个选项就是四个红色按钮，一屏里最抢眼的东西
   变成「删」，而老师 99% 的时间是在读选项。红点只在需要时长大。 */
.imp__opt-dot {
  position: absolute;
  top: 3px;
  right: 3px;
  display: flex;
  align-items: center;
  height: 16px;
  padding: 0;
  border: 0;
  border-radius: 999px;
  background: transparent;
  cursor: pointer;
  transition: background-color .15s ease, padding .15s ease;
}
.imp__opt-dotdot {
  width: 7px;
  height: 7px;
  margin: 0 3px;
  border-radius: 50%;
  background: var(--zf-danger);
  flex: 0 0 auto;
  transition: background-color .15s ease, margin .15s ease;
}
.imp__opt-dotxt {
  max-width: 0;
  opacity: 0;
  overflow: hidden;
  white-space: nowrap;
  font-size: var(--zf-text-xs);
  line-height: 16px;
  transition: max-width .15s ease, opacity .12s ease;
}
.imp__opt-dot:hover,
.imp__opt-dot:focus-visible {
  padding: 0 7px 0 5px;
  background: var(--zf-danger);
}
.imp__opt-dot:hover .imp__opt-dotdot,
.imp__opt-dot:focus-visible .imp__opt-dotdot {
  margin: 0;
  background: var(--zf-text-on-accent, #fff);
}
.imp__opt-dot:hover .imp__opt-dotxt,
.imp__opt-dot:focus-visible .imp__opt-dotxt {
  max-width: 42px;
  opacity: 1;
  color: var(--zf-text-on-accent, #fff);
}
/* 图片选项：撑满卡片宽、按比例完整显示（不再 cover 裁切）。
   `flex: 0 0 100%` = 强制换行整行独占（三段式只改文本行）。 */
.imp__opt-fig {
  display: block;
  flex: 0 0 100%;
  width: 100%;
  height: 132px;
  padding: 2px;
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-sm);
  background: var(--zf-bg-subtle);
  cursor: zoom-in;
}
.imp__opt-fig.is-empty {
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
  cursor: default;
}
.imp__opt-acts {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  flex-wrap: wrap;
}
.imp__picked {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}
.imp__warn { font-size: var(--zf-text-xs); color: var(--zf-warning); }
.imp__ans { display: flex; flex-direction: column; gap: var(--zf-space-2); }
.imp__ans-row { display: flex; align-items: center; gap: var(--zf-space-2); }

.imp__figlist {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
  margin-top: var(--zf-space-2);
}
.imp__figcard {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-1);
  padding: var(--zf-space-2);
  border: 1px dashed var(--zf-border);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-subtle);
  cursor: grab;
}
.imp__figcard:active { cursor: grabbing; }
.imp__figthumb {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 84px;
  border-radius: var(--zf-radius-sm);
  background: var(--zf-bg-surface);
  overflow: hidden;
}
.imp__fig {
  width: 100%;
  max-height: 160px;
  border-radius: var(--zf-radius-sm);
  background: #fff;
  cursor: zoom-in;
}
.imp__figcap {
  display: flex;
  align-items: center;
  gap: var(--zf-space-1);
  flex-wrap: wrap;
}
.imp__figcount {
  margin-left: auto;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}
/* ★★ 第十一轮：动作按钮从 4 个变 5 个（确认/调整/共用/一键分割/删除）。
   300px 面板扣掉卡片内边距只剩 284px，5 个按钮一行放不下 ——
   允许换行，而不是缩小字号或压扁内边距（后者会让「删除」与「共用」
   挨得更近，误触代价最高）。 */
.imp__figacts {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: var(--zf-space-1);
}
/* ★ 需求 1：配图大小（相对原尺寸）。滑块占满剩余宽度，百分比固定 34px
   —— 数字变宽变窄会让滑块跟着跳，「拖一点就滑一段」的手感就是这么来的。 */
.imp__figscale {
  display: flex;
  align-items: center;
  gap: var(--zf-space-1);
}
.imp__figscale-label {
  flex: 0 0 auto;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}
.imp__figscale-slider {
  flex: 1 1 auto;
  min-width: 0;
  /* el-slider 默认上下留 12px，面板里太占高 —— 收到一行高度 */
  margin: 0 4px;
}
.imp__figscale-val {
  flex: 0 0 36px;
  text-align: right;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  font-variant-numeric: tabular-nums;
}
/* 挂载点下拉：标签固定宽，下拉吃掉剩余宽度（「选项 A」这类文案比
   「挂到」长得多，固定宽度会把选项文字截掉） */
.imp__figmount {
  display: flex;
  align-items: center;
  gap: var(--zf-space-1);
}
.imp__figmount-label {
  flex: 0 0 auto;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}
.imp__figmount-sel { flex: 1 1 auto; min-width: 0; }
/* 撤销自动拆分：整组操作，放面板底部小字，不进动作行 */
.imp__figsplits {
  margin-top: var(--zf-space-2);
  padding: 4px 8px;
  border-left: 3px solid var(--zf-border);
  border-radius: var(--zf-radius-sm);
  background: var(--zf-bg-subtle);
}
.imp__figsplit {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-2);
}
/* ★★ 2026-11-05：侧栏改成「单张主预览 + 缩略图切换」。
   160px 是**平铺多张**时代的高度 —— 只剩一张时再压到 160px，
   等于把"看不清"原样保留，改了布局也没解决问题。 */
.imp__figcard.is-main .imp__fig { max-height: 340px; }
.imp__figstrip {
  display: flex;
  gap: var(--zf-space-1);
  overflow-x: auto;
  padding-bottom: 2px;
}
.imp__figmini {
  position: relative;
  flex: 0 0 auto;
  width: 56px;
  height: 56px;
  padding: 0;
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-sm);
  background: var(--zf-bg-surface);
  overflow: hidden;
  cursor: pointer;
}
.imp__figmini.is-active {
  border-color: var(--zf-primary, #2f6fed);
  box-shadow: 0 0 0 1px var(--zf-primary, #2f6fed);
}
.imp__figmini :deep(img) {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}
.imp__figmini-no {
  position: absolute;
  right: 2px;
  bottom: 1px;
  padding: 0 3px;
  font-size: 10px;
  line-height: 12px;
  border-radius: 2px;
  color: #fff;
  background: rgba(0, 0, 0, 0.55);
}
/* 「为什么挂在这」展开后的候选列表：一行一个字母，偏移量小字 */
.imp__figdbg {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-1);
  font-size: var(--zf-font-sm);
}
.imp__figdbg-reason {
  margin: 0 0 var(--zf-space-1);
  color: var(--zf-text-secondary);
}
.imp__figdbg-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-2);
}
.imp__figmove {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-1);
}
.imp__figmove-row {
  display: flex;
  align-items: center;
  gap: var(--zf-space-1);
}

/* ══════════════════════════════════════════════════════════════
   弹窗 / 批量
   ══════════════════════════════════════════════════════════════ */
.imp__dialog { display: flex; flex-direction: column; gap: var(--zf-space-3); }
.imp__bulk { display: flex; flex-direction: column; gap: var(--zf-space-2); }
.imp__bulk-section h4 {
  margin: 0 0 var(--zf-space-1);
  font-size: var(--zf-text-base);
  color: var(--zf-text-primary);
}
.imp__bulk-row {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  flex-wrap: wrap;
  margin-top: var(--zf-space-2);
}
.imp__bulkalert { margin-top: var(--zf-space-2); }

/* 批量 AI 的逐项结果：一个总数说明不了「第 12 题为什么没成」 */
.imp__bulkresult { margin-top: var(--zf-space-3); }
.imp__bulkresult-head {
  display: flex;
  align-items: baseline;
  gap: var(--zf-space-2);
  flex-wrap: wrap;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  margin-bottom: var(--zf-space-1);
}
.imp__bulktable {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--zf-text-xs);
}
.imp__bulktable th,
.imp__bulktable td {
  padding: 4px var(--zf-space-2);
  border-bottom: 1px solid var(--zf-border);
  text-align: left;
  vertical-align: top;
}
.imp__bulktable th {
  color: var(--zf-text-secondary);
  font-weight: var(--zf-weight-semibold);
}
.imp__bulktable tr.is-fail td { color: var(--zf-danger); }

/* ── AI 优化建议（5.3：三段 · 逐段采纳）── */
/* ★ P8/P9：`.imp__aisug` / `.imp__aisughead` 随侧栏面板一起删了 ——
   建议层现在用 `imp__section` + `imp__section-head`，不再需要自己的壳。 */
.imp__aisugsrcleft {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}
/* 依据不足（无真题样本 / 只到课程级 / 无知识库）→ 必须难看 */
.imp__aisugsrcleft.is-weak { color: var(--zf-warning); }
.imp__aisugerr {
  margin: var(--zf-space-1) 0;
  font-size: var(--zf-text-xs);
  color: var(--zf-danger);
}
.imp__aisugcols {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: var(--zf-space-2);
  margin: var(--zf-space-2) 0;
}
.imp__aisugtext {
  margin: 2px 0 0;
  max-height: 220px;
  overflow: auto;
  padding: var(--zf-space-2);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-subtle);
  font-size: var(--zf-text-xs);
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
}
.imp__aisugtext.is-before { color: var(--zf-text-secondary); }

/* ── 5.3：三段建议（题干 / 答案 / 解析）── */
/* ★ 段与段之间必须有分隔：三段长得一模一样时，老师会把「答案段的建议」
   当成「解析段的建议」去采纳，而两段的内容都很像（都在解释为什么选它）。 */
.imp__segs {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-3);
}
.imp__seg {
  padding: var(--zf-space-2) var(--zf-space-3);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
}
.imp__seghead {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
}
/* 段内异常提醒：贴着段头下方，不与「原文 / 建议」两栏抢视线 ——
   它属于「这一段的元信息」，不属于内容本体。 */
.imp__segwarn {
  margin: var(--zf-space-1) 0 var(--zf-space-2);
}
/* ★ `flex: 1` 把「采纳」按钮推到最右：三段按钮如果位置不一，扫视时会点错行 */
.imp__segspacer { flex: 1; }
.imp__precheck {
  margin: 0;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}

/* ══════════════════════════════════════════════════════════════
   响应式
   ══════════════════════════════════════════════════════════════ */
@media (max-width: 1280px) {
  .imp__workspace { grid-template-columns: 340px minmax(0, 1fr); }
  .imp__detail-grid { grid-template-columns: minmax(0, 1fr); }
}

@media (max-width: 900px) {
  .imp__workspace {
    grid-template-columns: minmax(0, 1fr);
    flex: 0 0 auto;
    min-height: 0;
  }
  .imp__listpane,
  .imp__detailpane { max-height: none; }
  .imp__list { max-height: 52vh; }
  .imp__detail-scroll { overflow: visible; }
  .imp__back { display: inline-flex; }
  .imp__workspace.is-mobile-detail .imp__listpane { display: none; }
  .imp__workspace:not(.is-mobile-detail) .imp__detailpane { display: none; }
  .imp__topbar-actions { width: 100%; }
  .imp__topbar-actions .el-button:last-child { flex: 1; }
}

@media (max-width: 720px) {
  .imp__topbar { padding: var(--zf-space-3); }
  .imp__ctxbar {
    height: auto;
    min-height: 40px;
    padding: 4px var(--zf-space-2);
    flex-wrap: wrap;
  }
  .imp__field-grid { grid-template-columns: minmax(0, 1fr); }
  .imp__filters { overflow-x: auto; max-width: 100%; }
  .imp__landing-head { flex-direction: column; }
}
</style>
