// 一题多知识点（2026-12-01）验收截图：
//   详情看「主 1 + 相关 2」→ 编辑区多选与主知识点 → 下拉分两组 →
//   加一个点并改主 → 保存后详情反映新主次。
// 依赖脚本外造的一道演示题（题干以「【演示·一题多知识点】」开头），拍完硬删。
const fs = require('node:fs');
const path = require('node:path');
const { adminPass: DEV_ADMIN_PASS } = require('./devcreds');

const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const WEB = process.env.WEB || 'http://127.0.0.1:5173';
const API = process.env.API || 'http://127.0.0.1:8001';
const OUT = process.env.OUT || path.resolve('D:/tiku/artifacts/multi_node');
const USER = process.env.USER_NAME || 'admin';
const PASS = process.env.PASS || DEV_ADMIN_PASS;
const KEYWORD = '一题多知识点';
const NEW_NODE_NAME = '游标卡尺的结构与规格';
const NEW_PRIMARY_NAME = '游标卡尺的刻线原理';

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const js = (v) => JSON.stringify(v);

async function login() {
  const r = await fetch(`${API}/api/v1/auth/login/`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: USER, password: PASS }),
  });
  const j = await r.json();
  if (!j.data || !j.data.access_token) throw new Error('登录失败');
  return { access: j.data.access_token, refresh: j.data.refresh_token || '' };
}

async function main() {
  const toks = await login();
  fs.mkdirSync(OUT, { recursive: true });
  const targets = await (await fetch(`${CDP}/json/list`)).json();
  let page = targets.find((t) => t.type === 'page' && t.url.includes('5173'));
  if (!page) {
    page = await (await fetch(`${CDP}/json/new?about:blank`, { method: 'PUT' })).json();
  }
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((r) => (ws.onopen = r));
  let seq = 0; const pending = new Map();
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if (m.id && pending.has(m.id)) {
      const { res, rej } = pending.get(m.id); pending.delete(m.id);
      m.error ? rej(new Error(JSON.stringify(m.error))) : res(m.result);
    }
  };
  const send = (method, params = {}) => new Promise((res, rej) => {
    const id = ++seq; pending.set(id, { res, rej });
    ws.send(JSON.stringify({ id, method, params }));
  });
  await send('Page.enable'); await send('Runtime.enable');
  await send('Emulation.setDeviceMetricsOverride', {
    // ★ 高度给足：知识点行在表单中段，视口矮时下拉会向上翻转，
    //   顶部（第一组标题）直接跑到窗口外，截图里看不到分组。
    width: 1600, height: 1400, deviceScaleFactor: 1, mobile: false,
  });
  await send('Page.navigate', { url: WEB + '/' }); await sleep(2200);
  await send('Runtime.evaluate', {
    expression: `localStorage.setItem('zf.access_token', ${js(toks.access)});
                 localStorage.setItem('zf.refresh_token', ${js(toks.refresh)});`,
  });
  await send('Page.reload', { ignoreCache: true }); await sleep(2600);

  const evalJs = async (expr) => {
    const r = await send('Runtime.evaluate', {
      expression: expr, returnByValue: true, awaitPromise: true,
    });
    if (r.exceptionDetails) {
      throw new Error(r.exceptionDetails.exception?.description
        || r.exceptionDetails.text);
    }
    return r.result?.value;
  };
  const waitFor = async (expr, ms = 20000) => {
    const t0 = Date.now();
    while (Date.now() - t0 < ms) {
      if (await evalJs(expr)) return true;
      await sleep(350);
    }
    throw new Error('等待超时：' + expr);
  };
  const shot = async (name) => {
    const r = await send('Page.captureScreenshot', { format: 'png' });
    fs.writeFileSync(path.join(OUT, name), Buffer.from(r.data, 'base64'));
    console.log('SHOT', name);
  };

  // ── ① 题库列表：搜到演示题并打开详情 ──
  await send('Page.navigate', { url: WEB + '/questions' }); await sleep(3000);
  await waitFor(`!!document.querySelector('.filter-search input')`);
  // ★ 列表默认「只看可组卷」：上一轮保存会把题撤回成草稿，再跑就搜不到。
  //   先把这个筛选清掉，脚本才可重复执行（真实老师也会这么点）。
  await evalJs(`(() => {
    const tag = [...document.querySelectorAll('.el-tag')]
      .find((t) => t.innerText.includes('只看可组卷'));
    if (!tag) return false;
    const close = tag.querySelector('.el-tag__close');
    if (close) { close.click(); return true; }
    return false;
  })()`);
  await sleep(1600);
  await evalJs(`(() => {
    const el = document.querySelector('.filter-search input');
    el.focus(); el.value = ${js(KEYWORD)};
    el.dispatchEvent(new Event('input', { bubbles: true }));
    return true;
  })()`);
  await sleep(1800);
  const opened = await evalJs(`(() => {
    const link = [...document.querySelectorAll('.stem-link')]
      .find((a) => a.innerText.includes(${js(KEYWORD)}));
    if (!link) return false;
    link.click();
    return true;
  })()`);
  if (!opened) throw new Error('题库列表里没找到演示题');
  await waitFor(`!!document.querySelector('.qd__links')`);
  await sleep(900);
  const linkTexts = await evalJs(`[...document.querySelectorAll('.qd__links .el-tag')]
    .map((t) => t.innerText.trim().replace(/\\s+/g, ' '))`);
  console.log('LINKS', JSON.stringify(linkTexts));
  await shot('01-detail-multi-nodes.png');

  // ── ② 进入编辑：多选框里 3 个点 + 主知识点 ──
  const editClicked = await evalJs(`(() => {
    const b = [...document.querySelectorAll('.qd__actions button')]
      .find((x) => x.innerText.trim() === '编辑');
    if (!b) return false;
    b.click();
    return true;
  })()`);
  if (!editClicked) throw new Error('没找到「编辑」按钮');
  await waitFor(`!!document.querySelector('.el-form-item')`);
  await sleep(1500);
  const chips = await evalJs(`[...document.querySelectorAll('.el-select__selection .el-tag')]
    .map((t) => t.innerText.trim())`);
  console.log('CHIPS', JSON.stringify(chips));
  await shot('02-edit-multi-select.png');

  // ── ③ 展开知识点下拉：两个分组 ──
  const openedSelect = await evalJs(`(() => {
    const item = [...document.querySelectorAll('.el-form-item')]
      .find((f) => (f.querySelector('.el-form-item__label')?.innerText || '')
        .includes('知识点'));
    if (!item) return false;
    const wrap = item.querySelector('.el-select__wrapper');
    if (!wrap) return false;
    wrap.click();
    return true;
  })()`);
  if (!openedSelect) throw new Error('没找到知识点下拉');
  // ★ 下拉会自动滚到「已选中项」附近，于是首屏只看到第二组，
  //   截图里两组标题都不在 —— 看起来像「没有分组」。滚到顶再拍。
  // ★ 真正的滚动容器不止一个（el-scrollbar / 虚拟列表）。
  //   只设 `.el-select-dropdown__wrap` 无效——下拉仍停在已选项处，
  //   首屏只剩第二组，截图看起来像「没有分组」。
  await evalJs(`(() => {
    const dd = [...document.querySelectorAll('.el-select-dropdown')]
      .find((d) => d.offsetParent !== null);
    if (!dd) return false;
    [...dd.querySelectorAll('*')].forEach((x) => {
      if (x.scrollHeight > x.clientHeight + 2) x.scrollTop = 0;
    });
    return true;
  })()`);
  await sleep(700);
  const groups = await evalJs(`[...document.querySelectorAll('.el-select-group__title')]
    .filter((g) => g.offsetParent !== null).map((g) => g.innerText.trim())`);
  console.log('GROUPS', JSON.stringify(groups));
  await shot('03-node-options-groups.png');

  // 把「同课程其它章节（只能作次要）」组标题**精确**滚到容器顶部。
  // ★ 直接滚到底不行：同课程有 200 个点，底部只剩 C06 中段，
  //   组标题还在很上面，截图里根本看不到「次要可选其它章节」这件事。
  await evalJs(`(() => {
    const dd = [...document.querySelectorAll('.el-select-dropdown')]
      .find((d) => d.offsetParent !== null);
    if (!dd) return false;
    const title = [...dd.querySelectorAll('.el-select-group__title')]
      .find((x) => x.innerText.includes('同课程其它章节'));
    if (!title) return false;
    let box = title.parentElement;
    while (box && box !== dd && !(box.scrollHeight > box.clientHeight + 2)) {
      box = box.parentElement;
    }
    if (!box || box === dd) { title.scrollIntoView({ block: 'nearest' }); return true; }
    const cr = box.getBoundingClientRect();
    const tr = title.getBoundingClientRect();
    box.scrollTop += (tr.top - cr.top) - 8;
    return true;
  })()`);
  await sleep(700);
  await shot('03b-groups-secondary.png');

  // ── ④ 选一个新点（同任务内），再改主 ──
  const picked = await evalJs(`(() => {
    const items = [...document.querySelectorAll('.el-select-dropdown__item')]
      .filter((i) => i.offsetParent !== null);
    const hit = items.find((i) => i.innerText.includes(${js(NEW_NODE_NAME)}));
    if (!hit) return false;
    // ★ 重跑时它可能已经选中：再点一次会**取消**，脚本就不幂等了。
    if (!hit.classList.contains('is-selected')) hit.click();
    return true;
  })()`);
  if (!picked) throw new Error('下拉里没找到新知识点：' + NEW_NODE_NAME);
  await sleep(600);
  // 收起下拉
  await send('Input.dispatchKeyEvent', {
    type: 'keyDown', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27,
  });
  await send('Input.dispatchKeyEvent', {
    type: 'keyUp', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27,
  });
  await sleep(500);

  const primaryChanged = await evalJs(`(() => {
    const item = [...document.querySelectorAll('.el-form-item')]
      .find((f) => (f.querySelector('.el-form-item__label')?.innerText || '')
        .includes('主知识点'));
    if (!item) return false;
    (item.querySelector('.el-select__wrapper') || item).click();
    return true;
  })()`);
  if (!primaryChanged) throw new Error('没找到主知识点下拉');
  await sleep(900);
  const setPrimary = await evalJs(`(() => {
    const items = [...document.querySelectorAll('.el-select-dropdown__item')]
      .filter((i) => i.offsetParent !== null);
    const hit = items.find((i) => i.innerText.includes(${js(NEW_PRIMARY_NAME)}));
    if (!hit) return false;
    hit.click();
    return true;
  })()`);
  if (!setPrimary) throw new Error('主知识点下拉里没找到：' + NEW_PRIMARY_NAME);
  await sleep(700);
  await shot('04-edit-new-primary.png');

  // ── ⑤ 保存 → 详情反映新主 ──
  const saved = await evalJs(`(() => {
    const b = [...document.querySelectorAll('.qd__actions button')]
      .find((x) => x.innerText.trim() === '保存');
    if (!b) return false;
    b.click();
    return true;
  })()`);
  if (!saved) throw new Error('没找到「保存」按钮');
  await waitFor(`!document.querySelector('.qd__actions .el-button.is-loading')`, 30000);
  await sleep(2600);
  const after = await evalJs(`[...document.querySelectorAll('.qd__links .el-tag')]
    .map((t) => t.innerText.trim().replace(/\\s+/g, ' '))`);
  console.log('AFTER', JSON.stringify(after));
  await shot('05-after-save.png');

  fs.writeFileSync(path.join(OUT, 'stats.json'), JSON.stringify({
    before: linkTexts, chips, groups, after,
  }, null, 2));
  console.log('DONE');
  ws.close();
}

main().catch((e) => { console.error('FAIL', e); process.exit(1); });
