// Evaluated inside an x.com page (browser_collector.mjs injects it; tests/test_x_post.mjs exercises it).
// One tweet becomes {at, url, text, context}: `text` is the person's own words; the tweet they quote, the accounts
// they mention, and their photos go in `context`. Reposts and replies are not their own words, so they return null.
({
  extract(article) {
    const mention = /^\/[A-Za-z0-9_]{1,15}$/;
    const quoteCard = [...article.querySelectorAll('div[role="link"]')].find(d => d.querySelector('[data-testid="User-Name"]')) || null;
    const mine = el => !quoteCard || !quoteCard.contains(el);
    const time = [...article.querySelectorAll('time[datetime]')].find(mine);
    const link = time?.closest('a')?.href;
    const social = article.querySelector('[data-testid="socialContext"]')?.innerText || '';
    if (!time || !link || /reposted/i.test(social) || /^Replying to/m.test(article.innerText)) return null;

    // innerText turns X's block-level mention spans into line breaks; read the text nodes instead.
    const read = el => el ? [...el.childNodes].map(n => n.nodeType === 3 ? n.data : n.nodeName === 'IMG' ? n.alt : n.nodeName === 'BR' ? '\n' : read(n)).join('') : '';
    const textEl = [...article.querySelectorAll('[data-testid="tweetText"]')].find(mine);
    const people = new Map();
    for (const a of textEl ? textEl.querySelectorAll('a[href]') : []) {
      const href = a.getAttribute('href');
      if (mention.test(href)) people.set(href.slice(1).toLowerCase(), { name: '@' + href.slice(1), url: 'https://x.com' + href });
    }
    const photos = [...article.querySelectorAll('[data-testid="tweetPhoto"] img')].filter(mine)
      .filter(i => /^https:\/\/pbs\.twimg\.com\/media\//.test(i.src))
      .map(i => ({ alt: /^Image$/i.test(i.alt) ? '' : i.alt, url: i.src.replace(/([?&]name=)\w+/, '$1large'), expires: null }));
    const videos = [...article.querySelectorAll('video')].filter(mine).length;

    let shared = null;
    if (quoteCard) {
      const names = [...quoteCard.querySelectorAll('[data-testid="User-Name"] span')].map(s => s.innerText.trim()).filter(Boolean);
      const handle = names.find(n => /^@\w+$/.test(n)) || '';
      const status = [...quoteCard.querySelectorAll('a[href*="/status/"]')].map(a => a.getAttribute('href').match(/^\/\w+\/status\/\d+/)?.[0]).find(Boolean);
      shared = {
        author: names[0] || '', author_url: handle ? 'https://x.com/' + handle.slice(1) : '', headline: handle,
        age: [...quoteCard.querySelectorAll('[aria-label]')].map(e => e.getAttribute('aria-label')).find(l => /\b(19|20)\d\d\b|^\d+[smhdw]$|^[A-Z][a-z]{2} \d{1,2}/.test(l)) || '',
        text: read(quoteCard.querySelector('[data-testid="tweetText"]')).trim(), url: status ? 'https://x.com' + status : '',
      };
    }
    const context = (shared || people.size || photos.length || videos)
      ? { kind: shared ? 'quote' : null, shared, companies: [], people: [...people.values()], photos: photos.slice(0, 10), videos } : null;
    return { at: time.getAttribute('datetime'), url: link.replace(/[?#].*/, ''), text: read(textEl).trim(), context };
  },
})
