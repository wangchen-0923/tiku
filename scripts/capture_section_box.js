const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * 「看整体」裁到大题区域的真实界面验收截图（2026-11-20）。
 * 目标：点「看整体」后显示的是整道大题答题区（如填空题 seq31~40 全范围），
 *       而不是整张答题卡 + 小红框。用 DOM 断言 + 截图双重确认。
 */
const fs = require('node:fs');
const path = require('node:path');

const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/section_box_screens');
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
  for (let i = 0; i < 90; i++) {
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
  await sleep(1200);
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

  // 登录教师
  await goto(c, '/login');
  await evaluate(c, `(() => { localStorage.clear(); sessionStorage.clear(); return true; })()`);
  await goto(c, '/login', '用户名');
  const ph = await evaluate(c, `[...document.querySelectorAll('input')].map(e => e.getAttribute('placeholder'))`);
  const userPh = ph.find((p) => p && (p.includes('用户名') || p.includes('账号')));
  const passPh = ph.find((p) => p && p.includes('密码'));
  await setPlaceholder(c, userPh, 'admin');
  await setPlaceholder(c, passPh, DEV_ADMIN_PASS);
  await clickText(c, '登录');
  await sleep(2200);
  console.log('[INFO] logged in');

  // 进副本作业阅卷页（第一道主观题即 seq31 填空题）
  await goto(c, `/assignments/${ASSIGN_ID}/review`, '看整体');
  const page0 = await evaluate(c, `(() => {
    const t = document.body.innerText;
    return { hasOverall: t.includes('看整体'),
             sectionTitleShown: t.includes('填空题'), bodyLen: t.length };
  })()`);
  console.log('[INFO] review page:', JSON.stringify(page0));
  await shot(c, '01-阅卷页-单题切图.png');

  // 点「看整体」——轮询断言，等 .section-view 真正渲染（按钮在数据加载完前就在）
  await clickText(c, '看整体');
  let boxReady = false;
  for (let i = 0; i < 30; i++) {
    boxReady = await evaluate(c, `!!document.querySelector('.section-view')`);
    if (boxReady) break;
    // 偶发首次点击落在 loading 态，重试一次
    if (i === 8) { try { await clickText(c, '看整体'); } catch (_) {} }
    await sleep(400);
  }
  console.log('[INFO] section-view ready:', boxReady);
  await sleep(1200);
  const secState = await evaluate(c, `(() => {
    const box = document.querySelector('.section-view');
    const img = box && box.querySelector('img');
    const cur = box && box.querySelector('.section-view__current');
    const hint = document.body.innerText.match(/当前显示整道大题[^\\n]*/);
    if (!box) return { box: false };
    const br = box.getBoundingClientRect();
    return {
      box: true,
      boxW: Math.round(br.width), boxH: Math.round(br.height),
      aspect: (br.width / br.height).toFixed(2),
      imgWidthStyle: img && img.style.width,
      imgLeftStyle: img && img.style.left,
      imgTopStyle: img && img.style.top,
      hasCurrentHighlight: !!cur,
      hint: hint ? hint[0] : '',
      fullText: document.body.innerText.includes('三、填空题'),
    };
  })()`);
  console.log('[INFO] section-view state:', JSON.stringify(secState));
  await shot(c, '02-看整体-大题区域裁切.png');

  // 断言：模板大题框 166×30.9 → 纵横比≈5.37、imgWidth=210/166≈126.5%、
  // imgLeft=-22/166≈-13.25%。全宽来自模板框（旧切图框是137mm/left-22.6%）。
  const aspect = parseFloat(secState.aspect);
  const imgW = parseFloat(secState.imgWidthStyle);
  const imgLeft = parseFloat(secState.imgLeftStyle);
  const ok = secState.box
    && Math.abs(imgW - 126.5) < 2          // 页宽/模板框宽 = 210/166
    && Math.abs(imgLeft + 13.25) < 1       // -x/w = -22/166
    && aspect > 4.9 && aspect < 5.7;        // 166/30.9≈5.37，越界学生略矮
  console.log('[INFO] 期望 imgWidth≈126.5% left≈-13.25% aspect≈5.37');
  console.log(ok ? '[PASS] 看整体已按模板大题外框裁切（全宽166mm，边缘不切）'
                 : '[FAIL] 大题外框不匹配: ' + JSON.stringify(secState));
  await c.ws.close();
  if (!ok) process.exit(2);
  console.log('\n截图完成：' + OUT);
}
main().catch((e) => { console.error('FAIL', e); process.exit(1); });
