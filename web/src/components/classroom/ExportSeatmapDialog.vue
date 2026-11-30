<script setup lang="ts">
/**
 * 导出座位表。
 *
 * ★★ **版式与格式必须分开**：
 *      版式 = 讲台版（只印姓名）/ 考场版（含学号座号）
 *      格式 = PDF（贴墙上的图）/ CSV（数据表）
 *    第一版把「CSV」塞进版式三选一，等于问「CSV 要横版还是竖版」。
 *    分开之后两者正交，`style` 在两种格式下都真的有用（CSV 也有两套列）。
 *
 * ★★ **「打印空位」默认勾选**：不印空位，贴到讲台上整排会左移，
 *    座位全错 —— 而且错得整整齐齐，没人会怀疑。
 *
 * ★ 预览缩略图不是装饰：它要能看出「后排是空的」。
 *   已排＝实线浅蓝，空位＝虚线白底，走廊 14px。
 */
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

import * as O from '@/api/org'
import { fetchBlob } from '@/api/http'

const props = defineProps<{
  modelValue: boolean
  classroomId: number
  classroomName: string
  layout: O.SeatLayout | null
  slots: O.SeatSlot[]
  occupant: Map<string, O.SeatPerson>
}>()

const emit = defineEmits<{ (e: 'update:modelValue', v: boolean): void }>()

const style = ref<'podium' | 'exam'>('podium')
const format = ref<'pdf' | 'csv'>('pdf')
const blank = ref(true)
const busy = ref(false)

watch(() => props.modelValue, (open) => {
  if (open) busy.value = false
})

const aisles = computed(() => (props.layout?.groups ?? 1) - 1)
const columns = computed(() => props.slots.filter((s) => s.kind === 'GRID'))
const sideSlots = computed(() => props.slots.filter((s) => s.kind === 'SIDE'))

/** 网格缩略：按 `row → group → index` 铺（与后端渲染顺序一致）。 */
const gridRows = computed(() => {
  const l = props.layout
  if (!l) return [] as O.SeatSlot[][]
  const out: O.SeatSlot[][] = []
  for (let r = 1; r <= l.rows; r += 1) {
    out.push(columns.value.filter((s) => s.row === r))
  }
  return out
})

function filename(): string {
  const d = new Date()
  const stamp = `${d.getFullYear()}${String(d.getMonth() + 1).padStart(2, '0')}${String(d.getDate()).padStart(2, '0')}`
  const safe = props.classroomName.replace(/[/\\:*?"<>|]/g, '_')
  return `${safe}-座位表-${stamp}.${format.value}`
}

async function download(): Promise<void> {
  busy.value = true
  try {
    const blob = await fetchBlob(O.SEATMAP_EXPORT_PATH(props.classroomId), {
      query: {
        format: format.value,
        style: style.value,
        blank: blank.value ? 1 : 0,
      },
    })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = filename()
    a.click()
    // ★ 必须回收，否则 blob 常驻内存
    URL.revokeObjectURL(url)
    ElMessage.success(`已导出 ${filename()}`)
    emit('update:modelValue', false)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '导出失败')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    title="导出座位表"
    width="620px"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <div class="ex">
      <div class="ex__body">
        <div class="ex__label">版式</div>
        <el-radio-group v-model="style" size="small">
          <el-radio-button label="podium">讲台版 · 只印姓名</el-radio-button>
          <el-radio-button label="exam">考场版 · 含学号座号</el-radio-button>
        </el-radio-group>

        <div class="ex__label">格式</div>
        <el-radio-group v-model="format" size="small">
          <el-radio-button label="pdf">PDF</el-radio-button>
          <el-radio-button label="csv">CSV</el-radio-button>
        </el-radio-group>

        <div class="ex__chips">
          <span class="ex__chip">A4 横向</span>
          <span class="ex__chip">讲台在上</span>
          <el-checkbox v-model="blank" size="small">
            打印空位（不印的话贴讲台会整排左移）
          </el-checkbox>
        </div>

        <div class="ex__name zf-dim">
          文件名：{{ filename() }}
        </div>
      </div>

      <!-- ══ 缩略预览 ══ -->
      <div class="ex__prev">
        <div class="ex__prev-stage">讲 台</div>
        <div
          class="ex__prev-grid"
          :style="{ gap: '14px',
                    gridTemplateColumns: `repeat(${layout?.groups ?? 1}, 1fr)` }"
        >
          <template v-for="(row, ri) in gridRows" :key="ri">
            <div
              v-for="slot in row" :key="slot.key"
              class="ex__prev-cell"
              :class="{ 'ex__prev-cell--empty': !occupant.has(slot.key) }"
            >
              {{ occupant.get(slot.key)?.display_name ?? '' }}
            </div>
          </template>
        </div>
        <div v-if="sideSlots.length" class="ex__prev-side zf-dim">
          讲台两侧 {{ sideSlots.length }} 座
        </div>
        <div v-if="aisles > 0" class="ex__prev-note zf-dim">
          {{ aisles }} 条走廊 · {{ columns.length }} 个网格座
        </div>
      </div>
    </div>

    <template #footer>
      <el-button @click="emit('update:modelValue', false)">取消</el-button>
      <el-button type="primary" :loading="busy" @click="download">
        导出
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.ex { display: grid; grid-template-columns: 1fr 240px; gap: var(--zf-space-5); }

.ex__body { display: flex; flex-direction: column; gap: var(--zf-space-2); }
.ex__label { font-size: var(--zf-text-sm); color: var(--zf-text-secondary); }
.ex__chips {
  display: flex; align-items: center; gap: var(--zf-space-2);
  flex-wrap: wrap; margin-top: var(--zf-space-1);
}
.ex__chip {
  padding: 1px var(--zf-space-2);
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  background: var(--zf-bg-subtle);
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-xs);
}
.ex__name { font-size: var(--zf-text-xs); margin-top: var(--zf-space-2); }

.ex__prev {
  padding: var(--zf-space-3);
  background: var(--zf-bg-subtle);
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-md);
}
.ex__prev-stage {
  margin: 0 auto var(--zf-space-2);
  width: 60%;
  padding: 2px 0;
  text-align: center;
  font-size: 10px;
  color: var(--zf-text-tertiary);
  border: 1px dashed var(--zf-border-strong);
  border-radius: 2px;
}
.ex__prev-grid { display: grid; }
.ex__prev-cell {
  height: 18px;
  margin-bottom: 4px;
  font-size: 9px;
  line-height: 18px;
  text-align: center;
  color: var(--zf-brand-deep);
  background: rgba(77, 107, 254, 0.16);
  border: 1px solid rgba(77, 107, 254, 0.4);
  border-radius: 2px;
  overflow: hidden;
}
/* 空位必须与已排座**看得出区别**，否则预览等于没画 */
.ex__prev-cell--empty {
  background: #fff;
  border: 1px dashed rgba(17, 24, 39, 0.3);
}
.ex__prev-side, .ex__prev-note {
  font-size: var(--zf-text-xs);
  text-align: center;
  margin-top: var(--zf-space-1);
}
</style>
