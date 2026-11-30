<script setup lang="ts">
/**
 * 教师账号（`/settings/teachers`）。
 *
 * ★★ 为什么这一页是学校平台账户的**主界面**：
 *
 *   2026-10-21 规则改版：学校不统一建班级，只授权教师账号；
 *   班级由教师自己建，教师只看自己的数据。
 *
 *   于是学校的职责被收窄成一句话 —— **给老师开账号**。
 *   这一页就是那句话的界面。没有它，新规则下的学校账户
 *   一个动作都做不了（班级页他虽然能看到，但不该由他建）。
 *
 * ★★ 页面上四件事，对应教师生命周期的四个节点：
 *
 *   1. 入职  → 新建账号（用户名 + 初始密码 + 姓名）
 *   2. 在岗  → 改姓名/手机、重置密码
 *   3. 调岗  → 改角色（教师 ↔ 学校平台账户，受等级限制）
 *   4. 离职  → **先移交资产，再停用**（顺序不能反）
 *
 *   ★ 第 4 条的顺序是刻意的：先停用会让 `transfer_assets` 找不到
 *     源账号（它只认 `deleted_at IS NULL` 的行），只能先恢复再移交。
 *     界面上的按钮排列就是按这个顺序放的。
 */
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import * as A from '@/api/accounts'
import * as B from '@/api/billing'
import { ApiError } from '@/api/http'

const users = ref<A.AccountUser[]>([])
const total = ref(0)
const loading = ref(false)
const error = ref('')
const keyword = ref('')
const onlyActive = ref(true)
const page = ref(1)
const pageSize = 20

/**
 * 积分（批次 D）。
 *
 * ★ 为什么单独拉一次 `/billing/org/accounts/` 而不是塞进账号列表序列化器：
 *   积分是 billing 域的数据，挂到 `UserSerializer` 上会让**每一次**
 *   读用户（登录、`/auth/me/`、学生名册）都多带一份计费字段。
 *   这一页的账号数是个位数到几十，多一次请求比全站多一个字段便宜。
 */
const creditMap = ref<Map<number, B.OrgAccountRow>>(new Map())
const creditError = ref('')
/** 角色默认月配额（弹窗里显示「跟随角色默认是多少」） */
const roleDefault = ref<string | null>(null)

// ── 新建 / 编辑 ──
const formVisible = ref(false)
const formMode = ref<'create' | 'edit'>('create')
const editing = ref<A.AccountUser | null>(null)
const saving = ref(false)
const form = reactive({
  username: '',
  password: '',
  real_name: '',
  phone: '',
  role: 'TEACHER',
})

// ── 重置密码 ──
const pwdVisible = ref(false)
const pwdTarget = ref<A.AccountUser | null>(null)
const pwdValue = ref('')

// ── 移交 ──
const transferVisible = ref(false)
const transferSource = ref<A.AccountUser | null>(null)
const transferTo = ref<number | null>(null)
const transferReason = ref('')

// ── 积分（批次 D）──
const quotaVisible = ref(false)
/** 弹窗针对谁；`null` = 批量（顶部按钮进入） */
const quotaTarget = ref<A.AccountUser | null>(null)
/** 是否「应用到全部教师」 */
const quotaApplyAll = ref(false)
/** 是否跟随「积分规则」里的角色默认（= 后端 `monthly_quota: null`） */
const quotaFollowRole = ref(true)
const quotaValue = ref(0)
const quotaSaving = ref(false)

/** 接收人候选：同列表里的其他在岗账号（学生身份行不在列表里） */
const transferCandidates = computed(() =>
  users.value.filter(
    (u) => u.is_active !== false && u.id !== transferSource.value?.id,
  ),
)

const quotaTitle = computed(() => {
  const u = quotaTarget.value
  if (!u) return '批量设积分'
  return `${u.real_name || u.username} 的积分`
})

function errMsg(e: unknown): string {
  if (e instanceof ApiError) return e.message
  return e instanceof Error ? e.message : '请求失败'
}

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const r = await A.listAccounts({
      keyword: keyword.value.trim(),
      isActive: onlyActive.value ? true : undefined,
      page: page.value,
      pageSize,
    })
    // ★ 信封字段是 `items` / `total`（`ZfJSONRenderer` 包装过的），
    //   不是 DRF 默认的 `results` / `count`。
    users.value = r.items
    total.value = r.total
  } catch (e) {
    error.value = errMsg(e)
  } finally {
    loading.value = false
  }
  // 积分单独拉：它失败了不该让整页「账号都没了」
  await loadCredits()
}

/**
 * 拉全校积分账户。
 *
 * ★ 失败时把 `creditError` 显示在列里，**不**把余额当 0 显示 ——
 *   「余额 0」和「没读到」在界面上长得一样，管理员会以为教师真的没分了。
 */
async function loadCredits(): Promise<void> {
  creditError.value = ''
  try {
    const r = await B.getOrgAccounts()
    const m = new Map<number, B.OrgAccountRow>()
    for (const row of r.items) {
      if (row.user_id !== null) m.set(row.user_id, row)
    }
    creditMap.value = m
  } catch (e) {
    creditError.value = errMsg(e)
    // ★ 清空而不是保留上一次：留下旧的余额比空着更危险
    creditMap.value = new Map()
  }
}

function creditOf(userId: number): B.OrgAccountRow | undefined {
  return creditMap.value.get(userId)
}

/** `"200.0000"` → `"200"`；`"12.5000"` → `"12.5"` */
function fmtCredit(v: string | null | undefined): string {
  if (v === null || v === undefined || v === '') return '—'
  const n = Number(v)
  if (!Number.isFinite(n)) return v
  if (Number.isInteger(n)) return String(n)
  return n.toFixed(2).replace(/0+$/, '').replace(/\.$/, '')
}

/** 配额来源：只有手动设过才标记，默认值不加装饰 */
function quotaIsCustom(row: B.OrgAccountRow | undefined): boolean {
  return row?.quota_source === 'CUSTOM'
}

function search(): void {
  page.value = 1
  void load()
}

function onPage(p: number): void {
  page.value = p
  void load()
}

function openCreate(): void {
  formMode.value = 'create'
  editing.value = null
  Object.assign(form, {
    username: '', password: '', real_name: '', phone: '', role: 'TEACHER',
  })
  formVisible.value = true
}

function openEdit(u: A.AccountUser): void {
  formMode.value = 'edit'
  editing.value = u
  Object.assign(form, {
    username: u.username,
    password: '',
    real_name: u.real_name,
    phone: u.phone,
    role: u.role,
  })
  formVisible.value = true
}

async function submit(): Promise<void> {
  if (formMode.value === 'create') {
    if (!form.username.trim() || form.password.length < 8) {
      ElMessage.warning('用户名必填，密码至少 8 位')
      return
    }
  }
  saving.value = true
  try {
    if (formMode.value === 'create') {
      await A.createAccount({
        username: form.username.trim(),
        password: form.password,
        real_name: form.real_name.trim(),
        phone: form.phone.trim(),
        role: form.role,
      })
      ElMessage.success('账号已创建')
    } else if (editing.value) {
      // ★ 用户名不可改：它是登录凭据，改它等于换一个人。
      await A.updateAccount(editing.value.id, {
        real_name: form.real_name.trim(),
        phone: form.phone.trim(),
      })
      ElMessage.success('已保存')
    }
    formVisible.value = false
    await load()
  } catch (e) {
    ElMessage.error(errMsg(e))
  } finally {
    saving.value = false
  }
}

function openReset(u: A.AccountUser): void {
  pwdTarget.value = u
  pwdValue.value = ''
  pwdVisible.value = true
}

async function submitReset(): Promise<void> {
  if (!pwdTarget.value) return
  if (pwdValue.value.length < 8) {
    ElMessage.warning('密码至少 8 位')
    return
  }
  try {
    await A.resetPassword(pwdTarget.value.id, pwdValue.value)
    pwdVisible.value = false
    ElMessage.success('密码已重置，请当面告知该教师')
  } catch (e) {
    ElMessage.error(errMsg(e))
  }
}

async function disable(u: A.AccountUser): Promise<void> {
  try {
    const { value } = await ElMessageBox.prompt(
      `停用后「${u.real_name || u.username}」无法登录，已出的题、卷、班级仍在库里。\n`
        + '建议先「移交」再停用。',
      '停用账号',
      { inputPlaceholder: '停用原因（留空也可以）', confirmButtonText: '停用' },
    )
    await A.disableAccount(u.id, value || '')
    ElMessage.success('账号已停用')
    await load()
  } catch (e) {
    if (e === 'cancel' || e === 'close') return
    ElMessage.error(errMsg(e))
  }
}

function openTransfer(u: A.AccountUser): void {
  transferSource.value = u
  transferTo.value = null
  transferReason.value = ''
  transferVisible.value = true
}

async function submitTransfer(): Promise<void> {
  if (!transferSource.value || !transferTo.value) {
    ElMessage.warning('请选择接收人')
    return
  }
  try {
    const r = await A.transferAssets(
      transferSource.value.id, transferTo.value, transferReason.value,
    )
    transferVisible.value = false
    ElMessage.success(`已移交 ${r.total} 项资产`)
  } catch (e) {
    ElMessage.error(errMsg(e))
  }
}

// ══════════════════════════════════════════════════════════════
//  积分配置（批次 D）
// ══════════════════════════════════════════════════════════════

/**
 * 打开积分弹窗。
 *
 * @param u        针对的账号；`null` = 批量（顶部「批量设积分」）
 * @param applyAll 是否默认勾上「应用到全部教师」
 */
async function openQuota(
  u: A.AccountUser | null,
  applyAll = false,
): Promise<void> {
  quotaTarget.value = u
  quotaApplyAll.value = applyAll
  const row = u ? creditOf(u.id) : undefined
  // 没设过配额（`monthly_quota === null`）就是「跟随角色默认」
  quotaFollowRole.value = !row || row.monthly_quota === null
  quotaValue.value = row?.monthly_quota ? Number(row.monthly_quota) : 0
  quotaVisible.value = true
  // ★ 角色默认值懒加载：只有真打开弹窗才去问积分规则
  if (roleDefault.value === null) {
    try {
      const s = await B.getSettings()
      roleDefault.value = s.settings.credit_monthly_quota_teacher.value
    } catch {
      // 读不到就显示「未知」—— 但下面把它当前数字留空会说清原因
      roleDefault.value = ''
    }
  }
}

async function submitQuota(): Promise<void> {
  // ★ 三态映射（与后端 `monthly_quota` 的语义一一对应）：
  //   跟随角色默认 → null；不发放 → "0"；固定额度 → "200"
  const quota = quotaFollowRole.value ? null : String(quotaValue.value)

  if (!quotaFollowRole.value && quotaValue.value < 0) {
    ElMessage.warning('配额不能为负；不发放请填 0')
    return
  }
  if (!quotaFollowRole.value && !Number.isFinite(Number(quotaValue.value))) {
    ElMessage.warning('请填写数字')
    return
  }

  quotaSaving.value = true
  try {
    if (quotaApplyAll.value) {
      const r = await B.bulkSetQuota({
        monthly_quota: quota,
        applyAllTeachers: true,
      })
      ElMessage.success(`已更新 ${r.updated_count} 位教师的本月配额`)
    } else if (quotaTarget.value) {
      await B.setAccountQuota(quotaTarget.value.id, quota)
      ElMessage.success('已更新该教师的本月配额')
    } else {
      ElMessage.warning('没有指定要改谁')
      return
    }
    quotaVisible.value = false
    await loadCredits()
  } catch (e) {
    ElMessage.error(errMsg(e))
  } finally {
    quotaSaving.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="ta">
    <header class="zf-page-head">
      <div>
        <h1 class="zf-page-title">教师账号</h1>
        <p class="zf-page-desc">
          学校只负责<b>授权账号</b>；离职时<b>先移交、再停用</b>。
        </p>
      </div>
      <div class="ta__acts">
        <el-button @click="load">刷新</el-button>
        <el-button type="primary" @click="openCreate">新建教师账号</el-button>
      </div>
    </header>

    <el-alert
      v-if="error"
      type="error"
      :title="error"
      show-icon
      :closable="false"
      style="margin-bottom: 12px"
    />

    <section class="zf-card">
      <div class="zf-card__head">
        <h2 class="zf-card__title">账号</h2>
        <div class="ta__head-right">
          <el-button link type="primary" size="small" @click="openQuota(null, true)">
            批量设积分
          </el-button>
          <span class="zf-dim">{{ total }} 个</span>
        </div>
      </div>
      <div class="zf-card__body">
        <div class="ta__filters">
          <el-input
            v-model="keyword"
            size="small"
            placeholder="搜用户名 / 姓名 / 手机号"
            clearable
            style="max-width: 280px"
            @keyup.enter="search"
            @clear="search"
          />
          <el-checkbox v-model="onlyActive" @change="search">
            只看在岗
          </el-checkbox>
          <el-button size="small" @click="search">搜索</el-button>
        </div>

        <el-table
          v-loading="loading"
          :data="users"
          size="small"
          empty-text="还没有教师账号 —— 点右上角「新建教师账号」开始"
          style="width: 100%"
        >
          <el-table-column prop="username" label="用户名" width="150" />
          <el-table-column label="姓名" width="140">
            <template #default="{ row }">
              {{ row.real_name || '—' }}
            </template>
          </el-table-column>
          <el-table-column label="角色" width="130">
            <template #default="{ row }">
              <el-tag
                size="small"
                :type="row.role === 'TEACHER' ? 'info' : 'warning'"
              >
                {{ row.role_label || row.role }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="手机号" width="140">
            <template #default="{ row }">{{ row.phone || '—' }}</template>
          </el-table-column>
          <!-- ★ 积分（批次 D）：余额一格，本月已用/配额一格。
               两个数字必须同屏 —— 只看余额分不清「够用」还是「早就补过」。 -->
          <el-table-column label="积分" width="140">
            <template #default="{ row }">
              <div v-if="creditOf(row.id)" class="ta__credit">
                <span class="ta__credit-bal">
                  {{ fmtCredit(creditOf(row.id)?.balance) }}
                </span>
                <span class="ta__credit-sub">
                  本月 {{ fmtCredit(creditOf(row.id)?.month_used) }} /
                  <span :class="{ 'ta__quota--custom': quotaIsCustom(creditOf(row.id)) }">
                    {{ fmtCredit(creditOf(row.id)?.effective_quota) }}
                  </span>
                </span>
              </div>
              <span v-else-if="creditError" class="ta__credit-sub">
                读取失败
              </span>
              <span v-else class="ta__credit-sub">未发放</span>
            </template>
          </el-table-column>
          <el-table-column label="操作" min-width="320">
            <template #default="{ row }">
              <el-button link type="primary" size="small" @click="openEdit(row)">
                编辑
              </el-button>
              <el-button link type="primary" size="small" @click="openQuota(row)">
                积分
              </el-button>
              <el-button link type="primary" size="small" @click="openReset(row)">
                重置密码
              </el-button>
              <el-button
                link
                type="warning"
                size="small"
                @click="openTransfer(row)"
              >
                移交
              </el-button>
              <el-button link type="danger" size="small" @click="disable(row)">
                停用
              </el-button>
            </template>
          </el-table-column>
        </el-table>

        <el-pagination
          v-if="total > pageSize"
          layout="prev, pager, next"
          :total="total"
          :page-size="pageSize"
          :current-page="page"
          style="margin-top: 12px"
          @current-change="onPage"
        />
      </div>
    </section>

    <!-- ══════════ 新建 / 编辑 ══════════ -->
    <el-dialog
      v-model="formVisible"
      :title="formMode === 'create' ? '新建教师账号' : '编辑账号'"
      width="440px"
    >
      <el-form label-width="88px" size="small">
        <el-form-item label="用户名" required>
          <el-input
            v-model="form.username"
            :disabled="formMode === 'edit'"
            placeholder="登录用，如 zhanglaoshi"
          />
          <div v-if="formMode === 'edit'" class="ta__hint">
            用户名不可修改（它是登录凭据，改它等于换一个人）
          </div>
        </el-form-item>
        <el-form-item v-if="formMode === 'create'" label="初始密码" required>
          <el-input
            v-model="form.password"
            type="password"
            show-password
            placeholder="至少 8 位"
          />
        </el-form-item>
        <el-form-item label="姓名">
          <el-input v-model="form.real_name" placeholder="如 张伟" />
        </el-form-item>
        <el-form-item label="手机号">
          <el-input v-model="form.phone" placeholder="选填" />
        </el-form-item>
        <el-form-item v-if="formMode === 'create'" label="角色">
          <el-select v-model="form.role" style="width: 100%">
            <el-option label="教师账户" value="TEACHER" />
          </el-select>
          <div class="ta__hint">
            学校平台账户只能创建教师；建同级账号请找系统管理员
          </div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="formVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="submit">
          保存
        </el-button>
      </template>
    </el-dialog>

    <!-- ══════════ 重置密码 ══════════ -->
    <el-dialog v-model="pwdVisible" title="重置密码" width="400px">
      <p class="ta__hint" style="margin-top: 0">
        为「{{ pwdTarget?.real_name || pwdTarget?.username }}」设定新密码，
        设定后请当面告知。
      </p>
      <el-input
        v-model="pwdValue"
        type="password"
        show-password
        placeholder="至少 8 位"
      />
      <template #footer>
        <el-button @click="pwdVisible = false">取消</el-button>
        <el-button type="primary" @click="submitReset">确定</el-button>
      </template>
    </el-dialog>

    <!-- ══════════ 移交 ══════════ -->
    <el-dialog v-model="transferVisible" title="移交教学资产" width="440px">
      <p class="ta__hint" style="margin-top: 0">
        把「{{ transferSource?.real_name || transferSource?.username }}」
        建的班级、试卷、题目、知识条目、作业、答题卡，
        整体转给另一位教师。<b>只改归属，不动成绩与状态。</b>
      </p>
      <el-form label-width="80px" size="small">
        <el-form-item label="接收人">
          <el-select
            v-model="transferTo"
            filterable
            placeholder="选择接收的教师"
            style="width: 100%"
          >
            <el-option
              v-for="u in transferCandidates"
              :key="u.id"
              :label="`${u.real_name || u.username}（${u.username}）`"
              :value="u.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="原因">
          <el-input v-model="transferReason" placeholder="如 张老师调离" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="transferVisible = false">取消</el-button>
        <el-button type="primary" @click="submitTransfer">移交</el-button>
      </template>
    </el-dialog>

    <!-- ══════════ 积分配置（批次 D） ══════════ -->
    <el-dialog v-model="quotaVisible" :title="quotaTitle" width="430px">
      <div class="qa">
        <div class="qa__row">
          <span>跟随积分规则</span>
          <el-switch v-model="quotaFollowRole" />
        </div>
        <p v-if="quotaFollowRole" class="qa__hint">
          每月按角色默认发放
          <b>{{ roleDefault === null ? '读取中…' : (roleDefault || '未知') }}</b>
          分。以后在「积分」页改规则，这个账号也跟着变。
        </p>
        <template v-else>
          <div class="qa__row">
            <span>月配额</span>
            <el-input-number
              v-model="quotaValue"
              :min="0"
              :step="50"
              :precision="0"
              controls-position="right"
            />
            <span>分</span>
          </div>
          <p class="qa__hint">
            填 <b>0</b> = 这个账号不发放（以后改积分规则也不会跟着变）。
          </p>
        </template>
        <p class="qa__hint qa__hint--warn">
          这里只决定<b>下次发放</b>多少，已经到账的分不会因为调低配额被收回。
        </p>
        <el-checkbox v-if="quotaTarget" v-model="quotaApplyAll">
          同时应用到全部教师
        </el-checkbox>
        <!-- ★ 批量入口进来时没有那一行复选框，必须在这里说清影响面：
             否则「保存」按下去改的是全机构，而弹窗上没有任何提示。 -->
        <p v-else class="qa__hint qa__hint--scope">
          将应用到本机构<b>全部在岗教师</b>。
        </p>
      </div>
      <template #footer>
        <el-button @click="quotaVisible = false">取消</el-button>
        <el-button type="primary" :loading="quotaSaving" @click="submitQuota">
          保存
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.ta__acts {
  display: flex;
  gap: 8px;
}

.ta__filters {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 10px;
}

.ta__hint {
  color: var(--zf-text-dim);
  font-size: var(--zf-text-sm);
  line-height: 1.5;
}

.ta__head-right {
  display: flex;
  align-items: center;
  gap: 12px;
}

/* ── 积分列 ── */
.ta__credit {
  display: flex;
  flex-direction: column;
  line-height: 1.35;
}

.ta__credit-bal {
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.ta__credit-sub {
  color: var(--zf-text-dim);
  font-size: var(--zf-text-sm);
  font-variant-numeric: tabular-nums;
}

/* 手动设过配额才着色：默认值不加装饰，一眼能看出「这个人是特例」 */
.ta__quota--custom {
  color: var(--zf-color-primary, #409eff);
  font-weight: 600;
}

/* ── 积分弹窗 ── */
.qa {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.qa__row {
  display: flex;
  align-items: center;
  gap: 12px;
}

.qa__hint {
  margin: 0;
  color: var(--zf-text-dim);
  font-size: var(--zf-text-sm);
  line-height: 1.6;
}

.qa__hint--warn {
  border-left: 3px solid var(--zf-color-warning, #e6a23c);
  padding-left: 8px;
}

/* 批量模式的影响面提示：它不是「装饰性说明」，而是「这一下会改多少人」 */
.qa__hint--scope {
  color: var(--zf-text-primary);
}
</style>
