<script setup lang="ts">
/**
 * 表格行操作 —— 把「一列五六个按钮」收成「两个常驻 + 其余进更多」。
 *
 * ★★ 为什么不学参考项目的「hover 才显现」：
 *   它把 `.ops` 设成 `opacity: 0`，鼠标移到行上才出现。观感确实干净，
 *   但我们的用户是中职教师、不一定熟练，**看不见的按钮等于不存在**；
 *   AGENTS.md 2.1 也写着「必要信息是否在视野内」。所以这里不做隐藏，
 *   只做「分层」：主操作始终可见，次要操作收进「更多」。
 *
 * ★★ 为什么要组件而不是每页自己写：
 *   普查时 18 个操作列的按钮数是 1/2/3/4/5 混杂，危险操作（停用、删除）
 *   和普通操作并排常驻 —— 误点的代价不一样，视觉上却一样重。
 *   这个组件强制了两件事：**前 N 个常驻、`danger` 一律排到「更多」里**。
 *
 * ★ 用法：
 *   <RowActions :items="acts" @action="(k) => onAction(k, row)" />
 *   其中 acts 为 [{ key, label, danger?, disabled? }]；≤max 个时不会出现「更多」。
 */
import { computed } from 'vue'

export interface RowAction {
  key: string
  label: string
  /** 危险操作（停用/删除/驳回）。一律排到「更多」里，且用危险色 */
  danger?: boolean
  disabled?: boolean
}

const props = withDefaults(
  defineProps<{
    items: RowAction[]
    /** 常驻按钮个数；超出部分进「更多」。默认 2 */
    max?: number
  }>(),
  { max: 2 },
)

const emit = defineEmits<{
  (e: 'action', key: string): void
}>()

/** 危险操作永远不常驻 —— 与 max 无关，这是硬规则 */
const visible = computed(() =>
  props.items.filter((a) => !a.danger).slice(0, props.max),
)
const rest = computed(() => {
  const shown = new Set(visible.value.map((a) => a.key))
  return props.items.filter((a) => !shown.has(a.key))
})
</script>

<template>
  <!-- ★ 整块 stop：很多表格整行可点（进详情/进组卷），
       操作按钮若不拦，点「派生」会连带触发整行跳转。
       放在容器上而不是逐个按钮：下拉菜单是 teleport 出去的，逐个加反而会干扰它自己。 -->
  <div class="zf-row-actions" @click.stop>
    <el-button
      v-for="a in visible"
      :key="a.key"
      link
      type="primary"
      size="small"
      :disabled="a.disabled"
      @click="emit('action', a.key)"
    >
      {{ a.label }}
    </el-button>
    <el-dropdown v-if="rest.length" trigger="click" @command="(k: string) => emit('action', k)">
      <el-button link type="primary" size="small">更多</el-button>
      <template #dropdown>
        <el-dropdown-menu>
          <el-dropdown-item
            v-for="a in rest"
            :key="a.key"
            :command="a.key"
            :disabled="a.disabled"
          >
            <span :class="{ 'zf-row-actions__danger': a.danger }">{{ a.label }}</span>
          </el-dropdown-item>
        </el-dropdown-menu>
      </template>
    </el-dropdown>
  </div>
</template>

<style scoped>
.zf-row-actions {
  display: flex;
  align-items: center;
  gap: var(--zf-space-1);
}

/* Element 给相邻 el-button 加了 margin-left，和 gap 叠起来会松一档 */
.zf-row-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.zf-row-actions__danger {
  color: var(--zf-danger);
}
</style>
