import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { readInvites } from '../scripts/facebook_invite_cards.mjs';
import { withFixture } from './chrome_fixture.mjs';

await withFixture(fileURLToPath(new URL('fixtures/facebook_profile.html', import.meta.url)), async ev => {
  const render = async markup => {
    await ev(`document.body.innerHTML = ${JSON.stringify(markup)}`);
    return ev(`(${readInvites.toString()})()`);
  };
  assert.deepEqual(await render(`<main>
    <article><p>Fri, January 8 at 7 PM</p><a href="https://www.facebook.com/events/123/?ref=invite">Winter concert</a><p>Ada invited you</p></article>
    <article><a href="https://www.facebook.com/events/456/">Suggested concert</a></article>
  </main>`), [{id: '123', title: 'Winter concert', inviter: 'Ada invited you', starts: 'Fri, January 8 at 7 PM'}]);
  assert.deepEqual(await render('<aside><a href="https://www.facebook.com/events/123/">Ada invited you to Winter concert 2h</a></aside><main></main>'),
                   [{id: '123', title: 'Winter concert', inviter: 'Ada invited you', starts: ''}]);
  assert.deepEqual(await render('<main>No invitations</main>'), []);
  assert.equal(await render('<main>Please sign in</main>'), null);
});
console.log('ok Facebook invitation cards');
