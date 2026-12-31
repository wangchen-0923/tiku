import { spawn } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'

const OUT_DIR = 'd:/tiku/artifacts/paper_ux_fix'
const USER_DATA_DIR = 'd:/tiku/.cache/edge_ux_fix'
const EDGE_PATH = 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'
const CDP_PORT = 9226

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

async function main() {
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

    // 1. 登录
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
    await sleep(2000)

    // 2. 打开新建弹窗 -> 展示 RULE 模式树形知识点选择器
    await cdp.send('Page.navigate', { url: 'http://127.0.0.1:5173/papers' })
    await sleep(1800)
    await cdp.eval(`(() => {
      const btn = [...document.querySelectorAll('button')].find(b => b.textContent.includes('新建试卷'));
      if (btn) btn.click();
    })()`)
    await sleep(1200)
    await cdp.screenshot('01_create_tree_picker.png')

    // 关闭弹窗进入第一张试卷工作台
    await cdp.eval(`(() => {
      const close = document.querySelector('.el-dialog__headerbtn');
      if (close) close.click();
    })()`)
    await sleep(500)
    await cdp.eval(`(() => {
      const row = document.querySelector('.el-table__body-wrapper tbody tr');
      if (row) row.click();
    })()`)
    await sleep(2200)

    // 3. 组卷工作台两栏对比（右侧当前卷面撑满无空白）
    await cdp.eval('window.scrollTo(0, 0)')
    await sleep(600)
    await cdp.screenshot('02_compose_two_cols_no_gap.png')

    // 4. 点击知识点范围「选择」按钮，展示工作台树形选择器弹窗
    await cdp.eval(`(() => {
      const btn = [...document.querySelectorAll('button')].find(b => b.textContent.trim() === '选择');
      if (btn) btn.click();
    })()`)
    await sleep(900)
    await cdp.screenshot('03_compose_tree_picker_dialog.png')

    // 5. 关闭知识点弹窗，真实点击当前卷面第 1 题题干打开题目详情抽屉
    await cdp.eval(`(() => {
      const close = document.querySelector('.el-dialog__headerbtn');
      if (close) close.click();
    })()`)
    await sleep(500)
    await cdp.eval(`(() => {
      const stem = document.querySelector('.paper-table-wrap .stem-link');
      if (stem) stem.click();
    })()`)
    await sleep(1400)
    await cdp.screenshot('04_compose_question_detail_drawer.png')
  } finally {
    if (cdp) cdp.close()
    try { edge.kill('SIGKILL') } catch {}
  }
}

main().catch((err) => {
  console.error(err)
  process.exit(1)
})
