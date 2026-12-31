<script setup lang="ts">
/**
 * 试卷预览画布（`P1-62b` / 契约 v3.2）。
 *
 * ★★ **只按排版 JSON 的毫米坐标画**，不估算行数、不分页、不算选项位置。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import type { LayoutBlock, PaperLayoutResult } from '@/api/paper'
import MathText from '@/components/MathText.vue'
import PaperFigure from './PaperFigure.vue'
import EmptyState from '@/components/ui/EmptyState.vue'

const props = defineProps<{
  layout: PaperLayoutResult | null
  zoomPercent: number | null
  imageUrls: Record<number, string>
  loading?: boolean
  twoPage?: boolean
}>()

const emit = defineEmits<{
  (e: 'update:currentPage', pageNo: number): void
}>()

const PT_TO_MM = 25.4 / 72
const viewport = ref<HTMLElement | null>(null)
const viewportW = ref(900)
let ro: ResizeObserver | null = null

onMounted(() => {
  ro = new ResizeObserver((entries) => {
    const w = entries[0]?.contentRect?.width
    if (w) viewportW.value = w
  })
  if (viewport.value) ro.observe(viewport.value)
})
onBeforeUnmount(() => ro?.disconnect())

const scale = computed(() => {
  const lay = props.layout
  if (!lay) return 1
  if (props.zoomPercent == null) {
    const availW = props.twoPage ? (viewportW.value - 48) / 2 : (viewportW.value - 32)
    return Math.max(availW / lay.page_width_mm, 0.35)
  }
  return (props.zoomPercent / 100) * (96 / 25.4)
})

const baseFont = computed(() => props.layout?.config.base_font_pt ?? 10.5)

function px(mm: number): string {
  return `${mm * scale.value}px`
}

function fontPx(pt: number): string {
  return `${pt * PT_TO_MM * scale.value}px`
}

function topOfBaseline(yMm: number, fontPt: number): string {
  return `${(yMm - fontPt * PT_TO_MM * 0.82) * scale.value}px`
}

function sectionLineH(b: LayoutBlock): number {
  return b.line_h_mm || (baseFont.value + 1.5) * 1.9 * PT_TO_MM
}

function stemLineH(b: LayoutBlock): number {
  return b.line_h_mm || baseFont.value * 1.5 * PT_TO_MM
}

function headerX(lay: PaperLayoutResult): number {
  return lay.header.x_mm ?? lay.margin_mm
}

function headerW(lay: PaperLayoutResult): number {
  return lay.header.width_mm ?? lay.usable_width_mm
}

function blockX(lay: PaperLayoutResult, b: LayoutBlock): number {
  return b.col_x_mm ?? lay.margin_mm
}

function blockW(lay: PaperLayoutResult, b: LayoutBlock): number {
  return b.col_width_mm ?? lay.usable_width_mm
}

// ══════════════════════════════════════════════════
//  滚动锚点 & 页码跳转
// ══════════════════════════════════════════════════

let anchor: { pageIndex: number; offset: number } | null = null

function updateCurrentPage(): void {
  const el = viewport.value
  if (!el) return
  const pages = Array.from(el.querySelectorAll<HTMLElement>('[data-page]'))
  if (!pages.length) return
  const mid = el.scrollTop + el.clientHeight * 0.25
  let cur = 1
  for (const p of pages) {
    if (p.offsetTop <= mid) cur = Number(p.dataset.page || 1)
  }
  emit('update:currentPage', cur)
}

function scrollToPage(pageNo: number): void {
  const el = viewport.value
  if (!el) return
  const target = el.querySelector<HTMLElement>(`[data-page="${pageNo}"]`)
  if (target) {
    el.scrollTop = Math.max(target.offsetTop - 12, 0)
    emit('update:currentPage', pageNo)
  }
}

defineExpose({ scrollToPage })

function captureAnchor(): void {
  const el = viewport.value
  if (!el) return
  const pages = Array.from(el.querySelectorAll<HTMLElement>('[data-page]'))
  if (!pages.length) return
  const top = el.scrollTop
  let pageIndex = 0
  let offset = 0
  for (let i = 0; i < pages.length; i += 1) {
    if (pages[i].offsetTop <= top) {
      pageIndex = i
      offset = top - pages[i].offsetTop
    }
  }
  anchor = { pageIndex, offset }
}

async function restoreAnchor(): Promise<void> {
  if (!anchor || !viewport.value) return
  const el = viewport.value
  const pages = Array.from(el.querySelectorAll<HTMLElement>('[data-page]'))
  const page = pages[Math.min(anchor.pageIndex, pages.length - 1)]
  if (!page) return
  el.scrollTop = page.offsetTop + anchor.offset
}

watch(() => props.layout, () => captureAnchor(), { flush: 'pre' })
watch(() => props.layout, async () => {
  await nextTick()
  await restoreAnchor()
  updateCurrentPage()
})
watch(scale, () => captureAnchor(), { flush: 'pre' })
watch(scale, async () => {
  await nextTick()
  await restoreAnchor()
})
</script>

<template>
  <div ref="viewport" v-loading="loading" class="pvc" @scroll.passive="updateCurrentPage">
    <div v-if="layout" class="pvc__stack" :class="{ 'pvc__stack--two': twoPage }">
      <div
        v-for="page in layout.pages" :key="page.page_no"
        class="pvc__page" :data-page="page.page_no"
        :style="{
          width: px(layout.page_width_mm),
          height: px(layout.page_height_mm),
        }"
      >
        <!-- ── 卷头（首页，传统左栏顶置） ── -->
        <template v-if="page.page_no === 1">
          <div
            v-for="(line, i) in (layout.header.title.lines || [])"
            :key="`t${i}`" class="pvc__title"
            :style="{
              left: px(headerX(layout)),
              width: px(headerW(layout)),
              top: topOfBaseline(layout.header.title.y_mm
                + i * layout.header.title.line_h_mm,
                layout.header.title.font_pt),
              fontSize: fontPx(layout.header.title.font_pt),
            }"
          >
            <MathText mode="text" :source="line" />
          </div>
          <div
            v-if="layout.header.subtitle.text"
            class="pvc__subtitle"
            :style="{
              left: px(headerX(layout)),
              width: px(headerW(layout)),
              top: topOfBaseline(layout.header.subtitle.y_mm,
                layout.header.subtitle.font_pt),
              fontSize: fontPx(layout.header.subtitle.font_pt),
            }"
          >
            {{ layout.header.subtitle.text }}
          </div>

          <!-- ★ 考生信息：开启左侧密封装订线时不在此处重复画 -->
          <template
            v-for="(item, i) in (layout.header.student_items || [])"
            :key="`s${i}`"
          >
            <div
              class="pvc__student"
              :style="{
                left: px(headerX(layout) + item.x_mm),
                top: topOfBaseline(item.y_mm, baseFont),
                fontSize: fontPx(baseFont),
              }"
            >
              {{ item.label }}
            </div>
            <div
              class="pvc__underline"
              :style="{
                left: px(headerX(layout) + item.underline_x_mm),
                top: px(item.y_mm + 1.8),
                width: px(item.underline_w_mm),
              }"
            />
          </template>

          <div
            v-if="layout.header.student_extra?.text"
            class="pvc__line"
            :style="{
              left: px(headerX(layout)),
              top: topOfBaseline(layout.header.student_extra.y_mm,
                layout.header.student_extra.font_pt),
              fontSize: fontPx(layout.header.student_extra.font_pt),
            }"
          >
            {{ layout.header.student_extra.text }}
          </div>

          <div
            v-for="(line, i) in (layout.header.notes.lines || [])"
            :key="`n${i}`" class="pvc__notes"
            :style="{
              left: px(headerX(layout)),
              top: topOfBaseline(layout.header.notes.y_mm
                + i * layout.header.notes.line_h_mm,
                layout.header.notes.font_pt),
              fontSize: fontPx(layout.header.notes.font_pt),
              lineHeight: px(layout.header.notes.line_h_mm),
            }"
          >
            <MathText mode="text" :source="line" />
          </div>
          <div
            v-for="(ry, i) in (layout.header.rules || [])"
            :key="`r${i}`" class="pvc__rule"
            :style="{
              left: px(headerX(layout)),
              top: px(ry),
              width: px(headerW(layout)),
            }"
          />
        </template>

        <!-- ── 续页页眉 ── -->
        <template v-else-if="layout.config.show_running_head && layout.margin_mm > 2">
          <div
            class="pvc__running-head"
            :style="{
              left: px(layout.col_layout?.content_left_mm ?? layout.margin_mm),
              width: px(layout.col_layout?.usable_width_mm ?? layout.usable_width_mm),
              top: topOfBaseline(layout.margin_mm - 1.5, Math.max(baseFont - 1.5, 6)),
              fontSize: fontPx(Math.max(baseFont - 1.5, 6)),
            }"
          >
            <span>{{ layout.header.title.text || layout.title || '' }}</span>
            <span>（续）</span>
          </div>
          <div
            class="pvc__rule"
            :style="{
              left: px(layout.col_layout?.content_left_mm ?? layout.margin_mm),
              width: px(layout.col_layout?.usable_width_mm ?? layout.usable_width_mm),
              top: px(layout.margin_mm - 0.5),
            }"
          />
        </template>

        <!-- ── 栏间分隔线 ── -->
        <div
          v-for="(dx, di) in (layout.col_layout?.divider_xs || [])"
          :key="`div-${di}`"
          class="pvc__col-div"
          :style="{
            left: px(dx),
            top: px(layout.margin_mm),
            height: px(layout.usable_height_mm),
          }"
        />

        <!-- ── 左侧密封装订线 ── -->
        <template v-if="(layout.col_layout?.binding_line || layout.header.binding_line)?.enabled">
          <div
            class="pvc__bind-line"
            :style="{
              left: px((layout.col_layout?.binding_line || layout.header.binding_line)!.line_x_mm),
              top: px(layout.margin_mm),
              height: px(layout.usable_height_mm),
            }"
          />
          <div
            class="pvc__bind-seal"
            :style="{
              left: px((layout.col_layout?.binding_line || layout.header.binding_line)!.line_x_mm - 3.6),
              top: px(layout.margin_mm + layout.usable_height_mm / 2),
              fontSize: fontPx(7.5),
            }"
          >
            {{ (layout.col_layout?.binding_line || layout.header.binding_line)!.seal_text }}
          </div>
          <div
            v-if="page.page_no === 1 && ((layout.col_layout?.binding_line || layout.header.binding_line)!.fields.length || (layout.col_layout?.binding_line || layout.header.binding_line)!.extra_text)"
            class="pvc__bind-fields"
            :style="{
              left: px((layout.col_layout?.binding_line || layout.header.binding_line)!.zone_left_mm + (layout.col_layout?.binding_line || layout.header.binding_line)!.zone_width_mm * 0.32),
              top: px(layout.margin_mm + layout.usable_height_mm / 2),
              width: px(layout.usable_height_mm - 12),
              fontSize: fontPx(Math.min(baseFont, 9)),
            }"
          >
            <span
              v-for="f in (layout.col_layout?.binding_line || layout.header.binding_line)!.fields"
              :key="f.name"
              class="pvc__bind-item"
            >
              {{ f.label }}<span class="pvc__bind-ul" :style="{ width: px(18) }" />
            </span>
            <span v-if="(layout.col_layout?.binding_line || layout.header.binding_line)!.extra_text">
              {{ (layout.col_layout?.binding_line || layout.header.binding_line)!.extra_text }}
            </span>
          </div>
        </template>

        <!-- ── 逐块画 ── -->
        <template v-for="(b, bi) in page.blocks" :key="bi">
          <!-- 分组标题 + 汇总 -->
          <template v-if="b.kind === 'stem'">
            <div
              v-for="(ln, i) in b.title_lines" :key="`st${i}`"
              class="pvc__sec"
              :style="{
                left: px(blockX(layout, b)),
                top: topOfBaseline(b.y_mm + i * sectionLineH(b),
                  baseFont + 1.5),
                fontSize: fontPx(baseFont + 1.5),
              }"
            >
              <MathText mode="text" :source="ln" />
            </div>
          </template>

          <!-- 题干（当前栏全宽） -->
          <template v-else-if="b.kind === 'q_stems'">
            <div
              v-for="(ln, i) in b.stem_lines" :key="`q${i}`"
              class="pvc__stem"
              :style="{
                left: px(blockX(layout, b)),
                top: topOfBaseline(b.y_mm + i * stemLineH(b), baseFont),
                fontSize: fontPx(baseFont),
                lineHeight: px(stemLineH(b)),
              }"
            >
              <MathText mode="text" :source="ln" />
            </div>
          </template>

          <!-- 选项 -->
          <template v-else-if="b.kind === 'choice_row'">
            <template v-for="(cell, ci) in b.option_cells" :key="`c${ci}`">
              <div
                v-for="(ln, li) in cell.lines" :key="`c${ci}-${li}`"
                class="pvc__opt"
                :style="{
                  left: px(blockX(layout, b) + cell.x_mm),
                  top: topOfBaseline(b.y_mm + cell.y_mm
                    + li * stemLineH(b), b.option_font_pt || baseFont - 1.5),
                  fontSize: fontPx(b.option_font_pt || baseFont - 1.5),
                  lineHeight: px(stemLineH(b)),
                }"
              >
                <MathText mode="text" :source="ln" />
              </div>
            </template>
          </template>

          <!-- 主观题 -->
          <template v-else-if="b.kind === 'subjective'">
            <div
              v-if="b.seq_label"
              class="pvc__subj-label"
              :style="{
                left: px(blockX(layout, b)),
                top: topOfBaseline(b.y_mm + stemLineH(b) * 0.9, baseFont),
                fontSize: fontPx(baseFont),
              }"
            >
              {{ b.seq_label }}
            </div>
            <div
              v-for="(ln, i) in b.stem_lines" :key="`sb${i}`"
              class="pvc__stem"
              :style="{
                left: px(blockX(layout, b)),
                top: topOfBaseline(
                  b.y_mm + (b.seq_label ? stemLineH(b) : 0)
                    + i * stemLineH(b), baseFont),
                fontSize: fontPx(baseFont),
                lineHeight: px(stemLineH(b)),
              }"
            >
              <MathText mode="text" :source="ln" />
            </div>
          </template>

          <!-- 配图 -->
          <template v-else-if="b.kind === 'figure'">
            <PaperFigure
              :figure="b" :scale="scale"
              :image-url="b.asset_id ? imageUrls[b.asset_id] : undefined"
              :caption-font-pt="baseFont - 1.5"
              :gap-mm="layout.figure_gap_mm"
              :caption-line-h-mm="b.caption_line_h_mm"
            />
          </template>

          <!-- 空白区（仅前端预览显示占位标注） -->
          <div
            v-else-if="b.kind === 'blank'"
            class="pvc__blank"
            :style="{
              left: px(blockX(layout, b)),
              top: px(b.y_mm),
              width: px(blockW(layout, b)),
              height: px(b.height_mm),
              fontSize: fontPx(baseFont - 2),
            }"
          >
            {{ b.blank_id?.startsWith('auto-subj-') ? `主观题留白 ${b.height_mm}mm` : `空白区 ${b.height_mm}mm` }}
          </div>
        </template>

        <!-- 页码 -->
        <div
          v-if="page.page_number"
          class="pvc__page-no"
          :style="{
            top: px(page.page_number.y_mm),
            textAlign: page.page_number.align,
            fontSize: fontPx(8),
          }"
        >
          {{ page.page_number.text }}
        </div>
      </div>
    </div>
    <EmptyState v-else-if="!loading" text="尚未生成预览" />
  </div>
</template>

<style scoped>
.pvc { height: 100%; overflow: auto; background: #eef0f3; }
.pvc__stack {
  padding: 16px;
  display: flex;
  flex-direction: column;
  align-items: center;
}
.pvc__stack--two {
  flex-direction: row;
  flex-wrap: wrap;
  justify-content: center;
  align-items: flex-start;
  gap: 16px;
}
.pvc__page {
  position: relative;
  background: #fff;
  box-shadow: 0 2px 10px rgba(0, 0, 0, 0.14);
  margin-bottom: 18px;
  flex: none;
  overflow: hidden;
  color: #111827;
  font-family: "Microsoft YaHei", "微软雅黑", "PingFang SC", sans-serif;
}
.pvc__title,
.pvc__subtitle {
  position: absolute;
  text-align: center;
  white-space: nowrap;
}
.pvc__title { font-weight: 700; }
.pvc__subtitle { color: #6b7280; }
.pvc__running-head {
  position: absolute;
  display: flex;
  justify-content: space-between;
  color: #6b7280;
  white-space: nowrap;
}
.pvc__line, .pvc__notes, .pvc__stem, .pvc__sec,
.pvc__subj-label, .pvc__opt, .pvc__student {
  position: absolute;
  white-space: pre;
}
.pvc__notes { color: #4b5563; }
.pvc__sec { font-weight: 700; }
.pvc__rule { position: absolute; border-top: 1px solid #9aa3ad; }
.pvc__col-div {
  position: absolute;
  width: 0;
  border-left: 1px dashed #cbd5e1;
}
.pvc__bind-line {
  position: absolute;
  width: 0;
  border-left: 1px dashed #64748b;
}
.pvc__bind-seal {
  position: absolute;
  transform: translate(-50%, -50%) rotate(-90deg);
  white-space: nowrap;
  color: #64748b;
  letter-spacing: 3px;
}
.pvc__bind-fields {
  position: absolute;
  transform: translate(-50%, -50%) rotate(-90deg);
  white-space: nowrap;
  text-align: center;
  color: #111827;
}
.pvc__bind-item { margin-right: 12px; }
.pvc__bind-ul {
  display: inline-block;
  border-bottom: 1px solid #111827;
  vertical-align: bottom;
  margin-bottom: 1px;
}
.pvc__underline {
  position: absolute;
  border-bottom: 1px solid #111827;
  height: 0;
}
.pvc__blank {
  position: absolute;
  border: 1px dashed #cbd5e1;
  color: #94a3b8;
  display: flex;
  align-items: center;
  justify-content: center;
  box-sizing: border-box;
  background: #fafafa;
}
.pvc__page-no {
  position: absolute;
  left: 0; width: 100%;
  color: #6b7280;
  padding: 0 12px;
  box-sizing: border-box;
}
</style>
