<script setup lang="ts">
/**
 * 手机取景台：摄像头 → 实时四角检测 → 连续稳定后自动抓拍。
 *
 * ★ 这里**没有快门按钮**（这是产品要求：识别到定位点就自动采集）。
 *   所以「为什么一直没拍」必须在画面上说清楚——每一帧都给出具体原因
 *   （「太远了」「左右出画了」），而不是一个转圈的「检测中…」。
 *   老师站在教室后排举着手机，看不到控制台，只能看这一行字。
 *
 * ★ 抓拍只 emit `capture`，**不自己上传**：质检、上传、重试、挂载
 *   都由 CollectView 统一管。组件只管「看见→拍下」。
 */

import { onBeforeUnmount, onMounted, ref, watch } from 'vue'

import {
  CardAnchorDetector,
  StabilityGate,
  grabFrame,
  type Quad,
} from '@/utils/cardAnchorDetect'

const props = withDefaults(
  defineProps<{
    /** 上传/质检期间暂停检测，避免连拍 */
    paused?: boolean
    /** 连续多少帧通过才拍 */
    gateFrames?: number
    /** 关掉整个循环（例如令牌失效） */
    active?: boolean
  }>(),
  { paused: false, gateFrames: 3, active: true },
)

const emit = defineEmits<{
  /**
   * ★ 连**这一帧的画布**一起给出去，不让父组件自己去 video 上再抓一次：
   *   两次抓帧之间手可能已经动了，质检的就不再是通过定位的那一帧了。
   */
  (e: 'capture', payload: {
    canvas: HTMLCanvasElement
    quad: Quad
    anchorPx: number
    detectWidth: number
  }): void
  (e: 'status', text: string): void
}>()

const videoEl = ref<HTMLVideoElement | null>(null)
const overlayEl = ref<HTMLCanvasElement | null>(null)

const cameraError = ref('')
const hint = ref('正在打开相机…')
const ratio = ref('4 / 3')
const stable = ref(0)
const required = ref(props.gateFrames)
const found = ref(0)

const detector = new CardAnchorDetector()
const gate = new StabilityGate(props.gateFrames)

let stream: MediaStream | null = null
let timer: number | null = null
let holding = false
let disposed = false

function drawOverlay(quad: Quad | undefined, ok: boolean): void {
  const cv = overlayEl.value
  if (!cv) return
  const ctx = cv.getContext('2d')
  if (!ctx) return
  if (cv.width !== detector.w || cv.height !== detector.h) {
    cv.width = detector.w
    cv.height = detector.h
  }
  ctx.clearRect(0, 0, cv.width, cv.height)
  if (!quad) return
  const pts = quad.map((p) => ({ x: p.x * cv.width, y: p.y * cv.height }))
  ctx.lineWidth = Math.max(3, cv.width / 120)
  ctx.strokeStyle = ok ? '#22c55e' : 'rgba(255,255,255,0.75)'
  ctx.beginPath()
  ctx.moveTo(pts[0].x, pts[0].y)
  for (let i = 1; i < 4; i += 1) ctx.lineTo(pts[i].x, pts[i].y)
  ctx.closePath()
  ctx.stroke()
  if (ok) {
    // 四个角点实心圆，让「转正了」这件事一眼可见
    ctx.fillStyle = '#22c55e'
    for (const p of pts) {
      ctx.beginPath()
      ctx.arc(p.x, p.y, Math.max(5, cv.width / 80), 0, Math.PI * 2)
      ctx.fill()
    }
  }
}

/**
 * ★★ 这里**不能**用「`!paused && !holding` 才排下一次」的写法：
 *   `paused` 是父组件下发的，父组件把 `busy` 置回 false 之后，子组件的
 *   props 要等父组件重渲染才更新，`resume()` 里读到的可能还是旧值。
 *   第一版就是这样，结果「拍完第一张后再也不拍第二张」——界面不报错，
 *   只是举着手机一直没反应。现在暂停期间也继续排队（250ms 空转），
 *   父组件一放开，下一拍就自己醒过来。
 */
function tick(): void {
  timer = null
  if (disposed || !props.active) return
  // 暂停（正在上传/质检）时不跑检测，但要继续排队：
  // 靠父组件调 `resume()` 恢复是不可靠的（props 更新晚一拍），必须自己会醒。
  if (props.paused || holding || cameraError.value) {
    schedule(250)
    return
  }
  const v = videoEl.value
  if (!v || v.readyState < 2) {
    hint.value = '相机还没准备好'
    schedule()
    return
  }

  const res = detector.detect(v)
  found.value = res.candidates
  const pass = gate.push(res.ok, res.reason)
  stable.value = gate.progress.hit
  required.value = gate.progress.required
  drawOverlay(res.quad, res.ok && pass)

  if (pass) {
    holding = true
    emit('capture', {
      canvas: grabFrame(v),
      quad: res.quad as Quad,
      anchorPx: res.anchorPx,
      detectWidth: detector.w,
    })
    hint.value = '已自动采集'
    emit('status', hint.value)
    schedule()
    return
  }

  if (res.ok) {
    hint.value = `对准了，稳住 ${stable.value}/${required.value}`
  } else {
    hint.value = res.reason
  }
  emit('status', hint.value)
  schedule()
}

function schedule(delay = 120): void {
  if (disposed || timer !== null) return
  if (!props.active) return
  // ★ 120ms 一帧（约 8fps）：长边 960 的连通域扫描在本机 < 5ms，
  //   再快只是多耗电；再慢会让「稳住 3 帧」等太久。
  timer = window.setTimeout(tick, delay)
}

function stopLoop(): void {
  if (timer !== null) {
    window.clearTimeout(timer)
    timer = null
  }
}

/**
 * 恢复拍摄（父组件在上传/质检结束后调用）。
 *
 * ★ 必须由父组件显式调用，不能靠 `paused` 变 false 自动恢复：
 *   连拍失控的代价是几十张重复图上传（后端虽有 sha256 去重，
 *   但流量与电量是老师付的）。
 */
function resume(): void {
  holding = false
  gate.reset()
  stable.value = 0
  schedule()
}

defineExpose({ resume })

function describeCameraError(e: unknown): string {
  const name = (e as { name?: string })?.name || ''
  if (name === 'NotAllowedError' || name === 'SecurityError') {
    return '浏览器拒绝了摄像头权限。请在地址栏左侧的图标里允许摄像头，然后刷新页面。'
  }
  if (name === 'NotFoundError' || name === 'OverconstrainedError') {
    return '这台设备上没找到摄像头。'
  }
  if (name === 'NotReadableError') {
    return '摄像头被别的应用占用了（比如相机、视频通话），请先关掉它们再刷新。'
  }
  return `无法打开摄像头：${name || String(e)}`
}

async function openCamera(): Promise<void> {
  cameraError.value = ''
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: false,
      video: {
        facingMode: { ideal: 'environment' },
        width: { ideal: 1920 },
        height: { ideal: 1080 },
      },
    })
  } catch (e) {
    cameraError.value = describeCameraError(e)
    hint.value = cameraError.value
    return
  }
  if (disposed) {
    stream.getTracks().forEach((t) => t.stop())
    return
  }
  const v = videoEl.value
  if (!v) return
  v.srcObject = stream
  try {
    await v.play()
  } catch {
    // 部分浏览器要用户手势才能 play；autoplay + muted 通常够，失败也不致命
  }
  const vw = v.videoWidth || 640
  const vh = v.videoHeight || 480
  ratio.value = `${vw} / ${vh}`
  hint.value = '把答题卡的四角黑块放进画面'
  emit('status', hint.value)
  schedule()
}

onMounted(() => { void openCamera() })

onBeforeUnmount(() => {
  disposed = true
  stopLoop()
  stream?.getTracks().forEach((t) => t.stop())
  stream = null
})

// 暂停恢复由父组件调 `resume()`；这里只处理「彻底停掉」的情形
watch(() => props.active, (on) => {
  if (!on) stopLoop()
  else schedule()
})
</script>

<template>
  <div class="stage" :style="{ aspectRatio: ratio }">
    <video
      ref="videoEl"
      class="stage__video"
      autoplay
      muted
      playsinline
    />
    <canvas ref="overlayEl" class="stage__overlay" />
    <!-- 取景框：告诉老师「整张卡要放进这个范围」 -->
    <div class="stage__frame" />
    <div class="stage__hint" :class="{ 'is-bad': !!cameraError }">
      {{ hint }}
    </div>
    <div v-if="found > 0 && !cameraError" class="stage__badge">
      找到 {{ found }} 个角标
    </div>
  </div>
</template>

<style scoped>
.stage {
  position: relative;
  width: 100%;
  background: #000;
  overflow: hidden;
  border-radius: var(--zf-radius-md, 8px);
}

.stage__video {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  /* ★ 容器比例已跟随视频，用 fill 而不是 cover：
     cover 会裁掉边缘，而「四边距画面边缘 ≥3%」的判据是按完整画面算的，
     裁掉之后老师的取景框与算法看到的画面就不是同一块了。 */
  object-fit: fill;
}

.stage__overlay {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  pointer-events: none;
}

.stage__frame {
  position: absolute;
  inset: 6%;
  border: 2px dashed rgba(255, 255, 255, 0.55);
  border-radius: 6px;
  pointer-events: none;
}

.stage__hint {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  padding: 10px 14px;
  font-size: 14px;
  line-height: 1.4;
  color: #fff;
  background: linear-gradient(transparent, rgba(0, 0, 0, 0.72));
}

.stage__hint.is-bad {
  background: rgba(153, 27, 27, 0.92);
}

.stage__badge {
  position: absolute;
  top: 10px;
  left: 12px;
  padding: 2px 8px;
  font-size: 12px;
  color: #fff;
  background: rgba(0, 0, 0, 0.55);
  border-radius: 10px;
}
</style>
