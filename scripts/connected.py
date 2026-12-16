"""Who you talk to but are not connected with on any network."""
from datetime import date, timedelta

import graph_store as g


def _linked(graph):
    marks = ','.join('?' * len(g.AUTO_TIERS))
    return graph.execute(
        f"SELECT DISTINCT c.id, c.norm FROM link l JOIN connection n ON n.platform = l.platform AND n.account = l.account "
        f"JOIN contact c ON c.id = l.contact_id WHERE l.tier IN ({marks}) AND n.relation != 'discovered'",
        g.AUTO_TIERS).fetchall()


def connected_norms(graph):
    return {norm for _, norm in _linked(graph)}


def not_connected(graph, review, decisions, self_names=frozenset()):
    skip = {g.norm(n) for n in self_names}
    rows = _linked(graph)
    have = {norm for _, norm in rows}
    ids = {cid for cid, _ in rows}
    for cid, _ in rows:  # alias rows are '<review id>:<alias>'
        ids.update(cid[:i] for i, c in enumerate(cid) if c == ':')
    out = []
    for p in review.get('people', []):
        norm = g.norm(p['name'])
        if not p.get('first_contact') or decisions.get(p['id']) == 'skip' or norm in skip or norm in have or p['id'] in ids:
            continue
        out.append({'id': p['id'], 'name': p['name'], 'norm': norm,
                    'first_contact': p['first_contact'], 'last_contact': p.get('last_contact')})
    return sorted(out, key=lambda p: (_neg(p['first_contact']), p['name']))


def _neg(day):
    return tuple(-ord(c) for c in day)


def is_new(person, today, new_days=30):
    first = person.get('first_contact')
    return bool(first) and date.fromisoformat(first) >= today - timedelta(days=new_days)
