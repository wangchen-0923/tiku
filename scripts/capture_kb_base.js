const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
// 独立知识库 · 资料板块真机截图验收（P1 HTTP 闭环）
//
// 前置：
//   - 后端 8001 已重启（新端点生效）、前端 5173 已起
//   - Edge --remote-debugging-port=9222
//   - 演示数据已由 admin 通过 API 上传（本脚本用 admin token，见 TOKEN）
// 用法：
//   OUT=D:/tiku/artifacts/kb_base_screens node scripts/capture_kb_base.js
//
// ★ 注入 JWT 到 localStorage（tokenStore 的 key 是 zf.access_token），
//   页面 bootstrap 会调 /auth/me/ 恢复会话，无需手动登录。
const fs = require('fs');
const path = require('path');

const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const WEB = process.env.WEB || 'http://127.0.0.1:5173';
const API = process.env.API || 'http://127.0.0.1:8001';
const OUT = process.env.OUT || path.join(process.cwd(), 'artifacts', 'kb_base_screens');
const USER = process.env.USER_NAME || 'admin';
const PASS = process.env.PASS || DEV_ADMIN_PASS;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function login() {
  const r = await fetch(`${API}/api/v1/auth/login/`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: USER, password: PASS }),
  });
  const j = await r.json();
  if (!j.data || !j.data.access_token) throw new Error('登录失败: ' + JSON.stringify(j));
  return { access: j.data.access_token, refresh: j.data.refresh_token };
}

async function main() {
  const toks = await login();
  fs.mkdirSync(OUT, { recursive: true });

  // 找一个 5173 的 page target；没有就新建
  const targets = await (await fetch(`${CDP}/json/list`)).json();
  let page = targets.find((t) => t.type === 'page' && t.url.includes('5173'));
  if (!page) {
    page = await (await fetch(`${CDP}/json/new?about:blank`, { method: 'PUT' })).json();
  }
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
  // 视口 1366×768
  await send('Emulation.setDeviceMetricsOverride', {
    width: 1366, height: 768, deviceScaleFactor: 1, mobile: false,
  });

  // 先访问站点根域，注入 token（localStorage 是按 origin 隔离）
  await send('Page.navigate', { url: WEB + '/' });
  await sleep(2500);
  await send('Runtime.evaluate', {
    expression: `localStorage.setItem('zf.access_token', ${JSON.stringify(toks.access)});
                 localStorage.setItem('zf.refresh_token', ${JSON.stringify(toks.refresh || '')});`,
  });
  // 注入后刷新，让 bootstrap 拿到 token
  await send('Page.reload', { ignoreCache: true });
  await sleep(3000);

  const results = [];
  async function shot(name, url, waitMs) {
    if (url) {
      await send('Page.navigate', { url });
      await sleep(waitMs || 3000);
    }
    const r = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
    const file = path.join(OUT, name + '.png');
    fs.writeFileSync(file, Buffer.from(r.data, 'base64'));
    // 抓页面标题与关键文本做质检
    const t = await send('Runtime.evaluate', {
      expression: `({title: document.title, text: document.body.innerText.slice(0,300)})`,
      returnByValue: true,
    });
    results.push({ name, file, ...(t.result.value || {}) });
    console.log('SHOT', name, '-', (t.result.value || {}).text?.replace(/\n/g, ' ').slice(0, 90));
  }

  // 1) 知识库列表页
  await shot('01-kb-list', WEB + '/knowledge/base', 3500);
  // 2) 点开演示资料（doc id=8）
  await send('Runtime.evaluate', {
    expression: `(() => { const rows = document.querySelectorAll('.el-table__row'); for (const r of rows) { if (r.innerText.includes('齿轮传动')) { r.click(); return true; } } return false; })()`,
    returnByValue: true,
  });
  await sleep(2000);
  await shot('02-kb-detail');
  // 3) 打开上传对话框（展示上传业务流程）
  await send('Runtime.evaluate', {
    expression: `(() => { const bs = [...document.querySelectorAll('button')]; const b = bs.find(x => x.innerText.includes('上传资料')); if (b) { b.click(); return true; } return false; })()`,
    returnByValue: true,
  });
  await sleep(1200);
  await shot('03-kb-upload-dialog');

  fs.writeFileSync(path.join(OUT, 'results.json'), JSON.stringify(results, null, 2));
  console.log('DONE', results.length, 'screens');
  ws.close();
}

main().catch((e) => { console.error('FAIL', e); process.exit(1); });
