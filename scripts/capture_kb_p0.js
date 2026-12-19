// P0 真实界面验收：资料页（段动作 + 已生成标记 + pending_actionable）与审核页（NEW/REWRITE）。
// 前置：pnpm dev 5173 / backend 8001 / Edge --remote-debugging-port=9222。
const fs = require('node:fs');
const path = require('node:path');
const { adminPass } = require('./devcreds');
const CDP = 'http://127.0.0.1:9222';
const WEB = 'http://127.0.0.1:5173';
const API = 'http://127.0.0.1:8001';
const OUT = 'D:/tiku/artifacts/p0_segment_actions/screens';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const lr = await fetch(`${API}/api/v1/auth/login/`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: 'admin', password: adminPass }),
  });
  const lj = await lr.json();
  if (!lj?.data?.access_token) throw new Error('登录失败');
  const toks = { access: lj.data.access_token, refresh: lj.data.refresh_token || '' };
  const targets = await (await fetch(`${CDP}/json/list`)).json();
  let page = targets.find((t) => t.type === 'page' && t.url.includes('5173'));
  if (!page) page = await (await fetch(`${CDP}/json/new?about:blank`, { method: 'PUT' })).json();
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((r) => (ws.onopen = r));
  let seq = 0; const pending = new Map();
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if (m.id && pending.has(m.id)) { pending.get(m.id)(m.result); pending.delete(m.id); }
  };
  const send = (method, params = {}) => new Promise((res) => {
    const id = ++seq; pending.set(id, res); ws.send(JSON.stringify({ id, method, params }));
  });
  const evalJs = async (expr) => {
    const r = await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
    if (r?.exceptionDetails) console.log('EVAL-ERR', JSON.stringify(r.exceptionDetails).slice(0, 240));
    return r?.result?.value;
  };
  const shot = async (name) => {
    const r = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
    fs.writeFileSync(path.join(OUT, name + '.png'), Buffer.from(r.data, 'base64'));
    console.log('SHOT', name);
  };
  const waitFor = async (expr, ms = 20000, label = '') => {
    const t0 = Date.now();
    while (Date.now() - t0 < ms) {
      if (await evalJs(expr)) return true;
      await sleep(350);
    }
    console.log('TIMEOUT', label || expr);
    return false;
  };
  await send('Page.enable');
  await send('Runtime.enable');
  await send('Network.enable');
  await send('Network.setCacheDisabled', { cacheDisabled: true });
  await send('Emulation.setDeviceMetricsOverride', {
    width: 1600, height: 1000, deviceScaleFactor: 1, mobile: false,
  });
  await send('Page.navigate', { url: WEB + '/' });
  await sleep(1200);
  await evalJs(`(() => {
    localStorage.setItem('zf.access_token', ${JSON.stringify(toks.access)});
    localStorage.setItem('zf.refresh_token', ${JSON.stringify(toks.refresh)});
  })()`);
  await send('Page.reload', { ignoreCache: true });
  await sleep(2200);
  await send('Page.navigate', { url: WEB + '/knowledge/sources' });
  await sleep(2200);
  await waitFor(`document.querySelectorAll('.course__pick option').length > 0`, 20000, 'courses');
  await evalJs(`(() => {
    const sel = document.querySelector('.course__pick');
    if (!sel) return false;
    const opt = [...sel.options].find((o) => o.textContent.includes('机械基础'));
    if (!opt) return false;
    sel.value = opt.value; sel.dispatchEvent(new Event('change', { bubbles: true }));
    return true;
  })()`);
  await sleep(1800);
  await waitFor(`document.querySelectorAll('.doc').length > 0`, 20000, 'docs');
  await evalJs(`(() => {
    const doc = [...document.querySelectorAll('.doc')].find((d) => d.innerText.includes('机械基础'));
    if (doc) doc.click();
    return !!doc;
  })()`);
  await waitFor(`document.querySelectorAll('.seg').length > 15`, 30000, 'segments');
  await sleep(1000);
  const topInfo = await evalJs(`(() => ({
    title: document.querySelector('.panel.main h2')?.innerText || '',
    metrics: [...document.querySelectorAll('.metric')].map((m) => m.innerText.replace(/\\n/g, ':')),
    btn: document.querySelector('.panel.main .panel__head .el-button--primary')?.innerText || '',
    btnDisabled: !!document.querySelector('.panel.main .panel__head .el-button--primary')?.disabled,
    segs: document.querySelectorAll('.seg').length,
    doneTags: [...document.querySelectorAll('.tag.done')].map((x) => x.innerText),
  }))()`);
  console.log('SOURCES_TOP', JSON.stringify(topInfo));
  await shot('01-sources-top-after-task1');

  // 第 1 段（NEW → 草稿卡）与第 9 段（UPDATE → 重构候选）的已生成标记。
  await evalJs(`(() => {
    const s = [...document.querySelectorAll('.seg')].find((x) => x.querySelector('.seg__no')?.innerText.trim() === '1');
    if (s) s.scrollIntoView({ block: 'center' });
    return !!s;
  })()`);
  await sleep(500);
  await shot('02-sources-new-draft-marker');
  await evalJs(`(() => {
    const s = [...document.querySelectorAll('.seg')].find((x) => x.querySelector('.seg__no')?.innerText.trim() === '9');
    if (s) s.scrollIntoView({ block: 'center' });
    return !!s;
  })()`);
  await sleep(500);
  await shot('03-sources-update-rewrite-marker');

  // 审核页：默认待审核，含 NEW 草稿与 REWRITE 候选。
  await send('Page.navigate', { url: WEB + '/knowledge/reviews' });
  await sleep(2200);
  await waitFor(`document.querySelectorAll('.qrow').length > 0`, 20000, 'reviews');
  await sleep(800);
  const rv = await evalJs(`(() => ({
    text: (document.body.innerText || '').slice(0, 900).replace(/\\n+/g, ' | '),
    rows: [...document.querySelectorAll('.qrow')].slice(0, 20).map((x) => x.innerText.replace(/\\n+/g, ' | ')),
    detail: (document.querySelector('.detail__head')?.innerText || '').replace(/\\n+/g, ' | '),
    span: (document.querySelector('.spanbox')?.innerText || '').replace(/\\n+/g, ' | '),
  }))()`);
  console.log('REVIEWS', JSON.stringify(rv));
  await shot('04-reviews-pending');
  // 若当前选中的不是重构图，点第一张重构图并截。
  const clickedRewrite = await evalJs(`(() => {
    const row = [...document.querySelectorAll('.qrow')].find((x) => x.innerText.includes('重构'));
    if (row) row.click();
    return !!row;
  })()`);
  console.log('clickedRewrite', clickedRewrite);
  if (clickedRewrite) {
    await sleep(700);
    const rw = await evalJs(`(() => ({
      detail: (document.querySelector('.detail__head')?.innerText || '').replace(/\\n+/g, ' | '),
      span: (document.querySelector('.spanbox')?.innerText || '').replace(/\\n+/g, ' | '),
      actionBtn: (document.querySelector('.actions .el-button--primary')?.innerText || ''),
    }))()`);
    console.log('REWRITE_DETAIL', JSON.stringify(rw));
    await shot('05-reviews-rewrite-detail');
  }
  // 新建草稿详情
  const clickedNew = await evalJs(`(() => {
    const row = [...document.querySelectorAll('.qrow')].find((x) => x.innerText.includes('新卡'));
    if (row) row.click();
    return !!row;
  })()`);
  console.log('clickedNew', clickedNew);
  if (clickedNew) {
    await sleep(700);
    const nw = await evalJs(`(() => ({
      detail: (document.querySelector('.detail__head')?.innerText || '').replace(/\\n+/g, ' | '),
      span: (document.querySelector('.spanbox')?.innerText || '').replace(/\\n+/g, ' | '),
      actionBtn: (document.querySelector('.actions .el-button--primary')?.innerText || ''),
    }))()`);
    console.log('NEW_DETAIL', JSON.stringify(nw));
    await shot('06-reviews-new-detail');
  }
  console.log('DONE', OUT);
  ws.close();
}
main().catch((e) => { console.error(e); process.exit(1); });
