// P4.5 追加验收：上次结果还在缓存时，重开抽屉必须**直接载入**，不再花钱。
// 前置：doc 63 刚跑过一次 SUCCESS（候选缓存 TTL 1h）、后端 8001、前端 5173、Edge 9222。
const fs = require('node:fs');
const path = require('node:path');
const { adminPass: DEV_ADMIN_PASS } = require('./devcreds');

const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const WEB = process.env.WEB || 'http://127.0.0.1:5173';
const API = process.env.API || 'http://127.0.0.1:8001';
const OUT = process.env.OUT || path.resolve('D:/tiku/artifacts/p4_async_screens');
const USER = process.env.USER_NAME || 'admin';
const PASS = process.env.PASS || DEV_ADMIN_PASS;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const js = (v) => JSON.stringify(v);

async function login() {
  const r = await fetch(`${API}/api/v1/auth/login/`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: USER, password: PASS }),
  });
  const j = await r.json();
  if (!j.data || !j.data.access_token) throw new Error('登录失败: ' + JSON.stringify(j));
  return { access: j.data.access_token, refresh: j.data.refresh_token || '' };
}

async function main() {
  const toks = await login();
  fs.mkdirSync(OUT, { recursive: true });
  const targets = await (await fetch(`${CDP}/json/list`)).json();
  let page = targets.find((t) => t.type === 'page' && t.url.includes('5173'));
  if (!page) page = await (await fetch(`${CDP}/json/new?about:blank`, { method: 'PUT' })).json();
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((r) => (ws.onopen = r));
  let seq = 0;
  const pending = new Map();
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if (m.id && pending.has(m.id)) {
      const { res, rej } = pending.get(m.id);
      pending.delete(m.id);
      m.error ? rej(new Error(JSON.stringify(m.error))) : res(m.result);
    }
  };
  const send = (method, params = {}) => new Promise((res, rej) => {
    const id = ++seq; pending.set(id, { res, rej });
    ws.send(JSON.stringify({ id, method, params }));
  });
  await send('Page.enable');
  await send('Runtime.enable');
  await send('Emulation.setDeviceMetricsOverride', {
    width: 1440, height: 900, deviceScaleFactor: 1, mobile: false,
  });
  await send('Page.navigate', { url: WEB + '/' });
  await sleep(2200);
  await send('Runtime.evaluate', {
    expression: `localStorage.setItem('zf.access_token', ${js(toks.access)});
                 localStorage.setItem('zf.refresh_token', ${js(toks.refresh)});`,
  });
  await send('Page.reload', { ignoreCache: true });
  await sleep(2600);

  async function evalJs(expr) {
    const r = await send('Runtime.evaluate', {
      expression: expr, returnByValue: true, awaitPromise: true,
    });
    return r.result && r.result.value;
  }
  async function shot(name) {
    const r = await send('Page.captureScreenshot', {
      format: 'png', captureBeyondViewport: false,
    });
    fs.writeFileSync(path.join(OUT, name + '.png'), Buffer.from(r.data, 'base64'));
    console.log('SHOT', name);
  }
  async function waitFor(expr, timeout = 30000) {
    const t0 = Date.now();
    while (Date.now() - t0 < timeout) {
      if (await evalJs(expr)) return true;
      await sleep(500);
    }
    return false;
  }

  await send('Page.navigate', { url: WEB + '/knowledge/base' });
  await sleep(3000);
  await waitFor(`document.querySelectorAll('.el-table__row').length > 0`, 15000);
  const rowCount = await evalJs(`document.querySelectorAll('.el-table__row').length`);
  for (let i = 0; i < rowCount; i += 1) {
    await evalJs(`(() => { const rows=[...document.querySelectorAll('.el-table__row')];
      if (rows[${i}]) rows[${i}].click(); })()`);
    await sleep(1000);
    if (await evalJs(`document.body.innerText.includes('第 2 版')`)) break;
  }
  await sleep(600);

  const t0 = Date.now();
  await evalJs(`(() => { const bs=[...document.querySelectorAll('button')];
    const b=bs.find(x=>x.innerText && x.innerText.includes('AI 拆解'));
    if (b) b.click(); })()`);
  const ok = await waitFor(`document.querySelectorAll('.kb-candidate').length > 0`, 20000);
  const ms = Date.now() - t0;
  await sleep(800);
  await shot('05-cache-instant');
  const info = await evalJs(`({
    candidates: document.querySelectorAll('.kb-candidate').length,
    cacheLine: (document.querySelector('.kb-parse__cache')?.innerText || '').replace(/\\n/g,' '),
    hasProgress: !!document.querySelector('.kb-parse__progress'),
    meta: (document.querySelector('.kb-parse__meta')?.innerText || '').replace(/\\n/g,' '),
  })`);
  console.log('CACHE', JSON.stringify({ ok, ms, ...info }));
  fs.writeFileSync(path.join(OUT, 'cache-result.json'),
    JSON.stringify({ ok, ms, ...info }, null, 2));
  ws.close();
}

main().catch((e) => { console.error('FAIL', e); process.exit(1); });
