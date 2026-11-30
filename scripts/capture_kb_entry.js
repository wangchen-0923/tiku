const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * 「教师能不能进知识体系管理」的真机截图验收（2026-11-23 · V-187）。
 *
 * ★ 为什么必须截图：这一条改的是**权限门槛**（`knowledge.node.manage`
 *   从 SCHOOL 降到 TEACHER），而权限类改动最容易出现「脚本绿、界面进不去」：
 *   按钮 `v-if` 在模板里、路由 meta 在另一处、后端权限类又在第三处，
 *   三处任一不认，教师看到的都是「找不到入口」而不是报错。
 *   断言只能证明「字符串在文件里」，证明不了「这个账号点得到那一页」。
 *
 * ★ 场景就是真实缺口：spr123（施培如，TEACHER）名下**一门课都没有** ——
 *   「一人一棵树」之后教师账号本来就是干净的，而全项目唯一的建课入口
 *   就在这一页。所以流程必须是：知识体系 → 知识体系管理 → 新建课程 → 成功。
 *
 * 截图清单：
 *   01 teacher 知识体系页（能看到「知识体系管理」按钮）
 *   02 teacher 进到管理页（我的课程 / 公共课程库两个 Tab，没有「待审核」）
 *   03 teacher 新建课程弹窗（填名称 + 编码）
 *   04 teacher 建课成功（课程出现在下拉里、章/任务按钮可用）
 *   05 同一页的公共课程库 Tab（教师可看可挂载，不能改）
 *
 * 收尾：删掉本脚本建的演示课程（幂等：按固定编码找，先建后删，跑几次都一样）。
 *
 * 用法（先起前端 5173 与后端 8001，Edge 带 --remote-debugging-port=9222）：
 *   OUT=D:/tiku/artifacts/kb_entry node scripts/capture_kb_entry.js
 */
const fs = require('node:fs');
const path = require('node:path');

const BASE = process.env.BASE || 'http://127.0.0.1:5173';
const API = process.env.API || 'http://127.0.0.1:8001';
const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const OUT = path.resolve(process.env.OUT || 'D:/tiku/artifacts/kb_entry');
const USER = process.env.ZF_USER || 'spr123';
const PASS = process.env.ZF_PASS || DEV_ADMIN_PASS;

const DEMO_CODE = 'ZFKBDEMO';
const DEMO_NAME = '演示课程（截图用）';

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
    } catch (_) { /* 导航中 */ }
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
  // ★ 图片旁边的 .txt 是「这页到底渲染了什么」的取证：
  //   截图看不见的空状态、错位、未加载，都能在这里读出来。
  const text = await evaluate(c, `document.body.innerText.slice(0, 4000)`);
  fs.writeFileSync(path.join(OUT, `${name}.txt`), text, 'utf8');
  console.log('[SHOT]', name);
}

async function loginByApi() {
  const r = await fetch(`${API}/api/v1/auth/login/`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: USER, password: PASS }),
  });
  if (!r.ok) throw new Error(`登录失败 HTTP ${r.status}: ${await r.text()}`);
  const body = await r.json();
  const d = body.data || body;
  // ★ 后端回执字段是 `access_token`（`web/src/api/auth.ts` 的 LoginResult），
  //   不是 `access` —— 写错不会报错，只会拿到 undefined 然后被下一句拦住。
  if (!d.access_token) {
    throw new Error('登录回执里没有 access_token：'
      + JSON.stringify(body).slice(0, 200));
  }
  return d.access_token;
}

async function listCourses(token) {
  const r = await fetch(`${API}/api/v1/knowledge/courses/?page_size=200`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  const body = await r.json();
  const d = body.data || body;
  return d.items || d.results || [];
}

async function deleteCourse(token, id) {
  const r = await fetch(`${API}/api/v1/knowledge/courses/${id}/`, {
    method: 'DELETE',
    headers: { Authorization: `Bearer ${token}` },
  });
  return r.status;
}

async function clickByText(c, selector, text, nth = 0) {
  return evaluate(c, `
    (() => {
      const rows = [...document.querySelectorAll(${js(selector)})];
      const hit = rows.filter((el) => (el.textContent || '').trim().includes(${js(text)}));
      const el = hit[${nth}];
      if (!el) return false;
      el.scrollIntoView({ block: 'center' });
      el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
      return el.textContent.trim().slice(0, 40);
    })()
  `);
}

function assert(cond, msg) {
  if (!cond) throw new Error('断言失败：' + msg);
}

(async () => {
  const token = await loginByApi();
  console.log('[TOKEN] ok', USER);

  // ★ 幂等：上一轮若有残留的演示课程，先清掉（按精确编码，不按名字批删）
  for (const c of await listCourses(token)) {
    if (c.code === DEMO_CODE) {
      console.log('[CLEAN] 删除残留演示课程', c.id, await deleteCourse(token, c.id));
    }
  }

  const c = await connect();
  await goto(c, '/login', 1200);
  await evaluate(c, `
    localStorage.setItem('zf.access_token', ${js(token)});
    localStorage.setItem('zf.refresh_token', '');
    true
  `);

  // ── 01 知识体系页：入口在不在 ──
  await goto(c, '/knowledge', 3600);
  const kbText = await evaluate(c, 'document.body.innerText');
  const hasEntry = await evaluate(c, `
    [...document.querySelectorAll('button')]
      .some((b) => (b.textContent || '').includes('知识体系管理'))
  `);
  assert(hasEntry, '教师看不到「知识体系管理」按钮（权限降级没生效）');
  assert(kbText.includes('知识体系'), '知识体系页没渲染');
  await shot(c, '01-teacher-knowledge-entry');

  // ── 02 进管理页 ──
  await clickByText(c, 'button', '知识体系管理');
  await sleep(3000);
  const mgText = await evaluate(c, 'document.body.innerText');
  assert(mgText.includes('我的课程'), '管理页没渲染（可能被路由挡在门外）');
  assert(mgText.includes('公共课程库'), '管理页缺「公共课程库」Tab');
  assert(!mgText.includes('待审核（'), '教师看到了「待审核」Tab（本应只给学校账户）');
  assert(await evaluate(c, 'location.pathname') === '/knowledge/manage',
    '点击后没跳到 /knowledge/manage，实际=' + await evaluate(c, 'location.pathname'));
  await shot(c, '02-teacher-manage-page');

  // ── 03 新建课程弹窗 ──
  await clickByText(c, 'button', '新建课程');
  await sleep(1200);
  const dlgText = await evaluate(c, `
    (() => {
      const d = [...document.querySelectorAll('.el-dialog')].pop();
      return d ? d.innerText : '';
    })()
  `);
  assert(dlgText.includes('课程编码'), '建课弹窗没打开（找不到「课程编码」字段）');
  await evaluate(c, `
    (() => {
      const d = [...document.querySelectorAll('.el-dialog')].pop();
      const inputs = [...d.querySelectorAll('input')];
      const setVal = (el, v) => {
        el.value = v;
        el.dispatchEvent(new Event('input', { bubbles: true }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
      };
      setVal(inputs[0], ${js(DEMO_NAME)});
      setVal(inputs[1], ${js(DEMO_CODE)});
      return inputs.map((i) => i.value);
    })()
  `);
  await sleep(400);
  await shot(c, '03-teacher-course-create-dialog');

  // ── 04 保存 → 课程出现、章/任务按钮可用 ──
  await evaluate(c, `
    (() => {
      const d = [...document.querySelectorAll('.el-dialog')].pop();
      const btns = [...d.querySelectorAll('button')];
      const ok = btns.find((b) => (b.textContent || '').trim() === '保存'
        || (b.textContent || '').includes('确定'));
      ok.dispatchEvent(new MouseEvent('click', { bubbles: true }));
      return ok.textContent.trim();
    })()
  `);
  await sleep(3200);
  const afterText = await evaluate(c, 'document.body.innerText');
  assert(afterText.includes(DEMO_CODE) || afterText.includes(DEMO_NAME),
    '建课之后页面上没出现新课程（保存可能失败了）');
  await shot(c, '04-teacher-course-created');

  // ── 05 公共课程库 Tab：能看，不能改 ──
  await clickByText(c, '.el-radio-button', '公共课程库');
  await sleep(2600);
  const pubText = await evaluate(c, 'document.body.innerText');
  assert(pubText.includes('挂载') || pubText.includes('公共课程'), '公共课程库 Tab 没渲染');
  await shot(c, '05-teacher-public-courses');

  // ── 收尾：删掉演示课程（按精确编码）──
  for (const cc of await listCourses(token)) {
    if (cc.code === DEMO_CODE) {
      console.log('[CLEAN] 删除演示课程', cc.id, await deleteCourse(token, cc.id));
    }
  }
  console.log('\n完成：5 张截图 →', OUT);
})().catch(async (e) => {
  console.error('[ERROR]', e.message);
  process.exit(1);
});
