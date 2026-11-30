// P4.6 标题匹配验收：doc 63（14 块、只挂 1 个知识点）点 AI 拆解，
// 抽屉里应看到绝大多数候选都带知识点，并显示「N 条按标题补挂」。
const fs = require('node:fs');
const path = require('node:path');
const { adminPass: DEV_ADMIN_PASS } = require('./devcreds');

const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const WEB = process.env.WEB || 'http://127.0.0.1:5173';
const API = process.env.API || 'http://127.0.0.1:8001';
const OUT = process.env.OUT || path.resolve('D:/tiku/artifacts/p46_node_match');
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
    width: 1440, height: 900, deviceScaleFactor: 1, mobile: false,
  });
  await send('Page.navigate', { url: WEB + '/' }); await sleep(2200);
  await send('Runtime.evaluate', {
    expression: `localStorage.setItem('zf.access_token', ${js(toks.access)});
                 localStorage.setItem('zf.refresh_token', ${js(toks.refresh)});`,
  });
  await send('Page.reload', { ignoreCache: true }); await sleep(2600);

  async function evalJs(expr) {
    const r = await send('Runtime.evaluate', {
      expression: expr, returnByValue: true, awaitPromise: true });
    return r.result && r.result.value;
  }
  async function shot(name) {
    const r = await send('Page.captureScreenshot', {
      format: 'png', captureBeyondViewport: false });
    fs.writeFileSync(path.join(OUT, name + '.png'), Buffer.from(r.data, 'base64'));
    console.log('SHOT', name);
  }
  async function waitFor(expr, timeout = 30000) {
    const t0 = Date.now();
    while (Date.now() - t0 < timeout) {
      if (await evalJs(expr)) return true;
      await sleep(600);
    }
    return false;
  }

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
  await evalJs(`(() => { const bs=[...document.querySelectorAll('button')];
    const b=bs.find(x=>x.innerText && x.innerText.includes('AI 拆解'));
    if (b) b.click(); })()`);
  console.log('clicked');
  const done = await waitFor(
    `document.querySelectorAll('.kb-candidate').length > 0
     || document.body.innerText.includes('拆解失败')
     || document.body.innerText.includes('重新拆解')`, 360000);
  console.log('done', done, Math.round((Date.now() - t0) / 1000) + 's');
  await sleep(1200);
  await shot('01-candidates-with-nodes');

  // 统计：每条候选的「知识点选择框里有没有已选项」
  const stats = await evalJs(`(() => {
    const cards = [...document.querySelectorAll('.kb-candidate')];
    const withNodes = cards.filter(c => {
      const tags = c.querySelectorAll('.el-select__tags-text, .el-tag--info');
      return tags.length > 0;
    }).length;
    const headingTag = cards.filter(c => c.innerText.includes('标题匹配')).length;
    return {
      visible: cards.length,
      withNodes,
      headingTag,
      meta: (document.querySelector('.kb-parse__meta')?.innerText || '').replace(/\\n/g, ' '),
      firstCards: cards.slice(0, 4).map(c => c.innerText.replace(/\\n/g, ' | ').slice(0, 120)),
    };
  })()`);
  console.log('STATS', JSON.stringify(stats));

  // 展开全部候选再截一张（看整体质量）
  await evalJs(`(() => { const b=[...document.querySelectorAll('button')]
    .find(x=>x.innerText && x.innerText.includes('显示全部')); if (b) b.click(); })()`);
  await sleep(1200);
  await shot('02-all-candidates');

  const all = await evalJs(`(() => {
    const cards = [...document.querySelectorAll('.kb-candidate')];
    return { total: cards.length,
             headingTag: cards.filter(c => c.innerText.includes('标题匹配')).length };
  })()`);
  console.log('ALL', JSON.stringify(all));

  fs.writeFileSync(path.join(OUT, 'stats.json'), JSON.stringify({ stats, all }, null, 2));
  ws.close();
}
main().catch((e) => { console.error('FAIL', e); process.exit(1); });
