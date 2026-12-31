<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, reactive, ref, watch } from 'vue'

import { listCourses } from '@/api/knowledge'
import type { Course } from '@/api/knowledge'
import * as Q from '@/api/questionbank'
import type { QuestionCollection, QuickPasteItem } from '@/api/questionbank'
import MathText from '@/components/MathText.vue'

const props = defineProps<{
  modelValue: boolean
  collections: QuestionCollection[]
  defaultCourseId?: number | null
  defaultCollectionId?: number | null
}>()

const emit = defineEmits<{
  'update:modelValue': [v: boolean]
  committed: [res: Q.QuickPasteCommitResult]
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

const TYPE_OPTIONS = [
  { value: 'SINGLE_CHOICE', label: '单选题' },
  { value: 'MULTIPLE_CHOICE', label: '多选题' },
  { value: 'TRUE_FALSE', label: '判断题' },
  { value: 'FILL_BLANK', label: '填空题' },
  { value: 'SHORT_ANSWER', label: '简答题' },
  { value: 'CALCULATION', label: '计算题' },
  { value: 'DRAWING', label: '作图题' },
  { value: 'ANALYSIS', label: '分析题' },
]

const courses = ref<Course[]>([])
const rawText = ref('')
const previewItems = ref<QuickPasteItem[]>([])
const parsing = ref(false)
const committing = ref(false)
const parseError = ref('')
const tagInput = ref('')

const config = reactive({
  courseId: undefined as number | undefined,
  collectionId: null as number | null,
  autoApprove: true,
  difficulty: 0,
  tags: [] as string[],
})

let parseTimer: ReturnType<typeof setTimeout> | null = null

const EXAMPLE_TEXT = `1. 下列配合中，属于基孔制间隙配合的是（ ）
A. H7/f6
B. H7/k6
C. H7/s6
D. K7/h6
答案：A
解析：f6 基本偏差为负值，处于零线下方，与基孔制 H7 组成间隙配合。

2. 表面粗糙度符号 Ra 的单位是毫米（mm）。（判断）
答案：错误
解析：Ra 的单位是微米（μm）。`

async function loadCourses() {
  if (courses.value.length > 0) return
  try {
    const res = await listCourses()
    courses.value = res.items ?? []
    if (!config.courseId && props.defaultCourseId) {
      config.courseId = props.defaultCourseId
    } else if (!config.courseId && courses.value.length > 0) {
      config.courseId = courses.value[0].id
    }
  } catch {
    /* ignore */
  }
}

watch(
  () => props.modelValue,
  (open) => {
    if (open) {
      void loadCourses()
      if (props.defaultCourseId) config.courseId = props.defaultCourseId
      if (props.defaultCollectionId !== undefined) {
        config.collectionId = props.defaultCollectionId
      }
    }
  },
)

async function runPreview() {
  const txt = rawText.value.trim()
  if (!txt) {
    previewItems.value = []
    parseError.value = ''
    return
  }
  parsing.value = true
  parseError.value = ''
  try {
    const res = await Q.previewQuickPaste(txt, config.courseId)
    previewItems.value = res.items
  } catch (e) {
    parseError.value = e instanceof Error ? e.message : String(e)
  } finally {
    parsing.value = false
  }
}

watch(rawText, () => {
  if (parseTimer) clearTimeout(parseTimer)
  parseTimer = setTimeout(() => {
    void runPreview()
  }, 320)
})

function fillExample() {
  rawText.value = EXAMPLE_TEXT
}

function addTag() {
  const v = tagInput.value.trim()
  if (v && !config.tags.includes(v)) {
    config.tags.push(v)
  }
  tagInput.value = ''
}

function removeTag(tag: string) {
  config.tags = config.tags.filter((t) => t !== tag)
}

function removePreviewItem(idx: number) {
  previewItems.value.splice(idx, 1)
}

function formatAnswerPreview(item: QuickPasteItem): string {
  const a = item.answer || {}
  if (typeof a.value === 'boolean') return a.value ? '正确' : '错误'
  if (typeof a.value === 'string') return a.value
  if (Array.isArray(a.values)) return (a.values as string[]).join(', ')
  if (Array.isArray(a.blanks)) {
    return (a.blanks as Array<{ accepted?: string[] }>)
      .map((b, i) => `(${i + 1}) ${(b.accepted ?? []).join(' / ')}`)
      .join('；')
  }
  if (typeof a.text === 'string') return a.text
  return '未识别'
}

async function handleCommit() {
  if (!config.courseId) {
    ElMessage.warning('请先选择所属课程')
    return
  }
  if (previewItems.value.length === 0) {
    ElMessage.warning('暂无可入库的题目')
    return
  }
  committing.value = true
  try {
    const res = await Q.commitQuickPaste({
      course_id: config.courseId,
      items: previewItems.value.map((it) => ({
        question_type: it.question_type,
        stem_text: it.stem_text,
        options: it.options,
        answer: it.answer,
        explanation: it.explanation,
        difficulty: it.difficulty,
        tags: it.tags,
      })),
      auto_approve: config.autoApprove,
      collection_id: config.collectionId,
      tags: config.tags,
      difficulty: config.difficulty > 0 ? config.difficulty : null,
    })
    ElMessage.success(`已入库 ${res.created_count} 道题目`)
    emit('committed', res)
    rawText.value = ''
    previewItems.value = []
    visible.value = false
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '批量入库失败')
  } finally {
    committing.value = false
  }
}
</script>

<template>
  <el-drawer
    v-model="visible"
    title="极速快贴录题"
    size="920px"
    destroy-on-close
  >
    <div class="qp-layout">
      <!-- 左栏：粘贴与全局配置 -->
      <div class="qp-left">
        <div class="qp-toolbar">
          <span class="qp-label">粘贴题目文本</span>
          <el-button link type="primary" size="small" @click="fillExample">
            填入示例
          </el-button>
        </div>

        <el-input
          v-model="rawText"
          type="textarea"
          :rows="15"
          placeholder="支持题号 1. / 1、，选项 A. B. C. D.，答案：/ 解析：，题与题之间空一行..."
          class="qp-textarea"
        />

        <div class="qp-config">
          <div class="qp-field">
            <label>所属课程</label>
            <el-select v-model="config.courseId" placeholder="选择课程" style="width: 100%">
              <el-option
                v-for="c in courses"
                :key="c.id"
                :label="c.name"
                :value="c.id"
              />
            </el-select>
          </div>

          <div class="qp-field">
            <label>放入题夹</label>
            <el-select
              v-model="config.collectionId"
              clearable
              placeholder="不指定题夹"
              style="width: 100%"
            >
              <el-option
                v-for="col in collections"
                :key="col.id"
                :label="col.name"
                :value="col.id"
              />
            </el-select>
          </div>

          <div class="qp-field">
            <label>统一标签</label>
            <div class="qp-tags-row">
              <el-tag
                v-for="t in config.tags"
                :key="t"
                closable
                size="small"
                @close="removeTag(t)"
              >
                {{ t }}
              </el-tag>
              <el-input
                v-model="tagInput"
                size="small"
                placeholder="回车添加标签"
                style="width: 130px"
                @keyup.enter="addTag"
              />
            </div>
          </div>

          <div class="qp-field-inline">
            <label>难度</label>
            <el-rate v-model="config.difficulty" allow-half clearable />
            <el-switch
              v-model="config.autoApprove"
              active-text="直接可用"
              inactive-text="存草稿"
            />
          </div>
        </div>
      </div>

      <!-- 右栏：实时解析预览 -->
      <div class="qp-right">
        <div class="qp-toolbar">
          <span class="qp-label">
            识别预览（{{ previewItems.length }} 题）
          </span>
          <span v-if="parsing" class="qp-parsing">解析中...</span>
        </div>

        <el-alert
          v-if="parseError"
          type="error"
          :title="parseError"
          show-icon
          :closable="false"
        />

        <div v-if="previewItems.length === 0 && !parsing" class="qp-empty">
          在左侧粘贴题目文本后，右侧将实时拆题并渲染公式预览。
        </div>

        <div class="qp-preview-list">
          <div
            v-for="(item, idx) in previewItems"
            :key="idx"
            class="qp-card"
          >
            <div class="qp-card-head">
              <span class="qp-idx">#{{ idx + 1 }}</span>
              <el-select
                v-model="item.question_type"
                size="small"
                style="width: 110px"
              >
                <el-option
                  v-for="opt in TYPE_OPTIONS"
                  :key="opt.value"
                  :label="opt.label"
                  :value="opt.value"
                />
              </el-select>
              <el-tag v-if="item.duplicate" type="warning" size="small">
                疑似重复 #{{ item.duplicate.id }}
              </el-tag>
              <el-button
                link
                type="danger"
                size="small"
                style="margin-left: auto"
                @click="removePreviewItem(idx)"
              >
                移除
              </el-button>
            </div>

            <div class="qp-stem">
              <MathText :source="item.stem_text" />
            </div>

            <div v-if="item.options?.length" class="qp-options">
              <div v-for="op in item.options" :key="op.label" class="qp-opt">
                <span class="qp-opt-label">{{ op.label }}.</span>
                <MathText :source="op.content_text" />
              </div>
            </div>

            <div class="qp-meta">
              <span><strong>答案：</strong>{{ formatAnswerPreview(item) }}</span>
              <span v-if="item.explanation" class="qp-exp">
                <strong>解析：</strong><MathText :source="item.explanation" />
              </span>
            </div>

            <div v-if="item.warnings?.length" class="qp-warn">
              <span v-for="w in item.warnings" :key="w">{{ w }}</span>
            </div>
          </div>
        </div>
      </div>
    </div>

    <template #footer>
      <div class="qp-footer">
        <el-button @click="visible = false">取消</el-button>
        <el-button
          type="primary"
          :loading="committing"
          :disabled="previewItems.length === 0"
          @click="handleCommit"
        >
          确认入库 {{ previewItems.length }} 题
        </el-button>
      </div>
    </template>
  </el-drawer>
</template>

<style scoped>
.qp-layout {
  display: grid;
  grid-template-columns: 42% 58%;
  gap: var(--zf-space-4);
  height: calc(100vh - 150px);
}
.qp-left,
.qp-right {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-height: 0;
}
.qp-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.qp-label {
  font-size: var(--zf-text-sm);
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-text-primary);
}
.qp-parsing {
  font-size: var(--zf-text-xs);
  color: var(--zf-brand);
}
.qp-config {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: var(--zf-space-3);
  border-radius: var(--zf-radius-lg);
  background: var(--zf-bg-subtle);
  border: 1px solid var(--zf-border);
}
.qp-field {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-1);
}
.qp-field label,
.qp-field-inline label {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}
.qp-field-inline {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}
.qp-tags-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}
.qp-preview-list {
  flex: 1;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding-right: var(--zf-space-1);
}
.qp-empty {
  padding: var(--zf-space-10) var(--zf-space-4);
  text-align: center;
  color: var(--zf-text-tertiary);
  font-size: var(--zf-text-sm);
  border: 1px dashed var(--zf-border-strong);
  border-radius: var(--zf-radius-lg);
}
.qp-card {
  padding: var(--zf-space-3);
  border-radius: var(--zf-radius-lg);
  border: 1px solid var(--zf-border);
  background: var(--zf-bg-surface);
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
}
.qp-card-head {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
}
.qp-idx {
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-brand);
  font-size: var(--zf-text-sm);
}
.qp-stem {
  font-size: var(--zf-text-base);
  line-height: var(--zf-leading-normal);
  color: var(--zf-text-primary);
}
.qp-options {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--zf-space-1) var(--zf-space-3);
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
}
.qp-opt {
  display: flex;
  gap: var(--zf-space-1);
}
.qp-opt-label {
  font-weight: var(--zf-weight-semibold);
}
.qp-meta {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-1);
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
  padding-top: 6px;
  border-top: 1px dashed var(--zf-border);
}
.qp-warn {
  font-size: var(--zf-text-xs);
  color: var(--zf-warning-text);
  background: var(--zf-warning-bg);
  padding: var(--zf-space-1) var(--zf-space-2);
  border-radius: var(--zf-radius-sm);
}
.qp-footer {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
}
</style>
