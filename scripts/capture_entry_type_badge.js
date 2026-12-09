// 知识卡类型徽标收口后的真实界面验收截图（2026-12-04）。
// 只读：不保存知识卡、不切版本；演示两类徽标 + 编辑器 8 类下拉 + 白名单说明。
const fs = require('node:fs');
const path = require('node:path');
const { adminPass: DEV_ADMIN_PASS } = require('./devcreds');

const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const WEB = process.env.WEB || 'http://127.0.0.1:5173';
const API = process.env.API || 'http://127.0.0.1:8001';
const OUT = process.env.OUT || path.resolve('D:/tiku/artifacts/entry_type_badge');
const USER = process.env.USER_NAME || 'admin';
const PASS = process.env.PASS || DEV_ADMIN_PASS;
const CORE_NODE = '尺寸公差及其计算';   // THEOREM → 核心依据
const AUX_NODE = '测量过程的四个要素';  // REFERENCE → 辅助材料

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
  await send('Page.navigate', { url: WEB + '/' }); await sleep(2000);
  await send('Runtime.evaluate', {
    expression: `localStorage.setItem('zf.access_token', ${js(toks.access)});
                 localStorage.setItem('zf.refresh_token', ${js(toks.refresh)});`,
  });
  await send('Page.reload', { ignoreCache: true }); await sleep(2500);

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

  await send('Page.navigate', { url: WEB + '/knowledge/manage' });
  await sleep(3200);
  await waitFor(`!!document.querySelector('.km__tree')`);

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
    await sleep(700);
    const ok = await evalJs(`(() => {
      const hit = [...document.querySelectorAll('.el-select-dropdown__item')]
        .filter((i) => i.offsetParent !== null)
        .find((i) => i.innerText.includes(${js(label)}));
      if (!hit) return false;
      hit.click();
      return true;
    })()`);
    if (!ok) throw new Error('课程下拉里没找到：' + label);
    await sleep(2500);
  };

  const nodeRow = (name) => `[...document.querySelectorAll('.el-tree-node__content')]
    .filter((n) => n.innerText.includes('知识点') && n.innerText.includes(${js(name)}))[0]`;

  const selectNode = async (name) => {
    if (!(await evalJs(`!!(${nodeRow(name)})`))) await switchCourse('零件测量');
    await waitFor(`!!(${nodeRow(name)})`, 30000);
    const ok = await evalJs(`(() => {
      const hit = ${nodeRow(name)};
      if (!hit) return false;
      hit.click();
      return true;
    })()`);
    if (!ok) throw new Error('树里没找到知识点：' + name);
    await waitFor(`!!document.querySelector('.ke__row')`, 30000);
    await sleep(900);
    return evalJs(`(() => ({
      rows: document.querySelectorAll('.ke__row').length,
      badges: [...document.querySelectorAll('.ke__row .ke__line1 .el-tag')]
        .slice(0, 8).map((e) => e.innerText.trim()),
      first: (document.querySelector('.ke__row')?.innerText || '')
        .replace(/\\n/g, ' | ').slice(0, 180),
    }))()`);
  };

  // ① 核心依据（THEOREM）
  const core = await selectNode(CORE_NODE);
  console.log('CORE', JSON.stringify(core));
  await shot('01-core-badge');

  // ② 编辑器类型下拉：8 类中文 + 白名单说明（不保存）
  await evalJs(`(() => {
    const row = document.querySelector('.ke__row');
    const btn = [...row.querySelectorAll('.ke__ops button')]
      .find((b) => b.innerText.trim() === '编辑');
    if (!btn) return false;
    btn.click();
    return true;
  })()`);
  await waitFor(`!!document.querySelector('.ke-dlg .ke__type-tip')`, 30000);
  await sleep(700);
  await shot('02-type-tip');
  await evalJs(`(() => {
    const item = [...document.querySelectorAll('.ke-dlg .el-form-item')]
      .find((x) => x.innerText.trim().startsWith('类型'));
    const sel = item && (item.querySelector('.el-select__wrapper') || item.querySelector('.el-select'));
    if (!sel) return false;
    sel.click();
    return true;
  })()`);
  await sleep(800);
  const dropdown = await evalJs(`(() => ({
    options: [...document.querySelectorAll('.el-select-dropdown__item')]
      .filter((i) => i.offsetParent !== null)
      .map((i) => i.innerText.trim()),
    tip: (document.querySelector('.ke-dlg .ke__type-tip')?.innerText || '').trim(),
  }))()`);
  console.log('DROPDOWN', JSON.stringify(dropdown));
  await shot('02-type-dropdown-and-tip');

  // 关闭弹层，不保存
  await evalJs(`(() => {
    const b = [...document.querySelectorAll('.ke-dlg .el-dialog__footer button')]
      .find((x) => x.innerText.trim() === '关闭');
    if (b) b.click();
    return !!b;
  })()`);
  await sleep(500);
  // 关掉可能残留在页面左上角的类型下拉，避免下一张截图被遮挡。
  await evalJs(`document.body.click()`);
  await sleep(600);

  // ③ 辅助材料（REFERENCE）
  const aux = await selectNode(AUX_NODE);
  console.log('AUX', JSON.stringify(aux));
  await shot('03-aux-badge');

  fs.writeFileSync(path.join(OUT, 'stats.json'), JSON.stringify({
    core, dropdown, aux,
  }, null, 2), 'utf-8');
  console.log('DONE');
  ws.close();
}

main().catch((e) => { console.error('FAIL', e); process.exit(1); });
