// 待匹配知识卡验收截图：入库不挂点 → 列表可见 → 建议 → 手动挂点 → 解除待匹配。
// 依赖脚本外造的一张演示卡（标题以「演示：待匹配的配合制」开头），拍完由脚本外清理。
const fs = require('node:fs');
const path = require('node:path');
const { adminPass: DEV_ADMIN_PASS } = require('./devcreds');

const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const WEB = process.env.WEB || 'http://127.0.0.1:5173';
const API = process.env.API || 'http://127.0.0.1:8001';
const OUT = process.env.OUT || path.resolve('D:/tiku/artifacts/pending_match');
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

  await send('Page.navigate', { url: WEB + '/knowledge/base' });
  await sleep(3200);
  await waitFor(`!!document.querySelector('.kb-panel__filter .el-select')`);

  // 选课程「零件测量」
  await evalJs(`(() => {
    const sel = document.querySelector('.kb-panel__filter .el-select');
    (sel.querySelector('.el-select__wrapper') || sel).click(); return true;
  })()`);
  await sleep(700);
  await evalJs(`(() => {
    const hit = [...document.querySelectorAll('.el-select-dropdown__item')]
      .filter((i) => i.offsetParent !== null)
      .find((i) => i.innerText.includes('零件测量'));
    if (hit) hit.click();
    return !!hit;
  })()`);
  await sleep(2000);

  // ① 头部出现「待匹配知识卡 N」
  const badge = await evalJs(`({
    text: [...document.querySelectorAll('.kb-page__actions button')]
      .map((b) => b.innerText.trim()).find((t) => t.includes('待匹配')) || '',
  })`);
  console.log('BADGE', JSON.stringify(badge));
  await shot('01-pending-badge');

  // ② 打开待匹配抽屉
  await evalJs(`(() => {
    const b = [...document.querySelectorAll('.kb-page__actions button')]
      .find((x) => x.innerText.includes('待匹配'));
    if (b) b.click();
    return !!b;
  })()`);
  await waitFor(`!!document.querySelector('.kb-unmatched__item')`, 20000);
  await sleep(800);
  const drawer = await evalJs(`({
    items: document.querySelectorAll('.kb-unmatched__item').length,
    text: (document.querySelector('.kb-unmatched')?.innerText || '').replace(/\\n/g, ' | ').slice(0, 300),
  })`);
  console.log('DRAWER', JSON.stringify(drawer));
  await shot('02-pending-drawer');

  // ③ 点建议 → 确认框
  await evalJs(`(() => {
    const btn = [...document.querySelectorAll('.kb-unmatched__sug button')]
      .find((b) => b.innerText.includes('ISO') || b.innerText.includes('配合'));
    if (btn) btn.click();
    return !!btn;
  })()`);
  await sleep(700);
  const confirmText = await evalJs(`(document.querySelector('.el-message-box__message')?.innerText || '').replace(/\\n/g, ' ')`);
  console.log('CONFIRM', JSON.stringify(confirmText));
  await shot('03-match-confirm');

  // ④ 确认挂上
  await evalJs(`(() => {
    const btns = [...document.querySelectorAll('.el-message-box__btns button')];
    const b = btns.find((x) => x.innerText.trim() === '挂上');
    if (b) b.click();
    return !!b;
  })()`);
  await sleep(1800);
  const after = await evalJs(`({
    badge: [...document.querySelectorAll('.kb-page__actions button')]
      .map((b) => b.innerText.trim()).find((t) => t.includes('待匹配')) || '（已无待匹配）',
    msg: (document.querySelector('.el-message')?.innerText || '').replace(/\\n/g, ' '),
  })`);
  console.log('AFTER', JSON.stringify(after));
  await shot('04-after-match');

  // 关抽屉
  await evalJs(`(() => {
    const b = [...document.querySelectorAll('.el-drawer__close-btn')][0];
    if (b) b.click(); return !!b;
  })()`);
  await sleep(500);

  fs.writeFileSync(path.join(OUT, 'stats.json'), JSON.stringify({
    badge, drawer, confirmText, after,
  }, null, 2), 'utf-8');
  console.log('DONE');
  ws.close();
}

main().catch((e) => { console.error('FAIL', e); process.exit(1); });
