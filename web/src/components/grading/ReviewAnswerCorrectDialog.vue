<script setup lang="ts">
/**
 * 阅卷现场：更正标准答案弹窗（写卷面快照，不动历史成绩）。
 */
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

import * as G from '@/api/grading'
import { joinAccepted, splitAccepted } from '@/utils/fillBlank'

const props = defineProps<{
  modelValue: boolean
  assignmentId: number
  paperItemId: number | null
  seq?: number | string
  typeLabel?: string
  itemType: string
  refAnswer: Record<string, unknown>
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'corrected', res: { answer_text: string; answer: Record<string, unknown>; affected_scores: number }): void
}>()

const open = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

const saving = ref(false)
const answerSync = ref(false)
const answerReason = ref('')
const ansBlanks = ref<string[]>([''])
const ansChoiceText = ref('')
const ansBoolText = ref<'' | 'true' | 'false'>('')
const ansText = ref('')

const isFillItem = computed(() => props.itemType === 'FILL_BLANK')
const isMultiItem = computed(() => props.itemType === 'MULTIPLE_CHOICE')
const isChoiceItem = computed(
  () => props.itemType === 'SINGLE_CHOICE' || props.itemType === 'MULTIPLE_CHOICE',
)
const isBoolItem = computed(() => props.itemType === 'TRUE_FALSE')

watch(
  () => props.modelValue,
  (on) => {
    if (!on) return
    const a = props.refAnswer || {}
    if (isFillItem.value) {
      const bs = (a.blanks as Array<{ accepted?: string[] }> | undefined) ?? []
      ansBlanks.value = bs.length ? bs.map((b) => joinAccepted(b?.accepted)) : ['']
    } else if (isChoiceItem.value) {
      const v = a.value
      ansChoiceText.value = Array.isArray(v) ? v.map(String).join('') : String(v ?? '')
    } else if (isBoolItem.value) {
      ansBoolText.value = a.value === true ? 'true' : a.value === false ? 'false' : ''
    } else {
      ansText.value = String(a.text ?? '')
    }
    answerReason.value = ''
    answerSync.value = false
  },
  { immediate: true },
)

function addBlankRow(): void {
  ansBlanks.value = [...ansBlanks.value, '']
}

function removeBlankRow(i: number): void {
  if (ansBlanks.value.length <= 1) return
  ansBlanks.value = ansBlanks.value.filter((_, k) => k !== i)
}

function buildAnswer(): Record<string, unknown> | null {
  if (isFillItem.value) {
    const blanks = ansBlanks.value.map((t, i) => ({
      index: i + 1,
      accepted: splitAccepted(t),
    }))
    const empty = blanks.findIndex((b) => !b.accepted.length)
    if (empty >= 0) {
      ElMessage.warning(`第 ${empty + 1} 空至少填一个答案`)
      return null
    }
    return { blanks }
  }
  if (isBoolItem.value) {
    if (!ansBoolText.value) {
      ElMessage.warning('请选择「正确」或「错误」')
      return null
    }
    return { value: ansBoolText.value === 'true' }
  }
  if (isChoiceItem.value) {
    const letters = [
      ...new Set(ansChoiceText.value.toUpperCase().replace(/[^A-Z]/g, '').split('')),
    ]
    if (!letters.length) {
      ElMessage.warning('请填正确选项的字母，如 A 或 AC')
      return null
    }
    if (!isMultiItem.value && letters.length > 1) {
      ElMessage.warning('单选题只能有一个正确项')
      return null
    }
    return { value: isMultiItem.value ? letters : letters[0] }
  }
  const text = ansText.value.trim()
  if (!text) {
    ElMessage.warning('参考答案不能为空')
    return null
  }
  return { text }
}

async function submitAnswer(): Promise<void> {
  if (!props.paperItemId) return
  const body = buildAnswer()
  if (!body) return
  saving.value = true
  try {
    const res = await G.correctAnswer(props.assignmentId, props.paperItemId, {
      answer: body,
      sync_to_question: answerSync.value,
      reason: answerReason.value.trim(),
    })
    emit('corrected', res)
    open.value = false
    const tail = res.affected_scores
      ? `；已有 ${res.affected_scores} 份按旧答案判过，要改这些分请逐份改或重批`
      : ''
    ElMessage.success(`标准答案已更正${tail}`)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '更正失败，请重试')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <el-dialog
    v-model="open"
    title="更正标准答案"
    width="560px"
    :close-on-click-modal="false"
  >
    <div class="ansfix">
      <div class="ansfix__meta">
        第 {{ seq ?? '' }} 题 · {{ typeLabel || itemType }}
        <span class="zf-dim">（只改这份卷，已出的分不变）</span>
      </div>

      <template v-if="isFillItem">
        <div v-for="(_, i) in ansBlanks" :key="i" class="ansfix__row">
          <span class="ansfix__no">第 {{ i + 1 }} 空</span>
          <el-input
            v-model="ansBlanks[i]"
            size="small"
            placeholder="多个可接受写法用 / 分隔（如 定位/定位基准）"
          />
          <el-button
            size="small"
            text
            type="danger"
            :disabled="ansBlanks.length <= 1"
            @click="removeBlankRow(i)"
          >
            删
          </el-button>
        </div>
        <el-button size="small" @click="addBlankRow">加一个空</el-button>
        <div class="ansfix__hint">
          学生写其中任一个都算对；多空按空均分。
        </div>
      </template>

      <template v-else-if="isBoolItem">
        <el-select v-model="ansBoolText" size="small" placeholder="选择正确答案">
          <el-option label="正确" value="true" />
          <el-option label="错误" value="false" />
        </el-select>
      </template>

      <template v-else-if="isChoiceItem">
        <el-input
          v-model="ansChoiceText"
          size="small"
          :placeholder="isMultiItem ? '正确选项字母，如 AC' : '正确选项字母，如 A'"
        />
        <div class="ansfix__hint">
          {{ isMultiItem ? '多选：填全部正确项' : '单选：只填一个字母' }}
        </div>
      </template>

      <template v-else>
        <el-input
          v-model="ansText"
          type="textarea"
          :rows="4"
          placeholder="参考答案（纯文本；带公式的请写进解析）"
        />
      </template>

      <el-checkbox v-model="answerSync" class="ansfix__sync">
        同时写回题库（下届组卷复用）
      </el-checkbox>
      <el-input
        v-model="answerReason"
        size="small"
        placeholder="更正理由（记入审计，可留空）"
      />
    </div>
    <template #footer>
      <el-button @click="open = false">取消</el-button>
      <el-button type="primary" :loading="saving" @click="submitAnswer">
        保存
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.ansfix { display: grid; gap: 10px; }
.ansfix__meta { font-size: var(--zf-text-sm); font-weight: 500; }
.ansfix__row { display: grid; grid-template-columns: 56px 1fr auto; align-items: center; gap: 8px; }
.ansfix__no { font-size: var(--zf-text-xs); color: var(--zf-text-secondary); }
.ansfix__hint { font-size: var(--zf-text-xs); color: var(--zf-text-tertiary); }
.ansfix__sync { margin-top: 4px; }
</style>
