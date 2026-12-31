<script setup lang="ts">
/**
 * 图库 · 选图弹窗（给图族加成员时挑底图）。
 *
 * ★★ 默认**按族的视图过滤**，并优先显示同形体的图：
 *   族的一致性要求「同视图 + 同形体」，把整库的图摊开让老师自己挑，
 *   选中不合规的那张时后端会 400 拒绝——老师只会觉得「这系统不让我加图」。
 *   与其让他选完被拒，不如一开始就把不合规的**放到另一个分组**里，
 *   并说明「选了会被拒」。
 *
 * ★ 不做「模糊匹配形体」：`subject_shape` 是自由文本（「简单支架」 vs
 *   「支架」），模糊匹配会把不同形体的图算成一组，而这正是族最怕的事。
 *   只做**完全相等**与**留空**两种。
 */
import { computed, ref, watch } from 'vue'

import * as F from '@/api/figure'
import type { FigureAsset } from '@/api/figure'
import { ApiError } from '@/api/http'
import FigureImage from '@/components/FigureImage.vue'
import { FIGURE_TYPE_LABEL, FIGURE_TYPE_OPTIONS, VIEW_KIND_LABEL } from '@/constants/figure'

const props = defineProps<{
  modelValue: boolean
  courseId: number | undefined
  /** single=单选选图（建题/补图）；multiple=多选加入图族（默认） */
  mode?: 'single' | 'multiple'
  /** 弹窗标题 */
  title?: string
  /** 族的视图：同视图的图排在前面 */
  viewKind?: string
  /** 族的形体：同形体的图才真正合规 */
  subjectShape?: string
  /** 已经在族里的图（不再列出） */
  excludeIds?: number[]
}>()
const emit = defineEmits<{
  'update:modelValue': [v: boolean]
  picked: [assets: FigureAsset[]]
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

const isSingle = computed(() => props.mode === 'single')
const dialogTitle = computed(() => props.title ?? (isSingle.value ? '从图库选图' : '加入图族'))

const keyword = ref('')
const figureType = ref('')
const rows = ref<FigureAsset[]>([])
const loading = ref(false)
const error = ref('')
const selected = ref<number[]>([])

function errMsg(e: unknown): string {
  if (e instanceof ApiError) return e.message
  return e instanceof Error ? e.message : '请求失败'
}

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const res = await F.listFigures({
      course_id: props.courseId || undefined,
      q: keyword.value.trim() || undefined,
      figure_type: figureType.value || undefined,
      view_kind: props.viewKind || undefined,
      page_size: 60,
    })
    const skip = new Set(props.excludeIds ?? [])
    rows.value = res.items.filter((a) => !skip.has(a.id))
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
    keyword.value = ''
    figureType.value = ''
    selected.value = []
    void load()
  },
  { immediate: true },
)

/** 该族形体未标注时不做形体判断（与后端 `assert_compatible` 一致） */
const needShape = computed(() => Boolean(props.subjectShape?.trim()))

function isShapeMatch(a: FigureAsset): boolean {
  if (!needShape.value) return true
  return a.subject_shape.trim() === props.subjectShape?.trim()
}

function toggle(a: FigureAsset): void {
  if (isSingle.value) {
    selected.value = selected.value[0] === a.id ? [] : [a.id]
    return
  }
  const i = selected.value.indexOf(a.id)
  if (i >= 0) selected.value.splice(i, 1)
  else selected.value.push(a.id)
}

function onDblClick(a: FigureAsset): void {
  if (!isSingle.value) return
  emit('picked', [a])
  visible.value = false
}

function confirm(): void {
  const picked = rows.value.filter((a) => selected.value.includes(a.id))
  if (!picked.length) {
    visible.value = false
    return
  }
  emit('picked', picked)
  visible.value = false
}

const selectedShapeMismatch = computed(() =>
  rows.value.some((a) => selected.value.includes(a.id) && !isShapeMatch(a)),
)
</script>

<template>
  <el-dialog v-model="visible" :title="dialogTitle" width="760px" destroy-on-close>
    <div class="pk">
      <div class="pk__bar">
        <el-input
          v-model="keyword"
          placeholder="搜图名"
          clearable
          style="width: 200px"
          @keyup.enter="load"
          @clear="load"
        />
        <el-select
          v-model="figureType"
          placeholder="图形类型"
          clearable
          style="width: 136px"
          @change="load"
        >
          <el-option
            v-for="o in FIGURE_TYPE_OPTIONS"
            :key="o.value"
            :label="o.label"
            :value="o.value"
          />
        </el-select>
        <span v-if="viewKind" class="zf-dim pk__scope">
          只显示「{{ VIEW_KIND_LABEL[viewKind] ?? viewKind }}」视图的图
        </span>
        <div class="pk__spacer" />
        <span v-if="!isSingle" class="zf-dim">已选 {{ selected.length }}</span>
      </div>

      <el-alert
        v-if="error"
        type="error"
        :closable="false"
        show-icon
        :title="error"
      />

      <el-alert
        v-if="selectedShapeMismatch"
        type="warning"
        :closable="false"
        show-icon
        title="选中的图里有形体与族不一致的，加入时会被拒绝"
      >
        族的形体是「{{ subjectShape }}」。形体不同的图不能互为选项 ——
        放在一起，四个选项里会有不止一个正确答案。
      </el-alert>

      <div v-loading="loading" class="pk__grid">
        <button
          v-for="a in rows"
          :key="a.id"
          type="button"
          class="pkcard"
          :class="{
            'is-on': selected.includes(a.id),
            'is-warn': !isShapeMatch(a),
          }"
          @click="toggle(a)"
          @dblclick="onDblClick(a)"
        >
          <FigureImage
            :asset-id="a.asset_id"
            :width="a.width"
            :height="a.height"
            :alt="a.title"
          />
          <span class="pkcard__t" :title="a.title">{{ a.title }}</span>
          <span class="pkcard__m">
            {{ FIGURE_TYPE_LABEL[a.figure_type] ?? a.figure_type }}
            <template v-if="a.subject_shape"> · {{ a.subject_shape }}</template>
          </span>
          <span v-if="a.family" class="pkcard__f">已在别的族</span>
        </button>
      </div>

      <p v-if="!loading && !rows.length" class="pk__empty">
        图库暂无可用图片
      </p>
    </div>

    <template #footer>
      <el-button @click="visible = false">取消</el-button>
      <el-button type="primary" :disabled="!selected.length" @click="confirm">
        {{ isSingle ? '选用' : `加入（${selected.length}）` }}
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.pk {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-3);
}

.pk__bar {
  display: flex;
  gap: var(--zf-space-2);
  align-items: center;
}

.pk__scope {
  font-size: 12px;
}

.pk__spacer {
  flex: 1;
}

.pk__grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(132px, 1fr));
  gap: var(--zf-space-2);
  max-height: 420px;
  overflow-y: auto;
  min-height: 120px;
}

.pkcard {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: var(--zf-space-2);
  text-align: left;
  cursor: pointer;
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
}

.pkcard:hover {
  border-color: var(--zf-brand-border);
}

.pkcard.is-on {
  border-color: var(--zf-brand);
  box-shadow: 0 0 0 1px var(--zf-brand) inset;
}

.pkcard.is-warn {
  opacity: 0.6;
}

.pkcard__t {
  overflow: hidden;
  font-size: 12px;
  color: var(--zf-text-primary);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.pkcard__m {
  font-size: 11px;
  color: var(--zf-text-tertiary);
}

.pkcard__f {
  font-size: 11px;
  color: var(--zf-warning);
}

.pk__empty {
  margin: 0;
  font-size: 13px;
  color: var(--zf-text-tertiary);
  text-align: center;
}
</style>
