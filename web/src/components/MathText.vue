<script setup lang="ts">
/**
 * 公式渲染组件 —— 全站**唯一**的富文本渲染出口。
 *
 * ★★ 为什么必须收成一个组件，而不是各页面自己 `v-html`：
 *
 *   「公式在题目详情里正常、在答题页里是 `$x^2$` 原文」这类不一致，
 *   只要渲染逻辑散落在 6 个页面里就一定会发生（一份漏改就够了）。
 *   所有页面都走这里，改一处即六处生效。
 *
 * `mode`：
 *   · `auto`（默认）—— 自动判断这段是 HTML 还是纯文本。题库里
 *     `stem_html` 大量与 `stem_text` 同值（都是纯文本），不能只看字段名。
 *   · `html` —— 强制当 HTML（已知是富文本时用，省一次嗅探）
 *   · `text` —— 强制当纯文本（答案、快照等场景）
 *
 * 根元素默认是 `<span>`（`display:inline`），这样放进
 * `<p>` / `<div>` / 表格单元格都不会改变原有排版。
 */
import { computed } from 'vue'

import { renderMathInHtml, renderMathText, renderRich } from '@/utils/math'

const props = withDefaults(
  defineProps<{
    source?: string | null
    mode?: 'auto' | 'html' | 'text'
    tag?: string
  }>(),
  { source: '', mode: 'auto', tag: 'span' },
)

const html = computed(() => {
  const src = props.source ?? ''
  if (!src) return ''
  if (props.mode === 'html') return renderMathInHtml(src)
  if (props.mode === 'text') return renderMathText(src)
  return renderRich(src)
})
</script>

<template>
  <!-- eslint-disable-next-line vue/no-v-html -- 内容由 math.ts 转义/渲染，见该文件头部说明 -->
  <component :is="tag" class="zf-math" v-html="html" />
</template>

<style scoped>
.zf-math {
  word-break: break-word;
}

/* 行内公式不要撑高行距（KaTeX 默认会给 .katex 一个行高） */
.zf-math :deep(.katex) {
  font-size: 1.05em;
}

/* 独立公式居中且允许横向滚动（长公式在窄屏上不该撑破容器） */
.zf-math :deep(.katex-display) {
  margin: 0.4em 0;
  overflow-x: auto;
  overflow-y: hidden;
}

/* 语法错时 KaTeX 会输出红色原文，这里补一个浅底让它更容易被注意到 */
.zf-math :deep(.katex-error) {
  background: #fdecea;
  border-radius: 3px;
  padding: 0 2px;
}

/* 填空位统一下划线（配合 math.ts 的 BLANK_HTML） */
.zf-math :deep(.zf-blank) {
  display: inline-block;
  min-width: 3.4em;
  height: 1em;
  border-bottom: 1.5px solid currentColor;
  vertical-align: -0.15em;
  margin: 0 3px;
}

/* 财务会计分录三列对齐排版（借顶格、贷缩进、借贷金额错列右对齐） */
.zf-math :deep(.zf-acct-entry) {
  display: flex;
  flex-direction: column;
  gap: 2px;
  width: 100%;
  max-width: 540px;
  line-height: 1.65;
}

.zf-math :deep(.zf-acct-row) {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(56px, auto) minmax(56px, auto);
  column-gap: 14px;
  align-items: baseline;
}

.zf-math :deep(.zf-acct-row.is-d2) .zf-acct-subj {
  padding-left: 2em;
}

.zf-math :deep(.zf-acct-row.is-c1) .zf-acct-subj {
  padding-left: 2em;
}

.zf-math :deep(.zf-acct-row.is-c2) .zf-acct-subj {
  padding-left: 4em;
}

.zf-math :deep(.zf-acct-amt) {
  text-align: right;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

/* 左右配对题无框双栏排版（复刻原卷左右对照 + 右栏悬挂缩进） */
.zf-math :deep(.zf-match-grid) {
  display: flex;
  flex-direction: column;
  gap: 6px;
  width: 100%;
  margin: 8px 0;
}

.zf-math :deep(.zf-match-row) {
  display: grid;
  grid-template-columns: minmax(120px, 26%) minmax(0, 1fr);
  column-gap: 24px;
  align-items: start;
  line-height: 1.65;
}

.zf-math :deep(.zf-match-row.is-head) {
  font-weight: 600;
  margin-bottom: 2px;
}

.zf-math :deep(.zf-match-left) {
  padding-left: 1.2em;
  word-break: break-word;
}

.zf-math :deep(.zf-match-right) {
  display: flex;
  align-items: flex-start;
  gap: 4px;
  min-width: 0;
}

.zf-math :deep(.zf-match-lbl) {
  flex-shrink: 0;
}

.zf-math :deep(.zf-match-txt) {
  flex: 1 1 auto;
  min-width: 0;
}

.zf-math :deep(.zf-match-htxt) {
  display: block;
  width: 100%;
  padding-left: 2em;
}

.zf-math :deep(.zf-match-tail) {
  margin-top: 6px;
  padding-left: 1.2em;
}

/* 重点词下方着重号 */
.zf-math :deep(.zf-em-dot) {
  text-emphasis: filled dot;
  text-emphasis-position: under;
  -webkit-text-emphasis: filled dot;
  -webkit-text-emphasis-position: under;
  padding-bottom: 2px;
}

/* 极简代码块（保留缩进与等宽字体，兼容题干与选项） */
.zf-math :deep(.zf-code-block) {
  margin: 6px 0;
  padding: 8px 12px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace;
  font-size: 13px;
  line-height: 1.55;
  color: #0f172a;
  white-space: pre;
  overflow-x: auto;
  tab-size: 4;
  text-align: left;
}

.zf-math :deep(.zf-code-block:first-child) {
  margin-top: 2px;
}

.zf-math :deep(.zf-code-block code) {
  font-family: inherit;
  white-space: pre;
}

.zf-math :deep(.zf-code-inline) {
  padding: 1px 5px;
  margin: 0 2px;
  background: #f1f5f9;
  border: 1px solid #e2e8f0;
  border-radius: 4px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace;
  font-size: 0.92em;
  color: #0f172a;
}

.zf-math :deep(.zf-code-blank) {
  display: inline-block;
  min-width: 2.6em;
  border-bottom: 1.5px solid #334155;
  color: transparent;
  line-height: 1;
  vertical-align: -2px;
}
</style>
