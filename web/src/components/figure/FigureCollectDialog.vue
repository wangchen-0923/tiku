<script setup lang="ts">
/**
 * 轻量「收入配图库」弹窗（题目详情 / 导入核对页共用）。
 */
import { computed, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

import * as F from '@/api/figure'
import type { FigureAsset, OptionalViewKind } from '@/api/figure'
import { ApiError } from '@/api/http'
import FigureImage from '@/components/FigureImage.vue'
import { FIGURE_TYPE_OPTIONS, VIEW_KIND_OPTIONS } from '@/constants/figure'

const props = defineProps<{
  modelValue: boolean
  assetId: number | null
  contentUrl?: string
  courseId: number | null | undefined
  nodeIds?: number[]
  defaultTitle?: string
}>()

const emit = defineEmits<{
  'update:modelValue': [v: boolean]
  collected: [figure: FigureAsset]
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

const form = reactive({
  title: '',
  figure_type: 'OTHER',
  view_kind: '' as OptionalViewKind,
})
const saving = ref(false)
const error = ref('')

watch(
  () => props.modelValue,
  (open) => {
    if (!open) return
    error.value = ''
    form.title = (props.defaultTitle || '').trim().slice(0, 60) || '题目配图'
    form.figure_type = 'OTHER'
    form.view_kind = ''
  },
  { immediate: true },
)

async function submit(): Promise<void> {
  if (!props.assetId || !props.courseId) {
    error.value = '缺少图片或课程信息，无法收入图库'
    return
  }
  if (!form.title.trim()) {
    ElMessage.warning('请填写图名')
    return
  }
  saving.value = true
  error.value = ''
  try {
    const res = await F.collectFigure({
      asset_id: props.assetId,
      course_id: props.courseId,
      title: form.title.trim(),
      figure_type: form.figure_type,
      view_kind: form.view_kind,
      node_ids: props.nodeIds ?? [],
    })
    ElMessage.success(res.already_existed ? '该图片已在配图库中' : '已收入配图库')
    emit('collected', res.figure)
    visible.value = false
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : (e instanceof Error ? e.message : '收录失败')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <el-dialog v-model="visible" title="收入配图库" width="440px" destroy-on-close>
    <div class="fc">
      <el-alert
        v-if="error"
        type="error"
        :closable="false"
        show-icon
        :title="error"
      />
      <div v-if="assetId" class="fc__preview">
        <FigureImage
          :asset-id="assetId"
          :content-url="contentUrl"
          fit="contain"
        />
      </div>
      <el-form label-width="76px" label-position="left">
        <el-form-item label="图名" required>
          <el-input v-model="form.title" maxlength="200" placeholder="给这张图起个好搜的名字" />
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
            clearable
            placeholder="可选"
            style="width: 100%"
          >
            <el-option
              v-for="o in VIEW_KIND_OPTIONS"
              :key="o.value"
              :label="o.label"
              :value="o.value"
            />
          </el-select>
        </el-form-item>
      </el-form>
    </div>
    <template #footer>
      <el-button @click="visible = false">取消</el-button>
      <el-button type="primary" :loading="saving" @click="submit">收入图库</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.fc {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-3);
}

.fc__preview {
  padding: var(--zf-space-2);
  background: var(--zf-bg-subtle);
  border-radius: var(--zf-radius-md);
}
</style>
