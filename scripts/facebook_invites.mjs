// Read the invitations page in a temporary tab using the dedicated browser's existing session.
import { connect } from './cdp.mjs';
import { readInvites } from './facebook_invite_cards.mjs';
import { setTimeout as delay } from 'node:timers/promises';

const endpoint = 'http://127.0.0.1:' + Number(process.argv[2] || 9333);
const page = 'https://www.facebook.com/events/invites/';
const response = await fetch(endpoint + '/json/new?' + encodeURIComponent(page), {method: 'PUT'});
if (!response.ok) throw new Error('Could not open Facebook invitations');
const tab = await response.json();
let session;
try {
  session = await connect(tab.webSocketDebuggerUrl);
  const rows = new Map();
  let recognized = false;
  for (let round = 0; round < 8; round++) {
    await delay(1500);
    const batch = await session.ev(`location.pathname.startsWith('/events/invites') ? (${readInvites.toString()})() : null`);
    if (batch === null) continue;
    recognized = true;
    const before = rows.size;
    for (const item of batch) rows.set(item.id, item);
    if (rows.size === before) break;
    await session.ev('window.scrollBy(0, innerHeight * 0.8)');
  }
  if (!recognized) throw new Error('Facebook invitations page could not be read');
  console.log(JSON.stringify([...rows.values()]));
} finally {
  session?.ws.close();
  await fetch(endpoint + '/json/close/' + encodeURIComponent(tab.id)).catch(() => {});
}
