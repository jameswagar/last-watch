// The real dashboard page and the real Matching listener (via dismiss_fixture.py), for end-to-end browser tests.
// A small proxy stands in for tailscale serve: one origin, the dashboard at /, the listener at /matching with the owner header.
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));

// run({origin, data, setListenerDown}); refreshCommand(data) gives the listener's --refresh-command as an argv array, or null.
export async function withDashboard(run, refreshCommand = null) {
  const data = await mkdtemp(join(tmpdir(), 'lw-dashboard-'));
  let listener, listenerDown = false;
  const proxy = createServer(async (req, res) => {
    if (!req.url.startsWith('/matching')) {
      res.writeHead(200, {'Content-Type': 'text/html; charset=utf-8'});
      return res.end(await readFile(join(data, 'index.html')));
    }
    if (listenerDown) { res.writeHead(502); return res.end('down'); }
    const chunks = []; for await (const c of req) chunks.push(c);
    const headers = {'Tailscale-User-Login': 'owner'};
    for (const h of ['origin', 'content-type', 'cookie']) if (req.headers[h]) headers[h] = req.headers[h];
    const r = await fetch(`http://127.0.0.1:${listener}${req.url}`, {method: req.method, headers, redirect: 'manual', body: req.method === 'POST' ? Buffer.concat(chunks) : undefined});
    res.writeHead(r.status, {'Content-Type': r.headers.get('content-type') || 'text/plain',
      ...(r.headers.has('location') ? {'Location': r.headers.get('location')} : {}),
      ...(r.headers.has('content-security-policy') ? {'Content-Security-Policy': r.headers.get('content-security-policy')} : {}),
      ...(r.headers.getSetCookie().length ? {'Set-Cookie': r.headers.getSetCookie()} : {})});
    res.end(Buffer.from(await r.arrayBuffer()));
  });
  proxy.listen(0, '127.0.0.1'); await once(proxy, 'listening');
  const origin = `http://127.0.0.1:${proxy.address().port}`;
  const args = [join(here, 'dismiss_fixture.py'), data, origin];
  if (refreshCommand) args.push(shellJoin(refreshCommand(data)));
  const py = spawn('python3', args, {stdio: ['ignore', 'pipe', 'inherit']});
  try {
    listener = Number((await once(py.stdout, 'data'))[0].toString().trim());
    await run({origin, data, setListenerDown: down => { listenerDown = down; }});
  } finally {
    py.kill(); proxy.close(); await rm(data, {recursive: true, force: true});
  }
}

const shellJoin = argv => argv.map(a => `'${a.replaceAll("'", `'\\''`)}'`).join(' ');  // read back with Python's shlex.split
