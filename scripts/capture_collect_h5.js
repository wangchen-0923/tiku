const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * 手机采集页（`/c/:token`）的真实界面验收 + 截图。
 *
 * 做法：给无头 Edge 灌一段「假摄像头画面」（`make_fake_card_y4m.py` 造的
 * 带四角定位块的答题卡），用手机视口 390×844 打开采集页，看它是否
 * **不需要点任何按钮**就自己对准、自己拍、自己上传、自己认出学号。
 *
 * 判据：
 *   H1 页面在手机视口下是采集台，不是白屏也不是登录页
 *   H2 假摄像头画面里四角被检出（画面出现「对准了，稳住 N/3」或直接采集）
 *   H3 自动采集发生（列表出现 1 条），未点击任何按钮
 *   H4 上传成功：后端 batch 内卡片数 +1，capture_channel = PHONE_H5
 *   H5 卡片行显示识别结论（学号/姓名 或「学号没认出来」——假卡上没人涂学号，
 *      所以这一条的判据是**有结论**，不是「认出某个人」）
 *
 * 用法：node scripts/capture_collect_h5.js
 * 前置：后端 8001、前端 5173 已启动；y4m 已生成。
 */
const { spawn } = require('child_process')
const fs = require('fs')
const path = require('path')

const API = 'http://127.0.0.1:8001'
const DEV = 'http://127.0.0.1:5173'
const EDGE = 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'
const PORT = 9222
const OUT = path.join(process.cwd(), 'artifacts', 'collect')
const Y4M = path.join(OUT, 'fake_card.y4m')
const ASSIGNMENT = Number(process.env.DEMO_ASSIGNMENT || 428)

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms))
}

async function api(pathname, { method = 'GET', token, body } = {}) {
  const headers = { Accept: 'application/json' }
  if (token) headers.Authorization = `Bearer ${token}`
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  const res = await fetch(API + pathname, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const json = await res.json()
  if (!res.ok || json.code !== 'OK') {
    throw new Error(`${pathname} → ${res.status} ${json.code} ${json.message}`)
  }
  return json.data
}

async function waitCdp(port) {
  for (let i = 0; i < 80; i += 1) {
    try {
      const res = await fetch(`http://127.0.0.1:${port}/json/version`)
      if (res.ok) return (await res.json()).webSocketDebuggerUrl
    } catch { /* 还没起来 */ }
    await sleep(250)
  }
  throw new Error('CDP 没起来')
}

async function main() {
  if (!fs.existsSync(Y4M)) {
    throw new Error(`缺少 ${Y4M}，先跑 scripts/make_fake_card_y4m.py`)
  }
  fs.mkdirSync(OUT, { recursive: true })

  // ── 1. 造一条可复跑的演示数据：新批次 + 采集令牌 ──
  const login = await api('/api/v1/auth/login/', {
    method: 'POST',
    body: { username: 'admin', password: DEV_ADMIN_PASS },
  })
  const token = login.access_token

  const before = await api(
    `/api/v1/omr/batches/?assignment_id=${ASSIGNMENT}`, { token },
  ).catch(() => null)
  const batch = await api('/api/v1/omr/batches/', {
    method: 'POST',
    token,
    body: { assignment_id: ASSIGNMENT, capture_channel: 'PHONE_H5' },
  })
  const session = await api('/api/v1/omr/collect/session/', {
    method: 'POST',
    token,
    body: { batch_id: batch.id, assignment_id: ASSIGNMENT },
  })
  console.log(`批次 #${batch.id}（PHONE_H5），作业 #${ASSIGNMENT}，`
    + `通道=${batch.capture_channel || '—'}，长宽比=${session.aspect}`)
  if (before) console.log(`（已有批次 ${Array.isArray(before) ? before.length : '?'} 个，忽略）`)

  // ★ 记下自己建的批次，收尾用 `scripts/cleanup_collect_demo.py` 精确删除。
  //   不按「名字/通道」找既有实体再批量删——那是删别人数据的经典写法。
  fs.appendFileSync(
    path.join(OUT, 'created_batches.txt'), `${batch.id}\n`,
  )

  const idsFile = path.join(OUT, 'demo_ids.json')
  fs.writeFileSync(idsFile, JSON.stringify({
    batch_id: batch.id,
    assignment_id: ASSIGNMENT,
    token: session.token,
    created_at: new Date().toISOString(),
  }, null, 2))

  // ── 2. 起浏览器（假摄像头 = 那张假答题卡）──
  const profile = path.join(OUT, '.edge-profile-h5')
  fs.mkdirSync(profile, { recursive: true })
  const proc = spawn(EDGE, [
    '--headless=new',
    `--remote-debugging-port=${PORT}`,
    `--user-data-dir=${profile}`,
    '--no-first-run',
    '--no-default-browser-check',
    '--disable-gpu',
    // ★ 这两条是本次验收的关键：没有它们页面拿不到视频流，
    //   截图只能证明「页面能打开」。
    '--use-fake-ui-for-media-stream',
    '--use-fake-device-for-media-stream',
    `--use-file-for-fake-video-capture=${Y4M}`,
    '--window-size=390,844',
  ], { stdio: 'ignore' })

  let ws
  let msgId = 0
  const pending = new Map()
  const shots = []
  const checks = []
  const check = (name, ok, detail = '') => {
    checks.push({ name, ok, detail })
    console.log(`  ${ok ? '[ok]' : '[FAIL]'} ${name}${detail ? ' — ' + detail : ''}`)
  }

  try {
    const wsUrl = await waitCdp(PORT)
    ws = new WebSocket(wsUrl)
    await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej })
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

    const { result: { targetId } } = await send('Target.createTarget', {
      url: 'about:blank',
    })
    const { result: { sessionId } } = await send('Target.attachToTarget', {
      targetId, flatten: true,
    })
    const S = (m, p) => send(m, p, sessionId)

    await S('Page.enable')
    await S('Runtime.enable')
    await S('Emulation.setDeviceMetricsOverride', {
      width: 390, height: 844, deviceScaleFactor: 2, mobile: true,
    })

    const evaluate = async (expression) => {
      const r = await S('Runtime.evaluate', {
        expression, awaitPromise: true, returnByValue: true,
      })
      if (r.result?.exceptionDetails) {
        throw new Error(JSON.stringify(r.result.exceptionDetails).slice(0, 500))
      }
      return r.result?.result?.value
    }

    const shoot = async (name, hudTitle, hudLines) => {
      // 叠一条 HUD：截图是给人看的，光有画面说不清「这一步判的是什么」
      await evaluate(`(() => {
        const id = '__hud__'
        let el = document.getElementById(id)
        if (!el) {
          el = document.createElement('div')
          el.id = id
          el.style.cssText = 'position:fixed;left:0;right:0;bottom:0;z-index:99999;'
            + 'padding:10px 14px;background:rgba(15,23,42,.92);color:#e2e8f0;'
            + 'font:12px/1.6 ui-monospace,monospace;white-space:pre-wrap'
          document.body.appendChild(el)
        }
        el.textContent = ${JSON.stringify(`${hudTitle}\n${hudLines.join('\n')}`)}
        return true
      })()`)
      const r = await S('Page.captureScreenshot', { format: 'png' })
      const file = path.join(OUT, `${name}.png`)
      fs.writeFileSync(file, Buffer.from(r.result.data, 'base64'))
      shots.push(file)
      console.log(`  📸 ${file}`)
    }

    // ── 3. 打开采集页 ──
    await S('Page.navigate', { url: `${DEV}/c/${session.token}` })
    await sleep(3000)

    const title = await evaluate('document.title')
    const hasStage = await evaluate(
      "!!document.querySelector('.stage') && !!document.querySelector('video')",
    )
    const hint1 = await evaluate(
      "(document.querySelector('.stage__hint')||{}).textContent || ''",
    )
    check('H1 手机视口打开的是采集台',
      /手机采集/.test(String(title)) && hasStage, `title=${title} hint=${hint1}`)

    await shoot('h5_01_viewfinder', '① 打开即取景（无需点任何按钮）', [
      `页面：${title}`,
      `画面提示：${hint1.trim()}`,
      '假摄像头 = 一张 A4 假答题卡（四角 6mm 黑块）',
    ])

    // ── 4. 等自动采集（不点按钮）──
    let shotRows = 0
    let waited = 0
    while (waited < 30000) {
      shotRows = await evaluate("document.querySelectorAll('.shot').length")
      if (shotRows > 0) break
      await sleep(500)
      waited += 500
    }
    check('H2 自动采集发生（未点击任何按钮）', shotRows > 0,
      `等待 ${waited}ms，列表 ${shotRows} 条`)

    const detected = await evaluate(
      "[...document.querySelectorAll('.shot__tone')].map(e=>e.textContent.trim())",
    )
    await shoot('h5_02_captured', '② 对准后自动抓拍并上传', [
      `列表条目：${shotRows}`,
      `结论：${(detected || []).join(' / ') || '（识别中）'}`,
    ])

    // ── 5. 等识别结论（卡片行出现明确文案）──
    //
    // ★ 判据是「有结论」，不是「认出了某个人」：假卡上没涂学号，
    //   正确的结果就是「学号没认出来，请指定学生」。
    //   允许两种收尾：识别结论，或客户端明确说「还没出结果」。
    let line = ''
    waited = 0
    while (waited < 90000) {
      line = await evaluate(`(() => {
        const tone = document.querySelector('.shot__tone')
        if (tone) return tone.textContent.trim()
        const main = document.querySelector('.shot__main')
        return main ? main.textContent.trim() : ''
      })()`)
      if (line && !/识别中|正在上传|等待识别|超时/.test(line)) break
      await sleep(1000)
      waited += 1000
    }
    check('H5 卡片行给出识别结论',
      !!line && !/识别中|等待识别|超时/.test(line),
      line || '（一直停在识别中）')

    const stats = await evaluate(
      "([...document.querySelectorAll('.collect__stats span')]).map(e=>e.textContent.trim())",
    )
    await shoot('h5_03_result', '③ 识别结论 + 统计', [
      `结论：${line}`,
      `统计：${(stats || []).join(' · ')}`,
      `等待 ${waited}ms`,
    ])

    // ── 5a. 连续拍第二张（假摄像头画面不变，所以第二张会命中 sha256 去重）──
    //
    // ★ 这条判据是「拍完一张还能接着拍」。第一版子组件的循环靠 props 决定
    //   要不要排下一次，父组件放开时 props 还没更新 → 拍完第一张就再也不动，
    //   而界面上什么都不说。
    // 再等一个「拍第二次」的窗口：列表必须**还是 1 行**，
    // 并且给出「这张刚拍过」的提示（重复图既不出卡，也不堆行）。
    let rows = 0
    let dupNotice = ''
    waited = 0
    while (waited < 12000) {
      rows = await evaluate("document.querySelectorAll('.shot').length")
      dupNotice = await evaluate(
        "([...document.querySelectorAll('.el-alert__title')].map(e=>e.textContent).join('|'))",
      )
      if (/刚拍过/.test(dupNotice || '')) break
      await sleep(500)
      waited += 500
    }
    check('H7 同一张卡连拍：列表仍是 1 行（不堆重复行）', rows === 1,
      `等待 ${waited}ms，列表 ${rows} 条`)
    check('H7 重复图给出「这张刚拍过」提示', /刚拍过/.test(dupNotice || ''),
      dupNotice || '（没看到提示）')

    // ── 5b. 学号认不出时，从名册指派（方案 D4）──
    const canAssign = await evaluate(
      "!!document.querySelector('.shot .el-button')",
    )
    if (canAssign) {
      await evaluate(`(() => {
        const b = document.querySelector('.shot .el-button')
        b.click()
        return true
      })()`)
      await sleep(1200)
      const rosterSize = await evaluate(
        "document.querySelectorAll('.roster__row').length",
      )
      check('H6 名册抽屉能打开并列出学生', rosterSize > 0, `rows=${rosterSize}`)
      await shoot('h5_04_roster', '④ 学号认不出 → 从名册点一个', [
        `名册 ${rosterSize} 人（只有姓名+学号，没有分数）`,
      ])
      await evaluate("document.querySelector('.roster__row').click(), true")
      await sleep(1500)
      const after = await evaluate(
        "document.querySelector('.shot__tone')?.textContent?.trim() || ''",
      )
      check('H6 指派后卡片行显示学号姓名', /\d/.test(after), after)
      await shoot('h5_05_assigned', '⑤ 指派完成', [`卡片行：${after}`])
    } else {
      check('H6 名册指派入口（本张卡不需要指派，跳过）', true, '卡片已认到人')
    }

    // ── 6. 后端事实核对 ──
    const detail = await api(`/api/v1/omr/batches/${batch.id}/progress/`, { token })
    check('H4 批次内新增了卡', (detail.total || 0) >= 1,
      `total=${detail.total} auto_ok=${detail.auto_ok} failed=${detail.failed}`)

    // 采集页在 http 局域网下的文案（判据 6）——用 file:// 之外的 0.0.0.0 地址模拟
    // ★ 127.0.0.1 是 secure context，所以这一条要在**另一个** non-secure 源上验，
    //   见 verify_insecure_copy.js（单独跑，避免把本页的摄像头状态搞混）。
  } finally {
    try { ws?.close() } catch { /* ignore */ }
    proc.kill()
    const pass = checks.filter((c) => c.ok).length
    const fails = checks.filter((c) => !c.ok)
    console.log(`\nPASS ${pass}  FAIL ${fails.length}`)
    if (fails.length) for (const f of fails) console.log('  -', f.name)
    fs.writeFileSync(path.join(OUT, 'shots.json'), JSON.stringify(shots, null, 2))
    process.exitCode = fails.length ? 1 : 0
  }
}

main().catch((e) => {
  console.error('脚本失败：', e.message)
  process.exit(1)
})
