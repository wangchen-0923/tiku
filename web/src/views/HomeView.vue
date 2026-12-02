<script setup lang="ts">
/**
 * 首页 · 待办工作台（计划 U25）。
 *
 * ★★ 这一页回答的是**「我现在该做什么」**，不是「系统里有多少东西」。
 *
 *   旧版首页是「题库规模 + 题型分布 + 服务状态」——那是**交付验收**看的，
 *   老师每天打开它得不到任何动作提示：1944 道题跟今天要做的事没关系。
 *   新版按教学主链路「内容 → 组卷 → 发布 → 批改 → 扫描」给出 6 张卡，
 *   每张卡的回答都是「还剩几件 + 点哪儿去处理」。
 *
 * ★★ 6 个数字全部来自 `GET /api/v1/workbench/` 一个接口，而且
 *   **每个数字都与对应列表的 count 走同一套取数**（后端 `source` 字段
 *   就是那条对应关系，`scripts/verify_workbench.py` 会逐个比对）。
 *   理由很实际：首页写 12、点进去 13，老师从此不信首页的任何数字。
 *
 * ★★ `count === 0` 不显示「0」而显示「已清空」：
 *   待办为 0 是**好消息**，不该看起来像一个待处理的告警。
 */
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'

import { http } from '@/api/http'
import { countQuestions } from '@/api/questionbank'
import EmptyState from '@/components/ui/EmptyState.vue'

interface WorkbenchCard {
  key: string
  title: string
  count: number
  unit: string
  tone: 'info' | 'warning' | 'danger' | 'success'
  hint: string
  action: { label: string; path: string; query: Record<string, string | number> }
  source: { api: string; query: Record<string, unknown>; kind: string }
}

const router = useRouter()

const loading = ref(true)
const errorMsg = ref('')
const cards = ref<WorkbenchCard[]>([])
const note = ref('')

/** 题库规模（次要信息，放页脚一行，不占卡片位置） */
const total = ref<number | null>(null)
const usable = ref<number | null>(null)

const usableRatio = computed(() => {
  if (!total.value || usable.value === null) return ''
  return `${Math.round((usable.value / total.value) * 100)}%`
})

/** 有代办的总件数（卡片右上角的汇总） */
const pendingTotal = computed(() =>
  cards.value.reduce((n, c) => n + c.count, 0),
)

/** 有几张卡还有东西没处理 */
const activeCards = computed(() => cards.value.filter((c) => c.count > 0).length)

/**
 * 有值的待办卡。
 *
 * ★★ 0 值的卡**不占格子**（2026-12-03）：原来 7 张卡里 5 张写着「已清空」，
 *   占 575px、首屏 64%，老师要扫 7 张才找到那 2 项真正要处理的。
 *   判据：2 项待处理，却要看 7 张卡才能定位 → 效率 2/7。
 *   现在只渲染有值的，其余收成一行文字（仍然告诉老师「都清空了」）。
 */
const activeCardList = computed(() => cards.value.filter((c) => c.count > 0))

/** 已清空的待办名（一行文字，不再是 5 张空卡） */
const clearedNames = computed(() =>
  cards.value.filter((c) => c.count === 0).map((c) => c.title),
)

const TONE_STYLE: Record<string, string> = {
  danger: 'var(--zf-danger, #d9534f)',
  warning: 'var(--zf-warning, #e6a23c)',
  info: 'var(--zf-info, #409eff)',
  success: 'var(--zf-success, #67c23a)',
}

function go(card: WorkbenchCard): void {
  // ★ 0 件也允许点进去看一眼（「确认真的清空了」是合理的动作）
  void router.push({ path: card.action.path, query: card.action.query as never })
}

async function load(): Promise<void> {
  loading.value = true
  errorMsg.value = ''
  // ★ 两件事互不依赖：待办读失败也不该让题库规模跟着空掉
  const [wb, t, u] = await Promise.allSettled([
    http.get<{ cards: WorkbenchCard[]; note: string; generated_at: string }>(
      '/api/v1/workbench/',
    ),
    countQuestions(),
    countQuestions({ onlyUsable: true }),
  ])

  if (wb.status === 'fulfilled') {
    cards.value = wb.value.cards ?? []
    note.value = wb.value.note ?? ''
  } else {
    errorMsg.value = String(wb.reason?.message ?? wb.reason)
  }
  if (t.status === 'fulfilled') total.value = t.value
  if (u.status === 'fulfilled') usable.value = u.value

  loading.value = false
}

onMounted(load)
</script>

<template>
  <div class="zf-stack">
    <div class="wb__head">
      <h1 class="zf-page-title">待办</h1>
      <div class="wb__summary">
        <span v-if="loading" class="zf-dim">统计中…</span>
        <template v-else-if="cards.length">
          <span class="wb__num">{{ activeCards }}</span>
          <span class="zf-muted">
            项待处理（共 {{ pendingTotal }} 件）
          </span>
        </template>
      </div>
    </div>

    <el-alert
      v-if="errorMsg"
      type="error"
      :closable="false"
      show-icon
      title="待办统计读取失败"
      :description="errorMsg"
    />

    <el-alert
      v-if="note"
      type="info"
      :closable="false"
      show-icon
      :title="note"
    />

    <!-- ══════════ 6 张待办卡片 ══════════ -->
    <div v-loading="loading" class="wb__grid">
      <button
        v-for="c in activeCardList"
        :key="c.key"
        class="wb__card"
        type="button"
        @click="go(c)"
      >
        <div class="wb__cardhead">
          <span class="wb__title">{{ c.title }}</span>
          <span
            class="wb__dot"
            :style="{ background: c.count ? TONE_STYLE[c.tone] : 'transparent' }"
          />
        </div>

        <div class="wb__count">
          <span class="wb__num" :style="{ color: TONE_STYLE[c.tone] }">
            {{ c.count }}
          </span>
          <span class="zf-muted wb__unit">{{ c.unit }}</span>
        </div>

        <p class="wb__hint">{{ c.hint }}</p>

        <span class="wb__action">
          {{ c.action.label }}
          <span aria-hidden="true">→</span>
        </span>
      </button>
    </div>

    <!-- ★ 已清空的项收成一行：仍然告诉老师「都处理完了」，
         但不再用 5 张等高的空卡占掉大半屏 -->
    <p v-if="!loading && clearedNames.length" class="wb__cleared">
      {{ clearedNames.join('、') }} 都已清空
    </p>

    <EmptyState v-if="!loading && !cards.length && !errorMsg" text="没有需要处理的待办。" />

    <!-- ══════════ 页脚：题库规模（次要信息） ══════════ -->
    <section class="zf-card wb__foot">
      <div class="zf-card__body wb__footbody">
        <span class="zf-muted">
          题库 <strong>{{ total ?? '—' }}</strong> 题
          · 可组卷 <strong>{{ usable ?? '—' }}</strong> 题
          <span v-if="usableRatio" class="zf-dim">（{{ usableRatio }}）</span>
        </span>
      </div>
    </section>
  </div>
</template>

<style scoped>
.wb__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--zf-space-4);
  flex-wrap: wrap;
}


.page-sub {
  margin: var(--zf-space-1) 0 0;
  font-size: var(--zf-text-sm);
}

.wb__summary {
  font-size: var(--zf-text-sm);
  padding-top: var(--zf-space-2);
}

.wb__grid {
  display: grid;
  /* ★ auto-fit 而不是固定 3 列：待办只剩 2 项时，两张卡各占一半，
     而不是「两张 + 一个空格子」 */
  grid-template-columns: repeat(auto-fit, minmax(300px, 1fr));
  gap: var(--zf-space-4);
}

/* 已清空的一行文字：比 5 张空卡轻得多，但信息不丢 */
.wb__cleared {
  margin: calc(var(--zf-space-2) * -1) 0 0;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}

/* ★ 用 <button> 而不是 <div @click>：待办卡是可点击控件，
   键盘 Tab 要能到达、回车要能触发。 */
.wb__card {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
  padding: var(--zf-space-4);
  text-align: left;
  cursor: pointer;
  background: var(--zf-bg-card, #fff);
  border: 1px solid var(--zf-border, #e4e7ed);
  border-radius: var(--zf-radius-lg, 10px);
  transition: border-color 0.15s, box-shadow 0.15s;
  font: inherit;
}

.wb__card:hover {
  border-color: var(--zf-color-primary, #409eff);
  box-shadow: 0 2px 10px rgb(0 0 0 / 6%);
}

.wb__cardhead {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.wb__title {
  font-size: var(--zf-text-base);
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-text-primary);
}

.wb__dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
}

.wb__count {
  display: flex;
  align-items: baseline;
  gap: var(--zf-space-1);
  min-height: 40px;
}

.wb__num {
  font-size: 30px;
  font-weight: var(--zf-weight-semibold);
  font-variant-numeric: tabular-nums;
  line-height: 1.1;
  color: var(--zf-text-primary);
}

.wb__unit {
  font-size: var(--zf-text-xs);
}

.wb__hint {
  margin: 0;
  font-size: var(--zf-text-xs);
  line-height: var(--zf-leading-loose);
  color: var(--zf-text-secondary);
}

.wb__action {
  margin-top: auto;
  font-size: var(--zf-text-xs);
  color: var(--zf-color-primary, #409eff);
}

.wb__footbody {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-1);
  font-size: var(--zf-text-sm);
}

.wb__footnote {
  font-size: var(--zf-text-xs);
  line-height: var(--zf-leading-loose);
}

.wb__ts {
  margin-left: var(--zf-space-2);
}

@media (max-width: 1100px) {
  .wb__grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 720px) {
  .wb__grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
