"""Render web links without tracking parameters or loss of functional URL data."""
from html import escape, unescape
import re
from urllib.parse import unquote_plus, urlsplit

TRACKERS = {'fbclid', 'gclid', 'dclid', 'msclkid', 'igsh', 'igshid', 'li_fat_id',
            'mc_cid', 'mc_eid', 'twclid', 'ttclid', '_hsenc', '_hsmi', '__cft__', '__tn__'}
URL = re.compile(r'(?<![\w@/.:\-])(?:https?://[^\s<>"“”]+|(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,63}(?::\d+)?(?:[/#?][^\s<>"“”]*)?)', re.I)
BODY = re.compile(r'(<p style="white-space:pre-wrap">)(.*?)(</p>)', re.S)
HREF = re.compile(r'(<a\s+href=")([^"]+)(")')


def clean(url):
    try:
        p = urlsplit(url)
        host = p.hostname or ''
    except ValueError:
        return url
    if p.scheme not in ('https', 'http') or not host or p.username or p.password or not p.query:
        return url
    if any(host == h or host.endswith('.' + h) for h in ('licdn.com', 'fbcdn.net', 'cdninstagram.com', 'twimg.com')):
        return url
    if any(unquote_plus(pair.split('=', 1)[0]).lower() in {'signature','sig','x-amz-signature','x-goog-signature'} for pair in p.query.split('&')):
        return url
    extra = {'si', 'is', 'feature', 'pp'} if host in {'youtu.be','youtube.com','www.youtube.com','m.youtube.com'} else set()
    if host in {'x.com', 'www.x.com', 'twitter.com', 'www.twitter.com'} and '/status/' in p.path:
        extra |= {'s', 't'}
    def keep(pair):
        name = unquote_plus(pair.split('=', 1)[0]).lower()
        return not (name.startswith('utm_') or name.rstrip('[]') in TRACKERS or name in extra)
    query = '&'.join(pair for pair in p.query.split('&') if keep(pair))
    return p._replace(query=query).geturl() if query != p.query else url


def expand_facets(text, facets):
    data = text.encode()
    end = len(data)
    for facet in sorted(facets, key=lambda f: f['index']['byteStart'], reverse=True):
        start, stop = (facet['index'][k] for k in ('byteStart','byteEnd'))
        if not 0 <= start < stop <= end:
            continue
        for feature in facet['features']:
            uri = feature.get('uri','')
            if feature.get('$type') == 'app.bsky.richtext.facet#link' and safe(uri):
                data = data[:start] + clean(uri).encode() + data[stop:]
                end = start
                break
    try:
        return data.decode()
    except UnicodeDecodeError:
        return text


def safe(url):
    try:
        p = urlsplit(url)
        return p.scheme in ('http','https') and p.hostname and not (p.username or p.password or '\\' in url)
    except ValueError:
        return False


def linkify(text):
    def anchor(match):
        token = match[0]
        label = token.rstrip('.,;:!?…’')
        for left,right in [('(',')'),('[',']'),('{','}')]:
            while label.endswith(right) and label.count(right) > label.count(left):
                label = label[:-1]
        suffix = token[len(label):]
        if suffix in {'?...','?…'} and re.fullmatch(r'(?:https?://)?youtu\.be/[\w-]{11}',label):
            suffix = ''
        explicit = label.lower().startswith(('https://','http://'))
        dest = clean(label if explicit else 'https://' + label)
        if not safe(dest):
            return escape(token)
        visible = dest if explicit else dest.removeprefix('https://')
        return f'<a href="{escape(dest)}" target="_blank" rel="noopener noreferrer">{escape(visible)}</a>{escape(suffix)}'
    out=[]; start=0
    for match in URL.finditer(text):
        out.extend((escape(text[start:match.start()]),anchor(match))); start=match.end()
    return ''.join(out)+escape(text[start:])


def dedupe_linkedin_previews(page):
    """Clean legacy LinkedIn preview footers, without deduping the author's prose."""
    article = re.compile(r'<article\b[^>]*\bdata-network="linkedin"[^>]*>.*?</article>', re.S)
    domain = re.compile(r'(?:[a-z0-9][a-z0-9-]*\.)+[a-z]{2,63}', re.I)

    def body(match):
        lines = match[2].splitlines(keepends=True)
        if len(lines) < 3:
            return match[0]
        first, second, publisher = (unescape(re.sub(r'<[^>]+>', '', line)).strip() for line in lines[-3:])
        if first == second and len(first.split()) >= 2 and not URL.fullmatch(first) and domain.fullmatch(publisher):
            return match[1] + ''.join(lines[:-2] + lines[-1:]) + match[3]
        return match[0]

    return article.sub(lambda m: BODY.sub(body, m[0]), page)


def decorate(page):
    page = dedupe_linkedin_previews(page)
    page = HREF.sub(lambda m: m[1]+escape(clean(unescape(m[2])),quote=True)+m[3],page)
    return BODY.sub(lambda m: m[1] + ''.join(
        part if i % 2 else linkify(unescape(part))
        for i, part in enumerate(re.split(r'(<a\b[^>]*>.*?</a>)', m[2], flags=re.S | re.I))
    ) + m[3], page)
