// 知识库整合第二轮：真实界面截图（结构 / 资料 / 掌握度 / 题详情依据卡）
// 复用 capture_kb51.js 的 CDP 骨架，聚焦本轮四张关键图。
const fs = require('node:fs');
const path = require('node:path');
const { adminPass } = require('./devcreds');
const CDP = 'http://127.0.0.1:9222';
const WEB = 'http://127.0.0.1:5173';
const API = 'http://127.0.0.1:8001';
const OUT = 'D:/tiku/artifacts/kb52_screens';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const lr = await fetch(`${API}/api/v1/auth/login/`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: 'admin', password: adminPass }),
  });
  const lj = await lr.json();
  if (!lj?.data?.access_token) throw new Error('登录失败: ' + JSON.stringify(lj).slice(0, 200));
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
    const r = await send('Runtime.evaluate', {
      expression: expr, returnByValue: true, awaitPromise: true,
    });
    if (r?.exceptionDetails) console.log('EVAL-ERR', JSON.stringify(r.exceptionDetails).slice(0, 200));
    return r?.result?.value;
  };
  const shot = async (name) => {
    const r = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
    fs.writeFileSync(path.join(OUT, name + '.png'), Buffer.from(r.data, 'base64'));
    console.log('SHOT', name);
  };
  /** 轮询等待条件成立（固定 sleep 会在没渲染时点按钮，点不到且不报错） */
  const waitFor = async (expr, ms = 15000, label = '') => {
    const t0 = Date.now();
    while (Date.now() - t0 < ms) {
      if (await evalJs(expr)) return true;
      await sleep(400);
    }
    console.log('TIMEOUT', label || expr);
    return false;
  };

  await send('Page.enable');
  await send('Runtime.enable');
  await send('Emulation.setDeviceMetricsOverride', {
    width: 1600, height: 1000, deviceScaleFactor: 1, mobile: false,
  });

  // ── 登录态 ──
  await send('Page.navigate', { url: WEB + '/knowledge' });
  await sleep(1200);
  await evalJs(`(() => {
    localStorage.setItem('zf.access_token', ${JSON.stringify(toks.access)});
    localStorage.setItem('zf.refresh_token', ${JSON.stringify(toks.refresh)});
  })()`);
  await send('Page.reload', { ignoreCache: true });
  await sleep(3000);

  // ── 1 结构页（树 + 卡详情）──
  await waitFor(`!!document.querySelector('.detail__title h2')`, 20000, 'structure');
  await sleep(800);
  await shot('01-structure');

  // ── 2 掌握度页签（任务级聚合）──
  await evalJs(`(() => {
    const b = [...document.querySelectorAll('.detail__tabs button')]
      .find((x) => x.innerText.includes('掌握度'));
    if (b) b.click();
    return !!b;
  })()`);
  await waitFor(`!!document.querySelector('.mtask') || !!document.body.innerText.includes('掌握度')`, 12000, 'mastery');
  await sleep(1500);
  await shot('02-mastery');

  // ── 3 资料页（知识点段 + 动作）──
  await send('Page.navigate', { url: WEB + '/knowledge/sources' });
  await sleep(2500);
  await waitFor(`document.querySelectorAll('.seg').length > 0`, 25000, 'segments');
  await sleep(1000);
  const segInfo = await evalJs(`(() => ({
    segs: document.querySelectorAll('.seg').length,
    docs: document.querySelectorAll('.doc').length,
    hasBlockWord: document.body.innerText.includes('原文块'),
    metrics: [...document.querySelectorAll('.metric b')].map((x) => x.innerText),
  }))()`);
  console.log('SEG', JSON.stringify(segInfo));
  await shot('03-sources');

  // ── 4 题详情「依据卡」区 ──
  await send('Page.navigate', { url: WEB + '/questions' });
  await sleep(2500);
  // 题库列表：点第一行打开详情抽屉
  const opened = await evalJs(`(() => {
    const row = document.querySelector('.el-table__row') ||
                document.querySelector('tbody tr');
    if (!row) return false;
    row.click();
    return true;
  })()`);
  console.log('row clicked:', opened);
  await sleep(2500);
  const hasDrawer = await evalJs(`!!document.querySelector('.qd__sec')`);
  console.log('drawer:', hasDrawer);
  if (hasDrawer) {
    await evalJs(`(() => {
      const el = [...document.querySelectorAll('h4.qd__h')]
        .find((x) => x.innerText.startsWith('依据卡'));
      if (el) el.scrollIntoView({ block: 'center' });
      return !!el;
    })()`);
    await sleep(800);
    await shot('04-question-cards');
  } else {
    console.log('SKIP 04：题库页没打开详情（列表结构可能不同）');
  }

  console.log('DONE', OUT);
  ws.close();
}

main().catch((e) => { console.error(e); process.exit(1); });
