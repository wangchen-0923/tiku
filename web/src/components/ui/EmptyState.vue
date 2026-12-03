<script setup lang="ts">
/**
 * 空状态 —— 全站唯一实现（见 `docs/tech/38-前端元素普查与收敛清单.md` §3.2）。
 *
 * ★★ 为什么要有这个组件：
 *   替换前全站有 **64 处空状态、三套机制**（`zf-empty` 40 / `el-empty` 21 /
 *   文件内自写类名 3，精确口径见文档 38 §2.2）。同一个"还没有数据"，
 *   有的带插画、有的只有一行灰字、有的自己写了个 `qb-empty`。
 *   老师在不同页面看到不同长相，会以为系统坏了。
 *
 * ★★ 两种 tone，不是两种样式偏好，是两种语义：
 *
 *   `plain`（默认）—— **附属数据为空**。只陈述事实，例如「还没有考试成绩」。
 *     这种情况**不允许**出现按钮：一个没有数据的角落，塞按钮只会增加噪音。
 *
 *   `guide` —— **主流程入口为空**。必须告诉老师下一步做什么，并给一个动作，
 *     例如「你还没有自己的课程树」+ 说明 + 「去知识体系管理」。
 *     判断依据：这个空状态是否挡住了某条主流程？挡住了就是 guide。
 *
 * ★ 视觉上 `plain` 完全沿用全局 `.zf-empty`（padding 32/16、13px、tertiary），
 *   所以从 `<div class="zf-empty">` 换过来**像素级不变**。
 *   `guide` 在此基础上加强标题并右居中动作区。
 *
 * ★ 不提供 `loading` 属性：把「读取中…」塞进空状态是另一处历史问题
 *   （表格空槽同时承担加载提示），属于行为改动，不在本次纯收敛范围内。
 */
withDefaults(
  defineProps<{
    /** 语义档位。`plain`=附属数据为空；`guide`=主流程入口为空 */
    tone?: 'plain' | 'guide'
    /** 主文案。一句话，不加句号也可以，保持各页原文案 */
    text?: string
    /** 仅 `guide` 用：简单动作的按钮文案；复杂动作请用 `#action` 插槽 */
    actionText?: string
    /** 仅 `guide` 用：按钮类型，默认 primary */
    actionType?: 'primary' | 'default'
  }>(),
  { tone: 'plain', text: '', actionText: '', actionType: 'primary' },
)

const emit = defineEmits<{
  /** 点击内置按钮时触发。跳转逻辑由调用方决定，组件不认识 router */
  (e: 'action'): void
}>()
</script>

<template>
  <div class="zf-empty" :class="`zf-empty--${tone}`">
    <p v-if="text" class="zf-empty__text">{{ text }}</p>

    <!-- 补充说明（guide 用）。限宽 520px，避免长段文字横跨整屏 -->
    <div v-if="$slots.default" class="zf-empty__extra">
      <slot />
    </div>

    <!-- 多个并列动作（题库空态的「粘贴导入 / AI 出题 / 手动新建」）。
         ★ 与下面单动作的 `#action` 互斥：同时给时以 `#actions` 为准 ——
           一个空态里既摆三张卡又摆一个按钮，老师不知道点哪个。
         ★ 三张卡由调用方自己排（这里只管居中与间距），因为「入口长什么样」
           属于业务，不属于空状态组件。 -->
    <div v-if="$slots.actions" class="zf-empty__acts">
      <slot name="actions" />
    </div>

    <div
      v-else-if="$slots.action || (tone === 'guide' && actionText)"
      class="zf-empty__act"
    >
      <slot name="action">
        <el-button :type="actionType" @click="emit('action')">
          {{ actionText }}
        </el-button>
      </slot>
    </div>
  </div>
</template>

<style scoped>
.zf-empty__text {
  margin: 0;
}

.zf-empty--guide {
  padding: var(--zf-space-10) var(--zf-space-4);
}

.zf-empty--guide .zf-empty__text {
  color: var(--zf-text-primary);
  font-size: var(--zf-text-base);
  font-weight: var(--zf-weight-medium);
}

.zf-empty__extra {
  /* 600px 是"一行放得下 ~50 个 12px 汉字"的宽度。
     ★ 不要设成 520：中文会在任意两字之间断行，窄一档就会把"新建"拆成
       「先新 / 建」，或把末尾两三个字挤成孤行 —— 两种都很难看。
       宁可让说明保持一行，也不要为省宽度牺牲断词。 */
  max-width: 600px;
  margin: var(--zf-space-2) auto 0;
  line-height: var(--zf-leading-normal);
}

.zf-empty__extra :deep(p) {
  margin: 0;
}

.zf-empty__act {
  display: flex;
  justify-content: center;
  gap: var(--zf-space-2);
  margin-top: var(--zf-space-4);
}

/* 多动作区：本身只管宽度与居中，卡片样式由调用方给 */
.zf-empty__acts {
  display: flex;
  justify-content: center;
  flex-wrap: wrap;
  gap: var(--zf-space-3);
  margin-top: var(--zf-space-4);
}
</style>
