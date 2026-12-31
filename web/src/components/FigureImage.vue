<script setup lang="ts">
/**
 * 图库图片（带缓存与占位）。
 *
 * ★ 只做三件事：取 blob 链接、按原图比例占好位、失败给重试。
 *   尺寸/边框/圆角由调用方用 CSS 控制 —— 组件里写死会让图库网格与
 *   族编辑器两边打架。
 *
 * ★★ 两种取法（二选一，`contentUrl` 优先）：
 *   · `assetId`    —— 本校的图，走 `/media/assets/{id}/content/`
 *   · `contentUrl` —— 后端指定的出图路径。**公共题配图必须用这个**：
 *     它们的 asset 归平台机构，本校端点读不到；而且 `assetId` 只在
 *     机构内唯一，公共题的 12 号图和本校的 12 号图是两个文件。
 *
 * ★★ 比例为什么重要：老师的图是手机拍的，长宽比从 3:4 到 16:9 都有。
 *   不占位就是「先塌成一团、再跳成一片」，一屏 30 张时页面会连跳十几次，
 *   点错卡片是常事。所以占位比例取 `width/height`，拿不到才退化成 4:3。
 */
import { computed, onUnmounted, ref, watch } from 'vue'

import { invalidateFigureImage, loadFigureImage } from '@/utils/figureImage'

const props = withDefaults(
  defineProps<{
    assetId?: number | null
    /** 后端给的出图路径；有值时优先于 `assetId` */
    contentUrl?: string | null
    /** 原图像素宽高，用于占位；未知时留空 */
    width?: number | null
    height?: number | null
    alt?: string
    /** `contain` 保证图不被裁（技术图裁掉一条线就画错了） */
    fit?: 'contain' | 'cover'
    /** 卷面自然尺寸模式：按原图比例渲染（不强行撑满框），配合正片叠底融入纸面 */
    natural?: boolean
  }>(),
  {
    assetId: null,
    contentUrl: null,
    width: null,
    height: null,
    alt: '',
    fit: 'contain',
    natural: false,
  },
)

const src = ref('')
const failed = ref(false)
const loading = ref(false)
/** 只认最后一次请求，防止快速切换时旧图覆盖新图 */
let seq = 0

/** 当前的取法：`contentUrl` 优先，其次 `assetId`。空 = 没有图。 */
const source = computed<number | string | null>(
  () => props.contentUrl || props.assetId || null,
)

const ratio = computed(() => {
  const w = props.width
  const h = props.height
  if (w && h && w > 0 && h > 0) {
    // ★ 限幅：极端细长的图（整张装配图截一条）会把格子撑成一像素高，
    //   网格就崩了。超出 1:3 的一律按 1:3 显示，靠 `object-fit` 兜住。
    const r = w / h
    return Math.min(Math.max(r, 1 / 3), 3)
  }
  return 4 / 3
})

async function run(target: number | string | null): Promise<void> {
  const cur = ++seq
  src.value = ''
  failed.value = false
  if (!target) return
  loading.value = true
  try {
    const url = await loadFigureImage(target)
    if (cur !== seq) return
    src.value = url
  } catch {
    if (cur === seq) failed.value = true
  } finally {
    if (cur === seq) loading.value = false
  }
}

function retry(): void {
  if (source.value !== null) invalidateFigureImage(source.value)
  void run(source.value)
}

watch(source, (s) => void run(s), { immediate: true })

onUnmounted(() => {
  // ★ 只作废「本组件这次请求」，**不 revoke 链接** —— 链接是全局共享的，
  //   revoke 会让同一张图在列表别处也变空。
  seq += 1
})
</script>

<template>
  <div
    class="fig"
    :class="{ 'is-natural': natural }"
    :style="natural ? undefined : { aspectRatio: String(ratio) }"
  >
    <img
      v-if="src"
      class="fig__img"
      :src="src"
      :alt="alt"
      :style="{ objectFit: fit }"
      draggable="false"
    />
    <div v-else-if="failed" class="fig__fail">
      <span>加载失败</span>
      <button type="button" class="fig__retry" @click.stop="retry">重试</button>
    </div>
    <div v-else class="fig__skeleton" :class="{ 'is-idle': !loading }" />
  </div>
</template>

<style scoped>
.fig {
  position: relative;
  width: 100%;
  overflow: hidden;
  background: var(--zf-bg-subtle);
  border-radius: var(--zf-radius-sm);
}

.fig__img {
  display: block;
  width: 100%;
  height: 100%;
}

.fig.is-natural {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: auto;
  max-width: 100%;
  background: transparent;
  border-radius: 0;
  overflow: visible;
}
.fig.is-natural .fig__img {
  width: auto;
  height: auto;
  max-width: 100%;
  max-height: inherit;
  mix-blend-mode: multiply;
}
.fig.is-natural .fig__skeleton,
.fig.is-natural .fig__fail {
  position: relative;
  min-width: 120px;
  min-height: 72px;
}

.fig__skeleton {
  position: absolute;
  inset: 0;
  background: linear-gradient(
    90deg,
    var(--zf-bg-subtle) 25%,
    var(--zf-bg-hover) 37%,
    var(--zf-bg-subtle) 63%
  );
  background-size: 400% 100%;
  animation: fig-shimmer 1.4s ease-in-out infinite;
}

/* ★ 还没有 assetId（空槽位）时不要动 —— 一直在闪的空槽位看着像在加载。 */
.fig__skeleton.is-idle {
  animation: none;
  background: var(--zf-bg-subtle);
}

@keyframes fig-shimmer {
  0% {
    background-position: 100% 50%;
  }
  100% {
    background-position: 0 50%;
  }
}

.fig__fail {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-1);
  align-items: center;
  justify-content: center;
  font-size: 12px;
  color: var(--zf-text-tertiary);
}

.fig__retry {
  padding: 2px 8px;
  font-size: 12px;
  color: var(--zf-brand);
  cursor: pointer;
  background: none;
  border: 1px solid var(--zf-brand-border);
  border-radius: var(--zf-radius-xs);
}

.fig__retry:hover {
  background: var(--zf-brand-subtle);
}
</style>
