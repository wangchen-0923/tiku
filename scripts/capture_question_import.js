const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * 导入题库 / 批次详情 / 切题训练 · 真实界面验收（2026-11-22）
 */
const fs = require('node:fs');
const path = require('node:path');

const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/question_import_redesign');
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
      const targets = await (await fetch(`${CDP}/json/list`)).json();
      const page = targets.find((t) => t.type === 'page');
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
async function evaluate(c, expression) {
  const r = await c.send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.text + ' :: ' + (r.exceptionDetails.exception?.description || ''));
  return r.result.value;
}
async function goto(c, route) {
  await c.send('Page.navigate', { url: BASE + route });
  for (let i = 0; i < 100; i++) { if ((await evaluate(c, 'document.readyState')) === 'complete') break; await sleep(150); }
  await sleep(2300);
}
async function waitFor(c, expression, desc, timeoutMs = 25000) {
  const end = Date.now() + timeoutMs;
  while (Date.now() < end) { if (await evaluate(c, expression)) return; await sleep(250); }
  throw new Error('等待超时：' + desc);
}
function assert(v, msg) { if (!v) throw new Error('断言失败：' + msg); console.log('[OK]', msg); }
async function setPlaceholder(c, placeholder, value) {
  const ok = await evaluate(c, `(() => {
    const el = [...document.querySelectorAll('input,textarea')].find((e) => e.getAttribute('placeholder') === ${js(placeholder)});
    if (!el) return false;
    const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, ${js(value)});
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
    return true;
  })()`);
  if (!ok) throw new Error('找不到输入框：' + placeholder);
  await sleep(250);
}
async function clickText(c, selector, text) {
  const ok = await evaluate(c, `(() => {
    const el = [...document.querySelectorAll(${js(selector)})].find((e) => e.textContent.trim().includes(${js(text)}));
    if (!el) return false; el.click(); return true;
  })()`);
  if (!ok) throw new Error(`找不到可点击元素：${selector} / ${text}`);
  await sleep(800);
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
  await evaluate(c, "localStorage.removeItem('zf.access_token'); localStorage.removeItem('zf.refresh_token'); true");
  await goto(c, '/login');
  await sleep(700);
  await setPlaceholder(c, '请输入用户名', 'admin');
  await setPlaceholder(c, '请输入密码', DEV_ADMIN_PASS);
  await clickText(c, 'button', '登录');
  await sleep(2400);
  assert(Boolean(await evaluate(c, "localStorage.getItem('zf.access_token')")), '登录成功');

  // ── 1. 上传页 ──
  await goto(c, '/import');
  await waitFor(c, 'document.body.innerText.includes("上传并切题")', '上传页打开');
  await waitFor(c, 'document.querySelectorAll(".imp__resumego-btn").length > 0', '未完成任务列表到达');
  const landing = await evaluate(c, `(() => ({
    uploadBtn: document.body.innerText.includes('上传并切题'),
    course: document.body.innerText.includes('科目（可多选）'),
    answer: document.body.innerText.includes('答案文件（可选）'),
    rows: document.querySelectorAll('.imp__resumego-btn').length,
  }))()`);
  assert(landing.uploadBtn && landing.course && landing.answer, '上传卡三要素齐全');
  assert(landing.rows > 0, `未完成任务有数据（${landing.rows} 条）`);
  await shot(c, '01-导入题库-上传页.png');

  // ── 2. 批次详情工作台 ──
  await evaluate(c, "document.querySelector('.imp__resumego-btn').click(); true");
  await waitFor(c, 'document.querySelectorAll(".imp__row").length > 0', '批次详情列表到达');
  await sleep(1500);
  const wk = await evaluate(c, `(() => ({
    filters: document.querySelectorAll('.imp__filter').length,
    rows: document.querySelectorAll('.imp__row').length,
    hasPanel: document.body.innerText.includes('配图与素材'),
    hasConfirm: document.body.innerText.includes('确认本题'),
  }))()`);
  assert(wk.filters === 4, '四个筛选 chip 齐全');
  assert(wk.rows > 0, `左侧题目列表有行（${wk.rows}）`);
  assert(wk.hasPanel, '侧栏「配图与素材」在位');
  assert(wk.hasConfirm, '「确认本题」动作在位');
  await shot(c, '02-批次详情-工作台.png');

  // ── 3. 点开第一道选择题（选项行 / 配图面板）──
  const picked = await evaluate(c, `(() => {
    const rows = [...document.querySelectorAll('.imp__row')];
    const target = rows.find(r => /单项选择|多项选择|判断题/.test(r.innerText)) || rows[0];
    if (!target) return false;
    target.click();
    return true;
  })()`);
  assert(picked, '点开一道题');
  await sleep(1800);
  const detail = await evaluate(c, `(() => ({
    optRows: document.querySelectorAll('.imp__opt-row').length,
    stem: !!document.querySelector('.imp__texthost'),
    figs: document.querySelectorAll('.imp__figcard').length,
    dots: document.querySelectorAll('.imp__opt-dot').length,
  }))()`);
  assert(detail.stem, '右侧详情渲染出题干编辑区');
  if (detail.optRows) {
    assert(detail.dots > 0, `选项行带删除红点（${detail.dots} 个）`);
  }
  await shot(c, '03-批次详情-题目详情.png');

  // 侧栏滚到底，拍配图与素材
  await evaluate(c, `(() => {
    const h = [...document.querySelectorAll('h3')].find(x => x.innerText.includes('配图与素材'));
    h?.scrollIntoView({ block: 'center' });
    return true;
  })()`);
  await sleep(700);
  await shot(c, '04-批次详情-配图与素材.png');

  // ── 4. 切题训练 ──
  await goto(c, '/import/training');
  await waitFor(c, 'document.body.innerText.includes("切题训练")', '切题训练页打开');
  await sleep(1600);
  const train = await evaluate(c, `(() => ({
    sample: document.body.innerText.includes('样本') && document.body.innerText.includes('判定'),
    title: document.body.innerText.includes('切题训练'),
    pendCard: !!document.getElementById('pendCard'),
  }))()`);
  assert(train.sample, '样本 / 判定两栏存在');
  assert(train.title, '页面标题为「切题训练」');
  console.log('[--] 待复核区存在：', train.pendCard, '（无记录时按设计隐藏）');
  await shot(c, '05-切题训练.png');

  console.log('\n全部断言通过，截图目录：', OUT);
  process.exit(0);
}
main().catch((e) => { console.error('[FAIL]', e.message); process.exit(1); });
