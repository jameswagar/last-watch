// Run the real Instagram feed-post context extractor against a synthetic fixture in a fresh headless Chrome.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { withFixture } from './chrome_fixture.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const lib = await readFile(join(here, '../scripts/instagram_post.js'), 'utf8');

await withFixture(join(here, 'fixtures/instagram_posts.html'), async ev => {
  const run = id => ev(`(${lib}).context(document.getElementById('${id}'))`);
  assert.equal(await ev(`(${lib}).caption('Ada on Instagram: "First\\n\\nSecond 🎉"')`), 'First\n\nSecond 🎉');
  const located = await run('located');
  assert.equal(located.note, 'At Spiegelgracht');
  assert.equal(located.videos, 1);
  assert.deepEqual([located.kind, located.shared, located.people, located.photos, located.companies], [null, null, [], [], []]);
  assert.equal((await run('slugonly')).note, 'At Green Lake Park');   // a location link with no text falls back to its URL slug
  assert.equal(await run('plain'), null);                              // nothing extra means no context
  console.log('Instagram post context verified in Chrome: located, slug-only, and plain fixtures.');
});
