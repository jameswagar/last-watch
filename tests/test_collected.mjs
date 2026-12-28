// What browser_collector.mjs hands to Python for one profile. Python decides the window, so nothing dated is dropped here.
import assert from 'node:assert/strict';
import { record } from '../scripts/collected.mjs';

const target = { person: 'Ada Example', platform: 'x', account: 'ada' };
const old = { id: '1', at: '2019-01-01T00:00:00.000Z', text: 'Long ago', url: 'https://x.com/ada/status/1' };
const undated = { id: '2', age: '3w', text: 'Recent', url: 'https://www.linkedin.com/feed/update/urn:li:share:1' };

const { posts, status } = record(target, { state: 'ok', display: 'Ada', posts: [old, undated] });
assert.deepEqual(posts, [{ ...old, platform: 'x', person: 'Ada Example' }, { ...undated, platform: 'x', person: 'Ada Example' }]);
assert.deepEqual(status, { ...target, state: 'ok', display: 'Ada', posts: 2 });
assert.deepEqual(record(target, { state: 'login_required' }), { posts: [], status: { ...target, state: 'login_required', display: undefined, posts: 0 } });
console.log('ok collected');
