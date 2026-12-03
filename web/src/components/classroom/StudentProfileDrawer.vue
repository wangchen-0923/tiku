<script setup lang="ts">
/**
 * 学生档案抽屉 —— 「这个学生是谁、坐在哪、学得怎么样」。
 *
 * ★★ 刻意**不加遮罩**（`:modal="false"` + `:lock-scroll="false"`）：
 *
 *    这个抽屉的高频用法是「连着看几个人」——「这排第三个人是谁、
 *    旁边那个呢」。带遮罩时每看一个人都要先关掉，而座位表恰恰是
 *    看档案时要对照的那张图。不加遮罩还能**直接点下一个座位切换**。
 *
 * ★ 关闭：右上角没有 header，所以底部必须有「关闭」按钮 + Esc。
 *
 * ★★ 三处「不静默」：
 *
 *   ① **两种「没有数据」必须分开说**：
 *        未绑账号   → 作答数据根本关联不上（是配置问题）
 *        绑了没作答 → 考过但样本不够（是教学进度问题）
 *      都写「数据不足」，老师会去补练一个可能根本没教的点。
 *   ② **推算的座位要标注**：`seat_key` 有值不等于「老师排的」，
 *      可能是按座号/学号推出来的。
 *   ③ **不显示名次、积分、进退箭头**：`rank_in_class` 只存不默认展示，
 *      这是既定的业务口径，档案页最容易把它加回来。
 */
import { computed } from 'vue'

import type { RosterRow } from '@/api/org'
import type { StudentTaskMastery } from '@/api/analytics'
import {
  TONE_LABEL, pct, toneByValue, toneColor, toneTint, type SeatTone,
} from '@/utils/masteryTone'

const props = withDefaults(defineProps<{
  modelValue: boolean
  row: RosterRow | null
  classroomName: string
  /** 该生平均掌握度（已按置信度过滤；`null` = 数据不足） */
  mastery: number | null
  tone: SeatTone
  weakNodes: Array<{ name: string; avg: number; samples: number }>
  canManage: boolean
  /**
   * 各任务的掌握度（懒加载：抽屉打开时另发一次请求）。
   * 空数组 = 还没到 / 这个学生没有任何作答。
   */
  tasks?: StudentTaskMastery[]
  /** 与后端 `overview.min_confidence` 同源，不要写死 0.5 */
  minConfidence?: number
}>(), { tasks: () => [], minConfidence: 0.5 })

const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'edit', row: RosterRow): void
}>()

const open = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

/** 样本足够的任务数 —— 与 `avg_mastery` 同源（都要求任务级置信度过阈） */
const taskStats = computed(() => {
  const all = props.tasks
  const min = props.minConfidence
  const ok = all.filter((t) => t.mastery != null && t.confidence >= min).length
  return { total: all.length, ok }
})

const displayName = computed(
  () => props.row?.display_name || props.row?.name || '')

/** 没有数据的两种原因 —— 必须分开，否则老师会去补练一个没教过的点。
 *
 *  ★★ 判「有没有账号」只能看 `is_bound`，**不能看 `student_id` 是否为空**：
 *    发布任务时会给每个学号建一条**学生身份行**，`student_id` 建好后就永远非空，
 *    拿它判会把全班都说成「已绑定」。后端 `ClassroomStudentSerializer.get_is_bound()`
 *    用的是「有没有可用登录凭据」，前端跟着它走。
 *    （当初就是写成 `student_id == null`，于是未绑账号的学生被告知「还没有达到
 *    置信度的作答数据，发布一次作业并完成批改后就会出现」—— 而发布作业也永远不会
 *    出现，因为没账号的人认不出来。这条静默错误不报任何异常。）
 */
const emptyReason = computed(() => {
  if (!props.row) return ''
  if (props.row.is_bound === false) {
    return '这名学生还没有系统账号，作答数据关联不上。先给学生开通账号，'
      + '批改后的掌握度才会出现在这里。'
  }
  return '还没有达到置信度的作答数据。发布一次作业并完成批改后，这里会出现掌握度与薄弱知识点。'
})

const toneText = computed(() => TONE_LABEL[String(props.tone)] ?? '')
</script>

<template>
  <el-drawer
    v-model="open" size="min(420px, 92vw)" :with-header="false"
    :modal="false" :lock-scroll="false"
    modal-class="pf-modal"
    class="pf"
  >
    <div v-if="row" class="pf__wrap">
      <header class="pf__head">
        <div>
          <h2 class="pf__name">{{ displayName }}</h2>
          <p class="pf__sub">
            学号 {{ row.student_no }}
            <span class="pf__dot">·</span>
            座号 {{ row.seat_no || '未填' }}
            <span class="pf__dot">·</span>
            {{ classroomName }}
          </p>
        </div>
        <div class="pf__head-actions">
          <el-tag
            size="small" :type="row.is_bound ? 'success' : 'info'"
            effect="plain"
          >
            {{ row.is_bound ? '已绑账号' : '未绑账号' }}
          </el-tag>
          <el-button
            text
            circle
            aria-label="关闭学生档案"
            title="关闭"
            @click="open = false"
          >
            ×
          </el-button>
        </div>
      </header>

      <div class="pf__seat">
        <span class="pf__k">座位</span>
        <template v-if="row.seat_key">
          <b class="pf__seat-key">{{ row.seat_key }}</b>
          <span class="zf-dim">系统按桌椅排布算出的坐标</span>
        </template>
        <template v-else>
          <span class="zf-dim">还没排座 —— 到「概览」的座位表里拖一个位置</span>
        </template>
      </div>

      <section class="pf__card">
        <div class="pf__card-head">
          <h3>掌握度</h3>
          <span v-if="mastery != null" class="zf-dim">
            任务级均值 · 只计样本足够的任务
          </span>
        </div>
        <div v-if="mastery != null" class="pf__mastery">
          <div
            class="pf__num" :style="{ color: toneColor(tone) }"
          >
            {{ pct(mastery) }}
          </div>
          <div class="pf__meter">
            <span
              class="pf__badge"
              :style="{ background: toneTint(tone), color: toneColor(tone) }"
            >
              {{ toneText }}
            </span>
            <div class="pf__bar">
              <i :style="{ width: pct(mastery), background: toneColor(tone) }" />
            </div>
          </div>
        </div>
        <p v-else class="pf__empty">{{ emptyReason }}</p>
      </section>

      <!-- ★ 任务级视图：一次考试只覆盖 1–2 个任务，按任务的「样本够/不够」
           比按知识点的置信度更能说明「哪一块还没测过」。 -->
      <section v-if="tasks.length" class="pf__card">
        <div class="pf__card-head">
          <h3>各任务掌握度</h3>
          <span class="zf-dim">
            {{ taskStats.ok }}/{{ taskStats.total }} 个任务样本足够
          </span>
        </div>
        <div class="pf__tasks">
          <div
            v-for="t in tasks" :key="t.task_id ?? 'none'" class="pf__task-row"
            :title="`${t.chapter_name} · ${t.task_name}`"
          >
            <span class="pf__task-name">
              <!-- ★ 前缀任务号：本节的任务名普遍以「识别数控加工用工具…」
                   开头，截断后前几行长得一模一样，不加序号分不出是哪一条 -->
              <b class="pf__task-seq">{{ t.task_seq }}</b>{{ t.task_name }}
            </span>
            <template v-if="t.mastery != null && t.confidence >= minConfidence">
              <span class="pf__task-bar">
                <i :style="{
                  width: pct(t.mastery),
                  background: toneColor(toneByValue(t.mastery)),
                }" />
              </span>
              <b class="pf__task-pct">{{ pct(t.mastery) }}</b>
            </template>
            <span v-else class="pf__task-na">样本不足</span>
          </div>
        </div>
      </section>

      <!-- ★ 没数据时**不渲染这一块**：上面那段说明已经把「为什么没有」
           说清了，再写一遍就是同一句话在同一屏出现两次 —— 而这恰好是
           本轮要清理的那类重复。 -->
      <section v-if="mastery != null" class="pf__card">
        <div class="pf__card-head">
          <h3>薄弱知识点</h3>
          <span v-if="weakNodes.length" class="zf-dim">
            低于 60% 的排前面
          </span>
        </div>
        <div v-if="weakNodes.length" class="pf__weak">
          <div v-for="n in weakNodes" :key="n.name" class="pf__weak-row">
            <span class="pf__weak-name">{{ n.name }}</span>
            <span class="pf__weak-bar">
              <i :style="{ width: pct(n.avg), background: toneColor(tone) }" />
            </span>
            <b class="pf__weak-pct">{{ pct(n.avg) }}</b>
            <span class="zf-dim">{{ n.samples }} 题</span>
          </div>
        </div>
        <p v-else class="pf__empty">没有低于 60% 的知识点。</p>
      </section>

      <footer class="pf__acts">
        <el-button
          v-if="canManage" type="primary" plain size="small"
          @click="emit('edit', row)"
        >
          编辑名册信息
        </el-button>
        <el-button size="small" @click="open = false">关闭</el-button>
      </footer>
    </div>
  </el-drawer>
</template>

<style>
/**
 * ★★ 非 scoped，必须单独一块。
 *
 * `:modal="false"` 只是**不画背景**，Element Plus 依然渲染那层
 * `<div class="el-overlay is-drawer">` —— 它是 `fixed; inset: 0`，
 * 于是整张座位表都点不动（判据 U19「抽屉开着时点下一个座位」第一次
 * 就是卡在这里，报的错是 "…intercepts pointer events"）。
 *
 * `.pf-modal` 挂在那个 overlay 上，而它在 body 下，scoped 的
 * `data-v-*` 属性选择器够不到 —— 所以这段不能放进 <style scoped>。
 */
.pf-modal {
  pointer-events: none;
}

/* 抽屉本身要能点（关闭按钮、编辑按钮） */
.pf-modal .el-drawer {
  pointer-events: auto;
}
</style>

<style scoped>
.pf__wrap {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-3);
  padding: var(--zf-space-2) var(--zf-space-1);
  /* 让底部按钮贴住抽屉底边：内容少（没数据）时按钮不会跟着浮在上半屏 */
  min-height: 100%;
}

.pf__name {
  margin: 0;
  font-size: var(--zf-text-xl);
  font-weight: var(--zf-weight-semibold);
}

.pf__sub {
  margin: 4px 0 0;
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
  font-variant-numeric: tabular-nums;
}

.pf__dot { margin: 0 4px; }

.pf__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--zf-space-3);
}
.pf__head-actions {
  display: flex;
  align-items: center;
  gap: var(--zf-space-1);
  flex: none;
}
.pf__head-actions :deep(.el-button) {
  font-size: var(--zf-text-lg);
  line-height: 1;
}

.pf__seat {
  display: flex;
  align-items: baseline;
  gap: var(--zf-space-2);
  padding: var(--zf-space-2) var(--zf-space-3);
  font-size: var(--zf-text-sm);
  background: var(--zf-bg-subtle);
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-md);
}

.pf__seat-key {
  font-size: var(--zf-text-md);
  font-variant-numeric: tabular-nums;
}

.pf__k {
  flex: none;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}

.pf__card {
  padding: var(--zf-space-3);
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
}

.pf__card-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--zf-space-2);
  margin-bottom: var(--zf-space-2);
}

.pf__card-head h3 {
  margin: 0;
  font-size: var(--zf-text-sm);
  font-weight: var(--zf-weight-semibold);
}

.pf__mastery {
  display: flex;
  align-items: center;
  gap: var(--zf-space-4);
}

.pf__num {
  font-size: 34px;
  font-weight: var(--zf-weight-semibold);
  line-height: 1;
  font-variant-numeric: tabular-nums;
}

.pf__meter { flex: 1 1 auto; min-width: 0; }

.pf__badge {
  display: inline-block;
  padding: 0 8px;
  font-size: var(--zf-text-xs);
  line-height: 20px;
  border-radius: var(--zf-radius-pill);
}

.pf__bar {
  height: 6px;
  margin-top: var(--zf-space-2);
  background: var(--zf-bg-subtle);
  border-radius: var(--zf-radius-pill);
  overflow: hidden;
}

.pf__bar i {
  display: block;
  height: 100%;
  border-radius: var(--zf-radius-pill);
}

.pf__weak { display: flex; flex-direction: column; gap: var(--zf-space-2); }

/* ── 各任务掌握度（任务级） ── */
.pf__tasks {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.pf__task-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 72px 48px;
  align-items: center;
  gap: var(--zf-space-2);
  font-size: var(--zf-text-sm);
}

.pf__task-name {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
  color: var(--zf-text-secondary);
}

.pf__task-seq {
  display: inline-block;
  min-width: 14px;
  margin-right: 4px;
  font-weight: var(--zf-weight-semibold);
  font-variant-numeric: tabular-nums;
  color: var(--zf-text-tertiary);
}

.pf__task-bar {
  height: 4px;
  border-radius: 2px;
  background: var(--zf-bg-page);
  overflow: hidden;
}

.pf__task-bar i {
  display: block;
  height: 100%;
  border-radius: 2px;
}

.pf__task-pct {
  text-align: right;
  font-variant-numeric: tabular-nums;
}

/* 「样本不足」占两列（条 + 百分比），让右边缘与有数据的行对齐 */
.pf__task-na {
  grid-column: 2 / 4;
  text-align: right;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}

.pf__weak-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 72px 48px 44px;
  align-items: center;
  gap: var(--zf-space-2);
  font-size: var(--zf-text-sm);
}

.pf__weak-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.pf__weak-bar {
  display: block;
  height: 5px;
  background: var(--zf-bg-subtle);
  border-radius: var(--zf-radius-pill);
  overflow: hidden;
}

.pf__weak-bar i {
  display: block;
  height: 100%;
  border-radius: var(--zf-radius-pill);
}

.pf__weak-pct {
  text-align: right;
  font-variant-numeric: tabular-nums;
}

.pf__empty {
  margin: 0;
  font-size: var(--zf-text-sm);
  line-height: 1.7;
  color: var(--zf-text-secondary);
}

.pf__acts {
  display: flex;
  gap: var(--zf-space-2);
  margin-top: auto;
  padding-top: var(--zf-space-3);
  border-top: 1px solid var(--zf-border-subtle);
}
</style>
