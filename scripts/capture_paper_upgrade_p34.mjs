import { spawn } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'

const OUT_DIR = 'd:/tiku/artifacts/paper_upgrade_p34'
const USER_DATA_DIR = 'd:/tiku/.cache/edge_p34'
const EDGE_PATH = 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'
const CDP_PORT = 9225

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

    // 1. 打开登录页并登录
    await cdp.send('Page.navigate', { url: 'http://127.0.0.1:5173/login' })
    await sleep(1500)
    const loginOk = await cdp.eval(`(() => {
      const inputs = [...document.querySelectorAll('input')];
      const u = inputs.find(i => i.type === 'text' || !i.type);
      const p = inputs.find(i => i.type === 'password');
      if (!u || !p) return 'NO_INPUTS';
      const setVal = (el, val) => {
        el.value = val;
        el.dispatchEvent(new Event('input', { bubbles: true }));
      };
      setVal(u, 'admin');
      setVal(p, 'zhifou@2026');
      const btn = [...document.querySelectorAll('button')].find(b => b.textContent.includes('登'));
      if (btn) btn.click();
      return 'CLICKED';
    })()`)
    console.log('Login:', loginOk)
    await sleep(2000)

    // 2. 进试卷列表 -> 点新建试卷 -> 截 01
    await cdp.send('Page.navigate', { url: 'http://127.0.0.1:5173/papers' })
    await sleep(1800)
    await cdp.eval(`(() => {
      const btn = [...document.querySelectorAll('button')].find(b => b.textContent.includes('新建试卷'));
      if (btn) btn.click();
    })()`)
    await sleep(800)
    await cdp.screenshot('01_list_create_ai_blueprint.png')

    // 关闭弹窗并找第一份试卷进入组卷工作台
    await cdp.eval(`(() => {
      const close = document.querySelector('.el-dialog__headerbtn');
      if (close) close.click();
    })()`)
    await sleep(500)

    const paperUrl = await cdp.eval(`(() => {
      const row = document.querySelector('.el-table__body-wrapper tbody tr');
      if (row) row.click();
      return location.href;
    })()`)
    await sleep(2200)
    const curHref = await cdp.eval('location.href')
    console.log('Compose URL:', curHref, 'from:', paperUrl)

    // 3. 截 02: 规则配置区（近期去重 + AI 蓝图）
    await cdp.eval('window.scrollTo(0, 0)')
    await sleep(600)
    await cdp.screenshot('02_compose_rules_recent_ai.png')

    // 4. 截 03: 卷面题与候选池
    await cdp.eval(`(() => {
      const el = [...document.querySelectorAll('h2')].find(h => h.textContent.includes('当前卷面') || h.textContent.includes('候选池'));
      if (el) el.scrollIntoView({ behavior: 'instant', block: 'start' });
      else window.scrollTo(0, 420);
    })()`)
    await sleep(600)
    await cdp.screenshot('03_compose_items_variant_btn.png')

    // 5. 截 04: AI 语义审卷卡片
    await cdp.eval(`(() => {
      const el = [...document.querySelectorAll('h2')].find(h => h.textContent.includes('AI 语义审卷'));
      if (el) el.scrollIntoView({ behavior: 'instant', block: 'center' });
    })()`)
    await sleep(600)
    await cdp.screenshot('04_compose_semantic_audit.png')

    // 6. 截 05: 双向细目表与命题说明卡片
    await cdp.eval(`(() => {
      const el = [...document.querySelectorAll('h2')].find(h => h.textContent.includes('双向细目表'));
      if (el) el.scrollIntoView({ behavior: 'instant', block: 'center' });
    })()`)
    await sleep(600)
    await cdp.screenshot('05_compose_blueprint_table.png')

    // 生成画廊 index.html
    const files = [
      ['01_list_create_ai_blueprint.png', '1. 试卷列表 · 新建弹窗 AI 蓝图规划'],
      ['02_compose_rules_recent_ai.png', '2. 组卷工作台 · 近期去重与 AI 蓝图'],
      ['03_compose_items_variant_btn.png', '3. 卷面操作（换题/AI变式）与候选池归因'],
      ['04_compose_semantic_audit.png', '4. AI 语义审卷（非阻断）'],
      ['05_compose_blueprint_table.png', '5. 双向细目表与 AI 命题说明'],
    ]
    const html = `<!doctype html><meta charset="utf-8"><title>Phase 3-4 UI 验收画廊</title>
<style>body{font-family:system-ui;max-width:1280px;margin:24px auto;padding:0 16px;background:#f7f8fa}
.card{background:#fff;border:1px solid #e5e7eb;border-radius:10px;padding:16px;margin-bottom:20px}
img{width:100%;border:1px solid #e5e7eb;border-radius:6px}</style>
<h1>组卷板块 Phase 3–4 界面验收画廊</h1>
${files.map(([f, t]) => `<div class="card"><h3>${t}</h3><img src="./${f}" /></div>`).join('\n')}`
    fs.writeFileSync(path.join(OUT_DIR, 'index.html'), html, 'utf-8')
    console.log('GALLERY:', path.join(OUT_DIR, 'index.html'))
  } finally {
    if (cdp) cdp.close()
    try { edge.kill('SIGKILL') } catch {}
  }
}

main().catch((err) => {
  console.error(err)
  process.exit(1)
})
