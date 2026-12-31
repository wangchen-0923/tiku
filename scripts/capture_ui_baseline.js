const fs = require('node:fs');
const path = require('node:path');
const { adminPass } = require('./devcreds');

const BASE = 'http://127.0.0.1:5173';
const CDP = 'http://127.0.0.1:9334';
const outArg = process.argv[2];
if (!outArg) {
  console.error('用法: node scripts/capture_ui_baseline.js <out_dir>');
  process.exit(1);
}
const OUT = path.isAbsolute(outArg) ? outArg : path.resolve('D:/tiku', outArg);

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const js = (v) => JSON.stringify(v);

async function connect() {
  const deadline = Date.now() + 20000;
  while (Date.now() < deadline) {
    try {
      const targets = await (await fetch(`${CDP}/json/list`)).json();
      const page = targets.find((t) => t.type === 'page');
      if (page) {
        const ws = new WebSocket(page.webSocketDebuggerUrl);
        await new Promise((resolve, reject) => {
          const timer = setTimeout(() => reject(new Error('WebSocket 连接超时 (15s)')), 15000);
          ws.onopen = () => {
            clearTimeout(timer);
            resolve();
          };
          ws.onerror = (err) => {
            clearTimeout(timer);
            reject(err);
          };
        });
        let seq = 0;
        const pending = new Map();
        ws.onmessage = (ev) => {
          const msg = JSON.parse(ev.data);
          if (msg.id && pending.has(msg.id)) {
            const { resolve, reject } = pending.get(msg.id);
            pending.delete(msg.id);
            if (msg.error) reject(new Error(JSON.stringify(msg.error)));
            else resolve(msg.result);
          }
        };
        const send = (method, params = {}) => {
          const id = ++seq;
          return new Promise((resolve, reject) => {
            pending.set(id, { resolve, reject });
            ws.send(JSON.stringify({ id, method, params }));
          });
        };
        await send('Page.enable');
        await send('Runtime.enable');
        return { ws, send };
      }
    } catch (_) {}
    await sleep(400);
  }
  throw new Error('CDP 连接失败: ' + CDP);
}

async function ev(c, expression) {
  const r = await c.send('Runtime.evaluate', {
    expression,
    returnByValue: true,
    awaitPromise: true,
  });
  if (r.exceptionDetails) {
    throw new Error('Runtime.evaluate 异常: ' + JSON.stringify(r.exceptionDetails));
  }
  return r.result ? r.result.value : undefined;
}

async function goto(c, route, waitMs = 1500) {
  await c.send('Page.navigate', { url: BASE + route });
  await sleep(waitMs);
}

async function waitFor(c, expression, desc, timeoutMs = 25000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await ev(c, expression)) return;
    await sleep(250);
  }
  const diag = await ev(
    c,
    `JSON.stringify({ path: location.pathname, masks: [...document.querySelectorAll('.el-loading-mask')].map(e => getComputedStyle(e).display), gwRows: document.querySelectorAll('.gw-table .el-table__row').length, allRows: document.querySelectorAll('.el-table__row').length, alerts: [...document.querySelectorAll('.el-alert')].map(e => e.textContent.trim()) })`
  ).catch(() => '');
  throw new Error('等待超时: ' + desc + (diag ? ' | diag=' + diag : ''));
}

async function vp(c, width, height, mobile = false) {
  await c.send('Emulation.setDeviceMetricsOverride', {
    width,
    height,
    deviceScaleFactor: mobile ? 2 : 1,
    mobile,
  });
}

async function shot(c, filename) {
  const r = await c.send('Page.captureScreenshot', {
    format: 'png',
    fromSurface: true,
    captureBeyondViewport: false,
  });
  const filePath = path.join(OUT, filename);
  fs.writeFileSync(filePath, Buffer.from(r.data, 'base64'));
  console.log('[SHOT]', filename);
}

async function collectCommon(c) {
  return await ev(
    c,
    `(() => {
      const scrollOverflow = document.documentElement.scrollWidth > document.documentElement.clientWidth;
      const primaryBtns = [...document.querySelectorAll('button.el-button--primary')].filter((el) => {
        const s = getComputedStyle(el);
        const r = el.getBoundingClientRect();
        return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 0 && r.height > 0;
      });
      return {
        scrollOverflow,
        scrollWidth: document.documentElement.scrollWidth,
        clientWidth: document.documentElement.clientWidth,
        primaryBtnCount: primaryBtns.length,
      };
    })()`,
  );
}

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const c = await connect();
  const metrics = {
    capturedAt: new Date().toISOString(),
    pages: {},
  };

  // 1. /login (1440x900, 未登录)
  await vp(c, 1440, 900, false);
  await goto(c, '/login', 1200);
  await ev(c, "localStorage.removeItem('zf.access_token'); localStorage.removeItem('zf.refresh_token'); true");
  await goto(c, '/login', 1500);
  await waitFor(c, "!!document.querySelector('.lg__submit')", '登录页渲染');
  metrics.pages['01-login'] = {
    ...(await collectCommon(c)),
    loginTopbarHasLoginBtn: await ev(
      c,
      "!![...document.querySelectorAll('.zf-topbar a')].find(a => a.textContent.trim() === '登录')",
    ),
  };
  await shot(c, '01-login.png');

  // 2. /my-practices (375x812, 未登录)
  await vp(c, 375, 812, true);
  await goto(c, '/my-practices', 1800);
  await ev(c, "sessionStorage.clear(); true");
  await goto(c, '/my-practices', 1800);
  await waitFor(c, "!!document.querySelector('.enter-card')", '学生登录页渲染');
  metrics.pages['02-student-login-375'] = {
    ...(await collectCommon(c)),
    studentUnauthHasTabs: await ev(
      c,
      "Boolean(document.querySelector('.mine-page .tabs') || /待完成\\s*\\(0\\)/.test(document.body.innerText))",
    ),
  };
  await shot(c, '02-student-login-375.png');

  // 3. 教师登录
  await vp(c, 1440, 900, false);
  await goto(c, '/login', 1200);
  await ev(
    c,
    `(() => {
      const inputs = [...document.querySelectorAll('input')];
      const set = (el, v) => {
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(el, v);
        el.dispatchEvent(new Event('input', { bubbles: true }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
      };
      set(inputs[0], 'admin');
      set(inputs[1], ${js(adminPass)});
      const btn = [...document.querySelectorAll('button')].find(b => b.textContent.includes('登录'));
      if (btn) btn.click();
      return true;
    })()`,
  );
  await waitFor(c, "!!localStorage.getItem('zf.access_token')", '教师登录成功');
  await sleep(1500);

  // 4. 03-home.png
  await goto(c, '/', 1500);
  await waitFor(
    c,
    "!!document.querySelector('.home__kpis') && !document.querySelector('.el-skeleton')",
    '概览页加载完成',
  );
  await sleep(600);
  metrics.pages['03-home'] = await collectCommon(c);
  await shot(c, '03-home.png');

  // 5. 04-questions.png
  await goto(c, '/questions', 1200);
  await waitFor(
    c,
    "!document.querySelector('.el-skeleton, .zf-skeleton, [class*=skeleton]') && /共\\s*[1-9]/.test(document.body.innerText) && document.querySelectorAll('.qcard').length >= 2",
    '题库列表数据到达',
    30000,
  );
  await sleep(600);
  metrics.pages['04-questions'] = {
    ...(await collectCommon(c)),
    qcardsHeightInfo: await ev(
      c,
      `(() => {
        const cards = [...document.querySelectorAll('.qcard')];
        const heights = cards.slice(0, 6).map(e => Math.round(e.getBoundingClientRect().height));
        const grid = document.querySelector('.qcards');
        const alignItems = grid ? getComputedStyle(grid).alignItems : '';
        return { heights, alignItems };
      })()`,
    ),
  };
  await shot(c, '04-questions.png');

  // 6. 05-papers.png
  await goto(c, '/papers', 1500);
  await waitFor(
    c,
    "!document.querySelector('.el-loading-mask') && (document.querySelectorAll('.el-table__row').length > 0 || !!document.querySelector('.zf-empty'))",
    '试卷页加载完成',
  );
  await sleep(500);
  metrics.pages['05-papers'] = await collectCommon(c);
  await shot(c, '05-papers.png');

  // 7. 06-classrooms.png
  await goto(c, '/classrooms', 1500);
  await waitFor(
    c,
    "[...document.querySelectorAll('.el-loading-mask')].every(e => getComputedStyle(e).display === 'none') && document.body.innerText.trim().length > 20",
    '班级页加载完成',
  );
  await sleep(500);
  metrics.pages['06-classrooms'] = await collectCommon(c);
  await shot(c, '06-classrooms.png');

  // 8. 07-analytics.png
  await goto(c, '/analytics', 1500);
  await waitFor(
    c,
    "!document.querySelector('.el-loading-mask') && (document.querySelectorAll('.el-table__row').length > 0 || document.body.innerText.includes('班级平均掌握度'))",
    '学情页加载完成',
  );
  await sleep(600);
  metrics.pages['07-analytics'] = await collectCommon(c);
  await shot(c, '07-analytics.png');

  // 9. 08-grading-center.png
  await goto(c, '/grading', 1500);
  await waitFor(
    c,
    "[...document.querySelectorAll('.el-loading-mask')].every(e => getComputedStyle(e).display === 'none') && document.querySelectorAll('.el-table__row').length > 0",
    '批改中心列表到达',
  );
  await sleep(600);
  metrics.pages['08-grading-center'] = {
    ...(await collectCommon(c)),
    gradingCenterOpsClipped: await ev(
      c,
      `(() => {
        const row = document.querySelector('.el-table__row');
        const tbl = document.querySelector('.el-table');
        if (!row || !tbl) return null;
        const tblRect = tbl.getBoundingClientRect();
        const btns = [...row.querySelectorAll('button')];
        const lastBtn = btns[btns.length - 1];
        if (!lastBtn) return null;
        const btnRect = lastBtn.getBoundingClientRect();
        const cell = lastBtn.closest('.el-table__cell');
        const cellRect = cell ? cell.getBoundingClientRect() : tblRect;
        return {
          clipped: btnRect.right > cellRect.right + 1 || btnRect.right > tblRect.right + 1,
          btnRight: Math.round(btnRect.right),
          cellRight: Math.round(cellRect.right),
          tblRight: Math.round(tblRect.right),
        };
      })()`,
    ),
  };
  await shot(c, '08-grading-center.png');

  // 10. 09-grading-workbench.png
  await ev(
    c,
    `(() => {
      const row = document.querySelector('.el-table__row');
      if (!row) return false;
      const btn = [...row.querySelectorAll('a,button,span')].find(e => e.textContent.trim() === '按人批改');
      if (!btn) return false;
      btn.click();
      return true;
    })()`,
  );
  await waitFor(
    c,
    "location.pathname.includes('/grading') && [...document.querySelectorAll('.el-loading-mask')].every(e => getComputedStyle(e).display === 'none') && document.querySelectorAll('.gw-table .el-table__row').length > 0",
    '按人批改学生名单到达',
    45000,
  );
  await sleep(600);
  metrics.pages['09-grading-workbench'] = {
    ...(await collectCommon(c)),
    gradingRosterWidthRatio: await ev(
      c,
      `(() => {
        const body = document.querySelector('.gw-table .el-table__body');
        const wrap = document.querySelector('.gw-roster .zf-card__body');
        if (!body || !wrap) return null;
        const bw = body.getBoundingClientRect().width;
        const cs = getComputedStyle(wrap);
        const ww = wrap.getBoundingClientRect().width - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
        return Number((bw / ww).toFixed(3));
      })()`,
    ),
  };
  await shot(c, '09-grading-workbench.png');

  // 11. 10-sheets.png
  await goto(c, '/sheets', 1500);
  await waitFor(
    c,
    "[...document.querySelectorAll('.el-loading-mask')].every(e => getComputedStyle(e).display === 'none') && document.body.innerText.trim().length > 20",
    '答题卡页加载完成',
  );
  await sleep(500);
  metrics.pages['10-sheets'] = await collectCommon(c);
  await shot(c, '10-sheets.png');

  fs.writeFileSync(path.join(OUT, 'metrics.json'), JSON.stringify(metrics, null, 2), 'utf8');
  console.log('[OK] 指标已写入', path.join(OUT, 'metrics.json'));
  c.ws.close();
  process.exit(0);
}

main().catch((err) => {
  console.error('[ERR]', err);
  process.exit(1);
});
