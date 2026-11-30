const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
// P3 题目依据区补拍：用题库深链 ?open=<id> 直达演示题（避开列表搜索时序）。
const fs = require('node:fs');
const path = require('node:path');
const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const WEB = process.env.WEB || 'http://127.0.0.1:5173';
const API = process.env.API || 'http://127.0.0.1:8001';
const OUT = process.env.OUT || path.resolve('D:/tiku/artifacts/p3_screens');
const DEMO = JSON.parse(fs.readFileSync('D:/tiku/artifacts/p3_demo.json', 'utf8'));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const js = (v) => JSON.stringify(v);

async function login() {
  const r = await fetch(`${API}/api/v1/auth/login/`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: 'admin', password: DEV_ADMIN_PASS }),
  });
  return (await r.json()).data.access_token;
}

async function main() {
  const token = await login();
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
      const { res, rej } = pending.get(m.id); pending.delete(m.id);
      m.error ? rej(new Error(JSON.stringify(m.error))) : res(m.result);
    }
  };
  const send = (method, params = {}) => new Promise((res, rej) => {
    const id = ++seq; pending.set(id, { res, rej });
    ws.send(JSON.stringify({ id, method, params }));
  });
  const ev = async (expr) => (await send('Runtime.evaluate', {
    expression: expr, returnByValue: true, awaitPromise: true,
  })).result?.value;

  await send('Page.enable');
  await send('Runtime.enable');
  await send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
  await send('Page.navigate', { url: WEB + '/' });
  await sleep(2000);
  await send('Runtime.evaluate', {
    expression: `localStorage.setItem('zf.access_token', ${js(token)});
                 localStorage.setItem('zf.refresh_token', '');`,
  });
  await send('Page.navigate', { url: `${WEB}/questions?open=${DEMO.question_id}` });
  await sleep(5000);
  const text = await ev(`document.body.innerText`);
  console.log('EVIDENCE visible?', /依据/.test(text || ''), 'text:', (text || '').replace(/\n/g, ' ').slice(0, 260));
  const r = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
  fs.writeFileSync(path.join(OUT, '05-question-evidence.png'), Buffer.from(r.data, 'base64'));
  console.log('SHOT 05-question-evidence');
  ws.close();
}
main().catch((e) => { console.error('FAIL', e); process.exit(1); });
