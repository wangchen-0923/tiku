<script setup lang="ts">
/**
 * 选图族（F3：一道题的四个选项都是图）。
 *
 * ★★ 只列**够 1 正 3 错的族**（`listFamilyCandidates`）。
 *   半成品族不出现在这里，是后端刻意的：让老师选完 4 个槽位再被拒，
 *   比一开始看不见糟得多。
 *
 * ★ 不显示每个族的缩略图：候选接口只返回计数（一次查完整页，不 N+1）。
 *   为了 4 张缩略图去逐个拉详情，一屏 20 个族就是 20 次请求，
 *   而老师选族的依据是「形体 + 视图」，名字里已经写清楚了。
 */
import { computed, ref, watch } from 'vue'

import * as F from '@/api/figure'
import type { FamilyCandidate } from '@/api/figure'
import { ApiError } from '@/api/http'
import { VIEW_KIND_LABEL } from '@/constants/figure'

const props = defineProps<{
  modelValue: boolean
  /** 只在某门课里找 */
  courseId: number | undefined
}>()
const emit = defineEmits<{
  'update:modelValue': [v: boolean]
  picked: [payload: { familyId: number; arrangement: 'FIXED' | 'SHUFFLE' }]
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

const rows = ref<FamilyCandidate[]>([])
const loading = ref(false)
const error = ref('')
const chosen = ref<number | null>(null)
const arrangement = ref<'FIXED' | 'SHUFFLE'>('SHUFFLE')

function errMsg(e: unknown): string {
  if (e instanceof ApiError) return e.message
  return e instanceof Error ? e.message : '请求失败'
}

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    rows.value = await F.listFamilyCandidates({
      course_id: props.courseId || undefined,
    })
  } catch (e) {
    error.value = errMsg(e)
  } finally {
    loading.value = false
  }
}

watch(
  () => props.modelValue,
  (open) => {
    if (!open) return
    chosen.value = null
    arrangement.value = 'SHUFFLE'
    void load()
  },
  { immediate: true },
)

function confirm(): void {
  if (!chosen.value) return
  emit('picked', { familyId: chosen.value, arrangement: arrangement.value })
  visible.value = false
}
</script>

<template>
  <el-dialog v-model="visible" title="从图族生成选项" width="600px" destroy-on-close>
    <div class="fpk">
      <el-alert
        v-if="error"
        type="error"
        :closable="false"
        show-icon
        :title="error"
      />

      <div v-loading="loading" class="fpk__list">
        <button
          v-for="f in rows"
          :key="f.id"
          type="button"
          class="fpk__item"
          :class="{ 'is-on': chosen === f.id }"
          @click="chosen = f.id"
        >
          <span class="fpk__name">{{ f.name }}</span>
          <span class="fpk__meta">
            {{ VIEW_KIND_LABEL[f.view_kind] ?? f.view_kind }}
            <template v-if="f.subject_shape"> · {{ f.subject_shape }}</template>
          </span>
          <span class="fpk__n">
            {{ f.n_correct }} 正 {{ f.n_distractor }} 错
          </span>
        </button>

        <p v-if="!loading && !rows.length" class="fpk__empty">
          还没有可用的图族。到
          <RouterLink :to="{ name: 'FigureLibrary' }" @click="visible = false">
            图库 › 图族
          </RouterLink>
          里凑齐 1 张正确画法 + 3 张干扰画法。
        </p>
      </div>
    </div>

    <template #footer>
      <div class="fpk__foot">
        <el-radio-group v-model="arrangement" size="small">
          <el-radio-button value="SHUFFLE">随机排列</el-radio-button>
          <el-radio-button value="FIXED">固定 A 为正确</el-radio-button>
        </el-radio-group>
        <div class="fpk__spacer" />
        <el-button @click="visible = false">取消</el-button>
        <el-button type="primary" :disabled="!chosen" @click="confirm">
          用它生成选项
        </el-button>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.fpk {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-3);
}

.fpk__list {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-1);
  max-height: 420px;
  overflow-y: auto;
  min-height: 100px;
}

.fpk__item {
  display: flex;
  gap: var(--zf-space-3);
  align-items: center;
  padding: var(--zf-space-2) var(--zf-space-3);
  text-align: left;
  cursor: pointer;
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-sm);
}

.fpk__item:hover {
  border-color: var(--zf-brand-border);
}

.fpk__item.is-on {
  background: var(--zf-brand-subtle);
  border-color: var(--zf-brand);
}

.fpk__name {
  flex: 1;
  overflow: hidden;
  font-size: 13px;
  color: var(--zf-text-primary);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.fpk__meta {
  font-size: 12px;
  color: var(--zf-text-tertiary);
}

.fpk__n {
  font-size: 12px;
  color: var(--zf-success);
}

.fpk__empty {
  margin: 0;
  padding: var(--zf-space-6) var(--zf-space-2);
  font-size: 13px;
  line-height: 1.7;
  color: var(--zf-text-tertiary);
  text-align: center;
}

.fpk__foot {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
}

.fpk__spacer {
  flex: 1;
}
</style>
