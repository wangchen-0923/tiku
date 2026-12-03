<script setup lang="ts">
/**
 * 选择结果预览。
 *
 * ★ 用来替代「规则段落」：教师选完知识点、选项排列、分值后，
 *   直接看到系统将怎样归因 / 排版，而不是读一段算法说明。
 */
withDefaults(
  defineProps<{
    label?: string
  }>(),
  { label: '结果预览' },
)
</script>

<template>
  <div v-if="$slots.default" class="zfi">
    <span class="zfi__label">{{ label }}</span>
    <div class="zfi__body"><slot /></div>
  </div>
</template>

<style scoped>
.zfi {
  padding: var(--zf-space-2) var(--zf-space-3);
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-sm);
  background: var(--zf-bg-subtle);
}

.zfi__label {
  display: block;
  margin-bottom: 2px;
  color: var(--zf-text-tertiary);
  font-size: 10px;
  letter-spacing: 0.08em;
}

.zfi__body {
  color: var(--zf-text-secondary);
  font-size: var(--zf-text-xs);
  line-height: var(--zf-leading-loose);
}
</style>
