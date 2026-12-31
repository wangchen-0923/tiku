<script setup lang="ts">
/**
 * 结构匹配骨架屏（SkeletonBlock）。
 *
 * 首屏加载使用骨架屏替代全屏转圈，消除加载完成时的布局跳动。
 */
withDefaults(
  defineProps<{
    variant?: 'list' | 'cards' | 'metrics' | 'split'
    rows?: number
  }>(),
  {
    variant: 'list',
    rows: 4,
  },
)
</script>

<template>
  <div class="sk" :class="`sk--${variant}`" aria-busy="true" aria-label="正在加载">
    <template v-if="variant === 'metrics'">
      <div v-for="i in rows" :key="i" class="sk__metric">
        <span class="sk__bar sk__bar--sm" />
        <span class="sk__bar sk__bar--lg" />
      </div>
    </template>

    <template v-else-if="variant === 'cards'">
      <div v-for="i in rows" :key="i" class="sk__card">
        <div class="sk__line sk__line--meta" />
        <div class="sk__line sk__line--title" />
        <div class="sk__line sk__line--body" />
      </div>
    </template>

    <template v-else-if="variant === 'split'">
      <div class="sk__pane sk__pane--side">
        <div v-for="i in 6" :key="i" class="sk__line" />
      </div>
      <div class="sk__pane sk__pane--main">
        <div class="sk__line sk__line--title" />
        <div v-for="i in 5" :key="i" class="sk__line sk__line--body" />
      </div>
    </template>

    <template v-else>
      <div v-for="i in rows" :key="i" class="sk__row">
        <span class="sk__bar sk__bar--tag" />
        <span class="sk__bar sk__bar--grow" />
        <span class="sk__bar sk__bar--sm" />
      </div>
    </template>
  </div>
</template>

<style scoped>
.sk {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-3);
}

.sk--metrics {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: var(--zf-space-3);
}

.sk--split {
  display: grid;
  grid-template-columns: 280px minmax(0, 1fr);
  gap: var(--zf-space-4);
}

.sk__metric,
.sk__card,
.sk__pane {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
  padding: var(--zf-space-4);
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-lg);
}

.sk__row {
  display: flex;
  align-items: center;
  gap: var(--zf-space-3);
  padding: var(--zf-space-3) var(--zf-space-4);
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-md);
}

.sk__bar,
.sk__line {
  display: block;
  height: 12px;
  border-radius: var(--zf-radius-sm);
  background: linear-gradient(
    90deg,
    var(--zf-bg-hover) 25%,
    var(--zf-bg-subtle) 50%,
    var(--zf-bg-hover) 75%
  );
  background-size: 200% 100%;
  animation: sk-shimmer 1.4s ease-in-out infinite;
}

.sk__bar--sm { width: 56px; }
.sk__bar--tag { width: 48px; height: 20px; }
.sk__bar--lg { width: 84px; height: 26px; }
.sk__bar--grow { flex: 1; }
.sk__line--meta { width: 32%; height: 10px; }
.sk__line--title { width: 68%; height: 16px; }
.sk__line--body { width: 92%; }

@keyframes sk-shimmer {
  0% { background-position: 200% 0; }
  100% { background-position: -200% 0; }
}
</style>
