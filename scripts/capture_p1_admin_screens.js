// P-1 垂直切片：Django Admin 真机截图验收
//
// 前置：后端 8001 在跑（新代码已重启）、Edge --remote-debugging-port=9222
// 用法：
//   SID=<sessionid> OUT=D:/tiku/artifacts/p1_admin_screens node scripts/capture_p1_admin_screens.js
//
// ★ sessionid 由 curl 登录 Django Admin 取得（见验证流程）。
const fs = require('fs');
const path = require('path');

const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const API = process.env.API || 'http://127.0.0.1:8001';
const OUT = process.env.OUT || path.join(process.cwd(), 'artifacts', 'p1_admin_screens');
const SID = process.env.SID || '';
if (!SID) throw new Error('需要 SID（Django Admin sessionid）');

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const PAGES = [
  ['01-knowledgedocument', '/admin/knowledge/knowledgedocument/'],
  ['02-sourceblock', '/admin/knowledge/knowledgesourceblock/'],
  ['03-blockflag', '/admin/knowledge/knowledgeblockflag/'],
  ['04-evidenceref', '/admin/knowledge/questionevidenceref/'],
  ['05-documentnode', '/admin/knowledge/knowledgedocumentnode/'],
  ['06-entryblockref', '/admin/knowledge/knowledgeentryblockref/'],
];

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const targets = await (await fetch(`${CDP}/json/list`)).json();
  let page = targets.find((t) => t.type === 'page' && t.url.includes('127.0.0.1:8001'));
  if (!page) page = targets.find((t) => t.type === 'page');
  if (!page) throw new Error('没有可用的 page target');

  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((r) => (ws.onopen = r));
  let seq = 0;
  const pending = new Map();
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if (m.id && pending.has(m.id)) {
      const { res, rej } = pending.get(m.id);
      pending.delete(m.id);
      m.error ? rej(new Error(JSON.stringify(m.error))) : res(m.result);
    }
  };
  const send = (method, params = {}) =>
    new Promise((res, rej) => {
      const id = ++seq;
      pending.set(id, { res, rej });
      ws.send(JSON.stringify({ id, method, params }));
    });

  await send('Page.enable');
  await send('Runtime.enable');
  // 注入 session cookie
  await send('Network.setCookie', {
    name: 'sessionid', value: SID, domain: '127.0.0.1', path: '/', httpOnly: true,
  });

  const results = [];
  for (const [name, route] of PAGES) {
    await send('Page.navigate', { url: API + route });
    await sleep(1200);
    // 读 body 文本判断是否为列表页（含 resultList）且非 404
    const r = await send('Runtime.evaluate', {
      expression: `({ title: document.title, hasResults: !!document.querySelector('#result_list'), bodyLen: document.body.innerText.length, is404: document.body.innerText.includes('Page not found') })`,
      returnByValue: true,
    });
    const info = r.result.value;
    const shot = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
    fs.writeFileSync(path.join(OUT, `${name}.png`), Buffer.from(shot.data, 'base64'));
    const ok = info.hasResults && !info.is404 && info.bodyLen > 100;
    results.push({ name, route, ok, ...info });
    console.log(`${ok ? 'OK' : 'FAIL'} ${name} title=${info.title} results=${info.hasResults} len=${info.bodyLen}`);
  }

  fs.writeFileSync(
    path.join(OUT, 'summary.json'),
    JSON.stringify(results, null, 2), 'utf-8'
  );
  const failed = results.filter((r) => !r.ok);
  console.log(`\n${results.length - failed.length}/${results.length} 页面截图正常`);
  ws.close();
  if (failed.length) process.exit(1);
}
main().catch((e) => { console.error(e); process.exit(1); });
