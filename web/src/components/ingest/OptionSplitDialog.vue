<script setup lang="ts">
/**
 * 选项图组「一键分割」的结果确认弹窗（第七轮）。
 *
 * 老师报的问题：一张拼图里并排放着 A/B/C/D 四张图，界面上只能整张看，
 * 想拆开得去侧栏「调整」→ 手动框 4 次。现在配图卡上多一个按钮，
 * 点完直接把**切好的图**摆出来让他确认。
 *
 * ## 为什么是「先裁后确认」而不是「先确认后裁」
 *
 * 前端 canvas 自己切可以零写入，但要把 `blocks[].rect`（**页图 px**）
 * 换算成 asset 字节的像素坐标 —— 一旦两套尺度对不上，切出来的图会整体
 * 偏移，而且**不报错**（切到隔壁选项上，四张图看起来都"有内容"）。
 * 所以几何只走后端：`suggest` 给页图 px 的框，`crop` 用同一口径真裁。
 * 代价是取消时那几张 asset 留在存储里（`ref_count=0`，由既有清理策略处理），
 * 这与侧栏里「加了图又删掉」是同一代价，不是新增的。
 *
 * ## 三条不许省的东西
 *
 * 1. `label` 为 null 的块**不按顺序猜字母**：缺 B 的拼图按顺序排会把 C 挂到 B 上。
 *    没字母就按「本题还空着的位置」顺次填，并如实标出「按顺序」。
 * 2. 默认挂载点要**避开本题已占用的位置**：一个位置挂两张图，组卷时会
 *    随机挑一张当选项图 —— 表现是「选项图有时对有时错」。
 * 3. 取消不写库。`确认` 之前一个占位都不改。
 */
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

import * as I from '@/api/ingest'
import type { IngestItem } from '@/api/ingest'
import { getAssetBlob } from '@/api/paper'

const props = defineProps<{
  modelValue: boolean
  /** 要拆的那道题 */
  item: IngestItem
  /** 这张拼图在 `item.figures` 里的下标 */
  index: number
  batchId: number
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  /** 拆分完成，带上**后端返回的最新 item**（下标已重排，不许前端自己算） */
  (e: 'done', item: IngestItem): void
}>()

const MOUNT_POINTS = ['A', 'B', 'C', 'D', 'E', 'F', 'G', 'H']

interface Piece {
  asset_id: number
  url: string
  attach_point: string
  /** 后端给的字母；null = 这块旁边没找到字母 */
  label: string | null
  width: number
  height: number
  /** ★ 这块从页面的哪个框裁出来的（200dpi 页图 px）+ 第几页。
   *  不带它，挂上去的图**没有任何页内坐标**：下次点「调整」只能
   *  「已切到整页框选，请手动框住它」—— 而这块明明刚才是框住了的。 */
  page: number
  rect: number[]
}

const busy = ref(false)
const loading = ref(false)
const saving = ref(false)
const reason = ref('')
const pieces = ref<Piece[]>([])
/** 本次分割产生的 objectURL，关闭时统一 revoke */
const urls = ref<string[]>([])

const source = computed(() => {
  const f = props.item.figures?.[props.index]
  return f ?? null
})

/** 本题已占用的挂载点 —— 新拆出来的块必须避开它们 */
const usedPoints = computed(() => new Set(
  (props.item.figures ?? []).map((f) => String(f.attach_point || '')),
))

/** 本题还空着的位置，按 A→H 顺序 */
const freePoints = computed(() => MOUNT_POINTS.filter(
  (c) => !usedPoints.value.has(`OPTION_${c}`)))

function reset() {
  for (const u of urls.value) URL.revokeObjectURL(u)
  urls.value = []
  pieces.value = []
  reason.value = ''
  loading.value = false
  saving.value = false
}

/**
 * 打开就跑：建议框 → 真裁 → 取预览。
 *
 * ★ 不用 `fetch` 之后自己拼 blob：`getAssetBlob` 是唯一带 Authorization
 *   头取资源字节的实现，另写一份就会在某个位置漏掉 token（401）。
 */
async function run() {
  const fig = source.value
  if (!fig) {
    reason.value = '找不到这张素材'
    return
  }
  if (!fig.bbox_px || fig.bbox_px.length !== 4) {
    // ★ 没有页内坐标就不猜：按整页切会把页面上别的东西一起切进来
    reason.value = '这张素材没有页内坐标，无法自动分割，请用这张图上的「调整」手动框选'
    return
  }
  loading.value = true
  busy.value = true
  try {
    const s = await I.suggestMontage(props.batchId, {
      page: fig.page,
      rect: fig.bbox_px,
    })
    if (!s.is_montage || s.blocks.length < 2) {
      reason.value = s.reason || '没找到可切的分界'
      return
    }
    const c = await I.cropFiguresBatch(props.batchId, {
      page: fig.page,
      rects: s.blocks.map((b) => b.rect),
    })
    const free = [...freePoints.value]
    const next: Piece[] = []
    for (let i = 0; i < c.items.length; i += 1) {
      const it = c.items[i]
      // ★ 有字母用字母（那是唯一能证明「这块是 C」的证据）；
      //   没字母就从空位里顺次取，并在界面上标「按顺序」。
      const letter = s.blocks[i]?.label ?? free[i] ?? ''
      const point = letter && !usedPoints.value.has(`OPTION_${letter}`)
        ? `OPTION_${letter}`
        : (free[i] ? `OPTION_${free[i]}` : '')
      const blob = await getAssetBlob(it.asset_id)
      const url = URL.createObjectURL(blob)
      urls.value.push(url)
      next.push({
        asset_id: it.asset_id,
        url,
        attach_point: point,
        label: s.blocks[i]?.label ?? null,
        width: it.width,
        height: it.height,
        page: fig.page,
        rect: it.rect,
      })
    }
    pieces.value = next
    reason.value = s.reason
  } catch (e) {
    reason.value = `分割失败：${(e as Error).message}`
  } finally {
    loading.value = false
    busy.value = false
  }
}

watch(() => props.modelValue, (v) => {
  if (v) {
    reset()
    void run()
  } else {
    reset()
  }
}, { immediate: true })

const canCommit = computed(() => (
  pieces.value.length >= 2
  && pieces.value.every((p) => Boolean(p.attach_point))
  && new Set(pieces.value.map((p) => p.attach_point)).size === pieces.value.length
))

/**
 * 确认：先挂新的，再删原拼图。
 *
 * ★★ 顺序不能反：先删原图再挂，若挂失败就是「原图没了、新图没挂上」
 *   —— 这一题的选项图全丢，且 `updated_at` 看起来只是"改过一次"。
 *   先挂后删，最坏结果是图变多（老师看得见、删得掉）。
 */
async function commit() {
  saving.value = true
  try {
    const r = await I.attachItemFigures(props.item.id, {
      figures: pieces.value.map((p) => ({
        asset_id: p.asset_id,
        attach_point: p.attach_point,
        page: p.page,
        rect: p.rect,
      })),
      replace_index: null,
    })
    // 原拼图的下标按**后端返回的** item 重新定位，不用旧下标
    const figs = r.item.figures ?? []
    const pos = figs.findIndex(
      (f) => String(f.attach_point || '') === 'OPTIONS')
    let latest = r.item
    if (pos >= 0) {
      const d = await I.deleteFigure(props.item.id, pos)
      latest = d.item
    }
    ElMessage.success(`已拆成 ${pieces.value.length} 张`)
    emit('done', latest)
    emit('update:modelValue', false)
  } catch (e) {
    ElMessage.error(`分割失败：${(e as Error).message}`)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <el-dialog :model-value="modelValue" title="一键分割选项图"
    width="720px" append-to-body
    @update:model-value="emit('update:modelValue', $event)">
    <div v-loading="loading" class="osd">
      <p class="osd__src">
        原图：{{ source?.attach_point === 'OPTIONS' ? '选项图组' : '素材' }}
        <span v-if="source?.width">（{{ source.width }}×{{ source.height }}）</span>
      </p>

      <p v-if="reason && !pieces.length" class="osd__warn">{{ reason }}</p>

      <template v-if="pieces.length">
        <p class="osd__hint">
          切出 {{ pieces.length }} 张 · {{ reason }}
        </p>
        <div class="osd__grid">
          <div v-for="(p, i) in pieces" :key="p.asset_id" class="osd__card">
            <el-image :src="p.url" fit="contain" class="osd__img"
              :preview-src-list="pieces.map((x) => x.url)"
              :initial-index="i" preview-teleported hide-on-click-modal />
            <el-select v-model="p.attach_point" size="small"
              placeholder="挂到哪" style="width: 100%">
              <el-option v-for="c in MOUNT_POINTS" :key="c"
                :label="`选项 ${c}`" :value="`OPTION_${c}`" />
            </el-select>
            <span class="osd__tag">
              {{ p.label ? `卷面字母 ${p.label}` : '卷面没有字母，按空位顺次' }}
            </span>
          </div>
        </div>
        <p class="osd__hint">
          确认后会把这 {{ pieces.length }} 张挂到选项上，并把原来那张拼图从本题移除。
        </p>
      </template>
    </div>

    <template #footer>
      <el-button @click="emit('update:modelValue', false)">取消</el-button>
      <el-button type="primary" :disabled="!canCommit" :loading="saving"
        @click="commit">
        确认分割
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.osd { display: flex; flex-direction: column; gap: var(--zf-space-2); }
.osd__src { margin: 0; font-size: var(--zf-text-sm); color: var(--zf-text-secondary); }
.osd__hint { margin: 0; font-size: var(--zf-text-xs); color: var(--zf-text-secondary); }
.osd__warn {
  margin: 0;
  padding: var(--zf-space-2);
  border-radius: var(--zf-radius-sm);
  background: var(--zf-warning-bg);
  color: var(--zf-warning);
  font-size: var(--zf-text-sm);
}
.osd__grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: var(--zf-space-2);
}
.osd__card {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-1);
  padding: var(--zf-space-2);
  border: 1px dashed var(--zf-border);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-subtle);
}
.osd__img {
  width: 100%;
  height: 110px;
  background: #fff;
  border-radius: var(--zf-radius-sm);
  cursor: zoom-in;
}
.osd__tag { font-size: var(--zf-text-xs); color: var(--zf-text-tertiary); }
</style>
