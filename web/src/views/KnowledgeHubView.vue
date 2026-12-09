<script setup lang="ts">
/**
 * 知识库 · 结构（方案 51 §7.2）：可拖宽的树 + 卡详情。
 *
 * ★ 与旧 `KnowledgeView` 的区别：
 *   - 树到第五层（知识点下的知识卡），不再单列「卡列表」栏；
 *   - 详情五页签：正文 / 出处 / 题目 / 掌握度 / 版本；
 *   - 「AI 重构」只在卡有出处时可用，生成候选后跳审核页（不在本页弹提示）。
 *   - 课程选择在页头标题右侧：它是本页的前置条件，不是次要筛选。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { useRoute, useRouter } from 'vue-router'

import * as K from '@/api/knowledge'
import PageHeader from '@/components/ui/PageHeader.vue'
import EmptyState from '@/components/ui/EmptyState.vue'

const route = useRoute()
const router = useRouter()

const courses = ref<K.Course[]>([])
const courseId = ref<number | undefined>(undefined)
const tree = ref<K.CourseTree | null>(null)
const loading = ref(false)

/** 展开的章 / 任务（节点默认展开当前选中的知识点） */
const openChapters = ref<Set<number>>(new Set())
const openTasks = ref<Set<number>>(new Set())

const selectedNodeId = ref<number | null>(null)
const selectedNodeName = ref('')
const entries = ref<K.KnowledgeEntry[]>([])
const selectedEntry = ref<K.KnowledgeEntry | null>(null)
const dtab = ref<'body' | 'span' | 'qs' | 'mst' | 'ver'>('body')

const spans = ref<K.EntrySourceSpan[]>([])
const refs = ref<K.EntryReference[]>([])
const versions = ref<K.EntryVersion[]>([])
const rewrites = ref<K.EntryRewrite[]>([])
const spanLoading = ref(false)
/** 掌握度（任务级聚合 + 引用本卡的题通过率）；切到该页签才拉 */
const mastery = ref<K.EntryMastery | null>(null)
const masteryLoading = ref(false)

const editing = ref(false)
const draft = ref('')
const saving = ref(false)

/** 树宽：拖拽 + 本地记忆（方案：260–560，双击复位 340） */
const treeW = ref(Number(localStorage.getItem('zf.kb.treeW') || 340))
const dragging = ref(false)

const nodeCardMap = computed(() => {
  const m = new Map<number, K.KnowledgeEntry[]>()
  if (selectedNodeId.value != null) m.set(selectedNodeId.value, entries.value)
  return m
})

const detailTabs = computed(() => [
  { key: 'body', label: '正文' },
  { key: 'span', label: '出处', count: spans.value.length },
  { key: 'qs', label: '题目', count: refs.value.length },
  { key: 'mst', label: '掌握度' },
  { key: 'ver', label: '版本', count: versions.value.length },
] as const)

async function loadCourses() {
  courses.value = (await K.listCourses()).items
  const fromQuery = Number(route.query.course_id || 0)
  courseId.value = fromQuery || courses.value[0]?.id
  if (courseId.value) await loadTree()
}

async function loadTree() {
  if (!courseId.value) return
  loading.value = true
  try {
    tree.value = await K.getCourseTree(courseId.value)
    // 默认选中**第一个有卡的知识点**：选到空节点会让右栏一片空白，
    // 老师会以为页面坏了（实测 node 1 有 0 张卡）。
    let pick: { ch: number; task: number; node: { id: number; name: string } } | null = null
    for (const part of tree.value.parts) {
      for (const ch of part.chapters) {
        for (const t of ch.children ?? []) {
          const n = (t.children ?? []).find(
            (x) => x.level === 'NODE' && (x.entry_count ?? 0) > 0,
          )
          if (n) { pick = { ch: ch.id, task: t.id, node: { id: n.id, name: n.name } }; break }
        }
        if (pick) break
      }
      if (pick) break
    }
    const fallbackCh = tree.value.parts[0]?.chapters[0]
    const fallbackTask = fallbackCh?.children?.[0]
    const fallbackNode = fallbackTask?.children?.find((n) => n.level === 'NODE')
    openChapters.value.add(pick?.ch ?? fallbackCh?.id ?? 0)
    openTasks.value.add(pick?.task ?? fallbackTask?.id ?? 0)
    const node = pick?.node ?? (fallbackNode ? { id: fallbackNode.id, name: fallbackNode.name } : null)
    if (node) await selectNode(node.id, node.name)
  } finally {
    loading.value = false
  }
}

async function selectNode(nodeId: number, name: string) {
  selectedNodeId.value = nodeId
  selectedNodeName.value = name
  selectedEntry.value = null
  entries.value = await K.listEntries({ nodeId })
  if (entries.value[0]) await selectEntry(entries.value[0])
}

async function loadMastery() {
  if (!selectedEntry.value) return
  masteryLoading.value = true
  try {
    mastery.value = await K.getEntryMastery(selectedEntry.value.id)
  } catch {
    // 掌握度是增强信息：取不到就显示"暂无"，不打断主流程
    mastery.value = null
  } finally {
    masteryLoading.value = false
  }
}

async function selectEntry(entry: K.KnowledgeEntry) {
  selectedEntry.value = entry
  dtab.value = 'body'
  editing.value = false
  draft.value = entry.content
  spans.value = []
  refs.value = []
  versions.value = []
  rewrites.value = []
  mastery.value = null
  await Promise.all([loadSpans(), loadRefs(), loadVersions(), loadRewrites()])
}

async function loadSpans() {
  if (!selectedEntry.value) return
  spanLoading.value = true
  try {
    spans.value = await K.listEntrySpans(selectedEntry.value.id)
  } catch {
    spans.value = []
  } finally {
    spanLoading.value = false
  }
}

async function loadRefs() {
  if (!selectedEntry.value) return
  try {
    refs.value = await K.listEntryReferences(selectedEntry.value.id)
  } catch {
    refs.value = []
  }
}

async function loadVersions() {
  if (!selectedEntry.value) return
  try {
    versions.value = await K.listEntryVersions(selectedEntry.value.id)
  } catch {
    versions.value = []
  }
}

async function loadRewrites() {
  if (!selectedEntry.value) return
  try {
    rewrites.value = await K.listEntryRewrites(selectedEntry.value.id)
  } catch {
    rewrites.value = []
  }
}

async function saveBody() {
  if (!selectedEntry.value) return
  if (!draft.value.trim()) {
    ElMessage.warning('正文不能为空')
    return
  }
  saving.value = true
  try {
    const updated = await K.updateEntry(selectedEntry.value.id, {
      title: selectedEntry.value.title,
      content: draft.value,
      entry_type: selectedEntry.value.entry_type,
      node_ids: selectedEntry.value.node_ids,
      change_note: '编辑正文',
    } as K.EntryWriteBody)
    selectedEntry.value = updated
    editing.value = false
    await Promise.all([loadVersions(), loadSpans()])
    ElMessage.success(`已保存为 v${updated.current_version_no}`)
  } catch (e) {
    ElMessage.error((e as Error).message || '保存失败')
  } finally {
    saving.value = false
  }
}

async function startReforge() {
  if (!selectedEntry.value) return
  const entry = selectedEntry.value
  if (!spans.value.length) {
    ElMessage.warning('这张卡没有出处，先到资料页补出处再重构')
    return
  }
  try {
    const r = await K.triggerReforge(entry.id)
    ElMessage.success(r.reused ? '已有一条待审候选，未重复调用模型' : '已生成重构候选')
    await router.push({ name: 'KnowledgeReviews' })
  } catch (e) {
    ElMessage.error((e as Error).message || '生成失败')
  }
}

async function publish() {
  if (!selectedEntry.value) return
  try {
    await K.publishEntry(selectedEntry.value.id)
    ElMessage.success('已发布')
    selectedEntry.value.status = 'ACTIVE'
  } catch (e) {
    ElMessage.error((e as Error).message || '发布失败')
  }
}

function toggleChapter(id: number) {
  openChapters.value.has(id) ? openChapters.value.delete(id) : openChapters.value.add(id)
  openChapters.value = new Set(openChapters.value)
}
function toggleTask(id: number) {
  openTasks.value.has(id) ? openTasks.value.delete(id) : openTasks.value.add(id)
  openTasks.value = new Set(openTasks.value)
}

/* ── 拖拽调宽 ── */
function startDrag(e: MouseEvent) {
  dragging.value = true
  e.preventDefault()
  const move = (ev: MouseEvent) => {
    const left = (document.querySelector('.kbw') as HTMLElement)?.getBoundingClientRect().left ?? 0
    treeW.value = Math.max(260, Math.min(560, Math.round(ev.clientX - left)))
  }
  const up = () => {
    dragging.value = false
    localStorage.setItem('zf.kb.treeW', String(treeW.value))
    window.removeEventListener('mousemove', move)
    window.removeEventListener('mouseup', up)
  }
  window.addEventListener('mousemove', move)
  window.addEventListener('mouseup', up)
}
function resetWidth() {
  treeW.value = 340
  localStorage.setItem('zf.kb.treeW', '340')
}

const typeLabel = (t: string) => (K.ENTRY_TYPE_LABEL as Record<string, string>)[t] ?? t
const statusLabel = (s: string) => ({ DRAFT: '草稿', ACTIVE: '已发布', ARCHIVED: '归档' }[s] ?? s)

watch(courseId, () => loadTree())
onMounted(loadCourses)
</script>

<template>
  <div class="kbh">
    <PageHeader title="知识库">
      <template #actions>
        <div class="course">
          <span class="course__label">当前课程</span>
          <el-select v-model="courseId" size="small" style="width: 150px" placeholder="选择课程">
            <el-option v-for="c in courses" :key="c.id" :label="c.name" :value="c.id" />
          </el-select>
          <span class="course__meta">
            {{ tree?.chapter_count ?? 0 }} 章 · {{ tree?.task_count ?? 0 }} 任务
          </span>
        </div>
        <el-button @click="router.push({ name: 'KnowledgeSources' })">资料与解析</el-button>
        <el-button type="primary" @click="router.push({ name: 'KnowledgeReviews' })">审核</el-button>
      </template>
    </PageHeader>

    <div v-if="loading" class="kbh__loading">加载中…</div>

    <div v-else class="kbw" :style="{ '--tree-w': treeW + 'px' }">
      <!-- 树 -->
      <section class="panel">
        <header class="panel__head">
          <h2>知识点树</h2>
          <span class="spacer" />
          <span class="muted">拖动竖线调宽 · 双击复位</span>
        </header>
        <div class="panel__body">
          <div v-for="part in tree?.parts ?? []" :key="part.part">
            <div class="part">{{ part.part }}</div>
            <div v-for="ch in part.chapters" :key="ch.id">
              <button class="row lv1" :class="{ open: openChapters.has(ch.id) }" @click="toggleChapter(ch.id)">
                <i class="caret" />
                <span class="label">{{ ch.name }}</span>
              </button>
              <template v-if="openChapters.has(ch.id)">
                <div v-for="t in ch.children ?? []" :key="t.id">
                  <button class="row lv2" :class="{ open: openTasks.has(t.id) }" @click="toggleTask(t.id)">
                    <i class="caret" />
                    <span class="label">{{ t.name }}</span>
                  </button>
                  <template v-if="openTasks.has(t.id)">
                    <div v-for="n in t.children ?? []" :key="n.id">
                      <button
                        v-if="n.level === 'NODE'"
                        class="row lv3"
                        :class="{ active: n.id === selectedNodeId }"
                        @click="selectNode(n.id, n.name)"
                      >
                        <i class="dot" />
                        <span class="label">{{ n.name }}</span>
                        <span class="count">{{ n.entry_count ?? 0 }}</span>
                      </button>
                      <template v-if="n.id === selectedNodeId">
                        <button
                          v-for="e in nodeCardMap.get(n.id) ?? []"
                          :key="e.id"
                          class="row lv4"
                          :class="{ active: e.id === selectedEntry?.id }"
                          @click="selectEntry(e)"
                        >
                          <i class="carddot" />
                          <span class="label">{{ e.title || '（未命名卡）' }}</span>
                          <span class="tag">{{ typeLabel(e.entry_type) }}</span>
                          <span v-if="e.status === 'DRAFT'" class="draft">草稿</span>
                        </button>
                      </template>
                    </div>
                  </template>
                </div>
              </template>
            </div>
          </div>
          <EmptyState v-if="!tree?.parts?.length" text="这门课还没有知识点" />
        </div>
      </section>

      <div class="splitter" :class="{ dragging }" title="拖动调宽 · 双击复位" @mousedown="startDrag" @dblclick="resetWidth" />

      <!-- 详情 -->
      <section class="panel detail">
        <template v-if="selectedEntry">
          <header class="detail__head">
            <div class="detail__title">
              <h2>{{ selectedEntry.title || '（未命名卡）' }}</h2>
              <span class="tag brand">{{ typeLabel(selectedEntry.entry_type) }}</span>
              <span class="tag mono">v{{ selectedEntry.current_version_no }}</span>
              <span class="tag" :class="selectedEntry.status === 'ACTIVE' ? 'ok' : 'warn'">
                {{ statusLabel(selectedEntry.status) }}
              </span>
            </div>
            <div class="detail__meta">
              <span>{{ selectedNodeName }}</span><span class="sep">·</span>
              <span>出处 {{ spans.length }}</span><span class="sep">·</span>
              <span>题目 {{ refs.length }}</span><span class="sep">·</span>
              <span>被 AI 引用 {{ selectedEntry.cited_count ?? 0 }} 次</span>
            </div>
          </header>

          <nav class="detail__tabs">
            <button
              v-for="t in detailTabs"
              :key="t.key"
              class="dtab"
              :class="{ active: dtab === t.key }"
              @click="dtab = t.key"
            >
              {{ t.label }}<span v-if="'count' in t && t.count" class="cnt">{{ t.count }}</span>
            </button>
          </nav>

          <div class="detail__body">
            <!-- 正文 -->
            <template v-if="dtab === 'body'">
              <el-input
                v-if="editing"
                v-model="draft"
                type="textarea"
                :rows="14"
                maxlength="4000"
                show-word-limit
              />
              <div v-else class="prose">{{ selectedEntry.content || '（正文为空）' }}</div>
              <div v-if="rewrites.some((r) => r.status === 'PENDING')" class="note warn">
                有 1 条重构候选待审核，采纳后正文会升到 v{{ (selectedEntry.current_version_no ?? 0) + 1 }}
              </div>
            </template>

            <!-- 出处 -->
            <template v-else-if="dtab === 'span'">
              <div v-if="spanLoading" class="muted">加载出处…</div>
              <template v-else-if="spans.length">
                <article v-for="s in spans" :key="s.id" class="span">
                  <div class="span__src">
                    <b>{{ s.document_title }}</b>
                    <span class="muted"> · {{ s.heading_path || '（无标题路径）' }}</span>
                  </div>
                  <blockquote>{{ s.quote }}</blockquote>
                  <div class="span__foot">
                    <span class="tag" :class="s.verify_state === 'EXACT' ? 'ok' : 'warn'">{{ s.verify_state }}</span>
                    <span class="mono">{{ s.start }} – {{ s.end }}</span>
                    <span v-if="s.primary" class="tag brand">主出处</span>
                    <span class="spacer" />
                    <el-button link type="primary" @click="router.push({ name: 'KnowledgeSources', query: { document_id: s.document_id } })">
                      查看原文
                    </el-button>
                  </div>
                </article>
              </template>
              <EmptyState v-else text="这张卡还没有出处；到资料页把原文段落挂上来" />
            </template>

            <!-- 题目 -->
            <template v-else-if="dtab === 'qs'">
              <div v-if="refs.length" class="qlist">
                <div v-for="r in refs" :key="r.id" class="qitem">
                  <span class="mono muted">v{{ r.version_no }}</span>
                  <span class="txt">{{ r.question_title || `题目 ${r.question_id}` }}</span>
                  <span class="tag">{{ r.source === 'AI' ? 'AI 引用' : '手工绑定' }}</span>
                </div>
              </div>
              <EmptyState v-else text="还没有题目显式引用这张卡；绑知识点会覆盖该点下全部卡" />
            </template>

            <!-- 掌握度 -->
            <template v-else-if="dtab === 'mst'">
              <div class="field">
                <div class="field__label">这张卡的使用情况</div>
                <div class="stats">
                  <div class="stat"><b>{{ refs.length }}</b><span>引用题数</span></div>
                  <div class="stat"><b>{{ selectedEntry.cited_count ?? 0 }}</b><span>AI 引用次数</span></div>
                  <div class="stat"><b>{{ selectedEntry.adopted_count ?? 0 }}</b><span>被采纳次数</span></div>
                </div>
              </div>
              <div class="field">
                <div class="field__label">
                  所属任务的掌握度
                  <el-button link size="small" :loading="masteryLoading" @click="loadMastery">刷新</el-button>
                </div>
                <div v-if="masteryLoading" class="muted">读取中…</div>
                <template v-else-if="mastery && mastery.tasks.length">
                  <div v-for="t in mastery.tasks" :key="t.task_id" class="mtask">
                    <div class="mtask__row">
                      <span class="mtask__name">{{ t.task_name || `任务 ${t.task_id}` }}</span>
                      <b v-if="t.mastery_task != null" class="mtask__v">{{ (t.mastery_task * 100).toFixed(1) }}%</b>
                      <span v-else class="muted">暂无数据</span>
                    </div>
                    <el-progress
                      v-if="t.mastery_task != null"
                      :percentage="Math.round(t.mastery_task * 100)" :stroke-width="6" :show-text="false"
                    />
                    <div class="mtask__m">
                      {{ t.students }} 名学生 · {{ t.node_count }} 个知识点 · 证据权重 {{ t.evidence_weight }}
                    </div>
                  </div>
                </template>
                <p v-else class="muted">这个任务还没有掌握度数据（学生作答并批改后才有）。</p>
              </div>
              <div class="field">
                <div class="field__label">引用本卡的题</div>
                <div class="stats">
                  <div class="stat"><b>{{ mastery?.question_accuracy.explicit_questions ?? 0 }}</b><span>显式绑卡的题</span></div>
                  <div class="stat"><b>{{ mastery?.question_accuracy.answered ?? 0 }}</b><span>作答人次</span></div>
                  <div class="stat">
                    <b>{{ mastery?.question_accuracy.correct_rate != null
                      ? (mastery.question_accuracy.correct_rate * 100).toFixed(1) + '%' : '—' }}</b>
                    <span>通过率</span>
                  </div>
                </div>
                <p class="muted">
                  这里的数字是<b>题</b>的口径（通过率按作答人次加权），与上面的任务掌握度并列展示，不合成一个分数。
                  绑知识点的题不会出现在「显式绑卡」里——它覆盖该点下全部卡。
                </p>
                <el-button size="small" @click="router.push({ name: 'Classroom' })">去班级学情</el-button>
              </div>
            </template>

            <!-- 版本 -->
            <template v-else>
              <div v-if="versions.length" class="vline">
                <div v-for="(v, i) in versions" :key="v.id" class="vitem" :class="{ cur: i === 0 }">
                  <div class="vt">v{{ v.version_no }}<span v-if="i === 0" class="tag ok">当前</span></div>
                  <div class="vm">{{ v.change_note || '无说明' }} · {{ v.created_at?.slice(0, 16) }}</div>
                </div>
              </div>
              <EmptyState v-else text="暂无版本快照" />
            </template>
          </div>

          <footer class="detail__foot">
            <template v-if="editing">
              <el-button type="primary" :loading="saving" @click="saveBody">保存（升版）</el-button>
              <el-button @click="editing = false; draft = selectedEntry.content">取消</el-button>
            </template>
            <template v-else>
              <el-button @click="editing = true; draft = selectedEntry.content">编辑正文</el-button>
              <el-button :disabled="!spans.length" @click="startReforge">AI 重构</el-button>
              <el-button v-if="selectedEntry.status === 'DRAFT'" type="primary" @click="publish">发布</el-button>
            </template>
            <span class="spacer" />
            <span class="muted">重构只生成候选，需在审核页采纳</span>
          </footer>
        </template>
        <EmptyState v-else text="从左侧选一个知识点，再选一张卡" />
      </section>
    </div>
  </div>
</template>

<style scoped>
.kbh { padding: 0 0 24px; }
.kbh__loading { padding: 40px; color: var(--zf-text-tertiary); }
.course {
  display: inline-flex; align-items: center; gap: 8px; height: 40px;
  padding: 0 12px; border: 1px solid var(--zf-border-strong);
  border-radius: var(--zf-radius-md); background: #fff; cursor: default;
}
.course__label { font-size: 11px; color: var(--zf-text-tertiary); }
.course__meta { font-size: 11.5px; color: var(--zf-text-tertiary); }

.kbw { display: grid; grid-template-columns: var(--tree-w, 340px) 8px minmax(0, 1fr); gap: 0; padding: 0 24px; }
.panel { background: #fff; border: 1px solid var(--zf-border); border-radius: var(--zf-radius-lg); overflow: hidden; }
.panel__head { height: 42px; display: flex; align-items: center; gap: 8px; padding: 0 12px; border-bottom: 1px solid var(--zf-border-subtle); }
.panel__head h2 { margin: 0; font-size: 13px; font-weight: 500; color: var(--zf-text-secondary); }
.panel__head .muted { font-size: 11.5px; color: var(--zf-text-tertiary); }
.panel__body { padding: 8px; max-height: calc(100vh - 210px); overflow: auto; }
.spacer { flex: 1; }
.muted { color: var(--zf-text-tertiary); }
.mtask { padding: 8px 0; border-bottom: 1px dashed var(--zf-border-subtle); }
.mtask:last-child { border-bottom: none; }
.mtask__row { display: flex; align-items: baseline; gap: 8px; }
.mtask__name { flex: 1; font-size: 12.5px; color: var(--zf-text-primary); }
.mtask__v { font-size: 15px; color: var(--zf-text-primary); }
.mtask__m { margin-top: 3px; font-size: 11px; color: var(--zf-text-tertiary); }
.mono { font-family: var(--zf-font-mono); font-size: 11.5px; }

.part { margin: 10px 6px 4px; font-size: 11px; color: var(--zf-text-tertiary); letter-spacing: .3px; }
.row {
  width: 100%; display: flex; align-items: center; gap: 6px; height: 30px;
  padding: 0 6px; border: 0; background: transparent; border-radius: var(--zf-radius-sm);
  color: var(--zf-text-secondary); font-size: 13.5px; text-align: left; cursor: pointer;
}
.row:hover { background: var(--zf-bg-hover); color: var(--zf-text-primary); }
.row.active { background: var(--zf-brand-subtle); color: var(--zf-brand); font-weight: 500; }
.row .label { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.row.lv2 { padding-left: 22px; }
.row.lv3 { padding-left: 40px; font-size: 13px; }
.row.lv4 { padding-left: 58px; font-size: 12.5px; height: 28px; color: var(--zf-text-tertiary); }
.row.lv4.active { color: var(--zf-brand); }
.caret { width: 0; height: 0; border-left: 5px solid currentColor; border-top: 4px solid transparent; border-bottom: 4px solid transparent; opacity: .55; transition: transform .14s; }
.row.open .caret { transform: rotate(90deg); }
.dot { width: 5px; height: 5px; border-radius: 50%; background: currentColor; opacity: .45; }
.carddot { width: 5px; height: 5px; border-radius: 1px; background: currentColor; opacity: .5; }
.count { font-family: var(--zf-font-mono); font-size: 11px; color: var(--zf-text-tertiary); background: var(--zf-bg-subtle); border: 1px solid var(--zf-border-subtle); border-radius: 9px; padding: 0 5px; line-height: 16px; }
.tag { font-size: 11px; line-height: 16px; padding: 0 4px; border-radius: 2px; border: 1px solid var(--zf-border); color: var(--zf-text-tertiary); }
.tag.brand { color: var(--zf-brand); background: var(--zf-brand-subtle); border-color: var(--zf-brand-border); }
.tag.ok { color: var(--zf-success); background: var(--zf-success-bg); border-color: #bfe6d7; }
.tag.warn { color: var(--zf-warning); background: var(--zf-warning-bg); border-color: #f3ddb8; }
.tag.mono { font-family: var(--zf-font-mono); }
.draft { font-size: 10px; color: var(--zf-warning); border: 1px solid #f3ddb8; background: var(--zf-warning-bg); border-radius: 2px; padding: 0 3px; line-height: 14px; }

.splitter { cursor: col-resize; position: relative; }
.splitter::after { content: ''; position: absolute; left: 3px; top: 0; bottom: 0; width: 2px; background: var(--zf-border); border-radius: 1px; }
.splitter:hover::after, .splitter.dragging::after { background: var(--zf-brand); }

.detail { display: flex; flex-direction: column; }
.detail__head { padding: 14px 16px 10px; border-bottom: 1px solid var(--zf-border-subtle); }
.detail__title { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.detail__title h2 { margin: 0; font-size: 16px; font-weight: 600; }
.detail__meta { margin-top: 8px; font-size: 12px; color: var(--zf-text-tertiary); display: flex; gap: 6px; flex-wrap: wrap; }
.sep { color: var(--zf-border-strong); }
.detail__tabs { display: flex; gap: 2px; padding: 0 12px; border-bottom: 1px solid var(--zf-border-subtle); }
.dtab { height: 38px; padding: 0 10px; border: 0; background: none; color: var(--zf-text-secondary); font-size: 13px; position: relative; cursor: pointer; }
.dtab.active { color: var(--zf-brand); font-weight: 500; }
.dtab.active::after { content: ''; position: absolute; left: 8px; right: 8px; bottom: -1px; height: 2px; background: var(--zf-brand); border-radius: 1px; }
.cnt { font-family: var(--zf-font-mono); font-size: 11px; color: var(--zf-text-tertiary); margin-left: 4px; }
.detail__body { padding: 16px 20px; max-height: calc(100vh - 330px); overflow: auto; }
.prose { white-space: pre-wrap; line-height: 1.85; font-size: 14px; }
.note { margin-top: 14px; padding: 9px 12px; border-radius: var(--zf-radius-md); font-size: 12.5px; }
.note.warn { border: 1px solid #f3ddb8; background: var(--zf-warning-bg); color: #8a5a00; }
.span { border: 1px solid var(--zf-border); border-radius: var(--zf-radius-md); padding: 10px 12px; margin-bottom: 8px; background: var(--zf-bg-subtle); }
.span__src { font-size: 12.5px; color: var(--zf-text-secondary); }
.span blockquote { margin: 8px 0 0; padding-left: 8px; border-left: 2px solid var(--zf-brand-border); font-size: 13px; line-height: 1.7; color: var(--zf-text-primary); }
.span__foot { display: flex; align-items: center; gap: 8px; margin-top: 8px; font-size: 11.5px; color: var(--zf-text-tertiary); }
.qlist .qitem { display: flex; align-items: center; gap: 8px; padding: 9px 2px; border-bottom: 1px dashed var(--zf-border-subtle); font-size: 13px; }
.qlist .qitem .txt { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.field { margin-bottom: 18px; }
.field__label { font-size: 12px; color: var(--zf-text-tertiary); margin-bottom: 8px; }
.stats { display: flex; gap: 28px; }
.stat b { display: block; font-family: var(--zf-font-mono); font-size: 20px; font-weight: 600; }
.stat span { font-size: 11.5px; color: var(--zf-text-tertiary); }
.vline { position: relative; padding-left: 16px; }
.vline::before { content: ''; position: absolute; left: 3px; top: 6px; bottom: 6px; width: 1px; background: var(--zf-border); }
.vitem { position: relative; padding: 4px 0 12px; }
.vitem::before { content: ''; position: absolute; left: -16px; top: 9px; width: 7px; height: 7px; border-radius: 50%; background: #fff; border: 1.5px solid var(--zf-border-strong); }
.vitem.cur::before { border-color: var(--zf-brand); background: var(--zf-brand-subtle); }
.vt { font-size: 13px; display: flex; gap: 6px; align-items: center; }
.vm { font-size: 11.5px; color: var(--zf-text-tertiary); margin-top: 2px; }
.detail__foot { display: flex; align-items: center; gap: 8px; padding: 10px 16px; border-top: 1px solid var(--zf-border-subtle); }
.detail__foot .muted { font-size: 11.5px; }
</style>
