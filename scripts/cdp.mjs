// Shared CDP plumbing: open a websocket to a target and return send(method, params) (30 s timeout) and ev(expression).
export async function connect(webSocketDebuggerUrl) {
  const ws = new WebSocket(webSocketDebuggerUrl);
  await new Promise((res, rej) => { ws.addEventListener('open', res); ws.addEventListener('error', () => rej(new Error('CDP connect failed'))); });
  let n = 0; const waiting = new Map();
  ws.addEventListener('message', e => { const m = JSON.parse(e.data); const w = waiting.get(m.id); if (w) { waiting.delete(m.id); m.error ? w.rej(new Error(m.error.message)) : w.res(m.result); } });
  const send = (method, params = {}) => new Promise((res, rej) => {
    const id = ++n; const timer = setTimeout(() => { waiting.delete(id); rej(new Error(`CDP timeout ${method}`)); }, 30000);
    waiting.set(id, { res: v => { clearTimeout(timer); res(v); }, rej: e => { clearTimeout(timer); rej(e); } }); ws.send(JSON.stringify({ id, method, params }));
  });
  const ev = async expression => { const r = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true }); if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description); return r.result.value; };
  return { ws, send, ev };
}
