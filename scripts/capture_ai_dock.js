const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * AI 批改区（停靠版）—— 真实界面截图验收。
 *
 * 六个必拍状态（用户提的三个问题各自对应一个判据）：
 *   ① 停靠入口：AI 区在预览**下方**，没有弹窗压住答题图
 *   ② 跟随预览 + 实时结果：中栏自动切到正在批的那名学生，顶部有 AI 徽标
 *   ③ 暂停：手上这份批完才停（界面写明）
 *   ④ 收起态：压成一条窄条，进度与暂停/终止仍在
 *   ⑤ 批完自动切下一题
 *   ⑥ 结束态「只看转人工的 N 份」→ 待复核入口真的筛得出人
 *   ⑦ 主观题链路：同一套队列，真实模型双评后落分或转人工
 *
 * 数据：3277（填空副本，题 4504，标答 70—80、2 分，18 份待批）
 *       3357（主观题样本，题 97455，简答 10 分，4 份待批 / 4 份已定稿）
 */
const fs = require('node:fs');
const path = require('node:path');
const { spawn } = require('node:child_process');

const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/ai_dock_screens');
const FILL_ASSIGN = 3277;
const SUBJ_ASSIGN = 3357;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
/** `--subj`：只重拍主观题两态（改了一处文案时不必再花 3 分钟跑完填空 18 份） */
const ONLY_SUBJ = process.argv.includes('--subj');
const js = (v) => JSON.stringify(v);
const T0 = Date.now();
const elapsed = () => `+${Math.round((Date.now() - T0) / 1000)}s`;

class Client {
  constructor(ws) {
    this.ws = ws; this.seq = 0; this.pending = new Map(); this.logs = [];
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

async function cdpAlive() {
  try {
    const r = await fetch(`${CDP}/json/version`, { signal: AbortSignal.timeout(1500) });
    return r.ok;
  } catch { return false; }
}

async function ensureEdge() {
  if (await cdpAlive()) return;
  const exe = [
    'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
    'C:/Program Files/Microsoft/Edge/Application/msedge.exe',
    'C:/Program Files/Google/Chrome/Application/chrome.exe',
  ].find((p) => fs.existsSync(p));
  if (!exe) throw new Error('9222 没有监听，且找不到 Edge/Chrome');
  const profile = path.join('D:/tiku/.cache/edge-cdp', `dock-${Date.now()}`);
  fs.mkdirSync(profile, { recursive: true });
  spawn(exe, [
    '--headless=new', '--remote-debugging-port=9222',
    `--user-data-dir=${profile}`, '--no-first-run', '--no-default-browser-check',
    '--disable-gpu', '--disable-extensions', '--window-size=1600,1000', 'about:blank',
  ], { detached: true, stdio: 'ignore' }).unref();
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
  await c.send('Page.enable');
  await c.send('Runtime.enable');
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
      + String(r.exceptionDetails.exception?.description || ''));
  }
  return r.result.value;
}

async function goto(c, route, waitText) {
  await c.send('Page.navigate', { url: 'about:blank' });
  await sleep(300);
  await c.send('Page.navigate', { url: BASE + route });
  for (let i = 0; i < 80; i++) {
    try { if (await evaluate(c, 'document.readyState') === 'complete') break; } catch {}
    await sleep(150);
  }
  if (waitText) {
    const deadline = Date.now() + 20000;
    while (Date.now() < deadline) {
      if (await evaluate(c,
        `document.body && document.body.innerText.includes(${js(waitText)})`)) break;
      await sleep(200);
    }
  }
  await sleep(1200);
}

async function shot(c, name, settleMs = 900) {
  if (settleMs) await sleep(settleMs);
  const r = await c.send('Page.captureScreenshot', {
    format: 'png', fromSurface: true, captureBeyondViewport: false,
  });
  fs.writeFileSync(path.join(OUT, name), Buffer.from(r.data, 'base64'));
  console.log(`[SHOT ${elapsed()}]`, name);
}

/** 限定容器点按钮（el-dialog 关掉后仍在 DOM 里，全页面搜会点到隐藏元素）。 */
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

async function waitForText(c, text, ms = 30000) {
  const deadline = Date.now() + ms;
  while (Date.now() < deadline) {
    if (await evaluate(c,
      `!!document.body && document.body.innerText.includes(${js(text)})`)) return true;
    await sleep(250);
  }
  return false;
}

/**
 * 等答题清单真的到齐。
 *
 * ★ 只等 `document.readyState` 不够：题清单和逐份学生是两次异步请求，
 *   到齐之前「开始批改本题」是 disabled（0 份），点不动。
 */
async function waitDockReady(c, ms = 30000) {
  const deadline = Date.now() + ms;
  let last = null;
  while (Date.now() < deadline) {
    const r = await evaluate(c, `(() => {
      const btn = [...document.querySelectorAll('.dock__primary button')]
        .find((b) => (b.textContent || '').includes('开始批改'));
      const mid = document.querySelector('.panel--mid .panel__head');
      return {
        hasBtn: !!btn,
        enabled: !!btn && !btn.disabled,
        mid: mid ? mid.innerText.replace(/\\s+/g, ' ').trim() : '',
      };
    })()`);
    last = r;
    if (r.enabled && r.mid.includes('份')) return r;
    await sleep(300);
  }
  throw new Error(`答题清单没到齐：${JSON.stringify(last)}`);
}

/** 左栏按文案切题（题型名或「第 N 题」）。题目清单是异步拉的，必须轮询等。 */
async function pickItem(c, label) {
  const deadline = Date.now() + 25000;
  const seen = [];
  while (Date.now() < deadline) {
    const r = await evaluate(c, `(() => {
      const all = [...document.querySelectorAll('li.item')];
      const el = all.find((e) => e.textContent.includes(${js(label)}));
      if (!el) return { ok: false, labels: all.map((e) => (e.innerText || '')
        .split('\\n').slice(0, 2).join(' / ').trim()) };
      el.click(); return { ok: true, labels: [] };
    })()`);
    if (r.ok) { await sleep(1800); return; }
    if (r.labels.length) seen.length = 0, seen.push(...r.labels);
    await sleep(400);
  }
  throw new Error(`左栏找不到题目：${label}；左栏现有 ${seen.length} 项：${JSON.stringify(seen.slice(0, 8))}`);
}

/** AI 区可读状态：进度 / 统计 / 前三行 / 收起态 / 跟随徽标 / 左栏徽标。 */
async function dockState(c) {
  return await evaluate(c, `(() => {
    const txt = (sel) => {
      const el = document.querySelector(sel);
      return el ? (el.innerText || '').replace(/\\s+/g, ' ').trim() : '';
    };
    return {
      dockH: (document.querySelector('.dock') || {}).clientHeight || 0,
      collapsed: !!document.querySelector('.dock--collapsed'),
      now: txt('.dock__now'),
      stat: txt('.dock__stat'),
      msg: txt('.dock__msg'),
      type: txt('.dock__type'),
      headMax: txt('.dock__headright .dock__type'),
      mini: txt('.dock__collapsedbar'),
      badge: txt('.mid__aibadge'),
      midWho: txt('.panel--mid .panel__head > span'),
      rows: [...document.querySelectorAll('.arow')].slice(0, 3)
        .map((e) => e.innerText.replace(/\\n/g, ' | ')),
      active: [...document.querySelectorAll('li.item')]
        .filter((e) => e.className.includes('item--active'))
        .map((e) => (e.innerText || '').split('\\n')[0])[0] || '',
      reviewChip: [...document.querySelectorAll('.item__review')]
        .map((e) => e.innerText.trim()).slice(0, 3),
      footBtns: [...document.querySelectorAll('.dock__footbtns button')]
        .map((b) => b.textContent.trim()),
    };
  })()`);
}

async function login(c, route, waitText) {
  await goto(c, route, '');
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
    await clickIn(c, 'body', '登录', 2500);
    for (let i = 0; i < 40; i += 1) {
      if (!(await evaluate(c, 'location.href')).includes('/login')) break;
      await sleep(500);
    }
    console.log('[INFO] 登录后:', await evaluate(c, 'location.href'));
  }
  if (waitText) await waitForText(c, waitText, 25000);
}

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const c = await connect();
  try {
    if (!ONLY_SUBJ) {
      // ═════════ A. 填空题：六个状态 ═════════
      await login(c, `/assignments/${FILL_ASSIGN}/review`, '评分');
      await pickItem(c, '填空题');
      console.log('[INFO] 清单到齐:', JSON.stringify(await waitDockReady(c)));
      const s0 = await dockState(c);
      console.log('[INFO] 初始:', JSON.stringify(s0));
      if (!s0.dockH) throw new Error('页面上没有 AI 区（.dock）');
      // ★ 判据：还没开批时「满分」也必须是本题的配分（2 分），不能是 0
      if (s0.headMax.includes('满分 0 分')) {
        throw new Error(`停靠区满分没跟当前题对齐：${s0.headMax}`);
      }
      if (s0.dockH > 60 && s0.dockH < 150) console.log('[WARN] AI 区高度偏低');
      await shot(c, '01-停靠入口-预览在上AI区在下.png', 900);

      // ② 开批 + 跟随预览
      await clickIn(c, '.dock', '开始批改本题', 1200);
      await waitForText(c, '批改过程中可随时暂停或终止', 8000);
      // 等到真的有结果（第一份常 15s+），并且看跟随徽标是否出现
      const t1 = Date.now() + 90000;
      let followed = false;
      while (Date.now() < t1) {
        const s = await dockState(c);
        if (/[1-9] (给分|转人工)/.test(s.stat)) { followed = !!s.badge; break; }
        await sleep(1000);
      }
      const s2 = await dockState(c);
      console.log('[INFO] 批改中:', JSON.stringify(s2));
      if (!s2.badge) console.log('[WARN] 没抓到跟随徽标（可能已批完这一份）');
      // ★ 前两行是「已跳过」，真正要看的是第三行那份「AI 认作什么」：
      //   列表只有 ~150px 高，不滚下去这张图就证明不了「看得见识别内容」。
      await evaluate(c, `(() => {
        const el = document.querySelector('.dock__list');
        if (el) el.scrollTop = 120;
        return el ? el.scrollTop : -1;
      })()`);
      await shot(c, '02-跟随预览-实时识别与判分.png', 500);

      // ③ 暂停
      await clickIn(c, '.dock', '暂停', 1200);
      console.log('[INFO] 暂停:', JSON.stringify(await dockState(c)));
      await shot(c, '03-已暂停-手上这份批完才停.png', 500);

      // ④ 收起（后台批改的新形态：窄条仍在，可暂停/终止）
      await clickIn(c, '.dock', '收起', 800);
      console.log('[INFO] 收起:', JSON.stringify(await dockState(c)));
      await shot(c, '04-收起态-进度与暂停终止仍在.png', 500);
      await clickIn(c, '.dock', '继续', 600);

      // ⑤ 批完自动切下一题（展开看结果）
      await clickIn(c, '.dock', '展开', 700);
      const deadline = Date.now() + 9 * 60 * 1000;
      let done = false;
      while (Date.now() < deadline) {
        const s = await dockState(c);
        if (s.msg.includes('本题批完') || s.msg.includes('已终止')
          || s.msg.includes('没有需要批改的')) { done = true; break; }
        await sleep(2500);
      }
      if (!done) console.log('[WARN] 9 分钟未跑完，按当前界面截图');
      // ★「本题批完」是收尾第一句，后面还有 刷新清单 → 自动切题 两次往返
      const t2 = Date.now() + 25000;
      while (Date.now() < t2) {
        const s = await dockState(c);
        if (s.msg.includes('已切到') || s.msg.includes('没有其它待批')) break;
        await sleep(500);
      }
      console.log('[INFO] 批完:', JSON.stringify(await dockState(c)));
      await shot(c, '05-批完-自动切下一题.png', 900);

      // ⑥ 结束态「只看转人工的 N 份」→ 待复核入口
      const before = await dockState(c);
      if (before.footBtns.some((t) => t.includes('只看转人工'))) {
        await clickIn(c, '.dock', '只看转人工', 2600);
        const s6 = await dockState(c);
        console.log('[INFO] 只看待复核:', JSON.stringify(s6));
        // ★ 判据：必须切回**刚批完那道题**（第 31 题），而不是停在自动切过去的第 32 题
        if (!s6.active.includes('31')) {
          throw new Error(`「只看转人工」没切回第 31 题，仍在：${s6.active}`);
        }
        if (!s6.midWho.includes('31')) {
          throw new Error(`中栏没跟过去：${s6.midWho}`);
        }
        await shot(c, '06-结束态-只看转人工的这N份.png', 1400);
      } else {
        console.log('[WARN] 本题没有转人工的份，跳过 06（不为截图伪造数据）');
      }
    }

    // ═════════ B. 主观题：同一套队列，另一种链路 ═════════
    await login(c, `/assignments/${SUBJ_ASSIGN}/review`, '评分');
    await pickItem(c, '简答');
    console.log('[INFO] 主观题清单到齐:', JSON.stringify(await waitDockReady(c)));
    const sb0 = await dockState(c);
    console.log('[INFO] 主观题初始:', JSON.stringify(sb0));
    await shot(c, '07-主观题-同一队列另一种链路.png', 800);

    await clickIn(c, '.dock', '开始批改本题', 1200);
    const t3 = Date.now() + 240000;
    let sb = await dockState(c);
    // ★ 等到**批完**（不是等第一份出结果）：08 要展示的是「双评后落分或转人工」的
    //   最终分布，只拍到第一份时才 2/4，看不出落分与转人工的区别。
    while (Date.now() < t3) {
      sb = await dockState(c);
      if (sb.msg.includes('本题批完') || sb.msg.includes('已终止')
        || sb.msg.includes('没有需要批改的')) break;
      await sleep(2000);
    }
    console.log('[INFO] 主观题批完:', JSON.stringify(sb));
    // ★ 滚到底：这份样本里「已定稿」的 6 份排前面，真正要看的
    //   「AI 给 9 分 / 转人工」排在名单末尾，不滚就是一张全是跳过的图。
    await evaluate(c, `(() => {
      const el = document.querySelector('.dock__list');
      if (el) el.scrollTop = el.scrollHeight;
      return el ? el.scrollTop : -1;
    })()`);
    await shot(c, '08-主观题-双评后落分或转人工.png', 1400);

    const s9 = await dockState(c);
    console.log('[INFO] 主观题最终:', JSON.stringify(s9));
    if (c.logs.length) console.log('[INFO] 控制台:', JSON.stringify(c.logs.slice(-8)));
  } finally {
    c.ws.close();
  }
}

// ★ 18 分钟看门狗：18 份 × 10s + 暂停/收起往返 + 主观题最多 4 分钟
setTimeout(() => {
  console.error('[FAIL] 看门狗触发：18 分钟未完成');
  process.exit(2);
}, 18 * 60 * 1000).unref();

main().then(() => {
  console.log('[DONE]', elapsed());
  process.exit(0);
}).catch((e) => {
  console.error('[FAIL]', e.message);
  process.exit(1);
});
