<script setup lang="ts">
/**
 * 桌椅排列设置。
 *
 * ★★ 这里的核心不是「选几个数字」，而是**约束摆在选项上，不藏在报错里**：
 *    每张桌型卡直接写「每桌 3 人 · 最多 4 组课桌」，
 *    老师点之前就知道为什么不能是 6 组。
 *
 * ★★ 容量口径**实时**给：`5 排 × 4 桌 × 2 人 ＋ 两侧 4 ＝ 44 座 ·
 *    在册 42 · 余 2 · 够坐`。参数一改这行就变，不等主画布重绘 ——
 *    「先改完再发现不够坐」是这套界面里最贵的一次白做。
 *
 * ★ 改排布会**作废旧座位**，对话框必须把数字说清（不静默）。
 */
import { computed, ref, watch } from 'vue'
import type { SeatLayout } from '@/api/org'

const props = defineProps<{
  modelValue: boolean
  layout: SeatLayout
  activeCount: number
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'confirm', layout: SeatLayout): void
}>()

/** 与后端 `DESK_MAX_GROUPS` 必须一致（脚本 A16 比对源码常量）。 */
const DESK_MAX_GROUPS: Record<number, number> = { 1: 12, 2: 6, 3: 4 }
const SIDE_MAX = 2
const MAX_ROWS = 12

const PER_TITLE: Record<number, string> = {
  1: '单人桌', 2: '双人同桌', 3: '三人一排',
}

const draft = ref<SeatLayout>({ ...props.layout, side: { ...props.layout.side } })

watch(() => props.modelValue, (open) => {
  if (open) draft.value = { ...props.layout, side: { ...props.layout.side } }
})

const maxGroups = computed(() => DESK_MAX_GROUPS[draft.value.per] ?? 6)
const lanes = computed(() => draft.value.groups * draft.value.per)
const capacity = computed(
  () => draft.value.rows * draft.value.groups * draft.value.per
    + draft.value.side.l + draft.value.side.r)

const gap = computed(() => capacity.value - props.activeCount)
const verdict = computed(() => {
  if (gap.value > 0) return `余 ${gap.value} 个空位`
  if (gap.value === 0) return '刚好坐满'
  return `差 ${-gap.value} 个座位 · ${-gap.value} 人将无座`
})

/** 改桌型/排数会让**超出新容量的座位**被清空，保存前就要说出来。 */
const hasSeated = computed(() => props.activeCount > 0)

function pickPer(per: number): void {
  const next = Math.min(draft.value.groups, DESK_MAX_GROUPS[per] ?? 1)
  draft.value = { ...draft.value, per, groups: next }
}

function bump(key: 'rows' | 'groups' | 'l' | 'r', delta: number): void {
  const d = draft.value
  if (key === 'rows') {
    d.rows = Math.min(MAX_ROWS, Math.max(1, d.rows + delta))
  } else if (key === 'groups') {
    d.groups = Math.min(maxGroups.value, Math.max(1, d.groups + delta))
  } else {
    d.side[key] = Math.min(SIDE_MAX, Math.max(0, d.side[key] + delta))
  }
  draft.value = { ...d, side: { ...d.side } }
}

function confirm(): void {
  emit('confirm', { ...draft.value, side: { ...draft.value.side } })
  emit('update:modelValue', false)
}
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    title="桌椅排列"
    width="560px"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <div class="ly">
      <!-- ══ 桌型 ══ -->
      <div class="ly__label">每张桌坐几人</div>
      <div class="ly__pers">
        <button
          v-for="per in [1, 2, 3]" :key="per"
          type="button"
          class="ly__per"
          :class="{ 'ly__per--on': draft.per === per }"
          :aria-pressed="draft.per === per"
          @click="pickPer(per)"
        >
          <b>{{ PER_TITLE[per] }}</b>
          <span class="zf-dim">
            每桌 {{ per }} 人 · 最多 {{ DESK_MAX_GROUPS[per] }} 组课桌
          </span>
          <span class="ly__mini" :aria-hidden="true">
            <i v-for="i in per" :key="i" />
          </span>
        </button>
      </div>

      <!-- ══ 参数 ══ -->
      <div class="ly__grid">
        <div class="ly__row">
          <span>排数</span>
          <div class="ly__step">
            <el-button size="small" :disabled="draft.rows <= 1" @click="bump('rows', -1)">−</el-button>
            <b>{{ draft.rows }}</b>
            <el-button size="small" :disabled="draft.rows >= MAX_ROWS" @click="bump('rows', 1)">+</el-button>
          </div>
        </div>
        <div class="ly__row">
          <span>每组桌数（横排）</span>
          <div class="ly__step">
            <el-button size="small" :disabled="draft.groups <= 1" @click="bump('groups', -1)">−</el-button>
            <b>{{ draft.groups }}</b>
            <el-button size="small" :disabled="draft.groups >= maxGroups" @click="bump('groups', 1)">+</el-button>
          </div>
        </div>
        <div class="ly__row">
          <span>讲台左侧</span>
          <div class="ly__step">
            <el-button size="small" :disabled="draft.side.l <= 0" @click="bump('l', -1)">−</el-button>
            <b>{{ draft.side.l }}</b>
            <el-button size="small" :disabled="draft.side.l >= SIDE_MAX" @click="bump('l', 1)">+</el-button>
          </div>
        </div>
        <div class="ly__row">
          <span>讲台右侧</span>
          <div class="ly__step">
            <el-button size="small" :disabled="draft.side.r <= 0" @click="bump('r', -1)">−</el-button>
            <b>{{ draft.side.r }}</b>
            <el-button size="small" :disabled="draft.side.r >= SIDE_MAX" @click="bump('r', 1)">+</el-button>
          </div>
        </div>
      </div>

      <!-- ══ 入座顺序 ══ -->
      <div class="ly__label">一键排座时的顺序</div>
      <el-radio-group v-model="draft.order" size="small">
        <el-radio-button label="row">横排往后（一排填满再下一排）</el-radio-button>
        <el-radio-button label="col">一组到底（再换下一组）</el-radio-button>
      </el-radio-group>

      <!-- ══ 容量实时口径 ══ -->
      <div class="ly__cap">
        <b>{{ draft.rows }} 排 × {{ draft.groups }} 桌 × {{ draft.per }} 人
          ＋ 讲台两侧 {{ draft.side.l + draft.side.r }}</b>
        ＝ <b>{{ capacity }}</b> 座 · 在册 <b>{{ activeCount }}</b> ·
        <span :class="gap < 0 ? 'ly__bad' : 'ly__ok'">{{ verdict }}</span>
        <span class="zf-dim">（{{ lanes }} 列）</span>
      </div>

      <el-alert
        v-if="hasSeated"
        type="warning"
        show-icon
        :closable="false"
      >
        <template #title>
          改桌型或排数后，<b>超出新容量的座位会回到「未排座」</b>，
          不会自动替你安排人。
        </template>
      </el-alert>
    </div>

    <template #footer>
      <el-button @click="emit('update:modelValue', false)">取消</el-button>
      <el-button type="primary" @click="confirm">应用并保存</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.ly { display: flex; flex-direction: column; gap: var(--zf-space-3); }
.ly__label { font-size: var(--zf-text-sm); color: var(--zf-text-secondary); }

.ly__pers { display: grid; grid-template-columns: repeat(3, 1fr); gap: var(--zf-space-2); }

.ly__per {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  padding: var(--zf-space-3);
  text-align: left;
  font-size: var(--zf-text-sm);
  color: var(--zf-text-primary);
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  cursor: pointer;
}

.ly__per--on {
  border-color: var(--zf-brand);
  background: var(--zf-brand-subtle);
}

.ly__mini { display: flex; gap: 2px; margin-top: 4px; }
.ly__mini i {
  width: 14px; height: 10px;
  background: var(--zf-bg-subtle);
  border: 1px solid var(--zf-border);
  border-radius: 2px;
}

.ly__grid { display: grid; grid-template-columns: 1fr 1fr; gap: var(--zf-space-2) var(--zf-space-4); }

.ly__row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-2);
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
}

.ly__step { display: flex; align-items: center; gap: var(--zf-space-2); }
.ly__step b { min-width: 18px; text-align: center; font-variant-numeric: tabular-nums; }

.ly__cap {
  padding: var(--zf-space-3);
  font-size: var(--zf-text-sm);
  background: var(--zf-bg-subtle);
  border-radius: var(--zf-radius-md);
}

.ly__ok { color: var(--zf-success); }
.ly__bad { color: var(--zf-danger); font-weight: var(--zf-weight-semibold); }
</style>
