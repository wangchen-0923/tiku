// P6 验收：考纲导航可达 + 知识点「结构操作」面板（合并 / 合并历史 / 批量打标）。
const fs = require('node:fs');
const path = require('node:path');
const { adminPass: DEV_ADMIN_PASS } = require('./devcreds');

const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const WEB = process.env.WEB || 'http://127.0.0.1:5173';
const API = process.env.API || 'http://127.0.0.1:8001';
const OUT = process.env.OUT || path.resolve('D:/tiku/artifacts/p6_ops');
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
  if (!j.data || !j.data.access_token) throw new Error('登录失败');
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
  let seq = 0; const pending = new Map();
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
  await send('Page.enable'); await send('Runtime.enable');
  await send('Emulation.setDeviceMetricsOverride', {
    width: 1600, height: 1000, deviceScaleFactor: 1, mobile: false,
  });
  await send('Page.navigate', { url: WEB + '/' }); await sleep(2200);
  await send('Runtime.evaluate', {
    expression: `localStorage.setItem('zf.access_token', ${js(toks.access)});
                 localStorage.setItem('zf.refresh_token', ${js(toks.refresh)});`,
  });
  await send('Page.reload', { ignoreCache: true }); await sleep(2600);

  const evalJs = async (expr) => {
    const r = await send('Runtime.evaluate', {
      expression: expr, returnByValue: true, awaitPromise: true });
    return r.result && r.result.value;
  };
  const shot = async (name) => {
    const r = await send('Page.captureScreenshot', { format: 'png' });
    fs.writeFileSync(path.join(OUT, name + '.png'), Buffer.from(r.data, 'base64'));
    console.log('SHOT', name);
  };
  const waitFor = async (expr, timeout = 20000) => {
    const t0 = Date.now();
    while (Date.now() - t0 < timeout) {
      if (await evalJs(expr)) return true;
      await sleep(500);
    }
    return false;
  };
  const clickText = async (sel, text) => evalJs(`(() => {
    const bs=[...document.querySelectorAll(${js(sel)})];
    const b=bs.find(x=>x.innerText && x.innerText.includes(${js(text)}));
    if (b) { b.click(); return true; } return false; })()`);

  // ① 导航里有「考纲」
  const nav = await evalJs(`[...document.querySelectorAll('.zf-navlink')]
    .map(a => a.innerText.trim())`);
  console.log('NAV', JSON.stringify(nav));
  await shot('01-nav-with-syllabus');

  await clickText('.zf-navlink', '考纲');
  await sleep(2500);
  const syl = await evalJs(`({
    title: document.body.innerText.slice(0, 60).replace(/\\n/g, ' '),
    hasCopy: document.body.innerText.includes('复制'),
    hasList: document.body.innerText.includes('考纲'),
  })`);
  console.log('SYLLABUS', JSON.stringify(syl));
  await shot('02-syllabus-page');

  // ② 知识体系管理 → 选知识点 → 结构操作面板
  await send('Page.navigate', { url: WEB + '/knowledge/manage' });
  await sleep(3200);
  await waitFor(`document.querySelectorAll('.el-tree-node').length > 0`, 20000);
  // 展开到某个任务下的知识点：点第一个含子节点的任务
  const picked = await evalJs(`(() => {
    const nodes=[...document.querySelectorAll('.el-tree-node__content')];
    for (const n of nodes) {
      if (n.innerText.includes('K0')) { n.click(); return n.innerText.slice(0,40); }
    }
    if (nodes[3]) { nodes[3].click(); return nodes[3].innerText.slice(0,40); }
    return '';
  })()`);
  console.log('PICK', picked);
  await sleep(1800);
  const ops = await evalJs(`({
    hasPanel: !!document.querySelector('.node-ops'),
    buttons: [...document.querySelectorAll('.node-ops__row button')].map(b=>b.innerText),
    text: (document.querySelector('.node-ops')?.innerText || '').replace(/\\n/g,' | ').slice(0,160),
  })`);
  console.log('OPS', JSON.stringify(ops));
  await shot('03-node-ops-panel');

  // ③ 合并历史
  if (ops && ops.hasPanel) {
    await clickText('.node-ops__row button', '合并历史');
    await sleep(1600);
    await shot('04-merge-history');
    const hist = await evalJs(`({
      dialog: !!document.querySelector('.el-dialog'),
      text: (document.querySelector('.el-dialog')?.innerText || '').replace(/\\n/g,' | ').slice(0,140),
    })`);
    console.log('HISTORY', JSON.stringify(hist));

    await clickText('.el-dialog__footer button', '关闭').catch(() => {});
    await evalJs(`(() => { const b=[...document.querySelectorAll('.el-dialog__headerbtn')].pop(); if (b) b.click(); })()`);
    await sleep(600);

    // ④ 批量打标
    await clickText('.node-ops__row button', '批量打标');
    await sleep(1400);
    await shot('05-bulk-tag');
    const bulk = await evalJs(`({
      text: (document.querySelector('.el-dialog')?.innerText || '').replace(/\\n/g,' | ').slice(0,200),
    })`);
    console.log('BULK', JSON.stringify(bulk));
  }

  fs.writeFileSync(path.join(OUT, 'stats.json'),
    JSON.stringify({ nav, syl, picked, ops }, null, 2));
  ws.close();
}
main().catch((e) => { console.error('FAIL', e); process.exit(1); });
