/**
 * 量右栏各区块在 620 高视口下的真实位置（排查 refbox 为何不在末尾）。
 */
const CDP = 'http://127.0.0.1:9222';
async function main() {
  const targets = await (await fetch(`${CDP}/json/list`)).json();
  const page = targets.find((t) => t.type === 'page');
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
  let seq = 0; const pending = new Map();
  ws.onmessage = (ev) => {
    const m = JSON.parse(ev.data);
    if (m.id && pending.has(m.id)) { const p = pending.get(m.id); pending.delete(m.id); m.error ? p.reject(new Error(JSON.stringify(m.error))) : p.resolve(m.result); }
  };
  const send = (method, params = {}) => new Promise((resolve, reject) => { const id = ++seq; pending.set(id, { resolve, reject }); ws.send(JSON.stringify({ id, method, params })); });
  const ev = async (expr) => (await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true })).result.value;
  await send('Runtime.enable');
  await send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 620, deviceScaleFactor: 1, mobile: false });
  await new Promise((r) => setTimeout(r, 800));
  const out = await ev(`(() => {
    const s = document.querySelector('.score');
    if (!s) return 'no-score';
    s.scrollTop = s.scrollHeight;
    const sr = s.getBoundingClientRect();
    return [...s.children].map((el) => {
      const r = el.getBoundingClientRect();
      return { cls: (el.className || '').toString().slice(0, 40),
        top: Math.round(r.top - sr.top + s.scrollTop), h: Math.round(r.height), vis: r.height > 0 };
    });
  })()`);
  console.log(JSON.stringify(out, null, 2));
  ws.close();
  process.exit(0);
}
main().catch((e) => { console.error('FAIL', e.message); process.exit(1); });
