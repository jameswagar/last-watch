// Evaluated inside a TikTok, X, Instagram or YouTube page (discover_browser.mjs injects it; tests/test_discover_extract.mjs exercises it).
// search(platform) reads the visible people-search results, profile(platform, handle) the open profile. Candidates are
// {account, handle, display_name, bio}: account is the lowercase username, handle is '@' + account, bio is at most 280 characters.
// blocked() says whether the page is a wall instead of content: 'challenge', 'login_required', 'rate_limited' or 'ok'.
(() => {
  const me = {
  search(platform) {
    return rows[platform]().filter(Boolean);
  },
  profile(platform, hint) {
    return profiles[platform](hint) || null;
  },
  blocked() {
    const has = sel => !!document.querySelector(sel);
    if (has('#captcha-verify-container, .captcha_verify_container, iframe[src*="captcha"], #challenge-form') || /^\/(checkpoint|challenge|sorry)\b/.test(location.pathname)) return 'challenge';
    if (has('input[type="password"], [data-e2e="login-modal"], [data-testid="loginButton"]') || /^\/(login|i\/flow\/login|accounts\/login)\b/.test(location.pathname)) return 'login_required';
    const cells = [...document.querySelectorAll('[data-testid="UserCell"]')];
    if (has('[data-e2e="search-error-title"]') || (cells.length && cells.every(c => !c.innerText.trim()))   // X's result cells that never fill in
      || /rate limit exceeded|please wait a few minutes|try again in a few minutes/i.test(document.body.innerText.slice(0, 3000))) return 'rate_limited';
    return 'ok';
  },
  // Instagram has no people-search URL: openSearch clicks the Search nav item, then focusSearch focuses the panel's box once it has rendered.
  openSearch() {
    const label = [...document.querySelectorAll('span, a, div')].find(e => e.innerText?.trim() === 'Search' && e.closest('a, [role="link"]'));
    label?.closest('a, [role="link"]').click();
    return !!label;
  },
  focusSearch() {
    const input = document.querySelector('input[aria-label="Search input"], input[placeholder="Search"]');
    input?.focus();
    return !!input;
  },
  };
  const cand = (account, name, bio) => {
    account = account.replace(/^@/, '').toLowerCase();
    return { account, handle: '@' + account, display_name: (name || '').trim(), bio: (bio || '').replace(/\s+/g, ' ').trim().slice(0, 280) };
  };
  const linesOf = el => el.innerText.split('\n').map(x => x.trim()).filter(Boolean);
  const text = (el, sel) => el?.querySelector(sel)?.innerText.trim() || '';
  // The Search panel: the widest ancestor of the search box that does not also hold the sidebar's Search nav item, so the
  // sidebar and suggested accounts elsewhere on the page are not read as results.
  const searchPanel = () => {
    const input = document.querySelector('input[aria-label="Search input"], input[placeholder="Search"]');
    const nav = [...document.querySelectorAll('span, a, div')].find(e => e.innerText?.trim() === 'Search' && e.closest('a, [role="link"]'));
    let panel = input;
    while (panel?.parentElement && panel.parentElement !== document.body && !(nav && panel.parentElement.contains(nav))) panel = panel.parentElement;
    return panel || document;
  };
  const rows = {
    tiktok() {
      return [...document.querySelectorAll('[data-e2e="search-user-container"]')].map(c => {
        const id = (c.querySelector('[data-e2e="search-user-unique-id"]')?.innerText || c.querySelector('a[href^="/@"]')?.getAttribute('href').slice(2) || '').trim();
        return id && cand(id, text(c, '[data-e2e="search-user-nickname"]'), text(c, '[data-e2e="search-user-desc"]'));
      });
    },
    x() {
      return [...document.querySelectorAll('[data-testid="UserCell"]')].map(c => {
        const lines = linesOf(c), at = lines.findIndex(l => /^@\w{1,15}$/.test(l));   // a loading placeholder has no @handle yet
        return at < 0 ? null : cand(lines[at], lines[0] === lines[at] ? '' : lines[0], lines.slice(at + 1).filter(l => !/^(follow|following|follow back|requested|subscribe)$/i.test(l)).join(' '));
      });
    },
    instagram() {
      const seen = new Set(['explore', 'reels', 'direct', 'accounts', 'stories', 'legal', 'web', 'about', 'p', 'reel', 'popular']);   // site pages, not people
      return [...searchPanel().querySelectorAll('a[href]')].map(a => {
        const user = a.getAttribute('href').match(/^\/([A-Za-z0-9._]+)\/$/)?.[1].toLowerCase();
        const lines = linesOf(a);
        // a result row is a top-level link whose first line is its own username (the nav's "Profile" link is not)
        if (!user || a.parentElement.closest('a') || lines[0]?.toLowerCase() !== user || seen.has(user)) return null;
        seen.add(user);
        return cand(user, lines[1], '');
      });
    },
    youtube() {
      return [...document.querySelectorAll('ytd-channel-renderer')].map(c => {
        const handle = text(c, '#subscribers');   // a channel without an @handle shows its subscriber count here
        return /^@[\w.-]+$/.test(handle) ? cand(handle, text(c, '#text'), text(c, '#description')) : null;
      });
    },
  };
  const profiles = {
    tiktok(hint) {
      const handle = (hint || '').replace(/^@/, '').toLowerCase();
      const names = ['user-title', 'user-subtitle'].map(k => text(document, `[data-e2e="${k}"]`)).filter(Boolean);
      if (!handle || !names.length) return null;
      return cand(handle, names.find(n => n.toLowerCase() !== handle) || names[0], text(document, '[data-e2e="user-bio"]'));
    },
    x() {
      const lines = document.querySelector('[data-testid="UserName"]') ? linesOf(document.querySelector('[data-testid="UserName"]')) : [];
      const handle = lines.find(l => /^@\w{1,15}$/.test(l));
      return handle ? cand(handle, lines[0], text(document, '[data-testid="UserDescription"]')) : null;
    },
    instagram() {
      const header = document.querySelector('header'), user = header?.querySelector('h2')?.innerText.trim();
      if (!user) return null;
      const lines = linesOf(header), stats = lines.findIndex(l => /^[\d.,]+[KM]?\s+following$/i.test(l));
      const bio = stats < 0 ? [] : lines.slice(stats + 1).filter(l => !/^[\d.,]+$/.test(l) && !/^\S+\.\S+$/.test(l));   // no counts or bare links
      const end = bio.findIndex(l => /^(followed by|follow|following|requested|message)\b/i.test(l));
      const name = lines[lines.findIndex(l => l.toLowerCase() === user.toLowerCase()) + 1];
      return cand(user, name === lines[stats] ? '' : name, (end < 0 ? bio : bio.slice(0, end)).join(' '));
    },
    youtube() {
      const header = document.querySelector('yt-page-header-renderer'), name = text(header, 'h1');
      const handle = linesOf(header?.querySelector('yt-content-metadata-view-model') || document.createElement('div')).find(l => /^@[\w.-]+$/.test(l));
      return handle ? cand(handle, name, document.querySelector('meta[name="description"]')?.content) : null;
    },
  };
  return me;
})()
