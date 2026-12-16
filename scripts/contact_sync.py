"""Shared graph-update rules for every Last Watch contact rebuild.

One place decides how contacts replace a source, how user name corrections apply, how confirmed
and rejected identity decisions follow a rename, and when a rebuild is too small to trust.
"""
import json
from pathlib import Path

import graph_store as g

MIN_RATIO = 0.9


def apply_corrections(db, rows):
    """rows: {id: name}. Apply stored name corrections.

    Returns (corrected_rows, unneeded_from_norms). Corrections are never deleted automatically: every
    contact source (Beeper on each Mac, the audit) must stop using the old spelling before one could go,
    and a leftover correction is harmless. Remove one in the Matching tab.
    """
    corrections = dict(db.execute('SELECT from_norm, name FROM contact_correction'))
    seen = {g.norm(n) for n in rows.values()}
    unneeded = sorted(k for k in corrections if k not in seen)
    return {i: corrections.get(g.norm(n), n) for i, n in rows.items()}, unneeded


def guard_shrink(source, old_count, new_count, min_ratio=MIN_RATIO):
    if old_count and new_count < old_count * min_ratio:
        raise SystemExit(f'{source} shrank from {old_count} to {new_count}; refusing to replace the graph.')


def replace_source(db, source, rows, min_ratio=MIN_RATIO):
    """Replace one contact source. rows: {id: name}. Returns (old_by_id, renamed pairs)."""
    old = dict(db.execute('SELECT id, name FROM contact WHERE source=?', (source,)))
    guard_shrink(source, len(old), len(rows), min_ratio)
    renamed = sorted({(old[i], rows[i]) for i in old if i in rows and g.norm(old[i]) != g.norm(rows[i])})
    g.ingest_contacts(db, list(rows.items()), source)
    return old, renamed


def settle(db, renamed):
    """Move identity decisions to renamed contacts, re-run cross-reference, report orphans."""
    with db:
        present = {n for (n,) in db.execute('SELECT DISTINCT norm FROM contact')}
        for before, after in renamed:
            b, a = g.norm(before), g.norm(after)
            if b not in present and a in present:
                g.rename_norm(db, b, a)
        orphaned = [tuple(r) for r in db.execute(
            'SELECT platform, account, contact_norm FROM identity_override ORDER BY 1,2,3') if r[2] not in present]
    g.crossref(db)
    return orphaned


def rename_review(review, renames):
    """Update exact old display names in the saved relationship review. Returns changed count."""
    if not review or not Path(review).exists() or not renames:
        return 0
    from build_private_review import store
    data = json.loads(Path(review).read_text())
    mapping = dict(renames)
    changed = 0
    for person in data.get('people', []):
        if person.get('name') in mapping:
            person['name'] = mapping[person['name']]
            changed += 1
    if changed:
        store(Path(review), json.dumps(data, ensure_ascii=False, separators=(',', ':')) + '\n')
    return changed
