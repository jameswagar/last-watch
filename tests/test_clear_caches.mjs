// The refresh's last step empties website caches in the Last Watch browser and keeps sign-ins and site data.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createServer } from 'node:http';
import { once } from 'node:events';
import { fileURLToPath } from 'node:url';
import { withPage } from './chrome_fixture.mjs';

const script = fileURLToPath(new URL('../scripts/clear_caches.mjs', import.meta.url));
const server = createServer((req, res) => {
  if (req.url === '/sw.js') { res.writeHead(200, { 'content-type': 'text/javascript' }); return res.end('self.addEventListener("fetch", () => {});'); }
  res.writeHead(200, { 'content-type': 'text/html' }); res.end('<!doctype html><title>fixture</title>');
});
server.listen(0, '127.0.0.1'); await once(server, 'listening');
const site = `http://127.0.0.1:${server.address().port}/`;

try {
  await withPage(site, async (ev, port) => {
    await ev(`navigator.serviceWorker.register('/sw.js').then(() => navigator.serviceWorker.ready).then(() => true)`);
    await ev(`caches.open('feed').then(c => c.put('/big', new Response('x'.repeat(200000)))).then(() => true)`);
    await ev(`(localStorage.setItem('signed-in', 'yes'), document.cookie = 'session=kept', true)`);
    assert.deepEqual(await ev('caches.keys()'), ['feed']);

    const out = execFileSync('node', [script, '--port', port], { encoding: 'utf8' });
    assert.match(out, new RegExp(`website caches cleared: .*127\\.0\\.0\\.1`));

    assert.deepEqual(await ev('caches.keys()'), [], 'the cache is empty');
    assert.equal(await ev(`localStorage.getItem('signed-in')`), 'yes', 'site data stays');
    assert.match(await ev('document.cookie'), /session=kept/, 'cookies stay');
    assert.equal(await ev('navigator.serviceWorker.getRegistrations().then(r => r.length)'), 1, 'the service worker stays registered');
  });
} finally {
  server.close();
}
console.log('clear_caches: website caches emptied, cookies and site data kept');
