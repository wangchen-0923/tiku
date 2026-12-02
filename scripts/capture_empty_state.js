// B1 空状态替换验收：登录 → 三个页面 → 摸 DOM → 强制空态 → 截图
//
// 用法：
//   OUT=artifacts/b1_empty node scripts/capture_empty_state.js
// 前置：后端 8001、前端 5173、Edge --remote-debugging-port=9222
const fs = require('node:fs');
const path = require('node:path');
const { adminPass: DEV_ADMIN_PASS } = require('./devcreds');

const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const APP = process.env.APP || 'http://127.0.0.1:5173';
const API = process.env.API || 'http://127.0.0.1:8001';
const OUT = process.env.OUT || path.join(process.cwd(), 'artifacts', 'b1_empty');
const USER = process.env.ZF_USER || 'admin';
const PASS = process.env.ZF_PASS || DEV_ADMIN_PASS;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function main() {
  fs.mkdirSync(OUT, { recursive: true });

  const lr = await fetch(`${API}/api/v1/auth/login/`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: USER, password: PASS }),
  });
  const lb = await lr.json();
  const d = lb.data || lb;
  if (!d.access_token) throw new Error('登录失败：' + JSON.stringify(lb).slice(0, 200));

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

  await send('Page.navigate', { url: `${APP}/` });
  await sleep(2500);
  await ev(`(() => {
    localStorage.setItem('zf.access_token', ${JSON.stringify(d.access_token)});
    if (${JSON.stringify(d.refresh_token || '')}) {
      localStorage.setItem('zf.refresh_token', ${JSON.stringify(d.refresh_token || '')});
    }
    return true;
  })()`);

  const ROUTES = [
    ['/sheets', 'sheettpl'],
    ['/papers', 'paper'],
    ['/questions/mark-knowledge', 'kmark'],
  ];

  for (const [route, tag] of ROUTES) {
    await send('Page.navigate', { url: `${APP}${route}` });
    await sleep(4200);

    const info = await ev(`(() => {
      const q = (s) => Array.from(document.querySelectorAll(s));
      return {
        route: location.pathname,
        placeholders: q('input').map(i => i.placeholder).filter(Boolean).slice(0, 8),
        rows: q('.el-table__row').length,
        emptyEl: q('.el-empty').length,
        zfEmpty: q('.zf-empty').length,
        emptyText: (q('.el-table__empty-text')[0] || {}).innerText || '',
        head: document.body.innerText.slice(0, 120).replace(/\\n/g, ' | '),
      };
    })()`);
    console.log(tag, JSON.stringify(info));
    await shot(`01-${tag}-default.png`);

    // 强制空态：往第一个搜索框输入一个不可能命中的词
    const typed = await ev(`(async () => {
      const inp = Array.from(document.querySelectorAll('input'))
        .find(i => i.placeholder && /搜索|关键字|题目|试卷|答题卡/.test(i.placeholder));
      if (!inp) return 'no-input';
      inp.focus();
      const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
      setter.call(inp, 'zzz不存在zzz');
      inp.dispatchEvent(new Event('input', { bubbles: true }));
      inp.dispatchEvent(new Event('change', { bubbles: true }));
      inp.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
      inp.dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', bubbles: true }));
      return 'typed';
    })()`);
    await sleep(2200);

    const after = await ev(`(() => {
      const q = (s) => Array.from(document.querySelectorAll(s));
      const node = q('.zf-empty')[0] || q('.el-empty')[0] || null;
      const tbl = q('.el-table')[0];
      if (tbl) { tbl.scrollIntoView({ block: 'center' }); }
      return {
        zfEmpty: q('.zf-empty').length,
        elEmpty: q('.el-empty').length,
        rows: q('.el-table__row').length,
        text: node ? node.innerText.replace(/\\n/g, ' / ') : '',
        cls: node ? node.className : '',
        hasBtn: node ? !!node.querySelector('button') : false,
      };
    })()`);
    console.log(tag + '-after', typed, JSON.stringify(after));
    await sleep(400);
    await shot(`02-${tag}-empty.png`);
  }

  console.log('DONE');
  process.exit(0);
}

main().catch((e) => {
  console.error('FAILED:', e.message);
  process.exit(1);
});
