<script setup lang="ts">
/**
 * 独立知识库 · 资料板块（P1 HTTP 闭环的前端落点）。
 *
 * ★★ 「资料 → 原文块 → 知识卡 → 题目引文」是独立知识库的主链。
 *   本页承载前两环：上传教材资料、看抽取切块结果、切共享范围。
 *   AI 拆解候选与知识卡确认沿用既有 import 向导（S-2/S-3 同档权限），
 *   不在这里重造六段编辑器（那是 P3，与 P0 删字段耦合）。
 *
 * ★ 状态展示口径（R58/R59/P1-11）：不显示裸 PARSED，拆成
 *   「解析：已完成 / 提交进度：N 条已入库（M 次提交）」两行语义。
 *
 * ★ P3 补齐三处操作：标记切块错误（FLAGGED + KnowledgeBlockFlag）、
 *   整份重新切块（新 revision，旧块保留可追溯）、挂知识点节点。
 *   「挂节点」只是资料↔知识点的反向导航索引，不等于已入库出题依据。
 */
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, ref } from 'vue'

import {
  deleteKnowledgeDocument, getKnowledgeBlock, getKnowledgeDocument,
  listBlockQuestions, listKnowledgeDocuments, markSegmentError,
  reextractDocument, setDocumentNodes, setDocumentVisibility,
  uploadKnowledgeDocument,
  type KnowledgeBlockFlagItem, type KnowledgeDocumentItem,
  type KnowledgeSourceBlockItem, type KnowledgeVisibility,
} from '@/api/knowledge'
import { flattenNodes, getCourseTree, listCourses } from '@/api/knowledge'

const loading = ref(false)
const items = ref<KnowledgeDocumentItem[]>([])
const total = ref(0)
const selectedId = ref<number | null>(null)
const detail = ref<KnowledgeDocumentItem | null>(null)
const blocks = ref<KnowledgeSourceBlockItem[]>([])

const uploadVisible = ref(false)
const uploading = ref(false)
const upFile = ref<File | null>(null)
const upTitle = ref('')
const upVisibility = ref<KnowledgeVisibility>('ORG')

// ── P3：资料↔知识点挂接 ──
const nodes = ref<Array<{ id: number; name: string; source: string }>>([])
const allNodes = ref<Array<{ id: number; name: string; code: string }>>([])
const nodeDialogVisible = ref(false)
const selectedNodeIds = ref<number[]>([])
const nodeLoading = ref(false)
const nodeKeyword = ref('')
const filteredNodes = computed(() => {
  const kw = nodeKeyword.value.trim().toLowerCase()
  if (!kw) return allNodes.value.slice(0, 200)
  return allNodes.value.filter(
    (n) => n.name.toLowerCase().includes(kw) || n.code.toLowerCase().includes(kw),
  ).slice(0, 200)
})

// ── P3：切块错误标记 / 整份重切 / 块详情 ──
const flagVisible = ref(false)
const flagBlock = ref<KnowledgeSourceBlockItem | null>(null)
const flagReason = ref('')
const blockDetailVisible = ref(false)
const blockDetail = ref<KnowledgeSourceBlockItem | null>(null)
const blockQuestions = ref<Array<{ id: number; stem_text: string; verify_state: string }>>([])
const reextractVisible = ref(false)
const reextractText = ref('')
const reextracting = ref(false)

function parseText(d: KnowledgeDocumentItem): string {
  if (d.is_complete) return '已完成'
  const map: Record<string, string> = {
    PENDING: '待抽取', EXTRACTING: '抽取中', EXTRACTED: '已抽取',
    PARSING: 'AI 解析中', PARSED: '已完成',
    EXTRACT_FAILED: '抽取失败', PARSE_FAILED: '解析失败',
    RETRYING: '重试中', CANCELED: '已取消',
  }
  return map[d.parse_status] ?? '未知状态'
}

/** P1-11：不显示裸 PARSED，语义拆成「解析 / 提交进度」。 */
function statusText(d: KnowledgeDocumentItem): string {
  if (d.is_complete || d.parse_status === 'PARSED') {
    return `解析：${parseText(d)} · 提交进度：${d.commit_entry_count} 条已入库（${d.commit_batch_count} 次提交）`
  }
  return `解析：${parseText(d)}`
}

function statusType(d: KnowledgeDocumentItem): string {
  if (d.is_complete) return 'success'
  if (d.parse_status.endsWith('FAILED')) return 'danger'
  if (['EXTRACTING', 'PARSING', 'RETRYING'].includes(d.parse_status)) return 'warning'
  return 'info'
}

onMounted(async () => { await load() })

async function load(): Promise<void> {
  loading.value = true
  try {
    const paged = await listKnowledgeDocuments({ page_size: 50 })
    items.value = paged.items
    total.value = paged.total
  } catch (e) {
    ElMessage.error((e as Error).message || '资料列表加载失败')
    items.value = []
  } finally {
    loading.value = false
  }
}

async function openDetail(id: number): Promise<void> {
  selectedId.value = id
  try {
    const d = await getKnowledgeDocument(id)
    detail.value = d
    blocks.value = d.blocks
    nodes.value = d.nodes || []
  } catch (e) {
    ElMessage.error((e as Error).message || '资料详情加载失败')
  }
}

async function onUpload(): Promise<void> {
  if (!upFile.value) {
    ElMessage.warning('请先选择文件')
    return
  }
  uploading.value = true
  try {
    const created = await uploadKnowledgeDocument(
      upFile.value, upTitle.value, upVisibility.value,
    )
    ElMessage.success(
      `资料已上传，抽取 ${created.char_count} 字符，切成 ${created.extract?.block_count ?? 0} 块`,
    )
    uploadVisible.value = false
    upFile.value = null
    upTitle.value = ''
    await load()
    await openDetail(created.id)
  } catch (e) {
    ElMessage.error((e as Error).message || '上传失败')
  } finally {
    uploading.value = false
  }
}

async function onChangeVisibility(v: KnowledgeVisibility): Promise<void> {
  if (!detail.value) return
  try {
    const r = await setDocumentVisibility(detail.value.id, v)
    ElMessage.success(
      `共享范围已切换；级联重算 ${r.recomputed_entries} 张知识卡，变更 ${r.changed_entries} 张`,
    )
    await openDetail(detail.value.id)
    await load()
  } catch (e) {
    ElMessage.error((e as Error).message || '共享范围切换失败')
  }
}

async function loadAllNodes(): Promise<void> {
  if (allNodes.value.length) return
  nodeLoading.value = true
  try {
    const paged = await listCourses()
    const trees = await Promise.all(
      (paged.items || []).map((c) => getCourseTree(c.id)),
    )
    // ★ 用现成 flattenNodes（parts→chapters→children→children，且只取 NODE），
    //   不要手写层级——字段名猜错会静默得到空列表（本项目反复踩的坑）。
    allNodes.value = trees.flatMap((t) =>
      flattenNodes(t).map((n) => ({
        id: n.id, name: n.name, code: String(n.code || ''),
      })),
    )
  } catch (e) {
    ElMessage.error((e as Error).message || '知识点列表加载失败')
  } finally {
    nodeLoading.value = false
  }
}

async function openNodeDialog(): Promise<void> {
  await loadAllNodes()
  selectedNodeIds.value = nodes.value.map((n) => n.id)
  nodeDialogVisible.value = true
}

async function onSaveNodes(): Promise<void> {
  if (!detail.value) return
  try {
    const r = await setDocumentNodes(detail.value.id, selectedNodeIds.value)
    ElMessage.success(`已挂 ${r.node_ids.length} 个知识点（导航索引，不自动产生出题依据）`)
    nodeDialogVisible.value = false
    await openDetail(detail.value.id)
    await load()
  } catch (e) {
    ElMessage.error((e as Error).message || '挂知识点失败')
  }
}

async function onMarkFlag(block: KnowledgeSourceBlockItem): Promise<void> {
  flagBlock.value = block
  flagReason.value = ''
  flagVisible.value = true
}

async function submitFlag(): Promise<void> {
  if (!flagBlock.value) return
  const reason = flagReason.value.trim()
  if (!reason) {
    ElMessage.warning('请填写切块错误原因（会记入 KnowledgeBlockFlag）')
    return
  }
  try {
    const r = await markSegmentError(flagBlock.value.id, reason)
    // ★ 返回体已含完整块：直接就地替换，不等二次请求（P3-C）。
    const idx = blocks.value.findIndex((b) => b.id === r.block.id)
    if (idx >= 0) {
      blocks.value[idx] = { ...r.block, historical_flags: r.historical_flags || [] }
    }
    flagVisible.value = false
    ElMessage.success(`已标记，当前生命周期：${r.lifecycle}；原文未改动`)
  } catch (e) {
    ElMessage.error((e as Error).message || '标记失败')
  }
}

async function openBlockDetail(block: KnowledgeSourceBlockItem): Promise<void> {
  try {
    const [b, q] = await Promise.all([
      getKnowledgeBlock(block.id), listBlockQuestions(block.id),
    ])
    blockDetail.value = b
    blockQuestions.value = q.items || []
    blockDetailVisible.value = true
  } catch (e) {
    ElMessage.error((e as Error).message || '原文块详情加载失败')
  }
}

function flagText(flag: KnowledgeBlockFlagItem): string {
  return flag.historical
    ? `${flag.label || `历史标记来自 revision ${flag.from_revision}`}：${flag.reason}`
    : flag.reason
}

async function openReextract(): Promise<void> {
  if (!detail.value) return
  // reextract 需要整篇原文；资料详情接口不带 full_text，提示用户粘贴修正后的文本。
  reextractText.value = ''
  reextractVisible.value = true
}

async function submitReextract(): Promise<void> {
  if (!detail.value) return
  if (!reextractText.value.trim()) {
    ElMessage.warning('重新切块需要提供整份文本（留空不动作）')
    return
  }
  reextracting.value = true
  try {
    const r = await reextractDocument(detail.value.id, reextractText.value)
    ElMessage.success(
      `已升到第 ${r.revision} 版，切成 ${r.block_count} 块；${r.rollback_hint}`,
    )
    reextractVisible.value = false
    await openDetail(detail.value.id)
    await load()
  } catch (e) {
    ElMessage.error((e as Error).message || '重新切块失败（旧块未被改动）')
  } finally {
    reextracting.value = false
  }
}

async function onDelete(id: number): Promise<void> {
  // ★ 检查修复：软删会连带资料下所有原文块，误点无撤销入口——先二次确认。
  try {
    await ElMessageBox.confirm(
      '软删后资料与原文块将不在界面可见（历史题目引用仍可追溯），确认删除？',
      '删除资料',
      { type: 'warning', confirmButtonText: '确认删除', cancelButtonText: '取消' },
    )
  } catch {
    return  // 用户取消
  }
  try {
    await deleteKnowledgeDocument(id)
    ElMessage.success('资料已软删，历史引用仍可追溯')
    if (selectedId.value === id) {
      selectedId.value = null
      detail.value = null
      blocks.value = []
    }
    await load()
  } catch (e) {
    ElMessage.error((e as Error).message || '删除失败')
  }
}
</script>

<template>
  <div class="kb-page">
    <header class="kb-page__head">
      <div>
        <h1>独立知识库</h1>
        <p class="kb-page__sub">
          上传教材资料 → AI 抽取切块 → 确认入库 → 关联知识点 → 题目引文可追溯
        </p>
      </div>
      <el-button type="primary" @click="uploadVisible = true">上传资料</el-button>
    </header>

    <div class="kb-layout">
      <!-- 左：资料列表 -->
      <section class="kb-panel kb-panel--list">
        <div class="kb-panel__title">
          <span>我的资料</span>
          <el-tag size="small" type="info">共 {{ total }} 份</el-tag>
        </div>
        <el-table
          v-loading="loading" :data="items" height="440" size="small"
          highlight-current-row :current-row-key="selectedId" row-key="id"
          @row-click="(row: KnowledgeDocumentItem) => openDetail(row.id)"
        >
          <el-table-column prop="title" label="资料" min-width="140" show-overflow-tooltip />
          <el-table-column label="状态" width="170">
            <template #default="{ row }">
              <el-tag :type="statusType(row)" size="small">{{ statusText(row) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="共享" width="90">
            <template #default="{ row }">
              <el-tag :type="row.visibility === 'ORG' ? 'success' : 'warning'" size="small" effect="plain">
                {{ row.visibility === 'ORG' ? '机构' : '私有' }}
              </el-tag>
            </template>
          </el-table-column>
        </el-table>
      </section>

      <!-- 右：资料详情 + 原文块 -->
      <section class="kb-panel kb-panel--detail">
        <template v-if="detail">
          <div class="kb-detail__head">
            <div>
              <h2>{{ detail.title }}</h2>
              <p class="kb-detail__meta">
                {{ detail.source_filename }} · {{ detail.char_count }} 字 ·
                {{ detail.page_count }} 页 · 第 {{ detail.current_revision }} 版
              </p>
            </div>
            <div class="kb-detail__actions">
              <el-select
                :model-value="detail.visibility" size="small" style="width: 110px"
                @change="onChangeVisibility"
              >
                <el-option label="机构可见" value="ORG" />
                <el-option label="仅自己" value="PERSONAL" />
              </el-select>
              <el-button size="small" @click="openNodeDialog">挂知识点</el-button>
              <el-button size="small" @click="openReextract">重新切块</el-button>
              <el-button size="small" type="danger" plain @click="onDelete(detail.id)">删除</el-button>
            </div>
          </div>

          <div class="kb-detail__stats">
            <el-statistic title="原文块" :value="detail.block_count ?? blocks.length" />
            <el-statistic title="关联知识点" :value="detail.node_count ?? 0" />
            <el-statistic title="入库条目" :value="detail.commit_entry_count" />
          </div>

          <h3 class="kb-section-title">原文块（引文校验与追溯的依据）</h3>
          <div class="kb-blocks">
            <article v-for="b in blocks" :key="b.id" class="kb-block">
              <div class="kb-block__head">
                <el-tag size="small" effect="plain">#{{ b.seq }}</el-tag>
                <span v-if="b.page_no" class="kb-block__page">第 {{ b.page_no }} 页</span>
                <span class="kb-block__path">{{ b.heading_path }}</span>
                <el-tag
                  v-if="b.lifecycle !== 'ACTIVE'" size="small" type="warning"
                  effect="dark"
                >{{ b.lifecycle === 'FLAGGED' ? '已标记切块错误' : '已废弃' }}</el-tag>
                <el-button link size="small" @click="openBlockDetail(b)">详情</el-button>
                <el-button
                  v-if="b.lifecycle === 'ACTIVE'" link size="small" type="danger"
                  @click="onMarkFlag(b)"
                >标记错误</el-button>
              </div>
              <p class="kb-block__text">{{ b.text }}</p>
              <p v-if="b.error_msg" class="kb-block__err">标记原因：{{ b.error_msg }}</p>
              <p
                v-for="f in (b.historical_flags || [])" :key="`h${f.id}`"
                class="kb-block__err"
              >{{ flagText(f) }}</p>
            </article>
            <el-empty v-if="!blocks.length" description="暂无原文块" :image-size="60" />
          </div>
        </template>
        <el-empty v-else description="从左侧选一份资料，查看抽取结果与原文块" />
      </section>
    </div>

    <!-- 上传对话框 -->
    <el-dialog v-model="uploadVisible" title="上传教材资料" width="480px">
      <p class="kb-dialog__hint">
        支持 .docx / .pdf / .txt，上传后自动抽取文本并按标题切块；
        AI 拆解候选需到「导入题目」向导确认后才入库。
      </p>
      <el-upload
        class="kb-dialog__upload"
        :auto-upload="false" :limit="1" accept=".docx,.pdf,.txt"
        :on-change="(f: any) => { upFile = f.raw }"
      >
        <el-button type="primary" plain>选择文件</el-button>
        <template #tip>
          <div class="kb-dialog__tip">{{ upFile ? upFile.name : '未选择文件' }}</div>
        </template>
      </el-upload>
      <div class="kb-dialog__row">
        <label>资料标题</label>
        <el-input v-model="upTitle" placeholder="留空则用文件名" clearable />
      </div>
      <div class="kb-dialog__row">
        <label>共享范围</label>
        <el-radio-group v-model="upVisibility">
          <el-radio-button value="ORG">机构可见</el-radio-button>
          <el-radio-button value="PERSONAL">仅自己</el-radio-button>
        </el-radio-group>
      </div>
      <template #footer>
        <el-button @click="uploadVisible = false">取消</el-button>
        <el-button type="primary" :loading="uploading" @click="onUpload">上传并抽取</el-button>
      </template>
    </el-dialog>

    <!-- 挂知识点（导航索引；不自动生成出题依据） -->
    <el-dialog v-model="nodeDialogVisible" title="关联知识点" width="560px">
      <p class="kb-dialog__hint">
        这里只建立「资料 ↔ 知识点」的反向导航索引。真正的出题依据来自导入向导确认入库的知识卡，
        挂节点本身不会提升出题质量。
      </p>
      <el-input v-model="nodeKeyword" placeholder="按知识点名称或编码筛选" clearable style="margin-bottom: 10px" />
      <el-select
        v-model="selectedNodeIds" multiple filterable :filter-method="(v: string) => { nodeKeyword = v }"
        :loading="nodeLoading" style="width: 100%" placeholder="选择知识点"
      >
        <el-option
          v-for="n in filteredNodes" :key="n.id" :label="`${n.name}（${n.code}）`" :value="n.id"
        />
      </el-select>
      <template #footer>
        <el-button @click="nodeDialogVisible = false">取消</el-button>
        <el-button type="primary" @click="onSaveNodes">保存关联</el-button>
      </template>
    </el-dialog>

    <!-- 标记切块错误：只改生命周期与旗标，不动原文 -->
    <el-dialog v-model="flagVisible" title="标记切块错误" width="480px">
      <p class="kb-dialog__hint">
        块 #{{ flagBlock?.seq }}（{{ flagBlock?.page_no ? `第 ${flagBlock.page_no} 页` : '未知页' }}）
        将置为 FLAGGED，并在 KnowledgeBlockFlag 留下标记人与原因；原文不改动。
      </p>
      <el-input
        v-model="flagReason" type="textarea" :rows="3"
        placeholder="例如：标题与正文被切错边界，正文应归并到上一段"
      />
      <template #footer>
        <el-button @click="flagVisible = false">取消</el-button>
        <el-button type="primary" @click="submitFlag">确认标记</el-button>
      </template>
    </el-dialog>

    <!-- 原文块详情：前后上下文 + 当前/历史标记 + 反向题目 -->
    <el-dialog v-model="blockDetailVisible" title="原文块详情" width="680px">
      <template v-if="blockDetail">
        <p class="kb-dialog__hint">
          #{{ blockDetail.seq }} · {{ blockDetail.page_no ? `第 ${blockDetail.page_no} 页` : '未知页' }} ·
          {{ blockDetail.heading_path }} · 生命周期 {{ blockDetail.lifecycle }}
        </p>
        <div class="kb-detail-context"><b>上一段</b><p>{{ blockDetail.prev_text || '（无）' }}</p></div>
        <div class="kb-detail-context kb-detail-context--main"><b>本段原文</b><p>{{ blockDetail.text }}</p></div>
        <div class="kb-detail-context"><b>下一段</b><p>{{ blockDetail.next_text || '（无）' }}</p></div>
        <p v-for="f in (blockDetail.flags || [])" :key="`f${f.id}`" class="kb-block__err">{{ flagText(f) }}</p>
        <p v-for="f in (blockDetail.historical_flags || [])" :key="`hf${f.id}`" class="kb-block__err">{{ flagText(f) }}</p>
        <h4 class="kb-section-title">引用该块的题目（{{ blockQuestions.length }}）</h4>
        <p v-for="q in blockQuestions" :key="q.id" class="kb-detail-q">
          #{{ q.id }} · {{ q.verify_state }} · {{ q.stem_text }}
        </p>
        <el-empty v-if="!blockQuestions.length" description="暂无题目引用此块" :image-size="50" />
      </template>
      <template #footer>
        <el-button @click="blockDetailVisible = false">关闭</el-button>
      </template>
    </el-dialog>

    <!-- 整份重新切块：旧 revision 软删、新 revision 落块，历史引用仍可追溯 -->
    <el-dialog v-model="reextractVisible" title="整份重新切块" width="640px">
      <p class="kb-dialog__hint">
        重新切块会升版本并重建原文块；旧块转入历史但仍可被题目引用追溯。
        请粘贴**修正后的整份原文**（上传文件不再重复上传）。
      </p>
      <el-input
        v-model="reextractText" type="textarea" :rows="10"
        placeholder="整份教材文本（留空不动作）"
      />
      <template #footer>
        <el-button @click="reextractVisible = false">取消</el-button>
        <el-button type="primary" :loading="reextracting" @click="submitReextract">确认重新切块</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.kb-page { padding: 20px 24px; }
.kb-page__head { display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 16px; }
.kb-page__head h1 { margin: 0; font-size: 22px; }
.kb-page__sub { margin: 6px 0 0; color: var(--el-text-color-secondary); font-size: 13px; }
.kb-layout { display: grid; grid-template-columns: minmax(380px, 5fr) minmax(420px, 7fr); gap: 16px; }
.kb-panel { background: var(--el-bg-color); border: 1px solid var(--el-border-color-lighter); border-radius: 8px; padding: 14px; }
.kb-panel__title { display: flex; align-items: center; gap: 8px; margin-bottom: 12px; font-weight: 600; }
.kb-detail__head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; }
.kb-detail__head h2 { margin: 0; font-size: 17px; }
.kb-detail__meta { margin: 5px 0 0; color: var(--el-text-color-secondary); font-size: 12px; }
.kb-detail__actions { display: flex; gap: 8px; flex-shrink: 0; }
.kb-detail__stats { display: flex; gap: 32px; margin: 18px 0 8px; }
.kb-section-title { font-size: 14px; margin: 20px 0 10px; }
.kb-blocks { max-height: 400px; overflow-y: auto; }
.kb-block { border: 1px solid var(--el-border-color-lighter); border-radius: 6px; padding: 10px 12px; margin-bottom: 10px; }
.kb-block__head { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; }
.kb-block__page { font-size: 12px; color: var(--el-text-color-secondary); }
.kb-block__path { font-size: 12px; color: var(--el-text-color-regular); flex: 1; }
.kb-block__text { margin: 0; font-size: 13px; line-height: 1.7; }
.kb-block__err { margin: 6px 0 0; font-size: 12px; color: var(--el-color-danger); }
.kb-dialog__hint { margin: 0 0 12px; font-size: 13px; color: var(--el-text-color-secondary); line-height: 1.6; }
.kb-dialog__upload { margin-bottom: 12px; }
.kb-dialog__tip { font-size: 12px; color: var(--el-text-color-secondary); }
.kb-dialog__row { display: flex; align-items: center; gap: 12px; margin-bottom: 12px; }
.kb-dialog__row label { width: 70px; flex-shrink: 0; font-size: 13px; }
.kb-detail-context { border: 1px solid var(--el-border-color-lighter); border-radius: 6px; padding: 8px 10px; margin-bottom: 8px; font-size: 12px; }
.kb-detail-context b { color: var(--el-text-color-secondary); }
.kb-detail-context p { margin: 4px 0 0; line-height: 1.6; white-space: pre-wrap; }
.kb-detail-context--main { border-color: var(--el-color-primary-light-5); }
.kb-detail-q { margin: 4px 0; font-size: 12px; color: var(--el-text-color-regular); }
@media (max-width: 1024px) { .kb-layout { grid-template-columns: 1fr; } }
</style>
