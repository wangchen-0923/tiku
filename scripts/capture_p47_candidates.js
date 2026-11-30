// P4.7 候选抽屉交互验收：分组折叠 / 筛选 / 标题可编辑 / 组内全选。
const fs = require('node:fs');
const path = require('node:path');
const { adminPass: DEV_ADMIN_PASS } = require('./devcreds');

const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const WEB = process.env.WEB || 'http://127.0.0.1:5173';
const API = process.env.API || 'http://127.0.0.1:8001';
const OUT = process.env.OUT || path.resolve('D:/tiku/artifacts/p47_candidates');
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
  const waitFor = async (expr, timeout = 30000) => {
    const t0 = Date.now();
    while (Date.now() - t0 < timeout) {
      if (await evalJs(expr)) return true;
      await sleep(600);
    }
    return false;
  };
  const clickText = async (sel, text) => evalJs(`(() => {
    const bs=[...document.querySelectorAll(${js(sel)})];
    const b=bs.find(x=>x.innerText && x.innerText.includes(${js(text)}));
    if (b) { b.click(); return true; } return false; })()`);

  await send('Page.navigate', { url: WEB + '/knowledge/base' });
  await sleep(3000);
  await waitFor(`document.querySelectorAll('.el-table__row').length > 0`, 15000);
  const rowCount = await evalJs(`document.querySelectorAll('.el-table__row').length`);
  for (let i = 0; i < rowCount; i += 1) {
    await evalJs(`(() => { const rows=[...document.querySelectorAll('.el-table__row')];
      if (rows[${i}]) rows[${i}].click(); })()`);
    await sleep(900);
    if (await evalJs(`document.body.innerText.includes('第 2 版')`)) break;
  }
  await sleep(700);

  const t0 = Date.now();
  await clickText('button', 'AI 拆解');
  console.log('clicked');
  const done = await waitFor(
    `document.querySelectorAll('.kb-group').length > 0
     || document.body.innerText.includes('拆解失败')`, 360000);
  console.log('done', done, Math.round((Date.now() - t0) / 1000) + 's');
  await sleep(1000);
  await shot('01-grouped-collapsed');

  const collapsed = await evalJs(`({
    groups: document.querySelectorAll('.kb-group').length,
    openBodies: [...document.querySelectorAll('.kb-group__body')].filter(b => b.style.display !== 'none').length,
    visibleCards: [...document.querySelectorAll('.kb-candidate')].filter(c => c.offsetParent !== null).length,
    toolbar: (document.querySelector('.kb-parse__toolbar')?.innerText || '').replace(/\\n/g, ' '),
    meta: (document.querySelector('.kb-parse__meta')?.innerText || '').replace(/\\n/g, ' '),
  })`);
  console.log('COLLAPSED', JSON.stringify(collapsed));

  // 展开第一组：看组内卡片（标题可编辑 + 正文 + 知识点）
  await evalJs(`(() => { const h=document.querySelector('.kb-group__head'); if (h) h.click(); })()`);
  await sleep(700);
  await shot('02-group-expanded');
  const card = await evalJs(`(() => {
    const c=[...document.querySelectorAll('.kb-candidate')].find(x=>x.offsetParent!==null);
    return c ? { titleInput: !!c.querySelector('.kb-candidate__title'),
                 titleValue: c.querySelector('.kb-candidate__title input')?.value || '',
                 hasNodes: !!c.querySelector('.el-select'),
                 text: c.innerText.replace(/\\n/g,' | ').slice(0,120) } : {};
  })()`);
  console.log('CARD', JSON.stringify(card));

  // 筛选「待补点」
  await clickText('.kb-parse__toolbar button', '待补点');
  await sleep(700);
  await shot('03-filter-need-node');
  const filtered = await evalJs(`({
    groups: document.querySelectorAll('.kb-group').length,
    toolbar: (document.querySelector('.kb-parse__toolbar')?.innerText || '').replace(/\\n/g,' '),
    empty: !!document.querySelector('.kb-parse__groups .el-empty'),
  })`);
  console.log('FILTERED', JSON.stringify(filtered));

  // 回全部 + 展开全部
  await clickText('.kb-parse__toolbar button', '全部');
  await sleep(400);
  await clickText('.kb-parse__toolbar button', '展开全部');
  await sleep(1200);
  await shot('04-expand-all');
  const all = await evalJs(`({
    groups: document.querySelectorAll('.kb-group').length,
    cards: [...document.querySelectorAll('.kb-candidate')].filter(c=>c.offsetParent!==null).length,
    foot: (document.querySelector('.el-drawer__footer')?.innerText || '').replace(/\\n/g,' '),
  })`);
  console.log('ALL', JSON.stringify(all));

  fs.writeFileSync(path.join(OUT, 'stats.json'),
    JSON.stringify({ collapsed, card, filtered, all }, null, 2));
  ws.close();
}
main().catch((e) => { console.error('FAIL', e); process.exit(1); });
