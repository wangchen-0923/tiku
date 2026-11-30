const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * 题库主页面改版 · 真实界面验收截图（2026-11-22）
 *
 * 走真实登录 + 真实接口，逐步断言「界面确实处于预期状态」，
 * 不靠肉眼只看截图。任一步失败立即抛错，不出半套图。
 */
const fs = require('node:fs');
const path = require('node:path');

const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/question_bank_redesign');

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
  for (let i = 0; i < 40; i++) {
    try {
      const targets = await (await fetch(`${CDP}/json/list`)).json();
      const page = targets.find((t) => t.type === 'page');
      if (page) {
        const ws = new WebSocket(page.webSocketDebuggerUrl);
        await new Promise((resolve, reject) => {
          ws.onopen = resolve;
          ws.onerror = reject;
        });
        const c = new Client(ws);
        await c.send('Page.enable');
        await c.send('Runtime.enable');
        return c;
      }
    } catch (_) {}
    await sleep(400);
  }
  throw new Error('CDP 连接失败');
}

async function evaluate(c, expression) {
  const r = await c.send('Runtime.evaluate', {
    expression,
    returnByValue: true,
    awaitPromise: true,
  });
  if (r.exceptionDetails) {
    throw new Error(
      r.exceptionDetails.text +
        ' :: ' +
        JSON.stringify(r.exceptionDetails.exception?.description || ''),
    );
  }
  return r.result.value;
}

async function goto(c, route) {
  await c.send('Page.navigate', { url: BASE + route });
  for (let i = 0; i < 100; i++) {
    const s = await evaluate(c, 'document.readyState');
    if (s === 'complete') break;
    await sleep(150);
  }
  await sleep(2200);
}

async function waitText(c, text, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const ok = await evaluate(
      c,
      `document.body && document.body.innerText.includes(${js(text)})`,
    );
    if (ok) return;
    await sleep(200);
  }
  throw new Error(`等待文本失败：${text}`);
}

function assert(v, msg) {
  if (!v) throw new Error('断言失败：' + msg);
  console.log('[OK]', msg);
}

/** 轮询直到表达式为真（异步数据到达，不能只看某个静态文案） */
async function waitFor(c, expression, desc, timeoutMs = 20000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await evaluate(c, expression)) return;
    await sleep(250);
  }
  throw new Error(`等待超时：${desc}`);
}

async function setPlaceholder(c, placeholder, value) {
  const ok = await evaluate(
    c,
    `(() => {
      const el = [...document.querySelectorAll('input,textarea')]
        .find((e) => e.getAttribute('placeholder') === ${js(placeholder)});
      if (!el) return false;
      const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, ${js(value)});
      el.dispatchEvent(new Event('input', { bubbles: true }));
      el.dispatchEvent(new Event('change', { bubbles: true }));
      return true;
    })()`,
  );
  if (!ok) throw new Error(`找不到输入框：${placeholder}`);
  await sleep(300);
}

async function clickText(c, selector, text) {
  const ok = await evaluate(
    c,
    `(() => {
      const el = [...document.querySelectorAll(${js(selector)})]
        .find((e) => e.textContent.trim().includes(${js(text)}));
      if (!el) return false;
      el.click();
      return true;
    })()`,
  );
  if (!ok) throw new Error(`找不到可点击元素：${selector} / ${text}`);
  await sleep(900);
}

async function shot(c, name) {
  const r = await c.send('Page.captureScreenshot', {
    format: 'png',
    fromSurface: true,
    captureBeyondViewport: false,
  });
  fs.writeFileSync(path.join(OUT, name), Buffer.from(r.data, 'base64'));
  console.log('[SHOT]', name);
}

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const c = await connect();
  await c.send('Emulation.setDeviceMetricsOverride', {
    width: 1440,
    height: 1000,
    deviceScaleFactor: 1,
    mobile: false,
  });

  // ── 登录 ──
  await goto(c, '/');
  await evaluate(
    c,
    "localStorage.removeItem('zf.access_token'); localStorage.removeItem('zf.refresh_token'); true",
  );
  await goto(c, '/login');
  await sleep(800);
  await setPlaceholder(c, '请输入用户名', 'admin');
  await setPlaceholder(c, '请输入密码', DEV_ADMIN_PASS);
  await clickText(c, 'button', '登录');
  await sleep(2600);
  const token = await evaluate(c, "localStorage.getItem('zf.access_token') || ''");
  assert(Boolean(token), '登录成功（拿到访问令牌）');

  // ── 1. 私有题库默认态：概览卡 + 筛选 + 行内直读 ──
  await goto(c, '/questions');
  await waitText(c, '可组卷');
  await waitText(c, '难度未标注');
  await waitFor(
    c,
    'document.querySelectorAll(".qb-table .el-table__row").length > 0',
    '列表数据到达',
  );
  await waitFor(
    c,
    `[...document.querySelectorAll('.metric__n')].every(e => e.innerText.trim() !== '—')`,
    '概览卡计数到达',
  );

  const body1 = await evaluate(c, 'document.body.innerText');
  assert(body1.includes('待审核'), '概览卡「待审核」在页面上');
  assert(body1.includes('配图待确认'), '概览卡「配图待确认」在页面上');
  assert(!body1.includes('题库难度没有分层'), '旧的大段难度告警已移除');
  assert(!body1.includes('公共题库：平台审核通过的题目'), '旧的公共库说明横幅已移除');

  const metrics = await evaluate(
    c,
    `[...document.querySelectorAll('.metric')].map(el => el.innerText.replace(/\\s+/g,' ').trim())`,
  );
  assert(metrics.length === 4, `概览卡共 4 张（实际 ${metrics.length}）`);
  console.log('      卡片内容：', metrics.join(' | '));

  const rowCount = await evaluate(
    c,
    'document.querySelectorAll(".qb-table .el-table__row").length',
  );
  assert(rowCount > 0, `列表有真实题目行（${rowCount} 行）`);
  const chipsBefore = await evaluate(
    c,
    '[...document.querySelectorAll(".chips-bar .el-tag")].map(e => e.innerText.trim())',
  );
  assert(chipsBefore.includes('只看可组卷'), '默认筛选以 chip 显示（只看可组卷）');
  await shot(c, '01-私有题库-默认态.png');

  // ── 2. 概览卡直达：点「待审核」→ 草稿筛选 ──
  await clickText(c, 'button.metric', '待审核');
  await waitFor(
    c,
    `(() => {
      const rows = [...document.querySelectorAll('.qb-table .el-table__row')];
      if (!rows.length) return false;
      return rows.every(r => (r.querySelectorAll('td')[4]?.innerText || '').trim() === '草稿');
    })()`,
    '待审核筛选生效（每行状态=草稿）',
  );
  const chipsDraft = await evaluate(
    c,
    '[...document.querySelectorAll(".chips-bar .el-tag")].map(e => e.innerText.trim())',
  );
  assert(chipsDraft.includes('草稿'), '点「待审核」后出现「草稿」筛选 chip');
  const statusCol = await evaluate(
    c,
    `(() => {
      const rows = [...document.querySelectorAll('.qb-table .el-table__row')];
      return rows.map(r => (r.querySelectorAll('td')[4]?.innerText || '').trim());
    })()`,
  );
  assert(statusCol.length > 0, `过滤后有行（${statusCol.length} 行）`);
  await shot(c, '02-待审核引导筛选.png');

  // ── 3. 清空筛选 + 更多筛选展开 ──
  await clickText(c, 'button', '清空');
  await waitFor(
    c,
    `![...document.querySelectorAll('.chips-bar .el-tag')].some(e => e.innerText.trim() === '草稿')`,
    '草稿筛选 chip 已移除',
  );
  await clickText(c, 'button', '更多筛选');
  await sleep(600);
  const moreVisible = await evaluate(
    c,
    '!!document.querySelector(".more-bar")',
  );
  assert(moreVisible, '「更多筛选」展开后出现状态/配图勾选项');
  await shot(c, '03-更多筛选展开.png');
  await clickText(c, 'button', '更多筛选');
  await sleep(400);

  // ── 4. 卡片视图 ──
  await clickText(c, '.viewseg button', '卡片');
  await waitFor(c, 'document.querySelectorAll(".qcard").length > 0', '卡片渲染完成');
  const cardCount = await evaluate(c, 'document.querySelectorAll(".qcard").length');
  assert(cardCount > 0, `卡片视图有真实卡片（${cardCount} 张）`);
  await shot(c, '04-卡片视图.png');

  // ── 5. 卡片勾选 → 批量浮条 ──
  await evaluate(
    c,
    `(() => {
      const cb = document.querySelector('.qcard .el-checkbox');
      if (!cb) return false;
      cb.click();
      return true;
    })()`,
  );
  await sleep(700);
  const batchText = await evaluate(
    c,
    'document.querySelector(".batchbar")?.innerText.replace(/\\s+/g," ").trim() || ""',
  );
  assert(batchText.includes('已选'), `勾选后出现批量浮条（${batchText}）`);
  await shot(c, '05-卡片勾选-批量浮条.png');

  // ── 6. 回列表 + 打开详情抽屉 ──
  await clickText(c, '.viewseg button', '列表');
  await sleep(800);
  await evaluate(
    c,
    `(() => {
      const row = document.querySelector('.qb-table .el-table__row');
      if (!row) return false;
      row.querySelector('.stem-link')?.click() || row.click();
      return true;
    })()`,
  );
  await sleep(1600);
  await waitFor(c, '!!document.querySelector(".el-drawer")', '详情抽屉打开');
  const drawerOpen = await evaluate(
    c,
    '!!document.querySelector(".el-drawer")',
  );
  assert(drawerOpen, '点击题目行打开详情抽屉');
  await shot(c, '06-详情抽屉.png');
  await c.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
  await c.send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
  await sleep(800);

  // ── 7. 公共题库只读 ──
  await clickText(c, '.el-tabs__item', '公共题库');
  await waitFor(
    c,
    `document.querySelector('.list-head__t')?.innerText.trim() === '公共题库'`,
    '切到公共题库',
  );
  await sleep(900);
  const pub = await evaluate(
    c,
    `(() => {
      const rows = document.querySelectorAll('.qb-table .el-table__row').length;
      const selCol = [...document.querySelectorAll('.qb-table th')]
        .some(th => th.querySelector('.el-checkbox'));
      const dl = document.body.innerText.includes('下载到本校');
      return { rows, selCol, dl };
    })()`,
  );
  assert(!pub.selCol, '公共题库没有勾选列');
  assert(pub.dl || pub.rows === 0, '公共题库行内只有「下载到本校」动作');
  await shot(c, '07-公共题库只读.png');

  console.log('\n全部断言通过，截图目录：', OUT);
  process.exit(0);
}

main().catch((e) => {
  console.error('[FAIL]', e.message);
  process.exit(1);
});
