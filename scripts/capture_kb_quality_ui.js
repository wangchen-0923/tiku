// 块质量治理界面验收（2026-12-06）：三个治理入口在真实浏览器里点得通、看得见。
// 用法：OUT=D:/tiku/artifacts/kb_quality node scripts/capture_kb_quality_ui.js
//
// ★ 这个脚本存在的原因：本仓库有过「后端支持、前端零调用」的反例
//   （配图确认 4 个动作没人调，question_image 长期 0 行）。
//   光有端点不算做完 —— 必须在真实界面上点到、看到内容，才算"可达"。
const fs = require('node:fs');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { adminPass: DEV_ADMIN_PASS } = require('./devcreds');

const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const WEB = process.env.WEB || 'http://127.0.0.1:5173';
const API = process.env.API || 'http://127.0.0.1:8001';
const OUT = process.env.OUT || path.resolve('D:/tiku/artifacts/kb_quality');
const USER = process.env.USER_NAME || 'admin';
const PASS = process.env.PASS || DEV_ADMIN_PASS;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const js = (v) => JSON.stringify(v);

async function cdpAlive() {
  try {
    const r = await fetch(`${CDP}/json/version`, { signal: AbortSignal.timeout(1500) });
    return r.ok;
  } catch { return false; }
}

async function ensureEdge() {
  if (await cdpAlive()) return;
  const exe = [
    'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
    'C:/Program Files/Microsoft/Edge/Application/msedge.exe',
  ].find((p) => fs.existsSync(p));
  if (!exe) throw new Error('9222 没有监听，且找不到 Edge');
  const profile = path.join('D:/tiku/.cache/edge-cdp', `kb-q-${Date.now()}`);
  fs.mkdirSync(profile, { recursive: true });
  spawn(exe, [
    '--headless=new', '--remote-debugging-port=9222', '--remote-allow-origins=*',
    `--user-data-dir=${profile}`, '--no-first-run', '--no-default-browser-check',
    '--disable-gpu', '--disable-extensions', '--window-size=1600,1000', 'about:blank',
  ], { detached: true, stdio: 'ignore' }).unref();
  for (let i = 0; i < 50; i += 1) {
    if (await cdpAlive()) { await sleep(600); return; }
    await sleep(500);
  }
  throw new Error('Edge 已拉起，但 9222 在 25s 内没就绪');
}

(async () => {
  await ensureEdge();
  const lr = await fetch(`${API}/api/v1/auth/login/`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: USER, password: PASS }),
  }).then((r) => r.json());
  const toks = { access: lr.data.access_token, refresh: lr.data.refresh_token || '' };
  fs.mkdirSync(OUT, { recursive: true });

  const list = await (await fetch(`${CDP}/json/list`)).json();
  let page = list.find((t) => t.type === 'page');
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((r) => (ws.onopen = r));
  let seq = 0;
  const pend = new Map();
  const errs = [];
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if (m.method === 'Runtime.exceptionThrown') {
      errs.push((m.params.exceptionDetails.text || '').slice(0, 160));
    }
    if (m.id && pend.has(m.id)) {
      const { res, rej } = pend.get(m.id);
      pend.delete(m.id);
      m.error ? rej(new Error(JSON.stringify(m.error))) : res(m.result);
    }
  };
  const send = (method, params = {}) => new Promise((res, rej) => {
    const id = ++seq;
    pend.set(id, { res, rej });
    ws.send(JSON.stringify({ id, method, params }));
  });

  await send('Page.enable');
  await send('Runtime.enable');
  await send('Network.enable');
  await send('Network.setCacheDisabled', { cacheDisabled: true });
  await send('Emulation.setDeviceMetricsOverride', {
    width: 1600, height: 1000, deviceScaleFactor: 1, mobile: false,
  });
  await send('Page.navigate', { url: `${WEB}/login` });
  await sleep(1400);
  await send('Runtime.evaluate', {
    expression: `localStorage.setItem('zf.access_token', ${js(toks.access)});
                 localStorage.setItem('zf.refresh_token', ${js(toks.refresh)});`,
  });

  const results = [];
  const ev = async (expr) => {
    const r = await send('Runtime.evaluate', {
      expression: expr, returnByValue: true, awaitPromise: true,
    });
    if (r.exceptionDetails) console.log('EVAL-ERR', (r.exceptionDetails.text || '').slice(0, 120));
    return r.result && r.result.value;
  };
  const shot = async (name) => {
    const r = await send('Page.captureScreenshot', { format: 'png' });
    fs.writeFileSync(path.join(OUT, `${name}.png`), Buffer.from(r.data, 'base64'));
    const t = await ev(`({
      drawer: [...document.querySelectorAll('.el-drawer__title')].map(x=>x.innerText.trim()),
      stats: [...document.querySelectorAll('.kb-detail__stats .el-statistic__head')].map(x=>x.innerText.trim()),
      head: document.body.innerText.slice(0, 220),
    })`);
    results.push({ name, ...t });
    console.log('SHOT', name, '| drawer=', (t && t.drawer) || [], '| stats=', (t && t.stats) || []);
  };
  const clickText = (sel, text) => ev(`(() => {
    const bs=[...document.querySelectorAll(${js(sel)})];
    const b=bs.find(x=>(x.innerText||'').trim().includes(${js(text)}));
    if(b){ b.click(); return true; } return false; })()`);

  // ① 进入知识库 → 选课程 → 打开资料
  await send('Page.navigate', { url: `${WEB}/knowledge/base` });
  await sleep(3200);
  await ev(`document.querySelector('.el-select')?.click()`);
  await sleep(900);
  await ev(`(() => { const i=[...document.querySelectorAll('.el-select-dropdown__item')]
      .find(x=>x.innerText.includes('机械基础')); if(i) i.click(); })()`);
  await sleep(3200);
  const box = await ev(`(() => {
    const rows=[...document.querySelectorAll('.el-table__row')];
    const r=rows.find(x=>x.innerText.includes('机械基础'))||rows[0];
    if(!r) return null;
    const c=r.querySelector('td')||r; const b=c.getBoundingClientRect();
    return {x:Math.round(b.left+b.width/2), y:Math.round(b.top+b.height/2)}; })()`);
  if (box) {
    await send('Input.dispatchMouseEvent', { type: 'mousePressed', x: box.x, y: box.y, button: 'left', clickCount: 1 });
    await send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: box.x, y: box.y, button: 'left', clickCount: 1 });
  }
  // ★ 625 块 / 582KB 响应，右栏要 6–12 秒才渲染完；
  //   固定 sleep 会在"还没渲染"时点按钮 → 点不到，且不报错（实测第一次就踩了）。
  //   必须**轮询右栏是否出现统计行**再动手。
  for (let i = 0; i < 40; i += 1) {
    await sleep(1500);
    const ready = await ev(`document.querySelectorAll('.kb-detail__stats .el-statistic__head').length >= 3`);
    if (ready) break;
  }
  await sleep(1200);
  await shot('01-detail-stats');

  // ② 质量体检抽屉
  console.log('click 质量体检:', await clickText('button', '质量体检'));
  await sleep(2600);
  await shot('02-quality-drawer');
  await ev(`document.querySelector('.el-drawer__close-btn')?.click()`);
  await sleep(900);

  // ③ 语义回挂（dry-run，1–3 次模型调用）
  console.log('click 语义回挂:', await clickText('button', '语义回挂'));
  for (let i = 0; i < 40; i += 1) {
    await sleep(2000);
    const open = await ev(`!!document.querySelector('.el-drawer__title') &&
      [...document.querySelectorAll('.el-drawer__title')].some(x=>x.innerText.includes('语义回挂'))`);
    const busy = await ev(`[...document.querySelectorAll('button')].some(b=>b.innerText.includes('语义回挂') && b.classList.contains('is-loading'))`);
    if (open && !busy) break;
  }
  await shot('03-mount-drawer');
  await ev(`document.querySelector('.el-drawer__close-btn')?.click()`);
  await sleep(800);

  // ④ 修订建议（limit=10，10 次模型调用，可能要 1–2 分钟）
  console.log('click 修订建议:', await clickText('button', '修订建议'));
  for (let i = 0; i < 60; i += 1) {
    await sleep(2000);
    const open = await ev(`[...document.querySelectorAll('.el-drawer__title')].some(x=>x.innerText.includes('修订建议'))`);
    const busy = await ev(`[...document.querySelectorAll('button')].some(b=>b.innerText.includes('修订建议') && b.classList.contains('is-loading'))`);
    if (open && !busy) break;
  }
  await shot('04-revise-drawer');

  fs.writeFileSync(path.join(OUT, 'results.json'), JSON.stringify({ results, errs }, null, 2));
  console.log('DONE', results.length, 'errs=', errs.length);
  ws.close();
})().catch((e) => { console.error('FAIL', e); process.exit(1); });
