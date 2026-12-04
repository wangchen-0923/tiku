<script setup lang="ts">
/**
 * 批量操作条 —— 选中行之后才出现，消失即恢复原状。
 *
 * ★★ 为什么是「出现」而不是「常驻但禁用」：
 *   常驻一排灰按钮等于告诉老师「这里本来该有东西，你现在用不了」，
 *   而真正的下一步（先勾选）反而没被强调。所以默认不占位，
 *   勾选第一行时再出现，并且**只列出此刻真的能做的动作**。
 *
 * ★★ 为什么危险动作也放在这里、而不是全塞进「更多」：
 *   行内之所以要收，是因为误点会作用在**一条**数据上；
 *   批量条的作用对象是老师刚刚逐条勾选过的集合，意图已经明确，
 *   再加一层「更多」只会让「批量删掉这 6 份草稿」变成三步。
 *   但危险动作仍用 plain + 危险色，与普通动作在视觉上分开。
 */
export interface BatchAction {
  key: string
  label: string
  danger?: boolean
  disabled?: boolean
}

withDefaults(
  defineProps<{
    count: number
    actions: BatchAction[]
    /** 正在执行的动作 key，用于只让该按钮转圈 */
    busyKey?: string
    /** 总数，用于「已选 3 / 20」的说法 */
    total?: number
    /** 选中项当前没有可执行动作时的说明（不要留一个空条什么都不说） */
    emptyHint?: string
  }>(),
  {
    busyKey: '',
    total: 0,
    emptyHint: '所选内容当前没有可执行的批量操作',
  },
)

const emit = defineEmits<{
  (e: 'action', key: string): void
  (e: 'clear'): void
}>()
</script>

<template>
  <Transition name="selbar">
    <div v-if="count > 0" class="selbar" role="region" aria-label="批量操作">
      <span class="selbar__count">
        已选 <b>{{ count }}</b>
        <template v-if="total > count"> / {{ total }}</template>
        项
      </span>
      <button type="button" class="selbar__clear" @click="emit('clear')">
        取消选择
      </button>
      <!-- 页面自带的补充说明（如「选择全部 N 条」），与计数同行不另起一块 -->
      <slot name="hint" />
      <span class="selbar__sp"></span>
      <!-- ★ 一个动作都没有时别留空条：老师会以为界面卡住了 -->
      <span v-if="!actions.length" class="selbar__none">{{ emptyHint }}</span>
      <el-button
        v-for="a in actions"
        :key="a.key"
        size="small"
        :plain="a.danger"
        :type="a.danger ? 'danger' : 'default'"
        :disabled="a.disabled || (!!busyKey && busyKey !== a.key)"
        :loading="busyKey === a.key"
        @click="emit('action', a.key)"
      >
        {{ a.label }}
      </el-button>
    </div>
  </Transition>
</template>

<style scoped>
.selbar {
  display: flex;
  align-items: center;
  gap: var(--zf-space-3);
  min-height: 44px;
  margin-bottom: var(--zf-space-3);
  padding: 6px var(--zf-space-3) 6px var(--zf-space-4);
  border: 1px solid var(--zf-brand-border);
  border-left: 3px solid var(--zf-brand);
  border-radius: var(--zf-radius-sm);
  background: var(--zf-brand-subtle);
}

.selbar__count {
  color: var(--zf-text-secondary);
  font-size: var(--zf-text-sm);
}

.selbar__count b {
  color: var(--zf-text-primary);
  font-variant-numeric: tabular-nums;
}

.selbar__clear {
  padding: 0;
  border: 0;
  background: none;
  color: var(--zf-brand);
  font-size: var(--zf-text-xs);
  cursor: pointer;
}

.selbar__clear:hover {
  text-decoration: underline;
}

.selbar__sp {
  flex: 1;
}

.selbar__none {
  color: var(--zf-text-secondary);
  font-size: var(--zf-text-xs);
}

/* 出现时只做一次很短的位移，避免表格跟着跳 */
.selbar-enter-active,
.selbar-leave-active {
  transition: opacity 0.14s ease, transform 0.14s ease;
}

.selbar-enter-from,
.selbar-leave-to {
  opacity: 0;
  transform: translateY(-4px);
}

@media (prefers-reduced-motion: reduce) {
  .selbar-enter-active,
  .selbar-leave-active {
    transition: none;
  }
}

@media (max-width: 720px) {
  .selbar {
    flex-wrap: wrap;
  }

  .selbar__sp {
    display: none;
  }
}
</style>
