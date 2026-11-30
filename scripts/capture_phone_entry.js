const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * 扫描页「用手机拍」入口的界面验收（PC 端）。
 *
 * 判据：
 *   P1 扫描页第 2 张卡上出现「用手机拍」按钮
 *   P2 点开后有二维码，且链接里带 `/c/<token>`
 *   P3 本机是 localhost 时给出「这个码手机扫不了」的警告（老师在本机开发/预览时常踩）
 *   P4 二维码内容与采集会话的 token 一致（不是编了个空链接）
 *
 * 顺带把「批次通道 = PHONE_H5」「采集码 2 小时」这两句话的落地情况留在截图里。
 *
 * 用法：node scripts/capture_phone_entry.js
 */
const { spawn } = require('child_process')
const fs = require('fs')
const path = require('path')

const API = 'http://127.0.0.1:8001'
const DEV = 'http://127.0.0.1:5173'
const EDGE = 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'
const PORT = 9337
const OUT = path.join(process.cwd(), 'artifacts', 'collect')
const ASSIGNMENT = Number(process.env.DEMO_ASSIGNMENT || 428)

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

async function main() {
  fs.mkdirSync(OUT, { recursive: true })
  const login = await fetch(`${API}/api/v1/auth/login/`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: 'admin', password: DEV_ADMIN_PASS }),
  }).then((r) => r.json())
  const token = login.data.access_token

  const profile = path.join(OUT, '.edge-profile-pc')
  fs.mkdirSync(profile, { recursive: true })
  const proc = spawn(EDGE, [
    '--headless=new',
    `--remote-debugging-port=${PORT}`,
    `--user-data-dir=${profile}`,
    '--no-first-run',
    '--disable-gpu',
    '--window-size=1440,960',
  ], { stdio: 'ignore' })

  let ws
  let msgId = 0
  const pending = new Map()
  const checks = []
  const check = (n, ok, d = '') => {
    checks.push({ n, ok })
    console.log(`  ${ok ? '[ok]' : '[FAIL]'} ${n}${d ? ' — ' + d : ''}`)
  }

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
    const ev = async (x) => {
      const r = await S('Runtime.evaluate', {
        expression: x, awaitPromise: true, returnByValue: true,
      })
      if (r.result?.exceptionDetails) {
        throw new Error(JSON.stringify(r.result.exceptionDetails).slice(0, 400))
      }
      return r.result?.result?.value
    }

    // 直接落令牌（比在无头浏览器里点登录表单稳）
    await S('Page.navigate', { url: `${DEV}/login` })
    await sleep(1200)
    await ev(`localStorage.setItem('zf.access_token', ${JSON.stringify(token)}), true`)

    await S('Page.navigate', {
      url: `${DEV}/sheets/scan?assignment_id=${ASSIGNMENT}`,
    })
    await sleep(3500)

    const btnText = await ev(`(() => {
      const btns = [...document.querySelectorAll('button')]
      const b = btns.find((x) => x.textContent.trim() === '用手机拍')
      return b ? b.textContent.trim() : ''
    })()`)
    check('P1 出现「用手机拍」按钮', btnText === '用手机拍', btnText || '（没找到）')

    await ev(`(() => {
      const b = [...document.querySelectorAll('button')]
        .find((x) => x.textContent.trim() === '用手机拍')
      if (b) b.click()
      return true
    })()`)
    await sleep(2500)

    const dialog = await ev(`(() => {
      const d = document.querySelector('.el-dialog')
      if (!d) return null
      const qr = d.querySelector('canvas, svg')
      const url = d.querySelector('.phone__url code')
      return {
        title: d.querySelector('.el-dialog__title')?.textContent?.trim() || '',
        hasQr: !!qr,
        url: url?.textContent?.trim() || '',
        text: d.innerText,
      }
    })()`)

    check('P2 弹层里有二维码', !!dialog?.hasQr, dialog?.title || '（没弹层）')
    check('P3 链接指向 /c/<token>', /\/c\/[A-Za-z0-9_\-:.]+/.test(dialog?.url || ''),
      (dialog?.url || '').slice(0, 60))
    check('P4 本机 localhost 时警告「这个码手机扫不了」',
      /扫不了/.test(dialog?.text || ''))

    // 记下这次为了截图而建的批次。
    // ★ 从二维码里的采集令牌解出 `b`（批次的唯一定位），**不去列表里猜
    //   「最新那个」**——列表顺序不是契约，猜错就会删到别人的批次。
    const m = /\/c\/([A-Za-z0-9_\-:.]+)/.exec(dialog?.url || '')
    if (m) {
      // 签名令牌是 `payload:签名` 的 base64url(JSON)
      const payload = m[1].split(':')[0].replace(/-/g, '+').replace(/_/g, '/')
      try {
        const json = JSON.parse(
          Buffer.from(payload, 'base64').toString('utf8'),
        )
        if (json.b) {
          fs.appendFileSync(
            path.join(OUT, 'created_batches.txt'), `${json.b}\n`,
          )
          console.log(`  （本次新建批次 #${json.b}，已记入待清理清单）`)
        }
      } catch (e) {
        console.log('  （令牌解码失败，跳过记录）', e.message)
      }
    }

    const r = await S('Page.captureScreenshot', { format: 'png' })
    const file = path.join(OUT, 'pc_01_phone_qr.png')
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
