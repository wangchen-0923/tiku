<script setup lang="ts">
/**
 * 答题卡列表。
 *
 * ★ 新链路：建卡（手工）→ 绑定试卷 → 导出打印 → 扫描识别。
 *   列表不再有「由试卷生成」，样式与模板合并为「答题卡」。
 */
import { ElMessage, ElMessageBox } from 'element-plus'
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'

import * as S from '@/api/sheet'
import EmptyState from '@/components/ui/EmptyState.vue'
import PageHeader from '@/components/ui/PageHeader.vue'
import RowActions, { type RowAction } from '@/components/ui/RowActions.vue'

const router = useRouter()
const rows = ref<S.SheetTemplateBrief[]>([])
const loading = ref(false)
const error = ref('')
const keyword = ref('')
const status = ref('')

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    rows.value = await S.listTemplates({
      keyword: keyword.value || undefined,
      status: status.value || undefined,
    })
  } catch (e) {
    error.value = e instanceof Error ? e.message : '加载失败'
    rows.value = []
  } finally {
    loading.value = false
  }
}

onMounted(load)

function createNew(): void {
  void router.push({ name: 'SheetDesignerNew' })
}

function edit(row: S.SheetTemplateBrief): void {
  void router.push({ name: 'SheetDesigner', params: { id: row.id } })
}

async function copy(row: S.SheetTemplateBrief): Promise<void> {
  try {
    const t = await S.duplicateTemplate(row.id)
    ElMessage.success(`已复制为草稿 v${t.version}`)
    await load()
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '复制失败')
  }
}

async function remove(row: S.SheetTemplateBrief): Promise<void> {
  try {
    await ElMessageBox.confirm(
      row.status === 'DRAFT'
        ? `删除草稿「${row.name}」？`
        : `停用「${row.name}」？历史扫描仍可识别，但新作业不能再选这张卡。`,
      row.status === 'DRAFT' ? '删除草稿' : '停用答题卡',
      {
        confirmButtonText: row.status === 'DRAFT' ? '删除' : '停用',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  try {
    await S.deleteTemplate(row.id)
    ElMessage.success('已处理')
    await load()
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '删除失败')
  }
}

async function pdf(row: S.SheetTemplateBrief): Promise<void> {
  try {
    const blob = await S.getTemplatePdfBlob(row.id)
    S.downloadBlob(blob, `${row.name}-v${row.version}.pdf`)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : 'PDF 下载失败')
  }
}

function scan(): void {
  void router.push({ name: 'SheetScan' })
}

function rowActions(row: S.SheetTemplateBrief): RowAction[] {
  const acts: RowAction[] = []
  if (row.status === 'DRAFT' && row.can_edit !== false) {
    acts.push({ key: 'edit', label: '编辑' })
  } else {
    acts.push({ key: 'copy', label: '复制为新版本' })
  }
  if (row.asset_id) acts.push({ key: 'pdf', label: '下载 PDF' })
  if (row.can_edit !== false) {
    acts.push({
      key: 'delete',
      label: row.status === 'DRAFT' ? '删除草稿' : '停用此卡',
      danger: true,
    })
  }
  return acts
}

function onRowAction(key: string, row: S.SheetTemplateBrief): void {
  if (key === 'edit') edit(row)
  else if (key === 'copy') void copy(row)
  else if (key === 'pdf') void pdf(row)
  else if (key === 'delete') void remove(row)
}
</script>

<template>
  <div class="zf-stack">
    <PageHeader title="答题卡">
      <template #actions>
        <el-button @click="scan">扫描识别</el-button>
        <el-button type="primary" @click="createNew">新建答题卡</el-button>
      </template>
    </PageHeader>

    <el-alert
      v-if="error"
      type="error"
      :closable="false"
      show-icon
      :title="error"
    />

    <section class="zf-card">
      <div class="zf-card__head">
        <h2 class="zf-card__title">全部答题卡</h2>
        <span class="zf-dim count">共 {{ rows.length }} 份</span>
        <div class="sp"></div>
        <el-input
          v-model="keyword"
          clearable
          size="small"
          placeholder="按名称搜索"
          style="width: 180px"
          @keyup.enter="load"
        />
        <el-select
          v-model="status"
          clearable
          size="small"
          placeholder="全部状态"
          style="width: 130px"
          @change="load"
        >
          <el-option label="草稿" value="DRAFT" />
          <el-option label="已发布" value="ACTIVE" />
          <el-option label="已弃用" value="DEPRECATED" />
        </el-select>
        <el-button size="small" @click="load">刷新</el-button>
      </div>
      <div class="zf-card__body">
        <el-table v-loading="loading" :data="rows" size="small">
          <el-table-column prop="name" label="名称" min-width="180">
            <template #default="{ row }">
              <a class="link" @click="edit(row)">{{ row.name }}</a>
            </template>
          </el-table-column>
          <el-table-column label="纸张" width="124">
            <template #default="{ row }">
              <span class="paper">
                {{ S.PAGE_SIZE_LABEL[row.page_size] ?? row.page_size }}
              </span>
            </template>
          </el-table-column>
          <el-table-column prop="page_count" label="页数" width="70" />
          <el-table-column prop="question_count" label="题量" width="70" />
          <el-table-column prop="total_score" label="总分" width="70" />
          <el-table-column label="版本" width="70">
            <template #default="{ row }">v{{ row.version }}</template>
          </el-table-column>
          <el-table-column label="状态" width="96">
            <template #default="{ row }">
              <el-tag
                size="small"
                :type="S.TEMPLATE_STATUS_TONE[row.status] ?? 'info'"
              >
                {{ S.TEMPLATE_STATUS_LABEL[row.status] ?? row.status }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="190" fixed="right">
            <template #default="{ row }">
              <RowActions :items="rowActions(row)" @action="(k) => onRowAction(k, row)" />
            </template>
          </el-table-column>
          <template #empty>
            <EmptyState
              v-if="!loading"
              tone="guide"
              text="还没有答题卡"
              action-text="新建答题卡"
              @action="createNew"
            />
          </template>
        </el-table>
      </div>
    </section>
  </div>
</template>

<style scoped>
.count {
  font-size: var(--zf-text-xs);
}
.sp {
  flex: 1;
}
.paper {
  white-space: nowrap;
}
.link {
  color: var(--zf-primary);
  cursor: pointer;
}
</style>
