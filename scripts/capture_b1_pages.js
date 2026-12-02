// B1 批量替换后的整页回归截图：确认没有把布局打坏（不看空态，只看页面是否正常）
//
// 用法：OUT=artifacts/b1_rollout node scripts/capture_b1_pages.js
const fs = require('node:fs');
const path = require('node:path');
const { adminPass: DEV_ADMIN_PASS } = require('./devcreds');

const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const APP = process.env.APP || 'http://127.0.0.1:5173';
const API = process.env.API || 'http://127.0.0.1:8001';
const OUT = process.env.OUT || path.join(process.cwd(), 'artifacts', 'b1_rollout');
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// 可用环境变量覆盖：ROUTES="/questions:qb,/papers:paper"
const ROUTES = process.env.ROUTES
  ? process.env.ROUTES.split(',').map((s) => s.split(':'))
  : [
      ['/', 'home'],
      ['/assignments', 'assignments'],
      ['/classrooms', 'classroom'],
      ['/knowledge', 'knowledge'],
      ['/knowledge/manage', 'kb-manage'],
      ['/papers', 'papers'],
    ];

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const lr = await fetch(`${API}/api/v1/auth/login/`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: 'admin', password: DEV_ADMIN_PASS }),
  });
  const lb = await lr.json();
  const d = lb.data || lb;
  if (!d.access_token) throw new Error('登录失败');

  const targets = await (await fetch(`${CDP}/json/list`)).json();
  const page = targets.find((t) => t.type === 'page');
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
  const ev = async (expr) => {
    const r = await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
    if (r.exceptionDetails) throw new Error(JSON.stringify(r.exceptionDetails).slice(0, 300));
    return r.result.value;
  };
  const shot = async (name) => {
    const { data } = await send('Page.captureScreenshot', { format: 'png' });
    fs.writeFileSync(path.join(OUT, name), Buffer.from(data, 'base64'));
  };

  await send('Page.enable'); await send('Runtime.enable');
  await send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 920, deviceScaleFactor: 1, mobile: false });

  await send('Page.navigate', { url: `${APP}/` });
  await sleep(2200);
  await ev(`(() => { localStorage.setItem('zf.access_token', ${JSON.stringify(d.access_token)});
    if (${JSON.stringify(d.refresh_token || '')}) localStorage.setItem('zf.refresh_token', ${JSON.stringify(d.refresh_token || '')});
    return true; })()`);

  for (const [route, tag] of ROUTES) {
    const errs = [];
    ws.addEventListener('message', function onMsg(e) {
      const m = JSON.parse(e.data);
      if (m.method === 'Runtime.exceptionThrown') errs.push(m.params.exceptionDetails.text);
    });
    await send('Page.navigate', { url: `${APP}${route}` });
    await sleep(3800);
    const info = await ev(`(() => {
      const t = document.body.innerText || '';
      return {
        route: location.pathname,
        len: t.length,
        notFound: t.includes('这个页面不存在'),
        zfEmpty: document.querySelectorAll('.zf-empty').length,
        cards: document.querySelectorAll('.zf-card, .el-card').length,
        head: t.slice(0, 70).replace(/\\n/g, ' | '),
      };
    })()`);
    console.log(tag, JSON.stringify(info), errs.length ? '异常:' + errs.slice(0, 2).join(' | ') : '');
    if (process.env.SCROLL) {
      const r = await ev(process.env.SCROLL);
      console.log('  scroll →', JSON.stringify(r));
      await sleep(700);
    }
    if (process.env.AFTER) {
      const r = await ev(process.env.AFTER);
      console.log('  after →', JSON.stringify(r));
      await sleep(350);
    }
    await shot(`b1-${tag}.png`);
  }
  console.log('DONE');
  process.exit(0);
}
main().catch((e) => { console.error('FAILED:', e.message); process.exit(1); });
