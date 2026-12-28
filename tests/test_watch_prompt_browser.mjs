// "People you message but don't watch" on the main page, end to end: the real dashboard page and listener.
import assert from 'node:assert/strict';
import { readFile, writeFile, rm } from 'node:fs/promises';
import { join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { withPage } from './chrome_fixture.mjs';
import { withDashboard } from './dashboard_fixture.mjs';

await withDashboard(async ({origin, data}) => {
  const decisions = async () => JSON.parse(await readFile(join(data, 'Pilot/watch-decisions.json'), 'utf8').catch(() => '{}'));
  await withPage(origin + '/', async ev => {
    const until = async expr => { for (let i = 0; i < 80; i++) { try { if (await ev(expr)) return; } catch {} await delay(100); } throw new Error('timeout: ' + expr); };
    const shown = () => ev(`[...document.querySelectorAll('[data-watch-candidate]')].filter(r => !r.hidden).map(r => r.dataset.name.slice(-1)).join('')`);
    const press = (who, value) => ev(`document.querySelector('[data-watch-candidate="wanda fixture ${who}"] [data-watch-decision="${value}"]').click()`);
    const notice = () => ev(`document.getElementById('queue-notice').textContent`);
    const ready = `document.readyState === 'complete' && !document.querySelector('[data-watch-decision]').disabled`;
    await until(ready);
    assert.equal(await shown(), 'ABCDE');                                       // five at a time, most recently contacted first
    assert.match(await ev(`document.querySelector('[data-watch-candidate="wanda fixture a"]').innerText`), /Speaking at a meetup/);
    const before = await decisions();
    assert.match(before['wanda-A'], /^later:/);                                  // Not now ended: offered again
    // showing them decides nothing

    await press('a', 'watch');
    await until(`document.getElementById('queue-notice').textContent.startsWith('Watching')`);
    assert.equal(await shown(), 'ABCDEF');
    const watched = `document.querySelector('[data-watch-candidate="wanda fixture a"] details')`;
    assert.equal(await ev(`${watched}?.open`), false);
    await ev(`${watched}.querySelector('summary').click()`);
    assert.equal(await ev(`${watched}.open`), true);
                                        // the next person moves up
    assert.deepEqual(await decisions(), {'wanda-A': 'watch', 'wanda-Z': 'skip'});
    assert.match(await notice(), /^Watching Wanda Fixture A\. Their profiles are read from the next refresh\. Undo$/);

    await press('b', 'skip');
    await until(`document.getElementById('queue-notice').textContent.startsWith('You will not be asked')`);
    assert.deepEqual(await decisions(), {'wanda-A': 'watch', 'wanda-B': 'skip', 'wanda-Z': 'skip'});
    await ev(`document.querySelector('#queue-notice button').click()`);          // a slip is undone in one press
    await until(`document.getElementById('queue-notice').textContent === 'Undone for Wanda Fixture B.'`);
    assert.deepEqual(await decisions(), {'wanda-A': 'watch', 'wanda-Z': 'skip'});
    assert.equal(await shown(), 'ABCDEF');

    await press('c', 'later');
    await until(`document.getElementById('queue-notice').textContent.startsWith('Not now')`);
    assert.match(await notice(), /asked about them again in 10 days/);
    assert.match((await decisions())['wanda-C'], /^later:\d{4}-\d\d-\d\d$/);
    await ev(`location.reload()`);                                               // the page is from the earlier run, the choices are not
    await until(ready);
    await until(`document.querySelector('[data-watch-candidate="wanda fixture a"]').innerText.includes('Watching')`);
    assert.equal(await shown(), 'ABDEFG');
    assert.equal(await ev(`${watched}.open`), false);
    await ev(`${watched}.querySelector('summary').click()`);
    assert.match(await ev(`document.querySelector('[data-watch-candidate="wanda fixture a"]').innerText`), /Speaking at a meetup/);
    assert.equal(await ev(`document.querySelector('[data-watch-candidate="wanda fixture a"] [data-watch-decision]').hidden`), true);

    await writeFile(join(data, 'Pilot/refresh.lock'), '1');                      // a refresh is running: say so, change nothing
    await press('b', 'watch');
    await until(`document.getElementById('queue-notice').textContent.startsWith('A refresh is running')`);
    assert.equal(await shown(), 'ABDEFG');
    await rm(join(data, 'Pilot/refresh.lock'));
  });
});
console.log('ok watch prompt browser');
