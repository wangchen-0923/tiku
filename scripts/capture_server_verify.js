const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * 服务器部署后真机验收（走 18080 隧道访问 124.220.77.198）。
 *
 * 验证 4 条提示在真实界面消失：
 *   1. 登录页 / 概览页「后端返回的不是本项目约定的 JSON 信封」
 *   2. 概览页「待办统计读取失败」
 *   3. 导入题库页「AI 返回的解析为空」
 *   4. /billing 自定义 Key 页「服务端未配置 ZF_SECRET_KEK」（kekSource=derived 时出现）
 *
 * 做法：真实账号登录 → CDP 逐页 goto → 截图 + 抓 body.innerText →
 *       统计每条错误文案是否出现 → 写 artifacts/server_verify/result.json。
 */
const fs = require('node:fs');
const path = require('node:path');

const BASE = 'http://127.0.0.1:18080';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/server_verify');
fs.mkdirSync(OUT, { recursive: true });

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const js = (v) => JSON.stringify(v);

// 4 条待检错误文案（出现即失败）
const BAD = [
  '不是本项目约定的 JSON 信封',
  '待办统计读取失败',
  'AI 返回的解析为空',
  '服务端未配置 ZF_SECRET_KEK',
];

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
  if (!exe) throw new Error('没找到 Edge/Chrome');
  const child = require('node:child_process').spawn(exe, [
    '--headless=new', '--disable-gpu', '--no-first-run',
    '--remote-debugging-port=9222', '--user-data-dir=' + path.resolve(OUT, 'edge-profile'),
    '--window-size=1440,900', 'about:blank',
  ], { detached: false, stdio: 'ignore' });
  for (let i = 0; i < 50; i++) {
    if (await cdpAlive()) return;
    await sleep(500);
  }
  child.kill();
  throw new Error('Edge 拉起但 9222 未就绪');
}

async function connect() {
  const r = await fetch(BASE, { signal: AbortSignal.timeout(4000) });
  if (!r.ok) throw new Error(`隧道前端 HTTP ${r.status}`);
  await ensureEdge();
  const targets = await (await fetch(`${CDP}/json/list`,
    { signal: AbortSignal.timeout(3000) })).json();
  const page = targets.find((t) => t.type === 'page');
  if (!page) throw new Error('没有可用页面 target');
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((res, rej) => {
    const timer = setTimeout(() => rej(new Error('CDP WS 建连超时')), 15000);
    ws.onopen = () => { clearTimeout(timer); res(); };
    ws.onerror = (ev) => { clearTimeout(timer); rej(new Error(ev?.message || 'ws err')); };
  });
  const c = new Client(ws);
  await c.send('Page.enable'); await c.send('Runtime.enable');
  // 禁缓存：避免浏览器用缓存的旧 index.html 指向旧 chunk（记忆里的坑）
  await c.send('Network.enable').catch(() => {});
  await c.send('Network.setCacheDisabled', { cacheDisabled: true }).catch(() => {});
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

async function goto(c, route) {
  await c.send('Page.navigate', { url: 'about:blank' });
  await sleep(300);
  await c.send('Page.navigate', { url: BASE + route });
  for (let i = 0; i < 80; i++) {
    try { if (await evaluate(c, 'document.readyState') === 'complete') break; } catch (_) {}
    await sleep(150);
  }
  await sleep(1800); // 等 API 请求与 ElMessage 弹层
  return await evaluate(c, 'document.body ? document.body.innerText : ""');
}

async function shot(c, name) {
  const r = await c.send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
  fs.writeFileSync(path.join(OUT, name + '.png'), Buffer.from(r.data, 'base64'));
}

async function fillLogin(c) {
  return await evaluate(c, `(() => {
    const inputs = [...document.querySelectorAll('input')];
    const user = inputs.find((e) => /用户名|账号|username/i.test((e.placeholder||'')+(e.name||'')));
    const pass = inputs.find((e) => e.type === 'password');
    if (!user || !pass) return false;
    const set = (el, v) => {
      const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, v);
      el.dispatchEvent(new Event('input', { bubbles: true }));
    };
    set(user, 'admin'); set(pass, DEV_ADMIN_PASS);
    return true;
  })()`);
}

(async () => {
  const results = [];
  let c;
  try {
    c = await connect();
    console.log('CDP 已连接，隧道前端可达');

    // ① 登录页
    let text = await goto(c, '/login');
    const loginFilled = await fillLogin(c);
    await shot(c, '01-login');
    results.push({ page: '/login', bad: BAD.filter((b) => text.includes(b)), loginFilled });
    console.log('登录页：', results[0].bad.length ? '❌ ' + results[0].bad.join(' / ') : '✅ 无错误文案');

    // 点登录按钮
    await evaluate(c, `(() => {
      const b = [...document.querySelectorAll('button')].find((e) => /登\s*录|登\s*入|login/i.test(e.innerText));
      if (b) b.click(); return !!b;
    })()`);
    await sleep(3000);

    // ② 概览页（登录后默认 /）
    text = await goto(c, '/');
    await shot(c, '02-home');
    results.push({ page: '/', bad: BAD.filter((b) => text.includes(b)),
      hasTodo: text.includes('待办') || text.includes('统计') });
    console.log('概览页：', results[1].bad.length ? '❌ ' + results[1].bad.join(' / ') : '✅ 无错误文案');

    // ③ 题库页
    text = await goto(c, '/questions');
    await shot(c, '03-questions');
    const qHit = (text.match(/共\s*\d+\s*题|题目列表|\d+\s*道题/) || [])[0] || '';
    results.push({ page: '/questions', bad: BAD.filter((b) => text.includes(b)), marker: qHit });
    console.log('题库页：', results[2].bad.length ? '❌ ' + results[2].bad.join(' / ') : '✅ 无错误文案', '/ 标记:', qHit);

    // ④ 导入页（AI 功能所在）
    text = await goto(c, '/import');
    await shot(c, '04-import');
    results.push({ page: '/import', bad: BAD.filter((b) => text.includes(b)) });
    console.log('导入页：', results[3].bad.length ? '❌ ' + results[3].bad.join(' / ') : '✅ 无错误文案');

    // ⑤ Billing 自定义 Key（KEK 警告锚点）——需切到「自定义 Key」tab
    text = await goto(c, '/billing');
    await evaluate(c, `(() => {
      const t = [...document.querySelectorAll('.el-tabs__item, [role=tab]')].find((e) => /自定义 Key/.test(e.innerText));
      if (t) t.click(); return !!t;
    })()`);
    await sleep(1200);
    text = await evaluate(c, 'document.body ? document.body.innerText : ""');
    await shot(c, '05-billing-keys');
    results.push({ page: '/billing(自定义Key)', bad: BAD.filter((b) => text.includes(b)),
      kekWarnGone: !text.includes('服务端未配置 ZF_SECRET_KEK') });
    console.log('Key 页：', results[4].bad.length ? '❌ ' + results[4].bad.join(' / ') : '✅ KEK 警告消失');

    const totalBad = results.reduce((n, r) => n + r.bad.length, 0);
    fs.writeFileSync(path.join(OUT, 'result.json'),
      JSON.stringify({ ts: new Date().toISOString(), totalBad, results }, null, 2));
    console.log('\n==== 总结：' + (totalBad === 0 ? '✅ 4 条提示全部消失' : `❌ 仍有 ${totalBad} 处错误文案`) + ' ====');
    process.exitCode = totalBad === 0 ? 0 : 1;
  } catch (e) {
    console.error('验收脚本异常：', e.message);
    fs.writeFileSync(path.join(OUT, 'result.json'),
      JSON.stringify({ error: e.message, results }, null, 2));
    process.exitCode = 2;
  } finally {
    if (c) c.close();
  }
})();
