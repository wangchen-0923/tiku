<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import type { ElTree } from 'element-plus'
import type { CourseTree, TreeNode } from '@/api/knowledge'

interface PickerNode {
  key: string
  label: string
  code?: string
  level: 'CHAPTER' | 'TASK' | 'NODE'
  nodeId?: number
  questionCount?: number
  children?: PickerNode[]
}

const props = withDefaults(
  defineProps<{
    tree: CourseTree | null
    modelValue: number[]
    loading?: boolean
    maxHeight?: string
  }>(),
  {
    loading: false,
    maxHeight: '240px',
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: number[]]
}>()

const treeRef = ref<InstanceType<typeof ElTree> | null>(null)
const keyword = ref('')
let syncingFromProp = false

function toPickerTree(tree: CourseTree | null): PickerNode[] {
  if (!tree) return []
  const chapters: PickerNode[] = []
  for (const part of tree.parts ?? []) {
    for (const ch of part.chapters ?? []) {
      const taskNodes: PickerNode[] = []
      for (const task of ch.children ?? []) {
        const leafNodes: PickerNode[] = (task.children ?? []).map((n: TreeNode) => ({
          key: `n-${n.id}`,
          label: n.name,
          code: n.code,
          level: 'NODE',
          nodeId: n.id,
          questionCount: n.question_count,
        }))
        if (leafNodes.length) {
          taskNodes.push({
            key: `t-${task.id}`,
            label: task.name,
            code: task.code,
            level: 'TASK',
            children: leafNodes,
          })
        }
      }
      if (taskNodes.length) {
        chapters.push({
          key: `c-${ch.id}`,
          label: ch.name,
          code: ch.code,
          level: 'CHAPTER',
          children: taskNodes,
        })
      }
    }
  }
  return chapters
}

const treeData = computed<PickerNode[]>(() => toPickerTree(props.tree))

const allLeafNodeIds = computed<number[]>(() => {
  const ids: number[] = []
  for (const ch of treeData.value) {
    for (const t of ch.children ?? []) {
      for (const n of t.children ?? []) {
        if (n.nodeId != null) ids.push(n.nodeId)
      }
    }
  }
  return ids
})

function filterNode(value: string, data: Record<string, unknown>): boolean {
  if (!value) return true
  const q = value.trim().toLowerCase()
  const label = String(data.label ?? '').toLowerCase()
  const code = String(data.code ?? '').toLowerCase()
  return label.includes(q) || code.includes(q)
}

watch(keyword, (val) => {
  treeRef.value?.filter(val)
})

async function syncCheckedFromProp(ids: number[]): Promise<void> {
  await nextTick()
  if (!treeRef.value) return
  syncingFromProp = true
  try {
    const keys = (ids ?? []).map((id) => `n-${id}`)
    treeRef.value.setCheckedKeys(keys, false)
  } finally {
    syncingFromProp = false
  }
}

watch(
  [() => props.modelValue, treeData],
  ([ids]) => {
    void syncCheckedFromProp(ids)
  },
  { immediate: true, deep: true },
)

function onCheck(): void {
  if (syncingFromProp || !treeRef.value) return
  const nodes = treeRef.value.getCheckedNodes(true, false) as PickerNode[]
  const ids = Array.from(
    new Set(
      nodes
        .filter((n) => n.level === 'NODE' && n.nodeId != null)
        .map((n) => Number(n.nodeId)),
    ),
  )
  emit('update:modelValue', ids)
}

function selectAll(): void {
  emit('update:modelValue', [...allLeafNodeIds.value])
}

function clearAll(): void {
  emit('update:modelValue', [])
}
</script>

<template>
  <div v-loading="loading" class="kp-picker">
    <div class="kp-picker__bar">
      <el-input
        v-model="keyword"
        size="small"
        clearable
        placeholder="搜索章 / 任务 / 知识点名称或编号"
        style="flex: 1"
      />
      <el-button size="small" :disabled="!allLeafNodeIds.length" @click="selectAll">
        全选
      </el-button>
      <el-button size="small" :disabled="!modelValue.length" @click="clearAll">
        清空
      </el-button>
      <span class="zf-dim kp-picker__count">
        已选 {{ modelValue.length }} / {{ allLeafNodeIds.length }}
      </span>
    </div>
    <div class="kp-picker__body" :style="{ maxHeight }">
      <el-tree
        v-if="treeData.length"
        ref="treeRef"
        :data="treeData"
        node-key="key"
        show-checkbox
        default-expand-all
        :filter-node-method="filterNode"
        :props="{ children: 'children', label: 'label' }"
        @check="onCheck"
      >
        <template #default="{ data }">
          <span class="kp-picker__node">
            <span v-if="data.code && data.level === 'NODE'" class="zf-mono kp-picker__code">
              {{ data.code }}
            </span>
            <span>{{ data.label }}</span>
            <span
              v-if="data.level === 'NODE' && data.questionCount != null"
              class="zf-dim kp-picker__qcnt"
            >
              ({{ data.questionCount }})
            </span>
          </span>
        </template>
      </el-tree>
      <div v-else-if="!loading" class="zf-dim kp-picker__empty">
        该课程暂无知识点
      </div>
    </div>
  </div>
</template>

<style scoped>
.kp-picker {
  width: 100%;
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-surface, #fff);
  overflow: hidden;
}
.kp-picker__bar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  border-bottom: 1px solid var(--zf-border-subtle);
  background: var(--zf-bg-subtle);
}
.kp-picker__count {
  font-size: var(--zf-text-xs);
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}
.kp-picker__body {
  overflow-y: auto;
  padding: 6px 8px;
}
.kp-picker__node {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: var(--zf-text-sm);
}
.kp-picker__code {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}
.kp-picker__qcnt {
  font-size: var(--zf-text-xs);
}
.kp-picker__empty {
  padding: 16px;
  text-align: center;
  font-size: var(--zf-text-xs);
}
</style>
