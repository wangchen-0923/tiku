<script setup lang="ts">
/**
 * 页头 —— 全站唯一实现（`docs/tech/38-前端元素普查与收敛清单.md` §3.1）。
 *
 * ★★ 为什么要有它：
 *   替换前有 **13 个视图各写一份 `.page-title`**，演化出 6 种写法（有的漏 color、
 *   有的漏 margin、有的硬编码 600 绕过令牌）；另有 3 个页面（阅卷 / 试卷导出 / 设置）
 *   根本没写，一直用浏览器默认 `h1` —— 比别的页面大一圈，谁也没发现。
 *
 * ★ 现在标题样式收在 `app.css` 的 `.zf-page-title`（唯一定义），
 *   本组件只负责**结构**：标题 + 说明 + 右侧动作，间距与对齐不再由各页自己算。
 *
 * ★★ 说明槽位**位置保留**：`desc` 为空时不渲染 `<p>`，但标题的基线由
 *   `.zf-page-head` 的 `align-items: flex-start` 保证，不会因为有没有说明而上下跳。
 *
 * ★ 不提供 `#extra` 之类的自由区：需要挂 Tab、统计条时，放在 PageHeader 的
 *   下一个兄弟节点，而不是塞进页头 —— 否则页头会重新变成"每页长得不一样"。
 */
withDefaults(
  defineProps<{
    /** 主标题。需要内嵌标签/变量时改用 `#title` 插槽 */
    title?: string
    /** 说明文字，一句话。需要粗体/链接时改用 `#desc` 插槽 */
    desc?: string
  }>(),
  { title: '', desc: '' },
)
</script>

<template>
  <header class="zf-page-head">
    <div class="zf-page-head__main">
      <h1 class="zf-page-title">
        <slot name="title">{{ title }}</slot>
      </h1>
      <p v-if="desc || $slots.desc" class="zf-page-desc">
        <slot name="desc">{{ desc }}</slot>
      </p>
    </div>
    <div v-if="$slots.actions" class="zf-page-head__acts">
      <slot name="actions" />
    </div>
  </header>
</template>
