<script setup lang="ts">
/**
 * 就地原因。
 *
 * ★ 只用于「这个动作为什么不可用 / 为什么被阻断」，并且必须紧贴触发它的控件。
 *   页面顶部的提前说明、字段旁的规则科普不放进这里。
 */
withDefaults(
  defineProps<{
    tone?: 'info' | 'warning' | 'danger'
  }>(),
  { tone: 'info' },
)
</script>

<template>
  <div v-if="$slots.default" class="zfr" :class="`zfr--${tone}`" role="status">
    <span class="zfr__dot" aria-hidden="true" />
    <div class="zfr__text"><slot /></div>
    <div v-if="$slots.action" class="zfr__action"><slot name="action" /></div>
  </div>
</template>

<style scoped>
.zfr {
  display: flex;
  align-items: flex-start;
  gap: var(--zf-space-2);
  padding: var(--zf-space-2) var(--zf-space-3);
  border-radius: var(--zf-radius-sm);
  background: var(--zf-info-bg);
  color: var(--zf-text-secondary);
  font-size: var(--zf-text-xs);
  line-height: var(--zf-leading-loose);
}

.zfr--warning {
  background: var(--zf-warning-bg);
}

.zfr--danger {
  background: var(--zf-danger-bg);
}

.zfr__dot {
  width: 6px;
  height: 6px;
  flex: none;
  margin-top: 0.55em;
  border-radius: 50%;
  background: var(--zf-info);
}

.zfr--warning .zfr__dot {
  background: var(--zf-warning);
}

.zfr--danger .zfr__dot {
  background: var(--zf-danger);
}

.zfr__text {
  min-width: 0;
}

.zfr__action {
  margin-left: auto;
  flex: none;
}
</style>
