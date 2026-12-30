"""One-shot, local-only collection and digest. No delivery, no model calls."""
import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
from html import escape
import json
import os
import re
from pathlib import Path
from statistics import median
import sqlite3
import subprocess
import tempfile
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from urllib.parse import quote


import digest
import dismissals
import snoozes
import fb_context
import fb_time
import graph_store
import hub_source
import public_sources
import sys
import judge
import last_watch as lw
from network_names import network_name, network_mark
import outreach_queue
import post_context
import photo_captions
import text_repairs
import reading_edition
import clean_links
import connected
import discovery
import zeitgeist
import watch_candidates
import watch_prompt
import watchlist

PLATFORMS = ('facebook', 'bluesky', 'thereal', 'mastodon', 'youtube')
MAIN_NETWORKS = ('instagram', *(p for p in PLATFORMS if p != 'thereal'), 'linkedin', 'x', 'tiktok')
DISPLAY_SOURCES = (*MAIN_NETWORKS, 'thereal')
HISTORY = timedelta(days=lw.DEFAULT_WINDOW_DAYS)  # set from --window-days in main()
FRESH = timedelta(hours=24)
DEFAULT_DISPLAY_ZONE = 'America/Los_Angeles'
FACEBOOK_FEED = 'https://www.facebook.com/?filter=friends&sk=h_chr'  # Friends feed: the home feed is mostly pages and ads
FACEBOOK_SCROLLS = 25  # measured 2026-12-16: 8 scrolls read 3-5 posts, 25 read 19 (4 matched) in ~110 s
SAMPLE_RUNS = 7  # recent successful reads that set a source's usual sample size
USABLE = ('fresh', 'thin sample')  # statuses whose posts were read in this run
VISIBLE_PER_NETWORK = 3  # ordinary posts shown per person and network before "Show more"
NAME_TIERS = frozenset(('name_1to1', 'name_alias'))
CATEGORIES = {'Work or education': 'work', 'Family or relationship': 'family',
              'Move or home': 'move', 'Project milestone': 'milestone'}


def read_db(path):
    return sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)


account_key = watchlist.account_key


def name_only_accounts(graph):
    """(platform, account key) linked to a contact only because the names match, with no stronger evidence."""
    tiers = {}
    for platform, account, tier in graph.execute('SELECT platform, account, tier FROM link'):
        tiers.setdefault((platform, account_key(platform, account)), set()).add(tier)
    return {key for key, found in tiers.items() if found & NAME_TIERS and found <= NAME_TIERS | {'ambiguous', 'name_fuzzy'}}


def record_sample(db, platform, observed, examined):
    db.execute('CREATE TABLE IF NOT EXISTS sample (platform TEXT, observed TEXT, examined INTEGER, PRIMARY KEY(platform, observed))')
    db.execute('INSERT OR REPLACE INTO sample VALUES (?,?,?)', (platform, observed, examined))


def sample_health(db, platform, examined, observed='9999'):
    """('thin sample', usual) when this read examined under half the median of the source's reads before `observed`,
    else ('fresh', usual). Only earlier reads count, so replaying a saved capture gives the same answer every time."""
    db.execute('CREATE TABLE IF NOT EXISTS sample (platform TEXT, observed TEXT, examined INTEGER, PRIMARY KEY(platform, observed))')
    recent = [n for n, in db.execute('SELECT examined FROM sample WHERE platform=? AND observed<? ORDER BY observed DESC LIMIT ?',
                                     (platform, observed, SAMPLE_RUNS))]
    if not recent:
        return 'fresh', None
    usual = round(median(recent))
    return ('thin sample' if examined < usual / 2 else 'fresh'), usual


def known_people(graph, self_names, platforms=PLATFORMS):
    candidates = {}
    for platform, account, norm, name, tier in graph.execute('''
        SELECT DISTINCT l.platform,l.account,c.norm,c.name,l.tier FROM link l JOIN contact c ON c.id=l.contact_id
        ORDER BY c.name
    '''):
        if tier not in graph_store.AUTO_TIERS:
            continue
        key = account_key(platform, account)
        if platform in platforms and key and norm and norm not in self_names:
            candidates.setdefault((platform, key), {})[norm] = name
    return {key: next(iter(people.items())) for key, people in candidates.items() if len(people) == 1}


def facebook_capture(args):
    if args.facebook_capture:
        data = lw.load(args.facebook_capture)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'feed.json'
            subprocess.run(['node', str(Path(__file__).with_name('facebook_feed.mjs')), '--port', str(args.facebook_port),
                            '--url', FACEBOOK_FEED, '--scrolls', str(FACEBOOK_SCROLLS), '--out', str(output)],
                           check=True, timeout=300, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            data = lw.load(output)
    if data['source'] != 'facebook_friends_feed' or not data['posts']:
        raise ValueError('Facebook returned no readable feed posts')
    observed = lw.stamp(data['collected_at'])
    raw = []
    for p in data['posts']:
        at, _ = fb_time.parse_age(p['age'], observed)
        raw.append((p['authorLink'], at, p['text'], p['link'], fb_context.parse(p.get('author'))))
    if not any(at and url for _, at, _, url, _ in raw):
        raise ValueError('Facebook returned no dated permalinks')
    return observed, raw


def youtube_channel(raw):
    """'CHANNEL=Person Name' -> (account key, name). CHANNEL is a YouTube '@handle' or a UC channel id."""
    channel, _, name = raw.partition('=')
    channel, name = channel.strip(), name.strip()
    if not name or not (re.fullmatch(r'UC[\w-]{22}', channel) or re.fullmatch(r'@[\w.-]{1,100}', channel, re.ASCII)):
        raise argparse.ArgumentTypeError("expected '@handle=Person Name' or 'UC<channel id>=Person Name'")
    return (channel if channel.startswith('UC') else channel[1:].casefold()), name


def watch_youtube(people, channels):
    """Add each watched (key, name) channel to people, attributed to that person."""
    for key, name in channels:
        people[('youtube', key)] = (graph_store.norm(name), name)


def youtube_channels(people):
    """Every YouTube account in people (watched channels and confirmed links), once each: '@handle', or a channel id."""
    is_id = lambda key: key.startswith('UC') and len(key) == 24
    keys = {key if is_id(key) else key.casefold() for site, key in people if site == 'youtube'}
    return sorted(key if is_id(key) else '@' + key for key in keys)


def collect(args, db, people, now, platform, facebook=None):
    prior = db.execute('SELECT observed FROM source WHERE platform=?', (platform,)).fetchone()
    last_ok = prior[0] if prior else None
    accounts = {key: person for (site, key), person in people.items() if site == platform}
    enabled = {'facebook': args.facebook_capture or args.facebook_port, 'bluesky': args.bluesky,
               'thereal': getattr(args, 'hub_port', None), 'mastodon': getattr(args, 'mastodon', False),
               'youtube': getattr(args, 'youtube', False)}[platform]
    state = {'status': ('stale' if prior else 'not-run'), 'last_ok': last_ok, 'matched': 0}
    partial = None
    if not enabled:
        return state
    try:
        if platform == 'facebook':
            if isinstance(facebook, Exception):
                raise facebook
            observed, raw = facebook
        elif platform == 'thereal':
            observed, raw = now, hub_source.capture(args.hub_port)
        elif platform == 'mastodon':
            if not accounts:
                return {**state, 'status': 'no matched accounts', 'accounts': 0}
            raw, failed = public_sources.mastodon_each(accounts)
            if len(failed) == len(accounts):
                raise ValueError(next(iter(failed.values())))
            observed = now
            if failed:  # the readable accounts still land; the rest are reported in the source status
                partial = f"{len(failed)} of {len(accounts)} accounts unreadable: {', '.join(sorted(failed))}"
        elif platform == 'youtube':
            channels = youtube_channels(people)
            raw, failed = public_sources.youtube_each(channels)
            if len(failed) == len(channels):
                raise ValueError(next(iter(failed.values())))
            observed = now
            if failed:  # the readable channels still land; the rest are reported in the source status
                partial = f"{len(failed)} of {len(channels)} channels unreadable: {', '.join(failed)}"
        else:
            if not accounts:
                return {**state, 'status': 'no matched accounts', 'accounts': 0}
            observed = now
            raw = [(p['actor'], lw.stamp(p['at']), p['text'], p['url'], None) for did in sorted(accounts)
                   for p in lw.bsky_posts(did, now - HISTORY, page_cap=5)]
        if observed > now:
            raise ValueError('Capture timestamp is later than digest cutoff')
        rows = {}
        for account, at, text, url, context in raw:
            key = account_key(platform, account)
            if key in accounts and at and now - HISTORY <= at <= now and text and url and lw.valid_web(url):
                rows[url] = (platform, url, key, lw.iso(at), text, context)
        last_ok = max(last_ok or '', lw.iso(observed))
        status, usual = sample_health(db, platform, len(raw), lw.iso(observed)) if now - observed < FRESH else ('stale', None)
        with db:
            record_sample(db, platform, lw.iso(observed), len(raw))
            db.executemany('''INSERT INTO history VALUES (?,?,?,?,?)
                ON CONFLICT(platform,url) DO UPDATE SET text=excluded.text
                WHERE excluded.actor=history.actor AND length(excluded.text)>length(history.text)''', [row[:5] for row in rows.values()])
            for platform_, url_, actor_, _, text_, context in rows.values():
                store_context(db, dict(platform=platform_, url=url_, actor=actor_, text=text_, context=context))
            db.execute('INSERT OR REPLACE INTO source VALUES (?,?)', (platform, last_ok))
        return {'status': status, 'last_ok': last_ok, 'matched': len(rows), 'examined': len(raw), 'accounts': len(accounts),
                **({'usual': usual} if usual is not None else {}), **({'error': partial} if partial else {})}
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        state.update(status='stale' if prior else 'unavailable', error=str(exc) if isinstance(exc, ValueError) else type(exc).__name__)
        return state


def store_context(db, post):
    """Keep a post's captured context beside its history row. The collector's text is the person's own words, so it
    replaces any older flattened text, and an older row that was the same post flattened with its shared post is dropped."""
    context = post.get('context')
    if not context:
        return
    key = (post['platform'], post['url'])
    if post['platform'] == 'linkedin' and not context.get('permalink'):
        previous = db.execute('SELECT context FROM post_context WHERE platform=? AND url=?', key).fetchone()
        if previous and (permalink := json.loads(previous[0]).get('permalink')):
            context = {**context, 'permalink': permalink}
    db.execute('INSERT OR REPLACE INTO post_context VALUES (?,?,?)', (*key, json.dumps(context, sort_keys=True)))
    if context.get('shared') or post['platform'] == 'linkedin':  # Facebook keeps its longest (expanded) text instead
        db.execute('UPDATE history SET text=? WHERE platform=? AND url=? AND actor=?', (post['text'], *key, post['actor']))
    shared = context.get('shared') or {}
    if not shared.get('text'):
        return
    for url, text in db.execute('''SELECT h.url,h.text FROM history h WHERE h.platform=? AND h.actor=? AND h.url!=?
            AND NOT EXISTS (SELECT 1 FROM post_context c WHERE c.platform=h.platform AND c.url=h.url)''', (post['platform'], post['actor'], post['url'])).fetchall():
        if post_context.is_flattened_alias(post['platform'], url, text, post['text'], shared['text'], shared.get('url')):
            db.execute('DELETE FROM history WHERE platform=? AND url=?', (post['platform'], url))


def collapse_duplicates(db, keep=frozenset()):
    """Fold copies of one post read under two links back into one history row, and return {dropped key: kept key}.
    A copy is the same person's same words (spacing and line breaks aside) at the same moment. LinkedIn posts without
    a permalink are named by a hash of their raw text and dated from LinkedIn's "4w"-style ages, so for those the moment
    is only an estimate and is ignored: a real repost of identical text would have hashed to the same name anyway.
    Separate posts with the same words at different moments stay separate. The copy in `keep` (a dismissed one) wins,
    otherwise the copy stored first, so a post's name, judgment and dismissal never move."""
    groups = {}
    for rowid, platform, url, actor, at, text in db.execute('SELECT rowid,platform,url,actor,at,text FROM history ORDER BY rowid'):
        fallback = platform == 'linkedin' and '#lw-' in url
        groups.setdefault((platform, actor, ' '.join(text.split()), None if fallback else at), []).append((platform, url))
    moved = {}
    for copies in groups.values():
        if len(copies) < 2:
            continue
        kept = next((c for c in copies if c in keep), copies[0])
        for dropped in copies:
            if dropped == kept:
                continue
            db.execute('''UPDATE post_context SET url=? WHERE platform=? AND url=?
                AND NOT EXISTS (SELECT 1 FROM post_context c WHERE c.platform=? AND c.url=?)''', (kept[1], *dropped, *kept))
            db.execute('DELETE FROM post_context WHERE platform=? AND url=?', dropped)
            db.execute('DELETE FROM history WHERE platform=? AND url=?', dropped)
            moved[dropped] = kept
    return moved


JEV_SOURCES = frozenset(('bluesky', 'facebook', 'instagram', 'linkedin', 'x'))


def judgment_status(stats):
    if stats is None:
        return ''
    return f"<p>Highlights scored by: {escape(scored_by(stats) or 'nothing yet')}. {stats['pending']} pending.</p>"


SCORERS = {judge.MODEL: 'Jev', judge.APPLE_MODEL: 'Apple Intelligence', 'rules': 'built-in rules'}
RESCORES_PER_RUN = 40  # Apple Intelligence scores Jev redoes in one run, newest posts first, so a returning limit is not spent at once


def count_scored(stats, scorer):
    if stats is not None and scorer:
        by = stats.setdefault('by', {})
        by[scorer] = by.get(scorer, 0) + 1


def scored_by(stats):
    """How many posts each model scored this run, what Jev redid and why it stopped; '' when nothing was counted."""
    parts = [', '.join(f'{name} {stats["by"][key]}' for key, name in SCORERS.items() if stats.get('by', {}).get(key))]
    if n := stats.get('rescored'):
        parts.append(f"{n} earlier Apple Intelligence score{'' if n == 1 else 's'} redone by Jev")
    if stats.get('jev_down'):
        parts.append(f"Jev unavailable: {stats['jev_down']}")
    return '; '.join(filter(None, parts))


def judged_text(post):
    """What the highlight judge reads: the post's words, plus the title of an article it shares, which is kept
    beside the text rather than in it."""
    article = (post.get('context') or {}).get('article') or {}
    return post['text'] + (f"\n\nShared article: {article['title']}" if article.get('title') else '')


HTTP_MEANINGS = {
    400: 'bad request', 401: 'unauthorized: key missing, invalid or expired',
    402: 'payment required: out of credit or usage', 403: 'forbidden: key lacks access or is blocked',
    404: 'not found: endpoint or model gone', 408: 'request timed out', 413: 'request too large',
    422: 'request rejected as invalid', 429: 'rate limited or usage exhausted', 500: 'server error',
    502: 'bad gateway', 503: 'service unavailable or overloaded', 504: 'gateway timed out',
}
STATUS_PATTERNS = (
    re.compile(r'^(?:HTTPError:[ \t]*)?HTTP(?: Error | status(?: code)?[ =:]+|/\d+(?:\.\d+)?[ \t]+|[ \t]+)([45][0-9]{2})(?=[: \t]|$)', re.I),
    re.compile(r'^(?:RuntimeError:[ \t]*)?Jev rate limited \((429)\)(?=\.|[ \t]|$)', re.I),
)
ERROR_CLASSES = frozenset({
    'HTTPError', 'URLError', 'TimeoutError', 'OSError', 'KeyError', 'ValueError', 'TypeError',
    'RuntimeError', 'JSONDecodeError', 'UnicodeDecodeError', 'ConnectionError',
    'ConnectionResetError', 'ConnectionRefusedError', 'ConnectionAbortedError',
    'BrokenPipeError', 'PermissionError', 'FileNotFoundError',
})


def summarize_error(raw):
    """Report a recognized HTTP status or a known exception class without logging details."""
    if not isinstance(raw, str):
        return 'unknown error'
    line = raw.partition('\n')[0].strip()
    for pattern in STATUS_PATTERNS:
        found = pattern.match(line)
        if found:
            code = int(found.group(1))
            meaning = HTTP_MEANINGS.get(code, 'client error' if code < 500 else 'server error')
            return f'HTTP {code} ({meaning})'
    error_class = line.partition(':')[0].strip()
    return error_class if error_class in ERROR_CLASSES else 'unknown error'


def report_judgment(stats):
    summary = f"Jev: {stats['live']} new, {stats['cached']} reused, {stats['pending']} pending"
    if stats['error']:
        summary += f": {stats['error']}"
    if stats.get('declined'):
        summary += f"; {stats['declined']} scored by rules after Apple Intelligence declined"
    if detail := scored_by(stats):
        summary += f" ({detail})"
    print(summary, file=sys.stderr)


def classify(post, now, cache, stats=None):
    if cache is not None and post['platform'] in JEV_SOURCES:
        judged = judge.judge(cache, judged_text(post), allow_live=stats is not None and not stats['error'],
                             rescore=stats is not None and stats.get('rescored', 0) < RESCORES_PER_RUN)
        if judged['cached'] and not judged.get('error'):
            if stats is not None:
                stats['cached'] += 1
                count_scored(stats, judged.get('model'))
            return judged['label'], judged['tier']
        if judged.get('declined'):
            if stats is not None:
                stats['declined'] = stats.get('declined', 0) + 1
        elif stats is not None:
            if judged.get('error'):
                stats['error'] = summarize_error(judged['error'])
            elif judged['tier'] != 'unjudged':
                stats['live'] += 1
                count_scored(stats, judged.get('model'))
                if judged.get('rescored'):
                    stats['rescored'] = stats.get('rescored', 0) + 1
                return judged['label'], judged['tier']
            stats['pending'] += 1
            return 'unjudged', 'unjudged'
    count_scored(stats, 'rules')
    source = {'id': post['platform']}
    candidate = {**post, 'actor': post['person'], 'id': post['url']}
    row = lw.row_for_post(source, candidate, now - HISTORY, now, {post['person']})
    if not row:
        return 'other', 'drop'
    category = row[-1]
    return CATEGORIES.get(category, 'loss' if digest.SUPPORT.search(post['text']) and not any(word in post['text'].casefold() for word in ('diagnosed', 'surgery')) else 'health'), 'surface'


def read_check_lines(result):
    """One line per warning a profile read raised (watchlist.read_checks), shared by the dashboard and the email."""
    return [f"{row['name']} · {network_name(row['platform'])}" + (f", read {row['checked_at'][:10]}" if row.get('checked_at') else '') + f": {w}"
            for row in result.get('profiles', []) for w in row.get('warnings') or []]


def coverage_summary(result):
    """One plain-text coverage row per network, shared by the dashboard and the daily email.
    Networks that ran carry last_ok; the others say whether only profile samples exist."""
    rows = []
    for platform, status in result['coverage'].items():
        sampled = f" · {status['matched']} matched of {status['examined']} examined" if 'examined' in status else ''
        if status['status'] == 'thin sample' and status.get('usual'):
            sampled += f" (usual {status['usual']})"
        if status.get('error'):
            sampled += f" · {status['error']}"
        rows.append({'network': network_name(platform), 'status': status['status'] + sampled, 'last_ok': status['last_ok']})
    for platform in DISPLAY_SOURCES:
        if platform not in result['coverage']:
            checked = any(r['platform'] == platform and r.get('checked_at') for r in result.get('profiles', []))
            rows.append({'network': network_name(platform), 'status': 'profile samples only' if checked else 'collector not run'})
    return rows


def flag_contacts(graph, db, state, review, decisions, self_names, now, zone, new_days):
    """Not-yet-connected people, `(shown, newly_flagged)`: shown are those whose first contact is within new_days.
    The flag table keeps the day each person was first seen unconnected; people who connect lose their row.
    Returns a third value, `commit()`, to call once the run's outputs are written so a failed run announces again."""
    today = now.astimezone(ZoneInfo(zone)).date()
    db.execute('CREATE TABLE IF NOT EXISTS flag (person TEXT PRIMARY KEY, first_flagged TEXT NOT NULL)')
    people = connected.not_connected(graph, review, decisions, self_names)
    seen = {r[0] for r in db.execute('SELECT person FROM flag')}
    ids = {p['id'] for p in people}
    def commit():
        with closing(sqlite3.connect(state)) as db, db:
            db.executemany('DELETE FROM flag WHERE person=?', [(i,) for i in seen - ids])
            db.executemany('INSERT INTO flag VALUES (?,?)', [(i, today.isoformat()) for i in ids - seen])
    shown = [p for p in people if connected.is_new(p, today, new_days)]
    suggestions = {}
    has_table = graph.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='suggestion'").fetchone()
    for row in discovery.pending(graph) if has_table else ():  # a graph from before discovery has no table until crossref upgrades it
        suggestions.setdefault(row['contact_norm'], []).append(
            {'platform': row['platform'], 'handle': row['handle'], 'url': discovery.profile_url(row['platform'], row['account'])})
    return ([{'id': p['id'], 'name': p['name'], 'first_contact': p['first_contact'], 'suggestions': suggestions.get(p['norm'], [])}
             for p in shown], [p['name'] for p in shown if p['id'] not in seen], commit)


def facebook_invitations_section(invitations, available):
    heading = '<h2>Facebook invitations</h2>'
    if available is None:
        return ''
    if not available:
        return heading + '<p>Could not read Facebook invitations on this refresh.</p>'
    rows = []
    for event in invitations:
        if not re.fullmatch(r'[0-9]+', event['id']):
            continue
        details = ' · '.join(escape(event[key]) for key in ('starts', 'inviter') if event.get(key))
        rows.append(f'<li><strong>{escape(event["title"])}</strong>'
                    + (f' · {details}' if details else '')
                    + f' · <a href="https://www.facebook.com/events/{event["id"]}/">RSVP on Facebook</a></li>')
    return heading + ('<ul>' + ''.join(rows) + '</ul>' if rows else '<p>No invitations found.</p>')


def not_connected_section(people):
    def line(p):
        links = ' · '.join(f'<a href="{escape(s["url"], quote=True)}" target="_blank" rel="noopener noreferrer">{escape(network_name(s["platform"]))}: {escape(s["handle"])}</a>'
                           if s['url'] else f'{escape(network_name(s["platform"]))}: {escape(s["handle"])}' for s in p['suggestions'])
        norm = escape(graph_store.norm(p['name']), quote=True)
        person_id = escape(quote(p['id'], safe=''), quote=True)
        return (f'<li data-unconnected-person="{norm}">{escape(p["name"])} · first contact {escape(p["first_contact"])}'
                + (f' · {links}' if links else '') + f' · <a href="/matching?view=unconnected#person-{person_id}">review in Matching</a>'
                + ' · <button type="button" data-dismiss-contact disabled>Dismiss person</button></li>')
    return ('<section id="not-connected"><h2>Not yet connected</h2><p>New contacts you are not connected with on any network.</p><ul>'
            + ''.join(map(line, people)) + '</ul></section>') if people else ''


def person_profiles(people):
    profiles = {}
    for (platform, account), (person, _) in people.items():
        if platform == 'facebook':
            if re.fullmatch(r'id:[0-9]+', account):
                account = 'https://www.facebook.com/profile.php?id=' + account[3:]
            elif re.fullmatch(r'/[a-zA-Z0-9.]+', account):
                account = 'https://www.facebook.com' + account
        url = discovery.profile_url(platform, account)
        if url:
            profiles.setdefault(person, set()).add((platform, url))
    return {person: sorted(links) for person, links in profiles.items()}


def dashboard(result, matched_people, fresh_history, display_zone=DEFAULT_DISPLAY_ZONE):
    zone = ZoneInfo(display_zone)
    now = lw.stamp(result['generated_at'])
    def post_link(url, text):
        return f'<a href="{escape(url, quote=True)}" target="_blank" rel="noopener noreferrer">{escape(text)}</a>'

    coverage = [f"<li><strong>{escape(row['network'])}</strong> — {escape(row['status'])} · last successful run: {escape(row['last_ok'] or 'none')}</li>"
                if 'last_ok' in row else f"<li>{escape(row['network'])}: {escape(row['status'])}</li>" for row in coverage_summary(result)]
    def link_label(item, url):
        if item['platform'] == 'linkedin' and '#lw-' in url:
            return 'LinkedIn activity page (no direct post link)'  # LinkedIn exposes no permalink for this post
        return 'Original post on ' + network_name(item['platform'])

    def card(item, overflow=False):
        text = item['text']
        partial = item['platform'] == 'facebook' and text.rstrip().casefold().endswith(('see more', 'read more'))
        body = f'<p style="white-space:pre-wrap">{escape(text.strip()) or "No text captured."}</p>'
        if partial:
            body += '<p>Facebook only supplied a preview. The original post may have more.</p>'
        network = escape(network_name(item['platform']))
        day = lw.stamp(item['at']).astimezone(zone).date().isoformat()
        label = item.get('label')
        highlight = f" · <strong>Highlight: {escape(label)}</strong>" if label else ''
        suggestion = (f"<p data-suggestion hidden><strong>Suggested wording:</strong> {escape(item['opener'])}</p>"
                      if item.get('opener') else '')
        url = item['url']
        permalink = (item.get('context') or {}).get('permalink') or ''
        if item['platform'] == 'linkedin' and re.fullmatch(r'https://lnkd\.in/p/[A-Za-z0-9_-]+/?', permalink):
            url = permalink
        gone = dismissed.get((item['platform'], item['url']))
        return (f"<article data-update=\"{escape(item['id'], quote=True)}\" data-network=\"{escape(item['platform'], quote=True)}\" data-highlight=\"{int(bool(label))}\"{' data-overflow' if overflow else ''}"
                f" data-url=\"{escape(item['url'], quote=True)}\" data-name=\"{escape(item['name'], quote=True)}\"{f' data-dismissed={chr(34)}{escape(gone, quote=True)}{chr(34)}' if gone else ''}>"
                f"<p>{network} · <time datetime=\"{escape(item['at'], quote=True)}\">{day}</time>{highlight}</p>"
                f"{body}{post_context.render(item, now)}{post_link(url, link_label(item, url))}"
                f"{suggestion}{outreach_queue.post_controls()}</article>")

    dismissed = result.get('dismissed', {})
    snoozed = result.get('snoozed', {})
    highlights = {(p['platform'], p['url']): p for p in result['items'] + result['catch_up']}
    posts = {}
    for p in result.get('collected_posts', []):
        if lw.valid_web(p['url']):
            posts[p['platform'], p['url']] = {**p, 'id': digest._key(p)}
    posts.update({key: {**posts.get(key, {}), **p} for key, p in highlights.items()})  # highlights keep the captured context
    ordered = sorted(posts.values(), key=lambda p: (lw.stamp(p['at']), p['platform'], p['url']), reverse=True)
    groups = {}
    for post in ordered:
        groups.setdefault(post['person'], []).append(post)
    routes = result.get('routes', {})
    blocks = []
    for person, rows in groups.items():
        counts = {}
        for row in rows:
            counts[row['platform']] = counts.get(row['platform'], 0) + 1
        shown, overflow = {}, []
        for row in rows:  # rows are newest first; highlights always stay visible
            if not row.get('label'):
                shown[row['platform']] = shown.get(row['platform'], 0) + 1
            overflow.append(not row.get('label') and shown[row['platform']] > VISIBLE_PER_NETWORK)
        extra = sum(overflow)
        more = (f'<p><button type="button" data-show-more aria-expanded="false" data-label="Show {extra} more posts">Show {extra} more posts</button></p>'
                if extra else '')
        named = sorted({network_name(row['platform']) for row in rows if row.get('name_match')})
        name_note = (f'<p data-name-only>Matched by name only on {escape(", ".join(named))} · <a href="/matching">review in Matching</a></p>'
                     if named else '')
        folds = ' '.join(f'<button type="button" data-fold-network="{escape(net, quote=True)}" aria-expanded="true" aria-label="{escape(network_name(net), quote=True)} · {n} {"post" if n == 1 else "posts"}" title="{escape(network_name(net), quote=True)}">{network_mark(net)} · {n}</button>'
                         for net, n in counts.items())
        until = f' data-snoozed-until="{escape(snoozed[person], quote=True)}"' if person in snoozed else ''
        name = rows[0]['name']
        display_name = name.title() if name.islower() else name
        profiles = ' · '.join(
            f'<a href="{escape(url, quote=True)}" aria-label="{escape(network_name(net), quote=True)} profile" '
            f'title="{escape(network_name(net), quote=True)} profile" target="_blank" rel="noopener noreferrer">{network_mark(net)}</a>'
            for net, url in result.get('person_profiles', {}).get(person, [])
        )
        profile_bar = f'<p data-profile-links aria-label="Profiles">{profiles}</p>' if profiles else ''
        blocks.append(f'<section data-person-posts data-person="{escape(person, quote=True)}" data-person-name="{escape(display_name, quote=True)}"{until}>'
                      f'<header><h3>{escape(display_name)}</h3>{profile_bar}'
                      f'<p data-fold-bar><button type="button" data-fold-all aria-expanded="true">Collapse all</button> {folds}</p>'
                      f'{outreach_queue.PERSON_CONTROLS}'
                      f'{name_note}{outreach_queue.contact_links(routes.get(person))}</header>'
                      f'{"".join(map(card, rows, overflow))}{more}</section>')
    present_networks = {row['platform'] for row in ordered}
    filter_order = [p for p in MAIN_NETWORKS if p in present_networks] + sorted(present_networks - set(MAIN_NETWORKS))
    filters = '<button type="button" data-network-filter="" aria-pressed="true">All networks</button> '
    filters += ' '.join(f'<button type="button" data-network-filter="{escape(p, quote=True)}" aria-pressed="false" aria-label="{escape(network_name(p), quote=True)}" title="{escape(network_name(p), quote=True)}">{network_mark(p)}</button>'
                        for p in filter_order)
    recent_status = '' if result['items'] else ('No qualifying life updates in the latest samples.' if fresh_history else 'No fresh contact posts available to evaluate.')
    trends = []
    for story in result.get('trending', []):
        links = ' · '.join(post_link(p['url'], p['name'] + ' on ' + network_name(p['platform'])) for p in story['by'])
        trends.append(f"<li>{escape(story['topic'])} · {story['people']} people<br>{links}</li>")
    trends_html = '<h2>Trending among people you know</h2>'
    if trends:
        trends_html += '<p>Discussion, not independently verified news.</p><ul>' + ''.join(trends) + '</ul>'
    else:
        trends_html += f"<p>{escape(result['trending_status'])}</p>"
    profiles = []
    for row in result.get('profiles', []):
        oldest = f" · oldest dated post found: {row['oldest_seen'][:10]}" if row.get('oldest_seen') else ''
        check = f" · sampled {row['checked_at'][:10]}" if row.get('checked_at') else ''
        warned = f" · read check: {'; '.join(row['warnings'])}" if row.get('warnings') else ''
        profiles.append(f"<li>{escape(row['name'])} · {escape(network_name(row['platform']))}: {escape(row['status'].replace('-', ' '))}{check}{oldest}{escape(warned)}</li>")
    checks = read_check_lines(result)
    checks_html = ('<h2>Read checks</h2><p>These profile reads may have gone wrong. Nothing was changed because of them.</p><ul>'
                   + ''.join(f'<li>{escape(line)}</li>' for line in checks) + '</ul>') if checks else ''
    watch_html = ('<details><summary>Watchlist profile coverage</summary><p>Oldest post found is sample depth, not proof all earlier posts were checked.</p><ul>'
                  + ''.join(profiles) + '</ul></details>') if profiles else ''
    return clean_links.decorate(reading_edition.decorate(f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'sha256-{outreach_queue.script_hash()}'; connect-src 'self'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>Last Watch</title><style>:root{{color-scheme:light dark}}body{{font:1rem system-ui;max-width:50rem;margin:2rem auto;padding:0 1rem;line-height:1.5}}[data-person-posts]{{border:1px solid GrayText;border-radius:.65rem;margin:1rem 0;padding:.75rem 1rem}}[data-person-posts] header{{position:sticky;top:0;z-index:2;background:Canvas;color:CanvasText;padding-block:.4rem;border-block-end:1px solid GrayText}}[data-person-posts] header h3{{margin:0}}article[data-folded]{{display:none}}[data-fold-network]::before,[data-fold-all]::before{{content:"▾ "}}[data-fold-network][aria-expanded=false]::before,[data-fold-all][aria-expanded=false]::before{{content:"▸ "}}[data-fold-network],[data-fold-all]{{margin:.15rem;border-radius:1rem;padding:.2rem .6rem}}[data-person-posts] header p{{margin:.35rem 0 .75rem}}[data-profile-links] a{{display:inline-flex;align-items:center;justify-content:center;min-width:2rem;min-height:2rem}}article{{border-block-start:1px solid GrayText;padding-block:.5rem}}li{{margin:.4rem 0}}h2{{margin-top:1.6rem}}[data-network-filter]{{margin:.2rem;border-radius:1rem;padding:.3rem .65rem}}[data-network-filter][aria-pressed=true]{{font-weight:bold;outline:1px solid currentColor}}</style></head>
<body><main><h1>Last Watch</h1><nav aria-label="Last Watch"><a href="/matching">Matching</a></nav><p>Matched contacts: <strong>{matched_people}</strong> · Latest run: {escape(result['generated_at'])}{outreach_queue.REFRESH_NOW}</p>
<p><label><input id="show-handled" type="checkbox"> Show handled and snoozed</label> · <label><input id="show-dismissed" type="checkbox"> Dismissed (<span id="dismissed-count">{sum(1 for p in ordered if (p['platform'], p['url']) in dismissed)}</span>)</label> · <label><input id="show-snoozed" type="checkbox"> Snoozed (<span id="snoozed-count">{sum(1 for person in groups if person in snoozed)}</span>)</label> · <label><input id="show-suggestions" type="checkbox"> Show suggested replies</label> · {outreach_queue.TAG_TOGGLE} <small>Handled and 24-hour snoozes are saved in this browser only; snoozed people are hidden on every device until the snooze ends. Dismiss holds on every device for {result.get('dismiss_days', dismissals.DEFAULT_DAYS)} days.</small> <span id="queue-notice" role="status"></span></p>
{facebook_invitations_section(result.get('facebook_invitations', []), result.get('facebook_invitations_available'))}{not_connected_section(result.get('not_connected', []))}{watch_prompt.section(result.get('watch_candidates', []), result.get('watch_posts', {}), display_zone, result.get('not_now_days', watch_candidates.LATER_DAYS))}<h2>Posts</h2><p>{len(ordered)} collected posts, grouped by person. People are ordered by their newest collected post. Post dates: {escape(display_zone)}. Coverage varies by network.</p><p>{escape(recent_status)}</p>
<div role="group" aria-label="Filter by network">{filters}</div><p><label><input id="highlights-only" type="checkbox"> Highlights only</label></p>
<p id="no-visible-posts" hidden>No posts match these filters.</p>{''.join(blocks)}{trends_html}
{checks_html}<h2>Source coverage</h2><ul>{''.join(coverage)}</ul>{watch_html}
{judgment_status(result.get('judgment'))}
<p>Facebook and Instagram feeds, the Hub lobby, and YouTube uploads are bounded samples. Profile results show the last direct check. Mastodon samples public posts only from matched accounts.</p></main><script>{outreach_queue.SCRIPT}</script></body></html>'''))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--graph', type=Path, required=True)
    ap.add_argument('--state', type=Path, required=True)
    ap.add_argument('--as-of', type=lw.stamp)
    ap.add_argument('--self-name', action='append', default=[])
    fb = ap.add_mutually_exclusive_group()
    fb.add_argument('--facebook-capture', type=Path)
    fb.add_argument('--facebook-port', type=int)
    ap.add_argument('--bluesky', action='store_true')
    ap.add_argument('--hub-port', type=int, help='Read the signed-in Hub lobby locally')
    ap.add_argument('--mastodon', action='store_true', help='Sample public posts from matched Mastodon accounts')
    ap.add_argument('--youtube', action='store_true', help='Sample uploads from watched and confirmed YouTube channels')
    ap.add_argument('--youtube-channel', type=youtube_channel, action='append', default=[], metavar='CHANNEL=NAME',
                    help="A YouTube channel to watch for a person, as '@handle=Person Name' or 'UC<channel id>=Person Name' (repeat)")
    ap.add_argument('--judgment-cache', type=Path)
    ap.add_argument('--judge-new', action='store_true', help='Use Jev for uncached eligible posts; excludes community sources')
    ap.add_argument('--profile-data', type=Path, help='Saved watchlist profile coverage and captured posts')
    ig = ap.add_mutually_exclusive_group()
    ig.add_argument('--instagram-following', type=Path, help='Saved bounded Instagram Following feed sample')
    ig.add_argument('--instagram-port', type=int, help='Sample Instagram Following in the dedicated visible browser')
    ap.add_argument('--beeper-index', type=Path, help='Read local DM metadata to offer unambiguous reply routes')
    ap.add_argument('--reply-overrides', type=Path, help='Private confirmed person-to-Beeper-room mappings')
    ap.add_argument('--dashboard', type=Path, help='Atomically replace a private HTML dashboard after this run')
    ap.add_argument('--window-days', type=int, default=lw.DEFAULT_WINDOW_DAYS, help='Trailing window of posts to collect and show (default: %(default)s)')
    ap.add_argument('--display-timezone', default=DEFAULT_DISPLAY_ZONE, help='IANA time zone for dashboard post dates (default: %(default)s)')
    ap.add_argument('--review', type=Path, help='Relationship review file; with --decisions, flags new contacts not connected anywhere')
    ap.add_argument('--decisions', type=Path, help='Watch decisions file (skip/mute) read with --review')
    ap.add_argument('--new-days', type=int, default=30, help='A contact counts as new this many days after first contact (default: %(default)s)')
    ap.add_argument('--not-now-days', type=int, default=watch_candidates.LATER_DAYS,
                    help='Offer someone again this many days after Not now (default: %(default)s)')
    ap.add_argument('--dismiss-days', type=int, default=dismissals.DEFAULT_DAYS,
                    help='Dismissed posts stay findable this many days, then are forgotten (default: %(default)s)')
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--result', type=Path, help='Atomically write the --json result to this owner-only file')
    args = ap.parse_args(argv)
    if args.window_days < 1:
        ap.error('window must be at least 1 day')
    if args.dismiss_days < 1:
        ap.error('--dismiss-days must be at least 1')
    global HISTORY
    HISTORY = timedelta(days=args.window_days)
    if args.dashboard:
        try:
            ZoneInfo(args.display_timezone)
        except (ValueError, ZoneInfoNotFoundError):
            ap.error(f'unknown or unavailable display time zone: {args.display_timezone}')
    flags_wanted = bool(args.review and args.decisions)
    if flags_wanted and not args.review.is_file():
        flags_wanted = False
        print('no people list yet; not-connected flags skipped', file=sys.stderr)
    args.state.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == 'posix' and args.state.parent.stat().st_mode & 0o077:
        ap.error('state directory must be owner-only (chmod 700)')
    if args.dashboard and os.name == 'posix' and args.dashboard.parent.stat().st_mode & 0o077:
        ap.error('dashboard directory must be owner-only (chmod 700)')
    if (args.facebook_port or args.instagram_port or args.hub_port) and args.as_of:
        ap.error('use a saved capture for fixed-time replay')
    facebook = None
    if args.facebook_port or args.facebook_capture:
        try:
            facebook = facebook_capture(args)
        except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
            facebook = exc
    invitations = None
    if args.facebook_port and args.dashboard:
        try:
            run = subprocess.run(['node', str(Path(__file__).with_name('facebook_invites.mjs')), str(args.facebook_port)],
                                 capture_output=True, check=True, text=True, timeout=45)
            invitations = json.loads(run.stdout)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            print(f'Facebook invitations unavailable: {type(exc).__name__}', file=sys.stderr)
    feed = lw.load(args.instagram_following) if args.instagram_following else None
    if args.instagram_port:
        scripts = Path(__file__).resolve().parent
        url = 'https://www.instagram.com/?variant=following'
        try:
            run = subprocess.run(['node', str(scripts / 'cdp_attach.mjs'), '--port', str(args.instagram_port),
                                  '--match', 'https://www.instagram.com/', '--open', url, '--goto', url,
                                  '--eval', f"var __lwIG = {(scripts / 'instagram_post.js').read_text()};\n" + (scripts / 'instagram_following.js').read_text()],
                                 capture_output=True, check=True, text=True, timeout=75)
            feed = json.loads(run.stdout)
        except (OSError, ValueError, subprocess.SubprocessError):
            feed = {'status': 'unavailable', 'posts': []}
    now = args.as_of or datetime.now(timezone.utc)
    direct = lw.load(args.profile_data) if args.profile_data else {'coverage': [], 'posts': []}
    with closing(read_db(args.graph)) as graph, closing(sqlite3.connect(args.state)) as db:
        if os.name == 'posix':
            args.state.chmod(0o600)
        db.executescript('''CREATE TABLE IF NOT EXISTS history (platform TEXT, url TEXT, actor TEXT, at TEXT, text TEXT, PRIMARY KEY(platform,url));
                            CREATE TABLE IF NOT EXISTS source (platform TEXT PRIMARY KEY, observed TEXT);
                            CREATE TABLE IF NOT EXISTS post_context (platform TEXT, url TEXT, context TEXT, PRIMARY KEY(platform,url));''')
        dismissals.prune(db, now, args.dismiss_days)  # before the flags open their uncommitted transaction
        dismissed = dismissals.listed(db)
        snoozes.prune(db, now)
        snoozed = snoozes.active(db, now)
        people = known_people(graph, {graph_store.norm(n) for n in args.self_name})
        flags = (flag_contacts(graph, db, args.state, lw.load(args.review), lw.load(args.decisions) if args.decisions.is_file() else {}, args.self_name, now,
                               args.display_timezone, args.new_days) if flags_wanted else ([], [], lambda: None))
        review = lw.load(args.review) if args.review and args.review.is_file() else {'people': []}
        today = now.astimezone(ZoneInfo(args.display_timezone)).date()
        closeness = connected.closeness(review, today)
        unwatched = (watch_candidates.candidates(graph, review, lw.load(args.decisions) if args.decisions.is_file() else {}, args.self_name, today, later_days=args.not_now_days)
                     if flags_wanted else [])
        name_only = name_only_accounts(graph)
        if args.youtube:
            watch_youtube(people, args.youtube_channel)
        coverage = {p: collect(args, db, people, now, p, facebook) for p in PLATFORMS}
        for r in direct['coverage']:
            if r['account'] and r['id'] not in {graph_store.norm(n) for n in args.self_name}:
                people.setdefault((r['platform'], account_key(r['platform'],r['account'])), (r['id'],r['name']))
        if feed is not None:
            # The Following feed carries everyone linked, not only the watched; a watched person's own mapping wins.
            for key, person in known_people(graph, {graph_store.norm(n) for n in args.self_name}, ('instagram',)).items():
                people.setdefault(key, person)
            captured = lw.stamp(feed['collected_at']) if feed.get('collected_at') else None
            usable = feed.get('status') == 'sampled' and captured is not None and captured <= now
            matched = []
            if usable:
                for row in feed['posts']:
                    if ('instagram',row['actor']) in people and lw.valid_web(row['url']) and now-HISTORY <= lw.stamp(row['at']) <= now:
                        matched.append({**row,'platform':'instagram','fresh_sample': now-captured < FRESH})
            coverage['instagram'] = {'status': ('bounded Following sample' if now-captured < FRESH else 'stale Following sample') if usable else 'unavailable',
                                     'last_ok': lw.iso(captured) if usable else None, 'matched': len(matched), 'examined': len(feed['posts']),
                                     **({} if usable else {'error': 'Instagram returned no readable feed posts'})}
            direct = {**direct, 'posts': [*matched, *direct['posts']]}
        # Direct samples can contribute highlights without suggesting the feed has full coverage.
        profile_urls = set()
        for post in direct['posts']:
            key = (post['platform'], post['actor'])
            if key in people and lw.valid_web(post['url']) and now-HISTORY <= lw.stamp(post['at']) <= now:
                if post.get('fresh_sample',True):
                    profile_urls.add((post['platform'],post['url']))
                with db:
                    db.execute('''INSERT INTO history VALUES (?,?,?,?,?) ON CONFLICT(platform,url) DO UPDATE SET text=excluded.text
                         WHERE excluded.actor=history.actor AND length(excluded.text)>length(history.text)''',
                         (post['platform'],post['url'],post['actor'],lw.iso(lw.stamp(post['at'])),post['text']))
                    store_context(db, post)
                    if '\n' in post['text']:
                        saved = db.execute('SELECT text FROM history WHERE platform=? AND url=? AND actor=?',
                                           (post['platform'], post['url'], post['actor'])).fetchone()
                        if saved and saved[0].count('\n') < post['text'].count('\n') and saved[0].split() == post['text'].split():
                            db.execute('UPDATE history SET text=? WHERE platform=? AND url=? AND actor=?',
                                       (post['text'], post['platform'], post['url'], post['actor']))
        with db:
            for dropped, kept in collapse_duplicates(db, set(dismissed)).items():
                if dropped in profile_urls:  # the kept copy is the one this run's sample just read
                    profile_urls.add(kept)
            db.execute('DELETE FROM history WHERE at < ?', (lw.iso(now - HISTORY),))
            db.execute('DELETE FROM post_context WHERE NOT EXISTS (SELECT 1 FROM history h WHERE h.platform=post_context.platform AND h.url=post_context.url)')
        history = []
        for platform, url, actor, at, text, context in db.execute('''SELECT h.platform,h.url,h.actor,h.at,h.text,c.context FROM history h
                LEFT JOIN post_context c ON c.platform=h.platform AND c.url=h.url WHERE h.at <= ? ORDER BY h.at, h.platform, h.url''', (lw.iso(now),)):
            if (platform, actor) in people:
                person, name = people[platform, actor]
                history.append(dict(person=person, name=name, platform=platform, at=at, text=text, url=url,
                                    **({'context': json.loads(context)} if context else {}),
                                    **({'name_match': True} if (platform, actor) in name_only else {})))
    items, archive = [], []
    from contextlib import nullcontext
    stats = dict(cached=0, live=0, pending=0, error=None) if args.judge_new else None
    if stats is not None and not args.judgment_cache:
        ap.error('--judge-new requires --judgment-cache')
    with (closing(judge.open_cache(args.judgment_cache) if stats is not None else read_db(args.judgment_cache))
          if args.judgment_cache else nullcontext()) as cache:
        for post in reversed(history) if stats is not None else history:
            if (post['platform'], post['url']) in dismissed or post['person'] in snoozed:
                continue  # never a highlight, a catch-up item or an email line; the dashboard still carries it, hidden
            older = lw.stamp(post['at']) < now - FRESH
            sampled_directly = (post['platform'],post['url']) in profile_urls
            if older or sampled_directly or coverage.get(post['platform'],{}).get('status') in USABLE:
                label, tier = classify(post, now, cache, stats)
                (archive if older else items).append({**post, 'label': label, 'tier': tier, 'strength': closeness.get(post['person'], 0.0)})
    result = digest.build(items, now)
    if stats is not None:
        if judge._jev_down:
            stats['jev_down'] = summarize_error(judge._jev_down)
        result['judgment'] = stats
        report_judgment(stats)
    result['catch_up'] = digest.build(archive, now, limit=30)['items']
    fresh_history = [p for p in history if coverage.get(p['platform'],{}).get('status') in USABLE
                     or (p['platform'],p['url']) in profile_urls]
    trend_result = zeitgeist.detect([p for p in fresh_history if p['platform'] != 'thereal'], now)
    stories = trend_result['stories']
    if stories:
        result['trending'] = stories
    else:
        result['trending_status'] = ('Not enough fresh coverage to assess trending news.' if trend_result.get('warming_up')
                                     else 'No trending news found in the sources checked.')
    if args.facebook_port and args.dashboard:
        result['facebook_invitations_available'] = invitations is not None
        result['facebook_invitations'] = invitations or []
    result['coverage'] = coverage
    result['not_connected'], result['newly_flagged'], commit_flags = flags
    result['profiles'] = direct['coverage']
    routes = {}
    if args.beeper_index:
        cards = result['items'] + result['catch_up']
        overrides = lw.load(args.reply_overrides) if args.reply_overrides else {}
        try:
            with closing(read_db(args.beeper_index)) as beeper:
                routes = outreach_queue.resolve(beeper, {item['person'] for item in history if args.dashboard} |
                                                {item['person'] for item in cards}, overrides)
        except sqlite3.Error:
            routes = {}
            print('Reply routes unavailable: Beeper metadata could not be read.', file=sys.stderr)
        for item in cards:
            item['route'] = routes.get(item['person'])
    if args.dashboard:
        view = {**result, 'collected_posts': history, 'person_profiles': person_profiles(people), 'routes': routes, 'dismissed': dismissed, 'snoozed': snoozed, 'dismiss_days': args.dismiss_days,
                'not_now_days': args.not_now_days, 'watch_candidates': unwatched,  # the page only: never in the email or the saved result
                'watch_posts': watch_prompt.latest_posts([p for p in history if (p['platform'], p['url']) not in dismissed], direct.get('previews', []))}
        page = dashboard(view, len({person for person, _ in people.values()}), fresh_history, args.display_timezone)
        repair_file = args.state.with_name('text-repairs.json')
        if repair_file.is_file():
            page = text_repairs.apply(page, lw.load(repair_file))
        caption_file = args.state.with_name('photo-captions.json')
        if caption_file.is_file():
            page = photo_captions.annotate(page, lw.load(caption_file))
        lw.write_dashboard(args.dashboard, page)
    if args.result:
        lw.write_dashboard(args.result, json.dumps(result, indent=2))
    commit_flags()
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        log_items = [p for p in result['items'] if p['platform'] != 'thereal']
        if log_items or stories:
            print(digest.to_text({**result, 'items': log_items}), end='')
        else:
            print('No qualifying updates in the fresh sources.' if fresh_history else 'No fresh contact posts available to evaluate.')
        for platform, status in coverage.items():
            print(f"{network_name(platform)}: {status['status']} (last successful capture: {status['last_ok'] or 'none'}; {status['matched']} matched posts in this run)")
    unread = {p: s['error'] for p, s in coverage.items() if s.get('error')}  # every enabled source; one not enabled has no error
    for platform, why in unread.items():
        print(f'Not read: {network_name(platform)} ({why})', file=sys.stderr)  # refresh.py reports these lines
    return int(bool(unread or (stats and stats['pending'])))
