/**
 * 答题卡四角定位块识别（纯 Canvas，不引 OpenCV.js）。
 *
 * ★★ 为什么不引 OpenCV.js：8MB 的 wasm 在手机 4G 上下载要十几秒，
 *   而我们要找的是「纸上四个已知大小的小黑方块」——一个 Otsu + 连通域
 *   就够。装 CV 库换来的是更长的白屏和更多的内存峰值（低端安卓 2GB）。
 *
 * ★★★ 两个容易写错、写错了又不报错的地方：
 *
 *   1. **所有几何量必须在像素空间算，不能在归一化空间算。**
 *      归一化到 0–1 后，一个正方形会变成「画布宽高比」的矩形：16:9 的
 *      检测画布上它变成 1.778:1，内角从 90° 变成 60.6°，`60–120°`
 *      的判据全部失效，而且是**静默**失效。所以本文件内部一律用像素
 *      坐标，只在返回前归一化。
 *
 *      ★ 同理，**检测画布的比例必须等于摄像头出图的比例**。
 *      第一版把画布写死 480×270，遇到 4:3 的手机摄像头（很常见）时
 *      `drawImage` 会把画面横向拉宽 1.33 倍：矩形仍是矩形、内角仍是 90°，
 *      所以判据不会报错——但「对边比 0.7–1.4」和后面的倾斜校验会算错，
 *      属于典型的**看起来能跑**的错。现在按 `videoWidth/videoHeight`
 *      建画布，长边锁 480。
 *
 *   2. **面积占比的上下界必须自洽。** 方案 4.4 写的是「面积占 0.10%–1.5%」，
 *      但同一张表又允许「卡片面积占画面 30%–90%」：按 480×270、
 *      卡片只占画面 40% 宽来算，6mm 的角标宽度只有 5.5px、面积约 30px²，
 *      也就是 0.023% —— 比下界小 4 倍，**永远检不出来**。
 *      这里改成「宽带上界筛 + 四个角标尺寸相近（max/min ≤ 1.8）」，
 *      尺度无关，比一个写死的占比区间稳得多。
 */

export interface Pt {
  x: number
  y: number
}

/** 四个角，顺序固定：左上、右上、右下、左下（归一化 0–1）。 */
export type Quad = [Pt, Pt, Pt, Pt]

export interface DetectResult {
  ok: boolean
  /** 归一化四角；`ok=false` 时可能仍有部分值，仅供调试画框 */
  quad?: Quad
  /** 未通过的原因（直接给老师看，所以要说得具体） */
  reason: string
  /** 角标在小画布上的平均边长（px），质检要用它换算到全分辨率 */
  anchorPx: number
  /** 本帧找到的候选黑块数（界面显示「正在找角标 2/4」） */
  candidates: number
  /**
   * 调试用：按象限列出候选块（`{x,y,size}`，像素坐标）。
   *
   * ★ 只在 `detectSource(..., {debug:true})` 时填。留着它的原因是
   *   「为什么没检出」在真机上千奇百怪（拍到了桌沿、纸皱了、反光），
   *   没有这一层就只能靠猜着改阈值。生产路径不用它，零开销。
   */
  debugSlots?: { x: number; y: number; size: number }[][]
}

/**
 * 检测画布**长边**上限。短边按摄像头实际比例算，见文件头第 1 条。
 *
 * ★★ 这个值不能凭感觉取小。6mm 的角标在 A4 卡上只占页高的 2%：
 *   1080p 的取景里它是 21px，降到 640 只剩 7px——降采样是**区域平均**，
 *   7px 的方块边缘会被平均成灰，Otsu 之后直接掉出二值图。
 *   实测（`scripts/verify_anchor_detect.js` 的 D0）在 640 下四个角标
 *   只检出 3 个，而且丢的是哪一个是随机的（取决于网格对齐）。
 *   960 时角标是 10.5px，四个都稳；代价是一帧 96 万像素的连通域扫描。
 */
export const DETECT_MAX_LONG = 960

/** 候选黑块面积占画面的比例区间。下界放到能容下 4px 的方块。 */
const AREA_MIN = 0.0001
const AREA_MAX = 0.02
/** 外接矩形长宽比（正方形为 1） */
const ASPECT_MIN = 0.55
const ASPECT_MAX = 1.8
/** 实心度 = 面积 / 外接矩形面积 */
const SOLIDITY_MIN = 0.72
/** 腐蚀后仍为黑的像素占比（挡住细线、边框、笔迹划痕） */
const ERODED_MIN = 0.25
/**
 * 四个角标尺寸的相似度：最大/最小。
 * ★ 真卡上角标（6mm）通常比填涂框（2–3mm）大，所以 1.8 足够宽松；
 *   它挡的是「一个角标 + 一个黑板擦/桌沿」这种混搭。
 */
const SIZE_RATIO_MAX = 1.8

/**
 * 四角围成的面积占画面比例。
 *
 * ★★ 方案 4.4 写的是「卡片面积占画面 30%–90%」，但**判据的对象不是卡片，
 *   是四个角标围成的四边形**——它比纸面小一圈，小掉的那一圈就是页边距：
 *
 *     20mm 边距的 A4 卡，角标四边形 = 170×257 / (210×297) = 卡面的 70%
 *     30mm 边距（允许的最大值）= 150×237 / (210×297) = 57%
 *     12mm 边距（允许的最小值）= 186×273 / (210×297) = 81%
 *
 *   所以「卡片占画面 25%–92%」换算到四边形是 14%–78%。直接沿用
 *   30%–92% 的后果是：一张**占画面 96% 高**的卡会被判「太远」，
 *   而老师明明已经把卡怼到镜头前了（`fake_card.png` 上实测 24%，
 *   第一版就卡在这里）。
 */
const QUAD_AREA_MIN = 0.14
const QUAD_AREA_MAX = 0.80
const ANGLE_MIN = 60
const ANGLE_MAX = 120
const OPPOSITE_RATIO_MAX = 1.4
const MARGIN_MIN = 0.03

/** ★ 故意不叫 `Blob`：那会和 DOM 的 `Blob` 撞名，`Promise<Blob>` 会被
 *  解析成这个 interface，`toBlob` 的回调就全类型错。 */
interface DarkBlob {
  /** 连通域编号（= 本帧 `label` 里的值）。腐蚀判定要靠它认自己人 */
  id: number
  area: number
  minX: number
  minY: number
  maxX: number
  maxY: number
  cx: number
  cy: number
  eroded: number
}

/** Otsu 阈值（灰度直方图）。 */
function otsuThreshold(hist: Uint32Array, total: number): number {
  let sum = 0
  for (let i = 0; i < 256; i += 1) sum += i * hist[i]
  let sumB = 0
  let wB = 0
  let best = -1
  let thr = 127
  for (let t = 0; t < 256; t += 1) {
    wB += hist[t]
    if (wB === 0) continue
    const wF = total - wB
    if (wF === 0) break
    sumB += t * hist[t]
    const mB = sumB / wB
    const mF = (sum - sumB) / wF
    const between = wB * wF * (mB - mF) * (mB - mF)
    if (between > best) {
      best = between
      thr = t
    }
  }
  return thr
}

function cross(o: Pt, a: Pt, b: Pt): number {
  return (a.x - o.x) * (b.y - o.y) - (a.y - o.y) * (b.x - o.x)
}

function dist(a: Pt, b: Pt): number {
  return Math.hypot(a.x - b.x, a.y - b.y)
}

/** 把四个点按「绕质心的顺时针顺序」排好，并从左上角起步。 */
function orderQuad(pts: Pt[]): Pt[] {
  const cx = pts.reduce((s, p) => s + p.x, 0) / pts.length
  const cy = pts.reduce((s, p) => s + p.y, 0) / pts.length
  const sorted = [...pts].sort(
    (a, b) => Math.atan2(a.y - cy, a.x - cx) - Math.atan2(b.y - cy, b.x - cx),
  )
  // atan2 从 -π 起算，起点不一定是左上角：找 x+y 最小的那个转过去
  let start = 0
  let best = Infinity
  for (let i = 0; i < sorted.length; i += 1) {
    const s = sorted[i].x + sorted[i].y
    if (s < best) {
      best = s
      start = i
    }
  }
  const out: Pt[] = []
  for (let i = 0; i < 4; i += 1) out.push(sorted[(start + i) % 4])
  return out
}

/** 四边形几何校验。**全部在像素空间**（见文件头第 1 条）。 */
function validateQuad(
  q: Pt[],
  frameW: number,
  frameH: number,
): { ok: boolean; reason: string } {
  // 凸性：四个叉积同号
  let pos = 0
  let neg = 0
  for (let i = 0; i < 4; i += 1) {
    const c = cross(q[i], q[(i + 1) % 4], q[(i + 2) % 4])
    if (c > 0) pos += 1
    else if (c < 0) neg += 1
  }
  if (pos > 0 && neg > 0) return { ok: false, reason: '四个角标没围成一个凸四边形' }

  // 内角 60–120°
  for (let i = 0; i < 4; i += 1) {
    const prev = q[(i + 3) % 4]
    const cur = q[i]
    const next = q[(i + 1) % 4]
    const v1 = { x: prev.x - cur.x, y: prev.y - cur.y }
    const v2 = { x: next.x - cur.x, y: next.y - cur.y }
    const n1 = Math.hypot(v1.x, v1.y)
    const n2 = Math.hypot(v2.x, v2.y)
    if (n1 === 0 || n2 === 0) return { ok: false, reason: '角标重叠了' }
    const cos = Math.max(-1, Math.min(1, (v1.x * v2.x + v1.y * v2.y) / (n1 * n2)))
    const deg = (Math.acos(cos) * 180) / Math.PI
    if (deg < ANGLE_MIN || deg > ANGLE_MAX) {
      return { ok: false, reason: '拍得太斜了，请正对答题卡' }
    }
  }

  // 对边长度比
  const top = dist(q[0], q[1])
  const bottom = dist(q[3], q[2])
  const left = dist(q[0], q[3])
  const right = dist(q[1], q[2])
  for (const [a, b] of [[top, bottom], [left, right]] as const) {
    const lo = Math.min(a, b)
    const hi = Math.max(a, b)
    if (lo <= 0 || hi / lo > OPPOSITE_RATIO_MAX) {
      return { ok: false, reason: '拍得太斜了，请正对答题卡' }
    }
  }

  // 面积占画面 30%–90%
  let area2 = 0
  for (let i = 0; i < 4; i += 1) {
    const a = q[i]
    const b = q[(i + 1) % 4]
    area2 += a.x * b.y - b.x * a.y
  }
  const frac = Math.abs(area2) / 2 / (frameW * frameH)
  if (frac < QUAD_AREA_MIN) return { ok: false, reason: '太远了，请把答题卡拍满整个画面' }
  if (frac > QUAD_AREA_MAX) return { ok: false, reason: '太近了，请把整张卡放进框里' }

  // 四边距画面边缘 ≥3%
  const xs = q.map((p) => p.x)
  const ys = q.map((p) => p.y)
  const mx = frameW * MARGIN_MIN
  const my = frameH * MARGIN_MIN
  if (Math.min(...xs) < mx || Math.max(...xs) > frameW - mx) {
    return { ok: false, reason: '左右两边出画了，请把整张卡放进框里' }
  }
  if (Math.min(...ys) < my || Math.max(...ys) > frameH - my) {
    return { ok: false, reason: '上下两边出画了，请把整张卡放进框里' }
  }
  return { ok: true, reason: '' }
}

/**
 * 检测器。持有离屏 canvas 与复用缓冲区（每帧新建 Int32Array 会疯狂 GC）。
 *
 * ★ 画幅**在第一次 detect 时按摄像头比例确定**，之后固定：
 *   每帧变尺寸会让缓冲区反复重建，也会让「稳定 3 帧」比较的坐标系漂移。
 */
export class CardAnchorDetector {
  private canvas: HTMLCanvasElement | null = null
  private ctx: CanvasRenderingContext2D | null = null
  private gray = new Uint8Array(0)
  private label = new Int32Array(0)
  private stack = new Int32Array(0)
  private hist = new Uint32Array(256)

  /** 检测画布尺寸（跟随摄像头比例，长边 = `DETECT_MAX_LONG`） */
  w = 0
  h = 0

  /** 当前画布是否已就绪（界面用它决定要不要画遮罩） */
  get ready(): boolean {
    return this.w > 0 && this.h > 0
  }

  reset(): void {
    this.label.fill(-1)
  }

  private ensureSize(vw: number, vh: number): void {
    if (this.w > 0) return
    const long = DETECT_MAX_LONG
    if (vw >= vh) {
      this.w = long
      this.h = Math.max(1, Math.round((long * vh) / vw))
    } else {
      this.h = long
      this.w = Math.max(1, Math.round((long * vw) / vh))
    }
    const n = this.w * this.h
    this.gray = new Uint8Array(n)
    this.label = new Int32Array(n)
    this.stack = new Int32Array(n)
    this.canvas = document.createElement('canvas')
    this.canvas.width = this.w
    this.canvas.height = this.h
    this.ctx = this.canvas.getContext('2d', { willReadFrequently: true })
  }

  /**
   * 取一帧做检测。`video` 必须已有有效尺寸。
   *
   * ★ 只转发到 `detectSource`：留一个测试缝，可以用一张合成图跑同一套
   *   判据（没有摄像头也能验证阈值，见 `scripts/verify_anchor_detect.js`）。
   */
  detect(video: HTMLVideoElement): DetectResult {
    return this.detectSource(
      video, video.videoWidth, video.videoHeight, '相机还没准备好',
    )
  }

  /**
   * 从任意画布源检测（视频、canvas、img 都行）。
   *
   * @param width/height 源的像素尺寸（`HTMLVideoElement` 用 `videoWidth`）
   * @param emptyReason 尺寸为 0 时给用户看的话
   */
  detectSource(
    source: CanvasImageSource,
    width: number,
    height: number,
    emptyReason = '画面还没准备好',
    opts: { debug?: boolean } = {},
  ): DetectResult {
    let debugSlots: { x: number; y: number; size: number }[][] | undefined
    const fail = (reason: string, candidates = 0): DetectResult => ({
      ok: false, reason, anchorPx: 0, candidates, debugSlots,
    })

    if (!width || !height) {
      return fail(emptyReason)
    }
    this.ensureSize(width, height)

    const ctx = this.ctx
    if (!ctx || !this.canvas) return fail('浏览器不支持 Canvas 2D')

    const W = this.w
    const H = this.h
    const total = W * H
    ctx.drawImage(source, 0, 0, W, H)

    let img: ImageData
    try {
      img = ctx.getImageData(0, 0, W, H)
    } catch {
      // 跨域视频会污染画布（本应用不该出现，但别让它变成白屏）
      return fail('画面读取失败，请刷新页面重试')
    }

    const px = img.data
    const gray = this.gray
    this.hist.fill(0)
    for (let i = 0, p = 0; i < total; i += 1, p += 4) {
      // 亮度：BT.601 权重，足够用于二值化
      const g = (px[p] * 77 + px[p + 1] * 150 + px[p + 2] * 29) >> 8
      gray[i] = g
      this.hist[g] += 1
    }
    const thr = otsuThreshold(this.hist, total)

    // ── 连通域（4 邻接，迭代式 flood fill）──
    const label = this.label
    label.fill(-1)
    const stack = this.stack
    const blobs: DarkBlob[] = []
    let compId = 0

    for (let start = 0; start < total; start += 1) {
      if (gray[start] > thr || label[start] !== -1) continue
      const id = compId
      compId += 1
      let sp = 0
      stack[sp] = start
      sp += 1
      label[start] = id

      let area = 0
      let minX = W
      let minY = H
      let maxX = -1
      let maxY = -1
      let sumX = 0
      let sumY = 0

      while (sp > 0) {
        sp -= 1
        const idx = stack[sp]
        const x = idx % W
        const y = (idx - x) / W
        area += 1
        sumX += x
        sumY += y
        if (x < minX) minX = x
        if (x > maxX) maxX = x
        if (y < minY) minY = y
        if (y > maxY) maxY = y

        if (x > 0) {
          const n = idx - 1
          if (gray[n] <= thr && label[n] === -1) {
            label[n] = id
            stack[sp] = n
            sp += 1
          }
        }
        if (x < W - 1) {
          const n = idx + 1
          if (gray[n] <= thr && label[n] === -1) {
            label[n] = id
            stack[sp] = n
            sp += 1
          }
        }
        if (y > 0) {
          const n = idx - W
          if (gray[n] <= thr && label[n] === -1) {
            label[n] = id
            stack[sp] = n
            sp += 1
          }
        }
        if (y < H - 1) {
          const n = idx + W
          if (gray[n] <= thr && label[n] === -1) {
            label[n] = id
            stack[sp] = n
            sp += 1
          }
        }
      }

      blobs.push({
        id, area, minX, minY, maxX, maxY,
        cx: sumX / area, cy: sumY / area, eroded: 0,
      })
    }

    // ── 粗筛：面积 / 长宽比 / 实心度 ──
    const coarse: number[] = []
    for (let i = 0; i < blobs.length; i += 1) {
      const b = blobs[i]
      const bw = b.maxX - b.minX + 1
      const bh = b.maxY - b.minY + 1
      const frac = b.area / total
      if (frac < AREA_MIN || frac > AREA_MAX) continue
      const ar = bw / bh
      if (ar < ASPECT_MIN || ar > ASPECT_MAX) continue
      if (b.area / (bw * bh) < SOLIDITY_MIN) continue
      coarse.push(i)
    }
    if (coarse.length < 4) {
      return fail('还没找到四个角标，把四个黑色方块放进框里', coarse.length)
    }

    // ── 腐蚀一遍：细线、笔迹划痕在这一步掉队 ──
    const solid: number[] = []
    for (const i of coarse) {
      const b = blobs[i]
      // ★ 用连通域编号认自己人：包围盒的角落往往不属于这块，不能拿它取标签
      const own = b.id
      let eroded = 0
      for (let y = b.minY + 1; y < b.maxY; y += 1) {
        for (let x = b.minX + 1; x < b.maxX; x += 1) {
          const idx = y * W + x
          if (label[idx] !== own) continue
          if (label[idx - 1] === own && label[idx + 1] === own
            && label[idx - W] === own && label[idx + W] === own) {
            eroded += 1
          }
        }
      }
      b.eroded = eroded
      if (eroded / b.area >= ERODED_MIN) solid.push(i)
    }
    if (solid.length < 4) {
      return fail('还没找到四个角标，把四个黑色方块放进框里', solid.length)
    }

    // ── 一象限一个：优先「离画面中心最远」的那块 ──
    //
    // ★★ 第一版取的是「每象限面积最大的那块」，在**真卡上会选错**：
    //    答题卡上填涂过的选项框（2–3mm 实心方块）和 6mm 的角标在同一
    //    象限里，一旦某个选项框在检测尺度上比角标大，选出来的「角」
    //    就落在题目区中间，四边形的内角/对边比全部判不过——老师看到的
    //    是「一直找不到四个角标」，而其实四个角标清清楚楚。
    //
    //    角标的定义就是「卡片的四个角」，所以判据应该是几何的：
    //    **离画面中心最远**。面积只用来兜底和校验「四个差不多大」。
    const halfW = W / 2
    const halfH = H / 2
    const cx0 = W / 2
    const cy0 = H / 2
    const bySlot: number[][] = [[], [], [], []]
    for (const i of solid) {
      const b = blobs[i]
      bySlot[(b.cy < halfH ? 0 : 2) + (b.cx < halfW ? 0 : 1)].push(i)
    }
    if (opts.debug) {
      debugSlots = bySlot.map((arr) => arr.map((i) => ({
        x: Math.round(blobs[i].cx),
        y: Math.round(blobs[i].cy),
        size: Math.round(Math.sqrt(blobs[i].area) * 10) / 10,
      })))
    }
    if (bySlot.some((arr) => arr.length === 0)) {
      const got = bySlot.filter((arr) => arr.length > 0).length
      return fail(`只找到 ${got} 个角标，请把整张卡放进框里`, solid.length)
    }
    const farOf = (i: number): number => {
      const b = blobs[i]
      return Math.hypot(b.cx - cx0, b.cy - cy0)
    }
    const farPick = bySlot.map(
      (arr) => arr.reduce((best, i) => (farOf(i) > farOf(best) ? i : best)),
    )
    const areaPick = bySlot.map(
      (arr) => arr.reduce((best, i) => (blobs[i].area > blobs[best].area ? i : best)),
    )

    // 两种选法各试一次：远的优先（几何正确），大了优先（角标被拍糊时兜底）
    // ★ 报错只报**首选策略**（远的那个）的原因。第一版每轮都覆盖
    //   `lastReason`，结果「四个角标都找到了、只是卡拍得远」会被后一轮
    //   的「拍得太斜了」盖掉——老师照着那句话去调角度，永远调不对。
    let firstReason = ''
    for (const cand of [farPick, areaPick]) {
      const sizes = cand.map((i) => Math.sqrt(blobs[i].area))
      const sMin = Math.min(...sizes)
      const sMax = Math.max(...sizes)
      if (sMin <= 0 || sMax / sMin > SIZE_RATIO_MAX) {
        if (!firstReason) firstReason = '角标大小差别太大，可能是误拍到了别的东西'
        continue
      }
      const raw: Pt[] = cand.map((i) => ({ x: blobs[i].cx, y: blobs[i].cy }))
      const ordered = orderQuad(raw)
      const geo = validateQuad(ordered, W, H)
      if (!geo.ok) {
        if (!firstReason) firstReason = geo.reason
        continue
      }
      const quad: Quad = [
        { x: ordered[0].x / W, y: ordered[0].y / H },
        { x: ordered[1].x / W, y: ordered[1].y / H },
        { x: ordered[2].x / W, y: ordered[2].y / H },
        { x: ordered[3].x / W, y: ordered[3].y / H },
      ]
      return {
        ok: true,
        quad,
        reason: '',
        anchorPx: sizes.reduce((s, v) => s + v, 0) / sizes.length,
        candidates: solid.length,
        debugSlots,
      }
    }
    return fail(firstReason || '四个角标没围成一个凸四边形', solid.length)
  }
}

// ──────────────────────────────────────────────────────────────
//  稳定判定
// ──────────────────────────────────────────────────────────────

/**
 * 连续 N 帧通过才允许抓拍。
 *
 * ★ 单帧通过就拍是本类功能最典型的翻车点：手一晃、画面里刚好有一组
 *   像角标的东西，就拍下一张糊的。老师看到的是「明明对准了却拍成糊的」。
 */
export class StabilityGate {
  private hit = 0
  private required: number

  constructor(required = 3) {
    this.required = Math.max(1, required)
  }

  /** 返回「够不够稳」。不稳定时清空计数。 */
  push(okThisFrame: boolean, reason = ''): boolean {
    if (!okThisFrame) {
      this.hit = 0
      this.lastReason = reason
      return false
    }
    this.hit += 1
    return this.hit >= this.required
  }

  lastReason = ''

  reset(): void {
    this.hit = 0
  }

  get progress(): { hit: number; required: number } {
    return { hit: this.hit, required: this.required }
  }
}

// ──────────────────────────────────────────────────────────────
//  抓拍后的本地质检
// ──────────────────────────────────────────────────────────────

export interface QualityIssue {
  code: string
  message: string
}

export interface QualityOptions {
  /** 期望宽高比（宽/高）。`null` 时跳过倾斜校验 */
  aspect?: number | null
  /** 检测帧里角标的平均边长（px），用于换算到全分辨率 */
  anchorPx: number
  /**
   * 检测画布宽度（px）。用来把 `anchorPx` 从检测尺度换算到全分辨率。
   * 不传就按 `DETECT_MAX_LONG` 算 —— 只在调用方确实不知道时才省略。
   */
  detectWidth?: number
}

const MIN_LONG_SIDE = 1200
const MIN_ANCHOR_PX = 18
const MIN_LAPLACIAN_VAR = 80
const BRIGHT_MIN = 60
const BRIGHT_MAX = 200
const ASPECT_TOL = 0.12

/** 灰度图的拉普拉斯方差（在缩放后的图上算，阈值按 800px 长边标定）。 */
function laplacianVariance(gray: Uint8Array, w: number, h: number): number {
  let sum = 0
  let sum2 = 0
  let n = 0
  for (let y = 1; y < h - 1; y += 1) {
    for (let x = 1; x < w - 1; x += 1) {
      const i = y * w + x
      const lap = 4 * gray[i] - gray[i - 1] - gray[i + 1]
        - gray[i - w] - gray[i + w]
      sum += lap
      sum2 += lap * lap
      n += 1
    }
  }
  if (!n) return 0
  const mean = sum / n
  return sum2 / n - mean * mean
}

/**
 * 抓拍图质检。**不合格就地拦下，不浪费一次上传**。
 *
 * ★ 顺序是刻意的：先看「有没有拍全」（长边/角标），再看「清不清楚」
 *   （模糊/明暗），最后看「正不正」（倾斜）。老师重拍时最想知道的是
 *   「再靠近一点」还是「稳住手」，一次只给一条最该改的。
 */
export function checkCapture(
  canvas: HTMLCanvasElement,
  quad: Quad,
  opts: QualityOptions,
): QualityIssue[] {
  const issues: QualityIssue[] = []
  const w = canvas.width
  const h = canvas.height
  const longSide = Math.max(w, h)

  if (longSide < MIN_LONG_SIDE) {
    issues.push({ code: 'SMALL', message: '手机太远，请靠近一点' })
  }

  const scale = w / (opts.detectWidth ?? DETECT_MAX_LONG)
  const anchorPx = opts.anchorPx * scale
  if (anchorPx > 0 && anchorPx < MIN_ANCHOR_PX) {
    issues.push({ code: 'ANCHOR', message: '四个角标没拍全，请把整张卡放进框里' })
  }

  // 灰度 + 亮度 + 拉普拉斯：统一缩到长边 800 再算（阈值按这个尺度标定）
  const capW = longSide > 800 ? Math.round((w * 800) / longSide) : w
  const capH = longSide > 800 ? Math.round((h * 800) / longSide) : h
  const small = document.createElement('canvas')
  small.width = capW
  small.height = capH
  const sctx = small.getContext('2d', { willReadFrequently: true })
  if (sctx) {
    sctx.drawImage(canvas, 0, 0, capW, capH)
    const data = sctx.getImageData(0, 0, capW, capH).data
    const gray = new Uint8Array(capW * capH)
    let sum = 0
    for (let i = 0, p = 0; i < gray.length; i += 1, p += 4) {
      const g = (data[p] * 77 + data[p + 1] * 150 + data[p + 2] * 29) >> 8
      gray[i] = g
      sum += g
    }
    const mean = sum / gray.length
    if (mean < BRIGHT_MIN) issues.push({ code: 'DARK', message: '太暗了，到亮一点的地方或开闪光灯' })
    else if (mean > BRIGHT_MAX) issues.push({ code: 'BRIGHT', message: '反光过曝了，换个角度避开灯光' })

    const variance = laplacianVariance(gray, capW, capH)
    if (variance < MIN_LAPLACIAN_VAR) {
      issues.push({ code: 'BLUR', message: '画面模糊，请稳住手机再拍' })
    }
  }

  const expected = opts.aspect ?? null
  if (expected && expected > 0) {
    const top = Math.hypot(quad[0].x - quad[1].x, quad[0].y - quad[1].y)
    const bottom = Math.hypot(quad[3].x - quad[2].x, quad[3].y - quad[2].y)
    const left = Math.hypot(quad[0].x - quad[3].x, quad[0].y - quad[3].y)
    const right = Math.hypot(quad[1].x - quad[2].x, quad[1].y - quad[2].y)
    const qw = ((top + bottom) / 2) * w
    const qh = ((left + right) / 2) * h
    if (qw > 0 && qh > 0) {
      // ★ 归一化坐标下宽高比要乘回画布物理尺寸才是真实比例
      const actual = qw / qh
      const dev = Math.min(
        Math.abs(actual / expected - 1),
        Math.abs(expected / actual - 1),
      )
      if (dev > ASPECT_TOL) {
        issues.push({ code: 'SKEW', message: '角度太斜，请正对答题卡' })
      }
    }
  }

  return issues
}

// ──────────────────────────────────────────────────────────────
//  出图
// ──────────────────────────────────────────────────────────────

/** 把画布压成 JPEG。长边超过 `maxLong` 时等比缩小。 */
export function canvasToJpeg(
  canvas: HTMLCanvasElement,
  maxLong = 2000,
  quality = 0.85,
): Promise<Blob> {
  const longSide = Math.max(canvas.width, canvas.height)
  if (longSide <= maxLong) {
    return new Promise((resolve, reject) => {
      canvas.toBlob(
        (b) => (b ? resolve(b) : reject(new Error('图片编码失败'))),
        'image/jpeg',
        quality,
      )
    })
  }
  const ratio = maxLong / longSide
  const out = document.createElement('canvas')
  out.width = Math.round(canvas.width * ratio)
  out.height = Math.round(canvas.height * ratio)
  const ctx = out.getContext('2d')
  if (!ctx) return Promise.reject(new Error('浏览器不支持 Canvas 2D'))
  ctx.drawImage(canvas, 0, 0, out.width, out.height)
  return new Promise((resolve, reject) => {
    out.toBlob(
      (b) => (b ? resolve(b) : reject(new Error('图片编码失败'))),
      'image/jpeg',
      quality,
    )
  })
}

/** 从视频抓一帧到新画布（原始分辨率）。 */
export function grabFrame(video: HTMLVideoElement): HTMLCanvasElement {
  const c = document.createElement('canvas')
  c.width = video.videoWidth
  c.height = video.videoHeight
  const ctx = c.getContext('2d')
  if (ctx) ctx.drawImage(video, 0, 0, c.width, c.height)
  return c
}
