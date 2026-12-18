"""Opt-in reading layout for the same dashboard, without duplicating its posts or state."""
from base64 import b64encode
from hashlib import sha256


STYLE = '''
.edition-nav{display:flex;gap:1rem;flex-wrap:wrap;font:500 .85rem system-ui;margin-block:.5rem 1rem}
.edition-nav a[aria-current=page]{font-weight:750;text-decoration-thickness:2px}
body.paper-edition{--paper:#f8f4ea;--ink:#28231f;--accent:#853c2e;--rule:#c7bcad;
  background:var(--paper);color:var(--ink);max-width:61rem;font:1.08rem/1.65 Georgia,serif}
@media(prefers-color-scheme:dark){body.paper-edition{--paper:#211e1b;--ink:#f2e8da;--accent:#f1ae95;--rule:#675a4e}}
.paper-edition a{color:var(--accent)}
.paper-edition main>h1{display:none}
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

SCRIPT = '''(() => {
  // An address that names an edition wins and is remembered; the plain address opens the edition picked last.
  const key = 'last-watch-edition-v1';
  let edition = new URLSearchParams(location.search).get('edition');
  try {
    if (edition) localStorage.setItem(key, edition);
    else edition = localStorage.getItem(key);
  } catch {}
  const paper = edition === 'paper';
  document.body.classList.toggle('paper-edition', paper);
  document.querySelector('.paper-masthead').hidden = !paper;
  document.querySelector(paper ? '[data-edition=paper]' : '[data-edition=classic]').setAttribute('aria-current', 'page');
  if (paper) document.title = 'Last Watch — Newspaper';
})();'''

NAV = '''<nav class="edition-nav" aria-label="Last Watch editions"><a data-edition="classic" href="?edition=classic">Classic</a><a data-edition="paper" href="?edition=paper">Newspaper</a></nav>
<header class="paper-masthead" hidden><div class="paper-kicker">Private edition</div><h1>Last Watch</h1><p>Dispatches from people you know</p></header>'''


def decorate(html):
    """Add the edition switcher to a newly rendered or already published classic page."""
    if '<nav class="edition-nav"' in html:
        return html
    anchors = {'<body><main>': '<body><main>' + NAV, '</head>': f'<style>{STYLE}</style></head>',
               '</body>': f'<script>{SCRIPT}</script></body>'}
    if any(html.count(key) != 1 for key in anchors) or html.count("script-src 'sha256-") != 1:
        raise ValueError('Unrecognized Last Watch dashboard markup')
    digest = b64encode(sha256(SCRIPT.encode()).digest()).decode()
    html = html.replace("script-src 'sha256-", f"script-src 'sha256-{digest}' 'sha256-", 1)
    for key, replacement in anchors.items():
        html = html.replace(key, replacement, 1)
    return html
