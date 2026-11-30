/**
 * 批次 A 验收截图：教师 vs 平台管理员在「概览 / 难度打标 / 知识点补标 / 待仲裁」四处看到的差异。
 *
 * ★ 为什么必须截图：接口返回 0 不等于页面正确。
 *   这一轮改的是「收窄」，最典型的错误是列表空了但卡片还写着数字、
 *   或者空状态把「你还没题目」显示成「系统出错」——只有看页面才发现。
 *
 * 登录不走 UI 填表（教师账号密码不在手边），改为往 localStorage 写
 * 后端直接签发的 access_token：同源前提是先访问一次 /login。
 *
 * 前置：`ssh -N -L 18080:127.0.0.1:80`（见 docs/tech/30 的截图方法备忘）
 */
const fs = require('node:fs');
const path = require('node:path');

const BASE = 'http://127.0.0.1:18080';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/perm_a_screens');

const TOKENS = JSON.parse(fs.readFileSync('D:/tiku/.cache/perm_a_tokens.json', 'utf8'));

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
  // ★ 必须禁缓存：改完前端重拍时，浏览器会用缓存的 index.html 指向**旧的**
  //   chunk。实测就踩过 —— 服务器上的新 chunk 明明含新文案，
  //   截图却还是旧文案，因为入口 HTML 是缓存里的。
  await c.send('Network.enable');
  await c.send('Network.setCacheDisabled', { cacheDisabled: true });
  // 桌面视口：这几页都是表格/卡片，1024 宽会把列挤掉
  await c.send('Emulation.setDeviceMetricsOverride', {
    width: 1440, height: 900, deviceScaleFactor: 1, mobile: false,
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

async function goto(c, route) {
  await c.send('Page.navigate', { url: BASE + route });
  await waitReady(c);
  await sleep(2600);      // 等首屏请求回来（这几页都是接口驱动）
}

async function shot(c, name) {
  const r = await c.send('Page.captureScreenshot', {
    format: 'png', fromSurface: true, captureBeyondViewport: false,
  });
  fs.writeFileSync(path.join(OUT, name), Buffer.from(r.data, 'base64'));
  console.log('[SHOT]', name);
}

/** 把 token 写进 localStorage。★ 必须先处在同源页面，否则写的是 about:blank。 */
async function login(c, token) {
  await goto(c, '/login');
  await evaluate(c, `
    localStorage.setItem('zf.access_token', ${js(token)});
    localStorage.setItem('zf.refresh_token', '');
    true
  `);
}

async function run(who, token, prefix) {
  const c = await connect();
  await login(c, token);
  const steps = [
    ['/', `${prefix}-01-home`],
    ['/questions/mark-difficulty', `${prefix}-02-mark-difficulty`],
    ['/questions/mark-knowledge', `${prefix}-03-mark-knowledge`],
    ['/sheets/scan', `${prefix}-04-scan`],
  ];
  for (const [route, name] of steps) {
    await goto(c, route);
    await shot(c, name + '.png');
    // 顺手把页面上的关键数字抓出来，和接口断言对照（图会被人工复核，数字用于自检）
    const text = await evaluate(c, 'document.body.innerText.slice(0, 1200)');
    fs.writeFileSync(path.join(OUT, name + '.txt'), text, 'utf8');
  }
  await evaluate(c, "localStorage.removeItem('zf.access_token'); true");
  c.ws.close();
}

(async () => {
  fs.mkdirSync(OUT, { recursive: true });
  await run('teacher', TOKENS.spr123, 'teacher');
  await run('admin', TOKENS.admin, 'admin');
  console.log('DONE');
})().catch((e) => { console.error('FAIL', e); process.exit(1); });
