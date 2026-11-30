/**
 * 批次 D / E 验收截图。
 *
 * ★ 为什么必须截图：这两批的风险都在「界面没说清边界」，脚本全绿也看不出来：
 *
 *   批次 D：配额有三种语义（跟随角色默认 / 0 = 不发放 / 固定额度）。
 *           后端 28 条断言都绿，但界面上如果只给一个数字输入框，
 *           管理员分不清「0」和「留空」，而这两种结果正好相反。
 *
 *   批次 E：审核范围从「只有 sysadmin」放开到「学校平台账户也能审」。
 *           界面上必须让人看出「你看的是本校的」——
 *           否则 admin 会把「本校 12 道」读成「全平台才 12 道」。
 *
 * 截图清单（10 张）：
 *   01 admin 审核队列（本校，无「来源」列）
 *   02 admin 审核详情抽屉（未审题全文可读）
 *   03 admin 通过后队列刷新
 *   04 admin 教师账号页（积分列：余额 / 本月已用 / 配额）
 *   05 admin 积分弹窗（跟随角色默认）
 *   06 admin 积分弹窗（改为固定 200）
 *   07 admin 保存后列表（200 高亮为「手动设过」）
 *   08 admin 批量设积分弹窗
 *   09 teacher 我的共享（一条已通过 + 一条已驳回，带理由）
 *   10 teacher 公共题库能看到刚通过的题
 *
 * 用法（先起 Edge：--remote-debugging-port=9222）：
 *   BASE=http://127.0.0.1:5173 OUT=D:/tiku/artifacts/de_screens \
 *   TOKENS=D:/tiku/.cache/de_tokens.json node scripts/capture_de_screens.js
 */
const fs = require('node:fs');
const path = require('node:path');

const BASE = process.env.BASE || 'http://127.0.0.1:5173';
const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const OUT = path.resolve(process.env.OUT || 'D:/tiku/artifacts/de_screens');
const TOKENS = JSON.parse(
  fs.readFileSync(process.env.TOKENS || 'D:/tiku/.cache/de_tokens.json', 'utf8'),
);
const DEMO = JSON.parse(
  fs.readFileSync(process.env.DEMO || 'D:/tiku/.cache/de_demo.json', 'utf8'),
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
  // ★ 同时落一份纯文本：图里看不清的字可以在这里核对，
  //   也方便事后判断「这页到底有没有渲染出来」。
  //   ★★ 额外把每个 `<input>` 的 value 也写进去：输入框里的数字
  //   在 `innerText` 里是读不到的（那是 DOM 属性，不是文本节点），
  //   只截文字的话，「配额填没填进去」永远只能靠肉眼看图。
  const text = await evaluate(c, `
    document.body.innerText.slice(0, 4000)
    + '\\n---INPUTS---\\n'
    + [...document.querySelectorAll('input')]
        .map((i) => (i.type || 'text') + ': ' + (i.value || ''))
        .join('\\n')
  `);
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

/** 在匹配到的元素上派发一次真实 click（Element Plus 的组件靠它响应）。 */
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

// ══════════════════════════════════════════════════════════════
//  学校平台账户（admin）：审核 + 积分配置
// ══════════════════════════════════════════════════════════════

async function runAdmin() {
  const token = TOKENS.admin;
  if (!token) throw new Error('缺 admin token');
  const c = await connect();
  await login(c, token);

  // ── 1. 审核队列：本校范围 ──
  await goto(c, '/platform/public-review', 4200);
  const hasQueue = await evaluate(c, `
    (() => {
      const txt = document.body.innerText;
      return txt.includes('公共题审核') && txt.includes('待审核');
    })()
  `);
  if (!hasQueue) throw new Error('审核队列页没渲染出来（可能被路由挡在门外）');
  await shot(c, '01-admin-review-queue');

  // ── 2. 详情抽屉：未审题的全文 ──
  const openedDetail = await evaluate(c, `
    (() => {
      const links = [...document.querySelectorAll('a.stem-link')];
      if (!links.length) return false;
      links[0].dispatchEvent(new MouseEvent('click', { bubbles: true }));
      return true;
    })()
  `);
  if (!openedDetail) throw new Error('队列里没有可点的题干（待审题为空？）');
  await sleep(2600);
  await shot(c, '02-admin-review-detail');
  // 关抽屉（右上角 X 或按 ESC）
  await evaluate(c, `
    (() => {
      const btns = [...document.querySelectorAll('.el-drawer__close-btn, .el-dialog__headerbtn')];
      if (btns.length) btns[0].click();
      return true;
    })()
  `);
  await sleep(900);

  // ── 3. 通过第一道（演示「审完就出队列」）──
  const approved = await clickByText(c, '.el-table__row button', '通过');
  if (!approved) {
    console.warn('[WARN] 没找到行内「通过」按钮，跳过第 3 张');
  } else {
    await sleep(2200);
    await shot(c, '03-admin-review-after-approve');
  }

  // ── 4. 教师账号页：积分列 ──
  await goto(c, '/settings/teachers', 3800);
  await shot(c, '04-admin-teacher-accounts-credit');

  // ── 5. 积分弹窗（跟随角色默认）──
  const targetName = DEMO.quota_target_username;
  const openedQuota = await evaluate(c, `
    (() => {
      const rows = [...document.querySelectorAll('tr.el-table__row')];
      // ★ 按用户名定位，不按行号：分页与筛选一变，行号就点到了别人身上
      const row = rows.find((r) => (r.textContent || '').includes(${js(targetName)}))
        || rows[1] || rows[0];
      if (!row) return false;
      const btn = [...row.querySelectorAll('button')]
        .find((b) => (b.textContent || '').trim() === '积分');
      if (!btn) return false;
      btn.scrollIntoView({ block: 'center' });
      btn.click();
      return true;
    })()
  `);
  if (!openedQuota) throw new Error(`没找到 ${targetName} 行内的「积分」按钮`);
  await sleep(1600);

  // ★ 先把开关归到「跟随角色默认」态，保证第 5 张拍的是那一种语义。
  //   上一次运行时这一行已经被设成 200（开关是关的），直接拍就会拍成
  //   「固定额度」—— 图对了、讲的却是另一件事。
  const ensured = await evaluate(c, `
    (() => {
      const sw = document.querySelector('.el-dialog .el-switch');
      if (!sw) return 'no-switch';
      const on = sw.classList.contains('is-checked');
      if (on) return 'already-on';
      // ★ 必须点内部的 core / input：Element Plus 的 switch 不响应
      //   外层冒泡 click（第 6 张曾经因此与第 5 张一模一样）
      (sw.querySelector('.el-switch__core') || sw).click();
      return 'turned-on';
    })()
  `);
  console.log('[INFO] 跟随角色默认开关：', ensured);
  await sleep(900);
  await shot(c, '05-admin-quota-dialog-inherit');

  // ── 6. 改成固定 200 ──
  // 关掉「跟随积分规则」开关
  const toggled = await evaluate(c, `
    (() => {
      const sw = document.querySelector('.el-dialog .el-switch');
      if (!sw) return false;
      (sw.querySelector('.el-switch__core') || sw).click();
      return true;
    })()
  `);
  if (!toggled) console.warn('[WARN] 没找到「跟随积分规则」开关');
  await sleep(1200);
  // 往数字输入框里写 200（Element Plus 的数字框要派发 input + change）
  const typed = await evaluate(c, `
    (() => {
      const box = document.querySelector('.el-dialog .el-input-number');
      const input = (box && box.querySelector('input'))
        || [...document.querySelectorAll('.el-dialog input')]
          .find((el) => el.closest('.el-input-number'));
      if (!input) return false;
      const setter = Object.getOwnPropertyDescriptor(
        window.HTMLInputElement.prototype, 'value').set;
      input.focus();
      setter.call(input, '200');
      input.dispatchEvent(new Event('input', { bubbles: true }));
      input.dispatchEvent(new Event('change', { bubbles: true }));
      input.blur();
      return true;
    })()
  `);
  if (!typed) throw new Error('没找到配额输入框（开关没关掉？）');
  await sleep(900);
  await shot(c, '06-admin-quota-dialog-fixed');

  // 保存
  const saved = await clickByText(c, '.el-dialog__footer button', '保存');
  if (!saved) throw new Error('没找到弹窗「保存」按钮');
  await sleep(2200);
  await shot(c, '07-admin-quota-saved');

  // ── 8. 批量设积分（同一个弹窗的「全部应用」）──
  const bulk = await clickByText(c, 'button', '批量设积分');
  if (!bulk) {
    console.warn('[WARN] 没找到「批量设积分」入口');
  } else {
    await sleep(1500);
    await shot(c, '08-admin-quota-bulk');
    await clickByText(c, '.el-dialog__footer button', '取消');
    await sleep(500);
  }

  return c;
}

// ══════════════════════════════════════════════════════════════
//  教师：我的共享 / 公共题库
// ══════════════════════════════════════════════════════════════

async function runTeacher() {
  const token = TOKENS.teacher;
  if (!token) {
    console.warn('[SKIP] 没有 teacher token，跳过教师端截图');
    return;
  }
  const c = await connect();
  await login(c, token);

  // ── 9. 我的共享 ──
  await goto(c, '/questions?bank=shared', 4400);
  const ok = await evaluate(c, `
    (() => {
      const txt = document.body.innerText;
      return txt.includes('我的共享');
    })()
  `);
  if (!ok) throw new Error('题库页没有「我的共享」Tab（组件没挂上？）');
  await shot(c, '09-teacher-my-shares');

  // 切到「已驳回」看理由
  const filtered = await clickByText(c, '.el-radio-button', '已驳回');
  if (filtered) {
    await sleep(1800);
    await shot(c, '10-teacher-my-shares-rejected');
  } else {
    console.warn('[WARN] 没找到「已驳回」筛选');
  }

  // ── 11. 公共题库能搜到刚通过的题 ──
  await goto(c, '/questions?bank=public', 4200);
  await evaluate(c, `
    (() => {
      const input = document.querySelector('.filter-search input')
        || document.querySelector('input[placeholder="搜索题干"]');
      if (!input) return false;
      const setter = Object.getOwnPropertyDescriptor(
        window.HTMLInputElement.prototype, 'value').set;
      input.focus();
      setter.call(input, '齿轮传动');
      input.dispatchEvent(new Event('input', { bubbles: true }));
      input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
      input.dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', bubbles: true }));
      return true;
    })()
  `);
  await sleep(2600);
  await shot(c, '11-teacher-public-bank-has-new');
}

(async () => {
  console.log('演示数据：', DEMO);
  await runAdmin();
  await runTeacher();
  console.log('完成，输出：', OUT);
})().catch((e) => {
  console.error('✗ 截图失败：', e.message);
  process.exitCode = 1;
});
