<script setup lang="ts">
import { computed } from 'vue'
import StatTile from '@/components/ui/StatTile.vue'
import { useRouter } from 'vue-router'

import * as I from '@/api/ingest'
import type { IngestApplyResult } from '@/api/ingest'

const props = defineProps<{
  modelValue: boolean
  batchId: number
  result: (IngestApplyResult & { collection?: { id: number; name: string } | null }) | null
}>()

const emit = defineEmits<{
  'update:modelValue': [v: boolean]
  'jump-seq': [seq: number]
}>()

const router = useRouter()

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

function goCollection() {
  visible.value = false
  void router.push({ name: 'QuestionList' })
}

async function exportIssues() {
  await I.downloadIssuesCsv(props.batchId)
}
</script>

<template>
  <el-dialog v-model="visible" title="导入结果" width="520px">
    <div v-if="result" class="ir-body">
      <div class="ir-kpis">
        <StatTile density="sm" align="center" label="已入库" :value="result.created" tone="success" />
        <StatTile density="sm" align="center" label="已跳过" :value="result.skipped" />
        <StatTile
          density="sm"
          align="center"
          label="失败"
          :value="result.failed"
          :tone="result.failed > 0 ? 'danger' : 'default'"
        />
      </div>

      <div v-if="result.collection" class="ir-col">
        已归入题夹：<strong>{{ result.collection.name }}</strong>
      </div>

      <ul v-if="result.failed_items?.length" class="ir-list is-bad">
        <li v-for="f in result.failed_items" :key="f.seq">
          <button type="button" class="ir-link" @click="emit('jump-seq', f.seq)">
            第 {{ f.seq }} 题
          </button>
          ：{{ f.reason }}
        </li>
      </ul>

      <ul v-if="result.skipped_items?.length" class="ir-list">
        <li v-for="s in result.skipped_items" :key="s.seq">
          <button type="button" class="ir-link" @click="emit('jump-seq', s.seq)">
            第 {{ s.seq }} 题
          </button>
          ：{{ s.reason }}
        </li>
      </ul>
    </div>

    <template #footer>
      <el-button v-if="result && (result.failed > 0 || result.skipped > 0)" @click="exportIssues">
        导出异常行 CSV
      </el-button>
      <el-button @click="visible = false">继续留在本批</el-button>
      <el-button type="primary" @click="goCollection">前往题库查看</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.ir-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.ir-kpis {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: var(--zf-space-3);
}
.ir-col {
  padding: var(--zf-space-2) var(--zf-space-3);
  border-radius: var(--zf-radius-md);
  background: var(--zf-info-bg);
  color: var(--zf-brand-deep);
  font-size: 13px;
}
.ir-list {
  margin: 0;
  padding-left: 18px;
  max-height: 180px;
  overflow-y: auto;
  font-size: 12.5px;
  color: var(--zf-text-secondary);
}
.ir-list.is-bad {
  color: var(--zf-danger);
}
.ir-link {
  border: none;
  background: transparent;
  color: #4338ca;
  cursor: pointer;
  padding: 0;
  font-weight: 600;
}
</style>
