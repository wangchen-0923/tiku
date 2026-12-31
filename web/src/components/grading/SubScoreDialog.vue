<script setup lang="ts">
/**
 * 整题逐问给分弹窗（按人批改共用）。
 */
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

import type * as G from '@/api/grading'

const props = defineProps<{
  modelValue: boolean
  item: G.GradingStudentItem | null
  saving?: boolean
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'submit', subScores: Record<string, number>): void
}>()

const open = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

const subInputs = ref<Record<number, number | undefined>>({})

const subList = computed(() => props.item?.sub_questions ?? [])

const subSum = computed(() =>
  subList.value.reduce((s, q) => s + (Number(subInputs.value[q.no]) || 0), 0),
)

const subMissing = computed(() =>
  subList.value
    .filter((q) => {
      const v = subInputs.value[q.no]
      return v === undefined || v === null || !Number.isFinite(Number(v))
    })
    .map((q) => q.no),
)

function round1(v: number): number {
  return Math.round((v + Number.EPSILON) * 10) / 10
}

function fillSubs(mode: 'full' | 'zero'): void {
  const next: Record<number, number | undefined> = {}
  for (const q of subList.value) {
    next[q.no] = mode === 'full' ? Number(q.score) : 0
  }
  subInputs.value = next
}

watch(
  () => [props.modelValue, props.item] as const,
  ([on, item]) => {
    if (!on || !item) return
    const next: Record<number, number | undefined> = {}
    for (const q of item.sub_questions || []) {
      const v = item.sub_scores?.[String(q.no)]
      next[q.no] = v != null && v !== '' ? Number(v) : undefined
    }
    subInputs.value = next
  },
  { immediate: true },
)

function handleSave(): void {
  if (!props.item || props.saving) return
  if (subMissing.value.length) {
    ElMessage.warning(
      `第 ${subMissing.value.join('、')} 问还没给分`
      + '（确实 0 分请填 0 —— 漏填会被当成 0 分，学生就白丢了）',
    )
    return
  }
  emit(
    'submit',
    Object.fromEntries(
      subList.value.map((q) => [String(q.no), Number(subInputs.value[q.no])]),
    ),
  )
}
</script>

<template>
  <el-dialog
    v-model="open"
    :title="`第 ${item?.seq ?? ''} 题 · 逐问给分`"
    width="720px"
    append-to-body
    :close-on-click-modal="false"
  >
    <div v-if="item" class="subs">
      <div class="subs__head">
        <span class="subs__title">
          共 {{ subList.length }} 问 · 合计
          <b>{{ round1(subSum) }}</b> / {{ Number(item.max_score).toFixed(0) }} 分
        </span>
        <span class="subs__tools">
          <el-button size="small" text @click="fillSubs('full')">各问满分</el-button>
          <el-button size="small" text @click="fillSubs('zero')">各问 0 分</el-button>
        </span>
      </div>
      <div
        v-for="q in subList"
        :key="q.no"
        class="subs__row"
        :class="{ 'is-missing': subMissing.includes(q.no) }"
      >
        <span class="subs__no">({{ q.no }})</span>
        <div class="subs__body">
          <div class="subs__meta">
            {{ q.type_label }} · {{ Number(q.score).toFixed(0) }} 分
          </div>
          <div v-if="q.stem_text" class="subs__stem">{{ q.stem_text }}</div>
          <div class="subs__ans">
            <span class="zf-dim">参考答案：</span>{{ q.answer_text || '—' }}
          </div>
          <div class="subs__ans">
            <span class="zf-dim">学生作答：</span>{{ q.student_answer || '（未作答）' }}
          </div>
        </div>
        <el-input-number
          v-model="subInputs[q.no]"
          :min="0"
          :max="Number(q.score)"
          :step="0.5"
          :precision="1"
          controls-position="right"
          size="small"
          placeholder="未给分"
          class="subs__input"
        />
      </div>
    </div>
    <template #footer>
      <el-button @click="open = false">取消</el-button>
      <el-button type="primary" :loading="saving" @click="handleSave">
        保存
      </el-button>
    </template>
  </el-dialog>
</template>
