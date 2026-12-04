<script setup lang="ts">
/**
 * 一套卷子的进度时间线（P2）。
 *
 * ★ 回答的唯一问题：**「这套卷子到哪了、我现在该干什么」**。
 *   所以只有 `state === 'current'` 的那一段给「去处理」按钮，
 *   其余段只显示状态 —— 七段都放按钮等于没告诉你下一步。
 *
 * ★★ 每一段的判据都是**已发生的可观测事实**（后端给），这里不推断：
 *   「讲评」只能手工标记，系统不知道老师讲过没有。
 *
 * ★ 段没用「已完成/未完成」两态，而是三态（done / current / pending）：
 *   两态会让老师看不出「卡在哪一步」。
 */
import type { AssignmentProgress, AssignmentProgressStep } from '@/api/assignment'

defineProps<{
  progress: AssignmentProgress
  /** 正在提交（标记讲评）时禁用按钮 */
  busy?: boolean
}>()

const emit = defineEmits<{
  (e: 'action', key: AssignmentProgressStep['key']): void
}>()
</script>

<template>
  <div class="ap">
    <div
      v-for="(s, i) in progress.steps" :key="s.key"
      class="ap__step" :class="`ap__step--${s.state}`"
    >
      <div class="ap__rail">
        <span class="ap__dot">{{ i + 1 }}</span>
        <span
          v-if="i < progress.steps.length - 1"
          class="ap__line"
          :class="{ 'ap__line--done': s.done }"
        />
      </div>

      <div class="ap__body">
        <div class="ap__label">
          {{ s.label }}
          <b v-if="s.value" class="ap__value">{{ s.value }}</b>
        </div>
        <div class="ap__detail">{{ s.detail }}</div>
      </div>

      <el-button
        v-if="s.state === 'current'"
        size="small" type="primary" :loading="busy"
        @click="emit('action', s.key)"
      >
        去处理
      </el-button>
    </div>
  </div>
</template>

<style scoped>
.ap {
  display: grid;
  /* 七段等宽，窄屏自动换行（不横向滚动：进度条必须一眼看全） */
  grid-template-columns: repeat(7, minmax(0, 1fr));
  gap: var(--zf-space-2);
  padding: var(--zf-space-3);
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-md);
}

@media (max-width: 1100px) {
  .ap { grid-template-columns: repeat(4, minmax(0, 1fr)); }
}

.ap__step {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  min-width: 0;
}

.ap__rail {
  display: flex;
  align-items: center;
  flex: 0 0 auto;
}

.ap__dot {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  border: 1px solid var(--zf-border-strong);
  color: var(--zf-text-tertiary);
  background: var(--zf-bg-surface);
}

/* 连接线：只在同一行的相邻段之间出现，视觉上把七段串成一条链 */
.ap__line {
  flex: 1;
  height: 1px;
  min-width: 6px;
  margin-left: 2px;
  background: var(--zf-border-subtle);
}

.ap__line--done { background: var(--zf-mastery-4); }

.ap__body { min-width: 0; flex: 1; }

.ap__label {
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
  /* ★ 不许截断：七段等宽时「收卷 5/12 人」会被省略号吃掉后半句，
     而被吃掉的那半句正是「还差几个人」—— 进度条存在的理由。 */
  overflow-wrap: anywhere;
}

.ap__value {
  margin-left: 4px;
  font-variant-numeric: tabular-nums;
  color: var(--zf-text-primary);
}

.ap__detail {
  font-size: 11px;
  line-height: 1.4;
  color: var(--zf-text-tertiary);
  margin-top: 2px;
  /* 两行足够说清「还有 3 人的卷没判」这类话；再多会撑高整条 */
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

/* ── 三态 ── */

.ap__step--done .ap__dot {
  border-color: var(--zf-mastery-4);
  color: var(--zf-mastery-4);
}

.ap__step--current .ap__dot {
  border-color: var(--zf-text-primary);
  background: var(--zf-text-primary);
  color: #fff;
}

.ap__step--current .ap__label {
  color: var(--zf-text-primary);
  font-weight: var(--zf-weight-semibold);
}

.ap__step--pending .ap__label { color: var(--zf-text-tertiary); }
</style>
