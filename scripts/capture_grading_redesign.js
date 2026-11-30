const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * 批改与学情改版 · 真实界面验收（2026-11-22）
 */
const fs = require('node:fs');
const path = require('node:path');
const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/grading_redesign');
const AID = 3357;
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
  await sleep(2200);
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

  // ── 批改工作台 ──
  await goto(c, `/assignments/${AID}/grading`);
  await waitFor(c, 'document.body.innerText.includes("批改 ·")', '批改页打开');
  await waitFor(c, '!document.querySelector(".el-loading-mask")', '批改数据加载完成');
  await sleep(900);
  const gw = await ev(c, `(() => ({
    rows: document.querySelectorAll('.el-table__row').length,
    chips: document.querySelectorAll('.gw-chip').length,
    noLongText: !document.body.innerText.includes('已交卷的学生可以单独点'),
    detail: document.body.innerText.includes('评分明细'),
    emptyProgress: [...document.querySelectorAll('.zf-card__title')].some(t => t.innerText.includes('批改进度')),
  }))()`);
  ok(gw.rows > 0, `名单与明细表渲染（${gw.rows} 行）`);
  ok(gw.chips >= 2, `名单状态条渲染（${gw.chips} 个 chip）`);
  ok(gw.noLongText, '名单上方的功能说明段已删除');
  ok(gw.detail, '评分明细区在位');
  ok(!gw.emptyProgress, '0/0 的批改进度空卡片不再渲染');
  await shot(c, '01-批改工作台.png');

  // 逐题明细弹窗
  const opened = await ev(c, `(() => {
    const b = [...document.querySelectorAll('button')]
      .find(x => x.textContent.trim() === '查看详情' && !x.disabled);
    if (!b) return false; b.click(); return true;
  })()`);
  ok(opened, '打开学生逐题明细');
  await waitFor(c, '!!document.querySelector(".grading-detail-dialog")', '明细弹窗出现');
  await sleep(1600);
  await shot(c, '02-学生逐题明细.png');
  await c.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
  await c.send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
  await sleep(800);

  // ── 学情总览 ──
  await goto(c, `/assignments/${AID}/analytics`);
  await waitFor(c, 'document.body.innerText.includes("试卷分析")', '学情页打开');
  await waitFor(c, '!document.querySelector(".el-loading-mask")', '学情数据加载完成');
  await sleep(900);
  const an = await ev(c, `(() => {
    const titles = [...document.querySelectorAll('.zf-card__title')].map(e => e.innerText.trim());
    return { titles };
  })()`);
  const has = (k) => an.titles.some((t) => t.includes(k));
  ok(has('试卷分析'), '试卷分析卡在位');
  ok(has('分数分布') && has('热力图') && has('学情摘要'), '分数分布 / 热力图 / 学情摘要三块在位');
  await shot(c, '03-学情总览.png');

  // ── 题目分析 ──
  const clicked = await ev(c, `(() => {
    const b=[...document.querySelectorAll('.el-radio-button__inner, .el-radio-button')].find(x=>x.textContent.includes('题目分析'));
    if(!b) return false; b.click(); return true;
  })()`);
  ok(clicked, '切到「题目分析」');
  await sleep(1200);
  const items = await ev(c, `(() => ({
    rows: document.querySelectorAll('.el-table__row').length,
    text: document.body.innerText.includes('得分率'),
  }))()`);
  ok(items.text || items.rows > 0, '题目分析有内容');
  await shot(c, '04-题目分析.png');

  console.log('\n全部断言通过，截图目录：', OUT);
  process.exit(0);
}
main().catch((e) => { console.error('[FAIL]', e.message); process.exit(1); });
