// 零件测量练习册题目入库后的题库截图（真实界面验收）。
// 用法：OUT=D:/tiku/artifacts/ljcl_questions node scripts/capture_ljcl_questions.js
const fs = require('node:fs');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { adminPass: DEV_ADMIN_PASS } = require('./devcreds');

const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const WEB = process.env.WEB || 'http://127.0.0.1:5173';
const API = process.env.API || 'http://127.0.0.1:8001';
const OUT = process.env.OUT || path.resolve('D:/tiku/artifacts/ljcl_questions');
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const js = (v) => JSON.stringify(v);

async function cdpAlive() {
  try { const r = await fetch(`${CDP}/json/version`, { signal: AbortSignal.timeout(1500) }); return r.ok; }
  catch { return false; }
}
async function ensureEdge() {
  if (await cdpAlive()) return;
  const exe = ['C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
               'C:/Program Files/Microsoft/Edge/Application/msedge.exe'].find((p) => fs.existsSync(p));
  const profile = path.join('D:/tiku/.cache/edge-cdp', `q-${Date.now()}`);
  fs.mkdirSync(profile, { recursive: true });
  spawn(exe, ['--headless=new', '--remote-debugging-port=9222', '--remote-allow-origins=*',
    `--user-data-dir=${profile}`, '--no-first-run', '--no-default-browser-check',
    '--disable-gpu', '--disable-extensions', '--window-size=1600,1000', 'about:blank'],
    { detached: true, stdio: 'ignore' }).unref();
  for (let i = 0; i < 50; i += 1) { if (await cdpAlive()) { await sleep(600); return; } await sleep(500); }
  throw new Error('Edge 未就绪');
}

async function main() {
  await ensureEdge();
  const r0 = await fetch(`${API}/api/v1/auth/login/`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: 'admin', password: DEV_ADMIN_PASS }),
  });
  const tok = (await r0.json()).data;
  fs.mkdirSync(OUT, { recursive: true });

  const targets = await (await fetch(`${CDP}/json/list`)).json();
  let page = targets.find((t) => t.type === 'page' && t.url.includes('5173'));
  if (!page) page = await (await fetch(`${CDP}/json/new?about:blank`, { method: 'PUT' })).json();
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((r) => (ws.onopen = r));
  let seq = 0; const pending = new Map();
  ws.onmessage = (e) => { const m = JSON.parse(e.data);
    if (m.id && pending.has(m.id)) { const { res, rej } = pending.get(m.id); pending.delete(m.id);
      m.error ? rej(new Error(JSON.stringify(m.error))) : res(m.result); } };
  const send = (method, params = {}) => new Promise((res, rej) => {
    const id = ++seq; pending.set(id, { res, rej }); ws.send(JSON.stringify({ id, method, params })); });

  await send('Page.enable'); await send('Runtime.enable');
  await send('Network.enable'); await send('Network.setCacheDisabled', { cacheDisabled: true });
  await send('Emulation.setDeviceMetricsOverride', { width: 1600, height: 1000, deviceScaleFactor: 1, mobile: false });
  await send('Page.navigate', { url: WEB + '/login' });
  await sleep(1200);
  await send('Runtime.evaluate', { expression:
    `localStorage.setItem('zf.access_token', ${js(tok.access_token)});
     localStorage.setItem('zf.refresh_token', ${js(tok.refresh_token || '')});` });

  const evalJs = async (expr) => {
    const r = await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
    return r.result && r.result.value;
  };
  const results = [];
  const shot = async (name) => {
    const r = await send('Page.captureScreenshot', { format: 'png' });
    fs.writeFileSync(path.join(OUT, name + '.png'), Buffer.from(r.data, 'base64'));
    const t = await evalJs(`document.body.innerText.slice(0,240)`);
    results.push({ name, text: t });
    console.log('SHOT', name, '|', (t || '').replace(/\n/g, ' ').slice(0, 110));
  };

  await send('Page.navigate', { url: WEB + '/questions' });
  await sleep(3600);
  await shot('01-question-list');

  // 选课程筛选题库
  const picked = await evalJs(`(() => {
    const sels=[...document.querySelectorAll('.el-select')];
    if(!sels.length) return 'no-select';
    sels[0].click(); return 'clicked'; })()`);
  console.log('select', picked);
  await sleep(900);
  const opt = await evalJs(`(() => {
    const its=[...document.querySelectorAll('.el-select-dropdown__item')];
    const i=its.find(x=>(x.innerText||'').includes('零件测量'));
    if(i){ i.click(); return i.innerText.trim(); } return ''; })()`);
  console.log('course', opt);
  await sleep(3000);
  await shot('02-list-ljcl');

  const row = await evalJs(`(() => {
    const rows=[...document.querySelectorAll('.el-table__row')];
    if(!rows.length) return '';
    rows[0].click(); return rows[0].innerText.slice(0,60); })()`);
  console.log('row', row);
  await sleep(2200);
  await shot('03-question-detail');

  fs.writeFileSync(path.join(OUT, 'results.json'), JSON.stringify(results, null, 2));
  console.log('DONE', results.length);
  ws.close();
}
main().catch((e) => { console.error('FAIL', e); process.exit(1); });
