// Dismiss all and Snooze from a person's header, end to end: the real dashboard page and listener (see dashboard_fixture.mjs).
import assert from 'node:assert/strict';
import { setTimeout as delay } from 'node:timers/promises';
import { withPage } from './chrome_fixture.mjs';
import { withDashboard } from './dashboard_fixture.mjs';

const ada = `document.querySelector('[data-person-name="Ada Example"]')`;
const bo = `document.querySelector('[data-person-name="Bo Example"]')`;

await withDashboard(async ({origin, setListenerDown}) => {
  await withPage(origin + '/', async ev => {
    const until = async expr => { for (let i = 0; i < 80; i++) { try { if (await ev(expr)) return; } catch {} await delay(100); } throw new Error('timeout: ' + expr); };
    const state = () => ev(`({ada: ${ada}.hidden, bo: ${bo}.hidden,
      adaCards: [...${ada}.querySelectorAll('article')].filter(a => !a.hidden).length,
      dismissed: document.getElementById('dismissed-count').textContent, snoozed: document.getElementById('snoozed-count').textContent,
      notice: document.getElementById('queue-notice').textContent})`);
    const ready = `document.readyState === 'complete' && !${ada}.querySelector('[data-dismiss-all]').disabled && !${ada}.querySelector('[data-snooze-days]').disabled`;
    await until(ready);
    assert.deepEqual(await state(), {ada: false, bo: false, adaCards: 2, dismissed: '0', snoozed: '0', notice: ''});

    // Dismiss all: both of Ada's posts in one go; one Undo brings both back.
    await ev(`${ada}.querySelector('[data-dismiss-all]').click()`);
    await until(`${ada}.hidden`);
    assert.deepEqual(await state(), {ada: true, bo: false, adaCards: 0, dismissed: '2', snoozed: '0', notice: "Dismissed 2 of Ada Example's posts. Undo"});
    await ev(`document.querySelector('#queue-notice button').click()`);
    await until(`!${ada}.hidden`);
    assert.equal((await state()).dismissed, '0');

    // Snooze: Ada leaves the page, on every reload, until unsnoozed.
    await ev(`${ada}.querySelector('[data-snooze-days="14"]').click()`);
    await until(`${ada}.hidden`);
    const s = await state();
    assert.equal(s.snoozed, '1');
    assert.match(s.notice, /^Snoozed Ada Example until [A-Z][a-z]{2} \d{1,2}\. Undo$/);
    await ev(`location.reload()`);
    await until(ready);
    assert.deepEqual(await state(), {ada: true, bo: false, adaCards: 0, dismissed: '0', snoozed: '1', notice: ''});

    await ev(`document.getElementById('show-snoozed').click()`);                // find them again
    assert.deepEqual((({ada, bo}) => ({ada, bo}))(await state()), {ada: false, bo: true});
    assert.match(await ev(`${ada}.querySelector('[data-snoozed-note]').textContent`), /^Snoozed until [A-Z][a-z]{2} \d{1,2}$/);
    assert.equal(await ev(`${ada}.querySelector('[data-snooze-menu]').hidden`), true);
    await ev(`${ada}.querySelector('[data-unsnooze]').click()`);
    await until(`${ada}.hidden`);                                                // no longer among the snoozed
    assert.deepEqual(await state(), {ada: true, bo: true, adaCards: 0, dismissed: '0', snoozed: '0', notice: 'Unsnoozed Ada Example.'});
    await ev(`document.getElementById('show-snoozed').click()`);
    assert.deepEqual((({ada, bo}) => ({ada, bo}))(await state()), {ada: false, bo: false});

    // Snooze, then Undo from the notice.
    await ev(`${ada}.querySelector('[data-snooze-days="7"]').click()`);
    await until(`${ada}.hidden`);
    await ev(`document.querySelector('#queue-notice button').click()`);
    await until(`!${ada}.hidden`);
    assert.equal((await state()).snoozed, '0');

    // A snooze that has ended no longer hides anyone, even before the next run.
    await ev(`${ada}.dataset.snoozedUntil = new Date(Date.now() - 1000).toISOString(); document.getElementById('show-handled').click(); document.getElementById('show-handled').click()`);
    assert.deepEqual((({ada, snoozed}) => ({ada, snoozed}))(await state()), {ada: false, snoozed: '0'});

    setListenerDown(true);                                                       // never fails quietly
    await ev(`location.reload()`);
    await until(`document.readyState === 'complete' && document.getElementById('queue-notice').textContent !== ''`);
    assert.equal(await ev(`${ada}.querySelector('[data-snooze-days]').disabled && ${ada}.querySelector('[data-dismiss-all]').disabled`), true);
  });
});
console.log('ok person actions browser');
