<script setup lang="ts">
/**
 * 切题训练（`/import/training`）—— 二级路由，**不进一级导航**。
 *
 * ★★ 这一页要解决的不是"再做一个校对页"，而是**让切题变准**：
 *
 *   不同学校的卷面版式差别极大（栏数、大题标题写法、选项排列、图注习惯），
 *   一次性调好的规则与提示词换一所学校就不准。而"不准"目前**没有信号** ——
 *   老师把切错的题改对，这个动作只改题的内容，不留"哪一类错误"的痕迹，
 *   于是下次同样的卷子还错，且没人知道为什么。
 *
 *   三栏对应这条链的三段：
 *     左 样本（哪份卷子）→ 中 判定（对/修正 + 原因）→ 右 画像与草稿
 *
 * ★★ 四条不许松的口径（与后端 `apps/ingest/training.py` 一一对应）：
 *   ① 原因枚举**只从接口取**（`trainingReasons`），前端不写第二份。
 *   ② 「生成草稿 / 发布」是 L2 动作，教师能看到但按钮禁用并说明差什么。
 *   ③ 草稿**永远是 DRAFT 新版本**；本页没有任何"编辑模板"的入口。
 *   ④ 回放没有数据时显示「无法回放」，**不显示 0%** —— 没有数据与
 *      "效果为 0" 长得一样是这类页面最贵的错。
 */
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import {
  QTYPE_LABELS,
  trainingDrafts,
  trainingGenerate,
  trainingItems,
  trainingJudge,
  trainingProfile,
  trainingPublish,
  trainingReasons,
  trainingReplay,
  trainingSamples,
  trainingPending,
  trainingReview,
} from '@/api/ingest'
import type {
  TrainDraft,
  TrainItem,
  TrainPendingItem,
  TrainProfile,
  TrainReason,
  TrainSample,
} from '@/api/ingest'
import { LEVEL } from '@/constants/permissions'
import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()

/** 每页题数。★ 一屏能看全的题数是"判定速度"的关键，20 题一屏刚好。 */
const PAGE_SIZE = 20

const reasons = ref<TrainReason[]>([])
const samples = ref<TrainSample[]>([])
const profile = ref<TrainProfile | null>(null)
const drafts = ref<TrainDraft[]>([])
const platformDefault = ref<{ id: number; version: number; source: string } | null>(null)

const activeBatch = ref<number | null>(null)
const batchLabel = ref('')
const items = ref<TrainItem[]>([])
const loading = ref({ samples: false, items: false, right: false })
const filterReason = ref('')
const page = ref(0)

/** 本地判定（只放**改过**的，提交后清空）。 */
interface LocalVerdict {
  verdict: 'OK' | 'FIX'
  reason: string
  note: string
  lineRange: [number, number] | null
  qtype: string
}
const local = reactive<Record<number, LocalVerdict>>({})
const expanded = ref<number | null>(null)
const submitting = ref(false)

const isSchoolAdmin = computed(
  () => auth.level >= LEVEL.SCHOOL)

const pageItems = computed(() => {
  const start = page.value * PAGE_SIZE
  return items.value.slice(start, start + PAGE_SIZE)
})
const pageCount = computed(
  () => Math.max(1, Math.ceil(items.value.length / PAGE_SIZE)))

/** 已判定（库里已有 + 本次改过）的题数，进度用。 */
const judgedCount = computed(
  () => items.value.filter((it) => effectiveVerdict(it)).length)
const dirtyCount = computed(() => Object.keys(local).length)

function effectiveVerdict(it: TrainItem): string {
  return local[it.item_id]?.verdict || it.verdict || ''
}

function effectiveReason(it: TrainItem): string {
  return local[it.item_id]?.reason || it.reason || ''
}

function reasonLabel(value: string): string {
  return reasons.value.find((r) => r.value === value)?.label || value
}

// ══════════════════════════════════════════════════════════
//  加载
// ══════════════════════════════════════════════════════════

async function loadSamples() {
  loading.value.samples = true
  try {
    const res = await trainingSamples(filterReason.value)
    samples.value = res.items
    if (samples.value.length && activeBatch.value === null) {
      await selectBatch(samples.value[0].batch_id)
    }
  } finally {
    loading.value.samples = false
  }
}

async function selectBatch(id: number) {
  activeBatch.value = id
  page.value = 0
  expanded.value = null
  Object.keys(local).forEach((k) => delete local[Number(k)])
  loading.value.items = true
  try {
    const res = await trainingItems(id)
    items.value = res.items
    batchLabel.value = res.label
  } finally {
    loading.value.items = false
  }
}

async function loadRight() {
  loading.value.right = true
  try {
    const [p, d] = await Promise.all([trainingProfile(), trainingDrafts()])
    profile.value = p
    drafts.value = d.items
    platformDefault.value = d.platform_default
  } finally {
    loading.value.right = false
  }
}

async function bootstrap() {
  const res = await trainingReasons()
  reasons.value = res.items
  await Promise.all([loadSamples(), loadRight(), loadPending()])
}

// ══════════════════════════════════════════════════════════
//  判定
// ══════════════════════════════════════════════════════════

function markOk(it: TrainItem) {
  local[it.item_id] = {
    verdict: 'OK',
    reason: '',
    note: '',
    lineRange: null,
    qtype: '',
  }
  if (expanded.value === it.item_id) expanded.value = null
}

function openFix(it: TrainItem) {
  if (expanded.value === it.item_id) {
    expanded.value = null
    return
  }
  expanded.value = it.item_id
  const prev = local[it.item_id]
  local[it.item_id] = {
    verdict: 'FIX',
    reason: prev?.reason || it.reason || '',
    note: prev?.note || it.reason_note || '',
    lineRange: prev?.lineRange
      || (it.line_range ? [it.line_range[0], it.line_range[1]] : null),
    qtype: prev?.qtype || it.qtype || '',
  }
}

function cancelFix(it: TrainItem) {
  // ★ 收起 = 放弃这次编辑。库里的旧判定由 `it.verdict` 继续显示，
  //   不需要"恢复"任何东西 —— 本地表里删掉即回到库里的状态。
  delete local[it.item_id]
  expanded.value = null
}

async function submit() {
  const rows = Object.entries(local).map(([id, v]) => ({
    item_id: Number(id),
    verdict: v.verdict,
    ...(v.verdict === 'FIX'
      ? {
          reason: v.reason,
          note: v.note,
          ...(v.lineRange ? { line_range: v.lineRange } : {}),
          ...(v.qtype ? { qtype: v.qtype } : {}),
        }
      : {}),
  }))
  if (!rows.length) return
  // ★ 修正必须带原因：后端会以 `reason_required` 跳过它，
  //   在前端先拦一次，老师不必等一次往返才知道。
  const missing = rows.filter(
    (r) => r.verdict === 'FIX' && !(r as { reason?: string }).reason)
  if (missing.length) {
    ElMessage.warning(`还有 ${missing.length} 题选了「修正」但没选原因`)
    return
  }
  submitting.value = true
  try {
    const res = await trainingJudge(activeBatch.value as number, rows)
    ElMessage.success(`已记录 ${res.written} 题`)
    if (res.skipped.length) {
      // ★ 不静默：跳过意味着"提交成功但进度没动"，不说清会以为界面坏了。
      ElMessage.warning(`${res.skipped.length} 题未采纳：${res.skipped[0].why}`)
    }
    Object.keys(local).forEach((k) => delete local[Number(k)])
    await Promise.all([selectBatch(activeBatch.value as number), loadRight(),
      loadSamples()])
  } finally {
    submitting.value = false
  }
}

// ══════════════════════════════════════════════════════════
//  画像筛选 / 草稿
// ══════════════════════════════════════════════════════════

async function filterByReason(reason: string) {
  filterReason.value = filterReason.value === reason ? '' : reason
  await loadSamples()
}

async function generate() {
  try {
    const res = await trainingGenerate()
    ElMessage.success(`已生成 v${res.version} 草稿`)
    await loadRight()
  } catch (e) {
    // 后端 400 里带 `fixes/need`，原样显示差多少 —— 不自己编文案。
    const detail = (e as { detail?: { fixes?: number; need?: number } }).detail
    ElMessage.warning(
      detail && detail.need
        ? `修正样本 ${detail.fixes} 条，还差 ${detail.need - (detail.fixes || 0)} 条`
        : '修正样本还不够，暂时生成不了草稿')
  }
}

async function replay(d: TrainDraft) {
  const res = await trainingReplay(d.id)
  if (res.status !== 'ok') {
    // ★ 明确区分「无法回放」与「没有提升」，两者的下一步动作完全不同。
    ElMessage.warning(
      res.why === 'no_real_model'
        ? '未配置真实模型，无法回放（草稿不能发布）'
        : `回放不可用：${res.why || '未知原因'}`)
  }
  await loadRight()
}

async function publish(d: TrainDraft) {
  await ElMessageBox.confirm(
    `发布 v${d.version} 后，本机构下一次导入切题就用它。旧版本会归档。`,
    '发布提示词', { type: 'warning', confirmButtonText: '发布' })
  try {
    await trainingPublish(d.id)
    ElMessage.success(`v${d.version} 已发布`)
    await loadRight()
  } catch (e) {
    const detail = (e as {
      detail?: { why?: string; columns?: Array<{ metric: string; baseline: number | null; candidate: number | null }> }
    }).detail
    if (detail?.why === 'no_improvement' && detail.columns) {
      const txt = detail.columns
        .map((c) => `${c.metric} ${fmt(c.baseline)}→${fmt(c.candidate)}`)
        .join('；')
      ElMessage.warning(`指标没提升，未发布：${txt}`)
    } else {
      ElMessage.warning('回放未通过，未发布')
    }
  }
}

function fmt(v: number | null | undefined): string {
  if (v === null || v === undefined) return '—'
  return `${(v * 100).toFixed(1)}%`
}

function statusTone(status: string): string {
  if (status === 'ACTIVE') return 'is-active'
  if (status === 'DRAFT') return 'is-draft'
  return 'is-archived'
}

// ══════════════════════════════════════════════════════════════
//  G 组：待复核（系统自动记录的那部分）
// ══════════════════════════════════════════════════════════════
//
// ★★ 这一页原来只有「老师逐条判定」一条路。真实情况是没有人会专门来
//   做标注 —— 老师的时间花在把卷子录完上。所以 G 组改成：
//   老师在校对页改配图时系统**自动记**，本页变成**复核器**，
//   只需要回答「这算不算判错」，一条一秒。
//
// ★ 未经复核的自动记录**不进错误画像**（后端 `_fix_samples` 里守着），
//   所以这里的每个按钮都在决定「这条证据算不算数」。
const pending = ref<TrainPendingItem[]>([])
const pendingBusy = ref(false)

async function loadPending(): Promise<void> {
  try {
    const r = await trainingPending(50)
    pending.value = r.items
  } catch {
    // ★ 不与「没有待复核」混：取不到就保持原样并留一句，
    //   静默置空会让老师以为自己已经复核完了。
    ElMessage.warning('读不到待复核列表')
  }
}

async function reviewOne(
  row: TrainPendingItem, verdict: 'CONFIRMED' | 'REJECTED',
): Promise<void> {
  pendingBusy.value = true
  try {
    await trainingReview([row.id], verdict)
    await loadPending()
    await loadRight()
  } catch (e) {
    ElMessage.error(`复核失败：${(e as Error).message}`)
  } finally {
    pendingBusy.value = false
  }
}

/** 挂载点的中文说法（与导入页 `figureAttachLabel` 同一口径，不另写一份） */
const ATTACH_LABEL: Record<string, string> = {
  STEM: '题干图', MATERIAL: '材料图',
  OPTION_A: '选项 A 图', OPTION_B: '选项 B 图',
  OPTION_C: '选项 C 图', OPTION_D: '选项 D 图',
  OPTIONS: '选项图组',
}

function attachLabel(v: string | number | null): string {
  if (v === null || v === undefined || v === '') return '（未挂）'
  return ATTACH_LABEL[String(v)] || String(v)
}

onMounted(bootstrap)
</script>

<template>
  <div class="zf-trn">
    <header class="zf-trn__bar">
      <div class="zf-trn__bar-left">
        <h1 class="zf-trn__title">切题训练</h1>
        <span v-if="batchLabel" class="zf-trn__sub">{{ batchLabel }}</span>
      </div>
      <div class="zf-trn__bar-right">
        <span v-if="dirtyCount" class="zf-trn__dirty">{{ dirtyCount }} 题待提交</span>
        <el-button size="small" :disabled="!dirtyCount" :loading="submitting"
          @click="submit">提交判定</el-button>
      </div>
    </header>

      <!-- ★ G 组：待复核。放在最上面 —— 它是本页唯一「不点就一直挂着」的东西，
           而下面三栏是「想深入看的时候看」。有条目才渲染（规则 1）。 -->
      <section v-if="pending.length" class="zf-trn__pending">
        <div class="zf-trn__pane-head">
          <span>待复核（系统自动记录）</span>
          <span class="zf-trn__count">{{ pending.length }} 条</span>
        </div>
        <p class="zf-trn__pending-tip">
          你在校对页改过的配图归属在这里。确认「算判错」的才会进错误画像。
        </p>
        <ul class="zf-trn__pending-list">
          <li v-for="row in pending" :key="row.id">
            <span class="zf-trn__pending-seq">
              第 {{ row.seq ?? '—' }} 题<template v-if="row.batch_id">
                · 批次 #{{ row.batch_id }}</template>
            </span>
            <span class="zf-trn__pending-diff">
              {{ attachLabel(row.from) }} → {{ attachLabel(row.to) }}
            </span>
            <span class="zf-trn__pending-note">{{ row.note }}</span>
            <span class="zf-trn__pending-act">
              <el-button size="small" text type="success"
                :loading="pendingBusy" @click="reviewOne(row, 'CONFIRMED')">
                算判错
              </el-button>
              <el-button size="small" text :loading="pendingBusy"
                @click="reviewOne(row, 'REJECTED')">
                不算
              </el-button>
            </span>
          </li>
        </ul>
      </section>

      <div class="zf-trn__body">
      <!-- ── 左：样本 ─────────────────────────────────────── -->
      <aside class="zf-trn__pane zf-trn__pane--left">
        <div class="zf-trn__pane-head">
          <span>样本</span>
          <el-tag v-if="filterReason" size="small" closable
            @close="filterByReason(filterReason)">
            {{ reasonLabel(filterReason) }}
          </el-tag>
        </div>
        <div v-loading="loading.samples" class="zf-trn__samples">
          <button v-for="s in samples" :key="s.batch_id" type="button"
            class="zf-trn__sample"
            :class="{ 'is-active': s.batch_id === activeBatch }"
            @click="selectBatch(s.batch_id)">
            <span class="zf-trn__sample-name">{{ s.label }}</span>
            <span class="zf-trn__sample-meta">
              {{ s.item_count }} 题 · {{ s.judged }}/{{ s.item_count }}
              · 命中 {{ s.hit_rate === null ? '—' : fmt(s.hit_rate) }}
            </span>
          </button>
          <p v-if="!loading.samples && !samples.length" class="zf-trn__empty">
            没有可训练的批次
          </p>
        </div>
      </aside>

      <!-- ── 中：切题结果 + 判定 ──────────────────────────── -->
      <section class="zf-trn__pane zf-trn__pane--mid">
        <div class="zf-trn__pane-head">
          <span>切题结果</span>
          <span class="zf-trn__count">
            已判 {{ judgedCount }}/{{ items.length }}
          </span>
        </div>

        <div v-loading="loading.items" class="zf-trn__items">
          <div v-for="it in pageItems" :key="it.item_id"
            class="zf-trn__item"
            :class="{
              'is-ok': effectiveVerdict(it) === 'OK',
              'is-fix': effectiveVerdict(it) === 'FIX',
              'is-open': expanded === it.item_id,
            }">
            <div class="zf-trn__item-row">
              <span class="zf-trn__seq">{{ it.printed_seq ?? it.seq }}</span>
              <span class="zf-trn__range">
                L{{ it.line_range ? it.line_range[0] : '—' }}–{{
                  it.line_range ? it.line_range[1] : '—' }}
              </span>
              <span class="zf-trn__qtype">
                {{ QTYPE_LABELS[it.qtype] || it.qtype || '未定' }}
              </span>
              <span v-if="it.kind === 'group'" class="zf-trn__badge">材料</span>
              <!-- ★ 整题（2026-11-07）：一行 = 一道大题 + N 个小问。
                   不带这个徽章时，这一行看起来像「一道没有答案的分析题」。 -->
              <span v-else-if="it.kind === 'multi'" class="zf-trn__badge">
                整题{{ it.sub_count ? ` · ${it.sub_count} 问` : '' }}
              </span>
              <span class="zf-trn__stem">{{ it.stem }}</span>
              <span class="zf-trn__actions">
                <el-button size="small"
                  :type="effectiveVerdict(it) === 'OK' ? 'success' : 'default'"
                  @click="markOk(it)">对</el-button>
                <el-button size="small"
                  :type="effectiveVerdict(it) === 'FIX' ? 'warning' : 'default'"
                  @click="openFix(it)">修正</el-button>
              </span>
            </div>

            <!-- 已有/本地原因：一行 chip，不占高度 -->
            <div v-if="effectiveVerdict(it) === 'FIX' && expanded !== it.item_id"
              class="zf-trn__reason-line">
              <el-tag size="small" type="warning">
                {{ effectiveReason(it) ? reasonLabel(effectiveReason(it))
                  : '未选原因' }}
              </el-tag>
              <span v-if="local[it.item_id]?.note" class="zf-trn__note">
                {{ local[it.item_id].note }}
              </span>
            </div>

            <!-- 修正展开 -->
            <div v-if="expanded === it.item_id" class="zf-trn__fix">
              <el-select v-model="local[it.item_id].reason" size="small"
                placeholder="原因" style="width: 200px">
                <el-option v-for="r in reasons" :key="r.value"
                  :label="r.label" :value="r.value">
                  <span>{{ r.label }}</span>
                </el-option>
              </el-select>
              <el-select v-model="local[it.item_id].qtype" size="small"
                placeholder="题型" clearable style="width: 120px">
                <el-option v-for="(lbl, val) in QTYPE_LABELS" :key="val"
                  :label="lbl" :value="val" />
              </el-select>
              <template v-if="local[it.item_id].lineRange">
                <el-input-number v-model="local[it.item_id].lineRange![0]"
                  size="small" :min="0" :controls="false" style="width: 84px" />
                <span class="zf-trn__dash">–</span>
                <el-input-number v-model="local[it.item_id].lineRange![1]"
                  size="small" :min="0" :controls="false" style="width: 84px" />
              </template>
              <el-input v-model="local[it.item_id].note" size="small"
                maxlength="200" placeholder="补充（可选）"
                style="flex: 1; min-width: 160px" />
              <el-button size="small" text @click="cancelFix(it)">收起</el-button>
            </div>
          </div>

          <p v-if="!loading.items && !items.length" class="zf-trn__empty">
            这个批次没有题目
          </p>
        </div>

        <div v-if="pageCount > 1" class="zf-trn__pager">
          <el-button size="small" :disabled="page <= 0"
            @click="page -= 1">上一页</el-button>
          <span>{{ page + 1 }} / {{ pageCount }}</span>
          <el-button size="small" :disabled="page >= pageCount - 1"
            @click="page += 1">下一页</el-button>
        </div>
      </section>

      <!-- ── 右：画像 + 草稿 ─────────────────────────────── -->
      <aside class="zf-trn__pane zf-trn__pane--right">
        <div class="zf-trn__pane-head"><span>本机构</span></div>
        <div v-loading="loading.right" class="zf-trn__right">
          <template v-if="profile">
            <div class="zf-trn__rate">
              <span class="zf-trn__rate-num">
                {{ profile.hit_rate === null ? '—' : fmt(profile.hit_rate) }}
              </span>
              <span class="zf-trn__rate-lbl">
                已判 {{ profile.judged }}/{{ profile.item_total }}
                · 修正 {{ profile.fixed }}
              </span>
            </div>

            <ul v-if="profile.top_reasons.length" class="zf-trn__reasons">
              <li v-for="r in profile.top_reasons" :key="r.reason">
                <button type="button"
                  :class="{ 'is-on': filterReason === r.reason }"
                  @click="filterByReason(r.reason)">
                  <span>{{ r.label }}</span>
                  <span class="zf-trn__reason-n">{{ r.count }}</span>
                </button>
              </li>
            </ul>

            <el-tooltip
              :disabled="profile.can_generate && isSchoolAdmin"
              placement="top"
              :content="!isSchoolAdmin ? '需要学校平台账户'
                : `修正满 ${profile.min_fixes_for_draft} 条才能生成`">
              <span class="zf-trn__genwrap">
                <el-button size="small" type="primary" plain
                  :disabled="!profile.can_generate || !isSchoolAdmin"
                  @click="generate">生成提示词草稿</el-button>
              </span>
            </el-tooltip>

            <div class="zf-trn__drafts">
              <div v-for="d in drafts" :key="d.id" class="zf-trn__draft"
                :class="statusTone(d.status)">
                <div class="zf-trn__draft-head">
                  <span class="zf-trn__draft-v">v{{ d.version }}</span>
                  <span class="zf-trn__draft-st">{{ d.status }}</span>
                  <span class="zf-trn__draft-n">{{ d.few_shot }} 示例</span>
                </div>

                <!-- ★ 三列并排；没有数据时显示「无法回放」，不显示 0% -->
                <template v-if="d.replay.status === 'ok'">
                  <table class="zf-trn__cols">
                    <thead>
                      <tr><th>指标</th><th>基线</th><th>草稿</th></tr>
                    </thead>
                    <tbody>
                      <tr v-for="c in d.replay.columns" :key="c.metric">
                        <td>{{ c.metric }}</td>
                        <td>{{ fmt(c.baseline) }}</td>
                        <td :class="{ 'is-up': c.improved }">
                          {{ fmt(c.candidate) }}
                        </td>
                      </tr>
                    </tbody>
                  </table>
                </template>
                <p v-else class="zf-trn__noreplay">
                  {{ d.replay.status === 'missing' ? '未回放'
                    : `无法回放：${d.replay.why || '未知原因'}` }}
                </p>

                <div class="zf-trn__draft-actions">
                  <el-button size="small" text
                    :disabled="d.status !== 'DRAFT'" @click="replay(d)">
                    回放
                  </el-button>
                  <el-button size="small" type="primary"
                    :disabled="d.status !== 'DRAFT' || !isSchoolAdmin"
                    @click="publish(d)">发布</el-button>
                </div>
              </div>

              <p v-if="!drafts.length" class="zf-trn__empty">
                还没有草稿
              </p>
            </div>

            <p v-if="platformDefault" class="zf-trn__platform">
              平台默认 v{{ platformDefault.version }}（不随之改写）
            </p>
          </template>
        </div>
      </aside>
    </div>
  </div>
</template>

<style scoped>
.zf-trn {
  display: flex;
  flex-direction: column;
  /* ★ 顶栏 56px 是全局常量。钉死高度，三栏才能各自滚动 ——
     不钉的话中栏一长，整页跟着滚，左栏样本会滚出视野。 */
  height: calc(100vh - 56px);
  background: var(--zf-bg-page);
}

.zf-trn__bar {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-4);
  padding: var(--zf-space-3) var(--zf-space-5);
  background: var(--zf-bg-surface);
  border-bottom: 1px solid var(--zf-border);
}

.zf-trn__bar-left,
.zf-trn__bar-right {
  display: flex;
  align-items: center;
  gap: var(--zf-space-3);
}

.zf-trn__title {
  margin: 0;
  font-size: var(--zf-text-lg);
  font-weight: 600;
}

.zf-trn__sub {
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
}

.zf-trn__dirty {
  font-size: var(--zf-text-sm);
  color: var(--zf-warning, #b7791f);
}

/* ★ G 组：待复核区（系统自动记录 → 老师一秒一条复核） */
.zf-trn__pending {
  flex: none;
  background: var(--zf-bg-surface);
  border-bottom: 1px solid var(--zf-border);
}
.zf-trn__pending-tip {
  margin: 0;
  padding: var(--zf-space-2) var(--zf-space-3) 0;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}
.zf-trn__pending-list {
  list-style: none;
  margin: 0;
  padding: var(--zf-space-2) var(--zf-space-3);
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-1);
  max-height: 220px;
  overflow-y: auto;
}
.zf-trn__pending-list li {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  padding: var(--zf-space-1) var(--zf-space-2);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  font-size: var(--zf-text-xs);
}
.zf-trn__pending-seq { white-space: nowrap; color: var(--zf-text-secondary); }
.zf-trn__pending-diff {
  font-weight: 600;
  color: var(--zf-text-primary);
  white-space: nowrap;
}
.zf-trn__pending-note {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--zf-text-tertiary);
}
.zf-trn__pending-act { display: flex; gap: var(--zf-space-1); }

.zf-trn__body {
  flex: 1;
  min-height: 0;
  display: grid;
  grid-template-columns: 240px minmax(0, 1fr) 300px;
  gap: 1px;
  background: var(--zf-border);
}

.zf-trn__pane {
  display: flex;
  flex-direction: column;
  min-height: 0;
  background: var(--zf-bg-surface);
}

.zf-trn__pane-head {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-2);
  padding: var(--zf-space-2) var(--zf-space-3);
  border-bottom: 1px solid var(--zf-border);
  font-size: var(--zf-text-sm);
  font-weight: 600;
}

.zf-trn__count {
  font-weight: 400;
  color: var(--zf-text-secondary);
}

.zf-trn__samples,
.zf-trn__items,
.zf-trn__right {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: var(--zf-space-2);
}

.zf-trn__sample {
  display: flex;
  flex-direction: column;
  gap: 2px;
  width: 100%;
  padding: var(--zf-space-2);
  margin-bottom: 4px;
  text-align: left;
  background: transparent;
  border: 1px solid transparent;
  border-radius: 6px;
  cursor: pointer;
}

.zf-trn__sample:hover { background: var(--zf-bg-hover, #f5f7fa); }

.zf-trn__sample.is-active {
  background: var(--zf-bg-selected, #ecf5ff);
  border-color: var(--zf-primary, #409eff);
}

.zf-trn__sample-name {
  font-size: var(--zf-text-sm);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.zf-trn__sample-meta {
  font-size: var(--zf-text-xs, 12px);
  color: var(--zf-text-secondary);
}

/* ── 中栏题块 ── */
.zf-trn__item {
  border-left: 3px solid transparent;
  border-bottom: 1px solid var(--zf-border);
  padding: var(--zf-space-2) var(--zf-space-2) var(--zf-space-2) var(--zf-space-3);
}

.zf-trn__item.is-ok { border-left-color: var(--zf-success, #67c23a); }
.zf-trn__item.is-fix { border-left-color: var(--zf-warning, #e6a23c); }
.zf-trn__item.is-open { background: var(--zf-bg-hover, #f5f7fa); }

.zf-trn__item-row {
  display: flex;
  align-items: baseline;
  gap: var(--zf-space-2);
}

.zf-trn__seq {
  font-weight: 600;
  min-width: 22px;
}

.zf-trn__range,
.zf-trn__qtype {
  font-size: var(--zf-text-xs, 12px);
  color: var(--zf-text-secondary);
  font-variant-numeric: tabular-nums;
}

.zf-trn__badge {
  font-size: var(--zf-text-xs, 12px);
  padding: 0 4px;
  border-radius: 3px;
  background: var(--zf-bg-tag, #f0f2f5);
  color: var(--zf-text-secondary);
}

.zf-trn__stem {
  flex: 1;
  min-width: 0;
  font-size: var(--zf-text-sm);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.zf-trn__actions {
  flex: none;
  display: flex;
  gap: 4px;
}

.zf-trn__reason-line {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 4px;
  padding-left: 30px;
}

.zf-trn__note {
  font-size: var(--zf-text-xs, 12px);
  color: var(--zf-text-secondary);
}

.zf-trn__fix {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  flex-wrap: wrap;
  margin-top: var(--zf-space-2);
  padding-left: 30px;
}

.zf-trn__dash { color: var(--zf-text-secondary); }

.zf-trn__pager {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: var(--zf-space-3);
  padding: var(--zf-space-2);
  border-top: 1px solid var(--zf-border);
  font-size: var(--zf-text-sm);
}

/* ── 右栏 ── */
.zf-trn__rate {
  display: flex;
  align-items: baseline;
  gap: var(--zf-space-2);
  padding: var(--zf-space-2) 0;
}

.zf-trn__rate-num {
  font-size: 26px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.zf-trn__rate-lbl {
  font-size: var(--zf-text-xs, 12px);
  color: var(--zf-text-secondary);
}

.zf-trn__reasons {
  list-style: none;
  margin: 0 0 var(--zf-space-2);
  padding: 0;
}

.zf-trn__reasons button {
  display: flex;
  justify-content: space-between;
  width: 100%;
  padding: 4px var(--zf-space-2);
  font-size: var(--zf-text-sm);
  background: transparent;
  border: 1px solid transparent;
  border-radius: 4px;
  cursor: pointer;
}

.zf-trn__reasons button:hover { background: var(--zf-bg-hover, #f5f7fa); }

.zf-trn__reasons button.is-on {
  border-color: var(--zf-primary, #409eff);
  background: var(--zf-bg-selected, #ecf5ff);
}

.zf-trn__reason-n {
  font-variant-numeric: tabular-nums;
  color: var(--zf-text-secondary);
}

.zf-trn__genwrap { display: block; }

.zf-trn__drafts { margin-top: var(--zf-space-3); }

.zf-trn__draft {
  border: 1px solid var(--zf-border);
  border-radius: 6px;
  padding: var(--zf-space-2);
  margin-bottom: var(--zf-space-2);
}

.zf-trn__draft.is-active { border-color: var(--zf-success, #67c23a); }
.zf-trn__draft.is-draft { border-color: var(--zf-warning, #e6a23c); }

.zf-trn__draft-head {
  display: flex;
  align-items: baseline;
  gap: 6px;
  font-size: var(--zf-text-sm);
}

.zf-trn__draft-v { font-weight: 600; }

.zf-trn__draft-st,
.zf-trn__draft-n {
  font-size: var(--zf-text-xs, 12px);
  color: var(--zf-text-secondary);
}

.zf-trn__cols {
  width: 100%;
  margin-top: 6px;
  font-size: var(--zf-text-xs, 12px);
  border-collapse: collapse;
  font-variant-numeric: tabular-nums;
}

.zf-trn__cols th,
.zf-trn__cols td {
  padding: 2px 4px;
  text-align: right;
  border-bottom: 1px dashed var(--zf-border);
}

.zf-trn__cols th:first-child,
.zf-trn__cols td:first-child { text-align: left; }

.zf-trn__cols td.is-up { color: var(--zf-success, #67c23a); font-weight: 600; }

.zf-trn__noreplay {
  margin: 6px 0 0;
  font-size: var(--zf-text-xs, 12px);
  color: var(--zf-text-secondary);
}

.zf-trn__draft-actions {
  display: flex;
  justify-content: flex-end;
  gap: 4px;
  margin-top: 6px;
}

.zf-trn__platform {
  margin: var(--zf-space-2) 0 0;
  font-size: var(--zf-text-xs, 12px);
  color: var(--zf-text-secondary);
}

.zf-trn__empty {
  padding: var(--zf-space-4);
  text-align: center;
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
}
</style>
