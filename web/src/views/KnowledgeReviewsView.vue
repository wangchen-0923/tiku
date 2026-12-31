<script setup lang="ts">
/**
 * 知识库 · 审核（方案 51 §7.4）：新卡与重构候选同一队列。
 *
 * ★ 采纳是唯一会让卡升版的入口：
 *   - NEW（草稿卡）→ 发布；
 *   - REWRITE → 采纳后写 vN+1（版本快照含出处）；
 *   - 过期候选（卡已升版）禁用采纳，只能重新生成。
 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'

import * as K from '@/api/knowledge'
import MathText from '@/components/MathText.vue'
import PageHeader from '@/components/ui/PageHeader.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import SkeletonBlock from '@/components/ui/SkeletonBlock.vue'

type Filter = 'all' | 'new' | 'rewrite' | 'stale'

const filter = ref<Filter>('all')
const items = ref<K.ReviewItem[]>([])
const counts = ref({ all: 0, new: 0, rewrite: 0, stale: 0 })
const router = useRouter()
const loading = ref(false)
const selectedKey = ref('')
const busy = ref(false)

const detail = ref<{
  item: K.ReviewItem
  before: string
  after: string
  warnings: string[]
  span?: { document_title: string; heading_path: string; quote: string }
} | null>(null)

const selected = computed(() =>
  items.value.find((x) => keyOf(x) === selectedKey.value) ?? null,
)

const actionable = computed(() => ({
  rewrites: items.value.filter((x) => x.kind === 'REWRITE' && !x.stale).map((x) => x.id),
  entries: items.value.filter((x) => x.kind === 'NEW').map((x) => x.id),
}))

function keyOf(x: K.ReviewItem) {
  return `${x.kind}-${x.id}`
}

async function load() {
  loading.value = true
  try {
    const d = await K.listReviews(filter.value)
    items.value = d.items
    counts.value = d.counts
    if (!items.value.some((x) => keyOf(x) === selectedKey.value)) {
      const first = items.value.find((x) => !x.stale) ?? items.value[0]
      selectedKey.value = first ? keyOf(first) : ''
    }
    await loadDetail()
  } finally {
    loading.value = false
  }
}

async function loadDetail() {
  const item = selected.value
  if (!item) {
    detail.value = null
    return
  }
  if (item.kind === 'STALE_CARD') {
    detail.value = null
    return
  }
  if (item.kind === 'NEW') {
    const [entry, spans] = await Promise.all([
      K.getEntry(item.entry_id),
      K.listEntrySpans(item.entry_id),
    ])
    const first = spans[0]
    detail.value = {
      item,
      before: '',
      after: entry.content,
      warnings: item.warnings ?? [],
      span: first
        ? {
            document_title: first.document_title || '原文出处',
            heading_path: first.heading_path || '',
            quote: first.quote || '',
          }
        : undefined,
    }
    return
  }
  const list = await K.listEntryRewrites(item.entry_id)
  const rw = list.find((r) => r.id === item.id)
  if (!rw) {
    detail.value = null
    return
  }
  const spans = rw.spans as Array<Record<string, unknown>>
  const first = spans[0] as { heading_path?: string; quote?: string } | undefined
  detail.value = {
    item,
    before: rw.content_before,
    after: rw.content_after,
    warnings: rw.warnings ?? [],
    span: first
      ? {
          document_title: '原文出处',
          heading_path: String(first.heading_path ?? ''),
          quote: String(first.quote ?? ''),
        }
      : undefined,
  }
}

function select(x: K.ReviewItem) {
  if (x.kind === 'STALE_CARD') {
    if (x.question_id) router.push({ path: '/questions', query: { open: x.question_id } })
    return
  }
  selectedKey.value = keyOf(x)
  loadDetail()
}

/** 句级 diff：未改（黑）/ 旧稿删除（红）/ 新增（绿） */
const diff = computed(() => {
  if (!detail.value) return { old: [], neu: [] }
  const sent = (t: string) =>
    (t || '').split(/(?<=[。！？；\n])/).map((s) => s.trim()).filter(Boolean)
  const os = sent(detail.value.before)
  const ns = sent(detail.value.after)
  const oldSet = new Set(os)
  const newSet = new Set(ns)
  return {
    old: os.map((s) => ({ text: s, changed: !newSet.has(s) })),
    neu: ns.map((s) => ({ text: s, changed: !oldSet.has(s) })),
  }
})

async function acceptCurrent() {
  const item = selected.value
  if (!item || item.kind === 'STALE_CARD' || item.stale || busy.value) return
  busy.value = true
  try {
    if (item.kind === 'NEW') {
      await K.publishEntry(item.entry_id)
      ElMessage.success('已采纳并发布')
    } else {
      const r = await K.acceptRewrite(item.entry_id, item.id)
      ElMessage.success(`已采纳，卡升为 v${r.version_no}`)
    }
    await load()
  } catch (e) {
    ElMessage.error((e as Error).message || '采纳失败')
    await load()
  } finally {
    busy.value = false
  }
}

async function rejectCurrent() {
  const item = selected.value
  if (!item || item.kind !== 'REWRITE') return
  try {
    const { value } = await ElMessageBox.prompt('驳回原因（写进候选，便于复盘）', '驳回', {
      inputPlaceholder: '如：与原文不符 / 表述不合教学口径 / 重复',
      inputValidator: (v: string) => (v && v.trim() ? true : '必须填写原因'),
    })
    await K.rejectRewrite(item.entry_id, item.id, value.trim())
    ElMessage.success('已驳回')
    await load()
  } catch (e) {
    if (e === 'cancel' || e === 'close') return
    ElMessage.error((e as Error).message || '驳回失败')
  }
}

async function acceptAll() {
  const { rewrites, entries } = actionable.value
  if (!rewrites.length && !entries.length) {
    ElMessage.info('没有可采纳的项')
    return
  }
  busy.value = true
  try {
    const r = await K.batchAcceptReviews({ rewrite_ids: rewrites, entry_ids: entries })
    const failed = r.failed.length
    if (failed) {
      ElMessage.warning(`成功 ${r.accepted.length} 条，失败 ${failed} 条（逐条见控制台）`)
      // eslint-disable-next-line no-console
      console.warn('batch accept failed', r.failed)
    } else {
      ElMessage.success(`已采纳 ${r.accepted.length} 条`)
    }
    await load()
  } finally {
    busy.value = false
  }
}

function next() {
  const list = items.value
  const i = list.findIndex((x) => keyOf(x) === selectedKey.value)
  const nxt = list[i + 1] ?? list[0]
  if (nxt) select(nxt)
}

function prev() {
  const list = items.value
  const i = list.findIndex((x) => keyOf(x) === selectedKey.value)
  const prv = list[i - 1] ?? list[list.length - 1]
  if (prv) select(prv)
}

function onKey(e: KeyboardEvent) {
  const tag = (e.target as HTMLElement | null)?.tagName
  if (tag === 'INPUT' || tag === 'TEXTAREA' || (e.target as HTMLElement | null)?.isContentEditable) return
  if (e.key === 'j' || e.key === 'J') next()
  else if (e.key === 'k' || e.key === 'K') prev()
  else if (e.key === 'a' || e.key === 'A') void acceptCurrent()
  else if (e.key === 'r' || e.key === 'R') void rejectCurrent()
}

onMounted(() => {
  void load()
  window.addEventListener('keydown', onKey)
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKey)
})
</script>

<template>
  <div class="kbr">
    <PageHeader title="审核">
      <template #actions>
        <el-button @click="$router.push({ name: 'Knowledge' })">回结构</el-button>
        <el-button type="primary" :loading="busy" @click="acceptAll">采纳可处理项</el-button>
      </template>
    </PageHeader>

    <div class="kbr__bar">
      <div class="zf-segmented">
        <button
          v-for="f in (['all', 'new', 'rewrite', 'stale'] as Filter[])"
          :key="f"
          type="button"
          class="zf-segmented__btn"
          :class="{ 'is-active': filter === f }"
          @click="filter = f; load()"
        >
          {{ f === 'all' ? '全部' : f === 'new' ? '新卡' : f === 'rewrite' ? '重构' : '依据待复核' }}
          <span class="zf-segmented__cnt">{{ counts[f] }}</span>
        </button>
      </div>
      <span class="spacer" />
      <span class="kbr__keys">
        <kbd class="zf-kbd">J</kbd><kbd class="zf-kbd">K</kbd> 切换
        <kbd class="zf-kbd">A</kbd> 采纳
        <kbd class="zf-kbd">R</kbd> 驳回
      </span>
    </div>

    <SkeletonBlock v-if="loading" variant="split" />
    <div v-else class="kbr__grid">
      <section class="panel">
        <header class="panel__head"><h2>待审核</h2><span class="spacer" /><span class="muted">{{ items.length }} 项</span></header>
        <div class="panel__body">
          <button
            v-for="x in items"
            :key="keyOf(x)"
            class="qrow"
            :class="{ active: keyOf(x) === selectedKey }"
            @click="select(x)"
          >
            <span class="tag" :class="x.kind === 'NEW' ? 'brand' : ''">
              {{ x.kind === 'NEW' ? '新卡' : x.kind === 'REWRITE' ? '重构' : '依据待复核' }}
            </span>
            <span class="qrow__title">{{ x.title }}</span>
            <span v-if="x.kind === 'STALE_CARD'" class="mono muted">
              题 #{{ x.question_id }} · 引 v{{ x.ref_version_no }} → 卡 v{{ x.current_version_no }}
            </span>
            <template v-else>
              <span class="mono muted">v{{ x.base_version_no }} → v{{ x.target_version_no }}</span>
              <span v-if="x.stale" class="stale">已过期</span>
            </template>
          </button>
          <EmptyState v-if="!items.length" text="没有待审核项" />
        </div>
      </section>

      <section class="panel">
        <template v-if="detail">
          <header class="detail__head">
            <div class="detail__title">
              <h2>{{ detail.item.title }}</h2>
              <span class="tag" :class="detail.item.kind === 'NEW' ? 'brand' : ''">
                {{ detail.item.kind === 'NEW' ? '新卡' : '重构候选' }}
              </span>
              <span class="tag" :class="detail.item.stale ? 'bad' : 'warn'">
                {{ detail.item.stale ? '已过期' : '待采纳' }}
              </span>
            </div>
            <div class="detail__meta">
              基于 v{{ detail.item.base_version_no }} · 采纳后 v{{ detail.item.target_version_no }}
            </div>
          </header>

          <div class="detail__body">
            <div class="diff">
              <div class="col">
                <div class="ch">{{ detail.item.kind === 'NEW' ? '（新建，无旧稿）' : `旧稿 v${detail.item.base_version_no}` }}</div>
                <div class="cb">
                  <template v-if="detail.before">
                    <span v-for="(s, i) in diff.old" :key="i" :class="{ del: s.changed }">
                      <MathText mode="text" :source="s.text" />
                    </span>
                  </template>
                  <span v-else class="muted">—</span>
                </div>
              </div>
              <div class="col">
                <div class="ch">候选 v{{ detail.item.target_version_no }}</div>
                <div class="cb">
                  <span v-for="(s, i) in diff.neu" :key="i" :class="{ add: s.changed }">
                    <MathText mode="text" :source="s.text" />
                  </span>
                </div>
              </div>
            </div>

            <div v-if="detail.span" class="spanbox">
              <div class="field__label">出处</div>
              <div class="muted">{{ detail.span.heading_path || '（无标题路径）' }}</div>
              <MathText tag="blockquote" :source="detail.span.quote" />
            </div>

            <div v-if="detail.warnings.length" class="warnbox">
              提醒：{{ detail.warnings.join('；') }}
            </div>
            <div v-if="detail.item.stale" class="warnbox bad">
              卡已升到新版本，此候选不能再采纳；请回结构页重新生成。
            </div>

            <div class="actions">
              <el-button
                type="primary"
                :loading="busy"
                :disabled="detail.item.stale"
                @click="acceptCurrent"
              >
                {{ detail.item.kind === 'NEW' ? '采纳并发布' : `采纳（升为 v${detail.item.target_version_no}）` }}
              </el-button>
              <el-button v-if="detail.item.kind === 'REWRITE'" @click="rejectCurrent">驳回</el-button>
              <el-button text @click="next">下一个</el-button>
              <span class="spacer" />
              <span class="muted mono">A 采纳 · R 驳回 · J 下一个</span>
            </div>
          </div>
        </template>
        <EmptyState v-else text="队列已清空，去结构页看卡或到资料页生成候选" />
      </section>
    </div>
  </div>
</template>

<style scoped>
.kbr { display: flex; flex-direction: column; gap: var(--zf-space-3); }
.kbr__bar { display: flex; align-items: center; gap: var(--zf-space-3); flex-wrap: wrap; }
.kbr__keys { display: inline-flex; align-items: center; gap: 6px; font-size: var(--zf-text-xs); color: var(--zf-text-tertiary); }
.spacer { flex: 1; }
.muted { color: var(--zf-text-tertiary); }
.mono { font-family: var(--zf-font-mono); font-size: 11.5px; }
.kbr__grid { display: grid; grid-template-columns: 360px minmax(0, 1fr); gap: var(--zf-space-3); align-items: start; }
.panel { background: var(--zf-bg-surface); border: 1px solid var(--zf-border); border-radius: var(--zf-radius-lg); overflow: hidden; }
.panel__head { height: 42px; display: flex; align-items: center; gap: 8px; padding: 0 12px; border-bottom: 1px solid var(--zf-border-subtle); }
.panel__head h2 { margin: 0; font-size: 13px; font-weight: 500; color: var(--zf-text-secondary); }
.panel__body { padding: 8px; max-height: calc(100vh - 220px); overflow: auto; }
.qrow { width: 100%; display: flex; align-items: center; gap: 8px; padding: 9px 8px; border: 1px solid transparent; border-radius: var(--zf-radius-md); background: none; text-align: left; cursor: pointer; }
.qrow:hover { background: var(--zf-bg-hover); }
.qrow.active { background: var(--zf-brand-subtle); border-color: var(--zf-brand-border); }
.qrow__title { flex: 1; min-width: 0; font-size: 13px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.qrow.active .qrow__title { color: var(--zf-brand); font-weight: 500; }
.stale { font-size: 11px; color: var(--zf-danger); }
.tag { font-size: 11px; padding: 0 5px; line-height: 16px; border-radius: 2px; border: 1px solid var(--zf-border); color: var(--zf-text-tertiary); }
.tag.brand { color: var(--zf-brand); background: var(--zf-brand-subtle); border-color: var(--zf-brand-border); }
.tag.warn { color: var(--zf-warning); background: var(--zf-warning-bg); border-color: var(--zf-warning-bg); }
.tag.bad { color: var(--zf-danger); background: var(--zf-danger-bg); border-color: var(--zf-danger-bg); }
.detail__head { padding: 14px 16px 10px; border-bottom: 1px solid var(--zf-border-subtle); }
.detail__title { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.detail__title h2 { margin: 0; font-size: 16px; font-weight: 600; }
.detail__meta { margin-top: 6px; font-size: 12px; color: var(--zf-text-tertiary); }
.detail__body { padding: 16px; max-height: calc(100vh - 280px); overflow: auto; }
.diff { display: grid; grid-template-columns: 1fr 1fr; border: 1px solid var(--zf-border); border-radius: var(--zf-radius-md); overflow: hidden; }
.diff .col + .col { border-left: 1px solid var(--zf-border); }
.ch { padding: 8px 12px; background: var(--zf-bg-subtle); border-bottom: 1px solid var(--zf-border-subtle); font-size: 12px; color: var(--zf-text-secondary); }
.cb { padding: 12px; font-size: 13.5px; line-height: 1.85; max-height: 300px; overflow: auto; white-space: pre-wrap; }
.del { background: var(--zf-danger-bg); color: var(--zf-danger); text-decoration: line-through; }
.add { background: var(--zf-success-bg); color: var(--zf-success); }
.spanbox { margin-top: 14px; }
.field__label { font-size: 12px; color: var(--zf-text-tertiary); margin-bottom: 6px; }
.spanbox blockquote { margin: 6px 0 0; padding-left: 8px; border-left: 2px solid var(--zf-brand-border); font-size: 13px; line-height: 1.7; }
.warnbox { margin-top: 12px; padding: 9px 12px; border: 1px solid var(--zf-warning); background: var(--zf-warning-bg); color: var(--zf-warning); border-radius: var(--zf-radius-md); font-size: 12.5px; }
.warnbox.bad { border-color: var(--zf-danger); background: var(--zf-danger-bg); color: var(--zf-danger); }
.actions { display: flex; align-items: center; gap: 8px; margin-top: 16px; padding-top: 14px; border-top: 1px solid var(--zf-border-subtle); }
</style>
