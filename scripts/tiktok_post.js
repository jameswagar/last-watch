// Evaluated inside a tiktok.com profile page (browser_collector.mjs prepends it; tests/test_tiktok_post.mjs exercises it).
// The grid shows no dates, so each video's date comes from its ID: TikTok IDs are snowflakes whose top bits are the
// upload time in Unix seconds. The caption is the thumbnail's alt text, which TikTok suffixes with " created by <name> with <sound>".
({
  extract(root) {
    const posts = [];
    for (const item of root.querySelectorAll('[data-e2e="user-post-item"]')) {
      const url = item.querySelector('a[href*="/video/"]')?.href.split(/[?#]/)[0];
      const m = url?.match(/^https:\/\/www\.tiktok\.com\/@([\w.]+)\/video\/(\d+)$/);
      if (!m || /^pinned$/i.test(item.querySelector('[data-e2e="video-card-badge"]')?.textContent.trim() || '')) continue;
      const alt = item.querySelector('img[alt]')?.getAttribute('alt') || '';
      const text = alt.replace(/\s+created by .*$/s, '').trim();
      const seconds = Number(BigInt(m[2]) >> 32n);
      posts.push({ id: m[2], actor: m[1].toLowerCase(), at: new Date(seconds * 1000).toISOString(), text, url });
    }
    return posts;
  },
})
