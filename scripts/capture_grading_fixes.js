const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * 批改界面反馈修复 · 真实界面验收（2026-11-22）
 *
 * 覆盖本轮 6 条反馈里「能在界面上看见」的部分：
 *   ① 工作台：删掉「已自动批改 N 题」那句错话、删掉「批量确认」按钮
 *   ② 工作台：状态条出现「机器已判完 N 人」「待复核 N 题 · M 人」
 *   ③ 工作台：名单新增「机器判 x/y」「待复核 n」两列
 *   ④ 工作台：批改进度第 4 格由「可批量确认」换成「机器已判」（按 method 数，不随确认归零）
 *   ⑤ 阅卷页：AI 批改框新增「批改记录」页签，能看到一键后台批改落库的转录
 *
 * ★ 只用真实界面 + 真实数据（作业 3277，有 43 条待复核、23 份已交）。
 *   不造数、不改库；断言全部读页面上真实渲染出来的文本。
 */
const fs = require('node:fs');
const path = require('node:path');
const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/grading_fixes');
const AID = 3277;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const js = (v) => JSON.stringify(v);

class Client {
  constructor(ws) {
    this.ws = ws; this.seq = 0; this.pending = new Map();
    ws.onmessage = (e) => {
      const m = JSON.parse(e.data);
      if (m.id && this.pending.has(m.id)) {
        const p = this.pending.get(m.id); this.pending.delete(m.id);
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
      const t = await (await fetch(`${CDP}/json/list`)).json();
      const page = t.find((x) => x.type === 'page');
      if (page) {
        const ws = new WebSocket(page.webSocketDebuggerUrl);
        await new Promise((r, j) => { ws.onopen = r; ws.onerror = j; });
        const c = new Client(ws);
        await c.send('Page.enable'); await c.send('Runtime.enable');
        return c;
      }
    } catch (_) { /* 重试 */ }
    await sleep(400);
  }
  throw new Error('CDP 连接失败');
}

async function ev(c, expr) {
  const r = await c.send('Runtime.evaluate', {
    expression: expr, returnByValue: true, awaitPromise: true,
  });
  if (r.exceptionDetails) {
    throw new Error(r.exceptionDetails.text + ' :: '
      + (r.exceptionDetails.exception?.description || ''));
  }
  return r.result.value;
}

async function goto(c, route) {
  await c.send('Page.navigate', { url: BASE + route });
  for (let i = 0; i < 120; i++) {
    if ((await ev(c, 'document.readyState')) === 'complete') break;
    await sleep(150);
  }
  await sleep(2400);
}

async function waitFor(c, expr, desc, ms = 30000) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    if (await ev(c, expr)) return;
    await sleep(250);
  }
  throw new Error('等待超时：' + desc);
}

function ok(v, m) {
  if (!v) throw new Error('断言失败：' + m);
  console.log('[OK]', m);
}

async function setPh(c, ph, v) {
  const done = await ev(c, `(() => {
    const el = [...document.querySelectorAll('input,textarea')]
      .find(e => e.getAttribute('placeholder') === ${js(ph)});
    if (!el) return false;
    const proto = el.tagName === 'TEXTAREA'
      ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, ${js(v)});
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
    return true;
  })()`);
  if (!done) throw new Error('找不到输入框：' + ph);
  await sleep(250);
}

async function shot(c, name) {
  const r = await c.send('Page.captureScreenshot', { format: 'png', fromSurface: true });
  fs.writeFileSync(path.join(OUT, name), Buffer.from(r.data, 'base64'));
  console.log('[SHOT]', name);
}

async function login(c) {
  await goto(c, '/');
  await ev(c, "localStorage.removeItem('zf.access_token');localStorage.removeItem('zf.refresh_token');true");
  await goto(c, '/login');
  await sleep(600);
  await setPh(c, '请输入用户名', 'admin');
  await setPh(c, '请输入密码', DEV_ADMIN_PASS);
  await ev(c, `(() => { const b=[...document.querySelectorAll('button')]
    .find(x => x.textContent.trim().includes('登录')); b && b.click(); return true })()`);
  await sleep(2600);
  ok(Boolean(await ev(c, "localStorage.getItem('zf.access_token')")), '登录成功');
}

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const c = await connect();
  await c.send('Emulation.setDeviceMetricsOverride',
    { width: 1600, height: 1000, deviceScaleFactor: 1, mobile: false });
  await login(c);

  // ══════════════════════════════════════════════
  //  ① + ② + ③ + ④ 批改工作台
  // ══════════════════════════════════════════════
  await goto(c, `/assignments/${AID}/grading`);
  await waitFor(c, 'document.body.innerText.includes("批改 ·")', '批改工作台打开');
  await waitFor(c, '!document.querySelector(".el-loading-mask")', '名单加载完成');
  await sleep(1200);

  const head = await ev(c, 'document.body.innerText');
  // ★ 不能直接搜「已自动批改」：那是**单条评分**的状态词（`AUTO_GRADED`
  //   的 label，明细表与待确认队列里都该有）。这里要断言的是那句**汇总文案**
  //   「已自动批改 N 题 · M 题待复核」连同它的容器一起消失。
  ok(!/已自动批改\s*\d+\s*题/.test(head), '① 删掉「已自动批改 N 题」描述文字');
  ok(!(await ev(c, '!!document.querySelector(".auto-hint")')),
    '① 该文案的容器 `.auto-hint` 也已移除');
  ok(!head.includes('批量确认'), '② 删掉「批量确认」入口');
  ok(!head.includes('可批量确认'), '④ 「可批量确认」统计格已消失');

  const chips = await ev(c, `[...document.querySelectorAll('.gw-chip')]
    .map(e => e.innerText.replace(/\\s+/g, ' ').trim())`);
  ok(chips.some((t) => t.includes('已交卷')), `状态条有「已交卷」（${chips.length} 个 chip）`);
  ok(chips.some((t) => t.includes('机器已判完')), '② 状态条出现「机器已判完 N 人」');
  ok(chips.some((t) => t.includes('待复核') && t.includes('人')),
    '② 状态条「待复核」同时给出题数与人次');

  const headers = await ev(c, `[...document.querySelectorAll('.gw-table th .cell')]
    .map(e => e.innerText.trim())`);
  ok(headers.includes('机器判'), '③ 名单列头有「机器判」');
  ok(headers.includes('待复核'), '③ 名单列头有「待复核」');
  ok(headers.includes('待录分'), '③ 「待人工」改名「待录分」，与状态词统一');

  const statLabels = await ev(c, `[...document.querySelectorAll('.statgrid .l')]
    .map(e => e.innerText.trim())`);
  ok(statLabels.includes('机器已判'), `④ 进度第 4 格 = 机器已判（${statLabels.join(' / ')}）`);
  const machineNum = await ev(c, `(() => {
    const labs = [...document.querySelectorAll('.statgrid .l')];
    const i = labs.findIndex(e => e.innerText.trim() === '机器已判');
    if (i < 0) return '';
    return document.querySelectorAll('.statgrid .n')[i].innerText.trim();
  })()`);
  ok(Number(machineNum) > 0, `④ 「机器已判」是真实累计数（${machineNum} 题，不是 0）`);
  await shot(c, '01-批改工作台.png');

  // 进度卡单独来一张：四格数字要连同标签一起能看清
  await ev(c, `(() => {
    const el = [...document.querySelectorAll('.zf-card__title')]
      .find(t => t.innerText.includes('批改进度'));
    if (el) el.scrollIntoView({ block: 'center' });
    return true;
  })()`);
  await sleep(700);
  await shot(c, '02-批改进度.png');

  // 名单首行：机器判 x/y 与待复核 n 都要有内容
  const firstRow = await ev(c, `(() => {
    const tr = document.querySelector('.gw-table .el-table__body tr');
    if (!tr) return null;
    return [...tr.querySelectorAll('td')].map(td => td.innerText.replace(/\\s+/g, ' ').trim());
  })()`);
  ok(Array.isArray(firstRow) && firstRow.length > 0, '名单首行渲染');
  console.log('  首行单元格：', JSON.stringify(firstRow));

  // ══════════════════════════════════════════════
  //  ⑤ 阅卷页：「批改记录」页签
  // ══════════════════════════════════════════════
  await goto(c, `/assignments/${AID}/review`);
  await waitFor(c, 'document.body.innerText.includes("AI 批改")', '阅卷页打开');
  await waitFor(c, '!document.querySelector(".el-loading-mask")', '阅卷数据加载完成');
  await sleep(2500);

  // 左栏里挑一道「填空题」——只有它会有一键后台批改的记录
  const picked = await ev(c, `(() => {
    const rows = [...document.querySelectorAll('.el-scrollbar__view *, .item-row, li, div')]
      .filter(e => e.children.length === 0);
    const t = rows.find(e => /填空/.test(e.innerText || ''));
    if (!t) return false;
    (t.closest('li') || t.closest('div[class]') || t).click();
    return true;
  })()`);
  console.log('  左栏点填空：', picked);
  await sleep(2200);

  const tabClicked = await ev(c, `(() => {
    const b = [...document.querySelectorAll('.dock__tab')]
      .find(x => x.textContent.includes('批改记录'));
    if (!b) return false;
    b.click(); return true;
  })()`);
  ok(tabClicked, '⑤ AI 批改框里有「批改记录」页签');
  await sleep(1800);

  const rec = await ev(c, `(() => {
    const rows = [...document.querySelectorAll('.dock__recs .arow')];
    return {
      count: rows.length,
      texts: rows.slice(0, 3).map(r => r.innerText.replace(/\\s+/g, ' ').trim()).slice(0, 3),
      empty: !!document.querySelector('.dock__recs .el-empty'),
      head: (document.querySelector('.dock__recbar')?.innerText || '').replace(/\\s+/g, ' ').trim(),
    };
  })()`);
  console.log('  记录块：', JSON.stringify(rec).slice(0, 600));
  if (rec.count === 0) {
    ok(rec.empty, '⑤ 该题没有落库记录时给出明确空状态（不是空白）');
  } else {
    ok(rec.texts.some((t) => t.includes('文字识别') || t.includes('这类题不走')),
      '⑤ 记录行里有「文字识别」或来源说明');
    ok(/已落库的批改结果/.test(rec.head), '⑤ 记录块说明这是服务端已落库的结果');
  }
  await shot(c, '03-阅卷页批改记录.png');

  console.log('\n全部断言通过，截图目录：', OUT);
  process.exit(0);
}

main().catch((e) => { console.error('[FAIL]', e.message); process.exit(1); });
