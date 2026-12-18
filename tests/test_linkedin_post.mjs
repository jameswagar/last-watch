// Run the real LinkedIn post extractor against a synthetic fixture in a fresh headless Chrome.
// usage: node tests/test_linkedin_post.mjs
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { dirname, join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import { withFixture } from './chrome_fixture.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const lib = await readFile(join(here, '../scripts/linkedin_post.js'), 'utf8');

await withFixture(join(here, 'fixtures/linkedin_posts.html'), async ev => {
  const run = id => ev(`(${lib}).extract(document.getElementById('${id}'))`);

  // "… more" is expanded in place, and only inside post list items.
  assert.equal(await ev(`(${lib}).expandMore(document)`), 1);
  await delay(100);
  assert.equal(await ev(`(${lib}).expandMore(document)`), 0);

  const reshare = await run('reshare');
  assert.match(reshare.text, /^The whole Acme team is delivering\./);
  assert.match(reshare.text, /And here is the rest of the commentary\.$/);
  assert.doesNotMatch(reshare.text, /Excellent week|CEO at Acme|Joe Shared •/);
  assert.equal(reshare.age, '3w');
  assert.equal(reshare.link, '');
  const c = reshare.context;
  assert.equal(c.kind, 'reshare');
  assert.deepEqual(c.shared, { author: 'Joe Shared', author_url: 'https://www.linkedin.com/in/joe-shared', headline: 'CEO at Acme', age: '3w',
    text: 'Excellent week in New York. Board met with Capital Fund and Bo Tag.', url: 'https://www.linkedin.com/feed/update/urn:li:share:111' });
  assert.deepEqual(c.companies.map(x => x.name).sort(), ['Acme', 'Capital Fund']);
  assert.deepEqual(c.people.map(x => x.name), ['Bo Tag']);          // not the post's owner, not the shared author, deduped
  assert.equal(c.photos.length, 1);
  assert.equal(c.photos[0].alt, '');
  assert.equal(c.photos[0].expires, '2026-12-31T00:00:00.000Z');
  assert.ok(c.photos[0].url.startsWith('https://media.licdn.com/'));

  await ev(`document.querySelector('#plain > div > div:nth-child(3) > span').replaceChildren('First paragraph.', document.createElement('br'), document.createElement('br'), 'Second paragraph.')`);
  assert.equal((await run('plain')).text, 'First paragraph.\n\nSecond paragraph.');
  await ev(`document.querySelector('#plain > div > div:nth-child(3) > span').textContent = 'We moved offices this week!'`);
  const plain = await run('plain');
  assert.equal(plain.text, 'We moved offices this week!');
  assert.equal(plain.context, null);                               // nothing extra means no context, not an empty shell

  const photo = await run('photo');
  assert.equal(photo.text, 'Great day at Acme');
  assert.equal(photo.context.kind, null);
  assert.deepEqual(photo.context.companies.map(x => x.name), ['Acme']);
  assert.equal(photo.context.photos[0].alt, 'Team at the offsite');
  assert.equal(photo.context.shared, null);

  assert.equal(await run('repost'), null);                          // someone else's words are not collected

  // An article title LinkedIn also writes for screen readers is read once, and the page is left as it was.
  assert.equal((await run('article')).text, 'Worth a read.\n\nExample Fund raises $10M\n\nexample.com');
  assert.equal(await ev(`document.querySelector('#article .sr').style.display`), '');
  console.log('LinkedIn post extractor verified in Chrome: reshare, plain, photo, repost, and article fixtures.');
});
