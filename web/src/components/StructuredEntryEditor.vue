<script setup lang="ts">
/**
 * 知识卡编辑器（P3 · 单段知识卡 + 多块对照 + 可选标签）。
 *
 * ★★ P3 按冻结方案 R24 改造：删掉原六段表单（定义/分类/原理/解释/应用/
 *   细节要点），改为**单段 content** + **多块对照**（KnowledgeEntryBlockRef）
 *   + 可选标签。理由：教材依据_units 是原文块，知识卡是老师确认后的一段
 *   表述；六段是早期设计，与「引文→原文块」的证据链不是同一维度。
 *
 * ★ 兼容口径：后端 `structure` 字段暂不物理删除（P0 迁移后停机删），
 *   存量六段条目在此编辑器里回落成单段（按 定义→原理→解释→应用 顺序拼），
 *   **不丢原文**；新条目只写 content，不再写 structure。
 *
 * ★ 标签按默认值复用**知识点标签**（PUT /nodes/{id}/tags/ 由知识体系侧维护），
 *   本组件只读展示当前知识点的标签，不新建条目标签模型/迁移。
 *
 * ★ 保存生成不可变新版本；已引用旧版本的题目依据不漂移。
 */
import { ElMessage } from 'element-plus'
import { computed, ref, watch } from 'vue'

import * as K from '@/api/knowledge'
import type { KnowledgeEntry } from '@/api/knowledge'

const props = defineProps<{
  nodeId: number
  nodes?: Array<{ id: number; name: string; code: string }>
}>()
const emit = defineEmits<{ (e: 'changed'): void }>()

const loading = ref(false)
const saving = ref(false)
const entries = ref<KnowledgeEntry[]>([])
const editing = ref<KnowledgeEntry | null>(null)
const dlgOpen = ref(false)
const content = ref('')
const title = ref('')
const changeNote = ref('')
const nodeIds = ref<number[]>([props.nodeId])
const blockIds = ref<number[]>([])
const showVersions = ref(false)
const versions = ref<K.EntryVersion[]>([])
const references = ref<K.EntryReference[]>([])

// ── 多块对照：候选块池（按当前知识点下资料的原文块） ──
const blockPool = ref<Array<{
  id: number; label: string; text: string; page_no: number | null
  lifecycle: string
}>>([])
const blockPoolLoading = ref(false)

/** 已选块按候选池顺序展示（未入池的历史块也保留，不静默丢）。 */
const selectedBlocks = computed(() => {
  const chosen = new Set(blockIds.value)
  const fromPool = blockPool.value.filter((b) => chosen.has(b.id))
  const poolIds = new Set(fromPool.map((b) => b.id))
  return [
    ...fromPool,
    ...(editing.value?.block_refs ?? [])
      .filter((b) => chosen.has(b.block_id) && !poolIds.has(b.block_id))
      .map((b) => ({
        id: b.block_id,
        label: `${b.document_title} #${b.seq}${b.page_no ? ` · 第 ${b.page_no} 页` : ''}`,
        text: b.text,
        page_no: b.page_no,
        lifecycle: b.lifecycle,
      })),
  ]
})

/** 存量六段内容回落成单段（不丢原文；顺序与旧展示次序一致）。 */
function structureToContent(entry: KnowledgeEntry): string {
  const s = entry.structure
  if (!s) return entry.content || ''
  const parts = [s.definition, s.classification, s.principle,
    s.explanation, s.application].filter((x) => (x || '').trim())
  if ((s.key_points ?? []).length) parts.push(s.key_points.join('、'))
  return parts.join('\n') || entry.content || ''
}

async function load(): Promise<void> {
  loading.value = true
  try {
    entries.value = await K.listEntries({ nodeId: props.nodeId })
  } catch {
    entries.value = []
  } finally {
    loading.value = false
  }
}

/** 候选块池：当前知识点下资料的原文块（只取 ACTIVE/FLAGGED，DEPRECATED 不新增）。 */
async function loadBlockPool(): Promise<void> {
  blockPoolLoading.value = true
  try {
    const docs = await K.listNodeDocuments(props.nodeId)
    const pools = await Promise.all(
      (docs.items || []).map((d) => K.getKnowledgeDocument(d.id)),
    )
    blockPool.value = pools.flatMap((d) =>
      (d.blocks || [])
        .filter((b) => b.lifecycle !== 'DEPRECATED')
        .map((b) => ({
          id: b.id,
          label: `${d.title} #${b.seq}${b.page_no ? ` · 第 ${b.page_no} 页` : ''}`,
          text: b.text,
          page_no: b.page_no,
          lifecycle: b.lifecycle,
        })),
    )
  } catch {
    blockPool.value = []
  } finally {
    blockPoolLoading.value = false
  }
}

watch(() => props.nodeId, () => { void load(); closeEditor() }, { immediate: true })

function openCreate(): void {
  editing.value = null
  dlgOpen.value = true
  content.value = ''
  title.value = ''
  changeNote.value = '初始创建'
  nodeIds.value = [props.nodeId]
  blockIds.value = []
  showVersions.value = false
  void loadBlockPool()
}

async function openEdit(entry: KnowledgeEntry): Promise<void> {
  editing.value = entry
  dlgOpen.value = true
  title.value = entry.title
  nodeIds.value = [...entry.node_ids]
  blockIds.value = (entry.block_refs ?? []).map((b) => b.block_id)
  content.value = structureToContent(entry)
  changeNote.value = ''
  showVersions.value = false
  await Promise.all([loadVersionsAndRefs(entry.id), loadBlockPool()])
}

function closeEditor(): void {
  dlgOpen.value = false
  editing.value = null
  showVersions.value = false
}

async function loadVersionsAndRefs(entryId: number): Promise<void> {
  try { versions.value = await K.listEntryVersions(entryId) } catch { versions.value = [] }
  try { references.value = await K.listEntryReferences(entryId) } catch { references.value = [] }
}

async function save(): Promise<void> {
  // ★ 检查修复：已出题/非创建者的卡片 editable=false，后端会 403；
  //   界面必须在点保存前就拦下，不能让用户改半天才吃一个 403。
  if (editing.value && editing.value.editable === false) {
    ElMessage.warning('该知识卡已被题目引用或不属于你，不能修改')
    return
  }
  if (!nodeIds.value.length) {
    ElMessage.warning('至少关联一个知识点')
    return
  }
  if (!content.value.trim()) {
    ElMessage.warning('知识卡正文不能为空（留空比编造更诚实）')
    return
  }
  if (!changeNote.value.trim()) {
    ElMessage.warning('请填写变更说明（版本留痕必备）')
    return
  }
  saving.value = true
  try {
    const body: K.EntryWriteBody = {
      title: title.value.trim() || content.value.trim().slice(0, 40),
      content: content.value.trim(),
      node_ids: nodeIds.value,
      block_ids: blockIds.value,
      change_note: changeNote.value.trim(),
    }
    if (editing.value) {
      await K.updateEntry(editing.value.id, body)
      ElMessage.success(`已保存为新版本（原 v${editing.value.current_version_no ?? 1} 的引用不变）`)
    } else {
      await K.createEntry({ ...body, entry_type: 'CONCEPT', source_type: 'TEACHER_INPUT' } as never)
      ElMessage.success('已创建知识卡（v1）')
    }
    closeEditor()
    await load()
    emit('changed')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <div class="sse">
    <div class="sse__head">
      <div>
        <h3 class="sse__title">知识卡（单段 + 多块对照）</h3>
        <p class="zf-muted sse__sub">
          一段确认后的表述，配若干教材原文块作为依据。编辑生成新版本，
          已引用旧版本的题目依据不漂移。
        </p>
      </div>
      <el-button type="primary" size="small" @click="openCreate">新建知识卡</el-button>
    </div>

    <div v-loading="loading" class="sse__list">
      <div v-for="e in entries" :key="e.id" class="sse__item">
        <div class="sse__item-head">
          <span class="sse__item-title">{{ e.title || '(无标题)' }}</span>
          <span class="sse__ver">v{{ e.current_version_no ?? 1 }}</span>
          <div class="sse__item-actions">
            <el-button size="small" :disabled="!e.editable" @click="openEdit(e)">编辑</el-button>
            <!-- ★ 检查修复：不可编辑卡片（已出题/非创建者）点「版本与引用」
                 不应亮起可保存按钮——保存会被后端 403 拒绝。 -->
            <el-button size="small" @click="openEdit(e); showVersions = true">版本与引用</el-button>
          </div>
        </div>
        <p class="sse__content">{{ structureToContent(e).slice(0, 160) }}</p>
        <div class="sse__preview">
          <span class="sse__chip">依据块 {{ (e.block_refs ?? []).length }}</span>
          <span
            v-for="b in (e.block_refs ?? []).slice(0, 4)" :key="b.block_id" class="sse__chip"
            :class="{ 'sse__chip--warn': b.lifecycle !== 'ACTIVE' }"
          >{{ b.document_title }} #{{ b.seq }}</span>
        </div>
      </div>
      <div v-if="!entries.length" class="sse__empty">
        这个知识点还没有知识卡。点「新建知识卡」录入一段表述，并从教材原文块里挑依据。
      </div>
    </div>

    <!-- 编辑弹层 -->
    <el-dialog
      v-model="dlgOpen"
      :title="editing ? `编辑知识卡 · ${editing.title}` : '新建知识卡'"
      width="760px"
      @close="closeEditor"
    >
      <el-form label-width="96px">
        <el-form-item label="标题">
          <el-input v-model="title" maxlength="200" placeholder="留空则取正文前 40 字" />
        </el-form-item>
        <el-form-item label="关联知识点" required>
          <el-select v-model="nodeIds" multiple filterable style="width: 100%">
            <el-option
              v-for="n in nodes ?? []" :key="n.id"
              :label="`${n.code} ${n.name}`" :value="n.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="单段正文" required>
          <el-input
            v-model="content" type="textarea" :rows="6" maxlength="4000" show-word-limit
            placeholder="老师确认后的一段表述（教材原文请放到下方「多块对照」，不要混在这里）"
          />
        </el-form-item>
        <el-form-item label="多块对照">
          <div v-if="selectedBlocks.length" class="sse__selected">
            已选 {{ selectedBlocks.length }} 块：
            <el-tag
              v-for="b in selectedBlocks" :key="`sel${b.id}`" size="small"
              effect="plain" closable @close="blockIds = blockIds.filter((id) => id !== b.id)"
            >{{ b.label }}</el-tag>
          </div>
          <div class="sse__blocks" v-loading="blockPoolLoading">
            <div v-if="!blockPool.length" class="zf-dim">
              当前知识点下暂无可选原文块；可先到「知识库」上传资料并挂到知识点。
            </div>
            <label
              v-for="b in blockPool" :key="b.id" class="sse__block"
            >
              <el-checkbox v-model="blockIds" :value="b.id" />
              <span class="sse__block-label">{{ b.label }}</span>
              <span class="sse__block-text">{{ b.text.slice(0, 90) }}</span>
              <el-tag v-if="b.lifecycle !== 'ACTIVE'" size="small" type="warning" effect="plain">切块标记</el-tag>
            </label>
          </div>
        </el-form-item>
        <el-form-item label="可选标签">
          <div class="zf-dim">
            标签在「知识体系 → 考纲/标签」里按知识点维护（本卡继承所属知识点标签）。
          </div>
        </el-form-item>
        <el-form-item label="变更说明" required>
          <el-input v-model="changeNote" maxlength="300" placeholder="这次改了什么（版本留痕必备）" />
        </el-form-item>
      </el-form>

      <!-- 版本与引用追溯（骨架保留） -->
      <div v-if="editing && showVersions" class="sse__trace">
        <h4>版本历史</h4>
        <div v-for="v in versions" :key="v.id" class="sse__vrow">
          <b>v{{ v.version_no }}</b>
          <span>{{ v.change_note || '（无说明）' }}</span>
          <span class="zf-dim">{{ v.created_at }} · 被 {{ v.ref_count }} 题引用</span>
        </div>
        <h4>引用追溯</h4>
        <div v-if="!references.length" class="sse__empty">引用明细未记录（历史题）</div>
        <div v-for="r in references" :key="r.id" class="sse__vrow">
          <span>题 #{{ r.question_id }}</span>
          <span>引用 v{{ r.version_no }} · {{ K.STRUCTURE_LABEL[r.section] ?? r.section }}</span>
        </div>
      </div>

      <template #footer>
        <el-button @click="closeEditor">取消</el-button>
        <el-button
          type="primary" :loading="saving" :disabled="editing?.editable === false"
          @click="save"
        >
          {{ editing ? '保存为新版本' : '创建' }}
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.sse__head { display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 12px; }
.sse__title { font-size: 15px; margin: 0 0 4px; }
.sse__sub { font-size: 12px; margin: 0; }
.sse__item { border: 1px solid var(--zf-border, #e5e7eb); border-radius: 8px; padding: 10px; margin-bottom: 8px; }
.sse__item-head { display: flex; align-items: center; gap: 8px; }
.sse__item-title { font-weight: 600; flex: 1; }
.sse__ver { font-size: 11px; color: var(--zf-primary, #2563eb); }
.sse__item-actions { display: flex; gap: 4px; }
.sse__content { margin: 8px 0 0; font-size: 12px; color: var(--zf-text-secondary, #4b5563); line-height: 1.6; }
.sse__preview { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
.sse__chip { font-size: 11px; background: var(--zf-muted-bg, #f3f4f6); padding: 2px 6px; border-radius: 4px; max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.sse__chip--warn { color: var(--el-color-warning); }
.sse__selected { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; width: 100%; margin-bottom: 6px; font-size: 12px; }
.sse__blocks { width: 100%; max-height: 220px; overflow-y: auto; border: 1px solid var(--el-border-color-lighter); border-radius: 6px; padding: 8px; }
.sse__block { display: flex; align-items: center; gap: 8px; padding: 4px 0; font-size: 12px; }
.sse__block-label { flex: none; font-weight: 600; }
.sse__block-text { flex: 1; color: var(--zf-muted-text, #9ca3af); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.sse__empty { color: var(--zf-muted-text, #9ca3af); font-size: 12px; padding: 12px 4px; }
.sse__trace { border-top: 1px solid var(--zf-border, #e5e7eb); margin-top: 12px; padding-top: 10px; }
.sse__trace h4 { font-size: 13px; margin: 8px 0; }
.sse__vrow { display: flex; gap: 10px; font-size: 12px; padding: 3px 0; }
</style>
