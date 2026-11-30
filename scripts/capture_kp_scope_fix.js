/**
 * V-173 验收截图：知识点补标 / 概览无题知识点 / 健康度必须只看「自己的树」。
 *
 * ★ 为什么必须截图：这一轮改的全是**口径**——
 *   接口 200、数字是真实存在的数字，只是它属于别人。
 *   类型检查与单测都看不出「教师页面上有平台管理员的 262 个知识点」。
 *
 * 用法（先起 Edge：--remote-debugging-port=9222）：
 *   BASE=http://127.0.0.1:5173 OUT=D:/tiku/artifacts/kp_scope_screens \
 *   TOKENS=D:/tiku/.cache/kp_scope_tokens.json node scripts/capture_kp_scope_fix.js
 */
const fs = require('node:fs');
const path = require('node:path');

const BASE = process.env.BASE || 'http://127.0.0.1:5173';
const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const OUT = path.resolve(process.env.OUT || 'D:/tiku/artifacts/kp_scope_screens');
const TOKENS = JSON.parse(
  fs.readFileSync(process.env.TOKENS || 'D:/tiku/.cache/kp_scope_tokens.json', 'utf8'),
);

fs.mkdirSync(OUT, { recursive: true });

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

async function goto(c, route, settle = 2800) {
  await c.send('Page.navigate', { url: BASE + route });
  await waitReady(c);
  await sleep(settle);
}

async function shot(c, name) {
  const r = await c.send('Page.captureScreenshot', {
    format: 'png', fromSurface: true, captureBeyondViewport: false,
  });
  fs.writeFileSync(path.join(OUT, `${name}.png`), Buffer.from(r.data, 'base64'));
  const text = await evaluate(c, 'document.body.innerText.slice(0, 3000)');
  fs.writeFileSync(path.join(OUT, `${name}.txt`), text, 'utf8');
  console.log('[SHOT]', name);
}

async function login(c, token) {
  await goto(c, '/login', 1200);
  await evaluate(c, `
    localStorage.setItem('zf.access_token', ${js(token)});
    localStorage.setItem('zf.refresh_token', '');
    true
  `);
}

async function runTeacher() {
  if (!TOKENS.teacher) return;
  const c = await connect();
  await login(c, TOKENS.teacher);

  // ── 1. 知识点补标：课程必须是「自己的」，左栏不能有平台账户的树 ──
  await goto(c, '/questions/mark-knowledge', 4200);
  await shot(c, 'teacher-01-kp-mark');

  // ── 2. 概览（首页）：无题知识点卡 ──
  await goto(c, '/', 3200);
  await shot(c, 'teacher-02-home');

  // ── 3. 知识体系：健康度概览 ──
  await goto(c, '/knowledge', 3600);
  await shot(c, 'teacher-03-knowledge-health');

  await evaluate(c, "localStorage.removeItem('zf.access_token'); true");
  c.ws.close();
}

async function runAdmin() {
  if (!TOKENS.admin) return;
  const c = await connect();
  await login(c, TOKENS.admin);

  // 管理员日常也只看自己的：他名下是那两门公共课程
  await goto(c, '/questions/mark-knowledge', 4200);
  await shot(c, 'admin-01-kp-mark');

  await goto(c, '/', 3200);
  await shot(c, 'admin-02-home');

  await evaluate(c, "localStorage.removeItem('zf.access_token'); true");
  c.ws.close();
}

async function runEmptyTeacher() {
  if (!TOKENS.empty_teacher) return;
  const c = await connect();
  await login(c, TOKENS.empty_teacher);
  // 一门自己的课都没有：必须落到空态引导，而不是拿别人的树顶上
  await goto(c, '/questions/mark-knowledge', 3600);
  await shot(c, 'empty-teacher-01-kp-mark');
  await evaluate(c, "localStorage.removeItem('zf.access_token'); true");
  c.ws.close();
}

(async () => {
  await runTeacher();
  await runAdmin();
  await runEmptyTeacher();
  console.log('done ->', OUT);
})().catch((e) => {
  console.error('FAILED', e);
  process.exit(1);
});
