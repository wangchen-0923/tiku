<script setup lang="ts">
/**
 * 试卷版式检查器（`P1-62b` / 契约 v3.3）。
 *
 * ★★ 只负责收集参数，不计算任何几何、不估算分页。
 * ★ 随右侧 `viewMode` 上下文联动：
 *   · `paper`：顶部固定预设+密度条 + 「版面与间距」「卷头与留白」双 Tab
 *   · `answer` / `analysis`：精简为「答案导出设置」，只显示真实生效参数
 */
import { computed, ref } from 'vue'

import type {
  BlankBlock,
  PaperLayoutConfig,
} from '@/api/paper'

const props = withDefaults(
  defineProps<{
    paperTitle: string
    questionOptions: Array<{ seq: number; label: string; type: string }>
    choiceQuestions: Array<{ seq: number; preview: string; type: string }>
    viewMode?: 'paper' | 'answer' | 'analysis'
  }>(),
  { viewMode: 'paper' },
)

const model = defineModel<PaperLayoutConfig>({ required: true })
const includeStem = defineModel<boolean>('includeStem', { default: true })

const emit = defineEmits<{
  (e: 'interact', kind: 'input' | 'slider'): void
  (e: 'applyPreset', preset: 'a4_1col' | 'a3_2col' | 'b5_compact'): void
  (e: 'applyDensity', density: 'compact' | 'comfortable' | 'loose'): void
}>()

const activeTab = ref<'layout' | 'content'>('layout')
const overrideOpen = ref<string[]>([])

const STUDENT_FIELDS = ['学号', '座号', '班级', '姓名', '得分']

const OPTION_COLS_OPTIONS = [
  { value: 'auto', label: '跟随全局' },
  { value: '4', label: '4 列' },
  { value: '2', label: '2 列' },
  { value: '1', label: '1 列' },
]

function onAnyInput(e: Event): void {
  const el = e.target as HTMLElement | null
  emit('interact', el?.closest?.('.el-slider') ? 'slider' : 'input')
}

const activePreset = computed(() => {
  const c = model.value
  const cols = c.column_count ?? 1
  if (c.page_size === 'A4' && c.orientation === 'PORTRAIT' && cols === 1 && !c.show_binding_line) {
    return 'a4_1col'
  }
  if (c.page_size === 'A3' && c.orientation === 'LANDSCAPE' && cols === 2 && !!c.show_binding_line) {
    return 'a3_2col'
  }
  if (c.page_size === 'B5' && c.orientation === 'PORTRAIT' && cols === 1 && !c.show_binding_line) {
    return 'b5_compact'
  }
  return ''
})

const activeDensity = computed(() => {
  const c = model.value
  if (
    c.margin_mm === 14
    && c.line_spacing === 1.3
    && c.section_space_before_mm === 2.5
    && c.question_gap_mm === 0.5
  ) {
    return 'compact'
  }
  if (
    c.margin_mm === 20
    && c.line_spacing === 1.5
    && c.section_space_before_mm === 4
    && c.question_gap_mm === 1.5
  ) {
    return 'comfortable'
  }
  if (
    c.margin_mm === 24
    && c.line_spacing === 1.8
    && c.section_space_before_mm === 6
    && c.question_gap_mm === 3
  ) {
    return 'loose'
  }
  return ''
})

const overrides = computed(() => model.value.option_cols_by_seq ?? {})
const overrideCount = computed(() => Object.keys(overrides.value).length)

const followOptionFont = computed(() =>
  Math.max((model.value.base_font_pt ?? 10.5) - 1.5, 6),
)

function overrideOf(seq: number): string {
  const v = overrides.value[String(seq)]
  return v === undefined || v === null ? 'auto' : String(v)
}

function setOverride(seq: number, value: string): void {
  const next = { ...(model.value.option_cols_by_seq ?? {}) }
  if (!value || value === 'auto') {
    delete next[String(seq)]
  } else {
    next[String(seq)] = Number(value) as 4 | 2 | 1
  }
  model.value.option_cols_by_seq = next
}

function clearOverrides(): void {
  model.value.option_cols_by_seq = {}
}

function onOrientationChange(ori: 'PORTRAIT' | 'LANDSCAPE'): void {
  if (ori === 'LANDSCAPE' && (model.value.column_count ?? 1) === 1) {
    model.value.column_count = 2
  } else if (
    ori === 'PORTRAIT'
    && (model.value.column_count ?? 1) > 1
    && model.value.page_size !== 'A3'
  ) {
    model.value.column_count = 1
  }
}

const blanks = computed<BlankBlock[]>(() => model.value.blank_blocks ?? [])

function addBlank(): void {
  if (blanks.value.length >= 50) return
  model.value.blank_blocks = [
    ...blanks.value,
    {
      id: `blank-${Date.now()}-${blanks.value.length + 1}`,
      after_seq: 0,
      height_mm: 30,
    },
  ]
}

function removeBlank(index: number): void {
  model.value.blank_blocks = blanks.value.filter((_, i) => i !== index)
}

const blankPositions = computed(() => [
  { value: 0, label: '卷首（标题下方）' },
  ...props.questionOptions.map((q) => ({
    value: q.seq,
    label: `第 ${q.seq} 题后${q.label ? `（${q.label.slice(0, 12)}）` : ''}`,
  })),
])

const globalOptionCols = computed({
  get: () =>
    model.value.option_cols_default == null
      ? 'auto'
      : String(model.value.option_cols_default),
  set: (v: string) => {
    model.value.option_cols_default =
      v && v !== 'auto' ? (Number(v) as 4 | 2 | 1) : null
  },
})
</script>

<template>
  <div class="plf" @input.capture="onAnyInput">
    <!-- ══════════ 上下文 A：答案 / 解析导出设置 ══════════ -->
    <template v-if="viewMode !== 'paper'">
      <div class="plf__ctx-head">
        {{ viewMode === 'analysis' ? '答案与解析设置' : '参考答案设置' }}
      </div>
      <div class="plf__scroll">
        <div v-if="viewMode === 'analysis'" class="plf__group">
          <div class="plf__gtitle">解析内容</div>
          <div class="plf__row">
            <span class="plf__label">包含题干与选项</span>
            <el-switch v-model="includeStem" size="small" />
          </div>
        </div>

        <div class="plf__group">
          <div class="plf__gtitle">生效版式</div>
          <div class="plf__row">
            <span class="plf__label">标题文本</span>
            <el-input
              v-model="model.title_text"
              size="small"
              maxlength="120"
              :placeholder="paperTitle || '试卷标题'"
              style="flex: 1"
            />
          </div>
          <div class="plf__row">
            <span class="plf__label">大题分值</span>
            <el-switch v-model="model.show_score" size="small" />
          </div>
          <div class="plf__grid2">
            <div class="plf__cell">
              <span class="plf__sub">正文字号 (pt)</span>
              <el-input-number
                v-model="model.base_font_pt"
                :min="6"
                :max="24"
                :step="0.5"
                size="small"
                controls-position="right"
                style="width: 100%"
              />
            </div>
            <div class="plf__cell">
              <span class="plf__sub">标题字号 (pt)</span>
              <el-input-number
                v-model="model.title_font_pt"
                :min="10"
                :max="36"
                :step="1"
                size="small"
                controls-position="right"
                style="width: 100%"
              />
            </div>
          </div>
          <div class="plf__slider-row">
            <span class="plf__label">行距</span>
            <el-slider
              v-model="model.line_spacing"
              :min="1"
              :max="3"
              :step="0.1"
              size="small"
              style="flex: 1"
            />
            <span class="plf__val">{{ model.line_spacing }}×</span>
          </div>
          <div class="plf__slider-row">
            <span class="plf__label">页边距</span>
            <el-slider
              v-model="model.margin_mm"
              :min="5"
              :max="40"
              :step="1"
              size="small"
              style="flex: 1"
            />
            <span class="plf__val">{{ model.margin_mm }}mm</span>
          </div>
          <div class="plf__row">
            <span class="plf__label">页码</span>
            <div class="plf__inline">
              <el-switch v-model="model.show_page_number" size="small" />
              <el-radio-group
                v-if="model.show_page_number"
                v-model="model.page_number_align"
                size="small"
              >
                <el-radio-button value="center">居中</el-radio-button>
                <el-radio-button value="right">靠右</el-radio-button>
              </el-radio-group>
            </div>
          </div>
        </div>
      </div>
    </template>

    <!-- ══════════ 上下文 B：试卷排版检查器 ══════════ -->
    <template v-else>
      <!-- 顶部固定：预设条 + 密度快捷条 -->
      <div class="plf__sticky">
        <div class="plf__seg3">
          <el-button
            size="small"
            :type="activePreset === 'a4_1col' ? 'primary' : 'default'"
            :plain="activePreset === 'a4_1col'"
            @click="emit('applyPreset', 'a4_1col')"
          >
            A4 单栏
          </el-button>
          <el-button
            size="small"
            :type="activePreset === 'a3_2col' ? 'primary' : 'default'"
            :plain="activePreset === 'a3_2col'"
            @click="emit('applyPreset', 'a3_2col')"
          >
            A3 双栏
          </el-button>
          <el-button
            size="small"
            :type="activePreset === 'b5_compact' ? 'primary' : 'default'"
            :plain="activePreset === 'b5_compact'"
            @click="emit('applyPreset', 'b5_compact')"
          >
            B5 紧凑
          </el-button>
        </div>
        <div class="plf__density-row">
          <span class="plf__sub">密度</span>
          <div class="plf__seg3" style="flex: 1">
            <el-button
              size="small"
              :type="activeDensity === 'compact' ? 'primary' : 'default'"
              :plain="activeDensity === 'compact'"
              @click="emit('applyDensity', 'compact')"
            >
              紧凑
            </el-button>
            <el-button
              size="small"
              :type="activeDensity === 'comfortable' ? 'primary' : 'default'"
              :plain="activeDensity === 'comfortable'"
              @click="emit('applyDensity', 'comfortable')"
            >
              舒适
            </el-button>
            <el-button
              size="small"
              :type="activeDensity === 'loose' ? 'primary' : 'default'"
              :plain="activeDensity === 'loose'"
              @click="emit('applyDensity', 'loose')"
            >
              宽松
            </el-button>
          </div>
        </div>
        <el-tabs v-model="activeTab" stretch class="plf__tabs">
          <el-tab-pane label="版面与间距" name="layout" />
          <el-tab-pane label="卷头与留白" name="content" />
        </el-tabs>
      </div>

      <!-- 可滚动参数区 -->
      <div class="plf__scroll">
        <!-- ══════════ Tab 1：版面与间距 ══════════ -->
        <template v-if="activeTab === 'layout'">
          <div class="plf__group">
            <div class="plf__gtitle">纸张骨架</div>
            <div class="plf__row">
              <el-select v-model="model.page_size" size="small" style="flex: 1">
                <el-option label="A4（210×297）" value="A4" />
                <el-option label="A3（297×420）" value="A3" />
                <el-option label="A5（148×210）" value="A5" />
                <el-option label="B5（176×250）" value="B5" />
              </el-select>
              <el-radio-group
                v-model="model.orientation"
                size="small"
                @change="(v: any) => onOrientationChange(v)"
              >
                <el-radio-button value="PORTRAIT">纵向</el-radio-button>
                <el-radio-button value="LANDSCAPE">横向</el-radio-button>
              </el-radio-group>
            </div>

            <div class="plf__row">
              <span class="plf__label">分栏</span>
              <el-radio-group v-model="model.column_count" size="small">
                <el-radio-button :value="1">单栏</el-radio-button>
                <el-radio-button :value="2">双栏</el-radio-button>
                <el-radio-button :value="3">三栏</el-radio-button>
              </el-radio-group>
            </div>

            <div v-if="(model.column_count ?? 1) > 1" class="plf__row">
              <span class="plf__label">栏距 (mm)</span>
              <div class="plf__inline">
                <el-input-number
                  v-model="model.column_gap_mm"
                  :min="4"
                  :max="30"
                  :step="1"
                  size="small"
                  controls-position="right"
                  style="width: 82px"
                />
                <span class="plf__sub">分隔线</span>
                <el-switch v-model="model.show_column_divider" size="small" />
              </div>
            </div>

            <div class="plf__row">
              <span class="plf__label">密封装订线</span>
              <div class="plf__inline">
                <el-switch v-model="model.show_binding_line" size="small" />
                <template v-if="model.show_binding_line">
                  <span class="plf__sub">宽</span>
                  <el-input-number
                    v-model="model.binding_width_mm"
                    :min="16"
                    :max="32"
                    :step="1"
                    size="small"
                    controls-position="right"
                    style="width: 78px"
                  />
                  <span class="plf__sub">mm</span>
                </template>
              </div>
            </div>
          </div>

          <div class="plf__group">
            <div class="plf__gtitle">字号与行距</div>
            <div class="plf__grid3">
              <div class="plf__cell">
                <span class="plf__sub">正文 (pt)</span>
                <el-input-number
                  v-model="model.base_font_pt"
                  :min="6"
                  :max="24"
                  :step="0.5"
                  size="small"
                  controls-position="right"
                  style="width: 100%"
                />
              </div>
              <div class="plf__cell">
                <span class="plf__sub">标题 (pt)</span>
                <el-input-number
                  v-model="model.title_font_pt"
                  :min="10"
                  :max="36"
                  :step="1"
                  size="small"
                  controls-position="right"
                  style="width: 100%"
                />
              </div>
              <div class="plf__cell">
                <span class="plf__sub">选项 (pt)</span>
                <el-input-number
                  :model-value="model.option_font_pt ?? undefined"
                  :min="6"
                  :max="24"
                  :step="0.5"
                  size="small"
                  controls-position="right"
                  style="width: 100%"
                  :placeholder="String(followOptionFont)"
                  @update:model-value="
                    (v: number | undefined) => (model.option_font_pt = v ?? null)
                  "
                />
              </div>
            </div>

            <div class="plf__slider-row">
              <span class="plf__label">行距</span>
              <el-slider
                v-model="model.line_spacing"
                :min="1"
                :max="3"
                :step="0.1"
                size="small"
                style="flex: 1"
              />
              <span class="plf__val">{{ model.line_spacing }}×</span>
            </div>
          </div>

          <div class="plf__group">
            <div class="plf__gtitle">边距与间距</div>
            <div class="plf__slider-row">
              <span class="plf__label">页边距</span>
              <el-slider
                v-model="model.margin_mm"
                :min="5"
                :max="40"
                :step="1"
                size="small"
                style="flex: 1"
              />
              <span class="plf__val">{{ model.margin_mm }}mm</span>
            </div>
            <div class="plf__grid2">
              <div class="plf__cell">
                <span class="plf__sub">选项缩进 (mm)</span>
                <el-input-number
                  v-model="model.option_indent_mm"
                  :min="0"
                  :max="15"
                  :step="0.5"
                  size="small"
                  controls-position="right"
                  style="width: 100%"
                />
              </div>
              <div class="plf__cell">
                <span class="plf__sub">小题间距 (mm)</span>
                <el-input-number
                  v-model="model.question_gap_mm"
                  :min="0"
                  :max="12"
                  :step="0.5"
                  size="small"
                  controls-position="right"
                  style="width: 100%"
                />
              </div>
              <div class="plf__cell">
                <span class="plf__sub">大题段前 (mm)</span>
                <el-input-number
                  v-model="model.section_space_before_mm"
                  :min="0"
                  :max="20"
                  :step="0.5"
                  size="small"
                  controls-position="right"
                  style="width: 100%"
                />
              </div>
              <div class="plf__cell">
                <span class="plf__sub">大题段后 (mm)</span>
                <el-input-number
                  v-model="model.section_space_after_mm"
                  :min="0"
                  :max="15"
                  :step="0.5"
                  size="small"
                  controls-position="right"
                  style="width: 100%"
                />
              </div>
            </div>
          </div>

          <div class="plf__group">
            <div class="plf__gtitle">选项排列</div>
            <div class="plf__row">
              <span class="plf__label">全局</span>
              <el-radio-group v-model="globalOptionCols" size="small">
                <el-radio-button value="auto">自动</el-radio-button>
                <el-radio-button value="4">4列</el-radio-button>
                <el-radio-button value="2">2列</el-radio-button>
                <el-radio-button value="1">1列</el-radio-button>
              </el-radio-group>
            </div>

            <el-collapse v-model="overrideOpen" class="plf__collapse">
              <el-collapse-item name="overrides">
                <template #title>
                  <span>逐题微调</span>
                  <el-tag
                    v-if="overrideCount"
                    size="small"
                    type="primary"
                    style="margin-left: 8px"
                  >
                    {{ overrideCount }}
                  </el-tag>
                </template>
                <div v-if="choiceQuestions.length" class="plf__override-wrap">
                  <div v-if="overrideCount" class="plf__override-bar">
                    <el-button size="small" text type="primary" @click="clearOverrides">
                      清空微调
                    </el-button>
                  </div>
                  <el-table
                    :data="choiceQuestions"
                    size="small"
                    max-height="240"
                    border
                  >
                    <el-table-column prop="seq" label="题号" width="50" />
                    <el-table-column label="题干" min-width="110">
                      <template #default="{ row }">
                        <span :title="row.preview">{{ row.preview }}</span>
                      </template>
                    </el-table-column>
                    <el-table-column label="列数" width="110">
                      <template #default="{ row }">
                        <el-select
                          :model-value="overrideOf(row.seq)"
                          size="small"
                          @update:model-value="(v: string) => setOverride(row.seq, v)"
                        >
                          <el-option
                            v-for="o in OPTION_COLS_OPTIONS"
                            :key="o.value"
                            :label="o.label"
                            :value="o.value"
                          />
                        </el-select>
                      </template>
                    </el-table-column>
                  </el-table>
                </div>
                <div v-else class="plf__sub">暂无选择题</div>
              </el-collapse-item>
            </el-collapse>
          </div>
        </template>

        <!-- ══════════ Tab 2：卷头与留白 ══════════ -->
        <template v-else>
          <div class="plf__group">
            <div class="plf__gtitle">卷头信息</div>
            <div class="plf__row">
              <el-switch v-model="model.show_title" size="small" aria-label="印标题" />
              <el-input
                v-model="model.title_text"
                size="small"
                maxlength="120"
                :placeholder="paperTitle || '试卷标题'"
                style="flex: 1"
              />
            </div>

            <div class="plf__row">
              <span class="plf__label">
                考生信息
                <el-tag
                  v-if="model.show_binding_line"
                  size="small"
                  type="info"
                  style="margin-left: 6px"
                >
                  左栏密封区
                </el-tag>
              </span>
              <el-button
                size="small"
                text
                type="primary"
                @click="model.show_binding_line = !model.show_binding_line"
              >
                {{ model.show_binding_line ? '移回卷头' : '移至装订线' }}
              </el-button>
            </div>
            <el-checkbox-group v-model="model.student_fields" class="plf__checks">
              <el-checkbox v-for="f in STUDENT_FIELDS" :key="f" :value="f" size="small">
                {{ f }}
              </el-checkbox>
            </el-checkbox-group>

            <div class="plf__row">
              <span class="plf__label">追加文本</span>
              <el-input
                v-model="model.student_line_extra"
                size="small"
                maxlength="60"
                placeholder="如：考场：____"
                style="flex: 1"
              />
            </div>

            <div class="plf__row">
              <span class="plf__label">注意事项</span>
              <el-switch v-model="model.show_notes" size="small" aria-label="印注意事项" />
            </div>
            <el-input
              v-if="model.show_notes"
              v-model="model.notes_text"
              type="textarea"
              :rows="3"
              size="small"
              maxlength="1000"
              show-word-limit
              placeholder="每行一条，如：1. 请用黑色签字笔作答。"
            />
          </div>

          <div class="plf__group">
            <div class="plf__gtitle">卷面标记</div>
            <div class="plf__grid2 plf__grid2--switches">
              <div class="plf__row">
                <span class="plf__label">答题括号</span>
                <el-switch v-model="model.answer_bracket" size="small" />
              </div>
              <div class="plf__row">
                <span class="plf__label">大题分值</span>
                <el-switch v-model="model.show_score" size="small" />
              </div>
            </div>
            <div class="plf__row">
              <span class="plf__label">续页页眉</span>
              <el-switch v-model="model.show_running_head" size="small" />
            </div>
            <div class="plf__row">
              <span class="plf__label">页码</span>
              <div class="plf__inline">
                <el-switch v-model="model.show_page_number" size="small" />
                <el-radio-group
                  v-if="model.show_page_number"
                  v-model="model.page_number_align"
                  size="small"
                >
                  <el-radio-button value="center">居中</el-radio-button>
                  <el-radio-button value="right">靠右</el-radio-button>
                </el-radio-group>
              </div>
            </div>
          </div>

          <div class="plf__group">
            <div class="plf__gtitle">作答留白</div>
            <div class="plf__row">
              <span class="plf__label">主观题留白</span>
              <div class="plf__inline">
                <el-button-group size="small">
                  <el-button
                    v-for="v in [0, 20, 40, 60]"
                    :key="v"
                    :type="(model.subjective_blank_mm ?? 0) === v ? 'primary' : 'default'"
                    :plain="(model.subjective_blank_mm ?? 0) === v"
                    @click="model.subjective_blank_mm = v"
                  >
                    {{ v === 0 ? '无' : v }}
                  </el-button>
                </el-button-group>
                <el-input-number
                  v-model="model.subjective_blank_mm"
                  :min="0"
                  :max="120"
                  :step="5"
                  size="small"
                  controls-position="right"
                  style="width: 72px"
                />
              </div>
            </div>

            <div class="plf__blanks">
              <div v-for="(b, i) in blanks" :key="b.id" class="plf__blank">
                <el-select
                  v-model="b.after_seq"
                  size="small"
                  placeholder="第 N 题后"
                  style="flex: 1"
                >
                  <el-option
                    v-for="p in blankPositions"
                    :key="p.value"
                    :label="p.label"
                    :value="p.value"
                  />
                </el-select>
                <el-input-number
                  v-model="b.height_mm"
                  :min="5"
                  :max="200"
                  :step="5"
                  controls-position="right"
                  size="small"
                  style="width: 82px"
                />
                <span class="plf__sub">mm</span>
                <el-button size="small" text type="danger" @click="removeBlank(i)">
                  删
                </el-button>
              </div>
              <el-button
                size="small"
                plain
                :disabled="blanks.length >= 50"
                @click="addBlank"
              >
                + 指定位置空白区
              </el-button>
            </div>
          </div>
        </template>
      </div>
    </template>
  </div>
</template>

<style scoped>
.plf {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
}
.plf__sticky {
  flex: none;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.plf__ctx-head {
  flex: none;
  font-size: 13px;
  font-weight: 700;
  color: var(--zf-text-primary, #111827);
  padding: 2px 0 8px;
  border-bottom: 1px solid var(--zf-border, #e5e7eb);
  margin-bottom: 8px;
}
.plf__scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding-right: 4px;
  padding-bottom: 8px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.plf__seg3 {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 6px;
}
.plf__seg3 :deep(.el-button + .el-button) {
  margin-left: 0;
}
.plf__density-row {
  display: flex;
  align-items: center;
  gap: 8px;
}
.plf__tabs :deep(.el-tabs__header) {
  margin-bottom: 6px;
}
.plf__tabs :deep(.el-tabs__content) {
  display: none;
}
.plf__group {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--zf-border, #e5e7eb);
}
.plf__group:last-child {
  border-bottom: none;
}
.plf__gtitle {
  font-size: 11px;
  font-weight: 700;
  color: var(--zf-text-tertiary, #6b7280);
  letter-spacing: 0.4px;
}
.plf__row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-height: 28px;
}
.plf__slider-row {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 28px;
}
.plf__inline {
  display: flex;
  align-items: center;
  gap: 6px;
}
.plf__label {
  font-size: 12px;
  color: var(--zf-text-primary, #1f2937);
  white-space: nowrap;
}
.plf__sub {
  font-size: 11px;
  color: var(--zf-text-tertiary, #6b7280);
  white-space: nowrap;
}
.plf__val {
  width: 42px;
  text-align: right;
  font-size: 12px;
  color: var(--zf-text-secondary, #4b5563);
  font-variant-numeric: tabular-nums;
}
.plf__grid2 {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 6px 8px;
}
.plf__grid2--switches {
  gap: 6px 20px;
}
.plf__grid3 {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 6px;
}
.plf__cell {
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.plf__checks {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 10px;
}
.plf__checks :deep(.el-checkbox) {
  margin-right: 0;
  height: 24px;
}
.plf__blanks {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.plf__blank {
  display: flex;
  align-items: center;
  gap: 6px;
}
.plf__collapse {
  border-top: none;
}
.plf__collapse :deep(.el-collapse-item__header) {
  height: 32px;
  font-size: 12px;
}
.plf__override-bar {
  display: flex;
  justify-content: flex-end;
  margin-bottom: 4px;
}
</style>
