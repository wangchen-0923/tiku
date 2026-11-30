<script setup lang="ts">
/**
 * AI 批改区（**停靠在预览下方**，不是弹窗）。
 *
 * ★★ 为什么从弹窗改成停靠（2026-11-21，用户明确要求）：
 *   弹窗 `780px` 直接压在中栏答题图上，老师看不到图，只能盲信分数；
 *   而「批到谁」这件事只发生在清单里，页面完全不动 —— 于是
 *   「AI 正在判谁」和「我眼前这张图是谁」经常不是同一个人。
 *   停靠后两件事同时成立：图看得见、预览跟着队列走。
 *
 * ★★ 三个刻意的设计（代价都真实存在，别随手改回去）：
 *
 *   1. **收起 ≠ 停止**。收起只是把高度压成一条 36px 的窄条，
 *      进度与「暂停 / 终止」仍在条上 —— 否则「后台批改」等于
 *      看不见也停不了。原来的右下角浮条就因此删掉了（它和页面元素总打架）。
 *   2. **暂停与终止都「等手上这份批完」**。请求已经发出去，
 *      中途掐断拿不到结果、钱却照扣。文案必须把这句话写在界面上。
 *   3. **本题批完自动切下一题，但不自动开批下一题**。
 *      切题是老师要的（他要看结果）；开批下一题会花没被批准的钱。
 */
import { computed, onBeforeUnmount, ref } from 'vue'

import {
  type AiGradeRunState,
  type AiGradeTaskRow,
  type AiRecordRow,
  taskStatusLabel,
} from '@/api/scanFillBlank'

const props = defineProps<{
  state: AiGradeRunState
  /** 收起成窄条（进度与暂停/终止仍可点） */
  collapsed: boolean
  /** 展开时的高度（px，180–560） */
  height: number
  /** 已批过的也重批（默认关：同一份不重复花钱） */
  forceRedo: boolean
  /** 当前页签 */
  tab: 'queue' | 'suggest' | 'records'
  /** 这一题能不能给「评分建议」（主观题才给） */
  suggestAvailable: boolean
  /** 这一题还有多少份待批（开始按钮上的数字） */
  pendingCount: number
  /** 题型中文名（填空题 / 简答题 …） */
  typeLabel: string
  /**
   * 服务端**已落库**的批改记录（当前这一题）。
   *
   * ★★ 这一份数据是为「一键后台批改」补的（2026-11-22）：
   *   后台任务跑在服务端，写进 `ScoreResult` 的那些结果前端队列一无所知，
   *   老师回来复核时下方框里是空的 —— AI 认成了什么、为什么转人工，
   *   全都看不到。这里直接读库，刷新/换设备都在。
   */
  records?: AiRecordRow[]
  recordsLoading?: boolean
  /**
   * 后台整卷任务正在跑（2026-11-21）。
   * ★ 必须置灰「开始批改本题」：两边同时跑，同一份会被判两遍、
   *   钱花两遍。`grade_one` 的 `_LOCKED_STATES` 只挡「教师已定稿」，
   *   挡不住「机器刚批完、还没定稿」的重复调用。
   */
  locked?: boolean
}>()

const emit = defineEmits<{
  'update:collapsed': [v: boolean]
  'update:height': [v: number]
  'update:forceRedo': [v: boolean]
  'update:follow': [v: boolean]
  'update:tab': [v: 'queue' | 'suggest' | 'records']
  start: []
  pause: []
  resume: []
  stop: []
  /** 继续批「下一题」 */
  continueNext: []
  /** 点某一行 → 主界面跳到这名学生 */
  jump: [studentId: number]
  /** 重批某一份（转人工 / 失败的行） */
  retry: [studentId: number]
  /** 只看待复核 */
  reviewOnly: []
  /** 清空本次队列记录（已落库的分数不动） */
  clearRun: []
  /** 重新读服务端的批改记录 */
  reloadRecords: []
}>()

const running = computed(() => props.state.phase === 'running')
const paused = computed(() => props.state.phase === 'paused')
const stopping = computed(() => props.state.phase === 'stopping')
const busy = computed(() => running.value || stopping.value)
const started = computed(() => props.state.phase !== 'idle')

const pct = computed(() => {
  const t = props.state.total
  return t ? Math.round((props.state.done / t) * 100) : 0
})

/** 当前正在处理的那一份（高亮 + 顶部说明用）。 */
const current = computed(
  () => props.state.rows.find((r) => r.status === 'running') ?? null,
)
const queued = computed(
  () => props.state.rows.filter((r) => r.status === 'queued').length,
)

/**
 * 队列的渲染顺序（2026-11-21，用户要求）。
 *
 * ★★ 规则：**焦点行第一，未完成其次，已完成最后**。
 *   老师批到第 7 份时最想看到的就是第 7 份，而不是从头往下翻 40 行
 *   找「现在到哪了」。而「已完成往后排」让队列读起来像一张
 *   不断前移的待办清单，而不是一份静态名单。
 *
 * ★ 序号仍显示 `t.seq`（派发时的原始序号），不能用数组下标 ——
 *   否则「第 5 份」会随排序跳动，老师对不上「我说的是哪一份」。
 */
const orderedRows = computed<AiGradeTaskRow[]>(() => {
  const rows = props.state.rows
  const fid = props.state.focusStudentId
  const focus = fid != null
    ? rows.find((r) => r.studentId === fid) ?? null
    : null
  const rest = focus ? rows.filter((r) => r !== focus) : rows.slice()
  const settled = new Set(['graded', 'skipped', 'cancelled'])
  const open = rest.filter((r) => !settled.has(r.status))
  const done = rest.filter((r) => settled.has(r.status))
  return focus ? [focus, ...open, ...done] : [...open, ...done]
})

/**
 * 置信度取色（2026-11-21）。
 *
 * ★ 为什么是连续渐变而不是三档：三档在 79% 和 80% 之间会跳色，
 *   而这两个值在老师眼里没有区别 —— 跳变会让人以为「卡在某个阈值上」。
 *   色相 0°（红）→ 120°（绿）线性映射，越低越红，越高越绿。
 *   ★ 不用颜色单独承载信息：数字照常显示，颜色只是加速扫读。
 */
function confColor(v: number | null): string {
  if (v === null || !Number.isFinite(v)) return 'var(--zf-text-secondary)'
  const r = Math.max(0, Math.min(1, v))
  const hue = Math.round(r * 120)
  // 低置信压暗一点、高置信提亮一点，保证在白底上都够读
  const light = Math.round(46 - r * 8)
  return `hsl(${hue} 72% ${light}%)`
}

function statusType(s: AiGradeTaskRow['status']):
  'success' | 'warning' | 'info' | 'danger' | 'primary' {
  if (s === 'graded') return 'success'
  if (s === 'review') return 'warning'
  if (s === 'failed') return 'danger'
  if (s === 'running') return 'primary'
  return 'info'
}

/** 这一行为什么没跑 / 为什么转人工 —— 一行字说清，别让老师猜。 */
function reasonOf(t: AiGradeTaskRow): string {
  if (t.error) return t.error
  if (t.note) return t.note
  return ''
}

function elapsedText(t: AiGradeTaskRow): string {
  return t.elapsedMs ? `${(t.elapsedMs / 1000).toFixed(1)}s` : ''
}

/**
 * 这一份有没有**被这次运行识别过**。
 *
 * ★ 不能只看 `transcription` 是否为空：跳过（已定稿/已批过）的行同样没有
 *   转录，但它不是「认不出来」。两者混在一起显示，老师会以为 AI 看过图
 *   却没认出字，实际这一份压根没送给模型。只有「出了结论」的行才算识别过。
 */
function hasRead(t: AiGradeTaskRow): boolean {
  return t.status === 'graded' || t.status === 'review'
}

/** 转人工 / 失败的行给「重批」——这是「AI 批改这一份」唯一正当的落点。 */
function canRetry(t: AiGradeTaskRow): boolean {
  return t.status === 'review' || t.status === 'failed'
}

/** 队列为空时该说什么：还没开批 vs 真的没人可批。 */
const emptyText = computed(() => {
  if (props.state.rows.length) return ''
  if (props.pendingCount > 0) {
    return `点「开始批改本题」，按名单顺序批 ${props.pendingCount} 份`
  }
  return '这道题没有可批改的学生（都已定稿，或没有切图）'
})

// ── 批改记录（服务端已落库的那些） ──
const records = computed(() => props.records ?? [])
/** 记录里「机器判不准」的条数：页签角标用它，让老师一眼知道有几条要核。 */
const recordReview = computed(
  () => records.value.filter((r) => r.needsReview).length,
)

/**
 * 收起态那一行唯一的状态字。
 * ★ 只给「2/18」不够：老师想知道的是「还在跑吗、停下没有」，
 *   而不是一个没有分母含义的比值。
 */
const miniText = computed(() => {
  if (paused.value) return `已暂停 · 剩余 ${queued.value} 份`
  if (stopping.value) return '正在停下（等手上这份批完）'
  if (running.value) return `批改中 ${props.state.done}/${props.state.total}`
  if (props.state.phase === 'stopped') {
    return `已终止 · 批完 ${props.state.done}/${props.state.total}`
  }
  if (props.state.phase === 'done') {
    return `已完成 ${props.state.done}/${props.state.total}`
  }
  return props.pendingCount ? `未开始 · ${props.pendingCount} 份待批` : '本题没有待批的'
})

// ── 拖高 ──
const resizing = ref(false)

function startResize(e: MouseEvent): void {
  resizing.value = true
  const startY = e.clientY
  const startH = props.height
  const onMove = (ev: MouseEvent): void => {
    // 往上拖变高：夹在 180–560，越界不抛错只夹住
    const next = Math.min(560, Math.max(180, startH + (startY - ev.clientY)))
    emit('update:height', Math.round(next))
  }
  const onUp = (): void => {
    resizing.value = false
    window.removeEventListener('mousemove', onMove)
    window.removeEventListener('mouseup', onUp)
  }
  window.addEventListener('mousemove', onMove)
  window.addEventListener('mouseup', onUp)
}

onBeforeUnmount(() => {
  // 拖高过程中组件被卸载（换路由）时不能留下挂在 window 上的监听
  resizing.value = false
})
</script>

<template>
  <section
    class="dock"
    :class="{ 'dock--collapsed': collapsed, 'dock--resizing': resizing }"
    :style="{ height: collapsed ? '36px' : `${height}px` }"
  >
    <!-- 拖高句柄：放在最上沿，向上拖变高 -->
    <div
      v-if="!collapsed"
      class="dock__resize"
      title="拖动调整高度"
      @mousedown.prevent="startResize"
    />

    <header class="dock__head">
      <div class="dock__title">
        <!-- ★ 收起时状态放在标题里：整条高度只有 36px，
             头部与状态条两行必然有一行被裁掉（截图 04 实证）。 -->
        <span v-if="collapsed" class="dock__dot" :class="{ 'is-paused': paused }" />
        AI 批改
        <span v-if="state.itemSeq" class="dock__seq">· 第 {{ state.itemSeq }} 题</span>
        <span class="zf-dim dock__type">{{ typeLabel }}</span>
        <span v-if="collapsed" class="dock__mini-prog">{{ miniText }}</span>
      </div>

      <div v-if="!collapsed" class="dock__tabs">
        <button
          type="button"
          class="dock__tab"
          :class="{ 'is-on': tab === 'queue' }"
          @click="emit('update:tab', 'queue')"
        >
          批改队列
          <span v-if="state.review" class="dock__badge">{{ state.review }}</span>
        </button>
        <!-- ★★ 「批改记录」页签（2026-11-22）：服务端**已落库**的结果。
             一键后台批改跑在服务端，它写的分不进左边的队列 ——
             没有这个页签，老师复核时看不到 AI 认成了什么。 -->
        <button
          type="button"
          class="dock__tab"
          :class="{ 'is-on': tab === 'records' }"
          @click="emit('update:tab', 'records')"
        >
          批改记录
          <span v-if="records.length" class="dock__badge">{{ records.length }}</span>
        </button>
        <button
          v-if="suggestAvailable"
          type="button"
          class="dock__tab"
          :class="{ 'is-on': tab === 'suggest' }"
          @click="emit('update:tab', 'suggest')"
        >
          评分建议
        </button>
      </div>

      <div class="dock__headright">
        <template v-if="collapsed">
          <el-button
            v-if="!started && pendingCount"
            size="small"
            type="primary"
            plain
            @click="emit('start')"
          >
            开始批改
          </el-button>
          <el-button
            v-if="running"
            size="small"
            text
            @click="emit('pause')"
          >
            暂停
          </el-button>
          <el-button
            v-else-if="paused"
            size="small"
            text
            @click="emit('resume')"
          >
            继续
          </el-button>
          <el-button
            size="small"
            text
            type="danger"
            :disabled="stopping || (!busy && !paused)"
            @click="emit('stop')"
          >
            终止
          </el-button>
        </template>
        <span v-if="!collapsed" class="zf-dim dock__type">
          满分 {{ state.maxScore }} 分 ·
          {{ started ? state.rows.length : pendingCount }} 份
        </span>
        <el-button size="small" text @click="emit('update:collapsed', !collapsed)">
          {{ collapsed ? '展开' : '收起' }}
        </el-button>
      </div>
    </header>

    <!-- ═════════ 收起态：状态与命令都在头部那一行（这里不再重复一条bar） ═════════ -->
    <div v-if="!collapsed" class="dock__body">
      <!-- ── 评分建议页签：内容由页面通过插槽给（那一套 UI 与录分框耦合）── -->
      <div v-if="tab === 'suggest'" class="dock__suggest">
        <slot name="suggest" />
      </div>

      <!-- ── 批改记录页签：服务端已落库的结果（含一键后台批改）──
           ★ 与「批改队列」是两套事实，刻意不合并：
             队列说的是「本次派发了谁、谁跳过」，记录说的是「库里这一题现在什么样」。
             混在一起会让「18 份里 5 份跳过」和「这一题共 23 条记录」互相打架。 -->
      <div v-else-if="tab === 'records'" class="dock__recs">
        <div class="dock__recbar">
          <span class="zf-dim">
            这一题已落库的批改结果·刷新页面也在
            <template v-if="recordReview">
              ，其中 <b class="dock__stat-bad">{{ recordReview }}</b> 条待复核
            </template>
          </span>
          <el-button
            size="small"
            text
            :loading="recordsLoading"
            @click="emit('reloadRecords')"
          >
            刷新
          </el-button>
        </div>
        <div v-loading="recordsLoading" class="dock__list">
          <div
            v-for="(r, i) in records"
            :key="r.scoreId"
            class="arow"
            :class="{ 'arow--review': r.needsReview }"
          >
            <span class="arow__idx">{{ i + 1 }}</span>
            <span class="arow__who">
              <span class="arow__no">{{ r.studentNo }}</span>
              <span class="arow__name">{{ r.studentName || '—' }}</span>
            </span>
            <span class="arow__score">
              <!-- ★ 待复核的行不给一个「0 分」的假结论：它落库是 0 分但
                   不进统计（`SCORE_FINAL_STATES` 不含 NEEDS_REVIEW），
                   写成 0/2 会与「未给 0 分，转人工」那句自相矛盾。 -->
              <template v-if="r.needsReview">
                <span class="arow__pending">待定</span>
                <span class="arow__max">/{{ Number(r.maxScore) }}</span>
              </template>
              <template v-else>
                {{ Number(r.score) }}<span class="arow__max">/{{ Number(r.maxScore) }}</span>
              </template>
            </span>
            <el-tag
              size="small"
              :type="r.needsReview ? 'warning' : 'success'"
              effect="light"
              class="arow__tag"
            >
              {{ r.stateLabel }}
            </el-tag>
            <span class="arow__time zf-dim">{{ r.methodLabel }}</span>
            <span class="arow__ops">
              <button
                v-if="r.studentId"
                type="button"
                class="arow__jump"
                title="在主界面打开这一份核对"
                @click="emit('jump', r.studentId)"
              >
                查看
              </button>
            </span>
            <span class="arow__read">
              <template v-if="r.transcription">
                文字识别
                <b class="arow__text">「{{ r.transcription }}」</b>
                <span
                  v-if="r.transcriptionConfidence !== null"
                  class="arow__conf"
                  :style="{ color: confColor(r.transcriptionConfidence) }"
                  :title="`置信度 ${Math.round(r.transcriptionConfidence * 100)}%`"
                >
                  置信 {{ Math.round(r.transcriptionConfidence * 100) }}%
                </span>
              </template>
              <!-- ★ 「没有文字识别」不等于「AI 没看图」：客观题是涂点判的，
                   人工录分压根没走模型。三种来源得说清楚，否则老师
                   会把「涂点判断题」当成「AI 认不出字」。 -->
              <span v-else class="zf-dim">
                {{ r.methodLabel.includes('AI') ? '本次没读出文字' : '这类题不走文字识别' }}
              </span>
              <span v-if="r.ruleDetail" class="zf-dim">{{ r.ruleDetail }}</span>
              <span v-if="r.reason" class="arow__why">{{ r.reason }}</span>
            </span>
          </div>
          <el-empty
            v-if="!records.length && !recordsLoading"
            description="这一题还没有已落库的批改结果（批完会自动出现在这里）"
            :image-size="54"
          />
        </div>
      </div>

      <!-- ── 批改队列页签 ── -->
      <template v-else>
        <div class="dock__ctrl">
          <div class="dock__primary">
            <el-button
              v-if="!busy && !paused"
              size="small"
              type="primary"
              :disabled="locked || (!pendingCount && !state.total)"
              :title="locked ? '后台整卷批改正在运行，等它结束再逐份批' : ''"
              @click="emit('start')"
            >
              {{ started ? '重新批本题' : `开始批改本题（${pendingCount} 份）` }}
            </el-button>
            <el-button v-if="running" size="small" @click="emit('pause')">
              暂停
            </el-button>
            <el-button v-if="paused" size="small" type="primary" @click="emit('resume')">
              继续
            </el-button>
            <el-button
              size="small"
              type="danger"
              plain
              :disabled="!busy && !paused"
              @click="emit('stop')"
            >
              终止
            </el-button>
            <!-- 题目级工具由页面提供（如线上填空的「AI 判等」）：
                 它是「针对某一题的补判」，不是队列动作，所以留在工具位。 -->
            <slot name="tools" />
          </div>

          <div class="dock__bar">
            <el-progress
              :percentage="pct"
              :stroke-width="6"
              :show-text="false"
              :status="state.phase === 'done' ? 'success' : undefined"
            />
            <div class="dock__counts">
              <span class="dock__now">
                <template v-if="running">
                  正在批 {{ Math.min(state.done + 1, state.total) }}/{{ state.total }}
                  <template v-if="current">· {{ current.studentName }}</template>
                </template>
                <template v-else-if="paused">已暂停，剩余 {{ queued }} 份</template>
                <template v-else-if="stopping">正在停下（等手上这份批完）</template>
                <template v-else-if="state.phase === 'stopped'">
                  已终止 · 批完 {{ state.done }}/{{ state.total }}
                </template>
                <template v-else-if="state.phase === 'done'">
                  已完成 {{ state.done }}/{{ state.total }}
                </template>
                <template v-else>还没开始</template>
              </span>
              <span v-if="started" class="dock__stat">
                <b>{{ state.graded }}</b> 已批改
                <b>{{ state.review }}</b> 待复核
                <b>{{ state.skipped }}</b> 跳过
                <template v-if="state.failed">
                  <b class="dock__stat-bad">{{ state.failed }}</b> 失败
                </template>
                <span v-if="state.cost > 0" class="zf-dim">
                  · ¥{{ state.cost.toFixed(2) }}
                </span>
              </span>
            </div>
          </div>
        </div>

        <!-- ★ 暂停/终止的真实语义必须写出来：老师以为「暂停」是立刻停，
             看到「识别中」还在转就会怀疑按钮没生效，再点一次终止。 -->
        <p v-if="paused || stopping" class="dock__hint">
          正在识别的那一份会批完（请求已经发出去了，中断只会白花一次钱），
          之后不再派新的。
        </p>
        <p v-else-if="state.followNote" class="dock__hint">
          {{ state.followNote }}
        </p>

        <div class="dock__opts">
          <el-checkbox
            :model-value="forceRedo"
            size="small"
            :disabled="busy || paused"
            @update:model-value="emit('update:forceRedo', $event === true)"
          >
            重批已批过的
          </el-checkbox>
          <el-checkbox
            :model-value="state.follow"
            size="small"
            :disabled="busy || paused"
            @update:model-value="emit('update:follow', $event === true)"
          >
            跟随预览
          </el-checkbox>
        </div>

        <!-- ── 逐份结果：两行式 ──
             ★ 第一行「人 + 分 + 结论 + 查看/重批」，第二行才是 AI 认出的字
               与其理由。挤成一行时转录只剩几十像素，认对认错都看不出来。 -->
        <div class="dock__list">
          <div
            v-for="t in orderedRows"
            :key="t.studentId"
            class="arow"
            :class="[`arow--${t.status}`, { 'is-focus': t.studentId === state.focusStudentId }]"
          >
            <span class="arow__idx">{{ t.seq }}</span>
            <span class="arow__who">
              <!-- 学号在前、姓名在后，中间固定 10px：核对「这一份是谁」只该看一眼 -->
              <span class="arow__no">{{ t.studentNo }}</span>
              <span class="arow__name">{{ t.studentName || '—' }}</span>
            </span>

            <span class="arow__score">
              <template v-if="t.score !== null">
                {{ t.score }}<span class="arow__max">/{{ t.maxScore }}</span>
              </template>
              <span v-else class="zf-dim">—</span>
            </span>

            <el-tag
              size="small"
              :type="statusType(t.status)"
              :effect="t.status === 'queued' || t.status === 'cancelled' ? 'plain' : 'light'"
              class="arow__tag"
            >
              {{ taskStatusLabel(t.status) }}
              <template v-if="t.forced"> · 重批</template>
            </el-tag>

            <span class="arow__time zf-dim">{{ elapsedText(t) }}</span>

            <span class="arow__ops">
              <button
                v-if="hasRead(t)"
                type="button"
                class="arow__jump"
                title="在主界面打开这一份核对"
                @click="emit('jump', t.studentId)"
              >
                查看
              </button>
              <button
                v-if="canRetry(t)"
                type="button"
                class="arow__jump arow__jump--retry"
                title="对这一份重跑一次 AI 批改"
                :disabled="busy || paused"
                @click="emit('retry', t.studentId)"
              >
                重批
              </button>
            </span>

            <!-- ★ 「文字识别」单独一行且不省略：老师判断这分能不能信，
                 唯一依据就是这串字。
                 ★ 术语从「AI 认作」改为「文字识别」（2026-11-21）：
                   「认作」是口语，且暗示"AI 猜的"；这里做的是 OCR 转录，
                   叫它本名，老师才知道该拿这串字去核对卷面。 -->
            <span class="arow__read">
              <span v-if="t.status === 'running'" class="arow__spin" />
              <template v-if="t.transcription">
                文字识别
                <b class="arow__text">「{{ t.transcription }}」</b>
                <span
                  v-if="t.transcriptionConfidence !== null"
                  class="arow__conf"
                  :style="{ color: confColor(t.transcriptionConfidence) }"
                  :title="`置信度 ${Math.round(t.transcriptionConfidence * 100)}%（越低越该自己看一眼原图）`"
                >
                  置信 {{ Math.round(t.transcriptionConfidence * 100) }}%
                </span>
              </template>
              <span v-else-if="t.status === 'running'" class="zf-dim">
                {{ state.kind === 'SUBJECTIVE' ? '正在逐点判分…' : '正在认这行字…' }}
              </span>
              <span v-else-if="t.status === 'queued'" class="zf-dim">等待中</span>
              <span v-else-if="t.status === 'cancelled'" class="zf-dim">未派发</span>
              <!-- ★ 跳过 ≠ 没认出来：这一份压根没送给模型（已定稿 / 已批过 /
                   没有切图）。写成「本次未识别」会让老师以为 AI 看过图却读不出字。 -->
              <span v-else-if="t.status === 'skipped'" class="zf-dim">本次没送模型</span>
              <span v-else-if="!hasRead(t)" class="zf-dim">本次未识别</span>
              <!-- ★ 主观题没有「转录」，它的证据是**逐问的分**：
                   只写「没认出内容」会让老师以为 AI 没读出来，其实它判得很清楚。 -->
              <span v-else-if="t.subs && t.subs.length" class="zf-dim">
                各问
                <b class="arow__text">
                  {{ t.subs.map((sb) => `${sb.score ?? '—'}/${sb.max ?? '—'}`).join(' · ') }}
                </b>
              </span>
              <span v-else-if="state.kind === 'SUBJECTIVE'" class="zf-dim">
                本次没产出逐问分数
              </span>
              <span v-else class="zf-dim">没认出内容</span>
              <span v-if="reasonOf(t)" class="arow__why">{{ reasonOf(t) }}</span>
            </span>
          </div>
          <!-- ★ 空状态必须区分两件事：
                 ① 还没开批（有 18 份等着）→ 告诉老师按哪个按钮；
                 ② 真的没有可批的（全定稿 / 全没切图）→ 说清为什么。
                 以前两种情况共用一句「这道题没有可批改的学生」，
                 而开始按钮上明明写着「18 份」，自相矛盾。 -->
          <el-empty
            v-if="!state.rows.length"
            :description="emptyText"
            :image-size="54"
          />
        </div>

        <div class="dock__foot">
          <!-- ★ 删掉「本题批完：直接给分 17 份，转人工 6 份；已切到第 39 题…」
               整句（2026-11-21）：三个数字已在进度条下方常驻，切题这件事
               界面自己看得见 —— 这是同一信息说第二遍（AGENTS.md 规则 1）。
               这里只保留两种「界面本身说不清」的话：运行中的可中断提示、
               以及上次刷新中断的说明。 -->
          <span class="dock__msg">
            <template v-if="running || paused || stopping">
              批改过程中可随时暂停或终止
            </template>
            <template v-else-if="state.message">{{ state.message }}</template>
          </span>
          <span class="dock__footbtns">
            <!-- ★ 结束态「只看这 N 份」：待复核的入口之一。
                 没有它，老师要在一屏 40 行里自己找橙色的那几行。 -->
            <el-button
              v-if="state.review && !busy && !paused"
              size="small"
              type="warning"
              plain
              @click="emit('reviewOnly')"
            >
              只看待复核 {{ state.review }} 份
            </el-button>
            <el-button
              v-if="state.next"
              size="small"
              type="primary"
              @click="emit('continueNext')"
            >
              继续批第 {{ state.next.seq }} 题（{{ state.next.pending }} 份）
            </el-button>
            <!-- ★ 队列会永久保留（刷新/离开再回来都在），所以要有一个
                 显式出口 —— 否则下次进来看到的仍是上一次的名单，
                 而老师可能已经手动改过分数，分不清哪些是本次跑的。 -->
            <el-button
              v-if="state.rows.length && !busy && !paused"
              size="small"
              text
              @click="emit('clearRun')"
            >
              清空记录
            </el-button>
          </span>
        </div>
      </template>
    </div>
  </section>
</template>

<style scoped>
.dock {
  position: relative;
  display: flex;
  flex-direction: column;
  flex: none;
  min-height: 36px;
  border-top: 1px solid var(--zf-border);
  background: var(--zf-bg-surface);
}
.dock--resizing { user-select: none; }
.dock__resize {
  position: absolute;
  top: -3px;
  left: 0;
  right: 0;
  height: 6px;
  cursor: ns-resize;
  z-index: 2;
}
.dock__resize:hover { background: var(--zf-primary, #2f6bd8); opacity: 0.35; }

.dock__head {
  display: flex;
  align-items: center;
  gap: var(--zf-space-3);
  padding: 4px var(--zf-space-3);
  min-height: 34px;
  flex: none;
}
.dock__title {
  font-size: var(--zf-text-sm);
  font-weight: 600;
  color: var(--zf-text-primary);
  white-space: nowrap;
  /* ★ 收起时标题里要塞下状态点与进度，必须允许横向排开且不折行 */
  display: flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
}
.dock__seq { font-weight: 400; }
.dock__type {
  font-weight: 400;
  font-size: var(--zf-text-xs);
  margin-left: 2px;
}
.dock__mini-prog {
  margin-left: 6px;
  font-weight: 400;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  font-variant-numeric: tabular-nums;
  /* ★ flex 子项默认 min-width:auto，不给 0 的话省略号永远不生效，
     会把「暂停/终止/展开」挤出 36px 的窄条 */
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}
.dock__tabs { display: flex; gap: 2px; }
.dock__tab {
  border: none;
  background: none;
  padding: 2px 8px;
  border-radius: var(--zf-radius-md);
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
  cursor: pointer;
}
.dock__tab.is-on {
  background: var(--zf-bg-subtle);
  color: var(--zf-text-primary);
  font-weight: 600;
}
.dock__badge {
  display: inline-block;
  margin-left: 4px;
  padding: 0 5px;
  border-radius: 999px;
  background: var(--zf-warning, #b88230);
  color: #fff;
  font-size: 11px;
  line-height: 15px;
  font-variant-numeric: tabular-nums;
}
.dock__headright {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
}

/* 收起态：一条 36px 的窄条，进度与命令都在 */
/* ★ 收起态的状态点：绿色脉动 = 在跑，橙色常亮 = 已暂停。
   它替代了原来那条 35px 的状态栏（36px 总高根本放不下两行）。 */
.dock__dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--zf-primary, #2f6bd8);
  animation: dock-pulse 1.2s ease-in-out infinite;
}
.dock__dot.is-paused {
  background: var(--zf-warning, #b88230);
  animation: none;
}
@keyframes dock-pulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.3; }
}

.dock__body {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 0 var(--zf-space-3) var(--zf-space-2);
}
.dock__suggest { overflow-y: auto; }
.dock__ctrl {
  display: flex;
  align-items: center;
  gap: var(--zf-space-3);
  flex: none;
}
.dock__primary { display: flex; gap: var(--zf-space-1); flex: none; }
.dock__bar { flex: 1; min-width: 0; }
.dock__counts {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--zf-space-2);
  margin-top: 2px;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  flex-wrap: wrap;
}
.dock__now { font-variant-numeric: tabular-nums; white-space: nowrap; }
.dock__stat {
  display: inline-flex;
  gap: 4px;
  align-items: baseline;
  font-variant-numeric: tabular-nums;
  /* ★ 「5 跳过」不能在「跳/过」之间断行（截图 02 抓到），
     整组要么一起换行、要么整体省略。 */
  white-space: nowrap;
  flex: none;
}
.dock__stat b { color: var(--zf-text-primary); font-weight: 600; }
.dock__stat-bad { color: var(--zf-danger, #c45656); }
.dock__hint {
  margin: 0;
  font-size: var(--zf-text-xs);
  color: var(--zf-warning, #b88230);
}
.dock__opts {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  flex-wrap: wrap;
  flex: none;
}

.dock__list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
}
/* ★ 批改记录页签：上面一行说明（记录是服务端事实，刷新不丢），下面复用 .arow 网格 */
.dock__recs {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.dock__recbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-2);
  flex: none;
  font-size: var(--zf-text-xs);
}
.arow {
  display: grid;
  grid-template-columns: 24px minmax(92px, 1.1fr) 70px 100px 40px 92px;
  align-items: center;
  gap: 2px var(--zf-space-2);
  padding: 4px var(--zf-space-2);
  border-bottom: 1px solid var(--zf-border-subtle);
  font-size: var(--zf-text-sm);
}
.arow:last-child { border-bottom: none; }
.arow--running { background: var(--zf-bg-hover); }
/* ★ 焦点行 = 预览里正在看的那份：左侧主色条 + 浅底。
   它是「当前任务」的唯一视觉锚点，不能只靠排在第一行来表达
   （老师滚动后第一行会离开视野）。 */
.arow.is-focus {
  position: relative;
  background: color-mix(in srgb, var(--zf-primary, #5b6cff) 7%, transparent);
}
.arow.is-focus::before {
  content: '';
  position: absolute;
  left: 0;
  top: 2px;
  bottom: 2px;
  width: 2px;
  border-radius: 1px;
  background: var(--zf-primary, #5b6cff);
}
.arow--failed {
  background: color-mix(in srgb, var(--zf-danger, #c45656) 8%, transparent);
}
/* 记录里「待复核」的行：淡橙底，与队列里的 review 行同一视觉语言 */
.arow--review {
  background: color-mix(in srgb, var(--zf-warning, #b88230) 7%, transparent);
}
.arow__idx {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
  text-align: right;
  font-variant-numeric: tabular-nums;
}
/* ★ 学号与姓名**同一行**、中间留固定空隙（2026-11-21 用户要求）：
   上下两行时 gaze 要跳两次，而核对「这一份是谁」只该看一眼。
   学号定宽 + 等宽数字，让上下行的姓名左边缘对齐 —— 否则
   学号位数不同（8 位/6 位）会让姓名参差不齐。 */
.arow__who {
  display: flex;
  align-items: baseline;
  gap: 10px;
  min-width: 0;
}
.arow__name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--zf-text-primary);
}
.arow__no {
  flex: none;
  min-width: 72px;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
  font-variant-numeric: tabular-nums;
}
.arow__score {
  font-variant-numeric: tabular-nums;
  font-weight: 600;
  color: var(--zf-text-primary);
  text-align: right;
}
.arow__max {
  font-weight: 400;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}
/* 待复核：不显示分数，只写「待定」，与「未给 0 分」的说明保持一致 */
.arow__pending {
  font-size: var(--zf-text-xs);
  font-weight: 400;
  color: var(--zf-warning, #b88230);
}
.arow__tag { justify-self: start; }
.arow__time {
  font-size: var(--zf-text-xs);
  text-align: right;
  font-variant-numeric: tabular-nums;
}
.arow__ops { display: flex; gap: 6px; }
.arow__jump {
  border: none;
  background: none;
  padding: 0;
  font-size: var(--zf-text-xs);
  color: var(--zf-primary, #2f6bd8);
  cursor: pointer;
}
.arow__jump:disabled { color: var(--zf-text-tertiary); cursor: not-allowed; }
.arow__jump--retry { color: var(--zf-warning, #b88230); }
.arow__read {
  grid-column: 2 / -1;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
  min-width: 0;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}
.arow__text {
  color: var(--zf-text-primary);
  font-family: var(--zf-font-mono, ui-monospace, monospace);
  word-break: break-all;
}
.arow__conf { flex: none; }
.arow__why {
  color: var(--zf-text-tertiary);
  line-height: 1.5;
  width: 100%;
}
.arow__spin {
  flex: none;
  width: 12px;
  height: 12px;
  border: 2px solid var(--zf-border);
  border-top-color: var(--zf-primary, #2f6bd8);
  border-radius: 50%;
  animation: dock-spin 0.7s linear infinite;
}
@keyframes dock-spin { to { transform: rotate(360deg); } }

.dock__foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-3);
  flex-wrap: wrap;
  flex: none;
}
.dock__msg {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  text-align: left;
}
.dock__footbtns { display: flex; gap: var(--zf-space-2); }
</style>
