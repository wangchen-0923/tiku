<script setup lang="ts">
/**
 * 全局后台任务胶囊（挂载在 AppShell 顶栏右侧）。
 *
 * 解决异步 AI / 切题 / 批改 / 重算触发后「用户不知道跑完了没有」的痛点。
 * - 无活跃任务时呈现低干扰入口，点击查看最近 5 条；
 * - 有 RUNNING/PENDING 任务时实时显示进度并按 4 秒轮询，终态自动停止轮询；
 * - 平台管理员（L3）对 `/api/v1/tasks/` 为 403，自动隐藏不发无效请求。
 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'

import {
  TASK_STATUS_LABEL,
  TASK_STATUS_TONE,
  listTaskRuns,
  type TaskRunBrief,
} from '@/api/tasks'
import { LEVEL, levelOf } from '@/constants/permissions'
import { useAuthStore } from '@/stores/auth'

const router = useRouter()
const auth = useAuthStore()

const open = ref(false)
const items = ref<TaskRunBrief[]>([])
const loading = ref(false)
let timer: number | null = null

const canQuery = computed(() => {
  const lv = levelOf(auth.user?.role)
  return lv >= LEVEL.TEACHER && lv < LEVEL.SYSTEM
})

const running = computed(() =>
  items.value.filter((t) => t.status === 'RUNNING' || t.status === 'PENDING'),
)

const primaryRun = computed(() => running.value[0] ?? null)

async function refresh(silent = true) {
  if (!canQuery.value) return
  if (!silent) loading.value = true
  try {
    const res = await listTaskRuns({ pageSize: 5 })
    items.value = res.items ?? []
    scheduleNext()
  } catch {
    stopTimer()
  } finally {
    loading.value = false
  }
}

function stopTimer() {
  if (timer !== null) {
    window.clearTimeout(timer)
    timer = null
  }
}

function scheduleNext() {
  stopTimer()
  if (running.value.length > 0) {
    timer = window.setTimeout(() => void refresh(true), 4000)
  }
}

function toggle() {
  open.value = !open.value
  if (open.value) void refresh(false)
}

function goAll() {
  open.value = false
  void router.push({ name: 'TaskCenter' })
}

function goTask(id: number) {
  open.value = false
  void router.push({ name: 'TaskCenter', query: { open: String(id) } })
}

function onDocClick(e: MouseEvent) {
  const el = e.target as HTMLElement | null
  if (!el?.closest('.ttray')) open.value = false
}

onMounted(() => {
  document.addEventListener('click', onDocClick)
  if (canQuery.value) void refresh(true)
})

onBeforeUnmount(() => {
  document.removeEventListener('click', onDocClick)
  stopTimer()
})
</script>

<template>
  <div v-if="canQuery" class="ttray">
    <button
      type="button"
      class="ttray__btn"
      :class="{ 'is-running': running.length > 0 }"
      @click.stop="toggle"
    >
      <span class="ttray__dot" aria-hidden="true" />
      <template v-if="primaryRun">
        <span class="ttray__txt">
          {{ primaryRun.kind_label }}
          <b class="zf-num">{{ primaryRun.percent }}%</b>
        </span>
        <span v-if="running.length > 1" class="ttray__more">+{{ running.length - 1 }}</span>
      </template>
      <span v-else class="ttray__txt">任务</span>
    </button>

    <div v-if="open" class="ttray__pop" role="region" aria-label="最近后台任务">
      <div class="ttray__head">
        <b>后台任务</b>
        <button type="button" class="ttray__all" @click="goAll">全部任务 →</button>
      </div>
      <div v-if="loading && !items.length" class="ttray__empty">加载中…</div>
      <div v-else-if="!items.length" class="ttray__empty">最近没有后台任务</div>
      <ul v-else class="ttray__list">
        <li v-for="t in items" :key="t.id" class="ttray__row" @click="goTask(t.id)">
          <div class="ttray__rowtop">
            <span class="ttray__kind">{{ t.biz_title || t.kind_label }}</span>
            <el-tag size="small" :type="TASK_STATUS_TONE[t.status] || 'info'" effect="plain">
              {{ t.status_label || TASK_STATUS_LABEL[t.status] || t.status }}
            </el-tag>
          </div>
          <div class="ttray__rowsub zf-num">
            <span>{{ t.done }} / {{ t.total || '—' }}</span>
            <span v-if="t.failed > 0" class="ttray__fail">失败 {{ t.failed }}</span>
            <span v-if="t.error_summary" class="ttray__err">{{ t.error_summary }}</span>
          </div>
        </li>
      </ul>
    </div>
  </div>
</template>

<style scoped>
.ttray {
  position: relative;
}

.ttray__btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 28px;
  padding: 0 var(--zf-space-3);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-pill);
  background: var(--zf-bg-surface);
  color: var(--zf-text-secondary);
  font: inherit;
  font-size: var(--zf-text-xs);
  cursor: pointer;
  transition:
    border-color var(--zf-duration-fast) var(--zf-ease-fast),
    color var(--zf-duration-fast) var(--zf-ease-fast),
    background-color var(--zf-duration-fast) var(--zf-ease-fast);
}

.ttray__btn:hover {
  border-color: var(--zf-border-strong);
  color: var(--zf-text-primary);
}

.ttray__btn.is-running {
  border-color: var(--zf-brand-border);
  background: var(--zf-brand-subtle);
  color: var(--zf-brand);
}

.ttray__dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--zf-text-disabled);
}

.ttray__btn.is-running .ttray__dot {
  background: var(--zf-brand);
}

.ttray__txt {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  white-space: nowrap;
}

.ttray__more {
  font-weight: var(--zf-weight-semibold);
}

.ttray__pop {
  position: absolute;
  top: calc(100% + 6px);
  right: 0;
  width: 300px;
  z-index: var(--zf-z-overlay);
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-lg);
  box-shadow: var(--zf-shadow-md);
  overflow: hidden;
}

.ttray__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: var(--zf-space-3) var(--zf-space-4);
  border-bottom: 1px solid var(--zf-border-subtle);
  font-size: var(--zf-text-sm);
}

.ttray__all {
  border: 0;
  background: transparent;
  color: var(--zf-brand);
  font: inherit;
  font-size: var(--zf-text-xs);
  cursor: pointer;
}

.ttray__all:hover {
  text-decoration: underline;
}

.ttray__list {
  list-style: none;
  margin: 0;
  padding: var(--zf-space-1) 0;
}

.ttray__row {
  padding: var(--zf-space-2) var(--zf-space-4);
  cursor: pointer;
  transition: background-color var(--zf-duration-fast) var(--zf-ease-fast);
}

.ttray__row:hover {
  background: var(--zf-bg-subtle);
}

.ttray__rowtop {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-2);
}

.ttray__kind {
  font-size: var(--zf-text-sm);
  font-weight: var(--zf-weight-medium);
  color: var(--zf-text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ttray__rowsub {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  margin-top: 2px;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}

.ttray__fail {
  color: var(--zf-danger);
}

.ttray__err {
  color: var(--zf-text-secondary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ttray__empty {
  padding: var(--zf-space-6) var(--zf-space-4);
  text-align: center;
  color: var(--zf-text-tertiary);
  font-size: var(--zf-text-xs);
}
</style>
