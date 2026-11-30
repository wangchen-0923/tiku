const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * 测试1020副本（作业3277）新裁剪方案验收截图。
 * Edge CDP 真实登录 → 进阅卷页 → 逐题看切图 / 看整体 → 截图。
 */
const fs = require('node:fs');
const path = require('node:path');

const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/clone_1020_new_crops/screens');
const ASSIGN_ID = 3277;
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
  const page = targets.find((t) => t.type === 'page') || targets[0];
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
  await sleep(1500);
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
  await sleep(1200);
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

  // 登录（教师 admin）
  await goto(c, '/login');
  await evaluate(c, `(() => { localStorage.clear(); sessionStorage.clear(); return true; })()`);
  await goto(c, '/login', '用户名');
  const ph = await evaluate(c,
    `[...document.querySelectorAll('input')].map(e => e.getAttribute('placeholder'))`);
  const userPh = ph.find((p) => p && (p.includes('用户名') || p.includes('账号')));
  const passPh = ph.find((p) => p && p.includes('密码'));
  await setPlaceholder(c, userPh, 'admin');
  await setPlaceholder(c, passPh, DEV_ADMIN_PASS);
  await clickText(c, '登录');
  await sleep(2000);
  console.log('[INFO] logged in');

  // 进副本作业阅卷页
  await goto(c, `/assignments/${ASSIGN_ID}/review`, '评分');
  const info = await evaluate(c, `(() => {
    const t = document.body.innerText;
    return {
      hasOverall: t.includes('看整体'), hasWrongHint: t.includes('看整页'),
      title: (document.querySelector('h1,h2,.el-page-header__title')||{}).innerText || '',
      bodyLen: t.length,
    };
  })()`);
  console.log('[INFO] review page:', JSON.stringify(info));
  await shot(c, '01-副本作业阅卷页.png');

  // 点「看整体」验证整题兜底按钮
  try {
    await clickText(c, '看整体');
    await sleep(1200);
    const hasRect = await evaluate(c, `!!document.querySelector('.page-view__rect')`);
    console.log('[INFO] 看整体高亮矩形:', hasRect);
    await shot(c, '02-看整体-整题兜底.png');
    // 滚到高亮区域再拍一次
    await evaluate(c, `(() => {
      const el = document.querySelector('.page-view__rect');
      if (el) el.scrollIntoView({block:'center'});
      return true;
    })()`);
    await sleep(800);
    await shot(c, '03-看整体-高亮定位.png');
  } catch (e) {
    console.log('[WARN] 看整体:', e.message);
  }

  // 触发切图接口拿到真实切图 URL（接口层验证 + 页面截图）
  const cropInfo = await evaluate(c, `fetch('/api/v1/grading/assignments/${ASSIGN_ID}/review/items/4504/students/?filter=all&page=1&page_size=200&ensure_crops=1',{headers:{'Authorization':'Bearer '+localStorage.getItem('zf.access_token')}}).then(r=>r.json()).then(d=>({count:(d.items||d.results||[]).length, first:(d.items||d.results||[])[0]}))`);
  console.log('[INFO] crop rows:', JSON.stringify(cropInfo).slice(0, 500));

  console.log('\n截图完成：' + OUT);
}
main().catch((e) => { console.error('FAIL', e); process.exit(1); });
