/**
 * 把本地 HTML 截图（整页），用于排版自检。
 * 用法：node scripts/shot_html.js <file-path> <out.png> [width]
 */
const fs = require('node:fs');
const path = require('node:path');

const CDP = 'http://127.0.0.1:9222';
const file = process.argv[2];
const out = process.argv[3] || 'D:/tiku/artifacts/_shot.png';
const width = Number(process.argv[4] || 1280);

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function main() {
  const targets = await (await fetch(`${CDP}/json/list`)).json();
  const page = targets.find((t) => t.type === 'page');
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
  let seq = 0; const pending = new Map();
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if (m.id && pending.has(m.id)) {
      const p = pending.get(m.id); pending.delete(m.id);
      m.error ? p.reject(new Error(JSON.stringify(m.error))) : p.resolve(m.result);
    }
  };
  const send = (method, params = {}) => new Promise((resolve, reject) => {
    const id = ++seq; pending.set(id, { resolve, reject });
    ws.send(JSON.stringify({ id, method, params }));
  });
  await send('Page.enable');
  await send('Emulation.setDeviceMetricsOverride',
    { width, height: 900, deviceScaleFactor: 1, mobile: false });
  const url = 'file:///' + path.resolve(file).replace(/\\/g, '/');
  await send('Page.navigate', { url });
  await sleep(1800);
  const h = (await send('Runtime.evaluate', {
    expression: 'Math.max(document.body.scrollHeight, document.documentElement.scrollHeight)',
    returnByValue: true,
  })).result.value;
  await send('Emulation.setDeviceMetricsOverride',
    { width, height: Math.min(h + 20, 9000), deviceScaleFactor: 1, mobile: false });
  await sleep(600);
  const r = await send('Page.captureScreenshot',
    { format: 'png', fromSurface: true, captureBeyondViewport: true });
  fs.mkdirSync(path.dirname(out), { recursive: true });
  fs.writeFileSync(out, Buffer.from(r.data, 'base64'));
  console.log('saved', out, 'height=', h);
  ws.close();
  process.exit(0);
}
main().catch((e) => { console.error('FAIL', e.message); process.exit(1); });
