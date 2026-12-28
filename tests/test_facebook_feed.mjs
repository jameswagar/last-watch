// Run the real Facebook reader against a synthetic profile in a fresh headless Chrome.
import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { promisify } from 'node:util';
import { withPage } from './chrome_fixture.mjs';

const here = dirname(fileURLToPath(import.meta.url));
// The reader looks for an open tab whose address mentions facebook.com.
const page = pathToFileURL(join(here, 'fixtures/facebook_profile.html')).href + '?facebook.com';
const tmp = await mkdtemp(join(tmpdir(), 'lw-facebook-'));

try {
  await withPage(page, async (_ev, port) => {
    const read = async url => {
      const out = join(tmp, 'feed.json');
      await promisify(execFile)('node', [join(here, '../scripts/facebook_feed.mjs'), '--port', port, '--url', url, '--scrolls', '1', '--out', out]);
      return JSON.parse(await readFile(out, 'utf8'));
    };
    const { posts, state } = await read(page);
    // Every post loaded on the page is read whole with its own link, not only those that happened to be on screen.
    assert.deepEqual(posts.map(p => [p.link, p.text.replace(/\s+/g, ' ')]),
      [1, 2, 3, 4].map(n => [`https://www.facebook.com/ada/posts/${n}`, `Post ${n} begins and ends`]));
    assert.equal(state, 'ok');

    const gone = await read(page + '&gone');
    assert.deepEqual([gone.state, gone.posts], ['profile-unavailable', []]);
  });
  console.log('Facebook reader verified in Chrome: off-screen posts, See more, unloaded posts and an unavailable profile.');
} finally {
  await rm(tmp, { recursive: true, force: true });
}
