"""The two looks (Classic and Newspaper) and the text size, shared by the feed and Matching.

The choice lives in two cookies, so Matching, which runs no script, can read it when it builds a page. The feed's
script writes them; Matching's own switch is plain links that `prefs` turns into the same cookies.
"""
from base64 import b64encode
from hashlib import sha256
from html import escape
from http.cookies import CookieError, SimpleCookie

EDITIONS = ('classic', 'paper')
SIZES = ('1', '2', '3', '4')
COOKIE_EDITION, COOKIE_TEXT = 'lw-edition', 'lw-text'
COOKIE_ATTRS = 'Path=/; Max-Age=31536000; SameSite=Lax; Secure'


STYLE = '''
.edition-nav{display:flex;gap:1rem;flex-wrap:wrap;font:500 .85rem system-ui;margin-block:.5rem 1rem}
.edition-nav a[aria-current=page]{font-weight:750;text-decoration-thickness:2px}
.text-size{display:none}
.text-size a{font-size:1.05rem;line-height:1;padding:.35rem .6rem;border:1px solid currentColor;border-radius:.3rem;text-decoration:none}
.text-size a[aria-disabled=true]{opacity:.4;pointer-events:none}
@media (hover:none) and (pointer:coarse){
html.text-2{font-size:112.5%}html.text-3{font-size:125%}html.text-4{font-size:137.5%}
.text-size{display:inline-flex;gap:.5rem;margin-inline-start:auto}
article p[style="white-space:pre-wrap"]{font-weight:500}
.paper-edition article p[style="white-space:pre-wrap"]{font-family:ui-serif,Georgia,serif;font-weight:500}
}
body.paper-edition{--paper:#f8f4ea;--ink:#28231f;--accent:#853c2e;--rule:#c7bcad;
  background:var(--paper);color:var(--ink);max-width:61rem;font:1.08rem/1.65 Georgia,serif}
@media(prefers-color-scheme:dark){body.paper-edition{--paper:#211e1b;--ink:#f2e8da;--accent:#f1ae95;--rule:#675a4e}}
.paper-edition a{color:var(--accent)}
.paper-edition .paper-masthead~h1{display:none}
.paper-edition main>p,.paper-edition nav,.paper-edition button,.paper-edition main>div[role=group]{font-family:system-ui}
.paper-edition main>p{font-size:.83rem}
.paper-edition .paper-masthead{text-align:center;border-top:1px solid var(--rule);
  border-bottom:4px double var(--rule);padding:1rem .15rem 1.25rem;margin-bottom:1.15rem}
.paper-edition .paper-masthead h1{font-size:clamp(3rem,10vw,6rem);line-height:.95;letter-spacing:-.065em;margin:.35rem 0 .55rem}
.paper-edition .paper-masthead p{margin:0;font-style:italic}
.paper-edition .paper-kicker,.paper-edition article>p:first-child{font:700 .76rem/1.55 system-ui;
  text-transform:uppercase;letter-spacing:.1em;color:var(--accent)}
.paper-edition h2{border-top:4px double var(--rule);padding-top:.55rem;margin-top:1.7rem;line-height:1.25}
.paper-edition [data-person-posts]{border:0;border-radius:0;border-top:4px double var(--rule);padding:0;margin:2rem 0;overflow-wrap:anywhere}
.paper-edition [data-person-posts] header{background:var(--paper);color:var(--ink);border-bottom:1px solid var(--rule);padding:.6rem 0}
.paper-edition [data-person-posts] h3{font-size:clamp(1.55rem,4vw,2.4rem);line-height:1.12;letter-spacing:-.035em}
.paper-edition [data-person-posts] header p{margin:.25rem 0;font:500 .8rem/1.5 system-ui}
.paper-edition article{border-color:var(--rule);padding:.9rem 0 1.2rem;max-width:72ch}
.paper-edition article:first-of-type{border-top:0}
.paper-edition article>p:first-child{margin-top:.2rem}
.paper-edition article blockquote{margin-inline:0;padding-inline-start:1rem;border-inline-start:3px solid var(--rule)}
.paper-edition article>a,.paper-edition article>details{font:500 .88rem/1.6 system-ui}
.paper-edition button{color:var(--ink);background:transparent;border:1px solid var(--rule);border-radius:2px;padding:.25rem .5rem}
.paper-edition button:hover,.paper-edition button[aria-pressed=true]{border-color:var(--accent)}
.paper-edition :focus-visible{outline:2px solid var(--accent);outline-offset:3px}
'''

# Runs in <head>, before the page is drawn, so a saved text size never shows the page at 100% first.
HEAD_SCRIPT = '''document.documentElement.classList.add('text-' + ((document.cookie.match(/(?:^|; )lw-text=([1-4])(?:;|$)/) || [])[1] || '1'));'''

SCRIPT = '''(() => {
  // Classic or Newspaper and the text size live in two cookies, so Matching (which runs no script) wears the same look.
  // An address that names an edition wins and is remembered; a choice from before the cookies moves into them.
  const read = name => (document.cookie.match(new RegExp('(?:^|; )' + name + '=([^;]*)')) || [])[1];
  const write = (name, value) => { document.cookie = name + '=' + value + '; Path=/; Max-Age=31536000; SameSite=Lax; Secure'; };
  const old = 'last-watch-edition-v1';
  let edition = new URLSearchParams(location.search).get('edition');
  if (edition !== 'paper' && edition !== 'classic') edition = read('lw-edition');
  if (edition !== 'paper' && edition !== 'classic') { try { edition = localStorage.getItem(old); } catch {} }
  if (edition !== 'paper') edition = 'classic';
  write('lw-edition', edition);
  try { localStorage.removeItem(old); } catch {}
  const paper = edition === 'paper';
  document.body.classList.toggle('paper-edition', paper);
  document.querySelector('.paper-masthead').hidden = !paper;
  document.querySelector(paper ? '[data-edition=paper]' : '[data-edition=classic]').setAttribute('aria-current', 'page');
  if (paper) document.title = 'Last Watch — Newspaper';

  // A- and A+ (shown on touch screens) step the page through four sizes in place.
  let size = ['1', '2', '3', '4'].includes(read('lw-text')) ? read('lw-text') : '1';
  const steps = [[document.querySelector('[data-text="-"]'), -1], [document.querySelector('[data-text="+"]'), 1]];
  const show = () => {
    document.documentElement.classList.remove('text-1', 'text-2', 'text-3', 'text-4');
    document.documentElement.classList.add('text-' + size);
    for (const [link, step] of steps) {
      const to = String(Math.min(4, Math.max(1, Number(size) + step)));
      link.href = '?text=' + to;
      if (to === size) link.setAttribute('aria-disabled', 'true'); else link.removeAttribute('aria-disabled');
    }
  };
  for (const [link] of steps) link.addEventListener('click', e => {
    e.preventDefault();
    const to = new URLSearchParams(link.search).get('text');
    if (to === size) return;
    size = to;
    write('lw-text', size);
    show();
  });
  show();
})();'''


def nav(edition=None, size='1', keep=''):
    """The Classic / Newspaper switch and the A- A+ pair. With edition None (the feed) its script marks the current
    edition and keeps the sizes current, and the Newspaper masthead comes too; a page that knows the choice (Matching)
    passes it, and `keep` (a query such as 'view=settings') so its links return to the same view."""
    href = lambda **q: escape('?' + '&'.join(([keep] if keep else []) + [f'{k}={v}' for k, v in q.items()]))
    links = ''.join(f'<a data-edition="{k}" href="{href(edition=k)}"' + (' aria-current="page"' if k == edition else '') + f'>{label}</a>'
                    for k, label in (('classic', 'Classic'), ('paper', 'Newspaper')))
    sizes = ''
    for mark, step, label, name in (('-', -1, 'A−', 'Smaller text'), ('+', 1, 'A+', 'Larger text')):
        to = str(min(4, max(1, int(size) + step)))
        sizes += f'<a data-text="{mark}" href="{href(text=to)}"' + (' aria-disabled="true"' if to == size else '') + f' aria-label="{name}">{label}</a>'
    out = (f'<nav class="edition-nav" aria-label="Last Watch editions">{links}'
           f'<span class="text-size" role="group" aria-label="Text size">{sizes}</span></nav>')
    if edition is None:
        out += ('\n<header class="paper-masthead" hidden><div class="paper-kicker">Private edition</div><h1>Last Watch</h1>'
                '<p>Dispatches from people you know</p></header>')
    return out


def prefs(cookie_header, query):
    """(edition, size, Set-Cookie values) for one request. Cookies give the saved choice; an address naming a choice
    wins and is remembered. Anything outside EDITIONS and SIZES is ignored."""
    jar = SimpleCookie()
    try:
        jar.load(cookie_header or '')
    except CookieError:
        jar = SimpleCookie()
    saved = {k: m.value for k, m in jar.items()}
    out, cookies = [], []
    for name, key, allowed, default in ((COOKIE_EDITION, 'edition', EDITIONS, 'classic'), (COOKIE_TEXT, 'text', SIZES, '1')):
        value = saved.get(name) if saved.get(name) in allowed else default
        asked = (query.get(key) or [None])[0]
        if asked in allowed and asked != saved.get(name):
            value = asked
            cookies.append(f'{name}={value}; {COOKIE_ATTRS}')
        out.append(value)
    return out[0], out[1], cookies


def classes(edition, size):
    """(class for <html>, class for <body>) of a page wearing this look."""
    return f'text-{size}', 'paper-edition' if edition == 'paper' else ''


def decorate(html):
    """Add the edition switcher to a newly rendered or already published classic page."""
    if '<nav class="edition-nav"' in html:
        return html
    anchors = {'<body><main>': '<body><main>' + nav(), '</head>': f'<style>{STYLE}</style><script>{HEAD_SCRIPT}</script></head>',
               '</body>': f'<script>{SCRIPT}</script></body>'}
    if any(html.count(key) != 1 for key in anchors) or html.count("script-src 'sha256-") != 1:
        raise ValueError('Unrecognized Last Watch dashboard markup')
    digests = ' '.join(f"'sha256-{b64encode(sha256(code.encode()).digest()).decode()}'" for code in (HEAD_SCRIPT, SCRIPT))
    html = html.replace("script-src 'sha256-", f"script-src {digests} 'sha256-", 1)
    for key, replacement in anchors.items():
        html = html.replace(key, replacement, 1)
    return html
