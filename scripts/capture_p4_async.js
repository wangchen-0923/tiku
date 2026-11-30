// P4.5 异步解析验收：点「AI 拆解」立即返回 → 抽屉显示进度 → 轮询到候选。
// 前置：后端 8001（含 parse-async）、前端 5173、Edge 9222、
//      doc 63（14 块 / 第 2 版 / 已挂节点）。
const fs = require('node:fs');
const path = require('node:path');
const { adminPass: DEV_ADMIN_PASS } = require('./devcreds');

const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const WEB = process.env.WEB || 'http://127.0.0.1:5173';
const API = process.env.API || 'http://127.0.0.1:8001';
const OUT = process.env.OUT || path.resolve('D:/tiku/artifacts/p4_async_screens');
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
    const r = await send('Runtime.evaluate', {
      expression: expr, returnByValue: true, awaitPromise: true,
    });
    return r.result && r.result.value;
  }
  async function shot(name) {
    const r = await send('Page.captureScreenshot', {
      format: 'png', captureBeyondViewport: false,
    });
    const file = path.join(OUT, name + '.png');
    fs.writeFileSync(file, Buffer.from(r.data, 'base64'));
    const t = await evalJs(`({title: document.title, text: document.body.innerText.slice(0,900)})`);
    results.push({ name, file, ...(t || {}) });
    console.log('SHOT', name, '-', (t && t.text || '').replace(/\n/g, ' ').slice(0, 220));
  }
  async function clickText(sel, text) {
    return evalJs(`(() => { const bs = [...document.querySelectorAll(${js(sel)})];
      const b = bs.find(x => x.innerText && x.innerText.includes(${js(text)}));
      if (b) { b.click(); return true; } return false; })()`);
  }
  async function waitFor(expr, timeout = 180000) {
    const t0 = Date.now();
    while (Date.now() - t0 < timeout) {
      if (await evalJs(expr)) return true;
      await sleep(700);
    }
    return false;
  }

  await send('Page.navigate', { url: WEB + '/knowledge/base' });
  await sleep(3500);
  await waitFor(`document.querySelectorAll('.el-table__row').length > 0`, 15000);

  // ★ doc 26 与 doc 63 标题相同（同名不同版本），按详情里的「第 2 版」定位
  //   14 块那份；按标题找会点到旧的 44 块资料。
  let picked = '';
  const rowCount = await evalJs(`document.querySelectorAll('.el-table__row').length`);
  for (let i = 0; i < rowCount; i += 1) {
    await evalJs(`(() => { const rows=[...document.querySelectorAll('.el-table__row')];
      if (rows[${i}]) rows[${i}].click(); })()`);
    await sleep(1200);
    const ok = await evalJs(`document.body.innerText.includes('第 2 版')
      && document.body.innerText.includes('原文块（引文校验与追溯的依据）')`);
    if (ok) {
      picked = await evalJs(`document.querySelector('.kb-detail__head h2')?.innerText || ''`);
      break;
    }
  }
  console.log('PICK', picked, 'row', rowCount);
  await sleep(800);
  await shot('01-before-parse');

  const t0 = Date.now();
  console.log('PARSE clicked', await clickText('button', 'AI 拆解'));
  // ① 受理后立刻截：这里必须是「进度条」而不是转圈遮罩
  await sleep(1500);
  await shot('02-progress-start');
  const early = await evalJs(`({
    hasProgress: !!document.querySelector('.kb-parse__progress'),
    text: (document.querySelector('.kb-parse__progress')?.innerText || '').replace(/\\n/g,' '),
    candidates: document.querySelectorAll('.kb-candidate').length,
  })`);
  console.log('EARLY', JSON.stringify(early));

  // ② 中途截：进度必须真的在走（块号增长）
  await sleep(20000);
  await shot('03-progress-mid');
  const mid = await evalJs(`({
    text: (document.querySelector('.kb-parse__progress')?.innerText || '').replace(/\\n/g,' '),
    candidates: document.querySelectorAll('.kb-candidate').length,
  })`);
  console.log('MID', JSON.stringify(mid));

  // ③ 等候选出现（14 块真实 AI 调用，给足 6 分钟）
  const done = await waitFor(
    `document.querySelectorAll('.kb-candidate').length > 0
     || document.body.innerText.includes('候选已过期')
     || document.body.innerText.includes('拆解失败')`, 360000);
  console.log('DONE', done, 'elapsed', Math.round((Date.now() - t0) / 1000) + 's');
  await sleep(1200);
  await shot('04-candidates');

  const final = await evalJs(`({
    text: document.body.innerText.slice(0, 1500),
    candidates: document.querySelectorAll('.kb-candidate').length,
    hasBulk: !!document.querySelector('.kb-parse__bulk'),
    hasProgress: !!document.querySelector('.kb-parse__progress'),
  })`);
  console.log('FINAL', JSON.stringify({ ...final, text: final.text.slice(0, 400) }));

  await clickText('.el-drawer__footer button', '取消');
  await sleep(800);
  fs.writeFileSync(path.join(OUT, 'results.json'), JSON.stringify({
    picked, early, mid, done, elapsed: Math.round((Date.now() - t0) / 1000),
    final, results,
  }, null, 2));
  console.log('DONE all', results.length, 'screens');
  ws.close();
}

main().catch((e) => { console.error('FAIL', e); process.exit(1); });
