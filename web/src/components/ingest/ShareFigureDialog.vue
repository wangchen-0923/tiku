<script setup lang="ts">
/**
 * 一图多配（第十轮第 5 项）。
 *
 * 高考/职教真题里「一张图服务连续几道题」是常态，卷面直接写「第 12-15 题图」。
 * 自动判据能处理图注写得规整的那部分（后端 `SHARED_CAPTION`），
 * 而图注写歪了、压根没写、或者老师想把一张图补给另外几道题时，需要这里。
 *
 * ★ 为什么不复用「调整」里的多框：那个是「一张图裁成几张」，方向相反。
 * ★ 为什么逐题各存一条而不是共享一行：见 `shareFigure()` 的注释 ——
 *   共享一行时在 A 题删图会把 B 题的也删掉。
 */
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import * as I from '@/api/ingest'

const props = defineProps<{
  modelValue: boolean
  /** 来源题（这张图现在挂在哪道题上） */
  item: I.IngestItem
  /** 同批次的全部题 */
  items: I.IngestItem[]
  /** 来源图在这道题里的下标 */
  index: number
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  /** `item` 是刷新后的来源题；`touched` 是被改到的目标题 id（要逐一刷新） */
  (e: 'shared', payload: { item: I.IngestItem; touched: number[] }): void
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

const keyword = ref('')
const picked = ref<number[]>([])
const saving = ref(false)

const sourceFigure = computed(() => props.item.figures?.[props.index] ?? null)
const assetId = computed(() => sourceFigure.value?.asset_id ?? 0)
/** 后端判出来的共用区间（图注写「第 12-15 题图」时才有） */
const sharedSeq = computed<number[]>(() => sourceFigure.value?.shared_seq ?? [])

interface Row {
  id: number
  seq: number
  stem: string
  /** 不能选的原因；空串=可选 */
  blocked: string
  checked: boolean
}

/**
 * 每道题的可选状态。
 *
 * ★ 「已有这张图」必须**逐题现算**（`figures` 里的 asset_id），
 *   不能只看 `shared_item_ids`：那个是这张图记的清单，
 *   而老师可能是直接在 B 题上手工挂过同一张图。
 */
const rows = computed<Row[]>(() => {
  const out: Row[] = []
  for (const it of props.items) {
    if (it.id === props.item.id) continue
    const already = (it.figures ?? []).some(
      (f) => Number(f.asset_id) === Number(assetId.value))
    let blocked = ''
    if (it.question_id) blocked = '已入库'
    else if (it.status === 'DISCARDED') blocked = '已丢弃'
    else if (already) blocked = '已有这张图'
    out.push({
      id: it.id,
      seq: Number(it.seq ?? 0),
      stem: String(it.stem_text || '').replace(/\s+/g, ' ').slice(0, 46),
      blocked,
      checked: picked.value.includes(it.id),
    })
  }
  return out
})

const shown = computed(() => {
  const k = keyword.value.trim()
  if (!k) return rows.value
  return rows.value.filter(
    (r) => String(r.seq).includes(k) || r.stem.includes(k))
})

const selectable = computed(() => rows.value.filter((r) => !r.blocked))
const allPicked = computed(() => (
  selectable.value.length > 0
  && selectable.value.every((r) => picked.value.includes(r.id))
))

function toggle(id: number, on: boolean): void {
  if (on) {
    if (!picked.value.includes(id)) picked.value = [...picked.value, id]
  } else {
    picked.value = picked.value.filter((x) => x !== id)
  }
}

function pickAll(): void {
  if (allPicked.value) {
    picked.value = []
    return
  }
  picked.value = selectable.value.map((r) => r.id)
}

/**
 * 打开时给一个**有理由的**初始选择：图注写明了题号区间就按区间预选
 * （那是卷面印出来的事实），没有就留空让老师自己勾。
 * ★ 不按「相邻几题」猜 —— 猜错就是几张试卷静默多了张无关的图。
 */
function reset(): void {
  keyword.value = ''
  const span = sharedSeq.value
  if (span.length === 2) {
    const [a, b] = span
    picked.value = props.items
      .filter((it) => it.id !== props.item.id
        && Number(it.seq) >= a && Number(it.seq) <= b)
      .map((it) => it.id)
  } else {
    picked.value = []
  }
}

async function submit(): Promise<void> {
  const targets = picked.value
  if (!targets.length) {
    ElMessage.warning('先勾选要共用给哪几道题')
    return
  }
  saving.value = true
  try {
    const r = await I.shareFigure(props.item.id, props.index, targets)
    if (r.skipped.length) {
      const lines = r.skipped.map((s) => {
        const seq = props.items.find((x) => x.id === s.id)?.seq ?? s.id
        return `第 ${seq} 题：${I.SHARE_SKIP_LABELS[s.reason] ?? s.reason}`
      })
      ElMessage.warning(`有 ${r.skipped.length} 道没挂上 —— ${lines.join('；')}`)
    } else {
      ElMessage.success(`已共用给 ${r.shared.length} 道题`)
    }
    emit('shared', { item: r.item, touched: r.touched })
    visible.value = false
  } catch (e) {
    ElMessage.error(`共用失败：${(e as Error).message}`)
  } finally {
    saving.value = false
  }
}

watch(() => props.modelValue, (v) => {
  if (v) reset()
}, { immediate: true })
</script>

<template>
  <el-dialog v-model="visible" title="共用这张图片" width="640px"
    append-to-body destroy-on-close>
    <div class="sfd">
      <p class="sfd__tip">
        这张图会挂到勾选的每一道题上（同一份文件，每道题各自一条记录）：
        在某一题里删掉，不影响其他题。
      </p>
      <p v-if="sharedSeq.length === 2" class="sfd__hint">
        图注写的是「第 {{ sharedSeq[0] }}–{{ sharedSeq[1] }} 题图」，
        已按这个范围预选。可以改。
      </p>

      <div class="sfd__bar">
        <el-input v-model="keyword" size="small" clearable
          placeholder="按题号或题干筛选" style="max-width: 240px" />
        <span class="sfd__count">
          已选 {{ picked.length }} 道 · 可选 {{ selectable.length }} 道
        </span>
        <el-button size="small" text type="primary" @click="pickAll">
          {{ allPicked ? '全不选' : '全选可用的' }}
        </el-button>
      </div>

      <ul class="sfd__list">
        <li v-for="r in shown" :key="r.id" class="sfd__row"
          :class="{ 'is-blocked': Boolean(r.blocked) }">
          <el-checkbox :model-value="r.checked" :disabled="Boolean(r.blocked)"
            @update:model-value="(v: string | number | boolean) => toggle(r.id, Boolean(v))">
            <span class="sfd__seq">第 {{ r.seq }} 题</span>
            <span class="sfd__stem">{{ r.stem || '（无题干）' }}</span>
          </el-checkbox>
          <el-tag v-if="r.blocked" size="small" type="info" effect="plain">
            {{ r.blocked }}
          </el-tag>
        </li>
        <li v-if="!shown.length" class="sfd__empty">没有匹配的题</li>
      </ul>
    </div>

    <template #footer>
      <el-button @click="visible = false">取消</el-button>
      <el-button type="primary" :loading="saving" @click="submit">
        共用给这 {{ picked.length }} 道题
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.sfd { display: flex; flex-direction: column; gap: var(--zf-space-2); }
.sfd__tip {
  margin: 0;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  line-height: 1.6;
}
.sfd__hint {
  margin: 0;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}
.sfd__bar { display: flex; align-items: center; gap: var(--zf-space-2); }
.sfd__count {
  margin-left: auto;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}
.sfd__list {
  list-style: none;
  margin: 0;
  padding: 0;
  max-height: 380px;
  overflow: auto;
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-sm);
}
.sfd__row {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  padding: 4px var(--zf-space-2);
  border-bottom: 1px solid var(--zf-border-subtle);
}
.sfd__row:last-child { border-bottom: none; }
.sfd__row:hover { background: var(--zf-bg-hover); }
.sfd__row .el-checkbox { flex: 1; min-width: 0; }
.sfd__row.is-blocked { opacity: 0.6; }
.sfd__seq {
  display: inline-block;
  min-width: 56px;
  font-family: var(--zf-font-mono);
  color: var(--zf-text-secondary);
}
.sfd__stem { color: var(--zf-text-primary); }
.sfd__empty {
  padding: var(--zf-space-4);
  text-align: center;
  color: var(--zf-text-tertiary);
  font-size: var(--zf-text-sm);
}
</style>
