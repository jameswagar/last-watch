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


def dismissed_norms(graph):
    if not graph.execute("SELECT 1 FROM sqlite_master WHERE name='matching_dismissal' AND type='table'").fetchone():
        return set()
    return {norm for norm, in graph.execute('SELECT contact_norm FROM matching_dismissal')}


def has_direct_contact(person):
    """Ranked direct rows require messages in both directions and have a last_contact date."""
    return bool(person.get('last_contact'))


def matching_norms(graph, review):
    direct = {p['id']: g.norm(p['name']) for p in review.get('people', []) if has_direct_contact(p)}
    aliases = {norm for cid, norm in graph.execute("SELECT id, norm FROM contact WHERE source='ranked'")
               if cid.split(':', 1)[0] in direct}
    return set(direct.values()) | aliases


def not_connected(graph, review, decisions, self_names=frozenset()):
    skip = {g.norm(n) for n in self_names} | dismissed_norms(graph)
    rows = _linked(graph)
    have = {norm for _, norm in rows}
    ids = {cid for cid, _ in rows}
    for cid, _ in rows:  # alias rows are '<review id>:<alias>'
        ids.update(cid[:i] for i, c in enumerate(cid) if c == ':')
    out = []
    for p in review.get('people', []):
        norm = g.norm(p['name'])
        if not has_direct_contact(p) or not p.get('first_contact') or decisions.get(p['id']) == 'skip' or norm in skip or norm in have or p['id'] in ids:
            continue
        out.append({'id': p['id'], 'name': p['name'], 'norm': norm,
                    'first_contact': p['first_contact'], 'last_contact': p.get('last_contact')})
    return sorted(out, key=lambda p: (_neg(p['first_contact']), p['name']))


def _neg(day):
    return tuple(-ord(c) for c in day)


def closeness(review, today):
    """How close each person is, 0..1, from message history: half how many months you wrote each other (24 or more is
    full marks), half how recently (halves every 180 days). A person's records are added up by name."""
    months, last = {}, {}
    for p in review.get('people', []):
        if has_direct_contact(p):
            norm = g.norm(p['name'])
            months[norm] = months.get(norm, 0) + p.get('direct_months', 0)
            last[norm] = max(last.get(norm, ''), p['last_contact'])
    return {norm: 0.5 * min(months[norm], 24) / 24
            + 0.5 * 0.5 ** (max((today - date.fromisoformat(last[norm][:10])).days, 0) / 180) for norm in months}


def is_new(person, today, new_days=30):
    first = person.get('first_contact')
    return bool(first) and date.fromisoformat(first) >= today - timedelta(days=new_days)
