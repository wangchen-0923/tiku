/**
 * 第九批界面核验 · 真实浏览器截图。
 *
 * 镜头与判据一一对应：
 *   01/02 图库：上传人下拉里有几个人、各多少张（计数与列表同源）
 *   03    图库：选中「苏敏」后只剩她的图，卡片写明上传人
 *   04    图库：选中「未标注归属」只剩那张历史图
 *   05    批改工作台：状态条「待批改 N 人」与「待录分 N 题」同时出现
 *   06    批改工作台：名单（宽屏表格）——待录分列、状态列
 *   07    批改工作台：390px 卡片——「待录分 N 题」带单位
 *   08    作业详情：同一口径的「待批改」统计（对照）
 *
 * ★ 不引入新依赖：Node 内置 fetch / WebSocket，走 Edge CDP。
 */
const { adminPass: DEV_ADMIN_PASS } = require('./devcreds');
const fs = require('node:fs');
const path = require('node:path');

const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/frontend-deep-optimization/batch9');
const DEMO = JSON.parse(fs.readFileSync('D:/tiku/.cache/batch9_demo.json', 'utf8'));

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
  const r = await c.send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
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

async function waitForText(c, text, timeoutMs = 20000) {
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
  await sleep(1800);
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
  await sleep(800);
}

async function setViewport(c, width, height) {
  await c.send('Emulation.setDeviceMetricsOverride', {
    width, height, deviceScaleFactor: 1, mobile: false,
  });
  await sleep(400);
}

async function shot(c, name) {
  const r = await c.send('Page.captureScreenshot', { format: 'png', fromSurface: true, captureBeyondViewport: false });
  fs.writeFileSync(path.join(OUT, name), Buffer.from(r.data, 'base64'));
  console.log('[SHOT]', name);
}

/** 打开页面里第 n 个 el-select 并读出下拉项文案。 */
async function openSelect(c, index) {
  const ok = await evaluate(c, `(() => {
    const sels = [...document.querySelectorAll('.el-select')];
    const el = sels[${index}];
    if (!el) return false;
    (el.querySelector('.el-select__wrapper') || el).click();
    return true;
  })()`);
  if (!ok) throw new Error(`找不到第 ${index} 个下拉`);
  await sleep(700);
  return await evaluate(c, `[...document.querySelectorAll('.el-select-dropdown__item')]
    .filter(e => e.offsetParent !== null).map(e => e.innerText.trim())`);
}

async function pickSelectOption(c, label) {
  const ok = await evaluate(c, `(() => {
    const item = [...document.querySelectorAll('.el-select-dropdown__item')]
      .filter(e => e.offsetParent !== null)
      .find(e => e.innerText.trim().includes(${js(label)}));
    if (!item) return false;
    item.click();
    return true;
  })()`);
  if (!ok) throw new Error(`下拉里没有：${label}`);
  await sleep(1800);
}

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const c = await connect();
  await setViewport(c, 1440, 900);

  // ── 登录 ──
  await goto(c, '/');
  await evaluate(c, "localStorage.removeItem('zf.access_token'); localStorage.removeItem('zf.refresh_token'); true");
  await goto(c, '/login');
  await sleep(800);
  await setPlaceholder(c, '请输入用户名', 'admin');
  await setPlaceholder(c, '请输入密码', DEV_ADMIN_PASS);
  await clickText(c, '登录');
  await sleep(2500);
  const token = await evaluate(c, "localStorage.getItem('zf.access_token') || ''");
  if (!token) throw new Error('登录未获得令牌');

  // ── 图库 ──
  // ★ 下拉序号：0=课程（页头）、1=图形类型、2=视图、3=上传人。
  //   按序数取而不是按文案找，是因为 el-select 的 placeholder 在选中后会消失。
  await goto(c, '/figures', '图库');
  await sleep(1500);
  // 选到演示课
  await openSelect(c, 0);
  await pickSelectOption(c, 'B9DEMO');
  await sleep(2000);
  await shot(c, '01-图库-默认全部人.png');

  const creatorOptions = await openSelect(c, 3);
  console.log('[CHECK] 上传人下拉:', JSON.stringify(creatorOptions));
  await shot(c, '02-图库-上传人下拉-三人各几张.png');

  // 选中「苏敏」（另一位教师）
  // ★ 不再重复点开：下拉此刻已经展开，再点一次会**收起**它，
  //   于是「下拉里没有苏敏」——那是脚本的空转，不是界面的缺陷。
  await pickSelectOption(c, '苏敏');
  await sleep(1800);
  const suMinRows = await evaluate(c, "document.querySelectorAll('.fcard').length");
  console.log('[CHECK] 选苏敏后卡片数 =', suMinRows);
  await shot(c, '03-图库-按人筛选-只剩苏敏的图.png');

  // 选中「未标注归属」
  await openSelect(c, 3);
  await pickSelectOption(c, '未标注归属');
  await sleep(1800);
  const orphanRows = await evaluate(c, "document.querySelectorAll('.fcard').length");
  console.log('[CHECK] 选未标注归属后卡片数 =', orphanRows);
  await shot(c, '04-图库-未标注归属.png');

  // ── 批改工作台 ──
  await goto(c, `/assignments/${DEMO.assignment_id}/grading`, '学生名单');
  await sleep(2500);
  const chips = await evaluate(c, `[...document.querySelectorAll('.gw-chip')]
    .map(e => e.innerText.replace(/\\s+/g, ' ').trim())`);
  console.log('[CHECK] 状态条 =', JSON.stringify(chips));
  await shot(c, '05-批改工作台-待批改与人-待录分与题.png');

  // 名单表（宽屏）
  const headers = await evaluate(c, `[...document.querySelectorAll('.el-table__header th')]
    .map(e => e.innerText.trim()).filter(Boolean)`);
  console.log('[CHECK] 名单列头 =', JSON.stringify(headers));
  await shot(c, '06-批改工作台-名单-待录分列.png');

  // 390px：卡片上的「待录分 N 题」
  await setViewport(c, 390, 844);
  await sleep(1500);
  const facts = await evaluate(c, `[...document.querySelectorAll('.gw-card__fact')]
    .map(e => e.innerText.trim())`);
  console.log('[CHECK] 卡片事实 =', JSON.stringify(facts.slice(0, 6)));
  await shot(c, '07-批改工作台-390-待录分带单位.png');
  await setViewport(c, 1440, 900);

  // ── 作业详情（同一口径对照） ──
  await goto(c, `/assignments/${DEMO.assignment_id}`, '待批改');
  await sleep(1500);
  const detail = await evaluate(c, `(() => {
    const t = document.body.innerText;
    const m = t.match(/待批改\\s*\\n?\\s*\\d+/);
    return { hit: m ? m[0].replace(/\\s+/g, ' ') : '', hasPending: t.includes('待批改') };
  })()`);
  console.log('[CHECK] 作业详情待批改 =', JSON.stringify(detail));
  await shot(c, '08-作业详情-待批改-学生维度对照.png');

  console.log('done');
}

main().catch((e) => { console.error('FAILED', e.message); process.exit(1); });
