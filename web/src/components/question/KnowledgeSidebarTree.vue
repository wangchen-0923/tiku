<script setup lang="ts">
/**
 * 题库左侧知识点目录树（KnowledgeSidebarTree）。
 *
 * 替代原来 250px 窄级联框：直接展开「课程 → 章（项目）→ 任务 → 知识点」，
 * 点选任意层级即刻筛选右侧题库。支持树内关键字搜索与一键收起。
 */
import { computed, ref, watch } from 'vue'

import type { CourseTree } from '@/api/knowledge'

export interface CourseBrief {
  id: number
  name: string
  code: string
}

const props = defineProps<{
  courses: CourseBrief[]
  courseId: number | undefined
  tree: CourseTree | undefined
  chapterId: number | undefined
  taskId: number | undefined
  nodeId: number | undefined
  loading?: boolean
}>()

const emit = defineEmits<{
  (e: 'update:courseId', v: number | undefined): void
  (e: 'select', payload: { level: 'all' | 'chapter' | 'task' | 'node'; id?: number }): void
  (e: 'collapse'): void
}>()

const keyword = ref('')
const openChapters = ref<Set<number>>(new Set())
const openTasks = ref<Set<number>>(new Set())

watch(
  () => props.tree,
  (t) => {
    if (!t) return
    const firstCh = t.parts[0]?.chapters[0]
    if (firstCh) {
      openChapters.value.add(firstCh.id)
      const firstTask = firstCh.children?.[0]
      if (firstTask) openTasks.value.add(firstTask.id)
    }
  },
  { immediate: true },
)

const filteredChapters = computed(() => {
  const t = props.tree
  if (!t) return []
  const q = keyword.value.trim().toLowerCase()
  const chapters = t.parts.flatMap((p) => p.chapters)
  if (!q) return chapters

  return chapters
    .map((ch) => {
      const chMatch = ch.name.toLowerCase().includes(q)
      const tasks = (ch.children ?? [])
        .map((task) => {
          const tMatch = task.name.toLowerCase().includes(q)
          const nodes = (task.children ?? []).filter(
            (n) =>
              chMatch ||
              tMatch ||
              n.name.toLowerCase().includes(q) ||
              (n.code || '').toLowerCase().includes(q),
          )
          if (chMatch || tMatch || nodes.length) {
            return { ...task, children: nodes }
          }
          return null
        })
        .filter(Boolean) as NonNullable<typeof ch.children>
      if (chMatch || tasks.length) return { ...ch, children: tasks }
      return null
    })
    .filter(Boolean) as typeof chapters
})

function toggleChapter(id: number) {
  const s = new Set(openChapters.value)
  if (s.has(id)) s.delete(id)
  else s.add(id)
  openChapters.value = s
}

function toggleTask(id: number) {
  const s = new Set(openTasks.value)
  if (s.has(id)) s.delete(id)
  else s.add(id)
  openTasks.value = s
}

const isSearching = computed(() => keyword.value.trim().length > 0)
const isAllActive = computed(
  () => !props.chapterId && !props.taskId && !props.nodeId,
)
</script>

<template>
  <aside class="kbtree">
    <header class="kbtree__head">
      <el-select
        :model-value="courseId"
        size="small"
        clearable
        filterable
        placeholder="全部课程"
        class="kbtree__course"
        @update:model-value="emit('update:courseId', $event)"
      >
        <el-option label="全部课程" :value="undefined" />
        <el-option
          v-for="c in courses"
          :key="c.id"
          :label="`${c.code} · ${c.name}`"
          :value="c.id"
        />
      </el-select>
      <button
        type="button"
        class="kbtree__close"
        title="收起目录树"
        @click="emit('collapse')"
      >
        «
      </button>
    </header>

    <div v-if="courseId" class="kbtree__search">
      <el-input
        v-model="keyword"
        size="small"
        clearable
        placeholder="筛选章 / 任务 / 知识点"
      />
    </div>

    <div class="kbtree__body">
      <button
        type="button"
        class="kbtree__item kbtree__item--root"
        :class="{ 'is-active': isAllActive }"
        @click="emit('select', { level: 'all' })"
      >
        <span>{{ courseId ? '本课程全部题目' : '全部课程题目' }}</span>
      </button>

      <div v-if="!courseId" class="kbtree__hint">
        选择上方课程，按项目、任务、知识点直筛题目
      </div>
      <div v-else-if="loading" class="kbtree__hint">加载知识树…</div>
      <div v-else-if="!filteredChapters.length" class="kbtree__hint">
        {{ isSearching ? '无匹配知识点' : '该课程暂无章节' }}
      </div>

      <template v-else>
        <div v-for="ch in filteredChapters" :key="ch.id" class="kbtree__ch">
          <div
            class="kbtree__item kbtree__item--ch"
            :class="{ 'is-active': chapterId === ch.id }"
          >
            <button
              type="button"
              class="kbtree__caret"
              :class="{ 'is-open': isSearching || openChapters.has(ch.id) }"
              @click.stop="toggleChapter(ch.id)"
            >
              ▸
            </button>
            <button
              type="button"
              class="kbtree__lbl"
              @click="emit('select', { level: 'chapter', id: ch.id })"
            >
              {{ ch.name }}
            </button>
          </div>

          <template v-if="isSearching || openChapters.has(ch.id)">
            <div v-for="t in ch.children ?? []" :key="t.id" class="kbtree__task">
              <div
                class="kbtree__item kbtree__item--task"
                :class="{ 'is-active': taskId === t.id }"
              >
                <button
                  type="button"
                  class="kbtree__caret"
                  :class="{ 'is-open': isSearching || openTasks.has(t.id) }"
                  @click.stop="toggleTask(t.id)"
                >
                  ▸
                </button>
                <button
                  type="button"
                  class="kbtree__lbl"
                  @click="emit('select', { level: 'task', id: t.id })"
                >
                  {{ t.name }}
                </button>
              </div>

              <template v-if="isSearching || openTasks.has(t.id)">
                <button
                  v-for="n in t.children ?? []"
                  :key="n.id"
                  type="button"
                  class="kbtree__item kbtree__item--node"
                  :class="{ 'is-active': nodeId === n.id }"
                  @click="emit('select', { level: 'node', id: n.id })"
                >
                  <span class="kbtree__lbl">{{ n.name }}</span>
                  <span v-if="n.question_count != null" class="kbtree__cnt zf-num">
                    {{ n.question_count }}
                  </span>
                </button>
              </template>
            </div>
          </template>
        </div>
      </template>
    </div>
  </aside>
</template>

<style scoped>
.kbtree {
  display: flex;
  flex-direction: column;
  height: 100%;
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-lg);
  overflow: hidden;
}

.kbtree__head {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  padding: var(--zf-space-3);
  border-bottom: 1px solid var(--zf-border-subtle);
}

.kbtree__course {
  flex: 1;
  min-width: 0;
}

.kbtree__close {
  width: 26px;
  height: 26px;
  flex: none;
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-sm);
  background: var(--zf-bg-subtle);
  color: var(--zf-text-secondary);
  font: inherit;
  cursor: pointer;
}

.kbtree__close:hover {
  color: var(--zf-text-primary);
  border-color: var(--zf-border-strong);
}

.kbtree__search {
  padding: var(--zf-space-2) var(--zf-space-3);
  border-bottom: 1px solid var(--zf-border-subtle);
}

.kbtree__body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: var(--zf-space-2);
  scrollbar-width: thin;
}

.kbtree__item {
  display: flex;
  align-items: center;
  gap: 4px;
  width: 100%;
  min-height: 30px;
  padding: 4px 8px;
  border: 0;
  border-radius: var(--zf-radius-sm);
  background: transparent;
  color: var(--zf-text-secondary);
  font: inherit;
  font-size: var(--zf-text-xs);
  text-align: left;
  cursor: pointer;
}

.kbtree__item:hover {
  background: var(--zf-bg-hover);
  color: var(--zf-text-primary);
}

.kbtree__item.is-active {
  background: var(--zf-brand-subtle);
  color: var(--zf-brand);
  font-weight: var(--zf-weight-semibold);
}

.kbtree__item--root {
  margin-bottom: var(--zf-space-1);
  font-weight: var(--zf-weight-medium);
}

.kbtree__item--ch {
  font-weight: var(--zf-weight-medium);
  color: var(--zf-text-primary);
}

.kbtree__item--task {
  padding-left: 18px;
}

.kbtree__item--node {
  padding-left: 34px;
  justify-content: space-between;
}

.kbtree__caret {
  width: 16px;
  height: 16px;
  flex: none;
  border: 0;
  background: transparent;
  color: var(--zf-text-tertiary);
  font-size: 11px;
  cursor: pointer;
  transform: rotate(0deg);
  transition: transform var(--zf-duration-fast) var(--zf-ease-fast);
}

.kbtree__caret.is-open {
  transform: rotate(90deg);
}

.kbtree__lbl {
  flex: 1;
  min-width: 0;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.kbtree__cnt {
  flex: none;
  font-size: 11px;
  color: var(--zf-text-tertiary);
}

.kbtree__hint {
  padding: var(--zf-space-6) var(--zf-space-3);
  text-align: center;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
  line-height: 1.6;
}
</style>
