<script setup lang="ts">
/**
 * 图库 · 底图网格（含筛选与上传）。
 *
 * ★★ 一个刻意的取舍：**卡片上不显示「形体未标注」这类缺口提示**。
 *   形体只有 F3（成组出的选项图题）才需要，而 F3 是少数用法。
 *   把它挂在每张卡上，一屏 24 张就多 24 个黄色小字，老师会先去研究
 *   「这什么毛病」而不是找图。缺口提示留在族编辑器里说（那里才真的害事）。
 *
 * ★ 上传后**不在这里建记录**，而是把资源交给父级打开抽屉填元数据。
 *   「上传完就是一张可用的图」是错的：图型、视图、复杂度一个都没填，
 *   这种图进了库只会变成「有 30 张图但一道题都挑不出来」。
 */
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

import * as F from '@/api/figure'
import type { FigureAsset } from '@/api/figure'
import { ApiError } from '@/api/http'
import { uploadFigure } from '@/api/media'
import type { UploadedAsset } from '@/api/media'
import FigureImage from '@/components/FigureImage.vue'
import {
  COMPLEXITY_LABEL,
  FIGURE_STATUS_LABEL,
  FIGURE_TYPE_LABEL,
  FIGURE_TYPE_OPTIONS,
  VIEW_KIND_LABEL,
  VIEW_KIND_OPTIONS,
} from '@/constants/figure'

const props = defineProps<{ courseId: number | undefined }>()
const emit = defineEmits<{
  (e: 'edit', asset: FigureAsset): void
  (e: 'uploaded', assets: UploadedAsset[]): void
}>()

const PAGE_SIZE = 24

const rows = ref<FigureAsset[]>([])
const total = ref(0)
const page = ref(1)
const loading = ref(false)
const error = ref('')

const keyword = ref('')
const figureType = ref('')
const viewKind = ref('')
/** ★ 默认**只看启用**：草稿是「传了还没打标」的半成品，混在列表里会让人以为题库脏 */
const onlyUsable = ref(true)
/**
 * 上传人筛选（2026-12-04）。
 *
 * ★★ 默认「全部人」而不是「我」：图库的**读**是机构内共享的
 *   （借用同事画好的图是主要用法），默认收窄到自己会让库里突然只剩几张。
 *   这与题库「默认只看自己」的差别是有意的 —— 题库是私有资产，
 *   图库是共享素材；两者共同的底线是**列表必须看得出这张是谁的**。
 *
 * ★ `undefined` = 全部；`0` = 未标注归属（历史图）。不要用 `null`：
 *   el-select 的 clearable 会把它清成 `undefined`，两套空值会漏同步。
 */
const ownerId = ref<number | undefined>(undefined)
const creators = ref<F.FigureCreator[]>([])
const uploading = ref(false)

const fileInput = ref<HTMLInputElement | null>(null)

function errMsg(e: unknown): string {
  if (e instanceof ApiError) return e.message
  return e instanceof Error ? e.message : '请求失败'
}

async function load(): Promise<void> {
  if (!props.courseId) {
    rows.value = []
    total.value = 0
    return
  }
  loading.value = true
  error.value = ''
  try {
    const res = await F.listFigures({
      course_id: props.courseId,
      q: keyword.value.trim() || undefined,
      figure_type: figureType.value || undefined,
      view_kind: viewKind.value || undefined,
      owner_id: ownerId.value,
      all: onlyUsable.value ? undefined : 1,
      page: page.value,
      page_size: PAGE_SIZE,
    })
    rows.value = res.items
    total.value = res.total
  } catch (e) {
    error.value = errMsg(e)
  } finally {
    loading.value = false
  }
}

/**
 * 拉「上传人」下拉的选项。
 *
 * ★ 与列表同时机（课程/可用态变化时）刷新：计数口径里包含课程与可用态，
 *   只拉一次会让「勾了只看可用」之后下拉的数字对不上列表。
 * ★ 失败不弹错、只留空下拉：筛选项拉不到不该把整页变成错误页，
 *   列表本身还是能用的。
 */
async function loadCreators(): Promise<void> {
  if (!props.courseId) {
    creators.value = []
    return
  }
  try {
    const res = await F.listFigureCreators({
      course_id: props.courseId,
      all: onlyUsable.value ? undefined : 1,
    })
    creators.value = res.items
    // ★ 当前选中的那位已经一张图都没有了（刚被删/改了状态）时要把筛选清掉，
    //   否则列表显示空、下拉里也找不到这个人，老师会以为图全没了。
    if (
      ownerId.value !== undefined
      && ownerId.value !== 0
      && !res.items.some((c) => c.id === ownerId.value)
    ) {
      ownerId.value = undefined
    }
  } catch {
    creators.value = []
  }
}

function creatorLabel(c: F.FigureCreator): string {
  const who = c.id === 0 ? '未标注归属' : (c.is_me ? `我（${c.name}）` : c.name)
  return `${who} · ${c.count}`
}

/**
 * 上传人变化。
 *
 * ★ 清空时 el-select 在不同版本里可能给 `''`、`null` 或 `undefined`。
 *   只把 `undefined` 当「全部」，另外两种会让接口收到 `?owner_id=`（空串），
 *   而 `hasFilters` 又会一直显示「清除筛选」—— 界面上看不出任何区别，
 *   只是筛选条永远清不干净。所以在这里统一收回 `undefined`。
 */
function onOwnerChange(v: unknown): void {
  if (v === '' || v === null) ownerId.value = undefined
  applyFilters()
}

watch(() => props.courseId, () => {
  page.value = 1
  void load()
  void loadCreators()
}, { immediate: true })

/** 筛选项变了回第一页 —— 否则「第 3 页 + 新条件只有 1 页」会显示空列表。 */
function applyFilters(): void {
  page.value = 1
  void load()
  // ★ 可用态参与计数口径（下拉里的张数），必须跟列表一起刷新。
  void loadCreators()
}

function clearFilters(): void {
  keyword.value = ''
  figureType.value = ''
  viewKind.value = ''
  ownerId.value = undefined
  onlyUsable.value = true
  applyFilters()
}

const hasFilters = computed(
  () =>
    Boolean(
      keyword.value
      || figureType.value
      || viewKind.value
      || ownerId.value !== undefined,
    )
    || !onlyUsable.value,
)

function pickFiles(): void {
  fileInput.value?.click()
}

async function onFiles(ev: Event): Promise<void> {
  const input = ev.target as HTMLInputElement
  const files = Array.from(input.files ?? [])
  input.value = '' // ★ 先清空：同一个文件再选一次也要能触发 change
  if (!files.length) return

  uploading.value = true
  const ok: UploadedAsset[] = []
  for (const file of files) {
    try {
      ok.push(await uploadFigure(file))
    } catch (e) {
      // ★ 逐个报错并继续：一次选 5 张、第 2 张格式不对就不传后面 3 张，
      //   老师得重选一遍，且不知道是哪张坏了。
      ElMessage.error(`「${file.name}」上传失败：${errMsg(e)}`)
    }
  }
  uploading.value = false
  if (ok.length) {
    // ★ 一次性把所有成功的交给父级，由抽屉**逐张**确认。
    //   逐个 `emit` 会让抽屉反复重置，最后只剩最后一张的表单 ——
    //   老师以为「传了 5 张」，实际只入库了 1 张。
    emit('uploaded', ok)
  }
}

function metaLine(a: FigureAsset): string {
  return [
    FIGURE_TYPE_LABEL[a.figure_type] ?? a.figure_type,
    a.view_kind ? (VIEW_KIND_LABEL[a.view_kind] ?? a.view_kind) : '',
    COMPLEXITY_LABEL[a.complexity] ?? '',
    a.question_count > 0 ? `用于 ${a.question_count} 题` : '',
  ]
    .filter(Boolean)
    .join(' · ')
}

// ★ 抽屉保存/删除后让列表跟上。用 `defineExpose` 而不是给 `key` 加随机值：
//   后者会重建整个网格，滚动位置与已加载的图片全部丢掉。
defineExpose({ reload: load })
</script>

<template>
  <div class="fp">
    <!-- ══════════ 筛选条 ══════════ -->
    <div class="fp__bar">
      <el-input
        v-model="keyword"
        placeholder="搜图名"
        clearable
        class="fp__search"
        @keyup.enter="applyFilters"
        @clear="applyFilters"
      />
      <el-select
        v-model="figureType"
        placeholder="图形类型"
        clearable
        class="fp__sel"
        @change="applyFilters"
      >
        <el-option
          v-for="o in FIGURE_TYPE_OPTIONS"
          :key="o.value"
          :label="o.label"
          :value="o.value"
        />
      </el-select>
      <el-select
        v-model="viewKind"
        placeholder="视图"
        clearable
        class="fp__sel fp__sel--sm"
        @change="applyFilters"
      >
        <el-option
          v-for="o in VIEW_KIND_OPTIONS"
          :key="o.value"
          :label="o.label"
          :value="o.value"
        />
      </el-select>
      <!-- 上传人（2026-12-04）：本校所有图混排时唯一能把「谁的」分开的入口。
           值为 0 的那一项是历史图（迁移前上传、没有归属人）。 -->
      <el-select
        v-model="ownerId"
        placeholder="上传人"
        clearable
        class="fp__sel fp__sel--who"
        @change="onOwnerChange"
      >
        <el-option
          v-for="c in creators"
          :key="c.id"
          :label="creatorLabel(c)"
          :value="c.id"
        />
      </el-select>
      <el-checkbox v-model="onlyUsable" @change="applyFilters">
        只看可用
      </el-checkbox>
      <el-button v-if="hasFilters" text @click="clearFilters">清除筛选</el-button>

      <div class="fp__spacer" />
      <el-button type="primary" :loading="uploading" @click="pickFiles">
        上传图片
      </el-button>
      <input
        ref="fileInput"
        type="file"
        accept="image/png,image/jpeg,image/webp,image/gif,image/bmp"
        multiple
        hidden
        @change="onFiles"
      />
    </div>

    <el-alert
      v-if="error"
      type="error"
      :closable="false"
      show-icon
      :title="error"
      class="fp__alert"
    />

    <!-- ══════════ 网格 ══════════ -->
    <div v-loading="loading" class="fp__body">
      <div v-if="rows.length" class="fp__grid">
        <article
          v-for="a in rows"
          :key="a.id"
          class="fcard"
          role="button"
          tabindex="0"
          @click="emit('edit', a)"
          @keyup.enter="emit('edit', a)"
          @keyup.space.prevent="emit('edit', a)"
        >
          <div class="fcard__pic">
            <FigureImage
              :asset-id="a.asset_id"
              :width="a.width"
              :height="a.height"
              :alt="a.title"
            />
            <span v-if="a.status !== 'ACTIVE'" class="fcard__badge">
              {{ FIGURE_STATUS_LABEL[a.status] }}
            </span>
          </div>
          <div class="fcard__body">
            <div class="fcard__title" :title="a.title">
              {{ a.title }}
              <!-- ★ 别人的图：先在卡片上说明，别等老师点进去才发现改不了 -->
              <span v-if="a.can_edit === false" class="fcard__ro">只读</span>
            </div>
            <div class="fcard__meta">{{ metaLine(a) }}</div>
            <!-- 上传人：别人的图才显示 —— 自己的图写「我」是噪音，
                 而别人的图不写名字，老师就不知道该找谁改。 -->
            <div v-if="a.can_edit === false" class="fcard__who">
              {{ a.created_by_name || '未标注归属' }}
            </div>
            <div v-if="a.family_name" class="fcard__family">
              {{ a.family_name }}
              <span class="zf-dim">· 族内 {{ a.family_role === 'CORRECT' ? '正确' : a.family_role === 'DISTRACTOR' ? '干扰' : '无关' }}</span>
            </div>
            <div v-if="a.tags.length" class="fcard__tags">
              <span v-for="t in a.tags.slice(0, 3)" :key="t" class="fcard__tag">{{ t }}</span>
              <span v-if="a.tags.length > 3" class="fcard__tag">+{{ a.tags.length - 3 }}</span>
            </div>
          </div>
        </article>
      </div>

      <div v-else-if="!loading" class="fp__empty">
        <p>{{ hasFilters ? '没有符合条件的图片' : '这个课程下还没有图片' }}</p>
        <el-button v-if="!hasFilters" @click="pickFiles">上传第一张</el-button>
        <el-button v-else text @click="clearFilters">清除筛选</el-button>
      </div>
    </div>

    <div v-if="total > PAGE_SIZE" class="fp__pager">
      <el-pagination
        v-model:current-page="page"
        :page-size="PAGE_SIZE"
        :total="total"
        layout="prev, pager, next"
        background
        @current-change="load"
      />
    </div>
  </div>
</template>

<style scoped>
.fp {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-4);
}

.fp__bar {
  display: flex;
  flex-wrap: wrap;
  gap: var(--zf-space-2);
  align-items: center;
}

.fp__search {
  width: 220px;
}

.fp__sel {
  width: 140px;
}

.fp__sel--sm {
  width: 104px;
}

.fp__sel--who {
  width: 168px;
}

.fp__spacer {
  flex: 1;
}

.fp__alert {
  margin-bottom: 0;
}

.fp__body {
  min-height: 160px;
}

.fp__grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(184px, 1fr));
  gap: var(--zf-space-3);
}

.fcard {
  display: flex;
  flex-direction: column;
  padding: var(--zf-space-2);
  cursor: pointer;
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-lg);
  transition: border-color 0.15s, box-shadow 0.15s;
}

.fcard:hover {
  border-color: var(--zf-brand-border);
  box-shadow: var(--zf-shadow-sm);
}

.fcard:focus-visible {
  outline: 2px solid var(--zf-brand);
  outline-offset: 1px;
}

.fcard__pic {
  position: relative;
}

.fcard__badge {
  position: absolute;
  top: var(--zf-space-1);
  left: var(--zf-space-1);
  padding: 0 6px;
  font-size: 11px;
  line-height: 18px;
  color: var(--zf-warning);
  background: var(--zf-warning-bg);
  border-radius: var(--zf-radius-xs);
}

.fcard__body {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: var(--zf-space-2) 2px 0;
  min-width: 0;
}

.fcard__title {
  overflow: hidden;
  font-size: 13px;
  font-weight: 500;
  color: var(--zf-text-primary);
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 只读标记：跟着标题走，不抢标题的宽度 —— 超出仍以省略号收尾 */
.fcard__ro {
  margin-left: 6px;
  padding: 0 5px;
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-xs);
  color: var(--zf-text-tertiary);
  font-size: 10px;
  font-weight: 400;
  vertical-align: 1px;
}

.fcard__meta {
  font-size: 12px;
  color: var(--zf-text-tertiary);
}

.fcard__family {
  font-size: 12px;
  color: var(--zf-text-secondary);
}

/* 上传人：比正文弱一档 —— 它是「找谁改」的线索，不是主角 */
.fcard__who {
  overflow: hidden;
  font-size: 12px;
  color: var(--zf-text-tertiary);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.fcard__tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 2px;
}

.fcard__tag {
  padding: 0 5px;
  font-size: 11px;
  line-height: 16px;
  color: var(--zf-text-secondary);
  background: var(--zf-bg-hover);
  border-radius: var(--zf-radius-xs);
}

.fp__empty {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-3);
  align-items: center;
  padding: var(--zf-space-12) 0;
  color: var(--zf-text-tertiary);
}

.fp__pager {
  display: flex;
  justify-content: center;
  padding-top: var(--zf-space-2);
}
</style>
