// Shared by the in-page extractor tests: open a fixture in a fresh headless Chrome and evaluate expressions in it.
// CHROME_BIN / HERMES_SCRATCH override the macOS default browser and the scratch location.
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { pathToFileURL } from 'node:url';

export async function withFixture(htmlPath, run) {
  return withPage(pathToFileURL(htmlPath).href, run);
}

// Open any URL (e.g. a local test server) the same way; run(ev, port) gets an evaluator that awaits promises and the debug port.
export async function withPage(fixture, run) {
  const root = await mkdtemp(join(process.env.HERMES_SCRATCH || join(homedir(), '.hermes/cache/scratch'), 'lw-fixture-'));
  const chrome = spawn(process.env.CHROME_BIN || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    ['--headless=new', '--no-first-run', '--disable-sync', '--remote-debugging-address=127.0.0.1', '--remote-debugging-port=0', '--user-data-dir=' + root, fixture], { stdio: 'ignore' });
  const exited = once(chrome, 'exit');
  let ws, n = 0;
  const until = async fn => { for (let i = 0; i < 80; i++) { try { const x = await fn(); if (x) return x; } catch {} await delay(125); } throw new Error('timeout'); };
  const cdp = (method, params = {}) => new Promise((res, rej) => {
    const id = ++n; const timer = setTimeout(() => rej(new Error(method + ' timeout')), 8000);
    const on = e => { const r = JSON.parse(e.data); if (r.id !== id) return; clearTimeout(timer); ws.removeEventListener('message', on); r.error ? rej(new Error(r.error.message)) : res(r.result); };
    ws.addEventListener('message', on); ws.send(JSON.stringify({ id, method, params }));
  });
  const ev = async expression => { const r = await cdp('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true }); assert.ok(!r.exceptionDetails, JSON.stringify(r.exceptionDetails)); return r.result.value; };
  try {
    const port = await until(async () => (await readFile(join(root, 'DevToolsActivePort'), 'utf8')).split('\n')[0]);
    const tab = await until(async () => (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find(t => t.url === fixture));
    ws = new WebSocket(tab.webSocketDebuggerUrl); await once(ws, 'open');
    await until(() => ev(`location.href === ${JSON.stringify(fixture)} && document.readyState === 'complete'`));  // not the initial about:blank
    await run(ev, port);
  } finally {
    ws?.close(); chrome.kill(); await exited; await rm(root, { recursive: true, force: true, maxRetries: 5, retryDelay: 150 });
  }
}
