const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * 用 Edge CDP 真实操作页面并采集「五步精准作业闭环」截图。
 * 不引入新依赖：Node 22 内置 fetch / WebSocket。
 */
const fs = require('node:fs');
const path = require('node:path');

const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/demo_screenshots');
const DEMO = JSON.parse(fs.readFileSync('D:/tiku/.cache/demo_flow.json', 'utf8'));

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
  return c;
}

async function evaluate(c, expression) {
  const r = await c.send('Runtime.evaluate', {
    expression,
    returnByValue: true,
    awaitPromise: true,
  });
  if (r.exceptionDetails) {
    throw new Error(r.exceptionDetails.text + ' :: ' + JSON.stringify(r.exceptionDetails.exception?.description || ''));
  }
  return r.result.value;
}

async function goto(c, route, waitText) {
  await c.send('Page.navigate', { url: BASE + route });
  await waitReady(c);
  if (waitText) await waitForText(c, waitText);
  await sleep(2200);
}

async function waitReady(c) {
  for (let i = 0; i < 80; i++) {
    try {
      const state = await evaluate(c, 'document.readyState');
      if (state === 'complete') return;
    } catch (_) {}
    await sleep(150);
  }
  throw new Error('页面加载超时');
}

async function waitForText(c, text, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const ok = await evaluate(c, `document.body && document.body.innerText.includes(${js(text)})`);
    if (ok) return;
    await sleep(200);
  }
  throw new Error(`等待文本失败：${text}`);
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
  if (!ok) throw new Error(`找不到输入框：${placeholder}`);
  await sleep(200);
}

async function clickText(c, text, selector = 'button') {
  const ok = await evaluate(c, `(() => {
    const el = [...document.querySelectorAll(${js(selector)})]
      .find((e) => e.textContent.trim().includes(${js(text)}));
    if (!el) return false;
    el.click();
    return true;
  })()`);
  if (!ok) throw new Error(`找不到可点击元素：${text}`);
  await sleep(700);
}

async function clickContaining(c, selector, text) {
  const ok = await evaluate(c, `(() => {
    const el = [...document.querySelectorAll(${js(selector)})]
      .find((e) => e.textContent.includes(${js(text)}));
    if (!el) return false;
    el.click();
    return true;
  })()`);
  if (!ok) throw new Error(`找不到列表项：${text}`);
  await sleep(700);
}

async function scrollToHeading(c, text) {
  const ok = await evaluate(c, `(() => {
    const el = [...document.querySelectorAll('h1,h2,h3,h4')]
      .find((e) => e.textContent.trim().includes(${js(text)}));
    if (!el) return false;
    el.scrollIntoView({ block: 'start' });
    return true;
  })()`);
  await sleep(600);
  return ok;
}

async function setViewport(c, mobile = false) {
  await c.send('Emulation.setDeviceMetricsOverride', {
    width: mobile ? 430 : 1440,
    height: mobile ? 900 : 900,
    deviceScaleFactor: 1,
    mobile,
  });
  await sleep(300);
}

async function shot(c, name) {
  const r = await c.send('Page.captureScreenshot', {
    format: 'png',
    fromSurface: true,
    captureBeyondViewport: false,
  });
  const file = path.join(OUT, name);
  fs.writeFileSync(file, Buffer.from(r.data, 'base64'));
  console.log('[SHOT]', name);
}

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const c = await connect();
  await setViewport(c, false);

  // ── 登录（先清旧令牌，保证每次都能从登录页重拍）──
  await goto(c, '/');
  await evaluate(c, "localStorage.removeItem('zf.access_token'); localStorage.removeItem('zf.refresh_token'); true");
  await goto(c, '/login');
  await sleep(1000);
  await setPlaceholder(c, '请输入用户名', 'admin');
  await setPlaceholder(c, '请输入密码', DEV_ADMIN_PASS);
  await clickText(c, '登录');
  await sleep(2500);
  const token = await evaluate(c, "localStorage.getItem('zf.access_token') || ''");
  if (!token) throw new Error('登录未获得令牌，停止截图');

  // ── 第 1 步：组卷 ──
  await goto(c, '/papers', '试卷');
  await shot(c, '01-组卷-试卷列表.png');
  await clickText(c, '新建试卷');
  await waitForText(c, '新建试卷');
  await shot(c, '02-组卷-新建试卷对话框.png');
  await clickText(c, '取消');
  await sleep(500);
  await goto(c, `/papers/${DEMO.paper_id}`, '演示·机械基础·齿轮传动专项卷');
  await shot(c, '03-组卷-试卷详情.png');

  // ── 第 2 步：发布与作答 ──
  await goto(c, `/assignments/${DEMO.assignment_id}`, '演示作业·齿轮传动随堂练');
  await shot(c, '04-发布-作业详情与入口.png');

  await setViewport(c, true);
  await evaluate(c, "sessionStorage.removeItem('zf.student.practice.token'); sessionStorage.removeItem('zf.student.practice.meta'); true");
  await goto(c, '/my-practices', '班级练习码');
  await setPlaceholder(c, '老师发的班级练习码', DEMO.entry_code);
  await setPlaceholder(c, '你的学号', DEMO.student_no);
  await setPlaceholder(c, '你的姓名', DEMO.student_name);
  await shot(c, '05-作答-学生认人.png');
  await clickText(c, '进入我的练习');
  await sleep(1800);
  await shot(c, '06-作答-我的练习列表.png');

  await evaluate(c, `sessionStorage.removeItem('zf.student.session.${DEMO.practice_publish_token}'); true`);
  await goto(c, `/s/${DEMO.practice_publish_token}`);
  await sleep(1000);
  await setPlaceholder(c, '如 2026001', DEMO.student_no);
  await setPlaceholder(c, '如 张三', DEMO.student_name);
  await shot(c, '07-作答-学生入口绑定.png');
  await clickText(c, '进入答题');
  await sleep(2000);
  await shot(c, '08-作答-学生答题页.png');

  // ── 第 3 步：批改 ──
  await setViewport(c, false);
  await goto(c, `/assignments/${DEMO.assignment_id}/grading`, '学生名单');
  await shot(c, '09-批改-工作台总览.png');
  await scrollToHeading(c, '评分明细');
  await shot(c, '10-批改-评分明细.png');

  // ── 第 4 步：学情 ──
  await goto(c, `/assignments/${DEMO.assignment_id}/analytics`, '学情');
  await shot(c, '11-学情-总览与热力图.png');
  await scrollToHeading(c, '学情摘要');
  await shot(c, '12-学情-摘要与建议.png');

  // ── 第 5 步：个性化练习回流 ──
  await goto(c, `/assignments/${DEMO.assignment_id}/practice`, '精准练习');
  await clickContaining(c, 'li', 'DEMO-PRACTICE-001');
  await waitForText(c, '练习详情');
  await shot(c, '13-回流-练习集详情与专属入口.png');

  await setViewport(c, true);
  await goto(c, '/my-practices', '我的练习');
  await sleep(1800);
  await shot(c, '14-回流-学生端已下发练习.png');

  console.log('\n全部截图完成：' + OUT);
  process.exit(0);
}

main().catch((e) => {
  console.error('截图失败：', e);
  process.exit(1);
});
