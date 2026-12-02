// B1 验收（二）：用请求拦截构造"列表为空"的分支，验证 plain 与 guide 两种取值。
//
// 为什么不在数据库里造空数据：只想验证渲染分支，不想留下需要清理的脏数据。
//
// 用法：
//   OUT=artifacts/b1_empty node scripts/capture_empty_state_intercept.js
// 前置：后端 8001、前端 5173、Edge --remote-debugging-port=9222
const fs = require('node:fs');
const path = require('node:path');
const { adminPass: DEV_ADMIN_PASS } = require('./devcreds');

const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const APP = process.env.APP || 'http://127.0.0.1:5173';
const API = process.env.API || 'http://127.0.0.1:8001';
const OUT = process.env.OUT || path.join(process.cwd(), 'artifacts', 'b1_empty');
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** 空列表信封：{code:'OK', message:'', data:{items:[],total:0}} */
const EMPTY = Buffer.from(
  JSON.stringify({ code: 'OK', message: '', data: { items: [], total: 0, next: null, previous: null } }),
).toString('base64');

const CASES = [
  { tag: 'paper', route: '/papers', match: '/api/v1/papers/' },
  { tag: 'kmark', route: '/questions/mark-knowledge', match: '/api/v1/knowledge/courses/' },
];

async function main() {
  fs.mkdirSync(OUT, { recursive: true });

  const lr = await fetch(`${API}/api/v1/auth/login/`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: 'admin', password: DEV_ADMIN_PASS }),
  });
  const lb = await lr.json();
  const d = lb.data || lb;
  if (!d.access_token) throw new Error('登录失败');

  const targets = await (await fetch(`${CDP}/json/list`)).json();
  const page = targets.find((t) => t.type === 'page');
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((r) => (ws.onopen = r));

  let seq = 0;
  const pending = new Map();
  let activeMatch = null;

  ws.onmessage = async (e) => {
    const m = JSON.parse(e.data);
    if (m.method === 'Fetch.requestPaused') {
      const { requestId, request } = m.params;
      const hit = activeMatch && request.url.includes(activeMatch);
      try {
        if (hit) {
          await send('Fetch.fulfillRequest', {
            requestId,
            responseCode: 200,
            responseHeaders: [
              { name: 'Content-Type', value: 'application/json' },
              { name: 'Access-Control-Allow-Origin', value: '*' },
            ],
            body: EMPTY,
          });
          console.log('  拦截并置空 →', request.url.replace(APP, ''));
        } else {
          await send('Fetch.continueRequest', { requestId });
        }
      } catch (err) {
        console.log('  拦截处理失败:', err.message);
      }
      return;
    }
    if (m.id && pending.has(m.id)) {
      const { res, rej } = pending.get(m.id);
      pending.delete(m.id);
      m.error ? rej(new Error(JSON.stringify(m.error))) : res(m.result);
    }
  };
  const send = (method, params = {}) =>
    new Promise((res, rej) => {
      const id = ++seq;
      pending.set(id, { res, rej });
      ws.send(JSON.stringify({ id, method, params }));
    });
  const ev = async (expr) => {
    const r = await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
    if (r.exceptionDetails) throw new Error(JSON.stringify(r.exceptionDetails).slice(0, 300));
    return r.result.value;
  };
  const shot = async (name) => {
    const { data } = await send('Page.captureScreenshot', { format: 'png' });
    fs.writeFileSync(path.join(OUT, name), Buffer.from(data, 'base64'));
    console.log('  shot →', path.join(OUT, name));
  };

  await send('Page.enable');
  await send('Runtime.enable');
  await send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 920, deviceScaleFactor: 1, mobile: false });

  await send('Page.navigate', { url: `${APP}/` });
  await sleep(2200);
  await ev(`(() => {
    localStorage.setItem('zf.access_token', ${JSON.stringify(d.access_token)});
    if (${JSON.stringify(d.refresh_token || '')}) localStorage.setItem('zf.refresh_token', ${JSON.stringify(d.refresh_token || '')});
    return true;
  })()`);

  await send('Fetch.enable', { patterns: [{ urlPattern: '*', requestStage: 'Request' }] });

  for (const c of CASES) {
    activeMatch = c.match;
    await send('Page.navigate', { url: `${APP}${c.route}` });
    await sleep(4200);
    const info = await ev(`(() => {
      const q = (s) => Array.from(document.querySelectorAll(s));
      const n = q('.zf-empty')[0] || q('.el-empty')[0] || null;
      if (n) n.scrollIntoView({ block: 'center' });
      return {
        zfEmpty: q('.zf-empty').length,
        elEmpty: q('.el-empty').length,
        cls: n ? n.className : '',
        text: n ? n.innerText.replace(/\\n/g, ' / ').slice(0, 120) : '',
        hasBtn: n ? !!n.querySelector('button') : false,
        rows: q('.el-table__row').length,
      };
    })()`);
    console.log(c.tag, JSON.stringify(info));
    await sleep(400);
    await shot(`03-${c.tag}-intercept-empty.png`);
  }

  await send('Fetch.disable');
  console.log('DONE');
  process.exit(0);
}

main().catch((e) => {
  console.error('FAILED:', e.message);
  process.exit(1);
});
