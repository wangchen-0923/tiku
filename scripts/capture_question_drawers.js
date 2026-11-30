const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * 题库抽屉改版 · 真实界面验收截图（2026-11-22）
 * 覆盖：新建题目（选项卡片、题干配图、填空多空、整题小问）+ AI 生题表单。
 */
const fs = require('node:fs');
const path = require('node:path');

const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/question_drawer_redesign');

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const js = (v) => JSON.stringify(v);

class Client {
  constructor(ws) {
    this.ws = ws;
    this.seq = 0;
    this.pending = new Map();
    ws.onmessage = (ev) => {
      const m = JSON.parse(ev.data);
      if (m.id && this.pending.has(m.id)) {
        const p = this.pending.get(m.id);
        this.pending.delete(m.id);
        m.error ? p.reject(new Error(JSON.stringify(m.error))) : p.resolve(m.result);
      }
    };
  }
  send(method, params = {}) {
    const id = ++this.seq;
    return new Promise((res, rej) => {
      this.pending.set(id, { resolve: res, reject: rej });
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
        await new Promise((r, j) => { ws.onopen = r; ws.onerror = j; });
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
  const r = await c.send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
  if (r.exceptionDetails) {
    throw new Error(r.exceptionDetails.text + ' :: ' + (r.exceptionDetails.exception?.description || ''));
  }
  return r.result.value;
}

async function goto(c, route) {
  await c.send('Page.navigate', { url: BASE + route });
  for (let i = 0; i < 100; i++) {
    if ((await evaluate(c, 'document.readyState')) === 'complete') break;
    await sleep(150);
  }
  await sleep(2000);
}

async function waitFor(c, expression, desc, timeoutMs = 20000) {
  const end = Date.now() + timeoutMs;
  while (Date.now() < end) {
    if (await evaluate(c, expression)) return;
    await sleep(250);
  }
  throw new Error('等待超时：' + desc);
}

function assert(v, msg) {
  if (!v) throw new Error('断言失败：' + msg);
  console.log('[OK]', msg);
}

async function setPlaceholder(c, placeholder, value) {
  const ok = await evaluate(c, `(() => {
    const el = [...document.querySelectorAll('input,textarea')]
      .find((e) => e.getAttribute('placeholder') === ${js(placeholder)});
    if (!el) return false;
    const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, ${js(value)});
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
    return true;
  })()`);
  if (!ok) throw new Error('找不到输入框：' + placeholder);
  await sleep(300);
}

async function clickText(c, selector, text) {
  const ok = await evaluate(c, `(() => {
    const el = [...document.querySelectorAll(${js(selector)})]
      .find((e) => e.textContent.trim().includes(${js(text)}));
    if (!el) return false;
    el.click();
    return true;
  })()`);
  if (!ok) throw new Error(`找不到可点击元素：${selector} / ${text}`);
  await sleep(800);
}

async function shot(c, name) {
  const r = await c.send('Page.captureScreenshot', { format: 'png', fromSurface: true });
  fs.writeFileSync(path.join(OUT, name), Buffer.from(r.data, 'base64'));
  console.log('[SHOT]', name);
}

async function login(c) {
  await goto(c, '/');
  await evaluate(c, "localStorage.removeItem('zf.access_token'); localStorage.removeItem('zf.refresh_token'); true");
  await goto(c, '/login');
  await sleep(700);
  await setPlaceholder(c, '请输入用户名', 'admin');
  await setPlaceholder(c, '请输入密码', DEV_ADMIN_PASS);
  await clickText(c, 'button', '登录');
  await sleep(2400);
  const token = await evaluate(c, "localStorage.getItem('zf.access_token') || ''");
  assert(Boolean(token), '登录成功');
}

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const c = await connect();
  await c.send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 1000, deviceScaleFactor: 1, mobile: false });
  await login(c);

  // ── 1. 新建题目：选项卡片 + 题干配图 ──
  await goto(c, '/questions');
  await waitFor(c, 'document.querySelectorAll(".qb-table .el-table__row").length > 0', '题库加载');
  await clickText(c, 'button', '新建题目');
  await waitFor(c, '!!document.querySelector(".el-drawer")', '新建抽屉打开');
  await waitFor(c, 'document.querySelectorAll(".optcard").length > 0', '选项卡片渲染');

  const base = await evaluate(c, `(() => ({
    cards: document.querySelectorAll('.optcard').length,
    slots: document.querySelectorAll('.optcard__slot').length,
    stemFig: document.body.innerText.includes('题干配图'),
    difficulty: [...document.querySelectorAll('.el-form-item__label')].some(l => l.innerText.includes('难度')),
    drawType: [...document.querySelectorAll('.el-radio')].some(r => r.innerText.includes('作图题')),
  }))()`);
  assert(base.cards === 4, `选择题默认 4 张选项卡片（实际 ${base.cards}）`);
  assert(base.slots === 4, '每张卡片都有配图槽位');
  assert(base.stemFig, '题干配图入口存在');
  assert(base.difficulty, '难度选择存在');
  assert(base.drawType, '题型含「作图题」');
  await shot(c, '01-新建题目-选项卡片与题干配图.png');

  // ── 2. 填空：题干两个空 → 两个答案框 ──
  await clickText(c, '.el-radio', '填空题');
  await sleep(700);
  await setPlaceholder(
    c,
    '题干。公式用 $…$ 包起来（如 $\\frac{1}{2}$）；填空题的空位用 8 个下划线 ________ 标记',
    '齿轮传动的失效形式有轮齿________和齿面________。',
  );
  await waitFor(c, 'document.body.innerText.includes("第 2 空")', '第二个空位答案框出现');
  const blanks = await evaluate(c, `[...document.querySelectorAll('.qc__row')].filter(r => r.innerText.includes('空')).length`);
  assert(blanks >= 2, `填空题按题干空位生成答案框（${blanks} 个）`);
  await shot(c, '02-填空题-多空答案.png');

  // ── 3. 分析题：整题小问 ──
  await clickText(c, '.el-radio', '分析题');
  await sleep(800);
  const subs = await evaluate(c, 'document.body.innerText.includes("小问")');
  assert(subs, '分析题出现小问录入区');
  await shot(c, '03-分析题-整题小问.png');

  // 关抽屉
  await c.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
  await c.send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
  await sleep(900);

  // ── 4. AI 生题表单 ──
  await clickText(c, 'button', 'AI 生题');
  await waitFor(c, 'document.body.innerText.includes("知识点")', 'AI 生题抽屉打开');
  await sleep(600);
  const ai = await evaluate(c, `(() => ({
    hasDraftPre: document.body.innerText.includes('生成的是草稿，需审核后才能组卷'),
    count: !!document.querySelector('.el-input-number'),
    difficulty: [...document.querySelectorAll('.el-form-item__label')].some(l => l.innerText.includes('难度')),
  }))()`);
  assert(!ai.hasDraftPre, '提交前的「生成的是草稿」预告已移除');
  assert(ai.count, '数量步进器存在');
  assert(ai.difficulty, '难度选择存在');
  await shot(c, '04-AI生题-表单.png');

  console.log('\n全部断言通过，截图目录：', OUT);
  process.exit(0);
}

main().catch((e) => {
  console.error('[FAIL]', e.message);
  process.exit(1);
});
