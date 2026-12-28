#!/usr/bin/env python3
"""Refresh Last Watch over a trailing window of N days: one deterministic, restartable run.

Runbook (a person could do each step by hand):
  1. connections  read who you follow or are connected to on LinkedIn, X, Instagram and TikTok in the visible Last Watch browser;
                  each list only when the stored one is a week old (the connection_days setting)
  2. bluesky      read who you follow on Bluesky from the public API
  3. crossref     match those connections to the people you actually message
  4. watchlist    sample each watched person's profile on every network, keeping the last N days
  5. pilot        collect the feeds, rebuild the dashboard for the last N days
  6. email        (--send-email) mail the digest of the result pilot just wrote; refuses an older result
  7. clear caches empty the Last Watch browser's website caches (sites refill them; sign-ins and cookies stay)

A step that cannot run (browser closed, signed out, collector failed) is recorded and reported; it never
silently becomes "nothing happened". A partial or shrunken connection snapshot never replaces a good one.
Exit status is 0 only when every planned step succeeded and nothing was skipped.
"""
import argparse
from argparse import ArgumentTypeError
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = Path(__file__).resolve().parent
LAST_WATCH = ROOT.parent / 'last-watch'
sys.path.insert(0, str(ROOT))
import graph_store  # noqa: E402
import last_watch as lw  # noqa: E402
import settings  # noqa: E402
from pilot import youtube_channel  # noqa: E402
from watchlist import read_db  # noqa: E402

CONNECTION_SITES = {'linkedin': 'connection', 'x': 'following', 'instagram': 'following', 'tiktok': 'following'}
LOCK_SECONDS = 4 * 3600  # a lock older than any plausible run belongs to a crashed one
CONNECTION_GRACE = timedelta(days=7)  # a failed connection read may lean on a snapshot this long past due; older is a failure
UNREAD = 'Not read: '  # pilot names each source it could not read on a line starting like this
MIN_KEEP = 0.8  # a new snapshot smaller than this share of the old one is treated as a failed read


@dataclass
class Step:
    name: str
    argv: list
    needs_browser: bool = False
    timeout: int = 600
    ingest: tuple = field(default=None)  # (platform, relation, out_path) for connection snapshots
    grace: timedelta = CONNECTION_GRACE  # how old a kept snapshot may be when this read fails


def default_data():
    if os.environ.get('LAST_WATCH_DATA'):
        return Path(os.environ['LAST_WATCH_DATA'])
    if sys.platform == 'darwin':
        return Path.home() / 'Library/Application Support/Last Watch'
    if os.name == 'nt':
        return Path(os.environ.get('APPDATA', Path.home())) / 'Last Watch'
    return Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local/share')) / 'last-watch'


def safe_to_ingest(snapshot, previous):
    """Only a complete, non-shrunken read may replace the stored snapshot."""
    rows = len(snapshot['rows'])
    if not snapshot.get('complete') or (not rows and snapshot.get('expected') != 0):  # an empty list counts only when the profile shows 0
        return False
    return previous == 0 or rows >= previous * MIN_KEEP


def browser_is_up(port):
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/json/version', timeout=3):
            return True
    except OSError:
        return False


def browser_command(executable, data, port):
    """The dedicated, visible Last Watch browser: its own profile, loopback debug port, no Chrome Sync."""
    return [executable, f'--user-data-dir={data / "Browser"}', '--remote-debugging-address=127.0.0.1',
            f'--remote-debugging-port={port}', '--disable-sync', '--no-first-run',
            # Keep pages rendering and acknowledging input while the window is covered, as it is during a scheduled run.
            '--disable-backgrounding-occluded-windows', '--disable-renderer-backgrounding', '--disable-background-timer-throttling']


def launch_browser(data, port, wait=45):
    """Open the dedicated browser if it is not running. Never touches any other browser or profile."""
    import doctor
    exe = next((c for c in doctor.chrome_candidates() if Path(c).is_file() or shutil.which(c)), None)
    if not exe:
        return False
    kwargs = {'creationflags': 0x00000008} if os.name == 'nt' else {'start_new_session': True}
    subprocess.Popen(browser_command(shutil.which(exe) or exe, data, port), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kwargs)
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if browser_is_up(port):
            return True
        time.sleep(1)
    return False


def lock_is_fresh(path, now=None):
    now = time.time() if now is None else now
    try:
        return now - path.stat().st_mtime < LOCK_SECONDS
    except FileNotFoundError:
        return False


def take_lock(path, now=None):
    """One scheduled writer per state directory. Returns False while another run holds a fresh lock."""
    now = time.time() if now is None else now
    try:
        if now - path.stat().st_mtime < LOCK_SECONDS:
            return False
        path.unlink()
    except FileNotFoundError:
        pass
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return False
    with os.fdopen(fd, 'w') as f:
        f.write(str(os.getpid()))
    os.utime(path, (now, now))
    return True


def drop_lock(path):
    path.unlink(missing_ok=True)


def connections_due(db_path, days, today):
    """(sites to read now, {site: UTC date of its stored snapshot}). Days are calendar days, so a run that starts a few
    minutes earlier than last week's still counts as a week later. A list never stored is always due."""
    last = {}
    if db_path.is_file():
        with closing(read_db(db_path)) as db:
            for site, relation in CONNECTION_SITES.items():
                at, = db.execute('SELECT MAX(collected_at) FROM connection WHERE platform=? AND relation=?', (site, relation)).fetchone()
                if at:
                    last[site] = lw.stamp(at).astimezone(timezone.utc).date()
    return {s for s in CONNECTION_SITES if s not in last or (today - last[s]).days >= days}, last


def plan(a, browser_up, started=None, due=frozenset(CONNECTION_SITES)):
    data = a.data
    result = str(data / 'Pilot/latest-result.json')
    g = str(data / 'graph.db')
    steps = []
    if not a.skip_connections:
        for site, relation in CONNECTION_SITES.items():
            if browser_up and site in due:
                out = str(data / 'Pilot' / f'{site}-connections.json')
                steps.append(Step(f'connections {site}', ['node', str(ROOT / 'connections_collector.mjs'), '--platform', site,
                                                          '--port', str(a.port), '--out', out], True, 1500, (site, relation, out),
                                  CONNECTION_GRACE + timedelta(days=a.connection_days)))
        if a.bluesky_actor:
            steps.append(Step('bluesky follows', [sys.executable, str(LAST_WATCH), 'bluesky', '--db', g, '--actor', a.bluesky_actor], False, 120))
        steps.append(Step('crossref', [sys.executable, str(LAST_WATCH), 'graph', '--db', g, 'crossref'], False, 120))
    if browser_up:
        steps.append(Step('watchlist', [sys.executable, str(LAST_WATCH), 'watchlist', '--review', str(data / 'Review/relationship-review.json'),
                                        '--decisions', str(data / 'Pilot/watch-decisions.json'), '--graph', g, '--beeper', str(a.beeper_index),
                                        '--profile', str(data / 'Browser'), '--out', str(data / 'Pilot/watchlist-profiles.json'),
                                        '--port', str(a.port), '--per-network', str(a.per_network), '--window-days', str(a.window_days), '--not-now-days', str(a.not_now_days),
                                        *(x for name in a.self_name for x in ('--self-name', name))], True, 3600))
    pilot = [sys.executable, str(LAST_WATCH), 'pilot', '--graph', g, '--state', str(data / 'Pilot/history.sqlite3'),
             '--window-days', str(a.window_days), '--display-timezone', a.display_timezone, '--dashboard', str(data / 'Serve/index.html'),
             '--profile-data', str(data / 'Pilot/watchlist-profiles.json'), '--beeper-index', str(a.beeper_index),
             '--judgment-cache', str(data / 'judgments.db'), '--result', result,
             '--review', str(data / 'Review/relationship-review.json'), '--decisions', str(data / 'Pilot/watch-decisions.json'),
             '--new-days', str(a.new_days), '--dismiss-days', str(a.dismiss_days), '--not-now-days', str(a.not_now_days)]
    for name in a.self_name:
        pilot += ['--self-name', name]
    reply = data / 'Pilot/reply-overrides.json'
    if reply.exists():
        pilot += ['--reply-overrides', str(reply)]
    if a.bluesky or a.bluesky_actor:
        pilot.append('--bluesky')
    if getattr(a, 'judge_new', False):
        pilot.append('--judge-new')
    if browser_up and a.facebook:
        pilot += ['--facebook-port', str(a.port)]
    if browser_up and a.instagram:
        pilot += ['--instagram-port', str(a.port)]
    if browser_up and getattr(a, 'hub', False):
        pilot += ['--hub-port', str(a.port)]
    for flag in ('mastodon', 'youtube'):
        if getattr(a, flag, False):
            pilot.append('--' + flag)
    for channel in getattr(a, 'youtube_channel', []):
        pilot += ['--youtube-channel', channel]
    steps.append(Step('pilot', pilot, False, 900))
    if getattr(a, 'send_email', False):
        steps.append(Step('email', [sys.executable, str(ROOT / 'daily_email.py'), '--result', result, '--since', started,
                                    '--to', a.email_to, '--dashboard', a.dashboard_url], False, 120))
    if browser_up:
        steps.append(Step('clear caches', ['node', str(ROOT / 'clear_caches.mjs'), '--port', str(a.port)], True, 120))
    return steps


def skipped(a, browser_up, due=frozenset(CONNECTION_SITES)):
    """Steps that were wanted but cannot run, so the report can say what is missing."""
    if browser_up:
        return []
    out = [] if a.skip_connections else [f'connections {s}' for s in CONNECTION_SITES if s in due]
    return out + ['watchlist', 'facebook feed', 'instagram following'] + (['Hub lobby'] if getattr(a, 'hub', False) else [])


def passed(result):
    """A step passes when it succeeded, or it is a connection read that failed while a recent snapshot was kept."""
    return result['ok'] or (result['step'].startswith('connections ') and 'kept' in result)


def keep_recent_snapshot(result, step, db_path, now):
    platform, relation, _ = step.ingest
    with closing(graph_store.connect(db_path)) as db:
        latest, = db.execute('SELECT MAX(collected_at) FROM connection WHERE platform=? AND relation=?', (platform, relation)).fetchone()
    if latest and now - lw.stamp(latest) <= step.grace:
        result['kept'] = f'kept the previous {platform} snapshot from {latest[:10]}'


def run_step(step, db_path, now=None):
    started = time.monotonic()
    result = {'step': step.name, 'started': datetime.now(timezone.utc).isoformat(timespec='seconds')}
    try:
        proc = subprocess.run(step.argv, capture_output=True, text=True, timeout=step.timeout)
        lines = (proc.stdout + proc.stderr).strip().splitlines()
        result.update(exit=proc.returncode, tail=lines[-6:])
        if unread := [line.removeprefix(UNREAD) for line in lines if line.startswith(UNREAD)]:
            result['problems'] = unread
        ok = proc.returncode == 0
        if ok and step.ingest:
            platform, relation, out = step.ingest
            snapshot = json.loads(Path(out).read_text())
            with closing(graph_store.connect(db_path)) as db:
                previous = db.execute('SELECT COUNT(*) FROM connection WHERE platform=? AND relation=?', (platform, relation)).fetchone()[0]
                if safe_to_ingest(snapshot, previous):
                    result['stored'] = graph_store.ingest_connections(db, platform, relation, snapshot['rows'])
                else:
                    ok = False
                    result['detail'] = (f"kept the previous {previous} {platform} rows: new read had {len(snapshot['rows'])}"
                                        f" of {snapshot.get('expected') or 'unknown'} and complete={snapshot.get('complete')}")
        result['ok'] = ok
    except (subprocess.TimeoutExpired, OSError, ValueError, KeyError) as exc:
        result.update(ok=False, detail=type(exc).__name__)
    if not result['ok'] and step.ingest:
        keep_recent_snapshot(result, step, db_path, now or datetime.now(timezone.utc))
    result['seconds'] = round(time.monotonic() - started, 1)
    return result


SETTINGS = {  # option -> setting; an option left off the command line takes the settings file's value
    'window_days': 'post_window_days', 'self_name': 'self_names', 'bluesky_actor': 'bluesky_actor',
    'beeper_index': ('beeper_index', lambda v: Path(v) if v else None), 'per_network': 'per_network', 'connection_days': 'connection_days',
    'bluesky': 'bluesky_feed', 'judge_new': 'judge_new', 'hub': 'hub', 'mastodon': 'mastodon', 'youtube': 'youtube',
    'youtube_channel': ('youtube_channels', lambda v: [f"{c['channel']}={c['name']}" for c in v]),
    'facebook': 'facebook', 'instagram': 'instagram', 'display_timezone': 'display_timezone',
    'send_email': 'send_email', 'email_to': 'email_to', 'dashboard_url': 'dashboard_url',
    'new_days': 'new_contact_days', 'dismiss_days': 'dismiss_days', 'not_now_days': 'not_now_days'}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog='Options left out take their value from the Settings file (last-watch settings).')
    ap.add_argument('--data', type=Path, default=default_data(), help='Private Last Watch data directory (default: %(default)s)')
    ap.add_argument('--window-days', type=int, help='Trailing window in days')
    ap.add_argument('--self-name', action='append')
    ap.add_argument('--bluesky-actor', help='Your Bluesky handle or DID; enables Bluesky follows and the Bluesky feed')
    ap.add_argument('--beeper-index', type=Path, help='Beeper index.db for reply routes and Instagram handles')
    ap.add_argument('--per-network', type=int, help='Profiles to sample per network per run')
    ap.add_argument('--connection-days', type=int, help='Re-read each connection list when the stored one is this many days old')
    ap.add_argument('--bluesky', action='store_true', help='Also read matched contacts\' public Bluesky posts (no account needed)')
    ap.add_argument('--judge-new', action='store_true', help='Score uncached eligible posts with Jev')
    ap.add_argument('--hub', action='store_true', help='Read the signed-in Hub lobby locally')
    ap.add_argument('--mastodon', action='store_true', help='Sample matched public Mastodon accounts')
    ap.add_argument('--youtube', action='store_true', help='Sample uploads from watched and confirmed YouTube channels')
    ap.add_argument('--youtube-channel', action='append', metavar='CHANNEL=NAME',
                    help="A YouTube channel to watch for a person, as '@handle=Person Name' or 'UC<channel id>=Person Name' (repeat)")
    ap.add_argument('--launch-browser', action='store_true', help='Open the dedicated Last Watch browser first if it is not running')
    ap.add_argument('--port', type=int, default=9333)
    ap.add_argument('--no-facebook', dest='facebook', action='store_false')
    ap.add_argument('--no-instagram', dest='instagram', action='store_false')
    ap.add_argument('--skip-connections', action='store_true', help='Keep the stored LinkedIn/X connection snapshots')
    ap.add_argument('--display-timezone')
    ap.add_argument('--send-email', action='store_true', help='Email the digest of this run after the dashboard is rebuilt')
    ap.add_argument('--no-send-email', dest='send_email', action='store_false', help='Send no email, even when Settings has it on')
    ap.add_argument('--email-to', help='Address the digest is sent to (required with --send-email)')
    ap.add_argument('--dashboard-url', help='Dashboard link printed at the top of the email (required with --send-email)')
    ap.add_argument('--new-days', type=int, help='A contact counts as new this many days after first contact')
    ap.add_argument('--dismiss-days', type=int, help='Dismissed posts stay findable this many days')
    ap.add_argument('--not-now-days', type=int, help='Offer someone you do not watch again this many days after Not now')
    ap.add_argument('--dry-run', action='store_true', help='Print the steps and what would be skipped, then exit')
    settings.bind(ap, SETTINGS)
    a = ap.parse_args(argv)
    settings.resolve(ap, a, a.data, SETTINGS)
    if a.window_days < 1:
        ap.error('window must be at least 1 day')
    if not a.beeper_index:
        ap.error('--beeper-index is required')
    if a.send_email and not (a.email_to and a.dashboard_url):
        ap.error('--send-email needs --email-to and --dashboard-url')
    for channel in a.youtube_channel:
        try:
            youtube_channel(channel)
        except ArgumentTypeError as exc:
            ap.error(f'--youtube-channel {channel!r}: {exc}')
    up = browser_is_up(a.port)
    if not up and a.launch_browser and not a.dry_run:
        up = launch_browser(a.data, a.port)
    started = datetime.now(timezone.utc).isoformat(timespec='seconds')
    due, last_read = connections_due(a.data / 'graph.db', a.connection_days, datetime.now(timezone.utc).date())
    steps, gaps = plan(a, up, started, due), skipped(a, up, due)
    if not a.skip_connections:
        for site in (s for s in CONNECTION_SITES if s not in due):
            print(f'KEEP connections {site}: read {last_read[site]}, next {last_read[site] + timedelta(days=a.connection_days)}', flush=True)
    if a.dry_run:
        for s in steps:
            print(f'{s.name}: {" ".join(s.argv)}')
        for g in gaps:
            print(f'SKIPPED {g}: Last Watch browser is not open on port {a.port}')
        return 0
    (a.data / 'Pilot').mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = a.data / 'Pilot' / 'refresh.lock'
    if not take_lock(lock):
        print(f'SKIP: another refresh holds {lock}; nothing was changed', flush=True)
        return 2
    try:
        return run(a, steps, gaps, up, started)
    finally:
        drop_lock(lock)


def run(a, steps, gaps, up, started):
    report = {'started': started, 'window_days': a.window_days,
              'browser': up, 'skipped': gaps, 'steps': []}
    for step in steps:
        outcome = run_step(step, a.data / 'graph.db')
        report['steps'].append(outcome)
        mark = 'ok  ' if outcome['ok'] else 'WARN' if passed(outcome) else 'FAIL'
        print(f"{mark} {step.name} ({outcome['seconds']}s) {outcome.get('detail', '')} {outcome.get('kept', '')}".rstrip(), flush=True)
        for line in outcome.get('tail', []):
            if line.startswith('Jev: '):
                print(line, flush=True)
    for problem in [p for s in report['steps'] for p in s.get('problems', [])]:
        print(UNREAD + problem, flush=True)
    for g in gaps:
        print(f'SKIP {g}: open the Last Watch browser (port {a.port}) and sign in', flush=True)
    report['ok'] = all(passed(s) for s in report['steps']) and not gaps
    report['finished'] = datetime.now(timezone.utc).isoformat(timespec='seconds')
    with tempfile.NamedTemporaryFile('w', dir=a.data / 'Pilot', delete=False) as f:
        json.dump(report, f, indent=2)
    os.chmod(f.name, 0o600)
    os.replace(f.name, a.data / 'Pilot/refresh-report.json')
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
