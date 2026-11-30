const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * 题库二级页改版 · 真实界面验收（难度打标 / 知识点补标 / 图库）
 */
const fs = require('node:fs');
const path = require('node:path');

const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/question_level2_redesign');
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
  await sleep(2200);
}
async function waitFor(c, expression, desc, timeoutMs = 20000) {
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
  await c.send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 1000, deviceScaleFactor: 1, mobile: false });

  // 登录
  await goto(c, '/');
  await evaluate(c, "localStorage.removeItem('zf.access_token'); localStorage.removeItem('zf.refresh_token'); true");
  await goto(c, '/login');
  await sleep(700);
  await setPlaceholder(c, '请输入用户名', 'admin');
  await setPlaceholder(c, '请输入密码', DEV_ADMIN_PASS);
  await clickText(c, 'button', '登录');
  await sleep(2400);
  assert(Boolean(await evaluate(c, "localStorage.getItem('zf.access_token')")), '登录成功');

  // ── 1. 难度打标 ──
  await goto(c, '/questions/mark-difficulty');
  await waitFor(c, 'document.body.innerText.includes("难度打标")', '打标页打开');
  await sleep(1200);
  const mark = await evaluate(c, `(() => ({
    dots: document.querySelectorAll('.mk__dot').length,
    keys: document.body.innerText.includes('快捷键'),
    pick: document.querySelectorAll('.mk__pick .el-button').length,
  }))()`);
  assert(mark.dots === 5, `五档难度按钮各带一个色阶点（${mark.dots} 个）`);
  assert(mark.pick === 5, '五个难度按钮都在');
  assert(mark.keys, '快捷键提示保留（功能性信息）');
  await shot(c, '01-难度打标.png');

  // ── 2. 知识点补标 ──
  await goto(c, '/questions/mark-knowledge');
  await waitFor(c, 'document.body.innerText.includes("知识点批量补标")', '补标页打开');
  await waitFor(
    c,
    `document.querySelectorAll('.kp__qid').length > 0
      && !document.querySelector('.el-loading-mask')`,
    '候选表数据到达',
  );
  await sleep(600);
  const kp = await evaluate(c, `(() => ({
    stats: document.querySelectorAll('.kp__stat').length,
    hasCand: !!(document.querySelector('.kp__cand-meta')?.innerText || '').match(/候选\\s*\\d+\\s*道$/m),
    text: document.body.innerText,
  }))()`);
  assert(kp.stats === 3, '顶部三个统计数字存在');
  assert(!kp.text.includes('跨任务挂点会被后端拒绝'), '候选条不再带解释性括注');
  await shot(c, '02-知识点补标.png');

  // ── 3. 图库 ──
  await goto(c, '/figures');
  await waitFor(c, 'document.body.innerText.includes("图库")', '图库打开');
  await sleep(1600);
  const fig = await evaluate(c, `(() => ({
    hasSub: document.body.innerText.includes('配图统一在这里管理'),
    title: document.querySelector('h1')?.innerText.trim() || '',
    tabs: [...document.querySelectorAll('.el-tabs__item')].map(e => e.innerText.trim()),
  }))()`);
  assert(!fig.hasSub, '图库说明性副标题已删除');
  assert(fig.title === '图库', '页面标题为「图库」');
  assert(fig.tabs.includes('底图') && fig.tabs.includes('图族'), '底图 / 图族双 Tab 保留');
  await shot(c, '03-图库-底图.png');
  await clickText(c, '.el-tabs__item', '图族');
  await sleep(1200);
  await shot(c, '04-图库-图族.png');

  console.log('\n全部断言通过，截图目录：', OUT);
  process.exit(0);
}
main().catch((e) => { console.error('[FAIL]', e.message); process.exit(1); });
