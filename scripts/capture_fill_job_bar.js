const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * 填空题「一键后台批改」任务条的真实界面验收（2026-11-21）。
 *
 * 拍四张：
 *   01 可提交态（按钮 + token + 金额）
 *   02 运行中（进度 / 取消 / 剩余时间）
 *   03 取消后（已完成的部分保留）
 *   04 工作台「批改全班」在 pending_auto=0 时不出现
 *
 * ★ 不做假状态：02/03 是真的提交一个任务、真的取消。跑几份就停，
 *   不会把整班 200 份跑完（3277 是演示造数，重批无害）。
 * ★ 每张图右下角有 HUD，把接口返回的数字打在画面上，看的人不必信我。
 */
const fs = require('node:fs');
const path = require('node:path');

const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/fill_job_bar');
const ASSIGN_ID = 3277;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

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
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }
}

async function connect() {
  const targets = await (await fetch(`${CDP}/json/list`)).json();
  const page = targets.find((t) => t.type === 'page');
  if (!page) throw new Error('没有可用的调试页面，请先启动 Edge --remote-debugging-port=9222');
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
  const c = new Client(ws);
  await c.send('Page.enable');
  await c.send('Runtime.enable');
  return c;
}

async function evaluate(c, expression) {
  const r = await c.send('Runtime.evaluate', {
    expression, returnByValue: true, awaitPromise: true,
  });
  if (r.exceptionDetails) {
    throw new Error(r.exceptionDetails.text + ' :: '
      + (r.exceptionDetails.exception?.description || ''));
  }
  return r.result.value;
}

async function waitFor(c, expr, ms = 30000) {
  const t0 = Date.now();
  while (Date.now() - t0 < ms) {
    try { if (await evaluate(c, expr)) return Date.now() - t0; } catch (_) { /* nav */ }
    await sleep(150);
  }
  return -1;
}

async function shot(c, name) {
  await sleep(500);
  const r = await c.send('Page.captureScreenshot', {
    format: 'png', fromSurface: true, captureBeyondViewport: false,
  });
  fs.writeFileSync(path.join(OUT, name), Buffer.from(r.data, 'base64'));
  console.log('  [SHOT]', name);
}

/** 把接口里的数字打在左下角，避免"看图说话"。 */
const installHud = (text) => `(() => {
  let h = document.getElementById('__job_hud');
  if (!h) {
    h = document.createElement('div');
    h.id = '__job_hud';
    h.style.cssText = 'position:fixed;left:12px;bottom:12px;z-index:2147483647;'
      + 'background:rgba(17,24,39,.9);color:#fff;font:12px/1.6 ui-monospace,Consolas,monospace;'
      + 'padding:8px 10px;border-radius:8px;pointer-events:none;white-space:pre;';
    document.body.appendChild(h);
  }
  h.textContent = ${JSON.stringify(text)};
  return true;
})()`;

async function login(c) {
  const hasToken = await evaluate(
    c, `!!Object.keys(localStorage).find(k => k.includes('token'))`);
  if (hasToken) return;
  await c.send('Page.navigate', { url: `${BASE}/login` });
  await waitFor(c, 'document.readyState === "complete"');
  const set = async (ph, v) => evaluate(c, `(() => {
    const el = [...document.querySelectorAll('input')]
      .find(e => e.getAttribute('placeholder') === ${JSON.stringify(ph)});
    if (!el) return false;
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')
      .set.call(el, ${JSON.stringify(v)});
    el.dispatchEvent(new Event('input', { bubbles: true }));
    return true;
  })()`);
  const phs = await evaluate(
    c, '[...document.querySelectorAll("input")].map(e => e.getAttribute("placeholder"))');
  await set(phs.find((p) => p && (p.includes('用户名') || p.includes('账号'))), 'admin');
  await set(phs.find((p) => p && p.includes('密码')), DEV_ADMIN_PASS);
  await evaluate(c, `(() => {
    const b = [...document.querySelectorAll('button')]
      .find(e => e.textContent.trim().includes('登录'));
    if (b) b.click();
    return true;
  })()`);
  await sleep(2500);
}

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const c = await connect();
  await c.send('Emulation.setDeviceMetricsOverride', {
    width: 1440, height: 900, deviceScaleFactor: 1, mobile: false,
  });
  await login(c);

  await c.send('Page.navigate', { url: `${BASE}/assignments/${ASSIGN_ID}/review` });
  const ok = await waitFor(c, 'document.querySelector(".sfb") !== null');
  console.log('  组件出现耗时(ms):', ok);
  await sleep(2200);

  // 把右栏任务条滚进视口
  await evaluate(c, `(() => {
    const el = document.querySelector('.sfb');
    if (el) el.scrollIntoView({ block: 'center' });
    return true;
  })()`);
  await sleep(600);

  const state1 = await evaluate(c, `(() => {
    const el = document.querySelector('.sfb');
    const start = [...document.querySelectorAll('button')]
      .find((b) => b.textContent.includes('开始批改本题'));
    return {
      text: el ? el.innerText.replace(/\\n+/g, ' | ') : '(无组件)',
      queueLocked: start ? start.disabled : null,
    };
  })()`);
  console.log('  可提交态:', state1.text, '| 队列锁定:', state1.queueLocked);
  await evaluate(c, installHud(
    `任务条：${state1.text}\n队列「开始批改本题」置灰：${state1.queueLocked}`));
  await shot(c, '01-可提交-预估token与金额.png');

  // ── 真的提交，拍运行中 ──
  await evaluate(c, `(() => {
    const bar = document.querySelector('.sfb');
    const b = bar && [...bar.querySelectorAll('button')]
      .find((x) => x.textContent.includes('开始后台批改')
               || x.textContent.includes('再批一次'));
    if (b) b.click();
    return true;
  })()`);
  await sleep(8000);

  const state2 = await evaluate(c, `(() => {
    const el = document.querySelector('.sfb');
    const start = [...document.querySelectorAll('button')]
      .find((b) => b.textContent.includes('开始批改本题'));
    return {
      text: el ? el.innerText.replace(/\\n+/g, ' | ') : '(无组件)',
      queueLocked: start ? start.disabled : null,
    };
  })()`);
  console.log('  运行中:', state2.text, '| 队列锁定:', state2.queueLocked);
  await evaluate(c, installHud(
    `运行中：${state2.text}\n队列「开始批改本题」置灰：${state2.queueLocked}`));
  await shot(c, '02-运行中-进度与取消.png');

  // ── 取消 ──
  await evaluate(c, `(() => {
    const b = [...document.querySelectorAll('.sfb button')]
      .find(e => e.textContent.trim() === '取消');
    if (b) b.click();
    return true;
  })()`);
  await sleep(9000);

  const state3 = await evaluate(c, `(() => {
    const el = document.querySelector('.sfb');
    return el ? el.innerText.replace(/\\n+/g, ' | ') : '(无组件)';
  })()`);
  console.log('  取消后文案:', state3);
  await evaluate(c, installHud(`取消后：${state3}`));
  await shot(c, '03-取消后-保留已完成.png');

  // ── 工作台：pending_auto=0 时不出现「批改全班」 ──
  // ★ 路由是 `/assignments/:id/grading`，不是 `/grade`：
  //   第一版写成 /grade 拍出来是一张 404，而「找不到按钮」恰好也返回 false
  //   —— 假绿就是这么来的。
  await c.send('Page.navigate', { url: `${BASE}/assignments/428/grading` });
  await waitFor(c, 'document.querySelectorAll(".el-button").length > 0');
  await sleep(2500);
  const pageOk = await evaluate(
    c, `!document.body.innerText.includes('页面不存在')`);
  if (!pageOk) throw new Error('工作台页面 404，路由写错了');
  const btns = await evaluate(c, `(() => {
    const all = [...document.querySelectorAll('button')].map(b => b.innerText.trim());
    const body = document.body.innerText;
    return {
      hasAutoGrade: all.some(t => t.includes('批改全班')),
      hasPending: all.some(t => t.includes('待自动批改')),
      hint: (body.match(/已自动批改[^\\n]*/) || [''])[0],
    };
  })()`);
  console.log('  工作台按钮:', btns);
  await evaluate(c, installHud(
    `批改全班按钮出现：${btns.hasAutoGrade ? '是（异常）' : '否（正确）'}\n`
    + `提示行：${btns.hint || '(未渲染)'}`));
  await shot(c, '04-工作台-客观题已批完不显示批改全班.png');

  fs.writeFileSync(path.join(OUT, 'report.json'), JSON.stringify(
    { state1, state2, state3, workbench: btns }, null, 2));
  console.log('\n[OK] 四张截图已生成');
}

main().catch((e) => { console.error('[FAIL]', e); process.exit(1); });
