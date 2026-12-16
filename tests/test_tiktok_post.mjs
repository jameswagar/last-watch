// Run the real TikTok profile-grid extractor against a synthetic fixture (made-up names, real DOM shape) in headless Chrome.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { withFixture } from './chrome_fixture.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const lib = await readFile(join(here, '../scripts/tiktok_post.js'), 'utf8');

await withFixture(join(here, 'fixtures/tiktok_posts.html'), async ev => {
  const posts = await ev(`(${lib}).extract(document)`);
  assert.deepEqual(posts[0], { id: '7714396918775808000', actor: 'janedoe', at: '2026-12-01T18:00:00.000Z', text: 'Kiln day #pottery', url: 'https://www.tiktok.com/@janedoe/video/7714396918775808000' });
  assert.equal(posts[1].text, 'Glaze tests');
  assert.equal(posts[1].at, '2026-11-20T09:30:00.000Z');
  // Other authors' tiles are returned here; watchlist.browser_sample drops them by actor (test_watchlist_profiles).
  // Skipped: the pinned post, the tile with no link yet, and nothing else is dropped (other authors are filtered in Python).
  assert.deepEqual(posts.map(p => p.actor), ['janedoe', 'janedoe', 'someoneelse']);
  console.log('TikTok profile posts verified in Chrome: dates from IDs, captions, pinned and unrendered tiles skipped.');
});
