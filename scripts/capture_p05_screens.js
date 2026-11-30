const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * P0.5 真实界面截图：① 封闭小方框设计器预览 ② 精确题块 AI 转录。
 * Edge CDP 真实登录/点击，不构造假界面。
 */
const fs = require('node:fs');
const path = require('node:path');

const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/p05_screens');
const TEMPLATE_ID = 972;
const ASSIGN_ID = 3277;
const STUDENT_NO = '25251405';

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const js = (v) => JSON.stringify(v);

class Client {
  constructor(ws) {
    this.ws = ws; this.seq = 0; this.pending = new Map();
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
  close() { this.ws.close(); }
}
async function connect() {
  const targets = await (await fetch(`${CDP}/json/list`)).json();
  const page = targets.find((t) => t.type === 'page');
  if (!page) throw new Error('没有可用页面 target');
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
  const c = new Client(ws);
  await c.send('Page.enable'); await c.send('Runtime.enable');
  return c;
}
async function evaluate(c, expression) {
  const r = await c.send('Runtime.evaluate', {
    expression, returnByValue: true, awaitPromise: true,
  });
  if (r.exceptionDetails) {
    throw new Error(r.exceptionDetails.text + ' :: ' +
      JSON.stringify(r.exceptionDetails.exception?.description || ''));
  }
  return r.result.value;
}
async function goto(c, route, waitText) {
  await c.send('Page.navigate', { url: BASE + route });
  for (let i = 0; i < 80; i++) {
    try { if (await evaluate(c, 'document.readyState') === 'complete') break; } catch (_) {}
    await sleep(150);
  }
  if (waitText) {
    const deadline = Date.now() + 20000;
    while (Date.now() < deadline) {
      if (await evaluate(c, `document.body && document.body.innerText.includes(${js(waitText)})`)) break;
      await sleep(200);
    }
  }
  await sleep(1200);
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
      .find((e) => e.textContent.trim().includes(${js(text)}) && !e.disabled);
    if (!el) return false; el.click(); return true;
  })()`);
  if (!ok) throw new Error(`找不到可点击元素：${text}`);
}
async function shot(c, name, settleMs = 1200) {
  if (settleMs) await sleep(settleMs);
  const r = await c.send('Page.captureScreenshot', {
    format: 'png', fromSurface: true, captureBeyondViewport: false,
  });
  fs.writeFileSync(path.join(OUT, name), Buffer.from(r.data, 'base64'));
  console.log('[SHOT]', name);
}

async function login(c) {
  await goto(c, '/login');
  await evaluate(c, `(() => { localStorage.clear(); sessionStorage.clear(); return true; })()`);
  await goto(c, '/login', '用户名');
  const placeholders = await evaluate(c,
    `[...document.querySelectorAll('input')].map(e => e.getAttribute('placeholder'))`);
  const userPh = placeholders.find((p) => p && (p.includes('用户名') || p.includes('账号')));
  const passPh = placeholders.find((p) => p && p.includes('密码'));
  await setPlaceholder(c, userPh, 'admin');
  await setPlaceholder(c, passPh, DEV_ADMIN_PASS);
  await clickText(c, '登录');
  await sleep(2200);
}

async function captureBox(c) {
  await goto(c, `/sheets/${TEMPLATE_ID}/edit`, '页面设置');
  const ready = await evaluate(c, `(() => {
    const t = document.body.innerText || '';
    return t.includes('填空') && t.includes('预览');
  })()`);
  console.log('[INFO] 设计器就绪:', ready);
  // 右侧预览用 .sheet-preview 之类容器；先看有没有虚线框元素
  const boxes = await evaluate(c, `document.querySelectorAll('.blank-box').length`);
  console.log('[INFO] 虚线框元素数:', boxes);
  await shot(c, '01-设计器-封闭小方框预览.png');
  // ★ 开关在「题目区域」tab 里；叶子文本定位 tab 后点开，
  //   否则 scrollIntoView 对隐藏元素无效，截图还是「页面设置」。
  await evaluate(c, `(() => {
    const tab = [...document.querySelectorAll('div,span,a,li')]
      .find(e => e.children.length === 0 && e.textContent.trim() === '题目区域');
    if (tab) { tab.click(); return true; } return false;
  })()`);
  await sleep(900);
  const sw = await evaluate(c, `(() => {
    const labels = [...document.querySelectorAll('*')]
      .filter(e => e.children.length === 0 && e.textContent.trim() === '封闭小方框');
    if (!labels.length) return {found:false};
    labels[0].scrollIntoView({block:'center'});
    const card = labels[0].closest('.item-card') || labels[0].parentElement;
    const input = card?.querySelector('.el-switch');
    return {
      found: true,
      on: !!input && (input.classList.contains('is-checked')
        || !!input.querySelector('.is-checked')),
      text: (card?.innerText||'').slice(0,120).replace(/\\n/g,' | '),
    };
  })()`);
  console.log('[INFO] 方框开关:', JSON.stringify(sw));
  await sleep(700);
  await shot(c, '02-设计器-逐题开关.png', 300);
}

async function cropPageToStudent(c) {
  await goto(c, `/assignments/${ASSIGN_ID}/review`);
  const deadline = Date.now() + 20000;
  let ready = false;
  while (Date.now() < deadline) {
    ready = await evaluate(c, `(() => {
      const t = document.body.innerText || '';
      const spinning = !!document.querySelector('.el-loading-spinner, [class*=is-loading]');
      return /\\d{8}/.test(t) && !spinning;
    })()`);
    if (ready) break;
    await sleep(400);
  }
  console.log('[INFO] 阅卷数据就绪:', ready);
  for (let i = 0; i < 8; i++) {
    const hit = await evaluate(c,
      `(document.body.innerText || '').includes(${js(STUDENT_NO)})`);
    if (hit) break;
    await clickText(c, '上一份');
    await sleep(1200);
  }
  const state = await evaluate(c, `(() => ({
    student: (document.body.innerText || '').includes(${js(STUDENT_NO)}),
    btn: [...document.querySelectorAll('button')]
      .some(e => e.textContent.trim() === 'AI 看卷面'),
  }))()`);
  console.log('[INFO] 卷面转录入口:', JSON.stringify(state));
  return state;
}

async function captureTranscribe(c) {
  const state = await cropPageToStudent(c);
  if (!state.student || !state.btn) {
    console.log('[WARN] 没定位到演示学生或转录按钮');
    return;
  }
  await shot(c, '03-阅卷页-AI看卷面按钮.png', 400);
  await clickText(c, 'AI 看卷面');

  const deadline = Date.now() + 30000;
  let dialog = false;
  while (Date.now() < deadline) {
    dialog = await evaluate(c, `(() => {
      const t = document.body.innerText || '';
      return t.includes('精确题块转录') && t.includes('转录到的手写作答');
    })()`);
    if (dialog) break;
    await sleep(300);
  }
  console.log('[INFO] 转录弹层出现:', dialog);
  const detail = await evaluate(c, `(() => {
    const d = [...document.querySelectorAll('.el-dialog')]
      .find(e => e.innerText.includes('精确题块转录'));
    return d ? d.innerText.slice(0,400).replace(/\\n/g,' | ') : '';
  })()`);
  console.log('[INFO] 弹层内容:', detail);
  await shot(c, '04-卷面转录-结果.png', 800);
}

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const c = await connect();
  await c.send('Emulation.setDeviceMetricsOverride', {
    width: 1600, height: 1000, deviceScaleFactor: 1, mobile: false,
  });
  await login(c);
  await captureBox(c);
  await captureTranscribe(c);
  c.close();
  console.log('\n截图完成：' + OUT);
}
main().catch((e) => { console.error('FAIL', e); process.exit(1); });
