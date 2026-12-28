"""last-watch discover: suggest accounts for people you talk to but are not connected with. Read-only on every network.

Weekly run. Per network, the people in the window without a confirmed account there are looked up (bio link, same
username, name search) under a cap and pacing; matches become suggestions you confirm on the Matching page.
A login wall, challenge or rate limit stops that network for the run (reported, exit 1); the others finish.
"""
import argparse
from contextlib import closing, contextmanager
import json
import os
import random
import sqlite3
import subprocess
import sys
import tempfile
import re
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent))
import connected
import discover_api
import discovery
import graph_store as g
import public_sources
import refresh
import settings
from discovery import Blocked, Candidate

API_PLATFORMS = ('bluesky', 'mastodon')
BROWSER_PLATFORMS = ('tiktok', 'x', 'instagram', 'youtube')
BIO_ONLY = ('linkedin', 'facebook')  # never visited or searched
PLATFORMS = API_PLATFORMS + BROWSER_PLATFORMS + BIO_ONLY
# TikTok's search page errors ("Something went wrong") in the automated browser on every live attempt, so it is never
# name-searched; its bio-link and username profile lookups still run.
NAME_SEARCH = API_PLATFORMS + tuple(p for p in BROWSER_PLATFORMS if p != 'tiktok')
BROWSER_SCRIPT = Path(__file__).resolve().parent / 'discover_browser.mjs'
BROWSER_TIMEOUT = 90
DEFAULT = {k: settings.FIELDS[k].default for k in ('discover_cap', 'contact_window_weeks', 'discover_recheck_days')}
LOCK_WAIT_SECONDS = 10  # how long a write waits for another writer's lock
MAX_USERNAMES = 3  # username probes per person per network


def close_tab(port, target_id):
    """Close a tab the browser script opened and could not close itself (it was killed on the timeout). Best effort."""
    if re.fullmatch(r'[\w-]+', target_id or ''):
        try:
            urlopen(f'http://127.0.0.1:{port}/json/close/{target_id}', timeout=5).close()
        except OSError:
            pass


def call_browser(platform, mode, query, port=9333):
    """One search/profile lookup in the signed-in browser. Blocked on exit 3; anything else wrong raises."""
    try:
        r = subprocess.run(['node', str(BROWSER_SCRIPT), '--platform', platform, '--mode', mode, '--query', query,
                            '--port', str(port)], capture_output=True, text=True, timeout=BROWSER_TIMEOUT)
    except subprocess.TimeoutExpired as e:
        stderr = e.stderr.decode(errors='replace') if isinstance(e.stderr, bytes) else e.stderr or ''
        opened = re.match(r'target-id: (\S+)', stderr)  # the script's first stderr line; the killed child never closed its tab
        if opened:
            close_tab(port, opened[1])
        raise RuntimeError(f'{platform} {mode} lookup timed out after {BROWSER_TIMEOUT}s') from e
    try:
        out = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else None
    except ValueError:
        out = None
    if r.returncode == 3:
        if not out or out.get('state') != 'blocked':
            raise RuntimeError(f'{platform} {mode}: exit 3 without a blocked reason: {r.stdout.strip()[:200]}')
        raise Blocked(out.get('reason') or 'blocked')
    if r.returncode != 0:
        raise RuntimeError(f'{platform} {mode} lookup failed (exit {r.returncode}): {r.stderr.strip()[:300]}')
    if not out or out.get('state') != 'ok' or not isinstance(out.get('candidates'), list):
        raise RuntimeError(f'{platform} {mode} lookup gave unreadable output: {r.stdout.strip()[:200]}')
    return [Candidate(platform, c['account'], c.get('handle') or c['account'], c.get('display_name') or '',
                      (c.get('bio') or '')[:280]) for c in out['candidates']]


def _confirmed(graph, person, platform):
    like = person['id'] + ':%'
    return bool(graph.execute(
        "SELECT 1 FROM link WHERE platform=? AND tier='id' AND (contact_id=? OR contact_id LIKE ?) UNION ALL "
        "SELECT 1 FROM identity_override WHERE platform=? AND contact_norm=? AND decision='confirm'",
        (platform, person['id'], like, platform, g.norm(person['name']))).fetchone())


def _all_rejected(graph, norm, platform):
    rows = graph.execute(
        "SELECT s.account, EXISTS(SELECT 1 FROM identity_override o WHERE o.platform=s.platform AND o.account=s.account "
        "AND o.contact_norm=s.contact_norm AND o.decision='reject') FROM suggestion s WHERE s.platform=? AND s.contact_norm=?",
        (platform, norm)).fetchall()
    return bool(rows) and all(r[1] for r in rows)


def queue(graph, review, decisions, platform, self_names=frozenset(), cap=DEFAULT['discover_cap'], today=None,
          window_weeks=DEFAULT['contact_window_weeks'], recheck_days=DEFAULT['discover_recheck_days']):
    """recheck_days: someone looked up on this network that recently waits, so the backlog drains instead of repeating."""
    today = today or date.today()
    cutoff = (today - timedelta(days=window_weeks * 7)).isoformat()
    recent = (today - timedelta(days=recheck_days)).isoformat()
    skip = {g.norm(n) for n in self_names} | connected.dismissed_norms(graph)
    unconnected = {p['id'] for p in connected.not_connected(graph, review, decisions, self_names)}
    looked = dict(graph.execute('SELECT contact_norm, looked_at FROM lookup WHERE platform=?', (platform,)))
    rows = []
    for i, p in enumerate(review.get('people', [])):
        norm = g.norm(p['name'])
        if (not connected.has_direct_contact(p) or not p.get('first_contact') or p['first_contact'] < cutoff or decisions.get(p['id']) == 'skip'
                or norm in skip or p.get('identity_uncertain') or looked.get(norm, '')[:10] >= recent
                or _confirmed(graph, p, platform) or _all_rejected(graph, norm, platform)):
            continue
        rows.append((p['id'] not in unconnected, tuple(-ord(c) for c in p['first_contact']), looked.get(norm, ''), i, p))
    rows.sort(key=lambda r: r[:4])
    return [r[4] for r in rows[:cap]]


def _usernames(accounts):
    out = {}
    for platform, values in accounts:
        for v in values:
            u = (v or '').strip().lstrip('@').split('@')[0].lower()
            if u and not u.startswith('did:') and not u.isdigit() and ' ' not in u:
                out.setdefault(u, platform)
    return out


def clues(graph, norm, api=discover_api, blocked=None):
    """Usernames and bio links of the person's confirmed (id-tier) accounts. Bluesky/Mastodon bios are fetched; no browser.

    blocked ({platform: reason}, shared across a run) records an API network that refused a clue fetch; it is not asked again."""
    blocked = {} if blocked is None else blocked
    accounts = graph.execute(
        "SELECT DISTINCT l.platform, l.account FROM link l JOIN contact c ON c.id=l.contact_id WHERE l.tier='id' AND c.norm=? "
        "UNION SELECT platform, account FROM identity_override WHERE contact_norm=? AND decision='confirm'",
        (norm, norm)).fetchall()
    pairs, bios = [], []
    for platform, account in accounts:
        handles = [r[0] for r in graph.execute('SELECT handle FROM suggestion WHERE platform=? AND account=?', (platform, account))]
        pairs.append((platform, [account, *handles]))
        bios += [(platform, r[0]) for r in graph.execute('SELECT bio FROM suggestion WHERE platform=? AND account=?', (platform, account))]
        if platform in API_PLATFORMS and platform not in blocked:
            try:
                c = api.profile(platform, account)
            except Blocked as e:
                blocked[platform] = e.reason  # the caller reports it; stored bios and usernames still count
                c = None
            if c:
                pairs[-1][1].append(c.handle)
                bios.append((platform, c.bio))
    links = []
    for source, text in bios:
        for platform, account in discovery.bio_links(text or ''):
            if platform != source and (platform, account, source) not in links:
                links.append((platform, account, source))
    names = {'x': 'X', 'tiktok': 'TikTok', 'youtube': 'YouTube'}
    return {'usernames': set(_usernames(pairs)), 'username_sources': _usernames(pairs), 'bio_links': links,
            'label': lambda p: names.get(p, p.capitalize())}


def lookup_person(platform, person, clue, search, profile, info=None, ok=lambda c: True):
    """(Candidate, method, evidence) or None. Bio link, then same username, then name search; first accepted hit wins.

    ok(candidate) is False for an account that may not be suggested (rejected before, or confirmed for someone else);
    lookup then carries on to the next method."""
    label = clue['label']
    for p, account, source in clue['bio_links']:
        if p != platform:
            continue
        evidence = f'linked from their {label(source)} bio'
        if platform in BIO_ONLY:
            c = Candidate(platform, account, account, '', '')
            if ok(c):
                return c, 'bio_link', evidence
            continue
        c = profile(platform, account)
        if c and discovery.name_matches(person['name'], c.display_name) and ok(c):
            return c, 'bio_link', evidence
    if platform in BIO_ONLY:
        return None
    if discovery.searchable(person['name']):
        for u in sorted(clue['usernames'])[:MAX_USERNAMES]:
            actor = u + '.bsky.social' if platform == 'bluesky' and '.' not in u else u
            c = profile(platform, actor)
            if c and discovery.name_matches(person['name'], c.display_name) and ok(c):
                return c, 'same_username', f'same username as their {label(clue["username_sources"][u])}'
        if platform not in NAME_SEARCH:
            return None
        results = search(platform, person['name'])
        hit = discovery.pick_search_result(person['name'], results)
        if hit and ok(hit):
            return hit, 'name_search', 'name search only'
        if info is not None and sum(discovery.name_matches(person['name'], c.display_name) for c in results) > 1:
            info['ambiguous'] = True
    return None


def _same_name_links(graph, person, platform):
    like = person['id'] + ':%'
    return graph.execute(
        "SELECT DISTINCT n.account, n.name FROM link l JOIN connection n ON n.platform=l.platform AND n.account=l.account "
        "WHERE l.platform=? AND l.tier IN ('name_1to1','name_alias') AND n.relation!='discovered' "
        "AND (l.contact_id=? OR l.contact_id LIKE ?)", (platform, person['id'], like)).fetchall()


def readable(platform, account):
    """False for a Mastodon account the daily reader cannot read (suggesting it would only create a failing read)."""
    return platform != 'mastodon' or public_sources.mastodon_readable(account)


class _LockHeld(Exception):
    pass


@contextmanager
def discovery_lock(path):
    """Hold a process-lifetime lock; never unlink its inode while other processes may wait."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if os.name == 'nt':
            import msvcrt
            if os.fstat(fd).st_size == 0:
                os.write(fd, b'0')
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError as e:
                raise _LockHeld() from e
        else:
            import fcntl
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as e:
                raise _LockHeld() from e
        yield
    finally:
        os.close(fd)


def run(a, now, sleep=time.sleep, browser=call_browser, api=discover_api, rand=random.uniform, graph=None, lock=None):
    """Lookups take as long as they take; the shared lock is held only around each person's graph.db writes."""
    if graph is None:
        with closing(g.connect(a.data / 'graph.db')) as db:
            return run(a, now, sleep, browser, api, rand, db, lock)
    lock = lock or a.data / 'Pilot' / 'refresh.lock'
    review = json.loads((a.data / 'Review/relationship-review.json').read_text())
    dpath = a.data / 'Pilot/watch-decisions.json'
    decisions = json.loads(dpath.read_text()) if dpath.exists() else {}
    stamp, today = now.isoformat(timespec='seconds'), now.date()
    report, cache, paced, blocked = {}, {}, {'n': 0}, {}
    entry = lambda: {'considered': 0, 'lookups': 0, 'suggested': 0, 'ambiguous': 0, 'failed': None}

    def clue_for(norm):
        if norm not in cache:
            cache[norm] = clues(graph, norm, api, blocked)
        return cache[norm]

    def write(platform, norm, same, found, outcome):
        for _ in range(LOCK_WAIT_SECONDS):  # a refresh or Matching save is short; wait it out before giving up
            if refresh.take_lock(lock):
                break
            sleep(1)
        else:
            if not refresh.take_lock(lock):
                raise _LockHeld()
        try:
            before = graph.total_changes
            for account, name in same:
                discovery.suggest(graph, norm, Candidate(platform, account, account, name, ''), 'same_name_connection',
                                  'same name among your connections', stamp)
            if found:
                discovery.suggest(graph, norm, *found, stamp)
            added = graph.total_changes - before
            with graph:
                graph.execute('INSERT OR REPLACE INTO lookup VALUES (?,?,?,?)', (platform, norm, stamp, outcome))
            return added
        finally:
            refresh.drop_lock(lock)

    stopped = False
    for platform in a.platform or PLATFORMS:
        r = report[platform] = entry()
        if platform in blocked:  # an earlier clue fetch was refused by this network
            r['failed'] = blocked[platform]
            continue

        def counted(fn, pace):
            def call(*args):
                if pace:
                    if paced['n']:
                        sleep(a.pause_seconds + rand(0, 10))  # plus up to 10 s of jitter
                    paced['n'] += 1
                r['lookups'] += 1
                return fn(*args)
            return call
        if platform in API_PLATFORMS:
            search, profile = counted(api.search, False), counted(api.profile, False)
        elif platform in BROWSER_PLATFORMS:
            search = counted(lambda p, q: browser(p, 'search', q, a.port), True)
            profile = counted(lambda p, q: (browser(p, 'profile', q, a.port) or [None])[0], True)
        else:
            search = profile = None
        try:
            for person in queue(graph, review, decisions, platform, a.self_name, a.cap, today, a.window_weeks, a.recheck_days):
                norm, info = g.norm(person['name']), {}
                try:
                    same = _same_name_links(graph, person, platform)
                    same = [s for s in same if readable(platform, s[0])]
                    found = None if same else lookup_person(platform, person, clue_for(norm), search, profile, info,
                                                            lambda c: readable(platform, c.account) and not discovery.declined(graph, norm, c))
                except Blocked as e:
                    r['failed'] = blocked[platform] = e.reason
                    break
                outcome = 'suggested' if found or same else 'ambiguous' if info.get('ambiguous') else 'none'
                try:
                    added = write(platform, norm, same, found, outcome)
                except _LockHeld:
                    r['failed'] = 'lock_held: lock held by another writer (refresh or Matching save)'
                    stopped = True
                    break
                r['considered'] += 1
                r['ambiguous'] += bool(info.get('ambiguous'))
                r['suggested'] += added > 0
        except (RuntimeError, OSError, ValueError) as e:  # a broken lookup ends this network; the partial report is still written
            r['failed'] = f'error: {type(e).__name__}: {e}'
        if stopped:
            break
    for platform, reason in blocked.items():  # a clue fetch was refused on a network that was not itself being run
        r = report.setdefault(platform, entry())
        r['failed'] = r['failed'] or reason
    return report


def _queue_sizes(a, today):
    src = _memory_copy(a.data / 'graph.db')
    try:
        return _sizes(a, src, today)
    finally:
        src.close()


def _sizes(a, src, today):
    review = json.loads((a.data / 'Review/relationship-review.json').read_text())
    dpath = a.data / 'Pilot/watch-decisions.json'
    decisions = json.loads(dpath.read_text()) if dpath.exists() else {}
    return {p: len(queue(src, review, decisions, p, a.self_name, a.cap, today, a.window_weeks, a.recheck_days)) for p in a.platform or PLATFORMS}


def _memory_copy(path):
    """An in-memory copy of graph.db with the current schema; nothing is written to disk."""
    disk = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
    mem = sqlite3.connect(':memory:')
    disk.backup(mem)
    disk.close()
    mem.executescript(g.SCHEMA)
    return mem


def _write_report(path, report, now):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.discover-report-')
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump({'ran_at': now.isoformat(timespec='seconds'), 'networks': report}, f, indent=2, sort_keys=True)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


SETTINGS = {'self_name': 'self_names', 'window_weeks': 'contact_window_weeks', 'cap': 'discover_cap',
            'recheck_days': 'discover_recheck_days', 'pause_seconds': 'discover_pause_seconds'}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--data', type=Path, default=refresh.default_data(), help='Private Last Watch data directory (default: %(default)s)')
    ap.add_argument('--port', type=int, default=9333)
    ap.add_argument('--cap', type=int, help='People per network per run')
    ap.add_argument('--window-weeks', type=int, help='First contact within this many weeks')
    ap.add_argument('--recheck-days', type=int, help='Days before someone is looked up again on a network')
    ap.add_argument('--pause-seconds', type=int, help='Seconds between browser lookups, plus up to 10 s of jitter')
    ap.add_argument('--self-name', action='append', help='Your own name; never looked up (repeatable)')
    ap.add_argument('--platform', action='append', choices=PLATFORMS, help='Only these networks (repeatable; default all)')
    ap.add_argument('--launch-browser', action='store_true', help='Open the dedicated Last Watch browser if it is not running')
    ap.add_argument('--dry-run', action='store_true', help='Print queue sizes per network; no network calls, no writes')
    settings.bind(ap, SETTINGS)
    a = ap.parse_args(argv)
    settings.resolve(ap, a, a.data, SETTINGS)
    if min(a.cap, a.window_weeks, a.recheck_days) < 1 or a.pause_seconds < 10:
        ap.error('--cap, --window-weeks and --recheck-days must be at least 1, and --pause-seconds at least 10')
    now = datetime.now(timezone.utc)
    if a.dry_run:
        for p, n in _queue_sizes(a, now.date()).items():
            print(f'{p}: {n} to look up')
        return 0
    try:
        with discovery_lock(a.data / 'Pilot' / 'discover.lock'):
            return _run_main_locked(a, now)
    except _LockHeld:
        print('REFUSED: another discovery run is active; nothing was changed.', file=sys.stderr, flush=True)
        return 1


def _run_main_locked(a, now):
    lock = a.data / 'Pilot' / 'refresh.lock'
    if refresh.lock_is_fresh(lock):  # discover takes the lock only for its writes, so a running refresh must finish first
        print(f'REFUSED: another writer (refresh or Matching save) holds {lock}; run discover after it finishes. Nothing was changed.', file=sys.stderr, flush=True)
        return 1
    if a.launch_browser and not refresh.browser_is_up(a.port) and not refresh.launch_browser(a.data, a.port):
        print(f'REFUSED: could not start the dedicated Last Watch browser on port {a.port}; nothing was changed.', file=sys.stderr, flush=True)
        return 1
    lock.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    report = run(a, now, lock=lock)
    _write_report(a.data / 'Pilot/discover-report.json', report, now)
    for p, r in report.items():
        print(f'{p}: considered {r["considered"]}, lookups {r["lookups"]}, suggested {r["suggested"]}, '
              f'ambiguous {r["ambiguous"]}' + (f', failed: {r["failed"]}' if r['failed'] else ''))
    return 1 if any(r['failed'] for r in report.values()) else 0


if __name__ == '__main__':
    sys.exit(main())
