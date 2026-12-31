<script setup lang="ts">
/**
 * 「我的共享」（批次 E）。
 *
 * ★★ 补的是 R7 的另一半：「教师等不到反馈」不只是审核慢，还因为
 *   **提交之后再也不知道自己那道题在哪**。原来提交成功只弹一个 toast，
 *   被驳回了也不知道理由 —— 于是老师只能重做一道再交一次。
 *
 * ★ 这个列表**不做任何编辑动作**：公共库那份副本归平台所有，
 *   本校原件的修改在「我的题库」里做。这里只回答三件事：
 *   交了什么、到哪一步了、被驳回是为什么。
 *
 * ★ 教师看自己提交的，学校平台账户看本校全部（判据在后端
 *   `QuestionBankService.my_shares_qs`，前端不复制一份）。
 */
import { computed, onMounted, ref } from 'vue'

import * as Q from '@/api/questionbank'
import MathText from '@/components/MathText.vue'

const loading = ref(false)
const errorMsg = ref('')
const rows = ref<Q.MyShareItem[]>([])
const stats = ref<Q.MySharesResult['stats'] | null>(null)
const status = ref<'' | Q.MyShareItem['status']>('')

/** 状态页签的文案与色调。★ 顺序＝教师关心的顺序：先看还没结果的 */
const STATUS_TABS: {
  value: '' | Q.MyShareItem['status']
  label: string
  key: keyof Q.MySharesResult['stats'] | null
}[] = [
  { value: '', label: '全部', key: null },
  { value: 'PENDING_REVIEW', label: '待审核', key: 'PENDING_REVIEW' },
  { value: 'APPROVED', label: '已通过', key: 'APPROVED' },
  { value: 'REJECTED', label: '已驳回', key: 'REJECTED' },
  { value: 'ARCHIVED', label: '已下架', key: 'ARCHIVED' },
]

function countOf(key: keyof Q.MySharesResult['stats'] | null): number {
  if (!key || !stats.value) return 0
  return stats.value[key]
}

/** `2026-11-22T21:03:11+08:00` → `11-22 21:03` */
function fmtTime(iso: string | null): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

const emptyText = computed(() =>
  status.value
    ? '这个状态下没有题目'
    : '还没有提交过公共题 —— 在「我的题库」里勾选题目，点「提交到公共库」',
)

async function load(): Promise<void> {
  loading.value = true
  errorMsg.value = ''
  try {
    const r = await Q.listMyShares({
      status: status.value || undefined,
      limit: 200,
    })
    rows.value = r.items
    // ★ stats 由后端按**全量**算（不受当前筛选影响），
    //   否则筛了「已驳回」之后「待审核」的数字会变成 0，看着像没人提交
    stats.value = r.stats
  } catch (e) {
    errorMsg.value = String((e as Error)?.message ?? e)
    rows.value = []
    stats.value = null
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="ms">
    <div class="ms__bar">
      <el-radio-group v-model="status" size="small" @change="load">
        <el-radio-button
          v-for="t in STATUS_TABS"
          :key="t.value || 'all'"
          :label="t.value"
        >
          {{ t.label }}
          <span v-if="t.key" class="ms__count">{{ countOf(t.key) }}</span>
        </el-radio-button>
      </el-radio-group>
      <el-button size="small" @click="load">刷新</el-button>
    </div>

    <el-alert
      v-if="errorMsg"
      type="error"
      :title="errorMsg"
      :closable="false"
      show-icon
      style="margin-bottom: 12px"
    />

    <section class="zf-card">
      <el-table
        v-loading="loading"
        :data="rows"
        size="small"
        row-key="id"
        :empty-text="emptyText"
        style="width: 100%"
      >
        <el-table-column label="题目" min-width="320">
          <template #default="{ row }">
            <div class="ms__stem">
              <MathText mode="text" :source="row.stem_preview" />
            </div>
            <div class="ms__meta">
              <span>{{ row.node_codes.length }} 个知识点</span>
              <span v-if="row.shared_figures">· 带图 {{ row.shared_figures }}</span>
              <span v-else-if="row.dropped_figures" class="ms__dropped">
                · 丢弃 {{ row.dropped_figures }} 张图
              </span>
            </div>
          </template>
        </el-table-column>

        <el-table-column label="课程" width="150">
          <template #default="{ row }">
            <!-- ★ 只给课程名：任务名（「分析二级齿轮减速器中轴的力学性能——
                 金属材料的性能」）在 150px 里要折四行，把行高撑开一倍，
                 而「我交的这道题属于哪门课」已经够定位了。 -->
            {{ row.course_name || '—' }}
          </template>
        </el-table-column>

        <el-table-column label="提交时间" width="112">
          <template #default="{ row }">{{ fmtTime(row.submitted_at) }}</template>
        </el-table-column>

        <!-- ★ 状态列承担两件事：现在到哪一步 + 为什么被驳回。
             被驳回而理由藏在别处，等于不给理由（老师收到的唯一反馈）。 -->
        <el-table-column label="状态" min-width="200">
          <template #default="{ row }">
            <el-tag
              size="small"
              :type="row.status === 'APPROVED' ? 'success'
                : row.status === 'REJECTED' ? 'danger'
                  : row.status === 'ARCHIVED' ? 'info' : 'warning'"
            >
              {{ row.status_label }}
            </el-tag>
            <div v-if="row.status === 'REJECTED'" class="ms__reject">
              {{ row.reject_reason || '（平台未填理由，请联系管理员）' }}
            </div>
            <div v-else-if="row.status === 'PENDING_REVIEW'" class="ms__wait">
              已等待 {{ row.waiting_hours === null ? '—' : `${row.waiting_hours} 小时` }}
            </div>
            <div v-else-if="row.reviewed_at" class="ms__wait">
              审于 {{ fmtTime(row.reviewed_at) }}
            </div>
          </template>
        </el-table-column>
      </el-table>
    </section>
  </div>
</template>

<style scoped>
.ms {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.ms__bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.ms__count {
  margin-left: 4px;
  color: var(--zf-text-tertiary);
  font-variant-numeric: tabular-nums;
}

.ms__stem {
  line-height: 1.45;
}

.ms__meta {
  color: var(--zf-text-tertiary);
  font-size: var(--zf-text-sm);
  margin-top: 2px;
}

.ms__dropped {
  color: var(--zf-warning, #e6a23c);
}

.ms__reject {
  margin-top: 4px;
  color: var(--zf-danger, #f56c6c);
  font-size: var(--zf-text-sm);
  line-height: 1.5;
}

.ms__wait {
  margin-top: 4px;
  color: var(--zf-text-tertiary);
  font-size: var(--zf-text-sm);
}
</style>
