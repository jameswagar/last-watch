"""Matching rules and the suggestion store for account discovery."""
import json
import os
import re
import tempfile
from collections import namedtuple
from pathlib import Path
from urllib.parse import quote, urlsplit

import graph_store as g

Candidate = namedtuple('Candidate', 'platform account handle display_name bio')
METHOD_ORDER = ('bio_link', 'same_username', 'same_name_connection', 'name_search')
SHARED_NAME = 'Two people share this name; add them to Watch from the review page.'


class Blocked(Exception):
    """A network refused the lookup; reason is login_required, challenge or rate_limited."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def searchable(name):
    return len(g.norm(name).split()) >= 2


def name_matches(person_name, display_name):
    a, b = g.norm(person_name), g.norm(display_name)
    if len(a.split()) < 2 or len(b.split()) < 2:
        return False
    return a == b or (g.alias_key(a) is not None and g.alias_key(a) == g.alias_key(b))


def pick_search_result(person_name, candidates):
    hits = [c for c in candidates if name_matches(person_name, c.display_name)]
    return hits[0] if len(hits) == 1 else None


_HOST = r'(?<![\w.-])(?:www\.|m\.|mobile\.)?'
_RESERVED = {
    'instagram': {'p', 'reel', 'reels', 'explore', 'stories', 'accounts', 'tv', 'direct', 'about', 'legal', 'developer',
                  'web', 'challenge', 'directory', 'popular', 'api'},
    'x': {'home', 'intent', 'share', 'search', 'i', 'hashtag', 'explore', 'login', 'signup', 'settings', 'messages',
          'notifications', 'compose', 'tos', 'privacy', 'about', 'download', 'oauth'},
    'facebook': {'sharer', 'sharer.php', 'share', 'share.php', 'dialog', 'login', 'login.php', 'groups', 'pages', 'events',
                 'watch', 'marketplace', 'photo', 'photo.php', 'permalink.php', 'story.php', 'plugins', 'tr', 'l.php',
                 'policies', 'help', 'public', 'hashtag', 'profile.php', 'people', 'gaming', 'reel', 'stories', 'video',
                 'videos', 'about', 'privacy', 'business', 'ads', 'flx', 'home.php', 'friends'},
}
_NOT_MASTODON = ('tiktok.com', 'youtube.com', 'instagram.com', 'facebook.com', 'x.com', 'twitter.com', 'medium.com',
                 'threads.net', 'substack.com', 'github.com', 'linkedin.com', 'bsky.app')
_PATTERNS = (
    ('instagram', re.compile(_HOST + r'instagram\.com/([\w.]+)', re.I)),
    ('tiktok', re.compile(_HOST + r'tiktok\.com/@([\w.]+)', re.I)),
    ('x', re.compile(_HOST + r'(?:x|twitter)\.com/(\w+)', re.I)),
    ('bluesky', re.compile(_HOST + r'bsky\.app/profile/([\w.:-]+)', re.I)),
    ('linkedin', re.compile(_HOST + r'linkedin\.com/in/([\w%-]+)', re.I)),
    ('facebook', re.compile(_HOST + r'facebook\.com/(?:profile\.php\?id=(\d+)|([\w.]+))', re.I)),
    ('youtube', re.compile(_HOST + r'youtube\.com/@([\w.-]+)', re.I)),
    ('mastodon', re.compile(r'https?://([a-z0-9.-]+\.[a-z]{2,})/@(\w+)', re.I)),
)


def bio_links(text):
    """Profile links in text as [(platform, account)], in order of appearance, no duplicates."""
    found = []
    for platform, pattern in _PATTERNS:
        for m in pattern.finditer(text):
            if platform == 'mastodon':
                host = m.group(1).lower()
                if any(host == h or host.endswith('.' + h) for h in _NOT_MASTODON):
                    continue
                account = f'{m.group(2).lower()}@{host}'
            elif platform == 'facebook' and m.group(1):
                account = m.group(1)
            else:
                account = (m.group(2) if platform == 'facebook' else m.group(1)).rstrip('.').lower()
                if not account or account in _RESERVED.get(platform, ()):
                    continue
            found.append((m.start(), platform, account))
    out = []
    for _, platform, account in sorted(found):
        if (platform, account) not in out:
            out.append((platform, account))
    return out


def declined(db, contact_norm, candidate):
    """True when this account must not be suggested for this person: rejected before, or confirmed for someone else."""
    return bool(db.execute('SELECT 1 FROM identity_override WHERE platform=? AND account=? AND contact_norm=? AND decision=?',
                           (candidate.platform, candidate.account, contact_norm, 'reject')).fetchone()
                or db.execute('SELECT 1 FROM identity_override WHERE platform=? AND account=? AND decision=? AND contact_norm!=?',
                              (candidate.platform, candidate.account, 'confirm', contact_norm)).fetchone())


def suggest(db, contact_norm, candidate, method, evidence, now):
    if declined(db, contact_norm, candidate):
        return
    with db:
        db.execute('INSERT OR IGNORE INTO suggestion VALUES (?,?,?,?,?,?,?,?,?)',
                   (candidate.platform, candidate.account, contact_norm, candidate.handle, candidate.display_name,
                    candidate.bio[:280], method, evidence, now))


def pending(db):
    cur = db.execute(
        'SELECT s.* FROM suggestion s WHERE NOT EXISTS (SELECT 1 FROM identity_override o WHERE o.platform=s.platform '
        'AND o.account=s.account AND o.contact_norm=s.contact_norm)')
    cols = [c[0] for c in cur.description]
    rows = [dict(zip(cols, r)) for r in cur]
    return sorted(rows, key=lambda r: (METHOD_ORDER.index(r['method']), r['found_at']))


def _ranked_ids(db, contact_norm):
    """Review ids of the people with this name: direct-contact and calendar-only people share one id scheme."""
    return [r[0] for r in db.execute(
        "SELECT DISTINCT id FROM contact WHERE source IN ('ranked','calendar-ranked') AND norm=? AND instr(id, ':')=0 ORDER BY id",
        (contact_norm,))]


def _write_decisions(path, decisions):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.watch-decisions-')
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(decisions, f, indent=2, sort_keys=True)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def confirm(db, decisions_path, contact_norm, platform, account, display=None):
    """display is the person's display name, if the owner supplies one; a suggestion's profile name is never used for it."""
    if db.execute("SELECT 1 FROM identity_override WHERE platform=? AND account=? AND decision='confirm' AND contact_norm!=?",
                  (platform, account, contact_norm)).fetchone():
        raise ValueError('This account is already confirmed for a different contact. Undo that decision first.')
    ids = _ranked_ids(db, contact_norm)
    if len(ids) > 1:
        raise ValueError(SHARED_NAME)
    if not ids:
        raise ValueError('No ranked person has this name.')
    path = Path(decisions_path)
    decisions = json.loads(path.read_text()) if path.exists() else {}
    now = db.execute("SELECT strftime('%Y-%m-%dT%H:%M:%S+00:00','now')").fetchone()[0]
    shown = db.execute('SELECT display_name FROM suggestion WHERE platform=? AND account=? AND contact_norm=?',
                       (platform, account, contact_norm)).fetchone()
    with db:
        db.execute('INSERT OR REPLACE INTO identity_override VALUES (?,?,?,?,?)',
                   (platform, account, contact_norm, 'confirm', display))
        if not db.execute('SELECT 1 FROM connection WHERE platform=? AND account=?', (platform, account)).fetchone():
            db.execute('INSERT INTO connection VALUES (?,?,?,?,?,?)',
                       (platform, 'discovered', account, display or (shown and shown[0]) or account, contact_norm, now))
    g.crossref(db)
    decisions[ids[0]] = 'watch'
    _write_decisions(path, decisions)
    return ids[0]


def forget_discovered(db, contact_norm, platform, account):
    """Drop the connection row confirm() created, so an undone or rejected suggestion stops being read. Real connections stay.
    Runs inside the caller's transaction."""
    db.execute("DELETE FROM connection WHERE platform=? AND account=? AND norm=? AND relation='discovered'",
               (platform, account, contact_norm))


def reject(db, contact_norm, platform, account):
    with db:
        db.execute('INSERT OR REPLACE INTO identity_override VALUES (?,?,?,?,?)',
                   (platform, account, contact_norm, 'reject', None))
        forget_discovered(db, contact_norm, platform, account)
    g.crossref(db)


def profile_url(site, account):
    if site == 'facebook':
        u = urlsplit(account)
        if u.scheme == 'https' and u.netloc in ('www.facebook.com', 'facebook.com', 'm.facebook.com'):
            return account
    if site == 'thereal' and account.isdecimal():
        return 'https://hub.thereal.care/people/' + account
    if site == 'tiktok' and re.fullmatch(r'[\w.]+', account, re.ASCII):
        return 'https://www.tiktok.com/@' + quote(account)
    if site == 'youtube' and re.fullmatch(r'[\w.-]+', account, re.ASCII):
        return ('https://www.youtube.com/channel/' if re.fullmatch(r'UC[\w-]{22}', account) else 'https://www.youtube.com/@') + quote(account)
    if site == 'mastodon':
        m = re.fullmatch(r'(\w+)@([a-z0-9.-]+\.[a-z]{2,})', account)
        return f'https://{m[2]}/@{m[1]}' if m else None
    formats = {'linkedin':'https://www.linkedin.com/in/{}/', 'x':'https://x.com/{}',
               'instagram':'https://www.instagram.com/{}/', 'bluesky':'https://bsky.app/profile/{}'}
    if site in formats and re.fullmatch(r'[\w.:-]+', account, re.ASCII):
        return formats[site].format(quote(account, safe=':'))
    return None
