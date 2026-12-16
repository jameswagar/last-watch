"""Re-apply verified paragraph spacing to embedded reshares at render time.

Rows collected before the extractor kept blank lines are stored flattened. A repair is
text captured from the post's own permalink and kept beside the dashboard state, keyed
by that permalink. It is applied only when it differs from the stored text by
whitespace alone, so a repair can never rewrite what someone wrote.
"""
import re
import sys
from html import unescape
from pathlib import Path

import clean_links

QUOTE = re.compile(r'<blockquote>.*?</blockquote>', re.S)
PERMALINK = re.compile(r'href="(https://www\.linkedin\.com/feed/update/urn:li:[a-zA-Z]+:\d+)[^" ]*"[^>]*>Original post by ')


def _plain(markup):
    return unescape(re.sub(r'<[^>]+>', '', markup))


def _normal(text):
    return ' '.join(text.split())


def _parts(quote):
    link, body = PERMALINK.search(quote), clean_links.BODY.search(quote)
    return (link[1], body) if link and body else (None, None)


def apply(page, repairs):
    def fix(match):
        quote = match[0]
        url, body = _parts(quote)
        wanted = repairs.get(url or '')
        if not wanted or _normal(_plain(body[2])) != _normal(wanted):
            return quote
        return quote[:body.start(2)] + clean_links.linkify(wanted) + quote[body.end(2):]
    return QUOTE.sub(fix, page)


def harvest(page):
    """Permalink -> text for every reshare in a verified page that carries paragraph breaks."""
    found = {}
    for quote in QUOTE.findall(page):
        url, body = _parts(quote)
        text = _plain(body[2]) if body else ''
        if url and '\n\n' in text:
            found[url] = text
    return found


if __name__ == '__main__':
    import json
    page, out = Path(sys.argv[1]), Path(sys.argv[2])
    repairs = harvest(page.read_text())
    out.write_text(json.dumps(repairs, indent=2, sort_keys=True))
    out.chmod(0o600)
    print(len(repairs), 'repairs written')
