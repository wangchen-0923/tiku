const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
// admin 题库恢复验证：登录 → 题库页 → 截图
//
// 用法：
//   OUT=D:/tiku/artifacts/admin_qb node scripts/capture_admin_questions.js
//
// 前置：后端 8001、前端 5173 在跑；Edge 已用
//   --remote-debugging-port=9222 --remote-allow-origins=* 启动
const fs = require('fs');
const path = require('path');

const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const APP = process.env.APP || 'http://127.0.0.1:5173';
const API = process.env.API || 'http://127.0.0.1:8001';
const OUT = process.env.OUT || path.join(process.cwd(), 'artifacts', 'admin_qb');
const USER = process.env.ZF_USER || 'admin';
const PASS = process.env.ZF_PASS || DEV_ADMIN_PASS;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function main() {
  fs.mkdirSync(OUT, { recursive: true });

  // ── 登录取 token（走接口，避免在页面上点表单）──
  const lr = await fetch(`${API}/api/v1/auth/login/`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: USER, password: PASS }),
  });
  const lb = await lr.json();
  const d = lb.data || lb;
  // ★ 后端回执字段是 access_token（不是 access）
  if (!d.access_token) {
    throw new Error('登录失败：' + JSON.stringify(lb).slice(0, 200));
  }
  console.log('登录成功');

  // ── 连 CDP ──
  const targets = await (await fetch(`${CDP}/json/list`)).json();
  const page = targets.find((t) => t.type === 'page');
  if (!page) throw new Error('没有可用的 page target');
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
  const send = (method, params = {}) =>
    new Promise((res, rej) => {
      const id = ++seq;
      pending.set(id, { res, rej });
      ws.send(JSON.stringify({ id, method, params }));
    });
  const ev = async (expr) => {
    const r = await send('Runtime.evaluate', {
      expression: expr, returnByValue: true, awaitPromise: true,
    });
    if (r.exceptionDetails) throw new Error(JSON.stringify(r.exceptionDetails).slice(0, 300));
    return r.result.value;
  };
  const shot = async (name) => {
    const { data } = await send('Page.captureScreenshot', { format: 'png' });
    const p = path.join(OUT, name);
    fs.writeFileSync(p, Buffer.from(data, 'base64'));
    console.log('  shot →', p);
  };

  await send('Page.enable');
  await send('Runtime.enable');
  await send('Emulation.setDeviceMetricsOverride', {
    width: 1440, height: 920, deviceScaleFactor: 1, mobile: false,
  });

  // ── 先落到同源页面，再写 localStorage（跨域写不进去）──
  await send('Page.navigate', { url: `${APP}/` });
  await sleep(2500);

  await ev(`(() => {
    localStorage.setItem('zf.access_token', ${JSON.stringify(d.access_token)});
    if (${JSON.stringify(d.refresh_token || '')}) {
      localStorage.setItem('zf.refresh_token', ${JSON.stringify(d.refresh_token || '')});
    }
    return Object.keys(localStorage);
  })()`);
  console.log('token 已写入 localStorage');

  // ── 题库页 ──
  await send('Page.navigate', { url: `${APP}/questions` });
  await sleep(4500);
  await shot('01-admin-questions.png');

  // 读页面上的总数文案，确认不是空的
  const info = await ev(`(() => {
    const t = document.body.innerText;
    const m = t.match(/共\\s*([\\d,]+)\\s*道/);
    const rows = document.querySelectorAll('.el-table__row').length;
    const empty = !!document.querySelector('.el-empty, .el-table__empty-text');
    return { totalText: m ? m[1] : null, rows, empty,
             head: t.slice(0, 160).replace(/\\n/g, ' | ') };
  })()`);
  console.log('页面读数:', JSON.stringify(info, null, 2));

  await ev('window.scrollTo(0, 0)');
  await sleep(400);
  await shot('02-admin-questions-top.png');

  console.log('DONE');
  process.exit(0);
}

main().catch((e) => {
  console.error('FAILED:', e.message);
  process.exit(1);
});
