<script setup lang="ts">
/**
 * 左栏班级清单（208px 常驻）。
 *
 * ★★ 为什么班级页要左栏，而不是「列表 → 点进去再返回」：
 *    老师的真实动作是「在几个班之间来回看」。抽屉/跳页每切一次就丢一次上下文，
 *    而座位表恰恰需要「对比一班和二班的座位」。
 *
 * ★ 切班级**不跳页**，只改 query（`?c=12`）—— 刷新、后退、贴链接都能回到原位。
 */
import { computed, ref } from 'vue'
import type { Classroom } from '@/api/org'
import EmptyState from '@/components/ui/EmptyState.vue'

const props = defineProps<{
  classrooms: Classroom[]
  currentId: number | null
  loading?: boolean
}>()

const emit = defineEmits<{
  (e: 'select', id: number): void
  (e: 'create'): void
  (e: 'edit', c: Classroom): void
  (e: 'remove', c: Classroom): void
}>()

const keyword = ref('')

const filtered = computed(() => {
  const k = keyword.value.trim().toLowerCase()
  if (!k) return props.classrooms
  return props.classrooms.filter((c) =>
    [c.name, c.grade, c.academic_year, c.major_name ?? '']
      .join(' ').toLowerCase().includes(k))
})
</script>

<template>
  <aside class="csd">
    <div class="csd__head">
      <el-input
        v-model="keyword" size="small" placeholder="搜班级 / 年级 / 学年"
        clearable
      />
    </div>

    <div v-loading="loading" class="csd__list">
      <button
        v-for="c in filtered" :key="c.id"
        type="button"
        class="csd__item"
        :class="{ 'csd__item--on': c.id === currentId }"
        :aria-current="c.id === currentId ? 'true' : undefined"
        @click="emit('select', c.id)"
      >
        <span class="csd__name">{{ c.name }}</span>
        <span class="csd__meta">
          {{ c.grade }} · {{ c.academic_year }}
        </span>
        <span class="csd__foot">
          <b>{{ c.student_count ?? 0 }}</b> 人
          <span v-if="c.major_name" class="zf-dim">· {{ c.major_name }}</span>
        </span>

        <span class="csd__acts">
          <el-link type="primary" :underline="false" @click.stop="emit('edit', c)">
            编辑
          </el-link>
          <el-link type="danger" :underline="false" @click.stop="emit('remove', c)">
            删除
          </el-link>
        </span>
      </button>

      <EmptyState v-if="!filtered.length && !loading" :text="classrooms.length ? '没有匹配的班级' : '还没有班级'" />
    </div>

    <div class="csd__foot">
      <el-button size="small" type="primary" plain style="width: 100%" @click="emit('create')">
        新建班级
      </el-button>
    </div>
  </aside>
</template>

<style scoped>
.csd {
  display: flex;
  flex-direction: column;
  width: var(--zf-layout-sidebar);
  flex: none;
  /* ★ 用 max-height 而不是 height：内容少时不该被拉出一大片空白 */
  max-height: calc(100vh - var(--zf-layout-topbar) - var(--zf-space-8));
  position: sticky;
  top: var(--zf-space-4);
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-lg);
  overflow: hidden;
}

.csd__head { padding: var(--zf-space-3); border-bottom: 1px solid var(--zf-border-subtle); }

.csd__list { flex: 1 1 auto; overflow-y: auto; padding: var(--zf-space-2); }

.csd__item {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 2px;
  width: 100%;
  padding: var(--zf-space-2) var(--zf-space-3);
  margin-bottom: var(--zf-space-1);
  text-align: left;
  font: inherit;
  color: var(--zf-text-primary);
  background: transparent;
  border: 1px solid transparent;
  border-radius: var(--zf-radius-md);
  cursor: pointer;
}

.csd__item:hover { background: var(--zf-bg-subtle); }

.csd__item--on {
  background: var(--zf-brand-subtle);
  border-color: var(--zf-brand-border);
}

.csd__name {
  font-size: var(--zf-text-sm);
  font-weight: var(--zf-weight-semibold);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.csd__meta, .csd__foot {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}

/* ★ 操作只在悬停/选中时出现：常驻会让 12 个班的列表变成 24 个可点目标 */
.csd__acts {
  position: absolute;
  right: var(--zf-space-2);
  top: var(--zf-space-2);
  display: none;
  gap: var(--zf-space-2);
  font-size: var(--zf-text-xs);
  background: inherit;
}

.csd__item:hover .csd__acts,
.csd__item--on .csd__acts { display: flex; }

.csd__foot { padding: var(--zf-space-2) var(--zf-space-3) var(--zf-space-3); }
</style>
