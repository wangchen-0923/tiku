// P3 单段知识卡验收截图：列表 → 单段正文 + 多块对照 → 选块 → 版本与引用 → 知识体系页。
// 全程**不保存**：只在界面上勾选块看对照，关掉即丢弃，不产生新版本。
const fs = require('node:fs');
const path = require('node:path');
const { adminPass: DEV_ADMIN_PASS } = require('./devcreds');

const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const WEB = process.env.WEB || 'http://127.0.0.1:5173';
const API = process.env.API || 'http://127.0.0.1:8001';
const OUT = process.env.OUT || path.resolve('D:/tiku/artifacts/p3_single_segment');
const USER = process.env.USER_NAME || 'admin';
const PASS = process.env.PASS || DEV_ADMIN_PASS;
// ★ 选「既有知识卡、又挂了资料」的知识点：块池里有 14 块，
//   才能演示「多块对照」；只换名字不改判据。
const NODE_NAME = '标准的概念';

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
    width: 1600, height: 1000, deviceScaleFactor: 1, mobile: false,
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
      throw new Error(String(r.exceptionDetails.exception?.description || r.exceptionDetails.text));
    }
    return r.result && r.result.value;
  };
  const shot = async (name) => {
    const r = await send('Page.captureScreenshot', { format: 'png' });
    fs.writeFileSync(path.join(OUT, name + '.png'), Buffer.from(r.data, 'base64'));
    console.log('SHOT', name);
  };
  const waitFor = async (expr, timeout = 30000) => {
    const t0 = Date.now();
    while (Date.now() - t0 < timeout) {
      if (await evalJs(expr)) return true;
      await sleep(300);
    }
    throw new Error('waitFor 超时：' + expr);
  };

  // 树默认是「我的课程」的第一门（机械基础）；目标知识点在「零件测量」。
  const switchCourse = async (label) => {
    await evalJs(`(() => {
      const sel = [...document.querySelectorAll('.el-select')]
        .find((s) => s.innerText.includes('机械基础')
                  || s.innerText.includes('零件测量')
                  || s.innerText.includes('选择课程'));
      if (!sel) return false;
      const wrap = sel.querySelector('.el-select__wrapper') || sel;
      wrap.click();
      return true;
    })()`);
    await sleep(700);
    const ok = await evalJs(`(() => {
      const items = [...document.querySelectorAll('.el-select-dropdown__item')]
        .filter((i) => i.offsetParent !== null);
      const hit = items.find((i) => i.innerText.includes(${js(label)}));
      if (!hit) return false;
      hit.click();
      return true;
    })()`);
    if (!ok) throw new Error('课程下拉里没找到：' + label);
    await sleep(2500);
  };

  // ── ① 管理页：选中知识点，看知识卡列表 ──
  await send('Page.navigate', { url: WEB + '/knowledge/manage' });
  await sleep(3200);
  await waitFor(`!!document.querySelector('.km__tree')`);
  // ★ 章/任务名里也可能含这串字（如「ISO 配合制与两种基准制的选用」），
  //   只按名字 includes 会先命中任务，选中的不是知识点 → 右侧不出编辑器。
  //   判据：该行带「知识点」标签。
  const NODE_ROW = `[...document.querySelectorAll('.el-tree-node__content')]
    .filter((n) => n.innerText.includes('知识点') && n.innerText.includes(${js(NODE_NAME)}))[0]`;
  const hasNode = async () => evalJs(`!!(${NODE_ROW})`);
  if (!(await hasNode())) await switchCourse('零件测量');
  await waitFor(`!!(${NODE_ROW})`, 30000);
  const clicked = await evalJs(`(() => {
    const hit = ${NODE_ROW};
    if (!hit) return false;
    hit.click();
    return true;
  })()`);
  if (!clicked) throw new Error('树里没找到知识点：' + NODE_NAME);
  await waitFor(`!!document.querySelector('.ke__row')`, 30000);
  await sleep(800);
  const listInfo = await evalJs(`({
    rows: document.querySelectorAll('.ke__row').length,
    first: (document.querySelector('.ke__row')?.innerText || '').replace(/\\n/g, ' | ').slice(0, 200),
  })`);
  console.log('LIST', JSON.stringify(listInfo));
  await shot('01-entry-list');

  // ── ② 编辑：左正文 / 右依据原文 ──
  await evalJs(`(() => {
    const row = document.querySelector('.ke__row');
    const btn = [...row.querySelectorAll('.ke__ops button')]
      .find((b) => b.innerText.trim() === '编辑');
    if (!btn) return false;
    btn.click();
    return true;
  })()`);
  await waitFor(`!!document.querySelector('.ke-dlg .ke__src')`, 30000);
  await sleep(900);
  const editInfo = await evalJs(`({
    srcBlocks: document.querySelectorAll('.ke-dlg .ke__src').length,
    hasTextarea: !!document.querySelector('.ke-dlg textarea'),
    title: (document.querySelector('.ke-dlg .el-dialog__title')?.innerText || ''),
    srcText: (document.querySelector('.ke-dlg .ke__src')?.innerText || '').replace(/\\n/g, ' | ').slice(0, 160),
  })`);
  console.log('EDIT', JSON.stringify(editInfo));
  await shot('02-editor-content-vs-source');

  // ── ③ 选块弹层：多选（不保存） ──
  await evalJs(`(() => {
    const btn = [...document.querySelectorAll('.ke__pane--src button')]
      .find((b) => b.innerText.includes('选择原文块'));
    if (!btn) return false;
    btn.click();
    return true;
  })()`);
  await waitFor(`!!document.querySelector('.ke__pick')`, 20000);
  await sleep(600);
  const picked = await evalJs(`(() => {
    const rows = [...document.querySelectorAll('.ke__pick')];
    // 勾一个当前未选的块，制造「两块对照」
    let n = 0;
    for (const row of rows) {
      const box = row.querySelector('input[type=checkbox]');
      if (box && !box.checked) { box.click(); n += 1; if (n >= 1) break; }
    }
    return { rows: rows.length, changed: n };
  })()`);
  await sleep(700);
  console.log('PICK', JSON.stringify(picked));
  await shot('03-block-picker');

  await evalJs(`(() => {
    const btns = [...document.querySelectorAll('.el-dialog button')]
      .filter((b) => b.innerText.trim() === '完成');
    const b = btns[btns.length - 1];
    if (b) b.click();
    return !!b;
  })()`);
  await sleep(900);
  const twoBlocks = await evalJs(`({
    blocks: document.querySelectorAll('.ke-dlg .ke__src').length,
    titles: [...document.querySelectorAll('.ke-dlg .ke__srcmeta')]
      .map((x) => x.innerText.trim()),
  })`);
  console.log('TWO', JSON.stringify(twoBlocks));
  await shot('04-two-blocks');

  // ── ④ 版本与引用 ──
  await evalJs(`(() => {
    const tab = [...document.querySelectorAll('.ke-dlg .el-tabs__item')]
      .find((t) => t.innerText.includes('版本与引用'));
    if (!tab) return false;
    tab.click();
    return true;
  })()`);
  await sleep(1200);
  const traceInfo = await evalJs(`({
    versions: document.querySelectorAll('.ke__vrow').length,
    text: (document.querySelector('.ke__trace')?.innerText || '').replace(/\\n/g, ' | ').slice(0, 220),
  })`);
  console.log('TRACE', JSON.stringify(traceInfo));
  await shot('05-version-trace');

  // 关掉，不保存
  await evalJs(`(() => {
    const btns = [...document.querySelectorAll('.ke-dlg .el-dialog__footer button')];
    const b = btns.find((x) => x.innerText.trim() === '关闭');
    if (b) b.click();
    return !!b;
  })()`);
  await sleep(800);

  // ── ⑤ 知识体系页：同一个编辑器 ──
  await send('Page.navigate', { url: WEB + '/knowledge' });
  await sleep(3500);
  const kbHas = async () => evalJs(`[...document.querySelectorAll('.kb__node-name--leaf')]
    .some((n) => n.innerText.trim() === ${js(NODE_NAME)})`);
  if (!(await kbHas())) {
    try { await switchCourse('零件测量'); } catch (e) { console.log('KB 切课程跳过', String(e)); }
  }
  const okNode = await evalJs(`(() => {
    const nodes = [...document.querySelectorAll('.kb__node-name--leaf')];
    const hit = nodes.find((n) => n.innerText.trim() === ${js(NODE_NAME)});
    if (!hit) return false;
    hit.click();
    return true;
  })()`);
  if (!okNode) throw new Error('知识体系页树里没找到：' + NODE_NAME);
  await waitFor(`!!document.querySelector('.ke__row')`, 30000);
  await sleep(900);
  const kbInfo = await evalJs(`({
    rows: document.querySelectorAll('.ke__row').length,
    hasEditor: !!document.querySelector('.ke'),
  })`);
  console.log('KB', JSON.stringify(kbInfo));
  await shot('06-knowledge-page-entry-editor');

  fs.writeFileSync(path.join(OUT, 'stats.json'), JSON.stringify({
    list: listInfo, edit: editInfo, pick: picked, two: twoBlocks,
    trace: traceInfo, kb: kbInfo,
  }, null, 2), 'utf-8');
  console.log('DONE');
  ws.close();
}

main().catch((e) => { console.error('FAIL', e); process.exit(1); });
