const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * 填空判等（P0-1）真实界面截图验收（2026-11-20）。
 * Edge CDP 真实登录 + 操作：造数 → 进阅卷页 → 定位存疑填空 → 点 AI 判等 → 截图结果。
 * 不引入新依赖，复用 capture_review_fixes.js 的 CDP 客户端模式。
 */
const fs = require('node:fs');
const path = require('node:path');

const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/fill_equiv_screens');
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
  close() { this.ws.close(); }
}
async function connect() {
  const targets = await (await fetch(`${CDP}/json/list`)).json();
  const page = targets.find((t) => t.type === 'page');
  if (!page) throw new Error('没有可用的页面 target（Edge 是否以 --remote-debugging-port=9222 启动？）');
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
  await sleep(1000);
}
async function shot(c, name, settleMs = 1400) {
  if (settleMs) await sleep(settleMs);
  const r = await c.send('Page.captureScreenshot', {
    format: 'png', fromSurface: true, captureBeyondViewport: false,
  });
  fs.writeFileSync(path.join(OUT, name), Buffer.from(r.data, 'base64'));
  console.log('[SHOT]', name);
}
/** 立即点击，不额外 sleep——判等消息只停 3 秒，1 秒的固有延迟会吃掉窗口。 */
async function clickNow(c, text, selector = 'button') {
  const ok = await evaluate(c, `(() => {
    const el = [...document.querySelectorAll(${js(selector)})]
      .find((e) => e.textContent.trim().includes(${js(text)}) && !e.disabled);
    if (!el) return false; el.click(); return true;
  })()`);
  if (!ok) throw new Error(`找不到可点击元素：${text}`);
}
/**
 * 点击前装一个只读的 MutationObserver：把 ElMessage 的真实文本留一份在
 * window.__zfMsgs 里。这是被动观察页面真实 DOM，不伪造任何提示，
 * 只是防止 3 秒后提示自动消失导致截图证据丢失。
 */
async function installMsgRecorder(c) {
  await evaluate(c, `(() => {
    window.__zfMsgs = [];
    if (window.__zfMsgObserver) window.__zfMsgObserver.disconnect();
    window.__zfMsgObserver = new MutationObserver((records) => {
      for (const rec of records) {
        for (const node of rec.addedNodes) {
          if (node.nodeType !== 1) continue;
          const el = node.matches?.('.el-message')
            ? node : node.querySelector?.('.el-message');
          if (el) window.__zfMsgs.push({
            text: (el.innerText || '').trim(),
            at: Date.now(),
          });
        }
      }
    });
    window.__zfMsgObserver.observe(document.body, {
      childList: true, subtree: true,
    });
    return true;
  })()`);
}

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const c = await connect();
  await c.send('Emulation.setDeviceMetricsOverride', {
    width: 1440, height: 900, deviceScaleFactor: 1, mobile: false,
  });

  // 清登录态 → 教师登录
  await goto(c, '/login');
  await evaluate(c, `(() => { localStorage.clear(); sessionStorage.clear(); return true; })()`);
  await goto(c, '/login', '用户名');
  const placeholders = await evaluate(c,
    `[...document.querySelectorAll('input')].map(e => e.getAttribute('placeholder'))`);
  console.log('[INFO] login placeholders:', JSON.stringify(placeholders));
  const userPh = placeholders.find((p) => p && (p.includes('用户名') || p.includes('账号')));
  const passPh = placeholders.find((p) => p && p.includes('密码'));
  await setPlaceholder(c, userPh, 'admin');
  await setPlaceholder(c, passPh, DEV_ADMIN_PASS);
  await clickText(c, '登录');
  await sleep(2000);

  // 进阅卷页（默认第31题填空题 + 首位学生陈佑磊=造数对象）
  await goto(c, `/assignments/${ASSIGN_ID}/review`);
  // ★ 等真实数据加载完：轮询到「学生学号」出现且 loading 转圈消失，
  //   不能只等「评分」标题（那是静态面板名，数据没到也会显示）。
  const deadline = Date.now() + 20000;
  let ready = false;
  while (Date.now() < deadline) {
    ready = await evaluate(c, `(() => {
      const t = document.body.innerText || '';
      const hasStu = /\\d{8}/.test(t);
      const spinning = !!document.querySelector('.el-loading-spinner, [class*=is-loading]');
      return hasStu && !spinning;
    })()`);
    if (ready) break;
    await sleep(400);
  }
  console.log('[INFO] 数据就绪:', ready);
  await sleep(600);
  await shot(c, '01-阅卷页-进入.png');

  // ★ 阅卷页默认跳到第一个「未批」学生，而造数对象是「已批但存疑」的学生。
  //   往前翻，直到右栏出现判等按钮（最多 8 份，避免无限翻页）。
  let equivBtn = { found: false };
  for (let i = 0; i < 8; i++) {
    equivBtn = await evaluate(c, `(() => {
      const btn = [...document.querySelectorAll('button')]
        .find(e => e.textContent.trim() === 'AI 判等' && !e.disabled);
      return btn ? { found: true, text: btn.textContent.trim() } : { found: false };
    })()`);
    if (equivBtn.found) break;
    await clickText(c, '上一份');
    await sleep(1200);
  }
  const topText = await evaluate(c, `(document.body.innerText || '').slice(0,180).replace(/\\n/g,' | ')`);
  console.log('[INFO] 页面顶部:', topText);
  console.log('[INFO] 判等按钮:', JSON.stringify(equivBtn));

  if (equivBtn.found) {
    await shot(c, '03-AI判等按钮-存疑状态.png');
    // 点击判等（真实调用 DeepSeek）
    try {
      await installMsgRecorder(c);
      await clickNow(c, 'AI 判等');

      // ★ 前端已改成「刷新完再弹提示」，所以等三者同时成立：
      //   提示出现 + 无 loading + 判等按钮消失（is_correct 已定，本行确实重取过）。
      //   提示只停 3 秒，命中后立刻 0 延迟截图。
      const deadline2 = Date.now() + 30000;
      let ready = false;
      while (Date.now() < deadline2) {
        ready = await evaluate(c, `(() => {
          const t = document.body.innerText || '';
          const spinning = !!document.querySelector('.el-loading-spinner, [class*=is-loading]');
          const btn = [...document.querySelectorAll('button')]
            .some(e => e.textContent.trim() === 'AI 判等');
          return (window.__zfMsgs || []).length > 0 && !spinning && !btn
            && /25251405/.test(t);
        })()`);
        if (ready) break;
        await sleep(100);
      }
      const msgs = await evaluate(c, `JSON.stringify(window.__zfMsgs || [])`);
      console.log('[INFO] 捕获提示:', msgs);
      console.log('[INFO] 提示+刷新完成:', ready);
      if (ready) await shot(c, '04-判等结果.png', 0); // 0 延迟，保住 3 秒窗口

      // 提示消失后再补一张：证明分数不是提示动画的一部分，刷新后仍在。
      const mdeadline = Date.now() + 8000;
      while (Date.now() < mdeadline) {
        const gone = await evaluate(c,
          `!document.querySelector('.el-message')`);
        if (gone) break;
        await sleep(200);
      }
      await shot(c, '05-判等后-分数状态.png');
      const after = await evaluate(c, `(() => ({
        sameStudent: (document.body.innerText || '').includes('25251405'),
        hasChanged: (document.body.innerText || '').includes('判等价'),
        hasReview: (document.body.innerText || '').includes('拿不准'),
        scoreText: (document.querySelector('.score') || {}).innerText?.slice(0,80) || '',
      }))()`);
      console.log('[INFO] 判等后:', JSON.stringify(after));
    } catch (e) {
      console.log('[WARN] 判等点击失败:', e.message);
    }
  } else {
    console.log('[WARN] 未找到判等按钮——可能没定位到存疑学生，需检查造数/定位');
  }

  c.close();
  console.log('\n截图完成：' + OUT);
}
main().catch((e) => { console.error('FAIL', e); process.exit(1); });
