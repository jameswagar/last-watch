// Dismiss end to end: the real dashboard page and the real Matching listener, in headless Chrome (see dashboard_fixture.mjs).
import assert from 'node:assert/strict';
import { setTimeout as delay } from 'node:timers/promises';
import { withPage } from './chrome_fixture.mjs';
import { withDashboard } from './dashboard_fixture.mjs';

await withDashboard(async ({origin, setListenerDown}) => {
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

    const contact = "document.querySelector('[data-unconnected-person]')";
    await until(`!${contact}.querySelector('[data-dismiss-contact]').disabled`);
    await ev(`${contact}.querySelector('[data-dismiss-contact]').click()`);
    await until(`${contact}.hidden`);
    await ev('location.reload()');
    await until(`document.readyState === 'complete' && ${contact}.hidden`);
    const matching = await ev(`fetch('/matching?view=dismissed').then(r => r.text())`);
    assert.match(matching, /Carol Example.*Restore person/);

    setListenerDown(true);                                                       // never fails quietly
    await ev(`location.reload()`);
    await until(`document.readyState === 'complete' && document.getElementById('queue-notice').textContent !== ''`);
    assert.equal((await state()).notice, 'Dismiss is unavailable: Matching could not be reached. Reload to try again.');
    assert.equal(await ev(`${ada}.querySelector('[data-dismiss]').disabled`), true);
  });
});
console.log('ok dismiss browser');
