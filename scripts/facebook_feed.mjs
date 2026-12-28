#!/usr/bin/env node
// Scroll the signed-in Facebook Friends feed in the visible Last Watch Chrome, like a person would, and record posts.
// Read-only: no clicks on reactions/comments/follow. Post age comes from the accessibility tree because
// Facebook scrambles the visible DOM text. usage: facebook_feed.mjs --port 9333 --out feed.json [--scrolls 40] [--url ...]
import { writeFileSync } from 'node:fs';
import { setTimeout as delay } from 'node:timers/promises';

const a = Object.fromEntries(process.argv.slice(2).reduce((o, x, i, all) => (x.startsWith('--') && o.push([x.slice(2), all[i + 1]]), o), []));
const port = a.port || 9333, out = a.out, maxScrolls = Number(a.scrolls || 40);
if (!out) throw new Error('--out required');
const startedAt = new Date();
const tabs = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
let tab = tabs.find(t => t.type === 'page' && t.url.includes('facebook.com'));
if (!tab) { // a freshly started Last Watch browser has no Facebook tab; open one like a person would
  tab = await (await fetch(`http://127.0.0.1:${port}/json/new?${encodeURIComponent(a.url || 'https://www.facebook.com/')}`, { method: 'PUT' })).json();
  await delay(3000);
}
if (!tab?.webSocketDebuggerUrl) throw new Error('could not open a facebook.com tab in the Last Watch browser');
const ws = new WebSocket(tab.webSocketDebuggerUrl);
await new Promise(r => ws.addEventListener('open', r));
let n = 0; const waiting = new Map();
ws.addEventListener('message', e => { const m = JSON.parse(e.data); const w = waiting.get(m.id); if (w) { waiting.delete(m.id); m.error ? w.rej(new Error(m.error.message)) : w.res(m.result); } });
const send = (method, params = {}) => new Promise((res, rej) => { const id = ++n; waiting.set(id, { res, rej }); ws.send(JSON.stringify({ id, method, params })); });
const ev = async expression => { const r = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true }); if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description); return r.result.value; };

await send('Page.bringToFront');
await send('Accessibility.enable'); await send('DOM.enable'); await send('Runtime.enable');
await send('Page.navigate', { url: a.url || 'https://www.facebook.com/?filter=friends&sk=h_chr' });
await delay(8000);
await ev('window.scrollTo(0, 0)'); await delay(1500);

const AGE = /^(just now|an? (minute|hour|day|week|month|year)s? ago|\d+ (second|minute|hour|day|week|month|year)s? ago|yesterday.*|(mon|tue|wed|thu|fri|sat|sun)[a-z]*,? .*|[A-Z][a-z]+ \d{1,2}(, \d{4})?.*)$/i;
function ageToDate(text) {
  const t = text.toLowerCase().trim(); let m;
  const unit = { second: 1e3, minute: 6e4, hour: 36e5, day: 864e5, week: 6048e5, month: 2592e6, year: 31536e6 };
  if (t === 'just now') return startedAt;
  if ((m = t.match(/^(an?|\d+) (second|minute|hour|day|week|month|year)s? ago$/))) return new Date(startedAt - (m[1][0] === 'a' ? 1 : Number(m[1])) * unit[m[2]]);
  if (t.startsWith('yesterday')) return new Date(startedAt - 864e5);
  const d = new Date(text); return Number.isNaN(+d) ? null : d;
}

// Fail loudly when the platform itself is broken, instead of reporting "ok, 0 posts".
const pageState = await ev(`(() => { const t = document.body.innerText; return /Something went wrong|Sorry, something went wrong|temporarily unavailable|Please try again later/i.test(t) ? 'platform_error' : /Log in|Create new account/.test(t) && !document.querySelector('[role="main"]') ? 'login_required' : 'ok'; })()`);
if (pageState !== 'ok') { console.error(JSON.stringify({ state: pageState, hint: pageState === 'platform_error' ? 'Facebook returned an error page; check metastatus.com / Downdetector before retrying' : 'sign in again in the Last Watch browser' })); process.exit(3); }
const seen = new Map(); let idle = 0;
let expandClicks = 0;
// Open "See more" on the posts on screen, then read every post whose date link matches.
async function readPosts(links) {
  const expanded = await ev(`(() => {
    let clicks = 0;
    for (const message of document.querySelectorAll('[data-ad-rendering-role="story_message"]')) {
      for (const button of message.querySelectorAll('button,[role="button"]')) {
        if (button.closest('a,[role="link"]') || button.hasAttribute('data-lw-expand') ||
            !/^(see|read) more$/i.test(button.innerText.trim())) continue;
        const r = button.getBoundingClientRect();
        if (!r.width || !r.height || r.bottom <= 0 || r.top >= innerHeight) continue;
        button.setAttribute('data-lw-expand', '1');
        button.click();
        clicks++;
        break;
      }
    }
    return clicks;
  })()`);
  if (expanded) await delay(350);
  const rows = await ev(`(() => Array.from(document.querySelectorAll('${links}')).map(link => {
    let c = link;
    while (c.parentElement && !c.parentElement.matches('[role="feed"],[role="main"]') && c.parentElement.querySelectorAll('[data-ad-rendering-role="profile_name"]').length <= 1) c = c.parentElement;
    const who = c.querySelector('[data-ad-rendering-role="profile_name"]');
    const msg = Array.from(c.querySelectorAll('[data-ad-rendering-role="story_message"]')).map(x => x.innerText).join(' ');
    const clean = s => s.split('\\n').map(x => x.trim()).filter(x => x && x !== 'Facebook').join(' ');
    return { age: link.getAttribute('data-lw-age'), link: (link.getAttribute('data-lw-href') || link.href).replace(/[?&]__cft__.*/, ''), hovered: link.hasAttribute('data-lw-done'), author: who ? clean(who.innerText).replace(/ Accounts with a verified badge.*/, '') : '', text: msg.trim(),
      authorLink: who?.querySelector('a[href]')?.href.replace(/[?&]__cft__.*/, '') || '' };
  }))()`);
  expandClicks += expanded;
  return rows;
}

async function harvest() {
  const { nodes } = await send('Accessibility.getFullAXTree');
  const links = nodes.filter(x => !x.ignored && x.role?.value === 'link' && AGE.test(x.name?.value || '') && x.backendDOMNodeId);
  for (const link of links) {
    try {
      const { object } = await send('DOM.resolveNode', { backendNodeId: link.backendDOMNodeId });
      await send('Runtime.callFunctionOn', { objectId: object.objectId, functionDeclaration: `function(age){ this.setAttribute('data-lw-age', age); }`, arguments: [{ value: link.name.value }] });
    } catch { /* node scrolled away between calls */ }
  }
  // Facebook swaps in the real permalink only on hover, so bring each new age link on screen and hover it. Read as we go:
  // "See more" is only pressed on screen, and Facebook unloads posts scrolled far away.
  const rows = [];
  const pending = await ev(`Array.from(document.querySelectorAll('a[data-lw-age]:not([data-lw-done])')).map(l => { l.dataset.lwIdx ||= String(window.__lwLinks = (window.__lwLinks || 0) + 1); return l.dataset.lwIdx; })`);
  for (const i of pending) {
    const found = await ev(`(() => { const l = document.querySelector('a[data-lw-idx="${i}"]'); l?.scrollIntoView({ block: 'center' }); return !!l; })()`);
    if (!found) continue;
    await delay(400);
    const spot = await ev(`(() => { const b = document.querySelector('a[data-lw-idx="${i}"]')?.getBoundingClientRect(); return b?.width && b.height ? { x: b.x + b.width / 2, y: b.y + b.height / 2 } : null; })()`);
    if (!spot) continue;
    await send('Input.dispatchMouseEvent', { type: 'mouseMoved', ...spot });
    await delay(350);
    await ev(`(() => { const l = document.querySelector('a[data-lw-idx="${i}"]'); if (l) { l.setAttribute('data-lw-href', l.href); l.setAttribute('data-lw-done', '1'); } })()`);
    rows.push(...await readPosts('a[data-lw-done]'));
  }
  return [...rows, ...await readPosts('a[data-lw-age]')];
}

for (let i = 0; i < maxScrolls && idle < 6 && !(i > 15 && seen.size === 0); i++) {
  const before = seen.size;
  for (const r of await harvest()) {
    if (!r.author) continue;
    const real = /\/(posts|videos|reel|photo)|pfbid|story_fbid|permalink/.test(r.link);
    if (!real) r.link = '';
    const key = r.text ? `${r.author.split(' is with ')[0].split(' was with ')[0].toLowerCase()}|${r.text.replace(/\s+(?:See|Read) more\s*$/i, '').replace(/\s+/g, ' ').slice(0, 160)}` : (r.link || '');
    if (!key) continue;
    const prior = seen.get(key) || (r.link && [...seen.values()].find(p => p.link === r.link));
    if (prior) { if (!prior.link && r.link) prior.link = r.link; if (r.text.length > prior.text.length) prior.text = r.text; continue; }
    const at = ageToDate(r.age);
    seen.set(key, { ...r, at: at ? at.toISOString() : null, at_precision: /ago|just now|yesterday/i.test(r.age) ? 'relative' : 'date', seen_at: new Date().toISOString() });
  }
  // Feed placeholders can take a while to fill; only count idle rounds once something has loaded.
  idle = seen.size === before ? (seen.size > 0 ? idle + 1 : 0) : 0;
  await ev('window.scrollBy(0, 500 + Math.floor(Math.random() * 200))');
  await delay(2600 + Math.floor(Math.random() * 1600));
}
const posts = [...seen.values()];
// Only when nothing was read: a post sharing something since deleted shows the same words.
const gone = !posts.length && await ev(`/This content isn.t available right now/i.test(document.body.innerText)`);
writeFileSync(out, JSON.stringify({ source: 'facebook_friends_feed', collected_at: startedAt.toISOString(), state: gone ? 'profile-unavailable' : 'ok', posts }, null, 2), { mode: 0o600 });
console.log(JSON.stringify({ posts: posts.length, authors: new Set(posts.map(p => p.author)).size, withText: posts.filter(p => p.text).length, withDate: posts.filter(p => p.at).length, expandClicks }));
ws.close();
