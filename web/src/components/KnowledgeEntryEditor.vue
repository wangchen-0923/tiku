<script setup lang="ts">
/**
 * 知识卡编辑器（单段正文 + 多块对照）—— 取代原来并列的两套：
 *   · `StructuredEntryEditor.vue`（六段表单，已废弃）
 *   · `KnowledgeEntryPanel.vue`（旧版单段，缺依据块与版本）
 *
 * ★★ 为什么必须只有一套：两个入口写同一张表，判据却各写一遍。
 *   旧版允许改「有题的知识点」下的卡、结构化版不允许；旧版没有依据块、
 *   结构化版有 —— 老师在哪一页点，得到的规则不一样，而这类分叉
 *   **不会报错**，只会让人以为系统在随机拒绝。
 *
 * ★★★ 三条硬规则（全部来自后端，前端只负责如实显示）：
 *
 *   1. **能不能改由后端说了算**：用 `row.editable`，不要自己拿
 *      `owner.id === 我.id` 再算一遍。
 *   2. **不可改时必须说明原因**：学校统一导入 / 同事的 / 已被题引用。
 *      只把按钮置灰不给理由，等于让老师猜。
 *   3. **归档与删除语义不同**，文案里必须写清：
 *        归档 = 只改状态，**可逆**，不写审计
 *        删除 = 软删 + **写审计**，默认列表不再出现
 *
 * ★ 单段正文（2026-12-01）：`structure` 六段已从模型删除。正文只有
 *   `content` 一个事实源；教材原文放右侧「依据原文」，不混进正文。
 *
 * ★ 保存生成不可变新版本；已引用旧版本的题目依据不漂移。
 */
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, ref, watch } from 'vue'

import * as K from '@/api/knowledge'
import type { KnowledgeEntry } from '@/api/knowledge'
import { ApiError } from '@/api/http'
import { useAuthStore } from '@/stores/auth'

const props = defineProps<{
  /** 当前知识点 id */
  nodeId: number
  /** 可关联的知识点（新建/编辑时的多选来源）；不传则只保留当前知识点 */
  nodes?: Array<{ id: number; name: string; code: string }>
}>()
const emit = defineEmits<{ (e: 'changed'): void }>()

const auth = useAuthStore()

const STATUS_LABEL: Record<string, string> = {
  ACTIVE: '启用',
  DRAFT: '草稿',
  ARCHIVED: '已归档',
}

function errMsg(e: unknown): string {
  return e instanceof ApiError ? e.message : '请求失败'
}

function whyDisabled(row: KnowledgeEntry): string {
  if (row.owner === null) {
    return '这条是学校统一导入的公共条目，只有学校平台账户可以修改。'
  }
  return `这条由 ${row.owner.name} 创建，只有创建者本人或学校平台账户可以修改。`
}

// ══════════════════════════════════════════════════
//  列表
// ══════════════════════════════════════════════════

const entries = ref<KnowledgeEntry[]>([])
const loading = ref(false)
const error = ref('')

const canWrite = computed(() => auth.can('knowledge.entry.manage'))

async function load(): Promise<void> {
  if (!props.nodeId) return
  loading.value = true
  error.value = ''
  try {
    entries.value = await K.listEntries({ nodeId: props.nodeId })
  } catch (e) {
    entries.value = []
    error.value = errMsg(e)
  } finally {
    loading.value = false
  }
}

watch(() => props.nodeId, () => { void load() }, { immediate: true })

// ══════════════════════════════════════════════════
//  编辑弹层
// ══════════════════════════════════════════════════

const dlg = ref(false)
const readonly = ref(false)
const saving = ref(false)
const activeTab = ref<'edit' | 'trace'>('edit')
const editing = ref<KnowledgeEntry | null>(null)

const form = ref({
  title: '',
  content: '',
  entry_type: 'CONCEPT',
  source_type: 'TEACHER_INPUT',
  source_ref: '',
  node_ids: [] as number[],
  block_ids: [] as number[],
})
const changeNote = ref('')

const nodeOptions = computed(() => props.nodes ?? [])

// ── 依据原文块：候选池 + 已选块（多块对照） ──
interface PoolBlock {
  id: number
  label: string
  docTitle: string
  seq: number
  heading: string
  pageNo: number | null
  text: string
  lifecycle: string
}

const blockPool = ref<PoolBlock[]>([])
const blockPoolLoading = ref(false)
const pickerOpen = ref(false)
const pickerKeyword = ref('')

/** 已选块：按候选池顺序；不在池里的历史块也保留（不静默丢）。 */
const selectedBlocks = computed<PoolBlock[]>(() => {
  const chosen = new Set(form.value.block_ids)
  const fromPool = blockPool.value.filter((b) => chosen.has(b.id))
  const poolIds = new Set(fromPool.map((b) => b.id))
  const legacy = (editing.value?.block_refs ?? [])
    .filter((b) => chosen.has(b.block_id) && !poolIds.has(b.block_id))
    .map((b) => ({
      id: b.block_id,
      label: `${b.document_title} #${b.seq}`,
      docTitle: b.document_title,
      seq: b.seq,
      heading: b.heading_path,
      pageNo: b.page_no,
      text: b.text,
      lifecycle: b.lifecycle,
    }))
  return [...fromPool, ...legacy]
})

const pickerBlocks = computed(() => {
  const kw = pickerKeyword.value.trim()
  if (!kw) return blockPool.value
  return blockPool.value.filter(
    (b) => b.label.includes(kw) || b.text.includes(kw),
  )
})

/** 候选块池：当前知识点下资料（未删）的原文块，DEPRECATED 不进池。 */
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
          docTitle: d.title,
          seq: b.seq,
          heading: b.heading_path,
          pageNo: b.page_no,
          text: b.text,
          lifecycle: b.lifecycle,
        })),
    )
  } catch {
    blockPool.value = []
  } finally {
    blockPoolLoading.value = false
  }
}

function toggleBlock(id: number): void {
  const ids = form.value.block_ids
  form.value.block_ids = ids.includes(id)
    ? ids.filter((x) => x !== id)
    : [...ids, id]
}

// ── 版本与引用 ──
const versions = ref<K.EntryVersion[]>([])
const references = ref<K.EntryReference[]>([])
const expandedVersion = ref<number | null>(null)

async function loadTrace(entryId: number): Promise<void> {
  try { versions.value = await K.listEntryVersions(entryId) } catch { versions.value = [] }
  try { references.value = await K.listEntryReferences(entryId) } catch { references.value = [] }
}

function openCreate(): void {
  editing.value = null
  readonly.value = false
  dlg.value = true
  activeTab.value = 'edit'
  form.value = {
    title: '',
    content: '',
    entry_type: 'CONCEPT',
    source_type: 'TEACHER_INPUT',
    source_ref: '',
    node_ids: [props.nodeId],
    block_ids: [],
  }
  changeNote.value = '初始创建'
  versions.value = []
  references.value = []
  expandedVersion.value = null
  void loadBlockPool()
}

async function openEdit(entry: KnowledgeEntry, tab: 'edit' | 'trace' = 'edit'): Promise<void> {
  editing.value = entry
  readonly.value = entry.editable === false
  dlg.value = true
  activeTab.value = tab
  form.value = {
    title: entry.title,
    content: entry.content,
    entry_type: entry.entry_type,
    source_type: entry.source_type,
    source_ref: entry.source_ref,
    node_ids: [...entry.node_ids],
    block_ids: (entry.block_refs ?? []).map((b) => b.block_id),
  }
  changeNote.value = ''
  expandedVersion.value = null
  await Promise.all([loadTrace(entry.id), loadBlockPool()])
}

function closeEditor(): void {
  dlg.value = false
  editing.value = null
  pickerOpen.value = false
}

// ★★ 切换知识点时收起弹层 —— 必须放在 `dlg` 等状态声明**之后**：
//   `{ immediate: true }` 会在 setup 期间立刻跑一次回调，若这里引用
//   还没初始化（const 声明在下方）就会抛 TDZ `ReferenceError`，
//   而 Vue 只会把整个组件渲染失败、控制台留一条 warning —— 页面看起来
//   只是「编辑器没出来」，接口与类型检查全绿（本轮截图才抓到）。
watch(() => props.nodeId, () => { closeEditor() })

async function save(): Promise<void> {
  if (readonly.value) return
  if (!form.value.node_ids.length) {
    ElMessage.warning('至少关联一个知识点（不挂知识点的卡片检索不到）')
    return
  }
  if (!form.value.content.trim()) {
    ElMessage.warning('知识卡正文不能为空（留空比编造更诚实）')
    return
  }
  if (!changeNote.value.trim()) {
    ElMessage.warning('请填写变更说明（版本留痕必备）')
    return
  }
  const title = form.value.title.trim() || form.value.content.trim().slice(0, 40)
  saving.value = true
  try {
    const body: K.EntryWriteBody = {
      title,
      content: form.value.content.trim(),
      entry_type: form.value.entry_type,
      source_type: form.value.source_type,
      source_ref: form.value.source_ref.trim(),
      node_ids: form.value.node_ids,
      block_ids: form.value.block_ids,
      change_note: changeNote.value.trim(),
    }
    if (editing.value) {
      await K.updateEntry(editing.value.id, body)
      ElMessage.success(
        `已保存为 v${(editing.value.current_version_no ?? 1) + 1}`
        + `（v${editing.value.current_version_no ?? 1} 的题目引用不变）`,
      )
    } else {
      await K.createEntry(body as never)
      ElMessage.success('已创建知识卡（v1）')
    }
    closeEditor()
    await load()
    emit('changed')
  } catch (e) {
    // ★ 409 的 `data.blocking` 是「为什么不能改」，原样列出来。
    if (e instanceof ApiError) {
      const blocking = e.extra<Array<{ code: string; name: string; question_count: number }>>(
        'blocking',
      )
      if (Array.isArray(blocking) && blocking.length) {
        ElMessage.error(
          `不能保存：${blocking.map((b) => `${b.code}（${b.name}，${b.question_count} 题）`).join('、')}`
          + ' 下已有题目。',
        )
        return
      }
    }
    ElMessage.error(errMsg(e))
  } finally {
    saving.value = false
  }
}

// ══════════════════════════════════════════════════
//  归档 / 删除
// ══════════════════════════════════════════════════

async function archive(row: KnowledgeEntry): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `归档「${row.title}」？\n\n`
      + '归档只是把它从「启用」下线，内容仍在、可再启用，不写审计。',
      '归档知识卡',
      { type: 'info', confirmButtonText: '归档', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await K.archiveEntry(row.id)
    ElMessage.success('已归档')
    await load()
    emit('changed')
  } catch (e) {
    ElMessage.error(errMsg(e))
  }
}

async function remove(row: KnowledgeEntry): Promise<void> {
  let reason = ''
  try {
    const r = await ElMessageBox.prompt(
      `删除「${row.title}」？\n\n`
      + '这是软删（默认列表不再出现，可在审计中追溯），与「归档」不同。\n'
      + '填写原因会记进审计，便于事后追查。',
      '删除知识卡',
      {
        type: 'warning',
        confirmButtonText: '删除',
        cancelButtonText: '取消',
        inputPlaceholder: '删除原因（可留空）',
        inputValue: '',
      },
    )
    reason = String(r.value ?? '')
  } catch {
    return
  }
  try {
    await K.deleteEntry(row.id, reason)
    ElMessage.success('已删除（软删）')
    await load()
    emit('changed')
  } catch (e) {
    ElMessage.error(errMsg(e))
  }
}
</script>

<template>
  <div class="ke">
    <div class="ke__head">
      <div class="ke__headline">
        <h3 class="ke__title">知识卡</h3>
        <span class="zf-dim ke__count">{{ entries.length }} 条</span>
      </div>
      <el-button
        v-if="canWrite" type="primary" size="small" @click="openCreate"
      >新建知识卡</el-button>
    </div>

    <el-alert
      v-if="error" type="error" :closable="false" show-icon
      :title="error" class="ke__alert"
    />

    <div v-loading="loading" class="ke__list">
      <div v-if="!entries.length && !loading" class="ke__empty">
        这个知识点还没有知识卡
        <p class="zf-dim ke__empty-tip">
          没有知识卡时，AI 生题会被闸门拒绝 —— 它必须有可引用的依据。
          点「新建知识卡」写一段确认后的表述，再从右侧挑教材原文块作为依据。
        </p>
      </div>

      <article v-for="row in entries" :key="row.id" class="ke__row">
        <div class="ke__main">
          <div class="ke__line1">
            <!-- ★ 徽标只表达 AI 生题白名单语义；8 类中文名在编辑器下拉里看。 -->
            <el-tag
              size="small" effect="plain"
              :type="K.isCoreEntryType(row.entry_type) ? undefined : 'info'"
              :title="`条目类型：${K.ENTRY_TYPE_LABEL[row.entry_type] ?? row.entry_type}`"
            >{{ K.entryTypeBadge(row.entry_type) }}</el-tag>
            <span class="ke__rowtitle">{{ row.title || '（无标题）' }}</span>
            <el-tag size="small" effect="plain" type="info">
              v{{ row.current_version_no ?? 1 }}
            </el-tag>
            <el-tag
              v-if="row.status !== 'ACTIVE'"
              size="small"
              :type="row.status === 'ARCHIVED' ? 'info' : 'warning'"
            >{{ STATUS_LABEL[row.status] ?? row.status }}</el-tag>
          </div>
          <p class="ke__content">{{ row.content }}</p>
          <div class="ke__meta">
            <span class="zf-dim">
              {{ K.ENTRY_SOURCE_LABEL[row.source_type] ?? row.source_type }}
              <template v-if="row.source_ref"> · {{ row.source_ref }}</template>
            </span>
            <span class="zf-dim">
              归属：<template v-if="row.owner">{{ row.owner.name }}</template>
              <template v-else>学校公共</template>
            </span>
            <span class="zf-dim">依据 {{ (row.block_refs ?? []).length }} 块</span>
            <!-- ★ 只是「有题引用」的事实提示：编辑生成新版本，老题依据不漂移 -->
            <span
              v-if="row.blocking_nodes.length"
              class="ke__cited"
              title="编辑会生成新版本，已引用旧版本的题目不受影响"
            >被 {{
              row.blocking_nodes.reduce((n, b) => n + b.question_count, 0)
            }} 题引用</span>
          </div>
          <div v-if="(row.block_refs ?? []).length" class="ke__chips">
            <span
              v-for="b in (row.block_refs ?? []).slice(0, 4)" :key="b.block_id"
              class="ke__chip" :class="{ 'ke__chip--warn': b.lifecycle !== 'ACTIVE' }"
            >{{ b.document_title }} #{{ b.seq }}</span>
            <span
              v-if="(row.block_refs ?? []).length > 4"
              class="zf-dim ke__chip-more"
            >等 {{ (row.block_refs ?? []).length }} 块</span>
          </div>
        </div>

        <div v-if="canWrite" class="ke__ops">
          <el-tooltip
            :disabled="row.editable" :content="whyDisabled(row)" placement="top"
          >
            <span>
              <el-button
                size="small" text type="primary" :disabled="!row.editable"
                @click="openEdit(row)"
              >编辑</el-button>
            </span>
          </el-tooltip>
          <el-button size="small" text @click="openEdit(row, 'trace')">
            版本与引用
          </el-button>
          <el-tooltip
            :disabled="row.editable || row.status === 'ARCHIVED'"
            :content="row.editable ? '已归档' : whyDisabled(row)" placement="top"
          >
            <span>
              <el-button
                size="small" text :disabled="!row.editable || row.status === 'ARCHIVED'"
                @click="archive(row)"
              >归档</el-button>
            </span>
          </el-tooltip>
          <el-tooltip
            :disabled="row.editable" :content="whyDisabled(row)" placement="top"
          >
            <span>
              <el-button
                size="small" text type="danger" :disabled="!row.editable"
                @click="remove(row)"
              >删除</el-button>
            </span>
          </el-tooltip>
        </div>
      </article>
    </div>

    <!-- ══════════ 编辑 / 版本与引用 ══════════ -->
    <el-dialog
      v-model="dlg" width="1040px" top="6vh" class="ke-dlg"
      :title="editing ? `知识卡 · ${editing.title || '（无标题）'}` : '新建知识卡'"
      @close="closeEditor"
    >
      <el-alert
        v-if="readonly" type="info" :closable="false" show-icon class="ke__alert"
        :title="editing ? whyDisabled(editing) : ''"
      />

      <el-tabs v-model="activeTab" class="ke__tabs">
        <el-tab-pane label="编辑" name="edit">
          <div class="ke__edit">
            <!-- 左：正文 -->
            <div class="ke__pane">
              <el-form label-width="96px" :disabled="readonly">
                <el-form-item label="类型">
                  <el-select v-model="form.entry_type" style="width: 100%">
                    <el-option
                      v-for="(label, key) in K.ENTRY_TYPE_LABEL" :key="key"
                      :label="label" :value="key"
                    />
                  </el-select>
                  <p class="ke__type-tip">
                    只有「概念」「定理·公式」进入 AI LIMITED 生题白名单；其他类型不影响证据链、组卷与掌握度。
                  </p>
                </el-form-item>
                <el-form-item label="标题">
                  <el-input
                    v-model="form.title" maxlength="200" show-word-limit
                    placeholder="留空则取正文前 40 字"
                  />
                </el-form-item>
                <el-form-item label="关联知识点" required>
                  <el-select
                    v-model="form.node_ids" multiple filterable
                    style="width: 100%"
                    placeholder="至少一个；一张卡涉及多个考点时都选上"
                  >
                    <el-option
                      v-for="n in nodeOptions" :key="n.id"
                      :label="`${n.code} ${n.name}`" :value="n.id"
                    />
                  </el-select>
                </el-form-item>
                <el-form-item label="正文" required>
                  <el-input
                    v-model="form.content" type="textarea" :rows="9"
                    maxlength="4000" show-word-limit
                    placeholder="老师确认后的一段表述。教材原文放右侧「依据原文」，不要混在这里。"
                  />
                </el-form-item>
                <el-form-item label="来源">
                  <el-select v-model="form.source_type" style="width: 100%">
                    <el-option
                      v-for="(label, key) in K.ENTRY_SOURCE_LABEL" :key="key"
                      :label="label" :value="key"
                    />
                  </el-select>
                </el-form-item>
                <el-form-item label="来源引用">
                  <el-input
                    v-model="form.source_ref" maxlength="300"
                    placeholder="教材页码 / 文档名，可留空"
                  />
                </el-form-item>
                <el-form-item label="变更说明" required>
                  <el-input
                    v-model="changeNote" maxlength="300"
                    placeholder="这次改了什么（版本留痕必备）"
                  />
                </el-form-item>
              </el-form>
            </div>

            <!-- 右：多块对照 -->
            <div class="ke__pane ke__pane--src">
              <div class="ke__srchead">
                <span class="ke__srctitle">
                  依据原文
                  <span class="zf-dim">{{ selectedBlocks.length }} 块</span>
                </span>
                <el-button
                  v-if="!readonly" size="small" text type="primary"
                  @click="pickerOpen = true"
                >选择原文块</el-button>
              </div>

              <div v-if="!selectedBlocks.length" class="ke__srcempty zf-dim">
                还没有依据块。手输的卡可以没有；从资料拆出来的卡应当有，
                否则老师在题目的「依据」区看不到原文。
              </div>

              <article
                v-for="b in selectedBlocks" :key="b.id" class="ke__src"
              >
                <div class="ke__srchead">
                  <span class="ke__srcmeta">
                    {{ b.docTitle }} #{{ b.seq }}
                    <template v-if="b.pageNo"> · 第 {{ b.pageNo }} 页</template>
                  </span>
                  <el-tag
                    v-if="b.lifecycle !== 'ACTIVE'" size="small"
                    type="warning" effect="plain"
                  >切块标记</el-tag>
                  <el-button
                    v-if="!readonly" size="small" text type="danger"
                    @click="toggleBlock(b.id)"
                  >移除</el-button>
                </div>
                <p v-if="b.heading" class="ke__srch">{{ b.heading }}</p>
                <p class="ke__srctext">{{ b.text }}</p>
              </article>
            </div>
          </div>
        </el-tab-pane>

        <el-tab-pane name="trace">
          <template #label>
            版本与引用
            <span class="zf-dim">（{{ versions.length }} 版）</span>
          </template>
          <div v-if="!editing" class="zf-dim ke__traceempty">
            新建的卡还没有版本历史；保存后会生成 v1。
          </div>
          <div v-else class="ke__trace">
            <h4 class="ke__h4">版本历史</h4>
            <div v-for="v in versions" :key="v.id" class="ke__vrow">
              <div class="ke__vhead">
                <b>v{{ v.version_no }}</b>
                <span class="ke__vnote">{{ v.change_note || '（无说明）' }}</span>
                <span class="zf-dim">
                  {{ v.created_at }} · 被 {{ v.ref_count }} 题引用
                </span>
                <el-button
                  size="small" text type="primary"
                  @click="expandedVersion = expandedVersion === v.id ? null : v.id"
                >{{ expandedVersion === v.id ? '收起' : '看正文' }}</el-button>
              </div>
              <p v-if="expandedVersion === v.id" class="ke__vtext">{{ v.content }}</p>
            </div>

            <h4 class="ke__h4">引用追溯</h4>
            <div v-if="!references.length" class="zf-dim">
              引用明细未记录（历史题不补引用，避免造假）
            </div>
            <div v-for="r in references" :key="r.id" class="ke__vrow">
              <span>题 #{{ r.question_id }}</span>
              <span class="zf-dim">{{ r.question_title }}</span>
              <span>引用 v{{ r.version_no }}</span>
            </div>
          </div>
        </el-tab-pane>
      </el-tabs>

      <template #footer>
        <el-button @click="closeEditor">关闭</el-button>
        <el-button
          v-if="activeTab === 'edit'" type="primary" :loading="saving"
          :disabled="readonly" @click="save"
        >{{ editing ? '保存为新版本' : '创建' }}</el-button>
      </template>
    </el-dialog>

    <!-- 选块 -->
    <el-dialog v-model="pickerOpen" title="选择依据原文块" width="720px">
      <el-input
        v-model="pickerKeyword" placeholder="按标题/正文筛选" clearable
        class="ke__picksearch"
      />
      <div v-loading="blockPoolLoading" class="ke__picklist">
        <div v-if="!blockPool.length" class="zf-dim">
          当前知识点下没有可用原文块：先到「知识库」上传资料并挂到这个知识点。
        </div>
        <label v-for="b in pickerBlocks" :key="b.id" class="ke__pick">
          <el-checkbox
            :model-value="form.block_ids.includes(b.id)"
            @change="toggleBlock(b.id)"
          />
          <span class="ke__pickmain">
            <span class="ke__picklabel">{{ b.label }}</span>
            <span class="ke__picktext">{{ b.text.slice(0, 80) }}</span>
          </span>
          <el-tag
            v-if="b.lifecycle !== 'ACTIVE'" size="small" type="warning" effect="plain"
          >切块标记</el-tag>
        </label>
      </div>
      <template #footer>
        <span class="zf-dim">已选 {{ form.block_ids.length }} 块</span>
        <el-button type="primary" @click="pickerOpen = false">完成</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.ke__head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 10px; }
.ke__headline { display: flex; align-items: baseline; gap: 8px; }
.ke__title { margin: 0; font-size: var(--zf-text-md); }
.ke__count { font-size: var(--zf-text-xs); }
.ke__alert { margin-bottom: 10px; }
.ke__empty { padding: 14px 2px; font-size: var(--zf-text-sm); }
.ke__empty-tip { margin: 6px 0 0; font-size: var(--zf-text-xs); line-height: 1.7; }

.ke__row { display: flex; gap: 12px; padding: 12px 0; border-bottom: 1px solid var(--zf-border); }
.ke__row:last-child { border-bottom: none; }
.ke__main { flex: 1; min-width: 0; }
.ke__line1 { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.ke__rowtitle { font-weight: var(--zf-weight-semibold); font-size: var(--zf-text-base); }
.ke__content { margin: 5px 0 0; font-size: var(--zf-text-sm); color: var(--zf-text-secondary); line-height: 1.65; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.ke__meta { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; margin-top: 5px; font-size: var(--zf-text-xs); }
.ke__cited { font-size: var(--zf-text-xs); color: var(--zf-warning); }
.ke__chips { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 7px; }
.ke__chip { font-size: var(--zf-text-2xs); background: var(--zf-bg-subtle); padding: 2px 6px; border-radius: var(--zf-radius-xs); max-width: 260px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ke__chip--warn { color: var(--zf-warning); }
.ke__chip-more { font-size: var(--zf-text-2xs); }
.ke__ops { display: flex; align-items: flex-start; gap: 2px; flex: none; flex-wrap: wrap; max-width: 260px; justify-content: flex-end; }

.ke__tabs { margin-top: -6px; }
.ke__edit { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 20px; }
.ke__pane { min-width: 0; }
.ke__pane :deep(.el-form-item__label) { white-space: nowrap; }
.ke__type-tip { margin: 2px 0 0; font-size: var(--zf-text-xs); line-height: 1.5; color: var(--zf-text-secondary); }
.ke__pane--src { border-left: 1px solid var(--zf-border); padding-left: 18px; max-height: 62vh; overflow-y: auto; }
.ke__srchead { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.ke__srctitle { font-size: var(--zf-text-sm); font-weight: var(--zf-weight-semibold); display: flex; align-items: baseline; gap: 6px; }
.ke__srcempty { font-size: var(--zf-text-xs); line-height: 1.7; padding: 12px 0; }
.ke__src { border: 1px solid var(--zf-border-subtle); border-radius: var(--zf-radius-md); padding: 10px; margin-top: 10px; }
.ke__srcmeta { font-size: var(--zf-text-xs); font-weight: var(--zf-weight-semibold); color: var(--zf-text-secondary); }
.ke__srch { margin: 6px 0 4px; font-size: var(--zf-text-xs); color: var(--zf-text-secondary); }
.ke__srctext { margin: 4px 0 0; font-size: var(--zf-text-sm); line-height: 1.75; white-space: pre-wrap; max-height: 240px; overflow-y: auto; }

.ke__traceempty { font-size: var(--zf-text-xs); padding: 10px 0; }
.ke__trace { max-height: 60vh; overflow-y: auto; }
.ke__h4 { font-size: var(--zf-text-sm); margin: 14px 0 8px; }
.ke__vrow { border-bottom: 1px dashed var(--zf-border-subtle); padding: 7px 0; font-size: var(--zf-text-xs); display: flex; gap: 10px; flex-wrap: wrap; align-items: center; }
.ke__vhead { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; width: 100%; }
.ke__vnote { color: var(--zf-text-secondary); }
.ke__vtext { margin: 6px 0 0; padding: 8px 10px; background: var(--zf-bg-subtle); border-radius: var(--zf-radius-md); font-size: var(--zf-text-xs); line-height: 1.7; white-space: pre-wrap; }
.ke__picksearch { margin-bottom: 10px; }
.ke__picklist { max-height: 52vh; overflow-y: auto; }
.ke__pick { display: flex; align-items: flex-start; gap: 10px; padding: 7px 0; border-bottom: 1px dashed var(--zf-border-subtle); }
.ke__pickmain { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.ke__picklabel { font-size: var(--zf-text-xs); font-weight: var(--zf-weight-semibold); }
.ke__picktext { font-size: var(--zf-text-xs); color: var(--zf-text-secondary); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

@media (max-width: 1080px) {
  .ke__edit { grid-template-columns: 1fr; }
  .ke__pane--src { border-left: none; padding-left: 0; border-top: 1px solid var(--zf-border); padding-top: 12px; max-height: none; }
  .ke__ops { max-width: 100%; }
}
</style>
