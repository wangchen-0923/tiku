<script setup lang="ts">
/**
 * JSON 批量建课向导（挂在「知识体系管理」页头）。
 *
 * 三步：拖入文件 → 质检预览 → 确认建课。
 *
 * ★ 质检与入库口径全在后端 `pack_import_service`（26 项质检、幂等写库）：
 *   本组件只负责收集文件、回显质检结果、选专业/归属域并提交。
 *   ★ 「下载提示词模板 / 操作指南」取服务端 `pack_docs/` 正文，前端不另抄一份。
 */
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'

import * as K from '@/api/knowledge'
import type {
  PackImportCommitResult,
  PackImportPreview,
} from '@/api/knowledge'
import { ApiError } from '@/api/http'
import * as O from '@/api/org'
import type { Major } from '@/api/org'
import { LEVEL } from '@/constants/permissions'
import { useAuthStore } from '@/stores/auth'

const props = defineProps<{ modelValue: boolean }>()
const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'imported', payload: { courseId: number; kind: string }): void
}>()

const auth = useAuthStore()
const router = useRouter()

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

/** 0 拖入文件 · 1 质检预览 · 2 确认建课 */
const step = ref(0)
const files = ref<File[]>([])
const preview = ref<PackImportPreview | null>(null)
const result = ref<PackImportCommitResult | null>(null)
const previewing = ref(false)
const committing = ref(false)
const error = ref('')
const docLoading = ref('')

const majors = ref<Major[]>([])
const majorId = ref<number | undefined>(undefined)
const kind = ref<'PUBLIC' | 'PERSONAL'>(auth.level >= LEVEL.SCHOOL ? 'PUBLIC' : 'PERSONAL')
const syncEdges = ref(true)

const isSchoolAdmin = computed(() => auth.level >= LEVEL.SCHOOL)
const dragOver = ref(false)
const fileInput = ref<HTMLInputElement | null>(null)

function errMsg(e: unknown): string {
  if (e instanceof ApiError) return e.message
  return e instanceof Error ? e.message : '请求失败'
}

watch(visible, (open) => {
  if (open) {
    reset()
    void loadMajors()
  }
})

function reset() {
  step.value = 0
  files.value = []
  preview.value = null
  result.value = null
  error.value = ''
  majorId.value = undefined
  kind.value = isSchoolAdmin.value ? 'PUBLIC' : 'PERSONAL'
  syncEdges.value = true
}

async function loadMajors() {
  try {
    majors.value = await O.listMajors()
  } catch (e) {
    error.value = errMsg(e)
  }
}

function addFiles(list: FileList | File[]) {
  const incoming = Array.from(list)
  const rejected: string[] = []
  const next = new Map(files.value.map((f) => [f.name, f]))
  for (const f of incoming) {
    if (!f.name.toLowerCase().endsWith('.json')) {
      rejected.push(f.name)
      continue
    }
    if (f.size > 5 * 1024 * 1024) {
      rejected.push(`${f.name}（超过 5MB）`)
      continue
    }
    next.set(f.name, f)
  }
  files.value = Array.from(next.values()).sort((a, b) => a.name.localeCompare(b.name))
  if (rejected.length) {
    error.value = `已忽略：${rejected.join('、')}`
  } else if (error.value.startsWith('已忽略')) {
    error.value = ''
  }
}

function onPick(e: Event) {
  const input = e.target as HTMLInputElement
  if (input.files) addFiles(input.files)
  input.value = ''
}

function onDrop(e: DragEvent) {
  dragOver.value = false
  if (e.dataTransfer?.files?.length) addFiles(e.dataTransfer.files)
}

function removeFile(name: string) {
  files.value = files.value.filter((f) => f.name !== name)
}

function pickFiles() {
  fileInput.value?.click()
}

async function runPreview() {
  if (!files.value.length) return
  previewing.value = true
  error.value = ''
  try {
    preview.value = await K.previewPackImport(files.value)
    step.value = 1
  } catch (e) {
    error.value = errMsg(e)
  } finally {
    previewing.value = false
  }
}

async function commit() {
  if (!preview.value?.can_commit) return
  if (!majorId.value) {
    error.value = '请选择所属专业'
    return
  }
  committing.value = true
  error.value = ''
  try {
    const res = await K.commitPackImport(files.value, {
      major_id: majorId.value,
      kind: kind.value,
      sync_edges: syncEdges.value,
    })
    result.value = res
    emit('imported', { courseId: res.course_id, kind: res.course.kind })
    ElMessage.success(`已导入《${res.course.name}》`)
  } catch (e) {
    // 提交时后端又跑了一遍质检：400 的 data 与 preview 同构，直接回显到质检页
    if (e instanceof ApiError && e.data && typeof e.data === 'object' && 'checks' in e.data) {
      preview.value = e.data as PackImportPreview
      step.value = 1
    }
    error.value = errMsg(e)
  } finally {
    committing.value = false
  }
}

async function downloadDoc(kindName: 'template' | 'guide') {
  docLoading.value = kindName
  error.value = ''
  try {
    const docs = await K.getPackImportDocs()
    const text = kindName === 'template' ? docs.template : docs.guide
    const name = kindName === 'template' ? docs.template_filename : docs.guide_filename
    const blob = new Blob([text], { type: 'text/markdown;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = name
    document.body.appendChild(a)
    a.click()
    a.remove()
    URL.revokeObjectURL(url)
  } catch (e) {
    error.value = errMsg(e)
  } finally {
    docLoading.value = ''
  }
}

function gotoGraph() {
  if (!result.value) return
  const courseId = result.value.course_id
  visible.value = false
  void router.push({
    name: 'Knowledge',
    query: { course_id: String(courseId), view: 'graph' },
  })
}

const failItems = computed(() =>
  (preview.value?.checks.items ?? []).filter((i) => i.state === 'FAIL'),
)
const badFileItems = computed(() =>
  failItems.value.filter((i) => !!i.file),
)
const counts = computed(() => preview.value?.counts ?? {
  parts: 0, chapters: 0, tasks: 0, knowledge_nodes: 0, knowledge_entries: 0, edges: 0,
})

function fmtSize(n: number): string {
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(2)} MB`
}
function fileRoleLabel(role: string): string {
  if (role === 'course') return '课程骨架'
  if (role === 'chapter') return '分章'
  if (role === 'pack') return '整包'
  return role
}
function stateTagType(state: string): 'success' | 'warning' | 'danger' {
  if (state === 'PASS') return 'success'
  if (state === 'WARN') return 'warning'
  return 'danger'
}
</script>

<template>
  <el-drawer
    v-model="visible"
    class="pi-drawer"
    title="JSON 批量建课"
    :size="820"
    destroy-on-close
  >
    <div class="pi">
      <ol class="pi-steps">
        <li :class="{ active: step === 0, done: step > 0 }">
          <span class="pi-steps__n">1</span>拖入文件
        </li>
        <li :class="{ active: step === 1, done: step > 1 || !!result }">
          <span class="pi-steps__n">2</span>质检预览
        </li>
        <li :class="{ active: step === 2, done: !!result }">
          <span class="pi-steps__n">3</span>确认建课
        </li>
      </ol>

      <el-alert
        v-if="error"
        type="error"
        :closable="false"
        show-icon
        :title="error"
        class="pi-alert"
      />

      <!-- ── 第 1 步：拖入文件 ── -->
      <div v-show="step === 0" class="pi-body">
        <div
          class="pi-drop"
          :class="{ over: dragOver }"
          @click="pickFiles"
          @dragover.prevent="dragOver = true"
          @dragleave.prevent="dragOver = false"
          @drop.prevent="onDrop"
        >
          <div class="pi-drop__title">拖入 course.json + 分章 .json</div>
          <div class="pi-drop__sub">或点击选择文件（也支持单个已合并的知识体系包）</div>
          <input
            id="pack-import-file-input"
            ref="fileInput"
            type="file"
            accept=".json,application/json"
            multiple
            hidden
            @change="onPick"
          />
        </div>

        <div class="pi-doclinks">
          <el-button
            link
            type="primary"
            :loading="docLoading === 'template'"
            @click="downloadDoc('template')"
          >
            下载提示词模板
          </el-button>
          <el-button
            link
            type="primary"
            :loading="docLoading === 'guide'"
            @click="downloadDoc('guide')"
          >
            操作指南
          </el-button>
        </div>

        <ul v-if="files.length" class="pi-files">
          <li v-for="f in files" :key="f.name">
            <span class="pi-files__name">{{ f.name }}</span>
            <span class="pi-files__size">{{ fmtSize(f.size) }}</span>
            <el-button link size="small" @click="removeFile(f.name)">移除</el-button>
          </li>
        </ul>

        <div class="pi-actions">
          <el-button
            type="primary"
            :disabled="!files.length"
            :loading="previewing"
            data-testid="pack-import-preview-btn"
            @click="runPreview"
          >
            开始质检
          </el-button>
        </div>
      </div>

      <!-- ── 第 2 步：质检预览 ── -->
      <div v-if="step === 1 && preview" class="pi-body">
        <div class="pi-stats">
          <div><b>{{ counts.chapters }}</b><span>章</span></div>
          <div><b>{{ counts.tasks }}</b><span>任务</span></div>
          <div><b>{{ counts.knowledge_nodes }}</b><span>知识点</span></div>
          <div><b>{{ counts.knowledge_entries }}</b><span>知识卡</span></div>
          <div><b>{{ counts.edges }}</b><span>图谱边</span></div>
        </div>

        <el-alert
          v-if="preview.can_commit"
          type="success"
          :closable="false"
          show-icon
          :title="
            preview.checks.warn
              ? `质检通过（${preview.checks.warn} 项 WARN 可导入）`
              : '26 项质检全部通过，可导入'
          "
        />
        <el-alert
          v-else
          type="error"
          :closable="false"
          show-icon
          :title="`质检未通过：${preview.checks.fail} 项 FAIL，已阻断提交`"
        >
          <template v-if="badFileItems.length">
            <div v-for="it in badFileItems" :key="it.code + it.detail" class="pi-alert__line">
              {{ it.file }}<template v-if="it.line"> 第 {{ it.line }} 行</template>：{{ it.detail }}
            </div>
          </template>
        </el-alert>

        <div class="pi-cols">
          <div class="pi-panel">
            <div class="pi-panel__head">文件</div>
            <ul class="pi-filelist">
              <li
                v-for="f in preview.files"
                :key="f.name"
                :class="{ bad: !f.ok }"
              >
                <span class="pi-filelist__dot" />
                <span class="pi-files__name">{{ f.name }}</span>
                <span class="pi-role">{{ fileRoleLabel(f.role) }}</span>
              </li>
            </ul>
            <p v-if="preview.error" class="pi-err">{{ preview.error }}</p>
          </div>

          <div class="pi-panel">
            <div class="pi-panel__head">
              目录树预览
              <span class="pi-dim">
                前 {{ preview.outline.length }} 章 / 共 {{ preview.outline_total_chapters }} 章
              </span>
            </div>
            <div class="pi-outline">
              <div v-for="ch in preview.outline" :key="ch.code || ch.seq" class="pi-outline__ch">
                <div class="pi-outline__chname">
                  <span class="pi-mono">{{ ch.code }}</span> {{ ch.name }}
                </div>
                <div v-for="t in ch.tasks" :key="t.code || t.seq" class="pi-outline__task">
                  <span class="pi-mono">{{ t.code }}</span> {{ t.name }}
                  <div class="pi-outline__nodes">
                    <span v-for="k in t.knowledge" :key="k.code || k.seq" class="pi-node">
                      {{ k.name }}
                    </span>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>

        <div class="pi-panel">
          <div class="pi-panel__head">
            质检结果
            <span class="pi-dim">
              PASS {{ preview.checks.pass }} / WARN {{ preview.checks.warn }} /
              FAIL {{ preview.checks.fail }}
            </span>
          </div>
          <table class="pi-checks">
            <thead>
              <tr>
                <th style="width: 64px">编号</th>
                <th style="width: 64px">结果</th>
                <th>说明</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="it in preview.checks.items"
                :key="it.code"
                :class="{
                  'is-fail': it.state === 'FAIL',
                  'is-warn': it.state === 'WARN',
                }"
              >
                <td class="pi-mono">{{ it.code }}</td>
                <td>
                  <el-tag size="small" :type="stateTagType(it.state)" effect="light">
                    {{ it.state }}
                  </el-tag>
                </td>
                <td>
                  <span v-if="it.file" class="pi-loc">
                    {{ it.file }}<template v-if="it.line">:{{ it.line }}</template>
                  </span>
                  {{ it.detail }}
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <div class="pi-actions">
          <el-button @click="step = 0">上一步</el-button>
          <el-button
            type="primary"
            :disabled="!preview.can_commit"
            data-testid="pack-import-next-btn"
            @click="step = 2"
          >
            下一步
          </el-button>
        </div>
      </div>

      <!-- ── 第 3 步：确认建课（含完成态） ── -->
      <div v-if="step === 2" class="pi-body">
        <template v-if="!result">
          <div class="pi-course">
            <span class="pi-course__name">{{ preview?.course?.name }}</span>
            <span class="pi-mono">{{ preview?.course?.code }}</span>
            <span class="pi-dim">
              {{ counts.chapters }} 章 · {{ counts.tasks }} 任务 ·
              {{ counts.knowledge_nodes }} 知识点 · {{ counts.knowledge_entries }} 知识卡
            </span>
          </div>

          <el-form label-width="88px" label-position="left">
            <el-form-item label="所属专业" required>
              <el-select
                v-model="majorId"
                placeholder="选择专业"
                style="width: 280px"
                data-testid="pack-import-major"
              >
                <el-option
                  v-for="m in majors"
                  :key="m.id"
                  :label="`${m.code} ${m.name}`"
                  :value="m.id"
                />
              </el-select>
            </el-form-item>
            <el-form-item label="归属域">
              <el-radio-group v-model="kind">
                <el-radio-button value="PUBLIC" :disabled="!isSchoolAdmin">
                  公共课程库
                </el-radio-button>
                <el-radio-button value="PERSONAL">个人课程</el-radio-button>
              </el-radio-group>
            </el-form-item>
            <el-form-item label="图谱关系">
              <el-checkbox v-model="syncEdges">写入知识图谱关系（自动拒收成环边）</el-checkbox>
            </el-form-item>
          </el-form>

          <div class="pi-actions">
            <el-button @click="step = 1">上一步</el-button>
            <el-button
              type="primary"
              :loading="committing"
              :disabled="!majorId"
              data-testid="pack-import-commit-btn"
              @click="commit"
            >
              确认入库
            </el-button>
          </div>
        </template>

        <template v-else>
          <div class="pi-done">
            <div class="pi-done__title">已导入《{{ result.course.name }}》</div>
            <div class="pi-done__meta">
              <span class="pi-mono">{{ result.course.code }}</span>
              <span>{{ result.course.kind === 'PUBLIC' ? '公共课程库' : '个人课程' }}</span>
            </div>
            <table class="pi-checks pi-done__table">
              <thead>
                <tr>
                  <th>项目</th>
                  <th>新增</th>
                  <th>跳过（已存在）</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="row in [
                  ['章', 'chapter'],
                  ['任务', 'task'],
                  ['知识点', 'node'],
                  ['知识卡', 'entry'],
                  ['版本快照', 'version'],
                  ['图谱边', 'edge'],
                ]" :key="row[1]">
                  <td>{{ row[0] }}</td>
                  <td>{{ result.stats.created?.[row[1]] ?? 0 }}</td>
                  <td>{{ result.stats.skipped?.[row[1]] ?? 0 }}</td>
                </tr>
              </tbody>
            </table>
            <p v-if="result.stats.warnings?.length" class="pi-err">
              {{ result.stats.warnings.join('；') }}
            </p>
          </div>
          <div class="pi-actions">
            <el-button @click="visible = false">完成</el-button>
            <el-button
              type="primary"
              data-testid="pack-import-goto-graph"
              @click="gotoGraph"
            >
              去知识图谱查看
            </el-button>
          </div>
        </template>
      </div>
    </div>
  </el-drawer>
</template>

<style scoped>
.pi {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  overflow: hidden;
}
.pi-steps {
  flex: none;
  display: flex;
  gap: 24px;
  margin: 0 0 14px;
  padding: 0 0 12px;
  list-style: none;
  border-bottom: 1px solid var(--zf-border-subtle);
  font-size: var(--zf-text-sm);
  color: var(--zf-text-tertiary);
}
.pi-steps li {
  display: flex;
  align-items: center;
  gap: 8px;
}
.pi-steps li.active {
  color: var(--zf-text-primary);
  font-weight: var(--zf-weight-semibold, 600);
}
.pi-steps li.done {
  color: var(--zf-text-secondary);
}
.pi-steps__n {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  border-radius: 50%;
  font-size: 12px;
  background: var(--zf-bg-muted, #f2f3f5);
  color: inherit;
}
.pi-steps li.active .pi-steps__n {
  background: var(--el-color-primary);
  color: #fff;
}
.pi-steps li.done .pi-steps__n {
  background: var(--el-color-success);
  color: #fff;
}
.pi-alert {
  flex: none;
  margin-bottom: 12px;
}
.pi-alert__line {
  font-size: var(--zf-text-xs);
  line-height: 1.6;
  word-break: break-all;
}
.pi-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
/* ★ 滚动容器里的直接子项禁止收缩：否则 `.pi-cols` / 质检面板会被压成一条缝 */
.pi-body > * {
  flex: none;
}
.pi-drop {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-height: 148px;
  border: 1.5px dashed var(--zf-border-strong, #c8cdd4);
  border-radius: var(--zf-radius-md, 8px);
  background: var(--zf-bg-surface);
  cursor: pointer;
  transition: border-color 0.15s, background 0.15s;
}
.pi-drop.over,
.pi-drop:hover {
  border-color: var(--el-color-primary);
  background: var(--el-color-primary-light-9);
}
.pi-drop__title {
  font-size: var(--zf-text-md, 15px);
  font-weight: 600;
  color: var(--zf-text-primary);
}
.pi-drop__sub {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}
.pi-doclinks {
  display: flex;
  gap: 14px;
  justify-content: flex-end;
}
.pi-files,
.pi-filelist {
  margin: 0;
  padding: 0;
  list-style: none;
}
.pi-files li {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 6px 10px;
  border-radius: 6px;
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border-subtle);
  font-size: var(--zf-text-sm);
}
.pi-files li + li {
  margin-top: 6px;
}
.pi-files__name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.pi-files__size {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}
.pi-actions {
  flex: none;
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  padding-top: 8px;
}
.pi-stats {
  display: grid;
  grid-template-columns: repeat(5, 1fr);
  gap: 8px;
}
.pi-stats > div {
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: 10px 6px;
  border-radius: 8px;
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border-subtle);
}
.pi-stats b {
  font-size: 22px;
  line-height: 1.2;
  color: var(--zf-text-primary);
}
.pi-stats span {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}
.pi-cols {
  display: grid;
  grid-template-columns: 300px 1fr;
  gap: 12px;
  min-height: 0;
}
.pi-panel {
  border: 1px solid var(--zf-border-subtle);
  border-radius: 8px;
  background: var(--zf-bg-surface);
  padding: 10px 12px;
  min-width: 0;
}
.pi-panel__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: var(--zf-text-sm);
  font-weight: 600;
  margin-bottom: 8px;
}
.pi-dim {
  font-size: var(--zf-text-xs);
  font-weight: 400;
  color: var(--zf-text-tertiary);
}
.pi-mono {
  font-family: var(--zf-font-mono, ui-monospace, monospace);
  font-size: 12px;
}
.pi-filelist li {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 4px 6px;
  border-radius: 4px;
  font-size: var(--zf-text-sm);
}
.pi-filelist li.bad {
  background: var(--el-color-danger-light-9);
  color: var(--el-color-danger);
}
.pi-filelist__dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--el-color-success);
  flex: none;
}
.pi-filelist li.bad .pi-filelist__dot {
  background: var(--el-color-danger);
}
.pi-role {
  flex: none;
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 4px;
  color: var(--zf-text-secondary);
  background: var(--zf-bg-muted, #f2f3f5);
}
.pi-err {
  margin: 8px 0 0;
  font-size: var(--zf-text-xs);
  color: var(--el-color-danger);
  line-height: 1.6;
  word-break: break-all;
}
.pi-outline {
  max-height: 220px;
  overflow: auto;
  font-size: var(--zf-text-sm);
}
.pi-outline__ch + .pi-outline__ch {
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px dashed var(--zf-border-subtle);
}
.pi-outline__chname {
  font-weight: 600;
  margin-bottom: 4px;
}
.pi-outline__task {
  padding-left: 8px;
  line-height: 1.7;
  color: var(--zf-text-secondary);
}
.pi-outline__nodes {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin: 2px 0 4px 8px;
}
.pi-node {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--zf-bg-muted, #f2f3f5);
  color: var(--zf-text-secondary);
}
.pi-checks {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--zf-text-sm);
}
.pi-checks th,
.pi-checks td {
  text-align: left;
  padding: 6px 8px;
  border-bottom: 1px solid var(--zf-border-subtle);
  vertical-align: top;
  line-height: 1.5;
}
.pi-checks th {
  font-weight: 600;
  color: var(--zf-text-secondary);
  font-size: var(--zf-text-xs);
}
.pi-checks tr.is-fail td {
  background: var(--el-color-danger-light-9);
  color: var(--el-color-danger);
}
.pi-checks tr.is-warn td {
  background: var(--el-color-warning-light-9);
}
.pi-loc {
  font-family: var(--zf-font-mono, ui-monospace, monospace);
  font-size: 12px;
  margin-right: 4px;
  font-weight: 600;
}
.pi-course {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 10px;
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border-subtle);
}
.pi-course__name {
  font-size: 16px;
  font-weight: 600;
}
.pi-done__title {
  font-size: 16px;
  font-weight: 600;
  margin-bottom: 4px;
}
.pi-done__meta {
  display: flex;
  gap: 12px;
  color: var(--zf-text-secondary);
  font-size: var(--zf-text-sm);
  margin-bottom: 12px;
}
</style>
