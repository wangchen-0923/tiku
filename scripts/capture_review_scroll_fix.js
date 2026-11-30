const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * 阅卷页右栏滚动返工：修前 / 修后对照截图（2026-11-21）。
 *
 * ★ 「修前」不是凭记忆画的图 —— 用 CSS 覆盖把旧规则
 *   `height: calc(100vh - 96px)` 注回去，同一次渲染里量到的
 *   document.scrollHeight 才是真实回归值（815 vs 807）。
 * ★ 每张图右下角有一个 HUD，直接把三个数字打在画面上：
 *   整页 scrollHeight / clientHeight、.score 的 scrollHeight / clientHeight。
 *   看截图的人不必信我的话，数字在图上。
 */
const fs = require('node:fs');
const path = require('node:path');

const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/review_scroll_fix');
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
  await sleep(500);
  const r = await c.send('Page.captureScreenshot', { format: 'png', fromSurface: true, captureBeyondViewport: false });
  fs.writeFileSync(path.join(OUT, name), Buffer.from(r.data, 'base64'));
  console.log('  [SHOT]', name);
}

const installHud = () => `(() => {
  let h = document.getElementById('__probe_hud');
  if (!h) {
    h = document.createElement('div');
    h.id = '__probe_hud';
    h.style.cssText = 'position:fixed;left:12px;bottom:12px;z-index:2147483647;'
      + 'background:rgba(17,24,39,.88);color:#fff;font:12px/1.55 ui-monospace,Consolas,monospace;'
      + 'padding:8px 10px;border-radius:8px;pointer-events:none;white-space:pre;'
      + 'box-shadow:0 4px 14px rgba(0,0,0,.28)';
    document.body.appendChild(h);
  }
  const de = document.documentElement;
  const s = document.querySelector('.score');
  const over = de.scrollHeight - de.clientHeight;
  h.textContent =
    '整页 scrollHeight/clientHeight: ' + de.scrollHeight + ' / ' + de.clientHeight
    + (over > 0 ? '  ← 溢出 ' + over + 'px（可滚）' : '  ✓ 正好一屏')
    + '\\n右栏 .score scrollHeight/clientHeight: ' + (s ? s.scrollHeight + ' / ' + s.clientHeight : '-')
    + (s ? (s.scrollHeight > s.clientHeight + 4 ? '  ← 栏内可滚' : '  · 内容未溢出') : '')
    + '\\nwindow.scrollY: ' + Math.round(window.scrollY);
  return h.textContent;
})()`;

const OLD_RULE = `(() => {
  let el = document.getElementById('__old_rule');
  if (!el) {
    el = document.createElement('style');
    el.id = '__old_rule';
    // 修前规则：硬编码 96px（顶栏 56 + padding 48 里的 40，少了 8）
    el.textContent = '.review{height:calc(100vh - 96px)!important;max-height:calc(100vh - 96px)!important}';
    document.head.appendChild(el);
  }
  return true;
})()`;

const removeOld = `(() => { const el = document.getElementById('__old_rule'); if (el) el.remove(); return true; })()`;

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

  const report = [];

  // ── 1440×900 修前 / 修后 ──
  await evaluate(c, OLD_RULE);
  await sleep(500);
  const before = await evaluate(c, installHud());
  await shot(c, '01-修前-整页溢出8px-1440x900.png');
  report.push({ stage: '修前（注入旧规则 100vh-96px）', viewport: '1440x900', hud: before });

  await evaluate(c, removeOld);
  await sleep(500);
  const after = await evaluate(c, installHud());
  await shot(c, '02-修后-整页正好一屏-1440x900.png');
  report.push({ stage: '修后（令牌计算）', viewport: '1440x900', hud: after });

  // ── 1440×620：右栏内容溢出，滚到底 ──
  await c.send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 620, deviceScaleFactor: 1, mobile: false });
  await sleep(900);
  await evaluate(c, `(() => {
    const h = document.querySelector('.refbox__head');
    if (h && !document.querySelector('.refbox__body')) h.click();
    return true;
  })()`);
  await sleep(600);
  await evaluate(c, installHud());
  await shot(c, '03-修后-右栏未滚动-1440x620.png');
  // 滚到底：设置后必须确认真的到底（内容展开会改变 scrollHeight，一次设不稳）
  const scrollInfo = await evaluate(c, `(async () => {
    const s = document.querySelector('.score');
    if (!s) return null;
    for (let i = 0; i < 5; i += 1) {
      s.scrollTop = s.scrollHeight;
      await new Promise((r) => setTimeout(r, 120));
    }
    const atBottom = Math.round(s.scrollTop + s.clientHeight) >= s.scrollHeight - 4;
    const last = s.lastElementChild;
    return { sh: s.scrollHeight, ch: s.clientHeight, top: Math.round(s.scrollTop), atBottom,
      lastBlock: last ? (last.className || last.tagName) : '' };
  })()`);
  await sleep(400);
  const scrolled = await evaluate(c, installHud());
  await shot(c, '04-修后-右栏滚到底-1440x620.png');
  console.log('  [scroll]', JSON.stringify(scrollInfo));
  // 纯净版（去掉 HUD）：右栏底部到底露出什么，不该被数据条挡着
  await evaluate(c, `(() => { const h = document.getElementById('__probe_hud'); if (h) h.remove(); return true; })()`);
  await shot(c, '04b-修后-右栏滚到底-无数据条-1440x620.png');
  await evaluate(c, installHud());
  report.push({ stage: '修后 右栏内容溢出后滚到底', viewport: '1440x620', hud: scrolled });

  // ── 1024 窄屏 ──
  await c.send('Emulation.setDeviceMetricsOverride', { width: 1024, height: 800, deviceScaleFactor: 1, mobile: false });
  await sleep(900);
  await evaluate(c, `window.scrollTo(0, document.querySelector('.panel--right').getBoundingClientRect().top + window.scrollY - 70)`);
  await sleep(400);
  const narrow = await evaluate(c, installHud());
  await shot(c, '05-修后-窄屏右栏有可见高度-1024x800.png');
  report.push({ stage: '修后 窄屏（≤1200 允许整页滚）', viewport: '1024x800', hud: narrow });

  await evaluate(c, `(() => { const h = document.getElementById('__probe_hud'); if (h) h.remove(); return true; })()`);
  await c.send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });

  fs.writeFileSync(path.join(OUT, 'report.json'), JSON.stringify(report, null, 2), 'utf8');
  console.log('\n' + report.map((r) => `[${r.stage} @${r.viewport}]\n${r.hud}`).join('\n\n'));
  process.exit(0);
}

main().catch((e) => { console.error('FAIL', e); process.exit(1); });
