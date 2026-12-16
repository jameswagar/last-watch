"""User name corrections: fix a contact's spelling once and keep it fixed across every rebuild.

A correction maps the old spelling (normalized) to the right display name. Rebuilds apply it to every
contact source, so Beeper or the audit restoring the old spelling cannot undo it.
"""
import json
from pathlib import Path

import contact_sync as cs
import graph_store as g

MAX_NAME = 120


def clean(name):
    name = ' '.join((name or '').split())
    if not name or len(name) > MAX_NAME or any(ord(c) < 32 for c in name):
        raise ValueError('Enter a name of at most 120 characters.')
    if len(g.norm(name).split()) < 2:
        raise ValueError('A name needs at least two words, like the contacts Last Watch tracks.')
    return name


def listing(db):
    return db.execute('SELECT c.from_norm, c.name, (SELECT COUNT(*) FROM contact WHERE norm=c.from_norm), COALESCE(c.from_name, c.from_norm) '
                      'FROM contact_correction c ORDER BY c.name').fetchall()


def names(db):
    return [n for (n,) in db.execute('SELECT DISTINCT name FROM contact ORDER BY name')]


def apply(db, wrong, right, review=None):
    """Rename every contact spelled `wrong` to `right`, remember it, and move its identity decisions."""
    wrong, right = clean(wrong), clean(right)
    old, new = g.norm(wrong), g.norm(right)
    if old == new:
        raise ValueError('That spelling normalizes to the same name; there is nothing to correct.')
    present = [r[0] for r in db.execute('SELECT DISTINCT name FROM contact WHERE norm=?', (old,))]
    if not present:
        raise ValueError(f'No contact named {wrong} exists. Pick the spelling as it appears in Last Watch.')
    if db.execute('SELECT 1 FROM contact WHERE norm=?', (new,)).fetchone():
        raise ValueError(f'{right} already exists as a different contact. Correcting would merge two people.')
    clash = db.execute('SELECT from_norm FROM contact_correction WHERE from_norm=?', (old,)).fetchone()
    if clash:
        raise ValueError(f'{wrong} already has a correction. Remove it first to change it.')
    with db:
        db.execute('INSERT INTO contact_correction (from_norm, name, from_name) VALUES (?,?,?)', (old, right, wrong))
        db.execute('UPDATE contact SET name=?, norm=? WHERE norm=?', (right, new, old))
        g.rename_norm(db, old, new)
    g.crossref(db)
    return cs.rename_review(review, [(n, right) for n in present])


def remove(db, from_norm):
    """Stop applying a correction. Names already rewritten change back on the next rebuild if the source
    still has the old spelling."""
    with db:
        if db.execute('DELETE FROM contact_correction WHERE from_norm=?', (from_norm,)).rowcount != 1:
            raise ValueError('That correction no longer exists. Reload and try again.')


def review_path(graph):
    return Path(graph).parent / 'Review/relationship-review.json'
