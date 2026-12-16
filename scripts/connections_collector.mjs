#!/usr/bin/env node
// Read the signed-in LinkedIn connections, X following, Instagram following or TikTok following list in the visible Last Watch Chrome,
// scrolling with real wheel events like a person would. Read-only: no clicks on follow/connect/message.
// usage: connections_collector.mjs --platform linkedin|x|instagram|tiktok --out rows.json [--port 9333] [--self handle] [--max-rounds 400]
// Output is {platform, relation, collected_at, expected, rows:[[name, account]]}, the shape `last-watch graph connections` ingests.
import { writeFileSync } from 'node:fs';
import { setTimeout as delay } from 'node:timers/promises';
import { pathToFileURL } from 'node:url';
import { connect } from './cdp.mjs';
import { makeScroller } from './cdp_scroll.mjs';

// In-page expressions, exported so the fixture tests evaluate exactly what the collector runs.
const PROFILE_LINES = `const lines = el => { const out = [], w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT); for (let t; (t = w.nextNode());) { const x = t.textContent.trim(); if (x) out.push(x); } return out; };  // one entry per text node, so inline spans stay separate
  const BUTTONS = /^(following|follow|follow back|friends|remove|message|verified)$/i;`;
// Shared by the dialog/popup extractors: one row per profile link; the row is the widest ancestor holding only that one account.
const ROW_SCAN = (rootExpr, userOfExpr) => `${PROFILE_LINES}
  const root = ${rootExpr};
  if (!root) return [];
  const userOf = ${userOfExpr};
  const anchors = [...root.querySelectorAll('a[href]')].filter(userOf);
  const rows = new Map();
  for (const a of anchors) {
    const user = userOf(a);
    if (rows.has(user)) continue;
    let row = a;
    while (row.parentElement && row.parentElement !== root && anchors.filter(b => row.parentElement.contains(b)).every(b => userOf(b) === user)) row = row.parentElement;
    const name = lines(row).find(l => l.toLowerCase() !== user && !BUTTONS.test(l));
    rows.set(user, name || user);
  }
  return [...rows].map(([user, name]) => [name, user]);`;
export const EXTRACT = {
  linkedin: `(() => {
  const rows = new Map();
  for (const link of document.querySelectorAll('a[href*="/in/"]')) {
    const name = link.innerText.split('\\n').map(x => x.trim()).find(Boolean);
    const slug = decodeURIComponent(link.pathname.split('/').filter(Boolean)[1] || '').toLowerCase();
    if (name && slug && !rows.has(slug)) rows.set(slug, name.replace(/\\s+\\(.*\\)$/, ''));
  }
  return [...rows].map(([slug, name]) => [name, slug]);
})()`,
  x: `(() => [...document.querySelectorAll('[data-testid="UserCell"]')].map(cell => {
  const lines = cell.innerText.split('\\n').map(x => x.trim()).filter(Boolean);
  const handle = lines.find(x => /^@\\w{1,15}$/.test(x));
  return handle ? [lines[0], handle.slice(1).toLowerCase()] : null;
}).filter(Boolean))()`,
  // The Following dialog: one row per profile link; the row is the widest ancestor holding only that one account.
  instagram: `(() => {
  const RESERVED = new Set(['explore', 'p', 'reel', 'reels', 'stories', 'accounts', 'direct', 'tags', 'locations']);
  ${ROW_SCAN(`document.querySelector('[role="dialog"]')`, `a => { const m = a.pathname.match(/^\\/([A-Za-z0-9._]+)\\/?$/); return m && !RESERVED.has(m[1].toLowerCase()) ? m[1].toLowerCase() : null; }`)}
})()`,
  // The Following popup on a profile: one row per @handle link inside the popup.
  tiktok: `(() => {
  ${ROW_SCAN(`document.querySelector('[data-e2e="follow-info-popup"]') || document.querySelector('[role="dialog"]')`, `a => (a.getAttribute('href') || '').match(/^(?:https:\\/\\/www\\.tiktok\\.com)?\\/@([A-Za-z0-9._]+)\\/?$/)?.[1].toLowerCase()`)}
})()`,
};
// The signed-in account's own handle, read from the page's profile link.
export const SELF = {
  x: `document.querySelector('a[data-testid="AppTabBar_Profile_Link"]')?.getAttribute('href')?.slice(1) || ''`,
  instagram: `(() => {
  const a = [...document.querySelectorAll('a[href^="/"]')].find(x => /^Profile$/i.test(x.innerText.trim()) || /'s profile picture$/i.test(x.querySelector('img')?.alt || ''));
  return a?.getAttribute('href')?.match(/^\\/([A-Za-z0-9._]+)\\/?$/)?.[1].toLowerCase() || '';
})()`,
  tiktok: `document.querySelector('[data-e2e="nav-profile"]')?.getAttribute('href')?.match(/^\\/@([A-Za-z0-9._]+)/)?.[1].toLowerCase() || ''`,
};
// 'login_required' when signed out or challenged. A dialog or following count only proves a session when no login form is in the page
// (Instagram's signed-out prompt is itself a dialog).
export const GATE = `(() => {
  const loginForm = document.querySelector('input[type="password"]') || [...document.querySelectorAll('button, a[role="button"], [role="dialog"] a')].some(e => /^(log in|sign in)$/i.test(e.innerText.trim()));
  return /\\/(login|uas\\/login|checkpoint|i\\/flow\\/login|accounts\\/login|challenge)/.test(location.pathname) || document.querySelector('[data-e2e="login-modal"], #captcha-verify-container, .captcha_verify_container') || loginForm
    || (!document.querySelector('main, [role="dialog"], [data-e2e="following-count"]') && /Sign in|Log in/i.test(document.body.innerText)) ? 'login_required' : 'ok';
})()`;
// A read with no rows is a failure unless the profile itself shows 0 accounts.
export const emptyRead = (rows, expected) => rows.length === 0 && expected !== 0;
// The count the profile shows, so a short read is noticed.
const COUNT = `(s => { const m = String(s).replace(/,/g, '').match(/([\\d.]+)\\s*([KMkm])?/); return m ? Math.round(Number(m[1]) * ({ k: 1e3, m: 1e6 }[(m[2] || '').toLowerCase()] || 1)) : null; })`;
export const EXPECTED = {
  linkedin: `(${COUNT})((document.body.innerText.match(/([\\d,]+)\\s+connections/i) || [])[1] || '')`,
  instagram: `(${COUNT})([...document.querySelectorAll('main a, header a')].find(a => /^[\\d.,]+[KM]?\\s+following$/i.test(a.innerText.trim()))?.innerText || '')`,
  tiktok: `(${COUNT})(document.querySelector('[data-e2e="following-count"]')?.innerText || '')`,
};
// Opens the following list from the profile page.
export const OPEN_LIST = {
  instagram: `[...document.querySelectorAll('main a, header a')].find(a => /following$/i.test(a.innerText.trim()))?.click()`,
  tiktok: `document.querySelector('[data-e2e="following"], [data-e2e="following-count"]')?.click()`,
};
// The element that scrolls the list (a dialog or popup, not the page).
export const SCROLLER = {
  instagram: `(() => { const d = document.querySelector('[role="dialog"]'); return d && [...d.querySelectorAll('*')].find(e => e.scrollHeight > e.clientHeight + 10 && /auto|scroll/.test(getComputedStyle(e).overflowY)) || null; })()`,
  tiktok: `(() => { const d = document.querySelector('[data-e2e="follow-info-popup"]') || document.querySelector('[role="dialog"]'); return d && [d, ...d.querySelectorAll('*')].find(e => e.scrollHeight > e.clientHeight + 10 && /auto|scroll/.test(getComputedStyle(e).overflowY)) || null; })()`,
};


const SITES = {
  linkedin: { match: 'linkedin.com', url: 'https://www.linkedin.com/mynetwork/invite-connect/connections/', relation: 'connection' },
  x: { match: 'x.com', home: 'https://x.com/home', relation: 'following' },
  instagram: { match: 'instagram.com', home: 'https://www.instagram.com/', relation: 'following' },
  tiktok: { match: 'tiktok.com', home: 'https://www.tiktok.com/', relation: 'following' },
};
const PROFILE_URL = { x: h => `https://x.com/${h}/following`, instagram: h => `https://www.instagram.com/${h}/`, tiktok: h => `https://www.tiktok.com/@${h}` };

async function main() {
  const a = Object.fromEntries(process.argv.slice(2).reduce((o, x, i, all) => (x.startsWith('--') && o.push([x.slice(2), all[i + 1]]), o), []));
  const port = a.port || 9333, platform = a.platform, out = a.out, maxRounds = Number(a['max-rounds'] || 400);
  if (!SITES[platform] || !out) throw new Error('--platform linkedin|x|instagram|tiktok and --out required');
  const site = SITES[platform];
  const tabs = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
  let tab = tabs.find(t => t.type === 'page' && t.url.includes(site.match));
  if (!tab) tab = await (await fetch(`http://127.0.0.1:${port}/json/new?${encodeURIComponent(site.url || site.home)}`, { method: 'PUT' })).json();
  const { ws, send, ev } = await connect(tab.webSocketDebuggerUrl);
  const loginRequired = hint => { console.error(JSON.stringify({ state: 'login_required', hint })); process.exit(3); };

  await send('Page.bringToFront');
  let self = (a.self || '').replace(/^@/, '').toLowerCase();
  if (SELF[platform] && !self) {
    if (platform !== 'x') { await send('Page.navigate', { url: site.home }); await delay(7000); }  // the nav's profile link lives on any signed-in page
    // a freshly opened tab may still be loading: wait up to 15 s for the profile link before concluding the session is signed out
    for (let i = 0; i < 30; i++) { self = ((await ev(SELF[platform]).catch(() => '')) || '').toLowerCase(); if (self) break; await delay(500); }
    if (!self) loginRequired(`sign in to ${platform} in the Last Watch browser`);
  }
  await send('Page.navigate', { url: PROFILE_URL[platform] ? PROFILE_URL[platform](self) : site.url });
  await delay(7000);

  const gate = await ev(GATE);
  if (gate !== 'ok') loginRequired('sign in again (or clear the challenge) in the Last Watch browser');

  // Instagram and TikTok list people in a dialog opened from the profile's Following count (a read-only click; Instagram's link is href="#").
  const expected = EXPECTED[platform] ? await ev(EXPECTED[platform]) : null;
  if (OPEN_LIST[platform]) {
    await ev(OPEN_LIST[platform]);
    await delay(2500);
  }
  const extract = EXTRACT[platform];
  const scroll = makeScroller(send, ev, { onFallback: () => console.error('wheel event not acknowledged; scrolling by script for the rest of this read'), target: SCROLLER[platform] });
  const seen = new Map();
  let idle = 0;
  const deadline = Date.now() + Number(a['max-minutes'] || 25) * 60000;
  for (let i = 0; i < maxRounds && idle < 8 && Date.now() < deadline && !(expected && seen.size >= expected); i++) {
    const before = seen.size;
    for (const [name, account] of await ev(extract)) if (account !== self && !seen.has(account)) seen.set(account, name);
    idle = seen.size === before ? idle + 1 : 0;
    if (i % 10 === 0) console.error(`round ${i}: ${seen.size} rows${expected ? ` of ${expected}` : ''}`);
    // A real wheel event over the list: the dialog/popup where there is one, else <main> (LinkedIn) or the window (X).
    const box = await ev(`(() => { const r = ((${SCROLLER[platform] || 'null'}) || document.querySelector('main') || document.body).getBoundingClientRect(); return { x: Math.round(r.x + r.width / 2), y: Math.round(Math.min(r.y + 300, innerHeight / 2)) }; })()`);
    await scroll(box, 700);
    await delay(1400 + Math.floor(Math.random() * 1200));
  }
  const rows = [...seen].map(([account, name]) => [name, account]);
  if (emptyRead(rows, expected)) { console.error(JSON.stringify({ state: 'empty_read', expected, hint: 'the list did not open or its markup changed' })); process.exit(1); }
  const complete = expected ? rows.length >= Math.floor(expected * 0.97) : idle >= 8;
  writeFileSync(out, JSON.stringify({ platform, relation: site.relation, collected_at: new Date().toISOString(), expected, complete, rows }, null, 2), { mode: 0o600 });
  console.log(JSON.stringify({ platform, collected: rows.length, expected, complete }));
  ws.close();
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) await main();
