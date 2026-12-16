// Run the real discovery extractors against synthetic fixtures in a fresh headless Chrome.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { withFixture } from './chrome_fixture.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const lib = await readFile(join(here, '../scripts/discover_extract.js'), 'utf8');
const fixture = name => join(here, 'fixtures', name + '.html');
const jane = (handle, bio, name = 'Jane Doe') => ({ account: handle.toLowerCase(), handle: '@' + handle.toLowerCase(), display_name: name, bio });

await withFixture(fixture('search_tiktok'), async ev => {
  assert.deepEqual(await ev(`(${lib}).search('tiktok')`), [jane('janedoe', 'Potter'),
    { account: 'jane_doe.fan', handle: '@jane_doe.fan', display_name: 'Jane Doe fan page', bio: '' }]);
  assert.equal(await ev(`(${lib}).blocked()`), 'ok');
  // TikTok's own search error page is a refusal, not an empty result
  assert.equal(await ev(`(() => { document.body.innerHTML = '<h2 data-e2e="search-error-title">Something went wrong</h2>'; return (${lib}).blocked(); })()`), 'rate_limited');
  assert.equal(await ev(`(${lib}).blocked()`), 'rate_limited');
  assert.equal(await ev(`(() => { document.body.innerHTML = '<div id="captcha-verify-container"></div>'; return (${lib}).blocked(); })()`), 'challenge');
  assert.equal(await ev(`(() => { document.body.innerHTML = '<div data-e2e="login-modal"></div>'; return (${lib}).blocked(); })()`), 'login_required');
});
await withFixture(fixture('profile_tiktok'), async ev => {
  assert.deepEqual(await ev(`(${lib}).profile('tiktok', 'JaneDoe')`), jane('janedoe', 'Potter'));
  // when the title is the handle and the subtitle the nickname, the nickname is the display name
  assert.equal((await ev(`(() => { document.querySelector('[data-e2e=user-title]').textContent = 'janedoe'; document.querySelector('[data-e2e=user-subtitle]').textContent = 'Jane Doe'; return (${lib}).profile('tiktok', 'janedoe'); })()`)).display_name, 'Jane Doe');
  assert.equal(await ev(`(() => { document.body.innerHTML = '<div data-e2e="user-page"></div>'; return (${lib}).profile('tiktok', 'ghost'); })()`), null);
});
await withFixture(fixture('search_x'), async ev => {
  // the third cell is a loading skeleton: no handle, so no row
  assert.deepEqual(await ev(`(${lib}).search('x')`), [jane('janedoe', 'Potter in Austin'), jane('bo_ex', '', 'Bo Example')]);
  // cells that never fill in are a refusal, not "no results"
  assert.equal(await ev(`(() => { document.body.innerHTML = '<main><div data-testid="UserCell"></div><div data-testid="UserCell"></div></main>'; return (${lib}).blocked(); })()`), 'rate_limited');
  assert.equal(await ev(`(() => { document.body.innerHTML = '<input type="password">'; return (${lib}).blocked(); })()`), 'login_required');
});
await withFixture(fixture('profile_x'), async ev => {
  assert.deepEqual(await ev(`(${lib}).profile('x')`), jane('janedoe', 'Potter in Austin'));
  assert.equal(await ev(`(${lib}).blocked()`), 'ok');
  assert.equal(await ev(`(() => { document.body.innerHTML = '<main><div>This account doesn’t exist</div></main>'; return (${lib}).profile('x'); })()`), null);
});
await withFixture(fixture('search_instagram'), async ev => {
  // only the Search panel's rows: not the nav's Profile link, a hashtag, the footer, or the sidebar's suggested account
  assert.deepEqual(await ev(`(${lib}).search('instagram')`), [jane('janedoe', ''), jane('jane.doe.studio', '', 'Jane Doe Studio')]);
  assert.equal(await ev(`(() => { document.body.innerHTML = '<a href="#" role="link"><div><span>Search</span></div></a><input aria-label="Search input" type="text">'; return (${lib}).openSearch(); })()`), true);
  assert.equal(await ev(`(${lib}).focusSearch()`), true);
  assert.equal(await ev(`document.activeElement.getAttribute('aria-label')`), 'Search input');
});
await withFixture(fixture('profile_instagram'), async ev => {
  assert.deepEqual(await ev(`(${lib}).profile('instagram')`), jane('janedoe', 'Potter in Austin Austin, Texas'));
  assert.equal(await ev(`(() => { document.body.innerHTML = '<main><span>Sorry, this page isn\\'t available.</span></main>'; return (${lib}).profile('instagram'); })()`), null);
  assert.equal(await ev(`(() => { document.body.innerHTML = '<form><input type="password"></form>'; return (${lib}).blocked(); })()`), 'login_required');
});
await withFixture(fixture('search_youtube'), async ev => {
  // the channel without an @handle (shows a subscriber count instead) cannot be an account
  assert.deepEqual(await ev(`(${lib}).search('youtube')`), [jane('janedoe', 'Potter and teacher')]);
  assert.equal(await ev(`(${lib}).blocked()`), 'ok');   // YouTube search needs no sign-in, so its "Subscribe" login link is not a wall
});
await withFixture(fixture('profile_youtube'), async ev => {
  assert.deepEqual(await ev(`(${lib}).profile('youtube')`), jane('janedoe', 'Potter and teacher'));
  assert.equal(await ev(`(() => { document.body.innerHTML = ''; return (${lib}).profile('youtube'); })()`), null);
});
console.log('Discovery extractors verified in Chrome: tiktok, x, instagram and youtube search and profile fixtures, and block detection.');
