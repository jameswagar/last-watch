"""Deterministic relationship ranking from extractor datasets and calendar meetings.

Pure functions: no network, no files except the optional identity ledger passed in as a dict.
Review IDs stay stable across rebuilds because the ledger maps every identity key a person was
ever seen under to the ID first assigned to them.
"""
import hashlib
import math
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone

from relationship_extract import generic

PHONE_OR_HANDLE = re.compile(r'^[@+]?\d{4,}|^\+\d|^[#@!]\w+:')

ROLE_MAILBOX = re.compile(
    r'^(?:tickets?|help[._-]?(?:desk|center)|customer[._-]?(?:care|service|success|support)'
    r'|service[._-]?desk|invoices?|orders?|reservations?)(?:$|[._+-]|\d)',
    re.IGNORECASE,
)
ROLE_LABEL = re.compile(
    r'(?:^|\s)(?:support|help[ -]?desk|service desk|customer (?:care|service|success|support)'
    r'|billing|ticketing|notifications|inc|llc|ltd|corp|corporation|gmbh)(?: team)?[.!]?$',
    re.IGNORECASE,
)


def role_email_keys(datasets):
    """Shared mailboxes and organization labels in saved email headers."""
    names = defaultdict(set)
    for dataset in datasets:
        for key, peer in dataset['peers'].items():
            if key.startswith('email:'):
                names[key].update(name.strip() for name in peer['names'] if name.strip())
    excluded = set()
    for key, labels in names.items():
        address = key.removeprefix('email:')
        local, _, domain = address.partition('@')
        if (generic(address) or ROLE_MAILBOX.match(local)
                or domain.casefold().endswith(('.zendesk.com', '.freshdesk.com', '.helpscoutapp.com'))
                or (labels and all(ROLE_LABEL.search(label) for label in labels))):
            excluded.add(key)
    return excluded


def default_id(root):
    return hashlib.sha256(('last-watch-review:' + root).encode()).hexdigest()[:24]


def merge_meetings(calendars):
    """Union meetings from several calendar documents by event id."""
    meetings = {}
    for doc in calendars:
        for m in doc['meetings']:
            cur = meetings.setdefault(m['event'], dict(m, peers={}))
            cur['peers'].update(m['peers'])
            cur['group'] = cur['group'] or m['group']
    return meetings


def rank(datasets, calendars, start, end, ledger=None, decided=frozenset()):
    """Return (direct_rows, calendar_rows, ledger_updates, notes).

    ledger: {identity key -> review id}. decided: review ids that already carry a user decision;
    when two decided people merge, the smaller id wins and a note is emitted.
    """
    excluded_mail = role_email_keys(datasets)
    ledger = dict(ledger or {})
    uf = {}

    def find(x):
        if x not in uf:
            uf[x] = x
        while uf[x] != x:
            uf[x] = uf[uf[x]]
            x = uf[x]
        return x

    def merge(x, y):
        a, b = sorted((find(x), find(y)))
        uf[b] = a

    for ds in datasets:
        for key, p in ds['peers'].items():
            if key in excluded_mail:
                continue
            find(key)
            for a in p['aliases']:
                if a not in excluded_mail:
                    merge(key, a)
    groups = defaultdict(lambda: {'names': Counter(), 'keys': set(), 'days': [set(), set()], 'months': [set(), set()],
                                  'nets': Counter(), 'event_ct': [0, 0], 'latest': 0, 'earliest': 0, 'recent': 0,
                                  'social': Counter(), 'acct': set(), 'email_names': Counter()})
    for ds in datasets:
        for key, p in ds['peers'].items():
            if key in excluded_mail:
                continue
            g = groups[find(key)]
            g['names'].update(p['names'])
            if key.startswith('email:'):
                g['email_names'].update(p['names'])
            g['keys'].add(key)
            g['acct'].update(a for a in p['aliases'] if a not in excluded_mail)
    unique = {}
    mailboxes = defaultdict(set)
    for ds in datasets:
        account = ds.get('coverage', {}).get('account')
        for event in ds['events']:
            eid, key, ts, dr, net = event[:5]
            if key in excluded_mail:
                continue
            root = find(key)
            if net == 'Email':
                mailbox = event[5] if len(event) > 5 else account
                if mailbox:
                    mailboxes[eid, root].add(mailbox)
            old = unique.setdefault(eid, event)
            if find(old[1]) != root:
                unique[eid] = min(old, event, key=lambda x: (x[3], x[1]))
    for event in unique.values():
        eid, key, ts, dr, net = event[:5]
        root = find(key)
        g = groups[root]
        dt = datetime.fromtimestamp(ts, timezone.utc)
        g['days'][dr].add(dt.date().isoformat())
        g['months'][dr].add(dt.strftime('%Y-%m'))
        g['nets'][net] += 1
        g['event_ct'][dr] += 1
        g['latest'] = max(g['latest'], ts)
        if not g['earliest'] or (ts, net, eid) < (g['earliest'], g['first_source'], g['first_event']):
            g['earliest'], g['first_source'], g['first_event'] = ts, net, eid
            g['first_mailboxes'] = sorted(mailboxes.get((eid, root), ()))
        if end - ts < 365 * 86400:
            g['recent'] += 1
        if net in ('Facebook Messenger', 'Instagram DM'):
            g['social'][net] += 1

    meetings = merge_meetings(calendars)
    for m in meetings.values():
        seen = set()
        for addr, name in m['peers'].items():
            k = find('email:' + addr)
            if k in seen:
                continue
            seen.add(k)
            g = groups[k]
            g.setdefault('meeting_ids', set()).add(m['event'])
            if not m['group']:
                g.setdefault('small_meeting_ids', set()).add(m['event'])
                g.setdefault('small_meeting_series', set()).add(m.get('series', m['event']))
            g['last_meeting'] = max(g.get('last_meeting', 0), m['at'])
            g['first_meeting'] = min(g.get('first_meeting', m['at']), m['at'])
            if not m['group']:
                g['first_small'] = min(g.get('first_small', m['at']), m['at'])
            if name:
                g.setdefault('meeting_names', Counter())[name] += 1
            g.setdefault('calendar_addresses', set()).add(addr)

    members = defaultdict(list)
    for x in list(uf):
        members[find(x)].append(x)

    notes = [f'Excluded {len(excluded_mail)} shared or organization email identities.'] if excluded_mail else []
    claimed, updates, by_root = set(), {}, {}

    def review_id(root):
        if root in by_root:
            return by_root[root]
        keys = sorted(members.get(root, [root]))
        known = Counter(ledger[k] for k in keys if k in ledger)
        pool = [i for i in known if i not in claimed]
        if pool:
            pool.sort(key=lambda i: (i not in decided, -known[i], i))
            chosen = pool[0]
            others = [i for i in pool[1:] if i in decided]
            if chosen in decided and others:
                notes.append('merged people both have decisions: kept %s, %s' % (chosen, ', '.join(others)))
        else:
            chosen = default_id(root)
            while chosen in claimed:
                chosen = default_id(chosen)
        claimed.add(chosen)
        by_root[root] = chosen
        for k in keys:
            updates[k] = chosen
        return chosen

    rows = []
    for key, g in sorted(groups.items(), key=lambda kv: kv[0]):
        if not g['latest'] or not g['names']:
            continue
        kept = [n for n, _ in g['names'].most_common() if not PHONE_OR_HANDLE.match(n) and '@' not in n and len(n.strip()) > 1]
        if not kept:
            continue
        name = kept[0]
        email_name = next((n for n, _ in g['email_names'].most_common() if n in kept), None)
        dm = sum(n for k, n in g['nets'].items() if k != 'Email')
        a, b = map(len, g['days'])
        ma, mb = map(len, g['months'])
        both_months = len(g['months'][0] & g['months'][1])
        recency = (end - g['latest']) / 86400
        if min(a, b) < 1:
            continue
        score = (2.6 * math.log1p(min(a, b)) + 1.7 * math.log1p(both_months)
                 + 1.0 * math.log1p(len(g['months'][0] | g['months'][1])) + (1.2 if dm else 0)
                 + (0.6 if len(g['nets']) > 1 else 0) + (0.8 if recency <= 90 else 0))
        rows.append({'_key': key, 'n': name, 'aliases': kept, 'score': round(score, 2), 'days': [a, b],
                     'months': [ma, mb], 'bilateral_months': both_months, 'events': g['event_ct'],
                     'recent': g['recent'],
                     'first_source': g['first_source'], 'email_name': email_name,
                     'first_mailboxes': g['first_mailboxes'],
                     'first': datetime.fromtimestamp(g['earliest'], timezone.utc).date().isoformat(),
                     'last': datetime.fromtimestamp(g['latest'], timezone.utc).date().isoformat(),
                     'net': dict(g['nets']), 'social': dict(g['social']), 'identity_count': len(g['keys']),
                     'meetings': len(g.get('meeting_ids', [])), 'small_meetings': len(g.get('small_meeting_ids', []))})
    rows.sort(key=lambda r: (-r['score'], r['n'], r['_key']))
    for r in rows:
        r['id'] = review_id(r.pop('_key'))

    calendar_rows = []
    for key, g in sorted(groups.items(), key=lambda kv: kv[0]):
        if not g.get('meeting_ids'):
            continue
        pool = g['names'].most_common() or g.get('meeting_names', Counter()).most_common() or [(min(g['calendar_addresses']), 1)]
        calendar_rows.append({'_key': key, 'name': pool[0][0], 'meetings': len(g['meeting_ids']),
                              'small_meetings': len(g.get('small_meeting_ids', [])),
                              'small_series': len(g.get('small_meeting_series', [])),
                              'messages': sum(g['event_ct']),
                              'first_meeting': datetime.fromtimestamp(g.get('first_small', g['first_meeting']), timezone.utc).date().isoformat(),
                              'last_meeting': datetime.fromtimestamp(g['last_meeting'], timezone.utc).date().isoformat()})
    calendar_rows.sort(key=lambda r: (-r['small_series'], -r['small_meetings'], -r['meetings'], r['name'], r['_key']))
    for r in calendar_rows:
        r['id'] = review_id(r.pop('_key'))
    return rows, calendar_rows, updates, notes
