// 知识库「按课程隔离」验收截图：未选课程 → 选课程 → 未归类桶 → 详情课程 → 挂点范围 → 上传归属。
// 全程只读（不保存任何表单），不改库。
const fs = require('node:fs');
const path = require('node:path');
const { adminPass: DEV_ADMIN_PASS } = require('./devcreds');

const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const WEB = process.env.WEB || 'http://127.0.0.1:5173';
const API = process.env.API || 'http://127.0.0.1:8001';
const OUT = process.env.OUT || path.resolve('D:/tiku/artifacts/doc_course_scope');
const USER = process.env.USER_NAME || 'admin';
const PASS = process.env.PASS || DEV_ADMIN_PASS;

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
  await send('Page.navigate', { url: WEB + '/' }); await sleep(2200);
  await send('Runtime.evaluate', {
    expression: `localStorage.setItem('zf.access_token', ${js(toks.access)});
                 localStorage.setItem('zf.refresh_token', ${js(toks.refresh)});`,
  });
  await send('Page.reload', { ignoreCache: true }); await sleep(2600);

  const evalJs = async (expr) => {
    const r = await send('Runtime.evaluate', {
      expression: expr, returnByValue: true, awaitPromise: true });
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
  const pickCourse = async (label) => {
    await evalJs(`(() => {
      const sel = document.querySelector('.kb-panel__filter .el-select');
      (sel.querySelector('.el-select__wrapper') || sel).click();
      return true;
    })()`);
    await sleep(600);
    const ok = await evalJs(`(() => {
      const items = [...document.querySelectorAll('.el-select-dropdown__item')]
        .filter((i) => i.offsetParent !== null);
      const hit = items.find((i) => i.innerText.includes(${js(label)}));
      if (!hit) return false;
      hit.click();
      return true;
    })()`);
    if (!ok) throw new Error('课程下拉没找到：' + label);
    await sleep(1600);
  };

  await send('Page.navigate', { url: WEB + '/knowledge/base' });
  await sleep(3000);
  await waitFor(`!!document.querySelector('.kb-panel--list')`);

  // ① 未选择课程
  const empty = await evalJs(`({
    rows: document.querySelectorAll('.kb-panel--list .el-table__row').length,
    emptyText: (document.querySelector('.kb-panel--list .el-table__empty-text')?.innerText
                || document.querySelector('.kb-empty')?.innerText || '').replace(/\\n/g, ' '),
    uploadDisabled: [...document.querySelectorAll('button')]
      .find((b) => b.innerText.trim() === '上传资料')?.disabled ?? null,
  })`);
  console.log('EMPTY', JSON.stringify(empty));
  await shot('01-no-course-selected');

  // ② 选「零件测量」
  await pickCourse('零件测量');
  await waitFor(`document.querySelectorAll('.kb-panel--list .el-table__row').length > 0`);
  const inCourse = await evalJs(`({
    rows: document.querySelectorAll('.kb-panel--list .el-table__row').length,
    titles: [...document.querySelectorAll('.kb-panel--list .el-table__row')]
      .map((r) => r.innerText.split('\\n')[0]),
  })`);
  console.log('COURSE', JSON.stringify(inCourse));
  await shot('02-course-filtered-list');

  // ③ 未归类桶
  await pickCourse('未归类');
  await sleep(1200);
  const un = await evalJs(`({
    rows: document.querySelectorAll('.kb-panel--list .el-table__row').length,
    titles: [...document.querySelectorAll('.kb-panel--list .el-table__row')]
      .map((r) => r.innerText.split('\\n')[0]),
  })`);
  console.log('UNASSIGNED', JSON.stringify(un));
  await shot('03-unassigned-bucket');

  // ④ 回到课程，打开详情看所属课程
  await pickCourse('零件测量');
  await waitFor(`document.querySelectorAll('.kb-panel--list .el-table__row').length > 0`);
  await evalJs(`(() => {
    const row = document.querySelector('.kb-panel--list .el-table__row');
    row.click(); return true;
  })()`);
  await waitFor(`!!document.querySelector('.kb-detail__course')`);
  await sleep(900);
  const detail = await evalJs(`({
    title: document.querySelector('.kb-panel--detail h2')?.innerText || '',
    course: document.querySelector('.kb-detail__course .el-select')?.innerText.trim() || '',
    nodes: document.querySelectorAll('.kb-panel--detail .kb-block').length,
  })`);
  console.log('DETAIL', JSON.stringify(detail));
  await shot('04-detail-course');

  // ⑤ 上传弹层显示归属课程
  await evalJs(`(() => {
    const b = [...document.querySelectorAll('button')]
      .find((x) => x.innerText.trim() === '上传资料');
    if (b) b.click(); return !!b;
  })()`);
  await waitFor(`!!document.querySelector('.kb-dialog__course')`);
  await sleep(600);
  const up = await evalJs(`({
    course: document.querySelector('.kb-dialog__course')?.innerText.trim() || '',
  })`);
  console.log('UPLOAD', JSON.stringify(up));
  await shot('05-upload-course');

  // ⑥ 挂知识点：候选只应来自本课程（LJCL），不出现机械基础（JXJC）
  await evalJs(`(() => {
    const b = [...document.querySelectorAll('.kb-detail__actions button')]
      .find((x) => x.innerText.includes('挂知识点'));
    if (b) b.click(); return !!b;
  })()`);
  await waitFor(`!!document.querySelector('.el-dialog')`);
  await sleep(600);
  await evalJs(`(() => {
    const box = [...document.querySelectorAll('.el-dialog .el-select')].pop();
    (box.querySelector('.el-select__wrapper') || box).click(); return true;
  })()`);
  await sleep(800);
  const opts = await evalJs(`(() => {
    const items = [...document.querySelectorAll('.el-select-dropdown__item')]
      .filter((i) => i.offsetParent !== null)
      .map((i) => i.innerText.trim());
    return {
      total: items.length,
      ljcl: items.filter((t) => t.includes('LJCL')).length,
      jxjc: items.filter((t) => t.includes('JXJC')).length,
      sample: items.slice(0, 3),
    };
  })()`);
  console.log('NODEOPTS', JSON.stringify(opts));
  await shot('06-node-options-scoped');

  // 关弹层 + 收起下拉（点空白处，否则下拉会盖在下一张截图上）
  await evalJs(`(() => {
    const btns = [...document.querySelectorAll('.el-dialog__footer button')];
    const b = btns.find((x) => x.innerText.trim() === '取消');
    if (b) b.click();
    document.body.click();
    return !!b;
  })()`);
  await sleep(400);
  await send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
  await send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
  await sleep(600);

  fs.writeFileSync(path.join(OUT, 'stats.json'), JSON.stringify({
    empty, inCourse, un, detail, opts, up,
  }, null, 2), 'utf-8');
  console.log('DONE');
  ws.close();
}

main().catch((e) => { console.error('FAIL', e); process.exit(1); });
