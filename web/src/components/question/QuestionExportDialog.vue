<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, reactive, ref, watch } from 'vue'

import * as Q from '@/api/questionbank'

const props = defineProps<{
  modelValue: boolean
  questionIds?: number[]
  collectionId?: number | null
  defaultTitle?: string
}>()

const emit = defineEmits<{
  'update:modelValue': [v: boolean]
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

const exporting = ref(false)
const form = reactive({
  title: '知否精选习题',
  mode: 'student' as Q.DocxExportMode,
})

watch(
  () => props.modelValue,
  (open) => {
    if (open) {
      form.title = props.defaultTitle || '知否精选习题'
    }
  },
)

async function handleExport() {
  exporting.value = true
  try {
    await Q.exportQuestionsDocx({
      title: form.title.trim() || '知否精选习题',
      mode: form.mode,
      question_ids: props.questionIds?.length ? props.questionIds : undefined,
      collection_id: props.collectionId ?? undefined,
    })
    ElMessage.success('Word 文档已开始下载')
    visible.value = false
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '导出 Word 失败')
  } finally {
    exporting.value = false
  }
}
</script>

<template>
  <el-dialog v-model="visible" title="导出 Word (.docx)" width="440px">
    <div class="ex-form">
      <div class="ex-field">
        <label>文档标题</label>
        <el-input v-model="form.title" placeholder="例如：机械制图期中复习题" />
      </div>
      <div class="ex-field">
        <label>排版模式</label>
        <el-radio-group v-model="form.mode" class="ex-modes">
          <el-radio value="student">学生卷（仅题干、配图与选项）</el-radio>
          <el-radio value="teacher">教师讲义（每题后附答案与解析）</el-radio>
          <el-radio value="answer_end">卷尾附答案（正文纯题，末页集中答案）</el-radio>
        </el-radio-group>
      </div>
    </div>
    <template #footer>
      <el-button @click="visible = false">取消</el-button>
      <el-button type="primary" :loading="exporting" @click="handleExport">
        下载 .docx
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.ex-form {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.ex-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.ex-field label {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--ink-secondary, #475569);
}
.ex-modes {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
}
</style>
