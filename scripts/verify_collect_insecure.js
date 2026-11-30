const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * 采集页「非安全连接」分支的验收（判据 6）。
 *
 * ★ 为什么用脚本注入而不是真去用 http://192.168.x.x 打开：
 *   `isSecureContext` 是浏览器的**安全判定结果**，真要复现就得让手机
 *   用局域网 http 访问——本机既没起 https，也不该为了拍一张截图把
 *   dev server 开到 0.0.0.0。这里用 `addScriptToEvaluateOnNewDocument`
 *   在页面脚本执行前把 `isSecureContext` 置 false、并摘掉
 *   `navigator.mediaDevices`（浏览器在非安全上下文里就是这么干的），
 *   走的是**和真机完全相同的代码分支**。
 *
 * 判据：
 *   S1 不出现黑屏/白屏，也不是登录页
 *   S2 给出「不是安全连接」的提示
 *   S3 提示里给出可照做的办法（https / 隧道 / 改用电脑上传）
 *   S4 文案里带上当前地址，老师能对照着改
 */
const { spawn } = require('child_process')
const fs = require('fs')
const path = require('path')

const API = 'http://127.0.0.1:8001'
const DEV = 'http://127.0.0.1:5173'
const ASSIGNMENT = Number(process.env.DEMO_ASSIGNMENT || 428)
const EDGE = 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'
const PORT = 9336
const OUT = path.join(process.cwd(), 'artifacts', 'collect')

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

async function api(pathname, { method = 'GET', token, body } = {}) {
  const headers = { Accept: 'application/json' }
  if (token) headers.Authorization = `Bearer ${token}`
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  const res = await fetch(API + pathname, {
    method, headers, body: body === undefined ? undefined : JSON.stringify(body),
  })
  const json = await res.json()
  if (!res.ok || json.code !== 'OK') {
    throw new Error(`${pathname} → ${res.status} ${json.code} ${json.message}`)
  }
  return json.data
}

async function main() {
  // ★ 自带一套令牌：不能复用 `demo_ids.json` —— 那个批次可能已经被
  //   `cleanup_collect_demo.py` 删掉了，页面会先落到「采集码失效」那条分支，
  //   看上去像文案坏了，其实是令牌没了。
  const login = await api('/api/v1/auth/login/', {
    method: 'POST',
    body: { username: 'admin', password: DEV_ADMIN_PASS },
  })
  const batch = await api('/api/v1/omr/batches/', {
    method: 'POST',
    token: login.access_token,
    body: { assignment_id: ASSIGNMENT, capture_channel: 'PHONE_H5' },
  })
  const ids = await api('/api/v1/omr/collect/session/', {
    method: 'POST',
    token: login.access_token,
    body: { batch_id: batch.id, assignment_id: ASSIGNMENT },
  })
  fs.appendFileSync(
    path.join(OUT, 'created_batches.txt'), `${batch.id}\n`,
  )
  const profile = path.join(OUT, '.edge-profile-insecure')
  fs.mkdirSync(profile, { recursive: true })
  const proc = spawn(EDGE, [
    '--headless=new',
    `--remote-debugging-port=${PORT}`,
    `--user-data-dir=${profile}`,
    '--no-first-run',
    '--disable-gpu',
  ], { stdio: 'ignore' })

  let ws
  let msgId = 0
  const pending = new Map()
  try {
    let wsUrl = null
    for (let i = 0; i < 80; i += 1) {
      try {
        const r = await fetch(`http://127.0.0.1:${PORT}/json/version`)
        if (r.ok) { wsUrl = (await r.json()).webSocketDebuggerUrl; break }
      } catch { /* 还没起来 */ }
      await sleep(250)
    }
    if (!wsUrl) throw new Error('CDP 没起来')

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
    // ★ 在页面脚本之前执行：模拟手机用 http://192.168.x.x 打开时的环境
    //   （浏览器此时正是 `isSecureContext=false` 且没有 `mediaDevices`）。
    await S('Page.addScriptToEvaluateOnNewDocument', {
      source: `
        Object.defineProperty(window, 'isSecureContext', { get: () => false })
        try {
          Object.defineProperty(navigator, 'mediaDevices', {
            get: () => undefined, configurable: true,
          })
        } catch (e) {}
      `,
    })
    await S('Page.navigate', { url: `${DEV}/c/${ids.token}` })
    await sleep(3500)

    const ev = async (x) => {
      const r = await S('Runtime.evaluate', {
        expression: x, awaitPromise: true, returnByValue: true,
      })
      return r.result?.result?.value
    }

    console.log('  isSecureContext =', await ev('window.isSecureContext'))
    console.log('  mediaDevices =', await ev("typeof navigator.mediaDevices"))
    const text = await ev("document.body.innerText")
    const checks = []
    const check = (n, ok, d = '') => {
      checks.push({ n, ok })
      console.log(`  ${ok ? '[ok]' : '[FAIL]'} ${n}${d ? ' — ' + d : ''}`)
    }

    check('S1 不是白屏（有内容且不是登录页）',
      !!text && text.length > 20 && !/登录|密码/.test(text),
      `${(text || '').slice(0, 40).replace(/\n/g, ' ')}…`)
    check('S2 明确说了「不是安全连接」', /安全连接/.test(text || ''))
    check('S3 给出可照做的办法',
      /https/i.test(text || '') && /(隧道|cloudflared)/i.test(text || '')
      && /上传扫描件/.test(text || ''))
    check('S4 文案里带上当前地址', /localhost|127\.0\.0\.1|http:\/\//.test(text || ''))

    const r = await S('Page.captureScreenshot', { format: 'png' })
    const file = path.join(OUT, 'h5_00_insecure.png')
    fs.writeFileSync(file, Buffer.from(r.result.data, 'base64'))
    console.log(`  📸 ${file}`)

    const pass = checks.filter((c) => c.ok).length
    const fails = checks.filter((c) => !c.ok)
    console.log(`\nPASS ${pass}  FAIL ${fails.length}`)
    process.exitCode = fails.length ? 1 : 0
  } finally {
    try { ws?.close() } catch { /* ignore */ }
    proc.kill()
  }
}

main().catch((e) => {
  console.error('脚本失败：', e.message)
  process.exit(1)
})
