<script setup lang="ts">
/**
 * 参考答案 / 答案与解析在线预览。
 */
import { computed } from 'vue'

import type { PaperAnswerKey, PaperAnswerKeyItem } from '@/api/paper'
import MathText from '@/components/MathText.vue'
import EmptyState from '@/components/ui/EmptyState.vue'

const props = defineProps<{
  answerKey: PaperAnswerKey | null
  mode: 'answer' | 'analysis'
  includeStem: boolean
  loading?: boolean
  baseFontPt?: number
  lineSpacing?: number
  titleText?: string
}>()

interface SectionGroup {
  title: string
  items: PaperAnswerKeyItem[]
}

const sections = computed<SectionGroup[]>(() => {
  const rows = props.answerKey?.items ?? []
  const map = new Map<string, PaperAnswerKeyItem[]>()
  for (const it of rows) {
    const key = it.section_title || '未分节'
    if (!map.has(key)) map.set(key, [])
    map.get(key)!.push(it)
  }
  return Array.from(map.entries()).map(([title, items]) => ({ title, items }))
})

const CHOICE_AND_TF = new Set([
  'SINGLE_CHOICE', 'MULTIPLE_CHOICE', 'MULTI_CHOICE', 'TRUE_FALSE',
])

function hasEmbeddedOptions(stem: string): boolean {
  const hits = (stem || '').match(/[A-Da-d][.．、]/g)
  return (hits?.length ?? 0) >= 2
}

function displayAnswer(it: PaperAnswerKeyItem): string {
  const qtype = (it.type || '').toUpperCase()
  const raw = (it.answer_text || '').trim()
  if (qtype === 'TRUE_FALSE') {
    const val = (it.answer as { value?: unknown } | undefined)?.value
    if (typeof val === 'boolean') return val ? '正确' : '错误'
    if (raw.toUpperCase() === 'A') return '正确'
    if (raw.toUpperCase() === 'B') return '错误'
  }
  return raw || '—'
}

interface AnswerBlock {
  kind: 'grid' | 'line'
  items: PaperAnswerKeyItem[]
}

function groupAnswerBlocks(items: PaperAnswerKeyItem[]): AnswerBlock[] {
  const out: AnswerBlock[] = []
  let buf: PaperAnswerKeyItem[] = []
  const flush = () => {
    if (!buf.length) return
    out.push({ kind: 'grid', items: buf })
    buf = []
  }
  for (const it of items) {
    if (CHOICE_AND_TF.has((it.type || '').toUpperCase())) {
      buf.push(it)
      if (buf.length >= 5) flush()
    } else {
      flush()
      out.push({ kind: 'line', items: [it] })
    }
  }
  flush()
  return out
}
</script>

<template>
  <div v-loading="loading" class="pap">
    <div
      v-if="answerKey && sections.length"
      class="pap__sheet"
      :style="{
        fontSize: `${Math.max((baseFontPt ?? 10.5) * 1.25, 11)}px`,
        lineHeight: String(lineSpacing ?? 1.65),
      }"
    >
      <h2 class="pap__title">
        《{{ titleText || answerKey.title }}》{{ mode === 'analysis' ? '答案与解析' : '参考答案' }}
      </h2>

      <section v-for="sec in sections" :key="sec.title" class="pap__sec">
        <h3 class="pap__sec-title">{{ sec.title }}</h3>

        <!-- ── 精简参考答案 ── -->
        <template v-if="mode === 'answer'">
          <template
            v-for="(blk, bi) in groupAnswerBlocks(sec.items)"
            :key="bi"
          >
            <div v-if="blk.kind === 'grid'" class="pap__grid">
              <div v-for="it in blk.items" :key="it.seq" class="pap__cell">
                <span class="pap__seq">{{ it.seq }}.</span>
                <MathText mode="text" :source="displayAnswer(it)" />
              </div>
            </div>
            <div
              v-else
              v-for="it in blk.items"
              :key="it.seq"
              class="pap__line"
            >
              <span class="pap__seq">{{ it.seq }}.</span>
              <MathText mode="text" :source="displayAnswer(it)" />
            </div>
          </template>
        </template>

        <!-- ── 答案与解析讲评版 ── -->
        <template v-else>
          <div v-for="it in sec.items" :key="it.seq" class="pap__item">
            <div v-if="includeStem && it.stem_text" class="pap__stem">
              <span class="pap__seq">{{ it.seq }}.</span>
              <MathText mode="text" :source="it.stem_text" />
            </div>
            <div
              v-if="includeStem && !hasEmbeddedOptions(it.stem_text) && it.options?.length && (it.type === 'SINGLE_CHOICE' || it.type === 'MULTIPLE_CHOICE' || it.type === 'MULTI_CHOICE')"
              class="pap__opts"
            >
              <span v-for="o in it.options" :key="o.label" class="pap__opt">
                {{ o.label }}. <MathText mode="text" :source="o.content_text || ''" />
              </span>
            </div>
            <div class="pap__ans">
              <span v-if="!includeStem" class="pap__seq">{{ it.seq }}.</span>
              <b>【答案】</b>
              <MathText mode="text" :source="displayAnswer(it)" />
            </div>
            <div class="pap__expl">
              <b>【解析】</b>
              <MathText
                mode="text"
                :source="(it.explanation_text || '').trim() || '暂无解析'"
              />
            </div>
            <div v-if="it.knowledge_nodes?.length" class="pap__nodes">
              <b>【考点】</b>{{ it.knowledge_nodes.join('、') }}
            </div>
          </div>
        </template>
      </section>
    </div>
    <EmptyState v-else-if="!loading" text="暂无可预览的答案数据" />
  </div>
</template>

<style scoped>
.pap {
  height: 100%;
  overflow: auto;
  background: #eef0f3;
  padding: 16px;
}
.pap__sheet {
  max-width: 820px;
  margin: 0 auto;
  background: #fff;
  padding: 28px 36px;
  box-shadow: 0 2px 10px rgba(0, 0, 0, 0.12);
  color: #111827;
  font-size: 13.5px;
  line-height: 1.75;
}
.pap__title {
  margin: 0 0 18px;
  text-align: center;
  font-size: 18px;
  font-weight: 700;
}
.pap__sec { margin-bottom: 16px; }
.pap__sec-title {
  margin: 12px 0 8px;
  font-size: 14.5px;
  font-weight: 700;
  border-bottom: 1px solid #e5e7eb;
  padding-bottom: 4px;
}
.pap__grid {
  display: grid;
  grid-template-columns: repeat(5, 1fr);
  gap: 6px 10px;
  margin-bottom: 6px;
}
.pap__cell, .pap__line {
  word-break: break-word;
}
.pap__line { margin-bottom: 4px; }
.pap__seq { font-weight: 600; margin-right: 4px; }
.pap__item {
  padding: 10px 0;
  border-bottom: 1px dashed #e5e7eb;
}
.pap__item:last-child { border-bottom: none; }
.pap__stem { font-weight: 500; margin-bottom: 4px; }
.pap__opts {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 16px;
  padding-left: 16px;
  margin-bottom: 6px;
  color: #374151;
  font-size: 12.5px;
}
.pap__ans { color: #047857; margin-bottom: 4px; }
.pap__expl { color: #374151; }
.pap__nodes { margin-top: 4px; font-size: 12px; color: #6b7280; }
</style>
