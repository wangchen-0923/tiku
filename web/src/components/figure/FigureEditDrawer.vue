<script setup lang="ts">
/**
 * 图库 · 底图抽屉（新建 / 编辑）。
 *
 * ★★ 「上传」与「入库」是两步，不是一个动作：
 *   上传只得到一张 `media.Asset`（有字节、有尺寸），图库要的是
 *   **带语义的底图**（图形类型 / 视图 / 复杂度 / 属于哪门课）。
 *   少了这些，图在库里就是「一堆找不出来的图」——
 *   这正是图库最容易变成垃圾场的地方。
 *
 * ★★ 三条来自后端的硬约束，界面必须如实表达（不能自己放宽）：
 *
 *   1. **视图种类建好后不能改**（`FigureAssetUpdateSerializer` 没有这个字段）。
 *      它参与族一致性：族里 4 张图必须是同一种视图，改一张就等于让它
 *      和同族另外三张失配，而失配的四个选项**看起来仍然像一道题**。
 *   2. **还在族里的图不能删**（后端 400）。所以删除按钮旁边的说明要写清
 *      「先从族里移除」，否则老师会以为图坏了删不掉。
 *   3. **知识点挂载是幂等的**（同图同点重复挂不会报错），所以这里
 *      挂载后重新拉一次列表，而不是往本地数组 push —— 否则界面会出现
 *      两条一模一样的知识点，而后端只有一条。
 */
import { computed, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import * as F from '@/api/figure'
import type { FigureAsset, FigureNodeLink } from '@/api/figure'
import { flattenNodes, getCourseTree } from '@/api/knowledge'
import type { TreeNode } from '@/api/knowledge'
import { ApiError } from '@/api/http'
import type { UploadedAsset } from '@/api/media'
import FigureImage from '@/components/FigureImage.vue'
import FigureAnnotationSection from './FigureAnnotationSection.vue'
import {
  COMPLEXITY_LABEL,
  FIGURE_STATUS_LABEL,
  FIGURE_TYPE_OPTIONS,
  SOURCE_TYPE_OPTIONS,
  VIEW_KIND_OPTIONS,
} from '@/constants/figure'

const props = defineProps<{
  modelValue: boolean
  /** 编辑态：底图 id */
  assetId: number | null
  /** 新建态：刚上传的资源（可能一次多张，**逐张**确认） */
  uploads: UploadedAsset[]
  /** 新建态必须知道归到哪门课 */
  courseId: number | undefined
  /**
   * 只读态（2026-12-04）：图库的写权限只认创建者，别人建的图能看不能改。
   * ★ 只读时**不渲染保存/删除**，而不是渲染成禁用 —— 一排灰按钮
   *   仍然在说「这里本来能改」，而事实是这张图不归你。
   */
  readonly?: boolean
}>()
const emit = defineEmits<{
  'update:modelValue': [v: boolean]
  saved: []
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

const isCreate = computed(() => props.uploads.length > 0 && !props.assetId)

/** 新建态当前正在确认第几张（0 基） */
const idx = ref(0)
const currentUpload = computed(() => props.uploads[idx.value] ?? null)
const queueSize = computed(() => props.uploads.length)

interface Form {
  title: string
  figure_type: string
  view_kind: string
  subject_shape: string
  complexity: number
  tags: string[]
  source_type: string
  copyright_note: string
  usable_publicly: boolean
  status: 'DRAFT' | 'ACTIVE' | 'ARCHIVED'
  /** 新建时「先存草稿」 */
  asDraft: boolean
}

const form = reactive<Form>({
  title: '',
  figure_type: 'THREE_VIEW',
  view_kind: 'FRONT',
  subject_shape: '',
  complexity: 1,
  tags: [],
  source_type: 'SELF_DRAWN',
  copyright_note: '',
  usable_publicly: false,
  status: 'ACTIVE',
  asDraft: false,
})

const asset = ref<FigureAsset | null>(null)
const loading = ref(false)
const saving = ref(false)
const error = ref('')

/** 画布用的 assetId（新建态是当前这一张） */
const previewAssetId = computed(
  () => asset.value?.asset_id ?? currentUpload.value?.id ?? null,
)

const nodes = ref<FigureNodeLink[]>([])
const nodeOptions = ref<Array<TreeNode & { label: string }>>([])
const nodePick = ref<number | undefined>(undefined)

function errMsg(e: unknown): string {
  if (e instanceof ApiError) return e.message
  return e instanceof Error ? e.message : '请求失败'
}

function fillFrom(a: FigureAsset): void {
  form.title = a.title
  form.figure_type = a.figure_type
  form.view_kind = a.view_kind
  form.subject_shape = a.subject_shape
  form.complexity = a.complexity
  form.tags = [...a.tags]
  form.source_type = a.source_type
  form.copyright_note = a.copyright_note
  form.usable_publicly = a.usable_publicly
  form.status = a.status
}

function reset(): void {
  form.title = ''
  form.figure_type = 'THREE_VIEW'
  form.view_kind = 'FRONT'
  form.subject_shape = ''
  form.complexity = 1
  form.tags = []
  form.source_type = 'SELF_DRAWN'
  form.copyright_note = ''
  form.usable_publicly = false
  form.status = 'ACTIVE'
  form.asDraft = false
  asset.value = null
  nodes.value = []
  nodePick.value = undefined
  error.value = ''
}

async function loadNodes(id: number): Promise<void> {
  try {
    nodes.value = await F.listFigureNodes(id)
  } catch {
    nodes.value = []
  }
}

async function loadDetail(id: number): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const a = await F.getFigure(id)
    asset.value = a
    fillFrom(a)
    await loadNodes(id)
  } catch (e) {
    error.value = errMsg(e)
  } finally {
    loading.value = false
  }
}

/** 知识点候选：按**图所属课程**取整棵树，只留 NODE。 */
async function loadNodeOptions(courseId: number | undefined): Promise<void> {
  if (!courseId) {
    nodeOptions.value = []
    return
  }
  try {
    const tree = await getCourseTree(courseId)
    nodeOptions.value = flattenNodes(tree).map((n) => ({
      ...n,
      label: `${n.chapterName} / ${n.taskName} / ${n.name}`,
    }))
  } catch {
    nodeOptions.value = []
  }
}

watch(
  () => [props.modelValue, props.assetId, props.uploads] as const,
  async ([open, id, ups]) => {
    if (!open) return
    idx.value = 0
    reset()
    if (id) {
      await loadDetail(id)
      await loadNodeOptions(asset.value?.course_id ?? props.courseId)
    } else if (ups.length) {
      await loadNodeOptions(props.courseId)
    }
  },
  { immediate: true },
)

/** 换下一张时只清与「这一张」有关的字段，其余沿用——批量传的图多半同类。 */
function nextInQueue(): void {
  idx.value += 1
  form.title = ''
  form.subject_shape = ''
  form.tags = []
  form.copyright_note = ''
  error.value = ''
}

async function save(): Promise<void> {
  if (!form.title.trim()) {
    ElMessage.warning('请填写图名')
    return
  }
  saving.value = true
  error.value = ''
  try {
    if (isCreate.value && currentUpload.value && props.courseId) {
      await F.createFigure({
        asset_id: currentUpload.value.id,
        course_id: props.courseId,
        title: form.title.trim(),
        figure_type: form.figure_type,
        view_kind: form.view_kind as F.ViewKind,
        subject_shape: form.subject_shape.trim(),
        complexity: form.complexity,
        tags: form.tags,
        source_type: form.source_type,
        copyright_note: form.copyright_note.trim(),
        usable_publicly: form.usable_publicly,
        status: form.asDraft ? 'DRAFT' : 'ACTIVE',
      })
      emit('saved')
      // ★ 队列里还有下一张：**不关抽屉**，直接换下一张。
      //   一次传 8 张却要关 8 次抽屉、重进 8 次，老师会以为系统坏了。
      if (idx.value < queueSize.value - 1) {
        nextInQueue()
        ElMessage.success(`已入库 ${idx.value}/${queueSize.value}，继续下一张`)
        return
      }
      ElMessage.success(form.asDraft ? '已存为草稿' : '已入库')
    } else if (props.assetId) {
      await F.updateFigure(props.assetId, {
        title: form.title.trim(),
        figure_type: form.figure_type,
        complexity: form.complexity,
        tags: form.tags,
        source_type: form.source_type,
        copyright_note: form.copyright_note.trim(),
        usable_publicly: form.usable_publicly,
        status: form.status,
      })
      ElMessage.success('已保存')
    }
    emit('saved')
    visible.value = false
  } catch (e) {
    error.value = errMsg(e)
  } finally {
    saving.value = false
  }
}

async function attachNode(): Promise<void> {
  if (!props.assetId || !nodePick.value) return
  try {
    await F.attachFigureNode(props.assetId, nodePick.value)
    // ★ 重新拉：后端是幂等的，本地 push 会出现两条一样的
    await loadNodes(props.assetId)
    nodePick.value = undefined
    ElMessage.success('已挂到知识点')
  } catch (e) {
    ElMessage.error(errMsg(e))
  }
}

async function detachNode(nodeId: number): Promise<void> {
  if (!props.assetId) return
  try {
    await F.detachFigureNode(props.assetId, nodeId)
    await loadNodes(props.assetId)
  } catch (e) {
    ElMessage.error(errMsg(e))
  }
}

async function remove(): Promise<void> {
  if (!props.assetId) return
  try {
    await ElMessageBox.confirm(
      '删除后这张图不再出现在图库里，已出过的题不受影响。',
      '删除图片',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await F.deleteFigure(props.assetId)
    ElMessage.success('已移入回收站')
    emit('saved')
    visible.value = false
  } catch (e) {
    // ★ 还在族里会被拒（400）。后端文案已经说清「先移出族」，直接展示。
    ElMessage.error(errMsg(e))
  }
}

const title = computed(() => {
  if (!isCreate.value) return '图片信息'
  return queueSize.value > 1
    ? `图片入库（${idx.value + 1}/${queueSize.value}）`
    : '图片入库'
})
</script>

<template>
  <el-drawer
    v-model="visible"
    :size="520"
    :title="title"
    destroy-on-close
  >
    <div v-loading="loading" class="fd">
      <el-alert
        v-if="error"
        type="error"
        :closable="false"
        show-icon
        :title="error"
      />

      <div class="fd__preview">
        <FigureImage
          :asset-id="previewAssetId"
          :width="asset?.width ?? currentUpload?.width ?? null"
          :height="asset?.height ?? currentUpload?.height ?? null"
          :alt="form.title"
          fit="contain"
        />
      </div>

      <!-- ★ 只读说明放在表单之前：看到「不能改」再去看灰掉的字段，
           比改完点保存被 403 更省事 -->
      <el-alert
        v-if="readonly"
        type="info"
        :closable="false"
        show-icon
        title="这张图由其他老师创建，你只能查看"
        description="图库按创建者归属；需要调整请让创建者修改，或另传一张自己的图。"
        class="fd__readonly"
      />

      <el-form label-width="84px" label-position="left" :disabled="readonly">
        <el-form-item label="图名" required>
          <el-input v-model="form.title" maxlength="200" placeholder="如：支架主视图" />
        </el-form-item>

        <el-form-item label="图形类型">
          <el-select v-model="form.figure_type" style="width: 100%">
            <el-option
              v-for="o in FIGURE_TYPE_OPTIONS"
              :key="o.value"
              :label="o.label"
              :value="o.value"
            />
          </el-select>
        </el-form-item>

        <el-form-item label="视图">
          <el-select
            v-model="form.view_kind"
            :disabled="!isCreate"
            style="width: 100%"
          >
            <el-option
              v-for="o in VIEW_KIND_OPTIONS"
              :key="o.value"
              :label="o.label"
              :value="o.value"
            />
          </el-select>
          <div v-if="!isCreate" class="fd__hint">
            视图参与图族一致性（同族必须同一种视图），入库后不可修改。
          </div>
        </el-form-item>

        <el-form-item label="形体">
          <el-input
            v-model="form.subject_shape"
            maxlength="100"
            :disabled="!isCreate"
            placeholder="如：简单支架（成组出题时才需要）"
          />
          <div v-if="!isCreate" class="fd__hint">
            形体也参与族一致性。要改成组用的图，请重新入库。
          </div>
        </el-form-item>

        <el-form-item label="复杂度">
          <el-radio-group v-model="form.complexity">
            <el-radio-button
              v-for="(label, level) in COMPLEXITY_LABEL"
              :key="level"
              :value="Number(level)"
            >
              {{ label }}
            </el-radio-button>
          </el-radio-group>
        </el-form-item>

        <el-form-item label="标签">
          <el-select
            v-model="form.tags"
            multiple
            filterable
            allow-create
            default-first-option
            placeholder="输入后回车新增"
            style="width: 100%"
          >
            <el-option v-for="t in form.tags" :key="t" :label="t" :value="t" />
          </el-select>
        </el-form-item>

        <el-form-item label="来源">
          <el-select v-model="form.source_type" style="width: 100%">
            <el-option
              v-for="o in SOURCE_TYPE_OPTIONS"
              :key="o.value"
              :label="o.label"
              :value="o.value"
            />
          </el-select>
        </el-form-item>

        <el-form-item v-if="form.source_type === 'TEXTBOOK'" label="版权说明">
          <el-input
            v-model="form.copyright_note"
            maxlength="200"
            placeholder="教材名与页码（教材图默认仅校内可用）"
          />
        </el-form-item>

        <el-form-item label="公开">
          <el-checkbox v-model="form.usable_publicly">
            允许其他学校复用这张图
          </el-checkbox>
        </el-form-item>

        <el-form-item v-if="isCreate" label="入库方式">
          <el-radio-group v-model="form.asDraft">
            <el-radio :value="false">直接入库（可用于出题）</el-radio>
            <el-radio :value="true">先存草稿</el-radio>
          </el-radio-group>
        </el-form-item>

        <el-form-item v-else label="状态">
          <el-select v-model="form.status" style="width: 100%">
            <el-option
              v-for="(label, value) in FIGURE_STATUS_LABEL"
              :key="value"
              :label="label"
              :value="value"
            />
          </el-select>
        </el-form-item>
      </el-form>

      <!-- ══════════ 知识点（仅编辑态） ══════════ -->
      <template v-if="!isCreate && asset">
        <div class="fd__sect">
          <div class="fd__sect-head">
            <span>挂载的知识点</span>
            <span class="zf-dim">{{ nodes.length }} 个</span>
          </div>

          <div v-if="nodes.length" class="fd__chips">
            <el-tag
              v-for="n in nodes"
              :key="n.node_id"
              closable
              size="small"
              @close="detachNode(n.node_id)"
            >
              {{ n.name }}
            </el-tag>
          </div>
          <p v-else class="fd__hint">
            还没有挂知识点。挂上之后，才能在组卷时按知识点找到这张图。
          </p>

          <div class="fd__row">
            <el-select
              v-model="nodePick"
              filterable
              clearable
              placeholder="选择知识点"
              style="flex: 1"
            >
              <el-option
                v-for="n in nodeOptions"
                :key="n.id"
                :label="n.label"
                :value="n.id"
              />
            </el-select>
            <el-button :disabled="!nodePick" @click="attachNode">挂载</el-button>
          </div>
        </div>

        <!-- ══════════ 标注（只读态整块不出现：标注也是写操作） ══════════ -->
        <FigureAnnotationSection
          v-if="!readonly"
          :figure-id="asset.id"
          :asset-id="asset.asset_id"
          :width="asset.width"
          :height="asset.height"
        />
      </template>

      <div class="fd__foot">
        <el-button
          v-if="!isCreate && !readonly"
          type="danger"
          plain
          @click="remove"
        >
          删除
        </el-button>
        <span v-if="!isCreate && !readonly && asset?.family" class="fd__hint fd__hint--inline">
          这张图在族「{{ asset.family_name }}」里，需先移出族才能删除。
        </span>
        <div class="fd__spacer" />
        <el-button @click="visible = false">{{ readonly ? '关闭' : '取消' }}</el-button>
        <el-button v-if="!readonly" type="primary" :loading="saving" @click="save">
          {{
            isCreate
              ? idx < queueSize - 1
                ? '入库并继续'
                : '入库'
              : '保存'
          }}
        </el-button>
      </div>
    </div>
  </el-drawer>
</template>

<style scoped>
.fd {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-4);
  padding-bottom: var(--zf-space-6);
}

.fd__preview {
  padding: var(--zf-space-3);
  background: var(--zf-bg-subtle);
  border-radius: var(--zf-radius-md);
}

/* ★★ 不要在这里给 `.fig` 加 `max-height`：
   `FigureImage` 的高度完全由 `aspect-ratio` 决定，图片本身是 `height:100%`。
   一旦外层再加 `max-height`，浏览器会把高度压成 auto，而 `height:100%`
   的图片在 auto 父高下算出 0 —— 表现是**预览区一片空白**（只有一个极扁的
   占位条），而且不报任何错。第一版就是这么写的，截图里才看出来。
   宁可让抽屉里的图按原比例撑高（大不了滚动），也不要一个看不见图的预览。 */

.fd__hint {
  margin-top: 2px;
  font-size: 12px;
  line-height: 1.5;
  color: var(--zf-text-tertiary);
}

.fd__hint--inline {
  margin-top: 0;
}

.fd__sect {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
  padding-top: var(--zf-space-3);
  border-top: 1px solid var(--zf-border-subtle);
}

.fd__sect-head {
  display: flex;
  gap: var(--zf-space-2);
  align-items: baseline;
  font-size: 13px;
  font-weight: 500;
  color: var(--zf-text-primary);
}

.fd__chips {
  display: flex;
  flex-wrap: wrap;
  gap: var(--zf-space-1);
}

.fd__row {
  display: flex;
  gap: var(--zf-space-2);
  align-items: center;
}

.fd__readonly {
  margin-bottom: var(--zf-space-3);
}

.fd__foot {
  position: sticky;
  bottom: 0;
  z-index: 2;
  display: flex;
  gap: var(--zf-space-2);
  align-items: center;
  padding: var(--zf-space-3) 0 var(--zf-space-2);
  border-top: 1px solid var(--zf-border);
  background: var(--zf-bg-surface);
}

.fd__spacer {
  flex: 1;
}
</style>
