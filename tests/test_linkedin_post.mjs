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

  assert.equal(await ev(`(async () => {
    const item = document.getElementById('plain');
    const button = document.createElement('button');
    button.setAttribute('aria-label', 'Open control menu for post by Ada');
    button.onclick = () => {
      const option = document.createElement('div');
      option.role = 'menuitem';
      option.innerText = 'Copy link to post';
      option.onclick = () => { navigator.clipboard.writeText('https://lnkd.in/p/example'); option.remove(); };
      item.append(option);
    };
    item.append(button);
    return await (${lib}).copyPostLink(item);
  })()`), 'https://lnkd.in/p/example');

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

  // An article preview becomes a card: its title (read once, though LinkedIn also writes it for screen readers),
  // site and real address leave the post's text, which keeps the person's own words and their inline link.
  const article = await run('article');
  assert.equal(article.text, 'Worth a read. https://lnkd.in/gAbC');
  assert.deepEqual(article.context.article, { title: 'Example Fund raises $10M', site: 'example.com', url: 'https://example.com/news/story?utm_source=linkedin' });
  assert.equal(article.context.kind, null);
  assert.deepEqual(article.context.photos, []);                    // the card's small picture is not a photo
  // The fallback id is still built from the text as it read with the card, so saved posts keep their ids.
  assert.equal(article.id_text, 'Worth a read. https://lnkd.in/gAbC\n\nExample Fund raises $10M\n\nexample.com');
  assert.equal(await ev(`[...document.querySelectorAll('#article *')].filter(e => e.style.display).length`), 0);  // page left as it was

  // With no words of its own the post is kept, its text is the title, and a non-https address gets no link.
  const only = await run('article-only');
  assert.equal(only.text, 'Annual report');
  assert.deepEqual(only.context.article, { title: 'Annual report', site: 'example.org', url: '' });
  assert.equal(only.id_text, 'Annual report\n\nexample.org');

  for (const id of ['plain', 'photo', 'reshare']) {                 // posts without a card: id text is the text
    const p = await run(id);
    assert.equal(p.id_text, p.text);
    assert.equal(p.context?.article ?? null, null);
  }
  console.log('LinkedIn post extractor verified in Chrome: reshare, plain, photo, repost, article, and article-only fixtures.');
});
