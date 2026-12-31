<script setup lang="ts">
withDefaults(
  defineProps<{
    label: string
    value?: string | number
    unit?: string
    sub?: string
    actionText?: string
    density?: 'lg' | 'md' | 'sm'
    kind?: 'number' | 'text'
    tone?: 'default' | 'brand' | 'success' | 'warning' | 'danger'
    interactive?: boolean
    active?: boolean
    alert?: boolean
    align?: 'left' | 'center'
    inline?: boolean
  }>(),
  {
    value: undefined,
    unit: '',
    sub: '',
    actionText: '',
    density: 'md',
    kind: 'number',
    tone: 'default',
    interactive: false,
    active: false,
    alert: false,
    align: 'left',
    inline: false,
  },
)
</script>

<template>
  <component
    :is="interactive ? 'button' : 'div'"
    :type="interactive ? 'button' : undefined"
    class="zf-stile"
    :class="[
      `d-${density}`,
      `t-${tone}`,
      `a-${align}`,
      {
        'is-interactive': interactive,
        'is-active': active,
        'is-alert': alert,
        'is-inline': inline,
        'is-text': kind === 'text',
      },
    ]"
  >
    <template v-if="inline">
      <strong class="zf-stile__val" :class="{ 'zf-num': kind === 'number' }">
        <slot name="value">{{ value ?? '—' }}</slot>
      </strong>
      <span class="zf-stile__lbl">{{ label }}</span>
      <span v-if="actionText" class="zf-stile__go">{{ actionText }}</span>
    </template>
    <template v-else>
      <span class="zf-stile__lbl">{{ label }}</span>
      <strong class="zf-stile__val" :class="{ 'zf-num': kind === 'number' }">
        <slot name="value">{{ value ?? '—' }}</slot>
        <small v-if="unit" class="zf-stile__unit">{{ unit }}</small>
      </strong>
      <div v-if="sub || actionText" class="zf-stile__foot">
        <span v-if="sub" class="zf-stile__sub">{{ sub }}</span>
        <span v-if="actionText" class="zf-stile__go">{{ actionText }}</span>
      </div>
    </template>
  </component>
</template>

<style scoped>
.zf-stile {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-1);
  min-width: 0;
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-lg);
  font-family: inherit;
  text-align: left;
  transition:
    border-color var(--zf-duration-fast) var(--zf-ease-fast),
    background-color var(--zf-duration-fast) var(--zf-ease-fast);
}

.zf-stile.a-center {
  align-items: center;
  text-align: center;
}

.zf-stile.d-lg {
  padding: var(--zf-space-4) var(--zf-space-5);
}

.zf-stile.d-md {
  padding: var(--zf-space-3) var(--zf-space-4);
}

.zf-stile.d-sm {
  padding: var(--zf-space-2) var(--zf-space-3);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-subtle);
  border-color: var(--zf-border-subtle);
}

.zf-stile.is-inline {
  flex-direction: row;
  align-items: baseline;
  gap: var(--zf-space-2);
  padding: var(--zf-space-2) var(--zf-space-3);
  background: var(--zf-bg-surface);
  border-color: var(--zf-border);
}

.zf-stile.is-interactive {
  cursor: pointer;
}

.zf-stile.is-interactive:hover {
  border-color: var(--zf-brand);
}

.zf-stile.is-active {
  border-color: var(--zf-brand);
  box-shadow: 0 0 0 1px var(--zf-brand) inset;
  background: var(--zf-brand-subtle);
}

.zf-stile.is-alert {
  border-color: var(--zf-warning);
}

.zf-stile__lbl {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  line-height: var(--zf-leading-snug);
}

.zf-stile__val {
  display: inline-flex;
  align-items: baseline;
  gap: var(--zf-space-1);
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-text-primary);
  line-height: var(--zf-leading-tight);
}

.d-lg .zf-stile__val {
  font-size: var(--zf-text-3xl);
}

.d-md .zf-stile__val {
  font-size: var(--zf-text-2xl);
}

.d-sm .zf-stile__val {
  font-size: var(--zf-text-xl);
}

.zf-stile.is-text .zf-stile__val {
  font-size: var(--zf-text-lg);
}

.zf-stile__unit {
  font-size: var(--zf-text-xs);
  font-weight: var(--zf-weight-normal);
  color: var(--zf-text-tertiary);
}

.zf-stile__foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-2);
  margin-top: var(--zf-space-1);
}

.zf-stile__sub {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}

.zf-stile__go {
  margin-left: auto;
  font-size: var(--zf-text-xs);
  color: var(--zf-brand);
  white-space: nowrap;
}

.t-brand .zf-stile__val {
  color: var(--zf-brand);
}

.t-success .zf-stile__val {
  color: var(--zf-success-text);
}

.t-warning .zf-stile__val,
.zf-stile.is-alert .zf-stile__val {
  color: var(--zf-warning-text);
}

.t-danger .zf-stile__val {
  color: var(--zf-danger-text);
}
</style>
