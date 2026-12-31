<script setup lang="ts">
/**
 * 精准练习工作台（一生一卷）· 教师端。
 *
 * ★★ 这是「五步闭环」里从学情回到行动的入口：
 *     选学生 → 预演（零副作用）→ 审阅题目与选题理由
 *     → 真生成 → 教师确认 → 下发 → 学生端「我的练习」可见。
 *
 * ★ 预演是刻意的：老师先看「会出哪些题、针对哪些薄弱点」，
 *   再决定要不要真生成。没有预演，任何一次试错都会在库里留下垃圾练习集。
 *
 * ★ 教师保留最终审核权：生成后必须 approve，approve 后才能 publish。
 *   状态机：GENERATED → TEACHER_APPROVED → PUBLISHED → COMPLETED。
 *
 * ★★ 预演与真生成的**返回结构不同**（`slots` + `retake` vs `practice_set_id`），
 *   所以 API 层拆成 `previewPractice` / `generatePractice` 两个函数。
 *   此前用一个 `dry_run` 布尔合并、并按 `items` 读预演结果 ——
 *   后端键名是 `slots`，于是预演永远显示「没有可生成的建议」，
 *   而老师会以为「这个学生没有薄弱点」。
 */
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'

import * as P from '@/api/practice'
import { getRoster, type GradingRosterRow } from '@/api/grading'
import { getAssignment } from '@/api/assignment'
import { downloadBlob } from '@/api/sheet'
import { failureSummary, runBatch } from '@/utils/batch'
import EmptyState from '@/components/ui/EmptyState.vue'
import MathText from '@/components/MathText.vue'
import PageHeader from '@/components/ui/PageHeader.vue'

const route = useRoute()
const assignmentId = computed(() => Number(route.params.id))

const assignmentTitle = ref('')
const classroomId = ref<number | null>(null)
const canEdit = ref(true)
const loadError = ref('')
const roster = ref<GradingRosterRow[]>([])
const loading = ref(false)

/** 当前选中的学生（身份行 id）。 */
const selectedStudent = ref<number | null>(null)

/** 本作业已有的练习集。 */
const sets = ref<P.PracticeSetBrief[]>([])
/** 当前查看的详情（含选题理由）。 */
const detail = ref<P.PracticeSetDetail | null>(null)
/** 预演结果（含题位与补测配额）。 */
const preview = ref<P.GeneratePreview | null>(null)
/** 班级练习码。 */
const entryCode = ref<P.ClassEntryCode | null>(null)
/** 批量生成结果（部分成功时逐生列出跳过原因）。 */
const batchResult = ref<P.BatchGenerateResult | null>(null)
/** 刚下发的单人入口（`publish_token` 拼出来的直链）。 */
const publishedLink = ref<{ name: string; url: string } | null>(null)

const busy = ref(false)
const exporting = ref(false)
const statusFilter = ref<'ALL' | 'GENERATED' | 'TEACHER_APPROVED' | 'PUBLISHED'>('ALL')

const pendingApproveSets = computed(() =>
  sets.value.filter((s) => s.status === 'GENERATED'))
const pendingPublishSets = computed(() =>
  sets.value.filter((s) => s.status === 'TEACHER_APPROVED'))
const filteredSets = computed(() =>
  statusFilter.value === 'ALL'
    ? sets.value
    : sets.value.filter((s) => s.status === statusFilter.value))

/** 已下发过的练习集 —— 打印包只导这些（草稿还没发给学生）。 */
const issuedSets = computed(() =>
  sets.value.filter((s) =>
    ['PUBLISHED', 'COMPLETED', 'EXPIRED'].includes(s.status)))

const statusLabel = (s: string) => P.PRACTICE_STATUS_LABEL[s] ?? s
const statusTone = (s: string) => P.PRACTICE_STATUS_TONE[s] ?? 'info'

function nameOf(studentId: number): string {
  const r = roster.value.find((x) => x.student_id === studentId)
  return r ? `${r.student_no} ${r.student_name}` : `学生 ${studentId}`
}

async function load(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    const [a, r, list] = await Promise.all([
      getAssignment(assignmentId.value),
      getRoster(assignmentId.value),
      P.listPracticeSets({ source_assignment_id: assignmentId.value, page_size: 100 }),
    ])
    assignmentTitle.value = a.title
    classroomId.value = a.classroom_id
    canEdit.value = a.can_edit !== false
    roster.value = (r.items ?? []).filter((x) => x.student_id)
    sets.value = list.items ?? []
    if (!selectedStudent.value && roster.value.length) {
      selectedStudent.value = roster.value[0].student_id
    }
  } catch (e) {
    loadError.value = (e as Error).message || '加载巩固练习失败'
  } finally {
    loading.value = false
  }
}

/** 预演：只看会生成什么，不落库。 */
async function doPreview(): Promise<void> {
  if (!selectedStudent.value) {
    ElMessage.warning('请先选择一个学生')
    return
  }
  busy.value = true
  preview.value = null
  detail.value = null
  try {
    preview.value = await P.previewPractice({
      source_assignment_id: assignmentId.value,
      student_id: selectedStudent.value,
    })
  } catch (e) {
    ElMessage.error((e as Error).message || '预演失败')
  } finally {
    busy.value = false
  }
}

/** 真生成 + 审阅。 */
async function doGenerate(): Promise<void> {
  if (!selectedStudent.value || !canEdit.value) return
  try {
    await ElMessageBox.confirm(
      '确认按当前学情生成专属练习卷？生成后进入待审核，该生未下发的旧草稿会作废。',
      '生成练习',
      { type: 'info' },
    )
  } catch {
    return
  }
  busy.value = true
  try {
    const res = await P.generatePractice({
      source_assignment_id: assignmentId.value,
      student_id: selectedStudent.value,
    })
    ElMessage.success(`已生成 ${res.item_count} 题，请审阅题目与选题理由`)
    await load()
    if (res.practice_set_id) await openDetail(res.practice_set_id)
  } catch (e) {
    // ★ 补测超限/冷却期是业务拒绝，后端把可读原因放在 message 里
    ElMessage.error((e as Error).message || '生成失败')
  } finally {
    busy.value = false
  }
}

/** 批量：名单内每人一份，逐生独立，部分成功。 */
async function doBatchGenerate(): Promise<void> {
  if (!canEdit.value) return
  const ids = roster.value
    .map((r) => r.student_id)
    .filter((x): x is number => typeof x === 'number')
  if (!ids.length) {
    ElMessage.warning('名单为空，无法批量生成')
    return
  }
  try {
    await ElMessageBox.confirm(
      `将为名单内 ${ids.length} 名学生各生成一份练习。` +
        '已有但尚未下发的草稿会被作废重出；已下发的不受影响。',
      '批量生成',
      { type: 'warning' },
    )
  } catch {
    return
  }
  busy.value = true
  try {
    batchResult.value = await P.generatePracticeBatch({
      source_assignment_id: assignmentId.value,
      student_ids: ids,
    })
    ElMessage.success(`已生成 ${batchResult.value.created_count} 份`)
    await load()
  } catch (e) {
    ElMessage.error((e as Error).message || '批量生成失败')
  } finally {
    busy.value = false
  }
}

async function batchApprove(): Promise<void> {
  const targets = pendingApproveSets.value
  if (!targets.length || !canEdit.value) return
  try {
    await ElMessageBox.confirm(
      `确认批量审核通过 ${targets.length} 份待审核练习？`,
      '批量确认',
      { type: 'info' },
    )
  } catch {
    return
  }
  busy.value = true
  try {
    const r = await runBatch(targets.map((t) => t.id), (sid) =>
      P.approvePractice(sid, { approve: true }))
    ElMessage[r.failed.length ? 'warning' : 'success'](
      r.failed.length
        ? `已确认 ${r.ok} 份，失败 ${r.failed.length} 份：${failureSummary(r.failed)}`
        : `已批量确认 ${r.ok} 份`,
    )
    await load()
  } finally {
    busy.value = false
  }
}

async function batchPublish(): Promise<void> {
  const targets = pendingPublishSets.value
  if (!targets.length || !canEdit.value) return
  try {
    await ElMessageBox.confirm(
      `确认批量下发 ${targets.length} 份已确认练习？下发后学生即可在「我的练习」看到。`,
      '批量下发',
      { type: 'warning' },
    )
  } catch {
    return
  }
  busy.value = true
  try {
    const r = await runBatch(targets.map((t) => t.id), (sid) =>
      P.publishPractice(sid, { valid_days: 14 }))
    ElMessage[r.failed.length ? 'warning' : 'success'](
      r.failed.length
        ? `已下发 ${r.ok} 份，失败 ${r.failed.length} 份：${failureSummary(r.failed)}`
        : `已批量下发 ${r.ok} 份`,
    )
    await load()
  } finally {
    busy.value = false
  }
}

async function openDetail(id: number, preserveLink = false): Promise<void> {
  busy.value = true
  try {
    detail.value = await P.getPracticeSet(id)
    if (!preserveLink) publishedLink.value = null
  } catch (e) {
    ElMessage.error((e as Error).message || '读取详情失败')
  } finally {
    busy.value = false
  }
}

async function approve(id: number): Promise<void> {
  if (!canEdit.value) return
  busy.value = true
  try {
    await P.approvePractice(id, { approve: true })
    ElMessage.success('已确认，可下发给学生')
    await load()
    await openDetail(id)
  } catch (e) {
    ElMessage.error((e as Error).message || '确认失败')
  } finally {
    busy.value = false
  }
}

async function publish(id: number): Promise<void> {
  if (!canEdit.value) return
  try {
    await ElMessageBox.confirm(
      '确认下发？下发后该生即可在「我的练习」中看到并完成。',
      '下发练习',
      { type: 'warning' },
    )
  } catch {
    return
  }
  busy.value = true
  try {
    const res = await P.publishPractice(id, { valid_days: 14 })
    const who = detail.value?.student_id ? nameOf(detail.value.student_id) : '该生'
    publishedLink.value = {
      name: who,
      url: `${window.location.origin}/s/${res.publish_token}/`,
    }
    ElMessage.success('已下发（有效期 14 天）')
    await load()
    await openDetail(id, true)
  } catch (e) {
    ElMessage.error((e as Error).message || '下发失败')
  } finally {
    busy.value = false
  }
}

async function loadEntryCode(): Promise<void> {
  if (!classroomId.value) return
  busy.value = true
  try {
    entryCode.value = await P.getClassEntryCode(classroomId.value)
  } catch (e) {
    ElMessage.error((e as Error).message || '生成班级练习码失败')
  } finally {
    busy.value = false
  }
}

function copyEntryUrl(): void {
  if (entryCode.value && navigator.clipboard) {
    void navigator.clipboard.writeText(
      `${window.location.origin}${entryCode.value.entry_url}`)
    ElMessage.success('入口链接已复制')
  }
}

function copyLink(url: string): void {
  if (navigator.clipboard) {
    void navigator.clipboard.writeText(url)
    ElMessage.success('链接已复制')
  }
}

/** 导出打印包：每人一份卷 PDF + 一份通用答题卡 + 对号清单。 */
async function doExport(): Promise<void> {
  const ids = issuedSets.value.map((s) => s.id)
  if (!ids.length) {
    ElMessage.warning('还没有已下发的练习，先下发再导出')
    return
  }
  exporting.value = true
  try {
    const res = await P.exportPracticePack({
      practice_set_ids: ids,
      include_sheet: true,
    })
    const blob = await P.downloadPracticePack(res.asset_id)
    downloadBlob(blob, res.file_name)
    if (res.issues.length) {
      ElMessage.warning(
        `已导出 ${res.count} 份，但有 ${res.issues.length} 条排版提示，见导出日志`)
    } else {
      ElMessage.success(`已导出 ${res.count} 份（${res.retain_hours} 小时内可重复下载）`)
    }
  } catch (e) {
    ElMessage.error((e as Error).message || '导出失败')
  } finally {
    exporting.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="practice-page">
    <PageHeader title="巩固练习">
      <template #desc>来源作业：{{ assignmentTitle || '—' }}</template>
      <template #actions>
        <el-button :loading="busy" @click="loadEntryCode">班级练习码</el-button>
      </template>
    </PageHeader>

    <el-alert
      v-if="loadError"
      type="error"
      :closable="false"
      show-icon
      :title="loadError"
      style="margin-bottom: 12px"
    >
      <template #default>
        <el-button size="small" style="margin-top: 6px" @click="load">重试</el-button>
      </template>
    </el-alert>

    <!-- 班级练习码：发到班级群供学生长期进入「我的练习」 -->
    <el-alert
      v-if="entryCode"
      class="entry-code"
      type="success"
      :closable="true"
      show-icon
      @close="entryCode = null"
    >
      <template #title>
        {{ entryCode.classroom_name }} 班级练习码（{{ entryCode.valid_days }} 天有效）
      </template>
      <div class="code-body">
        <code>{{ entryCode.entry_code }}</code>
        <el-button size="small" @click="copyEntryUrl">
          复制入口链接
        </el-button>
      </div>
    </el-alert>

    <!-- 批量生成结果：成功的直接进列表，跳过的必须逐生说明原因 -->
    <el-alert
      v-if="batchResult"
      class="entry-code"
      :type="batchResult.skipped_count ? 'warning' : 'success'"
      :closable="true"
      show-icon
      @close="batchResult = null"
    >
      <template #title>
        批量生成：成功 {{ batchResult.created_count }} 名，
        跳过 {{ batchResult.skipped_count }} 名
      </template>
      <ul v-if="batchResult.skipped.length" class="skip-list">
        <li v-for="s in batchResult.skipped" :key="s.student_id">
          <b>{{ nameOf(s.student_id) }}</b>：{{ s.detail || s.reason }}
        </li>
      </ul>
    </el-alert>

    <div class="grid">
      <!-- 左：学生名册 + 已有练习集 -->
      <section class="panel">
        <h2 class="panel-title">1 · 选择学生</h2>
        <el-select
          v-model="selectedStudent"
          filterable
          placeholder="选择学生"
          style="width: 100%"
        >
          <el-option
            v-for="r in roster"
            :key="r.student_id ?? 0"
            :label="`${r.student_no} ${r.student_name}`"
            :value="r.student_id ?? 0"
          />
        </el-select>

        <div class="actions">
          <el-button :loading="busy" @click="doPreview">预演</el-button>
          <el-button v-if="canEdit" type="primary" :loading="busy" @click="doGenerate">
            生成练习卷
          </el-button>
        </div>
        <div v-if="canEdit" class="actions">
          <el-button :loading="busy" @click="doBatchGenerate">
            名单批量生成（{{ roster.length }} 人）
          </el-button>
        </div>

        <h2 class="panel-title mt">该作业的练习集</h2>
        <div class="list-head" style="gap: 6px; flex-wrap: wrap">
          <el-select v-model="statusFilter" size="small" style="width: 108px">
            <el-option label="全部状态" value="ALL" />
            <el-option label="待审核" value="GENERATED" />
            <el-option label="已确认" value="TEACHER_APPROVED" />
            <el-option label="已下发" value="PUBLISHED" />
          </el-select>
          <el-button
            v-if="canEdit && pendingApproveSets.length"
            size="small"
            :loading="busy"
            @click="batchApprove"
          >
            批量确认({{ pendingApproveSets.length }})
          </el-button>
          <el-button
            v-if="canEdit && pendingPublishSets.length"
            size="small"
            type="primary"
            :loading="busy"
            @click="batchPublish"
          >
            批量下发({{ pendingPublishSets.length }})
          </el-button>
          <el-button
            size="small"
            :loading="exporting"
            :disabled="!issuedSets.length"
            @click="doExport"
          >
            导出打印包
          </el-button>
        </div>
        <EmptyState v-if="!filteredSets.length" text="暂无练习集" />
        <ul v-else class="set-list">
          <li
            v-for="s in filteredSets"
            :key="s.id"
            :class="{ active: detail?.id === s.id }"
            @click="openDetail(s.id)"
          >
            <span class="serial">
              {{ s.student_no ? `${s.student_no} ` : '' }}{{ s.student_name || `#${s.student_id}` }}
            </span>
            <span class="set-meta">{{ s.serial_no }}</span>
            <el-tag v-if="s.is_stale" size="small" type="danger">已失效</el-tag>
            <el-tag size="small" :type="statusTone(s.status) as never">
              {{ statusLabel(s.status) }}
            </el-tag>
          </li>
        </ul>
      </section>

      <!-- 右：预演 / 详情 / 操作 -->
      <section class="panel">
        <template v-if="detail">
          <h2 class="panel-title">
            练习详情 #{{ detail.id }}
            <span class="detail-who">
              {{ detail.student_no ? `${detail.student_no} ` : '' }}{{ detail.student_name }}
            </span>
          </h2>
          <p class="hint">
            状态：<el-tag size="small" :type="statusTone(detail.status) as never">
              {{ statusLabel(detail.status) }}
            </el-tag>
            目标知识点：{{ (detail.target_nodes ?? []).join(' / ') || '—' }}
          </p>

          <div v-if="canEdit" class="actions">
            <el-button
              v-if="detail.status === 'GENERATED'"
              type="primary"
              :loading="busy"
              @click="approve(detail.id)"
            >
              教师确认
            </el-button>
            <el-button
              v-if="detail.status === 'TEACHER_APPROVED'"
              type="primary"
              :loading="busy"
              @click="publish(detail.id)"
            >
              下发给学生
            </el-button>
          </div>

          <!-- 下发后：单人直链，可直接发给学生（不必等班级码） -->
          <el-alert
            v-if="publishedLink"
            type="success"
            :closable="false"
            show-icon
            class="entry-code"
          >
            <template #title>
              {{ publishedLink.name }} 的专属入口
            </template>
            <div class="code-body">
              <code>{{ publishedLink.url }}</code>
              <el-button size="small" @click="copyLink(publishedLink.url)">
                复制
              </el-button>
            </div>
          </el-alert>

          <h3 class="sub-title">题目与选题理由</h3>
          <ol class="item-list">
            <li v-for="it in detail.items ?? []" :key="it.id">
              <span class="seq">#{{ it.seq }}</span>
              <MathText tag="span" class="stem" :source="it.stem_preview || `题 ${it.question_id}`" />
              <span class="node">{{ it.node_name || '' }}</span>
              <span class="reason">{{ it.reason }}</span>
            </li>
          </ol>
        </template>

        <template v-else-if="preview">
          <h2 class="panel-title">预演结果 · 未保存</h2>
          <p class="hint">
            目标知识点：{{ (preview.target_nodes ?? []).join(' / ') || '—' }}
            · 策略 {{ preview.strategy }}
          </p>
          <!-- ★ 补测配额：点生成前就该看见，别等被拒才知道 -->
          <p class="hint quota">
            补测配额：已下发 {{ preview.retake.used }} / {{ preview.retake.max_count }}
            · 剩余 {{ preview.retake.remaining }} 次
            · 间隔 {{ preview.retake.interval_days }} 天
          </p>
          <el-alert
            v-if="preview.retake.blocked_reason"
            type="warning"
            :closable="false"
            show-icon
            :title="preview.retake.blocked_reason"
          />
          <ol class="item-list">
            <li v-for="s in preview.slots ?? []" :key="s.seq">
              <span class="seq">#{{ s.seq }}</span>
              <MathText tag="span" class="stem" :source="s.stem_preview || `题 ${s.question_id}`" />
              <span class="node">{{ s.qtype }} · {{ s.score }} 分</span>
              <span class="reason">{{ s.reason }}</span>
            </li>
          </ol>
        </template>

        <template v-else>
          <EmptyState text="选择学生后预演，查看会出哪些题。" />
        </template>
      </section>
    </div>
  </div>
</template>

<style scoped>
.practice-page {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-4);
}
.entry-code { margin: var(--zf-space-3) 0; }
.code-body { display: flex; align-items: center; gap: var(--zf-space-2); margin-top: 6px; flex-wrap: wrap; }
.code-body code { font-size: 12px; word-break: break-all; }
.skip-list { margin: 6px 0 0; padding-left: 18px; font-size: var(--zf-text-sm); }
.grid { display: grid; grid-template-columns: minmax(280px, 340px) 1fr; gap: var(--zf-space-4); }
.panel { background: var(--zf-bg-surface); border: 1px solid var(--zf-border); border-radius: var(--zf-radius-md); padding: var(--zf-space-4); min-height: 360px; }
.panel-title { margin: 0 0 var(--zf-space-3); font-size: var(--zf-text-lg); font-weight: var(--zf-weight-semibold); }
.panel-title.mt { margin-top: var(--zf-space-5); }
.detail-who { font-size: var(--zf-text-sm); font-weight: var(--zf-weight-normal); color: var(--zf-text-secondary); margin-left: var(--zf-space-2); }
.sub-title { margin: var(--zf-space-4) 0 var(--zf-space-2); font-size: var(--zf-text-base); }
.hint { font-size: var(--zf-text-sm); color: var(--zf-text-secondary); }
.quota { margin-top: -4px; }
.actions { display: flex; gap: var(--zf-space-2); margin: var(--zf-space-3) 0; flex-wrap: wrap; }
.list-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: var(--zf-space-2); }
.set-list, .item-list { list-style: none; margin: 0; padding: 0; }
.set-list { max-height: 60vh; overflow-y: auto; }
.set-list li { display: flex; align-items: center; gap: 6px; padding: 8px 10px; border: 1px solid var(--zf-border); border-radius: 6px; margin-bottom: 6px; cursor: pointer; }
.set-list li.active { border-color: var(--zf-brand); background: var(--zf-brand-subtle, transparent); }
.serial { font-size: 13px; flex: 1; }
.set-meta { font-size: 11px; color: var(--zf-text-secondary); }
.item-list li { display: flex; gap: var(--zf-space-2); padding: 7px 0; border-bottom: 1px dashed var(--zf-border); font-size: var(--zf-text-sm); }
.seq { color: var(--zf-brand); font-weight: var(--zf-weight-semibold); }
.stem { flex: 1; }
.node { color: var(--zf-text-secondary); font-size: 12px; white-space: nowrap; }
.reason { color: var(--zf-text-secondary); max-width: 34%; }
@media (max-width: 900px) { .grid { grid-template-columns: 1fr; } }
</style>
