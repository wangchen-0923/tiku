import { spawn } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'

const OUT_DIR = 'd:/tiku/artifacts/paper_export_upgrade'
const USER_DATA_DIR = 'd:/tiku/.cache/edge_export_upgrade'
const EDGE_PATH = 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'
const CDP_PORT = 9228

fs.mkdirSync(OUT_DIR, { recursive: true })
fs.mkdirSync(USER_DATA_DIR, { recursive: true })

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

async function fetchJson(url) {
  const res = await fetch(url)
  if (!res.ok) throw new Error(`HTTP ${res.status} for ${url}`)
  return res.json()
}

class CDP {
  constructor(wsUrl) {
    this.ws = new WebSocket(wsUrl)
    this.id = 0
    this.pending = new Map()
    this.ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data)
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id)
        this.pending.delete(msg.id)
        if (msg.error) reject(new Error(JSON.stringify(msg.error)))
        else resolve(msg.result)
      }
    }
  }
  async open() {
    if (this.ws.readyState === 1) return
    await new Promise((res, rej) => {
      this.ws.onopen = res
      this.ws.onerror = rej
    })
  }
  send(method, params = {}) {
    const id = ++this.id
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject })
      this.ws.send(JSON.stringify({ id, method, params }))
    })
  }
  async eval(expr) {
    const r = await this.send('Runtime.evaluate', {
      expression: expr,
      awaitPromise: true,
      returnByValue: true,
    })
    return r?.result?.value
  }
  async screenshot(filename) {
    const { data } = await this.send('Page.captureScreenshot', { format: 'png' })
    const full = path.join(OUT_DIR, filename)
    fs.writeFileSync(full, Buffer.from(data, 'base64'))
    console.log('CAPTURED:', full)
  }
  close() {
    try { this.ws.close() } catch {}
  }
}

async function waitFor(cdp, expr, timeoutMs = 15000) {
  const start = Date.now()
  while (Date.now() - start < timeoutMs) {
    const ok = await cdp.eval(expr)
    if (ok) return true
    await sleep(250)
  }
  throw new Error(`waitFor timeout: ${expr}`)
}

async function main() {
  // 1) 通过 API 登录获取 token 并找到题量最大的试卷
  const loginRes = await fetch('http://127.0.0.1:8001/api/v1/auth/login/', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: 'admin', password: 'zhifou@2026' }),
  })
  const loginJson = await loginRes.json()
  const token = loginJson?.data?.access_token
  const user = loginJson?.data?.user
  if (!token) throw new Error('登录失败: ' + JSON.stringify(loginJson))

  const listRes = await fetch('http://127.0.0.1:8001/api/v1/papers/?page_size=50', {
    headers: { Authorization: `Bearer ${token}` },
  })
  const listJson = await listRes.json()
  const papers = (listJson?.data?.items || []).filter((p) => (p.item_count || 0) >= 5)
  if (!papers.length) throw new Error('没有可用试卷')
  papers.sort((a, b) => (b.item_count || 0) - (a.item_count || 0))
  const pid = papers[0].id
  console.log('USING PAPER:', pid, papers[0].title, 'items=', papers[0].item_count)

  // 2) 启动 Edge 无头
  const edge = spawn(EDGE_PATH, [
    `--remote-debugging-port=${CDP_PORT}`,
    '--headless=new',
    '--no-sandbox',
    '--disable-gpu',
    '--window-size=1440,960',
    `--user-data-dir=${USER_DATA_DIR}`,
    'about:blank',
  ], { stdio: 'ignore' })

  let cdp = null
  try {
    let targets = []
    for (let i = 0; i < 30; i++) {
      try {
        targets = await fetchJson(`http://127.0.0.1:${CDP_PORT}/json/list`)
        if (targets.some((t) => t.type === 'page')) break
      } catch {}
      await sleep(300)
    }
    const pageTarget = targets.find((t) => t.type === 'page')
    if (!pageTarget) throw new Error('Edge page target not found')

    cdp = new CDP(pageTarget.webSocketDebuggerUrl)
    await cdp.open()
    await cdp.send('Page.enable')
    await cdp.send('Runtime.enable')
    await cdp.send('Emulation.setDeviceMetricsOverride', {
      width: 1440,
      height: 960,
      deviceScaleFactor: 1,
      mobile: false,
    })

    // 真实登录（与前端 auth store 一致）
    await cdp.send('Page.navigate', { url: 'http://127.0.0.1:5173/login' })
    await sleep(1500)
    await cdp.eval(`(() => {
      const inputs = [...document.querySelectorAll('input')];
      const u = inputs.find(i => i.type === 'text' || !i.type);
      const p = inputs.find(i => i.type === 'password');
      if (u && p) {
        u.value = 'admin'; u.dispatchEvent(new Event('input', { bubbles: true }));
        p.value = 'zhifou@2026'; p.dispatchEvent(new Event('input', { bubbles: true }));
        const btn = [...document.querySelectorAll('button')].find(b => b.textContent.includes('登'));
        if (btn) btn.click();
      }
    })()`)
    await sleep(2200)

    await cdp.send('Page.navigate', { url: `http://127.0.0.1:5173/papers/${pid}/export` })
    await waitFor(cdp, `document.querySelectorAll('.pvc__page').length > 0 && Array.from(document.querySelectorAll('.el-loading-mask')).every(el => el.style.display === 'none' || getComputedStyle(el).display === 'none')`, 20000)
    await sleep(600)
    await cdp.screenshot('01_export_default.png')

    // 2) 点击「A3 双栏」预设与「紧凑」密度
    await cdp.eval(`(() => {
      const btns = Array.from(document.querySelectorAll('.plf__sticky button'));
      const b1 = btns.find(x => x.textContent.includes('A3 双栏'));
      b1?.click();
      const b2 = btns.find(x => x.textContent.trim() === '紧凑');
      b2?.click();
      return !!(b1 && b2);
    })()`)
    await sleep(1000)
    await waitFor(cdp, `document.querySelector('.pvc__col-div') !== null && document.querySelector('.pvc__bind-line') !== null`, 15000)
    await sleep(500)
    await cdp.screenshot('02_export_a3_landscape_2col_binding.png')

    // 3) 切换到「卷头与留白」Tab
    await cdp.eval(`(() => {
      const tabs = Array.from(document.querySelectorAll('.plf__tabs .el-tabs__item'));
      const t = tabs.find(x => x.textContent.includes('卷头与留白'));
      t?.click();
      return !!t;
    })()`)
    await sleep(500)
    await cdp.screenshot('03_export_spacing_and_overrides.png')

    // 4) 切换到「答案与解析」视图
    await cdp.eval(`(() => {
      const radios = Array.from(document.querySelectorAll('.pex__toolbar .el-radio-button'));
      const r = radios.find(x => x.textContent.includes('答案与解析'));
      r?.click();
      return !!r;
    })()`)
    await waitFor(cdp, `document.querySelectorAll('.pap__item').length > 0`, 15000)
    await sleep(500)
    await cdp.screenshot('04_export_answer_and_analysis.png')
    console.log('ALL CAPTURED OK')
  } catch (err) {
    try {
      const info = await cdp?.eval(`({ url: location.href, text: (document.body?.innerText || '').slice(0, 400) })`)
      console.error('ERR STATE:', info)
      await cdp?.screenshot('error_state.png')
    } catch {}
    throw err
  } finally {
    cdp?.close()
    try { edge.kill('SIGKILL') } catch {}
  }
}

main().catch((e) => {
  console.error(e)
  process.exit(1)
})
