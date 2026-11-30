/**
 * 批次 C 验收截图：知识点个性标签 + 按标签组卷。
 *
 * ★ 为什么必须截图：这一轮的风险全在「界面没把边界说清」——
 *   后端 17 条断言都绿，但老师看到的要是「按标签取题」只有一个空表格，
 *   他会以为题库缺题。所以要截三张：
 *
 *     1. 知识体系管理页：节点右栏的标签 chips（能看到自己打过的标）；
 *     2. 标签弹窗：勾选 / 新建 / 删除，且「只属于你」的说明在；
 *     3. 组卷页：按「重点」筛选 → 候选池出现题（且来自标签内节点）。
 *
 * 用法（先起 Edge：--remote-debugging-port=9222）：
 *   BASE=http://127.0.0.1:5173 OUT=D:/tiku/artifacts/batch_c_screens \
 *   TOKENS=D:/tiku/.cache/batch_c_tokens.json node scripts/capture_batch_c_tags.js
 */
const fs = require('node:fs');
const path = require('node:path');

const BASE = process.env.BASE || 'http://127.0.0.1:5173';
const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const OUT = path.resolve(process.env.OUT || 'D:/tiku/artifacts/batch_c_screens');
const TOKENS = JSON.parse(
  fs.readFileSync(process.env.TOKENS || 'D:/tiku/.cache/batch_c_tokens.json', 'utf8'),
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

/** 在匹配到的元素上派发一次真实 click（Element Plus 的下拉靠它打开）。 */
async function clickByText(c, selector, text, nth = 0) {
  return evaluate(c, `
    (() => {
      const rows = [...document.querySelectorAll(${js(selector)})];
      const hit = rows.filter((el) => (el.textContent || '').includes(${js(text)}));
      const el = hit[${nth}];
      if (!el) return false;
      el.scrollIntoView({ block: 'center' });
      el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
      return true;
    })()
  `);
}

async function runTeacher() {
  // ★ 本地用教师账号（有自己的挂载课程），服务器用 admin（ORG_ADMIN，
  //   名下就是公共课程）。两者的差别不在页面，只在「谁的树」。
  const token = TOKENS.teacher || TOKENS.admin;
  if (!token) return;
  const c = await connect();
  await login(c, token);

  // ── 1. 知识体系管理：右栏的「个性标签」chips ──
  await goto(c, '/knowledge/manage', 4200);
  // 点第一个知识点（树是 default-expand-all，DOM 里能按文案找到）
  const clicked = await evaluate(c, `
    (() => {
      const nodes = [...document.querySelectorAll('.el-tree-node__content')];
      const hit = nodes.find((el) => (el.textContent || '').includes('知识点'));
      if (!hit) return false;
      hit.click();
      return true;
    })()
  `);
  if (!clicked) throw new Error('没找到知识点节点');
  await sleep(2600);
  await shot(c, 'teacher-01-node-tags');

  // ── 2. 标签弹窗：勾选状态 + 新建 + 删除 + 边界说明 ──
  const opened = await clickByText(c, 'button', '管理');
  if (!opened) throw new Error('没找到「管理」按钮');
  await sleep(1600);
  await shot(c, 'teacher-02-tag-dialog');

  // 关掉弹窗（取消），再截一张右侧面板的整体视图
  await clickByText(c, '.el-dialog__footer button', '取消');
  await sleep(600);

  // ── 3. 组卷页：按「重点」筛题 ──
  await goto(c, `/papers/${TOKENS.paper_id}`, 4600);
  // 打开「个性标签」下拉
  const openedSel = await evaluate(c, `
    (() => {
      const box = [...document.querySelectorAll('.el-select')]
        .find((el) => (el.textContent || '').includes('个性标签')
          || (el.querySelector('input')?.placeholder || '').includes('个性标签'));
      if (!box) return false;
      const target = box.querySelector('.el-select__wrapper') || box;
      target.dispatchEvent(new MouseEvent('click', { bubbles: true }));
      return true;
    })()
  `);
  if (!openedSel) throw new Error('没找到「个性标签」下拉');
  await sleep(900);
  await shot(c, 'teacher-03-tag-dropdown');

  // 选「重点」
  const pickedOk = await clickByText(c, '.el-select-dropdown__item', '重点');
  if (!pickedOk) throw new Error('下拉里没有「重点」选项');
  await sleep(2600);
  // 让下拉收起，截候选池
  await evaluate(c, 'document.body.click(); true');
  await sleep(2200);
  await shot(c, 'teacher-04-candidates-filtered');

  await evaluate(c, "localStorage.removeItem('zf.access_token'); true");
  c.ws.close();
}

(async () => {
  await runTeacher();
  console.log('done ->', OUT);
})().catch((e) => {
  console.error('FAILED', e);
  process.exit(1);
});
