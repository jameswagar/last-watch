"""Render a private Last Watch onboarding review from a local audit snapshot."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo


def store(path, text):
    with NamedTemporaryFile(dir=path.parent, mode='w', encoding='utf-8', delete=False) as f:
        tmp = Path(f.name)
        f.write(text)
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def apply_social_graph(people, graph):
    """Project collector-confirmed identities and direct followed-account edges."""
    def key(row, field):
        return row['platform'], row[field]

    accounts = {key(row, 'id'): row['handle'] for row in graph['accounts']}
    following = {key(row, 'account') for row in graph['following']}
    owners = {}
    for row in graph['matches']:
        account, person = key(row, 'account'), row['person']
        if account not in accounts or person not in people or owners.get(account, person) != person:
            raise ValueError('Invalid or ambiguous confirmed social account match')
        owners[account] = person
        platforms = people[person]['social']
        if account[0] not in platforms:
            platforms.append(account[0])

    edges = defaultdict(lambda: defaultdict(set))
    order = ('tagged', 'replied', 'commented', 'quoted')
    for row in graph['interactions']:
        actor, target, kind = key(row, 'actor'), key(row, 'target'), row['kind']
        if actor == target or kind not in order:
            continue
        pairs = [(target, actor)] if kind == 'tagged' else [(target, actor), (actor, target)]
        for subject, peer in pairs:
            if subject in owners and peer in following and peer in accounts and owners.get(peer) != owners[subject]:
                edges[owners[subject]][peer].add(kind)
    for person, related in edges.items():
        people[person]['related'] = [dict(platform=platform, account=accounts[platform, ident],
            signals=[kind for kind in order if kind in kinds])
            for (platform, ident), kinds in sorted(related.items())]


def write_review(out, doc):
    """Write relationship-review.json and onboarding-review.html atomically into a private (0700) directory."""
    # JSON goes into a data island, not executable source. Prevent a name from closing that element.
    payload=json.dumps(doc,ensure_ascii=False,separators=(',',':')).replace('<',r'\u003c')
    template=(Path(__file__).resolve().parents[1]/'onboarding.html').read_text()
    marker='<script type="application/json" id="initial-review">null</script>'
    if template.count(marker)!=1:
        raise ValueError('Expected one onboarding data island')
    page=template.replace(marker,marker.replace('>null<','>'+payload+'<'))
    out.mkdir(mode=0o700,parents=True,exist_ok=True)
    if out.stat().st_mode & 0o077:
        raise ValueError('Private review output directory must be mode 0700')
    store(out/'relationship-review.json',payload+'\n')
    store(out/'onboarding-review.html',page)


def mark_uncertain(people):
    """Flag records whose display name appears more than once: same name is not proof of one person."""
    multiplicity = Counter(p['name'].casefold() for p in people.values())
    for r in people.values():
        r['identity_uncertain'] = multiplicity[r['name'].casefold()] > 1


def build_people(direct, calendar, end, self_names=()):
    """Review records from ranked direct-contact rows and calendar rows (deterministic). self_names (you) are left out."""
    local_day = lambda ts: datetime.fromtimestamp(ts, ZoneInfo('America/Los_Angeles')).date().isoformat()
    people = {}
    for pos, r in enumerate(direct):
        people[r['id']] = {'id':r['id'], 'name':r['n'], 'direct_months':r['bilateral_months'],
                           'first_contact_source':r.get('first_source'), 'email_name':r.get('email_name'),
                           'first_contact_mailboxes':r.get('first_mailboxes', []),
                           'first_contact':r['first'], 'last_contact':r['last'], 'social':list(r['social']),
                           'meetings':0, 'small_series':0,
                           'suggested':(pos < 12 and r['recent'] > 0) or (bool(r['social']) and r['recent'] > 0 and r['bilateral_months'] >= 2)}
    for pos, r in enumerate(calendar):
        c = people.setdefault(r['id'], {'id':r['id'],'name':r['name'],'direct_months':0,'social':[], 'suggested':False})
        c.update(meetings=r['meetings'], small_series=r['small_series'], last_meeting=r['last_meeting'])
        if not c.get('first_contact') or r['first_meeting'] < c['first_contact']:
            c['first_contact'] = r['first_meeting']
            c['first_contact_source'] = 'Calendar'
            c.pop('first_contact_mailboxes', None)
        if pos < 15 and r['small_series'] >= 8 and r['last_meeting'] >= local_day(end-365*86400):
            c['suggested'] = True
    for key in list(people):
        if people[key]['name'].casefold().strip() in {'t-mobile', 'events calendar', *(n.casefold().strip() for n in self_names)}:
            del people[key]
    return people


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--audit', type=Path, required=True)
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--reported-sign-in', action='append', default=[], help='Site ID explicitly reported signed in; not a verified session')
    p.add_argument('--social-graph', type=Path, help='Private snapshot of confirmed matches, following and observed interactions')
    p.add_argument('--self-name', action='append', default=[], help='Your own name as it appears in contacts; never listed (repeat)')
    args = p.parse_args()
    read = lambda name: json.loads((args.audit / name).read_text())
    direct, calendar = read('ranked.json'), read('calendar-ranked.json')
    start, end = map(int, (args.audit / 'window').read_text().split())
    local_day = lambda ts: datetime.fromtimestamp(ts, ZoneInfo('America/Los_Angeles')).date().isoformat()
    people = build_people(direct, calendar, end, args.self_name)
    if args.social_graph:
        apply_social_graph(people, json.loads(args.social_graph.read_text()))
    mark_uncertain(people)
    cal = read('calendar-production.json')
    notes = [f'{local_day(start)} to {local_day(end)} Pacific. Snapshot of available archives, not guaranteed full history.',
             'Beeper messages and mail archives. Only direct, two-way contact is shown as a relationship signal; no message bodies are included.',
             f'{len({m["event"] for m in cal["meetings"]}):,} qualifying scheduled meetings across {cal["counts"]["completed_calendars"]} readable calendars. Calendar entries do not prove attendance.',
             'Facebook Messenger and Instagram DM evidence identifies a messaging account, not necessarily a readable feed or a verified cross-network identity.',
             'Related-account evidence is limited to the imported social snapshot.' if args.social_graph else 'Related accounts not scanned: no verified following and interaction snapshot is available.',
             'Supplemental Gmail audits with failed or pending rows were not used in the ranking.']
    doc={'schema_version':1,'summary':notes,'reported_sign_ins':sorted(set(args.reported_sign_in)),'people':list(people.values())}
    write_review(args.out, doc)
    print(f'{len(people)} candidate records, {sum(r["suggested"] for r in people.values())} suggested')


if __name__=='__main__':
    main()
