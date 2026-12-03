/**
 * 界面健康检查：扫一遍主要页面，找**不该出现在界面上的字符串**。
 *
 * 为什么要有这个
 * --------------
 * `pnpm typecheck` 过、接口 200、构建成功，都不保证屏幕上没有
 * `**样本不足**` 或 `undefined`。这类问题只能看渲染结果。
 * 而逐个截图肉眼看，12 个页面要 10 分钟且会漏。
 *
 * 判据
 * ----
 * 只看**可见文本**（`body.innerText`），不看源码 —— 源码里到处是注释。
 *
 *   `**`      markdown 星号没渲染
 *   `★`       注释标记漏进文案
 *   `undefined` / `null` / `[object Object]` / `NaN`   数据没绑上
 *   `{{`      Vue 插值没解析
 *
 * ★★ 必须同时检查「页面加载出来了没有」：
 *    只查文本里有没有 `**`，会让**空页面**报「干净」——
 *    实测题库页只读到 69 字（表格还没渲染）却显示 ✓，这是假绿。
 *    所以每个路由都带一个「关键元素 + 最少个数」，出现后再等 1.6 秒
 *    （并行请求的考试条 / 统计卡比表格晚到，早退出也是假绿）。
 *
 * 用法
 * ----
 *   # 需要 Edge 带调试端口，且已登录
 *   msedge --remote-debugging-port=9222
 *   node scripts/check_ui_health.js
 *
 * ★ 空态页面的判定用 `.el-table` 而不是 `.el-table__row`：
 *   知识库/真题在没有数据时是空表格，要求有行会把正常空态误判成失败。
 */
const fs = require('node:fs');
const CDP = 'http://127.0.0.1:9222';

// [路由, 名称, 关键元素选择器, 最少条数]
// ★ 关键元素是**必须**的：只查「文本里有没有 **」会让空页面也报干净 ——
//   实测题库页只读到 69 字（表格还没渲染），照原样会显示「✓ 干净」，这是假绿。
const ROUTES = [
  ['/', '首页', '.wb__grid, .zf-card', 1],
  ['/questions', '题库', '.el-table__row', 5],
  ['/papers', '试卷列表', '.el-table__row', 3],
  ['/papers/4174', '组卷（已定稿）', '.el-table__row', 5],
  ['/assignments', '作业列表', '.el-table__row', 2],
  ['/assignments/3257', '作业详情', '.zf-card', 2],
  ['/assignments/3257/analytics', '学情', '.zf-card', 3],
  ['/assignments/3257/grading', '批改台', '.zf-card, .el-table__row', 1],
  ['/knowledge', '知识体系', '.zf-card, .el-table__row', 1],
  // ★ 这两个页面在「没有数据」时是**空状态**（表格渲染了但 0 行）。
  //   判定用 `.el-table` 而不是 `.el-table__row`：空表格也是渲染成功，
  //   要求有行就会把正常的空态误判成「没加载出来」。
  ['/knowledge/base', '知识库', '.el-table, .zf-card', 1],
  ['/classrooms', '班级', '.zf-card, .el-table__row', 1],
  ['/exams', '真题', '.ex__card, .el-table', 1],
];

const BAD = [
  ['**', 'markdown 星号'],
  ['★', '注释标记'],
  ['undefined', 'undefined'],
  ['[object Object]', '对象直接输出'],
  ['NaN', 'NaN'],
  ['{{', 'Vue 插值未解析'],
];

(async () => {
  const t = await (await fetch(CDP + '/json/list')).json();
  const p = t.find((x) => x.type === 'page');
  const ws = new WebSocket(p.webSocketDebuggerUrl);
  await new Promise((r, j) => { ws.onopen = r; ws.onerror = j; });
  let seq = 0; const pend = new Map();
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if (m.id && pend.has(m.id)) {
      const q = pend.get(m.id); pend.delete(m.id);
      m.error ? q.reject(new Error(JSON.stringify(m.error))) : q.resolve(m.result);
    }
  };
  const send = (method, params = {}) => new Promise((res, rej) => {
    const id = ++seq; pend.set(id, { resolve: res, reject: rej });
    ws.send(JSON.stringify({ id, method, params }));
  });
  const ev = async (x) => {
    const r = await send('Runtime.evaluate', { expression: x, returnByValue: true, awaitPromise: true });
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.text);
    return r.result.value;
  };
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  await send('Page.enable'); await send('Runtime.enable');
  await send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });

  const report = [];
  for (const [route, label, sel, min] of ROUTES) {
    await send('Page.navigate', { url: 'http://127.0.0.1:5173' + route });
    // 等关键元素出现（最多 12 秒），不靠固定 sleep 赌它加载完
    let n = 0;
    for (let i = 0; i < 40; i++) {
      await sleep(300);
      n = await ev(`document.querySelectorAll(${JSON.stringify(sel)}).length`);
      if (n >= min) break;
    }
    // ★ 关键元素出现 ≠ 加载完：学情页的考试条、题库的统计卡是**并行请求**，
    //   表格先到、它们后到。早退出会让检查跑在部分加载的画面上 —— 那也是假绿。
    await sleep(1600);
    const res = await ev(`(() => {
      const txt = document.body.innerText || '';
      const found = ${JSON.stringify(BAD)}.filter(([needle]) => txt.includes(needle))
        .map(([needle, why]) => why);
      // 每条命中的上下文（用于定位）
      const ctx = {};
      ${JSON.stringify(BAD)}.forEach(([needle, why]) => {
        if (!txt.includes(needle)) return;
        const i = txt.indexOf(needle);
        ctx[why] = txt.slice(Math.max(0, i - 24), i + 30).replace(/\\n/g, ' / ');
      });
      return JSON.stringify({ len: txt.length, found, ctx, path: location.pathname });
    })()`);
    const row = JSON.parse(res);
    row.rows = n; row.min = min; row.ready = n >= min;
    report.push({ route, label, ...row });
  }

  console.log('\n界面健康检查（可见文本）\n' + '='.repeat(70));
  let bad = 0;
  for (const r of report) {
    if (r.found.length) {
      bad++;
      console.log(`✗ ${r.label} (${r.route}) → ${r.found.join('、')}`);
      for (const [k, v] of Object.entries(r.ctx)) console.log(`    ${k}: …${v}…`);
    } else if (!r.ready) {
      bad++;
      console.log(`✗ ${r.label} (${r.route}) 没加载出来：${r.len} 字 / 关键元素 ${r.rows} 个（要 ${r.min}）`);
    } else {
      console.log(`✓ ${r.label} (${r.route})  ${r.len} 字 · ${r.rows} 个元素`);
    }
  }
  console.log('='.repeat(70));
  console.log(bad ? `${bad} 个页面有问题` : '全部干净');
  fs.writeFileSync('D:/tiku/artifacts/ui_health.json', JSON.stringify(report, null, 1));
  process.exit(bad ? 1 : 0);
})();
