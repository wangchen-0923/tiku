/**
 * 第八批界面核验 · 真实浏览器截图。
 *
 * ★ 不引入新依赖：Node 22 内置 fetch / WebSocket，走 Edge CDP。
 * ★ 每个镜头都对应一条要验的判据（文件名里写清），拍完由人/模型目视质检。
 */
const { adminPass: DEV_ADMIN_PASS } = require('./devcreds');
const fs = require('node:fs');
const path = require('node:path');

const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/frontend-deep-optimization/batch8');
const DEMO = JSON.parse(fs.readFileSync('D:/tiku/.cache/batch8_demo.json', 'utf8'));

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const js = (v) => JSON.stringify(v);

class Client {
  constructor(ws) {
    this.ws = ws;
    this.seq = 0;
    this.pending = new Map();
    ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(JSON.stringify(msg.error)));
        else resolve(msg.result);
      }
    };
  }
  send(method, params = {}) {
    const id = ++this.seq;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }
}

async function connect() {
  const targets = await (await fetch(`${CDP}/json/list`)).json();
  const page = targets.find((t) => t.type === 'page');
  if (!page) throw new Error('没有可连接的浏览器页面');
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
  const c = new Client(ws);
  await c.send('Page.enable');
  await c.send('Runtime.enable');
  return c;
}

async function evaluate(c, expression) {
  const r = await c.send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
  if (r.exceptionDetails) {
    throw new Error(r.exceptionDetails.text + ' :: ' + JSON.stringify(r.exceptionDetails.exception?.description || ''));
  }
  return r.result.value;
}

async function waitReady(c) {
  for (let i = 0; i < 80; i++) {
    try { if (await evaluate(c, 'document.readyState') === 'complete') return; } catch (_) {}
    await sleep(150);
  }
  throw new Error('页面加载超时');
}

async function waitForText(c, text, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const ok = await evaluate(c, `document.body && document.body.innerText.includes(${js(text)})`);
    if (ok) return;
    await sleep(200);
  }
  throw new Error(`等待文本失败：${text}`);
}

async function goto(c, route, waitText) {
  await c.send('Page.navigate', { url: BASE + route });
  await waitReady(c);
  if (waitText) await waitForText(c, waitText);
  await sleep(2000);
}

async function setPlaceholder(c, placeholder, value) {
  const ok = await evaluate(c, `(() => {
    const el = [...document.querySelectorAll('input,textarea')]
      .find((e) => e.getAttribute('placeholder') === ${js(placeholder)});
    if (!el) return false;
    const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, ${js(value)});
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
    return true;
  })()`);
  if (!ok) throw new Error(`找不到输入框：${placeholder}`);
  await sleep(200);
}

async function clickText(c, text, selector = 'button') {
  const ok = await evaluate(c, `(() => {
    const el = [...document.querySelectorAll(${js(selector)})]
      .find((e) => e.textContent.trim().includes(${js(text)}));
    if (!el) return false;
    el.click();
    return true;
  })()`);
  if (!ok) throw new Error(`找不到可点击元素：${text}`);
  await sleep(800);
}

async function setViewport(c, width, height) {
  await c.send('Emulation.setDeviceMetricsOverride', {
    width, height, deviceScaleFactor: 1, mobile: false,
  });
  await sleep(400);
}

async function shot(c, name) {
  const r = await c.send('Page.captureScreenshot', { format: 'png', fromSurface: true, captureBeyondViewport: false });
  fs.writeFileSync(path.join(OUT, name), Buffer.from(r.data, 'base64'));
  console.log('[SHOT]', name);
}

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const c = await connect();
  await setViewport(c, 1440, 900);

  // ── 登录 ──
  await goto(c, '/');
  await evaluate(c, "localStorage.removeItem('zf.access_token'); localStorage.removeItem('zf.refresh_token'); true");
  await goto(c, '/login');
  await sleep(800);
  await setPlaceholder(c, '请输入用户名', 'admin');
  await setPlaceholder(c, '请输入密码', DEV_ADMIN_PASS);
  await clickText(c, '登录');
  await sleep(2500);
  const token = await evaluate(c, "localStorage.getItem('zf.access_token') || ''");
  if (!token) throw new Error('登录未获得令牌');

  // ── ① 侧栏：矮屏下「设置」不再压住账号区 ──
  await goto(c, '/tasks', '任务');
  await setViewport(c, 1440, 620);
  await sleep(800);
  await shot(c, '01-侧栏-矮屏620-设置与账号区不重叠.png');
  await setViewport(c, 1440, 900);
  await sleep(500);
  await shot(c, '02-侧栏-常规900.png');

  // ── ② 任务中心：默认只看需要处理 ──
  await shot(c, '03-任务中心-默认需要处理.png');
  await clickText(c, '已完成');
  await sleep(1200);
  await shot(c, '04-任务中心-已完成.png');
  await clickText(c, '全部');
  await sleep(1200);
  await shot(c, '05-任务中心-全部.png');

  // ── ③ 导入题库首页 ──
  await goto(c, '/import', '导入题库');
  await shot(c, '06-导入题库-首页.png');

  // ── ④ 答题卡设计器：预览吃满高度 ──
  await goto(c, `/sheets/${DEMO.sheet_id}/edit`, '预览');
  await sleep(1500);
  await shot(c, '07-答题卡设计器-预览首屏.png');
  await evaluate(c, 'window.scrollTo(0, 700); true');
  await sleep(900);
  await shot(c, '08-答题卡设计器-滚动后预览仍粘顶.png');

  // ── ⑤ 作业详情「收卷 · 去处理」→ 该班该作业的收交登记 ──
  await goto(c, `/assignments/${DEMO.assignment_id}`, '去处理');
  await shot(c, '09-作业详情-时间线.png');
  await clickText(c, '去处理');
  await sleep(2500);
  const url = await evaluate(c, 'location.href');
  console.log('[URL]', url);
  await shot(c, '10-去处理-落在收交登记层.png');
  const hasCollect = await evaluate(c, "document.body.innerText.includes('退出收交')");
  console.log('[CHECK] 收交层已展开 =', hasCollect);

  console.log('done');
}

main().catch((e) => { console.error('FAILED', e.message); process.exit(1); });
