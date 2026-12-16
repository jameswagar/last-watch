#!/usr/bin/env node
// Record the JSON the page itself fetches while a person-like scroll runs in the visible Last Watch Chrome.
// Read-only: no clicks, no replay of private endpoints. usage: cdp_capture.mjs --url U --out dir --match substring --scrolls N
import { mkdirSync, writeFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { setTimeout as delay } from 'node:timers/promises';

const a = Object.fromEntries(process.argv.slice(2).reduce((o, x, i, all) => (x.startsWith('--') && o.push([x.slice(2), all[i + 1]]), o), []));
const port = a.port || 9333, host = a.host || 'facebook.com', match = a.match || '/api/graphql';
const scrolls = Number(a.scrolls || 10);
const hub = a['hub-lobby'] === 'yes';
if (hub && (a.url !== 'https://hub.thereal.care/' || match !== 'https://hub.thereal.care/actions')) throw new Error('Expected the Hub home and action endpoint');
if (!hub) mkdirSync(a.out, { recursive: true, mode: 0o700 });
const tabs = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
let tab = tabs.find(t => t.type === 'page' && (hub ? new URL(t.url).hostname === host : t.url.includes(host)));
if (!tab && hub) tab = await (await fetch(`http://127.0.0.1:${port}/json/new?${encodeURIComponent(a.url)}`, {method:'PUT'})).json();
if (!tab) throw new Error(`open a ${host} tab in the Last Watch browser first`);
const ws = new WebSocket(tab.webSocketDebuggerUrl);
await new Promise(r => ws.addEventListener('open', r));
let n = 0; const waiting = new Map(); const finished = [];
const pending = new Map();
ws.addEventListener('message', e => {
  const m = JSON.parse(e.data);
  if (m.id && waiting.has(m.id)) { const w = waiting.get(m.id); waiting.delete(m.id); m.error ? w.rej(new Error(m.error.message)) : w.res(m.result); return; }
  if (m.method === 'Network.responseReceived' && m.params.response.url.includes(match)) pending.set(m.params.requestId, m.params.response.url);
  if (m.method === 'Network.loadingFinished' && pending.has(m.params.requestId)) finished.push([m.params.requestId, pending.get(m.params.requestId)]);
});
const send = (method, params = {}) => new Promise((res, rej) => { const id = ++n; waiting.set(id, { res, rej }); ws.send(JSON.stringify({ id, method, params })); });
const ev = async expression => (await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true })).result.value;

await send('Page.bringToFront'); await send('Network.enable', { maxTotalBufferSize: 100e6, maxResourceBufferSize: 20e6 });
await send('Page.navigate', { url: a.url });
await delay(8000);
if (a.eval) { console.error(JSON.stringify(await ev(a.eval))); await delay(5000); }
for (let i = 0; i < scrolls; i++) { await ev('window.scrollBy(0, 600)'); await delay(2500); }
await delay(2000);
let saved = 0;
const lobby = [];
for (const [requestId, url] of finished) {
  try {
    const { body, base64Encoded } = await send('Network.getResponseBody', { requestId });
    const text = base64Encoded ? Buffer.from(body, 'base64').toString() : body;
    if (hub) {
      const data = JSON.parse(text).data;
      if (typeof data?.signedIn === 'boolean') lobby.push({signedIn:data.signedIn, self:data.memberId});
      if (Array.isArray(data?.lobby?.posts)) lobby.push({lobby:{posts:data.lobby.posts.map(p=>({id:p.id, member:{id:p.member?.id}, createdAt:p.createdAt, text:p.text}))}});
      continue;
    }
    writeFileSync(`${a.out}/${String(saved).padStart(4, '0')}-${createHash('sha1').update(url + text.length).digest('hex').slice(0, 8)}.json`, JSON.stringify({ url, text }), { mode: 0o600 });
    saved++;
  } catch { /* body evicted */ }
}
console.log(JSON.stringify(hub ? lobby : { seen: finished.length, saved }));
ws.close();
