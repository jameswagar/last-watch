#!/usr/bin/env python3
"""People you really talk to, who are linked to a network account, but whom nobody has decided to watch.

The daily feed only covers watched people, and the audit's own `suggested` flag looks at one record at a time. A person
whose messages are split across records (iMessage, Messenger, email) never looks strong in any single one, so they can
sit unwatched forever. This groups records by name, adds their evidence up, and lists the people to confirm.

Deterministic and read-only by default. Nothing is watched until you confirm:
  watch_candidates.py --data DIR                  list candidates (writes Review/watch-candidates.json)
  watch_candidates.py --data DIR --new            only candidates not announced before (records them as announced)
  watch_candidates.py --data DIR --apply "Name"   watch these people (one decision on their strongest record, under the refresh lock)

One watch decision covers every record with that name: watchlist.targets() keys people by normalized name.
A same-name pair can be two different people, which is why this asks first.
"""
import argparse
import json
import sqlite3
import sys
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import connected
import discovery
import graph_store as g
from refresh import take_lock, drop_lock

RECENT_MONTHS = 18   # last contact must be this recent
MIN_MONTHS = 2       # months with messages both ways, added across the person's records
DECIDED = ('watch', 'skip', 'later')


def candidates(graph, review, decisions, self_names=frozenset(), today=None, recent_months=RECENT_MONTHS, min_months=MIN_MONTHS):
    today = today or date.today()
    cutoff = (today - timedelta(days=recent_months * 30)).isoformat()
    skip = {g.norm(n) for n in self_names} | connected.dismissed_norms(graph)
    networks, accounts = {}, {}
    for cid, norm in connected._linked(graph):
        found = graph.execute('SELECT DISTINCT platform, account FROM link WHERE contact_id=? AND tier IN (%s)' % ','.join('?' * len(g.AUTO_TIERS)),
                              (cid, *g.AUTO_TIERS)).fetchall()
        networks.setdefault(norm, set()).update(p for p, _ in found)
        accounts.setdefault(norm, set()).update(found)
    groups = {}
    for p in review.get('people', []):
        if connected.has_direct_contact(p):
            groups.setdefault(g.norm(p['name']), []).append(p)
    out = []
    for norm, records in groups.items():
        if norm in skip or norm not in networks or any(decisions.get(r['id']) in DECIDED for r in records):
            continue
        months = sum(r.get('direct_months', 0) for r in records)
        last = max(r['last_contact'] for r in records)
        if months < min_months or last < cutoff:
            continue
        best = max(records, key=lambda r: (r.get('direct_months', 0), r['last_contact'], r['id']))
        out.append({'name': best['name'], 'norm': norm, 'id': best['id'], 'records': len(records), 'direct_months': months,
                    'last_contact': last, 'networks': sorted(networks[norm]), 'accounts': sorted(accounts[norm]), 'already_suggested': any(r.get('suggested') for r in records)})
    return sorted(out, key=lambda c: (-c['direct_months'], c['last_contact'], c['name']))


def apply(db, decisions_path, review, names, value='watch'):
    """Record `value` (watch, later or skip) for the named people. Raises on a name that is not a current candidate,
    so a typo never decides about the wrong person."""
    if value not in DECIDED:
        raise ValueError('decision must be watch, later or skip')
    decisions = json.loads(Path(decisions_path).read_text()) if Path(decisions_path).exists() else {}
    wanted = {g.norm(n) for n in names}
    found = {c['norm']: c for c in candidates(db, review, decisions)}
    missing = sorted(wanted - set(found))
    if missing:
        raise ValueError(f'not a current candidate: {missing}')
    for norm in sorted(wanted):
        decisions[found[norm]['id']] = value
    discovery._write_decisions(decisions_path, decisions)
    return [found[n]['name'] for n in sorted(wanted)]


def announce_new(found, state_path):
    """Candidates not announced before; records them so an unchanged list is silent next time."""
    state = Path(state_path)
    seen = set(json.loads(state.read_text())) if state.exists() else set()
    fresh = [c for c in found if c['norm'] not in seen]
    if fresh:
        state.write_text(json.dumps(sorted(seen | {c['norm'] for c in fresh})))
    return fresh


def render(found):
    lines = []
    for c in found:
        lines.append(f"- {c['name']}: {c['direct_months']} months of messages across {c['records']} record(s), last {c['last_contact']}; "
                     f"{', '.join(c['networks'])}" + (' (already suggested)' if c['already_suggested'] else ''))
    return '\n'.join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--data', type=Path, required=True)
    ap.add_argument('--new', action='store_true')
    ap.add_argument('--apply', nargs='+', metavar='NAME')
    ap.add_argument('--self-name', action='append', default=[])
    a = ap.parse_args(argv)
    review = json.loads((a.data / 'Review/relationship-review.json').read_text())
    decisions_path = a.data / 'Pilot/watch-decisions.json'
    graph_path = a.data / 'graph.db'
    if a.apply:
        lock = a.data / 'Pilot/refresh.lock'
        if not take_lock(lock):
            sys.exit('A refresh holds the lock; nothing was changed.')
        try:
            with closing(g.connect(graph_path)) as db:
                done = apply(db, decisions_path, review, a.apply)
        finally:
            drop_lock(lock)
        print('Now watching: ' + ', '.join(done))
        return 0
    with closing(sqlite3.connect(graph_path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        decisions = json.loads(decisions_path.read_text()) if decisions_path.exists() else {}
        found = candidates(db, review, decisions, frozenset(a.self_name))
    out = a.data / 'Review/watch-candidates.json'
    out.write_text(json.dumps({'count': len(found), 'candidates': found}, indent=1))
    out.chmod(0o600)
    shown = announce_new(found, a.data / 'Pilot/watch-candidates-announced.json') if a.new else found
    if shown:
        print(f'{len(shown)} {"new " if a.new else ""}people you message and are linked to a network but are not watched (nothing is watched until you confirm):')
        print(render(shown))
    return 0


if __name__ == '__main__':
    sys.exit(main())
