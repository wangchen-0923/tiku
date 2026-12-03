<script setup lang="ts">
import PageHeader from '@/components/ui/PageHeader.vue'
/**
 * 图库（`/figures`）。
 *
 * ★★ 为什么课程选择器放在**页面顶部**而不是塞进筛选条：
 *   底图的 `course_id` 是**必填**的（一张图属于哪门课是它的一等属性），
 *   上传时也要用它。放在筛选条里会让人以为「不选就搜全部」——
 *   实际是不选就搜不到任何东西（多课程时）。
 *
 * ★★ 「底图」与「图族」做成同一页的两个 Tab，而不是两个路由：
 *   族是底图的一种组织方式（1 正 3 错的成组出题），两者的动线是
 *   「先找图 → 发现这几张能互为选项 → 建族」。跳到另一个页面去建族，
 *   老师会丢掉刚才那几张图的上下文。
 */
import { onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'

import { listCourses } from '@/api/knowledge'
import type { Course } from '@/api/knowledge'
import type { FigureAsset } from '@/api/figure'
import type { UploadedAsset } from '@/api/media'
import FigureAssetPanel from '@/components/figure/FigureAssetPanel.vue'
import FigureEditDrawer from '@/components/figure/FigureEditDrawer.vue'
import FigureFamilyPanel from '@/components/figure/FigureFamilyPanel.vue'

const courses = ref<Course[]>([])
const courseId = ref<number | undefined>(undefined)
const tab = ref<'assets' | 'families'>('assets')

const panel = ref<InstanceType<typeof FigureAssetPanel> | null>(null)

const drawerOpen = ref(false)
const editAssetId = ref<number | null>(null)
/** 当前打开的底图是否只读（别人创建的图） */
const editingReadonly = ref(false)
const uploads = ref<UploadedAsset[]>([])

onMounted(async () => {
  try {
    const res = await listCourses()
    courses.value = res.items
    if (!courseId.value && res.items.length) {
      courseId.value = res.items[0].id
    }
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '课程列表加载失败')
  }
})

/**
 * 打开底图抽屉。
 *
 * ★ 别人的图以**只读**打开（2026-12-04）：图库写权限只认创建者，
 *   直接给可编辑表单，老师填完点保存才吃到 403 —— 白干一遍。
 */
function openEdit(a: FigureAsset): void {
  editAssetId.value = a.id
  editingReadonly.value = a.can_edit === false
  uploads.value = []
  drawerOpen.value = true
}

function openCreate(assets: UploadedAsset[]): void {
  editAssetId.value = null
  editingReadonly.value = false
  uploads.value = assets
  drawerOpen.value = true
}

function reload(): void {
  void panel.value?.reload()
}
</script>

<template>
  <div class="fl">
    <PageHeader title="图库">
      <template #actions>
        <el-select
          v-model="courseId"
          placeholder="选择课程"
          style="width: 200px"
          filterable
        >
          <el-option
            v-for="c in courses"
            :key="c.id"
            :label="`${c.name}（${c.code}）`"
            :value="c.id"
          />
        </el-select>
      </template>
    </PageHeader>

    <el-tabs v-model="tab" class="fl__tabs">
      <el-tab-pane label="底图" name="assets">
        <FigureAssetPanel
          ref="panel"
          :course-id="courseId"
          @edit="openEdit"
          @uploaded="openCreate"
        />
      </el-tab-pane>
      <el-tab-pane label="图族" name="families" lazy>
        <FigureFamilyPanel :course-id="courseId" />
      </el-tab-pane>
    </el-tabs>

    <FigureEditDrawer
      v-model="drawerOpen"
      :asset-id="editAssetId"
      :uploads="uploads"
      :course-id="courseId"
      :readonly="editingReadonly"
      @saved="reload"
    />
  </div>
</template>

<style scoped>
.fl {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-4);
}

.fl__tabs :deep(.el-tabs__header) {
  margin-bottom: var(--zf-space-4);
}
</style>
