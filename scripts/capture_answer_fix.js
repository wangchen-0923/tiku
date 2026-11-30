const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * 「阅卷时更正标准答案」的真实界面验收（2026-11-21）。
 *
 * 用法：
 *   1) Edge 带调试端口启动过（--remote-debugging-port=9222）
 *   2) node scripts/capture_answer_fix.js
 *
 * ★ 数据前提：作业 3277 第 31 题（FILL_BLANK，1 空，原答案 `70~80`）。
 *   脚本会**真实改写这道题的卷面答案**（加两条同义写法），
 *   只动这份演示作业，不影响任何真实班级。
 *
 * ★★ 为什么必须真点：接口 200 无法证明「弹窗预填的是结构化答案」、
 *   「保存后右栏换了文本」、「再打开时同义写法还在」。这三条正是
 *   「编辑一次答案就丢一个」那类缺陷的藏身处。
 */
const fs = require('node:fs');
const path = require('node:path');

const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/answer_fix_screens');
const ASSIGN_ID = 3277;
const ITEM_SEQ = 31;
/** 追加的同义写法（卷面原答案是 70~80） */
const EXTRA = '70-80/70到80';

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const js = (v) => JSON.stringify(v);
const log = (...a) => console.log(...a);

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
}
async function connect() {
  const targets = await (await fetch(`${CDP}/json/list`)).json();
  const page = targets.find((t) => t.type === 'page');
  if (!page) throw new Error('没有可用的 page target，先启动 Edge 调试端口');
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
  const c = new Client(ws);
  await c.send('Page.enable');
  await c.send('Runtime.enable');
  return c;
}
async function evaluate(c, expression) {
  const r = await c.send('Runtime.evaluate', {
    expression, returnByValue: true, awaitPromise: true,
  });
  if (r.exceptionDetails) {
    throw new Error(r.exceptionDetails.text + ' :: '
      + (r.exceptionDetails.exception?.description || ''));
  }
  return r.result.value;
}
async function waitFor(c, expr, ms = 20000) {
  const t0 = Date.now();
  while (Date.now() - t0 < ms) {
    try { if (await evaluate(c, expr)) return Date.now() - t0; } catch (_) { /* 导航中 */ }
    await sleep(100);
  }
  return -1;
}
async function goto(c, route, waitExpr) {
  await c.send('Page.navigate', { url: BASE + route });
  await waitFor(c, 'document.readyState === "complete"', 20000);
  if (waitExpr) await waitFor(c, waitExpr, 20000);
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
async function clickText(c, text, selector = 'button', scope = 'document') {
  const ok = await evaluate(c, `(() => {
    const root = ${scope === 'dialog'
      ? '[...document.querySelectorAll(".el-dialog")].find(d => d.offsetParent !== null) || document'
      : 'document'};
    const el = [...root.querySelectorAll(${js(selector)})]
      .find((e) => (e.textContent || '').trim().includes(${js(text)})
                   && e.offsetParent !== null);
    if (!el) return false;
    el.scrollIntoView({ block: 'center' });
    el.click();
    return true;
  })()`);
  if (!ok) throw new Error(`找不到可点击元素：${text}`);
  await sleep(350);
}
async function shot(c, name) {
  await sleep(700);
  const r = await c.send('Page.captureScreenshot', {
    format: 'png', fromSurface: true, captureBeyondViewport: false,
  });
  fs.mkdirSync(OUT, { recursive: true });
  fs.writeFileSync(path.join(OUT, name), Buffer.from(r.data, 'base64'));
  log('  [SHOT]', name);
}

const steps = [];
async function step(name, fn) {
  log(`\n=== ${name} ===`);
  const t0 = Date.now();
  try {
    const data = await fn();
    steps.push({ name, ok: true, ms: Date.now() - t0, data });
    log('  ->', JSON.stringify(data));
  } catch (e) {
    steps.push({ name, ok: false, ms: Date.now() - t0, error: String(e.message || e) });
    log('  !! ', e.message || e);
    throw e;
  }
}

/** 右栏「参考答案」文本 + 更正按钮是否可用. */
const refFacts = (c) => evaluate(c, `(() => {
  const box = document.querySelector('.refbox');
  const txt = document.querySelector('.refbox__text--answer');
  const btn = [...(box?.querySelectorAll('button') || [])]
    .find(e => (e.textContent || '').includes('更正'));
  return {
    text: (txt?.innerText || '').trim(),
    btn: (btn?.innerText || '').trim(),
    btnDisabled: btn ? btn.disabled : null,
    tip: (box?.querySelector('.refbox__tip')?.innerText || '').trim(),
  };
})()`);

/** 弹窗内每空输入框的值 + 是否显示 placeholder 提示. */
const dialogFacts = (c) => evaluate(c, `(() => {
  const dlg = document.querySelector('.el-dialog');
  if (!dlg) return { open: false };
  const inputs = [...dlg.querySelectorAll('.ansfix__row input')];
  return {
    open: dlg.offsetParent !== null,
    title: (dlg.querySelector('.el-dialog__title')?.innerText || '').trim(),
    meta: (dlg.querySelector('.ansfix__meta')?.innerText || '').replace(/\\s+/g,' ').trim(),
    blanks: inputs.map(e => e.value),
    placeholders: inputs.map(e => e.getAttribute('placeholder')),
    hint: (dlg.querySelector('.ansfix__hint')?.innerText || '').trim(),
    sync: !!dlg.querySelector('.ansfix__sync'),
    hasReason: !!dlg.querySelector('input[placeholder*="更正理由"]'),
  };
})()`);

/** 设置弹窗里第 n 个空的值（原生 setter + input 事件，绕过 Vue 受控）. */
async function setBlank(c, idx, value) {
  const ok = await evaluate(c, `(() => {
    const dlg = document.querySelector('.el-dialog');
    const el = [...(dlg?.querySelectorAll('.ansfix__row input') || [])][${idx}];
    if (!el) return false;
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')
      .set.call(el, ${js(value)});
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
    return true;
  })()`);
  if (!ok) throw new Error(`找不到第 ${idx + 1} 空输入框`);
  await sleep(250);
}

async function main() {
  const c = await connect();
  await c.send('Emulation.setDeviceMetricsOverride', {
    width: 1440, height: 900, deviceScaleFactor: 1, mobile: false,
  });

  // ── 登录 ──
  await goto(c, '/login');
  await evaluate(c, 'localStorage.clear(); sessionStorage.clear(); true');
  await goto(c, '/login', 'document.body.innerText.includes("登录")');
  const ph = await evaluate(c,
    '[...document.querySelectorAll("input")].map(e => e.getAttribute("placeholder"))');
  await setPlaceholder(c, ph.find((p) => p && (p.includes('用户名') || p.includes('账号'))), 'admin');
  await setPlaceholder(c, ph.find((p) => p && p.includes('密码')), DEV_ADMIN_PASS);
  await clickText(c, '登录');
  await sleep(2200);

  // ══ 1 打开阅卷页并切到目标题 ══
  await step('A1 打开阅卷页，切到第 31 题（填空）', async () => {
    await c.send('Page.navigate', { url: `${BASE}/assignments/${ASSIGN_ID}/review` });
    await waitFor(c, 'document.querySelectorAll(".item").length > 0', 30000);
    const picked = await evaluate(c, `(() => {
      const li = [...document.querySelectorAll('.item')]
        .find(e => (e.querySelector('.item__seq')?.textContent || '').trim()
                   === '第 ${ITEM_SEQ} 题');
      if (!li) return false;
      li.click(); return true;
    })()`);
    if (!picked) throw new Error(`左栏找不到第 ${ITEM_SEQ} 题`);
    await waitFor(c, `!!document.querySelector('.refbox__text--answer')`, 25000);
    const f = await refFacts(c);
    await shot(c, '01-右栏-参考答案与更正入口.png');
    return f;
  });

  // ══ 2 打开更正弹窗（预填结构化答案）══
  await step('A2 点「更正」：弹窗应预填当前答案', async () => {
    await clickText(c, '更正');
    await waitFor(c, '!!document.querySelector(".ansfix")', 10000);
    const d = await dialogFacts(c);
    await shot(c, '02-更正弹窗-预填当前答案.png');
    if (!d.open) throw new Error('弹窗没打开');
    if (!d.blanks.length || !d.blanks[0]) throw new Error('第 1 空没有预填值');
    return d;
  });

  // ══ 3 追加同义写法 ══
  await step('A3 第 1 空追加同义写法（/ 分隔）', async () => {
    const before = (await dialogFacts(c)).blanks[0];
    const next = before.includes('/') ? before : `${before}/${EXTRA}`;
    await setBlank(c, 0, next);
    const after = await dialogFacts(c);
    await shot(c, '03-填好同义写法.png');
    return { before, after: after.blanks[0] };
  });

  // ══ 4 保存 → 右栏换文本 + toast ══
  await step('A4 保存：右栏参考答案应立刻变，并提示已有多少份按旧答案判过', async () => {
    const beforeText = (await refFacts(c)).text;
    await clickText(c, '保存', 'button', 'dialog');
    const tToast = await waitFor(
      c, '!!document.querySelector(".el-message")', 15000);
    const toast = await evaluate(c,
      '(document.querySelector(".el-message")?.innerText || "").replace(/\\s+/g," ").trim()');
    const changed = await waitFor(c,
      `(document.querySelector('.refbox__text--answer')?.innerText || '').includes('/')`,
      15000);
    const after = await refFacts(c);
    await shot(c, '04-保存后-右栏已换新答案.png');
    if (tToast < 0) throw new Error('保存后没有出现提示');
    if (changed < 0) throw new Error('右栏参考答案没变（保存没生效或没刷新）');
    return { beforeText, afterText: after.text, toast, dialogOpen: (await dialogFacts(c)).open };
  });

  // ══ 5 再打开：同义写法必须还在（不能被压回一条）══
  await step('A5 再次打开：同义写法应完整回填（防「编辑一次丢一条」）', async () => {
    await clickText(c, '更正');
    await waitFor(c, '!!document.querySelector(".ansfix")', 10000);
    const d = await dialogFacts(c);
    await shot(c, '05-再次打开-同义写法仍在.png');
    if (!d.blanks[0].includes('/')) {
      throw new Error(`回填丢了同义写法：${d.blanks[0]}`);
    }
    return { blanks: d.blanks, placeholders: d.placeholders };
  });

  // ══ 6 关掉弹窗 ══
  await step('A6 取消关闭（不改动）', async () => {
    await clickText(c, '取消', 'button', 'dialog');
    await sleep(600);
    return { open: (await dialogFacts(c)).open };
  });

  // ══ 7 题库新建抽屉：填空答案的 / 提示 ══
  await step('A7 题库「新建题目」：填空答案区应提示可用 / 分同义', async () => {
    await c.send('Page.navigate', { url: `${BASE}/questions` });
    const tBtn = await waitFor(c, `[...document.querySelectorAll('button')]
      .some(e => (e.innerText || '').includes('新建题目'))`, 30000);
    if (tBtn < 0) {
      const btns = await evaluate(c, `[...document.querySelectorAll('button')]
        .map(e => (e.innerText || '').trim()).filter(Boolean).slice(0, 25)`);
      throw new Error(`题库页没出现「新建题目」按钮；当前按钮：${JSON.stringify(btns)}`);
    }
    await clickText(c, '新建题目');
    await waitFor(c, `[...document.querySelectorAll('.el-drawer')]
      .some(d => d.offsetParent !== null)`, 15000);
    // 题型选「填空」
    const picked = await evaluate(c, `(() => {
      const root = [...document.querySelectorAll('.el-drawer')]
        .find(d => d.offsetParent !== null);
      if (!root) return false;
      // ★ 必须点内部的 input：Element Plus 的 el-radio 上挂 click 不生效
      //   （真机第一版就是这么「点了但题型没变」，截图里才发现）。
      const label = [...root.querySelectorAll('label.el-radio, .el-radio')]
        .find(e => (e.textContent || '').trim().includes('填空'));
      if (!label) return false;
      const input = label.querySelector('input');
      (input || label).click();
      return true;
    })()`);
    if (!picked) {
      const dump = await evaluate(c, `(() => {
        const d = [...document.querySelectorAll('.el-drawer')]
          .find(x => x.offsetParent !== null);
        if (!d) return { noDrawer: true };
        return {
          title: (d.querySelector('.el-drawer__header, .el-drawer__title')?.innerText || '').slice(0, 80),
          radios: [...d.querySelectorAll('.el-radio')].map(e => (e.innerText || '').trim()),
          text: (d.innerText || '').replace(/\\s+/g, ' ').slice(0, 300),
        };
      })()`);
      throw new Error(`抽屉里找不到「填空」题型：${JSON.stringify(dump)}`);
    }
    await waitFor(c, `[...document.querySelectorAll('.el-drawer')]
      .some(d => d.offsetParent !== null
                 && (d.innerText || '').includes('标准答案'))`, 8000);
    // 题干写一个空位（空数由下划线个数决定）
    await setPlaceholder(c, '题干。公式用 $…$ 包起来（如 $\\frac{1}{2}$）；填空题的空位用 8 个下划线 ________ 标记',
      '定位元件的作用是________。');
    await sleep(600);
    const f = await evaluate(c, `(() => {
      const root = [...document.querySelectorAll('.el-drawer')]
        .find(d => d.offsetParent !== null);
      const inputs = [...root.querySelectorAll('.qc__row input')];
      return {
        placeholders: inputs.map(e => e.getAttribute('placeholder')),
        count: inputs.length,
      };
    })()`);
    // 答案区在抽屉下半部，滚进去才拍得到
    await evaluate(c, `(() => {
      const root = [...document.querySelectorAll('.el-drawer')]
        .find(d => d.offsetParent !== null);
      const row = root?.querySelector('.qc__row');
      if (row) row.scrollIntoView({ block: 'center' });
      return true;
    })()`);
    await sleep(400);
    await shot(c, '06-题库新建-填空答案支持斜杠分同义.png');
    if (!f.placeholders.some((p) => (p || '').includes('/'))) {
      throw new Error('填空答案输入框没有 / 提示');
    }
    return f;
  });

  fs.writeFileSync(path.join(OUT, 'steps.json'),
    JSON.stringify(steps, null, 2), 'utf-8');
  log('\n全部步骤通过，steps.json 已写');
  const failed = steps.filter((s) => !s.ok);
  if (failed.length) process.exit(1);
}

main().catch(async (e) => {
  console.error('失败：', e.message || e);
  try {
    fs.mkdirSync(OUT, { recursive: true });
    fs.writeFileSync(path.join(OUT, 'steps.json'),
      JSON.stringify(steps, null, 2), 'utf-8');
  } catch (_) { /* ignore */ }
  process.exit(1);
});
