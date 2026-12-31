import fs from 'node:fs'
import path from 'node:path'
import { spawn } from 'node:child_process'

const OUT_DIR = 'D:/tiku/artifacts/paper_upgrade_p12'
const PROFILE_DIR = `D:/tiku/.cache/pw/paper_p12_${Date.now()}`
const BASE = 'http://127.0.0.1:5173'
const API_BASE = 'http://127.0.0.1:8001'
const PORT = 9235

function findEdge() {
  const candidates = [
    'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
    'C:/Program Files/Microsoft/Edge/Application/msedge.exe',
  ]
  for (const p of candidates) {
    if (fs.existsSync(p)) return p
  }
  throw new Error('未找到 msedge.exe')
}

async function waitForPort(url, timeoutMs = 15000) {
  const start = Date.now()
  while (Date.now() - start < timeoutMs) {
    try {
      const r = await fetch(url)
      if (r.ok) return await r.json()
    } catch {
      /* retry */
    }
    await new Promise((r) => setTimeout(r, 300))
  }
  throw new Error('Edge remote debugging port 超时')
}

class CDPClient {
  constructor(wsUrl) {
    this.ws = new WebSocket(wsUrl)
    this.id = 0
    this.pending = new Map()
    this.ready = new Promise((resolve, reject) => {
      this.ws.onopen = resolve
      this.ws.onerror = reject
    })
    this.ws.onmessage = (e) => {
      const m = JSON.parse(e.data)
      if (m.id && this.pending.has(m.id)) {
        const { resolve, reject } = this.pending.get(m.id)
        this.pending.delete(m.id)
        if (m.error) reject(new Error(JSON.stringify(m.error)))
        else resolve(m.result)
      }
    }
  }
  async send(method, params = {}) {
    await this.ready
    const id = ++this.id
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject })
      this.ws.send(JSON.stringify({ id, method, params }))
    })
  }
  async evalJS(expr) {
    const res = await this.send('Runtime.evaluate', {
      expression: `(async () => { ${expr} })()`,
      awaitPromise: true,
      returnByValue: true,
    })
    if (res.exceptionDetails) {
      throw new Error(JSON.stringify(res.exceptionDetails))
    }
    return res.result?.value
  }
  async waitFor(selectorOrFn, timeoutMs = 12000) {
    const start = Date.now()
    while (Date.now() - start < timeoutMs) {
      const ok = await this.evalJS(`
        const fn = ${typeof selectorOrFn === 'string'
          ? `() => !!document.querySelector(${JSON.stringify(selectorOrFn)})`
          : selectorOrFn.toString()};
        return !!fn();
      `)
      if (ok) return true
      await new Promise((r) => setTimeout(r, 250))
    }
    throw new Error(`waitFor 超时: ${selectorOrFn}`)
  }
  async goto(url) {
    await this.send('Page.navigate', { url })
    await new Promise((r) => setTimeout(r, 800))
    await this.waitFor(() => document.readyState === 'complete')
    await new Promise((r) => setTimeout(r, 600))
  }
  async screenshot(filename, fullPage = false) {
    let params = { format: 'png' }
    if (fullPage) {
      const metrics = await this.send('Page.getLayoutMetrics')
      const w = Math.ceil(metrics.contentSize.width)
      const h = Math.min(3000, Math.ceil(metrics.contentSize.height))
      await this.send('Emulation.setDeviceMetricsOverride', {
        width: 1440,
        height: h,
        deviceScaleFactor: 1,
        mobile: false,
      })
      params.captureBeyondViewport = true
    }
    const { data } = await this.send('Page.captureScreenshot', params)
    if (fullPage) {
      await this.send('Emulation.clearDeviceMetricsOverride')
    }
    fs.writeFileSync(path.join(OUT_DIR, filename), Buffer.from(data, 'base64'))
    console.log('SAVED', filename)
  }
  close() {
    this.ws.close()
  }
}

async function apiJson(pathname, token, opts = {}) {
  const r = await fetch(`${API_BASE}${pathname}`, {
    method: opts.method || 'GET',
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  })
  const j = await r.json().catch(() => ({}))
  return { status: r.status, body: j }
}

async function main() {
  if (fs.existsSync(OUT_DIR)) {
    fs.rmSync(OUT_DIR, { recursive: true, force: true })
  }
  fs.mkdirSync(OUT_DIR, { recursive: true })
  fs.mkdirSync(PROFILE_DIR, { recursive: true })

  const edge = spawn(findEdge(), [
    `--remote-debugging-port=${PORT}`,
    '--headless=new',
    '--no-sandbox',
    '--disable-gpu',
    `--user-data-dir=${PROFILE_DIR}`,
    '--window-size=1440,900',
  ], { stdio: 'ignore' })

  let cdp = null
  let createdPaperId = null
  let token = ''

  try {
    await waitForPort(`http://127.0.0.1:${PORT}/json/version`)
    const targets = await waitForPort(`http://127.0.0.1:${PORT}/json/list`)
    const pg = targets.find((x) => x.type === 'page')
    if (!pg) throw new Error('未找到调试页面')

    cdp = new CDPClient(pg.webSocketDebuggerUrl)
    await cdp.send('Page.enable')
    await cdp.send('Runtime.enable')
    await cdp.send('Network.enable')
    await cdp.send('Network.setCacheDisabled', { cacheDisabled: true })
    await cdp.send('Emulation.setDeviceMetricsOverride', {
      width: 1440,
      height: 900,
      deviceScaleFactor: 1,
      mobile: false,
    })

    // 1. 先通过 API 登录 admin 拿 token 并写 localStorage（可靠无输入延迟）
    const loginRes = await apiJson('/api/v1/auth/login/', '', {
      method: 'POST',
      body: { username: 'admin', password: 'zhifou@2026' },
    })
    token = loginRes.body?.data?.access_token
    if (!token) throw new Error(`登录失败: ${JSON.stringify(loginRes)}`)

    await cdp.goto(`${BASE}/login`)
    await cdp.evalJS(`
      localStorage.setItem('zf.access_token', ${JSON.stringify(token)});
      localStorage.setItem('zf.refresh_token', ${JSON.stringify(loginRes.body?.data?.refresh_token || '')});
    `)

    // 找一门有题的课程
    const coursesResp = await apiJson('/api/v1/knowledge/courses/', token)
    const courses = coursesResp.body?.data?.items || coursesResp.body?.data || []
    let pickedCourseId = courses[0]?.id
    for (const c of courses) {
      const sum = await apiJson(`/api/v1/papers/candidates/summary/?course_id=${c.id}`, token)
      if ((sum.body?.data?.total_usable || 0) >= 5) {
        pickedCourseId = c.id
        break
      }
    }

    // 2. 试卷列表 + 打开新建弹窗
    await cdp.goto(`${BASE}/papers`)
    await cdp.waitFor('.pp-listhead')
    await cdp.evalJS(`
      const btn = [...document.querySelectorAll('button')].find((b) => b.textContent?.includes('新建试卷'));
      btn?.click();
    `)
    await cdp.waitFor('.el-dialog')
    await new Promise((r) => setTimeout(r, 500))
    await cdp.screenshot('01-paper-list-create.png')

    // 3. 造一份临时草稿卷并组题
    const createRes = await apiJson('/api/v1/papers/', token, {
      method: 'POST',
      body: {
        course_id: pickedCourseId,
        title: `PW验收临时卷-${Date.now()}`,
        purpose: 'QUIZ',
        compose_mode: 'RULE',
        compose_config: {
          sections: [
            { title: '一、单项选择题', type: 'SINGLE_CHOICE', count: 5, score_each: 4, difficulty_range: [1, 5] },
            { title: '二、判断题', type: 'TRUE_FALSE', count: 3, score_each: 2, difficulty_range: [1, 5] },
          ],
          kp_max: 4,
        },
      },
    })
    createdPaperId = createRes.body?.data?.id
    if (!createdPaperId) throw new Error('创建临时试卷失败')
    await apiJson(`/api/v1/papers/${createdPaperId}/compose/`, token, {
      method: 'POST',
      body: { allow_partial: true },
    })

    // 4. 组卷工作台首屏
    await cdp.goto(`${BASE}/papers/${createdPaperId}`)
    await cdp.waitFor('.avail-badge')
    await new Promise((r) => setTimeout(r, 900))
    await cdp.screenshot('02-compose-overview.png', true)

    // 5. 智能配分弹窗
    await cdp.evalJS(`
      const btn = [...document.querySelectorAll('button')].find((b) => b.textContent?.includes('智能配分'));
      btn?.click();
    `)
    await cdp.waitFor('.el-dialog .el-table__row')
    await new Promise((r) => setTimeout(r, 500))
    await cdp.screenshot('03-compose-alloc.png')
    await cdp.evalJS(`
      const btn = [...document.querySelectorAll('.el-dialog__footer button')].find((b) => b.textContent?.includes('取消'));
      btn?.click();
    `)
    await new Promise((r) => setTimeout(r, 400))

    // 6. 候选池勾选 + 展开
    await cdp.evalJS(`
      const cards = [...document.querySelectorAll('.zf-card')];
      const candCard = cards.find((c) => c.textContent?.includes('候选池'));
      candCard?.scrollIntoView({ block: 'center' });
    `)
    await new Promise((r) => setTimeout(r, 500))
    await cdp.evalJS(`
      const cards = [...document.querySelectorAll('.zf-card')];
      const candCard = cards.find((c) => c.textContent?.includes('候选池'));
      const chks = candCard?.querySelectorAll('.el-table__body .el-checkbox__input');
      if (chks && chks.length >= 2) {
        chks[0].click();
        chks[1].click();
      }
      const expandBtn = candCard?.querySelector('.el-table__expand-icon');
      expandBtn?.click();
    `)
    await new Promise((r) => setTimeout(r, 500))
    await cdp.screenshot('04-compose-candidates-batch.png')

    // 7. 触发缺口 → AI 补题抽屉（通过 PATCH 增加一个必然缺口的 ANALYSIS 大题后点组卷）
    await apiJson(`/api/v1/papers/${createdPaperId}/`, token, {
      method: 'PATCH',
      body: {
        compose_config: {
          sections: [
            { title: '一、单项选择题', type: 'SINGLE_CHOICE', count: 5, score_each: 4, difficulty_range: [1, 5] },
            { title: '二、分析题', type: 'ANALYSIS', count: 50, score_each: 10, difficulty_range: [1, 5] },
          ],
          kp_max: 4,
        },
      },
    })
    await cdp.goto(`${BASE}/papers/${createdPaperId}`)
    await cdp.waitFor('.avail-badge')
    await cdp.evalJS(`
      window.scrollTo(0, 0);
      const btn = [...document.querySelectorAll('button')].find((b) => b.textContent?.trim() === '按规则组卷');
      btn?.click();
    `)
    await cdp.waitFor('.gaps')
    await new Promise((r) => setTimeout(r, 400))
    await cdp.evalJS(`
      const btn = [...document.querySelectorAll('.gaps button')].find((b) => b.textContent?.includes('AI 补题'));
      btn?.click();
    `)
    await cdp.waitFor('.el-drawer .el-form')
    await new Promise((r) => setTimeout(r, 700))
    await cdp.screenshot('05-compose-ai-gap.png')

    // 8. 题库试题篮
    await cdp.goto(`${BASE}/questions`)
    await cdp.evalJS(`
      localStorage.setItem('zf.paper_cart.v1', JSON.stringify([
        { id: 1, type: 'SINGLE_CHOICE', typeLabel: '单项选择', stemPreview: '演示单选题：带传动工作时打滑的原因是', score: 2 },
        { id: 2, type: 'TRUE_FALSE', typeLabel: '判断题', stemPreview: '演示判断题：基准孔的基本偏差代号为 H', score: 1 }
      ]));
    `)
    await cdp.goto(`${BASE}/questions`)
    await cdp.waitFor('.pcart-pill')
    await cdp.evalJS(`document.querySelector('.pcart-pill')?.click();`)
    await cdp.waitFor('.el-drawer .pcart-list')
    await new Promise((r) => setTimeout(r, 600))
    await cdp.screenshot('06-paper-cart-dock.png')
    await cdp.evalJS(`localStorage.removeItem('zf.paper_cart.v1');`)

    // 9. 导出预览页（等 loading mask 消失再截图）
    await cdp.goto(`${BASE}/papers/${createdPaperId}/export`)
    await cdp.waitFor('.pex__body')
    await cdp.waitFor(() => !document.querySelector('.pex .el-loading-mask'))
    await new Promise((r) => setTimeout(r, 800))
    await cdp.screenshot('07-paper-export.png')

    console.log('ALL_SCREENSHOTS_CAPTURED')
  } finally {
    if (createdPaperId && token) {
      await apiJson(`/api/v1/papers/${createdPaperId}/`, token, { method: 'DELETE' }).catch(() => {})
    }
    if (cdp) cdp.close()
    edge.kill()
    try {
      fs.rmSync(PROFILE_DIR, { recursive: true, force: true })
    } catch {
      /* ignore */
    }
  }
}

main().catch((e) => {
  console.error(e)
  process.exit(1)
})
