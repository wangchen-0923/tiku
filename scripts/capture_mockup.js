// 知识库样板截图（只读本地文件，不连后端）
const fs = require('node:fs');
const path = require('node:path');
const CDP = 'http://127.0.0.1:9222';
const FILE = 'file:///D:/tiku/artifacts/knowledge_hub_mockup/index.html';
const OUT = 'D:/tiku/artifacts/knowledge_hub_mockup/shots';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const targets = await (await fetch(`${CDP}/json/list`)).json();
  let page = targets.find((t) => t.type === 'page' && t.url.startsWith('file:///D:/tiku/artifacts/knowledge_hub_mockup'))
    || await (await fetch(`${CDP}/json/new?about:blank`, { method: 'PUT' })).json();
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((r) => (ws.onopen = r));
  let seq = 0; const pending = new Map();
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if (m.id && pending.has(m.id)) { pending.get(m.id)(m.result); pending.delete(m.id); }
  };
  const send = (method, params = {}) => new Promise((res) => {
    const id = ++seq; pending.set(id, res); ws.send(JSON.stringify({ id, method, params }));
  });
  const evalJs = async (expr) => {
    const r = await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
    return r?.result?.value;
  };
  const shot = async (name) => {
    const r = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
    fs.writeFileSync(path.join(OUT, name + '.png'), Buffer.from(r.data, 'base64'));
    console.log('SHOT', name);
  };

  await send('Page.enable');
  await send('Runtime.enable');
  await send('Emulation.setDeviceMetricsOverride', {
    width: 1600, height: 1000, deviceScaleFactor: 1, mobile: false,
  });
  await send('Page.navigate', { url: FILE });
  await sleep(1200);

  // 01 结构（默认：销节点 + 第一张卡）
  await shot('01-structure');

  // 02 资料
  await evalJs(`document.querySelector('#tabs [data-view="sources"]').click()`);
  await sleep(500);
  await shot('02-sources');

  // 03 审核（默认选中第一条重构候选）
  await evalJs(`document.querySelector('#tabs [data-view="reviews"]').click()`);
  await sleep(500);
  await shot('03-reviews');

  // 04 采纳后的状态（版本 +1、队列减少、失败项演示）
  const before = await evalJs(`({q: document.querySelectorAll('#queue .rvrow').length})`);
  await evalJs(`document.querySelector('#acceptBtn').click()`);
  await sleep(700);
  const after = await evalJs(`({q: document.querySelectorAll('#queue .rvrow').length, toast: document.querySelector('#toastText').textContent, v: document.querySelector('#cardDetail .tag.mono') ? document.querySelector('#cardDetail .tag.mono').textContent : null})`);
  console.log('ACCEPT', JSON.stringify(before), JSON.stringify(after));
  await shot('04-after-accept');

  // 05 评审标注（打开标注 + 图例）
  await evalJs(`document.querySelector('#annotBtn').click()`);
  await sleep(300);
  await shot('05-annotated');

  // 06 掌握度页签（关标注，回到结构页第一张卡）
  await evalJs(`document.querySelector('#annotBtn').click()`);
  await evalJs(`document.querySelector('#tabs [data-view="structure"]').click()`);
  await sleep(2400);
  await evalJs(`document.querySelector('#cardDetail [data-dtab="mst"]').click()`);
  await sleep(400);
  await shot('06-mastery');

  ws.close();
}
main().catch((e) => { console.error('FAIL', e); process.exit(1); });
