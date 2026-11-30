const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * 扫描填空 AI 自动批改 —— 真实界面截图验收。
 *
 * 数据：作业 3277（填空副本，第 1 题 seq 31 = 卷面题 4504，标答 `70—80`、2 分）。
 *
 * 验收的关键路径（不是「页面能打开」）：
 *   ① 填空题阅卷页出现「AI 批改本题（全班）」+「AI 批改这一份」
 *   ② 点单份 → 判**对**的直接给分、进统计（学生 25251446 写的 `70~80`）
 *   ③ 点单份 → 认不清/漏读的**不落 0 分**，转人工并写明 AI 看到了什么
 *   ④ 批完左栏「已批」计数与行状态同步
 *
 * ★ 每张单份批改都会真调一次视觉模型（8–15s），全流程约 1 分钟。
 * ★ 不点「AI 批改本题（全班）」：那个循环会连着跑 20+ 次调用，
 *   截图脚本不需要为此烧钱，批量由 `verify_scan_fill_blank.py` 覆盖。
 */
const fs = require('node:fs');
const path = require('node:path');
const { spawn } = require('node:child_process');

const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/scan_fill_screens');
const ASSIGN_ID = 3277;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const js = (v) => JSON.stringify(v);
const T0 = Date.now();
const elapsed = () => `+${Math.round((Date.now() - T0) / 1000)}s`;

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

async function cdpAlive() {
  try {
    const r = await fetch(`${CDP}/json/version`, { signal: AbortSignal.timeout(1500) });
    return r.ok;
  } catch (_) { return false; }
}

async function ensureEdge() {
  if (await cdpAlive()) return;
  const exe = [
    'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
    'C:/Program Files/Microsoft/Edge/Application/msedge.exe',
    'C:/Program Files/Google/Chrome/Application/chrome.exe',
  ].find((p) => fs.existsSync(p));
  if (!exe) throw new Error('9222 没有监听，且找不到 Edge/Chrome');
  const profile = path.join('D:/tiku/.cache/edge-cdp', `run-${Date.now()}`);
  fs.mkdirSync(profile, { recursive: true });
  console.log('[INFO] 9222 未监听 → 自动拉起无头浏览器');
  const child = spawn(exe, [
    '--headless=new', '--remote-debugging-port=9222',
    `--user-data-dir=${profile}`, '--no-first-run', '--no-default-browser-check',
    '--disable-gpu', '--disable-extensions', '--window-size=1600,1000', 'about:blank',
  ], { detached: true, stdio: 'ignore' });
  child.unref();
  for (let i = 0; i < 50; i += 1) {
    if (await cdpAlive()) { await sleep(500); return; }
    await sleep(500);
  }
  throw new Error('浏览器已拉起，但 9222 在 25s 内没有就绪');
}

async function connect() {
  try {
    const r = await fetch(BASE, { signal: AbortSignal.timeout(3000) });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
  } catch (e) {
    throw new Error(`前端 ${BASE} 不可达（${e.message}）`);
  }
  await ensureEdge();
  const targets = await (await fetch(`${CDP}/json/list`,
    { signal: AbortSignal.timeout(3000) })).json();
  const page = targets.find((t) => t.type === 'page');
  if (!page) throw new Error('没有可用的页面 target');
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((res, rej) => {
    const timer = setTimeout(() => rej(new Error('CDP 建连超时 15s')), 15000);
    ws.onopen = () => { clearTimeout(timer); res(); };
    ws.onerror = () => { clearTimeout(timer); rej(new Error('CDP 建连失败')); };
  });
  const c = new Client(ws);
  await c.send('Page.enable'); await c.send('Runtime.enable');
  return c;
}

async function evaluate(c, expression) {
  const r = await c.send('Runtime.evaluate', {
    expression, returnByValue: true, awaitPromise: true,
  });
  if (r.exceptionDetails) {
    throw new Error(r.exceptionDetails.text + ' :: '
      + JSON.stringify(r.exceptionDetails.exception?.description || ''));
  }
  return r.result.value;
}

async function goto(c, route, waitText) {
  await c.send('Page.navigate', { url: 'about:blank' });
  await sleep(300);
  await c.send('Page.navigate', { url: BASE + route });
  for (let i = 0; i < 80; i++) {
    try { if (await evaluate(c, 'document.readyState') === 'complete') break; } catch (_) {}
    await sleep(150);
  }
  if (waitText) {
    const deadline = Date.now() + 15000;
    while (Date.now() < deadline) {
      if (await evaluate(c,
        `document.body && document.body.innerText.includes(${js(waitText)})`)) break;
      await sleep(200);
    }
  }
  await sleep(1200);
}

async function clickText(c, text, selector = 'button', settle = 1000) {
  const ok = await evaluate(c, `(() => {
    const el = [...document.querySelectorAll(${js(selector)})]
      .find((e) => e.textContent.trim().includes(${js(text)}) && !e.disabled);
    if (!el) return false; el.click(); return true;
  })()`);
  if (!ok) throw new Error(`找不到可点击元素：${text}`);
  await sleep(settle);
}

async function shot(c, name, settleMs = 1200) {
  if (settleMs) await sleep(settleMs);
  const r = await c.send('Page.captureScreenshot', {
    format: 'png', fromSurface: true, captureBeyondViewport: false,
  });
  fs.writeFileSync(path.join(OUT, name), Buffer.from(r.data, 'base64'));
  console.log(`[SHOT ${elapsed()}]`, name);
}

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
          if (el) window.__zfMsgs.push((el.innerText || '').trim());
        }
      }
    });
    window.__zfMsgObserver.observe(document.body, { childList: true, subtree: true });
    return true;
  })()`);
}

async function waitIdle(c, ms = 60000, extra = 'true') {
  const deadline = Date.now() + ms;
  while (Date.now() < deadline) {
    const ok = await evaluate(c, `(() => {
      const spinning = !!document.querySelector('.el-loading-spinner, [class*=is-loading]');
      return !spinning && (${extra});
    })()`);
    if (ok) return true;
    await sleep(250);
  }
  return false;
}

/** 当前落在哪一份：学号 + 右栏关键文字。 */
async function panelState(c) {
  return await evaluate(c, `(() => {
    const right = (document.querySelector('.panel--right') || {}).innerText || '';
    const mid = (document.querySelector('.panel--mid .panel__head') || {}).innerText || '';
    const left = (document.querySelector('.panel--left') || {}).innerText || '';
    return {
      who: mid.split('\\n')[0],
      right: right.slice(0, 260).replace(/\\n/g, ' | '),
      progress: (left.match(/整卷[^\\n]*/) || [''])[0],
      inputs: [...document.querySelectorAll('.panel--right input')].map((e) => e.value),
    };
  })()`);
}

/** 等某个按钮出现（页面数据是异步拉的，点之前必须先等到）。 */
async function waitForButton(c, text, ms = 25000) {
  const deadline = Date.now() + ms;
  while (Date.now() < deadline) {
    const ok = await evaluate(c, `[...document.querySelectorAll('button')]
      .some((b) => b.textContent.includes(${js(text)}))`);
    if (ok) return true;
    await sleep(300);
  }
  return false;
}

/** 点一个「存在且可用」的按钮；不存在或 disabled 返回 false。 */
async function clickIfEnabled(c, text) {
  const ok = await evaluate(c, `(() => {
    const el = [...document.querySelectorAll('button')]
      .find((e) => e.textContent.trim().includes(${js(text)}) && !e.disabled);
    if (!el) return false; el.click(); return true;
  })()`);
  if (ok) await sleep(600);
  return ok;
}

/** 翻到指定学号的那一份：先往后找，找不到再回头找。
 *
 * ★ 阅卷页会**记住上次停在哪一份**（刷新后仍停在那里），所以不能假设
 *   「刚打开就在第 1 份」——只往后翻会永远到不了前面的学生。
 */
async function gotoStudent(c, no) {
  const hit = async () => {
    const st = await panelState(c);
    return String(st.who || '').includes(no) ? st : null;
  };
  let st = await hit();
  if (st) return st;
  for (let i = 0; i < 40; i += 1) {
    if (!(await clickIfEnabled(c, '下一份'))) break;
    await waitIdle(c, 5000, 'true');
    if ((st = await hit())) return st;
  }
  for (let i = 0; i < 40; i += 1) {
    if (!(await clickIfEnabled(c, '上一份'))) break;
    await waitIdle(c, 5000, 'true');
    if ((st = await hit())) return st;
  }
  throw new Error(`翻不到学号 ${no}（当前 ${JSON.stringify(await panelState(c))}）`);
}

/**
 * 点「AI 批改这一份」并等它真正结束。
 *
 * ★★ 判据是「按钮从 loading 回到可用」，**不是**固定 sleep，也**不是**
 *   只等提示文案：一次视觉调用 8–15 秒、排队时更久，而提示可能因为
 *   组件复用没被 MutationObserver 抓到。按钮恢复可用 = 请求已回来、
 *   行数据已刷新，这是最可靠的完成信号。
 */
async function doGradeOne(c, no) {
  // ★ 不重新 goto：阅卷页会记住上次停在哪一份，重新打开反而要走更远的回头路。
  await waitForButton(c, 'AI 批改这一份', 25000);
  await gotoStudent(c, no);
  await waitIdle(c, 15000, `!!document.querySelector('.panel--right')`);
  await installMsgRecorder(c);
  await clickText(c, 'AI 批改这一份', 'button', 400);

  const deadline = Date.now() + 180000;
  let finished = false;
  while (Date.now() < deadline) {
    const busy = await evaluate(c, `(() => {
      const b = [...document.querySelectorAll('button')]
        .find((e) => e.textContent.includes('AI 批改这一份'));
      return b ? (b.disabled || b.classList.contains('is-loading')) : false;
    })()`);
    if (!busy) { finished = true; break; }
    await sleep(500);
  }
  if (!finished) console.log('[WARN] 180s 仍未结束，按当前界面截图');
  await waitIdle(c, 20000, 'true');
  return JSON.parse(await evaluate(c, 'JSON.stringify(window.__zfMsgs || [])'));
}

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const c = await connect();
  try {
    // ── 登录 ──
    // ★ 判据用 **URL 是否被重定向到 /login**，不要用「页面上有没有用户名输入框」：
    //   后者在 SPA 首屏未渲染完时恒为假，于是「没登录」被当成「已登录」，
    //   后面每一步都在登录页上找元素，报错信息完全指错方向（实测踩过）。
    await goto(c, `/assignments/${ASSIGN_ID}/review`, '');
    for (let i = 0; i < 20; i += 1) {
      const href = await evaluate(c, 'location.href');
      if (href.includes('/login')) break;
      await sleep(500);
    }
    if ((await evaluate(c, 'location.href')).includes('/login')) {
      console.log('[INFO] 需要登录');
      await sleep(800);
      await evaluate(c, `(() => {
        const set = (el, v) => {
          const proto = HTMLInputElement.prototype;
          Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, v);
          el.dispatchEvent(new Event('input', { bubbles: true }));
        };
        const inputs = [...document.querySelectorAll('input')]
          .filter((e) => e.type !== 'checkbox');
        set(inputs[0], 'admin'); set(inputs[1], DEV_ADMIN_PASS);
        return inputs.length;
      })()`);
      await sleep(400);
      await clickText(c, '登录', 'button', 2500);
      for (let i = 0; i < 40; i += 1) {
        if (!(await evaluate(c, 'location.href')).includes('/login')) break;
        await sleep(500);
      }
      console.log('[INFO] 登录后:', await evaluate(c, 'location.href'));
    }

    // ── ① 填空题阅卷页：AI 批改入口 ──
    await goto(c, `/assignments/${ASSIGN_ID}/review`, '评分');
    // ★ 阅卷页的数据是异步拉的：先等按钮出现再截图，
    //   否则拍到的是「还在加载」的右栏（第一次就是这么误判成「入口不存在」的）。
    await waitForButton(c, 'AI 批改这一份', 25000);
    await installMsgRecorder(c);
    const st0 = await panelState(c);
    console.log('[INFO] 初始:', JSON.stringify(st0));
    const hasBatch = await evaluate(c,
      `[...document.querySelectorAll('button')].some(
         (b) => b.textContent.includes('AI 批改本题'))`);
    const hasOne = await evaluate(c,
      `[...document.querySelectorAll('button')].some(
         (b) => b.textContent.includes('AI 批改这一份'))`);
    console.log('[INFO] 入口：全班=', hasBatch, ' 单份=', hasOne);
    await shot(c, '01-填空阅卷页-AI批改入口.png', 800);

    // ── ② 判对：直接给分（25251401 写的 `70~80` = 标答，直接满分）──
    const msgs2 = await doGradeOne(c, '25251401');
    const st2 = await panelState(c);
    console.log('[INFO] 判对后:', JSON.stringify(st2));
    console.log('[INFO] 提示:', JSON.stringify(msgs2));
    await shot(c, '02-判对-直接给分.png', 900);

    // ── ③ 漏读：只认出「70」（标答 70~80）→ 不给 0 分，转人工 ──
    const msgs3 = await doGradeOne(c, '25251403');
    const st3 = await panelState(c);
    console.log('[INFO] 转人工后:', JSON.stringify(st3));
    console.log('[INFO] 提示:', JSON.stringify(msgs3));
    await shot(c, '03-漏读-转人工带转录.png', 900);
  } finally {
    c.close();
    console.log('\n截图完成：' + OUT);
  }
}

// ★ 整脚本看门狗：任何一个不 settle 的 Promise 只能靠人盯着，
//   8 分钟到点自己退出（退出码 2 便于 shell 判断）。
setTimeout(() => {
  console.error('[FAIL] 看门狗触发：8 分钟未完成');
  process.exit(2);
}, 8 * 60 * 1000).unref();

main().catch((e) => { console.error('FAIL', e); process.exit(1); });
