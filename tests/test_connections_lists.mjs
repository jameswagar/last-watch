// Run the real Instagram / TikTok following-list extractors against synthetic fixtures in a fresh headless Chrome.
import assert from 'node:assert/strict';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { withFixture } from './chrome_fixture.mjs';
import { EXTRACT, SELF, EXPECTED, SCROLLER, GATE, OPEN_LIST, emptyRead } from '../scripts/connections_collector.mjs';

const here = dirname(fileURLToPath(import.meta.url));
await withFixture(join(here, 'fixtures/instagram_following.html'), async ev => {
  assert.deepEqual(await ev(EXTRACT.instagram), [['Jane Doe', 'janedoe'], ['Sam Lee', 'sam.lee'], ['noname_shop', 'noname_shop']]);
  assert.equal(await ev(SELF.instagram), 'ownerhandle');
  assert.equal(await ev(EXPECTED.instagram), 3);
  assert.equal(await ev(`(() => { window.opened = 0; document.querySelector('header a').addEventListener('click', e => { e.preventDefault(); window.opened++; }); ${OPEN_LIST.instagram}; return window.opened; })()`), 1);
  assert.equal(await ev(`(${SCROLLER.instagram}).id`), 'scroller');
});
await withFixture(join(here, 'fixtures/instagram_signed_out.html'), async ev => {
  assert.equal(await ev(GATE), 'login_required');   // a login prompt that is itself a dialog is not a session
});
await withFixture(join(here, 'fixtures/instagram_following.html'), async ev => assert.equal(await ev(GATE), 'ok'));
await withFixture(join(here, 'fixtures/tiktok_following.html'), async ev => {
  assert.deepEqual(await ev(EXTRACT.tiktok), [['Jane Doe', 'janedoe'], ['johnq_99', 'johnq_99']]);   // row without display name falls back to handle
  assert.equal(await ev(SELF.tiktok), 'ownerhandle');
  assert.equal(await ev(EXPECTED.tiktok), 1200);
  assert.equal(await ev(`(${SCROLLER.tiktok}).id`), 'scroller');
});
assert.equal(emptyRead([], null), true);
assert.equal(emptyRead([], 5), true);
assert.equal(emptyRead([], 0), false);   // the profile itself shows 0
assert.equal(emptyRead([['a b', 'ab']], null), false);
console.log('Instagram and TikTok following extractors verified in Chrome.');
