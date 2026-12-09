// 原文整理/重建后的知识库界面截图（只读）。
const fs = require('node:fs');
const path = require('node:path');
const { adminPass } = require('./devcreds');
const CDP = 'http://127.0.0.1:9222';
const WEB = 'http://127.0.0.1:5173';
const API = 'http://127.0.0.1:8001';
const OUT = 'D:/tiku/artifacts/normalize_screens';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const js = (v) => JSON.stringify(v);

async function login() {
  const r = await fetch(`${API}/api/v1/auth/login/`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: 'admin', password: adminPass }),
  });
  const j = await r.json();
  return { access: j.data.access_token, refresh: j.data.refresh_token || '' };
}

async function main() {
  const toks = await login();
  fs.mkdirSync(OUT, { recursive: true });
  const targets = await (await fetch(`${CDP}/json/list`)).json();
  let page = targets.find((t) => t.type === 'page' && t.url.includes('5173'))
    || await (await fetch(`${CDP}/json/new?about:blank`, { method: 'PUT' })).json();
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
  const evalJs = async (expr) => {
    const r = await send('Runtime.evaluate', {
      expression: expr, returnByValue: true, awaitPromise: true,
    });
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.text);
    return r.result && r.result.value;
  };
  const shot = async (name) => {
    const r = await send('Page.captureScreenshot', { format: 'png' });
    fs.writeFileSync(path.join(OUT, name + '.png'), Buffer.from(r.data, 'base64'));
    console.log('SHOT', name);
  };
  await send('Page.enable'); await send('Runtime.enable');
  await send('Emulation.setDeviceMetricsOverride', {
    width: 1600, height: 1000, deviceScaleFactor: 1, mobile: false,
  });
  await send('Page.navigate', { url: WEB + '/' }); await sleep(1600);
  await send('Runtime.evaluate', {
    expression: `localStorage.setItem('zf.access_token', ${js(toks.access)});
                 localStorage.setItem('zf.refresh_token', ${js(toks.refresh)});`,
  });
  await send('Page.reload', { ignoreCache: true }); await sleep(2200);
  await send('Page.navigate', { url: WEB + '/knowledge/base' }); await sleep(3200);

  // 选课程「机械基础」
  await evalJs(`(() => {
    const sel = [...document.querySelectorAll('.el-select')]
      .find((s) => /机械基础|选择课程|零件测量/.test(s.innerText));
    if (!sel) return false;
    (sel.querySelector('.el-select__wrapper') || sel).click();
    return true;
  })()`);
  await sleep(600);
  await evalJs(`(() => {
    const hit = [...document.querySelectorAll('.el-select-dropdown__item')]
      .filter((i) => i.offsetParent !== null)
      .find((i) => i.innerText.includes('机械基础'));
    if (hit) hit.click();
    return !!hit;
  })()`);
  await sleep(2200);
  await shot('01-library-list');

  // 打开「机械基础（教材·归一版）」
  //  ★ 用真实鼠标事件点单元格中心：Element Plus 的 @row-click 在无头环境下
  //    对 element.click() 不总触发（实测点了没选中，详情区仍是占位文案）。
  const box = await evalJs(`(() => {
    const cell = [...document.querySelectorAll('.el-table__cell .cell')]
      .find((n) => (n.innerText || '').includes('机械基础（教材·归一版）'));
    if (!cell) return null;
    const r = cell.getBoundingClientRect();
    return { x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2) };
  })()`);
  console.log('BOX', JSON.stringify(box));
  if (box) {
    for (const type of ['mousePressed', 'mouseReleased']) {
      await send('Input.dispatchMouseEvent', {
        type, x: box.x, y: box.y, button: 'left', clickCount: 1,
      });
    }
  }
  await sleep(2600);
  const info = await evalJs(`(() => ({
    text: (document.body.innerText || '').replace(/\\n/g, ' | ').slice(0, 500),
    blocks: document.querySelectorAll('[class*=block], .kb__block').length,
  }))()`);
  console.log('INFO', JSON.stringify(info));
  await shot('02-document-blocks');

  fs.writeFileSync(path.join(OUT, 'stats.json'),
    JSON.stringify({ info }, null, 2), 'utf-8');
  console.log('DONE');
  ws.close();
}
main().catch((e) => { console.error('FAIL', e); process.exit(1); });
