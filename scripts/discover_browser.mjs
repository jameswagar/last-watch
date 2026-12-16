#!/usr/bin/env node
// Look up one name (search) or one handle (profile) on TikTok, X, Instagram or YouTube in the visible Last Watch Chrome.
// Read-only: opens its own tab, reads the page, closes the tab. No clicks on follow/connect/message (Instagram's Search panel is the one click).
// usage: discover_browser.mjs --platform tiktok|x|instagram|youtube --mode search|profile --query <name|handle> [--port 9333]
// Prints one JSON line: {"state":"ok","candidates":[{account,handle,display_name,bio}]}, or {"state":"blocked","reason":"login_required|challenge|rate_limited"} and exit 3.
import { connect } from './cdp.mjs';
import { readFile } from 'node:fs/promises';
import { setTimeout as delay } from 'node:timers/promises';
import { dirname, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const q = encodeURIComponent;
export const URLS = {
  search: {
    tiktok: n => `https://www.tiktok.com/search/user?q=${q(n)}`,
    x: n => `https://x.com/search?q=${q(n)}&f=user&src=typed_query`,
    instagram: () => 'https://www.instagram.com/',   // no people-search URL: the Search panel is opened and typed into
    youtube: n => `https://www.youtube.com/results?search_query=${q(n)}&sp=EgIQAg%253D%253D`,   // the Channels filter
  },
  profile: {
    tiktok: h => `https://www.tiktok.com/@${q(h)}`,
    x: h => `https://x.com/${q(h)}`,
    instagram: h => `https://www.instagram.com/${q(h)}/`,
    youtube: h => `https://www.youtube.com/@${q(h)}`,
  },
};

async function main() {
  const a = Object.fromEntries(process.argv.slice(2).reduce((o, x, i, all) => (x.startsWith('--') && o.push([x.slice(2), all[i + 1]]), o), []));
  const port = a.port || 9333, { platform, mode } = a, query = (a.query || '').trim();
  if (!URLS.search[platform] || !(mode === 'search' || mode === 'profile') || !query) throw new Error('--platform tiktok|x|instagram|youtube, --mode search|profile and --query required');
  const handle = query.replace(/^@/, '').toLowerCase();
  const lib = await readFile(join(dirname(fileURLToPath(import.meta.url)), 'discover_extract.js'), 'utf8');

  const tab = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, { method: 'PUT' })).json();
  console.error(`target-id: ${tab.id}`);   // first stderr line: lets the caller close this tab if it has to kill us
  let ws;
  try {
    const c = await connect(tab.webSocketDebuggerUrl);
    ws = c.ws;
    const { send, ev } = c;
    const blocked = reason => { console.log(JSON.stringify({ state: 'blocked', reason })); process.exitCode = 3; };

    await send('Page.bringToFront');   // a background tab never finishes rendering on X
    await send('Page.navigate', { url: URLS[mode][platform](mode === 'search' ? query : handle) });
    await delay(7000);
    let before = [], seen = null;
    const typed = mode === 'search' && platform === 'instagram';
    if (typed) {
      const wall = await ev(`(${lib}).blocked()`);
      if (wall !== 'ok') return blocked(wall);
      if (!await ev(`(${lib}).openSearch()`)) throw new Error('Instagram Search nav item not found; its markup may have changed');
      await delay(2500);
      if (!await ev(`(${lib}).focusSearch()`)) throw new Error('Instagram Search box did not open; its markup may have changed');
      before = (await ev(`(${lib}).search('instagram')`)).map(r => r.account);   // recent or suggested accounts the panel shows before typing
      await send('Input.insertText', { text: query });
    }
    const read = `(${lib}).${mode === 'search' ? `search('${platform}')` : `profile('${platform}', ${JSON.stringify(handle)})`}`;
    let wall = 'ok', rows = [];
    for (let i = 0; i < 20 && !rows.length; i++) {   // results fill in late; a wall ends the wait at once, rate limits only once nothing arrives
      await delay(1000);
      wall = await ev(`(${lib}).blocked()`);
      if (wall === 'challenge' || wall === 'login_required') return blocked(wall);
      const got = await ev(read);
      rows = Array.isArray(got) ? got : got ? [got] : [];
      if (typed) {   // Instagram: take results only once they differ from what the panel showed before typing and have stopped changing
        const key = rows.map(r => r.account).join();
        const settled = key !== before.join() && key === seen;
        seen = key;
        if (!settled) rows = [];
      }
    }
    if (!rows.length && wall !== 'ok') return blocked(wall);
    console.log(JSON.stringify({ state: 'ok', candidates: rows }));
  } finally {
    ws?.close();
    await fetch(`http://127.0.0.1:${port}/json/close/${tab.id}`).catch(() => {});
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) await main();
