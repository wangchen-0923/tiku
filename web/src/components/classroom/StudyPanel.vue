<script setup lang="ts">
/**
 * 学情面板（班级维度）。
 *
 * ★ 这一屏只回答两个问题：**这个班哪里弱**、**谁弱**。
 *   不做趋势、不做名次、不做雷达图 —— 那些在 `/analytics` 里。
 *
 * ★★ 数据不足必须显式写出来（`null` 而不是 0）：
 *   把「没考过」显示成 0% 会让老师去补练一个根本没教过的知识点。
 */
import { computed } from 'vue'
import { TONE_LABEL, masteryTone, pct, toneColor } from '@/utils/masteryTone'
import EmptyState from '@/components/ui/EmptyState.vue'

interface StudyRow {
  roster_id: number
  name: string
  mastery: number | null
}

interface WeakNode {
  name: string
  code: string
  avg: number
  samples: number
}

const props = defineProps<{
  rows: StudyRow[]
  weakNodes: WeakNode[]
  minConfidence: number
  loading?: boolean
}>()

const sorted = computed(() =>
  [...props.rows].sort((a, b) => {
    if (a.mastery == null && b.mastery == null) return a.name.localeCompare(b.name)
    if (a.mastery == null) return 1
    if (b.mastery == null) return -1
    return a.mastery - b.mastery
  }))

const weakCount = computed(() => props.rows.filter(
  (r) => r.mastery != null && r.mastery < 0.6).length)
</script>

<template>
  <div v-loading="loading" class="st">
    <section class="zf-card">
      <div class="zf-card__head">
        <h2 class="zf-card__title">班级薄弱知识点</h2>
        <span class="zf-dim">口径：班级均值 &lt; 60% 且样本达置信度</span>
      </div>
      <div class="zf-card__body">
        <div v-if="weakNodes.length" class="st__nodes">
          <div v-for="n in weakNodes" :key="n.code" class="st__node">
            <span class="st__node-name">{{ n.name }}</span>
            <span class="st__node-bar">
              <i :style="{ width: pct(n.avg), background: toneColor(masteryTone(n.avg, 1, 0)) }" />
            </span>
            <b class="st__node-pct">{{ pct(n.avg) }}</b>
            <span class="zf-dim">{{ n.samples }} 人</span>
          </div>
        </div>
        <EmptyState v-else text="还没有可用于判断的作答数据 —— 发布一次作业并批改后，这里会出现薄弱点。" />
      </div>
    </section>

    <section class="zf-card">
      <div class="zf-card__head">
        <h2 class="zf-card__title">学生掌握度</h2>
        <span class="zf-dim">
          {{ sorted.length }} 人 · 低于 60% 的 {{ weakCount }} 人 ·
          低于置信度显示「数据不足」
        </span>
      </div>
      <div class="zf-card__body">
        <div v-if="sorted.length" class="st__rows">
          <div v-for="r in sorted" :key="r.roster_id" class="st__row">
            <span class="st__name">{{ r.name }}</span>
            <span class="st__bar">
              <i
                :style="{ width: pct(r.mastery), background: toneColor(masteryTone(r.mastery, 1, 0)) }"
              />
            </span>
            <span class="st__pct" :class="{ 'zf-dim': r.mastery == null }">
              {{ r.mastery == null ? TONE_LABEL.na : pct(r.mastery) }}
            </span>
          </div>
        </div>
        <EmptyState v-else text="这个班还没有学生" />
      </div>
    </section>
  </div>
</template>

<style scoped>
.st { display: flex; flex-direction: column; gap: var(--zf-space-4); }

.st__nodes, .st__rows {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
}

.st__node, .st__row {
  display: grid;
  grid-template-columns: minmax(160px, 1fr) 2.2fr 56px 64px;
  align-items: center;
  gap: var(--zf-space-3);
  font-size: var(--zf-text-sm);
}

.st__row { grid-template-columns: minmax(120px, 1fr) 2.2fr 56px; }

.st__node-name, .st__name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.st__node-bar, .st__bar {
  display: block;
  height: 6px;
  background: var(--zf-bg-subtle);
  border-radius: var(--zf-radius-pill);
  overflow: hidden;
}

.st__node-bar i, .st__bar i {
  display: block;
  height: 100%;
  border-radius: var(--zf-radius-pill);
}

.st__node-pct, .st__pct {
  text-align: right;
  font-variant-numeric: tabular-nums;
}
</style>
