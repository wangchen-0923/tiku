const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * 右栏「内容过多能不能滚」专项验收（2026-11-21）。
 *
 * ★ 为什么要单独一个脚本：`capture_review_ai_fixes.js` 用的是填空题（内容短），
 *   1440×900 与 1440×760 下 `scrollHeight === clientHeight` —— 没有溢出，
 *   也就**证明不了**「能滚」。这条只能靠把视口压矮，制造真实的溢出。
 *
 * ★ 顺带验 1024：上一版在 1024 下把右栏压成 32px 高的一条
 *   （滚动条存在、内容露不出来），现在要求「有可见高度」。
 */
const fs = require('node:fs');
const path = require('node:path');

const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/review_ai_fix_screens');
const ASSIGN_ID = 3277;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const js = (v) => JSON.stringify(v);

class Client {
  constructor(ws) {
    this.ws = ws; this.seq = 0; this.pending = new Map();
    ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(JSON.stringify(msg.error)));
        else resolve(msg.result);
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
  const r = await c.send('Runtime.evaluate', {
    expression, returnByValue: true, awaitPromise: true,
  });
  if (r.exceptionDetails) {
    throw new Error(r.exceptionDetails.text + ' :: '
      + (r.exceptionDetails.exception?.description || ''));
  }
  return r.result.value;
}
async function waitFor(c, expr, ms = 20000) {
  const t0 = Date.now();
  while (Date.now() - t0 < ms) {
    try { if (await evaluate(c, expr)) return Date.now() - t0; } catch (_) { /* 导航中 */ }
    await sleep(100);
  }
  return -1;
}
async function shot(c, name) {
  await sleep(600);
  const r = await c.send('Page.captureScreenshot', {
    format: 'png', fromSurface: true, captureBeyondViewport: false,
  });
  fs.writeFileSync(path.join(OUT, name), Buffer.from(r.data, 'base64'));
  console.log('  [SHOT]', name);
}
const scoreFacts = `(() => {
  const s = document.querySelector('.score');
  if (!s) return null;
  return {
    h: s.scrollHeight, ch: s.clientHeight, top: Math.round(s.scrollTop),
    overflowY: getComputedStyle(s).overflowY,
    canScroll: s.scrollHeight > s.clientHeight + 4,
    atBottom: Math.round(s.scrollTop + s.clientHeight) >= s.scrollHeight - 4,
  };
})()`;

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const c = await connect();
  await c.send('Emulation.setDeviceMetricsOverride', {
    width: 1440, height: 900, deviceScaleFactor: 1, mobile: false,
  });

  // 登录（复用已有会话也行：先看有没有 token，没有才登）
  const hasToken = await evaluate(c, `!!localStorage.getItem('zf_token')
    || !!Object.keys(localStorage).find(k => k.includes('token'))`);
  if (!hasToken) {
    await c.send('Page.navigate', { url: `${BASE}/login` });
    await waitFor(c, 'document.readyState === "complete"');
    const ph = await evaluate(c,
      '[...document.querySelectorAll("input")].map(e => e.getAttribute("placeholder"))');
    const set = async (placeholder, value) => evaluate(c, `(() => {
      const el = [...document.querySelectorAll('input')]
        .find(e => e.getAttribute('placeholder') === ${js(placeholder)});
      if (!el) return false;
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')
        .set.call(el, ${js(value)});
      el.dispatchEvent(new Event('input', { bubbles: true }));
      return true;
    })()`);
    await set(ph.find((p) => p && (p.includes('用户名') || p.includes('账号'))), 'admin');
    await set(ph.find((p) => p && p.includes('密码')), DEV_ADMIN_PASS);
    await evaluate(c, `(() => {
      const b = [...document.querySelectorAll('button')]
        .find(e => e.textContent.trim().includes('登录'));
      if (b) b.click(); return true;
    })()`);
    await sleep(2500);
  }

  await c.send('Page.navigate', { url: `${BASE}/assignments/${ASSIGN_ID}/review` });
  await waitFor(c, 'document.querySelectorAll(".item").length > 0', 30000);
  await sleep(2000);

  const sizes = [
    [1440, 900], [1440, 760], [1440, 620], [1024, 800],
  ];
  const report = [];
  for (const [w, h] of sizes) {
    await c.send('Emulation.setDeviceMetricsOverride', {
      width: w, height: h, deviceScaleFactor: 1, mobile: false,
    });
    await sleep(900);
    const before = await evaluate(c, scoreFacts);
    await evaluate(c, `(() => { const s = document.querySelector('.score');
      if (s) s.scrollTop = s.scrollHeight; return true; })()`);
    await sleep(350);
    const after = await evaluate(c, scoreFacts);
    const name = `20-右栏滚动-${w}x${h}.png`;
    await shot(c, name);
    report.push({ viewport: `${w}x${h}`, ...before, scrolledTo: after?.atBottom });
    console.log(`  [${w}x${h}] scrollHeight=${before?.h} clientHeight=${before?.ch} `
      + `overflowY=${before?.overflowY} 可滚=${before?.canScroll} 到底=${after?.atBottom}`);
  }

  // 断言：至少有一个视口能证明「内容溢出且能滚到底」，且任何视口右栏高度 ≥ 200
  const smallest = report.find((r) => r.viewport === '1440x620');
  const narrow = report.find((r) => r.viewport === '1024x800');
  const problems = [];
  if (!smallest?.canScroll) problems.push('1440x620 下右栏未溢出，无法证明可滚');
  if (smallest && !smallest.scrolledTo) problems.push('1440x620 下滚不到底');
  if ((narrow?.ch ?? 0) < 200) {
    problems.push(`1024x800 下右栏只有 ${narrow?.ch}px 高（应 ≥200）`);
  }
  fs.writeFileSync(path.join(OUT, 'scroll-report.json'),
    JSON.stringify(report, null, 2), 'utf8');
  if (problems.length) {
    console.error('\n[FAIL] ' + problems.join('；'));
    process.exit(1);
  }
  console.log('\n[OK] 右栏滚动：溢出时可滚到底，窄屏有可见高度');
}

main().catch((e) => { console.error('FAIL', e); process.exit(1); });
