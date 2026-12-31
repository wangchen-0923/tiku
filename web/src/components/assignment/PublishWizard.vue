<script setup lang="ts">
/**
 * 作业发布向导（2026-12-04）。
 *
 * ★★ 为什么要有向导，而不是在详情页直接给一颗「发布」：
 *   发布会被四种原因拦下 —— 试卷没定稿、没绑答题卡、卡与卷对不上、
 *   时间窗已经过去。原来这些判断分散在三处（页头按钮、下方提示条、
 *   丢给后端 409 再解释），老师点一次才知道缺什么，补完再点一次。
 *   向导把「缺什么、在哪补」收进三步，检查结果本身就是操作入口。
 *
 * ★ 第二步只放**发布前真的需要**的四项：答题卡、时间窗、两个乱序。
 *   其它设置（可见性、及格线、精准练习）发布后也能改，不挡发布，
 *   放进来只会让「发布」这件事看起来更重。
 *
 * ★★ 发布结果必须给出**产出物**：学生入口链接与二维码。
 *   没有它，发布成功了学生也进不来 —— 那是「发布」这个动作的唯一产出。
 */
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import QRCode from 'qrcode.vue'
import { useRouter } from 'vue-router'

import * as A from '@/api/assignment'
import { getPaper, PAPER_STATUS_LABEL } from '@/api/paper'
import type { PaperDetail } from '@/api/paper'
import * as S from '@/api/sheet'
import { getClassroom } from '@/api/org'
import { useAssignmentStore } from '@/stores/assignment'

const props = defineProps<{
  modelValue: boolean
  assignmentId: number
}>()
const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'published'): void
}>()

const store = useAssignmentStore()
const router = useRouter()

const open = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

const step = ref(0)
const paper = ref<PaperDetail | null>(null)
const paperLoading = ref(false)
const templates = ref<S.BindingReport['candidates']>([])
/** 班级人数：草稿阶段作业还没有名单行，用班级本身的人数判断 */
const rosterTotal = ref<number | null>(null)
const templatesLoading = ref(false)
const savingSettings = ref(false)

/** 第二步的本地草稿：进向导时从详情拷一份，点「保存并继续」才落库 */
const draft = ref({
  sheetId: null as number | null,
  startAt: null as Date | null,
  endAt: null as Date | null,
  shuffleQuestions: false,
  shuffleOptions: false,
  autoGrade: false,
})

const detail = computed(() => store.detail)

function syncDraft(): void {
  const d = detail.value
  if (!d) return
  draft.value = {
    sheetId: d.sheet_template_id,
    startAt: d.start_at ? new Date(d.start_at) : null,
    endAt: d.end_at ? new Date(d.end_at) : null,
    shuffleQuestions: d.shuffle_questions,
    shuffleOptions: d.shuffle_options,
    autoGrade: d.auto_grade_on_submit,
  }
}

watch(
  () => props.modelValue,
  async (on) => {
    if (!on) return
    step.value = 0
    result.value = 'idle'
    syncDraft()
    if (detail.value) void loadPaper()
    if (!templates.value.length) void loadTemplates()
    void loadRoster()
  },
  { immediate: true },
)

watch(
  () => props.assignmentId,
  () => {
    paper.value = null
    rosterTotal.value = null
    result.value = 'idle'
  },
)

watch(detail, () => {
  if (!open.value || step.value === 0) syncDraft()
})

async function loadPaper(): Promise<void> {
  const id = detail.value?.paper_id
  if (!id) return
  paperLoading.value = true
  try {
    paper.value = await getPaper(id)
  } catch {
    paper.value = null
  } finally {
    paperLoading.value = false
  }
}

async function loadRoster(): Promise<void> {
  const cid = detail.value?.classroom_id
  if (!cid) return
  try {
    const c = await getClassroom(cid)
    // ★ 草稿阶段 assignment.stats.total 恒为 0（名单行要到发布才建），
    //   用它判断「班里有学生」会天天误报。班级自己的 student_count 才对。
    rosterTotal.value = c.student_count ?? null
  } catch {
    rosterTotal.value = null
  }
}

async function loadTemplates(): Promise<void> {
  const pid = detail.value?.paper_id
  if (!pid) return
  templatesLoading.value = true
  try {
    const rep = await S.getBindingReport(pid)
    templates.value = rep.candidates ?? []
  } catch {
    templates.value = []
  } finally {
    templatesLoading.value = false
  }
}

/* ── 检查项 ───────────────────────────────────────────── */

type State = 'ok' | 'todo' | 'warn'
interface Check {
  key: string
  label: string
  state: State
  detail: string
  /** 点这一行要去做什么 */
  action?: { text: string; run: () => void }
}

const paperFinalized = computed(() => paper.value?.status === 'FINALIZED')

const windowState = computed<'ok' | 'past' | 'invalid'>(() => {
  const s = draft.value.startAt
  const e = draft.value.endAt
  if (!s || !e) return 'invalid'
  if (e.getTime() <= s.getTime()) return 'invalid'
  if (e.getTime() <= Date.now()) return 'past'
  return 'ok'
})

const blockingNow = computed(() => {
  if (detail.value && detail.value.sheet_validation
    && !detail.value.sheet_validation.ok) return true
  return false
})

function jumpToSettings(): void {
  step.value = 1
}

const checks = computed<Check[]>(() => {
  const d = detail.value
  if (!d) return []
  const out: Check[] = []

  out.push({
    key: 'paper',
    label: '试卷已定稿',
    state: paperLoading.value ? 'warn' : paperFinalized.value ? 'ok' : 'todo',
    detail: paperLoading.value
      ? '正在读取试卷状态…'
      : paperFinalized.value
        ? `${d.paper_title}（${PAPER_STATUS_LABEL[paper.value?.status ?? ''] ?? '已定稿'}）`
        : `试卷还是「${PAPER_STATUS_LABEL[paper.value?.status ?? ''] ?? '草稿'}」，未定稿的卷子不能发布。`,
    action: paperFinalized.value || paperLoading.value
      ? undefined
      : {
          text: '去组卷定稿',
          run: () => router.push({ name: 'PaperCompose', params: { id: d.paper_id } }),
        },
  })

  const isOnlineShuffle =
    !d.sheet_template_id && (d.shuffle_questions || d.shuffle_options)
  const sheetOk = isOnlineShuffle || (!!d.sheet_template_id && !blockingNow.value)
  out.push({
    key: 'sheet',
    label: isOnlineShuffle ? '作答模式（纯线上逐生乱序）' : '答题卡已绑定且与试卷一致',
    state: sheetOk ? 'ok' : 'todo',
    detail: isOnlineShuffle
      ? '已开启逐生乱序（纯线上作答，无需绑定答题卡；如需线下扫描请先关闭乱序并绑卡）。'
      : !d.sheet_template_id
        ? '还没绑定答题卡；线下扫描必须绑卡，纯线上可开启逐生乱序后发布。'
        : blockingNow.value
          ? `卡与卷对不上：${d.sheet_validation?.blocking?.[0]?.message ?? '存在阻断项'}`
          : `${d.sheet_template_name} v${d.sheet_template_version}`,
    action: sheetOk ? undefined : { text: '去绑定或设乱序', run: jumpToSettings },
  })

  out.push({
    key: 'window',
    label: '时间窗可作答',
    state: windowState.value === 'ok' ? 'ok'
      : windowState.value === 'past' ? 'todo' : 'warn',
    detail: windowState.value === 'ok'
      ? '起止时间合法，且尚未截止。'
      : windowState.value === 'past'
        ? '结束时间已经过去，发布后学生也进不来。'
        : '起止时间不完整或顺序颠倒。',
    action: windowState.value === 'ok' ? undefined : { text: '去设置', run: jumpToSettings },
  })

  const total = rosterTotal.value ?? d.stats?.total ?? 0
  out.push({
    key: 'roster',
    label: '班级有学生',
    state: total > 0 ? 'ok' : 'warn',
    detail: total > 0
      ? `本班 ${total} 人；未绑账号的学生会自动建身份行，不挡发布。`
      : '班里还没有学生，发布后也没有人能答。',
    action: total > 0 ? undefined : {
      text: '去班级',
      run: () => router.push({
        path: '/classrooms', query: { c: String(d.classroom_id), mode: 'roster' },
      }),
    },
  })

  return out
})

const todoCount = computed(() => checks.value.filter((c) => c.state === 'todo').length)

/* ── 第二步：保存设置 ─────────────────────────────────── */

const sheetLocked = computed(
  () =>
    !!detail.value?.sheet_template_id &&
    detail.value?.sheet_validation?.ok === true,
)

async function saveSettings(): Promise<boolean> {
  const d = detail.value
  if (!d) return false
  if (!draft.value.startAt || !draft.value.endAt) {
    ElMessage.warning('请填写完整的起止时间')
    return false
  }
  if (draft.value.startAt.getTime() >= draft.value.endAt.getTime()) {
    ElMessage.warning('结束时间必须晚于开始时间')
    return false
  }
  savingSettings.value = true
  try {
    const switchingSheet =
      !!draft.value.sheetId && draft.value.sheetId !== d.sheet_template_id
    // ★ 选了答题卡且当前开着乱序时，自动同步关闭乱序，避免先存乱序再绑卡被后端 400 拦住
    const shufflePatch = d.sheet_template_id
      ? {}
      : switchingSheet
        ? { shuffle_questions: false, shuffle_options: false }
        : {
            shuffle_questions: draft.value.shuffleQuestions,
            shuffle_options: draft.value.shuffleOptions,
          }
    const ok = await store.save({
      start_at: draft.value.startAt.toISOString(),
      end_at: draft.value.endAt.toISOString(),
      auto_grade_on_submit: draft.value.autoGrade,
      ...shufflePatch,
    })
    if (!ok) {
      ElMessage.error(store.error || '保存失败')
      return false
    }
    if (switchingSheet && draft.value.sheetId) {
      await A.bindAssignmentSheet(d.id, draft.value.sheetId)
      await store.load(d.id)
      // 绑定后后端会重算一致性，重新拉一次详情才有 sheet_validation
    }
    return true
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '保存失败')
    return false
  } finally {
    savingSettings.value = false
  }
}

async function goNext(): Promise<void> {
  if (step.value === 0) {
    step.value = 1
    return
  }
  if (step.value === 1) {
    const ok = await saveSettings()
    if (!ok) return
    step.value = 2
    return
  }
  await doPublish()
}

/* ── 第三步：发布 ─────────────────────────────────────── */

const publishing = ref(false)
const result = ref<'idle' | 'ok' | 'blocked' | 'error'>('idle')

async function doPublish(): Promise<void> {
  if (publishing.value) return
  publishing.value = true
  result.value = 'idle'
  try {
    const r = await store.publish()
    if (r === 'ok') {
      result.value = 'ok'
      emit('published')
      ElMessage.success('已发布，学生可以扫码进入答题')
      return
    }
    result.value = r === 'need_bind' ? 'blocked' : 'error'
  } finally {
    publishing.value = false
  }
}

const entryUrl = computed(() => store.entryUrl)
const loopback = computed(() => A.isLoopbackOrigin())

/**
 * 阻断文案。
 *
 * ★ 后端那句「请先在作业详情绑定答题卡」是写给详情页的；在向导里
 *   「详情」就是当前这一步，照抄会让老师回去满页找。这里按原因换成人话，
 *   并把按钮直接落在能修的那一步。
 */
const blockedNeedsSheet = computed(() =>
  /答题卡/.test(store.publishHint?.text ?? store.error ?? ''),
)
const blockedTitle = computed(() =>
  blockedNeedsSheet.value
    ? '还没绑定答题卡，发布前需要先绑定'
    : (store.publishHint?.text || '发布被阻断'),
)

function fixBlocked(): void {
  result.value = 'idle'
  step.value = 1
}

async function copyEntry(): Promise<void> {
  try {
    await navigator.clipboard.writeText(entryUrl.value)
    ElMessage.success('链接已复制')
  } catch {
    ElMessage.warning('浏览器不允许自动复制，请手动选中链接')
  }
}

function goRoster(): void {
  const d = detail.value
  if (!d) return
  open.value = false
  void router.push({
    path: '/classrooms', query: { c: String(d.classroom_id), mode: 'roster' },
  })
}

/** 时间窗快捷：今晚 22:00 截止 / 明天 8:00–20:00 —— 覆盖大多数随堂与作业场景 */
function preset(kind: 'tonight' | 'tomorrow' | 'week'): void {
  const now = new Date()
  const at = (d: Date, h: number, m = 0): Date => {
    const x = new Date(d)
    x.setHours(h, m, 0, 0)
    return x
  }
  if (kind === 'tonight') {
    draft.value.startAt = now
    const target = at(now, 22)
    draft.value.endAt = target.getTime() <= now.getTime()
      ? at(new Date(now.getTime() + 86400000), 22)
      : target
  } else if (kind === 'tomorrow') {
    const t = new Date(now.getTime() + 86400000)
    draft.value.startAt = at(t, 8)
    draft.value.endAt = at(t, 20)
  } else {
    draft.value.startAt = now
    draft.value.endAt = at(new Date(now.getTime() + 7 * 86400000), 22)
  }
}
</script>

<template>
  <el-dialog
    v-model="open" width="720px" :close-on-click-modal="false"
    class="pw" destroy-on-close
  >
    <template #header>
      <div class="pw__head">
        <b>发布作业</b>
        <span v-if="detail" class="pw__sub">{{ detail.title }}</span>
      </div>
    </template>

    <el-steps :active="step" finish-status="success" simple class="pw__steps">
      <el-step title="检查" />
      <el-step title="绑定与设置" />
      <el-step title="发布" />
    </el-steps>

    <!-- ══ 第一步：检查 ══ -->
    <div v-if="step === 0" class="pw__body">
      <ul class="pw__checks">
        <li
          v-for="c in checks" :key="c.key"
          class="pw__check" :class="`is-${c.state}`"
        >
          <span class="pw__badge" aria-hidden="true">
            {{ c.state === 'ok' ? '✓' : c.state === 'warn' ? '!' : '·' }}
          </span>
          <div class="pw__checkmain">
            <b>{{ c.label }}</b>
            <p>{{ c.detail }}</p>
          </div>
          <el-button
            v-if="c.action" size="small" text type="primary"
            @click="c.action.run()"
          >
            {{ c.action.text }} ›
          </el-button>
        </li>
      </ul>
      <p v-if="todoCount" class="pw__note">
        还有 {{ todoCount }} 项要补。点右侧动作直接去补，补完回到这里会重新检查。
      </p>
    </div>

    <!-- ══ 第二步：绑定与设置 ══ -->
    <div v-else-if="step === 1" class="pw__body">
      <el-form label-width="96px" label-position="left">
        <el-form-item label="答题卡">
          <el-select
            v-model="draft.sheetId" clearable filterable
            :disabled="sheetLocked"
            :loading="templatesLoading" placeholder="选择一张已发布的答题卡"
            style="width: 100%"
          >
            <el-option
              v-for="t in templates" :key="t.template_id"
              :label="`${t.name} v${t.version}（${t.bindable ? '可绑定' : '不匹配'}）`"
              :value="t.template_id"
            />
          </el-select>
        </el-form-item>

        <el-form-item label="时间窗">
          <div class="pw__range">
            <el-date-picker
              v-model="draft.startAt" type="datetime"
              placeholder="开始" :clearable="false"
            />
            <span class="pw__dash">→</span>
            <el-date-picker
              v-model="draft.endAt" type="datetime"
              placeholder="结束" :clearable="false"
            />
          </div>
          <div class="pw__presets">
            <el-button size="small" text @click="preset('tonight')">今晚 22:00 截止</el-button>
            <el-button size="small" text @click="preset('tomorrow')">明天 8:00–20:00</el-button>
            <el-button size="small" text @click="preset('week')">一周后截止</el-button>
          </div>
        </el-form-item>

        <template v-if="!detail?.sheet_template_id && !draft.sheetId">
          <el-form-item label="题目乱序">
            <el-switch v-model="draft.shuffleQuestions" />
          </el-form-item>
          <el-form-item label="选项乱序">
            <el-switch v-model="draft.shuffleOptions" />
          </el-form-item>
        </template>

        <el-form-item label="交卷自动批改">
          <el-switch v-model="draft.autoGrade" />
        </el-form-item>
      </el-form>
    </div>

    <!-- ══ 第三步：确认发布 ══ -->
    <div v-else class="pw__body">
      <template v-if="result !== 'ok'">
        <dl class="pw__summary">
          <div><dt>班级</dt><dd>{{ detail?.classroom_name }}</dd></div>
          <div><dt>试卷</dt><dd>{{ detail?.paper_title }}</dd></div>
          <div>
            <dt>答题卡</dt>
            <dd>{{ detail?.sheet_template_name || '未绑定（纯线上）' }}
              <span v-if="detail?.sheet_template_version">v{{ detail.sheet_template_version }}</span>
            </dd>
          </div>
          <div>
            <dt>作答模式</dt>
            <dd>
              {{ detail?.sheet_template_id ? '线下扫描 / 线上' : (draft.shuffleQuestions || draft.shuffleOptions ? '纯线上（逐生乱序）' : '纯线上') }}
              · {{ draft.autoGrade ? '交卷自动批改' : '人工/手动批改' }}
            </dd>
          </div>
          <div>
            <dt>时间窗</dt>
            <dd>
              {{ draft.startAt?.toLocaleString() }} –
              {{ draft.endAt?.toLocaleString() }}
            </dd>
          </div>
        </dl>

        <!-- ★ 阻断与失败合成一个提示块：两者的区别只在语气（warning/error），
             而「缺答题卡」这类**可照做**的原因必须给出跳转按钮，
             不能因为后端返回的是 400 就只丢一句红字。 -->
        <el-alert
          v-if="result === 'blocked' || result === 'error'"
          :type="result === 'blocked' || blockedNeedsSheet ? 'warning' : 'error'"
          :closable="false" show-icon
          :title="blockedNeedsSheet
            ? blockedTitle
            : (store.publishHint?.text || store.error || '发布失败，可重试')"
        >
          <ul v-if="store.publishHint?.items.length" class="pw__items">
            <li v-for="(t, i) in store.publishHint.items.slice(0, 8)" :key="i">{{ t }}</li>
          </ul>
          <el-button
            v-if="blockedNeedsSheet" size="small" class="pw__fix"
            @click="fixBlocked"
          >
            去绑定答题卡
          </el-button>
          <el-button
            v-else-if="result === 'blocked'" size="small" class="pw__fix"
            @click="goRoster"
          >
            去班级名册处理
          </el-button>
        </el-alert>
      </template>

      <div v-else class="pw__done">
        <b>已发布</b>
        <div class="pw__done-row">
          <div class="pw__qr">
            <QRCode :value="entryUrl" :size="140" level="M" />
          </div>
          <div class="pw__done-info">
            <div class="pw__entry">
              <code>{{ entryUrl }}</code>
              <el-button size="small" @click="copyEntry">复制</el-button>
              <el-button size="small" tag="a" :href="entryUrl" target="_blank">打开</el-button>
            </div>
            <el-alert
              v-if="loopback"
              type="warning"
              :closable="false"
              show-icon
              title="当前为本机地址，学生手机无法扫码访问，请改用局域网 IP 打开页面"
              style="margin-top: 8px"
            />
          </div>
        </div>
      </div>
    </div>

    <template #footer>
      <div class="pw__footer">
        <el-button v-if="step > 0 && result !== 'ok'" @click="step -= 1">上一步</el-button>
        <span class="pw__sp"></span>
        <el-button v-if="result !== 'ok'" @click="open = false">
          {{ step === 2 ? '稍后发布' : '取消' }}
        </el-button>
        <el-button
          v-if="result === 'ok'" type="primary" @click="open = false"
        >
          完成
        </el-button>
        <el-button
          v-else-if="step < 2"
          type="primary" :loading="savingSettings" @click="goNext"
        >
          {{ step === 0 ? '下一步：绑定与设置' : '保存并继续' }}
        </el-button>
        <el-button
          v-else type="primary" :loading="publishing" @click="doPublish"
        >
          {{ result === 'idle' ? '确认发布' : '重试发布' }}
        </el-button>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.pw__head { display: flex; align-items: baseline; gap: 10px; }
.pw__head b { font-size: var(--zf-text-lg); }
.pw__sub { color: var(--zf-text-tertiary); font-size: var(--zf-text-sm); }
.pw__steps { margin-bottom: var(--zf-space-5); }
.pw__body { min-height: 260px; }

.pw__checks { margin: 0; padding: 0; list-style: none; display: grid; gap: 8px; }
.pw__check {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 12px 14px;
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-surface);
}
.pw__check.is-todo { border-color: #f0c9a8; background: #fffaf4; }
.pw__check.is-warn { border-color: var(--zf-border); background: var(--zf-bg-subtle); }

.pw__badge {
  flex: none;
  width: 20px; height: 20px;
  display: grid; place-items: center;
  border-radius: 50%;
  font-size: 12px;
  font-weight: 600;
  color: #fff;
  background: var(--zf-success, #15805f);
}
.pw__check.is-todo .pw__badge { background: #d97706; }
.pw__check.is-warn .pw__badge { background: var(--zf-text-tertiary); }

.pw__checkmain { flex: 1; min-width: 0; }
.pw__checkmain b { display: block; font-size: var(--zf-text-sm); }
.pw__checkmain p {
  margin: 2px 0 0;
  color: var(--zf-text-secondary);
  font-size: var(--zf-text-xs);
  line-height: 1.6;
}

.pw__note { margin: 14px 0 0; color: var(--zf-text-secondary); font-size: var(--zf-text-sm); }
.pw__hint { margin: 4px 0 0; color: var(--zf-text-tertiary); font-size: var(--zf-text-xs); }
/* 跟在开关后面的说明：同一行，但必须留出间距，否则像开关的标签 */
.pw__hint--inline { margin: 0 0 0 10px; }

.pw__range { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.pw__dash { color: var(--zf-text-tertiary); }
.pw__presets { display: flex; gap: 4px; margin-top: 2px; }

.pw__summary { margin: 0; display: grid; gap: 10px; }
.pw__summary > div { display: grid; grid-template-columns: 72px 1fr; gap: 10px; }
.pw__summary dt { color: var(--zf-text-tertiary); font-size: var(--zf-text-xs); }
.pw__summary dd { margin: 0; font-size: var(--zf-text-sm); }

.pw__items { margin: 6px 0 8px; padding-left: 18px; font-size: var(--zf-text-xs); }
.pw__fix { margin-top: 4px; }

.pw__done { display: grid; gap: 8px; }
.pw__done b { font-size: var(--zf-text-lg); color: var(--zf-success, #15805f); }
.pw__done p { margin: 0; font-size: var(--zf-text-sm); color: var(--zf-text-secondary); }
.pw__done-row { display: flex; gap: 16px; align-items: flex-start; flex-wrap: wrap; }
.pw__qr {
  flex: none;
  padding: 8px;
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-surface);
}
.pw__done-info { flex: 1; min-width: 240px; display: grid; gap: 8px; }
.pw__entry {
  display: flex; align-items: center; gap: 8px;
  padding: 8px 10px;
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-sm);
  background: var(--zf-bg-subtle);
}
.pw__entry code {
  flex: 1; min-width: 0;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  font-size: var(--zf-text-xs);
}

.pw__footer { display: flex; align-items: center; gap: 8px; }
.pw__sp { flex: 1; }
</style>
