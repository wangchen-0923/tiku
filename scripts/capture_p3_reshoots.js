const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
// P3 截图补拍：03 标记错误对话框（无叠加）、05 题目依据区（演示题）、06 知识卡编辑器。
// 前置同 capture_p3_screens.js（后端 P3 已重启、Edge 9222、p3_demo.json 已生成）。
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
  if (!j.data?.access_token) throw new Error('登录失败');
  return { access: j.data.access_token, refresh: j.data.refresh_token || '' };
}

async function main() {
  const toks = await login();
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
  const evalJs = async (expr) => {
    const r = await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
    return r.result && r.result.value;
  };
  async function shot(name) {
    const r = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
    fs.writeFileSync(path.join(OUT, name + '.png'), Buffer.from(r.data, 'base64'));
    const t = await evalJs(`document.body.innerText.slice(0,260)`);
    console.log('SHOT', name, '-', (t || '').replace(/\n/g, ' ').slice(0, 120));
  }
  async function closeAllDialogs() {
    await evalJs(`(() => { document.querySelectorAll('.el-dialog__headerbtn').forEach(x => x.click()); return true; })()`);
    await sleep(600);
  }
  await send('Page.enable');
  await send('Runtime.enable');
  await send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
  await send('Page.navigate', { url: WEB + '/' });
  await sleep(2200);
  await send('Runtime.evaluate', {
    expression: `localStorage.setItem('zf.access_token', ${js(toks.access)});
                 localStorage.setItem('zf.refresh_token', ${js(toks.refresh)});`,
  });
  await send('Page.reload', { ignoreCache: true });
  await sleep(3000);

  // ── 03 重拍：知识库 → 选演示资料 → 直接点「标记错误」（不先开块详情）──
  await send('Page.navigate', { url: WEB + '/knowledge/base' });
  await sleep(3500);
  await evalJs(`(() => { const rows=[...document.querySelectorAll('.el-table__row')];
    const r=rows.find(x=>x.innerText.includes('齿轮传动'))||rows[0]; if(r) r.click(); return true; })()`);
  await sleep(1600);
  const flag = await evalJs(`(() => { const b=[...document.querySelectorAll('button')].find(x=>x.innerText.includes('标记错误'));
    if(b){b.click();return true;}return false; })()`);
  console.log('FLAG clicked', flag);
  await sleep(1000);
  await shot('03-flag-dialog');
  await closeAllDialogs();

  // ── 05 重拍：题库 → 题目详情抽屉按演示题 id 走 URL 直达 ──
  // 列表按题干关键字过滤并精确找演示题行（不 fallback 第一行）
  await send('Page.navigate', { url: WEB + '/questions' });
  await sleep(3000);
  const set = await evalJs(`(() => {
    const input=[...document.querySelectorAll('input')].find(i=>(i.placeholder||'').includes('搜索')||(i.placeholder||'').includes('题干'));
    if(!input) return 'no-input';
    const setter=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;
    setter.call(input,'P3演示题');
    input.dispatchEvent(new Event('input',{bubbles:true}));
    return 'ok'; })()`);
  console.log('SEARCH', set);
  await sleep(2500);
  const opened = await evalJs(`(() => { const rows=[...document.querySelectorAll('.el-table__row')];
    const r=rows.find(x=>x.innerText.includes('P3演示题'));
    if(r){ const btn=[...r.querySelectorAll('button')].find(b=>b.innerText.includes('详情')); (btn||r).click(); return r.innerText.slice(0,80); }
    return 'NOT_FOUND rows='+rows.length; })()`);
  console.log('OPEN', opened);
  await sleep(2200);
  await shot('05-question-evidence');

  // ── 06 重拍：知识体系管理 → 选演示资料挂的知识点 → 知识卡编辑器 ──
  await send('Page.navigate', { url: WEB + '/knowledge/manage' });
  await sleep(3500);
  // 点第一个知识点节点（左侧树里的「知识点」标签）
  const nodePicked = await evalJs(`(() => {
    const els=[...document.querySelectorAll('.el-tree-node__content')];
    const n=els.find(x=>x.innerText.includes('知识点'));
    if(n){ n.click(); return n.innerText.slice(0,50); }
    return 'NO_NODE rows='+els.length; })()`);
  console.log('NODE', nodePicked);
  await sleep(1800);
  const edited = await evalJs(`(() => {
    // 优先找「结构化知识库条目」标题下的「编辑」按钮
    const heads=[...document.querySelectorAll('h3')].find(h=>h.innerText.includes('知识卡'));
    const scope=heads?heads.closest('div'):document;
    const b=[...document.querySelectorAll('button')].find(x=>x.innerText.trim()==='编辑');
    if(b){b.click();return true;} return false; })()`);
  console.log('EDIT clicked', edited);
  await sleep(1800);
  await shot('06-entry-editor-blocks');

  ws.close();
}

main().catch((e) => { console.error('FAIL', e); process.exit(1); });
