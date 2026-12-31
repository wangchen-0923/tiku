<script setup lang="ts">
const props = withDefaults(
  defineProps<{
    band: 'unknown' | 'bad' | 'weak' | 'mid' | 'good' | 'none'
    title?: string
    ariaLabel?: string
    tabindex?: number
  }>(),
  {
    title: '',
    ariaLabel: '',
    tabindex: -1,
  },
)

const emit = defineEmits<{
  click: [e: MouseEvent]
  focus: [e: FocusEvent]
  keydown: [e: KeyboardEvent]
}>()
</script>

<template>
  <button
    type="button"
    class="viz-heat-cell"
    :class="`is-${props.band}`"
    :title="props.title"
    :aria-label="props.ariaLabel || props.title"
    :tabindex="props.tabindex"
    @click="emit('click', $event)"
    @focus="emit('focus', $event)"
    @keydown="emit('keydown', $event)"
  />
</template>

<style scoped>
.viz-heat-cell {
  display: block;
  width: 24px;
  height: 20px;
  margin: 0 auto;
  border: 0;
  border-radius: var(--zf-radius-xs);
  cursor: pointer;
  padding: 0;
  transition: transform var(--zf-duration-fast) var(--zf-ease-fast);
}

.viz-heat-cell:hover {
  transform: scale(1.12);
}

.viz-heat-cell:focus-visible {
  outline: 2px solid var(--zf-brand);
  outline-offset: 2px;
}

.viz-heat-cell.is-bad {
  background: var(--zf-mastery-0);
}
.viz-heat-cell.is-weak {
  background: var(--zf-mastery-1);
}
.viz-heat-cell.is-mid {
  background: var(--zf-mastery-3);
}
.viz-heat-cell.is-good {
  background: var(--zf-mastery-4);
}
.viz-heat-cell.is-unknown,
.viz-heat-cell.is-none {
  background: var(--zf-mastery-na);
}
</style>
