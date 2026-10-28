<script setup lang="ts">
/**
 * 图库 · 标注方案区块（列表 / 新建 / 编辑 / 删除）。
 *
 * ★ 放在抽屉里而不是单独页面：标注是「这张图的一种用法」，
 *   脱离具体的图去管理标注方案，老师根本不知道该点哪张。
 *
 * ★ 一个方案 = 一种问法。所以列表里必须显示**点数**：
 *   「指出螺纹要素（3 点）」和「标出基准（1 点）」一眼能分开，
 *   而只显示两个名字时，同名不同版很容易选错。
 */
import { onMounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import * as F from '@/api/figure'
import type { FigureAnnotation } from '@/api/figure'
import { ApiError } from '@/api/http'
import FigureAnnotationEditor from './FigureAnnotationEditor.vue'

const props = defineProps<{
  figureId: number
  assetId: number
  width: number | null
  height: number | null
}>()

const rows = ref<FigureAnnotation[]>([])
const loading = ref(false)
const editorOpen = ref(false)
const editing = ref<FigureAnnotation | null>(null)

function errMsg(e: unknown): string {
  if (e instanceof ApiError) return e.message
  return e instanceof Error ? e.message : '请求失败'
}

async function load(): Promise<void> {
  loading.value = true
  try {
    rows.value = await F.listAnnotations(props.figureId)
  } catch {
    rows.value = []
  } finally {
    loading.value = false
  }
}

onMounted(load)
watch(() => props.figureId, load)

function openNew(): void {
  editing.value = null
  editorOpen.value = true
}

function openEdit(a: FigureAnnotation): void {
  editing.value = a
  editorOpen.value = true
}

async function remove(a: FigureAnnotation): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `删除标注方案「${a.name}」？底图本身不受影响。`,
      '删除标注',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await F.deleteAnnotation(props.figureId, a.id)
    ElMessage.success('已删除')
    await load()
  } catch (e) {
    ElMessage.error(errMsg(e))
  }
}
</script>

<template>
  <div class="as">
    <div class="as__head">
      <span>标注方案</span>
      <span class="zf-dim">{{ rows.length }} 套</span>
      <div class="as__spacer" />
      <el-button size="small" @click="openNew">新建标注</el-button>
    </div>

    <div v-loading="loading">
      <div v-if="rows.length" class="as__list">
        <div v-for="a in rows" :key="a.id" class="as__item">
          <span class="as__name">{{ a.name }}</span>
          <span class="zf-dim as__n">{{ a.points.length }} 点</span>
          <el-button text size="small" @click="openEdit(a)">编辑</el-button>
          <el-button text size="small" type="danger" @click="remove(a)">
            删除
          </el-button>
        </div>
      </div>
      <p v-else class="as__hint">
        还没有标注方案。同一张底图可以存多套标注，各自对应一种问法。
      </p>
    </div>

    <FigureAnnotationEditor
      v-if="assetId"
      v-model="editorOpen"
      :figure-id="figureId"
      :asset-id="assetId"
      :width="width"
      :height="height"
      :annotation="editing"
      @saved="load"
    />
  </div>
</template>

<style scoped>
.as {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
  padding-top: var(--zf-space-3);
  border-top: 1px solid var(--zf-border-subtle);
}

.as__head {
  display: flex;
  gap: var(--zf-space-2);
  align-items: center;
  font-size: 13px;
  font-weight: 500;
  color: var(--zf-text-primary);
}

.as__spacer {
  flex: 1;
}

.as__list {
  display: flex;
  flex-direction: column;
}

.as__item {
  display: flex;
  gap: var(--zf-space-2);
  align-items: center;
  padding: var(--zf-space-1) 0;
  border-bottom: 1px solid var(--zf-border-subtle);
}

.as__item:last-child {
  border-bottom: none;
}

.as__name {
  flex: 1;
  overflow: hidden;
  font-size: 13px;
  color: var(--zf-text-primary);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.as__n {
  font-size: 12px;
}

.as__hint {
  margin: 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--zf-text-tertiary);
}
</style>
