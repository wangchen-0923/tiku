// P4 切块修复验收：doc 63 重建为 14 块后，抽屉显示「共 14 块 · 1 批」。
// 前置：后端 8001（新切块算法）、前端 5173、Edge 9222、doc 63 已挂节点 2631。
const fs = require('node:fs');
const path = require('node:path');
const { adminPass: DEV_ADMIN_PASS } = require('./devcreds');

const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const WEB = process.env.WEB || 'http://127.0.0.1:5173';
const API = process.env.API || 'http://127.0.0.1:8001';
const OUT = process.env.OUT || path.resolve('D:/tiku/artifacts/p4_chunk_screens');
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
  await sleep(2500);
  await send('Runtime.evaluate', {
    expression: `localStorage.setItem('zf.access_token', ${js(toks.access)});
                 localStorage.setItem('zf.refresh_token', ${js(toks.refresh)});`,
  });
  await send('Page.reload', { ignoreCache: true });
  await sleep(3000);

  const results = [];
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
    const file = path.join(OUT, name + '.png');
    fs.writeFileSync(file, Buffer.from(r.data, 'base64'));
    const t = await evalJs(`({title: document.title, text: document.body.innerText.slice(0,700)})`);
    results.push({ name, file, ...(t || {}) });
    console.log('SHOT', name, '-', (t && t.text || '').replace(/\n/g, ' ').slice(0, 200));
  }
  async function clickText(sel, text) {
    return evalJs(`(() => { const bs = [...document.querySelectorAll(${js(sel)})];
      const b = bs.find(x => x.innerText && x.innerText.includes(${js(text)}));
      if (b) { b.click(); return true; } return false; })()`);
  }
  async function waitFor(expr, timeout = 180000) {
    const t0 = Date.now();
    while (Date.now() - t0 < timeout) {
      if (await evalJs(expr)) return true;
      await sleep(800);
    }
    return false;
  }

  await send('Page.navigate', { url: WEB + '/knowledge/base' });
  await sleep(3500);
  await waitFor(`document.querySelectorAll('.el-table__row').length > 0`, 15000);

  const picked = await evalJs(`(() => {
    const rows = [...document.querySelectorAll('.el-table__row')];
    const row = rows.find(r => r.innerText.includes('走进零件测量')) || rows[0];
    if (row) { row.click(); return row.innerText.slice(0, 80); }
    return ''; })()`);
  console.log('PICK', picked);
  await waitFor(`document.body.innerText.includes('原文块（引文校验与追溯的依据）')`, 15000);
  await sleep(800);
  await shot('01-chunked-blocks');

  console.log('PARSE clicked', await clickText('button', 'AI 拆解'));
  const parsed = await waitFor(
    `document.querySelectorAll('.kb-candidate').length > 0
     || document.body.innerText.includes('没有候选')`, 240000);
  console.log('PARSE ready', parsed);
  await sleep(1200);
  await shot('02-chunk-parse-drawer');

  const meta = await evalJs(`({
    text: document.body.innerText.slice(0, 1400),
    visible: document.querySelectorAll('.kb-candidate').length,
    hasBulk: !!document.querySelector('.kb-parse__bulk'),
  })`);
  console.log('META', JSON.stringify(meta));

  await clickText('.el-drawer__footer button', '取消');
  await sleep(800);
  fs.writeFileSync(path.join(OUT, 'results.json'), JSON.stringify({
    picked, parsed, meta, results,
  }, null, 2));
  console.log('DONE', results.length, 'screens');
  ws.close();
}

main().catch((e) => { console.error('FAIL', e); process.exit(1); });
