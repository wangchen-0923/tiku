/**
 * 批次 B 验收截图：知识库归属/共享（三 Tab、挂载弹窗、审核）+ 资产管理页（D1）。
 *
 * ★ 为什么必须截图：这一轮改的是「归属」——最典型的错误不是接口报错，
 *   而是**页面看起来正常但东西是错的**：教师打开知识体系页仍看到全校那棵树、
 *   公共课程库的按钮点了没反应、资产页计数全是「—」。
 *   接口 200 / 类型检查通过 / 构建成功，都看不出这些。
 *
 * ★ 登录不走填表：往 localStorage 写后端直接签发的 access_token。
 *   同源前提是先访问一次 /login，否则写的是 about:blank。
 *
 * 用法（先起 Edge：--remote-debugging-port=9222）：
 *   BASE=http://127.0.0.1:5173 OUT=D:/tiku/artifacts/batch_b_screens \
 *   TOKENS=D:/tiku/.cache/batch_b_tokens.json node scripts/capture_batch_b_screens.js
 */
const fs = require('node:fs');
const path = require('node:path');

const BASE = process.env.BASE || 'http://127.0.0.1:5173';
const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const OUT = path.resolve(process.env.OUT || 'D:/tiku/artifacts/batch_b_screens');
const TOKENS = JSON.parse(
  fs.readFileSync(process.env.TOKENS || 'D:/tiku/.cache/batch_b_tokens.json', 'utf8'),
);

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const js = (v) => JSON.stringify(v);

class Client {
  constructor(ws) {
    this.ws = ws;
    this.seq = 0;
    this.pending = new Map();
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
  if (!page) throw new Error('没有可连接的浏览器页面');
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    ws.onopen = resolve;
    ws.onerror = reject;
  });
  const c = new Client(ws);
  await c.send('Page.enable');
  await c.send('Runtime.enable');
  // ★ 禁缓存：改完前端重拍时浏览器会拿旧的 index.html 指向旧 chunk，
  //   截图里还是旧文案，而服务器上的新 chunk 明明是对的。
  await c.send('Network.enable');
  await c.send('Network.setCacheDisabled', { cacheDisabled: true });
  await c.send('Emulation.setDeviceMetricsOverride', {
    width: 1440, height: 920, deviceScaleFactor: 1, mobile: false,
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

async function waitReady(c) {
  for (let i = 0; i < 80; i++) {
    try {
      if (await evaluate(c, 'document.readyState') === 'complete') return;
    } catch (_) { /* 导航中取不到文档，继续等 */ }
    await sleep(150);
  }
  throw new Error('页面加载超时');
}

async function goto(c, route, settle = 2600) {
  await c.send('Page.navigate', { url: BASE + route });
  await waitReady(c);
  await sleep(settle);
}

async function shot(c, name) {
  const r = await c.send('Page.captureScreenshot', {
    format: 'png', fromSurface: true, captureBeyondViewport: false,
  });
  fs.writeFileSync(path.join(OUT, `${name}.png`), Buffer.from(r.data, 'base64'));
  // 顺手存一份页面文字：图要人看，文字用于自动比对「空态有没有写错话」
  const text = await evaluate(c, 'document.body.innerText.slice(0, 2500)');
  fs.writeFileSync(path.join(OUT, `${name}.txt`), text, 'utf8');
  console.log('[SHOT]', name);
}

/** 点「文字包含 text」的第一个可见元素（按钮 / Tab / 列表行都走这个）。 */
async function clickText(c, selector, text, wait = 1800) {
  const ok = await evaluate(c, `(() => {
    const els = [...document.querySelectorAll(${js(selector)})];
    const t = ${js(text)};
    const el = els.find((e) => e.innerText && e.innerText.includes(t)
      && e.offsetParent !== null);
    if (!el) return false;
    el.click();
    return true;
  })()`);
  if (!ok) throw new Error(`点不到「${text}」（选择器 ${selector}）`);
  await sleep(wait);
}

async function login(c, token) {
  await goto(c, '/login', 1200);
  await evaluate(c, `
    localStorage.setItem('zf.access_token', ${js(token)});
    localStorage.setItem('zf.refresh_token', '');
    true
  `);
}

async function runAdmin() {
  const c = await connect();
  await login(c, TOKENS.admin);

  // ── 设置页：资产管理入口在不在 ──
  await goto(c, '/settings');
  await shot(c, 'admin-01-settings-entry');

  // ── 资产页：先空态（不选人就不该有内容）──
  await goto(c, '/admin-assets', 3200);
  await shot(c, 'admin-02-assets-empty');

  // ── 选第一位教师：汇总 + 题目页签 ──
  await clickText(c, 'button.am__row', '', 2600);
  await shot(c, 'admin-03-assets-teacher-questions');

  await clickText(c, '.el-tabs__item', '试卷', 2200);
  await shot(c, 'admin-04-assets-papers');

  await clickText(c, '.el-tabs__item', '课程', 2200);
  await shot(c, 'admin-05-assets-courses');

  await clickText(c, '.el-tabs__item', '班级', 2200);
  await shot(c, 'admin-06-assets-classrooms');

  // ── 知识体系管理：三 Tab ──
  await goto(c, '/knowledge/manage', 3600);
  await shot(c, 'admin-07-km-mine');

  await clickText(c, '.el-radio-button__inner', '公共课程库', 2600);
  await shot(c, 'admin-08-km-public');

  await clickText(c, '.el-radio-button__inner', '待审核', 2400);
  await shot(c, 'admin-09-km-review');

  await evaluate(c, "localStorage.removeItem('zf.access_token'); true");
  c.ws.close();
}

async function runTeacher() {
  const c = await connect();
  await login(c, TOKENS.teacher);

  await goto(c, '/knowledge/manage', 3600);
  await shot(c, 'teacher-01-km-mine');

  await clickText(c, '.el-radio-button__inner', '公共课程库', 2600);
  await shot(c, 'teacher-02-km-public');

  // ── 挂载弹窗：这是整个批次 B 最关键的交互 ──
  await clickText(c, 'button', '挂载', 2600);
  await shot(c, 'teacher-03-mount-dialog');

  await evaluate(c, "localStorage.removeItem('zf.access_token'); true");
  c.ws.close();
}

(async () => {
  fs.mkdirSync(OUT, { recursive: true });
  await runAdmin();
  await runTeacher();
  console.log('DONE');
})().catch((e) => { console.error('FAIL', e); process.exit(1); });
