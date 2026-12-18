"""Snoozed people: every post of theirs is hidden, and kept out of highlights and the email, until the snooze ends.
Keyed by the person id the dashboard groups by. When it ends, everything they posted comes back.

The Matching listener writes them; the daily pilot run honours and prunes them. Both use the history database."""
from datetime import timedelta

from last_watch import iso

SCHEMA = 'CREATE TABLE IF NOT EXISTS snoozed (person TEXT PRIMARY KEY, name TEXT, until TEXT, at TEXT)'
DAYS = (7, 14, 30)


def _check(person, name=''):
    if not isinstance(person, str) or not 0 < len(person) <= 200 or len(name) > 200:
        raise ValueError('Not a snoozable person')


def snooze(db, person, name, days, now):
    """Snooze a person for days from now; snoozing again replaces the end. Returns the end as an ISO time."""
    _check(person, name)
    if type(days) is not int or days not in DAYS:
        raise ValueError('Snooze for 7, 14 or 30 days')
    now = now.replace(microsecond=0)  # whole seconds, so every reader parses the same time
    until = iso(now + timedelta(days=days))
    with db:
        db.execute(SCHEMA)
        db.execute('INSERT OR REPLACE INTO snoozed VALUES (?,?,?,?)', (person, name, until, iso(now)))
    return until


def unsnooze(db, person):
    _check(person)
    with db:
        db.execute(SCHEMA)
        db.execute('DELETE FROM snoozed WHERE person=?', (person,))


def active(db, now):
    """{person: until ISO time} for snoozes that have not ended."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='snoozed'").fetchone():
        return {}
    return dict(db.execute('SELECT person, until FROM snoozed WHERE until > ? ORDER BY person', (iso(now),)))


def prune(db, now):
    """Forget snoozes that have ended; returns how many were removed."""
    with db:
        db.execute(SCHEMA)
        return db.execute('DELETE FROM snoozed WHERE until <= ?', (iso(now),)).rowcount
