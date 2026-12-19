<script setup lang="ts">
/**
 * 知识库 · 资料（方案 51 §7.3）：上传 → 解析 → 段落候选。
 *
 * ★★ 与旧 `KnowledgeBaseView` 的根本差别：**没有块**。
 *   块列表 / 块详情 / 块质量 / 语义回挂 / 重切块 五个入口全部删除（不是隐藏），
 *   资料详情也不再有「原文块 N 个」。理由：块的 `seq` 是切块算法的输出，
 *   切块参数一改就全错；段带字符区间，换切分器仍指向同一段原文。
 *
 * ★ 一行只给三个动作：新建卡 / 更新卡 / 跳过，就地改、不弹窗。
 *   更新卡要在候选卡清单里选（清单来自解析结果，为空则禁用该项）。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

import * as K from '@/api/knowledge'
import EmptyState from '@/components/ui/EmptyState.vue'
import PageHeader from '@/components/ui/PageHeader.vue'

const courses = ref<K.Course[]>([])
const courseId = ref<number | undefined>(undefined)

const docs = ref<K.KnowledgeDocumentItem[]>([])
const total = ref(0)
const loading = ref(false)
const selectedId = ref<number | null>(null)
const detail = ref<K.KnowledgeDocumentItem | null>(null)

const segments = ref<K.KnowledgeSegmentItem[]>([])
const segMeta = ref<K.DocumentSegments | null>(null)
const segLoading = ref(false)

const upFile = ref<File | null>(null)
const upTitle = ref('')
const upVisibility = ref<K.KnowledgeVisibility>('ORG')
const upBusy = ref(false)

/** AI 解析产出的候选（在任务缓存里，1 小时过期），老师确认后入库 */
const cands = ref<K.KnowledgeCandidate[]>([])
const candBusy = ref(false)
const candOpen = ref(false)

/** 按段落动作生成：新建卡（草稿）/ 重构候选，分批跑到底 */
const applying = ref(false)
const applyStep = ref('')
const fileInput = ref<HTMLInputElement | null>(null)

const revision = computed(() => (detail.value as unknown as { current_revision?: number })?.current_revision ?? 1)

function statusLabel(s?: string): string {
  return ({ PENDING: '待抽取', EXTRACTED: '已抽取', PARSING: '解析中', PARSED: '已解析', PARSE_FAILED: '解析失败' } as Record<string, string>)[s || ''] || (s || '—')
}

async function loadCourses() {
  courses.value = (await K.listCourses()).items
  courseId.value = courses.value[0]?.id
}

async function loadDocs() {
  loading.value = true
  try {
    const page = await K.listKnowledgeDocuments({ course_id: courseId.value, page_size: 100 })
    docs.value = page.items
    total.value = page.total
    if (!selectedId.value && docs.value[0]) await selectDoc(docs.value[0].id)
  } finally {
    loading.value = false
  }
}

async function selectDoc(id: number) {
  selectedId.value = id
  segLoading.value = true
  segments.value = []
  segMeta.value = null
  try {
    detail.value = await K.getKnowledgeDocument(id)
    const seg = await K.listDocumentSegments(id, { page: 1, page_size: 200 })
    segments.value = seg.items
    segMeta.value = seg
    await loadCandidates()
  } catch (e) {
    ElMessage.error((e as Error).message || '读取资料失败')
  } finally {
    segLoading.value = false
  }
}

async function loadCandidates() {
  if (!selectedId.value) return
  try {
    const job = await K.getKnowledgeParseJob(selectedId.value)
    cands.value = job.candidates?.candidates ?? []
    candOpen.value = cands.value.length > 0
  } catch {
    // 缓存过期是正常状态（1 小时），不当错误弹：老师重新解析即可
    cands.value = []
  }
}

/** 待生成的段数（NEW + UPDATE）。0 时按钮不可点。 */
const actionable = computed(
  () => segMeta.value?.pending_actionable ?? 0,
)

async function applyActions() {
  if (!selectedId.value) return
  applying.value = true
  applyStep.value = ''
  let created = 0
  let rewrites = 0
  let failed = 0
  try {
    // ★ 上限 60 批（300 段）。真正的退出条件是 remaining=0；
    //   上限只是防"后端永远返回 remaining>0"时把浏览器挂死。
    for (let i = 0; i < 60; i += 1) {
      const r = await K.applyDocumentSegments(selectedId.value, { limit: 5 })
      created += r.created.length
      rewrites += r.rewrites.length
      failed += r.failed.length
      applyStep.value = `剩余 ${r.remaining} 段…`
      if (r.remaining === 0) break
      // 有失败就停：失败段仍是 PENDING，立刻续批只会把同一段再送给模型。
      if (r.failed.length) break
      // ★ 一批里一条都没落地（全跳过/全失败）→ 停。
      //   不停的话下一次会取到同样的段，永远 remaining>0。
      if (r.done === 0) {
        ElMessage.warning('这一段既没建卡也没生成候选，已停止；请查看段落上的提醒')
        break
      }
    }
    const parts = [`新建 ${created} 张草稿卡`, `生成 ${rewrites} 条重构候选`]
    if (failed) parts.push(`${failed} 段失败`)
    const text = parts.join('，') + '；到「审核」页逐条采纳'
    if (failed) ElMessage.warning(text)
    else ElMessage.success(text)
    await selectDoc(selectedId.value)
  } catch (e) {
    ElMessage.error((e as Error).message || '生成失败')
  } finally {
    applying.value = false
    applyStep.value = ''
  }
}

async function commitCandidates() {
  if (!selectedId.value || !cands.value.length) return
  candBusy.value = true
  try {
    const batchRef = (await K.getKnowledgeParseJob(selectedId.value)).candidates?.batch_ref
    const r = await K.commitKnowledgeDocument(selectedId.value, {
      candidates: cands.value,
      batch_ref: batchRef,
    })
    ElMessage.success(`已入库：新建 ${r.created} 条，跳过 ${r.skipped} 条`)
    cands.value = []
    candOpen.value = false
    await selectDoc(selectedId.value)
  } catch (e) {
    ElMessage.error((e as Error).message || '入库失败')
  } finally {
    candBusy.value = false
  }
}

async function loadMoreSegments() {
  if (!selectedId.value || !segMeta.value) return
  const next = segMeta.value.page + 1
  const seg = await K.listDocumentSegments(selectedId.value, {
    page: next, page_size: segMeta.value.page_size,
  })
  segments.value = [...segments.value, ...seg.items]
  segMeta.value = { ...seg, items: segments.value }
}

async function changeAction(seg: K.KnowledgeSegmentItem, action: K.SegmentAction) {
  if (action === 'UPDATE' && !seg.matched_entry_id) {
    ElMessage.warning('这段还没有匹配到卡，先让它解析出候选卡再改判为更新')
    return
  }
  try {
    const next = await K.setSegmentAction(seg.id, {
      action,
      entry_id: action === 'UPDATE' ? (seg.matched_entry_id ?? undefined) : undefined,
    })
    Object.assign(seg, next)
  } catch (e) {
    ElMessage.error((e as Error).message || '改判失败')
  }
}

async function parseNow() {
  if (!selectedId.value) return
  try {
    const r = await K.parseKnowledgeDocumentAsync(selectedId.value)
    ElMessage.info(`已提交解析（${r.blocks_total} 段），完成后段落会显示动作`)
    // 轮询：解析是异步的，不轮询会让人以为没跑
    for (let i = 0; i < 100; i += 1) {
      await new Promise((res) => setTimeout(res, 3000))
      const job = await K.getKnowledgeParseJob(selectedId.value)
      if (job.status && ['SUCCESS', 'FAILED', 'PARTIAL'].includes(job.status)) break
    }
    await selectDoc(selectedId.value)
  } catch (e) {
    ElMessage.error((e as Error).message || '解析失败')
  }
}

function pickFile() { fileInput.value?.click() }
function onFile(e: Event) {
  const f = (e.target as HTMLInputElement).files?.[0]
  if (f) { upFile.value = f; upTitle.value = f.name.replace(/\.[^.]+$/, '') }
}

async function doUpload() {
  if (!upFile.value) { ElMessage.warning('先选文件'); return }
  if (!courseId.value) { ElMessage.warning('资料必须归属一门课程'); return }
  upBusy.value = true
  try {
    const created = await K.uploadKnowledgeDocument(
      upFile.value, upTitle.value, upVisibility.value, courseId.value,
    )
    ElMessage.success('已上传，AI 正在整理原文')
    upFile.value = null
    await loadDocs()
    if (created.id) await selectDoc(created.id)
  } catch (e) {
    ElMessage.error((e as Error).message || '上传失败')
  } finally {
    upBusy.value = false
  }
}

onMounted(async () => { await loadCourses(); await loadDocs() })
watch(courseId, async () => { selectedId.value = null; await loadDocs() })
</script>

<template>
  <div class="src">
    <PageHeader title="资料" subtitle="上传教材，AI 整理后切成知识点段">
      <template #actions>
        <select v-model.number="courseId" class="course__pick">
          <option v-for="c in courses" :key="c.id" :value="c.id">{{ c.name }}</option>
        </select>
      </template>
    </PageHeader>

    <div class="src__body">
      <!-- 左：资料列表 -->
      <section class="panel list">
        <div class="panel__head">
          <h2>资料（{{ total }}）</h2>
          <el-button size="small" type="primary" plain @click="pickFile">上传资料</el-button>
        </div>
        <input ref="fileInput" type="file" accept=".docx,.pdf,.txt,.md" hidden @change="onFile" />
        <div v-if="upFile" class="up">
          <div class="up__name">{{ upFile.name }}</div>
          <input v-model="upTitle" class="up__title" placeholder="资料标题" />
          <div class="up__row">
            <select v-model="upVisibility" class="up__vis">
              <option value="ORG">本校可见</option>
              <option value="PERSONAL">仅自己</option>
            </select>
            <el-button size="small" type="primary" :loading="upBusy" @click="doUpload">上传</el-button>
          </div>
        </div>
        <div v-if="loading" class="pad muted">加载中…</div>
        <div v-else-if="!docs.length" class="pad">
          <EmptyState text="还没有资料，先上传一份教材" />
        </div>
        <ul v-else class="doclist">
          <li
            v-for="d in docs" :key="d.id"
            class="doc" :class="{ on: d.id === selectedId }"
            @click="selectDoc(d.id)"
          >
            <div class="doc__t">{{ d.title }}</div>
            <div class="doc__m">
              {{ (d.char_count || 0).toLocaleString() }} 字 ·
              {{ d.normalize_status === 'DONE' ? '已整理' : (d.normalize_status === 'FAILED' ? '整理失败' : '待整理') }} ·
              {{ statusLabel(d.parse_status) }}
            </div>
          </li>
        </ul>
      </section>

      <!-- 右：资料详情（段落，不是块） -->
      <section class="panel main">
        <template v-if="!detail">
          <div class="pad"><EmptyState text="选一份资料看段落" /></div>
        </template>
        <template v-else>
          <div class="panel__head">
            <h2>{{ detail.title }}</h2>
            <span class="muted mono">第 {{ revision }} 版</span>
            <span class="grow" />
            <span v-if="applyStep" class="muted">{{ applyStep }}</span>
            <el-button
              size="small" type="primary"
              :loading="applying" :disabled="!actionable || segLoading"
              :title="actionable ? '' : '没有待生成的段（先解析或把段落改成新建/更新）'"
              @click="applyActions"
            >
              按动作生成{{ actionable ? `（${actionable}）` : '' }}
            </el-button>
            <el-button size="small" :disabled="segLoading || applying" @click="parseNow">重新解析</el-button>
          </div>
          <div class="metrics">
            <div class="metric">
              <b>{{ segMeta?.total ?? 0 }}</b><span>知识点段</span>
            </div>
            <div class="metric">
              <b>{{ segMeta?.candidates ?? 0 }}</b><span>候选卡</span>
            </div>
            <div class="metric">
              <b>{{ segMeta?.pending_actionable ?? 0 }}</b>
              <span>待生成</span>
            </div>
            <div class="metric">
              <b>{{ segMeta?.actions?.SKIP ?? 0 }}</b><span>已跳过</span>
            </div>
            <div class="metric">
              <b>{{ segMeta?.actions?.PENDING ?? 0 }}</b><span>待判定</span>
            </div>
          </div>

          <!-- 候选卡：解析产物，确认后入库（不是「块」） -->
          <div v-if="cands.length" class="cands">
            <div class="cands__head">
              <b>{{ cands.length }} 张候选卡待入库</b>
              <span class="muted">确认正文无误后提交；重复内容会自动跳过</span>
              <span class="grow" />
              <el-button size="small" type="primary" :loading="candBusy" @click="commitCandidates">全部入库</el-button>
            </div>
            <div v-if="candOpen" class="cands__list">
              <div v-for="(c, i) in cands" :key="i" class="cand">
                <div class="cand__t">{{ c.title || '（无标题）' }}</div>
                <div class="cand__m">{{ c.entry_type }} · 段 {{ c.section_no ?? '—' }} · {{ c.content.length }} 字</div>
                <div class="cand__b">{{ c.content.slice(0, 90) }}{{ c.content.length > 90 ? '…' : '' }}</div>
              </div>
            </div>
          </div>

          <div v-if="segLoading" class="pad muted">读取段落…</div>
          <div v-else-if="!segments.length" class="pad">
            <EmptyState text="这份资料还没有段落：先完成 AI 整理与抽取" />
          </div>
          <ul v-else class="segs">
            <li v-for="s in segments" :key="s.id" class="seg">
              <div class="seg__head">
                <span class="seg__no mono">{{ s.ordinal }}</span>
                <span class="seg__path">{{ s.heading_path || '（无标题）' }}</span>
                <span class="seg__chars mono">{{ s.char_count }} 字</span>
              </div>
              <div class="seg__text">{{ s.text.slice(0, 120) }}{{ s.text.length > 120 ? '…' : '' }}</div>
              <div class="seg__foot">
                <!-- ★ 已执行也保留三个按钮：老师发现生成错了要能改判重来。
                     改判会清掉执行标记（后端 `set_segment_action` 里做），
                     下一次「按动作生成」会重新处理这一段。 -->
                <!-- ★ 三种结果分开写：跳过要说明"为什么"，否则老师看到
                     "未生成"会以为失败了（实际可能是这一段早就建过卡）。 -->
                <span v-if="s.applied_at" class="tag done" :title="s.applied_at">
                  {{ s.applied_result.kind === 'rewrite'
                    ? `已生成重构候选「${s.applied_result.title || ''}」`
                    : s.applied_result.kind === 'created'
                      ? `已生成卡「${s.applied_result.title || ''}」`
                      : s.applied_result.entry_id
                        ? `已有卡 #${s.applied_result.entry_id}，无需重复`
                        : `未生成：${s.applied_result.reason || '已跳过'}` }}
                </span>
                <div class="seg__act">
                  <button
                    class="act" :class="{ on: s.action === 'NEW' }"
                    @click="changeAction(s, 'NEW')"
                  >新建卡</button>
                  <button
                    class="act" :class="{ on: s.action === 'UPDATE' }"
                    :disabled="!s.matched_entry_id"
                    :title="s.matched_entry_id ? `更新「${s.matched_entry_title}」` : '还没匹配到卡'"
                    @click="changeAction(s, 'UPDATE')"
                  >更新卡{{ s.matched_entry_id ? ` · ${s.matched_entry_title}` : '' }}</button>
                  <button
                    class="act" :class="{ on: s.action === 'SKIP' }"
                    @click="changeAction(s, 'SKIP')"
                  >跳过</button>
                </div>
                <span v-if="s.candidate_count" class="tag ok">{{ s.candidate_count }} 条候选</span>
                <span v-if="s.warnings?.length" class="tag warn" :title="s.warnings.join('；')">提醒 {{ s.warnings.length }}</span>
              </div>
            </li>
            <li v-if="segMeta && segments.length < segMeta.total" class="more">
              <el-button size="small" @click="loadMoreSegments">
                加载更多（已显示 {{ segments.length }} / {{ segMeta.total }}）
              </el-button>
            </li>
          </ul>
        </template>
      </section>
    </div>
  </div>
</template>

<style scoped>
.src { display: flex; flex-direction: column; height: 100%; min-height: 0; }
.course__pick {
  height: 28px; padding: 0 8px; font-size: 12px;
  border: 1px solid var(--zf-border-strong); border-radius: var(--zf-radius-md);
  background: #fff; color: var(--zf-text-secondary);
}
.src__body { flex: 1; display: grid; grid-template-columns: 380px 1fr; gap: 12px; padding: 0 16px 16px; min-height: 0; }
.panel { background: #fff; border: 1px solid var(--zf-border); border-radius: var(--zf-radius-lg); display: flex; flex-direction: column; min-height: 0; overflow: hidden; }
.panel__head { height: 42px; flex: none; display: flex; align-items: center; gap: 8px; padding: 0 12px; border-bottom: 1px solid var(--zf-border-subtle); }
.panel__head h2 { margin: 0; font-size: 13px; font-weight: 500; color: var(--zf-text-secondary); }
.grow { flex: 1; }
.pad { padding: 16px; }
.muted { color: var(--zf-text-tertiary); }
.mono { font-family: var(--zf-font-mono); font-size: 11.5px; }
.up { flex: none; padding: 10px 12px; border-bottom: 1px solid var(--zf-border-subtle); display: flex; flex-direction: column; gap: 6px; }
.up__name { font-size: 12px; color: var(--zf-text-secondary); word-break: break-all; }
.up__title, .up__vis { height: 26px; font-size: 12px; padding: 0 6px; border: 1px solid var(--zf-border); border-radius: var(--zf-radius-sm); }
.up__row { display: flex; gap: 8px; align-items: center; }
.doclist { list-style: none; margin: 0; padding: 6px; overflow: auto; }
.doc { padding: 8px 10px; border-radius: var(--zf-radius-md); cursor: pointer; }
.doc:hover { background: var(--zf-bg-subtle); }
.doc.on { background: var(--zf-bg-selected, #eef4ff); }
.doc__t { font-size: 12.5px; color: var(--zf-text-primary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.doc__m { margin-top: 2px; font-size: 11px; color: var(--zf-text-tertiary); }
.metrics { flex: none; display: flex; gap: 22px; padding: 12px 14px; border-bottom: 1px solid var(--zf-border-subtle); }
.metric b { display: block; font-size: 18px; font-weight: 600; color: var(--zf-text-primary); }
.metric span { font-size: 11px; color: var(--zf-text-tertiary); }
.cands { flex: none; max-height: 240px; display: flex; flex-direction: column; border-bottom: 1px solid var(--zf-border-subtle); }
.cands__head { flex: none; display: flex; align-items: center; gap: 10px; padding: 8px 12px; font-size: 12px; color: var(--zf-text-secondary); }
.cands__list { overflow: auto; padding: 0 12px 8px; }
.cand { padding: 6px 0; border-top: 1px dashed var(--zf-border-subtle); }
.cand__t { font-size: 12.5px; color: var(--zf-text-primary); }
.cand__m { font-size: 10.5px; color: var(--zf-text-tertiary); margin: 1px 0 2px; }
.cand__b { font-size: 11.5px; color: var(--zf-text-secondary); line-height: 1.55; }
.segs { list-style: none; margin: 0; padding: 8px; overflow: auto; }
.seg { padding: 10px 12px; border-bottom: 1px solid var(--zf-border-subtle); }
.seg:last-child { border-bottom: none; }
.seg__head { display: flex; align-items: center; gap: 8px; }
.seg__no { color: var(--zf-text-tertiary); width: 28px; }
.seg__path { flex: 1; font-size: 12.5px; color: var(--zf-text-primary); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.seg__chars { color: var(--zf-text-tertiary); }
.seg__text { margin: 4px 0 6px 36px; font-size: 12px; line-height: 1.6; color: var(--zf-text-secondary); }
.seg__foot { display: flex; align-items: center; gap: 8px; margin-left: 36px; }
.seg__act { display: flex; gap: 6px; }
.act { height: 24px; padding: 0 10px; font-size: 11.5px; border-radius: 999px; border: 1px solid var(--zf-border-strong); background: #fff; color: var(--zf-text-secondary); cursor: pointer; max-width: 260px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.act:hover:not(:disabled) { border-color: var(--zf-accent); color: var(--zf-accent); }
.act.on { background: var(--zf-accent); border-color: var(--zf-accent); color: #fff; }
.act:disabled { opacity: .5; cursor: not-allowed; }
.more { padding: 12px; text-align: center; }
.tag { font-size: 10.5px; padding: 1px 6px; border-radius: 999px; }
.tag.ok { background: #e8f5ee; color: #1a7f4b; }
.tag.warn { background: #fdf3e2; color: #9a6512; }
.tag.done { background: #eef4ff; color: #2f5fd0; }
</style>
