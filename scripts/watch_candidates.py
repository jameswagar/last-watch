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
import settings

RECENT_MONTHS = 18   # last contact must be this recent
MIN_MONTHS = 2       # months with messages both ways, added across the person's records
DECIDED = ('watch', 'skip', 'later')  # Not now is saved with its day, "later:2026-12-28", because it ends
LATER_DAYS = settings.FIELDS['not_now_days'].default


def ended(decision, today, later_days):
    """Whether a Not now has run out. One saved without a day (before days were kept) has."""
    kind, _, day = (decision or '').partition(':')
    return kind == 'later' and (not day or date.fromisoformat(day) + timedelta(days=later_days) <= today)


def stands(decision, today, later_days):
    return (decision or '').partition(':')[0] in DECIDED and not ended(decision, today, later_days)


def candidates(graph, review, decisions, self_names=frozenset(), today=None, recent_months=RECENT_MONTHS, min_months=MIN_MONTHS,
               later_days=LATER_DAYS):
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
        if norm in skip or norm not in networks or any(stands(decisions.get(r['id']), today, later_days) for r in records):
            continue
        months = sum(r.get('direct_months', 0) for r in records)
        last = max(r['last_contact'] for r in records)
        if months < min_months or last < cutoff:
            continue
        best = max(records, key=lambda r: (r.get('direct_months', 0), r['last_contact'], r['id']))
        out.append({'name': best['name'], 'norm': norm, 'id': best['id'], 'records': len(records), 'direct_months': months,
                    'last_contact': last, 'networks': sorted(networks[norm]), 'accounts': sorted(accounts[norm]), 'already_suggested': any(r.get('suggested') for r in records)})
    return sorted(out, key=lambda c: (-c['direct_months'], c['last_contact'], c['name']))


def apply(db, decisions_path, review, names, value='watch', today=None, later_days=LATER_DAYS):
    """Record `value` (watch, later or skip) for the named people. Raises on a name that is not a current candidate,
    so a typo never decides about the wrong person."""
    today = today or date.today()
    if value not in DECIDED:
        raise ValueError('decision must be watch, later or skip')
    decisions = json.loads(Path(decisions_path).read_text()) if Path(decisions_path).exists() else {}
    wanted = {g.norm(n) for n in names}
    found = {c['norm']: c for c in candidates(db, review, decisions, today=today, later_days=later_days)}
    missing = sorted(wanted - set(found))
    if missing:
        raise ValueError(f'not a current candidate: {missing}')
    for p in review.get('people', []):  # a Not now that ran out gives way to the new answer
        if g.norm(p['name']) in wanted and ended(decisions.get(p['id']), today, later_days):
            del decisions[p['id']]
    for norm in sorted(wanted):
        decisions[found[norm]['id']] = f'later:{today.isoformat()}' if value == 'later' else value
    discovery._write_decisions(decisions_path, decisions)
    return [found[n]['name'] for n in sorted(wanted)]


def undo(decisions_path, review, norm, value):
    """Take back one decision just made. Raises unless exactly one of the person's records carries `value`, so an
    older or different decision is never removed."""
    decisions = json.loads(Path(decisions_path).read_text()) if Path(decisions_path).exists() else {}
    ids = [p['id'] for p in review.get('people', []) if g.norm(p['name']) == norm and (decisions.get(p['id']) or '').partition(':')[0] == value]
    if value not in DECIDED or len(ids) != 1:
        raise ValueError('that decision is no longer there to undo')
    del decisions[ids[0]]
    discovery._write_decisions(decisions_path, decisions)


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
    ap.add_argument('--not-now-days', type=int, help='Offer someone again this many days after Not now (default: Settings)')
    options = {'not_now_days': 'not_now_days'}
    settings.bind(ap, options)
    a = ap.parse_args(argv)
    settings.resolve(ap, a, a.data, options)
    review = json.loads((a.data / 'Review/relationship-review.json').read_text())
    decisions_path = a.data / 'Pilot/watch-decisions.json'
    graph_path = a.data / 'graph.db'
    if a.apply:
        from refresh import take_lock, drop_lock  # refresh imports watchlist, which imports this module
        lock = a.data / 'Pilot/refresh.lock'
        if not take_lock(lock):
            sys.exit('A refresh holds the lock; nothing was changed.')
        try:
            with closing(g.connect(graph_path)) as db:
                done = apply(db, decisions_path, review, a.apply, later_days=a.not_now_days)
        finally:
            drop_lock(lock)
        print('Now watching: ' + ', '.join(done))
        return 0
    with closing(sqlite3.connect(graph_path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        decisions = json.loads(decisions_path.read_text()) if decisions_path.exists() else {}
        found = candidates(db, review, decisions, frozenset(a.self_name), later_days=a.not_now_days)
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
