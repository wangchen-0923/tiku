const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * 阅卷页「整页不滚、右栏自滚」验收（2026-11-21 二次返工）。
 *
 * ★ 上一版验收脚本只量了 `.score` 的 scrollHeight/clientHeight，
 *   漏掉了**整页** scrollHeight —— 而用户报的恰恰是「整页跟着上下滑」。
 *   本脚本三项都查：
 *     1) 宽屏（≥1200）document 不可滚（scrollHeight === clientHeight）
 *     2) 右栏内容溢出时，真实滚轮能把 `.score` 滚到底，且 window.scrollY 保持 0
 *     3) 窄屏（≤1200）允许整页滚，但右栏必须有可见高度（≥200）
 */
const fs = require('node:fs');
const path = require('node:path');

const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/review_ai_fix_screens');
const ASSIGN_ID = process.env.ZF_ASSIGN_ID || 3277;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

class Client {
  constructor(ws) {
    this.ws = ws; this.seq = 0; this.pending = new Map();
    ws.onmessage = (ev) => {
      const m = JSON.parse(ev.data);
      if (m.id && this.pending.has(m.id)) {
        const p = this.pending.get(m.id); this.pending.delete(m.id);
        m.error ? p.reject(new Error(JSON.stringify(m.error))) : p.resolve(m.result);
      }
    };
  }
  send(method, params = {}) {
    const id = ++this.seq;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }
}
async function connect() {
  const targets = await (await fetch(`${CDP}/json/list`)).json();
  const page = targets.find((t) => t.type === 'page');
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
  const c = new Client(ws);
  await c.send('Page.enable');
  await c.send('Runtime.enable');
  return c;
}
async function evaluate(c, expression) {
  const r = await c.send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
  if (r.exceptionDetails) {
    throw new Error(r.exceptionDetails.text + ' :: ' + (r.exceptionDetails.exception?.description || ''));
  }
  return r.result.value;
}
async function waitFor(c, expr, ms = 30000) {
  const t0 = Date.now();
  while (Date.now() - t0 < ms) {
    try { if (await evaluate(c, expr)) return Date.now() - t0; } catch (_) { /* nav */ }
    await sleep(120);
  }
  return -1;
}
async function shot(c, name) {
  await sleep(450);
  const r = await c.send('Page.captureScreenshot', { format: 'png', fromSurface: true, captureBeyondViewport: false });
  fs.writeFileSync(path.join(OUT, name), Buffer.from(r.data, 'base64'));
}

const FACTS = `(() => {
  const s = document.querySelector('.score');
  const de = document.documentElement;
  const aside = document.querySelector('.panel--right');
  const r = s ? s.getBoundingClientRect() : null;
  return {
    page: { sh: de.scrollHeight, ch: de.clientHeight, scrollable: de.scrollHeight > de.clientHeight + 1, y: Math.round(window.scrollY) },
    score: s ? {
      sh: s.scrollHeight, ch: s.clientHeight, top: Math.round(s.scrollTop),
      canScroll: s.scrollHeight > s.clientHeight + 4,
      atBottom: Math.round(s.scrollTop + s.clientHeight) >= s.scrollHeight - 4,
      rect: { top: Math.round(r.top), bottom: Math.round(r.bottom), h: Math.round(r.height) },
      ovY: getComputedStyle(s).overflowY, overscroll: getComputedStyle(s).overscrollBehaviorY,
    } : null,
    asideH: aside ? Math.round(aside.getBoundingClientRect().height) : 0,
  };
})()`;

/** 展开「答案与解析」，把右栏撑到最长（真实老师阅读时会展开） */
async function expandRefbox(c) {
  return evaluate(c, `(() => {
    const b = document.querySelector('.refbox__head');
    if (!b) return 'no-refbox';
    const box = document.querySelector('.refbox__body');
    if (!box) b.click();
    return 'ok';
  })()`);
}

/** 在右栏中心用真实滚轮滚 n 次，返回结果 */
async function wheelDown(c, times = 8) {
  const box = await evaluate(c, `(() => {
    const s = document.querySelector('.score');
    if (!s) return null;
    const r = s.getBoundingClientRect();
    return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + Math.min(r.height / 2, 200)) };
  })()`);
  if (!box) return null;
  await c.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: box.x, y: box.y });
  for (let i = 0; i < times; i += 1) {
    await c.send('Input.dispatchMouseEvent', {
      type: 'mouseWheel', x: box.x, y: box.y, deltaX: 0, deltaY: 300,
    });
    await sleep(90);
  }
  await sleep(250);
  return evaluate(c, FACTS);
}

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const c = await connect();
  await c.send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });

  const hasToken = await evaluate(c, `!!Object.keys(localStorage).find(k => k.includes('token'))`);
  if (!hasToken) {
    await c.send('Page.navigate', { url: `${BASE}/login` });
    await waitFor(c, 'document.readyState === "complete"');
    const set = async (ph, v) => evaluate(c, `(() => {
      const el = [...document.querySelectorAll('input')].find(e => e.getAttribute('placeholder') === ${JSON.stringify(ph)});
      if (!el) return false;
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(el, ${JSON.stringify(v)});
      el.dispatchEvent(new Event('input', { bubbles: true }));
      return true;
    })()`);
    const phs = await evaluate(c, '[...document.querySelectorAll("input")].map(e => e.getAttribute("placeholder"))');
    await set(phs.find((p) => p && (p.includes('用户名') || p.includes('账号'))), 'admin');
    await set(phs.find((p) => p && p.includes('密码')), DEV_ADMIN_PASS);
    await evaluate(c, `(() => { const b = [...document.querySelectorAll('button')].find(e => e.textContent.trim().includes('登录')); if (b) b.click(); return true; })()`);
    await sleep(2500);
  }

  await c.send('Page.navigate', { url: `${BASE}/assignments/${ASSIGN_ID}/review` });
  await waitFor(c, 'document.querySelectorAll(".item").length > 0');
  await sleep(1800);
  await expandRefbox(c);
  await sleep(500);

  const sizes = [[1440, 900], [1440, 760], [1440, 620], [1920, 1080], [1366, 768], [1024, 800]];
  const rows = [];
  const problems = [];

  for (const [w, h] of sizes) {
    await c.send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 1, mobile: false });
    await sleep(800);
    await evaluate(c, `(() => { const s = document.querySelector('.score'); if (s) s.scrollTop = 0; window.scrollTo(0, 0); return true; })()`);
    await sleep(200);
    const before = await evaluate(c, FACTS);
    const afterWheel = await wheelDown(c, 10);
    const name = `30-右栏自滚-${w}x${h}.png`;
    await shot(c, name);
    const row = {
      viewport: `${w}x${h}`,
      pageScrollable: before.page.scrollable,
      pageSH: before.page.sh,
      pageCH: before.page.ch,
      pageYAfterWheel: afterWheel?.page.y,
      scoreH: before.score?.rect.h,
      scoreSH: before.score?.sh,
      scoreCH: before.score?.ch,
      canScroll: before.score?.canScroll,
      scrolledToBottom: afterWheel?.score?.atBottom,
      asideH: before.asideH,
    };
    rows.push(row);
    console.log(`[${w}x${h}] 整页滚=${row.pageScrollable}(${row.pageSH}/${row.pageCH}) `
      + `y=${row.pageYAfterWheel} | 右栏 ${row.scoreCH}/${row.scoreSH} 可滚=${row.canScroll} 到底=${row.scrolledToBottom}`);

    if (w > 1200) {
      if (row.pageScrollable) problems.push(`${w}x${h} 整页仍可滚（${row.pageSH} > ${row.pageCH}）`);
      if (row.pageYAfterWheel !== 0) problems.push(`${w}x${h} 右栏滚轮带动了整页（scrollY=${row.pageYAfterWheel}）`);
      if (row.canScroll && !row.scrolledToBottom) problems.push(`${w}x${h} 右栏溢出但滚不到底`);
    } else if (row.asideH < 200) {
      problems.push(`${w}x${h} 右栏只有 ${row.asideH}px 高（应 ≥200）`);
    }
  }

  fs.writeFileSync(path.join(OUT, 'scroll-fix-report.json'), JSON.stringify({ rows, problems }, null, 2), 'utf8');
  // 恢复常见视口，免得留下奇怪的尺寸给人看
  await c.send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
  if (problems.length) {
    console.error('\n[FAIL]\n- ' + problems.join('\n- '));
    process.exit(1);
  }
  console.log('\n[OK] 宽屏整页不滚、右栏自滚到底；窄屏右栏有可见高度');
  process.exit(0);
}

main().catch((e) => { console.error('FAIL', e); process.exit(1); });
