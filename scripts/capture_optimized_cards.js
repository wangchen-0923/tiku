// 存量知识卡优化后的真实界面验收（2026-12-05）。
// 只读：看列表标题与编辑器版本，不保存。
const fs = require('node:fs');
const path = require('node:path');
const { adminPass: DEV_ADMIN_PASS } = require('./devcreds');

const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const WEB = process.env.WEB || 'http://127.0.0.1:5173';
const API = process.env.API || 'http://127.0.0.1:8001';
const OUT = process.env.OUT || path.resolve('D:/tiku/artifacts/kb_optimize_pilot_screens');
const USER = process.env.USER_NAME || 'admin';
const PASS = process.env.PASS || DEV_ADMIN_PASS;
const NODE_NAME = process.env.NODE_NAME || '测量、测试与检验';
const NODE_CODE = process.env.NODE_CODE || '';
const NODE_KEY = NODE_CODE || NODE_NAME;
const TARGET = process.env.TARGET || '测量的定义与单位比较实质';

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
  if (!page) page = await (await fetch(`${CDP}/json/new?about:blank`, { method: 'PUT' })).json();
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
  await send('Page.navigate', { url: WEB + '/' }); await sleep(1800);
  await send('Runtime.evaluate', {
    expression: `localStorage.setItem('zf.access_token', ${js(toks.access)});
                 localStorage.setItem('zf.refresh_token', ${js(toks.refresh)});`,
  });
  await send('Page.reload', { ignoreCache: true }); await sleep(2300);

  const evalJs = async (expr) => {
    const r = await send('Runtime.evaluate', {
      expression: expr, returnByValue: true, awaitPromise: true,
    });
    if (r.exceptionDetails) throw new Error(String(r.exceptionDetails.exception?.description || r.exceptionDetails.text));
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
  const switchCourse = async (label) => {
    await evalJs(`(() => {
      const sel = [...document.querySelectorAll('.el-select')]
        .find((s) => s.innerText.includes('机械基础')
                  || s.innerText.includes('零件测量')
                  || s.innerText.includes('选择课程'));
      if (!sel) return false;
      (sel.querySelector('.el-select__wrapper') || sel).click();
      return true;
    })()`);
    await sleep(600);
    const ok = await evalJs(`(() => {
      const hit = [...document.querySelectorAll('.el-select-dropdown__item')]
        .filter((i) => i.offsetParent !== null)
        .find((i) => i.innerText.includes(${js(label)}));
      if (!hit) return false;
      hit.click();
      return true;
    })()`);
    if (!ok) throw new Error('课程下拉里没找到：' + label);
    await sleep(2200);
  };

  await send('Page.navigate', { url: WEB + '/knowledge/manage' });
  await sleep(3000);
  await waitFor(`!!document.querySelector('.km__tree')`);
  const row = `[...document.querySelectorAll('.el-tree-node__content')]
    .filter((n) => n.innerText.includes('知识点') && n.innerText.includes(${js(NODE_KEY)}))[0]`;
  if (!(await evalJs(`!!(${row})`))) await switchCourse('零件测量');
  await waitFor(`!!(${row})`, 30000);
  await evalJs(`(() => { const hit = ${row}; if (hit) hit.click(); return !!hit; })()`);
  // ★ 等「本次优化的目标卡」真正渲染出来，不能只等 .ke__row：
  //   上一节点残留的列表会让截图拍到别的知识点。
  await waitFor(
    `[...document.querySelectorAll('.ke__rowtitle')]
       .some((x) => x.innerText.trim() === ${js(TARGET)})`,
    30000,
  );
  await sleep(700);

  const list = await evalJs(`(() => {
    const rows = [...document.querySelectorAll('.ke__row')];
    const target = rows.find((r) => r.innerText.includes(${js(TARGET)}));
    if (target) {
      target.scrollIntoView({ block: 'center' });
      target.style.outline = '2px solid #2563eb';
      target.style.outlineOffset = '2px';
    }
    return {
      rows: rows.length,
      titles: [...document.querySelectorAll('.ke__rowtitle')]
        .map((x) => x.innerText.trim()),
      target: (target?.innerText || '').replace(/\\n/g, ' | ').slice(0, 240),
    };
  })()`);
  console.log('LIST', JSON.stringify(list));
  await sleep(500);
  await shot('01-optimized-list');

  // 打开本次实际优化的卡片 → 版本与引用，确认 v2 已生成
  await evalJs(`(() => {
    const target = [...document.querySelectorAll('.ke__row')]
      .find((r) => r.innerText.includes(${js(TARGET)}));
    const edit = [...(target?.querySelectorAll('.ke__ops button') || [])]
      .find((x) => x.innerText.trim() === '编辑');
    if (edit) edit.click();
    return !!edit;
  })()`);
  await waitFor(`!!document.querySelector('.ke-dlg')`, 30000);
  await sleep(600);
  await evalJs(`(() => {
    const tab = [...document.querySelectorAll('.ke-dlg .el-tabs__item')]
      .find((t) => t.innerText.includes('版本与引用'));
    if (tab) tab.click();
    return !!tab;
  })()`);
  await sleep(1000);
  const trace = await evalJs(`(() => ({
    versions: [...document.querySelectorAll('.ke-dlg .ke__vrow')]
      .map((x) => x.innerText.replace(/\\n/g, ' | ').slice(0, 90)),
    text: (document.querySelector('.ke-dlg')?.innerText || '')
      .replace(/\\n/g, ' | ').slice(0, 240),
  }))()`);
  console.log('TRACE', JSON.stringify(trace));
  await shot('02-version-v2');

  fs.writeFileSync(path.join(OUT, 'stats.json'),
    JSON.stringify({ list, trace }, null, 2), 'utf-8');
  console.log('DONE');
  ws.close();
}

main().catch((e) => { console.error('FAIL', e); process.exit(1); });
