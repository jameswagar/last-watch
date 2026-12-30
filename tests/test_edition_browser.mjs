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
    assert.match(await ev('document.cookie'), /lw-edition=classic/, 'the choice lives in a cookie Matching can read');

    // A choice saved before the cookie existed (browser storage only) still opens, and moves into the cookie.
    await ev(`document.cookie = 'lw-edition=; Max-Age=0; Path=/'; localStorage.setItem('last-watch-edition-v1', 'paper')`);
    await open(ev, origin + '/');
    assert.deepEqual(await shown(ev), {paper: true, current: 'paper'}, 'the stored choice survives the move');
    assert.match(await ev('document.cookie'), /lw-edition=paper/);

    // A+ and A- change the text size in place, stop at the ends, and are remembered.
    const size = () => ev(`({cls: document.documentElement.className, cookie: (document.cookie.match(/lw-text=(\\d)/) || [])[1] || null,
      search: location.search, minus: document.querySelector('[data-text="-"]').getAttribute('aria-disabled'),
      plus: document.querySelector('[data-text="+"]').getAttribute('aria-disabled')})`);
    assert.deepEqual(await size(), {cls: 'text-1', cookie: null, search: '', minus: 'true', plus: null});
    for (let i = 0; i < 4; i++) await ev(`document.querySelector('[data-text="+"]').click()`);
    assert.deepEqual(await size(), {cls: 'text-4', cookie: '4', search: '', minus: null, plus: 'true'}, 'stops at the largest size');
    await ev(`document.querySelector('[data-text="-"]').click()`);
    await open(ev, origin + '/');
    assert.deepEqual(await size(), {cls: 'text-3', cookie: '3', search: '', minus: null, plus: null}, 'the size sticks');

    // Matching wears the look picked on the feed, and a choice made on Matching carries back to the feed.
    const matching = () => ev(`({paper: document.body.classList.contains('paper-edition'), cls: document.documentElement.className,
      current: document.querySelector('.edition-nav [aria-current=page]').dataset.edition, heading: document.querySelector('h1').textContent})`);
    await open(ev, origin + '/matching?view=names');
    assert.deepEqual(await matching(), {paper: true, cls: 'text-3', current: 'paper', heading: 'Matching'});
    const nestedCard = await ev(`(() => {
      const section = document.createElement('section');
      section.innerHTML = '<article>Suggested profile</article>';
      document.querySelector('main').append(section);
      const style = getComputedStyle(section.firstElementChild);
      return {border: style.borderTopWidth, padded: parseFloat(style.paddingLeft) > 0};
    })()`);
    assert.deepEqual(nestedCard, {border: '1px', padded: true});
    await ev(`window.old = true; document.querySelector('[data-edition=classic]').click()`);
    await waitFor(ev, `!window.old && document.readyState === 'complete'`);
    assert.deepEqual(await matching(), {paper: false, cls: 'text-3', current: 'classic', heading: 'Matching'});
    assert.match(await ev('location.search'), /view=names/, 'the switch returns to the same Matching view');
    await open(ev, origin + '/');
    assert.deepEqual(await shown(ev), {paper: false, current: 'classic'}, 'the feed follows the choice made on Matching');
  });
});
console.log('ok edition browser');
