<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, ref, watch } from 'vue'

import * as I from '@/api/ingest'
import type { IngestItem } from '@/api/ingest'
import MathText from '@/components/MathText.vue'

const props = defineProps<{
  modelValue: boolean
  conflictItems: IngestItem[]
  activeItemId: number | null
  figUrls: Record<string, string>
}>()

const emit = defineEmits<{
  'update:modelValue': [v: boolean]
  'update:activeItemId': [id: number]
  resolved: [item: IngestItem]
}>()

const acting = ref(false)
const manualAns = ref('')

const curIdx = computed(() => {
  if (!props.conflictItems.length) return -1
  const idx = props.conflictItems.findIndex((it) => it.id === props.activeItemId)
  return idx >= 0 ? idx : 0
})

const curItem = computed(() => (curIdx.value >= 0 ? props.conflictItems[curIdx.value] : null))

const stemFigUrls = computed(() => {
  const it = curItem.value
  if (!it) return []
  return (it.figures || [])
    .map((f, idx) => ({ f, idx }))
    .filter(({ f }) => {
      const pt = String(f.attach_point || 'STEM').toUpperCase()
      return pt !== 'OPTIONS' && pt !== 'ANSWER_SKETCH' && !f.is_ai_sketch && !pt.startsWith('OPTION_') && !f.montage_candidate
    })
    .map(({ f, idx }) => props.figUrls[`${it.id}:${idx}:${f.asset_id}`])
    .filter(Boolean)
})

const quickChoices = computed(() => {
  const it = curItem.value
  if (!it) return []
  const qt = (it.qtype || '').toUpperCase()
  if (qt === 'TRUE_FALSE') return ['正确', '错误']
  if (qt === 'SINGLE_CHOICE' || qt === 'MULTIPLE_CHOICE') {
    const opts = (it.options || []).map((o) => o.label.toUpperCase()).filter(Boolean)
    return opts.length ? opts : ['A', 'B', 'C', 'D']
  }
  return []
})

watch(
  () => [props.modelValue, curItem.value?.id] as const,
  () => {
    manualAns.value = curItem.value?.answer_raw || ''
  },
  { immediate: true },
)

function slotLabel(slot: string): string {
  if (slot === 'primary') return '主解模型'
  const m = slot.match(/^reviewer_(\d+)$/)
  return m ? `复核模型 ${m[1]}` : slot
}

function stepConflict(delta: number): void {
  if (!props.conflictItems.length) return
  const next = (curIdx.value + delta + props.conflictItems.length) % props.conflictItems.length
  emit('update:activeItemId', props.conflictItems[next].id)
}

function pickQuickManual(lbl: string): void {
  const qt = (curItem.value?.qtype || '').toUpperCase()
  if (qt === 'MULTIPLE_CHOICE') {
    const set = new Set((manualAns.value || '').toUpperCase().replace(/[^A-H]/g, '').split(''))
    if (set.has(lbl)) set.delete(lbl)
    else set.add(lbl)
    manualAns.value = Array.from(set).sort().join('')
  } else {
    manualAns.value = lbl
  }
}

async function submitAction(
  action: 'use_model' | 'keep_existing' | 'manual',
  modelIndex?: number,
): Promise<void> {
  if (!curItem.value || acting.value) return
  if (action === 'manual' && !manualAns.value.trim()) {
    ElMessage.warning('请先输入或点选最终答案')
    return
  }
  acting.value = true
  try {
    const nextCandidate = props.conflictItems[curIdx.value + 1] ?? props.conflictItems[curIdx.value - 1] ?? null
    const res = await I.adoptSolveChoice(curItem.value.id, {
      action,
      model_index: modelIndex,
      answer_raw: action === 'manual' ? manualAns.value.trim() : undefined,
    })
    ElMessage.success(
      action === 'keep_existing'
        ? '已保留原答案'
        : action === 'manual'
          ? '已保存手动答案'
          : '已采纳所选模型答案与解析',
    )
    emit('resolved', res.item)
    if (nextCandidate && props.conflictItems.length > 1) {
      emit('update:activeItemId', nextCandidate.id)
    } else {
      emit('update:modelValue', false)
    }
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '操作失败')
  } finally {
    acting.value = false
  }
}
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    width="1040px"
    top="5vh"
    destroy-on-close
    class="ard-dialog"
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
  >
    <template #header>
      <div class="ard-head">
        <div class="ard-head-left">
          <span class="ard-title">多 AI 分歧核对</span>
          <span v-if="curItem" class="ard-badge">第 {{ curItem.seq }} 题</span>
          <span v-if="conflictItems.length" class="ard-progress">
            {{ curIdx + 1 }} / {{ conflictItems.length }}
          </span>
        </div>
        <div v-if="conflictItems.length > 1" class="ard-nav">
          <el-button size="small" @click="stepConflict(-1)">上一题</el-button>
          <el-button size="small" @click="stepConflict(1)">下一题</el-button>
        </div>
      </div>
    </template>

    <div v-if="curItem" class="ard-body">
      <div class="ard-stem-card">
        <div class="ard-stem-text">
          <MathText :source="curItem.stem_text || ''" />
        </div>
        <div v-if="stemFigUrls.length" class="ard-figs">
          <el-image
            v-for="(u, i) in stemFigUrls"
            :key="i"
            :src="u"
            :preview-src-list="stemFigUrls"
            fit="contain"
            class="ard-fig"
          />
        </div>
        <div v-if="curItem.options?.length" class="ard-opts">
          <div v-for="opt in curItem.options" :key="opt.label" class="ard-opt">
            <span class="ard-opt-lbl">{{ opt.label }}.</span>
            <MathText :source="opt.content_text || '（见配图）'" />
          </div>
        </div>
      </div>

      <div
        v-if="curItem.ai_review?.models?.length"
        class="ard-cols"
        :style="{ gridTemplateColumns: `repeat(${Math.min(curItem.ai_review.models.length, 3)}, minmax(0, 1fr))` }"
      >
        <div
          v-for="(m, idx) in curItem.ai_review.models"
          :key="`${m.slot}-${idx}`"
          class="ard-col"
          :class="{ 'is-failed': !m.ok }"
        >
          <div class="ard-col-head">
            <div class="ard-col-meta">
              <span class="ard-slot">{{ slotLabel(m.slot) }}</span>
              <span class="ard-model-name">{{ m.model }}</span>
            </div>
            <span v-if="m.ok" class="ard-conf">{{ Math.round((m.confidence || 0) * 100) }}%</span>
          </div>

          <div v-if="m.ok" class="ard-ans-bar">
            <span>答案：</span>
            <strong class="ard-ans-val">{{ m.answer || '空' }}</strong>
            <span v-if="m.self_inconsistent && m.claimed_answer" class="ard-inconsistent">
              解析结论为 {{ m.claimed_answer }}
            </span>
          </div>
          <div v-else class="ard-err">调用失败：{{ m.error }}</div>

          <div v-if="m.ok" class="ard-exp">
            <MathText :source="m.explanation || '（无解析）'" />
          </div>

          <div class="ard-col-foot">
            <el-button
              v-if="m.ok && m.answer"
              type="primary"
              size="small"
              :loading="acting"
              @click="submitAction('use_model', idx)"
            >
              采用此答案与解析
            </el-button>
          </div>
        </div>
      </div>

      <div class="ard-manual">
        <span class="ard-manual-lbl">手动指定答案</span>
        <div v-if="quickChoices.length" class="ard-quick-btns">
          <button
            v-for="ch in quickChoices"
            :key="ch"
            type="button"
            class="ard-qbtn"
            :class="{ 'is-picked': (manualAns || '').toUpperCase().includes(ch.toUpperCase()) }"
            @click="pickQuickManual(ch)"
          >
            {{ ch }}
          </button>
        </div>
        <el-input
          v-else
          v-model="manualAns"
          size="small"
          placeholder="输入最终答案…"
          style="width: 240px"
        />
        <el-button
          size="small"
          type="primary"
          plain
          :loading="acting"
          @click="submitAction('manual')"
        >
          确认手动答案
        </el-button>
        <el-button
          v-if="curItem.ai_review?.existing_answer"
          size="small"
          :loading="acting"
          @click="submitAction('keep_existing')"
        >
          保留原答案（{{ curItem.ai_review.existing_answer }}）
        </el-button>
      </div>
    </div>
    <el-empty v-else description="当前批次暂无 AI 分歧题目" />
  </el-dialog>
</template>

<style scoped>
.ard-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-right: 24px;
}

.ard-head-left {
  display: flex;
  align-items: center;
  gap: 10px;
}

.ard-title {
  font-size: 16px;
  font-weight: 600;
  color: var(--zf-text-primary);
}

.ard-badge {
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--zf-danger-bg);
  color: var(--zf-danger);
  font-size: 12px;
  font-weight: 600;
}

.ard-progress {
  font-size: 12px;
  color: var(--zf-text-secondary);
}

.ard-nav {
  display: flex;
  gap: 6px;
}

.ard-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.ard-stem-card {
  padding: 12px 14px;
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-subtle);
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.ard-stem-text {
  font-size: 14px;
  line-height: 1.65;
  color: var(--zf-text-primary);
}

.ard-figs {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
}

.ard-fig {
  max-height: 130px;
  max-width: 240px;
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-sm);
  background: #fff;
}

.ard-opts {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 6px 16px;
  font-size: 13px;
}

.ard-opt {
  display: flex;
  gap: 6px;
  align-items: baseline;
}

.ard-opt-lbl {
  font-weight: 600;
  color: var(--zf-text-secondary);
}

.ard-cols {
  display: grid;
  gap: 12px;
}

.ard-col {
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-surface);
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.ard-col.is-failed {
  border-color: var(--zf-danger-border);
  background: var(--zf-danger-bg);
}

.ard-col-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.ard-col-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.ard-slot {
  font-size: 12px;
  font-weight: 600;
  padding: 2px 6px;
  border-radius: 4px;
  background: var(--zf-brand-bg);
  color: var(--zf-brand);
  white-space: nowrap;
}

.ard-model-name {
  font-size: 12px;
  color: var(--zf-text-secondary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ard-conf {
  font-size: 12px;
  color: var(--zf-text-tertiary);
}

.ard-ans-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  border-radius: var(--zf-radius-sm);
  background: var(--zf-bg-subtle);
  font-size: 13px;
}

.ard-ans-val {
  font-size: 15px;
  color: var(--zf-brand);
}

.ard-inconsistent {
  margin-left: auto;
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--zf-danger-bg);
  color: var(--zf-danger);
  font-size: 12px;
}

.ard-err {
  font-size: 12px;
  color: var(--zf-danger);
}

.ard-exp {
  flex: 1;
  max-height: 240px;
  overflow-y: auto;
  font-size: 13px;
  line-height: 1.65;
  color: var(--zf-text-primary);
  padding: 6px 8px;
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-sm);
}

.ard-col-foot {
  display: flex;
  justify-content: flex-end;
}

.ard-manual {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  padding-top: 8px;
  border-top: 1px solid var(--zf-border);
}

.ard-manual-lbl {
  font-size: 13px;
  font-weight: 600;
  color: var(--zf-text-primary);
}

.ard-quick-btns {
  display: flex;
  gap: 6px;
}

.ard-qbtn {
  min-width: 34px;
  height: 28px;
  padding: 0 10px;
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-sm);
  background: var(--zf-bg-surface);
  color: var(--zf-text-primary);
  font-weight: 600;
  cursor: pointer;
}

.ard-qbtn.is-picked {
  border-color: var(--zf-brand);
  background: var(--zf-brand);
  color: #fff;
}
</style>
