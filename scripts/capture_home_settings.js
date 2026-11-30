const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * 批次5 · 概览与设置 真实界面验收（2026-11-22）
 */
const fs = require('node:fs');
const path = require('node:path');
const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/home_settings_redesign');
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
  await sleep(2400);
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

  // 1. 概览
  await goto(c, '/');
  await waitFor(c, 'document.body.innerText.includes("待办")', '概览打开');
  await waitFor(c, '!document.querySelector(".el-loading-mask")', '概览数据加载完成');
  await sleep(900);
  const home = await ev(c, `(() => ({
    cards: document.querySelectorAll('.wb__card').length,
    text: document.body.innerText.includes('题库规模') || document.body.innerText.includes('可组卷'),
  }))()`);
  ok(home.cards > 0, `待办卡渲染（${home.cards} 张）`);
  await shot(c, '01-概览.png');

  // 2. 设置
  await goto(c, '/settings');
  await waitFor(c, 'document.body.innerText.includes("设置")', '设置页打开');
  await sleep(1200);
  await shot(c, '02-设置.png');

  // 3. 教师账号
  await goto(c, '/settings/teachers');
  await waitFor(c, 'document.body.innerText.includes("教师账号")', '教师账号打开');
  await waitFor(c, '!document.querySelector(".el-loading-mask")', '账号列表加载完成');
  await sleep(900);
  const t = await ev(c, `(() => ({ rows: document.querySelectorAll('.el-table__row').length }))()`);
  console.log('      教师账号行数：', t.rows);
  await shot(c, '03-教师账号.png');

  // 4. 积分与凭证
  await goto(c, '/billing');
  await waitFor(c, 'document.body.innerText.includes("积分")', '账单页打开');
  await waitFor(c, '!document.querySelector(".el-loading-mask")', '账单数据加载完成');
  await sleep(1200);
  await shot(c, '04-积分与凭证.png');

  // 5. 班级（共用 zf-page-head，回归确认页头未被打散）
  await goto(c, '/classrooms');
  await waitFor(c, 'document.body.innerText.includes("班级")', '班级页打开');
  await sleep(1600);
  await shot(c, '05-班级回归.png');

  // 6. 个人中心
  await goto(c, '/profile');
  await waitFor(c, 'document.body.innerText.includes("个人")', '个人中心打开');
  await sleep(1200);
  await shot(c, '06-个人中心回归.png');

  console.log('\n截图完成，目录：', OUT);
  process.exit(0);
}
main().catch((e) => { console.error('[FAIL]', e.message); process.exit(1); });
