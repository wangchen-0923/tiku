<script setup lang="ts">
/**
 * 图库 · 图族列表。
 *
 * ★★ 与「出题用的族候选」（`listFamilyCandidates`）是两个刻意分开的接口：
 *   这里**必须**看得见半成品族 —— 老师要先知道「还缺 2 张干扰画法」，
 *   才有可能去补；把半成品藏起来，族永远补不齐。
 *
 * ★ 排序按「缺得少的在前」：补 1 张就能用的族，比从零建的新族更值得
 *   先动手。按创建时间排会让刚建的空族顶在最上面。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

import * as F from '@/api/figure'
import type { FigureFamily } from '@/api/figure'
import { ApiError } from '@/api/http'
import FigureFamilyEditor from './FigureFamilyEditor.vue'
import { VIEW_KIND_LABEL } from '@/constants/figure'

const props = defineProps<{ courseId: number | undefined }>()

const rows = ref<FigureFamily[]>([])
const loading = ref(false)
const error = ref('')

/** 只看能出题的（完整族） */
const onlyComplete = ref(false)

const editorOpen = ref(false)
const editingId = ref<number | null>(null)
const createOpen = ref(false)

const newFamily = ref({
  name: '',
  view_kind: 'FRONT',
  subject_shape: '',
  status: 'ACTIVE' as 'DRAFT' | 'ACTIVE' | 'ARCHIVED',
})

function errMsg(e: unknown): string {
  if (e instanceof ApiError) return e.message
  return e instanceof Error ? e.message : '请求失败'
}

async function load(): Promise<void> {
  if (!props.courseId) {
    rows.value = []
    return
  }
  loading.value = true
  error.value = ''
  try {
    const mine = await F.listFamilies({ course_id: props.courseId })
    const ranked = [...mine].sort((a, b) => {
      // 完整族优先，其次缺得少的优先
      const da = a.completeness.n_correct + a.completeness.n_distractor
      const db = b.completeness.n_correct + b.completeness.n_distractor
      if (a.completeness.is_complete !== b.completeness.is_complete) {
        return a.completeness.is_complete ? -1 : 1
      }
      return db - da
    })
    rows.value = ranked
  } catch (e) {
    error.value = errMsg(e)
  } finally {
    loading.value = false
  }
}

onMounted(load)
watch(() => props.courseId, load)

const shown = computed(() =>
  onlyComplete.value ? rows.value.filter((f) => f.completeness.is_complete) : rows.value,
)

const completeCount = computed(
  () => rows.value.filter((f) => f.completeness.is_complete).length,
)

function openFamily(f: FigureFamily): void {
  editingId.value = f.id
  editorOpen.value = true
}

function openCreate(): void {
  newFamily.value = {
    name: '',
    view_kind: 'FRONT',
    subject_shape: '',
    status: 'ACTIVE',
  }
  createOpen.value = true
}

async function submitCreate(): Promise<void> {
  if (!props.courseId) {
    ElMessage.warning('先选择课程')
    return
  }
  if (!newFamily.value.name.trim()) {
    ElMessage.warning('给图族起个名字，如「简单支架 主视图」')
    return
  }
  if (!newFamily.value.subject_shape.trim()) {
    ElMessage.warning('形体必填：它决定哪些图能加进这个族')
    return
  }
  try {
    const fam = await F.createFamily({
      course_id: props.courseId,
      name: newFamily.value.name.trim(),
      view_kind: newFamily.value.view_kind as F.ViewKind,
      subject_shape: newFamily.value.subject_shape.trim(),
      status: newFamily.value.status,
    })
    createOpen.value = false
    await load()
    editingId.value = fam.id
    editorOpen.value = true
  } catch (e) {
    ElMessage.error(errMsg(e))
  }
}

/** 缺口话术：直接取后端的 `missing`，前端不自己拼 */
function gapText(f: FigureFamily): string {
  const c = f.completeness
  if (c.is_complete) return '够 1 正 3 错，可出题'
  return c.missing.join('、')
}
</script>

<template>
  <div class="fg">
    <div class="fg__bar">
      <span class="zf-muted fg__stat">
        {{ rows.length }} 个族，其中 {{ completeCount }} 个可出题
      </span>
      <el-checkbox v-model="onlyComplete">只看可出题的</el-checkbox>
      <div class="fg__spacer" />
      <el-button type="primary" @click="openCreate">新建图族</el-button>
    </div>

    <el-alert
      v-if="error"
      type="error"
      :closable="false"
      show-icon
      :title="error"
    />

    <div v-loading="loading" class="fg__body">
      <div v-if="shown.length" class="fg__list">
        <article
          v-for="f in shown"
          :key="f.id"
          class="frow"
          :class="{ 'is-gap': !f.completeness.is_complete }"
        >
          <div class="frow__main">
            <div class="frow__name">
              {{ f.name }}
              <span v-if="f.status !== 'ACTIVE'" class="frow__badge">
                {{ f.status === 'DRAFT' ? '草稿' : '归档' }}
              </span>
            </div>
            <div class="frow__meta">
              {{ VIEW_KIND_LABEL[f.view_kind] ?? f.view_kind }}
              <template v-if="f.subject_shape"> · {{ f.subject_shape }}</template>
              <template v-if="f.can_edit === false"> · {{ f.created_by_name || '他人创建' }}（只读）</template>
            </div>
          </div>

          <div class="frow__counts">
            <span
              class="fcount"
              :class="{ 'is-ok': f.completeness.n_correct >= f.completeness.required.correct }"
            >
              正确 {{ f.completeness.n_correct }}/{{ f.completeness.required.correct }}
            </span>
            <span
              class="fcount"
              :class="{ 'is-ok': f.completeness.n_distractor >= f.completeness.required.distractor }"
            >
              干扰 {{ f.completeness.n_distractor }}/{{ f.completeness.required.distractor }}
            </span>
          </div>

          <div class="frow__gap" :class="{ 'is-ok': f.completeness.is_complete }">
            {{ gapText(f) }}
          </div>

          <el-button size="small" @click="openFamily(f)">
            {{ f.can_edit === false ? '查看' : '管理' }}
          </el-button>
        </article>
      </div>

      <div v-else-if="!loading" class="fg__empty">
        <p>
          {{ onlyComplete ? '还没有可出题的族' : '还没有图族' }}
        </p>
        <p class="fg__hint">
          一道「四个选项都是图」的题，需要同一个形体的 1 张正确画法 + 3 张干扰画法。
          先把它们组成一个族，出题时整族拖进去。
        </p>
        <el-button @click="openCreate">新建第一个族</el-button>
      </div>
    </div>

    <!-- ══════════ 新建族 ══════════ -->
    <el-dialog
      v-model="createOpen"
      title="新建图族"
      width="480px"
      destroy-on-close
    >
      <el-form label-width="72px" label-position="left">
        <el-form-item label="名称" required>
          <el-input
            v-model="newFamily.name"
            maxlength="200"
            placeholder="如：简单支架 主视图"
          />
        </el-form-item>
        <el-form-item label="视图" required>
          <el-select v-model="newFamily.view_kind" style="width: 100%">
            <el-option
              v-for="(label, value) in VIEW_KIND_LABEL"
              :key="value"
              :label="label"
              :value="value"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="形体" required>
          <el-input
            v-model="newFamily.subject_shape"
            maxlength="100"
            placeholder="如：简单支架"
          />
          <div class="fg__field-hint">
            族内每一张图都要写同样的形体，否则加不进来。
          </div>
        </el-form-item>
        <el-form-item label="状态">
          <el-select v-model="newFamily.status" style="width: 100%">
            <el-option label="启用" value="ACTIVE" />
            <el-option label="草稿" value="DRAFT" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="createOpen = false">取消</el-button>
        <el-button type="primary" @click="submitCreate">创建</el-button>
      </template>
    </el-dialog>

    <FigureFamilyEditor
      v-if="editingId"
      v-model="editorOpen"
      :family-id="editingId"
      :course-id="courseId"
      @changed="load"
    />
  </div>
</template>

<style scoped>
.fg {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-3);
}

.fg__bar {
  display: flex;
  gap: var(--zf-space-3);
  align-items: center;
}

.fg__stat {
  font-size: 13px;
}

.fg__spacer {
  flex: 1;
}

.fg__body {
  min-height: 120px;
}

.fg__list {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
}

.frow {
  display: grid;
  grid-template-columns: minmax(160px, 1fr) auto minmax(180px, 1.2fr) auto;
  gap: var(--zf-space-3);
  align-items: center;
  padding: var(--zf-space-3);
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
}

.frow.is-gap {
  border-left: 3px solid var(--zf-warning);
}

.frow__name {
  display: flex;
  gap: var(--zf-space-2);
  align-items: center;
  font-size: 14px;
  font-weight: 500;
  color: var(--zf-text-primary);
}

.frow__badge {
  padding: 0 5px;
  font-size: 11px;
  font-weight: 400;
  line-height: 16px;
  color: var(--zf-text-secondary);
  background: var(--zf-bg-hover);
  border-radius: var(--zf-radius-xs);
}

.frow__meta {
  margin-top: 2px;
  font-size: 12px;
  color: var(--zf-text-tertiary);
}

.frow__counts {
  display: flex;
  gap: var(--zf-space-2);
}

.fcount {
  font-size: 12px;
  color: var(--zf-text-tertiary);
}

.fcount.is-ok {
  color: var(--zf-success);
}

.frow__gap {
  font-size: 12px;
  color: var(--zf-warning);
}

.frow__gap.is-ok {
  color: var(--zf-text-tertiary);
}

.fg__empty {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
  align-items: center;
  padding: var(--zf-space-10) var(--zf-space-4);
  text-align: center;
}

.fg__empty p {
  margin: 0;
  font-size: 14px;
  color: var(--zf-text-secondary);
}

.fg__hint {
  max-width: 520px;
  font-size: 12px !important;
  line-height: 1.6;
  color: var(--zf-text-tertiary) !important;
}

.fg__field-hint {
  margin-top: 2px;
  font-size: 12px;
  color: var(--zf-text-tertiary);
}
</style>
