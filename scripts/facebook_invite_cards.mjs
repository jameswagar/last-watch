// Runs inside the signed-in browser. Only collect cards with invitation evidence.
export function readInvites() {
  const main = document.querySelector('main, [role="main"]');
  if (!main) return null;
  const invites = new Map();
  for (const link of document.querySelectorAll('a[href]')) {
    const url = new URL(link.href);
    const id = /^\/events\/([0-9]+)\/?$/.exec(url.pathname)?.[1];
    const title = link.innerText.trim() || link.getAttribute('aria-label')?.trim();
    if (url.origin !== 'https://www.facebook.com' || !id || !title) continue;
    if (!main.contains(link)) {
      const notice = /^(.+?) invited you to (.+?)(?:\s+\d+\s*[smhdw]|[.!])?$/i.exec(title.replace(/\s+/g, ' '));
      if (notice && !invites.has(id)) {
        invites.set(id, {id, title: notice[2], inviter: notice[1] + ' invited you', starts: ''});
      }
      continue;
    }
    for (let card = link.parentElement; card && card !== main; card = card.parentElement) {
      const lines = card.innerText.split('\n').map(line => line.trim()).filter(Boolean);
      if (lines.length > 24 || [...card.querySelectorAll('a[href]')].some(
        a => /^\/events\/(\d+)\/?$/.test(a.pathname) && a.pathname.replace(/\/$/, '') !== '/events/' + id
      )) break;
      const inviter = lines.find(line => /\binvited you\b/i.test(line)) || '';
      const decline = lines.some(line => /^(decline|can't go|can’t go)$/i.test(line));
      if (!inviter && !decline) continue;
      const starts = lines.find(line => /^(mon|tue|wed|thu|fri|sat|sun)[a-z]*[ ,]|^(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d|^(today|tomorrow)\b/i.test(line)) || '';
      const previous = invites.get(id);
      if (!previous || title.length > previous.title.length) invites.set(id, {id, title, inviter, starts});
    }
  }
  if (invites.size || /^(?:no (?:event )?invitations|you (?:have no|don.t have any) (?:event )?invitations)[.!]?$/im.test(main.innerText)) {
    return [...invites.values()];
  }
  return null;
}
