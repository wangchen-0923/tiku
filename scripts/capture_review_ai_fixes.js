const { adminPass: DEV_ADMIN_PASS, sysadminPass: DEV_SYSADMIN_PASS } = require('./devcreds');
/**
 * 阅卷页 AI 批改区 17 条实测问题的真实界面验收（2026-11-21）。
 *
 * 用 Edge CDP 真实登录 + 真实点击 + 真实按键，不引入任何依赖。
 * 每一步都留一张图：截图不是为了好看，是为了**看一眼**——
 * 「接口 200」证明不了左栏徽标减了、队列恢复没恢复、右栏能不能滚到底。
 *
 * 用法：
 *   1) Edge 带调试端口启动过一次（--remote-debugging-port=9222）
 *   2) node scripts/capture_review_ai_fixes.js
 *
 * ★ 数据前提：作业 3277「测试1020 · 新批改方案裁剪副本（验收专用）」，
 *   第 31 题（FILL_BLANK，23 份）—— 已批 4 / 待复核 2 / 未批 17。
 *   脚本会真的落分（老师点「保存并下一位」就是会落分），只动这一份演示作业。
 */
const fs = require('node:fs');
const path = require('node:path');

const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/review_ai_fix_screens');
const ASSIGN_ID = 3277;
const ITEM_SEQ = 31;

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
  const t = await waitFor(c, 'document.readyState === "complete"', 20000);
  if (waitExpr) await waitFor(c, waitExpr, 20000);
  return t;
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
async function clickText(c, text, selector = 'button') {
  const ok = await evaluate(c, `(() => {
    const el = [...document.querySelectorAll(${js(selector)})]
      .find((e) => (e.textContent || '').trim().includes(${js(text)})
                   && e.offsetParent !== null);
    if (!el) return false;
    el.scrollIntoView({ block: 'center' });
    el.click();
    return true;
  })()`);
  if (!ok) throw new Error(`找不到可点击元素：${text}`);
  await sleep(300);
}
/** 在 document.body 上按一次键（老师不聚焦输入框时按的就是这里）。 */
async function pressKey(c, key, vk, code) {
  const codeName = code || (key === 'Enter' ? 'Enter' : `Key${key.toUpperCase()}`);
  for (const type of ['keyDown', 'keyUp']) {
    await c.send('Input.dispatchKeyEvent', {
      type, key, code: codeName, windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk,
      text: key === 'Enter' ? '\r' : undefined,
    });
  }
  await sleep(250);
}
const pressEnter = (c) => pressKey(c, 'Enter', 13);
/**
 * 收起下拉并让焦点离开输入控件。
 *
 * ★★ 不这么做的话 Enter 会被吞掉：筛选下拉（el-select）展开时焦点在它的
 *    input 里，页面快捷键把「在输入框里按 Enter」当成换行处理、直接 return。
 *    第一版脚本就是这么虚过的 —— 连按 8 次 Enter 一次都没保存，
 *    而「题号没变」看起来完全正确（假绿）。
 */
async function closeDropdown(c) {
  // ★ 只有弹层真的开着才按 Esc：Escape 在阅卷页是「退出」快捷键，
  //   没有弹层时按它会把页面弹回上一屏（第一版脚本就是这么把页面弄丢的）。
  const popperOpen = await evaluate(c, `[...document.querySelectorAll('.el-popper')]
    .some(el => el.offsetParent !== null)`);
  if (popperOpen) await pressKey(c, 'Escape', 27, 'Escape');
  await evaluate(c, `(() => {
    if (document.activeElement && document.activeElement.blur) {
      document.activeElement.blur();
    }
    const t = document.querySelector('.review__title');
    if (t) t.click();
    return true;
  })()`);
  await sleep(350);
}
/** 切「全部 / 未批 / 待复核」筛选（点开下拉 → 点选项 → 收起）。 */
async function setFilter(c, label) {
  const opened = await evaluate(c, `(() => {
    const sel = document.querySelector('.zf-row .el-select');
    if (!sel) return false;
    sel.querySelector('.el-select__wrapper, .select-trigger, .el-input')?.click();
    return true;
  })()`);
  if (!opened) throw new Error('找不到筛选下拉');
  await sleep(600);
  const picked = await evaluate(c, `(() => {
    const opt = [...document.querySelectorAll('.el-select-dropdown__item')]
      .find(e => e.textContent.trim() === ${js(label)});
    if (!opt) return false;
    opt.click(); return true;
  })()`);
  if (!picked) throw new Error(`下拉里找不到「${label}」`);
  await sleep(1200);
  await closeDropdown(c);
}
/** 左栏当前题的「已批/总数」与「待复核 N」——保存有没有生效只能看它们。 */
async function counts(c) {
  return evaluate(c, `(() => {
    const a = document.querySelector('.item--active');
    const tags = [...(a?.querySelectorAll('.el-tag') || [])]
      .map(e => e.textContent.trim());
    return {
      seq: (a?.querySelector('.item__seq')?.textContent || '').trim(),
      review: (a?.querySelector('.item__review')?.textContent || '').trim(),
      count: tags.join('|'),
    };
  })()`);
}
async function shot(c, name) {
  await sleep(700);
  const r = await c.send('Page.captureScreenshot', {
    format: 'png', fromSurface: true, captureBeyondViewport: false,
  });
  fs.writeFileSync(path.join(OUT, name), Buffer.from(r.data, 'base64'));
  log('  [SHOT]', name);
}

/** 页面事实：左栏/中栏/右栏的状态快照（断言用，不靠肉眼）。 */
async function facts(c) {
  return evaluate(c, `(() => {
    const t = (document.body.innerText || '');
    const active = document.querySelector('.item--active');
    const mid = document.querySelector('.panel--mid .panel__head');
    const score = document.querySelector('.score');
    const dock = document.querySelector('.dock');
    const rows = [...document.querySelectorAll('.dock__list .arow')];
    return {
      route: location.pathname,
      activeSeq: (active?.querySelector('.item__seq')?.textContent || '').trim(),
      activeBadge: (active?.querySelector('.item__review')?.textContent || '').trim(),
      activeCount: ([...(active?.querySelectorAll('.el-tag') || [])]
        .map(e => e.textContent.trim()).join('|')),
      mid: (mid?.innerText || '').replace(/\\s+/g, ' ').trim(),
      filter: (document.querySelector('.zf-row .el-select input')?.value || ''),
      dockVisible: !!dock,
      dockRows: rows.length,
      dockFocusFirst: (rows[0]?.className || '').includes('is-focus'),
      dockFirstRow: (rows[0]?.innerText || '').replace(/\\s+/g, ' ').trim(),
      dockNow: (document.querySelector('.dock__now')?.innerText || '').trim(),
      dockStat: (document.querySelector('.dock__stat')?.innerText || '').replace(/\\s+/g, ' ').trim(),
      dockEmpty: (document.querySelector('.dock__body')?.innerText || '').slice(0, 160),
      scoreScroll: score ? {
        h: score.scrollHeight, ch: score.clientHeight,
        top: Math.round(score.scrollTop),
        canScroll: score.scrollHeight > score.clientHeight + 4,
        atBottom: Math.round(score.scrollTop + score.clientHeight) >= score.scrollHeight - 4,
        overflowY: getComputedStyle(score).overflowY,
      } : null,
      toast: [...document.querySelectorAll('.el-message')]
        .map(e => e.textContent.trim()).join(' | '),
      hasReviewOption: t.includes('待复核'),
    };
  })()`);
}
/** 设分数：点快捷分按钮（真实老师也这么点），不直接改 input.value。 */
async function setScoreByQuick(c, pick = 3) {
  const ok = await evaluate(c, `(() => {
    const btn = [...document.querySelectorAll('.score__quick button')][${pick}];
    if (!btn) return false;
    btn.click();
    return true;
  })()`);
  if (!ok) throw new Error('找不到快捷给分按钮');
  await sleep(250);
}

const results = [];
async function step(name, fn) {
  log(`\n[STEP] ${name}`);
  try {
    const info = await fn();
    results.push({ name, ok: true, info });
    if (info) log('       →', JSON.stringify(info));
  } catch (e) {
    results.push({ name, ok: false, info: e.message });
    log('  [FAIL]', e.message);
  }
}

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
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
  const userPh = ph.find((p) => p && (p.includes('用户名') || p.includes('账号')));
  const passPh = ph.find((p) => p && p.includes('密码'));
  await setPlaceholder(c, userPh, 'admin');
  await setPlaceholder(c, passPh, DEV_ADMIN_PASS);
  await clickText(c, '登录');
  await sleep(2000);

  // ══ 1 打开阅卷页：耗时 + 左栏计数 ══
  await step('S1 打开阅卷页（问题 1：预览加载慢）', async () => {
    const t0 = Date.now();
    await c.send('Page.navigate', { url: `${BASE}/assignments/${ASSIGN_ID}/review` });
    const tItems = await waitFor(c, 'document.querySelectorAll(".item").length > 0', 30000);
    const tRows = await waitFor(
      c, '!!document.querySelector(".panel--mid .panel__head").innerText.trim()'
        + ' && !document.querySelector(".panel--mid .panel__head").innerText.includes("答题图")',
      30000);
    const f = await facts(c);
    await shot(c, '01-打开阅卷页-左栏题号与计数.png');
    return {
      '左栏就绪ms': tItems, '首份名单就绪ms': tRows, '总ms': Date.now() - t0,
      '当前题': f.activeSeq, '计数': f.activeCount, '待复核徽标': f.activeBadge,
    };
  });

  // ══ 2 题内换人耗时（问题 1b）══
  await step('S2 题内换一份的响应（问题 1：识别/看图慢）', async () => {
    const before = (await facts(c)).mid;
    const t0 = Date.now();
    await clickText(c, '下一份');
    let after = before;
    for (let i = 0; i < 60; i++) {
      await sleep(50);
      after = (await facts(c)).mid;
      if (after !== before) break;
    }
    return { '换人ms': Date.now() - t0, before: before.slice(0, 40), after: after.slice(0, 40) };
  });

  // ══ 3 右栏错因按题型（问题 2.1）+ 可滚动（问题 2.2）══
  await step('S3 右栏：常见错因按题型排序 + 可滚到底（问题 2.1 / 2.2）', async () => {
    const chips = await evaluate(c, `(() => {
      const box = [...document.querySelectorAll('.score__etags, .etags, .score')]
        .find(e => (e.innerText || '').includes('常见错因'));
      if (!box) return null;
      const btns = [...box.querySelectorAll('button, .el-check-tag, .el-tag')]
        .map(e => e.textContent.trim()).filter(Boolean);
      return { text: box.innerText.replace(/\\s+/g, ' ').slice(0, 240), btns: btns.slice(0, 10) };
    })()`);
    await shot(c, '02-右栏-常见错因四类（按题型排序）.png');
    const f0 = await facts(c);
    await evaluate(c, `(() => {
      const s = document.querySelector('.score');
      if (s) s.scrollTop = s.scrollHeight;
      return s ? Math.round(s.scrollTop) : -1;
    })()`);
    await sleep(400);
    const f1 = await facts(c);
    await shot(c, '03-右栏-滚到最底部.png');
    // ★ 1440×900 上「填空题」内容本来就装得下（h==ch），不能拿它证明「能滚」。
    //   换到 1440×760（≈1366×768 笔记本的可用高度）再验一次：
    //   内容超出时必须能滚到底，这才是老师真实的屏幕。
    await c.send('Emulation.setDeviceMetricsOverride', {
      width: 1440, height: 760, deviceScaleFactor: 1, mobile: false,
    });
    await sleep(900);
    const f2 = await facts(c);
    await evaluate(c, `(() => {
      const s = document.querySelector('.score');
      if (s) s.scrollTop = s.scrollHeight;
      return true;
    })()`);
    await sleep(400);
    const f3 = await facts(c);
    await shot(c, '03b-1440x760-右栏滚到底.png');
    await c.send('Emulation.setDeviceMetricsOverride', {
      width: 1440, height: 900, deviceScaleFactor: 1, mobile: false,
    });
    await sleep(600);
    return { chips, '溢出': f0.scoreScroll?.overflowY,
      '1440x900 h/ch': `${f0.scoreScroll?.h}/${f0.scoreScroll?.ch}`,
      '1440x760 可滚': f2.scoreScroll?.canScroll,
      '1440x760 h/ch': `${f2.scoreScroll?.h}/${f2.scoreScroll?.ch}`,
      '1440x760 滚到底': f3.scoreScroll?.atBottom };
  });

  // ══ 4 AI 批改：队列、统计文案、学号姓名、文字识别、置信度 ══
  await step('S4 跑 2 份新 AI 批改（问题 1.1/1.2/1.3/1.6）', async () => {
    await evaluate(c, `(() => { const s = document.querySelector('.score'); if (s) s.scrollTop = 0; return true; })()`);
    // ★ 用「本次真的多出几份结论」当停止条件，而不是「统计里数字够大」：
    //   已经批过的行也在统计里（已批改 6），拿总数判断会在派发前就满足。
    const parse = (stat) => {
      const g = stat.match(/(\d+)\s*已批改/);
      const r = stat.match(/(\d+)\s*待复核/);
      return (g ? Number(g[1]) : 0) + (r ? Number(r[1]) : 0);
    };
    const base = parse((await facts(c)).dockStat || '');
    // ★ 本题已经批完时「开始批改」是禁用的：这时不当作失败，
    //   直接拿现有队列截图（再来一遍验收时不会再有人可批）。
    const startDisabled = await evaluate(c, `(() => {
      const b = [...document.querySelectorAll('.dock__primary button')]
        .find(e => (e.textContent || '').includes('开始批改'));
      return !b || b.disabled;
    })()`);
    if (startDisabled) {
      const f = await facts(c);
      await shot(c, '04-AI批改窗口-已批改待复核跳过.png');
      return { 说明: '本题已无未批的份，未派发新任务（复用现有队列）',
        stat: f.dockStat, now: f.dockNow, rows: f.dockRows,
        '首位是当前份': f.dockFocusFirst, 首行: f.dockFirstRow };
    }
    await clickText(c, '开始批改本题');
    const t0 = Date.now();
    let stat = '';
    while (Date.now() - t0 < 150000) {
      stat = (await facts(c)).dockStat || '';
      if (parse(stat) >= base + 2) break;
      await sleep(1000);
    }
    const gain = parse(stat) - base;
    if (gain < 1) throw new Error(`队列没有产出结论：统计仍是「${stat}」`);
    await clickText(c, '终止');
    await waitFor(c, 'document.querySelector(".dock__now") && document.querySelector(".dock__now").innerText.includes("已终止")', 90000);
    const f = await facts(c);
    const rowInfo = await evaluate(c, `(() => {
      const rows = [...document.querySelectorAll('.dock__list .arow')].slice(0, 4);
      return rows.map(r => ({
        text: r.innerText.replace(/\\s+/g, ' ').trim(),
        focus: r.className.includes('is-focus'),
        confColors: [...r.querySelectorAll('*')].map(e => getComputedStyle(e).color)
          .filter((v, i, a) => a.indexOf(v) === i).slice(0, 6),
      }));
    })()`);
    await shot(c, '04-AI批改窗口-已批改待复核跳过.png');
    return { 本次新增结论: gain, stat: f.dockStat, now: f.dockNow, rows: f.dockRows,
      '首位是当前份': f.dockFocusFirst, 首行: f.dockFirstRow, rowInfo };
  });

  // ══ 5 队列点「查看」→ 预览同步（问题 6）══
  await step('S5 队列点「查看」→ 预览与队列同步（问题 6）', async () => {
    const f0 = await facts(c);
    const clicked = await evaluate(c, `(() => {
      const btns = [...document.querySelectorAll('.dock__list .arow__jump')]
        .filter(b => b.textContent.trim() === '查看');
      if (!btns.length) return null;
      const row = btns[0].closest('.arow');
      const txt = row.innerText.replace(/\\s+/g, ' ').trim();
      btns[0].click();
      return txt;
    })()`);
    await sleep(1500);
    const f1 = await facts(c);
    await shot(c, '05-队列查看-预览同步.png');
    return { 点的行: clicked, 中栏: f1.mid.slice(0, 60), '队列首位': f1.dockFirstRow, 之前: f0.mid.slice(0, 60) };
  });

  // ══ 6 刷新后队列不丢（问题 1.8）══
  await step('S6 F5 刷新 → 队列与服务端对齐（问题 1.8）', async () => {
    await c.send('Page.reload');
    await waitFor(c, 'document.querySelectorAll(".item").length > 0', 30000);
    await sleep(2500);
    const f = await facts(c);
    await shot(c, '06-刷新后-队列恢复.png');
    return { 队列行数: f.dockRows, 状态行: f.dockNow, 统计: f.dockStat,
      当前题: f.activeSeq };
  });

  // ══ 7 待复核下点「查看已批改任务」（问题 5）══
  await step('S7 筛选「待复核」时点已批改任务不报错（问题 5）', async () => {
    const hasReview = (await facts(c)).activeBadge;
    if (!hasReview) throw new Error('当前题没有待复核，无法复现问题 5');
    await setFilter(c, '待复核');
    const fReview = await facts(c);
    await shot(c, '07-筛选待复核.png');
    // 点队列里一条已批改的「查看」
    const clicked = await evaluate(c, `(() => {
      const rows = [...document.querySelectorAll('.dock__list .arow')]
        .filter(r => r.className.includes('arow--graded'));
      const btn = rows[0]?.querySelector('.arow__jump');
      if (!btn) return null;
      const txt = rows[0].innerText.replace(/\\s+/g, ' ').trim();
      btn.click();
      return txt;
    })()`);
    await sleep(1800);
    const f2 = await facts(c);
    await shot(c, '08-待复核下查看已批改-自动切回全部.png');
    return { 筛选后: fReview.filter, 点的行: clicked, 之后的筛选: f2.filter,
      中栏: f2.mid.slice(0, 60), 报错提示: f2.toast || '（无）' };
  });

  // ══ 8 保存并下一位：留本题、移出待复核、左栏即时变化（问题 2/3/4）══
  await step('S8 待复核保存并下一位：留在本题 + 左栏即时减（问题 2/3/4）', async () => {
    // 回到「待复核」筛选
    await setFilter(c, '待复核');
    const before = await counts(c);
    const fBefore = await facts(c);
    await setScoreByQuick(c, 3);
    await closeDropdown(c);
    await pressEnter(c);
    await sleep(3000);
    const after = await counts(c);
    const fAfter = await facts(c);
    await shot(c, '09-复核保存后-留本题-徽标减一.png');
    // ★ 真断言：这一次必须真的落库（计数变了），否则下面「题号没变」毫无意义
    if (fAfter.route !== fBefore.route || !after.seq) {
      throw new Error(
        `按 Enter 之后离开了阅卷页（${fBefore.route} → ${fAfter.route}）——`
        + '这不是「保存并下一位」该有的行为');
    }
    if (after.count === before.count && after.review === before.review) {
      throw new Error(
        `保存没生效：计数与徽标都没变（${before.count} / ${before.review}”；`
        + `提示=${fAfter.toast || '无'}）`);
    }
    return {
      之前: { 题: before.seq, 计数: before.count, 徽标: before.review,
        中栏: fBefore.mid.slice(0, 40) },
      之后: { 题: after.seq, 计数: after.count, 徽标: after.review,
        中栏: fAfter.mid.slice(0, 40), 提示: fAfter.toast },
    };
  });

  // ══ 9 连按 Enter 不换题（问题 2）══
  await step('S9 换个一份没批过的题，连按 Enter 11 次：题号不变且每次真落分（问题 2）', async () => {
    // ★ 挑一道「一份都没批过」的题（左栏计数 0/N）：题内至少还有 11 份要批，
    //   才能撑住「连按 11 次」而不因为题批完自然换到下一题。
    //   ★ 不写死题号：演示数据会被反复跑，写死第二次就挑到已批完的题。
    await setFilter(c, '全部');
    const target = await evaluate(c, `(() => {
      const lis = [...document.querySelectorAll('.item')];
      for (const li of lis) {
        const tag = [...li.querySelectorAll('.el-tag')]
          .map(e => e.textContent.trim()).find(t => t.includes('/'));
        if (!tag) continue;
        const [done, total] = tag.split('/').map(Number);
        if (done === 0 && total >= 11) {
          const seq = li.querySelector('.item__seq').textContent.trim();
          li.click();
          return { seq, tag };
        }
      }
      return null;
    })()`);
    if (!target) throw new Error('左栏没有「一份都没批过、且 ≥11 份」的题可用');
    await waitFor(c, `document.querySelector('.panel--mid .panel__head')
      .innerText.includes(${js(target.seq)})`, 20000);
    await sleep(1500);
    const start = await counts(c);
    if (start.seq !== target.seq) {
      throw new Error(`没切到 ${target.seq}（当前 ${start.seq}）`);
    }
    const seen = [];
    for (let i = 0; i < 11; i++) {
      await setScoreByQuick(c, 2);
      await closeDropdown(c);
      await pressEnter(c);
      await sleep(1500);
      const n = await counts(c);
      seen.push(`${n.seq}/${n.count}`);
    }
    const after = await counts(c);
    await shot(c, '10-连按Enter11次-仍是同一题.png');
    const sameSeq = seen.every((s) => s.startsWith(target.seq));
    // ★ 与 S8 同理：Enter 被吞掉时「题号没变」也是绿的，必须同时要求计数变化
    const progressed = after.count !== start.count;
    if (!sameSeq) throw new Error(`连按 Enter 换了题：${JSON.stringify(seen)}`);
    if (!progressed) {
      throw new Error(`连按 11 次 Enter 一次都没落分（计数仍是 ${start.count}）——`
        + '按键被输入框吃掉了，这条「不换题」是假绿');
    }
    return { 用题: target.seq, 起始: `${start.seq}/${start.count}`, 逐步: seen,
      结果: `${after.seq}/${after.count}`, '全部同题': sameSeq, '确有落分': progressed };
  });

  // ══ 10 1024 窄屏：右栏仍可滚到底 ══
  await step('S10 1024 窄屏右栏可滚到底（问题 2.2）', async () => {
    await c.send('Emulation.setDeviceMetricsOverride', {
      width: 1024, height: 800, deviceScaleFactor: 1, mobile: false,
    });
    await sleep(1200);
    const f0 = await facts(c);
    await evaluate(c, `(() => { const s = document.querySelector('.score'); if (s) s.scrollTop = s.scrollHeight; return true; })()`);
    await sleep(400);
    const f1 = await facts(c);
    await shot(c, '11-1024窄屏-右栏滚到底.png');
    await c.send('Emulation.setDeviceMetricsOverride', {
      width: 1440, height: 900, deviceScaleFactor: 1, mobile: false,
    });
    // ★ 光「能滚」不够：上一版在 1024 下把右栏压成了 32px 高的一条，
    //   滚动条存在但内容根本露不出来。这里同时要求有可见高度。
    const ch = f0.scoreScroll?.ch ?? 0;
    if (ch < 200) {
      throw new Error(`1024 视口下右栏只有 ${ch}px 高（应为可见面板），`
        + '内容被压扁，滚动条形同虚设');
    }
    return { 可滚: f0.scoreScroll?.canScroll, 滚到底: f1.scoreScroll?.atBottom,
      h_ch: `${f0.scoreScroll?.h}/${ch}` };
  });

  // ── 汇总 ──
  const ok = results.filter((r) => r.ok).length;
  log(`\n===== 步骤 ${ok}/${results.length} 走通 =====`);
  for (const r of results) {
    log(` ${r.ok ? 'OK  ' : 'FAIL'} ${r.name}`);
    if (!r.ok) log('       ', r.info);
  }
  fs.writeFileSync(path.join(OUT, 'steps.json'),
    JSON.stringify(results, null, 2), 'utf8');
  log('截图与步骤记录：' + OUT);
}

main().catch((e) => { console.error('FAIL', e); process.exit(1); });
