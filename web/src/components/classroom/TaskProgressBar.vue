<script setup lang="ts">
/**
 * 学业进度条（班级维度，按**任务**一行一行地排）。
 *
 * ★ 它回答的问题是「这个班学到哪、掌握到哪」，**不是**「老师教到哪」。
 *   我们没有教学进度对象（没有「本章讲到第几节」的录入），所以文案一律
 *   用「测评」措辞，不出现「进度」「讲到」这类会被误读成教学进度的词。
 *
 * ★ 点一张卡 = 座位表按该任务重上色。这是本组件存在的第二个理由：
 *   老师记得住「第三排靠窗那个」，记不住名字；把任务维度和空间位置连起来，
 *   才能一眼看到「这个任务谁没掌握」。
 *
 * ★★ `avg_mastery === null` 必须显示「未测评」，**不能画成 0%**：
 *   0% 会让老师去补练一个根本没考过的任务。
 */
import type { ClassTaskProgress } from '@/api/analytics'
import { pct, toneByValue, toneColor } from '@/utils/masteryTone'
import { computed } from 'vue'

const props = defineProps<{
  tasks: ClassTaskProgress[]
  /** `null` = 全部任务（座位按人均掌握度上色） */
  activeTaskId: number | null
  loading?: boolean
}>()

const emit = defineEmits<{
  (e: 'select', taskId: number | null): void
}>()

/** 有任何一个任务用了旧口径加权 → 界面要说出来，不能静默 */
const staleWeight = computed(() =>
  props.tasks.some((t) => t.weight_source === 'effective_samples'))

function key(t: ClassTaskProgress): string {
  return t.task_id == null ? 'none' : String(t.task_id)
}

function shortChapter(name: string): string {
  // 「项目一 机械工程材料」→「项目一」（卡片只有 180px，章名放全会被截成半句）
  return name.split(/\s+/)[0] || name
}
</script>

<template>
  <div class="tpb">
    <div class="tpb__head">
      <span class="tpb__title">学业进度</span>
      <span v-if="staleWeight" class="tpb__stale">
        部分任务按旧口径加权，重算后会自动更新
      </span>
    </div>

    <div class="tpb__rail">
      <button
        type="button"
        class="tpb__card tpb__card--all"
        :class="{ 'tpb__card--on': activeTaskId === null }"
        @click="emit('select', null)"
      >
        <span class="tpb__chapter">全部</span>
        <span class="tpb__name">按人均上色</span>
      </button>

      <button
        v-for="t in tasks"
        :key="key(t)"
        type="button"
        class="tpb__card"
        :class="{ 'tpb__card--on': activeTaskId === t.task_id }"
        :title="`${t.chapter_name} · ${t.task_name}`"
        @click="emit('select', t.task_id)"
      >
        <span class="tpb__chapter">
          {{ shortChapter(t.chapter_name) }}·任务{{ t.task_seq }}
        </span>
        <span class="tpb__name">{{ t.task_name }}</span>

        <span v-if="t.avg_mastery === null" class="tpb__none">未测评</span>
        <span v-else class="tpb__val">
          <span class="tpb__bar">
            <span
              class="tpb__fill"
              :style="{
                width: pct(t.avg_mastery),
                background: toneColor(toneByValue(t.avg_mastery)),
              }"
            />
          </span>
          <span class="tpb__num">{{ pct(t.avg_mastery) }}</span>
        </span>

        <span class="tpb__meta">
          {{ t.measured_students }}/{{ t.student_count }} 人有数据
        </span>
      </button>
    </div>
  </div>
</template>

<style scoped>
.tpb {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.tpb__head {
  display: flex;
  align-items: baseline;
  gap: var(--zf-space-3);
}

.tpb__title {
  font-size: var(--zf-text-sm);
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-text-secondary);
}

.tpb__stale {
  font-size: var(--zf-text-xs);
  color: var(--zf-warning, #b8860b);
}

.tpb__rail {
  display: flex;
  gap: var(--zf-space-2);
  overflow-x: auto;
  padding-bottom: 2px;
  /* 横向滚动条在卡片下方，避免挤压；细一些不抢视线 */
  scrollbar-width: thin;
}

.tpb__card {
  flex: 0 0 auto;
  width: 168px;
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 8px 10px;
  text-align: left;
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-md);
  cursor: pointer;
  transition: border-color 0.15s, background 0.15s;
}

.tpb__card:hover {
  border-color: var(--zf-border-strong);
}

/* 选中态用底色差 + 边框，不用阴影：与全站「层级靠底色差」一致 */
.tpb__card--on {
  background: var(--zf-bg-hover);
  border-color: var(--zf-text-primary);
}

.tpb__card--all {
  width: 96px;
  justify-content: center;
}

.tpb__chapter {
  font-size: 11px;
  color: var(--zf-text-tertiary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.tpb__name {
  font-size: var(--zf-text-sm);
  color: var(--zf-text-primary);
  line-height: 1.35;
  /* 两行截断：任务名普遍很长，截一行会全是「识别数控加工用工具、零部件的材料」 */
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  min-height: 2.7em;
}

.tpb__val {
  display: flex;
  align-items: center;
  gap: 6px;
}

.tpb__bar {
  flex: 1;
  height: 4px;
  border-radius: 2px;
  background: var(--zf-bg-page);
  overflow: hidden;
}

.tpb__fill {
  display: block;
  height: 100%;
  border-radius: 2px;
}

.tpb__num {
  font-size: var(--zf-text-xs);
  font-variant-numeric: tabular-nums;
  color: var(--zf-text-secondary);
}

.tpb__none {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}

.tpb__meta {
  font-size: 11px;
  color: var(--zf-text-tertiary);
  font-variant-numeric: tabular-nums;
}
</style>
