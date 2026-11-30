<script setup lang="ts">
/**
 * 知识点「结构操作」面板：合并 / 合并历史回滚 / 批量打标。
 *
 * ★★ 为什么单独一个组件：管理页已经 1600+ 行，而这三件事共用同一个前提
 *    （选中了一个知识点），放在一起读得顺；散在页面各处则要靠老师自己找。
 *
 * ★ 三条边界写在界面上，不藏着：
 *   1. 合并是**可回滚**的：题目/条目关联会整批迁移，日志里能一键还原，
 *      但回滚只还原关联，不还原「合并时被吞掉的同名节点」。
 *   2. 合并历史按**当前知识点**过滤（既当源也当目标）。
 *   3. 批量打标的标签只属于你自己；没有写权限的知识点会被后端跳过，
 *      这里把「跳过几条、为什么」原样列出来，而不是只说「部分失败」。
 */
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, ref } from 'vue'

import * as K from '@/api/knowledge'

const props = defineProps<{
  nodeId: number
  nodeName?: string
  /** 同任务下的其他知识点（合并目标只能在这里选，跨任务合并没有语义）。 */
  siblings: Array<{ id: number; name: string; code: string }>
}>()
const emit = defineEmits<{ changed: [] }>()

const errMsg = (e: unknown): string =>
  e instanceof Error ? e.message : String(e)

// ── 合并 ──
const mergeVisible = ref(false)
const mergeTarget = ref<number | null>(null)
const mergeReason = ref('')
const merging = ref(false)
const mergeTargets = computed(() =>
  props.siblings.filter((n) => n.id !== props.nodeId),
)

function openMerge(): void {
  mergeTarget.value = null
  mergeReason.value = ''
  mergeVisible.value = true
}

async function submitMerge(): Promise<void> {
  if (!mergeTarget.value) {
    ElMessage.warning('先选要合并到的目标知识点')
    return
  }
  const target = mergeTargets.value.find((n) => n.id === mergeTarget.value)
  merging.value = true
  try {
    const r = await K.mergeNodes({
      source_id: props.nodeId,
      target_id: mergeTarget.value,
      reason: mergeReason.value.trim(),
    })
    const migrated = Object.entries(r.counts || {})
      .filter(([, v]) => Number(v) > 0)
      .map(([k, v]) => `${k} ${v}`)
      .join('、')
    ElMessage.success(`已合并到「${target?.name ?? ''}」${migrated ? `（迁移 ${migrated}）` : ''}`)
    mergeVisible.value = false
    emit('changed')
  } catch (e) {
    ElMessage.error(errMsg(e))
  } finally {
    merging.value = false
  }
}

// ── 合并历史 ──
const historyVisible = ref(false)
const historyLoading = ref(false)
const history = ref<K.MergeLog[]>([])

async function openHistory(): Promise<void> {
  historyVisible.value = true
  historyLoading.value = true
  try {
    history.value = await K.listMerges(props.nodeId)
  } catch (e) {
    ElMessage.error(errMsg(e))
    history.value = []
  } finally {
    historyLoading.value = false
  }
}

async function rollback(row: K.MergeLog): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `回滚后，「${row.source_name}」会重新独立，题目/条目关联回到合并前的状态。`
      + '合并时被吞掉的同名节点不会自动重建。',
      `回滚合并 #${row.id}`,
      { type: 'warning', confirmButtonText: '确认回滚' },
    )
  } catch {
    return
  }
  try {
    const r = await K.rollbackMerge(row.id)
    ElMessage.success(
      `已回滚：恢复题目关联 ${r.question_links_restored} 条、`
      + `还原节点边 ${r.edges_restored} 条`,
    )
    await openHistory()
    emit('changed')
  } catch (e) {
    ElMessage.error(errMsg(e))
  }
}

// ── 批量打标 ──
const tagVisible = ref(false)
const tags = ref<K.KnowledgeTag[]>([])
const tagMode = ref<'add' | 'remove'>('add')
const tagIds = ref<number[]>([])
const includeTask = ref(true)
const tagging = ref(false)
const tagResult = ref<K.BulkTagResult | null>(null)

async function openBulkTag(): Promise<void> {
  tagVisible.value = true
  tagResult.value = null
  tagIds.value = []
  tagMode.value = 'add'
  includeTask.value = true
  try {
    tags.value = await K.listTags()
  } catch (e) {
    ElMessage.error(errMsg(e))
    tags.value = []
  }
}

const targetNodeIds = computed(() => (
  includeTask.value
    ? props.siblings.map((n) => n.id)
    : [props.nodeId]
))

async function submitBulkTag(): Promise<void> {
  if (!tagIds.value.length) {
    ElMessage.warning('先选标签')
    return
  }
  tagging.value = true
  try {
    const body: Parameters<typeof K.bulkApplyTags>[0] = {
      node_ids: targetNodeIds.value,
    }
    if (tagMode.value === 'add') body.add_tag_ids = tagIds.value
    else body.remove_tag_ids = tagIds.value
    tagResult.value = await K.bulkApplyTags(body)
    ElMessage.success(`已处理 ${tagResult.value.affected} 个知识点`)
    emit('changed')
  } catch (e) {
    ElMessage.error(errMsg(e))
  } finally {
    tagging.value = false
  }
}
</script>

<template>
  <section class="node-ops">
    <div class="node-ops__head">
      <h3 class="node-ops__title">结构操作</h3>
      <span class="node-ops__hint">
        合并会迁移题目与条目关联，可在「合并历史」回滚；批量打标只动你自己的标签
      </span>
    </div>
    <div class="node-ops__row">
      <el-button size="small" @click="openMerge">合并到…</el-button>
      <el-button size="small" @click="openHistory">合并历史</el-button>
      <el-button size="small" @click="openBulkTag">批量打标</el-button>
    </div>

    <!-- 合并 -->
    <el-dialog v-model="mergeVisible" title="合并知识点" width="520px">
      <el-alert
        type="warning" :closable="false" show-icon
        title="合并后，源知识点的题目与条目关联会迁到目标知识点，源点标记为已合并"
        class="node-ops__alert"
      />
      <el-form label-width="88px">
        <el-form-item label="源知识点">
          <span class="node-ops__mono">{{ nodeName }}（#{{ nodeId }}）</span>
        </el-form-item>
        <el-form-item label="合并到">
          <el-select
            v-model="mergeTarget" filterable placeholder="同任务下的另一个知识点"
            style="width: 100%"
          >
            <el-option
              v-for="n in mergeTargets" :key="n.id"
              :label="`${n.name}（${n.code}）`" :value="n.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="原因">
          <el-input
            v-model="mergeReason" type="textarea" :rows="2"
            placeholder="例如：两个点讲的是同一件事，保留编码更规范的那个"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="mergeVisible = false">取消</el-button>
        <el-button type="primary" :loading="merging" @click="submitMerge">确认合并</el-button>
      </template>
    </el-dialog>

    <!-- 合并历史 -->
    <el-dialog v-model="historyVisible" title="合并历史" width="720px">
      <div v-loading="historyLoading">
        <el-table :data="history" size="small" empty-text="这个知识点没有合并记录">
          <el-table-column prop="id" label="#" width="60" />
          <el-table-column label="关系" min-width="200">
            <template #default="{ row }">
              {{ row.source_name }} → {{ row.target_name }}
            </template>
          </el-table-column>
          <el-table-column prop="reason" label="原因" min-width="150" show-overflow-tooltip />
          <el-table-column prop="created_at" label="时间" width="170" />
          <el-table-column label="状态" width="110">
            <template #default="{ row }">
              <el-tag v-if="row.rolled_back_at" size="small" type="info">已回滚</el-tag>
              <el-tag v-else size="small" type="success">生效中</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="90">
            <template #default="{ row }">
              <el-button
                v-if="row.can_rollback" link type="primary" size="small"
                @click="rollback(row)"
              >回滚</el-button>
              <span v-else class="node-ops__dim">—</span>
            </template>
          </el-table-column>
        </el-table>
      </div>
    </el-dialog>

    <!-- 批量打标 -->
    <el-dialog v-model="tagVisible" title="批量打标" width="520px">
      <el-form label-width="88px">
        <el-form-item label="范围">
          <el-radio-group v-model="includeTask">
            <el-radio :value="true">本任务全部知识点（{{ siblings.length }} 个）</el-radio>
            <el-radio :value="false">仅当前知识点</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="动作">
          <el-radio-group v-model="tagMode">
            <el-radio value="add">加标签</el-radio>
            <el-radio value="remove">去标签</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="标签">
          <el-select
            v-model="tagIds" multiple filterable placeholder="选择我的标签"
            style="width: 100%"
          >
            <el-option
              v-for="t in tags" :key="t.id"
              :label="t.name" :value="t.id"
            />
          </el-select>
        </el-form-item>
      </el-form>
      <el-alert
        v-if="tagResult" type="info" :closable="false" show-icon
        :title="`处理 ${tagResult.affected} 个；新增 ${tagResult.added_links}、移除 ${tagResult.removed_links}`
          + (tagResult.skipped_no_permission.length
            ? `；${tagResult.skipped_no_permission.length} 个没有写权限已跳过` : '')
          + (tagResult.skipped_full.length
            ? `；${tagResult.skipped_full.length} 个已满 8 个标签` : '')"
      />
      <template #footer>
        <el-button @click="tagVisible = false">关闭</el-button>
        <el-button type="primary" :loading="tagging" @click="submitBulkTag">执行</el-button>
      </template>
    </el-dialog>
  </section>
</template>

<style scoped>
.node-ops { margin-top: 14px; padding: 12px 14px; border: 1px dashed var(--el-border-color); border-radius: 8px; }
.node-ops__head { display: flex; align-items: baseline; gap: 10px; flex-wrap: wrap; margin-bottom: 10px; }
.node-ops__title { margin: 0; font-size: 14px; }
.node-ops__hint { font-size: 12px; color: var(--el-text-color-secondary); }
.node-ops__row { display: flex; gap: 8px; flex-wrap: wrap; }
.node-ops__alert { margin-bottom: 12px; }
.node-ops__mono { font-family: Consolas, monospace; font-size: 13px; }
.node-ops__dim { color: var(--el-text-color-placeholder); }
</style>
