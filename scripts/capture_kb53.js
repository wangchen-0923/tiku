// 知识库第三轮：段动作执行后的真实界面（资料页已生成标记 / 审核页重构候选）
const fs = require('node:fs');
const path = require('node:path');
const { adminPass } = require('./devcreds');
const CDP = 'http://127.0.0.1:9222';
const WEB = 'http://127.0.0.1:5173';
const API = 'http://127.0.0.1:8001';
const OUT = 'D:/tiku/artifacts/kb53_screens';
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
    const r = await send('Runtime.evaluate', {
      expression: expr, returnByValue: true, awaitPromise: true,
    });
    if (r?.exceptionDetails) console.log('EVAL-ERR', JSON.stringify(r.exceptionDetails).slice(0, 160));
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

  // ★ 顺序：先注入登录态并 reload，再进目标页。
  //   反过来会先被路由守卫踢回概览页，reload 之后仍停在概览
  //   （第一次跑就栽在这里，截到的是工作台）。
  await send('Page.navigate', { url: WEB + '/' });
  await sleep(1000);
  await evalJs(`(() => {
    localStorage.setItem('zf.access_token', ${JSON.stringify(toks.access)});
    localStorage.setItem('zf.refresh_token', ${JSON.stringify(toks.refresh)});
  })()`);
  await send('Page.reload', { ignoreCache: true });
  await sleep(2500);
  await send('Page.navigate', { url: WEB + '/knowledge/sources' });
  await sleep(2500);

  // ★ 课程下拉默认选 courses[0]，那门课不一定有资料（实测为空列表）。
  //   显式选「机械基础」，脚本改过的段 96/97 在那门课的资料里。
  await waitFor(`document.querySelectorAll('.course__pick option').length > 0`, 20000, 'courses');
  const switched = await evalJs(`(() => {
    const sel = document.querySelector('.course__pick');
    if (!sel) return false;
    const opt = [...sel.options].find((o) => o.textContent.includes('机械基础'));
    if (!opt) return false;
    sel.value = opt.value;
    sel.dispatchEvent(new Event('change', { bubbles: true }));
    return true;
  })()`);
  console.log('switched course:', switched);
  await sleep(1500);
  await waitFor(`document.querySelectorAll('.doc').length > 0`, 25000, 'docs');
  const picked = await evalJs(`(() => {
    const doc = [...document.querySelectorAll('.doc')]
      .find((d) => d.innerText.includes('机械基础'));
    if (doc) doc.click();
    return !!doc;
  })()`);
  console.log('picked 机械基础:', picked);
  await waitFor(`document.querySelectorAll('.seg').length > 10`, 30000, 'segments');
  await sleep(1200);

  // 先截一张顶部（指标 + 按动作生成按钮），再滚到段 9 截标记
  await evalJs(`document.querySelector('.segs')?.scrollTo({ top: 0 })`);
  await sleep(600);
  await shot('00-sources-top');

  // 滚到段 9（强度定义），把「已生成」标记带进视口
  const located = await evalJs(`(() => {
    const seg = [...document.querySelectorAll('.seg')]
      .find((x) => x.innerText.includes('强度的定义') || x.innerText.includes('第 9') || x.querySelector('.seg__no')?.innerText === '9');
    if (!seg) return false;
    seg.scrollIntoView({ block: 'center' });
    return true;
  })()`);
  console.log('seg 9 located:', located);
  await sleep(700);
  const info = await evalJs(`(() => ({
    segs: document.querySelectorAll('.seg').length,
    tags: [...document.querySelectorAll('.tag.done')].map((x) => x.innerText).slice(0, 4),
    btn: document.querySelector('.panel__head .el-button--primary')?.innerText || '',
    metrics: [...document.querySelectorAll('.metric b')].map((x) => x.innerText),
  }))()`);
  console.log('SOURCES', JSON.stringify(info));
  await shot('01-sources-applied');

  // 审核页：重构候选
  await send('Page.navigate', { url: WEB + '/knowledge/reviews' });
  await sleep(3000);
  await waitFor(`document.querySelectorAll('.rv__item, .list__item, li').length > 0`, 20000, 'reviews');
  await sleep(1200);
  const rvInfo = await evalJs(`(() => ({
    text: (document.body.innerText || '').slice(0, 400).replace(/\\n+/g, ' | '),
    items: document.querySelectorAll('[class*=item]').length,
  }))()`);
  console.log('REVIEWS', JSON.stringify(rvInfo).slice(0, 500));
  await shot('02-reviews-rewrite');

  console.log('DONE', OUT);
  ws.close();
}

main().catch((e) => { console.error(e); process.exit(1); });
