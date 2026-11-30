const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
// P3 前端独立板块 · 真机截图验收。
//
// 前置：后端 8001（P3 代码已重启）、前端 5173、Edge --remote-debugging-port=9222，
//       演示数据由 scripts/prepare_p3_demo.py 幂等造好（artifacts/p3_demo.json）。
// 用法：OUT=D:/tiku/artifacts/p3_screens node scripts/capture_p3_screens.js
//
// ★ 注入 JWT 到 localStorage（tokenStore key = zf.access_token），bootstrap 恢复会话。
const fs = require('node:fs');
const path = require('node:path');

const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const WEB = process.env.WEB || 'http://127.0.0.1:5173';
const API = process.env.API || 'http://127.0.0.1:8001';
const OUT = process.env.OUT || path.resolve('D:/tiku/artifacts/p3_screens');
const USER = process.env.USER_NAME || 'admin';
const PASS = process.env.PASS || DEV_ADMIN_PASS;
const DEMO = JSON.parse(fs.readFileSync('D:/tiku/artifacts/p3_demo.json', 'utf8'));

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
    const r = await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
    return r.result && r.result.value;
  }
  async function shot(name) {
    const r = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
    const file = path.join(OUT, name + '.png');
    fs.writeFileSync(file, Buffer.from(r.data, 'base64'));
    const t = await evalJs(`({title: document.title, text: document.body.innerText.slice(0,360)})`);
    results.push({ name, file, ...(t || {}) });
    console.log('SHOT', name, '-', (t && t.text || '').replace(/\n/g, ' ').slice(0, 120));
  }
  async function clickText(sel, text) {
    return evalJs(`(() => { const bs = [...document.querySelectorAll(${js(sel)})];
      const b = bs.find(x => x.innerText && x.innerText.includes(${js(text)}));
      if (b) { b.click(); return true; } return false; })()`);
  }

  // 1) 知识库资料页（P3 新按钮：挂知识点 / 重新切块 / 标记错误）
  await send('Page.navigate', { url: WEB + '/knowledge/base' });
  await sleep(3500);
  // 选中演示资料（按标题匹配；没有就选第一行）
  const picked = await evalJs(`(() => {
    const rows = [...document.querySelectorAll('.el-table__row')];
    const row = rows.find(r => r.innerText.includes('齿轮传动')) || rows[0];
    if (row) { row.click(); return row.innerText.slice(0,50); }
    return ''; })()`);
  console.log('PICK doc', picked);
  await sleep(1800);
  await shot('01-kb-p3-actions');

  // 2) 原文块详情（前后上下文 + 反向题目）
  const detailOpened = await clickText('button', '详情');
  console.log('BLOCK detail clicked', detailOpened);
  await sleep(1700);
  await shot('02-block-detail-context');
  await evalJs(`(() => { const bs=[...document.querySelectorAll('.el-dialog__wrapper button')];
    const b=bs.find(x=>x.innerText.includes('关闭')); if(b) b.click(); return true; })()`);
  await sleep(600);

  // 3) 标记切块错误对话框
  const flagClicked = await clickText('button', '标记错误');
  console.log('FLAG clicked', flagClicked);
  await sleep(1000);
  await shot('03-flag-dialog');
  await evalJs(`(() => { const bs=[...document.querySelectorAll('.el-dialog__wrapper button')];
    const b=bs.find(x=>x.innerText.includes('取消')); if(b) b.click(); return true; })()`);
  await sleep(600);

  // 4) 挂知识点对话框
  const nodeClicked = await clickText('button', '挂知识点');
  console.log('NODE clicked', nodeClicked);
  await sleep(1500);
  await shot('04-node-dialog');
  await evalJs(`(() => { const bs=[...document.querySelectorAll('.el-dialog__wrapper button')];
    const b=bs.find(x=>x.innerText.includes('取消')); if(b) b.click(); return true; })()`);
  await sleep(600);

  // 5) 题目依据区（题目详情抽屉）
  await send('Page.navigate', { url: WEB + '/questions' });
  await sleep(3500);
  // 按演示题干里的固定前缀搜（列表关键字筛选）
  const searchSet = await evalJs(`(() => {
    const input = document.querySelector('input[placeholder*="题干"], input[placeholder*="关键字"], input[placeholder*="搜索"]');
    if (!input) return false;
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    setter.call(input, 'P3演示题');
    input.dispatchEvent(new Event('input', { bubbles: true }));
    return true; })()`);
  console.log('SEARCH set', searchSet);
  await sleep(1800);
  const opened = await evalJs(`(() => {
    const rows=[...document.querySelectorAll('.el-table__row')];
    const row=rows.find(r=>r.innerText.includes('P3演示题')) || rows[0];
    if(row){ row.click(); return row.innerText.slice(0,60); } return ''; })()`);
  console.log('QUESTION opened', opened);
  await sleep(2200);
  await shot('05-question-evidence');

  // 6) 知识卡编辑器（知识体系管理页）
  await send('Page.navigate', { url: WEB + '/knowledge/manage' });
  await sleep(3500);
  const editClicked = await clickText('button', '编辑');
  console.log('ENTRY edit clicked', editClicked);
  await sleep(2000);
  await shot('06-entry-editor-blocks');

  fs.writeFileSync(path.join(OUT, 'results.json'), JSON.stringify({
    demo: DEMO, results,
  }, null, 2));
  console.log('DONE', results.length, 'screens');
  ws.close();
}

main().catch((e) => { console.error('FAIL', e); process.exit(1); });
