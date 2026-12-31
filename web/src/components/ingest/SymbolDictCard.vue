/**
 * 行内符号标记（P5 + E 组）：标注一次，全批复用，并直接写进本批题干。
 *
 * ★★ 解决的是「**看不见的缺字**」（批次 2688 实测）：
 *   φ / ≤ / ▽ 这类符号是卷面上的**内嵌位图**，既不在 PDF 文本层里，
 *   OCR 也认不出（15 张里 13 张空、2 张猜成 `1` / `m`）。于是题干读起来
 *   是「32H8」而不是「φ32H8」，而**没有任何一处报错** —— 老师看到的是一道
 *   语法通顺、数值对不上的题。
 *
 * ★ 为什么是「一组一个输入框」而不是「逐个符号填」：
 *   键是位图字节的 sha1，同一张卷子里同一个 φ 出现 15 次都是**同一个键**，
 *   下一份卷子还会再命中。标一次就够，这是这个入口存在的全部意义。
 *
 * ★★ E 组（2026-11-03）语义变化：以前标注只写字典 + 回填页表，本批题干
 *   要重新导入才补字。现在切题阶段把每个符号的插入点落到
 *   `source_ref.symbol_slots`（字段 + 字符偏移 + 左右锚文本），后端按定位
 *   **直接改写对应那一处**，不用重新导入；锚对不上则一个字不改并报
 *   `stale_slots`。存量老批次没有定位信息，后端仍回 `legacy_batch=1`，
 *   界面如实显示「需重新导入」，不许说成「已补好」。
 *
 * ★ 条件显示由后端 `has_pending` 决定，前端不拿题干文本现猜：
 *   现猜会每次渲染结果不一致，也会误报。无待标记符号时整块**不渲染**
 *   （DOM 里没有按钮，不是 disabled）。
 */
<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

import { annotateSymbol, listSymbols } from '@/api/ingest'
import type { SymbolGroup } from '@/api/ingest'

const props = defineProps<{ batchId: number | null }>()
/** 题干被改写后通知父级重拉详情，否则界面还显示旧文本 */
const emit = defineEmits<{ (e: 'applied'): void }>()

const groups = ref<SymbolGroup[]>([])
const draft = ref<Record<string, string>>({})
const busy = ref('')
const error = ref('')
const notice = ref('')
const open = ref(false)
/** ★ 后端唯一事实源：本批是否还有需要标记的符号 */
const hasPending = ref(false)

const total = computed(() =>
  groups.value.reduce((n, g) => n + (g.count || 0), 0))

function pagesOf(g: SymbolGroup): string {
  const set = new Set((g.occurrences ?? []).map((o) => o.page))
  return [...set].sort((a, b) => a - b).join('、')
}

async function load(): Promise<void> {
  error.value = ''
  notice.value = ''
  groups.value = []
  draft.value = {}
  hasPending.value = false
  if (!props.batchId) return
  try {
    const res = await listSymbols(props.batchId)
    groups.value = res.items ?? []
    hasPending.value = res.has_pending
    for (const g of groups.value) {
      if (g.text) draft.value[g.key] = g.text
    }
  } catch (e) {
    // ★ 不静默：读不到就说读不到。整块消失会让老师以为「这卷没有符号」，
    //   而「没有」和「没读到」在这一屏长得一模一样。
    error.value = e instanceof Error ? e.message : '读不到符号列表'
  }
}

async function save(g: SymbolGroup): Promise<void> {
  const text = (draft.value[g.key] ?? '').trim()
  if (!text || !props.batchId) return
  busy.value = g.key
  try {
    const res = await annotateSymbol(props.batchId, { key: g.key, text })
    // ★ 标注会直接改写题干 → 通知父级重拉详情，不许界面留旧文本
    emit('applied')
    if (res.stale_slots > 0) {
      notice.value = `有 ${res.stale_slots} 处位置在切题后被改动过，`
        + '一个字都没有写，请核对题干后重新标记。'
    } else if (res.legacy_batch) {
      notice.value = '这是标注功能上线前导入的批次，没有符号定位；'
        + '已写进字典，重新导入一次才会把字补进题干。'
    } else if (res.applied_slots > 0) {
      notice.value = `已直接补进 ${res.applied_items} 道题的题干`
        + `（共 ${res.applied_slots} 处），并写入本机构符号字典。`
    } else {
      notice.value = '已写进本机构的符号字典，下次导入自动套用。'
    }
    g.text = res.text
    g.annotated = true
    g.stale = res.needs_reimport
    // ★ 不在这里重拉：全部标完时 `has_pending` 会变 false，整块（含弹窗）
    //   立刻消失，老师连结果提示都看不到。等弹窗关闭时再重拉（见下）。
    ElMessage.success(`「${text}」已标记`)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '标记失败')
  } finally {
    busy.value = ''
  }
}

watch(() => props.batchId, load, { immediate: true })
/** 关闭弹窗时让后端重算 has_pending：全标完 → 入口从 DOM 消失 */
watch(open, (v) => { if (!v) void load() })
</script>

<template>
  <div v-if="hasPending" class="sym__entry">
    <el-button size="small" @click="open = true">符号标记</el-button>

    <el-dialog v-model="open" title="符号标记" width="560px" append-to-body>
      <div v-if="error" class="sym__err">{{ error }}</div>
      <div v-else-if="groups.length" class="sym">
        <div class="sym__head">
          <span class="sym__title">符号</span>
          <span class="sym__hint">
            卷面上有 {{ total }} 处符号是<b>图片</b>（不在文字里，题干因此缺字）。
            标一次写法，同一种符号全批复用，并直接写进本批题干。
          </span>
        </div>

        <ul class="sym__list">
          <li v-for="g in groups" :key="g.key" class="sym__row">
            <span class="sym__count">{{ g.count }} 处</span>
            <span class="sym__pages" :title="`指纹 ${g.key}`">
              第 {{ pagesOf(g) }} 页
            </span>
            <el-input
              v-model="draft[g.key]"
              size="small"
              maxlength="32"
              placeholder="如 φ"
              class="sym__input"
            />
            <el-button
              size="small"
              :loading="busy === g.key"
              :disabled="!(draft[g.key] ?? '').trim()"
              @click="save(g)"
            >
              标记并写入
            </el-button>
            <el-tag
              v-if="g.annotated && !g.stale"
              size="small"
              type="success"
              effect="plain"
            >
              已补进题干
            </el-tag>
            <el-tag
              v-else-if="g.annotated && g.stale"
              size="small"
              type="warning"
              effect="plain"
            >
              需重新导入
            </el-tag>
          </li>
        </ul>

        <p v-if="notice" class="sym__notice">{{ notice }}</p>
      </div>
    </el-dialog>
  </div>
</template>

<style scoped>
.sym__entry { display: inline-flex; }
.sym {
  padding: 8px 10px;
  border: 1px solid var(--zf-border, #e4e7ed);
  border-radius: 6px;
  background: var(--zf-bg-subtle, #fafbfc);
}
.sym__head {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin-bottom: 6px;
}
.sym__title {
  font-weight: 600;
  font-size: 13px;
}
.sym__hint {
  font-size: 12px;
  color: var(--zf-text-tertiary, #909399);
}
.sym__list {
  margin: 0;
  padding: 0;
  list-style: none;
}
.sym__row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 4px 0;
}
.sym__count {
  min-width: 52px;
  font-variant-numeric: tabular-nums;
  font-size: 12px;
  color: var(--zf-text-primary, #303133);
}
.sym__pages {
  min-width: 96px;
  font-size: 12px;
  color: var(--zf-text-tertiary, #909399);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.sym__input {
  width: 96px;
}
.sym__notice {
  margin: 6px 0 0;
  font-size: 12px;
  color: #b7791f;
}
.sym__err {
  font-size: 12px;
  color: #c45656;
}
</style>
