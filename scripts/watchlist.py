"""Bounded direct-profile sampling for saved Watch decisions."""
import argparse
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
from urllib.parse import urlsplit, parse_qs

import fb_context
import fb_time
import graph_store
import last_watch as lw
import settings

ROOT = Path(__file__).resolve().parent
NETWORKS = ('facebook', 'instagram', 'bluesky', 'linkedin', 'x', 'tiktok')
BROWSER_NETWORKS = ('instagram', 'linkedin', 'x', 'tiktok')  # read by browser_collector.mjs; accounts come from the graph, Instagram's also from Beeper


def read_db(path):
    return sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)


def fb_key(url):
    u = urlsplit(url)
    if u.scheme != 'https' or u.hostname not in ('facebook.com', 'www.facebook.com', 'm.facebook.com') or u.username or u.password:
        return None
    path = u.path.rstrip('/').casefold()
    if path == '/profile.php':
        ids = parse_qs(u.query).get('id', [])
        return 'id:' + ids[0] if len(ids) == 1 and ids[0].isdigit() else None
    return path if path.count('/') == 1 and path else None


def account_key(platform, account):
    """The key a post's actor is stored under: Facebook profile URLs collapse to their path or id."""
    return fb_key(account) if platform == 'facebook' else account


def targets(review, decisions, graph, beeper):
    people = {}
    names = graph_store.display_names(graph)
    for item in review['people']:
        if decisions.get(item['id']) == 'watch':
            identity = graph_store.norm(item['name'])
            people.setdefault(identity, names.get(identity, item['name']))
    links = defaultdict(set)
    for site, account, identity, tier in graph.execute('''SELECT DISTINCT l.platform,l.account,c.norm,l.tier FROM link l JOIN contact c ON c.id=l.contact_id
          WHERE l.platform IN ('facebook','bluesky','linkedin','x','instagram','tiktok')'''):
        if tier not in graph_store.AUTO_TIERS:
            continue
        if identity in people:
            links[identity, site].add(account)
    for name, username in beeper.execute('''SELECT DISTINCT p.full_name,i.identifier FROM participant_identifiers i
        JOIN participants p ON p.account_id=i.account_id AND p.id=i.participant_id
        WHERE p.account_id LIKE '%instagram%' AND p.is_self=0 AND i.identifier_type='username' AND p.full_name IS NOT NULL'''):
        identity = graph_store.norm(name)
        if identity in people and re.fullmatch(r'[A-Za-z0-9._]{1,30}', username):
            links[identity, 'instagram'].add(username.casefold())
    rows = []
    for identity, name in people.items():
        for site in NETWORKS:
            matches = links[identity, site]
            account = next(iter(matches)) if len(matches) == 1 else None
            if site == 'facebook' and account and not fb_key(account):
                account = None
            rows.append(dict(id=identity, name=name, platform=site, account=account,
                             status='not-checked' if account else ('ambiguous' if len(matches)>1 else 'no-match')))
    return rows


def profile_order(choices, coverage, last_contact, preferred):
    priority = {graph_store.norm(name): i for i, name in enumerate(preferred)}
    by_contact = sorted(choices, key=lambda row: last_contact.get(row['id'], ''), reverse=True)
    return sorted(by_contact, key=lambda row: (
        priority.get(row['id'], len(priority)),
        coverage.get((row['platform'], row['account']), {}).get('checked_at', ''),
    ))


def window_cutoff(now, days):
    if days < 1:
        raise ValueError('window must be at least one day')
    return now - timedelta(days=days)


def summarize(target, posts, checked, fallback='not-readable'):
    return {**target, 'status': 'sampled' if posts else fallback, 'checked_at': checked,
            'oldest_seen': min((p['at'] for p in posts), default=None), 'posts': len(posts)}


NOTHING_READ = ('no-posts-in-window', 'no_readable_posts', 'not-readable', 'no-posts-returned')  # not a login wall or an error: those say so
REPEAT_MIN = 20  # a shorter line twice in a row ("lol") is something people write


def read_checks(covered, posts, previous):
    """Plain-language warnings that one profile read may be wrong. A warning changes and drops nothing; it is shown
    on the dashboard and in the email until the next read of that profile.

    `covered` is this read's coverage row, `posts` its posts, `previous` the profile's row from the last read (or None).
    An empty read marks `covered` with had_posts when any earlier read found posts, so the warning lasts until one does again."""
    warnings = []
    def repeats(text):
        lines = [x.strip() for x in text.split('\n')]
        return any(a == b and len(a) >= REPEAT_MIN for a, b in zip(lines, lines[1:]))
    n = sum(1 for p in posts if repeats(p['text']))
    if n:
        warnings.append(f"{n} post{'' if n == 1 else 's'} with a line repeated twice in a row")
    if not covered.get('oldest_seen') and ((previous or {}).get('oldest_seen') or (previous or {}).get('had_posts')):
        covered['had_posts'] = True
        if covered['status'] in NOTHING_READ:
            warnings.append('no posts read, though an earlier read found some')
    return warnings


def facebook_sample(target, data):
    checked = lw.stamp(data['collected_at'])
    posts = []
    key = fb_key(target['account'])
    for p in data['posts']:
        if not key or fb_key(p['authorLink']) != key or not lw.valid_web(p['link']) or not p['text']:
            continue
        at, _ = fb_time.parse_age(p['age'], checked)
        if at and at <= checked:
            posts.append(dict(actor=key, url=p['link'], text=p['text'], at=lw.iso(at), platform='facebook',
                              **({'context': c} if (c := fb_context.parse(p.get('author'))) else {})))
    return summarize(target, posts, lw.iso(checked)), posts


def browser_context(post):
    """The collector's context for one post. Instagram only reports the accounts tagged on the post."""
    if post.get('context'):
        return post['context']
    handles = [h for h in post.get('tagged') or [] if isinstance(h, str) and h.lower() != post['actor'].lower()]
    if not handles:
        return None
    return {'kind': None, 'shared': None, 'companies': [], 'videos': 0, 'photos': [],
            'people': [{'name': '@' + h, 'url': f'https://www.instagram.com/{h}/'} for h in handles]}


def browser_sample(target, raw, cutoff=None):
    """Turn one browser_collector result (Instagram, LinkedIn, X, TikTok) into coverage plus dated posts.

    Posts older than `cutoff` still show how deep the read went (oldest_seen) but are not returned
    and do not count as fresh coverage. A readable profile with nothing recent is reported as such,
    never as unreadable."""
    checked = lw.stamp(raw['collected_at'])
    account = target['account'].casefold()
    posts = []
    for p in raw['posts']:
        if p['actor'].casefold() != account or not p['text'] or not lw.valid_web(p['url']):
            continue
        at = lw.stamp(p['at']) if p.get('at') else fb_time.parse_age(p.get('age'), checked)[0]
        if at and at <= checked:
            posts.append(dict(platform=target['platform'], actor=target['account'], url=p['url'], text=p['text'], at=lw.iso(at),
                              **({'context': c} if (c := browser_context(p)) else {})))
    state = raw['status'][0]['state']
    recent = [p for p in posts if cutoff is None or lw.stamp(p['at']) >= cutoff]
    covered = summarize(target, posts, lw.iso(checked), state if state != 'ok' else 'no-posts-in-window')
    covered.update(posts=len(recent), status='sampled' if recent else (state if state != 'ok' else 'no-posts-in-window'))
    return covered, recent


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    for arg in ('review', 'decisions', 'graph', 'beeper', 'out'):
        ap.add_argument('--'+arg, type=Path, required=True)
    ap.add_argument('--port', type=int, default=9333)
    limit = settings.FIELDS['per_network']
    ap.add_argument('--per-network', type=int, choices=range(limit.lo, limit.hi + 1), default=limit.default, metavar='N')
    ap.add_argument('--network', action='append', choices=NETWORKS)
    ap.add_argument('--person', action='append', help='Prioritize these exact Watch names in this batch')
    ap.add_argument('--profile', type=Path, required=True)
    ap.add_argument('--window-days', type=int, default=lw.DEFAULT_WINDOW_DAYS, help='Trailing window of posts to keep (default: %(default)s)')
    a = ap.parse_args(argv)
    if os.name == 'posix' and a.out.parent.stat().st_mode & 0o077:
        ap.error('output directory must be owner-only')
    os.umask(0o077)
    review = lw.load(a.review)
    last_contact = defaultdict(str)
    for person in review['people']:
        identity = graph_store.norm(person['name'])
        last_contact[identity] = max(last_contact[identity], person.get('last_contact') or '')
    with closing(read_db(a.graph)) as graph, closing(read_db(a.beeper)) as beeper:
        plan = targets(review, lw.load(a.decisions), graph, beeper)
    old = lw.load(a.out) if a.out.exists() else {'coverage': [], 'posts': []}
    coverage = {(r['platform'],r['account']): r for r in old['coverage'] if r['account']}
    posts = {(p['platform'],p['url']): p for p in old['posts']}
    now = datetime.now(timezone.utc)
    cutoff = window_cutoff(now, a.window_days)

    def save():
        report = [coverage.get((r['platform'],r['account']),r) if r['account'] else r for r in plan]
        # A saved result is never used for a different person if the account mapping changes.
        report = [{**p, 'name': r['name']} if p['id']==r['id'] else r for p,r in zip(report,plan)]
        eligible = {(r['platform'], fb_key(r['account']) if r['platform']=='facebook' else r['account']) for r in report if r['account']}
        lw.write_dashboard(a.out, json.dumps({'coverage':report,'posts':[p for p in posts.values() if (p['platform'],p['actor']) in eligible and lw.stamp(p['at']) >= cutoff]}, indent=2))

    with tempfile.TemporaryDirectory() as tmp:
        capture = Path(tmp) / 'result.json'
        request = Path(tmp) / 'targets.json'
        for site in a.network or NETWORKS:
            choices = [r for r in plan if r['platform']==site and r['account']]
            choices = profile_order(choices, coverage, last_contact, a.person or [])
            for target in choices[:a.per_network]:
                account = target['account']
                checked = lw.iso(now)
                try:
                    if site == 'facebook':
                        subprocess.run(['node',str(ROOT/'facebook_feed.mjs'),'--port',str(a.port),'--url',account,'--scrolls','6','--out',str(capture)],check=True,timeout=100,capture_output=True)
                        covered, collected = facebook_sample(target, lw.load(capture))
                    elif site in BROWSER_NETWORKS:
                        request.write_text(json.dumps([{'platform':site,'account':account,'person':target['name']}]))
                        subprocess.run(['node',str(ROOT/'browser_collector.mjs'),'--attach',str(a.port),'--profile',str(a.profile),'--targets',str(request),'--out',str(capture),'--posts-per-profile','5','--pace-ms','0'],check=True,timeout=100,capture_output=True)
                        covered, collected = browser_sample(target, lw.load(capture), cutoff)
                    else:
                        collected = [dict(p,platform=site,at=lw.iso(lw.stamp(p['at']))) for p in lw.bsky_posts(account, cutoff,5) if p['text'] and lw.stamp(p['at'])<=now]
                        covered = summarize(target,collected,checked,'no-posts-returned')
                except (ValueError, OSError, KeyError, subprocess.SubprocessError) as exc:
                    covered, collected = summarize(target, [], checked, 'unavailable'), []
                    print(f"{site}: {type(exc).__name__}")
                if warnings := read_checks(covered, collected, coverage.get((site, account))):
                    covered['warnings'] = warnings
                coverage[site,account] = covered
                for p in collected:
                    posts[p['platform'],p['url']] = p
                save()  # after every profile, so a run cut short keeps what it read
                print(f"{site}: {covered['status']}, {len(collected)} posts, oldest {covered['oldest_seen'] or 'unknown'}",flush=True)
    save()


if __name__ == '__main__':
    main()
