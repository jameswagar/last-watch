#!/usr/bin/env node
// Read-only browser collector. Works on a throwaway clone of a signed-in Chrome profile.
// It never types credentials, clicks like/follow/comment/message controls, or writes to the source profile.
import { spawn, execFileSync } from 'node:child_process';
import { cpSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, lstatSync, rmSync, writeFileSync, existsSync, chmodSync } from 'node:fs';
import { homedir, platform } from 'node:os';
import { join, resolve } from 'node:path';
import { once } from 'node:events';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import { record } from './collected.mjs';

// In-page extractors live beside this file so they can be tested in a real browser on fixtures.
const inPage = name => readFileSync(join(fileURLToPath(new URL('.', import.meta.url)), name), 'utf8');
const LINKEDIN_POST = inPage('linkedin_post.js');
const X_POST = inPage('x_post.js');
const IG_POST = inPage('instagram_post.js');
const TIKTOK_POST = inPage('tiktok_post.js');

const args = Object.fromEntries(process.argv.slice(2).reduce((out, arg, i, all) => {
  if (arg.startsWith('--')) out.push([arg.slice(2), all[i + 1]?.startsWith('--') || all[i + 1] === undefined ? true : all[i + 1]]);
  return out;
}, []));
const need = key => { if (!args[key] || args[key] === true) throw new Error(`Missing --${key}`); return args[key]; };
const source = resolve(need('profile'));
const targets = JSON.parse(readFileSync(need('targets'), 'utf8'));
const outPath = resolve(need('out'));
const chrome = args.chrome || (platform() === 'darwin' ? '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' : 'google-chrome');
const pace = Number(args['pace-ms'] ?? 4500);

function inUse(profile) {
  try { execFileSync('pgrep', ['-f', `--user-data-dir=${profile}`], { stdio: 'ignore' }); return true; } catch { return false; }
}
const attach = args.attach ? Number(args.attach) : null;
if (!attach && inUse(source)) throw new Error('Close the signed-in Last Watch Chrome window first, or pass --attach <debug-port> to use it as is.');
const root = attach ? null : mkdtempSync(join(args.scratch || join(homedir(), '.hermes/cache/scratch'), 'lw-collect-'));
let clone = null; let proc = null; let exited = Promise.resolve();
if (!attach) {
  chmodSync(root, 0o700);
  clone = join(root, 'profile');
  mkdirSync(clone, { mode: 0o700 });
  for (const entry of readdirSync(source)) {
    if (/^(Singleton|RunningChromeVersion|Crashpad|BrowserMetrics|GPUPersistentCache|GraphiteDawnCache|ShaderCache|component_crx_cache|extensions_crx_cache|OptGuide|Safe Browsing|Subresource Filter)/.test(entry)) continue;
    if (lstatSync(join(source, entry)).isSymbolicLink()) continue;
    cpSync(join(source, entry), join(clone, entry), { recursive: true, force: true, mode: 1 });
  }
  for (const cache of ['Cache', 'Code Cache', 'GPUCache', 'Service Worker/CacheStorage', 'DawnGraphiteCache', 'DawnWebGPUCache']) rmSync(join(clone, 'Default', cache), { recursive: true, force: true });
  proc = spawn(chrome, ['--headless=new', '--no-first-run', '--no-default-browser-check', '--disable-sync',
    '--remote-debugging-address=127.0.0.1', '--remote-debugging-port=0', `--user-data-dir=${clone}`, '--profile-directory=Default',
    '--window-size=1366,1800', '--lang=en-US', 'about:blank'], { stdio: 'ignore' });
  exited = once(proc, 'exit');
}

let ws; let seq = 0; const pending = new Map();
async function until(fn, ms = 15000) {
  const end = Date.now() + ms; let err;
  while (Date.now() < end) { try { const v = await fn(); if (v) return v; } catch (e) { err = e; } await delay(150); }
  throw new Error('Timed out' + (err ? `: ${err.message}` : ''));
}
function send(method, params = {}, sessionId) {
  const id = ++seq;
  return new Promise((resolveP, reject) => {
    const timer = setTimeout(() => { pending.delete(id); reject(new Error(`CDP timeout ${method}`)); }, 30000);
    pending.set(id, { resolveP, reject, timer });
    ws.send(JSON.stringify({ id, method, params, sessionId }));
  });
}
const result = [];
const status = [];
try {
  const port = attach ?? await until(() => readFileSync(join(clone, 'DevToolsActivePort'), 'utf8').trim().split('\n')[0]);
  const version = await (await fetch(`http://127.0.0.1:${port}/json/version`)).json();
  ws = new WebSocket(version.webSocketDebuggerUrl);
  await once(ws, 'open');
  ws.addEventListener('message', evt => {
    const msg = JSON.parse(evt.data); const p = pending.get(msg.id); if (!p) return;
    pending.delete(msg.id); clearTimeout(p.timer); msg.error ? p.reject(new Error(msg.error.message)) : p.resolveP(msg.result);
  });
  const { targetId } = await send('Target.createTarget', { url: 'about:blank' });
  const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true });
  globalThis.__lwTarget = targetId;
  const cmd = (m, p) => send(m, p, sessionId);
  await cmd('Page.enable'); await cmd('Runtime.enable'); await cmd('Page.bringToFront');
  const ua = (await cmd('Browser.getVersion')).userAgent.replace('HeadlessChrome', 'Chrome');
  await cmd('Network.setUserAgentOverride', { userAgent: ua, acceptLanguage: 'en-US,en' });
  async function go(url) {
    await cmd('Page.bringToFront'); await cmd('Page.navigate', { url });
    await until(async () => (await evalJS('document.readyState')) === 'complete', 30000).catch(() => {});
    await delay(2200);
  }
  async function evalJS(expression, awaitPromise = false) {
    const r = await cmd('Runtime.evaluate', { expression, returnByValue: true, awaitPromise });
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || 'page script failed');
    return r.result.value;
  }
  const safe = value => (typeof value === 'string' ? value.replace(/\s+/g, ' ').trim() : '');
  // Preserve paragraph breaks and internal blank lines.
  const tidy = value => (typeof value === 'string' ? value.split('\n').map(l => l.trimEnd()).join('\n').trim() : '');

  const adapters = {
    async instagram(target) {
      await go('https://www.instagram.com/');
      const signedIn = await evalJS(`!document.querySelector('input[name="username"]') && !/accounts\\/login/.test(location.href)`);
      if (!signedIn) return { state: 'login_required' };
      const username = target.account.replace(/^@/, '');
      // Read the rendered profile like a person would; no private JSON endpoints.
      await go(`https://www.instagram.com/${encodeURIComponent(username)}/`);
      const header = await evalJS(`({url: location.href, text: document.body.innerText.slice(0, 900)})`);
      if (/accounts\/login/.test(header.url)) return { state: 'login_required' };
      if (/Sorry, this page isn.t available/i.test(header.text)) return { state: 'not_found' };
      if (/This account is private/i.test(header.text)) return { state: 'private_not_followed' };
      let grid = [];
      for (let i = 0; i < 6 && !grid.length; i++) {
        await delay(1200);
        grid = await evalJS(`Array.from(document.querySelectorAll('a[href*="/p/"],a[href*="/reel/"]')).map(a => ({href:a.getAttribute('href'), pinned: !!a.querySelector('svg[aria-label="Pinned post icon"],svg[aria-label="Pinned"]')}))`);
      }
      if (!grid.length) return { state: await evalJS(`(${IG_POST}).noPostsYet(document.body.innerText)`) ? 'no-posts-yet' : 'no_readable_posts' };
      const limit = Number(args['posts-per-profile'] ?? 9);
      const posts = [];
      for (const item of grid.filter(item => !item.pinned).slice(0, limit)) {
        const code = item.href.split('/').filter(Boolean).at(-1);
        await go(`https://www.instagram.com/p/${encodeURIComponent(code)}/`);
        const post = await evalJS(`(() => {
          const time = document.querySelector('time[datetime]')?.getAttribute('datetime');
          const title = document.querySelector('meta[property="og:title"]')?.content || '';
          const caption = (${IG_POST}).caption(title);
          const tagged = Array.from(new Set(Array.from(document.querySelectorAll('article a[href^="/"]')).map(a => a.getAttribute('href').split('/').filter(Boolean)[0]).filter(x => x && !['p','reel','explore','accounts','direct','stories'].includes(x))));
          return {time, caption, tagged};
        })()`);
        if (!post.time) continue;
        posts.push({ id: code, actor: username, at: new Date(post.time).toISOString(), text: post.caption, url: `https://www.instagram.com/p/${code}/`, tagged: post.tagged.slice(0, 12) });
        await delay(1200 + Math.floor(Math.random() * 1200));
      }
      return { state: 'ok', actor: username, display: header.text.split('\n')[1], posts };
    },
    async tiktok(target) {
      const handle = target.account.replace(/^@/, '').toLowerCase();
      // Public profiles read without signing in; the grid is read like a person would, never the player or private endpoints.
      await go(`https://www.tiktok.com/@${encodeURIComponent(handle)}`);
      const gate = await evalJS(`(() => { const t = document.body.innerText; return /Couldn.t find this account/i.test(t) ? 'not_found' : /This account is private/i.test(t) ? 'private_not_followed' : document.querySelector('#captcha-verify-container, .captcha_verify_container, [class*="captcha"]') || /Drag the slider|Verify to continue/i.test(t) ? 'login_required' : ''; })()`);
      if (gate) return { state: gate };
      await until(() => evalJS(`!!document.querySelector('[data-e2e="user-post-item"] a[href*="/video/"]')`), 15000).catch(() => {});
      const limit = Number(args['posts-per-profile'] ?? 9);
      const seen = new Map();
      for (let i = 0; i < 4 && seen.size < limit; i++) {
        for (const p of await evalJS(`(${TIKTOK_POST}).extract(document)`)) if (!seen.has(p.url)) seen.set(p.url, p);
        if (seen.size < limit) { await cmd('Input.dispatchMouseEvent', { type: 'mouseWheel', x: 600, y: 500, deltaX: 0, deltaY: 1200 }); await delay(1800); }
      }
      const posts = [...seen.values()].filter(p => p.actor === handle).slice(0, limit).map(p => ({ ...p, text: tidy(p.text) }));
      return { state: posts.length ? 'ok' : 'no_readable_posts', actor: handle, posts };
    },
    async linkedin(target) {
      const slug = encodeURIComponent(target.account);
      await go(`https://www.linkedin.com/in/${slug}/recent-activity/all/`);
      if (await evalJS(`/\\/(login|uas\\/login|authwall|checkpoint)/.test(location.pathname) ? 'gate' : ''`)) return { state: 'login_required' };
      await until(() => evalJS(`!!document.querySelector('[role="listitem"]') || /Nothing to see for now/.test(document.body.innerText)`), 15000).catch(() => {});
      // LinkedIn exposes no permalinks for most posts. Keep the post's own share link when it has one; otherwise
      // fall back to the person's activity page plus a content fragment so two posts never share one URL. The fragment
      // hashes id_text (the text as read with any article card) so moving cards out of the text kept every saved id.
      const harvest = (known, budget) => `(async () => {
        const lib = ${LINKEDIN_POST};
        const known = new Set(${JSON.stringify(known)});
        const posts = [];
        let attempts = 0;
        for (const item of document.querySelectorAll('[role="listitem"]')) {
          const post = lib.extract(item);
          if (!post?.text || known.has(post.text.slice(0, 200))) continue;
          known.add(post.text.slice(0, 200));
          if (!post.link && attempts < ${budget}) {
            attempts++;
            const permalink = await lib.copyPostLink(item);
            if (permalink) post.context = {...post.context, permalink};
          }
          posts.push(post);
        }
        return {posts, attempts};
      })()`;
      const expand = `(${LINKEDIN_POST}).expandMore(document)`;
      const seen = new Map(); let idle = 0, budget = 20;
      for (let i = 0; i < Number(args['li-scrolls'] ?? 6) && idle < 2; i++) {
        const before = seen.size;
        if (await evalJS(expand)) await delay(900); // press "… more" so posts and shared posts are read in full
        const batch = await evalJS(harvest([...seen.keys()], budget), true);
        budget -= batch.attempts;
        for (const p of batch.posts) seen.set(p.text.slice(0, 200), p);
        idle = seen.size === before ? idle + 1 : 0;
        await cmd('Input.dispatchMouseEvent', { type: 'mouseWheel', x: 600, y: 500, deltaX: 0, deltaY: 1200 }); await delay(1800);
      }
      const base = `https://www.linkedin.com/in/${slug}/recent-activity/all/`;
      const posts = [...seen.values()].map((p, i) => ({ id: p.link || `${target.account}-${i}`, actor: target.account, age: p.age, text: tidy(p.text),
        context: p.context && { ...p.context, shared: p.context.shared && { ...p.context.shared, text: tidy(p.context.shared.text) } },
        url: p.link || `${base}#lw-${[...(p.id_text ?? p.text).slice(0, 80)].reduce((h, c) => (h * 31 + c.charCodeAt(0)) >>> 0, 7).toString(36)}` }));
      // LinkedIn says so outright when a person has posted nothing; that is a readable, empty profile, not a failure.
      const empty = !posts.length && await evalJS(`/Nothing to see for now/.test(document.body.innerText)`);
      return { state: posts.length || empty ? 'ok' : 'no_readable_posts', actor: target.account, posts };
    },
    async x(target) {
      const handle = target.account.replace(/^@/, '');
      await go(`https://x.com/${encodeURIComponent(handle)}`);
      const gate = await evalJS(`/\\/(login|i\\/flow)/.test(location.pathname) ? 'login_required' : /This account doesn.t exist/i.test(document.body.innerText) ? 'not_found' : /These posts are protected|Account suspended/i.test(document.body.innerText) ? 'private_not_followed' : ''`);
      if (gate) return { state: gate };
      await until(() => evalJS(`!!document.querySelector('article[data-testid="tweet"]')`), 15000).catch(() => {});
      const harvest = `(() => { const lib = ${X_POST}; return Array.from(document.querySelectorAll('article[data-testid="tweet"]')).map(a => lib.extract(a)).filter(Boolean); })()`;
      const seen = new Map(); let idle = 0, budget = 20;
      for (let i = 0; i < Number(args['x-scrolls'] ?? 6) && idle < 2; i++) {
        const before = seen.size;
        for (const p of await evalJS(harvest)) if (!seen.has(p.url)) seen.set(p.url, p);
        idle = seen.size === before ? idle + 1 : 0;
        await cmd('Input.dispatchMouseEvent', { type: 'mouseWheel', x: 600, y: 500, deltaX: 0, deltaY: 1200 }); await delay(1800);
      }
      const posts = [...seen.values()].filter(p => p.text && new RegExp(`^https://x\\.com/${handle}/status/`, 'i').test(p.url))
        .map(p => ({ id: p.url.split('/').pop(), actor: handle.toLowerCase(), at: new Date(p.at).toISOString(), text: tidy(p.text), context: p.context,
          url: p.url }));
      return { state: posts.length ? 'ok' : 'no_readable_posts', actor: handle.toLowerCase(), posts };
    },
    async facebook(target) {
      const url = /^\d+$/.test(target.account) ? `https://www.facebook.com/profile.php?id=${target.account}` : `https://www.facebook.com/${target.account}`;
      await go(url);
      const gate = await evalJS(`(document.querySelector('input[name="pass"]')||/login|checkpoint/.test(location.pathname))?'login_required':'ok'`);
      if (gate !== 'ok') return { state: gate };
      const harvest = `(() => {
        const out = [];
        for (const m of document.querySelectorAll('[data-ad-rendering-role="story_message"]')) {
          let c = m;
          while (c.parentElement && !c.parentElement.matches('[role="main"]') && c.parentElement.querySelectorAll('[data-ad-rendering-role="story_message"]').length === 1) c = c.parentElement;
          const stamp = Array.from(c.querySelectorAll('a[href]')).find(a => /pfbid|\\/posts\\/|\\/videos\\/|\\/reel\\/|story_fbid/.test(a.href) && !/comment_id=/.test(a.href) && a.innerText.trim() && a.innerText.trim().length < 40);
          if (!stamp) continue;
          const lines = m.innerText.split('\\n').map(x => x.trim()).filter(x => x && x !== 'Facebook');
          const people = Array.from(c.querySelectorAll('h2 a, h3 a, h4 a, strong a')).map(a => a.innerText.trim()).filter(Boolean);
          out.push({ link: stamp.href.replace(/[?&]__cft__.*/, '').replace(/[?&]comment_id=.*/, ''), when: stamp.innerText.trim(), text: lines.join(' ').slice(0, 1800), people: Array.from(new Set(people)).slice(0, 8) });
        }
        return out;
      })()`;
      const seen = new Map(); let idle = 0, budget = 20;
      await delay(2500);
      for (let i = 0; i < Number(args['fb-scrolls'] ?? 10) && (i < 4 || idle < 3); i++) {
        const before = seen.size;
        for (const post of await evalJS(harvest)) if (!seen.has(post.link)) seen.set(post.link, post);
        idle = seen.size === before ? idle + 1 : 0;
        await evalJS('window.scrollBy(0, 900)'); await delay(2200);
      }
      for (const post of await evalJS(harvest)) if (!seen.has(post.link)) seen.set(post.link, post);
      if (args.debug) console.error('FBSEEN', seen.size, JSON.stringify([...seen.values()].slice(0, 3)), await evalJS(`document.querySelectorAll('[data-ad-rendering-role="story_message"]').length + ' story_message; ' + location.href + '; vis=' + document.visibilityState`));
      const name = await evalJS(`(document.querySelector('[role="main"] h1')?.innerText || document.title.replace(/^\\(\\d+\\) /, '').replace(/ \\| Facebook$/, '')).trim()`);
      const months = {january:0,february:1,march:2,april:3,may:4,june:5,july:6,august:7,september:8,october:9,november:10,december:11};
      function parseWhen(raw, now = new Date()) {
        const t = raw.toLowerCase().replace(/\s+/g, ' ').trim(); let m;
        if ((m = t.match(/^(\d+)\s*(m|h|d|w|y)$/))) return new Date(now - Number(m[1]) * { m: 60e3, h: 36e5, d: 864e5, w: 6048e5, y: 31536e6 }[m[2]]);
        if (/^(just now|now)$/.test(t)) return now;
        if ((m = t.match(/^yesterday/))) return new Date(now - 864e5);
        if ((m = t.match(/^([a-z]+) (\d{1,2})(?:, (\d{4}))?/)) && months[m[1]] !== undefined) {
          const d = new Date(m[3] ? Number(m[3]) : now.getFullYear(), months[m[1]], Number(m[2]), 12);
          if (!m[3] && d > now) d.setFullYear(d.getFullYear() - 1);
          return d;
        }
        return null;
      }
      const posts = [...seen.values()].map(p => ({ p, when: parseWhen(p.when) })).filter(x => x.when && x.p.text).map(({ p, when }) => ({
        id: p.link.split('/').filter(Boolean).pop(), actor: target.account, at: when.toISOString(), at_precision: /^\d+[mhdwy]$/i.test(p.when) ? 'relative' : 'date',
        text: safe(p.text), url: p.link, tagged: p.people.filter(x => x.toLowerCase() !== name.toLowerCase()), by_other: p.people[0] ? p.people[0].toLowerCase() !== name.toLowerCase() : false,
      }));
      return { state: 'ok', display: name, posts };
    },
  };

  for (const target of targets) {
    const adapter = adapters[target.platform];
    let outcome;
    if (!adapter) outcome = { state: 'unsupported' };
    else {
      try { outcome = await adapter(target); } catch (e) { outcome = { state: 'error', error: e.message.slice(0, 120) }; }
    }
    const row = record(target, outcome);
    result.push(...row.posts);
    status.push(row.status);
    await delay(pace + Math.floor(Math.random() * 1500));
  }
  writeFileSync(outPath, JSON.stringify({ collected_at: new Date().toISOString(), status, posts: result }, null, 2), { mode: 0o600 });
  console.log(JSON.stringify(status.map(({ person, platform, state, posts }) => ({ person, platform, state, posts }))));
} finally {
  try { if (attach && globalThis.__lwTarget) await send('Target.closeTarget', { targetId: globalThis.__lwTarget }); } catch {}
  try { ws?.close(); } catch {}
  proc?.kill();
  await Promise.race([exited, delay(5000)]);
  if (root) rmSync(root, { recursive: true, force: true, maxRetries: 8, retryDelay: 200 });
}
