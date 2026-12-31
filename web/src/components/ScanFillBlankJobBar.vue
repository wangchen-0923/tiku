<script setup lang="ts">
/**
 * 阅卷页右栏：整卷「一键后台批改填空题」任务条（2026-11-21）。
 *
 * 三态：可提交（按钮 + 预估）/ 运行中（进度 + 取消）/ 已结束（摘要 + 再批）
 *
 * ★★ 为什么费用要把 token 摆出来：
 *   只给一个「¥1.9」老师不会信，也不会判断贵不贵。把 `204k / 87k token`
 *   和「参考价」标出来，他能自己对着厂商账单核。
 *
 * ★★ 为什么 RUNNING 要 emit 给父页面：
 *   下方还有一条前端驱动的逐份队列（`AiScanDock`）。两边同时跑，
 *   同一份会被判两遍、钱花两遍。`grade_one` 的 `_LOCKED_STATES`
 *   只挡「教师已定稿」，挡不住「机器刚批完还没定稿」的重复调用。
 */
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import * as S from '@/api/scanFillBlank'

const props = defineProps<{ assignmentId: number }>()
const emit = defineEmits<{
  'running-change': [boolean]
  /**
   * 任务从**运行中**落到终态（完成 / 取消 / 中断）。
   *
   * ★★ 为什么必须单独发一个事件（2026-11-22，用户反馈 6）：
   *   以前只有 `running-change`，父页面拿到 `false` 只能解开「开始批改本题」
   *   的置灰，题号清单的 `pending`、中栏状态、进度、数量标签全停在旧值 ——
   *   老师必须手动刷新页面才看得到结果。而「批完了」恰恰是要
   *   把结果铺到整个页面上的时刻。
   *
   * ★ 只在「本次运行 → 终态」发，**不在进页面时**发：
   *   进页面首次读到一条早已完成的任务，不该触发一次全页重载
   *   （结果本来就在第一次加载里）。
   */
  finished: [job: S.ScanFillBlankJob]
}>()

const job = ref<S.ScanFillBlankJob | null>(null)
const loading = ref(false)
const submitting = ref(false)
const cancelling = ref(false)
let timer: ReturnType<typeof setTimeout> | null = null
let disposed = false
/** 上一次读到的是否「运行中」——用来判定「本次真的跑完了」 */
let wasRunning = false

const running = computed(() => S.jobIsRunning(job.value))
const precheck = computed(() => job.value?.precheck ?? null)
/** 可提交的份数：有任务时看任务，没任务时看预检 */
const total = computed(() =>
  running.value ? (job.value?.total ?? 0) : (precheck.value?.total ?? 0),
)
const estimate = computed(
  () => (running.value ? job.value?.estimate : precheck.value?.estimate) ?? null,
)
const hint = computed(() => S.priceHint(estimate.value))
const pct = computed(() => {
  const t = job.value?.total ?? 0
  const d = job.value?.done ?? 0
  return t ? Math.min(100, Math.round((d / t) * 100)) : 0
})
const remainMin = computed(() => {
  const t = job.value?.total ?? 0
  const d = job.value?.done ?? 0
  return Math.max(0, Math.ceil(((t - d) * 10) / 60))
})
const finished = computed(
  () =>
    !!job.value?.status &&
    !['PENDING', 'RUNNING'].includes(job.value.status as string),
)
const gradedCount = computed(
  () => Number(job.value?.result?.graded ?? 0),
)
const reviewCount = computed(() => Number(job.value?.result?.needs_review ?? 0))

async function load(): Promise<void> {
  loading.value = true
  try {
    job.value = await S.getScanFillBlankJob(props.assignmentId)
  } catch (e) {
    // 读取失败不弹错误：这一块是辅助信息，弹窗会打断老师批改
    console.warn('读取填空批改任务失败', e)
  } finally {
    loading.value = false
  }
  // ★ 判定「刚刚跑完」：**先记下旧态再更新**。
  //   顺序反了（先更新 wasRunning 再比较）就永远发不出 finished。
  const nowRunning = running.value
  if (wasRunning && !nowRunning && job.value) {
    emit('finished', job.value)
  }
  wasRunning = nowRunning
  schedule()
}

function schedule(): void {
  if (timer) {
    clearTimeout(timer)
    timer = null
  }
  if (disposed || !running.value) return
  timer = setTimeout(load, 3000)
}

async function submit(confirmCost = false): Promise<void> {
  submitting.value = true
  try {
    await S.submitScanFillBlankJob(props.assignmentId, {
      confirm_cost: confirmCost,
    })
    ElMessage.success('已提交，关掉页面也会继续批')
    await load()
  } catch (e) {
    const msg = (e as Error).message || '提交失败'
    // ★ 超预算：先让老师看清金额再决定，不要静默失败
    if (msg.includes('超过上限') && !confirmCost) {
      try {
        await ElMessageBox.confirm(
          `${msg}\n继续会按这个金额执行，确定吗？`,
          '费用超过单次上限',
          { type: 'warning', confirmButtonText: '仍然开始', cancelButtonText: '取消' },
        )
        await submit(true)
        return
      } catch {
        return
      }
    }
    ElMessage.error(msg)
  } finally {
    submitting.value = false
  }
}

async function cancel(): Promise<void> {
  cancelling.value = true
  try {
    await S.cancelScanFillBlankJob(props.assignmentId)
    ElMessage.info('已请求取消，手上这一份做完就停')
    await load()
  } catch (e) {
    ElMessage.error((e as Error).message || '取消失败')
  } finally {
    cancelling.value = false
  }
}

watch(running, (v) => emit('running-change', v), { immediate: true })

onMounted(load)
onBeforeUnmount(() => {
  disposed = true
  if (timer) clearTimeout(timer)
})

defineExpose({ refresh: load, running })
</script>

<template>
  <div v-if="running || finished || !precheck || total > 0" class="sfb">
    <div class="sfb__head">
      <span class="sfb__title">一键后台批改填空题</span>
      <span v-if="running" class="sfb__badge">后台运行中</span>
    </div>

    <!-- ── 运行中 ── -->
    <template v-if="running">
      <el-progress :percentage="pct" :stroke-width="8" :show-text="false" />
      <div class="sfb__line">
        <b>{{ job?.done ?? 0 }}/{{ job?.total ?? 0 }}</b>
        <span class="zf-dim">份</span>
        <!-- ★ 运行中就给「已判 / 待复核」（2026-11-22）：
             后端每份都 `result_patch` 推进这两个数，只显示 done/total
             会让老师以为「待复核」要到跑完才知道 —— 而它恰恰是
             他要不要现在停下来看一眼的依据。 -->
        <span v-if="gradedCount || reviewCount" class="zf-dim">
          · 已判 {{ gradedCount }} · 待复核 {{ reviewCount }}
        </span>
        <span v-if="(job?.failed ?? 0) > 0" class="sfb__warn">
          · 失败 {{ job?.failed }}
        </span>
        <span class="zf-dim">· 约 {{ remainMin }} 分钟</span>
        <span v-if="job?.cancel_requested" class="sfb__warn">· 正在停止…</span>
      </div>
      <div class="sfb__actions">
        <el-button
          size="small"
          :loading="cancelling"
          :disabled="job?.cancel_requested"
          @click="cancel"
        >
          取消
        </el-button>
        <span class="zf-dim sfb__tip">可以关掉页面，回来再看结果</span>
      </div>
    </template>

    <!-- ── 已结束 ── -->
    <template v-else-if="finished">
      <div class="sfb__line">
        <b>{{ job?.status === 'CANCELLED' ? '已取消' : '已完成' }}</b>
        <span class="zf-dim">
          · 给分 {{ gradedCount }} 份 · 待复核 {{ reviewCount }} 份
        </span>
        <span v-if="(job?.failed ?? 0) > 0" class="sfb__warn">
          · 失败 {{ job?.failed }} 份
        </span>
      </div>
      <div v-if="job?.stale" class="sfb__warn sfb__block">
        进程中断，已完成的部分保留；重跑只补没批的
      </div>
      <div v-else-if="job?.error" class="sfb__warn sfb__block">
        {{ job.error }}
      </div>
      <div class="sfb__actions">
        <el-button size="small" :loading="submitting" @click="submit()">
          再批一次（只补未批的）
        </el-button>
      </div>
    </template>

    <!-- ── 可提交 ── -->
    <template v-else>
      <div v-if="precheck && total > 0" class="sfb__line">
        <b>{{ total }}</b>
        <span class="zf-dim">份</span>
        <template v-if="estimate">
          <span class="zf-dim">
            · {{ S.compactTokens(estimate.tokens_in) }} /
            {{ S.compactTokens(estimate.tokens_out) }} token
          </span>
          <span class="sfb__money">≈ ¥{{ estimate.total_yuan }}</span>
        </template>
      </div>
      <div v-if="hint" class="zf-dim sfb__tip">{{ hint }}</div>
      <div v-if="precheck && precheck.skipped_locked > 0" class="zf-dim sfb__tip">
        将跳过 {{ precheck.skipped_locked }} 份已定稿的
      </div>
      <div v-if="precheck && total === 0" class="zf-dim sfb__tip">
        这份卷面没有待批的填空题（可能都批过或已定稿）
      </div>
      <div class="sfb__actions">
        <el-button
          size="small"
          type="primary"
          :loading="submitting || loading"
          :disabled="total === 0"
          @click="submit()"
        >
          开始后台批改
        </el-button>
      </div>
    </template>
  </div>
</template>

<style scoped>
.sfb {
  border: 1px solid var(--zf-border);
  border-radius: 8px;
  padding: 10px 12px;
  background: var(--zf-bg-surface);
  margin-bottom: 8px;
}
.sfb__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 6px;
}
.sfb__title {
  font-size: var(--zf-text-sm);
  font-weight: 500;
  color: var(--zf-text-primary);
}
.sfb__badge {
  font-size: 11px;
  padding: 0 6px;
  border-radius: 999px;
  color: var(--zf-brand);
  border: 1px solid var(--zf-brand);
}
.sfb__line {
  display: flex;
  align-items: baseline;
  gap: 4px;
  flex-wrap: wrap;
  font-size: var(--zf-text-sm);
  margin-top: 6px;
}
.sfb__money {
  color: var(--zf-text-primary);
  font-weight: 500;
}
.sfb__warn {
  color: var(--zf-warning);
  font-size: var(--zf-text-sm);
}
.sfb__block {
  display: block;
  margin-top: 4px;
}
.sfb__tip {
  font-size: 11px;
  margin-top: 2px;
}
.sfb__actions {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 8px;
}
</style>
