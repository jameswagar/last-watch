// Exercise a real Matching form submit and compare the next button's viewport position.
import assert from 'node:assert/strict';
import { setTimeout as delay } from 'node:timers/promises';
import { withPage } from './chrome_fixture.mjs';
import { withDashboard } from './dashboard_fixture.mjs';

await withDashboard(async ({origin}) => {
  const current = "document.querySelector('#person-scroll-12 button[value=dismiss_person]')";
  const next = "document.querySelector('#person-scroll-13 button[value=dismiss_person]')";
  await withPage(origin + '/matching?view=unconnected#person-scroll-12', async ev => {
    const y = await ev(`(() => {
      window.scrollBy(0, ${current}.getBoundingClientRect().top - 250);
      return ${current}.getBoundingClientRect().top;
    })()`);
    await ev(`${current}.click()`);
    let actual;
    for (let attempt = 0; attempt < 80; attempt++) {
      try {
        actual = await ev(`location.search.includes('saved=1') && document.readyState === 'complete'
          ? new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve(${next}.getBoundingClientRect().top)))) : null`);
        if (typeof actual === 'number') break;
      } catch {} // Chrome may replace the execution context while navigating.
      await delay(100);
    }
    assert.equal(await ev('location.hash'), '#person-scroll-13');
    assert.equal(await ev(current + ' === null'), true);
    assert.ok(typeof actual === 'number' && Math.abs(y - actual) <= 2, `Button moved from ${y} to ${actual}`);
  });
});
console.log('ok Matching dismissal scroll');
