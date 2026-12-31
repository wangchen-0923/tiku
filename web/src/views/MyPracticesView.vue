<script setup lang="ts">
/**
 * 学生空间「我的练习」· 学生端 H5。
 *
 * ★★ 学生端两种入口，签发同一种会话级令牌：
 *   ① 首次：班级练习码 + 学号 + 姓名认人 → 自助设密码；
 *   ② 之后：账号（或学号 + 班级码） + 密码登录；
 *   → 列出本人全部练习（待完成/已完成/已过期）→ 回看结果。
 *   这是闭环里学生「主动发现」的一等入口，与扫码答题页互补。
 *
 * ★ 令牌只用于列表与结果；点「去完成」跳原扫码链路 /s/{token}，
 *   在那里用 (任务, 学号) 绑定后取题作答，答题页零改动。
 *
 * ★ 共用手机：提供「切换学生 / 清除」，关标签页令牌即失效。
 */
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage } from 'element-plus'

import * as SP from '@/api/studentPractice'
import type { MineGroups } from '@/api/studentPractice'
import StudentGraphPanel from '@/components/knowledge/StudentGraphPanel.vue'

const route = useRoute()
const viewSection = ref<'practices' | 'graph'>('practices')

const code = ref(String(route.query.code ?? ''))
const studentNo = ref('')
const name = ref('')
const loading = ref(false)

/** 登录方式：账号密码（默认）/ 班级码认人（兼容首次进入）。 */
const mode = ref<'account' | 'code'>('account')
const account = ref('')
const password = ref('')
const loginCode = ref('')

/** 首次设密 / 改密。 */
const setupVisible = ref(false)
const newPassword = ref('')
const confirmPassword = ref('')
const oldPassword = ref('')
const setupLoading = ref(false)

const identity = ref<SP.StudentIdentity | null>(null)
const groups = ref<MineGroups>({ pending: [], completed: [], expired: [] })
const activeTab = ref<'pending' | 'completed' | 'expired'>('pending')

/** 结果弹层。 */
const resultVisible = ref(false)
const resultLoading = ref(false)
const result = ref<SP.PracticeResult | null>(null)

const currentList = computed(() => groups.value[activeTab.value] ?? [])
const counts = computed(() => ({
  pending: groups.value.pending.length,
  completed: groups.value.completed.length,
  expired: groups.value.expired.length,
}))

function applyMeta(): void {
  identity.value = SP.studentPracticeSession.meta()
}

async function doEnter(): Promise<void> {
  if (!code.value.trim() || !studentNo.value.trim() || !name.value.trim()) {
    ElMessage.warning('请填写班级练习码、学号和姓名')
    return
  }
  loading.value = true
  try {
    const res = await SP.enterPractice({
      entry_code: code.value.trim(),
      student_no: studentNo.value.trim(),
      name: name.value.trim(),
    })
    identity.value = {
      student_no: res.student_no,
      name: res.name,
      username: res.username,
      has_password: res.has_password,
    }
    setupVisible.value = false
    await loadMine()
  } catch (e) {
    ElMessage.error((e as Error).message || '认人失败，请核对信息')
  } finally {
    loading.value = false
  }
}

async function doLogin(): Promise<void> {
  if (!account.value.trim() || !password.value) {
    ElMessage.warning('请填写账号和密码')
    return
  }
  loading.value = true
  try {
    const res = await SP.loginStudent({
      account: account.value.trim(),
      password: password.value,
      entry_code: loginCode.value.trim() || undefined,
    })
    identity.value = {
      student_no: res.student_no,
      name: res.name,
      username: res.username,
      has_password: res.has_password,
    }
    password.value = ''
    setupVisible.value = false
    await loadMine()
  } catch (e) {
    ElMessage.error((e as Error).message || '登录失败，请核对账号和密码')
  } finally {
    loading.value = false
  }
}

async function doSetPassword(): Promise<void> {
  if (!newPassword.value || newPassword.value !== confirmPassword.value) {
    ElMessage.warning('两次输入的新密码不一致')
    return
  }
  setupLoading.value = true
  try {
    const res = await SP.setStudentPassword({
      new_password: newPassword.value,
      ...(identity.value?.has_password
        ? { old_password: oldPassword.value }
        : {}),
    })
    if (identity.value) {
      identity.value.username = res.username
      identity.value.has_password = true
    }
    newPassword.value = ''
    confirmPassword.value = ''
    oldPassword.value = ''
    setupVisible.value = false
    ElMessage.success('密码已设置，下次可直接用账号登录')
  } catch (e) {
    ElMessage.error((e as Error).message || '设置密码失败')
  } finally {
    setupLoading.value = false
  }
}

async function loadMine(): Promise<void> {
  loading.value = true
  try {
    groups.value = await SP.listMinePractices()
  } catch (e) {
    ElMessage.error((e as Error).message || '加载练习失败')
  } finally {
    loading.value = false
  }
}

function switchStudent(): void {
  SP.studentPracticeSession.clear()
  identity.value = null
  groups.value = { pending: [], completed: [], expired: [] }
  studentNo.value = ''
  name.value = ''
  account.value = ''
  password.value = ''
  loginCode.value = ''
  newPassword.value = ''
  confirmPassword.value = ''
  oldPassword.value = ''
  setupVisible.value = false
  mode.value = 'account'
}

function goAnswer(entryUrl: string): void {
  window.location.href = entryUrl
}

async function openResult(psId: number): Promise<void> {
  resultVisible.value = true
  resultLoading.value = true
  result.value = null
  try {
    result.value = await SP.getMyResult(psId)
  } catch (e) {
    ElMessage.error((e as Error).message || '读取结果失败')
    resultVisible.value = false
  } finally {
    resultLoading.value = false
  }
}

const fmtScore = (v: string | null) => (v === null ? '—' : Number(v).toFixed(1))
const fmtTime = (v: string | null) =>
  v ? new Date(v).toLocaleString('zh-CN', { hour12: false }) : '未设时限'

/** 知识点掌握度变化：后端 key 为 node_id，带 before/after/delta。 */
const masteryRows = computed(() => {
  const changes = result.value?.mastery_changes ?? {}
  return Object.entries(changes).map(([nodeId, v]) => ({
    nodeId,
    before: Number(v.before ?? 0),
    after: Number(v.after ?? 0),
    delta: Number(v.delta ?? 0),
  }))
})
const pct = (v: number) => `${Math.round(v * 100)}%`

onMounted(() => {
  applyMeta()
  if (identity.value) {
    void loadMine()
  }
})
</script>

<template>
  <div class="mine-page" :class="{ 'mine-page--wide': identity && identity.has_password && !setupVisible && viewSection === 'graph' }">
    <header class="mine-head">
      <h1>{{ viewSection === 'graph' ? '个人知识图谱' : '我的练习' }}</h1>
      <div v-if="identity" class="who">
        <el-radio-group
          v-if="identity.has_password && !setupVisible"
          v-model="viewSection"
          size="small"
        >
          <el-radio-button value="practices">我的练习</el-radio-button>
          <el-radio-button value="graph">知识图谱</el-radio-button>
        </el-radio-group>
        <span>{{ identity.name }} · {{ identity.student_no }}</span>
        <el-button
          v-if="identity.has_password"
          link
          type="primary"
          size="small"
          @click="setupVisible = true"
        >修改密码</el-button>
        <el-button link type="primary" size="small" @click="switchStudent">切换学生</el-button>
      </div>
    </header>

    <!-- 入口：无令牌时显示 -->
    <section v-if="!identity" class="card enter-card">
      <el-radio-group v-model="mode" class="mode-switch">
        <el-radio-button value="account">账号密码登录</el-radio-button>
        <el-radio-button value="code">班级码认人</el-radio-button>
      </el-radio-group>

      <el-form v-if="mode === 'account'" label-position="top" @submit.prevent="doLogin">
        <p class="tip">设置过密码后，用账号和密码进入；账号可在首次设密后查看。</p>
        <el-form-item label="账号">
          <el-input v-model="account" placeholder="stu-1-25251401 或 学号" clearable />
        </el-form-item>
        <el-form-item label="密码">
          <el-input v-model="password" type="password" show-password placeholder="你的密码" />
        </el-form-item>
        <el-form-item label="班级练习码（学号登录时建议填写）">
          <el-input v-model="loginCode" placeholder="选填：同学号跨校时必填" clearable />
        </el-form-item>
        <el-button type="primary" :loading="loading" class="enter-btn" @click="doLogin">
          登录
        </el-button>
      </el-form>

      <el-form v-else label-position="top" @submit.prevent="doEnter">
        <p class="tip">首次使用：输入班级练习码、学号和姓名认人，然后设置密码。</p>
        <el-form-item label="班级练习码">
          <el-input v-model="code" placeholder="老师发的班级练习码" clearable />
        </el-form-item>
        <el-form-item label="学号">
          <el-input v-model="studentNo" placeholder="你的学号" clearable />
        </el-form-item>
        <el-form-item label="姓名">
          <el-input v-model="name" placeholder="你的姓名" clearable />
        </el-form-item>
        <el-button type="primary" :loading="loading" class="enter-btn" @click="doEnter">
          进入我的练习
        </el-button>
      </el-form>
    </section>

    <!-- 首次设密 / 改密 -->
    <section v-else-if="identity && (!identity.has_password || setupVisible)" class="card setup-card">
      <h2>{{ identity.has_password ? '修改密码' : '首次使用，请设置密码' }}</h2>
      <p v-if="!identity.has_password" class="tip">
        设置后下次可直接用账号登录；账号：<b>{{ identity.username || '设置完成后显示' }}</b>
      </p>
      <el-form label-position="top" @submit.prevent="doSetPassword">
        <el-form-item v-if="identity.has_password" label="原密码">
          <el-input v-model="oldPassword" type="password" show-password placeholder="当前密码" />
        </el-form-item>
        <el-form-item label="新密码">
          <el-input v-model="newPassword" type="password" show-password placeholder="至少 8 位，避免使用常见密码" />
        </el-form-item>
        <el-form-item label="确认新密码">
          <el-input v-model="confirmPassword" type="password" show-password placeholder="再输入一次新密码" />
        </el-form-item>
        <div class="setup-actions">
          <el-button type="primary" :loading="setupLoading" @click="doSetPassword">
            保存密码
          </el-button>
          <el-button v-if="identity.has_password" @click="setupVisible = false">取消</el-button>
        </div>
      </el-form>
    </section>

    <!-- 列表 / 个人图谱：有令牌后显示 -->
    <template v-else>
      <StudentGraphPanel
        v-if="viewSection === 'graph'"
        :pending-count="counts.pending"
        @go-practices="viewSection = 'practices'"
      />
      <template v-else>
      <el-tabs v-model="activeTab" class="tabs">
        <el-tab-pane name="pending" :label="`待完成 (${counts.pending})`" />
        <el-tab-pane name="completed" :label="`已完成 (${counts.completed})`" />
        <el-tab-pane name="expired" :label="`已过期 (${counts.expired})`" />
      </el-tabs>

      <div v-loading="loading" class="list">
        <div v-if="!currentList.length" class="empty">
          <template v-if="activeTab === 'pending'">
            没有待完成练习。扫老师发的练习码，或向老师确认班级练习码。
          </template>
          <template v-else-if="activeTab === 'completed'">
            还没有已完成练习；提交后会出现在这里。
          </template>
          <template v-else>没有已过期练习。</template>
        </div>
        <div v-for="p in currentList" :key="p.id" class="card practice-card">
          <div class="card-head">
            <h3>{{ p.title }}</h3>
            <el-tag size="small" :type="p.status === 'COMPLETED' ? 'success' : p.status === 'EXPIRED' ? 'info' : 'primary'">
              {{ p.status === 'COMPLETED' ? '已完成' : p.status === 'EXPIRED' ? '已过期' : '待完成' }}
            </el-tag>
          </div>
          <div class="meta">
            <span>编号 {{ p.serial_no }}</span>
            <span>{{ p.item_count }} 题</span>
            <span>截止 {{ fmtTime(p.end_at) }}</span>
          </div>
          <div class="card-actions">
            <el-button
              v-if="p.status === 'PUBLISHED'"
              type="primary"
              size="small"
              @click="goAnswer(p.entry_url)"
            >
              去完成
            </el-button>
            <el-button
              v-if="p.status === 'COMPLETED'"
              size="small"
              @click="openResult(p.id)"
            >
              看结果
            </el-button>
          </div>
        </div>
      </div>
      </template>
    </template>

    <!-- 结果弹层 -->
    <el-dialog v-model="resultVisible" title="练习结果" width="90%" class="result-dialog">
      <div v-loading="resultLoading">
        <template v-if="result">
          <p class="result-sum">
            得分 <b>{{ fmtScore(result.total_score) }}</b>
            · 共 {{ result.items.length }} 题
          </p>
          <ul class="result-list">
            <li v-for="it in result.items" :key="it.seq">
              <span class="rseq">第{{ it.seq }}题</span>
              <template v-if="it.needs_review">
                <span class="review">待教师复核</span>
              </template>
              <template v-else>
                <span :class="it.is_correct ? 'right' : 'wrong'">
                  {{ it.is_correct ? '正确' : '错误' }}
                </span>
                <span>{{ fmtScore(it.score) }} / {{ fmtScore(it.max_score) }}</span>
              </template>
              <span v-if="it.error_reasons?.length" class="reasons">
                {{ it.error_reasons.join('、') }}
              </span>
            </li>
          </ul>
          <div v-if="masteryRows.length" class="mastery-box">
            <h4 class="mastery-title">知识点掌握度变化</h4>
            <div v-for="row in masteryRows" :key="row.nodeId" class="mastery-row">
              <span class="mnode">知识点 {{ row.nodeId }}</span>
              <span class="mchange">{{ pct(row.before) }} → {{ pct(row.after) }}</span>
              <span class="mdelta">+{{ pct(row.delta) }}</span>
            </div>
          </div>
        </template>
      </div>
    </el-dialog>
  </div>
</template>

<style scoped>
.mine-page { max-width: 640px; margin: 0 auto; padding: 16px; transition: max-width .2s ease; }
.mine-page--wide { max-width: 1220px; }
.mine-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 16px; }
.mine-head h1 { margin: 0; font-size: 20px; }
.who { display: flex; align-items: center; gap: 8px; font-size: 13px; color: var(--zf-text-secondary); }
.card { background: var(--zf-bg-surface); border: 1px solid var(--zf-border); border-radius: 10px; padding: 16px; }
.enter-card .tip { margin: 0 0 12px; font-size: 13px; color: var(--zf-text-secondary); }
.enter-btn { width: 100%; }
.mode-switch { margin-bottom: 16px; }
.setup-card { margin-bottom: 16px; }
.setup-card h2 { margin: 0 0 8px; font-size: 16px; }
.setup-actions { display: flex; gap: 8px; }
.tabs { margin-bottom: 8px; }
.list { display: flex; flex-direction: column; gap: 10px; }
.practice-card .card-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.practice-card h3 { margin: 0; font-size: 15px; }
.meta { display: flex; gap: 12px; flex-wrap: wrap; font-size: 12px; color: var(--zf-text-secondary); margin: 10px 0; }
.card-actions { display: flex; gap: 8px; }
.empty { text-align: center; color: var(--zf-text-secondary); padding: 40px 0; font-size: 13px; }
.result-sum { font-size: 14px; }
.result-sum b { font-size: 20px; color: var(--zf-brand); }
.result-list { list-style: none; margin: 12px 0; padding: 0; }
.result-list li { display: flex; gap: 10px; align-items: center; padding: 8px 0; border-bottom: 1px dashed var(--zf-border); font-size: 13px; }
.rseq { color: var(--zf-text-secondary); min-width: 52px; }
.right { color: #16a34a; }
.wrong { color: #dc2626; }
.review { color: #d97706; }
.reasons { color: var(--zf-text-secondary); flex: 1; }
.mastery { font-size: 12px; color: var(--zf-text-secondary); }
.mastery-box { margin-top: 14px; padding: 12px; background: var(--zf-bg-surface); border: 1px solid var(--zf-border); border-radius: 8px; }
.mastery-title { margin: 0 0 8px; font-size: 13px; }
.mastery-row { display: flex; align-items: center; gap: 10px; padding: 5px 0; font-size: 12px; border-bottom: 1px dashed var(--zf-border); }
.mastery-row:last-child { border-bottom: none; }
.mnode { flex: 1; color: var(--zf-text-secondary); }
.mchange { color: var(--zf-text-secondary); }
.mdelta { color: #16a34a; font-weight: 600; min-width: 44px; text-align: right; }
</style>
