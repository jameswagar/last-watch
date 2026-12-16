"""Last Watch: read-only collection, local state, and an offline dashboard."""
import argparse
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from email.parser import BytesHeaderParser
from email.utils import getaddresses, parsedate_to_datetime
from html import escape
import json
import mailbox
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from tempfile import NamedTemporaryFile
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, HTTPRedirectHandler, ProxyHandler, build_opener

from network_names import network_name
from clean_links import expand_facets


RULES = {
    'Work or education': r'\b(?:started (?:a |my )?new job|joined .{2,60} as (?:a |an |the )|got promoted|was promoted|graduated|defended my (?:thesis|dissertation)|retired|got laid off|was laid off)\b',
    'Family or relationship': r'\b(?:got married|got engaged|welcomed (?:our|my) (?:daughter|son|baby|child)|adopted (?:a|our|my) (?:dog|cat|baby|child)|we are expecting|we.re expecting)\b',
    'Move or home': r'\b(?:moved to|moving to|bought (?:a|our|my|the) (?:first )?(?:house|home))\b',
    'Project milestone': r'\b(?:published my (?:first )?book|launched (?:my|our) (?:first |new )?(?:business|company|studio|app|book)|opened (?:my|our) (?:first |new )?(?:shop|studio|restaurant)|released (?:my|our) (?:first |new )?(?:album|book|film))\b',
    'Personal news': r'\b(?:(?:my|our) (?:dad|mom|father|mother|brother|sister|partner|grandmother|grandfather|dog|cat) (?:passed away|died)|i was diagnosed with|i.m recovering from surgery)\b',
}
AD = re.compile(r'\b(?:buy now|use (?:my )?(?:discount |promo )?code|sponsored post|affiliate link|paid partnership)\b', re.I)
ADDRESS = re.compile(r'[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}')
SAFE_DM = {'signal', 'whatsapp', 'imessage', 'sms', 'telegram', 'google voice'}
NETWORK_ICONS = {
    'instagram': '<rect x="3" y="3" width="18" height="18" rx="5"/><circle cx="12" cy="12" r="4"/><circle cx="17.5" cy="6.5" r=".8" fill="currentColor" stroke="none"/>',
    'bluesky': '<path fill="currentColor" stroke="none" d="M5 4c3 1 6 5 7 7 1-2 4-6 7-7 2-1 3 0 3 2 0 5-1 7-6 7 5 1 4 5 2 6-2 1-5-2-6-4-1 2-4 5-6 4-2-1-3-5 2-6-5 0-6-2-6-7 0-2 1-3 3-2Z"/>',
    'facebook': '<path d="M15 20v-7h2l.5-3H15V8.5c0-1 .5-1.5 2-1.5h1V4h-2c-3 0-4 2-4 4.5V10h-2v3h2v7" fill="currentColor" stroke="none"/>',
    'linkedin': '<path d="M6 10v8M11 18v-8m0 3a3 3 0 0 1 6 0v5"/><circle cx="6" cy="6" r="1" fill="currentColor" stroke="none"/>',
    'youtube': '<rect x="3" y="5" width="18" height="14" rx="4"/><path d="m10 9 5 3-5 3Z" fill="currentColor" stroke="none"/>',
    'x': '<path d="M4 4h4l12 16h-4ZM19 4l-6 7m-2 2-6 7"/>',
}
WEB_ICON = '<circle cx="12" cy="12" r="9"/><ellipse cx="12" cy="12" rx="4" ry="9"/><path d="M3 12h18"/>'
UTC = timezone.utc
DEFAULT_WINDOW_DAYS = 120  # trailing window every collector and the dashboard share


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def get_json(url, token=None, local=False):
    headers = {'Accept': 'application/json', 'User-Agent': 'LastWatch/0.1'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    handlers = [NoRedirect()]
    if local:
        handlers.append(ProxyHandler({}))
    with build_opener(*handlers).open(Request(url, headers=headers), timeout=20) as response:
        raw = response.read(32_000_001)
    if len(raw) > 32_000_000:
        raise ValueError('API response exceeded size limit')
    return json.loads(raw)


def stamp(s):
    d = datetime.fromisoformat(s.replace('Z', '+00:00'))
    if d.tzinfo is None:
        raise ValueError('timestamp lacks timezone')
    return d.astimezone(UTC)


def iso(d):
    return d.astimezone(UTC).isoformat()


def valid_web(url):
    u = urlsplit(url)
    return u.scheme == 'https' and bool(u.hostname) and not (u.username or u.password)


def load(path):
    return json.loads(path.read_text(encoding='utf-8'))


def api(source, path, public=False):
    if source['kind'] == 'beeper_cli':
        cmd = [source.get('binary', 'beeper'), 'api', 'get', path, '--json', '--read-only']
        if public:
            cmd.append('--no-auth')
        if source.get('target'):
            cmd.extend(['--target', source['target']])
        ans = subprocess.run(cmd, capture_output=True, timeout=30, check=False)
        if ans.returncode:
            raise ValueError(f'official Beeper CLI exited {ans.returncode}; check target/auth locally')
        return json.loads(ans.stdout)
    origin = source.get('origin', 'http://127.0.0.1:23373')
    u = urlsplit(origin)
    if u.scheme != 'http' or u.hostname not in {'127.0.0.1', 'localhost', '::1'} or u.path not in ('', '/') or u.username or u.password or u.fragment or u.query:
        raise ValueError('direct Beeper API requires a loopback HTTP origin; use CLI for remote targets')
    token = None if public else os.environ.get(source.get('token_env', 'BEEPER_ACCESS_TOKEN'))
    if not public and not token:
        raise ValueError('Beeper read token unavailable; configure the token environment variable or CLI target')
    return get_json(origin.rstrip('/') + path, token, local=True)


def pages(fetch, path, cap, cutoff, date_field):
    cursor = None
    seen = set()
    for _ in range(cap):
        query = '?' + urlencode({'direction': 'before', 'cursor': cursor}) if cursor else ''
        page = fetch(path + query)
        items = page['items']
        for item in items:
            if not item.get(date_field) or stamp(item[date_field]) >= cutoff:
                yield item
        # Beeper documents descending timestamp order. Only stop when the entire page is old.
        if items and all(it.get(date_field) and stamp(it[date_field]) < cutoff for it in items):
            return
        if page['hasMore'] is False:
            return
        cursor = page.get('oldestCursor')
        if not cursor or cursor in seen:
            raise ValueError('Beeper pagination cursor absent or repeated')
        seen.add(cursor)
    raise ValueError('Beeper page cap hit before requested coverage')


def beeper_events(s, cutoff):
    fetch = lambda path: api(s, path)
    for chat in pages(fetch, '/v1/chats', s.get('chat_pages', 100), cutoff, 'lastActivity'):
        if chat['type'] != 'single':
            continue
        others = [p for p in chat['participants']['items'] if p.get('isSelf') is False]
        if len(others) != 1 or chat['participants'].get('hasMore') or others[0].get('isNetworkBot'):
            continue
        peer = others[0]
        network = chat['network']
        path = '/v1/chats/' + quote(chat['id'], safe='') + '/messages'
        for event in pages(fetch, path, s.get('message_pages', 200), cutoff, 'timestamp'):
            if not isinstance(event.get('isSender'), bool) or event.get('isDeleted') or event.get('isHidden'):
                continue
            if not event['isSender'] and event.get('senderID') != peer['id']:
                continue
            yield {'id': chat['id'] + '/' + event['id'], 'person': f'beeper:{network}:{peer["id"]}',
                   'name': peer.get('fullName') or chat['title'], 'at': event['timestamp'],
                   'outbound': event['isSender'], 'network': network, 'chat_id': chat['id']}


def mbox_events(source, path, cutoff):
    if not path.is_file():
        raise FileNotFoundError(path.name)
    own = {a.casefold() for a in source['self_addresses']}
    if not own:
        raise ValueError('mbox self_addresses cannot be empty')
    with closing(mailbox.mbox(path, create=False)) as box:
        for key in box.keys():
            with box.get_file(key) as stream:
                headers = BytesHeaderParser().parsebytes(b''.join(iter_header(stream)))
            if any(headers.get(h) for h in ('List-Id', 'List-Unsubscribe')) or headers.get('Precedence', '').lower() in ('bulk', 'list', 'junk') or headers.get('Auto-Submitted', 'no').lower() != 'no':
                continue
            sender = getaddresses(headers.get_all('From', []))
            recipients = getaddresses(headers.get_all('To', []) + headers.get_all('Cc', []) + headers.get_all('Bcc', []))
            if len(sender) != 1 or len(recipients) != 1 or not headers.get('Message-ID') or not headers.get('Date'):
                continue
            a, b = sender[0][1].casefold(), recipients[0][1].casefold()
            if (a in own) == (b in own):
                continue
            outbound = a in own
            name, peer = recipients[0] if outbound else sender[0]
            peer = peer.casefold()
            if not ADDRESS.fullmatch(peer) or re.match(r'(?:no.?reply|do.?not.?reply|mailer.daemon)@', peer):
                continue
            at = parsedate_to_datetime(headers['Date'])
            if at.tzinfo is None or at < cutoff:
                continue
            yield {'id': headers['Message-ID'], 'person': 'email:' + peer, 'name': name or peer,
                   'at': iso(at), 'outbound': outbound}


def iter_header(stream):
    size = 0
    for line in stream:
        if line in (b'\r\n', b'\n'):
            break
        size += len(line)
        if size > 262144:
            raise ValueError('mbox header exceeds size limit')
        yield line


def bsky_posts(actor, cutoff, page_cap):
    if not re.fullmatch(r'did:(?:plc|web):[A-Za-z0-9._:%-]+', actor):
        raise ValueError('Bluesky mappings must use a stable DID (not a handle)')
    cursor = None
    seen = set()
    for _ in range(page_cap):
        args = {'actor': actor, 'limit': 50, 'filter': 'posts_no_replies'}
        if cursor:
            args['cursor'] = cursor
        data = get_json('https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed?' + urlencode(args))
        indexed = []
        for entry in data['feed']:
            post = entry['post']
            if entry.get('reason') or post['author']['did'] != actor:
                continue
            record = post['record']
            if record.get('reply') or record.get('embed', {}).get('$type', '').startswith('app.bsky.embed.record'):
                continue
            indexed.append(stamp(post['indexedAt']))
            prefix = f'at://{actor}/app.bsky.feed.post/'
            if not post['uri'].startswith(prefix):
                raise ValueError('unexpected Bluesky post URI')
            rkey = post['uri'][len(prefix):]
            yield {'id': post['uri'], 'actor': actor, 'at': record['createdAt'], 'text': expand_facets(record['text'], record.get('facets', [])),
                   'mentions': [feature['did'] for facet in record.get('facets', []) for feature in facet['features']
                                if feature.get('$type') == 'app.bsky.richtext.facet#mention'],
                   'url': f'https://bsky.app/profile/{quote(actor, safe=":")}/post/{quote(rkey, safe="")}'}
        if indexed and max(indexed) < cutoff:
            return
        cursor = data.get('cursor')
        if not cursor:
            return
        if cursor in seen:
            raise ValueError('Bluesky pagination cursor repeated')
        seen.add(cursor)
    raise ValueError('Bluesky page cap hit before requested coverage')


SCHEMA = '''
CREATE TABLE IF NOT EXISTS interactions (
 source TEXT, id TEXT, person TEXT NOT NULL, name TEXT NOT NULL, at TEXT NOT NULL,
 outbound INTEGER NOT NULL, network TEXT, chat_id TEXT, PRIMARY KEY(source,id)
);
CREATE TABLE IF NOT EXISTS posts (
 source TEXT, id TEXT, actor TEXT NOT NULL, at TEXT NOT NULL, text TEXT NOT NULL,
 url TEXT NOT NULL, category TEXT NOT NULL, PRIMARY KEY(source,id)
);
CREATE TABLE IF NOT EXISTS mentions (
 source TEXT, id TEXT, actor TEXT NOT NULL, at TEXT NOT NULL, text TEXT NOT NULL,
 url TEXT NOT NULL, category TEXT NOT NULL, publisher TEXT NOT NULL, PRIMARY KEY(source,id,actor)
);
CREATE TABLE IF NOT EXISTS status (
 source TEXT PRIMARY KEY, last_ok TEXT, error TEXT
);
'''


def config_people(conf):
    people, aliases, social = {}, {}, defaultdict(dict)
    for p in conf['people']:
        ident = p['id']
        if ident in people:
            raise ValueError('duplicate person ID')
        people[ident] = p
        for alias in p.get('aliases', []):
            if alias in aliases:
                raise ValueError('duplicate identity alias')
            aliases[alias] = ident
        for source, actor in p.get('social', {}).items():
            if actor in social[source]:
                raise ValueError('social account mapped more than once')
            social[source][actor] = ident
    return people, aliases, social


def row_for_post(s, item, cutoff, now, actors):
    if item['actor'] not in actors or item.get('repost') or item.get('reply'):
        return None
    at = stamp(item['at'])
    text = ' '.join(item['text'].split())
    if not cutoff <= at <= now or AD.search(text) or not valid_web(item['url']):
        return None
    category = None
    for sentence in re.split(r'[.!?;]\s+', text):
        if not re.search(r"\b(?:i|we|my|our)\b", sentence, re.I):
            continue
        if re.search(r"\b(?:never|did not|didn['’]t|not yet|wish i|wish we)\b", sentence, re.I):
            continue
        if re.search(r'\b(?:moved?|moving) to (?:the )?(?:next|previous) (?:slide|step|topic|question|page)\b', sentence, re.I):
            continue
        category = next((label for label, expr in RULES.items() if re.search(expr, sentence, re.I)), None)
        if category:
            break
    if category:
        return (s['id'], item['id'], item['actor'], iso(at), text[:2000], item['url'], category)
    return None


def rows_for_mentions(s, item, cutoff, now, actors):
    publisher = item['actor']
    if publisher not in s.get('mention_sources', {}) or item.get('repost') or item.get('reply'):
        return
    targets = item.get('mentions', [])
    if not isinstance(targets, list) or any(not isinstance(target, str) for target in targets):
        raise ValueError('post mentions must be stable account IDs in a list')
    targets = sorted(set(targets).intersection(actors).difference({publisher}))
    if not targets:
        return
    at = stamp(item['at'])
    text = ' '.join(item['text'].split())
    if not cutoff <= at <= now or AD.search(text) or not valid_web(item['url']):
        return
    if not re.search(r'\b(?:award|prize|honou?r(?:ed|ee)?|keynote|panelist|guest speaker|inducted|appointed|promoted|elected)\b', text, re.I):
        return
    for target in targets:
        yield (s['id'], item['id'], target, iso(at), text[:2000], item['url'], 'Notable mention', publisher)


def collect(db, conf, directory, now, social_map, backfill, social_cut):
    failed = False
    sources = [('interaction', s) for s in conf['interactions']] + [('social', s) for s in conf['social']]
    ids = [s['id'] for _, s in sources]
    if len(set(ids)) != len(ids):
        raise ValueError('source IDs must be globally unique')
    for domain, s in sources:
        kind = s['kind']
        path = directory / s['file'] if 'file' in s else None
        try:
            with db:
                if domain == 'interaction':
                    if kind in ('beeper_api', 'beeper_cli'):
                        events = beeper_events(s, backfill)
                    elif kind == 'mbox':
                        events = mbox_events(s, path, backfill)
                    elif kind == 'interaction_json':
                        events = load(path)
                    else:
                        raise ValueError('unknown interaction adapter')
                    for e in events:
                        at = stamp(e['at'])
                        if not backfill <= at <= now:
                            continue
                        if not isinstance(e['outbound'], bool):
                            raise ValueError('interaction direction must be boolean')
                        db.execute('INSERT OR REPLACE INTO interactions VALUES (?,?,?,?,?,?,?,?)',
                                   (s['id'], e['id'], e['person'], e['name'], iso(at), e['outbound'], e.get('network'), e.get('chat_id')))
                else:
                    actors = social_map.get(s['id'], {})
                    if kind == 'bluesky' and s['network'] == 'bluesky':
                        feeds = set(actors) | set(s.get('mention_sources', {}))
                        items = (item for actor in sorted(feeds) for item in bsky_posts(actor, social_cut, s.get('pages', 12)))
                    elif kind == 'social_json':
                        items = load(path)
                    else:
                        raise ValueError('unknown social adapter')
                    db.execute('DELETE FROM posts WHERE source = ?', (s['id'],))
                    db.execute('DELETE FROM mentions WHERE source = ?', (s['id'],))
                    for item in items:
                        row = row_for_post(s, item, social_cut, now, actors)
                        if row:
                            db.execute('INSERT OR REPLACE INTO posts VALUES (?,?,?,?,?,?,?)', row)
                        db.executemany('INSERT OR REPLACE INTO mentions VALUES (?,?,?,?,?,?,?,?)',
                                       rows_for_mentions(s, item, social_cut, now, actors))
                db.execute('INSERT OR REPLACE INTO status VALUES (?,?,NULL)', (s['id'], iso(now)))
        except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError) as exc:
            # Don't persist provider bodies, token values, local paths, or response snippets.
            err = f'{kind}: {type(exc).__name__}' + (f' (HTTP {exc.code})' if hasattr(exc, 'code') else '')
            with db:
                db.execute('INSERT INTO status(source,error) VALUES (?,?) ON CONFLICT(source) DO UPDATE SET error=excluded.error', (s['id'], err))
            print(f'{s["id"]}: {err}', file=sys.stderr)
            failed = True
    with db:
        db.execute('DELETE FROM interactions WHERE at < ?', (iso(backfill),))
        db.execute('DELETE FROM posts WHERE at < ?', (iso(social_cut),))
        db.execute('DELETE FROM mentions WHERE at < ?', (iso(social_cut),))
    return failed


def outreach(p, events, source_network):
    routes = list(p.get('routes', []))
    for e in events:
        if e['person'].startswith('email:'):
            routes.append({'email': e['person'][6:]})
        if e['chat_id'] and e['network']:
            routes.append({'network': e['network'], 'chat_id': e['chat_id']})
    for r in routes:
        if source_network != 'email' and ADDRESS.fullmatch(r.get('email', '')):
            address = r['email']
            return f'<a href="mailto:{escape(quote(address, safe="@"))}">Compose email</a>'
        network = r.get('network', '').casefold().strip()
        chat = r.get('chat_id', '')
        if network in SAFE_DM and network != source_network and chat:
            return f'Beeper → {escape(network.title())} · Chat ID: <code>{escape(chat)}</code>'
    return 'No verified out-of-band route'


def render(db, conf, people, aliases, social_map, ranking_cut, now, social_cut):
    active_sources = {s['id'] for s in conf['social'] + conf['interactions']}
    networks = {s['id']: s['network'].casefold().strip() for s in conf['social']}
    publishers = {s['id']: s.get('mention_sources', {}) for s in conf['social']}
    histories = defaultdict(list)
    raw = defaultdict(list)
    for row in db.execute('SELECT * FROM interactions WHERE at BETWEEN ? AND ? ORDER BY at DESC, source, id', (iso(ranking_cut), iso(now))):
        if row['source'] not in active_sources:
            continue
        if row['person'] in aliases:
            histories[aliases[row['person']]].append(row)
        else:
            raw[row['person']].append(row)
    groups = {'Your people': [], 'Likely worth following': []}
    for post in db.execute('SELECT * FROM (SELECT posts.*, NULL AS publisher FROM posts UNION ALL SELECT * FROM mentions) '
                           'WHERE at BETWEEN ? AND ? ORDER BY at DESC, source, id, actor', (iso(social_cut), iso(now))):
        ident = social_map.get(post['source'], {}).get(post['actor'])
        if ident is None or post['source'] not in networks:
            continue
        attribution = ''
        if post['publisher'] is not None:
            author = publishers[post['source']].get(post['publisher'])
            if not author:
                continue
            attribution = f'Mentioned by {escape(author)} · '
        person = people[ident]
        if person.get('muted'):
            continue
        history = histories[ident]
        sent = any(e['outbound'] for e in history)
        received = any(not e['outbound'] for e in history)
        confirmed = person.get('pin') or (not person.get('candidate') and sent and received)
        if not (confirmed or sent or person.get('candidate')):
            continue
        group = 'Your people' if confirmed else 'Likely worth following'
        why = 'Pinned' if person.get('pin') else ('Two-way contact' if confirmed else 'Candidate to review')
        last = history[0]['at'][:10] if history else 'not observed in window'
        action = outreach(person, history, networks[post['source']]) if confirmed else 'Review this person before outreach'
        url = post['url']
        if not valid_web(url):
            continue
        network = networks[post['source']]
        label = network_name(network)
        icon = (f'<svg class="network-icon" role="img" aria-label="{escape(label)}" viewBox="0 0 24 24" '
                f'fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" '
                f'stroke-linejoin="round"><title>{escape(label)}</title>{NETWORK_ICONS.get(network, WEB_ICON)}</svg>')
        groups[group].append(f'<article><h3>{icon}{escape(person["name"])}</h3>'
                             f'<small>{attribution}{escape(post["category"])} · {post["at"][:10]} · {why} · Last contact: {last}</small>'
                             f'<p>{escape(post["text"])}</p><div><a href="{escape(url)}" rel="noreferrer noopener">Original post</a> · {action}</div></article>')
    statuses = []
    for s in db.execute('SELECT * FROM status ORDER BY source'):
        if s['source'] in active_sources:
            detail = f'Stale / failed ({s["error"]})' if s['error'] else 'OK'
            statuses.append(f'<li>{escape(s["source"])}: {escape(detail)} · last success {escape(s["last_ok"] or "never")}</li>')
    candidates = []
    for key, events in sorted(raw.items(), key=lambda item: (-len({e['at'][:10] for e in item[1]}), item[0])):
        if not any(e['outbound'] for e in events):
            continue
        candidates.append(f'<li>{escape(events[0]["name"])} · last contact {events[0]["at"][:10]} · <code>{escape(key)}</code></li>')
        if len(candidates) == 30:
            break
    sections = ''.join(f'<section><h2>{label} ({len(cards)})</h2>'+(''.join(cards) or '<p>No matching updates in the configured window.</p>')+'</section>' for label,cards in groups.items())
    return ('<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            '<meta name="referrer" content="no-referrer"><meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; base-uri \'none\'; form-action \'none\'">'
            '<title>Last Watch</title><style>:root{color-scheme:light;--bg:#fff;--fg:#172033;--link:#154b99;background:var(--bg);color:var(--fg)}@media(prefers-color-scheme:dark){:root{color-scheme:dark;--bg:#151922;--fg:#eff3fa;--link:#9bc5ff}}body{background:var(--bg);color:var(--fg);font:16px system-ui;max-width:64rem;margin:2rem auto;padding:0 1rem}a{color:var(--link)}article{border:1px solid #8886;border-radius:.65rem;margin:.7rem 0;padding:1rem;overflow-wrap:anywhere}h3{margin:0 0 .3rem}small{opacity:.8}section{margin:2rem 0}code{overflow-wrap:anywhere}</style>'
            '<style>h3{display:flex;align-items:center;gap:.4rem}.network-icon{width:1.15em;height:1.15em;flex:none;color:var(--link)}</style>'
            '<body><h1>Last Watch</h1><p>Life updates from people you might want to reach out to. No automatic sends.</p>'
            + sections + '<details><summary>People from your conversations to review</summary><ul>' + ''.join(candidates) + '</ul></details>'
            + '<details open><summary>Source coverage</summary><ul>' + ''.join(statuses) + '</ul></details></body></html>')


def write_dashboard(target, contents):
    with NamedTemporaryFile(mode='w', encoding='utf-8', dir=target.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(contents)
    try:
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='command', required=True)
    run = sub.add_parser('run')
    run.add_argument('--config', type=Path, required=True)
    run.add_argument('--state', type=Path, required=True)
    run.add_argument('--as-of', help='Override timestamp for replay/testing')
    probe = sub.add_parser('probe-beeper')
    probe.add_argument('--backend', choices=('api', 'cli'), required=True)
    probe.add_argument('--origin', default='http://127.0.0.1:23373')
    probe.add_argument('--binary', default='beeper')
    probe.add_argument('--target')
    args = p.parse_args(argv)
    try:
        if args.command == 'probe-beeper':
            result = api({'kind': 'beeper_' + args.backend, 'origin': args.origin,
                          'binary': args.binary, 'target': args.target}, '/v1/info', public=True)
            if not isinstance(result, dict) or not result:
                raise ValueError('invalid info response from Beeper')
            print(f'Beeper {args.backend}: /v1/info returned JSON')
            return 0
        conf = load(args.config)
        now = stamp(args.as_of) if args.as_of else datetime.now(UTC)
        rel_days, back_days, social_days = (conf.get(k, v) for k,v in [('relationship_days',90), ('backfill_days',365), ('social_days',30)])
        if not 0 < rel_days <= back_days or not 0 < social_days:
            raise ValueError('requires 0 < relationship_days <= backfill_days and social_days > 0')
        people, aliases, social_map = config_people(conf)
        args.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name == 'posix' and args.state.stat().st_mode & 0o077:
            raise ValueError('use a private state directory (mode 0700)')
        social_cut = now - timedelta(days=social_days)
        with closing(sqlite3.connect(args.state / 'last-watch.sqlite3')) as db:
            db.row_factory = sqlite3.Row
            db.executescript(SCHEMA)
            failed = collect(db, conf, args.config.parent, now, social_map, now - timedelta(days=back_days), social_cut)
            dashboard = render(db, conf, people, aliases, social_map, now - timedelta(days=rel_days), now, social_cut)
        target = args.state / 'index.html'
        write_dashboard(target, dashboard)
        print(target.resolve())
        return 2 if failed else 0
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, subprocess.SubprocessError) as exc:
        print(f'Last Watch: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
