<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { onMounted, ref } from 'vue'

import * as Q from '@/api/questionbank'
import type { QuestionBrief, QuestionCollection } from '@/api/questionbank'
import MathText from '@/components/MathText.vue'

const props = defineProps<{
  courseId?: number | null
}>()

const emit = defineEmits<{
  cloned: [collectionId: number]
}>()

const scope = ref<'all' | 'school' | 'public'>('all')
const keyword = ref('')
const loading = ref(false)
const items = ref<QuestionCollection[]>([])
const previewOpen = ref(false)
const previewCol = ref<QuestionCollection | null>(null)
const previewQuestions = ref<QuestionBrief[]>([])
const previewLoading = ref(false)
const cloningId = ref<number | null>(null)

async function load() {
  loading.value = true
  try {
    items.value = await Q.listSharedCollections({
      scope: scope.value,
      courseId: props.courseId,
      keyword: keyword.value.trim(),
    })
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '加载专题题包失败')
  } finally {
    loading.value = false
  }
}

async function openPreview(col: QuestionCollection) {
  previewCol.value = col
  previewOpen.value = true
  previewLoading.value = true
  try {
    const res = await Q.getCollectionDetail(col.id)
    previewQuestions.value = res.items
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '加载题包内容失败')
  } finally {
    previewLoading.value = false
  }
}

async function handleClone(col: QuestionCollection) {
  cloningId.value = col.id
  try {
    const res = await Q.cloneCollection(col.id, {
      course_id: props.courseId ?? col.course_id ?? undefined,
    })
    ElMessage.success(
      `已克隆「${res.collection.name}」（${res.cloned_count} 题）到我的题夹`,
    )
    previewOpen.value = false
    emit('cloned', res.collection.id)
    void load()
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '克隆失败')
  } finally {
    cloningId.value = null
  }
}

onMounted(() => {
  void load()
})

defineExpose({ reload: load })
</script>

<template>
  <div class="sp-root">
    <div class="sp-bar">
      <el-radio-group v-model="scope" size="small" @change="load">
        <el-radio-button value="all">全部共享</el-radio-button>
        <el-radio-button value="school">本校教研组</el-radio-button>
        <el-radio-button value="public">平台公开</el-radio-button>
      </el-radio-group>

      <el-input
        v-model="keyword"
        size="small"
        placeholder="搜索专题题包..."
        clearable
        style="width: 240px"
        @keyup.enter="load"
        @clear="load"
      />
      <el-button size="small" @click="load">搜索</el-button>
    </div>

    <div v-loading="loading" class="sp-grid">
      <div v-if="!loading && items.length === 0" class="sp-empty">
        暂无共享专题题包。你可以在左侧题夹菜单中把自己的题夹设为「本校教研组直接共享」。
      </div>

      <article v-for="col in items" :key="col.id" class="sp-card">
        <div class="sp-card-head">
          <span class="sp-title">{{ col.name }}</span>
          <span class="sp-badge">
            {{ col.visibility === 'SCHOOL' ? '本校共享' : '全平台公开' }}
          </span>
        </div>

        <p v-if="col.description" class="sp-desc">{{ col.description }}</p>

        <div class="sp-meta">
          <span>{{ col.owner_name || '教师' }}</span>
          <span>{{ col.question_count }} 题</span>
          <span>已克隆 {{ col.clone_count }} 次</span>
        </div>

        <div class="sp-actions">
          <el-button size="small" @click="openPreview(col)">预览题目</el-button>
          <el-button
            type="primary"
            size="small"
            :loading="cloningId === col.id"
            @click="handleClone(col)"
          >
            一键克隆到我的题夹
          </el-button>
        </div>
      </article>
    </div>

    <el-drawer
      v-model="previewOpen"
      :title="previewCol ? `${previewCol.name}（${previewQuestions.length} 题）` : '专题题包预览'"
      size="640px"
    >
      <div v-loading="previewLoading" class="sp-preview-list">
        <div
          v-for="(q, i) in previewQuestions"
          :key="q.id"
          class="sp-preview-item"
        >
          <div class="sp-preview-idx">#{{ i + 1 }} · {{ q.type }}</div>
          <MathText :source="q.stem || q.stem_preview" />
        </div>
      </div>
      <template #footer>
        <el-button @click="previewOpen = false">关闭</el-button>
        <el-button
          v-if="previewCol"
          type="primary"
          :loading="cloningId === previewCol.id"
          @click="handleClone(previewCol)"
        >
          一键克隆到我的题夹
        </el-button>
      </template>
    </el-drawer>
  </div>
</template>

<style scoped>
.sp-root {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.sp-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.sp-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
  gap: 12px;
  min-height: 160px;
}
.sp-empty {
  grid-column: 1 / -1;
  padding: 40px 16px;
  text-align: center;
  color: var(--ink-muted, #94a3b8);
  border: 1px dashed var(--border-subtle, #cbd5e1);
  border-radius: 10px;
}
.sp-card {
  background: #fff;
  border: 1px solid var(--border-subtle, #e2e8f0);
  border-radius: 10px;
  padding: 14px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.sp-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.sp-title {
  font-size: 14.5px;
  font-weight: 600;
  color: var(--ink-primary, #0f172a);
}
.sp-badge {
  font-size: 11px;
  padding: 2px 6px;
  border-radius: 4px;
  background: #eef2ff;
  color: #4338ca;
  flex-shrink: 0;
}
.sp-desc {
  margin: 0;
  font-size: 12.5px;
  color: var(--ink-secondary, #475569);
  line-height: 1.5;
}
.sp-meta {
  display: flex;
  gap: 12px;
  font-size: 12px;
  color: var(--ink-muted, #94a3b8);
}
.sp-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: auto;
  padding-top: 6px;
}
.sp-preview-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.sp-preview-item {
  padding: 10px 12px;
  border: 1px solid var(--border-subtle, #e2e8f0);
  border-radius: 8px;
  font-size: 13.5px;
}
.sp-preview-idx {
  font-size: 12px;
  font-weight: 600;
  color: var(--brand, #4338ca);
  margin-bottom: 4px;
}
</style>
