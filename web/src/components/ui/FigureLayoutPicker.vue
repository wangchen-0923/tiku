<template>
  <div class="flp" :class="`flp--${size}`" role="group" aria-label="题干图片排列">
    <button
      v-for="opt in visibleOptions"
      :key="opt.value || 'auto'"
      type="button"
      class="flp__btn"
      :class="{ 'is-on': (modelValue || '') === opt.value }"
      @click="emit('update:modelValue', opt.value)"
    >
      {{ opt.label }}
    </button>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { FIGURE_LAYOUT_OPTIONS, type FigureLayoutSetting } from '@/utils/figureLayout'

const props = withDefaults(
  defineProps<{
    modelValue?: FigureLayoutSetting | null
    size?: 'xs' | 'sm'
    allowAuto?: boolean
  }>(),
  {
    modelValue: '',
    size: 'sm',
    allowAuto: true,
  },
)

const emit = defineEmits<{
  (e: 'update:modelValue', value: FigureLayoutSetting): void
}>()

const visibleOptions = computed(() =>
  props.allowAuto
    ? FIGURE_LAYOUT_OPTIONS
    : FIGURE_LAYOUT_OPTIONS.filter((o) => o.value !== ''),
)
</script>

<style scoped>
.flp {
  display: inline-flex;
  border: 1px solid var(--zf-border, #e4e7ec);
  border-radius: var(--zf-radius-sm, 4px);
  overflow: hidden;
  background: var(--zf-bg-surface, #fff);
  font-family: var(--zf-font-sans);
}

.flp__btn {
  border: none;
  border-right: 1px solid var(--zf-border, #e4e7ec);
  background: transparent;
  color: var(--zf-text-secondary, #525a6b);
  cursor: pointer;
  white-space: nowrap;
  transition: background-color 0.15s ease, color 0.15s ease;
}

.flp__btn:last-child {
  border-right: none;
}

.flp__btn:hover {
  background: var(--zf-bg-hover, #eff1f5);
  color: var(--zf-text-primary, #181c24);
}

.flp__btn.is-on {
  background: var(--zf-accent-ink, #181c24);
  color: var(--zf-text-inverse, #fff);
  font-weight: 600;
}

.flp--sm .flp__btn {
  padding: 4px 10px;
  font-size: 12px;
  line-height: 1.5;
}

.flp--xs .flp__btn {
  padding: 2px 7px;
  font-size: 11px;
  line-height: 1.45;
}
</style>
