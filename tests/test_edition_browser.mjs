// The edition picked last (Classic or Newspaper) is the one the plain dashboard address opens next time.
import assert from 'node:assert/strict';
import { setTimeout as delay } from 'node:timers/promises';
import { withPage } from './chrome_fixture.mjs';
import { withDashboard } from './dashboard_fixture.mjs';

const waitFor = async (ev, expr) => {
  for (let i = 0; i < 80; i++) { try { if (await ev(expr)) return; } catch {} await delay(100); }  // a navigation can drop a call
  throw new Error('timeout: ' + expr);
};
const shown = ev => ev(`({paper: document.body.classList.contains('paper-edition'),
  current: document.querySelector('.edition-nav [aria-current=page]').dataset.edition})`);
const open = async (ev, url) => {
  await ev(`window.old = true; location.href = ${JSON.stringify(url)}`).catch(() => {});
  await waitFor(ev, `!window.old && document.readyState === 'complete'`);
};

await withDashboard(async ({origin}) => {
  await withPage(origin + '/', async ev => {
    assert.deepEqual(await shown(ev), {paper: false, current: 'classic'}, 'Classic until something else is picked');

    await ev(`window.old = true; document.querySelector('[data-edition=paper]').click()`);
    await waitFor(ev, `!window.old && document.readyState === 'complete'`);
    assert.deepEqual(await shown(ev), {paper: true, current: 'paper'});
    await open(ev, origin + '/');
    assert.deepEqual(await shown(ev), {paper: true, current: 'paper'}, 'Newspaper sticks');

    await ev(`window.old = true; document.querySelector('[data-edition=classic]').click()`);
    await waitFor(ev, `!window.old && document.readyState === 'complete'`);
    assert.deepEqual(await shown(ev), {paper: false, current: 'classic'});
    await open(ev, origin + '/');
    assert.deepEqual(await shown(ev), {paper: false, current: 'classic'}, 'Classic sticks');
  });
});
console.log('ok edition browser');
