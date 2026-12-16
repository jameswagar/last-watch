// Evaluated in the dedicated visible browser by cdp_attach.mjs, after pilot.py defines __lwIG from instagram_post.js.
(async () => {
  const expected = () => location.hostname === 'www.instagram.com' && new URL(location.href).searchParams.get('variant') === 'following';
  const rows = new Map();
  if (!expected() || document.querySelector('input[type=password]')) return {status:'unavailable', posts:[]};
  for (let i = 0; i <= 24; i++) {
    for (const article of document.querySelectorAll('article')) {
      const time = article.querySelector('a[href] time[datetime]');
      const url = time?.closest('a')?.href;
      const header = article.querySelector('header');
      const actor = [...(header || article).querySelectorAll('a[href]')].map(a => a.pathname.match(/^\/([a-z0-9._]{1,30})\/$/i)?.[1]).find(Boolean)?.toLowerCase();
      const code = url && new URL(url).pathname.match(/^\/(?:p|reel)\/[a-z0-9_-]+\/?$/i);
      if (!actor || !code || !time.dateTime || rows.has(code[0])) continue;
      const lines = article.innerText.split('\n').map(x=>x.trim());
      const captionStart = lines.findLastIndex((line,idx) => idx < 14 && line.toLowerCase() === actor);
      const text = captionStart >= 0 ? lines.slice(captionStart+1).filter(x=> !/^(more|see more|view all.*comments|add a comment.*|like|comment|share|save|\d+[,.\d]* likes?|\d+[,.\d]*)$/i.test(x)).join('\n').trim().slice(0,2500) : '';
      const context = __lwIG.context(article);
      rows.set(code[0],{actor,url:'https://www.instagram.com'+code[0].replace(/\/?$/,'/'),at:time.dateTime,text,...(context ? {context} : {})});
    }
    if (i < 24) { window.scrollBy(0, Math.min(innerHeight,900)); await new Promise(r=>setTimeout(r,1400)); }
  }
  return {status:expected() && rows.size?'sampled':'unavailable',collected_at:new Date().toISOString(),posts:[...rows.values()]};
})();
