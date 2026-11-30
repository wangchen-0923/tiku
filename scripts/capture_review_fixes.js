const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * 主观题阅卷四项修复的真实界面截图验收（2026-11-20）。
 * 用 Edge CDP 真实登录 + 操作，不引入新依赖。
 */
const fs = require('node:fs');
const path = require('node:path');

const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/review_fix_screens');
const ASSIGN_ID = 428; // 测试1020：有真实切图 + 已批样本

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
}
async function connect() {
  const targets = await (await fetch(`${CDP}/json/list`)).json();
  const page = targets.find((t) => t.type === 'page');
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
    const deadline = Date.now() + 15000;
    while (Date.now() < deadline) {
      if (await evaluate(c, `document.body && document.body.innerText.includes(${js(waitText)})`)) break;
      await sleep(200);
    }
  }
  await sleep(1800);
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
    if (!el) return false; el.click(); return true;
  })()`);
  if (!ok) throw new Error(`找不到可点击元素：${text}`);
  await sleep(900);
}
async function shot(c, name) {
  await sleep(1400); // 等淡入动画结束，避免拍到发白画面
  const r = await c.send('Page.captureScreenshot', {
    format: 'png', fromSurface: true, captureBeyondViewport: false,
  });
  fs.writeFileSync(path.join(OUT, name), Buffer.from(r.data, 'base64'));
  console.log('[SHOT]', name);
}

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const c = await connect();
  await c.send('Emulation.setDeviceMetricsOverride', {
    width: 1440, height: 900, deviceScaleFactor: 1, mobile: false,
  });

  // 清登录态 → 登录
  await goto(c, '/login');
  await evaluate(c, `(() => { localStorage.clear(); sessionStorage.clear(); return true; })()`);
  await goto(c, '/login', '用户名');

  const loginPlaceholders = await evaluate(c,
    `[...document.querySelectorAll('input')].map(e => e.getAttribute('placeholder'))`);
  console.log('[INFO] login placeholders:', JSON.stringify(loginPlaceholders));
  const userPh = loginPlaceholders.find((p) => p && (p.includes('用户名') || p.includes('账号')));
  const passPh = loginPlaceholders.find((p) => p && p.includes('密码'));
  await setPlaceholder(c, userPh, 'admin');
  await setPlaceholder(c, passPh, DEV_ADMIN_PASS);
  await clickText(c, '登录');
  await sleep(2000);

  // 进阅卷页
  await goto(c, `/assignments/${ASSIGN_ID}/review`, '评分');
  await shot(c, '01-阅卷页-整体布局.png');

  // 观察右栏是否有错因 chips / 快捷键 footer / 分数框
  const info = await evaluate(c, `(() => {
    const t = document.body.innerText;
    return {
      hasEtags: t.includes('常见错因'),
      hasOverallBtn: t.includes('看整体'),
      hasDigitHint: t.includes('录分'),
      hasOldHint: t.includes('看整页'),
      elTextareas: document.querySelectorAll('textarea').length,
    };
  })()`);
  console.log('[INFO] page info:', JSON.stringify(info));

  // 点「看整体」验证高亮覆盖整题（按钮文案已是「看整体」）
  try {
    await clickText(c, '看整体');
    await sleep(1500);
    const pageView = await evaluate(c, `!!document.querySelector('.page-view')`);
    console.log('[INFO] 看整体→page-view 显示:', pageView);
    await shot(c, '02-看整体-整题高亮.png');
  } catch (e) {
    console.log('[WARN] 看整体按钮未找到:', e.message);
  }

  console.log('\n截图完成：' + OUT);
}
main().catch((e) => { console.error('FAIL', e); process.exit(1); });
