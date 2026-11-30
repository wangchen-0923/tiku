/**
 * 批次 A/B/C 复核验收截图：管理员日常列表不混合 / 资产页显式看人 /
 * 公共题下载两步绑定。
 *
 * ★ 为什么必须截图：这一轮有三处「接口数字对了，但界面还是旧口径」——
 *   资产页是新增的、下载弹窗刚改成两步、管理员的题库列表刚收窄。
 *   断言只能证明接口，证明不了「页面上写的是不是那件事」。
 *
 * 用法（先起 Edge：--remote-debugging-port=9222）：
 *   BASE=http://127.0.0.1:5173 OUT=D:/tiku/artifacts/abc_gaps_screens \
 *   TOKENS=D:/tiku/.cache/abc_gaps_tokens.json node scripts/capture_abc_gaps.js
 */
const fs = require('node:fs');
const path = require('node:path');

const BASE = process.env.BASE || 'http://127.0.0.1:5173';
const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const OUT = path.resolve(process.env.OUT || 'D:/tiku/artifacts/abc_gaps_screens');
const TOKENS = JSON.parse(
  fs.readFileSync(process.env.TOKENS || 'D:/tiku/.cache/abc_gaps_tokens.json', 'utf8'),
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
  const text = await evaluate(c, 'document.body.innerText.slice(0, 4000)');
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

/** 点击第 n 个 innerText 含 needle 的元素（默认 button）。 */
async function clickText(c, needle, index = 0, selector = 'button, .el-tabs__item, a') {
  return evaluate(c, `(() => {
    const nodes = [...document.querySelectorAll(${js(selector)})];
    const hits = nodes.filter((n) => (n.innerText || '').trim().includes(${js(needle)}));
    if (!hits[${index}]) return 'NOT_FOUND:' + hits.length;
    hits[${index}].click();
    return 'OK:' + hits.length;
  })()`);
}

async function runAdmin() {
  const c = await connect();
  await login(c, TOKENS.admin);

  // 1. 管理员日常题库：只能看到自己的 3 道（不是全校 1993 道）
  await goto(c, '/questions', 4000);
  await shot(c, 'admin-01-questions-own-only');

  // 2. 管理员日常试卷：只有自己的 11 张
  await goto(c, '/papers', 3600);
  await shot(c, 'admin-02-papers-own-only');

  // 3. 资产管理：显式选一位教师，才看到他的资产（只读）
  await goto(c, '/admin-assets', 4000);
  await shot(c, 'admin-03-assets-list');
  // ★ 资产页左侧是自定义卡片列表（`.am__row`），不是 el-table ——
  //   用 `tr` 选会一个都点不到（NOT_FOUND:0），然后截出一张右侧空白的图。
  // ★ 按用户名找行不够稳：本地是 e2e-teacher、服务器是 spr123。
  //   资产页的语义就是「选一位」，点第一个即可。
  const rowText = process.env.ASSET_ROW_TEXT || '';
  const clicked = rowText
    ? await clickText(c, rowText, 0, '.am__row')
    : await clickText(c, '题', 0, '.am__row');
  console.log('  资产页选教师：', clicked);
  await sleep(2600);
  await shot(c, 'admin-04-assets-teacher-detail');

  await evaluate(c, "localStorage.removeItem('zf.access_token'); true");
  c.ws.close();
}

async function runTeacher() {
  // ★ 服务器只签了 admin 的 token。没有教师 token 时必须**直接跳过**，
  //   否则会带着空 token 落到登录页，截出一张「看起来很正常的登录页」
  //   冒充教师端（本轮就踩了：两张图都只有 18KB，内容全是用户名/密码）。
  if (!TOKENS.teacher) {
    console.log('  跳过教师端：没有教师 token');
    return;
  }
  const c = await connect();
  await login(c, TOKENS.teacher);

  // 4. 公共题库 → 下载弹窗（两步：选课程 + 把原题考点映射到自己的树上）
  await goto(c, '/questions?bank=public', 4200);
  await shot(c, 'teacher-01-public-bank');
  const r = await clickText(c, '下载', 0);
  console.log('  点下载：', r);
  if (String(r).startsWith('OK')) {
    await sleep(2600);
    await shot(c, 'teacher-02-download-bind');
  } else {
    // ★ 服务器公共库还没有已审核的题 → 没有「下载」按钮。
    //   这不是缺陷，如实说明，不截一张空弹窗冒充。
    console.log('  跳过下载弹窗：公共题库没有可下载的题');
  }

  await evaluate(c, "localStorage.removeItem('zf.access_token'); true");
  c.ws.close();
}

(async () => {
  await runAdmin();
  await runTeacher();
  console.log('done ->', OUT);
})().catch((e) => {
  console.error('FAILED', e);
  process.exit(1);
});
