/**
 * 第九批 · 线上（隧道 18080）核对截图。
 *
 * ★ 必须禁缓存：否则浏览器拿旧 index.html，截图看到的是旧 chunk。
 * ★ 登录态用一次性令牌写 localStorage（账号密码不在手边）。
 */
const fs = require('node:fs');
const path = require('node:path');

const BASE = 'http://127.0.0.1:18080';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/frontend-deep-optimization/batch9');
const TOKEN = process.env.ZF_PROD_TOKEN || '';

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
        if (msg.error) reject(new Error(JSON.stringify(msg.error))); else resolve(msg.result);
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
  await c.send('Network.enable');
  await c.send('Network.setCacheDisabled', { cacheDisabled: true });
  return c;
}

async function evaluate(c, expression) {
  const r = await c.send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.text);
  return r.result.value;
}

async function waitReady(c) {
  for (let i = 0; i < 80; i++) {
    try { if (await evaluate(c, 'document.readyState') === 'complete') return; } catch (_) {}
    await sleep(150);
  }
  throw new Error('加载超时');
}

async function waitForText(c, text, timeoutMs = 20000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await evaluate(c, `document.body && document.body.innerText.includes(${js(text)})`)) return;
    await sleep(250);
  }
  throw new Error(`等待文本失败：${text}`);
}

async function goto(c, route, waitText) {
  await c.send('Page.navigate', { url: BASE + route });
  await waitReady(c);
  if (waitText) await waitForText(c, waitText);
  await sleep(2200);
}

async function setViewport(c, w, h) {
  await c.send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 1, mobile: false });
  await sleep(400);
}

async function shot(c, name) {
  const r = await c.send('Page.captureScreenshot', { format: 'png', fromSurface: true });
  fs.writeFileSync(path.join(OUT, name), Buffer.from(r.data, 'base64'));
  console.log('[SHOT]', name);
}

async function main() {
  if (!TOKEN) throw new Error('缺 ZF_PROD_TOKEN');
  const c = await connect();
  await setViewport(c, 1440, 900);
  await goto(c, '/login');
  await evaluate(c, `localStorage.setItem('zf.access_token', ${js(TOKEN)}); true`);

  // 图库：上传人筛选在线上是否可用（线上只有 admin 一位上传人，5 张）
  await goto(c, '/figures', '图库');
  await sleep(2000);
  await shot(c, '20-线上-图库.png');
  const opts = await evaluate(c, `(() => {
    const sels = [...document.querySelectorAll('.el-select')];
    const el = sels[3];
    if (!el) return 'NO_SELECT';
    (el.querySelector('.el-select__wrapper') || el).click();
    return 'clicked';
  })()`);
  await sleep(900);
  const list = await evaluate(c, `[...document.querySelectorAll('.el-select-dropdown__item')]
    .filter(e => e.offsetParent !== null).map(e => e.innerText.trim())`);
  console.log('[CHECK] 线上上传人下拉 =', JSON.stringify(list), opts);
  await shot(c, '21-线上-图库-上传人下拉.png');

  console.log('done');
}

main().catch((e) => { console.error('FAILED', e.message); process.exit(1); });
