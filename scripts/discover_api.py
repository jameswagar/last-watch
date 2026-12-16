"""Public-API account lookups for Bluesky and Mastodon: name search and profile by account."""
import json
import re
from html import unescape
from urllib.parse import quote, urlparse
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from discovery import Blocked, Candidate

BIO_MAX = 280
BSKY = 'https://public.api.bsky.app/xrpc/app.bsky.actor'
MASTODON = 'https://mastodon.social'


def read_json(url):
    req = Request(url, headers={'Accept': 'application/json', 'User-Agent': 'LastWatch/0.1'})
    with urlopen(req, timeout=15) as r:
        return json.loads(r.read(4_000_000).decode('utf-8'))


def _get(fetch, url, missing=()):
    """fetch(url) with refusals mapped to Blocked; HTTP codes in `missing` return None; anything else raises."""
    try:
        return fetch(url)
    except HTTPError as e:
        if e.code in (401, 403):
            raise Blocked('login_required') from e
        if e.code == 429:
            raise Blocked('rate_limited') from e
        if e.code in missing:
            return None
        raise


def _plain(text):
    return re.sub(r'\s+', ' ', text or '').strip()[:BIO_MAX]


def _html_bio(html):  # Mastodon's note is HTML; Bluesky's description is already plain text
    return _plain(unescape(re.sub(r'<[^>]+>', ' ', re.sub(r'<br\s*/?>|</p\s*>', '\n', html or ''))))


def _bsky(a):
    return Candidate('bluesky', a['did'], a.get('handle', ''), a.get('displayName') or '', _plain(a.get('description')))


def _masto(a):
    acct = a['acct'].lower()
    if '@' not in acct:  # a local account on the server we asked: acct omits the host
        acct += '@' + urlparse(a.get('url') or MASTODON).netloc.lower()
    return Candidate('mastodon', acct, acct, a.get('display_name') or '', _html_bio(a.get('note')))


def search(platform, name, fetch=read_json):
    if platform == 'bluesky':
        data = _get(fetch, f'{BSKY}.searchActors?q={quote(name)}&limit=10')
        return [_bsky(a) for a in data.get('actors', [])]
    if platform == 'mastodon':
        data = _get(fetch, f'{MASTODON}/api/v2/search?type=accounts&q={quote(name)}&limit=10')
        return [_masto(a) for a in data.get('accounts', [])]
    raise ValueError(f'No API lookup for {platform}')


def profile(platform, account, fetch=read_json):
    if platform == 'bluesky':
        data = _get(fetch, f'{BSKY}.getProfile?actor={quote(account)}', missing=(400, 404))
        return _bsky(data) if data else None
    if platform == 'mastodon':
        data = _get(fetch, f'{MASTODON}/api/v1/accounts/lookup?acct={quote(account)}', missing=(404, 410))
        return _masto(data) if data else None
    raise ValueError(f'No API lookup for {platform}')
