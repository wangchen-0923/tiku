const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * 批次3 · 作业与班级 真实界面验收（2026-11-22）
 */
const fs = require('node:fs');
const path = require('node:path');
const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/assignment_class_redesign');
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const js = (v) => JSON.stringify(v);
class Client {
  constructor(ws) {
    this.ws = ws; this.seq = 0; this.pending = new Map();
    ws.onmessage = (e) => {
      const m = JSON.parse(e.data);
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
  await sleep(2300);
}
async function waitFor(c, expr, desc, ms = 25000) {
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
  await ev(c, `(() => { const b=[...document.querySelectorAll('button')].find(x=>x.textContent.trim().includes('登录')); b&&b.click(); return true })()`);
  await sleep(2400);
  ok(Boolean(await ev(c, "localStorage.getItem('zf.access_token')")), '登录成功');

  // ── 作业列表 ──
  await goto(c, '/assignments');
  await waitFor(c, 'document.querySelectorAll(".list-table .el-table__row").length > 0', '作业列表到达');
  const list = await ev(c, `(() => ({
    rows: document.querySelectorAll('.list-table .el-table__row').length,
    head: document.body.innerText.includes('全部作业'),
    actions: ['批改','学情'].every(t => document.body.innerText.includes(t)),
    noSub: !document.querySelector('.page-sub'),
  }))()`);
  ok(list.rows > 0, `作业行渲染（${list.rows} 行）`);
  ok(list.head, '列表头「全部作业 + 共 N 次」在位');
  ok(list.actions, '操作列有批改 / 学情入口');
  ok(list.noSub, '页头重复计数副标题已移除');
  await shot(c, '01-作业列表.png');

  // ── 作业详情 ──
  await goto(c, '/assignments/3357');
  await waitFor(c, '!!document.querySelector(".page-title")', '作业详情打开');
  await waitFor(c, '!document.querySelector(".el-loading-mask")', '详情数据加载完成');
  await sleep(1000);
  await shot(c, '02-作业详情.png');

  // ── 知识体系 ──
  await goto(c, '/knowledge');
  await waitFor(c, 'document.body.innerText.includes("知识")', '知识体系打开');
  await sleep(1800);
  const kp = await ev(c, `(() => ({
    health: document.body.innerText.includes('健康度'),
    tree: document.querySelectorAll('.el-tree-node').length,
    cover: document.body.innerText.includes('覆盖'),
  }))()`);
  ok(kp.tree > 0, `知识树渲染（${kp.tree} 个节点）`);
  await shot(c, '03-知识体系.png');

  // ── 班级 ──
  await goto(c, '/classrooms');
  await waitFor(c, 'document.body.innerText.includes("班级")', '班级页打开');
  await sleep(1600);
  const cl = await ev(c, `(() => ({
    rows: document.querySelectorAll('.el-table__row').length,
    text: document.body.innerText.slice(0, 200),
  }))()`);
  await shot(c, '04-班级.png');

  console.log('\n截图完成，目录：', OUT);
  process.exit(0);
}
main().catch((e) => { console.error('[FAIL]', e.message); process.exit(1); });
