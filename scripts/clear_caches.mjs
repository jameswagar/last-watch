#!/usr/bin/env node
// Empty the website caches (Cache Storage) of every site with a service worker in the open Last Watch browser.
// Sites refill them on their next visit. Sign-ins, cookies, site data and history are left alone.
// The browser stays open between runs, so this asks it over the loopback debug port instead of deleting files.
// usage: clear_caches.mjs --port 9333
import { connect } from './cdp.mjs';

const args = process.argv.slice(2);
const port = args[args.indexOf('--port') + 1] || 9333;
const tab = (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find(t => t.type === 'page');
if (!tab) throw new Error(`no open tab in the Last Watch browser on port ${port}`);
const { ws, send } = await connect(tab.webSocketDebuggerUrl);

// Every registered service worker arrives as events after ServiceWorker.enable; wait until they stop coming.
const scopes = new Set();
let last = Date.now();
ws.addEventListener('message', e => {
  const m = JSON.parse(e.data);
  if (m.method === 'ServiceWorker.workerRegistrationUpdated') { m.params.registrations.forEach(r => scopes.add(r.scopeURL)); last = Date.now(); }
});
await send('ServiceWorker.enable');
const begun = Date.now();
while (Date.now() - last < 500 && Date.now() - begun < 5000) await new Promise(r => setTimeout(r, 100));
await send('ServiceWorker.disable');

const origins = [...new Set([...scopes].map(u => URL.canParse(u) ? new URL(u).origin : 'null'))].filter(o => o.startsWith('http')).sort();
const cached = async origin => (await send('Storage.getUsageAndQuota', { origin })).usageBreakdown.find(b => b.storageType === 'cache_storage')?.usage || 0;
let freed = 0;
for (const origin of origins) {
  const before = await cached(origin);
  await send('Storage.clearDataForOrigin', { origin, storageTypes: 'cache_storage' });
  freed += before - await cached(origin);
}
ws.close();
console.log(`website caches cleared: ${Math.round(freed / 1e6)} MB from ${origins.map(o => new URL(o).host).join(', ') || 'no sites'}`);
