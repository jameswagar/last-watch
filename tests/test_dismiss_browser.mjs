// Dismiss end to end: the real dashboard page and the real Matching listener (via dismiss_fixture.py), in headless Chrome.
// A small proxy stands in for tailscale serve: one origin, the dashboard at /, the listener at /matching with the owner header.
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { setTimeout as delay } from 'node:timers/promises';
import { withPage } from './chrome_fixture.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const data = await mkdtemp(join(tmpdir(), 'lw-dismiss-'));
let listener, listenerDown = false;
const proxy = createServer(async (req, res) => {
  if (!req.url.startsWith('/matching')) {
    res.writeHead(200, {'Content-Type': 'text/html; charset=utf-8'});
    return res.end(await readFile(join(data, 'index.html')));
  }
  if (listenerDown) { res.writeHead(502); return res.end('down'); }
  const chunks = []; for await (const c of req) chunks.push(c);
  const headers = {'Tailscale-User-Login': 'owner'};
  for (const h of ['origin', 'content-type']) if (req.headers[h]) headers[h] = req.headers[h];
  const r = await fetch(`http://127.0.0.1:${listener}${req.url}`, {method: req.method, headers, body: req.method === 'POST' ? Buffer.concat(chunks) : undefined});
  res.writeHead(r.status, {'Content-Type': r.headers.get('content-type') || 'text/plain'});
  res.end(Buffer.from(await r.arrayBuffer()));
});
proxy.listen(0, '127.0.0.1'); await once(proxy, 'listening');
const origin = `http://127.0.0.1:${proxy.address().port}`;
const py = spawn('python3', [join(here, 'dismiss_fixture.py'), data, origin], {stdio: ['ignore', 'pipe', 'inherit']});
try {
  listener = Number((await once(py.stdout, 'data'))[0].toString().trim());
  await withPage(origin + '/', async ev => {
    const until = async expr => { for (let i = 0; i < 80; i++) { if (await ev(expr)) return; await delay(100); } throw new Error('timeout: ' + expr); };
    const ada = `document.querySelector('article[data-name="Ada Example"]')`;
    const state = () => ev(`({ada: ${ada}.hidden, bo: document.querySelector('article[data-name="Bo Example"]').hidden,
      count: document.getElementById('dismissed-count').textContent, notice: document.getElementById('queue-notice').textContent,
      restore: ${ada}.querySelector('[data-restore]').hidden})`);
    await until(`!${ada}.querySelector('[data-dismiss]').disabled`);          // the listener answered
    assert.deepEqual(await state(), {ada: false, bo: false, count: '0', notice: '', restore: true});

    await ev(`${ada}.querySelector('[data-dismiss]').click()`);
    await until(`${ada}.hidden`);
    assert.deepEqual(await state(), {ada: true, bo: false, count: '1', notice: "Dismissed Ada Example's post. Undo", restore: false});
    await ev(`document.querySelector('[data-undo-dismiss]').click()`);
    await until(`!${ada}.hidden`);
    assert.equal((await state()).count, '0');

    await ev(`${ada}.querySelector('[data-dismiss]').click()`);
    await until(`${ada}.hidden`);
    await ev(`location.reload()`);                                               // the page itself has no record of it
    await until(`document.readyState === 'complete' && !document.querySelector('[data-dismiss]').disabled`);
    assert.deepEqual(await state(), {ada: true, bo: false, count: '1', notice: '', restore: false});

    await ev(`document.getElementById('show-dismissed').click()`);              // find it again
    assert.deepEqual(await state(), {ada: false, bo: true, count: '1', notice: '', restore: false});
    await ev(`${ada}.querySelector('[data-restore]').click()`);
    await until(`${ada}.hidden`);
    assert.equal((await state()).count, '0');
    await ev(`document.getElementById('show-dismissed').click()`);
    assert.deepEqual((({ada, bo}) => ({ada, bo}))(await state()), {ada: false, bo: false});

    listenerDown = true;                                                         // never fails quietly
    await ev(`location.reload()`);
    await until(`document.readyState === 'complete' && document.getElementById('queue-notice').textContent !== ''`);
    assert.equal((await state()).notice, 'Dismiss is unavailable: Matching could not be reached. Reload to try again.');
    assert.equal(await ev(`${ada}.querySelector('[data-dismiss]').disabled`), true);
  });
  console.log('ok dismiss browser');
} finally {
  py.kill(); proxy.close(); await rm(data, {recursive: true, force: true});
}
