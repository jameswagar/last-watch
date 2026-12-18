"""Render the context a collector captured for one post: the post it shares or quotes, tagged companies and
people, and photos. Text stays first; this only restores what flat text loses.

Collectors own what to capture (a per-network, in-page extractor); this module owns how it is shown, so a new
network needs no rendering changes. Everything is escaped, and a link is offered only when it points at a host
that belongs to the post's own network, so captured data can never become a disguised outbound link. The one
exception is a shared article's own address: https only, trackers removed, and always labelled with its real host.
"""
from html import escape
from urllib.parse import urlsplit

import clean_links
import last_watch as lw

HOSTS = {
    'linkedin': ('linkedin.com', 'licdn.com'),
    'x': ('x.com', 'twitter.com', 'twimg.com'),
    'instagram': ('instagram.com', 'cdninstagram.com'),
    'facebook': ('facebook.com', 'fbcdn.net'),
}
KINDS = {'reshare': 'Reshared a post by', 'quote': 'Quoted a post by'}


def safe_url(platform, url):
    """The URL if it is https on one of the network's own hosts, else None."""
    if not isinstance(url, str) or not lw.valid_web(url):
        return None
    host = urlsplit(url).hostname.lower()
    return url if any(host == h or host.endswith('.' + h) for h in HOSTS.get(platform, ())) else None


def is_flattened_alias(platform, legacy_url, legacy_text, own_text, shared_text, shared_url):
    """Match a legacy capture to a structured reshare of the same actor, not the original author's post."""
    def normalized(text):
        return ' '.join((text or '').split())

    def linkedin_path(url):
        if safe_url('linkedin', url):
            path = urlsplit(url).path.rstrip('/')
            if path.startswith('/feed/update/'):
                return path
        return None

    flat, own, quote = map(normalized, (legacy_text, own_text, shared_text))
    if not own or not quote or not flat.startswith(own + ' ') or quote[:40] not in flat[len(own):]:
        return False
    if '#lw-' in legacy_url:
        return True
    path = linkedin_path(legacy_url) if platform == 'linkedin' else None
    return bool(path and path == linkedin_path(shared_url))


def _link(platform, url, label):
    href = safe_url(platform, url)
    if not href:
        return escape(label)
    return f'<a href="{escape(href, quote=True)}" target="_blank" rel="noopener noreferrer">{escape(label)}</a>'


def _count(n, singular, plural):
    return f'{n} {singular if n == 1 else plural}'


def _shared(platform, shared, kind):
    name = shared.get('author') or 'someone'
    meta = ' · '.join(x for x in (shared.get('headline'), shared.get('age')) if x)
    heading = f'{escape(KINDS.get(kind, "Shared a post by"))} <strong>{escape(name)}</strong>' + (f' · {escape(meta)}' if meta else '')
    body = f'<p style="white-space:pre-wrap">{escape(shared["text"])}</p>' if shared.get('text') else ''
    link = f'<p>{_link(platform, shared["url"], "Original post by " + name)}</p>' if safe_url(platform, shared.get('url')) else ''
    return f'<blockquote><p>{heading}</p>{body}{link}</blockquote>'


def _article(article):
    title = escape(article.get('title') or 'an article')
    url = article.get('url')
    link = ''
    if isinstance(url, str) and lw.valid_web(url):
        href = clean_links.clean(url)
        host = urlsplit(href).hostname.lower().removeprefix('www.')
        link = f'<p><a href="{escape(href, quote=True)}" target="_blank" rel="noopener noreferrer">{escape(host)}</a></p>'
    return f'<blockquote><p>Shared an article: <strong>{title}</strong></p>{link}</blockquote>'


def _names(platform, rows):
    return ' · '.join(_link(platform, r.get('url'), r['name']) for r in rows if r.get('name'))


def _media(platform, photos, videos, now):
    parts = []
    if photos:
        links = []
        for i, photo in enumerate(photos, 1):
            expires = lw.stamp(photo['expires']) if photo.get('expires') else None
            label = photo.get('alt') or ('View photo' if len(photos) == 1 else f'View photo {i}')
            if expires and expires <= now:
                links.append('link expired')
            elif safe_url(platform, photo.get('url')):
                links.append(_link(platform, photo['url'], label) + (f' (link expires {expires.date().isoformat()})' if expires else ''))
        parts.append(_count(len(photos), 'photo', 'photos') + (': ' + ' · '.join(links) if links else ''))
    if videos:
        parts.append(_count(videos, 'video', 'videos') + ' (not captured)')
    return f'<p>{" · ".join(parts)}</p>' if parts else ''


def render(post, now):
    """HTML for the post's context, or '' when there is none."""
    context = post.get('context')
    if not context:
        return ''
    platform = post['platform']
    out = []
    if context.get('note'):
        out.append(f'<p>{escape(context["note"])}</p>')
    if context.get('shared'):
        out.append(_shared(platform, context['shared'], context.get('kind')))
    if context.get('article'):
        out.append(_article(context['article']))
    if context.get('companies'):
        out.append(f'<p>Companies: {_names(platform, context["companies"])}</p>')
    people = [p for p in context.get('people', []) if p.get('name')]
    if people:
        out.append(f'<details open data-tagged-people><summary>{_count(len(people), "person", "people")} tagged</summary><p>{_names(platform, people)}</p></details>')
    out.append(_media(platform, context.get('photos', []), context.get('videos', 0), now))
    return ''.join(out)
