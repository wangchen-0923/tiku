<script setup lang="ts">
/**
 * AI 错因待核实线索工作台（写操作，归属批改端）。
 *
 * ★ 确认/改判/标记不属于六类后，才会写入正式错因统计。
 */
import { ElMessage } from 'element-plus'
import { onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import * as ET from '@/api/errorTags'
import * as G from '@/api/grading'
import MathText from '@/components/MathText.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import { runBatch } from '@/utils/batch'

const props = defineProps<{
  assignmentId: number
}>()

const emit = defineEmits<{
  (e: 'updated'): void
}>()

const router = useRouter()
const pend = ref<ET.ErrorTagCandidates | null>(null)
const loading = ref(false)
const loadError = ref('')
const judging = ref(false)
const busyId = ref<number | null>(null)
const batchBusy = ref(false)
const selectedRows = ref<ET.ErrorTagCandidate[]>([])
const fix = ref<{
  row: ET.ErrorTagCandidate
  tags: string[]
  remark: string
} | null>(null)

async function load(): Promise<void> {
  if (!props.assignmentId) return
  loading.value = true
  loadError.value = ''
  selectedRows.value = []
  try {
    pend.value = await ET.listCandidates(props.assignmentId)
  } catch (e) {
    pend.value = null
    loadError.value = e instanceof Error ? e.message : '加载待核实错因失败'
  } finally {
    loading.value = false
  }
}

onMounted(load)
watch(() => props.assignmentId, load)

async function runJudge(): Promise<void> {
  judging.value = true
  try {
    const r = await ET.judgeBatch(props.assignmentId, { limit: 30 })
    if (r.queued) {
      ElMessage.success(
        `已提交 ${r.candidates} 条错因判定，稍后刷新查看线索`,
      )
    } else if (r.summary) {
      const s = r.summary
      ElMessage.success(
        `判出 ${s.judged} 条线索 · ${s.skipped} 条无需判定 · ${s.no_tag} 条信息不足`,
      )
    } else {
      ElMessage.info('没有需要判定的错题')
    }
    await load()
  } catch (e) {
    ElMessage.warning(e instanceof Error ? e.message : '判定失败')
  } finally {
    judging.value = false
  }
}

async function confirmOne(
  row: ET.ErrorTagCandidate,
  tagsArr: string[],
  note = '',
): Promise<boolean> {
  busyId.value = row.score_result_id
  try {
    const r = await ET.confirmTags(row.score_result_id, tagsArr, note)
    ElMessage.success(
      r.confirmed_tags.length
        ? `已确认 ${r.confirmed_tags.length} 个错因，已计入统计`
        : '已确认不属于六类错因',
    )
    if (pend.value) {
      pend.value.items = pend.value.items.filter(
        (x) => x.score_result_id !== row.score_result_id,
      )
      pend.value.count = Math.max(0, pend.value.count - 1)
    }
    emit('updated')
    return true
  } catch (e) {
    ElMessage.warning(e instanceof Error ? e.message : '确认失败')
    return false
  } finally {
    busyId.value = null
  }
}

async function batchConfirmSelected(): Promise<void> {
  const targets = selectedRows.value
  if (!targets.length) return
  batchBusy.value = true
  try {
    const byId = new Map(targets.map((r) => [r.score_result_id, r]))
    const r = await runBatch(
      targets.map((x) => x.score_result_id),
      (sid) => ET.confirmTags(sid, [byId.get(sid)?.tag ?? ''], ''),
    )
    ElMessage[r.failed.length ? 'warning' : 'success'](
      r.failed.length
        ? `已确认 ${r.ok} 条，失败 ${r.failed.length} 条`
        : `已批量确认 ${r.ok} 条`,
    )
    await load()
    emit('updated')
  } finally {
    batchBusy.value = false
  }
}

function openFix(row: ET.ErrorTagCandidate): void {
  fix.value = { row, tags: [row.tag], remark: '' }
}

function closeFix(): void {
  fix.value = null
}

async function submitFix(): Promise<void> {
  if (!fix.value) return
  const f = fix.value
  const ok = await confirmOne(f.row, f.tags, f.remark)
  if (ok) fix.value = null
}
</script>

<template>
  <section class="zf-card et-candidates">
    <div class="zf-card__head">
      <h2 class="zf-card__title">待核实错因线索</h2>
      <div class="zf-row">
        <el-tag type="warning" size="small" effect="plain">
          未计入统计 · {{ pend?.count ?? 0 }} 条
          <template v-if="pend?.truncated">（仅列前 {{ pend.items.length }} 条）</template>
        </el-tag>
        <el-button
          v-if="selectedRows.length"
          size="small"
          type="primary"
          :loading="batchBusy"
          @click="batchConfirmSelected"
        >
          批量确认已选 ({{ selectedRows.length }})
        </el-button>
        <el-button size="small" :loading="judging" @click="runJudge">
          让 AI 判一批
        </el-button>
        <el-button size="small" :loading="loading" @click="load">
          刷新
        </el-button>
      </div>
    </div>

    <div v-loading="loading" class="zf-card__body">
      <el-alert
        v-if="loadError"
        type="error"
        :closable="false"
        show-icon
        :title="loadError"
        style="margin-bottom: 10px"
      >
        <template #default>
          <el-button size="small" style="margin-top: 6px" @click="load">重试</el-button>
        </template>
      </el-alert>
      <el-table
        v-if="pend?.items.length"
        :data="pend.items"
        size="small"
        max-height="560"
        @selection-change="(v: ET.ErrorTagCandidate[]) => (selectedRows = v)"
      >
        <el-table-column type="selection" width="42" />
        <el-table-column label="题号" width="60">
          <template #default="{ row }">{{ row.seq ?? '—' }}</template>
        </el-table-column>
        <el-table-column prop="student_name" label="学生" width="90" />
        <el-table-column label="得分" width="96">
          <template #default="{ row }">
            <span class="zf-num">{{ row.score ?? '—' }}/{{ row.max_score ?? '—' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="题干" min-width="220">
          <template #default="{ row }">
            <MathText tag="div" class="et-stem" :source="row.stem" />
          </template>
        </el-table-column>
        <el-table-column label="学生答案" min-width="130">
          <template #default="{ row }">
            <b>{{ row.student_answer || '—' }}</b>
          </template>
        </el-table-column>
        <el-table-column label="AI 判断" width="106">
          <template #default="{ row }">
            <el-tag size="small" effect="plain">{{ row.tag }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="置信度" width="76">
          <template #default="{ row }">
            <span class="zf-dim">
              {{ row.confidence === null ? '—' : G.pct(row.confidence) }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="AI 依据" min-width="160">
          <template #default="{ row }">
            <span class="zf-dim">{{ row.note || '—' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="230" fixed="right">
          <template #default="{ row }">
            <div class="zf-row">
              <el-button
                size="small"
                type="primary"
                link
                :loading="busyId === row.score_result_id"
                @click="confirmOne(row, [row.tag])"
              >
                确认
              </el-button>
              <el-button size="small" link @click="openFix(row)">
                改判
              </el-button>
              <el-button
                size="small"
                link
                type="info"
                @click="confirmOne(row, [])"
              >
                不是错因
              </el-button>
              <el-button
                size="small"
                link
                @click="router.push({ name: 'GradingWorkbench', params: { id: assignmentId }, query: { student_id: String(row.student_id) } })"
              >
                看答卷
              </el-button>
            </div>
          </template>
        </el-table-column>
      </el-table>
      <EmptyState
        v-else-if="!loadError"
        text="没有待核实的错因线索"
        action-text="让 AI 判一批"
        @action="runJudge"
      />
    </div>

    <el-dialog
      :model-value="fix !== null"
      title="核对错因"
      width="580px"
      @close="closeFix"
    >
      <div v-if="fix" class="zf-stack">
        <div>
          <span class="zf-dim">题干：</span>
          <MathText tag="div" :source="fix.row.stem" style="margin-top: 4px" />
        </div>
        <div>
          <span class="zf-dim">学生答案：</span>
          <b>{{ fix.row.student_answer || '（未作答）' }}</b>
        </div>
        <div>
          <span class="zf-dim">AI 判断：</span>
          {{ fix.row.tag }}（置信度
          {{ fix.row.confidence === null ? '—' : G.pct(fix.row.confidence) }}）
        </div>
        <div v-if="fix.row.note">
          <span class="zf-dim">AI 依据：</span>{{ fix.row.note }}
        </div>
        <div>
          <div class="zf-dim" style="font-size: var(--zf-text-xs); margin-bottom: 4px">
            真实错因（可多选；都留空 = 不属于这六类）
          </div>
          <el-select
            v-model="fix.tags"
            multiple
            placeholder="选择真实错因"
            style="width: 100%"
          >
            <el-option
              v-for="o in pend?.options ?? []"
              :key="o.value"
              :label="o.label"
              :value="o.value"
            />
          </el-select>
        </div>
        <el-input
          v-model="fix.remark"
          type="textarea"
          :rows="2"
          maxlength="200"
          show-word-limit
          placeholder="备注（可选，会记在审计里）"
        />
      </div>
      <template #footer>
        <el-button @click="closeFix">取消</el-button>
        <el-button type="primary" :loading="busyId !== null" @click="submitFix">
          确认并计入统计
        </el-button>
      </template>
    </el-dialog>
  </section>
</template>

<style scoped>
.et-stem {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
</style>
