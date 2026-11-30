const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * AI 批改窗口 —— 真实界面截图验收。
 *
 * 数据：作业 3277（填空副本），左栏第 31 题（卷面题 4504，标答 `70—80`、2 分），
 *       23 名已交卷学生，其中 3 份已自动给分、2 份已转人工。
 *
 * 验收的关键路径（不是「窗口能弹出来」）：
 *   ① 阅卷页出现「开始 AI 批改本题」入口
 *   ② 窗口内**逐份**显示 AI 认出的字 + 判分结果 + 为什么存疑
 *   ③ 暂停：正在识别的那一份批完才停（界面要说清楚，否则老师以为按钮失灵）
 *   ④ 后台批改：关窗后队列继续，右下角浮条仍能暂停/终止
 *   ⑤ 本题批完 → 题目自动切到下一道待批填空题，并给出「继续批第 32 题」
 *
 * ★ 默认**不勾**「重批已批过的」：这一跑只批 18 份没批过的（约 3–4 分钟），
 *   既走的是老师真实会走的那条路，也不重复花钱。
 */
const fs = require('node:fs');
const path = require('node:path');
const { spawn } = require('node:child_process');

const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/ai_scan_panel_screens');
const ASSIGN_ID = 3277;
const ITEM_LABEL = '填空题';   // 左栏按题型定位（第 31 题）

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
  // ★ 收浏览器控制台与未捕获异常：批改循环是 `void runAiScanLoop()`，
  //   一旦里面 reject，界面上只表现为「停住不动」，不抓日志根本看不到原因。
  c.logs = [];
  ws.addEventListener('message', (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.method === 'Runtime.consoleAPICalled') {
      const txt = (msg.params.args || [])
        .map((a) => a.value ?? a.description ?? '').join(' ');
      if (txt) c.logs.push(`[${msg.params.type}] ${txt}`);
    } else if (msg.method === 'Runtime.exceptionThrown') {
      const d = msg.params.exceptionDetails;
      c.logs.push(`[EXCEPTION] ${d.text} ${d.exception?.description || ''}`);
    }
  });
  // 视口固定 1600x1000：窗口 780px 宽，1600 下左右留白刚好，不会挤成竖排
  await c.send('Emulation.setDeviceMetricsOverride', {
    width: 1600, height: 1000, deviceScaleFactor: 1, mobile: false,
  });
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

async function clickText(c, text, selector = 'button', settle = 800) {
  const ok = await evaluate(c, `(() => {
    const el = [...document.querySelectorAll(${js(selector)})]
      .find((e) => e.textContent.trim().includes(${js(text)}) && !e.disabled);
    if (!el) return false; el.click(); return true;
  })()`);
  if (!ok) throw new Error(`找不到可点击元素：${text}`);
  await sleep(settle);
}

async function shot(c, name, settleMs = 900) {
  if (settleMs) await sleep(settleMs);
  const r = await c.send('Page.captureScreenshot', {
    format: 'png', fromSurface: true, captureBeyondViewport: false,
  });
  fs.writeFileSync(path.join(OUT, name), Buffer.from(r.data, 'base64'));
  console.log(`[SHOT ${elapsed()}]`, name);
}

/**
 * 在指定容器内点按钮。
 *
 * ★★ 必须限定容器：`el-dialog` 关掉后**仍留在 DOM 里**，窗口内每行的
 *   「查看」按钮与右下角浮条的「查看」同名，全页面搜索会点到隐藏的那个，
 *   于是「点了没反应」——排查半天才发现点的是不可见元素。
 */
async function clickIn(c, scope, text, settle = 800) {
  const ok = await evaluate(c, `(() => {
    const root = document.querySelector(${js(scope)});
    if (!root) return false;
    const el = [...root.querySelectorAll('button')]
      .find((e) => e.textContent.trim().includes(${js(text)}) && !e.disabled);
    if (!el) return false; el.click(); return true;
  })()`);
  if (!ok) throw new Error(`在 ${scope} 里找不到可点击元素：${text}`);
  await sleep(settle);
}

async function waitForButton(c, text, ms = 30000) {
  const deadline = Date.now() + ms;
  while (Date.now() < deadline) {
    const ok = await evaluate(c, `[...document.querySelectorAll('button')]
      .some((b) => b.textContent.includes(${js(text)}))`);
    if (ok) return true;
    await sleep(300);
  }
  return false;
}

/** 等页面上出现某段文字（窗口内的总结/提示都靠它判断阶段）。 */
async function waitForText(c, text, ms = 20000) {
  const deadline = Date.now() + ms;
  while (Date.now() < deadline) {
    if (await evaluate(c,
      `!!document.body && document.body.innerText.includes(${js(text)})`)) return true;
    await sleep(250);
  }
  return false;
}

/** 左栏切到填空题（第 31 题）。★ 不能假设默认停在哪一题。 */
async function pickFillItem(c) {
  const ok = await evaluate(c, `(() => {
    const el = [...document.querySelectorAll('li.item')]
      .find((e) => e.textContent.includes(${js(ITEM_LABEL)}));
    if (!el) return false; el.click(); return true;
  })()`);
  if (!ok) throw new Error('左栏找不到填空题');
  await sleep(1500);
}

/** 窗口内的可读状态：进度 / 统计 / 每行前三份 / 右下角浮条。 */
async function panelState(c) {
  return await evaluate(c, `(() => {
    const dlg = document.querySelector('.aiscan');
    const vis = dlg && dlg.offsetParent !== null;
    const txt = (sel) => (document.querySelector(sel) || {}).innerText || '';
    return {
      open: !!vis,
      now: txt('.aiscan__now').replace(/\\n/g, ' '),
      stat: txt('.aiscan__stat').replace(/\\n/g, ' ').replace(/\\s+/g, ' '),
      msg: txt('.aiscan__msg').replace(/\\n/g, ' '),
      rows: [...document.querySelectorAll('.arow')].slice(0, 4).map(
        (e) => e.innerText.replace(/\\n/g, ' | ')),
      float: txt('.aifloat').replace(/\\n/g, ' ').replace(/\\s+/g, ' '),
      leftActive: [...document.querySelectorAll('li.item')]
        .filter((e) => e.className.includes('item--active'))
        .map((e) => (e.innerText || '').split('\\n')[0])[0] || '',
      next: [...document.querySelectorAll('.aiscan__footbtns button')]
        .map((b) => b.textContent.trim()),
    };
  })()`);
}

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const c = await connect();
  try {
    // ── 登录（判据：URL 是否被重定向到 /login）──
    await goto(c, `/assignments/${ASSIGN_ID}/review`, '');
    for (let i = 0; i < 20; i += 1) {
      if ((await evaluate(c, 'location.href')).includes('/login')) break;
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

    // ── ① 入口：填空题阅卷页 ──
    await goto(c, `/assignments/${ASSIGN_ID}/review`, '评分');
    await pickFillItem(c);
    const hasEntry = await waitForButton(c, '开始 AI 批改本题', 25000);
    console.log('[INFO] 入口存在:', hasEntry);
    await shot(c, '01-阅卷页-开始AI批改本题.png', 800);

    // ── ② 开窗并开跑：逐份显示识别内容与判分 ──
    await clickText(c, '开始 AI 批改本题', 'button', 1200);
    await waitForText(c, '批改过程中可随时暂停或终止', 8000);
    const st0 = await panelState(c);
    console.log('[INFO] 开跑:', JSON.stringify(st0));
    // ★ 等到「真的有一份出了结果」再截图，别用固定 sleep：
    //   第一份常因冷启动要 15–20s，固定等 14s 会拍到「一行结果都没有」。
    const t1 = Date.now() + 60000;
    while (Date.now() < t1) {
      const s = await panelState(c);
      if (/[1-9] 给分|[1-9] 转人工/.test(s.stat)) break;
      await sleep(1000);
    }
    console.log('[INFO] 批改中:', JSON.stringify(await panelState(c)));
    await shot(c, '02-批改窗口-识别中与判分结果.png', 600);

    // ── ③ 暂停：手上这份批完才停 ──
    await clickText(c, '暂停', 'button', 1500);
    console.log('[INFO] 暂停:', JSON.stringify(await panelState(c)));
    await shot(c, '03-已暂停-手上这份批完才停.png', 600);

    // ── ④ 后台批改：关窗继续跑，浮条仍可暂停/终止 ──
    await clickText(c, '继续', 'button', 800);
    await sleep(2500);
    await clickText(c, '后台批改', 'button', 1200);
    const st4 = await panelState(c);
    console.log('[INFO] 转后台:', JSON.stringify(st4));
    if (!st4.float) throw new Error('关窗后没有浮条：后台批改等于看不见也停不了');
    await shot(c, '04-后台批改-右下角浮条.png', 600);

    // ── ⑤ 批完：自动切下一题 ──
    await clickIn(c, '.aifloat', '查看', 1200);
    const deadline = Date.now() + 8 * 60 * 1000;
    let done = false;
    while (Date.now() < deadline) {
      const s = await panelState(c);
      if (s.msg.includes('本题批完') || s.msg.includes('已终止')
          || s.msg.includes('没有需要批改的')) { done = true; break; }
      await sleep(2000);
    }
    if (!done) console.log('[WARN] 8 分钟未跑完，按当前界面截图');
    // ★ 「本题批完」是**第一句**话，后面还有两步网络往返：刷新清单 →
    //   自动切到下一题。不等它落定就截图，会拍到「说批完了但左栏没动」，
    //   看起来像功能坏了。
    const t2 = Date.now() + 20000;
    while (Date.now() < t2) {
      const s = await panelState(c);
      if (s.msg.includes('已切到') || s.msg.includes('没有其它待批')
          || s.msg.includes('已终止')) break;
      await sleep(500);
    }
    const st5 = await panelState(c);
    console.log('[INFO] 批完:', JSON.stringify(st5));
    if (c.logs.length) console.log('[INFO] 控制台:', JSON.stringify(c.logs.slice(-10)));
    await shot(c, '05-批完-自动切下一题.png', 900);

    // ── ⑥ 终止：批到一半喊停，剩下的标「未批」而不是假装批完 ──
    //    ★ 顺带验证「继续批下一题」这个入口真的能开跑（不是个摆设按钮）。
    const contOk = await evaluate(c, `(() => {
      const el = [...document.querySelectorAll('.aiscan__footbtns button')]
        .find((b) => b.textContent.includes('继续批第'));
      if (!el) return false; el.click(); return true;
    })()`);
    if (!contOk) throw new Error('批完后没有「继续批下一题」');
    console.log('[INFO] 已点继续批下一题');
    const t3 = Date.now() + 180000;
    while (Date.now() < t3) {
      const s = await panelState(c);
      if (/[1-9] 给分|[1-9] 转人工/.test(s.stat)) break;
      await sleep(1000);
    }
    console.log('[INFO] 下一题开跑:', JSON.stringify(await panelState(c)));
    await clickIn(c, '.aiscan__actions', '终止', 1200);
    const t4 = Date.now() + 120000;
    while (Date.now() < t4) {
      const s = await panelState(c);
      if (s.msg.includes('已终止')) break;
      await sleep(1000);
    }
    const st6 = await panelState(c);
    console.log('[INFO] 已终止:', JSON.stringify(st6));
    await shot(c, '06-终止-剩下的标未批.png', 900);
  } finally {
    c.close();
    console.log('\n截图完成：' + OUT);
  }
}

// ★ 15 分钟看门狗：18 份 × 10 秒级 + 暂停/后台往返 + 下一题跑到终止
setTimeout(() => {
  console.error('[FAIL] 看门狗触发：15 分钟未完成');
  process.exit(2);
}, 15 * 60 * 1000).unref();

main().catch((e) => { console.error('FAIL', e); process.exit(1); });
