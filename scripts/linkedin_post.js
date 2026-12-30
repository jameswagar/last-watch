// Evaluated inside a LinkedIn page (browser_collector.mjs injects it; tests/test_linkedin_post.mjs exercises it).
// Pure read of what the page already shows. `expandMore` only presses "… more", which expands text in place.
// One post becomes {age, text, link, context}: `text` is the person's own words; the shared post, tagged
// companies and people, and photos go in `context` so the dashboard can restore what flat text loses.
({
  expandMore(root) {
    const more = /^(…|\.\.\.) ?(see )?more$/i;
    let clicked = 0;
    for (const button of root.querySelectorAll('[role="listitem"] button')) {
      if (more.test(button.innerText.replace(/\s+/g, ' ').trim())) { button.click(); clicked++; }
    }
    return clicked;
  },

  async copyPostLink(item) {
    const menu = item.querySelector('button[aria-label^="Open control menu for post"]');
    const clipboard = navigator.clipboard;
    if (!menu || !clipboard) return '';
    const visible = () => [...document.querySelectorAll('[role="menuitem"]')].find(
      el => el.getClientRects().length && /^copy link to post$/i.test(el.innerText.trim())
    );
    if (visible()) return ''; // do not use a different post's open menu
    const ownWrite = Object.getOwnPropertyDescriptor(clipboard, 'writeText');
    const wait = () => new Promise(resolve => setTimeout(resolve, 50));
    let copied = '';
    try {
      Object.defineProperty(clipboard, 'writeText', {configurable: true, value: async value => { copied = value; }});
      menu.click();
      for (let i = 0; !visible() && i < 8; i++) await wait();
      visible()?.click();
      for (let i = 0; !copied && i < 8; i++) await wait();
    } catch {
      return '';
    } finally {
      if (ownWrite) Object.defineProperty(clipboard, 'writeText', ownWrite);
      else delete clipboard.writeText;
      if (visible()) menu.click();
    }
    return /^https:\/\/lnkd\.in\/p\/[A-Za-z0-9_-]+\/?$/.test(copied) ? copied : '';
  },

  extract(item) {
    const AGE = /^\d+\s?(mo|yr|s|m|h|d|w)\s*•/;
    const STOP = /^(Like|Comment|Repost|Send|Share|\d[\d,]*\s+(reactions?|comments?|reposts?)|[\d,]+)$/;
    const NOISE = /^(…|\.\.\.) ?(see )?more$|^Follow$|^Visit my website$/i;
    // LinkedIn writes some text twice: visibly under aria-hidden="true", and beside it clipped to 1px for screen
    // readers. innerText keeps both, so the screen-reader twin is hidden while the text is read, then put back.
    const srOnly = e => { const s = getComputedStyle(e); return s.position === 'absolute' && s.overflow === 'hidden' && parseFloat(s.width) <= 1 && parseFloat(s.height) <= 1; };
    const twins = el => [...el.querySelectorAll('[aria-hidden="true"]')].flatMap(v => [...(v.parentElement?.children || [])]
      .filter(e => e !== v && v.textContent.trim() && e.textContent.trim() === v.textContent.trim() && srOnly(e)));
    const lines = (el, leave = []) => {
      const hide = [...twins(el), ...leave], was = hide.map(e => e.style.display);
      hide.forEach(e => { e.style.display = 'none'; });
      try { return el.innerText.split('\n').map(x => x.trim()); } finally { hide.forEach((e, i) => { e.style.display = was[i]; }); }
    };
    const prose = arr => arr.filter(x => !NOISE.test(x)).join('\n').trim();
    const cut = (arr, from) => { const i = arr.findIndex((x, k) => k > from && STOP.test(x)); return i < 0 ? arr.length : i; };
    const path = href => { try { const u = new URL(href); return u.hostname.endsWith('linkedin.com') ? u.origin + u.pathname.replace(/\/$/, '') : ''; } catch { return ''; } };

    // A second timestamp means a shared post is embedded; its card is the branch holding that timestamp.
    // The live timestamp span also holds a visibility icon, so match the innermost span whose text is the timestamp.
    const isStamp = s => s.innerText.length < 40 && AGE.test(s.innerText.trim());
    const stamps = [...item.querySelectorAll('span')].filter(s => isStamp(s) && ![...s.querySelectorAll('span')].some(isStamp));
    let embedded = null;
    if (stamps.length > 1) {
      embedded = stamps[1];
      while (embedded.parentElement && !embedded.parentElement.contains(stamps[0])) embedded = embedded.parentElement;
    }

    // An article preview is a link through LinkedIn's safety redirect holding a picture, a title and a site. A link in
    // the person's own words goes through the same redirect, but sits inside their paragraph and holds no paragraph.
    const safety = a => { try { const u = new URL(a.href); return u.hostname.endsWith('linkedin.com') && /^\/safety\/go\/?$/.test(u.pathname) ? u : null; } catch { return null; } };
    const card = [...item.querySelectorAll('a[href]')].find(a => safety(a) && a.querySelector('p') && !a.parentElement.closest('p') && !embedded?.contains(a));

    const raw = embedded ? lines(embedded) : [];
    const own = raw.filter(x => x && !NOISE.test(x));
    const words = all => {                                             // the person's own words from the item's lines
      const first = all.findIndex(x => AGE.test(x));
      let start = all.length;
      if (embedded) {
        const probe = raw.slice(raw.findIndex(Boolean)).slice(0, 3);
        const at = all.findIndex((x, i) => i > first && probe.every((p, k) => all[i + k] === p));
        start = at < 0 ? all.findIndex((x, i) => i > first && x === own[0]) : at;
        if (start < 0) start = all.length;
      }
      return prose(all.slice(first + 1, Math.min(start, cut(all, first))));
    };

    const all = lines(item);
    const first = all.findIndex(x => AGE.test(x));
    if (first < 0 || all.some(x => /reposted this$/.test(x))) return null;
    const id_text = words(all);                                        // as read before article cards left the text
    let text = id_text, article = null;
    if (card) {
      const [title = '', site = ''] = [...card.querySelectorAll('p')].map(p => prose(lines(p)).replace(/\s+/g, ' '));
      const target = safety(card).searchParams.get('url') || '';
      article = { title, site, url: /^https:\/\/[^/\s]+/.test(target) ? target : '' };
      text = words(lines(item, [card])) || title;
    }

    const profile = a => /^https:\/\/www\.linkedin\.com\/in\/[^/]+$/.test(path(a.href));  // a person, not their activity page
    const ownerUrl = [...item.querySelectorAll('a[href]')].filter(profile).map(a => path(a.href))[0] || '';
    let shared = null;
    if (embedded) {
      const ei = own.findIndex(x => AGE.test(x));
      const stamp = raw.findIndex(x => AGE.test(x));
      const sharedAuthor = [...embedded.querySelectorAll('a[href]')].filter(profile)[0];
      const link = [...embedded.querySelectorAll('a[href]')].map(a => path(a.href)).find(h => /\/feed\/update\//.test(h)) || '';
      shared = {
        author: own[0] || '', author_url: sharedAuthor ? path(sharedAuthor.href) : '', headline: ei > 0 ? (own[ei - 1] || '') : '',
        age: ei >= 0 ? own[ei].replace(/\s*•.*/, '').trim() : '',
        text: prose(raw.slice(stamp + 1, cut(raw, stamp))), url: link,
      };
    }

    const skip = new Set([ownerUrl, shared?.author_url].filter(Boolean));
    const companies = new Map(), people = new Map();
    for (const a of item.querySelectorAll('a[href]')) {
      const url = path(a.href);
      const name = (a.querySelector('strong')?.innerText || a.innerText).split('\n')[0].trim();
      if (!url || !name || name.length > 80 || skip.has(url) || NOISE.test(name)) continue;
      if (/^https:\/\/www\.linkedin\.com\/company\/[^/]+$/.test(url)) companies.set(url, name);
      else if (profile(a) && !(embedded?.contains(a) && embedded.querySelector('a[href]') === a)) people.set(url, name);
    }
    for (const url of skip) people.delete(url);

    // Photos sit in a <figure> just like avatars do, so tell them apart by URL and size.
    const photos = [...item.querySelectorAll('img')].filter(i => /^https:\/\/media\.licdn\.com\//.test(i.src)
      && !/profile-(displayphoto|framedphoto)|company-logo/.test(i.src) && Math.max(i.naturalWidth, i.width, Number(i.getAttribute('width')) || 0) >= 150).map(i => {
        const e = Number(new URL(i.src).searchParams.get('e'));
        return { alt: /^View image$/i.test(i.alt) ? '' : i.alt, url: i.src, expires: e ? new Date(e * 1000).toISOString() : null };
      });
    const videos = item.querySelectorAll('video, .vjs-poster').length;

    const link = [...item.querySelectorAll('a[href]')].filter(a => !embedded?.contains(a)).map(a => path(a.href)).find(h => /\/feed\/update\//.test(h)) || '';
    const list = m => [...m].slice(0, 60).map(([url, name]) => ({ name, url }));
    const context = (shared || article || companies.size || people.size || photos.length || videos) ? {
      kind: shared ? 'reshare' : null, shared, article, companies: list(companies), people: list(people), photos: photos.slice(0, 10), videos,
    } : null;
    return { age: all[first].replace(/\s*•.*/, '').trim(), text, id_text, link, context };
  },
})
