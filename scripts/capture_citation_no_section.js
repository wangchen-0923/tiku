// 引用契约（去掉 section）真机截图：题目依据区 + 知识卡「版本与引用」。
// 依赖一条**临时**引用（ref#136，脚本外已建、脚本外清理），只读页面不改数据。
const fs = require('node:fs');
const path = require('node:path');
const { adminPass: DEV_ADMIN_PASS } = require('./devcreds');

const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const WEB = process.env.WEB || 'http://127.0.0.1:5173';
const API = process.env.API || 'http://127.0.0.1:8001';
const OUT = process.env.OUT || path.resolve('D:/tiku/artifacts/citation_no_section');
const USER = process.env.USER_NAME || 'admin';
const PASS = process.env.PASS || DEV_ADMIN_PASS;
const QID = 22018;
const NODE_NAME = 'ISO 配合制与两种基准制';
const ENTRY_TITLE = '配合制的定义';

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
    if (r.exceptionDetails) {
      throw new Error(String(r.exceptionDetails.exception?.description || r.exceptionDetails.text));
    }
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
      await sleep(300);
    }
    throw new Error('waitFor 超时：' + expr);
  };

  // ① 题目详情：依据区（引文 + 版本，无「段」）
  await send('Page.navigate', { url: `${WEB}/questions?open=${QID}` });
  await sleep(3200);
  await waitFor(`!!document.querySelector('.qd__evidence')`, 30000);
  await sleep(900);
  const ev = await evalJs(`({
    items: document.querySelectorAll('.qd__evidence .qd__evitem, .qd__evidence [class*=evitem]').length,
    text: (document.querySelector('.qd__evidence')?.innerText || '').replace(/\\n/g, ' | ').slice(0, 300),
  })`);
  console.log('EVIDENCE', JSON.stringify(ev));
  await shot('01-question-evidence');

  // ② 知识卡「版本与引用」
  await send('Page.navigate', { url: WEB + '/knowledge/manage' });
  await sleep(3200);
  await evalJs(`(() => {
    const sel = [...document.querySelectorAll('.el-select')]
      .find((s) => s.innerText.includes('机械基础') || s.innerText.includes('零件测量'));
    if (!sel) return false;
    (sel.querySelector('.el-select__wrapper') || sel).click();
    return true;
  })()`);
  await sleep(700);
  await evalJs(`(() => {
    const hit = [...document.querySelectorAll('.el-select-dropdown__item')]
      .filter((i) => i.offsetParent !== null)
      .find((i) => i.innerText.includes('零件测量'));
    if (hit) hit.click();
    return !!hit;
  })()`);
  await sleep(2200);
  const nodeSel = `[...document.querySelectorAll('.el-tree-node__content')]
    .filter((n) => n.innerText.includes('知识点') && n.innerText.includes(${js(NODE_NAME)}))[0]`;
  await waitFor(`!!(${nodeSel})`, 30000);
  await evalJs(`(${nodeSel}).click()`);
  await waitFor(`document.querySelectorAll('.ke__row').length > 0`, 30000);
  await sleep(600);
  // 找到标题含「配合制的定义」那一行的「版本与引用」
  const opened = await evalJs(`(() => {
    const row = [...document.querySelectorAll('.ke__row')]
      .find((r) => r.innerText.includes(${js(ENTRY_TITLE)}));
    if (!row) return false;
    const b = [...row.querySelectorAll('.ke__ops button')]
      .find((x) => x.innerText.includes('版本与引用'));
    if (!b) return false;
    b.click();
    return true;
  })()`);
  if (!opened) throw new Error('没找到目标知识卡的「版本与引用」');
  await waitFor(`!!document.querySelector('.ke__trace .ke__vrow')`, 30000);
  await sleep(900);
  const refs = await evalJs(`({
    text: (document.querySelector('.ke__trace')?.innerText || '').replace(/\\n/g, ' | ').slice(0, 320),
    hasSectionLabel: /定义|分类|原理|解释|应用|细节要点/.test(
      document.querySelector('.ke__trace')?.innerText || ''),
  })`);
  console.log('REFS', JSON.stringify(refs));
  await shot('02-entry-references');

  fs.writeFileSync(path.join(OUT, 'stats.json'), JSON.stringify({ ev, refs }, null, 2), 'utf-8');
  console.log('DONE');
  ws.close();
}

main().catch((e) => { console.error('FAIL', e); process.exit(1); });
