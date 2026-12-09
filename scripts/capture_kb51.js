// 知识库重构后的真实界面截图（结构 / 审核 / 资料）
const fs = require('node:fs');
const path = require('node:path');
const { adminPass } = require('./devcreds');
const CDP = 'http://127.0.0.1:9222';
const WEB = 'http://127.0.0.1:5173';
const API = 'http://127.0.0.1:8001';
const OUT = 'D:/tiku/artifacts/kb51_screens';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const lr = await fetch(`${API}/api/v1/auth/login/`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: 'admin', password: adminPass }),
  });
  const lj = await lr.json();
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
    return r?.result?.value;
  };
  const shot = async (name) => {
    const r = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
    fs.writeFileSync(path.join(OUT, name + '.png'), Buffer.from(r.data, 'base64'));
    console.log('SHOT', name);
  };

  await send('Page.enable');
  await send('Runtime.enable');
  await send('Emulation.setDeviceMetricsOverride', { width: 1600, height: 1000, deviceScaleFactor: 1, mobile: false });

  // 登录态
  await send('Page.navigate', { url: WEB + '/knowledge' });
  await sleep(1200);
  await evalJs(`(() => {
    localStorage.setItem('zf.access_token', ${JSON.stringify(toks.access)});
    localStorage.setItem('zf.refresh_token', ${JSON.stringify(toks.refresh)});
  })()`);
  await send('Page.reload', { ignoreCache: true });
  await sleep(3500);

  // 选一张**有出处**的卡（默认第一张可能没有出处）
  await evalJs(`(() => {
    const hit = [...document.querySelectorAll('.row.lv4')]
      .find((x) => x.innerText.includes('物理性能的构成'));
    if (hit) hit.click();
    return !!hit;
  })()`);
  await sleep(1500);

  const info = await evalJs(`(() => ({
    path: location.pathname,
    title: document.title,
    rows: document.querySelectorAll('.row').length,
    hasDetail: !!document.querySelector('.detail__title h2'),
    head: (document.querySelector('.detail__title h2')?.innerText || ''),
    err: (document.querySelector('.el-message--error')?.innerText || ''),
  }))()`);
  console.log('STRUCTURE', JSON.stringify(info));
  await shot('01-structure');

  // 切到「出处」页签，看区间与摘录
  await evalJs(`(() => {
    const b = [...document.querySelectorAll('.dtab')].find((x) => x.innerText.includes('出处'));
    if (b) b.click(); return !!b;
  })()`);
  await sleep(700);
  const spanInfo = await evalJs(`(() => ({
    spans: document.querySelectorAll('.span').length,
    quote: (document.querySelector('.span blockquote')?.innerText || '').slice(0, 40),
    state: (document.querySelector('.span .tag')?.innerText || ''),
  }))()`);
  console.log('SPANS', JSON.stringify(spanInfo));
  await shot('02-spans');

  // 掌握度页签
  await evalJs(`(() => {
    const b = [...document.querySelectorAll('.dtab')].find((x) => x.innerText.includes('掌握度'));
    if (b) b.click(); return !!b;
  })()`);
  await sleep(500);
  await shot('05-mastery');

  // 审核页：先确保有一条真实候选（模型生成），截图后驳回清理
  try {
    const cr = await fetch(`${API}/api/v1/knowledge/entries/2886/rewrites/`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${toks.access}` },
      body: JSON.stringify({ force: true }),
    }).then((r) => r.json());
    console.log('CANDIDATE', JSON.stringify(cr?.data ?? cr).slice(0, 120));
  } catch (e) { console.log('CANDIDATE_SKIP', String(e).slice(0, 60)); }
  await send('Page.navigate', { url: WEB + '/knowledge/reviews' });
  await sleep(2800);
  const rv = await evalJs(`(() => ({
    rows: document.querySelectorAll('.qrow').length,
    title: (document.querySelector('.detail__title h2')?.innerText || ''),
    hasAccept: !!document.querySelector('.actions .el-button--primary'),
    stale: !!document.querySelector('.tag.bad'),
  }))()`);
  console.log('REVIEWS', JSON.stringify(rv));
  await shot('03-reviews');

  // 验收后清队列：驳回这条真实候选（不改卡、留原因），避免污染待审列表
  try {
    const rv2 = await fetch(`${API}/api/v1/knowledge/reviews/?kind=rewrite`, {
      headers: { Authorization: `Bearer ${toks.access}` },
    }).then((r) => r.json());
    for (const it of rv2?.data?.items ?? []) {
      await fetch(`${API}/api/v1/knowledge/entries/${it.entry_id}/rewrites/${it.id}/reject/`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${toks.access}` },
        body: JSON.stringify({ reason: '验收清理：不采纳，保留原卡' }),
      });
      console.log('REJECTED', it.id);
    }
  } catch (e) { console.log('CLEANUP_SKIP', String(e).slice(0, 80)); }

  // 资料页（沿用旧页，确认入口还在）
  await send('Page.navigate', { url: WEB + '/knowledge/sources' });
  await sleep(2600);
  const src = await evalJs(`(() => ({
    path: location.pathname,
    docs: document.querySelectorAll('.kb-layout .el-table__row, .kb-layout .docrow').length,
    body: (document.body.innerText || '').includes('资料'),
  }))()`);
  console.log('SOURCES', JSON.stringify(src));
  await shot('04-sources');

  ws.close();
}
main().catch((e) => { console.error('FAIL', e); process.exit(1); });
