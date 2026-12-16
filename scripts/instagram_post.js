// Evaluated inside an instagram.com page (pilot.py prepends it to instagram_following.js; tests/test_instagram_post.mjs
// exercises it). Reads only what the feed already shows for one post: its location tag and whether it is a video.
// Tagged accounts are shown only after pressing the tag button, which this collector never does.
({
  caption(title) {
    return title.match(/ on Instagram: "([\s\S]*)"$/)?.[1].trim() || '';
  },
  context(article) {
    const link = article.querySelector('a[href*="/explore/locations/"]');
    const slug = link?.getAttribute('href').match(/\/explore\/locations\/\d+\/([^/]+)/)?.[1] || '';
    const place = link?.innerText.trim() || slug.split('-').filter(Boolean).map(w => w[0].toUpperCase() + w.slice(1)).join(' ');
    const videos = article.querySelectorAll('video').length;
    if (!place && !videos) return null;
    return { kind: null, shared: null, companies: [], people: [], photos: [], videos, ...(place ? { note: 'At ' + place } : {}) };
  },
})
