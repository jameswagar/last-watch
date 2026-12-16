#!/usr/bin/env node
// Attach to the visible Last Watch Chrome (debug port, loopback only) and run a read-only page expression.
// usage: cdp_attach.mjs --port 9333 --match facebook.com [--eval 'js'] [--shot out.jpg] [--scrolls N]
import { writeFileSync } from 'node:fs';
import { setTimeout as delay } from 'node:timers/promises';
const a = Object.fromEntries(process.argv.slice(2).reduce((o, x, i, all) => (x.startsWith('--') && o.push([x.slice(2), all[i + 1]]), o), []));
const port = a.port || 9333;
let tabs = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
let tab = tabs.find(t => t.type === 'page' && t.url.includes(a.match || ''));
if (!tab && a.open) { // open a new tab in the visible Last Watch browser, like a person would
  tab = await (await fetch(`http://127.0.0.1:${port}/json/new?${encodeURIComponent(a.open)}`, { method: 'PUT' })).json();
  await new Promise(r => setTimeout(r, 6000));
}
if (!tab) throw new Error('no matching tab: ' + tabs.filter(t => t.type === 'page').map(t => t.url).join(', '));
const ws = new WebSocket(tab.webSocketDebuggerUrl);
await new Promise(r => ws.addEventListener('open', r));
let n = 0; const wait = new Map();
ws.addEventListener('message', e => { const m = JSON.parse(e.data); const w = wait.get(m.id); if (w) { wait.delete(m.id); m.error ? w.rej(new Error(m.error.message)) : w.res(m.result); } });
const send = (method, params = {}) => new Promise((res, rej) => { const id = ++n; wait.set(id, { res, rej }); ws.send(JSON.stringify({ id, method, params })); });
const ev = async expr => { const r = await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true }); if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description); return r.result.value; };
if (a.goto) { await send('Page.bringToFront'); await send('Page.navigate', { url: a.goto }); await delay(5000); }
for (let i = 0; i < Number(a.scrolls || 0); i++) { await ev('window.scrollBy(0, 1400)'); await delay(1500); }
if (a.shot) { const s = await send('Page.captureScreenshot', { format: 'jpeg', quality: 55 }); writeFileSync(a.shot, Buffer.from(s.data, 'base64'), { mode: 0o600 }); }
if (a.hover) {
  // Hover each candidate timestamp anchor in the first post container; Facebook reveals date + real permalink on hover.
  const n = await ev(`(()=>{const m=document.querySelector('[data-ad-rendering-role="story_message"]');let c=m;while(c.parentElement&&!c.parentElement.matches('[role=main]')&&c.parentElement.querySelectorAll('[data-ad-rendering-role="story_message"]').length===1)c=c.parentElement;window.__lw=[...c.querySelectorAll('a[href]')].filter(x=>!x.getAttribute('aria-label')&&!/comment_id|profile\\.php\\?id=1/.test(x.href));window.__lw.forEach(x=>x.scrollIntoView({block:'center'}));return window.__lw.length})()`);
  for (let i = 0; i < n; i++) {
    const r = await ev(`(()=>{const x=window.__lw[${i}];x.scrollIntoView({block:'center'});const b=x.getBoundingClientRect();return {x:b.x+b.width/2,y:b.y+b.height/2,w:b.width,h:b.height,t:x.textContent.slice(0,30)}})()`);
    if (!r.w || !r.h) continue;
    await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: r.x, y: r.y }); await delay(900);
    const tip = await ev(`JSON.stringify({tip:[...document.querySelectorAll('[role=tooltip]')].map(t=>t.innerText.slice(0,80)),href:window.__lw[${i}].href.replace(/[?&]__cft__.*/,'').slice(0,100)})`);
    console.log(i, JSON.stringify(r.t), tip);
  }
}
if (a.eval) console.log(JSON.stringify(await ev(a.eval)));
ws.close();
