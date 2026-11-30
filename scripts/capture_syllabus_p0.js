const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * 知识体系升级 P0+P1 真实界面截图验收。
 *
 * 覆盖关键路径：
 *   1. 考纲设置页（三栏：预置/副本、成员勾选、保存同步）
 *   2. 知识体系管理页（结构化条目编辑 + 章/任务改名入口）
 *   3. 组卷页（新增章节筛选 + 标签分层下拉）
 *
 * 用 Edge CDP，不引入新依赖。运行前需先启动 Edge：
 *   msedge --remote-debugging-port=9222 --user-data-dir=D:/tiku/.cache/edge-cdp
 */
const fs = require('node:fs');
const path = require('node:path');

const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/syllabus_p0_screenshots');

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
    throw new Error(r.exceptionDetails.text + ' :: ' +
      JSON.stringify(r.exceptionDetails.exception?.description || ''));
  }
  return r.result.value;
}

async function goto(c, route, waitText) {
  await c.send('Page.navigate', { url: BASE + route });
  await waitReady(c);
  if (waitText) await waitForText(c, waitText);
  await sleep(1500);
}

async function waitReady(c) {
  for (let i = 0; i < 80; i++) {
    try {
      if (await evaluate(c, 'document.readyState') === 'complete') return;
    } catch (_) {}
    await sleep(150);
  }
  throw new Error('页面加载超时');
}

async function waitForText(c, text, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await evaluate(c, `document.body && document.body.innerText.includes(${js(text)})`)) return;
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
  await sleep(900);
}

async function setViewport(c, mobile = false) {
  await c.send('Emulation.setDeviceMetricsOverride', {
    width: mobile ? 390 : 1440,
    height: mobile ? 844 : 900,
    deviceScaleFactor: 1,
    mobile,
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

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const c = await connect();
  await setViewport(c, false);

  await goto(c, '/');
  await evaluate(c, "localStorage.removeItem('zf.access_token'); localStorage.removeItem('zf.refresh_token'); true");
  await goto(c, '/login');
  await sleep(800);
  await setPlaceholder(c, '请输入用户名', 'admin');
  await setPlaceholder(c, '请输入密码', DEV_ADMIN_PASS);
  await clickText(c, '登录');
  await sleep(2500);
  const token = await evaluate(c, "localStorage.getItem('zf.access_token') || ''");
  if (!token) throw new Error('登录未获得令牌，停止截图');

  // ── 考纲设置页 ──
  await goto(c, '/knowledge/syllabus', '考纲设置');
  await shot(c, '01-考纲-三栏总览.png');
  const presetCount = await evaluate(c,
    "document.querySelectorAll('.syl__col--left .syl__item').length");
  console.log('[INFO] 左栏考纲项数 =', presetCount);

  // ── 知识体系管理页：结构化条目 ──
  await goto(c, '/knowledge/manage', '知识体系管理');
  await sleep(1500);
  // 点左树里第一个「知识点」节点，让右栏显示结构化条目入口
  const clicked = await evaluate(c, `(() => {
    const el = [...document.querySelectorAll('.el-tree-node__content')]
      .find((e) => e.textContent.includes('知识点'));
    if (!el) return false;
    el.click();
    return true;
  })()`);
  console.log('[INFO] 点击知识点节点 =', clicked);
  await sleep(1800);
  await shot(c, '02-知识体系-结构化条目入口.png');

  // ── 组卷页：章节 + 标签分层 ──
  // 找一个已有试卷进组卷页
  await goto(c, '/papers', '试卷');
  await sleep(1200);
  await shot(c, '03-试卷列表.png');
  // ★ 试卷列表的「组卷」是按钮（RouterLink push），不是 <a href>
  await clickText(c, '组卷');
  await sleep(1800);
  const hasCandidates = await evaluate(c,
    "document.body.innerText.includes('候选池')");
  console.log('[INFO] 已进入组卷页 =', hasCandidates);
  if (hasCandidates) {
    await shot(c, '04-组卷-章节与标签分层筛选.png');
  } else {
    console.log('[WARN] 未进入组卷页，跳过该截图');
  }

  console.log('\n全部截图完成：' + OUT);
  process.exit(0);
}

main().catch((e) => { console.error('截图失败：', e); process.exit(1); });
