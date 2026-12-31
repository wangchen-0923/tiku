<script setup lang="ts">
/**
 * 紧凑单行折叠筛选条（FilterBar）。
 *
 * 把「9 个平铺筛选控件占满半屏」收成单行 44px 节奏：
 * - 默认槽放最高频的 1–4 个控件（搜索 + 主筛选）；
 * - `#more` 槽收纳低频筛选，经「筛选 (N)」按钮按需展开；
 * - `#chips` 槽展示已激活筛选条件胶囊，方便一键清除。
 */
import { ref } from 'vue'

withDefaults(
  defineProps<{
    moreCount?: number
    hasActive?: boolean
    flat?: boolean
  }>(),
  {
    moreCount: 0,
    hasActive: false,
    flat: false,
  },
)

const emit = defineEmits<{
  (e: 'reset'): void
}>()

const expanded = ref(false)
</script>

<template>
  <section class="fbar" :class="{ 'is-flat': flat }">
    <div class="fbar__row">
      <div class="fbar__main">
        <slot />
      </div>
      <div class="fbar__acts">
        <button
          v-if="$slots.more"
          type="button"
          class="fbar__more"
          :class="{ 'is-open': expanded || moreCount > 0 }"
          @click="expanded = !expanded"
        >
          <span>筛选</span>
          <span v-if="moreCount > 0" class="fbar__badge zf-num">{{ moreCount }}</span>
        </button>
        <button
          v-if="hasActive"
          type="button"
          class="fbar__reset"
          @click="emit('reset')"
        >
          重置
        </button>
        <slot name="right" />
      </div>
    </div>

    <div v-if="expanded && $slots.more" class="fbar__drawer">
      <slot name="more" />
    </div>

    <div v-if="$slots.chips" class="fbar__chips">
      <slot name="chips" />
    </div>
  </section>
</template>

<style scoped>
.fbar {
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-lg);
  padding: var(--zf-space-2) var(--zf-space-3);
}

.fbar.is-flat {
  border: 0;
  border-radius: 0;
  border-bottom: 1px solid var(--zf-border-subtle);
  padding: var(--zf-space-3) var(--zf-space-5);
  background: color-mix(in srgb, var(--zf-bg-surface) 94%, var(--zf-bg-subtle));
}

.fbar__row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-2);
  flex-wrap: wrap;
}

.fbar__main {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  flex: 1;
  min-width: 0;
  flex-wrap: wrap;
}

.fbar__acts {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  flex: none;
}

.fbar__more {
  display: inline-flex;
  align-items: center;
  gap: var(--zf-space-2);
  height: 32px;
  padding: 0 var(--zf-space-3);
  border: 1px solid var(--zf-border-strong);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-surface);
  color: var(--zf-text-secondary);
  font: inherit;
  font-size: var(--zf-text-xs);
  font-weight: var(--zf-weight-medium);
  cursor: pointer;
}

.fbar__more:hover {
  border-color: var(--zf-text-tertiary);
  color: var(--zf-text-primary);
}

.fbar__more.is-open {
  border-color: var(--zf-accent-ink);
  background: var(--zf-accent-ink);
  color: var(--zf-text-inverse);
}

.fbar__badge {
  min-width: 16px;
  height: 16px;
  padding: 0 4px;
  line-height: 16px;
  text-align: center;
  border-radius: var(--zf-radius-pill);
  background: color-mix(in srgb, var(--zf-text-inverse) 22%, transparent);
  font-size: var(--zf-text-xs);
}

.fbar__reset {
  height: 32px;
  padding: 0 var(--zf-space-2);
  border: 0;
  background: transparent;
  color: var(--zf-text-secondary);
  font: inherit;
  font-size: var(--zf-text-xs);
  cursor: pointer;
}

.fbar__reset:hover {
  color: var(--zf-brand);
}

.fbar__drawer {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  flex-wrap: wrap;
  margin-top: var(--zf-space-2);
  padding-top: var(--zf-space-2);
  border-top: 1px solid var(--zf-border-subtle);
}

.fbar__chips {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  flex-wrap: wrap;
  margin-top: var(--zf-space-2);
  padding-top: var(--zf-space-2);
  border-top: 1px dashed var(--zf-border-subtle);
}
</style>
