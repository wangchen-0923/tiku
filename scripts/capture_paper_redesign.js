const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * 试卷模块改版 · 真实界面验收（2026-11-22）
 */
const fs = require('node:fs');
const path = require('node:path');
const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/paper_redesign');
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const js = (v) => JSON.stringify(v);

class Client {
  constructor(ws) {
    this.ws = ws; this.seq = 0; this.pending = new Map();
    ws.onmessage = (ev) => {
      const m = JSON.parse(ev.data);
      if (m.id && this.pending.has(m.id)) {
        const p = this.pending.get(m.id); this.pending.delete(m.id);
        m.error ? p.reject(new Error(JSON.stringify(m.error))) : p.resolve(m.result);
      }
    };
  }
  send(method, params = {}) {
    const id = ++this.seq;
    return new Promise((res, rej) => { this.pending.set(id, { resolve: res, reject: rej }); this.ws.send(JSON.stringify({ id, method, params })); });
  }
}
async function connect() {
  for (let i = 0; i < 40; i++) {
    try {
      const t = await (await fetch(`${CDP}/json/list`)).json();
      const page = t.find((x) => x.type === 'page');
      if (page) {
        const ws = new WebSocket(page.webSocketDebuggerUrl);
        await new Promise((r, j) => { ws.onopen = r; ws.onerror = j; });
        const c = new Client(ws); await c.send('Page.enable'); await c.send('Runtime.enable'); return c;
      }
    } catch (_) {}
    await sleep(400);
  }
  throw new Error('CDP 连接失败');
}
async function ev(c, expr) {
  const r = await c.send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.text + ' :: ' + (r.exceptionDetails.exception?.description || ''));
  return r.result.value;
}
async function goto(c, route) {
  await c.send('Page.navigate', { url: BASE + route });
  for (let i = 0; i < 100; i++) { if ((await ev(c, 'document.readyState')) === 'complete') break; await sleep(150); }
  await sleep(2200);
}
async function waitFor(c, expr, desc, ms = 20000) {
  const end = Date.now() + ms;
  while (Date.now() < end) { if (await ev(c, expr)) return; await sleep(250); }
  throw new Error('等待超时：' + desc);
}
function ok(v, m) { if (!v) throw new Error('断言失败：' + m); console.log('[OK]', m); }
async function setPh(c, ph, v) {
  const done = await ev(c, `(() => {
    const el = [...document.querySelectorAll('input,textarea')].find(e => e.getAttribute('placeholder') === ${js(ph)});
    if (!el) return false;
    const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto,'value').set.call(el, ${js(v)});
    el.dispatchEvent(new Event('input',{bubbles:true})); el.dispatchEvent(new Event('change',{bubbles:true}));
    return true;
  })()`);
  if (!done) throw new Error('找不到输入框：' + ph);
  await sleep(250);
}
async function shot(c, name) {
  const r = await c.send('Page.captureScreenshot', { format: 'png', fromSurface: true });
  fs.writeFileSync(path.join(OUT, name), Buffer.from(r.data, 'base64'));
  console.log('[SHOT]', name);
}

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const c = await connect();
  await c.send('Emulation.setDeviceMetricsOverride', { width: 1600, height: 1000, deviceScaleFactor: 1, mobile: false });

  await goto(c, '/');
  await ev(c, "localStorage.removeItem('zf.access_token'); localStorage.removeItem('zf.refresh_token'); true");
  await goto(c, '/login');
  await sleep(700);
  await setPh(c, '请输入用户名', 'admin');
  await setPh(c, '请输入密码', DEV_ADMIN_PASS);
  await ev(c, `(() => { const b=[...document.querySelectorAll('button')].find(x=>x.textContent.trim().includes('登录')); b && b.click(); return true })()`);
  await sleep(2400);
  ok(Boolean(await ev(c, "localStorage.getItem('zf.access_token')")), '登录成功');

  // ── 1. 试卷列表 ──
  await goto(c, '/papers');
  await waitFor(c, 'document.querySelectorAll(".pp-table .el-table__row").length > 0', '试卷列表到达');
  const list = await ev(c, `(() => ({
    rows: document.querySelectorAll('.pp-table .el-table__row').length,
    hasHead: document.body.innerText.includes('全部试卷'),
    ids: document.querySelectorAll('.pp-id').length,
    hasPreview: document.body.innerText.includes('预览'),
    noSub: !document.querySelector('.page-sub'),
  }))()`);
  ok(list.rows > 0, `试卷行渲染（${list.rows} 行）`);
  ok(list.hasHead, '列表头「全部试卷 + 计数」在位');
  ok(list.ids === list.rows, '每行都显示试卷编号');
  ok(list.hasPreview, '操作列有「预览」入口');
  ok(list.noSub, '页头重复的「共 N 份」副标题已移除');
  await shot(c, '01-试卷列表.png');

  // ── 2. 行点击进组卷 ──
  await ev(c, "document.querySelector('.pp-table .el-table__row .pp-title').click(); true");
  await waitFor(c, 'document.querySelector(".page-title")?.innerText.includes("专项卷")', '进入组卷工作台');
  await waitFor(c, '!document.querySelector(".el-loading-mask")', '组卷数据加载完成');
  await sleep(900);
  const compose = await ev(c, `(() => ({
    seed: document.body.innerText.includes('seed'),
    paper: document.body.innerText.includes('当前卷面'),
    checks: document.body.innerText.includes('定稿检查'),
    pool: document.body.innerText.includes('候选池'),
    tip: document.body.textContent.includes('这是组卷取数的唯一入口'),
  }))()`);
  ok(!compose.seed, '组卷页不再显示内部 seed');
  ok(compose.paper && compose.pool, '当前卷面 / 候选池在位');
  ok(!compose.tip, '候选池的解释性 tooltip 文案已移除');
  await shot(c, '02-组卷工作台.png');

  // ── 3. 预览与导出 ──
  const url = await ev(c, 'location.pathname');
  const id = url.split('/').filter(Boolean)[1];
  await goto(c, `/papers/${id}/export`);
  await waitFor(c, 'document.body.innerText.includes("导出 PDF")', '导出页打开');
  await sleep(1500);
  await shot(c, '03-预览与导出.png');

  console.log('\n全部断言通过，截图目录：', OUT);
  process.exit(0);
}
main().catch((e) => { console.error('[FAIL]', e.message); process.exit(1); });
