"""Dismissed posts: hidden everywhere, findable for a limited number of days. Keyed by post (platform + URL), never by person.

The Matching listener writes them; the daily pilot run honours and prunes them. Both use the history database."""
import re
from datetime import timedelta

from last_watch import iso, valid_web

SCHEMA = 'CREATE TABLE IF NOT EXISTS dismissed (platform TEXT, url TEXT, name TEXT, at TEXT, PRIMARY KEY(platform, url))'
DEFAULT_DAYS = 30


def _check(platform, url, name=''):
    if not re.fullmatch(r'[a-z]{1,20}', platform or '') or len(url) > 1000 or not valid_web(url) or len(name) > 200:
        raise ValueError('Not a dismissable post')


def dismiss(db, platform, url, name, now):
    """Dismiss one post. Dismissing it again keeps the first time, so the retention clock doesn't restart."""
    _check(platform, url, name)
    with db:
        db.execute(SCHEMA)
        db.execute('INSERT OR IGNORE INTO dismissed VALUES (?,?,?,?)', (platform, url, name, iso(now)))


def restore(db, platform, url):
    _check(platform, url)
    with db:
        db.execute(SCHEMA)
        db.execute('DELETE FROM dismissed WHERE platform=? AND url=?', (platform, url))


def dismiss_many(db, posts, now):
    """Dismiss several (platform, url, name) posts in one transaction: all are saved or none."""
    for platform, url, name in posts:
        _check(platform, url, name)
    with db:
        db.execute(SCHEMA)
        db.executemany('INSERT OR IGNORE INTO dismissed VALUES (?,?,?,?)', [(p, u, n, iso(now)) for p, u, n in posts])


def restore_many(db, posts):
    for platform, url, *_ in posts:
        _check(platform, url)
    with db:
        db.execute(SCHEMA)
        db.executemany('DELETE FROM dismissed WHERE platform=? AND url=?', [(p, u) for p, u, *_ in posts])


def listed(db):
    """{(platform, url): dismissed-at ISO time}. A database that never had a dismissal has none."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='dismissed'").fetchone():
        return {}
    return {(p, u): at for p, u, at in db.execute('SELECT platform, url, at FROM dismissed ORDER BY at DESC, platform, url')}


def prune(db, now, days=DEFAULT_DAYS):
    """Forget dismissals older than days; returns how many were removed."""
    with db:
        db.execute(SCHEMA)
        return db.execute('DELETE FROM dismissed WHERE at < ?', (iso(now - timedelta(days=days)),)).rowcount
