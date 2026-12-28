// Refresh now end to end: the real dashboard page and listener (see dashboard_fixture.mjs) start fake_refresh.py.
import assert from 'node:assert/strict';
import { writeFile } from 'node:fs/promises';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { setTimeout as delay } from 'node:timers/promises';
import { withPage } from './chrome_fixture.mjs';
import { withDashboard } from './dashboard_fixture.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const box = `document.getElementById('refresh-now')`;
const state = ev => ev(`({button: !${box}.querySelector('button').hidden, text: ${box}.querySelector('[role=status]').textContent})`);
const waitFor = async (ev, expr, seconds) => {
  for (let i = 0; i < seconds * 10; i++) { try { if (await ev(expr)) return; } catch {} await delay(100); }  // a reload can drop a call
  throw new Error('timeout: ' + expr);
};

await withDashboard(async ({origin, data, setListenerDown}) => {
  await withPage(origin + '/', async ev => {
    await waitFor(ev, `!${box}.querySelector('button').hidden`, 8);              // the listener answered: it is set up
    assert.deepEqual(await state(ev), {button: true, text: ''});

    await writeFile(join(data, 'outcome'), 'ok');                                // a clean run reloads the page
    await ev(`window.beforeRefresh = true; ${box}.querySelector('button').click()`);
    await waitFor(ev, `${box}.querySelector('[role=status]').textContent.startsWith('Refreshing')`, 4);
    const running = await state(ev);
    assert.equal(running.button, false);
    assert.match(running.text, /^Refreshing… started \d{1,2}:\d{2}( [AP]M)?$/);  // no report yet, so no usual length
    await waitFor(ev, `document.readyState === 'complete' && !window.beforeRefresh && !${box}.querySelector('button').hidden`, 25);
    assert.deepEqual(await state(ev), {button: true, text: ''});

    await writeFile(join(data, 'outcome'), 'fail');                              // a failed run says so and keeps the page
    await ev(`window.beforeRefresh = true; ${box}.querySelector('button').click()`);
    await waitFor(ev, `${box}.querySelector('[role=status]').textContent.includes('usually about 1 minute')`, 4);
    await waitFor(ev, `${box}.querySelector('[role=status]').textContent.includes('problems')`, 25);
    assert.equal(await ev(`window.beforeRefresh`), true);
    assert.deepEqual(await state(ev), {button: true,
      text: 'The refresh finished with problems (failed: pilot). This page still shows the previous run.'});

    await writeFile(join(data, 'outcome'), 'unread');                            // the page was rebuilt, but a source could not be read
    await ev(`${box}.querySelector('button').click()`);
    await waitFor(ev, `${box}.querySelector('[role=status]').textContent.includes('could not read')`, 25);
    assert.deepEqual(await state(ev), {button: true,
      text: 'The refresh finished with problems (could not read: Facebook (no posts)). Reload to see the new page.'});

    setListenerDown(true);                                                       // never a dead button
    await ev(`location.reload()`);
    await waitFor(ev, `document.readyState === 'complete' && ${box}.querySelector('[role=status]').textContent !== ''`, 8);
    assert.deepEqual(await state(ev), {button: false, text: 'Refresh now is unavailable: Matching could not be reached.'});
  });
}, data => ['python3', join(here, 'fake_refresh.py'), data]);

await withDashboard(async ({origin}) => {                                       // not set up: nothing to press
  await withPage(origin + '/', async ev => {
    await waitFor(ev, `!document.querySelector('[data-dismiss]').disabled`, 8);  // the page has heard from the listener
    await delay(300);
    assert.deepEqual(await state(ev), {button: false, text: ''});
  });
});
console.log('ok refresh browser');
