<script setup lang="ts">
import { computed, reactive } from 'vue'

const props = defineProps<{
  modelValue: boolean
  headers: string[]
  sampleRows: string[][]
  guessedMap: Record<string, number>
}>()

const emit = defineEmits<{
  'update:modelValue': [v: boolean]
  confirm: [map: Record<string, number>]
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

const mapForm = reactive<Record<string, number | undefined>>({
  stem: props.guessedMap.stem,
  qtype: props.guessedMap.qtype,
  options: props.guessedMap.options,
  answer: props.guessedMap.answer,
  explanation: props.guessedMap.explanation,
})

const FIELDS = [
  { key: 'stem', label: '题干（必填）' },
  { key: 'qtype', label: '题型' },
  { key: 'options', label: '选项' },
  { key: 'answer', label: '答案' },
  { key: 'explanation', label: '解析' },
]

function submit() {
  const out: Record<string, number> = {}
  for (const [k, v] of Object.entries(mapForm)) {
    if (typeof v === 'number') out[k] = v
  }
  emit('confirm', out)
  visible.value = false
}
</script>

<template>
  <el-dialog v-model="visible" title="Excel 表头列映射" width="540px">
    <div class="em-wrap">
      <div v-for="f in FIELDS" :key="f.key" class="em-row">
        <span class="em-lbl">{{ f.label }}</span>
        <el-select v-model="mapForm[f.key]" clearable placeholder="未映射" style="width: 240px">
          <el-option
            v-for="(h, idx) in headers"
            :key="idx"
            :label="`${h} (第${idx + 1}列)`"
            :value="idx"
          />
        </el-select>
      </div>
    </div>
    <template #footer>
      <el-button @click="visible = false">取消</el-button>
      <el-button type="primary" :disabled="mapForm.stem === undefined" @click="submit">
        确认映射
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.em-wrap {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.em-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.em-lbl {
  font-size: 13px;
  font-weight: 500;
}
</style>
