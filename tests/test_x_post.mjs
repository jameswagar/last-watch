// Run the real X post extractor against a synthetic fixture in a fresh headless Chrome.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { withFixture } from './chrome_fixture.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const lib = await readFile(join(here, '../scripts/x_post.js'), 'utf8');

await withFixture(join(here, 'fixtures/x_posts.html'), async ev => {
  const run = id => ev(`(${lib}).extract(document.getElementById('${id}'))`);

  const quote = await run('quote');
  assert.equal(quote.at, '2026-12-01T08:00:00.000Z');
  assert.equal(quote.url, 'https://x.com/adaexample/status/1001');
  assert.equal(quote.text, 'Great talk with @bo_tag#VR today');   // block-level mention spans must not break the sentence
  const c = quote.context;
  assert.equal(c.kind, 'quote');
  assert.deepEqual(c.shared, { author: 'Joe Quoted', author_url: 'https://x.com/joeq', headline: '@joeq', age: 'Feb 5, 2019',
    text: 'The original quoted words.', url: 'https://x.com/joeq/status/9001' });
  assert.deepEqual(c.people, [{ name: '@bo_tag', url: 'https://x.com/bo_tag' }]);   // mentions only: no hashtags, not the author
  assert.equal(c.photos.length, 1);                                                  // the quoted post's photo is not Ada's
  assert.equal(c.photos[0].url, 'https://pbs.twimg.com/media/Mine111?format=jpg&name=large');
  assert.deepEqual(c.companies, []);

  const plain = await run('plain');
  assert.equal(plain.text, 'Just moved to Austin.🎉\nMore soon');   // emoji images read as their emoji, <br> as a line break
  assert.equal(plain.context, null);

  assert.equal(await run('repost'), null);
  assert.equal(await run('reply'), null);
  console.log('X post extractor verified in Chrome: quote, plain, repost, and reply fixtures.');
});
