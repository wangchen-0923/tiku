/**
 * 用 Edge CDP 真实操作学生端页面并采集「登录 → 作答 → 查看」截图。
 * 不引入新依赖：Node 22 内置 fetch / WebSocket。手机视口 430×900。
 */
const fs = require('node:fs');
const path = require('node:path');

const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/student_screenshots');
const DEMO = JSON.parse(fs.readFileSync('D:/tiku/.cache/demo_student.json', 'utf8'));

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
  await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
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
    throw new Error(r.exceptionDetails.text + ' :: ' + JSON.stringify(r.exceptionDetails.exception?.description || ''));
  }
  return r.result.value;
}

async function waitReady(c) {
  for (let i = 0; i < 80; i++) {
    try { if (await evaluate(c, 'document.readyState') === 'complete') return; } catch (_) {}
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

async function goto(c, route, waitText) {
  await c.send('Page.navigate', { url: BASE + route });
  await waitReady(c);
  if (waitText) await waitForText(c, waitText);
  await sleep(2000);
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
      .find((e) => e.textContent.trim().includes(${js(text)}) && !e.disabled);
    if (!el) return false;
    el.click();
    return true;
  })()`);
  if (!ok) throw new Error(`找不到可点击元素：${text}`);
  await sleep(700);
}

async function clickClass(c, cls, index = 0) {
  const ok = await evaluate(c, `(() => {
    const els = document.querySelectorAll(${js(cls)});
    if (!els[${index}]) return false;
    els[${index}].click();
    return true;
  })()`);
  if (!ok) throw new Error(`找不到元素：${cls}[${index}]`);
  await sleep(500);
}

async function setViewport(c, mobile = true) {
  await c.send('Emulation.setDeviceMetricsOverride', {
    width: mobile ? 430 : 1440, height: mobile ? 900 : 900,
    deviceScaleFactor: 2, mobile,
  });
  await sleep(300);
}

async function shot(c, name) {
  const r = await c.send('Page.captureScreenshot', {
    format: 'png', fromSurface: true, captureBeyondViewport: false,
  });
  fs.writeFileSync(path.join(OUT, name), Buffer.from(r.data, 'base64'));
  console.log('[SHOT]', name);
}

async function clearStudentSession(c) {
  await evaluate(c, `(() => {
    Object.keys(sessionStorage).filter(k => k.startsWith('zf.student')).forEach(k => sessionStorage.removeItem(k));
    return true;
  })()`);
}

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const c = await connect();
  await setViewport(c, true);

  // ── 第 1 步：账号密码登录 ──
  await goto(c, '/');
  await clearStudentSession(c);
  await goto(c, '/my-practices', '账号密码登录');
  await shot(c, '01-登录-账号密码入口.png');

  // 兼容入口：班级码认人（首次使用 / 未设密码时）
  await clickText(c, '班级码认人', '.el-radio-button');
  await sleep(500);
  await shot(c, '01b-登录-班级码认人入口.png');
  await clickText(c, '账号密码登录', '.el-radio-button');
  await sleep(500);

  await setPlaceholder(c, 'stu-1-25251401 或 学号', DEMO.account);
  await setPlaceholder(c, '你的密码', DEMO.password);
  await setPlaceholder(c, '选填：同学号跨校时必填', DEMO.entry_code);
  await shot(c, '02-登录-填写账号密码.png');
  await clickText(c, '登录');
  await waitForText(c, '我的练习', 15000);
  await sleep(1500);
  await shot(c, '03-列表-我的练习三态.png');

  // ── 第 2 步：作答（待完成练习 → 进入答题 → 选答 → 交卷）──
  // 待完成 tab（默认第一个），点「去完成」
  await clickText(c, '去完成');
  await waitForText(c, '请输入学号与姓名', 15000);
  await setPlaceholder(c, '如 2026001', DEMO.student_no);
  await setPlaceholder(c, '如 张三', DEMO.student_name);
  await shot(c, '04-作答-身份绑定.png');
  await clickText(c, '进入答题') .catch(async () => { await clickText(c, '确认身份'); });
  await sleep(2000);
  // 等待题面出现
  await waitForText(c, '已答', 15000).catch(() => {});
  await shot(c, '05-作答-答题页首题.png');

  // 选第一个选项作答几题
  for (let i = 0; i < 3; i++) {
    const clicked = await evaluate(c, `(() => {
      const el = document.querySelector('.sa__opt');
      if (!el) return false;
      el.click(); return true;
    })()`);
    if (!clicked) break;
    await sleep(400);
    if (i < 2) await clickText(c, '下一题').catch(() => {});
  }
  await sleep(600);
  await shot(c, '06-作答-已选题进度.png');

  // 交卷按钮只在最后一题出现：点答题卡最后一格跳到第 20 题
  await evaluate(c, `(() => {
    const cells = document.querySelectorAll('.sa__cell');
    if (cells.length) cells[cells.length - 1].click();
    return cells.length;
  })()`);
  await sleep(800);
  await waitForText(c, '交卷', 8000).catch(() => {});
  // 交卷 → ElMessageBox 确认弹层 → 点确认「交卷」
  await clickClass(c, '.sa__foot .sa__btn--primary').catch(() => {});
  await sleep(600);
  const confirmOK = await evaluate(c, `(() => {
    const btns = [...document.querySelectorAll('.el-message-box__btns button')];
    const b = btns.find(x => x.textContent.includes('交卷'));
    if (!b) return false;
    b.click(); return true;
  })()`);
  if (!confirmOK) {
    // 兜底：直接用页面内通用按钮文本点击
    await clickText(c, '交卷', '.el-button').catch(() => {});
  }
  await sleep(1800);
  await shot(c, '07-作答-交卷完成.png');

  // ── 第 3 步：查看结果（用已完成的 427 展示结果弹层）──
  await goto(c, '/my-practices', '我的练习');
  await sleep(1200);
  await clickText(c, '已完成', '.el-tabs__item');
  await sleep(800);
  await shot(c, '08-查看-已完成练习.png');
  await clickText(c, '看结果');
  await waitForText(c, '练习结果', 15000);
  await sleep(1200);
  await shot(c, '09-查看-结果总分与逐题.png');
  // 说明：结果弹层为单屏，总分/逐题对错/知识点掌握度变化同屏可见，无需再滚动截图。

  console.log('\n全部截图完成：' + OUT);
  process.exit(0);
}

main().catch((e) => { console.error('截图失败：', e); process.exit(1); });
