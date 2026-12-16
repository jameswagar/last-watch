"""Weekly rebuild of the Beeper contact source in the Last Watch graph.

Reads participant names read-only from a Beeper index.db and replaces only the
`beeper-all` contact source. Other sources (relationship audit) are untouched.
Confirmed/rejected identity decisions follow a contact that was renamed upstream
and are reported, never deleted, when their contact disappears.
"""
import argparse
from contextlib import closing
from pathlib import Path
import sqlite3

import contact_sync as cs
import graph_store as g
from refresh import drop_lock, take_lock

SOURCE = 'beeper-all'
MIN_RATIO = cs.MIN_RATIO
rename_review = cs.rename_review


def read_beeper(index):
    index = Path(index)
    if not index.is_file():
        raise SystemExit(f'Beeper index not found: {index}')
    uri = index.resolve().as_uri() + '?mode=ro'
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=30)) as db:
            rows = db.execute("SELECT id, full_name FROM participants WHERE is_self=0 AND full_name IS NOT NULL "
                              "ORDER BY room_id, id").fetchall()
    except sqlite3.Error as exc:
        raise SystemExit(f'Cannot read Beeper index: {exc}')
    contacts = {}
    for ident, name in rows:
        name = name.strip()
        if len(g.norm(name).split()) >= 2:
            contacts.setdefault(ident, name)
    return contacts


def run(graph, index, lock, review=None, min_ratio=MIN_RATIO):
    new = read_beeper(index)
    if not take_lock(lock):
        raise SystemExit('A refresh is running; try the contact rebuild again after it finishes.')
    try:
        with closing(g.connect(graph)) as db:
            new, unneeded = cs.apply_corrections(db, new)
            old, renamed = cs.replace_source(db, SOURCE, new, min_ratio)
            orphaned = cs.settle(db, renamed)
        reviewed = cs.rename_review(review, renamed)
    finally:
        drop_lock(lock)
    return {'contacts': len(new), 'added': len(set(new) - set(old)), 'removed': len(set(old) - set(new)),
            'renamed': renamed, 'unneeded_corrections': unneeded, 'orphaned': orphaned, 'review_names_updated': reviewed}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--data', type=Path, required=True)
    p.add_argument('--beeper-index', type=Path, required=True)
    a = p.parse_args()
    s = run(a.data / 'graph.db', a.beeper_index, a.data / 'Pilot/refresh.lock', a.data / 'Review/relationship-review.json')
    print(f"contacts {s['contacts']} added {s['added']} removed {s['removed']} renamed {len(s['renamed'])} "
          f"review-names {s['review_names_updated']}")
    for before, after in s['renamed']:
        print(f'rename {before} -> {after}')
    for row in s['orphaned']:
        print('WARNING decision has no matching contact: ' + ' '.join(row))


if __name__ == '__main__':
    main()
