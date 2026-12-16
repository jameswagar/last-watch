"""Bounded public account samples for Mastodon accounts and YouTube channels."""
from datetime import datetime
from html import unescape
from html.parser import HTMLParser
import json
import re
from urllib.parse import urlencode
from urllib.request import urlopen
from concurrent.futures import ThreadPoolExecutor

YT_WATCH = 'https://www.youtube.com/watch?v='
MASTODON_HOSTS = frozenset(('mastodon.social', 'mastodon.cloud'))


def read(url):
    with urlopen(url, timeout=9) as r:
        return r.read(8_000_000).decode('utf-8')


def stamp(raw):
    d = datetime.fromisoformat(raw)
    if d.tzinfo is None:
        raise ValueError('Missing timezone')
    return d


def masto_rows(actor, rows):
    return [(actor, stamp(s['created_at']), unescape(re.sub(r'<[^>]+>', '', re.sub(r'</p\s*>', '\n\n', re.sub(r'<br\s*/?>', '\n', s['content'])))).strip(), s['url'], None)
            for s in rows if s.get('visibility') == 'public' and not s.get('reblog') and s.get('url')]


def mastodon_readable(account):
    """True when the daily reader may read this 'user@host' account (the host is an approved instance)."""
    handle, _, host = account.lstrip('@').partition('@')
    return bool(handle) and host in MASTODON_HOSTS


def mastodon_each(actors):
    """(rows, failures) for each 'user@host' account, read independently; failures maps each unreadable account to why."""
    rows, failures = [], {}
    for actor in sorted(actors):
        try:
            if not mastodon_readable(actor):
                raise ValueError('Mastodon account must be on an approved instance')
            handle, _, host = actor.lstrip('@').partition('@')
            base = f'https://{host}/api/v1/accounts/'
            obj = json.loads(read(base+'lookup?'+urlencode({'acct':handle})))
            if not str(obj['id']).isdigit() or obj['username'].casefold() != handle.casefold():
                raise ValueError('Unexpected Mastodon account')
            rows.extend(masto_rows(actor, json.loads(read(base+str(obj['id'])+'/statuses?limit=20&exclude_replies=true&exclude_reblogs=true'))))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            failures[actor] = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
    return rows, failures


class Meta(HTMLParser):
    def handle_starttag(self, tag, attrs):
        if tag == 'meta':
            a = dict(attrs)
            key = a.get('property') or a.get('itemprop')
            if key and a.get('content'):
                self.fields.setdefault(key, a['content'])


def video(ident, html, channel, actor=None):
    m = Meta()
    m.fields = {}
    m.feed(html)
    match = re.search(r'"videoDetails"\s*:\s*\{', html)
    details = json.JSONDecoder().raw_decode(html[match.end()-1:])[0] if match else {}
    found = details.get('channelId') if match else next(iter(re.findall(r'"channelId":"([^" ]+)"', html)), None)
    if found != channel or (details and details.get('videoId') != ident):
        raise ValueError('Unexpected YouTube channel/video')
    return (actor or channel, stamp(m.fields['datePublished']), m.fields['og:title'], YT_WATCH+ident, None)


def channel_read(channel):
    """(actor, uploads page url, expected channel id or None) for an '@handle' or a UC channel id."""
    if re.fullmatch(r'UC[\w-]{22}', channel):
        return channel, f'https://www.youtube.com/channel/{channel}/videos', channel
    handle = channel.lstrip('@')
    if not re.fullmatch(r'[\w.-]{1,100}', handle, re.ASCII):
        raise ValueError('YouTube channel must be an @handle or channel id')
    return handle.casefold(), f'https://www.youtube.com/@{handle}/videos', None


def youtube_each(channels):
    """(rows, failures) for each channel ('@handle' or channel id), read independently. Posts are attributed to the handle
    (or id) they were read from. failures maps each unreadable channel to why."""
    rows, failures = [], {}
    for channel in channels:
        try:
            actor, url, expected = channel_read(channel)
            html = read(url)
            canonical = re.search(r'<link rel="canonical" href="https://www\.youtube\.com/channel/(UC[\w-]{22})"', html)
            found = expected or (canonical and canonical[1])
            if not found or found not in html or (expected and canonical and canonical[1] != expected):
                raise ValueError('YouTube channel not found')
            ids = list(dict.fromkeys(re.findall(r'"videoId":"([\w-]{11})"', html)))[:8]
            if not ids:
                raise ValueError('YouTube uploads list not readable')
            with ThreadPoolExecutor(max_workers=4) as pool:
                rows.extend(pool.map(lambda i: video(i, read(YT_WATCH+i), found, actor), ids))
        except (OSError, ValueError, KeyError) as exc:
            failures[channel] = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
    return rows, failures


def youtube(channels):
    """Recent uploads of every channel; any unreadable or mismatched channel raises, so nothing fails quietly."""
    rows, failures = youtube_each(channels)
    if failures:
        raise ValueError(next(iter(failures.values())))
    return rows
