/**
 * 真机截图：普通教师账号看「没做完的导入」，只应看到自己的任务。
 * 走 18080 隧道访问服务器；用一次性 bootstrap 写 token 后跳导入页。
 * 用法：node scripts/capture_teacher_import_scope.js <access_token>
 */
const fs = require('node:fs');
const path = require('node:path');
const { spawn } = require('node:child_process');

const TOKEN = process.argv[2];
if (!TOKEN) { console.error('需要 token 参数'); process.exit(2); }
const BASE = 'http://127.0.0.1:18080';
const CDP = 'http://127.0.0.1:9222';
const OUT = path.resolve('D:/tiku/artifacts/teacher_import_scope');
fs.mkdirSync(OUT, { recursive: true });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const js = (v) => JSON.stringify(v);

class Client {
  constructor(ws) {
    this.ws = ws; this.seq = 0; this.pending = new Map();
    ws.onmessage = (ev) => {
      const m = JSON.parse(ev.data);
      if (m.id && this.pending.has(m.id)) {
        const { resolve, reject } = this.pending.get(m.id);
        this.pending.delete(m.id);
        m.error ? reject(new Error(JSON.stringify(m.error))) : resolve(m.result);
      }
    };
  }
  send(method, params = {}) {
    const id = ++this.seq;
    return new Promise((res, rej) => {
      this.pending.set(id, { res, rej });
      this.ws.send(JSON.stringify({ id, method, params }));
    }).catch((e) => { throw e; });
  }
  close() { this.ws.close(); }
}
// 上面 Promise 的 resolve/reject 名字写错了，用正确实现覆盖
Client.prototype.send = function (method, params = {}) {
  const id = ++this.seq;
  return new Promise((resolve, reject) => {
    this.pending.set(id, { resolve, reject });
    this.ws.send(JSON.stringify({ id, method, params }));
  });
};

async function cdpAlive() {
  try { return (await fetch(`${CDP}/json/version`, { signal: AbortSignal.timeout(1500) })).ok; }
  catch (_) { return false; }
}
async function ensureEdge() {
  if (await cdpAlive()) return;
  const exe = ['C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
    'C:/Program Files/Microsoft/Edge/Application/msedge.exe'].find((p) => fs.existsSync(p));
  spawn(exe, ['--headless=new', '--disable-gpu', '--no-first-run',
    '--remote-debugging-port=9222', '--user-data-dir=' + path.resolve(OUT, 'edge-profile'),
    '--window-size=1440,900', 'about:blank'], { stdio: 'ignore' });
  for (let i = 0; i < 50; i++) { if (await cdpAlive()) return; await sleep(500); }
  throw new Error('Edge 未就绪');
}
async function evaluate(c, expression) {
  const r = await c.send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.text);
  return r.result.value;
}
async function goto(c, url) {
  await c.send('Page.navigate', { url: 'about:blank' }); await sleep(300);
  await c.send('Page.navigate', { url });
  for (let i = 0; i < 80; i++) {
    try { if (await evaluate(c, 'document.readyState') === 'complete') break; } catch (_) {}
    await sleep(150);
  }
  await sleep(2000);
  return await evaluate(c, 'document.body ? document.body.innerText : ""');
}

(async () => {
  await ensureEdge();
  const targets = await (await fetch(`${CDP}/json/list`)).json();
  const page = targets.find((t) => t.type === 'page');
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((res, rej) => {
    ws.onopen = res; ws.onerror = rej;
    setTimeout(() => rej(new Error('ws timeout')), 10000);
  });
  const c = new Client(ws);
  await c.send('Page.enable'); await c.send('Runtime.enable');
  await c.send('Network.enable').catch(() => {});
  await c.send('Network.setCacheDisabled', { cacheDisabled: true }).catch(() => {});

  // 先建同源，再写 token（记忆里的坑：先 goto /login 建立同源）
  await goto(c, BASE + '/login');
  await evaluate(c, `localStorage.setItem('zf.access_token', ${js(TOKEN)}); true`);
  const text = await goto(c, BASE + '/import');

  const r = await c.send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
  fs.writeFileSync(path.join(OUT, 'teacher-import.png'), Buffer.from(r.data, 'base64'));

  const head = (text.match(/没做完的导入[\s\S]{0,80}/) || ['(未找到)'])[0].replace(/\n/g, ' ');
  const total = (text.match(/共\s*\d+\s*批/) || ['(无总数)'])[0];
  console.log('页面文本片段:', head);
  console.log('批次数提示:', total);
  console.log('含 admin 批次文件名(店铺高一期中/零件测量26):',
    /店铺高一期中|零件测量26/.test(text));
  fs.writeFileSync(path.join(OUT, 'page_text.txt'), text);
  c.close();
})().catch((e) => { console.error('截图失败:', e.message); process.exit(1); });
