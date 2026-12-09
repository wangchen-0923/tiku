// 两本教材入库后的知识库板块截图（B5 真实界面验收）。
// 前置：后端 8001、前端 5173；没有 Edge 时本脚本自己拉起 headless。
// 用法：OUT=D:/tiku/artifacts/textbook_kb node scripts/capture_textbook_kb.js

const fs = require('node:fs');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { adminPass: DEV_ADMIN_PASS } = require('./devcreds');

const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const WEB = process.env.WEB || 'http://127.0.0.1:5173';
const API = process.env.API || 'http://127.0.0.1:8001';
const OUT = process.env.OUT || path.resolve('D:/tiku/artifacts/textbook_kb');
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
  const profile = path.join('D:/tiku/.cache/edge-cdp', `kb-${Date.now()}`);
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
  await ensureEdge();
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
  await send('Network.enable');
  await send('Network.setCacheDisabled', { cacheDisabled: true });
  await send('Emulation.setDeviceMetricsOverride', {
    width: 1600, height: 1000, deviceScaleFactor: 1, mobile: false,
  });
  await send('Page.navigate', { url: WEB + '/login' });
  await sleep(1500);
  await send('Runtime.evaluate', {
    expression: `localStorage.setItem('zf.access_token', ${js(toks.access)});
                 localStorage.setItem('zf.refresh_token', ${js(toks.refresh)});`,
  });

  const results = [];
  async function evalJs(expr) {
    const r = await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
    if (r.exceptionDetails) console.log('EVAL-ERR', (r.exceptionDetails.text || '').slice(0, 120));
    return r.result && r.result.value;
  }
  async function shot(name) {
    const r = await send('Page.captureScreenshot', { format: 'png' });
    const file = path.join(OUT, name + '.png');
    fs.writeFileSync(file, Buffer.from(r.data, 'base64'));
    const t = await evalJs(`({t: document.title, x: document.body.innerText.slice(0,300)})`);
    results.push({ name, file, title: t && t.t, text: t && t.x });
    console.log('SHOT', name, '|', (t && t.x || '').replace(/\n/g, ' ').slice(0, 110));
  }
  async function goto(url) {
    await send('Page.navigate', { url });
    await sleep(3400);
  }
  async function clickText(sel, text) {
    return evalJs(`(() => { const bs=[...document.querySelectorAll(${js(sel)})];
      const b=bs.find(x => (x.innerText||'').includes(${js(text)}));
      if (b) { b.click(); return true; } return false; })()`);
  }

  // 01 先选课程，再出资料列表（页面口径：知识库按课程隔离，没选课程不出列表）
  await goto(WEB + '/knowledge/base');
  await shot('01-pick-course');
  const pickCourse = async (kw) => {
    await evalJs(`(() => { const s=document.querySelector('.el-select'); if(s){s.click();return true;} return false; })()`);
    await sleep(900);
    const ok = await evalJs(`(() => { const its=[...document.querySelectorAll('.el-select-dropdown__item')];
      const i=its.find(x=>(x.innerText||'').includes(${js(kw)}));
      if(i){ i.click(); return i.innerText.trim(); } return ''; })()`);
    await sleep(3000);
    return ok;
  };
  console.log('course picked:', await pickCourse('机械基础'));
  await shot('01-doc-list');

  // 02 选中机械基础教材 → 块列表
  const picked = await evalJs(`(() => {
    const rows=[...document.querySelectorAll('.el-table__row')];
    const r=rows.find(x=>x.innerText.includes('机械基础（教材')) || rows[0];
    if(!r) return '';
    r.click(); return r.innerText.slice(0,60); })()`);
  console.log('PICK', picked);
  await sleep(2000);
  await shot('02-blocks');

  // 03 块详情（引文上下文 / 页码）
  const d = await clickText('button', '详情');
  console.log('block detail', d);
  await sleep(1600);
  await shot('03-block-detail');
  await evalJs(`(() => { const bs=[...document.querySelectorAll('.el-dialog__wrapper button')];
    const b=bs.find(x=>x.innerText.includes('关闭')); if(b) b.click(); return true; })()`);
  await sleep(700);

  // 04 知识体系页（课程树：5 项目 / 22 任务）
  await goto(WEB + '/knowledge/manage');
  await sleep(1200);
  console.log('manage course:', await pickCourse('机械基础'));
  await shot('04-course-tree');

  // 05 选中一个「有卡」的知识点 → 右侧卡列表
  const nodePicked = await evalJs(`(() => {
    const ns=[...document.querySelectorAll('.el-tree-node__label, .el-tree-node__content')];
    const n=ns.find(x=>(x.innerText||'').includes('强度的定义'));
    if(n){ n.click(); return n.innerText.trim().slice(0,40); } return ''; })()`);
  console.log('node', nodePicked);
  await sleep(2200);
  await shot('05-node-cards');

  // 06 打开一张卡的编辑器 → 「依据原文 N 块」
  const cardEdit = await evalJs(`(() => {
    const bs=[...document.querySelectorAll('button')].filter(b=>(b.innerText||'').trim()==='编辑');
    if(!bs.length) return 'no-edit-btn';
    // 优先点右半屏（卡列表）里的编辑
    const right = bs.sort((a,b)=>b.getBoundingClientRect().left-a.getBoundingClientRect().left)[0];
    right.click(); return 'clicked@'+Math.round(right.getBoundingClientRect().left); })()`);
  console.log('card edit', cardEdit);
  await sleep(2400);
  await shot('06-entry-evidence');

  fs.writeFileSync(path.join(OUT, 'results.json'), JSON.stringify(results, null, 2));
  console.log('DONE', results.length);
  ws.close();
}

main().catch((e) => { console.error('FAIL', e); process.exit(1); });
