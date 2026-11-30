const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * P1 真实界面截图验收：主观题建议分 / 采纳留痕 / 双评仲裁 / 答案聚类。
 *
 * 数据：`prepare_p1_demo.py` 造的 作业 3357（第 1 题整题 2 小问、第 2 题独立计算题）。
 *
 * 验收的**关键路径**（不是「页面能打开」）：
 *   ① 一份都没批过的学生 → 点「AI 评分建议」→ 后端补 PENDING 空行并出建议
 *   ② 逐点建议显示在**输入框旁边**，输入框仍为空（未预填 = 没有偷偷落分）
 *   ③ 点「采纳建议」→ 逐问填上 → 出现「本次将记为采纳 AI 建议」
 *   ④ 保存 → 分数落库、状态 MANUAL_ENTERED
 *   ⑤ 开「双评仲裁」→ 两个模型、两次总分、分差、阈值都显示出来
 *   ⑥ 「答案聚类」→ 4 组、同簇分数 6–10 的分散警示、未批显示「未批」而非 0
 *   ⑦ 独立计算题（一条评分记录都没有）→ 建议仍可用
 */
const fs = require('node:fs');
const path = require('node:path');
const { spawn } = require('node:child_process');

const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/p1_screens');
const ASSIGN_ID = 3357;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const js = (v) => JSON.stringify(v);
/** 从启动算起的耗时。★ 全流程要真实调好几次大模型，跑 3~5 分钟很正常；
 *  每张图都带耗时，能一眼看出是「在跑」还是「卡住了」。 */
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

/** CDP 端口是否已经有人在听（带 1.5s 超时，绝不无限等）。 */
async function cdpAlive() {
  try {
    const r = await fetch(`${CDP}/json/version`,
      { signal: AbortSignal.timeout(1500) });
    return r.ok;
  } catch (_) {
    return false;
  }
}

/**
 * 确保有一个可调试的 Edge 在 9222 上。
 *
 * ★★ 为什么必须自己拉起：这一版以前假设「9222 已经开好了」。
 *    浏览器一被关（换轮对话、被系统回收、上一次中断），
 *    `new WebSocket()` 就会**永久 pending**——Node 的 ws 没有连接超时，
 *    脚本于是挂着不动，界面上一个字都没有，看着就是「卡死」。
 *    现在：先探测，不通就自己拉，25s 起不来就明确报错退出。
 */
async function ensureEdge() {
  if (await cdpAlive()) return;
  const exe = [
    'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
    'C:/Program Files/Microsoft/Edge/Application/msedge.exe',
    'C:/Program Files/Google/Chrome/Application/chrome.exe',
  ].find((p) => fs.existsSync(p));
  if (!exe) {
    throw new Error('9222 没有监听，且找不到 Edge/Chrome 可执行文件');
  }
  // 每次用新的 profile：老 profile 被僵尸进程占着锁会让新实例直接退出
  const profile = path.join(
    'D:/tiku/.cache/edge-cdp', `run-${Date.now()}`);
  fs.mkdirSync(profile, { recursive: true });
  console.log('[INFO] 9222 未监听 → 自动拉起无头浏览器');
  const child = spawn(exe, [
    '--headless=new',
    '--remote-debugging-port=9222',
    `--user-data-dir=${profile}`,
    '--no-first-run', '--no-default-browser-check',
    '--disable-gpu', '--disable-extensions',
    '--window-size=1440,900',
    'about:blank',
  ], { detached: true, stdio: 'ignore' });
  child.unref();
  for (let i = 0; i < 50; i += 1) {
    if (await cdpAlive()) { await sleep(500); return; }
    await sleep(500);
  }
  throw new Error('浏览器已拉起，但 9222 在 25s 内没有就绪');
}

async function connect() {
  // 前端没起来的话，后面每一步都会以「白屏 + 等元素超时」的形式
  // 慢慢耗掉几分钟；这里先明确失败。
  try {
    const r = await fetch(BASE, { signal: AbortSignal.timeout(3000) });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
  } catch (e) {
    throw new Error(
      `前端 ${BASE} 不可达（${e.message}）——先 python start.py --frontend-only`);
  }
  await ensureEdge();
  const targets = await (await fetch(`${CDP}/json/list`,
    { signal: AbortSignal.timeout(3000) })).json();
  const page = targets.find((t) => t.type === 'page');
  if (!page) throw new Error('没有可用的页面 target');
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((res, rej) => {
    const timer = setTimeout(
      () => rej(new Error('CDP WebSocket 建连超时 15s')), 15000);
    ws.onopen = () => { clearTimeout(timer); res(); };
    ws.onerror = (ev) => {
      clearTimeout(timer);
      rej(new Error(`CDP WebSocket 建连失败：${ev?.message || 'unknown'}`));
    };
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
  // ★★ 先跳到空白页再进目标路由。
  //   目标 URL 与标签页当前 URL 相同时，Chrome 的 navigate **不会重新加载**，
  //   页面保留上一次运行的滚动位置与「当前第几份」——脚本于是从上一轮的
  //   末尾继续，看着像「数据没刷新」。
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

async function setPlaceholder(c, placeholder, value) {
  const ok = await evaluate(c, `(() => {
    const el = [...document.querySelectorAll('input,textarea')]
      .find((e) => e.getAttribute('placeholder') === ${js(placeholder)});
    if (!el) return false;
    const proto = el.tagName === 'TEXTAREA'
      ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, ${js(value)});
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
    return true;
  })()`);
  if (!ok) throw new Error(`找不到输入框：${placeholder}`);
  await sleep(200);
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

async function clickNow(c, text, selector = 'button') {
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
          if (el) window.__zfMsgs.push({ text: (el.innerText || '').trim(), at: Date.now() });
        }
      }
    });
    window.__zfMsgObserver.observe(document.body, { childList: true, subtree: true });
    return true;
  })()`);
}

async function waitIdle(c, ms = 20000, extra = 'true') {
  const deadline = Date.now() + ms;
  while (Date.now() < deadline) {
    const ok = await evaluate(c, `(() => {
      const spinning = !!document.querySelector(
        '.el-loading-spinner, [class*=is-loading]');
      return !spinning && (${extra});
    })()`);
    if (ok) return true;
    await sleep(250);
  }
  return false;
}

/** 右栏当前状态：建议标签、输入框值、采纳提示、双评条。 */
async function panelState(c) {
  return await evaluate(c, `(() => {
    const txt = (document.querySelector('.panel--right') || {}).innerText || '';
    const inputs = [...document.querySelectorAll('.panel--right input')]
      .map((e) => e.value);
    const chosen = (txt.match(/本次将记为「采纳 AI 建议」/) || [])[0] || '';
    const banner = (document.querySelector('.sugbar__alert') || {}).innerText || '';
    const suggestions = [...document.querySelectorAll('.subs__sug, .sugline')]
      .map((e) => e.innerText.replace(/\\n/g, ' / ').slice(0, 90));
    return {
      header: txt.slice(0, 120).replace(/\\n/g, ' | '),
      inputs,
      adopted: chosen,
      banner: banner.replace(/\\n/g, ' | ').slice(0, 200),
      suggestions,
      student: (document.querySelector('.panel--mid .panel__head') || {})
        .innerText?.split('\\n')[0] || '',
    };
  })()`);
}

/** 当前这一份是否已经定稿（后端就不会再用建议覆盖它了）。 */
async function atFinalState(c) {
  return await evaluate(c, `(() => {
    const t = (document.querySelector('.panel--right') || {}).innerText || '';
    return /已人工录分|教师已确认|教师已改分|已自动批改/.test(t);
  })()`);
}

/**
 * 一直点「下一份」直到落在一位**还没批过**的学生上。
 *
 * ★ 双评要的是「AI 两次独立给分」，已定稿的份后端会拒绝覆盖并回
 *   「这一份已定稿，未覆盖教师结论」。这是护栏，不是缺陷；脚本必须
 *   自己挪到未批的那份，否则第 06 张截图拍的是拒绝提示。
 */
async function advanceToUnscored(c, max = 6) {
  for (let i = 0; i < max; i += 1) {
    if (!(await atFinalState(c))) {
      const who = await evaluate(c,
        `(document.querySelector('.panel--mid .panel__head') || {}).innerText || ''`);
      console.log('[INFO] 双评落到:', String(who).split('\\n')[0]);
      return;
    }
    await clickText(c, '下一份', 'button', 1200);
  }
  throw new Error('找不到未批的学生用于双评（先跑 reset_p1_demo.py）');
}

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  console.log('[INFO] 开始：检查前端与浏览器');
  const c = await connect();
  await c.send('Emulation.setDeviceMetricsOverride', {
    width: 1440, height: 900, deviceScaleFactor: 1, mobile: false,
  });

  // ── 登录 ──
  await goto(c, '/login');
  await evaluate(c, `(() => { localStorage.clear(); sessionStorage.clear(); return true; })()`);
  await goto(c, '/login', '用户名');
  const phs = await evaluate(c,
    `[...document.querySelectorAll('input')].map(e => e.getAttribute('placeholder'))`);
  const userPh = phs.find((p) => p && (p.includes('用户名') || p.includes('账号')));
  const passPh = phs.find((p) => p && p.includes('密码'));
  await setPlaceholder(c, userPh, 'admin');
  await setPlaceholder(c, passPh, DEV_ADMIN_PASS);
  await clickText(c, '登录');
  await sleep(2200);

  // ── 进阅卷页（默认第 1 题） ──
  await goto(c, `/assignments/${ASSIGN_ID}/review`);
  await waitIdle(c, 20000, `/\\d{8}/.test(document.body.innerText||'')`);
  await sleep(800);
  // ① 等中栏真的渲染出「答卷内容」（线上作答原文或切图）再判断，
  //    否则刚进页面时 answer 区还是空的，会被误判成「这份没作答」
  //    然后一路点到最后一个学生。
  await waitIdle(c, 25000, `!!document.querySelector(
    '.online-answer__body, .online-answer, .viewer img')`);
  await sleep(500);
  const landed = await evaluate(c, `(() => {
    const h = (document.querySelector('.panel--right') || {}).innerText || '';
    return {
      graded: /已人工录分|教师已确认|教师已改分/.test(h),
      student: (document.querySelector('.panel--mid .panel__head') || {})
        .innerText?.split('\\n')[0] || '',
    };
  })()`);
  console.log('[INFO] 落地份:', JSON.stringify(landed));
  await shot(c, '01-阅卷页-未批且有作答.png', 900);
  let st = await panelState(c);
  console.log('[INFO] 初始:', JSON.stringify(st));

  // ① 未批学生 → AI 评分建议（后端补 PENDING 空行）
  await installMsgRecorder(c);
  await clickText(c, 'AI 评分建议', 'button', 0);
  const gotSug = await waitIdle(c, 60000,
    `!!document.querySelector('.subs__sug, .sugline')`);
  const msgs1 = await evaluate(c, `JSON.stringify(window.__zfMsgs || [])`);
  console.log('[INFO] 建议提示:', msgs1);
  console.log('[INFO] 建议出现:', gotSug);
  await shot(c, '02-建议已生成-逐点标签.png', 600);
  st = await panelState(c);
  console.log('[INFO] 有建议后:', JSON.stringify(st));

  // ② 采纳建议（只填建议值，不自动保存）
  await clickText(c, '采纳建议', 'button', 900);
  await shot(c, '03-采纳建议-逐问已填.png');
  st = await panelState(c);
  console.log('[INFO] 采纳后:', JSON.stringify(st));

  // ③ 保存（仅保存，留在本份）
  await clickText(c, '仅保存', 'button', 0);
  await waitIdle(c, 30000);
  await sleep(1200);
  const afterSave = await evaluate(c, `(() => {
    const t = document.body.innerText || '';
    return {
      savedMsg: (window.__zfMsgs || []).map(m => m.text),
      state: (t.match(/已人工录分|教师已确认|教师已改分/) || [])[0] || '',
      manualCount: (t.match(/已人工录分/) || []).length,
    };
  })()`);
  console.log('[INFO] 保存后:', JSON.stringify(afterSave));
  await shot(c, '04-保存后-已人工录分.png', 600);

  // ④ 双评：开开关，换到一位**还没批过**的学生，再取建议
  //
  // ★ 为什么要循环找：演示数据里前 8 人中有 3 人是「已人工录分」的。
  //   上一位刚保存完，按一次「下一份」很可能正好落在已定稿的那份上，
  //   后端会**正确地**拒绝覆盖并回「这一份已定稿，未覆盖教师结论」——
  //   于是第 06 张截图拍到的是拒绝提示而不是双评结果。
  //   这不是缺陷，是脚本选错了学生。
  await advanceToUnscored(c);
  await evaluate(c, `(() => {
    const box = [...document.querySelectorAll('.sugbar .el-checkbox')]
      .find((e) => e.textContent.includes('双评仲裁'));
    if (box) { box.click(); return true; } return false;
  })()`);
  await sleep(400);
  await shot(c, '05-双评开关-已开.png', 900);
  await evaluate(c, `window.__zfMsgs = []; true`);
  await clickText(c, 'AI 评分建议', 'button', 0);
  const gotDual = await waitIdle(c, 120000,
    `!!document.querySelector('.sugbar__alert')`);
  const msgs2 = await evaluate(c, `JSON.stringify(window.__zfMsgs || [])`);
  console.log('[INFO] 双评提示:', msgs2);
  console.log('[INFO] 双评条出现:', gotDual);
  await shot(c, '06-双评结果-两模型分差.png', 600);
  st = await panelState(c);
  console.log('[INFO] 双评后:', JSON.stringify(st));

  // ⑤ 答案聚类（只读组织，不套分）
  await clickText(c, '答案聚类', 'button', 0);
  const gotCluster = await waitIdle(c, 30000, `!!document.querySelector('.cbox')`);
  console.log('[INFO] 聚类出现:', gotCluster);
  await shot(c, '07-答案聚类-分组.png', 800);
  const clusterInfo = await evaluate(c, `(() => {
    const d = document.querySelector('.el-drawer') || document.body;
    const boxes = [...d.querySelectorAll('.cbox')].map(b => ({
      head: (b.querySelector('.cbox__head') || {}).innerText?.replace(/\\n/g,' '),
      sample: (b.querySelector('.cbox__sample') || {}).innerText?.slice(0, 40),
      warn: !!b.querySelector('.cbox__warn'),
      members: [...b.querySelectorAll('.cmember')].map(m => m.innerText.replace(/\\n/g,'')),
    }));
    return {
      sum: (d.querySelector('.cluster__sum') || {}).innerText,
      note: (d.querySelector('.cluster__note') || {}).innerText,
      boxes,
    };
  })()`);
  console.log('[INFO] 聚类内容:', JSON.stringify(clusterInfo, null, 1));
  // 滚到抽屉底部补一张：能同时看到多组与成员
  await evaluate(c, `(() => {
    const b = document.querySelector('.el-drawer__body');
    if (b) b.scrollTop = b.scrollHeight;
    return true;
  })()`);
  await shot(c, '08-聚类-成员与分散警示.png', 700);

  // ⑥ 独立计算题（一条评分记录都没有）：关抽屉 → 点左栏第 2 题
  await evaluate(c, `(() => {
    const btn = [...document.querySelectorAll('.el-drawer__close-btn, button')]
      .find(e => e.getAttribute('aria-label') === 'close'
        || e.className.includes('el-drawer__close-btn'));
    if (btn) btn.click();
    return true;
  })()`);
  await sleep(600);
  await clickText(c, '第 2 题', 'li', 1600);
  await shot(c, '09-独立计算题-进入.png', 900);
  const before2 = await panelState(c);
  console.log('[INFO] 独立题(前):', JSON.stringify(before2));
  await evaluate(c, `window.__zfMsgs = []; true`);
  // 关掉双评，单独想看单评的整题建议
  await evaluate(c, `(() => {
    const box = [...document.querySelectorAll('.sugbar .el-checkbox')]
      .find((e) => e.textContent.includes('双评仲裁'));
    if (box && box.classList.contains('is-checked')) box.click();
    return true;
  })()`);
  await sleep(300);
  await clickText(c, 'AI 评分建议', 'button', 0);
  const got2 = await waitIdle(c, 90000, `!!document.querySelector('.sugline')`);
  const msgs3 = await evaluate(c, `JSON.stringify(window.__zfMsgs || [])`);
  console.log('[INFO] 独立题建议:', msgs3, '出现:', got2);
  await shot(c, '10-独立题-整题建议.png', 600);
  const st2 = await panelState(c);
  console.log('[INFO] 独立题(后):', JSON.stringify(st2));

  c.close();
  console.log('\n截图完成：' + OUT + `（总耗时 ${elapsed()}）`);
}
// ★ 看门狗：整条链路 8 分钟还没跑完就强制退出。
//   WebSocket 断线、CDP 无响应这类问题会让 Promise 永远不 settle，
//   没有这一条就只能靠人盯着——上一次「卡死」就是这么来的。
setTimeout(() => {
  console.error('FAIL 看门狗触发：8 分钟未完成，强制退出');
  process.exit(2);
}, 8 * 60 * 1000).unref();

main().catch((e) => { console.error('FAIL', e); process.exit(1); });
