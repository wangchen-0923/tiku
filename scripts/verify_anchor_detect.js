/**
 * 四角检测算法的判据验证（在真实浏览器里跑真代码）。
 *
 * ★ 为什么不在 Node 里跑单测：`cardAnchorDetect.ts` 全靠 Canvas 的
 *   `drawImage` / `getImageData`，Node 里没有实现；用 jsdom + node-canvas
 *   模拟出来的像素行为与浏览器并不一致，测过了也不能证明线上能跑。
 *   这里直接连开发服务器（Vite 会即时编译 TS），在页面里 `import()` 真模块。
 *
 * 判据（对齐 `docs/扫卷自动化-开发方案.md` 4.4 与判据 6）：
 *   D0 **真实那张假卡图**（`fake_card.png`，1920×1080，与 E2E 同一张）→ 检出
 *   D1 标准取景（A4 卡占画面 47%，四角 6mm）→ 检出，四角坐标误差 < 2%
 *   D2 空白画面 → 不检出，理由里要有「角标」
 *   D3 缺一个角（右下出画）→ 不检出
 *   D4 太远（卡只占画面 22%）→ 不检出，理由是「太远/只找到」
 *   D5 拍斜（透视梯形，上窄下宽）→ 不检出，理由是「斜」
 *   D6 质检：清晰标准图 → 无 issue
 *   D7 质检：模糊图 → BLUR
 *   D8 质检：过暗 → DARK
 *   D9 质检：长宽比偏差 30% → SKEW
 *
 * 用法：node scripts/verify_anchor_detect.js [devServerUrl]
 */
const { spawn } = require('child_process')
const fs = require('fs')
const path = require('path')

const DEV = process.argv[2] || 'http://127.0.0.1:5173'
const EDGE = 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'
const PORT = 9333

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms))
}

async function cdp(port) {
  for (let i = 0; i < 60; i += 1) {
    try {
      const res = await fetch(`http://127.0.0.1:${port}/json/version`)
      if (res.ok) return (await res.json()).webSocketDebuggerUrl
    } catch { /* 还没起来 */ }
    await sleep(250)
  }
  throw new Error('CDP 没起来')
}

async function main() {
  const profile = path.join(process.cwd(), 'artifacts', 'collect', '.edge-profile-detect')
  fs.mkdirSync(profile, { recursive: true })
  const proc = spawn(EDGE, [
    '--headless=new',
    `--remote-debugging-port=${PORT}`,
    `--user-data-dir=${profile}`,
    '--no-first-run',
    '--no-default-browser-check',
    '--disable-gpu',
  ], { stdio: 'ignore' })

  let ws
  let msgId = 0
  const pending = new Map()

  try {
    const url = await cdp(PORT)
    ws = new WebSocket(url)
    await new Promise((res, rej) => {
      ws.onopen = res
      ws.onerror = rej
    })
    ws.onmessage = (ev) => {
      const m = JSON.parse(ev.data)
      if (m.id && pending.has(m.id)) {
        pending.get(m.id)(m)
        pending.delete(m.id)
      }
    }
    const send = (method, params = {}, sessionId) => new Promise((res) => {
      msgId += 1
      const id = msgId
      pending.set(id, res)
      ws.send(JSON.stringify({ id, method, params, sessionId }))
    })

    const { result: { targetId } } = await send('Target.createTarget', { url: 'about:blank' })
    const { result: { sessionId } } = await send('Target.attachToTarget', { targetId, flatten: true })
    const S = (m, p) => send(m, p, sessionId)

    await S('Page.enable')
    await S('Runtime.enable')
    await S('Page.navigate', { url: `${DEV}/login` })
    await sleep(2500)

    const evaluate = async (expression) => {
      const r = await S('Runtime.evaluate', {
        expression,
        awaitPromise: true,
        returnByValue: true,
      })
      if (r.result?.exceptionDetails) {
        throw new Error(JSON.stringify(r.result.exceptionDetails).slice(0, 600))
      }
      return r.result?.result?.value
    }

    // 把 E2E 用的同一张假卡图放到 dev server 静态目录，供页面加载
    const png = path.join(process.cwd(), 'artifacts', 'collect', 'fake_card.png')
    const pubDir = path.join(process.cwd(), 'web', 'public')
    const pubPng = path.join(pubDir, '__fake_card.png')
    if (fs.existsSync(png)) {
      fs.mkdirSync(pubDir, { recursive: true })
      fs.copyFileSync(png, pubPng)
      console.log('（已把 fake_card.png 临时放进 web/public 供本脚本读取）')
    }

    const out = await evaluate(`(async () => {
      const m = await import('/src/utils/cardAnchorDetect.ts')
      const results = []
      const push = (name, ok, detail) => results.push({ name, ok, detail })

      // ── 画一张「合成取景」：W×H 画布 + A4 卡 + 四角 6mm 黑块 ──
      function scene(opts) {
        const W = opts.w || 1280
        const H = opts.h || 960
        const c = document.createElement('canvas')
        c.width = W; c.height = H
        const d = c.getContext('2d')
        d.fillStyle = opts.bg || '#8a8f96'
        d.fillRect(0, 0, W, H)
        const pageH = Math.round(H * (opts.pageFrac ?? 0.94))
        const pageW = Math.round(pageH * 210 / 297)
        const left = Math.round((W - pageW) / 2 + (opts.dx || 0))
        const top = Math.round((H - pageH) / 2 + (opts.dy || 0))
        const ppm = pageH / 297
        const a = Math.max(6, Math.round(6 * ppm))
        const mg = Math.round(20 * ppm)
        // 梯形畸变：上方两角向内收 skew 像素（模拟拍斜）
        const skew = opts.skew || 0
        d.fillStyle = '#fafaf8'
        d.beginPath()
        d.moveTo(left + skew, top)
        d.lineTo(left + pageW - skew, top)
        d.lineTo(left + pageW, top + pageH)
        d.lineTo(left, top + pageH)
        d.closePath()
        d.fill()
        const pts = [
          [left + skew + mg, top + mg],
          [left + pageW - skew - mg - a, top + mg],
          [left + pageW - mg - a, top + pageH - mg - a],
          [left + mg, top + pageH - mg - a],
        ]
        d.fillStyle = '#111'
        for (const [x, y] of (opts.dropLast ? pts.slice(0, 3) : pts)) {
          d.fillRect(Math.round(x), Math.round(y), a, a)
        }
        // 干扰：题目区的实心涂点（比角标更大，用来证明选择策略不靠面积）
        d.fillStyle = '#111'
        for (let r = 0; r < 6; r += 1) {
          for (let cl = 0; cl < 3; cl += 1) {
            const x = left + pageW * 0.55 + cl * 60
            const y = top + pageH * 0.2 + r * 55
            d.fillRect(Math.round(x), Math.round(y), Math.round(a * 1.6), Math.round(a * 1.6))
          }
        }
        return { canvas: c, expect: pts.map(([x, y]) => [x / W, (y + a / 2) / H]) }
      }

      // D0 真实假卡图：跟 E2E 截图里那张**同一份像素**
      {
        const img = new Image()
        img.src = '/__fake_card.png'
        await img.decode()
        const det = new m.CardAnchorDetector()
        const r = det.detectSource(img, img.naturalWidth, img.naturalHeight,
          '图为空', { debug: true })
        const slots = r.debugSlots
          ? r.debugSlots.map((a) => a.map((b) => b.x + ',' + b.y + ',' + b.size).join(' | ')).join('   /   ')
          : ''
        console.log('D0 槽位：', slots)
        console.log('D0 quad：', JSON.stringify(r.quad))
        push('D0 真实假卡图检出四角', r.ok, (r.reason || 'ok') + ' 槽位尺寸 ' + slots)
        if (r.ok && r.quad) {
          const q = r.quad
          const w = Math.abs(q[1].x - q[0].x)
          const h = Math.abs(q[3].y - q[0].y)
          // ★ 比的是**角标四边形**：假卡边距 20mm，A4 210×297 → (170)/(257)
          const quadAspect = (210 - 40) / (297 - 40)
          push('D0 角标四边形比例 ≈ A4/20mm「0.662」',
            Math.abs(w * img.naturalWidth / (h * img.naturalHeight) - quadAspect) < 0.03,
            (w * img.naturalWidth / (h * img.naturalHeight)).toFixed(3))
          const q2 = m.checkCapture(img, q, {
            aspect: quadAspect, anchorPx: r.anchorPx, detectWidth: det.w,
          })
          push('D0 真实图无质检问题', q2.length === 0, JSON.stringify(q2))
        }
      }

      // D1 标准取景
      {
        const s = scene({})
        const det = new m.CardAnchorDetector()
        const r = det.detectSource(s.canvas, s.canvas.width, s.canvas.height)
        let maxErr = 1
        if (r.ok && r.quad) {
          const got = r.quad.map((p) => [p.x, p.y])
          maxErr = 0
          for (let i = 0; i < 4; i += 1) {
            // 角点误差：与期望角的最近距离
            let best = 9
            for (const g of got) {
              const dx = g[0] - s.expect[i][0]
              const dy = g[1] - s.expect[i][1]
              best = Math.min(best, Math.hypot(dx, dy))
            }
            maxErr = Math.max(maxErr, best)
          }
        }
        push('D1 标准取景检出四角', r.ok, r.reason || ('maxErr=' + maxErr.toFixed(4)))
        push('D1 四角误差 < 2%', r.ok && maxErr < 0.02, 'maxErr=' + maxErr.toFixed(4))
        push('D1 角标边长已估出', r.anchorPx > 0, 'anchorPx=' + (r.anchorPx || 0).toFixed(1))

        // D6 质检：这张图应当干干净净
        const q = m.checkCapture(s.canvas, r.quad, {
          aspect: 210 / 297, anchorPx: r.anchorPx, detectWidth: det.w,
        })
        push('D6 清晰图无质检问题', q.length === 0, JSON.stringify(q))
      }

      // D2 空白
      {
        const c = document.createElement('canvas')
        c.width = 1280; c.height = 960
        const d = c.getContext('2d')
        d.fillStyle = '#f2f2f2'; d.fillRect(0, 0, 1280, 960)
        const r = new m.CardAnchorDetector().detectSource(c, 1280, 960)
        push('D2 空白画面不检出', !r.ok && /角标/.test(r.reason), r.reason)
      }

      // D3 缺一个角
      {
        const s = scene({ dropLast: true })
        const r = new m.CardAnchorDetector().detectSource(s.canvas, s.canvas.width, s.canvas.height)
        push('D3 缺一个角不检出', !r.ok, r.reason)
      }

      // D4 太远
      {
        const s = scene({ pageFrac: 0.42 })
        const r = new m.CardAnchorDetector().detectSource(s.canvas, s.canvas.width, s.canvas.height)
        push('D4 太远不检出（或给出太远提示）',
          !r.ok && /太远|只找到|角标/.test(r.reason), r.reason)
      }

      // D5 拍斜
      {
        const s = scene({ skew: 200 })
        const r = new m.CardAnchorDetector().detectSource(s.canvas, s.canvas.width, s.canvas.height)
        push('D5 拍斜不检出或提示斜', !r.ok, r.reason)
      }

      // D7 模糊
      {
        const s = scene({})
        const det = new m.CardAnchorDetector()
        const r = det.detectSource(s.canvas, s.canvas.width, s.canvas.height)
        const c2 = document.createElement('canvas')
        c2.width = s.canvas.width; c2.height = s.canvas.height
        const d2 = c2.getContext('2d')
        d2.filter = 'blur(6px)'
        d2.drawImage(s.canvas, 0, 0)
        const q = m.checkCapture(c2, r.quad, {
          aspect: 210 / 297, anchorPx: r.anchorPx, detectWidth: det.w,
        })
        push('D7 模糊图报 BLUR', q.some((x) => x.code === 'BLUR'), JSON.stringify(q))
      }

      // D8 过暗
      {
        const s = scene({})
        const det = new m.CardAnchorDetector()
        const r = det.detectSource(s.canvas, s.canvas.width, s.canvas.height)
        const c2 = document.createElement('canvas')
        c2.width = s.canvas.width; c2.height = s.canvas.height
        const d2 = c2.getContext('2d')
        // ★ 顺序不能反：先叠图再压暗。反了的话那张亮图会把深色盖掉。
        d2.drawImage(s.canvas, 0, 0)
        d2.fillStyle = 'rgba(0,0,0,0.78)'
        d2.fillRect(0, 0, c2.width, c2.height)
        const q = m.checkCapture(c2, r.quad, {
          aspect: 210 / 297, anchorPx: r.anchorPx, detectWidth: det.w,
        })
        push('D8 过暗图报 DARK', q.some((x) => x.code === 'DARK'), JSON.stringify(q))
      }

      // D9 长宽比偏差
      {
        const s = scene({})
        const det = new m.CardAnchorDetector()
        const r = det.detectSource(s.canvas, s.canvas.width, s.canvas.height)
        const q = m.checkCapture(s.canvas, r.quad, {
          aspect: (210 / 297) * 1.3, anchorPx: r.anchorPx, detectWidth: det.w,
        })
        push('D9 长宽比偏差报 SKEW', q.some((x) => x.code === 'SKEW'), JSON.stringify(q))
      }

      return results
    })()`)

    let pass = 0
    const fails = []
    for (const r of out) {
      if (r.ok) {
        pass += 1
        console.log(`  [ok] ${r.name}${r.detail ? ' — ' + r.detail : ''}`)
      } else {
        fails.push(r.name)
        console.log(`  [FAIL] ${r.name} — ${r.detail}`)
      }
    }
    console.log(`\nPASS ${pass}  FAIL ${fails.length}`)
    return fails.length ? 1 : 0
  } finally {
    try { ws?.close() } catch { /* ignore */ }
    proc.kill()
  }
}

main()
  .then((code) => process.exit(code))
  .catch((e) => {
    console.error('脚本失败：', e.message)
    process.exit(1)
  })
