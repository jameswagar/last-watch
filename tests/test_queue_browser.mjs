// Exercise the actual dashboard using a fresh browser profile, never the user's queue state.
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';

const url = process.argv[2];
assert.ok(url);
const root = await mkdtemp(join(process.env.HERMES_SCRATCH || join(homedir(), '.hermes/cache/scratch'), 'lw-queue-test-'));
const chrome = spawn(process.env.CHROME_BIN || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', ['--headless=new', '--no-first-run', '--disable-sync', '--remote-debugging-address=127.0.0.1', '--remote-debugging-port=0', '--user-data-dir='+root, url], {stdio:'ignore'});
const done = once(chrome,'exit');
let ws, next=0;
async function until(fn) {
  for (let i=0; i<60; i++) {
    try { const x=await fn(); if(x) return x; } catch {}
    await delay(125);
  }
  throw new Error('Timed out waiting for dashboard');
}
try {
  const port = await until(async () => (await readFile(join(root,'DevToolsActivePort'),'utf8')).split('\n')[0]);
  const tab = await until(async () => (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find(t=>t.url===url));
  ws = new WebSocket(tab.webSocketDebuggerUrl);
  await once(ws,'open');
  function cdp(method,params={}) {
    const id=++next;
    return new Promise((resolve,reject) => {
      const timer=setTimeout(()=>{ ws.removeEventListener('message',on); reject(new Error(method+' timeout')); },5000);
      function on(e) { const r=JSON.parse(e.data); if(r.id!==id) return; clearTimeout(timer); ws.removeEventListener('message',on); r.error ? reject(new Error(r.error.message)) : resolve(r.result); }
      ws.addEventListener('message',on);
      ws.send(JSON.stringify({id,method,params}));
    });
  }
  async function ev(expression) {
    const r = await cdp('Runtime.evaluate',{expression,returnByValue:true});
    assert.ok(!r.exceptionDetails,JSON.stringify(r.exceptionDetails));
    return r.result.value;
  }
  const card = `document.querySelector('article[data-highlight="1"]')`;
  await until(()=>ev(`!!${card}`));
  if (new URL(url).searchParams.get('edition') === 'paper') {
    await until(() => ev(`document.body.classList.contains('paper-edition')`));
    assert.equal(await ev(`document.querySelector('[data-edition=paper]').getAttribute('aria-current')`), 'page');
    assert.equal(await ev(`document.querySelector('.paper-masthead').hidden`), false);
    await cdp('Emulation.setDeviceMetricsOverride', {width: 375, height: 780, deviceScaleFactor: 1, mobile: true});
    assert.equal(await ev(`document.documentElement.scrollWidth <= document.documentElement.clientWidth`), true);
    await cdp('Emulation.clearDeviceMetricsOverride');
  } else if (await ev(`!!document.querySelector('.paper-masthead')`)) {
    assert.equal(await ev(`document.querySelector('.paper-masthead').hidden`), true);
    assert.equal(await ev(`document.querySelector('[data-edition=classic]').getAttribute('aria-current')`), 'page');
  }
  const tagged = `[...document.querySelectorAll('details[data-tagged-people]')]`;
  const tagToggle = `document.querySelector('#show-tagged-people')`;
  assert.equal(await ev(`${tagged}.length > 0 && ${tagToggle}?.checked && ${tagged}.every(x=>!x.hidden && x.open)`),true);
  assert.equal(await ev(`${tagToggle}.click(); ${tagged}.every(x=>x.hidden)`),true);
  await cdp('Page.reload');
  await until(()=>ev(`${tagToggle} && !${tagToggle}.checked && ${tagged}.every(x=>x.hidden)`));
  assert.equal(await ev(`${tagToggle}.click(); ${tagged}.every(x=>!x.hidden)`),true);
  assert.equal(await ev(`!document.body.textContent.includes('https://lnkd.in/ev2iP4j7') || !!document.querySelector('article a[href="https://lnkd.in/ev2iP4j7"][target="_blank"]')`),true);
  assert.match(await ev('document.body.textContent'), /Watchlist profile coverage/);
  const groups = `[...document.querySelectorAll('[data-person-posts]')]`;
  assert.equal(await ev(`${groups}.some(group => group.querySelectorAll('article').length > 1) && ${groups}.every(group => group.querySelectorAll('a[href="beeper://focus"]').length === 1)`),true);
  const groupVisibility = `${groups}.every(group => group.hidden === !group.querySelector('article:not([hidden])'))`;
  assert.equal(await ev(groupVisibility),true);
  assert.equal(await ev(`document.querySelector('[data-network-filter=instagram]').click(); [...document.querySelectorAll('article:not([hidden])')].map(x=>x.dataset.network).every(x=>x==='instagram') && !!document.querySelector('article:not([hidden])')`),true);
  assert.equal(await ev(groupVisibility),true);
  await ev(`document.querySelector('[data-network-filter=""]').click()`);
  // Collapse controls: reachable from anywhere in a block, per network and for the whole person.
  const big = `[...document.querySelectorAll('[data-person-posts]')].sort((a,b)=>b.querySelectorAll('article').length-a.querySelectorAll('article').length)[0]`;
  const shown = `[...${big}.querySelectorAll('article')].filter(x=>x.offsetParent!==null).length`;
  const total = await ev(`${big}.querySelectorAll('article').length`);
  // Older ordinary posts start folded behind "Show N more posts"; highlights never fold.
  const overflow = await ev(`${big}.querySelectorAll('article[data-overflow]').length`);
  if (overflow) {
    assert.equal(await ev(`[...${big}.querySelectorAll('article[data-overflow]')].every(x=>x.hidden && x.dataset.highlight==='0')`), true);
    assert.equal(await ev(shown), total - overflow);
    assert.equal(await ev(`${big}.querySelector('[data-show-more]').click(); ${shown}`), total);
    assert.equal(await ev(`${big}.querySelector('[data-show-more]').textContent`), 'Show fewer posts');
  }
  assert.ok(total > 1);
  assert.equal(await ev(`${big}.querySelector('article:last-of-type').scrollIntoView({block:'end'}); const r=${big}.querySelector('header').getBoundingClientRect(); r.top >= -1 && r.top < 8`),true);
  const net = await ev(`${big}.querySelector('[data-fold-network]').dataset.foldNetwork`);
  const inNet = await ev(`${big}.querySelectorAll('article[data-network="${net}"]').length`);
  assert.equal(await ev(`${big}.querySelector('[data-fold-network="${net}"]').click(); ${shown}`), total - inNet);
  assert.equal(await ev(`${big}.querySelector('[data-fold-network="${net}"]').getAttribute('aria-expanded')`), 'false');
  assert.equal(await ev(`${big}.querySelector('[data-fold-network="${net}"]').click(); ${shown}`), total);
  assert.equal(await ev(`${big}.querySelector('[data-fold-all]').click(); ${shown}`), 0);
  assert.equal(await ev(`${big}.hidden ? 'hidden' : ${big}.querySelector('[data-fold-all]').textContent`), 'Expand all');
  assert.equal(await ev(`${big}.querySelector('[data-fold-all]').click(); ${shown}`), total);
  assert.equal(await ev(groupVisibility),true);
  assert.equal(await ev(`document.querySelector('#highlights-only').click(); [...document.querySelectorAll('article[data-highlight="0"]')].every(x=>x.hidden) && !${card}.hidden`),true);
  await ev(`document.querySelector('#highlights-only').click()`);
  assert.equal(await ev(`${card}.querySelector('[data-suggestion]').hidden`),true);
  assert.equal(await ev(`document.querySelector('#show-suggestions').click(); ${card}.querySelector('[data-suggestion]').hidden`),false);
  await cdp('Page.reload');
  await until(()=>ev(`${card} && !${card}.querySelector('[data-suggestion]').hidden`));
  assert.equal(await ev(`document.querySelector('#show-suggestions').click(); ${card}.querySelector('[data-suggestion]').hidden`),true);
  assert.equal(await ev(`${card}.querySelector('[data-action=reached]').click(); ${card}.hidden`),true);
  assert.equal(await ev(groupVisibility),true);
  await cdp('Page.reload');
  await until(()=>ev(`${card}?.hidden`));
  assert.equal(await ev(`document.querySelector('#show-handled').click(); ${card}.hidden`),false);
  assert.equal(await ev(`${card}.querySelector('[data-action=undo]').click(); document.querySelector('#show-handled').click(); ${card}.hidden`),false);
  for (const action of ['snooze','irrelevant']) {
    assert.equal(await ev(`${card}.querySelector('[data-action=${action}]').click(); ${card}.hidden`),true);
    await ev(`document.querySelector('#show-handled').click(); ${card}.querySelector('[data-action=undo]').click(); document.querySelector('#show-handled').click()`);
  }
  console.log('Dashboard verified in Chrome: person blocks, show more, collapse controls, network and highlight filters, suggestions, and queue actions.');
} finally {
  ws?.close(); chrome.kill(); await done; await rm(root,{recursive:true,force:true,maxRetries:5,retryDelay:150});
}
