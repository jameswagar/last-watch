// A wheel event Chrome never acknowledges (occluded or busy window) falls back to a script scroll (review #7).
import assert from 'node:assert/strict';
import { makeScroller } from '../scripts/cdp_scroll.mjs';

const calls = [];
const hang = () => new Promise(() => {});
const scroll = makeScroller(method => { calls.push(method); return hang(); }, async js => { calls.push(js); }, { wheelTimeoutMs: 50 });
const started = Date.now();
assert.equal(await scroll({ x: 10, y: 20 }, 700), 'script');
assert.ok(Date.now() - started < 1000);
assert.equal(await scroll({ x: 10, y: 20 }, 700), 'script');
assert.equal(calls.filter(c => c === 'Input.dispatchMouseEvent').length, 1, 'stops trying the wheel after one hang');
assert.match(calls.at(-1), /scrollBy\(0, 700\)/);

const ok = makeScroller(async () => ({}), async () => assert.fail('no script scroll when the wheel works'), { wheelTimeoutMs: 50 });
assert.equal(await ok({ x: 1, y: 1 }, 700), 'wheel');
console.log('cdp_scroll: wheel timeout falls back to a script scroll');
