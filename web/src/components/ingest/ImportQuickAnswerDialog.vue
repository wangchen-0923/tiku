<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, ref } from 'vue'

import * as I from '@/api/ingest'

const props = defineProps<{
  modelValue: boolean
  batchId: number
}>()

const emit = defineEmits<{
  'update:modelValue': [v: boolean]
  applied: []
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

const rawText = ref('')
const loading = ref(false)
const preview = ref<{
  matched_count: number
  conflicts: Array<{ seq: number; old: string; new: string }>
  unmatched: number[]
} | null>(null)

async function runPreview() {
  if (!rawText.value.trim()) return
  loading.value = true
  try {
    preview.value = await I.pasteAnswersBatch(props.batchId, rawText.value, false)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '解析失败')
  } finally {
    loading.value = false
  }
}

async function applyAnswers() {
  if (!rawText.value.trim()) {
    ElMessage.warning('请先粘贴答案文本')
    return
  }
  loading.value = true
  try {
    const res = await I.pasteAnswersBatch(props.batchId, rawText.value, true)
    ElMessage.success(`已批量回填 ${res.updated} 题答案`)
    rawText.value = ''
    preview.value = null
    visible.value = false
    emit('applied')
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '回填失败')
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <el-dialog v-model="visible" title="快捷粘贴答案" width="520px">
    <div class="qa-body">
      <el-input
        v-model="rawText"
        type="textarea"
        :rows="7"
        placeholder="支持格式：&#10;1-5 ACBDA&#10;6-10 对错对对错&#10;11. 20；间隙配合"
      />
      <div v-if="preview" class="qa-stat">
        <span>命中 {{ preview.matched_count }} 题</span>
        <span v-if="preview.conflicts.length" class="qa-warn">
          覆盖原答案 {{ preview.conflicts.length }} 题
        </span>
        <span v-if="preview.unmatched.length" class="qa-dim">
          未找到题号：{{ preview.unmatched.join(', ') }}
        </span>
      </div>
    </div>
    <template #footer>
      <el-button @click="runPreview">预检</el-button>
      <el-button @click="visible = false">取消</el-button>
      <el-button type="primary" :loading="loading" @click="applyAnswers">
        确认回填
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.qa-body {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.qa-stat {
  display: flex;
  gap: var(--zf-space-3);
  font-size: 12.5px;
  color: var(--zf-text-secondary);
}
.qa-warn {
  color: var(--zf-warning);
}
.qa-dim {
  color: var(--zf-text-tertiary);
}
</style>
