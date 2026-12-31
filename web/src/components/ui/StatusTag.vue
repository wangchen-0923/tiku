<script setup lang="ts">
withDefaults(
  defineProps<{
    tone?: 'neutral' | 'info' | 'success' | 'warning' | 'danger'
    variant?: 'soft' | 'outline' | 'solid'
    size?: 'sm' | 'md'
  }>(),
  {
    tone: 'neutral',
    variant: 'soft',
    size: 'sm',
  },
)
</script>

<template>
  <span class="zf-stag" :class="[`t-${tone}`, `v-${variant}`, `s-${size}`]">
    <slot />
  </span>
</template>

<style scoped>
.zf-stag {
  display: inline-flex;
  align-items: center;
  gap: var(--zf-space-1);
  border-radius: var(--zf-radius-sm);
  font-size: var(--zf-text-xs);
  font-weight: var(--zf-weight-medium);
  line-height: var(--zf-leading-tight);
  white-space: nowrap;
  border: 1px solid transparent;
}

.s-sm {
  padding: 2px var(--zf-space-2);
}

.s-md {
  padding: var(--zf-space-1) var(--zf-space-3);
}

/* soft */
.v-soft.t-neutral {
  background: var(--zf-bg-subtle);
  color: var(--zf-text-secondary);
  border-color: var(--zf-border-subtle);
}

.v-soft.t-info {
  background: var(--zf-info-bg);
  color: var(--zf-brand);
}

.v-soft.t-success {
  background: var(--zf-success-bg);
  color: var(--zf-success-text);
}

.v-soft.t-warning {
  background: var(--zf-warning-bg);
  color: var(--zf-warning-text);
}

.v-soft.t-danger {
  background: var(--zf-danger-bg);
  color: var(--zf-danger-text);
}

/* outline */
.v-outline {
  background: var(--zf-bg-surface);
}

.v-outline.t-neutral {
  border-color: var(--zf-border-strong);
  color: var(--zf-text-secondary);
}

.v-outline.t-info {
  border-color: var(--zf-brand-border);
  color: var(--zf-brand);
}

.v-outline.t-success {
  border-color: var(--zf-success-text);
  color: var(--zf-success-text);
}

.v-outline.t-warning {
  border-color: var(--zf-warning-text);
  color: var(--zf-warning-text);
}

.v-outline.t-danger {
  border-color: var(--zf-danger-text);
  color: var(--zf-danger-text);
}

/* solid */
.v-solid {
  color: var(--zf-text-inverse);
}

.v-solid.t-neutral {
  background: var(--zf-accent-ink);
}

.v-solid.t-info {
  background: var(--zf-brand);
}

.v-solid.t-success {
  background: var(--zf-success-solid);
}

.v-solid.t-warning {
  background: var(--zf-warning-solid);
}

.v-solid.t-danger {
  background: var(--zf-danger-solid);
}
</style>
